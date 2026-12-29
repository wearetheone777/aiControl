"""一键诊断：把散在五个地方的结论合成一条命令的结果（凭据 / 签到 / 备份演练 / 作业 / 性能）。

为什么（2026-12-29）：从前要判断「这台机器现在怎么样」，得分别跑体检（services.health_report）、
看演练台账、看告警未读、看作业总览、再手动量两个接口的耗时——五次取数、五套说法。
本模块只做聚合与排版，**取数一律调用既有服务，不另算一套**：

  · 凭据未读与需处理项   → services.cred_alert_center（summary(sync=False) / collect，只读）；
  · 签到成功 / 失败 / 根因 → services.checkin_quality + services.checkin_failure_reason（口径真源）；
  · 备份演练最近一次结论 → backup_drill_runs 台账（drill_ledger 写的同一张表）+ services.backup_drill_job 的四态标签；
  · 作业调度            → services.job_overview（/api/jobs/overview 的底层实现）+ 库里任务（见下）；
  · 关键接口耗时        → 进程内 ASGI 采样 /api/accounts 与 /api/checkins/daily，各取中位数。

三态（每块有且只有一个，**未知既不当正常也不当失败**）：

  ok        正常    —— 取到了数，且没有需要人处理的东西；
  attention 需关注  —— 取到了数，且有需要人处理的东西，后面跟一句可执行下一步；
  unknown   未知    —— 这块没取到 / 没有样本 / 该看的对象不存在（例如还没跑过演练）。

文案（2026-12-29 第二批）：每句话都是一条消息（code + 参数），中文与英文各渲染一份——
block["summary"] 是中文、block["summary_en"] 是英文，其余字段同理；词条表与渲染器在
services/doctor_text.py（与 report_text / daily_report_text 打工同一套）。中文逐字等于改动前的原文，
英文缺词条时给 ASCII 兜底，绝不把中文丢给英文界面。

作业一块的取数口径（2026-12-29 第三批：面板与 CLI 结论不一致的根因就是这里）：作业清单一部分来自
**本进程的调度器快照**（常驻作业只在服务进程里看得见），另一部分是**库里的任务**（task_runs 落库，
任何进程都看得到）。两条来源在面板与命令行里天然不同，所以本模块把两边都算上、按「库 + 快照」合并：
任务一律从库里算（两个进程的数字因此必然相同），常驻作业只在有快照时补进来；结论里始终写明
**数据来源与取数时间**（lines 的第一行、stats["data_source"] / stats["generated_at"]），
同一时刻两边只差「常驻作业可见与否」，且这一点被写出来，不再静默不一致。

退出码：0 五块全正常；1 有需关注项或未知项（未知不能当 0）；2 采数本身出错（输出里点名哪块没取到）。

安全：只写账号别名与平台名；平台原文过 runlog.redact；不读、不写、不回传任何令牌、Cookie、凭据路径，
结构化输出里也不出现 credential_ref 之类的字段名。
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta

from .. import config, db
from . import (backup_drill_job, checkin_failure_reason, checkin_quality, cred_alert_center, cred_lead_hours,
               doctor_text, job_overview, report_text, runlog)
from .doctor_text import mlist, msg, plural

OK = "ok"
ATTENTION = "attention"
UNKNOWN = "unknown"
STATUSES = (OK, ATTENTION, UNKNOWN)
STATUS_TEXT = {status: doctor_text.status_text(status) for status in STATUSES}

BLOCKS = ("credential", "checkin", "drill", "jobs", "perf")
LABELS = {key: doctor_text.block_label(key) for key in BLOCKS}

DEFAULT_DAYS = 7
MAX_DAYS = 30
TOP_ITEMS = 3

#: 关键接口的耗时基线（毫秒）：超过就是需关注。两个都是只读列表，148 号实测中位数 20–60 ms。
PERF_BUDGET_MS = {"accounts": 150.0, "checkins_daily": 150.0}
PERF_ENDPOINTS = (("accounts", "/api/accounts"), ("checkins_daily", "/api/checkins/daily"))
PERF_SAMPLES = 5

#: 演练结论超过这么多天没再跑过 → 需关注（结论会跟不上库的现状）
DRILL_STALE_DAYS = 7

#: 凭据问题的紧要次序（小的更急：先要人重新登录，再谈续期与到期提醒）
_KIND_RANK = {cred_alert_center.NO_SESSION: 0, cred_alert_center.EXPIRED: 1,
              cred_alert_center.RENEW_FAILED: 2, cred_alert_center.EXPIRING_SOON: 3}

#: 每类凭据问题的兜底下一步（词条码；credential_watch 给了 action_label 就用它，这里只补空缺）
_KIND_NEXT = {
    cred_alert_center.NO_SESSION: "doctor.cred.next.no_session",
    cred_alert_center.EXPIRED: "doctor.cred.next.expired",
    cred_alert_center.RENEW_FAILED: "doctor.cred.next.renew_failed",
    cred_alert_center.EXPIRING_SOON: "doctor.cred.next.expiring_soon",
}

#: 失败根因 → 下一步（词条码；与 checkin_failure_reason.REASONS 对齐，没登记的就给通用一句）
_REASON_NEXT = {
    checkin_failure_reason.REASON_CREDENTIAL_EXPIRED: "doctor.reason.next.credential_expired",
    checkin_failure_reason.REASON_CAPTCHA_REQUIRED: "doctor.reason.next.captcha_required",
    checkin_failure_reason.REASON_RATE_LIMITED: "doctor.reason.next.rate_limited",
    checkin_failure_reason.REASON_TIMEOUT: "doctor.reason.next.timeout",
    checkin_failure_reason.REASON_GATEWAY_5XX: "doctor.reason.next.gateway_5xx",
    checkin_failure_reason.REASON_UPSTREAM_ERROR: "doctor.reason.next.upstream_error",
    checkin_failure_reason.REASON_UNSUPPORTED: "doctor.reason.next.unsupported",
    checkin_failure_reason.REASON_UNKNOWN: "doctor.reason.next.unknown",
}


def _now(now=None) -> datetime:
    current = now or config.now()
    return current.replace(tzinfo=None) if current.tzinfo is not None else current


def _clamp(days) -> int:
    try:
        number = int(days)
    except (TypeError, ValueError):
        return DEFAULT_DAYS
    return min(max(number, 1), MAX_DAYS)


def _clean(text, limit: int = 160) -> str:
    """一行可外发文本：脱敏 + 压成一行 + 截断。"""
    plain = runlog.redact(str(text or ""))
    plain = " ".join(plain.split())
    return plain if len(plain) <= limit else plain[: max(0, limit - 1)].rstrip(" ，,。；;") + "…"


def _en_limit(limit: int) -> int:
    """英文的同一句话更长：截断上限按同一比例放宽，免得英文被截在半句里。"""
    return max(limit, int(round(limit * 1.8)))


def _r(node, lang: str) -> str:
    """消息节点 → 该语言的一句话（本来就是字符串的原样给）。"""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    return doctor_text.render(node, lang)


def _block(key: str, status: str, summary, *, lines=None, next_step="", stats=None, error="") -> dict:
    """一块结论：三态 + 一句结论 + 若干条明细 + 一句可执行下一步（中文与英文各一份）。

    summary / lines / next_step 既可以是写好的字符串（两种语言相同），也可以是消息节点
    （code + 参数，按语言渲染两份）。中文那一份逐字等于改动前的原文。
    """
    if status not in STATUSES:
        raise ValueError(f"未知的三态取值：{status!r}")
    claims = [item for item in (lines or []) if item is not None]
    return {"key": key, "label": LABELS[key], "label_en": doctor_text.block_label(key, "en"),
            "status": status, "status_text": STATUS_TEXT[status],
            "status_text_en": doctor_text.status_text(status, "en"),
            "summary": _clean(_r(summary, "zh"), 300),
            "summary_en": _clean(_r(summary, "en"), _en_limit(300)),
            "lines": [_r(item, "zh") for item in claims],
            "lines_en": [_r(item, "en") for item in claims],
            "next_step": _clean(_r(next_step, "zh"), 200) if next_step else "",
            "next_step_en": _clean(_r(next_step, "en"), _en_limit(200)) if next_step else "",
            "stats": stats or {}, "error": error}


def _failed(key: str, exc: BaseException) -> dict:
    """这一块自己取数出错：记成未知并点名，退出码据此给 2（「看不到」不等于「没问题」）。"""
    runlog.warn("doctor", f"一键诊断：{LABELS[key]}这一类取数出错（{type(exc).__name__}）")
    name = type(exc).__name__
    return _block(key, UNKNOWN,
                  msg("doctor.failed.summary", label=LABELS[key], label_en=doctor_text.block_label(key, "en"),
                      error=name),
                  next_step=msg("doctor.failed.next"), error=name)


# ------------------------------------------------------------------ ① 凭据

def _threshold_line() -> dict:
    """「按 X 小时阈值判定」（含被覆盖的平台）：口径来自 cred_lead_hours，与状态机、告警是同一份。"""
    lead = cred_lead_hours.describe()
    hours = lead["default_hours"]
    hours_text = f"{hours:g}" if isinstance(hours, (int, float)) else str(hours)
    zh = "、".join(f"{row['platform_name']}（{row['platform']}）{row['hours']:g} 小时"
                   for row in lead["overrides"])
    en = ", ".join(f"{row['platform']} {row['hours']:g}h" for row in lead["overrides"])
    return msg("doctor.cred.threshold", hours=hours_text,
               overrides=f"；平台覆盖：{zh}" if zh else "",
               overrides_en=f" (platform overrides: {en})" if en else "")


def _credential_block(span: int, now_dt: datetime) -> dict:
    """未读告警 + 当前需处理项，取前 3 条最紧迫的（登录失效 > 凭据已失效 > 续期失败 > 即将到期）。

    两处都是只读：collect() 是当前状态的聚合，summary(sync=False) 只读未读台账不写库
    （sync=True 会往台账写未读行，诊断工具不该替用户改台账）。
    """
    items = list(cred_alert_center.collect(now_dt))
    unread = int(cred_alert_center.summary(now_dt, sync=False).get("unread") or 0)
    kinds = {kind: 0 for kind in cred_alert_center.KINDS}
    for item in items:
        kinds[item["kind"]] = kinds.get(item["kind"], 0) + 1
    no_session = kinds.get(cred_alert_center.NO_SESSION, 0)
    expired = kinds.get(cred_alert_center.EXPIRED, 0)
    renew = kinds.get(cred_alert_center.RENEW_FAILED, 0)
    expiring = kinds.get(cred_alert_center.EXPIRING_SOON, 0)
    stats = {"unread": unread, "needs_attention": len(items), "no_session": no_session,
             "expired": expired, "renew_failed": renew, "expiring_soon": expiring}

    if not items:
        return _block("credential", OK,
                      msg("doctor.cred.none", unread=unread,
                          alerts=plural(unread, "alert", "alerts")),
                      lines=[_threshold_line()],
                      next_step=msg("doctor.nothing"), stats=stats)

    summary = msg("doctor.cred.summary", unread=unread, n=len(items),
                  alerts=plural(unread, "alert", "alerts"),
                  items=plural(len(items), "item", "items"),
                  no_session=no_session, expired=expired, renew=renew, expiring=expiring)

    def urgency(item):
        kind = str(item.get("kind") or "")
        rank = _KIND_RANK.get(kind, len(_KIND_RANK))
        hours = item.get("expires_in_hours")
        try:
            left = float(hours) if hours is not None else float("inf")
        except (TypeError, ValueError):
            left = float("inf")
        return (rank, left, -int(item.get("account_id") or 0))

    def step_node(item) -> dict:
        """下一步：中文优先用 credential_watch 给的 action_label（逐字不变），英文按 kind 码出英文。"""
        kind = str(item.get("kind") or "")
        code = _KIND_NEXT.get(kind)
        fallback = msg("doctor.cred.next.strip")
        zh = (_clean(item.get("action_label") or "", 60)
              or doctor_text.render(msg(code) if code else fallback, "zh"))
        en = (doctor_text.render(msg(code), "en") if code
              else doctor_text.render(fallback, "en"))
        return msg("doctor.cred.step.text", action=zh, action_en=en)

    lines = []
    for item in sorted(items, key=urgency)[:TOP_ITEMS]:
        kind = str(item.get("kind") or "")
        who = _clean(item.get("alias") or f"#{item.get('account_id')}", 32)
        platform = _clean(item.get("platform") or "", 24)
        label = doctor_text.alert_kind(kind)
        label_en = doctor_text.alert_kind(kind, "en")
        head = (msg("doctor.cred.head", who=who, platform=platform,
                    platform_en=report_text.platform_en(platform), kind=label, kind_en=label_en)
                if platform else
                msg("doctor.cred.head.noplat", who=who, kind=label, kind_en=label_en))
        reason = _clean(item.get("reason_text") or "", 120)
        lines.append(msg("doctor.cred.line", head=head,
                         reason=msg("doctor.cred.reason", reason=reason),
                         step=msg("doctor.cred.step", step=step_node(item))))
    if len(items) > TOP_ITEMS:
        extra = len(items) - TOP_ITEMS
        lines.append(msg("doctor.cred.more", n=extra, items=plural(extra, "item", "items")))
    # 结论后面跟一句「按 X 小时判定」（含平台覆盖），免得有人拿 24 小时的默认值去读别的平台的结论
    lines.append(_threshold_line())
    first = sorted(items, key=urgency)[0]
    return _block("credential", ATTENTION, summary, lines=lines, next_step=step_node(first),
                  stats=stats)


# ------------------------------------------------------------------ ② 签到

def _checkin_block(span: int, now_dt: datetime) -> dict:
    """N 天成功 / 失败 / 需人工 / 未知 + 失败根因 Top3。

    成功与失败取 checkin_quality（口径真源：成功率分母、无活动不进分母、等补跑不进失败），
    「需人工 / 未知」与根因排行取 checkin_failure_reason（失败根因归类），两者都只读。
    """
    quality = checkin_quality.report(days=span, today=now_dt.date())
    summary = quality["summary"]
    reasons = checkin_failure_reason.report(days=span)
    by_reason = {item["reason"]: item for item in reasons["reasons"]}
    manual = int(by_reason.get(checkin_failure_reason.REASON_CAPTCHA_REQUIRED, {}).get("count") or 0)
    unknown = int(reasons.get("unknown_count") or 0)
    signed = int(summary.get("signed") or 0)
    failed = int(summary.get("failed") or 0)
    retrying = int(summary.get("retrying") or 0)
    no_data = bool(summary.get("no_data"))
    stats = {"days": span, "signed": signed, "failed": failed, "manual": manual,
             "unknown": unknown, "retrying": retrying, "no_activity": int(summary.get("no_activity") or 0),
             "records": int(summary.get("records") or 0),
             "success_rate": summary.get("success_rate"),
             "top_reasons": [item["reason"] for item in _top_reasons(reasons)]}

    if no_data:
        window = reasons["window"]
        return _block("checkin", UNKNOWN,
                      msg("doctor.checkin.nodata", days=span),
                      lines=[msg("doctor.checkin.nodata.line", **{"from": window["from"],
                                                                  "to": window["to"]})],
                      next_step=msg("doctor.checkin.next.run"), stats=stats)

    rate = summary.get("success_rate")
    rate_text = "未知" if rate is None else f"{round(float(rate) * 100, 1)}%"
    rate_text_en = "unknown" if rate is None else f"{round(float(rate) * 100, 1)}%"
    head = msg("doctor.checkin.head",
               prefix=msg("doctor.checkin.head.prefix", days=span,
                          records=int(summary.get("records") or 0)),
               signed=signed, failed=failed, manual=manual, unknown=unknown,
               retrying=msg("doctor.checkin.head.retrying", n=retrying) if retrying else "",
               rate=rate_text, rate_en=rate_text_en)
    lines = []
    top = _top_reasons(reasons)
    if top:
        lines.append(msg("doctor.checkin.top", n=len(top), items=mlist([
            msg("doctor.checkin.reason", label=item["label"],
                label_en=doctor_text.reason_label(item["reason"], "en"),
                count=item["count"], share=item["share_pct"]) for item in top])))
    else:
        lines.append(msg("doctor.checkin.noreason"))
    if int(summary.get("no_activity") or 0):
        lines.append(msg("doctor.checkin.noactivity", n=int(summary["no_activity"])))

    if not failed and not retrying:
        return _block("checkin", OK, head, lines=lines, next_step=msg("doctor.nothing"), stats=stats)
    step = msg(_REASON_NEXT[top[0]["reason"]]) if top and top[0]["reason"] in _REASON_NEXT else None
    if manual and step is None:
        step = msg(_REASON_NEXT[checkin_failure_reason.REASON_CAPTCHA_REQUIRED])
    return _block("checkin", ATTENTION, head, lines=lines,
                  next_step=step or msg("doctor.checkin.next.logs"), stats=stats)


def _top_reasons(reasons: dict) -> list[dict]:
    """失败根因 Top3：只取有条数的，按条数倒序（同条数按根因表的固定次序，输出稳定）。"""
    order = {reason: index for index, reason in enumerate(checkin_failure_reason.REASONS)}
    items = [item for item in reasons.get("reasons") or [] if int(item.get("count") or 0) > 0]
    items.sort(key=lambda item: (-int(item["count"]), order.get(item["reason"], 99)))
    return items[:TOP_ITEMS]


# ------------------------------------------------------------------ ③ 备份演练

def _degrade_caveat(reason) -> dict:
    """降级通过的限定语：「无法校 sha256」必须写出来，后面跟上为什么（台账里的原句，去掉重复的同一句）。

    degraded 是「结论通过、但验得浅」——只比了完整性与逐表行数，没比 sha256；不写出这一点，
    看到「通过」的人会以为这份备份跟信封备份验得一样严。
    """
    text = _clean(reason or "", 200)
    for phrase in ("，无法校验 sha256", "无法校验 sha256", "，无法校 sha256", "无法校 sha256"):
        text = text.replace(phrase, "")
    text = text.strip(" ，,。；;")
    if not text:
        return msg("doctor.drill.degraded.short")
    # 台账里的降级原因只有中文原文：英文侧给缩短的那一句（不把中文抄过去）
    return msg("doctor.drill.degraded", reason=text, reason_en="")


def _drill_block(span: int, now_dt: datetime) -> dict:
    """最近一次演练结论（四态）+ 距今天数；降级时注明「无法校 sha256」。

    读的是 backup_drill_runs 台账——手动演练（drill_ledger.record）与每日作业（backup_drill_job）
    写的是同一张表，四态标签也统一取自 backup_drill_job.STATE_LABELS，不另造说法。
    """
    row = db.one("SELECT file_name, state, conclusion, degraded, degrade_reason, differences, "
                 "started_at, message FROM backup_drill_runs ORDER BY started_at DESC, id DESC LIMIT 1")
    if row is None:
        return _block("drill", UNKNOWN,
                      msg("doctor.drill.none"),
                      lines=[msg("doctor.drill.none.line")],
                      next_step=msg("doctor.drill.none.next"),
                      stats={"runs": 0})

    state = str(row["state"] or "")
    label = backup_drill_job.STATE_LABELS.get(state, "")
    label_en = doctor_text.drill_state(state, "en")
    started = str(row["started_at"] or "")
    days_since = None
    try:
        days_since = (now_dt.date() - date.fromisoformat(started[:10])).days
    except ValueError:
        days_since = None
    stats = {"state": state, "conclusion": str(row["conclusion"] or ""),
             "differences": int(row["differences"] or 0), "degraded": bool(row["degraded"]),
             "days_since": days_since, "file": str(row["file_name"] or "")}

    if not label:
        # 台账里有行但状态码认不出来（老库 / 手工改过）：不能猜成「一致」
        return _block("drill", UNKNOWN,
                      msg("doctor.drill.badstate", state=state or "空", state_en=state or "empty"),
                      lines=[msg("doctor.drill.badstate.line", file=str(row["file_name"] or ""),
                                 started=started)],
                      next_step=msg("doctor.drill.badstate.next"), stats=stats)

    since = (msg("doctor.drill.since", days=days_since) if days_since is not None
             else msg("doctor.drill.since.unknown"))
    lines = [msg("doctor.drill.last", started=started, since=since),
             msg("doctor.drill.file", file=str(row["file_name"] or ""),
                 n=int(row["differences"] or 0))]
    degraded = bool(row["degraded"]) or state == "degraded"
    if degraded:
        lines.append(_degrade_caveat(row["degrade_reason"]))
    head = msg("doctor.drill.head", state=label, state_en=label_en,
               since=msg("doctor.drill.head.since", days=days_since) if days_since is not None else "")

    if state == "inconsistent":
        return _block("drill", ATTENTION, head, lines=lines,
                      next_step=msg("doctor.drill.next.inconsistent"), stats=stats)
    if state == "failed":
        return _block("drill", ATTENTION, head, lines=lines,
                      next_step=msg("doctor.drill.next.failed"), stats=stats)
    if degraded:
        return _block("drill", ATTENTION, head, lines=lines,
                      next_step=msg("doctor.drill.next.degraded"), stats=stats)
    if days_since is None or days_since > DRILL_STALE_DAYS:
        return _block("drill", ATTENTION, head, lines=lines,
                      next_step=msg("doctor.drill.next.stale", days=DRILL_STALE_DAYS), stats=stats)
    return _block("drill", OK, head, lines=lines, next_step=msg("doctor.nothing"), stats=stats)


# ------------------------------------------------------------------ ④ 作业调度

def _task_job_rows(threshold: int) -> list[dict]:
    """库里的任务 → 作业行（task_runs 落库，面板与命令行读到的是同一份）。

    连续失败只数 status='failed'（job_overview._from_task_runs 的口径），没有执行记录就是「从未运行」。
    """
    rows = []
    for task in db.all("SELECT id, name, enabled FROM tasks ORDER BY id"):
        try:
            record = job_overview._from_task_runs(int(task["id"])) or {}
        except Exception:                # 单条任务的执行记录读不出来，不影响其余任务
            record = {}
        streak = int(record.get("consecutive_failures") or 0)
        rows.append({"job": {"id": f"task_{int(task['id'])}", "task_id": int(task["id"]),
                             "name": str(task["name"] or "")},
                     "enabled": bool(task["enabled"]), "never_run": not record,
                     "consecutive_failures": streak, "needs_attention": streak >= threshold})
    return rows


def _system_job_rows(snapshot: dict) -> list[dict]:
    """本进程调度器快照里的常驻作业（命令行进程没有调度器，这一半天然为空）。"""
    rows = []
    for job in snapshot.get("jobs") or []:
        if job.get("task_id") is not None:           # 任务作业一律按库里的执行记录算，避免两边口径不一
            continue
        rows.append({"job": {"id": str(job.get("id") or ""), "task_id": None, "name": ""},
                     "enabled": True, "never_run": bool(job.get("never_run")),
                     "consecutive_failures": int(job.get("consecutive_failures") or 0),
                     "needs_attention": bool(job.get("needs_attention"))})
    return rows


def _jobs_block(span: int, now_dt: datetime) -> dict:
    """总数 / 从未运行 / 需关注 + 需关注的作业名，并写明数据来源与取数时间。

    为什么这样合并（2026-12-29 真机验收拓出「页面一种说法、CLI 另一种说法」）：作业清单有两半——
    常驻作业只在**服务进程**的调度器快照里，任务作业在**库里**（task_runs）。以前的实现
    「有快照就只看快照、没快照就只看任务」，于是面板与命令行对同一时刻给出两套结论，谁也不说自己是哪一半。
    现在两半都算：任务永远从库里算（两个进程必然相同），常驻作业只在有快照时补进来；
    lines 的第一行固定是「数据来源 + 取数时间」，两边都写清楚，差异因此是可预期的、不是静默的。
    """
    snapshot = job_overview.overview(now_dt)
    threshold = int(snapshot.get("attention_failures") or job_overview.attention_threshold())
    tasks = _task_job_rows(threshold)
    systems = _system_job_rows(snapshot)
    rows = tasks + systems
    attention = [row for row in rows if row["needs_attention"]]
    never = [row for row in rows if row["never_run"]]
    enabled = [row for row in tasks if row["enabled"]]
    at = now_dt.isoformat(timespec="seconds")
    stats = {"total": len(rows), "never_run": len(never), "needs_attention": len(attention),
             "scheduler_visible": bool(systems), "scheduler_jobs": len(systems),
             "scheduler_reported_total": int((snapshot.get("summary") or {}).get("total") or 0),
             "db_tasks": len(tasks), "db_enabled": len(enabled),
             "db_never_run": len([row for row in tasks if row["never_run"]]),
             "db_needs_attention": len([row for row in tasks if row["needs_attention"]]),
             "data_source": "scheduler+db" if systems else "db", "generated_at": at}

    summary = msg("doctor.jobs.summary", total=len(rows), never=len(never), attention=len(attention),
                  jobs=plural(len(rows), "job", "jobs"),
                  attention_verb="needs" if len(attention) == 1 else "need")
    source = (msg("doctor.jobs.source.scheduler", sched=len(systems)) if systems
              else msg("doctor.jobs.source.db"))
    lines = [msg("doctor.jobs.source", source=source, at=at)]
    for row in attention[:TOP_ITEMS]:
        reason = msg("doctor.jobs.reason.streak", n=row["consecutive_failures"], threshold=threshold)
        lines.append(msg("doctor.jobs.item", label=doctor_text.job_label(row["job"]),
                         label_en=doctor_text.job_label(row["job"], "en"), reason=reason,
                         reason_en=reason))
    if never:
        names = [doctor_text.job_label(row["job"]) for row in never[:TOP_ITEMS]]
        names_en = [doctor_text.job_label(row["job"], "en") for row in never[:TOP_ITEMS]]
        more = msg("doctor.jobs.never.more") if len(never) > TOP_ITEMS else ""
        lines.append(msg("doctor.jobs.never", names=mlist(names), names_en=mlist(names_en), more=more,
                         more_en=more))

    if attention:
        return _block("jobs", ATTENTION, summary, lines=lines,
                      next_step=msg("doctor.jobs.next.retry"), stats=stats)
    if not tasks and not systems:
        return _block("jobs", UNKNOWN, msg("doctor.jobs.notasks"),
                      lines=[msg("doctor.jobs.notasks.line")],
                      next_step=msg("doctor.jobs.notasks.next"), stats=stats)
    if tasks and not enabled:
        return _block("jobs", ATTENTION, msg("doctor.jobs.disabled", n=len(tasks)),
                      lines=[msg("doctor.jobs.disabled.line")],
                      next_step=msg("doctor.jobs.disabled.next"), stats=stats)
    if systems:
        lines.append(msg("doctor.jobs.ok.line"))
        return _block("jobs", OK, summary, lines=lines, next_step=msg("doctor.nothing"), stats=stats)
    # 本进程没有调度器：看得见的（任务执行记录）不代表全好，所以判未知而不是正常
    return _block("jobs", UNKNOWN, msg("doctor.jobs.unseen", n=len(enabled)),
                  lines=lines + [msg("doctor.jobs.unseen.line")],
                  next_step=msg("doctor.jobs.unseen.next"), stats=stats)


# ------------------------------------------------------------------ ⑤ 性能

def _default_sampler(samples: int = PERF_SAMPLES) -> dict:
    """进程内采样：走 ASGI 路由与处理函数，但**不起服务、不跑 lifespan**（不启动调度器）。"""
    import asyncio

    import httpx

    from ..main import app

    headers = {"X-AIC-Token": config.API_TOKEN} if config.API_TOKEN else {}

    async def run() -> dict:
        out: dict = {}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://doctor.invalid") as client:
            for key, path in PERF_ENDPOINTS:
                times: list[float] = []
                codes: list[int] = []
                error = ""
                for _ in range(max(1, int(samples))):
                    start = time.perf_counter()
                    try:
                        response = await client.get(path, headers=headers)
                    except Exception as exc:            # 采样本身失败：这一项给未知，不编耗时
                        error = f"{type(exc).__name__}"
                        break
                    times.append((time.perf_counter() - start) * 1000.0)
                    codes.append(int(response.status_code))
                median = sorted(times)[len(times) // 2] if times else None
                if not error and any(code != 200 for code in codes):
                    error = f"HTTP {sorted(set(codes))[0]}"
                out[key] = {"median_ms": round(median, 1) if median is not None else None,
                            "samples": len(times), "codes": codes, "error": error}
        return out

    return asyncio.run(run())


def _perf_block(span: int, now_dt: datetime, sampler=None) -> dict:
    """两个关键接口各采样 5 次看中位数，跟 150 ms 基线比。

    只看中位数：单次抖动在 CI 与桌面上都很常见，中位数才是「平时多快」。取不到数（采样报错 /
    非 200）就判未知——不写成 0 ms，也不写成超时失败。
    """
    measured = (sampler or _default_sampler)(PERF_SAMPLES)
    lines, stats = [], {}
    slow, missing = [], []
    for key, path in PERF_ENDPOINTS:
        entry = measured.get(key) or {}
        median = entry.get("median_ms")
        budget = PERF_BUDGET_MS[key]
        stats[key] = {"path": path, "median_ms": median, "budget_ms": budget,
                      "samples": int(entry.get("samples") or 0), "error": str(entry.get("error") or "")}
        if median is None or entry.get("error"):
            missing.append(key)
            lines.append(msg("doctor.perf.line.missing", path=path,
                             error=str(entry.get("error") or "没有样本"),
                             error_en=str(entry.get("error") or "no sample"),
                             budget=f"{budget:.0f}"))
            continue
        over = float(median) > budget
        lines.append(msg("doctor.perf.line.ok", path=path, median=f"{float(median):.1f}",
                         samples=int(entry.get("samples") or 0), budget=f"{budget:.0f}",
                         verdict=msg("doctor.perf.verdict.over") if over
                         else msg("doctor.perf.verdict.within")))
        if over:
            slow.append(key)
    if missing:
        return _block("perf", UNKNOWN,
                      msg("doctor.perf.missing", missing=len(missing), total=len(PERF_ENDPOINTS),
                          endpoints=plural(len(PERF_ENDPOINTS), "endpoint", "endpoints")),
                      lines=lines, next_step=msg("doctor.perf.missing.next"), stats=stats)
    if slow:
        return _block("perf", ATTENTION,
                      msg("doctor.perf.slow", names=mlist([dict(PERF_ENDPOINTS)[key] for key in slow])),
                      lines=lines, next_step=msg("doctor.perf.slow.next"), stats=stats)
    worst = max(float(stats[key]["median_ms"]) for key, _ in PERF_ENDPOINTS)
    return _block("perf", OK, msg("doctor.perf.ok", worst=f"{worst:.1f}"),
                  lines=lines, next_step=msg("doctor.nothing"), stats=stats)


# ------------------------------------------------------------------ 汇总

_COLLECTORS = {"credential": _credential_block, "checkin": _checkin_block,
               "drill": _drill_block, "jobs": _jobs_block}


def exit_code(report: dict) -> int:
    """0 全正常；1 有需关注项或未知项；2 采数本身出错。"""
    if report.get("failed_blocks"):
        return 2
    if all(block["status"] == OK for block in report.get("blocks") or []):
        return 0
    return 1


def _overall(blocks: list[dict], counts: dict, failed: list[str]) -> dict:
    """总览那一句：块数 + 三态计数 + （有取数出错时）点名哪几块。"""
    fragment = ""
    if failed:
        fragment = msg("doctor.overall.failed", n=len(failed),
                       blocks=plural(len(failed), "block", "blocks"),
                       names=mlist([LABELS[key] for key in failed]),
                       names_en=mlist([doctor_text.block_label(key, "en") for key in failed]))
    return msg("doctor.overall", n=len(blocks), ok=counts[OK], attention=counts[ATTENTION],
               unknown=counts[UNKNOWN], failed=fragment)


def collect(days=None, now=None, *, sampler=None) -> dict:
    """跑完五块，给一份结构化结论（Markdown 由 render 出，中文与英文各一份）。"""
    span = _clamp(days)
    now_dt = _now(now)
    blocks, failed = [], []
    for key in BLOCKS:
        try:
            if key == "perf":
                block = _perf_block(span, now_dt, sampler)
            else:
                block = _COLLECTORS[key](span, now_dt)
        except Exception as exc:                     # 一块坏掉不影响其余四块
            block = _failed(key, exc)
            failed.append(key)
        blocks.append(block)
    counts = {status: sum(1 for block in blocks if block["status"] == status) for status in STATUSES}
    overall = _overall(blocks, counts, failed)
    report = {"generated_at": now_dt.isoformat(timespec="seconds"), "days": span,
              "window": {"from": (now_dt.date() - timedelta(days=span - 1)).isoformat(),
                         "to": now_dt.date().isoformat()},
              "blocks": blocks, "failed_blocks": failed, "counts": counts,
              "overall": _clean(_r(overall, "zh"), 300),
              "overall_en": _clean(_r(overall, "en"), _en_limit(300))}
    report["exit_code"] = exit_code(report)
    return report


def render(report: dict, lang: str = "zh") -> str:
    """可以直接粘给人的 Markdown：lang="zh" 出中文那一份（默认），lang="en" 出英文那一份。"""
    lang = "en" if str(lang).lower() == "en" else "zh"
    english = lang == "en"
    overall = (report.get("overall_en") if english else report.get("overall")) or ""
    head = msg("doctor.md.title", days=report.get("days"), at=report.get("generated_at"))
    lines = [_r(head, lang), "",
             _r(msg("doctor.md.overview", overall=overall, exit=report.get("exit_code")), lang), ""]
    for index, block in enumerate(report.get("blocks") or [], start=1):
        label = (block.get("label_en") if english else block.get("label")) or ""
        status = (block.get("status_text_en") if english else block.get("status_text")) or ""
        summary = (block.get("summary_en") if english else block.get("summary")) or ""
        claims = (block.get("lines_en") if english else block.get("lines")) or []
        next_step = (block.get("next_step_en") if english else block.get("next_step")) or ""
        lines.append(_r(msg("doctor.md.block", index=index, label=label, status=status), lang))
        lines.append(summary)
        for item in claims:
            lines.append(f"- {item}")
        if next_step:
            lines.append(_r(msg("doctor.md.next", step=next_step), lang))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
