"""凭据健康周报：把「这周凭据状况在变好还是变差」算成一份能直接粘进聊天窗口的 Markdown。

背景（2026-12-29）：已经有日维度的两件东西——`cred_alert_center` 记「现在还有哪些未读告警」、
`credential_watch.inspect_credentials` 给「此刻每个账号是什么状态」，再加上一键诊断 `doctor_report`。
但它们都只看「现在」，谁也答不上来「这一周比上周好还是坏」：到期是多了还是少了、修好几个、下周还会不会炸。

本模块只做三件事：**按周聚合台账 + 对比 + 排最需处理的几条**，口径全部复用既有实现，不复制判定：

- 历史事件来自 `cred_alerts`（逐日台账，去重键含 `event_date`），不另建表、不改写入方；
- 当前状态来自 `credential_watch.inspect_credentials`（只读：不联网、不改账号、不发通知）；
- 「还有哪些要人处理」来自 `cred_alert_center.collect`（同一份判定）；
- 句子只写一次在 `WEEKLY` 词条表里，渲染走 `report_text.render`（中英各一套，未知 code 有兜底）。

红线与口径：
- **只读**：不写库、不发通知、不改 `cred_alert_center` / `credential_watch` 的任何逻辑。
- **不伪装数据**：没有任何事件时写「本周无相关事件」，不写「0 个」；上周同样没有就直说。
- **未知 / degraded 单列**：到期时间判不出来、活性判不了的账号单独一段，既不算失效也不算修复。
- **不出口任何凭据字段**：只留账号别名 / 平台 / 状态码 / 结论句，令牌、Cookie、凭据路径一概不读不印。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from .. import config, db
from . import cred_alert_center, credential_probe, credential_watch, report_text
from .report_text import msg

#: 「到期 / 失效」：凭据已失效 + 登录失效。对用户是同一个后果——这个账号现在用不了。
DEAD_KINDS = (cred_alert_center.EXPIRED, cred_alert_center.NO_SESSION)
#: 参与周报的全部凭据类事件。系统告警（备份演练那两类）不进周报：那不是凭据的事。
CRED_KINDS = (cred_alert_center.NO_SESSION, cred_alert_center.EXPIRED,
              cred_alert_center.EXPIRING_SOON, cred_alert_center.RENEW_FAILED)
#: 「仍在使用中的即将到期」看多远（任务书口径：未来 7 天）
UPCOMING_DAYS = 7
#: 台账只在「面板开过 / 巡视跑过」的那几天才有行，周末和没开面板的日子会缺行。
#: 缺口 ≤ GRACE_DAYS 天仍算同一次事件，免得一次到期被拆成好几条「新增」。
GRACE_DAYS = 2
#: 最需处理前几条
TOP_N = 3

KIND_EN = {
    cred_alert_center.NO_SESSION: "login lost",
    cred_alert_center.EXPIRED: "credential expired",
    cred_alert_center.EXPIRING_SOON: "expiring soon",
    cred_alert_center.RENEW_FAILED: "renew failed",
}

#: credential_watch 的 reason_code → 英文短语（英文周报只印这一套；没登记的 code 印 code 本身，
#: 不机翻中文原文——平台原文是数据，不能掰成英文）。
REASON_EN = {
    "no_credential": "no credential stored",
    "invalid_credential": "stored credential is unparsable",
    "revoked_terminal": "login revoked by the platform (terminal)",
    "account_status_expired": "account is marked as expired",
    "refresh_expired": "refresh token itself has expired",
    "recent_no_session": "a recent check-in returned login lost",
    "client_token_expired": "client-managed token has expired",
    "client_snapshot_stale": "client snapshot is stale",
    "client_snapshot_ok": "client snapshot still valid",
    # 客户端托管的两态（2026-12-30 补齐）：此前英文周报遇到它们印的是「reason code client_managed_ok」
    "client_managed_ok": "renewed by the client, aiControl only reads and syncs it",
    "client_managed_unknown": "managed by the client, whose auth file cannot be read",
    # 巡检侧的独立原因码（外部会话快照随时会被客户端切号带走），与临期 / 失效分开
    "external_session_expiring": "external client session; migrate it to a local sign-in",
    "access_expired_renewable": "access token expired but the refresh token can renew it",
    "access_expiring_soon_renewable": "access token expires within the threshold (auto-renewable)",
    "access_expiring_soon": "credential expires within the threshold (no auto-renew)",
    "access_expired": "credential has expired (no auto-renew)",
    "refresh_expiring_soon": "refresh token expires within the threshold",
    "age_due_renewable": "credential is old and should be renewed",
    "liveness_stale": "no successful authentication for a while",
    "renewable_ok": "valid, renewable",
    "ok": "no expiry recorded",
}

#: credential_watch 的 next_action → 英文说法
ACTION_EN = {
    "none": "nothing to do",
    "renew": "renew now (auto-renew available)",
    "relogin": "re-login or re-import the credential",
    "sync_client": "sync from the official client",
    "sync_from_client": "sync from the client after it renews",
}


def _now(now=None) -> datetime:
    """周报的「现在」：统一成本地 naive datetime（与 config.now / 库里存的一致）。"""
    current = now or config.now()
    return current.replace(tzinfo=None) if current.tzinfo is not None else current


def _day(text) -> date | None:
    """台账里的 event_date（'YYYY-MM-DD'）→ date；坏数据给 None，不让一行脏行把周报弄挂。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _md(day: date) -> str:
    """周报里的短日期口径：MM-DD（完整年份在标题与到期时刻里）。"""
    return day.strftime("%m-%d")


