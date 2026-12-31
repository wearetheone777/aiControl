"""Qoder 国际版活动多账号按顺序轮换（F06 剩余项）。

国际版每日 100 Credits 活动每台设备每天限领一个账号（2026-12-20 真机核对结论），
多账号混着跑会互相抢同一个设备名额。这里按「设备」分组，每组内的账号按 id 顺序
每天轮换一个先领：
  · 轮换是确定性的：今天先领的账号 = 组内第 (日期序数 % 账号数) 个，隔天顺延一个；
  · 某个账号当天明确没领成（失败 / 登录失效 / 无活动 / 受限）时，当天按顺序顺延到
    下一个账号；领成（ok / already）后，同组其它账号当天不再发请求；
  · 当天轮流结果记在 qoder_rotations 表（每个用户每台设备每天一条：表按 owner 隔离，
    唯一键是 UNIQUE(run_date, device_key, owner_id)，不同用户的同日同设备行互不冲突、
    也互相看不到——设备名额在平台侧是物理设备口径，但用户之间不该共享一条记录）；
  · 冷却中的账号仍由它自己到点重试，不顺延到别人（避免把一次限流当成失败跳过）。

只对 platform=qoder 且 edition=intl 的启用账号生效；国内版照常各自签到。
"""
from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone

from .. import config, db, security

TZ_CN = timezone(timedelta(hours=8))
WIN_HOUR, WIN_MINUTE = 10, 5          # 活动 10:00（UTC+8）刷新，留 5 分钟给服务端下发
CLAIMED_RESULTS = ("ok", "already")
NOTE = "国际版每台设备每天限领一个账号；按账号 id 顺序每天轮换，没领成当天顺延"


