"""一键诊断：把散在五个地方的结论合成一条命令的结果（凭据 / 签到 / 备份演练 / 作业 / 性能）。

为什么（2026-12-29）：从前要判断「这台机器现在怎么样」，得分别跑体检（services.health_report）、
看演练台账、看告警未读、看作业总览、再手动量两个接口的耗时——五次取数、五套说法。
本模块只做聚合与排版，**取数一律调用既有服务，不另算一套**：

  · 凭据未读与需处理项   → services.cred_alert_center（summary(sync=False) / collect，只读）；
  · 签到成功 / 失败 / 根因 → services.checkin_quality + services.checkin_failure_reason（口径真源）；
  · 备份演练最近一次结论 → backup_drill_runs 台账（drill_ledger 写的同一张表）+ services.backup_drill_job 的四态标签；
  · 作业调度            → services.job_overview（/api/jobs/overview 的底层实现）；
  · 关键接口耗时        → 进程内 ASGI 采样 /api/accounts 与 /api/checkins/daily，各取中位数。

三态（每块有且只有一个，**未知既不当正常也不当失败**）：

  ok        正常    —— 取到了数，且没有需要人处理的东西；
  attention 需关注  —— 取到了数，且有需要人处理的东西，后面跟一句可执行下一步；
  unknown   未知    —— 这块没取到 / 没有样本 / 该看的对象不存在（例如还没跑过演练）。

退出码：0 五块全正常；1 有需关注项或未知项（未知不能当 0）；2 采数本身出错（输出里点名哪块没取到）。

安全：只写账号别名与平台名；平台原文过 runlog.redact；不读、不写、不回传任何令牌、Cookie、凭据路径，
结构化输出里也不出现 credential_ref 之类的字段名。
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta

from .. import config, db
from . import (backup_drill_job, checkin_failure_reason, checkin_quality, cred_alert_center,
               job_overview, runlog)

OK = "ok"
ATTENTION = "attention"
UNKNOWN = "unknown"
STATUSES = (OK, ATTENTION, UNKNOWN)
STATUS_TEXT = {OK: "正常", ATTENTION: "需关注", UNKNOWN: "未知"}

BLOCKS = ("credential", "checkin", "drill", "jobs", "perf")
LABELS = {"credential": "凭据", "checkin": "签到", "drill": "备份演练", "jobs": "作业调度",
          "perf": "性能"}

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

#: 每类凭据问题的兜底下一步（credential_watch 给了 action_label 就用它，这里只补空缺）
_KIND_NEXT = {
    cred_alert_center.NO_SESSION: "打开官方客户端重新登录这个账号",
    cred_alert_center.EXPIRED: "重新登录或换一份能用的 refreshToken",
    cred_alert_center.RENEW_FAILED: "先看网络 / 代理，再手动续期一次",
    cred_alert_center.EXPIRING_SOON: "到期前续期一次（或打开自动续期）",
}

#: 失败根因 → 下一步（与 checkin_failure_reason.REASONS 对齐；没登记的就给通用一句）
_REASON_NEXT = {
    checkin_failure_reason.REASON_CREDENTIAL_EXPIRED: "打开官方客户端重登该平台账号",
    checkin_failure_reason.REASON_CAPTCHA_REQUIRED: "由本人到官方客户端完成一次人工验证后再签",
    checkin_failure_reason.REASON_RATE_LIMITED: "错开时间再跑，别连续触发（等冷却或换时段）",
    checkin_failure_reason.REASON_TIMEOUT: "稍后重跑；连续超时看网络与代理",
    checkin_failure_reason.REASON_GATEWAY_5XX: "平台侧故障，等一段时间再重跑",
    checkin_failure_reason.REASON_UPSTREAM_ERROR: "稍后重跑；持续失败看运行日志里该账号的原文",
    checkin_failure_reason.REASON_UNSUPPORTED: "该平台没有签到接口，属正常，不用处理",
    checkin_failure_reason.REASON_UNKNOWN: "看运行日志里该账号的平台原文，再补一条判据",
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


def _block(key: str, status: str, summary: str, *, lines=None, next_step: str = "",
           stats=None, error: str = "") -> dict:
    """一块结论：三态 + 一句结论 + 若干条明细 + 一句可执行下一步。"""
    if status not in STATUSES:
        raise ValueError(f"未知的三态取值：{status!r}")
    return {"key": key, "label": LABELS[key], "status": status, "status_text": STATUS_TEXT[status],
            "summary": _clean(summary, 300), "lines": [str(item) for item in (lines or [])],
            "next_step": _clean(next_step, 200) if next_step else "", "stats": stats or {},
            "error": error}


def _failed(key: str, exc: BaseException) -> dict:
    """这一块自己取数出错：记成未知并点名，退出码据此给 2（「看不到」不等于「没问题」）。"""
    runlog.warn("doctor", f"一键诊断：{LABELS[key]}这一类取数出错（{type(exc).__name__}）")
    name = type(exc).__name__
    return _block(key, UNKNOWN,
                  f"{LABELS[key]}这块没取到：取数时出错（{name}），所以既不能判正常也不能判失败",
                  next_step=f"先修这块的取数（运行日志里有堆栈），改完再跑一次 doctor",
                  error=name)


# ------------------------------------------------------------------ ① 凭据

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

    if not items:
        summary = f"未读告警 {unread} 条，当前没有要处理的凭据问题"
        return _block("credential", OK, summary, next_step="无需处理",
                      stats={"unread": unread, "needs_attention": 0, "no_session": 0,
                             "expired": 0, "renew_failed": 0, "expiring_soon": 0})

    summary = (f"未读告警 {unread} 条；当前需处理 {len(items)} 项"
               f"（登录失效 {no_session}、凭据已失效 {expired}、续期失败 {renew}、即将到期 {expiring}）")

    def urgency(item):
        kind = str(item.get("kind") or "")
        rank = _KIND_RANK.get(kind, len(_KIND_RANK))
        hours = item.get("expires_in_hours")
        try:
            left = float(hours) if hours is not None else float("inf")
        except (TypeError, ValueError):
            left = float("inf")
        return (rank, left, -int(item.get("account_id") or 0))

    lines = []
    for item in sorted(items, key=urgency)[:TOP_ITEMS]:
        kind = str(item.get("kind") or "")
        who = _clean(item.get("alias") or f"#{item.get('account_id')}", 32)
        platform = _clean(item.get("platform") or "", 24)
        label = cred_alert_center.KIND_LABELS.get(kind, kind or "未知问题")
        reason = _clean(item.get("reason_text") or "", 120)
        step = _clean(item.get("action_label") or "", 60) or _KIND_NEXT.get(kind, "")
        head = f"{who}（{platform}）：{label}" if platform else f"{who}：{label}"
        lines.append(f"{head}" + (f"，{reason}" if reason else "") + (f" → 下一步：{step}" if step else ""))
    if len(items) > TOP_ITEMS:
        lines.append(f"另有 {len(items) - TOP_ITEMS} 项未列出，详见面板首页告警条")
    first = sorted(items, key=urgency)[0]
    next_step = (_clean(first.get("action_label") or "", 60)
                 or _KIND_NEXT.get(str(first.get("kind") or ""), "到面板首页告警条逐条处理"))
    return _block("credential", ATTENTION, summary, lines=lines, next_step=next_step,
                  stats={"unread": unread, "needs_attention": len(items), "no_session": no_session,
                         "expired": expired, "renew_failed": renew, "expiring_soon": expiring})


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
        return _block("checkin", UNKNOWN,
                      f"近 {span} 天没有能判定结论的签到记录（未知：既不是成功也不是失败）",
                      lines=[f"窗口 {reasons['window']['from']} ~ {reasons['window']['to']} 内没有可判定的记录"],
                      next_step="先跑一次签到（面板「立即签到」或 python -m app.cli checkin）",
                      stats=stats)

    rate = summary.get("success_rate")
    rate_text = "未知" if rate is None else f"{round(float(rate) * 100, 1)}%"
    head = (f"近 {span} 天 {int(summary.get('records') or 0)} 条记录：成功 {signed}、失败 {failed}"
            f"（其中需人工 {manual}、未识别 {unknown}）"
            + (f"、等补跑 {retrying}" if retrying else "") + f"；成功率 {rate_text}")
    lines = []
    top = _top_reasons(reasons)
    if top:
        lines.append("失败根因 Top%d：" % len(top) + "、".join(
            f"{item['label']} {item['count']} 条（{item['share_pct']}%）" for item in top))
    else:
        lines.append("失败根因：窗口内没有失败记录")
    if int(summary.get("no_activity") or 0):
        lines.append(f"另有 {int(summary['no_activity'])} 条无活动记录（平台本期没有签到活动，不进成功率分母）")

    if not failed and not retrying:
        return _block("checkin", OK, head, lines=lines, next_step="无需处理", stats=stats)
    step = _REASON_NEXT.get(top[0]["reason"], "") if top else ""
    if manual and not step:
        step = _REASON_NEXT[checkin_failure_reason.REASON_CAPTCHA_REQUIRED]
    return _block("checkin", ATTENTION, head, lines=lines,
                  next_step=step or "看运行日志里这些账号的平台原文", stats=stats)


def _top_reasons(reasons: dict) -> list[dict]:
    """失败根因 Top3：只取有条数的，按条数倒序（同条数按根因表的固定次序，输出稳定）。"""
    order = {reason: index for index, reason in enumerate(checkin_failure_reason.REASONS)}
    items = [item for item in reasons.get("reasons") or [] if int(item.get("count") or 0) > 0]
    items.sort(key=lambda item: (-int(item["count"]), order.get(item["reason"], 99)))
    return items[:TOP_ITEMS]


# ------------------------------------------------------------------ ③ 备份演练

def _degrade_caveat(reason) -> str:
    """降级通过的限定语：「无法校 sha256」必须写出来，后面跟上为什么（台账里的原句，去掉重复的同一句）。

    degraded 是「结论通过、但验得浅」——只比了完整性与逐表行数，没比 sha256；不写出这一点，
    看到「通过」的人会以为这份备份跟信封备份验得一样严。
    """
    text = _clean(reason or "", 200)
    for phrase in ("，无法校验 sha256", "无法校验 sha256", "，无法校 sha256", "无法校 sha256"):
        text = text.replace(phrase, "")
    text = text.strip(" ，,。；;")
    return "降级通过：无法校 sha256" + (f" —— {text}" if text else "")


def _drill_block(span: int, now_dt: datetime) -> dict:
    """最近一次演练结论（四态）+ 距今天数；降级时注明「无法校 sha256」。

    读的是 backup_drill_runs 台账——手动演练（drill_ledger.record）与每日作业（backup_drill_job）
    写的是同一张表，四态标签也统一取自 backup_drill_job.STATE_LABELS，不另造说法。
    """
    row = db.one("SELECT file_name, state, conclusion, degraded, degrade_reason, differences, "
                 "started_at, message FROM backup_drill_runs ORDER BY started_at DESC, id DESC LIMIT 1")
    if row is None:
        return _block("drill", UNKNOWN,
                      "演练状态未知：台账里还没有任何结论（没演练过 ≠ 备份可用）",
                      lines=["backup_drill_runs 里没有记录：手动演练与每日演练都没跑过"],
                      next_step="先跑一次演练：python -m app.tools.backup_drill <备份文件>",
                      stats={"runs": 0})

    state = str(row["state"] or "")
    label = backup_drill_job.STATE_LABELS.get(state, "")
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
                      f"最近一次演练的状态码 {state or '空'} 认不出来，无法判断结论",
                      lines=[f"文件 {str(row['file_name'] or '')}，开始于 {started}"],
                      next_step="再跑一次演练刷新台账", stats=stats)

    lines = [f"最近一次演练：{started}（{f'距今 {days_since} 天' if days_since is not None else '距今天数未知'}）",
             f"文件：{str(row['file_name'] or '')}；差异 {int(row['differences'] or 0)} 条"]
    degraded = bool(row["degraded"]) or state == "degraded"
    if degraded:
        lines.append(_degrade_caveat(row["degrade_reason"]))
    head = f"最近一次结论：{label}" + (f"，距今 {days_since} 天" if days_since is not None else "")

    if state == "inconsistent":
        return _block("drill", ATTENTION, head, lines=lines,
                      next_step="按差异条数核对那份备份，必要时重新导出一份", stats=stats)
    if state == "failed":
        return _block("drill", ATTENTION, head, lines=lines,
                      next_step="先重跑一次演练；仍失败就看演练报错（文件损坏 / 口令不对）", stats=stats)
    if degraded:
        return _block("drill", ATTENTION, head, lines=lines,
                      next_step="改用带 manifest 的信封备份，才能校 sha256（这次只验了行数与完整性）",
                      stats=stats)
    if days_since is None or days_since > DRILL_STALE_DAYS:
        return _block("drill", ATTENTION, head, lines=lines,
                      next_step=f"结论超过 {DRILL_STALE_DAYS} 天没更新，先跑一次演练", stats=stats)
    return _block("drill", OK, head, lines=lines, next_step="无需处理", stats=stats)


# ------------------------------------------------------------------ ④ 作业调度

def _jobs_block(span: int, now_dt: datetime) -> dict:
    """总数 / 从未运行 / 需关注 + 需关注的作业名。

    作业清单来自调度器快照（job_overview.overview）。命令行进程没有起调度器时清单是空的：
    此时不能判「正常」，改从任务执行记录（job_overview._from_task_runs，与总览同一个口径）看
    有没有**确实**需要关注的：有就报需关注（这是已知的坏），没有就报未知（看得见的不代表全好）。
    """
    snapshot = job_overview.overview(now_dt)
    summary = snapshot["summary"]
    total = int(summary.get("total") or 0)
    stats = {"total": total, "never_run": int(summary.get("never_run") or 0),
             "needs_attention": int(summary.get("needs_attention") or 0),
             "scheduler_visible": total > 0}
    if total:
        attention_jobs = [job for job in snapshot["jobs"] if job.get("needs_attention")]
        head = (f"共 {total} 个作业：从未运行 {stats['never_run']} 个、需关注 {stats['needs_attention']} 个")
        lines = [f"· {job.get('label') or job.get('id')}：{job.get('attention_reason') or '需关注'}"
                 for job in attention_jobs[:TOP_ITEMS]]
        never = [job.get("label") or job.get("id") for job in snapshot["jobs"] if job.get("never_run")]
        if never:
            lines.append("从未运行：" + "、".join(str(name) for name in never[:TOP_ITEMS])
                         + (" 等" if len(never) > TOP_ITEMS else ""))
        if stats["needs_attention"]:
            return _block("jobs", ATTENTION, head, lines=lines,
                          next_step="到面板「作业」页看那次失败的原因再重试", stats=stats)
        return _block("jobs", OK, head, lines=lines or ["全部作业都有运行记录，没有连续失败"],
                      next_step="无需处理", stats=stats)

    # 调度器快照不可用：退回任务执行记录看有没有确定的问题
    tasks = db.all("SELECT id, name, enabled FROM tasks ORDER BY id")
    enabled = [task for task in tasks if task["enabled"]]
    threshold = job_overview.attention_threshold()
    stats.update({"tasks": len(tasks), "enabled": len(enabled), "attention_failures": threshold})
    if not tasks:
        return _block("jobs", UNKNOWN,
                      "本进程没有调度器快照，库里也没有任何任务：作业状态未知",
                      lines=["作业清单来自调度器，命令行进程没有起调度器"],
                      next_step="在服务进程里看面板「作业」页；或先建一个定时签到任务", stats=stats)
    problems = []
    for task in enabled:
        try:
            record = job_overview._from_task_runs(int(task["id"])) or {}
        except Exception:            # 单条任务的执行记录读不出来，不影响其余任务
            continue
        streak = int(record.get("consecutive_failures") or 0)
        if streak >= threshold:
            problems.append(f"· {task['name']}：连续失败 {streak} 次（阈值 {threshold}）")
    if problems:
        return _block("jobs", ATTENTION,
                      f"调度器快照不可用；从任务执行记录看有 {len(problems)} 个任务连续失败",
                      lines=problems[:TOP_ITEMS] + ["作业清单本身要看面板「作业」页（本进程没有调度器）"],
                      next_step="到面板「任务」页看失败原因，修好后再跑一次", stats=stats)
    if not enabled:
        return _block("jobs", ATTENTION,
                      f"{len(tasks)} 个任务里没有启用的，签到不会被自动调度",
                      lines=["任务全部处于停用状态"],
                      next_step="到面板「任务」页启用或新建一个定时签到任务", stats=stats)
    return _block("jobs", UNKNOWN,
                  f"本进程没有调度器快照，{len(enabled)} 个启用任务的执行记录里也没看到连续失败"
                  "（看得见的不代表全好，所以判未知而不是正常）",
                  lines=["作业清单来自调度器：命令行进程没有起调度器，改用任务执行记录"],
                  next_step="在服务进程里看面板「作业」页确认排期与下次运行", stats=stats)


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
            lines.append(f"{path}：未取到耗时（{entry.get('error') or '没有样本'}，预算 {budget:.0f} ms）")
            continue
        verdict = "超出预算" if float(median) > budget else "在预算内"
        lines.append(f"{path}：中位数 {float(median):.1f} ms（{int(entry.get('samples') or 0)} 次采样，"
                     f"预算 {budget:.0f} ms，{verdict}）")
        if float(median) > budget:
            slow.append(key)
    if missing:
        return _block("perf", UNKNOWN,
                      f"{len(missing)}/{len(PERF_ENDPOINTS)} 个接口没取到耗时：未知（不是慢，也不是快）",
                      lines=lines, next_step="确认服务能起来 / 鉴权配置正常，再跑一次 doctor",
                      stats=stats)
    if slow:
        names = "、".join(dict(PERF_ENDPOINTS)[key] for key in slow)
        return _block("perf", ATTENTION, f"{names} 的中位数超过 150 ms 基线", lines=lines,
                      next_step="先看账号数与记录数是否过大，再看运行日志里这两次请求的耗时", stats=stats)
    worst = max(float(stats[key]["median_ms"]) for key, _ in PERF_ENDPOINTS)
    return _block("perf", OK, f"两个关键接口中位数都在 150 ms 基线内（最慢 {worst:.1f} ms）",
                  lines=lines, next_step="无需处理", stats=stats)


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


def collect(days=None, now=None, *, sampler=None) -> dict:
    """跑完五块，给一份结构化结论（Markdown 由 render 出）。"""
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
    report = {"generated_at": now_dt.isoformat(timespec="seconds"), "days": span,
              "window": {"from": (now_dt.date() - timedelta(days=span - 1)).isoformat(),
                         "to": now_dt.date().isoformat()},
              "blocks": blocks, "failed_blocks": failed, "counts": counts, "overall": ""}
    report["overall"] = (f"{len(blocks)} 块里正常 {counts[OK]}、需关注 {counts[ATTENTION]}、未知 {counts[UNKNOWN]}"
                         + (f"；取数出错 {len(failed)} 块（{'、'.join(LABELS[key] for key in failed)}）"
                            if failed else ""))
    report["exit_code"] = exit_code(report)
    return report


def render(report: dict) -> str:
    """可以直接粘给人的中文 Markdown。"""
    counts = report.get("counts") or {}
    lines = [f"# 一键诊断（近 {report.get('days')} 天｜{report.get('generated_at')}）", "",
             f"总览：{report.get('overall')}；退出码 {report.get('exit_code')}", ""]
    for index, block in enumerate(report.get("blocks") or [], start=1):
        lines.append(f"## {index}. {block['label']} · {block['status_text']}")
        lines.append(block["summary"])
        for item in block.get("lines") or []:
            lines.append(f"- {item}")
        if block.get("next_step"):
            lines.append(f"下一步：{block['next_step']}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