def _stamp(value) -> str:
    """库里 / 条目里的 ISO 时刻 → 'YYYY-MM-DD HH:MM'（去掉 T 与秒，粘进聊天窗口更好读）。"""
    raw = str(value or "").strip()
    return raw[:16].replace("T", " ") if raw else ""


def week_bounds(now=None, weeks_ago: int = 0) -> dict:
    """周区间：周一为起点。

    ``weeks_ago=0`` 是本周——终点写「今天」而不是周日，不把还没发生的日子算成已发生；
    ``weeks_ago=1`` 是上周（完整的周一到周日），用来做对比。
    """
    today = _now(now).date()
    start = today - timedelta(days=today.weekday() + 7 * int(weeks_ago))
    sunday = start + timedelta(days=6)
    end = today if int(weeks_ago) == 0 else sunday
    return {"start": start, "end": end, "sunday": sunday, "open": int(weeks_ago) == 0}


def _ledger_rows(kinds) -> list[dict]:
    """台账里这些类型的行（只读）。系统告警不在 kinds 里，不会被算进凭据周报。"""
    slots = ",".join("?" for _ in kinds)
    rows = db.all("SELECT account_id, kind, event_date, alias, platform FROM cred_alerts "
                  f"WHERE kind IN ({slots}) ORDER BY event_date, id", tuple(kinds))
    out = []
    for row in rows:
        keys = row.keys() if hasattr(row, "keys") else ()
        out.append({key: row[key] for key in keys})
    return out


def episodes(rows) -> list[dict]:
    """把「同一账号的告警日」按日期连续段切成一次一次的事件。

    一次事件 = 从第一次出现该事件的那天，到它最后一次出现的那天。中间缺 ≤GRACE_DAYS 天不算断
    （台账只在开过面板 / 跑过巡视的那天写行）。「新增」按事件的第一天算：
    一个账号连续五天都是已失效，只算「新增 1 个」，不会一天算一个把人吓着。
    """
    by_account: dict[int, list] = {}
    for row in rows:
        day = _day(row.get("event_date"))
        if day is None:
            continue
        try:
            account_id = int(row.get("account_id") or 0)
        except (TypeError, ValueError):
            continue
        by_account.setdefault(account_id, []).append((day, row))
    out: list[dict] = []
    for account_id, items in by_account.items():
        items.sort(key=lambda pair: pair[0])
        current = None
        for day, row in items:
            if current is None or (day - current["last"]).days > GRACE_DAYS:
                current = {"account_id": account_id, "first": day, "last": day, "days": 0,
                           "kinds": set(), "alias": "", "platform": ""}
                out.append(current)
            current["last"] = day if day > current["last"] else current["last"]
            current["kinds"].add(str(row.get("kind") or ""))
            current["alias"] = str(row.get("alias") or "") or current["alias"]
            current["platform"] = str(row.get("platform") or "") or current["platform"]
            current["days"] += 1
    out.sort(key=lambda item: (item["first"], item["account_id"]))
    return out


def _in_window(items, window: dict) -> list[dict]:
    """事件起点落在这一周里的（本周 / 上周各调一次）。"""
    return [item for item in items if window["start"] <= item["first"] <= window["end"]]


