"""一键体检报告：凭据 / 签到 / 账目 / 到期 / 作业 / 通知六类一次取齐，输出能直接粘给人的 Markdown。

为什么（2026-12-28）：用户问「项目怎么样了」，以前得在凭据、签到、账目、到期、作业、通知六个页面各翻一遍。
本模块只做聚合与排版，判定一律复用既有服务（不另算一套、不发请求、不发通知、不改一行）：

  · 凭据状态 / 最后成功鉴权 / 近 N 天成功率 / 余额来源 → services.account_health；
  · 分平台成功率 / 失败分类 / 耗时 / 上期对比   → services.checkin_quality；
  · 账目异常清单                              → services.audit_items；
  · 未来 N 天到期                             → services.expiry_forecast；
  · 作业周期 / 下次运行 / 连续失败 / partial     → services.job_overview；
  · 未送达与原因                               → services.notifier.history。

口径（与 docs/UNKNOWN-ZERO-AUDIT.md 一致）：拿不到、没样本一律写「未知 / 无样本」，绝不写 0；
六类都正常就在抬头写明「六类均正常」，不凑条目。

安全：只写账号别名与平台名；所有文本出口先过 runlog.redact，再抹掉 Bearer / Basic 凭据头与凭据文件路径；
不读、不写、不回传任何令牌、Cookie、凭据路径或 credential_ref。

长度：整篇 ≤ MAX_CHARS（2000）字；超了先撤「最不重要的条目」，六节结论一条都不删。
"""
from __future__ import annotations

import re
import subprocess
from datetime import date, datetime, timedelta

from .. import config
from ..adapters import registry
from . import (account_health, audit_items, checkin_quality, checkin_tally, expiry_forecast,
               job_overview, notifier, runlog)

SECTION_ORDER = ("credential", "checkin", "ledger", "expiry", "jobs", "notify")
SECTION_LABELS = {"credential": "凭据", "checkin": "签到", "ledger": "账目",
                  "expiry": "到期", "jobs": "作业", "notify": "通知"}
DEFAULT_DAYS = 7
MAX_DAYS = 30
TOP_N = 3                 # 每节「最需处理」最多列几条
MAX_CHARS = 2000          # 整篇上限（可直接粘进聊天框的量级）
MAX_ADVICE = 5            # 末尾「建议动作」最多几条
UNKNOWN = "未知"
NO_SAMPLE = "无样本"
TRUNCATE_NOTE = "（已压缩：条目按重要度截断，六节结论没删）"

#: 某类没样本时，「建议动作」里给一句怎么把话说清楚（不写笼统的「需人工」）
UNKNOWN_HINT = {
    "credential": "先在「账号」页导入或重新登录一个账号，才有凭据现状可看",
    "checkin": "先跑一轮签到，成功率才有样本",
    "ledger": "签到与余额读数各跑一天，账目才有可自检的样本",
    "expiry": "到期数据要平台上报或规则估算一次才有",
    "jobs": "确认服务在跑、作业已排期，作业总览才有上次结果",
    "notify": "到「通知」页配置一个渠道并发一条测试，送达情况才有样本",
}

#: 凭据类的「下一步」短动作（认不出状态才回落到整句提示）
_STATE_ADVICE = {
    "revoked": "到「账号详情」重新登录或重新导入凭据（终态，不会自动重试）",
    "stale": "先在官方客户端确认已登录，再回面板点「测试连接」同步",
    "transient": "等自动重试；连续失败再查渠道与网络",
}

#: 签到失败分类的中文短标签（口径来自 checkin_history.failure_kind；面板里对应四类失败）
_KIND_LABEL = {"temporary": "临时故障", "terminal": "终态失败", "relogin": "需重新登录", "unknown": "说不清"}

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


def _item(rank, who, what, advice) -> dict:
    return {"rank": round(float(rank), 4), "who": _clean(who, 36),
            "what": _clean(what, 150), "advice": _clean(advice, 80)}


