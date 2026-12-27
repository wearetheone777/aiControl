"""积分到期预测与提前提醒。

只读聚合 point_expiries（不写一行、不改既有到期记录），回答三件事：
  · 未来 N 天里哪几天有积分到期、分别多少分；
  · 按账号看清单（哪天到期、多少分、来自哪条记录 ref_id / 是平台上报还是规则估算）；
  · 缺数据一律标 unknown——「整账号没有任何到期数据」不给 0，占位 0 分行也不当 0 算，
    合计里只加已知部分并给出 unknown_count，界面必须能把未知与 0 分开显示。

提前提醒走 notifier.emit，dedup_key = 事件|账号|到期日：同一账号同一到期日那一批只提醒一次，
重复调用是去重（不重复发），没发出去的写进 undelivered 明说。
"""
from __future__ import annotations

from datetime import date, timedelta

from .. import config, db

EVENT = "expire_forecast"
DEFAULT_WINDOW_DAYS = 7        # 默认看未来 7 天（含今天）
DEFAULT_LEAD_DAYS = 2          # 默认提前 2 天提醒
MAX_WINDOW_DAYS = 90
MAX_LEAD_DAYS = 30


def _clamp(value, default: int, lo: int, hi: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return min(max(number, lo), hi)


def _resolve_window(value) -> int:
    """预测窗口天数：显式传值优先，其次面板设置，最后默认 7 天。"""
    if value is not None:
        return _clamp(value, DEFAULT_WINDOW_DAYS, 1, MAX_WINDOW_DAYS)
    from . import settings
    return _clamp(settings.get("expiry_forecast_days"), DEFAULT_WINDOW_DAYS, 1, MAX_WINDOW_DAYS)


def _resolve_lead(value) -> int:
    """提前几天提醒：显式传值优先，其次面板设置，最后默认 2 天。"""
    if value is not None:
        return _clamp(value, DEFAULT_LEAD_DAYS, 0, MAX_LEAD_DAYS)
    from . import settings
    return _clamp(settings.get("expiry_lead_days"), DEFAULT_LEAD_DAYS, 0, MAX_LEAD_DAYS)


def _parse_day(text) -> date | None:
    """到期日：可能是 YYYY-MM-DD，也可能带时分秒（WorkBuddy 逐包）。解析不了就是 None。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _account_rows() -> dict[int, dict]:
    """参与统计的账号（不含回收站与演示账号，口径同到期面板 / 积分中心）。"""
    from . import maintenance
    rows = db.all("SELECT * FROM accounts WHERE status != 'deleted' ORDER BY id")
    return {int(r["id"]): r for r in rows if not maintenance.is_demo_account(r)}


def _expiry_rows() -> list[dict]:
    """未标记过期的到期记录（只读；status='expired' 的历史行不算未来到期）。"""
    return db.all("SELECT e.id, e.account_id, e.points, e.expire_at, e.source, e.ref_id, e.label "
                  "FROM point_expiries e WHERE e.status != 'expired' ORDER BY e.expire_at, e.id")


def _account_state(items: list[dict], has_data: bool) -> str:
    """known 全部已知 / partial 有金额未知的条目 / none 有数据但窗口内没有到期 / unknown 完全没有数据。"""
    if not has_data:
        return "unknown"
    if not items:
        return "none"
    return "known" if all(i["points"] is not None for i in items) else "partial"


def forecast(days=None, *, today: date | None = None) -> dict:
    """未来 N 天的到期预测（只读）。窗口 = 今天 … 今天+N（含两端，与到期面板「N 天内」同口径）。

    每个条目给出：账号、平台、到期分（未知时是 null，不是 0）、来源记录（expiry_id / ref_id）、
    是否规则估算、剩余天数。按日聚合再加一份按账号的汇总，两份合计都只加已知部分。
    """
    from ..adapters import registry

    win = _resolve_window(days)
    start = today or config.today()
    end = start + timedelta(days=win)
    accounts = _account_rows()

    days_map: dict[str, dict] = {}
    per_account: dict[int, list[dict]] = {}
    seen: dict[int, bool] = {}
    for row in _expiry_rows():
        aid = int(row["account_id"])
        account = accounts.get(aid)
        if account is None:
            continue                                 # 回收站 / 演示账号：与到期面板一致，不计
        seen[aid] = True
        expire_day = _parse_day(row["expire_at"])
        if expire_day is None or expire_day < start or expire_day > end:
            continue                                 # 窗口外（已过期或更远）：不出现
        points = int(row["points"] or 0)
        known = points > 0                           # 占位 0 分 = 金额未知，不当 0 算
        item = {
            "expiry_id": int(row["id"]), "account_id": aid,
            "alias": account["alias"] or f"#{aid}",
            "platform": registry.platform_name(account["platform"]), "platform_key": account["platform"],
            "account_status": account["status"],
            "points": points if known else None, "known": known,
            "source": row["source"] or "reported", "estimated": (row["source"] or "reported") == "rule",
            "ref_id": row["ref_id"] or "", "label": row["label"] or "",
            "expire_at": str(row["expire_at"]), "days_left": (expire_day - start).days,
        }
        day = days_map.setdefault(expire_day.isoformat(),
                                  {"date": expire_day.isoformat(), "days_left": item["days_left"], "items": []})
        day["items"].append(item)
        per_account.setdefault(aid, []).append(item)

    out_days = []
    for day in sorted(days_map.values(), key=lambda d: d["date"]):
        items = sorted(day["items"], key=lambda i: (-(i["points"] or 0), i["account_id"], i["expiry_id"]))
        known_total = sum(i["points"] for i in items if i["points"] is not None)
        unknown = [i for i in items if i["points"] is None]
        out_days.append({
            "date": day["date"], "days_left": day["days_left"], "items": items,
            "points": known_total, "count": len(items), "accounts": len({i["account_id"] for i in items}),
            "unknown_count": len(unknown), "partial": bool(unknown),
            "estimated_points": sum(i["points"] for i in items if i["points"] is not None and i["estimated"]),
        })

    accounts_out, unknown_accounts = [], []
    for aid in sorted(accounts):
        account = accounts[aid]
        mine = per_account.get(aid, [])
        state = _account_state(mine, seen.get(aid, False))
        entry = {
            "account_id": aid, "alias": account["alias"] or f"#{aid}",
            "platform": registry.platform_name(account["platform"]), "platform_key": account["platform"],
            "account_status": account["status"], "state": state,
            "points": None if state == "unknown" else sum(i["points"] for i in mine if i["points"] is not None),
            "count": len(mine), "unknown_count": len([i for i in mine if i["points"] is None]),
            "dates": sorted({i["expire_at"] for i in mine}),
        }
        accounts_out.append(entry)
        if state == "unknown":
            # 没有任何到期数据：不能当成「0 分到期」，只能标未知
            unknown_accounts.append({**entry, "reason": "no_expiry_records"})

    all_items = [i for day in out_days for i in day["items"]]
    total = {
        "points": sum(day["points"] for day in out_days), "count": len(all_items),
        "accounts": len({i["account_id"] for i in all_items}),
        "unknown_count": len([i for i in all_items if i["points"] is None]),
        "unknown_accounts": len(unknown_accounts),
        "estimated_points": sum(day["estimated_points"] for day in out_days),
        "partial": any(day["partial"] for day in out_days) or bool(unknown_accounts),
    }
    return {
        "generated_at": config.now().isoformat(timespec="seconds"), "today": start.isoformat(),
        "window_days": win, "from": start.isoformat(), "to": end.isoformat(),
        "days": out_days, "accounts": accounts_out, "unknown": unknown_accounts,
        "total": total,
    }


def _group_key(account_id: int, expire_day: str) -> str:
    """同账号同一到期日 = 同一批：跨多次运行都只提醒一次。"""
    return f"{EVENT}|{int(account_id)}|{expire_day}"


def _group_message(group: dict) -> dict:
    """一个（账号, 到期日）批次的消息：金额未知就明说未知，不写 0。"""
    from . import notifier
    alias, platform = group["alias"], group["platform"]
    head = f"{alias}（{platform}）：{group['expire_at']} 到期"
    head += f"，{group['points']} 积分" if group["known"] else "，金额未知（平台没报分数）"
    head += f"，剩余 {group['days_left']} 天"
    if group["estimated"]:
        head += "（到期日按平台积分时效规则估算）"
    lines = [head]
    for item in group["items"]:
        if item["label"] or item["ref_id"]:
            amount = f"{item['points']} 分" if item["points"] is not None else "金额未知"
            lines.append(f"· {amount}（来源：{item['label'] or item['ref_id']}）")
    if group["unknown_count"]:
        lines.append(f"其中 {group['unknown_count']} 条金额未知，合计只算了已知部分")
    return notifier.message(f"积分将到期：{alias} 还有 {group['days_left']} 天", lines,
                            "critical" if group["days_left"] <= 1 else "warn", targets=[group])


def remind(*, lead_days: int | None = None, days=None, do_notify: bool = True,
           today: date | None = None) -> dict:
    """提前 X 天提醒：把进入提醒窗口的到期项按（账号, 到期日）发一条，重复调用只去重。

    只读 point_expiries（预测本身不写库）；唯一的写入是通知记录本身的去重行。
    do_notify=False 只算不发（面板预览用）。
    """
    from . import notifier

    lead = _resolve_lead(lead_days)
    # 提醒窗口不能比提前天数窄：否则「提前 10 天提醒、窗口 7 天」时更远的到期项永远进不了提醒
    win = max(_resolve_window(days), lead)
    fc = forecast(win, today=today)
    due: list[dict] = []
    for day in fc["days"]:
        if day["days_left"] > lead:
            continue                                 # 还没进提醒窗口
        groups: dict[int, list[dict]] = {}
        for item in day["items"]:
            groups.setdefault(item["account_id"], []).append(item)
        for aid, items in sorted(groups.items()):
            known_items = [i for i in items if i["points"] is not None]
            unknown = [i for i in items if i["points"] is None]
            due.append({
                "account_id": aid, "alias": items[0]["alias"], "platform": items[0]["platform"],
                "platform_key": items[0]["platform_key"], "expire_at": day["date"],
                "days_left": day["days_left"],
                "points": sum(i["points"] for i in known_items) if known_items else None,
                "known": bool(known_items), "estimated": all(i["estimated"] for i in items),
                "unknown_count": len(unknown), "items": items,
                "dedup_key": _group_key(aid, day["date"]),
            })

    sent = deduped = 0
    undelivered: list[dict] = []
    for group in due:
        if not do_notify:
            group.update(status="preview", sent=False)
            continue
        out = notifier.emit(EVENT, _group_message(group), account_id=group["account_id"],
                            dedup_key=group["dedup_key"])
        group.update(status=out["status"], sent=bool(out["sent"]))
        if out["sent"]:
            sent += 1
        elif out["status"] == "deduped":
            deduped += 1
        else:
            # 没发出去的明说：哪个账号哪一天、各渠道为什么没成
            reasons = {key: (res.get("message") or res.get("status")) for key, res in (out["channels"] or {}).items()}
            undelivered.append({
                "account_id": group["account_id"], "alias": group["alias"], "expire_at": group["expire_at"],
                "status": out["status"], "channels": reasons,
                "message": "没有配置通知渠道" if not reasons else "；".join(f"{k}：{v}" for k, v in reasons.items()),
            })
    return {
        "ok": True, "generated_at": fc["generated_at"], "lead_days": lead, "window_days": fc["window_days"],
        "from": fc["from"], "to": fc["to"], "due": due, "sent": sent, "deduped": deduped,
        "undelivered": undelivered, "delivered_all": bool(due) and not undelivered and bool(do_notify),
        "notify": bool(do_notify),
    }