def _account_brief(item: dict, kinds=None) -> dict:
    """一条事件 / 一个账号的对外字段。**只有结论字段**：别名、平台、类型、日期，没有令牌。"""
    used = kinds if kinds is not None else item.get("kinds") or set()
    names = [kind for kind in CRED_KINDS if kind in used]
    return {
        "account_id": int(item.get("account_id") or 0),
        "alias": str(item.get("alias") or "") or f"#{int(item.get('account_id') or 0)}",
        "platform": str(item.get("platform") or ""),
        "kinds": names,
        "kind_labels": [cred_alert_center.KIND_LABELS.get(kind, kind) for kind in names],
        "kind_labels_en": [KIND_EN.get(kind, kind) for kind in names],
        "first_date": item["first"].isoformat() if item.get("first") else "",
        "last_date": item["last"].isoformat() if item.get("last") else "",
    }


def _fixed(dead_eps, expiring_eps, items, still_alerting, window: dict) -> list[dict]:
    """本周已修复：从告警状态转回正常、且此刻真的正常。

    判定用三道闸（缺一条都不算修复，反向验证打的就是这里）：
      ① 该账号最后一次凭据类异常在「本周一的前一天」之后 —— 这样「恢复」这件事必然发生在
         本周之内（恢复日 ∈ [最后异常日+1, 今天]，这个区间的下端不会早于本周一）；
      ② 此刻不在 ``cred_alert_center.collect`` 的需处理清单里（还在告警 = 没修好）；
      ③ 此刻 ``inspect_credentials`` 的状态是 ok。
    """
    now_items = {int(item["account_id"]): item for item in items}
    last_seen: dict[int, dict] = {}
    for episode in (*dead_eps, *expiring_eps):
        account_id = int(episode["account_id"])
        slot = last_seen.get(account_id)
        if slot is None:
            last_seen[account_id] = {"account_id": account_id,
                                     "first": episode["first"], "last": episode["last"],
                                     "kinds": set(episode["kinds"]),
                                     "alias": episode["alias"], "platform": episode["platform"]}
            continue
        slot["last"] = max(slot["last"], episode["last"])
        slot["first"] = min(slot["first"], episode["first"])
        slot["kinds"] |= episode["kinds"]
        slot["alias"] = slot["alias"] or episode["alias"]
        slot["platform"] = slot["platform"] or episode["platform"]

    lower = window["start"] - timedelta(days=1)
    out = []
    for account_id, slot in last_seen.items():
        if slot["last"] < lower or slot["last"] > window["end"]:
            continue
        if account_id in still_alerting:            # 还在需处理清单里：没修好
            continue
        item = now_items.get(account_id)
        if item is None or str(item.get("state") or "") != "ok":
            continue
        recovered_from = slot["last"] + timedelta(days=1)
        if recovered_from > window["end"]:
            recovered_from = window["end"]
        brief = _account_brief(slot)
        brief.update({"recovered_from": recovered_from.isoformat(),
                      "recovered_to": window["end"].isoformat(),
                      "last_alert_date": slot["last"].isoformat()})
        out.append(brief)
    out.sort(key=lambda entry: (entry["last_alert_date"], entry["account_id"]))
    return out


def upcoming(items, days: int = UPCOMING_DAYS) -> list[dict]:
    """仍在使用中的即将到期：现在还能用，未来 ``days`` 天内到期，按到期时间从近到远。

    已失效的不进这一张（那不是「即将」，是「已经」）；到期时间判不出来的也不进（进「未知」段），
    免得把「不知道什么时候到期」排进「最早到期」。
    """
    limit = float(days) * 24.0
    out = []
    for item in items:
        if str(item.get("state") or "") == "expired":
            continue
        if str(item.get("account_status") or "") == "expired":
            continue
        if not item.get("expiry_known"):
            continue
        try:
            value = float(item.get("expires_in_hours"))
        except (TypeError, ValueError):
            continue
        if value < 0 or value > limit:
            continue
        out.append({
            "account_id": int(item["account_id"]),
            "alias": str(item.get("alias") or "") or f"#{int(item['account_id'])}",
            "platform": str(item.get("platform") or ""),
            "platform_name": str(item.get("platform_name") or ""),
            "state": str(item.get("state") or ""),
            "state_label": str(item.get("category_label") or ""),
            "reason_code": str(item.get("reason_code") or ""),
            "expire_at": str(item.get("effective_expires_at") or ""),
            "expires_in_hours": round(value, 1),
            "next_action": str(item.get("next_action") or "none"),
            "action_label": str(item.get("action_label") or ""),
        })
    out.sort(key=lambda entry: (entry["expires_in_hours"], entry["account_id"]))
    return out


