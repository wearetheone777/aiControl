"""一键体检报告：凭据 / 签到 / 账目 / 到期 / 作业 / 通知六类一次取齐，输出能直接粘给人的 Markdown。

为什么（2026-12-28）：用户问「项目怎么样了」，以前得在凭据、签到、账目、到期、作业、通知六个页面各翻一遍。
本模块只做聚合与排版，判定一律复用既有服务（不另算一套、不发请求、不发通知、不改一行）：

  · 凭据状态 / 最后成功鉴权 / 近 N 天成功率 / 余额来源 → services.account_health；
  · 分平台成功率 / 失败分类 / 耗时 / 上期对比   → services.checkin_quality；
  · 账目异常清单                              → services.audit_items；
  · 未来 N 天到期                             → services.expiry_forecast；
  · 作业周期 / 下次运行 / 连续失败 / partial     → services.job_overview；
  · 未送达与原因                               → services.notifier.history。

多语言（2026-12-29）：面向用户的整句不再在这里拼。每个结论句、每条「什么事 / 该怎么办」、末尾的建议动作，
都先说成一条消息（services/report_text 的 code + 参数），再由那一张表渲染成中文与英文两份成品：

  · conclusion / what / advice 仍是中文成品（接口字段与 Markdown 的老口径，逐字等于改动前）；
  · conclusion_en / what_en / advice_en 是同一句的英文成品，英文界面直接用它；
  · conclusion_msg / what_msg / advice_msg 给结构化 code + 参数，页面与以后的界面按语言自己渲染。

口径（与 docs/UNKNOWN-ZERO-AUDIT.md 一致）：拿不到、没样本一律写「未知 / 无样本」，绝不写 0；
六类都正常就在抬头写明「六类均正常」，不凑条目。

安全：只写账号别名与平台名；所有文本出口先过 runlog.redact，再抹掉 Bearer / Basic 凭据头与凭据文件路径；
不读、不写、不回传任何令牌、Cookie、凭据路径或 credential_ref。

长度：整篇 ≤ MAX_CHARS（2000）字；超了先撤「最不重要的条目」，六节结论一条都不删（中英各自算各自的长度）。
"""
from __future__ import annotations

import re
import subprocess
from datetime import date, datetime, timedelta

from .. import config
from ..adapters import registry
from . import (account_health, audit_items, checkin_quality, checkin_tally, expiry_forecast,
               job_overview, notifier, report_text, runlog)
from .report_text import mlist, msg, plural

SECTION_ORDER = ("credential", "checkin", "ledger", "expiry", "jobs", "notify")
#: 节名（中文这一份仍是接口里的 label 字段，英文在 services/report_text.SECTION_LABELS）
SECTION_LABELS = {key: report_text.SECTION_LABELS[key][0] for key in SECTION_ORDER}
DEFAULT_DAYS = 7
MAX_DAYS = 30
TOP_N = 3                 # 每节「最需处理」最多列几条
MAX_CHARS = 2000          # 整篇上限（可直接粘进聊天框的量级）
MAX_ADVICE = 5            # 末尾「建议动作」最多几条
UNKNOWN = "未知"
NO_SAMPLE = "无样本"

#: 账目类的问题严重度（与 audit_items._PRIORITY 同序，数字大 = 更要先看）
_LEDGER_RANK = {"duplicate_ledger": 5, "late_reward_pending": 4, "missing_ledger": 3,
                "diff_over_threshold": 2, "unknown_balance": 1}

#: 凭据文件路径 / Bearer 头的兜底：redact() 已经把值抹了，这里连「哪种东西」都不留。
#: 只认真正的文件名（credentials.json / auth.json / cookies.db / 私钥），别把 credential_watch 这类事件名也抹了。
_PATH_MARK = re.compile(r"[\w./\\~:-]*(?:credential_store|credentials?\.json|auth\.json"
                        r"|cookies?\.(?:json|sqlite3?|db)|\.secret\.key)[\w./\\~:-]*", re.IGNORECASE)
_AUTH_HEAD = re.compile(r"\b(?:Bearer|Basic)\s+\*{3}", re.IGNORECASE)