def _cred(row) -> dict:
    try:
        data = json.loads(security.decrypt(row["credential_ref"]) or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def edition_of(row) -> str:
    """和网关 / 账号页同一个口径：凭据 edition=intl 或国际站域名算国际版。"""
    cred = _cred(row)
    edition = str(cred.get("edition") or "").lower()
    if edition in ("cn", "intl"):
        return edition
    try:
        from ..gateway.pool import edition_of as pool_edition_of
        return pool_edition_of(row)
    except Exception:
        url = str(cred.get("base_url") or cred.get("domain") or "").lower()
        return "intl" if "qoder.sh" in url else "cn"


def device_key(row) -> str:
    """同一台设备的账号分到一组：优先客户端 machine_id，其次 machine_token / machine_code。

    都没有时归到 default 组（没有设备头的账号本来就共享服务端的默认设备口径）。
    """
    cred = _cred(row)
    for key in ("machine_id", "machine_token", "machine_code"):
        value = cred.get(key)
        if isinstance(value, str) and value.strip():
            return f"{key}:{value.strip()}"
    return "default"


def accounts() -> list:
    rows = db.all("SELECT * FROM accounts WHERE platform = 'qoder' AND status = 'active' ORDER BY id")
    return [r for r in rows if edition_of(r) == "intl"]


def groups() -> dict[str, list]:
    out: dict[str, list] = {}
    for row in accounts():
        out.setdefault(device_key(row), []).append(row)
    return out


def _row(day_iso: str, device: str):
    return db.one("SELECT * FROM qoder_rotations WHERE run_date = ? AND device_key = ?", (day_iso, device))


def _initial_pick(day: date, group: list):
    return group[day.toordinal() % len(group)]


def _ensure_row(day: date, device: str, group: list):
    row = _row(day.isoformat(), device)
    if row is not None:
        return row
    pick = _initial_pick(day, group)
    db.insert("qoder_rotations", {
        "run_date": day.isoformat(), "device_key": device, "account_id": pick["id"],
        "status": "scheduled", "result": "", "code": "", "message": "",
        "attempts": 1, "created_at": db.now(), "updated_at": db.now()})
    return _row(day.isoformat(), device)


def _advance(rot, group: list, visited: set):
    """顺延到组内下一个还没试过的账号；没有就返回 None。"""
    ids = [r["id"] for r in group]
    owner_id = int(rot["account_id"])
    pos = ids.index(owner_id) if owner_id in ids else -1
    for step in range(1, len(group) + 1):
        candidate = group[(pos + step) % len(group)]
        if candidate["id"] not in visited:
            return candidate
    return None


def _seconds_to_window(target_day: date) -> int:
    now = datetime.now(TZ_CN)
    target = datetime.combine(target_day, time(WIN_HOUR, WIN_MINUTE), tzinfo=TZ_CN)
    if target <= now:
        target = datetime.combine(target_day + timedelta(days=1), time(WIN_HOUR, WIN_MINUTE), tzinfo=TZ_CN)
    return max(int((target - now).total_seconds()), 60)


def next_turn_date(day: date, index: int, count: int) -> date:
    """按日历轮换这个账号下一次排第一的日子（今天已经是它排第一就等下一轮）。"""
    if count <= 0:
        return day
    delta = (index - (day.toordinal() % count)) % count
    if delta <= 0:
        delta += count
    return day + timedelta(days=delta)


def _decision(target, day: date, device: str, group: list, rot, owner, phase: str) -> dict:
    ids = [r["id"] for r in group]
    this_index = ids.index(target["id"])
    count = len(group)
    next_day = next_turn_date(day, this_index, count)
    owner_id = int(owner["id"]) if owner is not None else None
    owner_alias = owner["alias"] if owner is not None else ""
    is_owner = owner_id == target["id"] and phase in ("claimed", "waiting", "pending")
    if is_owner:
        return {"applicable": True, "allowed": True, "device": device, "day": day.isoformat(),
                "owner_id": owner_id, "owner_alias": owner_alias, "next_turn_date": next_day.isoformat(),
                "message": "", "retry_after": 0}
    if phase == "claimed":
        message = (f"Qoder 国际版每台设备每天限领一个账号：今日已由「{owner_alias}」领取；"
                   f"本账号下次轮到 {next_day.isoformat()}（10:00 UTC+8 后）")
        wait_day = next_day
    elif phase == "pending":
        message = (f"Qoder 国际版每台设备每天限领一个账号：今日轮到「{owner_alias}」（正在等待重试）；"
                   f"本账号下次轮到 {next_day.isoformat()}")
        wait_day = next_day
    elif phase == "waiting":
        message = (f"Qoder 国际版每台设备每天限领一个账号：今日按顺序轮到「{owner_alias}」；"
                   f"本账号下次轮到 {next_day.isoformat()}（10:00 UTC+8 后）")
        wait_day = next_day
    else:
        message = "Qoder 国际版每台设备每天限领一个账号：今天各账号都已尝试，明天按顺序继续轮换"
        wait_day = day + timedelta(days=1)
    return {"applicable": True, "allowed": False, "device": device, "day": day.isoformat(),
            "owner_id": owner_id, "owner_alias": owner_alias, "next_turn_date": next_day.isoformat(),
            "message": message, "retry_after": _seconds_to_window(wait_day)}


def gate(account_id: int, day: date | None = None) -> dict:
    """这个账号今天能不能领。返回 {applicable, allowed, message, retry_after, ...}。

    applicable=False 表示不归轮换管（不是 Qoder / 不是国际版 / 账号已不启用），调用方照常跑。
    """
    target = db.one("SELECT * FROM accounts WHERE id = ? AND status != 'deleted'", (account_id,))
    if not target or target["platform"] != "qoder" or edition_of(target) != "intl":
        return {"applicable": False, "allowed": True}
    device = device_key(target)
    group = groups().get(device) or []
    if target["id"] not in [r["id"] for r in group]:
        return {"applicable": False, "allowed": True}
    day = day or config.today()
    rot = _ensure_row(day, device, group)
    visited: set[int] = set()
    for _ in range(len(group) + 1):
        owner_id = int(rot["account_id"])
        if owner_id in visited:
            break
        visited.add(owner_id)
        owner = next((r for r in group if r["id"] == owner_id), None)
        if owner is None:
            nxt = _advance(rot, group, visited)
            if nxt is None:
                break
            rot = _update_owner(rot, nxt, "原轮到的账号已不在启用列表，顺延下一个")
            continue
        rec = db.one("SELECT result FROM checkin_records WHERE account_id = ? AND checkin_date = ?",
                     (owner_id, day.isoformat()))
        result = rec["result"] if rec else None
        if result in CLAIMED_RESULTS:
            return _decision(target, day, device, group, rot, owner, "claimed")
        if result is None:
            return _decision(target, day, device, group, rot, owner, "waiting")
        if result == "cooldown":
            return _decision(target, day, device, group, rot, owner, "pending")
        # 今天明确没领成（失败 / 登录失效 / 无活动 / 不适合签到 / 受限）：按顺序顺延下一个账号
        nxt = _advance(rot, group, visited)
        if nxt is None:
            break
        rot = _update_owner(rot, nxt, f"「{owner['alias']}」今日未成功（{result}），顺延到「{nxt['alias']}」")
    return _decision(target, day, device, group, rot, None, "exhausted")


def _update_owner(rot, nxt, note: str):
    db.update("qoder_rotations", rot["id"], {
        "account_id": nxt["id"], "status": "rotated", "result": "", "code": "",
        "message": note[:300], "attempts": int(rot["attempts"] or 1) + 1, "updated_at": db.now()})
    return db.one("SELECT * FROM qoder_rotations WHERE id = ?", (rot["id"],))


def record(account_id: int, result: dict, day: date | None = None) -> None:
    """把一次实际执行的结果记到当天的轮换行（只有当天轮到的账号才记）。"""
    target = db.one("SELECT * FROM accounts WHERE id = ? AND status != 'deleted'", (account_id,))
    if not target or target["platform"] != "qoder" or edition_of(target) != "intl":
        return
    day = day or config.today()
    rot = _row(day.isoformat(), device_key(target))
    if rot is None or int(rot["account_id"]) != int(account_id):
        return
    outcome = str(result.get("result") or "")
    status = "claimed" if outcome in CLAIMED_RESULTS else "pending" if outcome == "cooldown" else (
        "skipped" if outcome == "skipped" else "failed")
    db.update("qoder_rotations", rot["id"], {
        "status": status, "result": outcome, "code": str(result.get("code") or "")[:40],
        "message": str(result.get("message") or "")[:300], "updated_at": db.now()})


def plan(day: date | None = None) -> list[dict]:
    """按设备分组给出今天的轮换计划（只读，不写库）。"""
    day = day or config.today()
    out = []
    for device, group in groups().items():
        ids = [r["id"] for r in group]
        rot = _row(day.isoformat(), device)
        owner_id = int(rot["account_id"]) if rot is not None and int(rot["account_id"]) in ids \
            else _initial_pick(day, group)["id"]
        index = ids.index(owner_id)
        owner = group[index]
        nxt = group[(index + 1) % len(group)]
        out.append({
            "device": device, "day": day.isoformat(),
            "accounts": [{"id": r["id"], "alias": r["alias"], "is_today": r["id"] == owner_id} for r in group],
            "today_account_id": owner_id, "today_alias": owner["alias"], "index": index,
            "next_account_id": nxt["id"], "next_account_alias": nxt["alias"],
            "status": rot["status"] if rot is not None else "scheduled",
            "result": rot["result"] if rot is not None else "",
            "message": rot["message"] if rot is not None else "",
            "note": NOTE,
        })
    return out


def describe(account_id: int, day: date | None = None) -> dict:
    """给账号详情 / 面板用：这个账号在轮换里的位置、今天轮到谁、下次什么时候轮到它。"""
    target = db.one("SELECT * FROM accounts WHERE id = ? AND status != 'deleted'", (account_id,))
    if not target or target["platform"] != "qoder" or edition_of(target) != "intl":
        return {"applicable": False}
    day = day or config.today()
    device = device_key(target)
    for entry in plan(day):
        if entry["device"] != device:
            continue
        ids = [a["id"] for a in entry["accounts"]]
        if target["id"] not in ids:
            return {"applicable": False}
        index = ids.index(target["id"])
        return {"applicable": True, **entry, "account_id": target["id"],
                "is_today": entry["today_account_id"] == target["id"],
                "next_turn_date": next_turn_date(day, index, len(ids)).isoformat()}
    return {"applicable": False}