def _top(items, count: int = TOP_N) -> list[dict]:
    """最需处理前几条：已失效优先，其次按「还剩几小时」从近到远。

    排序键 = (状态档位, 剩余小时, -续期连续失败次数, 账号 id)：档位让「已经用不了」永远排在
    「快用不了」前面；剩余小时未知的排在同档位末尾（判不了不等于最急，也不等于没事）。
    """
    ranked = []
    for item in items:
        state = str(item.get("state") or "")
        action = str(item.get("next_action") or "none")
        if state == "ok" or action == "none":
            continue
        tier = 0 if state == "expired" else 1
        hour_key = float("inf")
        if item.get("expiry_known"):
            try:
                hour_key = float(item.get("expires_in_hours"))
            except (TypeError, ValueError):
                hour_key = float("inf")
        try:
            fails = int(item.get("renew_fail_count") or 0)
        except (TypeError, ValueError):
            fails = 0
        ranked.append((tier, hour_key, -fails, int(item["account_id"]), item))
    ranked.sort(key=lambda entry: entry[:4])
    out = []
    for tier, hour_key, neg_fails, account_id, item in ranked[:count]:
        reason_code = str(item.get("reason_code") or "")
        out.append({
            "account_id": account_id,
            "alias": str(item.get("alias") or "") or f"#{account_id}",
            "platform": str(item.get("platform") or ""),
            "kind": str(item.get("state") or ""),
            "kind_label": str(item.get("category_label") or ""),
            "reason_code": reason_code,
            # 中文原文（数据）；英文侧按 code 取短语，不认识就印 code，不机翻
            "reason": str(item.get("reason") or ""),
            "expire_at": str(item.get("effective_expires_at") or ""),
            "expires_in_hours": item.get("expires_in_hours"),
            "next_action": str(item.get("next_action") or "none"),
            "action_label": str(item.get("action_label") or ""),
            "renew_fail_count": -neg_fails,
            "needs_human": True,
        })
    return out


def _unknown_brief(item: dict) -> dict:
    return {"account_id": int(item["account_id"]),
            "alias": str(item.get("alias") or "") or f"#{int(item['account_id'])}",
            "platform": str(item.get("platform") or ""),
            "state": str(item.get("state") or ""),
            "reason_code": str(item.get("reason_code") or "")}


def _unknown(items) -> dict:
    """未知 / 判不了：到期时间推不出来、活性判不了。**既不并入失效，也不算修复。**

    到期时间未知再分两栏，因为用户的下一步不一样：还活着的（即将到期但排不出时间）要人去确认什么时候到期；
    已经失效的（到期时刻也不知道）不用管「什么时候」，直接重登。混成一栏读者分不清哪几个还能救。
    """
    expiry_live, expiry_dead, liveness_unknown = [], [], []
    for item in items:
        state = str(item.get("state") or "")
        if not item.get("expiry_known"):
            if state == "expiring_soon":
                expiry_live.append(_unknown_brief(item))
            elif state == "expired":
                expiry_dead.append(_unknown_brief(item))
        if str(item.get("liveness_state") or "") == credential_probe.UNKNOWN:
            liveness_unknown.append(_unknown_brief(item))
    return {
        "expiry_unknown": expiry_live,
        "expired_unknown": expiry_dead,
        "liveness_unknown": liveness_unknown,
        "count": len(expiry_live) + len(expiry_dead) + len(liveness_unknown),
        "note": "未知 = 判不了，不等于失败；degraded（降级但可用）同样单列，不计入失效与已修复",
    }


