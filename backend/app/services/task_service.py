"""任务执行与调度：APScheduler cron 触发，执行记录入库，可手动立即运行，没做完的按阶梯补跑。

设备会在调度时间休眠、关机或被系统杀掉（笔记本合盖、安卓省电），所以有三层保障：
  1. 进程还活着但定时器被挂起 → misfire_grace_time 让唤醒后仍补跑；
  2. 进程当时没在运行 → 下次启动时找出"今天已过点但没跑"的任务立即补跑；
  3. 跑了但没做完（被限流、网络不通、服务端异常）→ 按任务的补跑阶梯（默认 5 / 15 / 30 / 60 分钟后各一次）
     只跑当天还没有结论的账号和动作，过了当天截止时间（默认 22:00）或阶梯用完就停。
补跑时间记在 tasks.retry_at 里，进程重启后接着补。
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, time, timedelta
from time import monotonic as _monotonic   # 计时用：datetime.time 的名字被上面的 time 占了
from pathlib import Path
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from .. import config, db
from ..adapters.base import MANUAL, retryable
from ..switcher import mutex as switch_mutex
from . import checkin_history
from . import checkin_service as cs
from . import credential_service
from . import job_overview
from . import device, notifier, result_state, runner, runlog, settings

MISFIRE_GRACE = 20 * 3600  # 错过后多久之内仍然补跑（秒）。每日签到当天任何时候开机都应该补上，而不是跳到明天
DEFAULT_STAGGER = [5, 15, 30, 60]   # 补跑阶梯：每一轮距上一轮的分钟数
DEFAULT_DEADLINE = "22:00"          # 当天过了这个时刻不再补跑
MAX_STAGGER_STEPS = 12
REPORT_CHECK_DELAY = 20   # 启动 / 改设置后隔多少秒检查一次"日报时间已过但今天还没发"
BACKUP_CHECK_DELAY = 60   # 启动 / 改设置后隔多少秒检查"今天的自动备份是不是错过了"（错过就补一份）
DRILL_CHECK_DELAY = 90   # 启动 / 改设置后隔多少秒检查"今天 03:45 的演练是不是错过了"（错过就补一次）
DIGEST_CHECK_DELAY = 90   # 启动 / 改设置后隔多少秒检查"今天这份异常汇总是不是还没发"（没发就补一条）
SWITCH_RESUME_DELAY = 10     # 切号期间被跳过的那一轮：隔多少秒再看一次（切号通常几秒到一两分钟）
MAX_SWITCH_DEFERRALS = 60    # 最多顺延这么多次（约 10 分钟）；再久就不再自动补跑，等下次定时触发 / 补跑
_CLOCK = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


# 内部一次性触发不算「作业」：开机补发的日报检查、自动备份补跑、错过任务的补跑、切号顺延后的重跑。
# 它们要么是同一个作业的另一条排期，要么带着任务 id（catchup_<id> / retry_<id> / task_resume_<id>）——
# 带上任务 id 的那些一旦混进作业清单，普通用户就能从作业编号猜到别人有第几号任务。
INTERNAL_JOB_IDS = frozenset({"report_check", "backup_check", "drill_check", "digest_check", "credential_watch_resume"})
INTERNAL_JOB_PREFIXES = ("catchup_", "retry_", "task_resume_", "task_retry_resume_")


def is_internal_job(job_id) -> bool:
    """这个调度 id 是不是内部一次性触发（不进作业清单，见 Scheduler._visible_jobs_locked）。"""
    text = str(job_id or "")
    return text in INTERNAL_JOB_IDS or text.startswith(INTERNAL_JOB_PREFIXES)


def job_next_run(job):
    """安全读取作业的下次运行时间。

    APScheduler 3.11 起，调度器 stop 状态下 add_job 返回的 Job 还没有 next_run_time 属性
    （start 后才有）。面板 / 补跑在调度器还没启动时读它会抛 AttributeError——把"尚未排期"
    当成 None 即可，运行中的行为不变。
    """
    return getattr(job, "next_run_time", None)


def job_next_run_iso(job) -> str | None:
    """下次运行时间（面板口径：本机时区的 naive ISO）；尚未排期就是 None。

    以前这里写的是 str(job_next_run(job))，作业还没有 next_run_time 时会落成字符串 "None"。
    """
    when = job_next_run(job)
    return db.iso(str(when)) if when is not None else None


_task_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()
# 调度器 reload 与执行线程收尾回写 tasks(last_run / retry_at) 共用同一把状态锁，避免互相覆盖
_state_lock = threading.RLock()


# ------------------------------------------------------------------ 跨进程文件锁
# 进程内锁（threading）只在单进程内互斥；uvicorn 多 worker、桌面端与命令行实例共用同一个数据目录时，
# 两个进程各自挂一遍调度器会把同一个任务同时跑两遍。这里用 OS 级排他文件锁做跨进程互斥：
# 进程活着就一直持有，进程崩溃 / 退出由操作系统自动释放，不会留下死锁文件。
def _try_os_lock(handle) -> bool:
    if os.name == "nt":
        import msvcrt
        try:
            handle.seek(0)
            if handle.read(1) == b"":
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    import fcntl
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _release_os_lock(handle) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


def _try_acquire_file_lock(path):
    """跨进程非阻塞文件锁：拿到返回打开的文件句柄（持有到 _release_file_lock），拿不到返回 None。"""
    try:
        handle = open(path, "a+b")
    except OSError:
        return None
    if _try_os_lock(handle):
        return handle
    try:
        handle.close()
    except OSError:
        pass
    return None


def _release_file_lock(handle) -> None:
    if handle is None:
        return
    _release_os_lock(handle)
    try:
        handle.close()
    except OSError:
        pass


def _scheduler_leader_lock_path() -> Path:
    return Path(config.DATA_DIR) / ".scheduler-leader.lock"


def _task_file_lock_path(task_id: int) -> Path:
    return Path(config.DATA_DIR) / f".task-{int(task_id)}.lock"


class TaskBusy(RuntimeError):
    """同一个任务上一次还没跑完。"""


class TaskAborted(RuntimeError):
    """流式执行时客户端断开：由进度回调在"正要开始下一项"时抛出，手上这一项跑完后不再往下走。"""


def _task_lock(task_id: int) -> threading.Lock:
    with _locks_guard:
        return _task_locks.setdefault(task_id, threading.Lock())


def task_lock(task_id: int) -> threading.Lock:
    """按任务的互斥锁（删除 / 修改与正在执行的运行互斥）。"""
    return _task_lock(task_id)


def task_running(task_id: int) -> bool:
    """这个任务此刻是否正在执行（面板的流式接口开流前先问一次，正在跑就直接回 409，不开一条空流）。"""
    return _task_lock(task_id).locked()


def mark_interrupted(run_id: int, reason: str = "执行线程提前结束，运行记录未收尾") -> bool:
    """把一条仍挂 running 的运行记录收尾成 interrupted（幂等）。"""
    with _state_lock:
        with db.tx() as c:
            row = c.execute("SELECT status FROM task_runs WHERE id = ?", (run_id,)).fetchone()
            if not row or row["status"] != "running":
                return False
            c.execute("UPDATE task_runs SET status = 'interrupted', finished_at = ?, log = log || ? WHERE id = ?",
                      (db.now(), f"[INTERRUPTED] {runlog.redact(reason)}\n", run_id))
            return True


def recover_interrupted_runs(reason: str = "服务重启，上次运行未收尾") -> int:
    """启动对账：进程被杀后留在 DB 里的 running 运行记录标成 interrupted（幂等）。"""
    with _state_lock:
        try:
            with db.tx() as c:
                rows = c.execute("SELECT id FROM task_runs WHERE status = 'running'").fetchall()
                if not rows:
                    return 0
                now = db.now()
                line = f"[INTERRUPTED] {runlog.redact(reason)}\n"
                c.executemany("UPDATE task_runs SET status = 'interrupted', finished_at = ?, log = log || ? WHERE id = ?",
                              [(now, line, row["id"]) for row in rows])
                return len(rows)
        except Exception:
            return 0


def _log(run_id: int, line: str) -> None:
    # F95 补：执行日志里带着适配器回的错误文字（请求地址的查询串里可能就有令牌），落库前和运行日志过同一套脱敏
    db.execute("UPDATE task_runs SET log = log || ? WHERE id = ?",
                      (f"[{config.now():%H:%M:%S}] {runlog.redact(line)}\n", run_id))


def _sync_expiries_before_check(run_id: int) -> None:
    """过期检查扫描前先自动同步一次到期积分（含 WorkBuddy 逐包）。

    带每账号 10 分钟节流与单轮逐包预算；单账号失败只记 action_records，本函数整体出错也只记日志，
    绝不阻断后面的过期检查与通知。
    """
    from . import credit_service
    try:
        res = credit_service.sync_expiries(auto=True, record_failures=True)
        failed = sum(1 for x in res.get("accounts", [])
                     if not x.get("ok") and not x.get("skipped"))
        skipped = int(res.get("skipped") or 0)
        tail = (f"，{failed} 个失败" if failed else "") + (f"，{skipped} 个节流/预算跳过" if skipped else "")
        _log(run_id, f"[INFO] 过期检查前同步到期积分：{res.get('ok_accounts', 0)} 个账号成功{tail}")
    except Exception as e:                              # noqa: BLE001 - 同步失败不影响过期检查
        _log(run_id, f"[WARN] 过期检查前同步到期积分失败（不影响过期检查）：{type(e).__name__}: {e}")


def _iso(value: datetime | None) -> str | None:
    return value.isoformat(timespec="seconds") if value else None


def _wait_text(seconds: int) -> str:
    minutes = max(1, -(-int(seconds) // 60))
    return f"{minutes // 60} 小时 {minutes % 60} 分钟" if minutes >= 120 else f"{minutes} 分钟"


# ------------------------------------------------------------------ 重试策略
def normalize_options(value) -> dict:
    """校验任务的重试策略并整理成可落库的形状；不合法时抛 ValueError。

    stagger 是每一轮补跑距上一轮的分钟数，deadline 是当天停止补跑的时刻。
    """
    value = {} if value is None else value
    if not isinstance(value, dict):
        raise ValueError("options 必须是对象")
    unknown = set(value) - {"stagger", "deadline"}
    if unknown:
        raise ValueError(f"未知的任务选项：{'、'.join(sorted(unknown))}")
    stagger = value.get("stagger", list(DEFAULT_STAGGER))
    if not isinstance(stagger, list) or not 1 <= len(stagger) <= MAX_STAGGER_STEPS:
        raise ValueError(f"stagger 要是 1–{MAX_STAGGER_STEPS} 个分钟数组成的数组")
    for minutes in stagger:
        if isinstance(minutes, bool) or not isinstance(minutes, int) or not 1 <= minutes <= 720:
            raise ValueError("stagger 里的每一项都要是 1–720 的整数（分钟）")
    deadline = value.get("deadline", DEFAULT_DEADLINE)
    if not isinstance(deadline, str) or not _CLOCK.match(deadline):
        raise ValueError('deadline 要是 "HH:MM" 形式的时间')
    return {"stagger": list(stagger), "deadline": deadline}


def public_options(task) -> dict:
    """给面板的重试策略（deadline 是 "HH:MM"）；库里存的值不合法（手工改过库）时回落到默认值。"""
    try:
        return normalize_options(db.loads(task["options_json"], None))
    except ValueError:
        return normalize_options(None)


def task_options(task) -> dict:
    """任务实际生效的重试策略，供执行时用。"""
    saved = public_options(task)
    return {"stagger": saved["stagger"], "deadline": time.fromisoformat(saved["deadline"])}


def plan_retry(options: dict, retry_after: list[int], now: datetime, step: int,
               opens_at: list[str] | None = None) -> datetime | None:
    """下一轮补跑的时间；返回 None 表示今天不再补。step 是已经补过的次数。

    每一轮距上一轮至少隔 stagger[step] 分钟；平台给了冷却时间的（Trae 的 9074 要等 55 分钟、Qoder 没到开窗时间）
    取两者里更晚的那个，免得冷却期内又去发请求。opens_at 是适配器给的"开窗绝对时间"（checkin_after）：
    同样取更晚的那个，而且它比"跑完 + retry_after"更准——进程重启后照样指得对。
    """
    stagger = options["stagger"]
    if not retry_after or step >= len(stagger):
        return None
    at = now + timedelta(seconds=max(stagger[step] * 60, max(retry_after)))
    for value in opens_at or []:
        try:
            opens = datetime.fromisoformat(str(value).replace(" ", "T"))
        except ValueError:
            continue
        if opens > at:
            at = opens
    return at if at < datetime.combine(now.date(), options["deadline"]) else None


# ------------------------------------------------------------------ 执行
def _account_ids(action: dict) -> list[int]:
    acct_id = action.get("account_id")
    if acct_id:
        return [acct_id] if cs.get_account(acct_id) else []
    platform = action.get("platform", "") or ""
    if platform in ("all", ""):
        return [r["id"] for r in db.all("SELECT id FROM accounts WHERE status = 'active' ORDER BY id")]
    return [r["id"] for r in db.all(
        "SELECT id FROM accounts WHERE platform = ? AND status = 'active' ORDER BY id", (platform,))]


# 失败分层的中文说明：日志、落库的 failure 字段、面板都取这一份，避免同一件事三种说法
LAYER_TEXT = {
    "temporary": "临时失败（按补跑阶梯再试）",
    "terminal": "终态失败（补跑不会变，已停止重试）",
    "relogin": "需重新登录（补跑不会变）",
    "manual": "需平台业务条件（补跑不会变）",
    "unknown": "未分类失败（不自动重试）",
}


def _failure_layer(unit: dict, state: str) -> str:
    """这一项属于哪一层：临时 / 终态 / 需重登 / 需平台条件 / 未分类（与 checkin_history 三段式同源）。"""
    if state == "manual":
        return "manual"
    kind = checkin_history.failure_kind(unit.get("result"), unit.get("code", ""), unit.get("detail"))
    if kind:
        return kind
    return "temporary" if state == "pending" else "unknown"


def _classify(unit: dict) -> str:
    """done（当天了结）/ pending（等补跑）/ manual（需平台业务条件）/ fail（要人处理）。"""
    if unit["result"] in runner.DONE_RESULTS:
        return "done"
    if unit["result"] == MANUAL:
        return "manual"
    return "pending" if retryable(unit["result"], unit.get("code", "")) else "fail"


def _label(unit: dict) -> str:
    return f"{runner.ACTION_NAMES[unit['action']]}·{unit['target_name']}" if unit["target"] else unit["target_name"]


def _alert_failures(units: list[dict], retry_at) -> None:
    """任务跑完后的告警：要人处理的失败当场报；还会自动补跑的，等今天不再补了仍没成才报。

    被限流、网络不通这类先不打扰，补跑成功就当没发生过。登录失效和账号受限在结果产生的地方就报了，这里不重复。
    """
    stuck: dict[int, list[dict]] = {}
    for unit in units:
        if not unit["account_id"] or unit["result"] in ("no_session", "restricted"):
            continue
        state = _classify(unit)
        if state == "fail" or (state == "pending" and retry_at is None):
            stuck.setdefault(unit["account_id"], []).append(unit)
    for group in stuck.values():
        first = group[0]
        notifier.failed_event({"id": first["account_id"], "alias": first["alias"], "platform": first["platform"]},
                              [(_label(u), u["message"]) for u in group], result=first["result"],
                              exhausted=retry_at is None and any(_classify(u) == "pending" for u in group))


def _log_unit(run_id: int, unit: dict, kind: str) -> None:
    if unit.get("skipped"):
        # 当天已有结论、这次没再跑：积分是早先那次拿到的，这里不再写，免得看成又拿了一遍
        mark, gained = "SKIP", ""
    else:
        gained = f"（+{unit['gained_points']}）" if unit["gained_points"] > 0 else ""
        # dry_run 和"只查不做但查到了可做的事"都记 DRY：这一项没有真的执行
        dry = unit["result"] == "dry_run" or (unit["result"] == "already" and unit.get("detail", {}).get("actionable"))
        mark = "DRY" if dry else {"done": "OK", "pending": "WAIT", "manual": "MANUAL", "fail": "FAIL"}[kind]
    wait = ""
    if kind == "pending":
        wait = f"，{_wait_text(unit['retry_after'])}后可再试" if unit["retry_after"] else ""
        if unit.get("checkin_after"):                    # F14：平台给了开窗时刻，日志里写几点补
            wait += f"，{str(unit['checkin_after'])[11:16]} 开窗后补跑"
    # 不是成功的那几项：把「属于哪一层 + 结果码」直接写进日志行——下次失败不用再翻记录去猜分层。
    # 耗时只进 unit（results_json / 执行记录），不进日志文本：日志要保持两次运行可比（流式与同步同一口径）
    layer = ""
    if not unit.get("skipped") and kind in ("pending", "manual", "fail"):
        name = _failure_layer(unit, kind)
        code = str(unit.get("code") or "")
        layer = f"，{LAYER_TEXT[name]}" + (f"（码 {code}）" if code else "")
    _log(run_id, f"[{mark}] {unit['alias']}/{unit['platform']} {_label(unit)}: {unit['message']}{gained}{wait}{layer}")


# ------------------------------------------------------------------ 实时进度（流式接口用）
GLOBAL_ALIAS = "全部账号"     # 过期检查这类不针对单个账号的项，在进度里占一行
CHECKIN_ACTIONS = ("checkin", "reconcile")   # 签到这一类：七态里 ok 叫「已签」，其余动作成了叫「已完成」


def _name(action: str) -> str:
    return runner.ACTION_NAMES.get(action, action)


def _plan(task, retry_run: bool) -> list[dict]:
    """流式进度的预估队列：按任务的动作顺序列出将要执行的项（只读，不发任何请求）。

    成长中心一个账号会出多条子项，这里先按 1 项估，结果出来后以实际为准；
    账号在执行中途失效（被标成 expired）时后面的动作不再轮到它，预估里多出来的行由面板标成「未执行」。
    每项带 index（第几个动作）：执行时才冒出来的行（未知动作、无匹配账号）靠它插回原来的位置。
    """
    queue = []
    for index, action in enumerate(db.loads(task["adapter_actions"], [])):
        act = action.get("action", "checkin")
        if act == "expire_check":
            if not retry_run:
                queue.append({"key": f"{index}:global", "index": index, "id": None, "alias": GLOBAL_ALIAS,
                              "platform": "", "action": act, "action_name": _name(act)})
            continue
        if act not in runner.ACCOUNT_ACTIONS:
            continue            # 执行时会报一条失败，到时再出这一行
        for account_id in _account_ids(action):
            account = cs.get_account(account_id)
            queue.append({"key": f"{index}:{account_id}", "index": index, "id": account_id,
                          "alias": account["alias"] if account else "", "platform": account["platform"] if account else "",
                          "action": act, "action_name": _name(act)})
    return queue


def _running_event(index: int, account_id: int, action: str) -> dict:
    account = cs.get_account(account_id)
    return {"type": "running", "key": f"{index}:{account_id}", "index": index, "id": account_id,
            "alias": account["alias"] if account else "", "platform": account["platform"] if account else "",
            "action": action, "action_name": _name(action)}


def _unit_event(unit: dict, index: int, number: int, units: int = 1) -> dict:
    """一条动作结果 → result 事件。字段和落进执行日志的 unit 同口径，不带 detail（只抽出面板要用的 actionable）。

    state / state_kind / state_text / retry_at 是 F13 的七态，和账号页徽标、批量签到弹窗同一套文字
    （限流 N 分钟、待确认（N 分钟后复核）、未开窗 N 分钟，retry_at 是到点时间）；
    outcome 是任务这一层的结论（done 当天了结 / pending 等补跑 / fail 要人处理），ok = outcome 是 done。
    units 是这个账号 × 这个动作一共出了几条结果：大于 1（成长中心子项）时面板把每条各画一行。

    当天已有结论的签到（runner._checkin 合并的是签到记录的形状）没有 retry_after / checkin_after / code，
    这里一律按缺省值补，和 _log_unit 只在待补跑时才读它们一个道理。
    """
    outcome = _classify(unit)
    state = result_state.describe(
        unit["result"], unit.get("code") or "", unit.get("retry_after") or 0,
        checkin_after=unit.get("checkin_after") or "",
        done_text="已签" if unit["action"] in CHECKIN_ACTIONS else "已完成")
    return {"type": "result", "key": f"{index}:{unit['account_id']}", "unit": number, "units": units, "index": index,
            "id": unit["account_id"], "alias": unit["alias"], "platform": unit["platform"],
            "action": unit["action"], "action_name": _name(unit["action"]),
            "target": unit["target"], "target_name": unit["target_name"],
            "state": state["state"], "state_kind": state["kind"], "state_text": state["text"],
            "retry_at": state["retry_at"],
            "outcome": outcome, "result": unit["result"], "code": unit.get("code") or "", "ok": outcome == "done",
            "gained_points": unit["gained_points"], "message": unit["message"],
            "skipped": bool(unit.get("skipped")), "attempts": unit.get("attempts") or 1,
            "actionable": bool((unit.get("detail") or {}).get("actionable"))}


def _start_event(task, kind: str, step: int, run_id: int, retry_run: bool) -> dict:
    queue = _plan(task, retry_run)
    return {"type": "start", "task_id": task["id"], "name": task["name"], "kind": kind, "step": step,
            "run_id": run_id, "total": len(queue), "queue": queue}


def _step_event(index: int, key: str, action: str, message: str, *, alias: str = "", platform: str = "",
                ok: bool = False) -> dict:
    """不针对单个账号的项（过期检查、未知动作、无匹配账号）的 result 事件；字段和 _unit_event 对齐。"""
    text = "已完成" if ok else "失败"
    return {"type": "result", "key": key, "unit": 0, "units": 1, "index": index, "id": None, "alias": alias,
            "platform": platform, "action": action, "action_name": _name(action), "target": "",
            "target_name": _name(action),
            "state": "ok" if ok else "failed", "state_kind": "ok" if ok else "failed", "state_text": text,
            "retry_at": None,
            "outcome": "done" if ok else "fail", "result": "ok" if ok else "failed", "code": "", "ok": ok,
            "gained_points": 0, "message": message, "skipped": False, "attempts": 1, "actionable": False}


def _emitter(progress):
    """把进度回调包一层（不传回调返回 None）。进度是附带品：拼事件 / 送事件出了错只记一条运行日志，
    任务照常执行；TaskAborted 例外——那是客户端断开，照常往上抛。"""
    if not progress:
        return None

    def emit(make_event):
        try:
            progress(make_event() if callable(make_event) else make_event)
        except TaskAborted:
            raise
        except Exception:
            runlog.exception("task", "任务的进度事件出错；任务照常执行")

    def check():
        """不产生事件，只问一句"客户端还在吗"：断开了就抛 TaskAborted（流式接口那一层认这种事件）。"""
        emit({"type": "check"})

    emit.check = check
    return emit


def run_task(task_id: int, kind: str = "schedule", step: int = 0, wait: bool = False, progress=None) -> dict:
    """执行一个任务的全部动作，返回这次运行的汇总。

    kind 是 schedule（定时 / 手动）或 retry（补跑）；step 是这是第几次补跑。
    同一个任务不并发跑：wait=True 时等上一个结束（调度作业用），否则抛 TaskBusy（面板的"立即运行"）。
    progress 是可选的进度回调（流式接口用，见 _run）；定时 / 补跑 / 同步接口都不传。
    """
    task = db.one("SELECT * FROM tasks WHERE id = ?", (task_id,))
    if not task:
        raise LookupError(f"任务不存在: {task_id}")
    lock = _task_lock(task_id)
    if not lock.acquire(wait):
        raise TaskBusy(task_id)
    # 同一任务同一时刻只允许一个进程执行（进程内锁 + 跨进程文件锁两层）
    file_lock = _try_acquire_file_lock(_task_file_lock_path(task_id))
    if file_lock is None:
        lock.release()
        raise TaskBusy(task_id)
    try:
        # 后台调度线程没有请求上下文；按任务自己的 owner 执行，避免跨用户操作账号、
        # 也避免记录落到 owner_id=0 让用户看不到。
        with db.owner_scope(int(task["owner_id"] or 0)):
            # 这一轮算进「正在跑的后台作业」：切号拿到互斥锁后会等它自然结束，而不是打断它（switcher.mutex）
            with switch_mutex.job_round():
                return _run(task, kind, step, progress)
    finally:
        _release_file_lock(file_lock)
        lock.release()


def _run(task, kind: str, step: int, progress=None) -> dict:
    """执行一个任务的全部动作。progress 是可选的进度回调：正要开始一项时收到 running 事件，
    每出一条结果收到 result 事件（字段见 _unit_event），之前先有一条 start（预估队列）。
    不传时和原来完全一样。

    回调只会在 running 事件上抛 TaskAborted（客户端断开了）：那一项不再执行，已出结果的项照常留着，
    运行记录按已执行的部分收尾——不会一直挂在「运行中」，任务的锁也照常释放。
    """
    task_id = task["id"]
    options = task_options(task)
    stagger = options["stagger"]
    retry_run = kind == "retry"
    run_id = db.insert("task_runs", {"task_id": task_id, "status": "running", "kind": kind, "step": step,
                                     "log": "", "results_json": "[]", "started_at": db.now()})
    head = f"第 {step}/{len(stagger)} 次补跑" if retry_run else "开始任务"
    _log(run_id, f"{head}: {task['name']}")
    units: list[dict] = []
    ok = failed = total = skipped = manual = 0
    # 整轮级失败（不产生 unit 的那种）：过期检查的通知没发出去、未知动作、动作找不到账号。
    # 它们没有单元可归，但这一轮确实没成，结论里必须算进来（见下面的三态收尾）。
    blocking = 0
    aborted = False
    emit = _emitter(progress)      # 不传回调时是 None：下面每处进度都跳过，和原来完全一样
    try:
        if emit:
            emit(lambda: _start_event(task, kind, step, run_id, retry_run))

        for index, action in enumerate(db.loads(task["adapter_actions"], [])):
            act = action.get("action", "checkin")
            if act == "expire_check":
                if retry_run:
                    continue        # 过期检查对全部账号生效，首次运行已经查过
                row_key = f"{index}:global"
                if emit:
                    emit(lambda: {"type": "running", "key": row_key, "index": index, "id": None,
                                  "alias": GLOBAL_ALIAS, "platform": "", "action": act, "action_name": _name(act)})
                total += 1
                _sync_expiries_before_check(run_id)
                r = cs.check_expiries(do_notify=True)
                broken = [f"{channel}：{res['message']}" for channel, res in r["channels"].items()
                          if res["status"] == "failed"]
                if broken:
                    failed += 1
                    blocking += 1
                    message = "通知没发出去 " + "；".join(broken)
                    _log(run_id, f"[FAIL] 过期检查: {message}")
                else:
                    ok += 1
                    cred = f" 凭证{len(r['cred_expiring'])}" if r["cred_expiring"] else ""
                    message = f"紧急{len(r['critical'])} 预警{len(r['warn'])}{cred}"
                    _log(run_id, f"[OK] 过期检查: {message}")
                if emit:
                    emit(lambda: _step_event(index, row_key, act, message, alias=GLOBAL_ALIAS, ok=not broken))
                continue

            if act not in runner.ACCOUNT_ACTIONS:
                message = f"未知动作：{act}"
                if emit:
                    emit(lambda: _step_event(index, f"{index}:-", act, message))
                _log(run_id, f"[FAIL] {message}")
                failed += 1
                blocking += 1
                total += 1
                continue
            account_ids = _account_ids(action)
            if not account_ids:
                message = f"无匹配账号: platform={action.get('platform', '')} account_id={action.get('account_id')}"
                if emit:
                    emit(lambda: _step_event(index, f"{index}:-", act, message, platform=action.get("platform", "")))
                _log(run_id, f"[FAIL] {message}")
                failed += 1
                blocking += 1
                total += 1
                continue

            for account_index, account_id in enumerate(account_ids):
                if emit:                          # 先报"开始"再错峰等待：面板上看得出轮到它了
                    emit(lambda: _running_event(index, account_id, act))
                if act in ("checkin", "reconcile"):
                    cs.jitter(account_index, len(account_ids))
                    if emit:                      # 等待期间客户端断开的：这一项还没开始，不再执行
                        emit.check()
                clock = _monotonic()
                try:
                    results = runner.run_action(account_id, act, action.get("options"), only_pending=retry_run)
                except Exception as e:  # 单个账号出错不影响其余账号；错误原样留给日志
                    account = cs.get_account(account_id) or {}
                    results = [{"account_id": account_id, "alias": account["alias"] if account else "",
                                "platform": account["platform"] if account else "", "action": act, "target": "",
                                "target_name": runner.ACTION_NAMES[act], "result": "failed", "code": "exception",
                                "gained_points": 0, "writes": 0, "attempts": 1, "retry_after": 0,
                                "message": f"{type(e).__name__}: {e}", "skipped": False, "detail": {}}]
                elapsed_ms = int((_monotonic() - clock) * 1000)   # 这个账号 × 这个动作这一轮的实际耗时
                for number, unit in enumerate(results):
                    units.append(unit)
                    state = _classify(unit)
                    if state in ("pending", "manual", "fail") and not unit.get("skipped"):
                        # 失败分层 + 结果码 + 耗时跟着 unit 一起落库：面板、日志、执行记录读到的都是同一份
                        layer = _failure_layer(unit, state)
                        unit["elapsed_ms"] = elapsed_ms
                        unit["failure"] = {"kind": layer, "label": LAYER_TEXT[layer],
                                           "code": unit.get("code") or "", "retryable": state == "pending"}
                    if unit.get("skipped"):
                        skipped += 1
                        if retry_run:
                            continue        # 补跑只汇报这次真正又跑了一遍的
                    total += 1
                    if state == "done":
                        ok += 1
                    elif state == "manual":
                        manual += 1
                    else:
                        failed += 1
                    _log_unit(run_id, unit, state)
                    if emit:
                        emit(lambda: _unit_event(unit, index, number, len(results)))
    except TaskAborted:
        aborted = True
        _log(run_id, f"[ABORT] 客户端断开连接，任务中止：已执行 {total} 项，后面的没有执行")
    except Exception as e:               # 非预期异常：先把运行记录收尾成 failed，绝不留永久 running
        _log(run_id, f"[ERROR] 运行异常中止：{type(e).__name__}: {e}")
        _write_back(run_id, task_id, "failed", runlog.redact_deep(units), None, step)
        raise

    # 补跑排在哪一轮先算出来：整轮结论要用到它——「还有补跑机会」与「阶梯用完 / 过了截止」是两件事
    pending = [unit["retry_after"] for unit in units if _classify(unit) == "pending"]
    opens_at = [unit["checkin_after"] for unit in units
                if _classify(unit) == "pending" and unit.get("checkin_after")]
    retry_at = plan_retry(options, pending, config.now(), step, opens_at)

    # 整轮结论按三态口径落库（定义原文见 result_state 的「三态口径」注释块）：
    #   settled  真失败且今天不会再自动有机会（不可重试的终态错误，或可重试但阶梯用完 / 过了截止）
    #   real     真失败但下一轮还排得上队——这一轮不算失败，等补跑
    #   partial  需平台业务条件 / 需人工 / 无活动：不是「自动化没干成」，也不算失败
    # 只有 settled 把整轮落成 failed。2026-12-28 之前只要 ok>0 就一律记 partial，真失败被「部分成功」
    # 吞掉，于是出现「部分成功 + 连续失败 0 次」并排——那正是这次要修的自相矛盾。
    # 跳过的项也一起算：它们要么是「当天早有结论」，要么是「账号已终态（受限 / 已标失效）」——
    # 这两种的结论仍然是这一轮的结果，和下面 ok / failed 计数（同样不排除 skipped）保持同一份账。
    real = [unit for unit in units if result_state.is_failure(unit.get("result"), unit.get("code") or "")]
    settled = [unit for unit in real if _classify(unit) == "fail" or retry_at is None]
    partial = [unit for unit in units
               if result_state.outcome_of(unit.get("result"), unit.get("code") or "") == result_state.OUTCOME_PARTIAL]
    if aborted:                  # 中止的运行不算"全部完成"：跑了并有成功的记部分完成，否则记未完成
        status = "partial" if ok else "failed"
    elif settled:
        status = "failed"
    elif real or blocking:       # 还有补跑机会 / 只有整轮级失败：有成功项就记部分完成，别一刀切成失败
        status = "partial" if ok else "failed"
    elif partial:
        # 自动化能做的都做了，剩下的是要平台业务条件（真实付费 / 被邀请人行为）或本人重新登录才能完成的项：
        # 记「部分完成」而不是失败——它不是自动化没干成，也不该把补跑阶梯和「需要关注」拖起来
        status = "partial"
    else:
        status = "success"
    tail = f"（另有 {skipped} 项当天已有结论，未重复执行）" if skipped else ""
    manual_tail = f"，需平台条件 {manual} 项（不补跑）" if manual else ""
    # 需人工的项（登录失效 / 凭据要重导）也不算失败：单列一句，别和「需平台条件」混在一起看
    needs_you = [unit for unit in partial if str(unit.get("result") or "") not in result_state.NO_ACTIVITY_RESULTS]
    human_tail = f"，需你处理 {len(needs_you) - manual} 项（不补跑）" if len(needs_you) > manual else ""
    _log(run_id, f"完成: 成功{ok} 失败{failed} 共{total}{manual_tail}{human_tail}{tail}" + ("（已中止）" if aborted else ""))
    # 运行日志里留一行摘要：后台跑的任务在「运行日志」页看得到它什么时候跑过、结果如何（明细仍在执行日志里）
    summary = f"任务「{task['name']}」{'第 ' + str(step) + ' 次补跑' if retry_run else '定时 / 手动运行'}：成功{ok} 失败{failed} 共{total}{manual_tail}{human_tail}{tail}"
    if aborted:
        summary += "，已中止（客户端断开连接）"
    (runlog.warn if failed else runlog.info)("task", summary)
    if pending:
        if retry_at:
            _log(run_id, f"待补跑 {len(pending)} 项：{retry_at:%H:%M} 做第 {step + 1}/{len(stagger)} 次补跑")
        elif step < len(stagger):
            _log(run_id, f"还有 {len(pending)} 项没完成，已过补跑截止时间 {options['deadline']:%H:%M}，今天不再补跑")
        else:
            _log(run_id, f"还有 {len(pending)} 项没完成，补跑次数已用完")
    # F95 补：这次运行的全部结果要整包落进 results_json（任务接口与执行日志 CSV 都读它）。单条记录自己的
    # detail_json 在 runner._save 里已经脱敏，这里是内存里那份完整 unit——detail 里的平台明细和单个账号
    # 出错时兜底那条 message（异常原文）都还没过，落库前统一脱敏。
    units = runlog.redact_deep(units)
    _write_back(run_id, task_id, status, units, retry_at, step)
    scheduler.schedule_retry(task_id, retry_at)
    _alert_failures(units, retry_at)

    out = {"task_id": task_id, "status": status, "ok": ok, "failed": failed, "total": total, "pending": len(pending),
           "skipped": skipped, "kind": kind, "step": step, "retry_at": _iso(retry_at), "results": units,
           "log": db.one("SELECT log FROM task_runs WHERE id = ?", (run_id,))["log"], "run_id": run_id}
    if aborted:                  # 只有流式执行被打断过才带这个键；同步接口的返回和原来一样
        out["aborted"] = True
    return out


def _write_back(run_id: int, task_id: int, status: str, units, retry_at, step: int) -> None:
    """运行收尾回写（与 scheduler.reload 共用状态锁；锁内做 DB 写，避免与 next_run 重算交错）。"""
    with _state_lock:
        _write_back_locked(run_id, task_id, status, units, retry_at, step)


def _next_run_after_run(task_id: int) -> tuple[bool, str | None]:
    """运行收尾该回写的 tasks.next_run：(要不要写, 值)。

    任务表里的 next_run 是调度器排期的影子：定时触发后 APScheduler 已经把作业滚到下一次，
    收尾不回写任务表就会停在旧时间，面板「下次运行」与作业总览对不上。这里读同一个作业的真实
    next_run_time 回写，来源与 scheduler.reload 一致。
    调度器没在运行（命令行单跑、不起调度器的测试）时返回 (False, None)：不写，保留库里原值，
    免得把 reload 排好的时间清空。
    """
    if not scheduler.running():
        return False, None
    try:
        job = scheduler.sched.get_job(f"task_{task_id}")
    except Exception:                     # 调度器正在关停 / 作业存储不可用：这一次不动任务表
        return False, None
    when = job_next_run(job)
    # 与 scheduler.reload 同一格式：本机 naive ISO（调度器给的是带时区的，任务表历来不带）
    return True, when.replace(tzinfo=None).isoformat() if when is not None else None


def _write_back_locked(run_id: int, task_id: int, status: str, units, retry_at, step: int) -> None:
    write_next_run, next_run = _next_run_after_run(task_id)
    with db.tx() as c:
        c.execute("UPDATE task_runs SET status = ?, finished_at = ?, results_json = ?, retry_at = ? WHERE id = ?",
                  (status, db.now(), json.dumps(units, ensure_ascii=False), _iso(retry_at), run_id))
        if write_next_run:
            c.execute("UPDATE tasks SET last_run = ?, retry_at = ?, retry_step = ?, next_run = ? WHERE id = ?",
                      (db.now(), _iso(retry_at), step + 1 if retry_at else 0, next_run, task_id))
        else:
            c.execute("UPDATE tasks SET last_run = ?, retry_at = ?, retry_step = ? WHERE id = ?",
                      (db.now(), _iso(retry_at), step + 1 if retry_at else 0, task_id))


def validate_cron(cron: str) -> CronTrigger:
    if not isinstance(cron, str):
        raise ValueError(f"cron 表达式无效: {cron!r}（必须是字符串）")
    try:
        return CronTrigger.from_crontab(cron, timezone=config.TIMEZONE)
    except (ValueError, TypeError) as e:
        raise ValueError(f"cron 表达式无效: {cron}（{e}）") from None


def missed_tasks(now: datetime | None = None) -> list[int]:
    """今天已过调度时间、但之后没有运行过的任务（休眠 / 关机 / 晚于调度时间才安装）。

    now 可注入以便测试；只认当天的调度时间点，且不超过 MISFIRE_GRACE。
    """
    now = now or config.now()
    due = []
    for task in db.all("SELECT id, cron, last_run FROM tasks WHERE enabled = 1"):
        try:
            trigger = validate_cron(task["cron"])
        except ValueError:
            continue
        # 扫描起点 = now - 宽限期（而不是当天 0 点）：23:00 的任务次日 00:30 才开机，仍在宽限期内，应补
        start = now - timedelta(seconds=MISFIRE_GRACE)
        fired = trigger.get_next_fire_time(
            None, start.replace(tzinfo=trigger.timezone))
        while fired is not None and fired.replace(tzinfo=None) <= now:
            local_fired = fired.replace(tzinfo=None)
            ran_after = False
            if task["last_run"] is not None:
                try:                                    # 脏 last_run 当作没跑过，照常补跑，不阻断启动
                    ran_after = datetime.fromisoformat(str(task["last_run"]).replace("T", " ")) >= local_fired
                except (TypeError, ValueError):
                    ran_after = False
            if not ran_after and (now - local_fired).total_seconds() <= MISFIRE_GRACE:
                due.append(task["id"])
                break
            fired = trigger.get_next_fire_time(fired, fired + timedelta(seconds=1))
    return due


class Scheduler:
    def __init__(self):
        self.sched = BackgroundScheduler(timezone=config.TIMEZONE)
        self._running = False
        self._shut_down = False
        self._leader_handle = None

    def _try_become_leader(self) -> bool:
        """跨进程主实例选举：拿到 .scheduler-leader.lock 的进程才执行定时 / 补跑触发。

        非主实例照常 start / reload（面板能查到完整作业清单），只是触发时跳过；
        主实例退出后锁自动释放，下一次触发由最先抢到的进程接管。
        """
        if self._leader_handle is not None:
            return True
        handle = _try_acquire_file_lock(_scheduler_leader_lock_path())
        if handle is None:
            return False
        self._leader_handle = handle
        return True

    def _release_leader_lock(self) -> None:
        handle, self._leader_handle = self._leader_handle, None
        _release_file_lock(handle)

    def start(self):
        with _state_lock:
            if self._running:
                return
            # APScheduler 3.11 起 shut down 过的调度器不能再 add_job / reload（SchedulerNotRunningError）。
            # stop 后重新 start（测试里每个 TestClient 一个生命周期、桌面端重开窗口）时换一个新实例。
            if self._shut_down:
                self.sched = BackgroundScheduler(timezone=config.TIMEZONE)
                self._shut_down = False
            recover_interrupted_runs()
            self.sched.start()
            self._running = True
        self._try_become_leader()

    def shutdown(self):
        with _state_lock:
            if self._running:
                self.sched.shutdown(wait=False)
                self._running = False
                self._shut_down = True
        self._release_leader_lock()

    def running(self) -> bool:
        """调度器是否已启动（加锁只读；接口层不再触碰 _running）。"""
        with _state_lock:
            return bool(self._running)

    def snapshot(self) -> dict:
        """同一时刻的作业清单 + 运行状态：锁内拷贝成普通 dict / list，序列化在锁外做。"""
        with _state_lock:
            return {"jobs": self._jobs_locked(), "running": bool(self._running)}

    def panel_snapshot(self) -> dict:
        """给面板 /api/tasks/jobs/now 的作业清单 + 运行状态。

        作业过滤（内部一次性触发 / 别人的任务作业）只有一份口径，见 _visible_jobs_locked：
        调度器是全局的（见 reload），普通用户只看得到自己的任务作业和系统作业。
        """
        with _state_lock:
            return {"jobs": self._jobs_locked(), "running": bool(self._running)}

    def reload(self):
        """从数据库重建全部启用任务的 cron 作业和待执行的补跑，并回写下次运行时间。

        这是全局调度器，必须看到所有 owner 的任务：用户请求里改完任务调用它时，
        外层还带着该用户的 owner 作用域，这里显式切回无作用域，避免把别人的作业删掉。
        与执行线程收尾回写共用状态锁：两边不会互相覆盖 next_run / last_run / retry_at。
        """
        with _state_lock:
            # 关停后仍有接口会触发 reload（设置改动、测试里独立起停的 TestClient）。APScheduler 3.11
            # 不允许对已 shut down 的调度器增删作业，先重建一个再 reload；正常运行路径下 start() 是空操作。
            if self._shut_down:
                self.start()
            with db.owner_scope(None):
                self._reload_locked()

    def _reload_locked(self):
        self.sched.remove_all_jobs()
        for task in db.all("SELECT id, cron, enabled, retry_at, retry_step FROM tasks ORDER BY id"):
            next_run, retry_at = None, None
            if task["enabled"]:
                try:
                    job = self.sched.add_job(
                        self._job, validate_cron(task["cron"]), args=[task["id"]],
                        id=f"task_{task['id']}", replace_existing=True,
                        misfire_grace_time=MISFIRE_GRACE, coalesce=True)
                    next_run = job_next_run(job).replace(tzinfo=None).isoformat() if job_next_run(job) else None
                except (ValueError, TypeError):
                    next_run = None
                except Exception:
                    # 单条脏任务（库被手工改坏等）不能打断整轮重载：跳过它，其余任务照常排期
                    next_run = None
                    runlog.exception("scheduler", f"任务 {task['id']} 排期失败，跳过")
                try:
                    retry_at = self._restore_retry(task)
                except Exception:
                    retry_at = None
                    runlog.exception("scheduler", f"任务 {task['id']} 补跑恢复失败，跳过")
            changes = {"next_run": next_run}
            if retry_at != task["retry_at"]:
                # 只在补跑确实作废时清掉它：正在运行的任务可能刚写上新的补跑时间，不能被这里盖掉
                changes["retry_at"] = retry_at
            db.update("tasks", task["id"], changes)
        # 安卓端：后台作业的时间点要跟着新的调度时间走（桌面端无此钩子，静默跳过）
        device.reschedule()
        self._restore_report()
        self._restore_auto_backup()
        self._restore_backup_drill()
        self._restore_cred_weekly()
        self._restore_daily_digest()
        self._restore_gateway_probe()
        self._restore_notify_retry()
        self._restore_credential_patrol()
        self._restore_credential_watch()

    def _restore_credential_patrol(self):
        """F16：每 N 小时（默认 6，0 = 关闭）巡视一遍凭据，续期令牌满 15 天的主动续一次。

        常驻作业，间隔从设置里读；改设置后 reload() 会按新间隔重挂。
        """
        hours = int(settings.get("credential_patrol_hours") or 0)
        if hours <= 0:
            return None
        job = self.sched.add_job(self._credential_patrol_job, "interval", hours=hours, id="cred_patrol",
                                 replace_existing=True, coalesce=True,
                                 next_run_time=config.now() + timedelta(minutes=2))
        return job_next_run(job).replace(tzinfo=None).isoformat() if job_next_run(job) else None

    @staticmethod
    @job_overview.track("cred_patrol")
    def _credential_patrol_job():
        # 切号进行中：这一轮不启动——巡视会给客户端续期令牌、回写授权文件，和切号改的是同一批文件。
        # 不顺延：它按间隔跑，下一轮照常；正在跑的那一轮不打断（见 switcher.mutex）。
        if switch_mutex.suspended():
            runlog.info("scheduler", "切号互斥：凭据巡视 因切号而跳过本轮（等下一轮）")
            job_overview.note_skip("切号进行中，本轮跳过")     # 让作业总览记「跳过」，不是「跑成功」
            return
        with switch_mutex.job_round():
            Scheduler._credential_patrol_round()

    @staticmethod
    def _credential_patrol_round():
        try:
            with db.owner_scope(None):          # 全局巡视：多用户下所有账号都该保持令牌年轻
                out = credential_service.patrol(int(settings.get("credential_renew_age_days") or 15))
        except Exception:
            runlog.exception("scheduler", "凭据巡视出错；不打断调度线程，下一轮再试")
            return
        if out["checked"]:
            tail = f"成功 {out['renewed']}，失败 {out['failed']}" if out["failed"] else f"全部续期成功（{out['renewed']}）"
            (runlog.warn if out["failed"] else runlog.info)(
                "credential", f"凭据巡视：{out['checked']} 个账号的续期令牌到龄，{tail}")
        try:                                   # F125：登录态体检（待重登 / 续期令牌快过期）；没事就不写日志
            check = credential_service.audit()
        except Exception:
            return
        if check["reauth"] or check["renew_soon"]:
            (runlog.warn if (check["reauth"] or check["urgent"]) else runlog.info)(
                "credential", f"登录态体检：待重登 {check['reauth']} 个，续期令牌 {check['window_days']} 天内到期 "
                              f"{check['renew_soon']} 个（其中 {check['urgent']} 个 3 天内）")

    # 凭据到期前瞻每日只读巡检：默认 07:30（在 08:00 全平台签到前先报一次），
    # 只看不续；只有 AICTRL_CREDENTIAL_WATCH_AUTO_RENEW=1 显式开启才续期。
    CREDENTIAL_WATCH_CRON = "30 7 * * *"

    def _restore_credential_watch(self) -> str | None:
        """凭据到期前瞻（credential_watch）的每日常驻作业：只读盘点 + 告警，默认不续期。

        与 cred_patrol（按令牌年龄主动续期）分开：本作业只调 credential_watch.run，
        auto_renew 由环境变量 AICTRL_CREDENTIAL_WATCH_AUTO_RENEW 严格等于 "1" 才打开；
        不写用户任务表、不参与补跑阶梯，对所有 owner 的账号只读盘点一遍。
        """
        raw = os.environ.get("AICTRL_CREDENTIAL_WATCH_CRON", self.CREDENTIAL_WATCH_CRON).strip()
        if raw.lower() in ("off", "0", "disabled"):
            return None
        try:
            trigger = validate_cron(raw or self.CREDENTIAL_WATCH_CRON)
        except ValueError:
            trigger = validate_cron(self.CREDENTIAL_WATCH_CRON)
        try:
            job = self.sched.add_job(self._credential_watch_job, trigger, id="credential_watch",
                                     replace_existing=True, misfire_grace_time=MISFIRE_GRACE, coalesce=True)
        except Exception:
            runlog.exception("scheduler", "凭据到期前瞻作业排期失败，跳过")
            return None
        return job_next_run(job).replace(tzinfo=None).isoformat() if job_next_run(job) else None

    @staticmethod
    def _credential_watch_auto_renew() -> bool:
        """只有显式设置 AICTRL_CREDENTIAL_WATCH_AUTO_RENEW=1 才开启续期（"true" 不算，防误开）。"""
        return os.environ.get("AICTRL_CREDENTIAL_WATCH_AUTO_RENEW", "").strip() == "1"

    @staticmethod
    @job_overview.track("credential_watch")
    def _credential_watch_job(deferred: int = 0):
        """每日凭据到期前瞻：只读盘点 + 通知（dedup_key 去重）；显式开启时才会续期。

        任何异常都只记日志，不向调度线程抛出，避免拖垮其它作业。
        切号进行中这一轮不启动；它一天只跑一次、跳过就没了，所以顺延到切号结束后补跑
        （deferred = 已顺延几次，有上限，见 _skip_for_switch）。
        """
        if switch_mutex.suspended():
            scheduler._skip_for_switch("凭据到期前瞻", scheduler._credential_watch_job, (deferred + 1,),
                                       "credential_watch_resume", deferred)
            job_overview.note_skip("切号进行中，本轮顺延")
            return None
        with switch_mutex.job_round():
            return Scheduler._credential_watch_round()

    @staticmethod
    def _credential_watch_round():
        auto_renew = Scheduler._credential_watch_auto_renew()
        try:
            from . import credential_watch
            with db.owner_scope(None):
                out = credential_watch.run(auto_renew=auto_renew, notify=True)
            summary = out.get("summary") or {}
            notify = out.get("notify_result") or {}
            mode = "自动续期" if auto_renew else "只读"
            tail = ""
            if auto_renew:
                tail = (f"，续期尝试 {summary.get('renew_attempted', 0)} / 成功 {summary.get('renewed', 0)}"
                        f" / 失败 {summary.get('renew_failed', 0)} / 退避跳过 {summary.get('renew_deferred', 0)}")
            # 告警没发出去这件事本身要写在汇总里：2026-12-27 两条 channel=none/skipped、16 条 failed，
            # 这一行当时只写了「通知 0 条」，等于没发却没人知道
            if notify.get("attempted") and not notify.get("delivered"):
                tail += f"；没发出去 {len(notify.get('undelivered') or []) or notify.get('failed', 0)} 条（{notify.get('problem') or '原因未知'}）"
            elif notify.get("channel_ready") is False:
                tail += "；没有配置通知渠道，之后的告警发不出去"
            stale = summary.get("liveness_stale", 0)
            if stale:
                tail += f"；其中 {stale} 个连续多日没有一次成功鉴权（疑似已被服务端吊销）"
            # 顺带做的 ZCode provider 对齐检查：错位与「无法判定」都写进汇总；告警没发出去也要在这里明说
            align = out.get("provider_alignment") or {}
            if align.get("state") == "misaligned":
                tail += (f"；ZCode provider 错位（{align.get('family')}：应为 {align.get('expected')}，"
                         f"实际 {align.get('actual')}）")
                alert = align.get("alert")
                if alert:
                    tail += "，告警已送达" if alert.get("delivered") else "，告警未送达"
            elif align.get("state") == "no_quota":
                tail += f"；ZCode provider {align.get('note')}"
            level = (runlog.warn if (summary.get("expired") or summary.get("expiring_soon")
                                     or notify.get("channel_ready") is False
                                     or align.get("state") in ("misaligned", "no_quota")) else runlog.info)
            level("credential",
                  f"凭据到期前瞻（{mode}）：共 {summary.get('total', 0)} 个账号，已失效 {summary.get('expired', 0)}，"
                  f"即将到期 {summary.get('expiring_soon', 0)}，正常 {summary.get('ok', 0)}；"
                  f"通知 {notify.get('sent', 0)} 条（去重 {notify.get('deduped', 0)}）{tail}")
            try:
                from . import auth
                auth.audit("credential.watch", json.dumps({
                    "auto_renew": auto_renew, "mode": out.get("mode", "readonly"),
                    "total": summary.get("total", 0), "expired": summary.get("expired", 0),
                    "expiring_soon": summary.get("expiring_soon", 0), "ok": summary.get("ok", 0),
                    "notify": notify, "threshold_hours": out.get("threshold_hours"),
                    "provider_alignment": {
                        "state": align.get("state"), "family": align.get("family"),
                        "expected": align.get("expected"), "actual": align.get("actual"),
                        "alert": {key: (align.get("alert") or {}).get(key)
                                  for key in ("kind", "status", "delivered", "dedup_key")},
                    },
                }, ensure_ascii=False))
            except Exception:
                pass
        except Exception:
            runlog.exception("scheduler", "凭据到期前瞻巡检出错；不打断调度线程，下一轮再试")
            return None
        return None

    def _restore_notify_retry(self) -> str | None:
        """F24：通知瞬时失败的 5 分钟后自动重发，由这个常驻作业按表里排好的 retry_at 执行。"""
        self.sched.add_job(self._notify_retry_job, "interval", minutes=5, id="notify_retry",
                           replace_existing=True, coalesce=True,
                           next_run_time=config.now() + timedelta(seconds=60))
        return None

    @staticmethod
    @job_overview.track("notify_retry")
    def _notify_retry_job():
        try:
            notifier.retry_due()
        except Exception:
            runlog.exception("scheduler", "通知自动重发出错；不打断调度线程，下一轮再试")

    def _restore_gateway_probe(self) -> str | None:
        """F46：每 5 分钟对网关冷却中的账号做一次只读测活，恢复了就提前放回池子。

        常驻作业，不区分网关是否开着——探测本身按 gateway_enabled 与 gateway_probe_minutes 短路，
        没开时只是一个空转的 interval，开销可忽略，也免去改设置后重新挂作业。
        """
        job = self.sched.add_job(self._gateway_probe_job, "interval", minutes=5, id="gw_probe",
                                 replace_existing=True, coalesce=True,
                                 next_run_time=config.now() + timedelta(seconds=60))
        return job_next_run(job).replace(tzinfo=None).isoformat() if job_next_run(job) else None

    @staticmethod
    @job_overview.track("gw_probe")
    def _gateway_probe_job():
        # 切号进行中：这一轮不启动——测活会拿账号凭据发请求，部分适配器遇 401 会顺手续期令牌。
        # 不顺延：5 分钟后就是下一轮。
        if switch_mutex.suspended():
            runlog.info("scheduler", "切号互斥：网关冷却测活 因切号而跳过本轮（等下一轮）")
            job_overview.note_skip("切号进行中，本轮跳过")
            return
        from ..gateway import config as gw
        from ..gateway import pool
        if not gw.enabled() or not pool.probe_enabled():
            job_overview.note_skip("网关没开或没开测活，本轮没有动作")
            return
        try:
            with db.owner_scope(None), switch_mutex.job_round():
                pool.sweep_probe()
        except Exception:
            runlog.exception("scheduler", "网关冷却测活出错；不打断调度线程，下一轮再试")

    def _restore_report(self) -> str | None:
        """日报：single 模式按设置里的时间挂 cron；multi 模式每 15 分钟检查一次各 owner 的日报时间。

        再排一个 20 秒后的一次性检查：开机时已经过了日报时间、今天还没发过的，由它补发（发过的话什么都不做）。
        """
        if config.AUTH_MODE == "multi":
            # 多用户各自有日报时间，统一用一个高频检查作业，report_if_due 会按 owner 逐个判断
            job = self.sched.add_job(self._report_job, "interval", minutes=15, id="report",
                                     replace_existing=True, coalesce=True)
            self.sched.add_job(self._report_job, "date",
                               run_date=config.now() + timedelta(seconds=REPORT_CHECK_DELAY),
                               id="report_check", replace_existing=True)
            return job_next_run(job).replace(tzinfo=None).isoformat() if job_next_run(job) else None
        if not notifier.event_enabled("daily_report"):
            return None
        hour, minute = settings.report_time()
        job = self.sched.add_job(self._report_job, CronTrigger(hour=hour, minute=minute, timezone=config.TIMEZONE),
                                 id="report", replace_existing=True, misfire_grace_time=MISFIRE_GRACE, coalesce=True)
        self.sched.add_job(self._report_job, "date", run_date=config.now() + timedelta(seconds=REPORT_CHECK_DELAY),
                           id="report_check", replace_existing=True)
        return job_next_run(job).replace(tzinfo=None).isoformat() if job_next_run(job) else None

    def _restore_auto_backup(self) -> str | None:
        """定时自动备份（P14）：按设置里的 auto_backup_time 挂一个每日作业；没设置就不挂。

        启用条件只有一条、而且只看配置（backup_policy.enabled）：时间留空 = 用户关掉了，
        时间写坏了 = 说清楚为什么没排期（不再静默跳过）。与账号角色无关。
        再排一个启动后的一次性检查（backup_check）：桌面端 03:30 通常没在跑，CronTrigger 不补跑，
        开机后由它判断「今天那份是不是错过了」，错过就补一份（backup_policy.catch_up）。
        """
        from . import backup_policy
        ok, reason = backup_policy.enabled()
        if not ok:
            if reason and "留空" not in reason:      # 留空是用户主动关的，不当告警
                runlog.warn("scheduler", f"定时自动备份没有排期：{reason}")
            return None
        when = settings.auto_backup_time()      # enabled() 刚看过，这里再取一次防止读取间隙被改掉
        if when is None:
            return None
        hour, minute = when
        try:
            job = self.sched.add_job(self._auto_backup_job, CronTrigger(hour=hour, minute=minute, timezone=config.TIMEZONE),
                                     id="auto_backup", replace_existing=True, misfire_grace_time=MISFIRE_GRACE,
                                     coalesce=True)
        except ValueError:
            return None
        self.sched.add_job(self._backup_check_job, "date",
                           run_date=config.now() + timedelta(seconds=BACKUP_CHECK_DELAY),
                           id="backup_check", replace_existing=True)
        return job_next_run(job).replace(tzinfo=None).isoformat() if job_next_run(job) else None

    @staticmethod
    @job_overview.track("auto_backup")
    def _auto_backup_job():
        """每日自动备份：备份 → 按保留策略清理 → 通知 + 审计（都在 backup_policy.run 里，失败不外抛）。"""
        from . import backup_policy
        try:
            with db.owner_scope(None):
                out = backup_policy.scheduled_run()
        except Exception:
            runlog.exception("scheduler", "定时自动备份出错；不打断调度线程，下一次 / 手动导出仍可用")
            out = None
        if out and out.get("ok") and not out.get("delivered"):
            # 备份本身成了、只是通知没发出去：在运行日志里明说，别让人以为告警发出去了
            runlog.warn("scheduler", f"自动备份已完成，但通知未送达：{out.get('problem') or ''}")
        # F104：本地备份写完后接着做云端同步（没开启就是一次空操作）；两件事分开兜底，同步失败不影响本地备份
        try:
            from . import sync_service
            with db.owner_scope(None):
                if sync_service.enabled():
                    sync_service.upload()
        except Exception:
            runlog.exception("scheduler", "定时云端同步出错；不影响本地备份，下一次作业 / 面板「立即同步」仍可用")

    @staticmethod
    def _backup_check_job():
        """启动补跑：今天那份定时自动备份错过了就补一份（一天最多一份，重复启动不重复备份）。"""
        from . import backup_policy
        try:
            with db.owner_scope(None):
                out = backup_policy.catch_up()
        except Exception:
            runlog.exception("scheduler", "自动备份补跑出错；不打断调度线程，下一次启动 / 面板「立即备份」仍可用")
            return
        if not out.get("ran"):
            return
        if out.get("ok"):
            runlog.info("scheduler", f"自动备份补跑完成：{out.get('filename')}（{out.get('reason') or ''}）")
        else:
            runlog.warn("scheduler", f"自动备份补跑失败：{out.get('error') or ''}")

    def _restore_backup_drill(self) -> str | None:
        """每日备份还原演练：按设置里的 backup_drill_time 挂一个每日作业（默认 03:45）。

        为什么晚于自动备份：自动备份默认 03:30，演练必须吃**当天刚生成**的那份，比它早就白练。
        启用条件只有一条、只看配置（backup_drill_job.enabled）：时间留空 = 用户单独关掉了这个作业，
        自动备份照旧排期，两者互不影响。与账号角色无关。
        再排一个启动后的一次性检查（drill_check）：桌面端 03:45 常常没在跑，CronTrigger 不补跑，
        开机后由它判断「今天那次是不是错过了」，错过就补一次（backup_drill_job.catch_up）。
        """
        from . import backup_drill_job
        ok, reason = backup_drill_job.enabled()
        if not ok:
            if reason and "留空" not in reason:      # 留空是用户主动关的，不当告警
                runlog.warn("scheduler", f"每日备份演练没有排期：{reason}")
            return None
        when = settings.backup_drill_time()      # enabled() 刚看过，这里再取一次防止读取间隙被改掉
        if when is None:
            return None
        hour, minute = when
        try:
            job = self.sched.add_job(self._backup_drill_job,
                                     CronTrigger(hour=hour, minute=minute, timezone=config.TIMEZONE),
                                     id="backup_drill", replace_existing=True, misfire_grace_time=MISFIRE_GRACE,
                                     coalesce=True)
        except ValueError:
            return None
        self.sched.add_job(self._drill_check_job, "date",
                           run_date=config.now() + timedelta(seconds=DRILL_CHECK_DELAY),
                           id="drill_check", replace_existing=True)
        return job_next_run(job).replace(tzinfo=None).isoformat() if job_next_run(job) else None

    def _drill_check_job(self):
        """启动补跑：今天 03:45 的备份演练错过了就补一次（一天最多一条 catch_up 结论）。

        与任务补跑 catch_up 同口径：只有主实例执行，非主实例不重复补。
        """
        from . import backup_drill_job
        if not self._try_become_leader():
            runlog.info("scheduler", "本进程不是调度主实例，跳过备份演练补跑")
            return
        try:
            with db.owner_scope(None):
                out = backup_drill_job.catch_up()
        except Exception:
            runlog.exception("scheduler", "备份演练补跑出错；不打断调度线程，下一次启动 / 手动演练仍可用")
            return
        if not out.get("ran"):
            return
        if out.get("ok"):
            runlog.info("scheduler", f"备份演练补跑完成：{out.get('file') or ''}（{out.get('reason') or ''}）")
        else:
            runlog.warn("scheduler", f"备份演练补跑失败：{out.get('error') or out.get('message') or ''}")

    @staticmethod
    @job_overview.track("backup_drill")
    def _backup_drill_job():
        """每日备份还原演练：挑最新一份自动备份 → 只读演练 → 结论落库 → 不一致 / 失败进未读告警。

        「演练不一致」不是调度失败（作业本身跑了，还给了结论），所以不抛异常、也不拖垮其它作业；
        真正跑不起来（备份目录读不出、子进程起不来）同样兜住：结论记 failed + 一条未读告警。
        """
        from . import backup_drill_job
        try:
            with db.owner_scope(None):
                out = backup_drill_job.scheduled_run()
        except Exception:
            runlog.exception("scheduler", "定时备份演练出错；不打断调度线程，下次 / 手动演练仍可用")
            return {"ok": False, "state": "failed", "error": "演练线程异常"}
        if out.get("state") in ("inconsistent", "failed"):
            runlog.warn("scheduler", f"备份演练结论：{out.get('message') or out.get('error') or ''}")
        # 每日巡检的最后一步也挂在这里：某个作业被关掉（汇总时间留空 / 演练时间留空）时，
        # 还有另一个在跑，这一步照样每天跑到；它自己是幂等的，同一天跑两次也只写一条。
        Scheduler._checkin_streak_step("backup_drill")
        # 签到与积分流水对账也挂在这里（同一个错峰理由）：目标是**昨天**（T+1 结算），
        # 03:45 这个时点昨天早已收口；它自己是幂等的，同一天跑两次只写一条。
        Scheduler._ledger_recon_step("backup_drill")
        return out

    def _restore_cred_weekly(self) -> str | None:
        """凭据健康周报存档：按设置里的 cred_weekly_time 挂一个**每周一**的作业（默认 09:00）。

        为什么是周一：周报的口径是自然周（周一到周日），周一 09:00 生成的就是**上一个完整自然周**；
        周五跑只能存一个残缺的周。启用条件只有一条、只看配置（credential_weekly_job.enabled）：
        时间留空 = 用户单独关掉了这个作业，其它作业照旧。与账号角色无关。
        """
        from . import credential_weekly_job
        ok, reason = credential_weekly_job.enabled()
        if not ok:
            if reason and "留空" not in reason:      # 留空是用户主动关的，不当告警
                runlog.warn("scheduler", f"凭据健康周报存档没有排期：{reason}")
            return None
        when = settings.cred_weekly_time()       # enabled() 刚看过，这里再取一次防止读取间隙被改掉
        if when is None:
            return None
        hour, minute = when
        try:
            job = self.sched.add_job(self._cred_weekly_job,
                                     CronTrigger(day_of_week="mon", hour=hour, minute=minute,
                                                 timezone=config.TIMEZONE),
                                     id="cred_weekly", replace_existing=True,
                                     misfire_grace_time=MISFIRE_GRACE, coalesce=True)
        except ValueError:
            return None
        return job_next_run(job).replace(tzinfo=None).isoformat() if job_next_run(job) else None

    @staticmethod
    @job_overview.track("cred_weekly")
    def _cred_weekly_job():
        """每周一存档上一个完整自然周的凭据健康周报（无事件的周也存一条，失败写失败态 + 未读告警）。

        生成失败是业务结论（已经落库 + 告警），不是调度失败：不抛异常、也不拖垮其它作业。
        """
        from . import credential_weekly_job
        try:
            with db.owner_scope(None):
                out = credential_weekly_job.scheduled_run()
        except Exception:
            runlog.exception("scheduler", "定时周报存档出错；不打断调度线程，下次 / 手动重跑仍可用")
            return {"ok": False, "state": "failed", "error": "周报存档线程异常"}
        if out.get("state") == "failed":
            runlog.warn("scheduler", f"周报存档结论：{out.get('message') or out.get('error') or ''}")
        return out

    @staticmethod
    def _checkin_streak_step(trigger: str = "scheduled"):
        """每日巡检的最后一步：签到同根因连续失败 → 未读告警（services/checkin_failure_streak）。

        挂在每日异常汇总与备份演练之后各调一次：两侧都幂等（同一段 streak 只有一个去重键），
        任意一个作业被用户关掉，另一个还在的时候这一步照样每天跑到。
        异常只记日志不外抛——它是巡检的附带一步，不能拖垮汇总 / 演练本身。
        """
        from . import checkin_failure_streak
        try:
            with db.owner_scope(None):
                out = checkin_failure_streak.run(trigger=str(trigger))
        except Exception:
            runlog.exception("scheduler", "签到同根因连续失败巡检出错；不影响本轮汇总 / 演练")
            return None
        if out.get("enabled") and out.get("alerted"):
            runlog.warn("scheduler", f"签到同根因连续失败升级：新增 {out['alerted']} 条未读告警"
                                     f"（阈值 {out.get('threshold')} 天）")
        return out

    @staticmethod
    def _ledger_recon_step(trigger: str = "scheduled"):
        """每日巡检的最后一步：签到记录与积分流水对账（services/ledger_recon）。

        挂在每日异常汇总（默认 21:00）与备份演练（默认 03:45）之后各调一次——与签到连续失败巡检
        同一处、同一套错峰：不新增 CronTrigger，所以不与 03:30 自动备份 / 03:45 演练 / 08:00 日报
        抢同一分钟；作业收尾时串行执行，前面那个跑多久都不会和对账并发。
        对账目标是**昨天**（T+1 结算），两个时点看到的都是同一份已收口的账；两侧都幂等
        （去重键含对账日），任意一个作业被用户关掉，另一个在跑的时候这一步照样每天跑到。
        异常只记日志不外抛——它是巡检的附带一步，不能拖垮汇总 / 演练本身。
        """
        from . import ledger_recon

        try:
            with db.owner_scope(None):
                out = ledger_recon.scheduled_run(trigger=str(trigger))
        except Exception:
            runlog.exception("checkin", "签到积分对账出错；不影响本轮汇总 / 演练")
            return None
        alerts = (out or {}).get("alerts") or {}
        if alerts.get("created"):
            runlog.warn("scheduler", f"签到积分对账：{out.get('day')} 新增 {alerts['created']} 条未读告警")
        return out

    def next_run(self) -> datetime | None:
        """常驻作业里最早的一个运行时间（安卓壳据此排后台唤醒）；没有作业返回 None。

        启动后那一次性的日报补发检查不算：它的作用只是"开机晚了把日报补上"，不值得为此唤醒设备。
        网关冷却测活也不算：它是"顺手做做"的维护动作，安卓端不值得每 5 分钟唤醒一次。
        通知异步重试同理（重发晚几分钟没有影响）。
        """
        times = [job_next_run(job).replace(tzinfo=None) for job in self.sched.get_jobs()
                 if job_next_run(job) and not is_internal_job(job.id) and job.id not in ("gw_probe", "notify_retry")]
        return min(times) if times else None

    @staticmethod
    @job_overview.track("report")
    def _report_job():
        notifier.report_if_due()

    def _restore_daily_digest(self) -> str | None:
        """每日异常汇总：按设置里的 daily_digest_time（默认 21:00）挂一个每日作业。

        启用条件只有一条、而且只看配置（daily_digest.enabled）：时间留空 = 用户主动关掉了，
        时间写坏了 = 说清楚为什么没排期（不静默跳过）。
        再排一个启动后的一次性检查（digest_check）：21:00 没开机时开机后补一条；当天已经发过则由
        dedup_key 去重成一条（deduped），不会重发。
        """
        from . import daily_digest
        ok, reason = daily_digest.enabled()
        if not ok:
            if reason and "留空" not in reason:      # 留空是用户主动关的，不当告警
                runlog.warn("scheduler", f"每日异常汇总没有排期：{reason}")
            return None
        when = settings.daily_digest_time()      # enabled() 刚看过，这里再取一次防止读取间隙被改掉
        if when is None:
            return None
        hour, minute = when
        try:
            job = self.sched.add_job(self._daily_digest_job, CronTrigger(hour=hour, minute=minute, timezone=config.TIMEZONE),
                                     id="daily_digest", replace_existing=True, misfire_grace_time=MISFIRE_GRACE,
                                     coalesce=True)
        except ValueError:
            return None
        self.sched.add_job(self._daily_digest_job, "date",
                           run_date=config.now() + timedelta(seconds=DIGEST_CHECK_DELAY),
                           id="digest_check", replace_existing=True)
        return job_next_run(job).replace(tzinfo=None).isoformat() if job_next_run(job) else None

    @staticmethod
    @job_overview.track("daily_digest")
    def _daily_digest_job():
        """每日异常汇总：到点把当天五类异常合成一条发出去（无异常按配置不发，当天不重发）。"""
        from . import daily_digest
        try:
            with db.owner_scope(None):
                out = daily_digest.if_due()
        except Exception:
            runlog.exception("scheduler", "每日异常汇总出错；不打断调度线程，明天 / 手动重跑仍可用")
            out = None
        # 每日巡检的最后一步：签到同根因连续失败 → 未读告警（默认开，阈值 0 = 关）。
        # 汇总自己出错也照跑：这两件事互不依赖，一步错不该把另一步也拖掉。
        Scheduler._checkin_streak_step("daily_digest")
        Scheduler._ledger_recon_step("daily_digest")
        if out is None:
            return None
        status = str(out.get("status") or "")
        if status == "all_clear":
            job_overview.note_skip("今天五类异常都是 0，按配置不发")
        elif status == "not_due":
            job_overview.note_skip(str(out.get("reason") or "还没到汇总时间"))
        elif status == "disabled":
            job_overview.note_skip(str(out.get("reason") or "每日汇总已关闭"))
        elif not out.get("delivered"):
            # 没送达要记成失败：作业总览里能看到「汇总没发出去」，而不是一条跑成功的记录
            return {"ok": False, "error": str(out.get("problem") or status or "未送达")}
        return {"ok": True}

    def _restore_retry(self, task) -> str | None:
        """把库里记着的待补跑重新挂上调度：还是今天的就接着补（已经过点的立即补），别的日期遗留的作废。"""
        raw = task["retry_at"]
        if not raw or not isinstance(raw, str):
            return None
        try:
            at = datetime.fromisoformat(raw.replace(" ", "T"))
        except (TypeError, ValueError):
            return None
        if at.date() != config.today():
            return None
        if self._running:
            self._add_retry_job(task["id"], max(at, config.now()))
        return raw

    def _add_retry_job(self, task_id: int, when: datetime):
        self.sched.add_job(self._retry_job, "date", args=[task_id], run_date=when, id=f"retry_{task_id}",
                           replace_existing=True, misfire_grace_time=MISFIRE_GRACE, coalesce=True)

    def schedule_retry(self, task_id: int, when: datetime | None) -> None:
        """run_task 规划完下一轮补跑后调用（时间本身已经写进 tasks.retry_at，重启后靠它恢复）。"""
        with _state_lock:
            if not self._running:
                return          # 调度器没启动（命令行、测试）：只留库里的记录，下次启动时补
            if when:
                self._add_retry_job(task_id, when)
            else:
                self.remove_retry_job(task_id)

    def cancel_retry(self, task_id: int) -> None:
        with _state_lock:
            db.update("tasks", task_id, {"retry_at": None, "retry_step": 0})
            self.remove_retry_job(task_id)

    def remove_retry_job(self, task_id: int) -> None:
        with _state_lock:
            if self._running:
                try:
                    self.sched.remove_job(f"retry_{task_id}")
                except Exception:
                    pass    # 本来就没有待执行的补跑

    def catch_up(self) -> list[int]:
        """启动时补跑错过的任务（在调度线程里立即执行，不阻塞启动）。只有主实例才补跑。"""
        if not self._running:
            return []
        if not self._try_become_leader():
            runlog.info("scheduler", "本进程不是调度主实例，跳过启动补跑")
            return []
        due = missed_tasks()
        for task_id in due:
            self.sched.add_job(self._job, "date", args=[task_id],
                               id=f"catchup_{task_id}", replace_existing=True)
        return due

    def _skip_for_switch(self, label: str, rerun=None, args: tuple = (), job_id: str = "", deferred: int = 0) -> None:
        """切号进行中，这一轮不启动：记一行「因切号而跳过本轮」（见 switcher.mutex）。

        rerun 不为 None 时隔 SWITCH_RESUME_DELAY 秒再试一次——同一个 job_id 反复覆盖，不会越排越多；
        顺延满 MAX_SWITCH_DEFERRALS 次就放弃。rerun 为 None 的作业（按间隔跑的）只跳过，等下一轮。
        顺延重跑的作业 id（task_resume_<id> / task_retry_resume_<id> / credential_watch_resume）都是内部
        一次性触发，不进作业清单（见 is_internal_job），所以不会把别人的任务编号露给普通用户。
        """
        if rerun is None:
            runlog.info("scheduler", f"切号互斥：{label} 因切号而跳过本轮（等下一轮）")
            return
        if deferred >= MAX_SWITCH_DEFERRALS:
            runlog.warn("scheduler", f"切号互斥：{label} 因切号而跳过本轮，已顺延 {deferred} 次仍未等到切号结束，"
                                     f"不再自动补跑（等下次定时触发 / 补跑）")
            return
        if not self.running():
            runlog.info("scheduler", f"切号互斥：{label} 因切号而跳过本轮（调度器没在运行，不排补跑）")
            return
        runlog.info("scheduler", f"切号互斥：{label} 因切号而跳过本轮，{SWITCH_RESUME_DELAY} 秒后再试"
                                 f"（切号结束后自动补跑，已顺延 {deferred} 次）")
        self.sched.add_job(rerun, "date", args=list(args),
                           run_date=config.now() + timedelta(seconds=SWITCH_RESUME_DELAY),
                           id=job_id, replace_existing=True, misfire_grace_time=MISFIRE_GRACE, coalesce=True)

    def _job(self, task_id: int, deferred: int = 0):
        """定时触发 / 启动补跑的那一轮。deferred = 这一轮因切号被顺延了几次（0 = 正常触发）。"""
        task = db.one("SELECT enabled, name FROM tasks WHERE id = ?", (task_id,))
        if task and task["enabled"]:
            if not self._try_become_leader():
                runlog.info("task", f"任务「{task['name']}」本次定时触发由其他实例执行，跳过")
                return
            if switch_mutex.suspended():
                self._skip_for_switch(f"任务「{task['name']}」", self._job, (task_id, deferred + 1),
                                      f"task_resume_{task_id}", deferred)
                return
            try:
                run_task(task_id, wait=False)
            except TaskBusy:
                # 手动「立即执行」或上一轮还在跑：定时这一次跳过，不排队，免得结束后再跑一遍
                runlog.info("task", f"任务「{task['name']}」正在运行，本次定时触发跳过")

    def _retry_job(self, task_id: int, deferred: int = 0):
        """补跑的那一轮（阶梯补跑，或切号后补跑）。deferred 同 _job。"""
        task = db.one("SELECT enabled, retry_step, name FROM tasks WHERE id = ?", (task_id,))
        if task and task["enabled"]:
            if not self._try_become_leader():
                runlog.info("task", f"任务「{task['name']}」本次补跑触发由其他实例执行，跳过")
                return
            if switch_mutex.suspended():
                self._skip_for_switch(f"任务「{task['name']}」的补跑", self._retry_job, (task_id, deferred + 1),
                                      f"task_retry_resume_{task_id}", deferred)
                return
            try:
                run_task(task_id, kind="retry", step=task["retry_step"] or 1, wait=False)
            except TaskBusy:
                runlog.info("task", f"任务「{task['name']}」正在运行，本次补跑触发跳过")

    def list_jobs(self):
        with _state_lock:
            return self._jobs_locked()

    def _visible_jobs_locked(self) -> list:
        """作业清单的唯一来源：去掉内部一次性触发，并按当前用户作用域过滤任务作业。

        面板 /api/tasks/jobs/now 与定时作业总览都用它，免得两处各写一套过滤、慢慢走偏。
        """
        jobs = [job for job in self.sched.get_jobs() if not is_internal_job(job.id)]
        if not db._scope_active():
            return jobs
        own = {f"task_{row['id']}" for row in db.all("SELECT id FROM tasks")}
        return [job for job in jobs if not str(job.id).startswith("task_") or job.id in own]

    def _jobs_locked(self):
        # 内部一次性触发（日报补发检查 / 备份补跑 / 错过任务的补跑 / 切号顺延重跑）不进清单；
        # 尚未排期的作业 next_run 就是 null，不能写成字符串 "None"
        return sorted(({"id": job.id, "next_run": job_next_run_iso(job)} for job in self._visible_jobs_locked()),
                      key=lambda x: x["id"])

    def job_snapshots(self) -> list[dict]:
        """可见作业的原始快照，给定时作业总览（job_overview.overview）用。

        next_run 优先取 APScheduler 排好的 next_run_time；只有调度器还没 start（读不到 next_run_time）
        才按触发器算一次，算不出就是 None——暂停的作业、算不出来的触发器都不编占位时间。
        task_id 从作业 id 还原，供总览去 task_runs 取执行记录。
        """
        with _state_lock:
            out = []
            for job in self._visible_jobs_locked():
                trigger = getattr(job, "trigger", None)
                when = job_next_run(job)
                if when is None and not self._running and trigger is not None:
                    try:
                        when = trigger.get_next_fire_time(None, datetime.now(getattr(trigger, "timezone", None)
                                                                            or ZoneInfo(config.TIMEZONE)))
                    except Exception:
                        when = None
                text = str(job.id)
                digits = text[len("task_"):] if text.startswith("task_") else ""
                out.append({"id": text, "trigger": trigger, "next_run": when,
                            "task_id": int(digits) if digits.isdigit() else None})
            return out


scheduler = Scheduler()