def _section(key: str, conclusion: str, stats: dict, items: list, *, status: str | None = None) -> dict:
    """一节：一句结论 + 关键数字 + 最需处理的前 TOP_N 条（按 rank 从大到小）。"""
    ordered = sorted(items, key=lambda item: item["rank"], reverse=True)
    if status is None:
        status = "attention" if ordered else "ok"
    return {"key": key, "label": SECTION_LABELS[key], "status": status,
            "conclusion": _clean(conclusion, 120), "stats": stats,
            "items": ordered[:TOP_N], "count": len(ordered)}


def _failed(key: str, exc: BaseException) -> dict:
    """这一类自己检查出错：记一条问题，而不是当成 0（「看不到」不等于「没问题」）。"""
    runlog.warn("health", f"一键体检：{SECTION_LABELS[key]}这一类检查出错（{type(exc).__name__}）")
    return _section(key, f"{SECTION_LABELS[key]}：检查出错（{type(exc).__name__}），这一类结论不可信",
                    {}, [_item(999, "", f"检查出错（{type(exc).__name__}）",
                              "看运行日志里的堆栈，修好后重新体检")], status="unknown")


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
        conclusion = f"在册账号 0 个（{NO_SAMPLE}）：先导入一个账号，才有凭据现状可看"
        status = "unknown"
    else:
        conclusion = (f"在册账号 {total} 个：正常 {int(by_state.get('alive', 0))}、已吊销 {revoked}、"
                      f"疑似吊销 {stale}、临时失败 {transient}"
                      + (f"、活性{UNKNOWN} {unknown_state}" if unknown_state else "")
                      + f"；需处理 {needs} 个")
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
        items.append(_item(rank, f"{entry['alias']}（{entry['platform_name']}）",
                           entry.get("attention_reason") or entry.get("credential_reason") or "需要处理",
                           _STATE_ADVICE.get(state, "到「账号」页点「测试连接」看明细")))
    stats = {"total": total, "revoked": revoked, "stale": stale, "transient": transient,
             "unknown_state": unknown_state, "needs_attention": needs,
             "unknown_balance": int(counts["unknown_balance"]),
             "unknown_checkin_rate": int(counts["unknown_checkin_rate"])}
    return _section("credential", conclusion, stats, items, status=status)


def _pct(value) -> str:
    return UNKNOWN if value is None else f"{round(float(value) * 100, 1)}%"