def collect(now=None) -> dict:
    """出一份周报的结构（只读取数，不写库、不发通知）。"""
    now_dt = _now(now)
    this_wk = week_bounds(now_dt, 0)
    last_wk = week_bounds(now_dt, 1)

    ledger = _ledger_rows(CRED_KINDS)
    dead_eps = episodes([row for row in ledger if str(row.get("kind")) in DEAD_KINDS])
    expiring_eps = episodes([row for row in ledger if str(row.get("kind")) == cred_alert_center.EXPIRING_SOON])
    failed_eps = episodes([row for row in ledger if str(row.get("kind")) == cred_alert_center.RENEW_FAILED])

    current = credential_watch.inspect_credentials(now=now_dt)
    items = list(current.get("items") or [])
    alerting = cred_alert_center.collect(now=now_dt)
    still_alerting = {int(entry["account_id"]) for entry in alerting}
    unread = cred_alert_center.summary(now=now_dt, sync=False).get("unread", 0)

    def metric(eps) -> dict:
        this_list = [_account_brief(ep) for ep in _in_window(eps, this_wk)]
        last_list = [_account_brief(ep) for ep in _in_window(eps, last_wk)]
        return {"this": len(this_list), "last": len(last_list),
                "delta": len(this_list) - len(last_list),
                "accounts": this_list, "last_accounts": last_list}

    fixed = _fixed(dead_eps, expiring_eps, items, still_alerting, this_wk)
    soon = upcoming(items)
    summary_now = current.get("summary") or {}

    return {
        "ok": True,
        "generated_at": now_dt.isoformat(timespec="seconds"),
        "week": {"start": this_wk["start"].isoformat(), "end": this_wk["end"].isoformat(),
                 "open": this_wk["open"]},
        "last_week": {"start": last_wk["start"].isoformat(), "end": last_wk["end"].isoformat()},
        "compare": {"dead": metric(dead_eps), "expiring": metric(expiring_eps),
                    "renew_failed": metric(failed_eps)},
        "fixed": fixed,
        "upcoming": soon,
        "upcoming_days": UPCOMING_DAYS,
        "top": _top(items),
        "unknown": _unknown(items),
        # 外部会话（客户端只读快照）：客户端切号即失效，建议迁移到本项目登录。
        # 与「新增到期 / 失效」分开：这批账号此刻可能完全正常，只是随时会被带走。
        "external": credential_watch.external_sessions(report=current),
        "snapshot": {
            "total": int(summary_now.get("total") or 0),
            "ok": int(summary_now.get("ok") or 0),
            "expiring_soon": int(summary_now.get("expiring_soon") or 0),
            "expired": int(summary_now.get("expired") or 0),
            "unread_alerts": int(unread or 0),
        },
        # 日报 / 面板引用本模块的方式（同一份取数与判定，不另起一套）
        "entry": {"service": "app.services.credential_weekly.collect/render/headline",
                  "cli": "python -m app.tools.weekly_credential"},
    }


