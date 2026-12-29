"""定时作业总览：每个作业的名称 / 周期 / 下次运行 / 上一次结果与耗时 / 连续失败次数。

为什么不能只看 task_runs：task_runs 记的是「用户任务」的执行（task_service.run_task），而面板作业清单里
还有一批常驻作业——日报、凭据巡视、凭据到期前瞻、定时自动备份、网关冷却测活、通知失败重发——它们不写
task_runs（历史上只有运行日志里的一行摘要），所以「上次成不成、连续失败几次」在库里查不到。本模块在作业
入口包一层，把每一轮记进进程内的账本：

- 不改表结构（老库/APK 里的库要能直接用，不做迁移）；
- 不改这些作业自己的业务逻辑（只在「本轮跳过」时返回一句说明，见 task_service 里各作业入口）；
- 作业入口抛异常 = 失败；作业自己兜底记了日志的不升级为失败（明细仍在运行日志里，口径写在 overview()）。

作业清单与下次运行时间一律取 APScheduler 自己排出来的那一份（Scheduler.job_snapshots），不另算一套，
否则又会变成「列表与调度不同步」。用户任务作业（task_<id>）的上一次执行直接读 task_runs——落库的才是真的。
"""
from __future__ import annotations

import functools
import os
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from .. import config, db
from . import runlog

# 连续失败到这个次数就标 needs_attention（面板后续据此标红）；环境变量可临时调，非法值回落默认
ATTENTION_FAILURES = 3
MAX_ATTENTION_FAILURES = 100
# 失败原因摘要长度：面板一行能显示的量级，够定位又不至于把整段日志塞进接口
ERROR_CHARS = 200
# 连续失败最多往回数这么多次运行（再多也只是「很多次」，接口不必扫全表）
HISTORY_LIMIT = 50

STATUS_TEXT = {"success": "成功", "partial": "部分成功", "failed": "失败", "skipped": "跳过"}

# 备份还原演练作业：它的结论落在 backup_drill_runs（手动 POST /api/backup/drill 与每日作业都写同一张表），
# 所以作业区的「上一次」直接读那里——进程内账本重启就丢，而「上次演练一不一致」正是重启后最想看的；
# 台账一行都没有（新装 / 还没演练过）才回落到账本（本轮跳过、演练线程异常这类没落结论的轮也在那）。
DRILL_JOB = "backup_drill"
#: 演练四态 → 作业状态。degraded 是「降级但通过」（没有 manifest 只能比行数），算成功；
#: inconsistent / failed 都算这一轮没成，进连续失败。与 backup_drill_job._classify 同一口径。
DRILL_STATE_STATUS = {"ok": "success", "degraded": "success", "inconsistent": "failed", "failed": "failed"}
DRILL_FAILED_STATES = ("inconsistent", "failed")

# 常驻作业的中文标签。没登记的系统作业直接显示 id（宁可显示 id，也不猜一个中文名）
SYSTEM_LABELS = {
    "report": "日报",
    "cred_patrol": "凭据巡视",
    "credential_watch": "凭据到期前瞻",
    "auto_backup": "定时自动备份",
    "backup_drill": "备份还原演练",
    "daily_digest": "每日异常汇总",
    "cred_weekly": "凭据健康周报存档",
    "gw_probe": "网关冷却测活",
    "notify_retry": "通知失败重发",
}


def _tz() -> ZoneInfo:
    try:
        return ZoneInfo(config.TIMEZONE)
    except Exception:                    # 时区数据缺失（极少见）：退回固定偏移，不抛给接口
        return ZoneInfo("UTC")