def _today_checkin(now_dt: datetime) -> tuple[str, dict]:
    """今天的一行结论 + 数字（全部来自 checkin_tally，与首页统计卡 / 待办是同一个数）。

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
        return f"今天没有在册且启用的账号（{NO_SAMPLE}）", stats
    parts = checkin_tally.breakdown(active, ("failed", "retrying", "no_activity"))
    line = (f"今天：在册且启用 {active['accounts']} 个，已签 {active['signed']}、"
            f"没签成 {active['concluded_not_signed']}")
    if parts:
        line += f"（{parts}）"
    if int(active["not_run"]):
        line += f"，未开始 {int(active['not_run'])}"
    if int(deleted["records"]):
        line += f"；回收站 {int(deleted['records'])} 个账号今天有记录不计入"
    return line, stats


def _checkin_section(now_dt: datetime, days: int) -> dict:
    rep = checkin_quality.report(days=days, today=now_dt.date())
    summary = rep["summary"]
    rate = summary["success_rate"]
    no_data = bool(summary["no_data"])
    failed = int(summary["failed"])
    today_line, today_stats = _today_checkin(now_dt)
    if no_data:
        conclusion = (f"{today_line}；近 {days} 天没有可判定的签到记录：成功率{UNKNOWN}"
                      f"（{int(summary['no_activity'])} 条无活动记录不进分母）")
        status = "unknown"
    else:
        # 窗口口径是在册（含停用 / 失效），今天口径是「在册且启用」：写清范围，避免两个数看着打架
        line = (f"近 {days} 天（在册，含停用 / 失效）成功率 {_pct(rate)}"
                f"（{int(summary['signed'])}/{int(summary['attempt_records'])} 条），失败 {failed} 条")
        delta = summary.get("success_rate_delta")
        if delta is None:
            line += "；上期无样本"
        else:
            line += f"；比上期{'+' if delta >= 0 else ''}{round(float(delta) * 100, 1)}pp"
        conclusion = f"{today_line}；{line}"
        status = "attention" if (failed or today_stats["concluded_not_signed"]) else "ok"
    items = []
    for platform in rep["platforms"]:
        count = int(platform["failed"])
        if not count:
            continue
        platform_rate = platform["success_rate"]
        rank = count * 100 + (0 if platform_rate is None else (1 - float(platform_rate)) * 50)
        kinds = {key: value for key, value in (platform.get("failure_kinds") or {}).items() if value}
        kind_text = "、".join(f"{_KIND_LABEL.get(key, key)} {kinds[key]}"
                              for key in sorted(kinds, key=lambda key: -kinds[key]))
        what = f"失败 {count} 条，成功率 {_pct(platform_rate)}" + (f"（{kind_text}）" if kind_text else "")
        items.append(_item(rank, platform.get("platform_name") or platform.get("platform") or "未知平台",
                           what, "到「签到」页看失败明细；同一账号反复失败按凭据提示重新登录"))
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
    return _section("checkin", conclusion, stats, items, status=status)


def _ledger_section(now_dt: datetime, days: int) -> dict:
    span = max(1, min(int(days), audit_items.MAX_RANGE_DAYS))
    today = now_dt.date()
    out = audit_items.collect(day_from=(today - timedelta(days=span - 1)).isoformat(),
                              day_to=today.isoformat())
    summary = out["summary"]
    checked = int(summary["checked"])
    issues = [item for item in out["items"] if item["kind"] != "ok"]
    if checked == 0:
        conclusion = f"近 {span} 天没有可自检的账目（{NO_SAMPLE}）：先跑一轮签到与余额读数"
        status = "unknown"
    elif not issues:
        conclusion = f"近 {span} 天自检 {checked} 个账号日，账目都对得上"
        status = "ok"
    else:
        kinds = summary["by_kind"]
        detail = "、".join(f"{audit_items.KINDS[key]['title']} {value}" for key, value in kinds.items()
                          if value and key in audit_items.KINDS)
        conclusion = f"近 {span} 天自检 {checked} 个账号日，异常 {len(issues)} 条（{detail}）"
        status = "attention"
    items = []
    for issue in issues:
        try:
            days_ago = (today - date.fromisoformat(str(issue.get("date"))[:10])).days
        except ValueError:
            days_ago = span
        rank = _LEDGER_RANK.get(str(issue.get("kind")), 0) * 100 + max(0, 30 - days_ago)
        platform = str(issue.get("platform") or "")
        who = f"{issue.get('alias') or '#' + str(issue.get('account_id'))}"
        if platform:
            who += f"（{registry.platform_name(platform)}）"
        what = f"{issue.get('title') or '账目异常'}（{str(issue.get('date'))[5:]}）"
        if issue.get("diff") is not None:
            what += f"：差额 {issue['diff']}"
        items.append(_item(rank, who, what, issue.get("advice") or "到「账目」页对这一条点重算"))
    stats = {"checked": checked, "items": len(issues), "days": span,
             "by_kind": {key: value for key, value in summary["by_kind"].items() if value}}
    return _section("ledger", conclusion, stats, items, status=status)


def _expiry_section(now_dt: datetime, days: int) -> dict:
    win = max(1, min(int(days), expiry_forecast.MAX_WINDOW_DAYS))
    fc = expiry_forecast.forecast(days=win, today=now_dt.date())
    total = fc["total"]
    count = int(total["count"])
    unknown = int(total["unknown_count"])
    points = total["points"] if count - unknown > 0 else None
    if count == 0:
        unknown_accounts = int(total.get("unknown_accounts") or 0)
        conclusion = (f"未来 {win} 天没有已知到期；{unknown_accounts} 个账号没有到期数据（{UNKNOWN}）"
                      if unknown_accounts else f"未来 {win} 天没有已知到期（{NO_SAMPLE}）")
        status = "unknown"
    else:
        if points is None:
            conclusion = f"未来 {win} 天 {count} 笔到期，金额全部{UNKNOWN}"
        else:
            conclusion = f"未来 {win} 天 {count} 笔到期共 {points} 积分"
            if unknown:
                conclusion += f"（另有 {unknown} 笔金额{UNKNOWN}）"
        status = "attention" if points else "ok"
    items = []
    for day in fc["days"]:
        for entry in day["items"]:
            left = int(entry["days_left"])
            worth = float(entry["points"] or 0)
            rank = 100 - left + worth / 1_000_000
            amount = f"{entry['points']} 积分" if entry["points"] is not None else f"金额{UNKNOWN}"
            items.append(_item(rank, f"{entry['alias']}（{entry['platform']}）",
                               f"{amount}，{entry['expire_at']} 到期（{left} 天后）",
                               "到期前用掉或转成长期额度" if entry["points"] is not None
                               else "金额未知：先到平台页面确认具体数额，再决定怎么用"))
    stats = {"points": points, "count": count, "unknown_count": unknown,
             "estimated_points": total.get("estimated_points"),
             "unknown_accounts": int(total.get("unknown_accounts") or 0), "days": win}
    return _section("expiry", conclusion, stats, items, status=status)


def _jobs_section(now_dt: datetime, days: int) -> dict:
    ov = job_overview.overview(now=now_dt)
    summary = ov["summary"]
    total = int(summary["total"])
    if total == 0:
        conclusion = f"调度器里没有作业（{NO_SAMPLE}）：服务可能没在跑，或这一进程没有排期"
        status = "unknown"
    else:
        needs = int(summary["needs_attention"])
        conclusion = (f"{total} 个作业：需关注 {needs}，上次失败 {int(summary['failure_count'])}，"
                      f"部分成功 {int(summary['partial_count'])}")
        if int(summary["never_run"]):
            conclusion += f"；{int(summary['never_run'])} 个还没跑过（上次结果{UNKNOWN}）"
        status = "attention" if needs else "ok"
    items = []
    for job_entry in ov["jobs"]:
        if not job_entry.get("needs_attention"):
            continue
        reason = job_entry.get("attention_reason") or f"连续失败 {job_entry.get('consecutive_failures')} 次"
        items.append(_item(100 + int(job_entry.get("consecutive_failures") or 0), job_entry.get("label") or "",
                           reason, "到「作业」页看运行日志，先修最近一次的错误"))
    stats = {"total": total, "needs_attention": int(summary["needs_attention"]),
             "failure_count": int(summary["failure_count"]), "partial_count": int(summary["partial_count"]),
             "never_run": int(summary["never_run"])}
    return _section("jobs", conclusion, stats, items, status=status)


def _notify_section(now_dt: datetime, days: int) -> dict:
    channels = list(notifier.configured_channels())
    since = (now_dt - timedelta(days=days)).isoformat(timespec="seconds")
    rows = notifier.history(since=since, limit=500)
    undelivered = [row for row in rows
                   if str(row["status"]) in (*notifier.UNDELIVERED_STATUSES, "sending")]
    if not channels:
        conclusion = f"没有配置任何通知渠道：告警发不出去，送达情况{UNKNOWN}"
        status = "unknown"
    elif undelivered:
        conclusion = f"近 {days} 天 {len(undelivered)} 条通知没送达（共 {len(rows)} 条）"
        status = "attention"
    elif rows:
        conclusion = f"近 {days} 天 {len(rows)} 条通知全部送达"
        status = "ok"
    else:
        conclusion = f"近 {days} 天没有发过通知（送达情况{NO_SAMPLE}）"
        status = "unknown"
    groups: dict[tuple, list] = {}
    for row in undelivered:
        key = (str(row["channel"] or ""), str(row["event"] or ""))
        groups.setdefault(key, []).append(row)
    items = []
    for (channel, event), mine in groups.items():
        first = mine[0]
        reason = _clean(first["error"] or "", 60) or f"状态 {first['status']}"
        label = f"{channel} 渠道" + (f"「{event}」" if event else "")
        items.append(_item(len(mine), label, f"{len(mine)} 条：{reason}",
                           "检查渠道配置与网络；到「通知」页对失败的记录点重发"))
    if not channels:
        items.append(_item(200, "通知渠道", "一个渠道都没配，告警无法发出",
                           "到「通知」页配置一个渠道（Webhook / 邮件 / 飞书任选）"))
    stats = {"channels": len(channels), "window": days, "total": len(rows),
             "undelivered": len(undelivered)}
    return _section("notify", conclusion, stats, items, status=status)


_COLLECTORS = {"credential": _credential_section, "checkin": _checkin_section,
               "ledger": _ledger_section, "expiry": _expiry_section,
               "jobs": _jobs_section, "notify": _notify_section}


# ------------------------------------------------------------------ 汇总与排版
def _advice(sections: dict) -> list:
    """末尾的「建议动作」：每节取最需处理那条的建议；没样本的写清怎么补样本。"""
    out = []
    for key in SECTION_ORDER:
        section = sections[key]
        if section["items"]:
            first = section["items"][0]
            out.append(f"{section['label']}：{first['advice'] or first['what']}")
        elif section["status"] == "unknown":
            out.append(f"{section['label']}：{UNKNOWN_HINT[key]}")
    if not out:
        out.append("六类均正常，暂时不用处理；过几天再看一次。")
    return out[:MAX_ADVICE]


def _headline(report: dict) -> str:
    total = int(report["total_attention"])
    unknown = int(report["unknown_sections"])
    if not total and not unknown:
        return "六类均正常"
    if not total:
        return f"没有需关注项，{unknown} 类{UNKNOWN}"
    return f"需关注 {total} 项" + (f"，{unknown} 类{UNKNOWN}" if unknown else "")


def _fit(lines: list, limit: int) -> str:
    """把正文压进 limit：先撤条目（从最不重要的尾部开始），再撤建议动作，六节结论一条不删。"""
    kept = list(lines)

    def size(candidate) -> int:
        return len("\n".join(text for _kind, text in candidate))

    dropped = 0
    while kept and size(kept) + len(TRUNCATE_NOTE) + 1 > limit:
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
        kept.append(("note", TRUNCATE_NOTE))
    body = "\n".join(text for _kind, text in kept)
    if len(body) > limit:                      # 极端情况：单行就超，只能硬截
        body = body[: max(0, limit - 1)] + "…"
    return body


def render(report: dict, limit: int | None = None) -> str:
    """把 collect() 的结果排成一份 Markdown（≤ limit 字，默认 MAX_CHARS）。"""
    limit = MAX_CHARS if limit is None else max(160, int(limit))
    stamp = str(report.get("generated_at") or "").replace("T", " ")[:16]
    rev = (report.get("version") or {}).get("git")
    lines = [("fixed", f"# aiControl 体检报告 · {stamp}" + (f"（{rev}）" if rev else "")),
             ("fixed", f"近 {int(report['days'])} 天窗口 · {_headline(report)}")]
    for index, key in enumerate(SECTION_ORDER, start=1):
        section = report["sections"][key]
        lines.append(("fixed", f"## {index}. {section['label']}"))
        lines.append(("fixed", f"结论：{section['conclusion']}"))
        for item in section["items"]:
            text = f"- {item['who']}：{item['what']}" if item["who"] else f"- {item['what']}"
            if item["advice"]:
                text += f"｜建议：{item['advice']}"
            lines.append(("bullet", text))
    lines.append(("fixed", "## 建议动作"))
    for index, text in enumerate(report.get("advice") or [], start=1):
        lines.append(("advice", f"{index}. {text}"))
    return _fit(lines, limit)


def collect(days=None, now=None, limit=None) -> dict:
    """扫一遍六类现状并排版成 Markdown（只读：不发请求、不改库、不发通知）。

    返回 {markdown, chars, generated_at, days, version, counts, total_attention,
         unknown_sections, report}。某一类自己炸了只让那一类标「检查出错」，不拖垮整份报告。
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
    report["advice"] = _advice(sections)
    markdown = render(report, limit)
    return {"markdown": markdown, "chars": len(markdown), "generated_at": report["generated_at"],
            "days": win, "version": report["version"], "counts": counts,
            "total_attention": report["total_attention"],
            "unknown_sections": report["unknown_sections"], "report": report}