# ------------------------------------------------------------------ 词条表（中 / 英各一套）
WEEKLY: dict[str, dict] = {
    "weekly.title": {"zh": "# 凭据健康周报 · {range}", "en": "# Credential health weekly · {range}"},
    "weekly.range.open": {"zh": "{start} 至 {end}（周一至今天）", "en": "{start} to {end} (Monday to today)"},
    "weekly.range.closed": {"zh": "{start} 至 {end}", "en": "{start} to {end}"},
    "weekly.headline": {
        "zh": "本周新增到期/失效 {new} 个（上周 {last}，{trend}）；已修复 {fixed} 个；未来 {days} 天内到期 {upcoming} 个。",
        "en": "New expiries/lapses this week: {new} (last week {last}, {trend_en}); recovered: {fixed}; expiring within {days} days: {upcoming}.",
    },
    "weekly.headline.empty": {
        "zh": "本周无相关事件：没有新增到期/失效（上周也没有），没有修复，未来 {days} 天内也没有即将到期的凭据。",
        "en": "No credential events this week: nothing new expired or lapsed (nor last week), nothing recovered, nothing expiring within {days} days.",
    },
    "weekly.trend.up": {"zh": "升 {n}", "en": "up {n}"},
    "weekly.trend.down": {"zh": "降 {n}", "en": "down {n}"},
    "weekly.trend.flat": {"zh": "持平", "en": "flat"},
    "weekly.section.compare": {"zh": "## 本周 vs 上周", "en": "## This week vs last week"},
    "weekly.metric.dead": {"zh": "- 新增到期/失效：本周 {now} 个 · 上周 {last} 个（{trend}）",
                           "en": "- New expiries/lapses: {now} this week · {last} last week ({trend_en})"},
    "weekly.metric.dead.empty": {"zh": "- 新增到期/失效：本周无相关事件",
                                 "en": "- New expiries/lapses: no such events this week"},
    "weekly.metric.expiring": {"zh": "- 新增即将到期：本周 {now} 个 · 上周 {last} 个（{trend}）",
                               "en": "- Newly expiring soon: {now} this week · {last} last week ({trend_en})"},
    "weekly.metric.expiring.empty": {"zh": "- 新增即将到期：本周无相关事件",
                                     "en": "- Newly expiring soon: no such events this week"},
    "weekly.metric.renew_failed": {"zh": "- 新增续期失败：本周 {now} 个 · 上周 {last} 个（{trend}）",
                                   "en": "- New renew failures: {now} this week · {last} last week ({trend_en})"},
    "weekly.metric.renew_failed.empty": {"zh": "- 新增续期失败：本周无相关事件",
                                         "en": "- New renew failures: no such events this week"},
    "weekly.section.fixed": {"zh": "## 已修复（本周内从告警恢复、此刻正常）",
                             "en": "## Recovered (left the alert state this week, ok now)"},
    "weekly.fixed.item": {
        "zh": "{idx}. {alias}（{platform}）· 上次异常 {last}（{kinds}）· 恢复在 {from} ~ {to} 之间",
        "en": "{idx}. {alias} ({platform_en}) · last alert {last} ({kinds_en}) · recovered between {from} and {to}",
    },
    "weekly.fixed.empty": {"zh": "本周没有从告警状态恢复的账号。", "en": "Nothing recovered this week."},
    "weekly.section.upcoming": {"zh": "## 仍在使用中的即将到期（未来 {days} 天内，按到期时间排序）",
                                "en": "## Expiring soon but still in use (within {days} days, soonest first)"},
    "weekly.upcoming.item": {
        "zh": "{idx}. {alias}（{platform}）· {expire_at} 到期 · 还剩 {hours} 小时 · 建议：{action}",
        "en": "{idx}. {alias} ({platform_en}) · expires {expire_at} · {hours}h left · next: {action_en}",
    },
    "weekly.upcoming.empty": {"zh": "未来 {days} 天内没有即将到期的凭据。", "en": "Nothing expires within {days} days."},
    "weekly.section.top": {"zh": "## 最需处理前 {n} 条", "en": "## Top {n} to handle first"},
    "weekly.top.item": {
        "zh": "{idx}. {alias}（{platform}）· {kind} · 原因：{reason} · 建议：{action}",
        "en": "{idx}. {alias} ({platform_en}) · {kind_en} · reason: {reason_en} · next: {action_en}",
    },
    "weekly.top.empty": {"zh": "现在没有需要人工处理的凭据事件。", "en": "Nothing needs a human right now."},
    "weekly.section.unknown": {"zh": "## 未知 / 判不了（不并入上面的失效与修复）",
                               "en": "## Unknown (kept apart from failures and recoveries)"},
    "weekly.unknown.item": {"zh": "- {label} {n} 个：{names}", "en": "- {label_en}: {n} ({names})"},
    "weekly.unknown.empty": {"zh": "- 没有未知项。", "en": "- None."},
    "weekly.unknown.expiry": {"zh": "到期时间判不出来（仍在使用中）", "en": "expiry time unknown (still in use)"},
    "weekly.unknown.expired": {"zh": "已失效但到期时刻也不知道", "en": "expired, expiry time also unknown"},
    "weekly.unknown.liveness": {"zh": "活性判不了", "en": "liveness cannot be determined"},
    "weekly.section.snapshot": {"zh": "## 本周概况（截至 {today}）", "en": "## Snapshot (as of {today})"},
    "weekly.snapshot": {"zh": "- 在册 {total} 个：正常 {ok} · 即将到期 {expiring} · 已失效 {expired}；未读告警 {unread} 条",
                        "en": "- {total} accounts: {ok} ok · {expiring} expiring · {expired} expired; {unread} unread alerts"},
    # 外部会话账号：独立一句（有才写，没有不占位）。它不是「已经坏了」，是「客户端一切号就失效」，
    # 所以给的是迁移建议（入口：账号详情 →「迁移到本项目登录」），不是重登建议。
    "weekly.external": {
        "zh": "- 外部会话 {n} 个（{names}；客户端导入的只读会话，客户端切号即失效）：建议到账号详情点「迁移到本项目登录」",
        "en": "- {n} {account_plural} ({names}) are read-only sessions imported from a client and break once that "
              "client switches accounts; next: open the account details and click "
              "\"Migrate to a sign-in of this project\"",
    },
    "weekly.snapshot.empty": {"zh": "- 库里还没有账号：先添加账号，周报才有可比的数。",
                              "en": "- No accounts yet: add one first, then the weekly report has something to compare."},
    "weekly.footnote": {
        "zh": "> 口径：新增按台账里「该事件第一次出现的那天」算，同一账号连续告警只算一次（中间缺 ≤{grace} 天不断开）；"
              "本周截止到今天，上周是完整的周一到周日。已修复 = 本周内从告警恢复且此刻正常，恢复日落在「最后异常日之后 ~ 今天」之间。"
              "未知 / degraded 单列，既不并入失效也不算修复。只读：不写库、不发通知、不含任何令牌。",
        "en": "> Method: a new event is counted on the first day it appears in the ledger; consecutive days for the same "
              "account count once (gaps of up to {grace} days do not split it). This week ends today; last week is the full "
              "Monday-Sunday. Recovered = left the alert state this week and is ok now, recovery falling between the last "
              "alert day and today. Unknown / degraded are listed separately and never counted as failures or recoveries. "
              "Read-only: no writes, no notifications, no tokens.",
    },
}
report_text.MESSAGES.update(WEEKLY)