def _parse(value) -> datetime | None:
    """库里的时间（字符串或 datetime）→ datetime；脏值返回 None，不猜。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace(" ", "T"))
    except ValueError:
        return None


def iso(value) -> str | None:
    """时间字段出口：ISO 8601 且带时区偏移（库里存的是本机时区的 naive 时间）。

    None 原样返回 None——「从未运行」就是 null，不编一个 0 或占位时间。
    """
    moment = _parse(value)
    if moment is None:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_tz())
    return moment.isoformat(timespec="seconds")


def _duration_ms(started, finished) -> int | None:
    start, end = _parse(started), _parse(finished)
    if start is None or end is None:
        return None
    if start.tzinfo is not None:
        start = start.replace(tzinfo=None)
    if end.tzinfo is not None:
        end = end.replace(tzinfo=None)
    return max(0, int((end - start).total_seconds() * 1000))


def _clip(text, limit: int = ERROR_CHARS) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[:limit - 1] + "…"


def _elapsed_ms(clock: float) -> int:
    return max(0, int((time.monotonic() - clock) * 1000))


def attention_threshold() -> int:
    """连续失败几次算「要人看」：默认 3，AICTRL_JOB_ATTENTION_FAILURES 可覆盖（1–100）。"""
    raw = (os.environ.get("AICTRL_JOB_ATTENTION_FAILURES") or "").strip()
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return ATTENTION_FAILURES
    return value if 1 <= value <= MAX_ATTENTION_FAILURES else ATTENTION_FAILURES


class JobLedger:
    """常驻作业的执行账本（进程内，不落库）。

    为什么只放内存：加一张表就是改表结构（老库要迁移、APK 里的库也要跟着改），而这些作业的上一次结果
    本来就不是用户数据，重启后从「从未运行」重新开始比拿运行日志文本反推更诚实。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._rows: dict[str, dict] = {}

    def record(self, job_id: str, *, status: str, started_at=None, finished_at=None,
               duration_ms: int | None = None, error: str | None = None) -> dict:
        job_id = str(job_id)
        started = _parse(started_at) or config.now()
        finished = _parse(finished_at) or config.now()
        with self._lock:
            row = dict(self._rows.get(job_id) or {})
            streak = int(row.get("consecutive_failures") or 0)
            if status == "failed":
                streak += 1
            elif status == "success":
                streak = 0
            # skipped：没跑成也没跑坏，连续失败计数保持原样（不因一次跳过把故障冲掉）
            row.update({
                "started_at": started,
                "finished_at": finished,
                "duration_ms": duration_ms if duration_ms is not None else _duration_ms(started, finished),
                "status": status,
                "error": _clip(error) if error else row.get("error"),
                "error_at": finished if status == "failed" else row.get("error_at"),
                "consecutive_failures": streak,
            })
            self._rows[job_id] = row
            return dict(row)

    def get(self, job_id: str) -> dict | None:
        with self._lock:
            row = self._rows.get(str(job_id))
            return dict(row) if row else None

    def reset(self) -> None:
        with self._lock:
            self._rows.clear()


ledger = JobLedger()


def reset() -> None:
    """清空账本（测试用；生产路径不需要）。"""
    ledger.reset()


def _judge(result) -> tuple[str, str | None]:
    """作业这一轮的结论：自己说了算（返回带 skipped / ok 的字典），否则跑了没抛异常就是成功。"""
    if isinstance(result, dict):
        if result.get("skipped"):
            return "skipped", _clip(result.get("reason") or "本轮跳过")
        if result.get("ok") is False:
            return "failed", _clip(result.get("error") or result.get("problem") or "作业报告失败")
    return "success", None


# 本轮「什么都没做」的备注：作业入口在决定跳过时打一行（note_skip），封装层据此把结论记成 skipped。
# 用线程局部变量而不是改作业的返回值：这些作业的返回值被现有用例钉着（必须是 None），
# 调度器也不看返回值，所以备注走旁路最不打扰。
_notes = threading.local()


def note_skip(reason: str) -> None:
    """作业入口说「这一轮跳过了」：封装层把它记成「跳过」，不会算成跑成功。"""
    _notes.reason = _clip(reason or "本轮跳过")


def _take_skip_note() -> str | None:
    reason = getattr(_notes, "reason", None)
    _notes.reason = None
    return reason