def _now(now=None) -> datetime:
    """报告的「现在」：统一成本地 naive datetime（与 config.now / 库里存的一致）。"""
    current = now or config.now()
    return current.replace(tzinfo=None) if current.tzinfo is not None else current


def _clean(text, limit: int = 120) -> str:
    """一行可外发文本：脱敏（令牌 / 值 / 凭据头 / 凭据路径）+ 压成一行 + 截断。"""
    plain = runlog.redact(str(text or ""))
    plain = _AUTH_HEAD.sub("***", plain)
    plain = _PATH_MARK.sub("***", plain)
    plain = " ".join(plain.split())
    return plain if len(plain) <= limit else plain[: max(0, limit - 1)].rstrip(" ，,。；;") + "…"


def _clamp(days) -> int:
    try:
        number = int(days)
    except (TypeError, ValueError):
        return DEFAULT_DAYS
    return min(max(number, 1), MAX_DAYS)


def _version() -> dict:
    """代码版本：能取到 git HEAD 就带上，取不到（没装 git / 不是仓库 / 安卓壳）就整个跳过。"""
    try:
        done = subprocess.run(["git", "-C", str(config.BASE_DIR.parent), "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return {}
    rev = (done.stdout or "").strip() if done.returncode == 0 else ""
    return {"git": rev} if rev else {}


def _say(node: dict, limit: int = 120) -> dict:
    """一条面向用户的消息：code + 参数，加上中文成品与英文成品。

    三份东西缺一不可——页面按语言取成品，程序与测试认 code + 参数（不再靠正则去猜一句中文长句）。
    英文比中文占地方（同一个意思要多 6 成字符），所以英文那一份按 1.8 倍放宽截断，避免半句话被砍掉。
    """
    return {"code": node["code"], "params": node["params"],
            "text": _clean(report_text.render(node), limit),
            "text_en": _clean(report_text.render(node, "en"), max(limit, int(round(limit * 1.8))))}


def _item(rank, who, what, advice, *, who_en=None) -> dict:
    """一条「最需处理」：谁（数据，不翻）+ 什么事 + 该怎么办（后两者都是消息）。"""
    said_what = _say(what, 150)
    said_advice = _say(advice, 80)
    return {"rank": round(float(rank), 4),
            "who": _clean(who, 36), "who_en": _clean(who if who_en is None else who_en, 36),
            "what": said_what["text"], "what_en": said_what["text_en"],
            "what_msg": {"code": said_what["code"], "params": said_what["params"]},
            "advice": said_advice["text"], "advice_en": said_advice["text_en"],
            "advice_msg": {"code": said_advice["code"], "params": said_advice["params"]}}


def _section(key: str, message: dict, stats: dict, items: list, *, status: str | None = None) -> dict:
    """一节：一句结论 + 关键数字 + 最需处理的前 TOP_N 条（按 rank 从大到小）。"""
    ordered = sorted(items, key=lambda item: item["rank"], reverse=True)
    if status is None:
        status = "attention" if ordered else "ok"
    said = _say(message, 120)
    return {"key": key, "label": SECTION_LABELS[key], "label_en": report_text.SECTION_LABELS[key][1],
            "status": status, "conclusion": said["text"], "conclusion_en": said["text_en"],
            "conclusion_msg": {"code": said["code"], "params": said["params"]},
            "stats": stats, "items": ordered[:TOP_N], "count": len(ordered)}


def _failed(key: str, exc: BaseException) -> dict:
    """这一类自己检查出错：记一条问题，而不是当成 0（「看不到」不等于「没问题」）。"""
    runlog.warn("health", f"一键体检：{SECTION_LABELS[key]}这一类检查出错（{type(exc).__name__}）")
    error = type(exc).__name__
    return _section(key, msg("section.failed", label=msg(f"section.{key}"), error=error), {},
                    [_item(999, "", msg("section.failed.what", error=error), msg("section.failed.advice"))],
                    status="unknown")


# ------------------------------------------------------------------ 六类

def _credential_section(now_dt: datetime, days: int) -> dict:
    rep = account_health.overview(days=days, now=now_dt)
    counts = rep["counts"]
    by_state = counts["by_state"]
    total = int(counts["total"])
    revoked = int(by_state.get("revoked", 0))
    stale = int(by_state.get("stale", 0))
    transient = int(by_state.get("transient", 0))
    unknown_state = int(by_state.get("unknown", 0))
    needs = int(counts["needs_attention"])
    if total == 0:
        message = msg("credential.none")
        status = "unknown"
    else:
        message = msg("credential.summary", total=total, alive=int(by_state.get("alive", 0)),
                      revoked=revoked, stale=stale, transient=transient, needs=needs,
                      account_plural=plural(total, "account", "accounts"),
                      unknown=msg("credential.summary.unknown", n=unknown_state) if unknown_state else None)
        status = "attention" if needs else "ok"
    items = []
    for entry in rep["accounts"]:
        if not entry["needs_attention"]:
            continue
        state = str(entry["credential_state"])
        # 严重度：已吊销 > 疑似吊销 > 临时失败（account_health 的 severity 反过来，数字越小越重；
        # 已吊销的 severity 是 0，不能用 or 兜底——0 会被当成「没给」）
        severity = entry.get("severity")
        severity = account_health.SEVERITY_OTHER if severity is None else int(severity)
        rank = 100 - severity
        since = entry.get("days_since_auth_ok")
        rank += 0.0 if since is None else min(float(since), 30.0) / 100.0
        reason = entry.get("attention_reason") or entry.get("credential_reason") or ""
        state_code = state if state in ("revoked", "stale", "transient") else "unknown"
        what = msg(f"credential.item.{state_code}", reason=reason) if reason else msg("credential.item.generic")
        advice = msg(f"credential.advice.{state}") if state in ("revoked", "stale", "transient") \
            else msg("credential.advice.default")
        platform_name = str(entry["platform_name"])
        items.append(_item(rank, f"{entry['alias']}（{platform_name}）", what, advice,
                           who_en=f"{entry['alias']} ({report_text.platform_en(platform_name)})"))
    stats = {"total": total, "revoked": revoked, "stale": stale, "transient": transient,
             "unknown_state": unknown_state, "needs_attention": needs,
             "unknown_balance": int(counts["unknown_balance"]),
             "unknown_checkin_rate": int(counts["unknown_checkin_rate"])}
    return _section("credential", message, stats, items, status=status)


def _pct(value) -> str:
    return UNKNOWN if value is None else f"{round(float(value) * 100, 1)}%"


def _today_checkin(now_dt: datetime) -> tuple[dict, dict]:
    """今天的一行结论（消息）+ 数字（全部来自 checkin_tally，与首页统计卡 / 待办是同一个数）。

    为什么单独给「今天」一行：这一节原来只有「近 N 天」的窗口数字（走 checkin_quality，只算
    在册非演示账号），首页统计卡与待办又各用自己的 SQL，于是同一页出现 1 / 2 / 5 三个
    互相矛盾的数字（2026-12-28 真实界面验收）。窗口数字仍看 checkin_quality，但「今天」
    这一行必须和统计卡、待办对得上，所以只调 checkin_tally.day()。
    """
    tally = checkin_tally.day(now_dt.date().isoformat())
    active, deleted = tally["active"], tally["deleted"]
    stats = {"accounts": int(active["accounts"]), "signed": int(active["signed"]),
             "failed": int(active["failed"]), "retrying": int(active["retrying"]),
             "not_run": int(active["not_run"]), "no_activity": int(active["no_activity"]),
             "concluded_not_signed": int(active["concluded_not_signed"]),
             "not_succeeded": int(active["not_succeeded"]),
             "stale_ignored": int(active["stale_ignored"]),
             "deleted_records": int(deleted["records"]),
             "inactive_accounts": int(tally["inactive"]["accounts"])}
    if not active["accounts"]:
        return msg("checkin.today.none"), stats
    # 分项文字与待办、首页统计卡同源（checkin_tally.BREAKDOWN_PARTS），这里只挑非 0 的项
    parts = [msg(f"checkin.part.{state}", n=int(active[state])) for state in ("failed", "retrying", "no_activity")
             if int(active.get(state) or 0)]
    accounts = int(active["accounts"])
    return msg("checkin.today", accounts=accounts, signed=int(active["signed"]),
               concluded=int(active["concluded_not_signed"]),
               account_plural=plural(accounts, "account", "accounts"),
               parts=msg("checkin.today.parts", items=mlist(parts)) if parts else None,
               not_run=msg("checkin.today.not_run", n=int(active["not_run"])) if int(active["not_run"]) else None,
               deleted=msg("checkin.today.deleted", n=int(deleted["records"]),
                           account_plural=plural(int(deleted["records"]), "account", "accounts"))
               if int(deleted["records"]) else None), stats


def _checkin_section(now_dt: datetime, days: int) -> dict:
    rep = checkin_quality.report(days=days, today=now_dt.date())
    summary = rep["summary"]
    rate = summary["success_rate"]
    no_data = bool(summary["no_data"])
    failed = int(summary["failed"])
    today_msg, today_stats = _today_checkin(now_dt)
    if no_data:
        message = msg("checkin.nodata", today=today_msg, days=days,
                      no_activity=int(summary["no_activity"]))
        status = "unknown"
    else:
        # 窗口口径是在册（含停用 / 失效），今天口径是「在册且启用」：写清范围，避免两个数看着打架
        delta = summary.get("success_rate_delta")
        if delta is None:
            delta_msg = msg("checkin.delta.none")
        else:
            delta_msg = msg("checkin.delta", sign="+" if delta >= 0 else "", pct=round(float(delta) * 100, 1))
        message = msg("checkin.window", today=today_msg, days=days, rate=_pct(rate),
                      signed=int(summary["signed"]), attempts=int(summary["attempt_records"]),
                      failed=failed, delta=delta_msg)
        status = "attention" if (failed or today_stats["concluded_not_signed"]) else "ok"
    items = []
    for platform in rep["platforms"]:
        count = int(platform["failed"])
        if not count:
            continue
        platform_rate = platform["success_rate"]
        rank = count * 100 + (0 if platform_rate is None else (1 - float(platform_rate)) * 50)
        kinds = {key: value for key, value in (platform.get("failure_kinds") or {}).items() if value}
        kind_parts = []
        for key in sorted(kinds, key=lambda key: -kinds[key]):
            if key in report_text.CHECKIN_KIND:
                kind_parts.append(msg(f"checkin.kind.{key}", n=int(kinds[key])))
            else:
                # 认不出的分类：中文照原样带上分类码（不丢信息），英文给「other」
                kind_parts.append(msg("checkin.kind.other", n=int(kinds[key]), label=key))
        name = platform.get("platform_name") or platform.get("platform") or "未知平台"
        items.append(_item(rank, name,
                           msg("checkin.item.what", count=count, rate=_pct(platform_rate),
                               kinds=msg("checkin.item.kinds", items=mlist(kind_parts)) if kind_parts else None),
                           msg("checkin.advice"),
                           who_en=report_text.platform_en(name)))
    duration = summary.get("duration") or {}
    stats = {"success_rate": rate, "attempt_records": int(summary["attempt_records"]),
             "failed": failed, "no_activity": int(summary["no_activity"]), "no_data": no_data,
             "previous_success_rate": summary.get("previous_success_rate"),
             "delta": summary.get("success_rate_delta"),
             "platforms": len(rep["platforms"]),
             # 「今天」这一行与首页统计卡 / 待办同源（checkin_tally.day），窗口数字仍来自 checkin_quality
             "today": today_stats,
             # 耗时口径：只认 detail.exec_ms（单次执行段），不拿含排队与重试等待的起止区间凑数
             "duration_source": duration.get("source"),
             "avg_ms": duration.get("avg_ms"), "p95_ms": duration.get("p95_ms"),
             "duration_samples": duration.get("samples"),
             "duration_missing": duration.get("missing")}
    return _section("checkin", message, stats, items, status=status)


def _ledger_section(now_dt: datetime, days: int) -> dict:
    span = max(1, min(int(days), audit_items.MAX_RANGE_DAYS))
    today = now_dt.date()
    out = audit_items.collect(day_from=(today - timedelta(days=span - 1)).isoformat(),
                              day_to=today.isoformat())
    summary = out["summary"]
    checked = int(summary["checked"])
    issues = [item for item in out["items"] if item["kind"] != "ok"]
    day_word = plural(checked, "account-day", "account-days")
    if checked == 0:
        message = msg("ledger.none", days=span)
        status = "unknown"
    elif not issues:
        message = msg("ledger.ok", days=span, checked=checked, day_plural=day_word)
        status = "ok"
    else:
        detail = [msg(f"ledger.count.{key}", n=value) for key, value in summary["by_kind"].items()
                  if value and key in audit_items.KINDS]
        message = msg("ledger.issues", days=span, checked=checked, count=len(issues),
                      detail=mlist(detail), day_plural=day_word,
                      issue_plural=plural(len(issues), "issue", "issues"))
        status = "attention"
    items = []
    for issue in issues:
        try:
            days_ago = (today - date.fromisoformat(str(issue.get("date"))[:10])).days
        except ValueError:
            days_ago = span
        rank = _LEDGER_RANK.get(str(issue.get("kind")), 0) * 100 + max(0, 30 - days_ago)
        kind = str(issue.get("kind") or "")
        platform = str(issue.get("platform") or "")
        who = f"{issue.get('alias') or '#' + str(issue.get('account_id'))}"
        if platform:
            who += f"（{registry.platform_name(platform)}）"
        diff = issue.get("diff")
        what = msg("ledger.item.what",
                   title=msg(f"ledger.item.title.{kind}") if kind in audit_items.KINDS
                   else msg("ledger.item.title.passthrough",
                            title=issue.get("title") or report_text.render(msg("ledger.item.title.other"))),
                   date=str(issue.get("date"))[5:],
                   diff=msg("ledger.item.diff", diff=diff) if diff is not None else None)
        raw_advice = issue.get("advice")
        if kind in audit_items.KINDS:
            advice = msg(f"ledger.advice.{kind}")
        elif raw_advice:
            advice = msg("ledger.item.advice.other", advice=raw_advice)
        else:
            advice = msg("ledger.item.advice.default")
        who_en = who
        if platform:
            name = registry.platform_name(platform)
            who_en = who.replace(f"（{name}）", f" ({report_text.platform_en(name)})")
        items.append(_item(rank, who, what, advice, who_en=who_en))
    stats = {"checked": checked, "items": len(issues), "days": span,
             "by_kind": {key: value for key, value in summary["by_kind"].items() if value}}
    return _section("ledger", message, stats, items, status=status)


def _expiry_section(now_dt: datetime, days: int) -> dict:
    win = max(1, min(int(days), expiry_forecast.MAX_WINDOW_DAYS))
    fc = expiry_forecast.forecast(days=win, today=now_dt.date())
    total = fc["total"]
    count = int(total["count"])
    unknown = int(total["unknown_count"])
    points = total["points"] if count - unknown > 0 else None
    entry_word = plural(count, "entry", "entries")
    if count == 0:
        unknown_accounts = int(total.get("unknown_accounts") or 0)
        message = (msg("expiry.none.unknown", days=win, n=unknown_accounts,
                       account_plural=plural(unknown_accounts, "account", "accounts"))
                   if unknown_accounts else msg("expiry.none", days=win))
        status = "unknown"
    else:
        if points is None:
            message = msg("expiry.unknown_amount", days=win, count=count, entry_plural=entry_word)
        else:
            message = msg("expiry.known", days=win, count=count, points=points, entry_plural=entry_word,
                          extra=msg("expiry.extra", n=unknown) if unknown else None)
        status = "attention" if points else "ok"
    items = []
    for day in fc["days"]:
        for entry in day["items"]:
            left = int(entry["days_left"])
            worth = float(entry["points"] or 0)
            rank = 100 - left + worth / 1_000_000
            amount = (msg("expiry.amount.points", n=entry["points"]) if entry["points"] is not None
                      else msg("expiry.amount.unknown"))
            items.append(_item(rank, f"{entry['alias']}（{entry['platform']}）",
                               msg("expiry.item.what", amount=amount, expire_at=entry["expire_at"], left=left,
                                   day_plural=plural(left, "day", "days")),
                               msg("expiry.advice.use") if entry["points"] is not None
                               else msg("expiry.advice.unknown"),
                               who_en=f"{entry['alias']} ({report_text.platform_en(entry['platform'])})"))
    stats = {"points": points, "count": count, "unknown_count": unknown,
             "estimated_points": total.get("estimated_points"),
             "unknown_accounts": int(total.get("unknown_accounts") or 0), "days": win}
    return _section("expiry", message, stats, items, status=status)


def _jobs_section(now_dt: datetime, days: int) -> dict:
    ov = job_overview.overview(now=now_dt)
    summary = ov["summary"]
    total = int(summary["total"])
    if total == 0:
        message = msg("jobs.none")
        status = "unknown"
    else:
        needs = int(summary["needs_attention"])
        message = msg("jobs.summary", total=total, needs=needs,
                      failures=int(summary["failure_count"]), partial=int(summary["partial_count"]),
                      job_plural=plural(total, "job", "jobs"),
                      never=msg("jobs.never", n=int(summary["never_run"])) if int(summary["never_run"]) else None)
        status = "attention" if needs else "ok"
    items = []
    for job_entry in ov["jobs"]:
        if not job_entry.get("needs_attention"):
            continue
        failures = int(job_entry.get("consecutive_failures") or 0)
        reason = job_entry.get("attention_reason")
        items.append(_item(100 + failures, job_entry.get("label") or "",
                           # 中文用 job_overview 给的原文（含阈值与最近一次的错误），英文只说几次连续失败
                           msg("jobs.item.attention", reason=reason, n=failures) if reason
                           else msg("jobs.item.failures", n=failures),
                           msg("jobs.advice")))
    stats = {"total": total, "needs_attention": int(summary["needs_attention"]),
             "failure_count": int(summary["failure_count"]), "partial_count": int(summary["partial_count"]),
             "never_run": int(summary["never_run"])}
    return _section("jobs", message, stats, items, status=status)


def _notify_section(now_dt: datetime, days: int) -> dict:
    channels = list(notifier.configured_channels())
    since = (now_dt - timedelta(days=days)).isoformat(timespec="seconds")
    rows = notifier.history(since=since, limit=500)
    undelivered = [row for row in rows
                   if str(row["status"]) in (*notifier.UNDELIVERED_STATUSES, "sending")]
    if not channels:
        message = msg("notify.no_channel")
        status = "unknown"
    elif undelivered:
        message = msg("notify.undelivered", days=days, n=len(undelivered), total=len(rows),
                      notice_plural=plural(len(undelivered), "notification", "notifications"))
        status = "attention"
    elif rows:
        message = msg("notify.delivered", days=days, total=len(rows),
                      notice_plural=plural(len(rows), "notification", "notifications"),
                      note_verb=plural(len(rows), "was", "were"))
        status = "ok"
    else:
        message = msg("notify.none_sent", days=days)
        status = "unknown"
    groups: dict[tuple, list] = {}
    for row in undelivered:
        key = (str(row["channel"] or ""), str(row["event"] or ""))
        groups.setdefault(key, []).append(row)
    items = []
    for (channel, event), mine in groups.items():
        first = mine[0]
        # 平台的错误原文是数据，不翻译：中文照原文给；英文只在原文本身就是英文时带上，
        # 否则（平台回的是中文）只说状态码——英文界面不允许出现中文原文
        raw_reason = _clean(first["error"] or "", 60)
        status_node = msg("notify.item.status", status=first["status"])
        reason_zh = raw_reason or status_node
        reason_en = raw_reason if raw_reason and not report_text.has_cjk(raw_reason) else status_node
        who_node = msg("notify.item.who_event", channel=channel, event=event) if event \
            else msg("notify.item.who", channel=channel)
        items.append(_item(len(mine), report_text.render(who_node),
                           msg("notify.item.what", n=len(mine), reason=reason_zh, reason_en=reason_en,
                               notice_plural=plural(len(mine), "notification", "notifications")),
                           msg("notify.item.advice"), who_en=report_text.render(who_node, "en")))
    if not channels:
        items.append(_item(200, report_text.render(msg("notify.item.no_channel_who")),
                           msg("notify.item.no_channel"), msg("notify.advice.configure"),
                           who_en=report_text.render(msg("notify.item.no_channel_who"), "en")))
    stats = {"channels": len(channels), "window": days, "total": len(rows),
             "undelivered": len(undelivered)}
    return _section("notify", message, stats, items, status=status)


_COLLECTORS = {"credential": _credential_section, "checkin": _checkin_section,
               "ledger": _ledger_section, "expiry": _expiry_section,
               "jobs": _jobs_section, "notify": _notify_section}


# ------------------------------------------------------------------ 汇总与排版

def _advice(sections: dict) -> list:
    """末尾的「建议动作」：每节取最需处理那条的建议；没样本的写清怎么补样本。

    每条都是消息（节名 + 正文），所以中文与英文各自能整句给出来，不再拼「标签：中文长句」。
    """
    out = []
    for key in SECTION_ORDER:
        section = sections[key]
        label = msg(f"section.{key}")
        if section["items"]:
            first = section["items"][0]
            body = first["advice_msg"] if first["advice"] else first["what_msg"]
            out.append(_say(msg("advice.item", label=label, text=body), 200))
        elif section["status"] == "unknown":
            out.append(_say(msg("advice.hint", label=label, hint=msg(f"hint.{key}")), 200))
    if not out:
        out.append(_say(msg("advice.none"), 200))
    return out[:MAX_ADVICE]


def _headline_node(report: dict) -> dict:
    """抬头那句「六类均正常 / 需关注 N 项」：前端也算一份（切窗口时不闪），这里给出权威的一份。"""
    total = int(report["total_attention"])
    unknown = int(report["unknown_sections"])
    area_word = plural(unknown, "area", "areas")
    item_word = plural(total, "item", "items")
    if not total and not unknown:
        return msg("headline.ok")
    if not total:
        return msg("headline.unknown_only", n=unknown, area_plural=area_word)
    if not unknown:
        return msg("headline.attention", n=total, item_plural=item_word, item_verb=plural(total, "needs", "need"))
    return msg("headline.attention_unknown", n=total, u=unknown, item_plural=item_word,
               item_verb=plural(total, "needs", "need"), area_plural=area_word)


def _headline(report: dict, lang: str = "zh") -> str:
    """抬头的成品句（中文 / 英文）。"""
    return report_text.render(_headline_node(report), lang)


def _fit(lines: list, limit: int, note: str) -> str:
    """把正文压进 limit：先撤条目（从最不重要的尾部开始），再撤建议动作，六节结论一条不删。"""
    kept = list(lines)

    def size(candidate) -> int:
        return len("\n".join(text for _kind, text in candidate))

    dropped = 0
    while kept and size(kept) + len(note) + 1 > limit:
        index = next((i for i in range(len(kept) - 1, -1, -1) if kept[i][0] == "bullet"), None)
        if index is None:
            advice_left = sum(1 for kind, _text in kept if kind == "advice")
            if advice_left > 1:
                index = next((i for i in range(len(kept) - 1, -1, -1) if kept[i][0] == "advice"), None)
        if index is None:
            break
        kept.pop(index)
        dropped += 1
    truncated = dropped > 0
    if truncated:
        kept.append(("note", note))
    body = "\n".join(text for _kind, text in kept)
    if len(body) > limit:                      # 极端情况：单行就超，只能硬截
        body = body[: max(0, limit - 1)] + "…"
    return body


def render(report: dict, limit: int | None = None, lang: str = "zh") -> str:
    """把 collect() 的结果排成一份 Markdown（≤ limit 字，默认 MAX_CHARS）。lang="en" 出英文那一份。"""
    lang = "en" if str(lang).lower() == "en" else "zh"
    en = lang == "en"
    limit = MAX_CHARS if limit is None else max(160, int(limit))
    stamp = str(report.get("generated_at") or "").replace("T", " ")[:16]
    rev = (report.get("version") or {}).get("git")
    headline = report.get("headline_en" if en else "headline") or _headline(report, lang)
    lines = [("fixed", report_text.render(msg("md.title", stamp=stamp,
                                              rev=msg("md.rev", rev=rev) if rev else None), lang)),
             ("fixed", report_text.render(msg("md.window", days=int(report["days"]), headline=headline), lang))]
    for index, key in enumerate(SECTION_ORDER, start=1):
        section = report["sections"][key]
        label = section.get("label_en" if en else "label") or SECTION_LABELS[key]
        conclusion = section.get("conclusion_en" if en else "conclusion") or ""
        lines.append(("fixed", report_text.render(msg("md.section", index=index, label=label), lang)))
        lines.append(("fixed", report_text.render(msg("md.conclusion", text=conclusion), lang)))
        for item in section["items"]:
            who = item.get("who_en" if en else "who") or ""
            what = item.get("what_en" if en else "what") or ""
            advice = item.get("advice_en" if en else "advice") or ""
            part = report_text.render(msg("md.advice_part", advice=advice), lang) if advice else None
            node = (msg("md.bullet_who", who=who, what=what, advice=part) if who
                    else msg("md.bullet", what=what, advice=part))
            lines.append(("bullet", report_text.render(node, lang)))
    lines.append(("fixed", report_text.render(msg("md.advice_title"), lang)))
    for index, item in enumerate(report.get("advice_items") or [], start=1):
        text = (item.get("text_en") if en else item.get("text")) or ""
        lines.append(("advice", report_text.render(msg("md.advice_item", index=index, text=text), lang)))
    return _fit(lines, limit, report_text.render(msg("md.truncated"), lang))


def collect(days=None, now=None, limit=None) -> dict:
    """扫一遍六类现状并排版成 Markdown（只读：不发请求、不改库、不发通知）。

    返回 {markdown, markdown_en, chars, chars_en, generated_at, days, version, counts, total_attention,
         unknown_sections, report}。某一类自己炸了只让那一类标「检查出错」，不拖垮整份报告。
    markdown 是中文那一份（与命令行同一个口径），markdown_en 是英文界面 / 英文使用方要的那一份。
    """
    now_dt = _now(now)
    win = _clamp(days)
    sections = {}
    for key in SECTION_ORDER:
        try:
            sections[key] = _COLLECTORS[key](now_dt, win)
        except Exception as exc:                       # noqa: BLE001 - 一类炸了不能拖垮整份报告
            sections[key] = _failed(key, exc)
    counts = {key: int(sections[key]["count"]) for key in SECTION_ORDER}
    report = {"generated_at": now_dt.isoformat(timespec="seconds"),
              "today": now_dt.date().isoformat(), "days": win,
              "version": _version(), "sections": sections, "counts": counts,
              "total_attention": sum(counts.values()),
              "unknown_sections": len([key for key in SECTION_ORDER
                                       if sections[key]["status"] == "unknown"])}
    advice_items = _advice(sections)
    headline = _headline_node(report)
    report["advice_items"] = advice_items
    report["advice"] = [item["text"] for item in advice_items]
    report["headline_msg"] = {"code": headline["code"], "params": headline["params"]}
    report["headline"] = report_text.render(headline)
    report["headline_en"] = report_text.render(headline, "en")
    markdown = render(report, limit)
    markdown_en = render(report, limit, "en")
    return {"markdown": markdown, "markdown_en": markdown_en, "chars": len(markdown),
            "chars_en": len(markdown_en), "generated_at": report["generated_at"],
            "days": win, "version": report["version"], "counts": counts,
            "total_attention": report["total_attention"],
            "unknown_sections": report["unknown_sections"], "report": report}