def _trend(this: int, last: int) -> dict:
    """升 / 降 / 持平：给**消息节点**而不是字符串——report_text.render 只对节点按语言取模板，
    直接塞一个 code 字符串会原样印出 "weekly.trend.up"。同一个节点中英两侧各取各的模板。"""
    gap = int(this) - int(last)
    if gap > 0:
        return msg("weekly.trend.up", n=gap)
    if gap < 0:
        return msg("weekly.trend.down", n=abs(gap))
    return msg("weekly.trend.flat")


def _names(briefs: list[dict], english: bool = False) -> str:
    """未知段里的账号名单：中文用全角括号，英文用半角 + 平台英译名。"""
    parts = []
    for brief in briefs:
        platform = str(brief.get("platform") or "")
        if english:
            platform = report_text.platform_en(platform)
            parts.append(f"{brief['alias']} ({platform})" if platform else str(brief["alias"]))
        else:
            parts.append(f"{brief['alias']}（{platform}）" if platform else str(brief["alias"]))
    return (", " if english else "、").join(parts)


def _headline_node(report: dict) -> dict:
    """一句话结论：没有任何事件时用「无相关事件」那一条，不印 0。"""
    dead = (report.get("compare") or {}).get("dead") or {}
    fixed = report.get("fixed") or []
    soon = report.get("upcoming") or []
    days = int(report.get("upcoming_days") or UPCOMING_DAYS)
    this, last = int(dead.get("this") or 0), int(dead.get("last") or 0)
    if this == 0 and last == 0 and not fixed and not soon:
        return msg("weekly.headline.empty", days=days)
    trend = _trend(this, last)
    return msg("weekly.headline", new=this, last=last, trend=trend, trend_en=trend,
               fixed=len(fixed), upcoming=len(soon), days=days)


def headline(report: dict, lang: str = "zh") -> str:
    """一句话结论（日报 / 面板可以直接引用这一行，不必自己再算一遍）。"""
    return report_text.render(_headline_node(report), lang)