def track(job_id: str):
    """把作业入口包一层：记开始 / 结束 / 耗时 / 结果，异常原样抛出（调度器的行为不变）。"""
    def deco(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            _take_skip_note()                     # 丢掉上一轮（同线程）可能残留的备注
            started, clock = config.now(), time.monotonic()
            try:
                result = func(*args, **kwargs)
            except BaseException as exc:          # noqa: BLE001 - 记完必须原样抛出，否则会改变调度线程行为
                skip = _take_skip_note()
                ledger.record(job_id, status="failed", started_at=started, finished_at=config.now(),
                              duration_ms=_elapsed_ms(clock),
                              error=skip or f"{type(exc).__name__}: {exc}")
                raise
            status, error = _judge(result)
            skip = _take_skip_note()
            if skip:
                status, error = "skipped", skip
            ledger.record(job_id, status=status, started_at=started, finished_at=config.now(),
                          duration_ms=_elapsed_ms(clock), error=error)
            return result

        wrapper.job_id = job_id          # 便于排查：这个包装对应哪个作业
        return wrapper

    return deco


# ------------------------------------------------------------------ 周期描述
def _human_interval(seconds: int) -> str:
    if seconds % 86400 == 0:
        return f"{seconds // 86400} 天"
    if seconds % 3600 == 0:
        return f"{seconds // 3600} 小时"
    if seconds % 60 == 0:
        return f"{seconds // 60} 分钟"
    return f"{seconds} 秒"


def _cron_description(minute: str, hour: str, day: str, month: str, day_of_week: str) -> str:
    if not (day == "*" and month == "*" and day_of_week == "*"):
        return "按 cron 排期"
    if minute.isdigit() and hour.isdigit():
        return f"每天 {hour.zfill(2)}:{minute.zfill(2)}"
    if minute.isdigit() and hour == "*":
        return f"每小时第 {minute} 分"
    if minute.startswith("*/") and minute[2:].isdigit() and hour == "*":
        return f"每 {minute[2:]} 分钟"
    return "按 cron 排期"


def describe_trigger(trigger, cron_hint: str | None = None) -> dict:
    """把 APScheduler 的触发器说成人话：cron / interval + 原始表达式 + 中文周期。

    一律从触发器本身读，不按作业名写死——用户在设置里把日报时间改到 09:05，这里跟着变。
    """
    if trigger is None:
        return {"type": "unknown", "cron": cron_hint, "seconds": None, "description": "未排期"}
    interval = getattr(trigger, "interval", None)
    if interval is not None:
        seconds = int(interval.total_seconds())
        return {"type": "interval", "cron": None, "seconds": seconds, "description": f"每 {_human_interval(seconds)}"}
    fields = getattr(trigger, "fields", None)
    if fields:
        named = {getattr(field, "name", ""): str(field) for field in fields}
        minute, hour = named.get("minute", "*"), named.get("hour", "*")
        day, month, day_of_week = named.get("day", "*"), named.get("month", "*"), named.get("day_of_week", "*")
        cron = cron_hint or " ".join([minute, hour, day, month, day_of_week])
        return {"type": "cron", "cron": cron, "seconds": None,
                "description": _cron_description(minute, hour, day, month, day_of_week)}
    return {"type": "unknown", "cron": cron_hint, "seconds": None, "description": "未排期"}


# ------------------------------------------------------------------ 上一次执行
def _failure_text(log) -> str | None:
    """运行记录里最后一条没成功的行（已脱敏、截断）——「最近失败原因摘要」就是它。

    WAIT 也算失败行：补跑次数用完仍然没成的运行，日志里只剩「等补跑」的 WAIT 行，不算进来的话
    面板只有「连续失败 N 次」却给不出原因，还得人工去翻执行日志（2026-12-28 小浣熊每日任务那次就是这样）。
    """
    for line in reversed(str(log or "").splitlines()):
        text = line.strip()
        # 日志行前面还有 [HH:MM:SS] 时间戳，标记不在行首：按「包含」判，不能拿 startswith 判
        # （2026-12-28 修：原来是 startswith，用户任务的「最近失败原因」因此一直是空的）
        if any(mark in text for mark in ("[FAIL]", "[ERROR]", "[WAIT]")):
            return _clip(runlog.redact(text))
    return None


def _from_task_runs(task_id: int) -> dict:
    """用户任务作业：上一次执行直接读 task_runs（落库的才是真的），连续失败按最近若干次倒数。

    连续失败只数 status='failed'（三态口径见 result_state）：partial 是「剩下的是自动化做不到 / 要人等 /
    还没到能做的时机」，它一出现就打断连续计数——不会再有「部分成功」和「连续失败 3 次」并排的场面。
    """
    rows = db.all("SELECT id, status, started_at, finished_at FROM task_runs "
                  "WHERE task_id = ? AND status <> 'running' ORDER BY id DESC LIMIT ?",
                  (task_id, HISTORY_LIMIT))
    if not rows:
        return {}
    streak = 0
    for row in rows:
        if row["status"] == "failed":
            streak += 1
        else:
            break
    last = rows[0]
    error = error_at = None
    failed_id = next((row["id"] for row in rows if row["status"] == "failed"), None)
    if failed_id is not None:
        failed = next(row for row in rows if row["id"] == failed_id)
        detail = db.one("SELECT log FROM task_runs WHERE id = ?", (failed_id,))
        error = _failure_text(detail["log"] if detail else "")
        error_at = failed["finished_at"] or failed["started_at"]
    status = last["status"] if last["status"] in ("success", "partial", "failed") else "failed"
    return {"started_at": last["started_at"], "finished_at": last["finished_at"],
            "duration_ms": _duration_ms(last["started_at"], last["finished_at"]),
            "status": status, "error": error, "error_at": error_at,
            "consecutive_failures": streak}


def _last_run(record: dict) -> dict | None:
    """最近一次运行；没有记录就是 None（「从未运行」，不是 1970 也不是 0）。

    status_text 认记录自带的那句（演练用「一致 / 降级通过 / 不一致 / 演练失败」，与详情页同一份字典），
    其余作业仍用通用词（成功 / 部分成功 / 失败 / 跳过）。
    """
    if not record or record.get("status") is None:
        return None
    status = record.get("status")
    return {"started_at": iso(record.get("started_at")),
            "finished_at": iso(record.get("finished_at")),
            "duration_ms": record.get("duration_ms"),
            "status": status,
            "status_text": record.get("status_text") or STATUS_TEXT.get(status, str(status or ""))}


def _drill_labels() -> dict:
    """演练四态的人话（一致 / 降级通过 / 不一致 / 演练失败）——直接借详情页那份字典，不另造一套说法。"""
    from . import backup_drill_job

    return backup_drill_job.STATE_LABELS


def _from_drill_runs() -> dict:
    """最近一次演练 → 账本同形状的记录（手动 + 定时都认，同一个出口）。

    为什么读库：手动演练（POST /api/backup/drill）走的是 drill_ledger.record，不经过 @track，进程内账本
    压根不知道它跑过，于是「作业区从未运行」与「详情页上次一致」两处打架（2026-12-29 真机验收拓出）。
    台账一行才是「真跑过并落了结论」的唯一事实来源，重启也还在。
    """
    try:
        rows = db.all("SELECT state, conclusion, message, started_at, finished_at, elapsed_ms "
                      "FROM backup_drill_runs ORDER BY id DESC LIMIT ?", (HISTORY_LIMIT,))
    except Exception:                    # 老库里还没有这张表：退回进程内账本，不让作业区开天窗
        return {}
    if not rows:
        return {}
    streak = 0
    for row in rows:
        if str(row["state"] or "") in DRILL_FAILED_STATES:
            streak += 1
        else:
            break
    last = rows[0]
    state = str(last["state"] or "")
    failed = next((row for row in rows if str(row["state"] or "") in DRILL_FAILED_STATES), None)
    return {
        "started_at": last["started_at"],
        "finished_at": last["finished_at"],
        "duration_ms": int(last["elapsed_ms"] or 0),
        "status": DRILL_STATE_STATUS.get(state, "failed"),
        "status_text": _drill_labels().get(state, ""),
        "error": _clip(runlog.redact(failed["message"])) if failed else None,
        "error_at": (failed["finished_at"] or failed["started_at"]) if failed else None,
        "consecutive_failures": streak,
    }


def _drill_record() -> dict:
    """演练作业的「上一次」：库里最近一次演练优先；只有本轮没落结论（跳过 / 演练线程异常）且比库里更新时，
    才用进程内账本那条盖过去——否则作业区会一直显示几天前那次「一致」。"""
    from_runs = _from_drill_runs()
    memory = ledger.get(DRILL_JOB) or {}
    if not from_runs:
        return memory
    if memory and memory.get("status") in ("failed", "skipped"):
        memory_at, runs_at = _parse(memory.get("finished_at")), _parse(from_runs.get("finished_at"))
        if memory_at is not None and (runs_at is None or memory_at > runs_at):
            return memory
    return from_runs


def _describe(snapshot: dict, names: dict, crons: dict, threshold: int) -> dict:
    job_id = str(snapshot.get("id") or "")
    task_id = snapshot.get("task_id")
    if task_id is None:
        record = _drill_record() if job_id == DRILL_JOB else (ledger.get(job_id) or {})
        kind, label = "system", SYSTEM_LABELS.get(job_id, job_id)
    else:
        record = _from_task_runs(int(task_id))
        kind = "task"
        label = f"任务：{names[int(task_id)]}" if int(task_id) in names else f"任务 #{task_id}"
    streak = int(record.get("consecutive_failures") or 0)
    needs = streak >= threshold
    reason = None
    if needs:
        tail = f"（最近一次：{record.get('error')}）" if record.get("error") else ""
        reason = f"连续失败 {streak} 次，达到阈值 {threshold} 次{tail}"
    return {
        "id": job_id,
        "kind": kind,
        "label": label,
        "task_id": int(task_id) if task_id is not None else None,
        "schedule": describe_trigger(snapshot.get("trigger"), crons.get(int(task_id)) if task_id is not None else None),
        "next_run": iso(snapshot.get("next_run")),
        "never_run": _last_run(record) is None,
        "last_run": _last_run(record),
        "last_error": record.get("error") if record.get("error") else None,
        "last_error_at": iso(record.get("error_at")),
        "consecutive_failures": streak,
        "needs_attention": needs,
        "attention_reason": reason,
    }


def overview(now: datetime | None = None) -> dict:
    """定时作业总览：全部可见作业一条一行。

    作业集合与下次运行时间取调度器（Scheduler.job_snapshots，已排除内部一次性触发、已按当前用户过滤），
    上一次结果：常驻作业读本模块的账本，备份演练作业读 backup_drill_runs（手动 / 定时都写，重启不丢），
    用户任务作业读 task_runs。
    作业内部自己 try/except 兜底并记日志的情况不算失败（要更细就得改那些作业的内部返回，属下一批）。
    """
    from .task_service import scheduler

    rows = db.all("SELECT id, name, cron FROM tasks")
    names = {int(row["id"]): row["name"] for row in rows}
    crons = {int(row["id"]): row["cron"] for row in rows}
    threshold = attention_threshold()
    jobs = [_describe(snapshot, names, crons, threshold) for snapshot in scheduler.job_snapshots()]
    jobs.sort(key=lambda job: (job["kind"] != "system", str(job["id"])))
    return {
        "generated_at": iso(now or config.now()),
        "timezone": config.TIMEZONE,
        "attention_failures": threshold,
        "summary": {
            "total": len(jobs),
            "never_run": len([job for job in jobs if job["never_run"]]),
            "needs_attention": len([job for job in jobs if job["needs_attention"]]),
            "system": len([job for job in jobs if job["kind"] == "system"]),
            "task": len([job for job in jobs if job["kind"] == "task"]),
            # 三态口径（result_state.OUTCOME_*）：失败与部分成功分开数。partial 只表示「剩下的是自动化做不到 /
            # 要人等 / 还没到能做的时机」，不进连续失败，所以这里与 failure_count 各算各的，不互相折算。
            "failure_count": len([job for job in jobs if (job.get("last_run") or {}).get("status") == "failed"]),
            "partial_count": len([job for job in jobs if (job.get("last_run") or {}).get("status") == "partial"]),
        },
        "jobs": jobs,
    }