def render(report: dict | None = None, lang: str = "zh") -> str:
    """周报 Markdown（默认中文）。英文侧只印英文短语，绝不把中文原文丢进英文正文。"""
    report = report or collect()
    lang = "en" if str(lang).lower() == "en" else "zh"
    week = report.get("week") or {}
    days = int(report.get("upcoming_days") or UPCOMING_DAYS)
    lines: list[str] = []

    def add(code: str, **params):
        text = report_text.render(msg(code, **params), lang)
        if text:
            lines.append(text)

    def add_section(code: str, **params):
        """章节标题前留一空行：没有空行的 `##` 在部分 Markdown 渲染器里会被当成正文。"""
        if lines and lines[-1] != "":
            lines.append("")
        add(code, **params)

    def md(value) -> str:
        day = _day(value)
        return _md(day) if day else ""

    add("weekly.title", range=report_text.render(
        msg("weekly.range.open" if week.get("open") else "weekly.range.closed",
            start=md(week.get("start")), end=md(week.get("end"))), lang))
    lines.append("")
    lines.append(report_text.render(_headline_node(report), lang))

    add_section("weekly.section.compare")
    for key in ("dead", "expiring", "renew_failed"):
        block = (report.get("compare") or {}).get(key) or {}
        this, last = int(block.get("this") or 0), int(block.get("last") or 0)
        if this == 0 and last == 0:
            add(f"weekly.metric.{key}.empty")
            continue
        trend = _trend(this, last)
        add(f"weekly.metric.{key}", now=this, last=last, trend=trend, trend_en=trend)

    add_section("weekly.section.fixed")
    fixed = report.get("fixed") or []
    if not fixed:
        add("weekly.fixed.empty")
    for idx, entry in enumerate(fixed, start=1):
        add("weekly.fixed.item", idx=idx, alias=entry["alias"], platform=entry["platform"],
            platform_en=report_text.platform_en(entry["platform"]), last=md(entry["last_alert_date"]),
            kinds="、".join(entry.get("kind_labels") or []),
            kinds_en=", ".join(entry.get("kind_labels_en") or []),
            **{"from": md(entry["recovered_from"]), "to": md(entry["recovered_to"])})

    add_section("weekly.section.upcoming", days=days)
    soon = report.get("upcoming") or []
    if not soon:
        add("weekly.upcoming.empty", days=days)
    for idx, entry in enumerate(soon, start=1):
        add("weekly.upcoming.item", idx=idx, alias=entry["alias"], platform=entry["platform"],
            platform_en=report_text.platform_en(entry["platform"]),
            expire_at=_stamp(entry.get("expire_at")), hours=f"{entry['expires_in_hours']:g}",
            action=entry.get("action_label") or "",
            action_en=ACTION_EN.get(str(entry.get("next_action") or ""),
                                    str(entry.get("next_action") or "")))

    add_section("weekly.section.top", n=TOP_N)
    top = report.get("top") or []
    if not top:
        add("weekly.top.empty")
    for idx, entry in enumerate(top, start=1):
        code = str(entry.get("reason_code") or "")
        add("weekly.top.item", idx=idx, alias=entry["alias"], platform=entry["platform"],
            platform_en=report_text.platform_en(entry["platform"]),
            kind=entry.get("kind_label") or entry.get("kind") or "",
            kind_en=KIND_EN.get(str(entry.get("kind") or ""), str(entry.get("kind") or "")),
            reason=entry.get("reason") or cred_alert_center.KIND_LABELS.get(str(entry.get("kind") or ""), ""),
            reason_en=REASON_EN.get(code, f"reason code {code}" if code else ""),
            action=entry.get("action_label") or "",
            action_en=ACTION_EN.get(str(entry.get("next_action") or ""),
                                    str(entry.get("next_action") or "")))

    add_section("weekly.section.unknown")
    unknown = report.get("unknown") or {}
    expiry_unknown = unknown.get("expiry_unknown") or []
    expired_unknown = unknown.get("expired_unknown") or []
    liveness_unknown = unknown.get("liveness_unknown") or []
    if not expiry_unknown and not expired_unknown and not liveness_unknown:
        add("weekly.unknown.empty")
    for key, group in (("expiry", expiry_unknown), ("expired", expired_unknown),
                       ("liveness", liveness_unknown)):
        if not group:
            continue
        add("weekly.unknown.item",
            label=report_text.render(msg(f"weekly.unknown.{key}"), "zh"),
            label_en=report_text.render(msg(f"weekly.unknown.{key}"), "en"),
            n=len(group), names=_names(group, english=lang == "en"))

    snapshot = report.get("snapshot") or {}
    add_section("weekly.section.snapshot", today=md(week.get("end")))
    if int(snapshot.get("total") or 0) == 0:
        add("weekly.snapshot.empty")
    else:
        add("weekly.snapshot", total=int(snapshot.get("total") or 0), ok=int(snapshot.get("ok") or 0),
            expiring=int(snapshot.get("expiring_soon") or 0), expired=int(snapshot.get("expired") or 0),
            unread=int(snapshot.get("unread_alerts") or 0))
    external = report.get("external") or {}
    ext_count = int(external.get("count") or 0)
    if ext_count:                                   # 没有 external 账号时整行不出现，不写「0 个」
        # 名单里给平台**显示名**（不是平台 key）：英文侧才能按 report_text.platform_en 换成译名
        briefs = [{"alias": str(a.get("alias") or ""),
                   "platform": str(a.get("platform_name") or a.get("platform") or "")}
                  for a in (external.get("accounts") or [])]
        add("weekly.external", n=ext_count,
            account_plural=report_text.plural(ext_count, "account", "accounts"),
            names=_names(briefs, english=lang == "en"))

    lines.append("")
    add("weekly.footnote", grace=GRACE_DAYS)
    return "\n".join(lines).rstrip() + "\n"
