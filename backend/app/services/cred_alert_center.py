"""凭据告警收件箱：把「凭据要人处理」这件事落到面板首页，不依赖通知渠道是否配置。

背景（2026-12-29）：12-28 用户定了「通知渠道先不配」，于是千问 #39 的两条到期预警（提前 42.6h / 18.6h）
全部按 skipped 落库，界面上没有任何出口可以看见；账号在 12-29 02:05 静默过期。
没有通知渠道时，面板首页就是唯一出口——本模块负责把「未读告警」这件事落库、可数、可点掉。

红线与口径：
- **不复制判定**：状态与原因一律复用 ``credential_watch.inspect_credentials``（只读：不联网、不改账号、
  不发通知）与 ``accounts.status='expired'``；本模块不改 credential_watch 的告警生成与去重逻辑，
  也不动通知发送链路（``notifications`` 表只管「发出去没有」）。
- **未读落库**：去重键 = ``(owner_id, account_id, kind, event_date)``，见 ``KEY_COLUMNS``。
  同一天同一账号同一事件类型只算一条；换了日期（第二天仍未处理）就是新的一条未读——
  日期必须进键，历史上「去重键缺日期导致告警永不发」就是这么出的（见 test_cred_alert_badge 反向验证）。
- 已读由用户在面板上点开 / 点「标记已读」写入 ``read_at``；重启不丢（读的是库里的值，不用浏览器 localStorage）。
- 不存也不回传令牌、Cookie、密钥：只留别名 / 平台 / 结论句（经 ``runlog.redact`` 脱敏）。
"""
from __future__ import annotations

from datetime import datetime

from .. import config, db
from . import credential_watch, runlog

#: 需处理的事件类型（机器可读；界面文案见 KIND_LABELS）
NO_SESSION = "no_session"
EXPIRED = "expired"
EXPIRING_SOON = "expiring_soon"
RENEW_FAILED = "renew_failed"
KINDS = (NO_SESSION, EXPIRED, EXPIRING_SOON, RENEW_FAILED)
#: 非凭据类的系统告警（备份演练等）：同一个未读台账、同一套去重口径（键含日期），但**存活**
#: 由写入方自己维护——refresh() 的归档只归档凭据类 KINDS，不会把它们顺手标成已读。
SYSTEM_KINDS = ("backup_drill_inconsistent", "backup_drill_failed")
KIND_LABELS = {
    NO_SESSION: "登录失效",
    EXPIRED: "凭据已失效",
    EXPIRING_SOON: "凭据即将到期",
    RENEW_FAILED: "续期失败",
    "backup_drill_inconsistent": "备份演练不一致",
    "backup_drill_failed": "备份演练失败",
}

#: 去重键的列（顺序即 SQL 条件顺序）。**日期必须在里面**：缺日期 = 第二天起的新告警永远进不来。
KEY_COLUMNS = ("account_id", "kind", "event_date")


def _now(now: datetime | None = None) -> datetime:
    current = now or config.now()
    return current.replace(tzinfo=None) if current.tzinfo is not None else current


def _stamp(now: datetime | None = None) -> str:
    return _now(now).isoformat(timespec="seconds")


def _relative(hours) -> str:
    """相对时间（绝对时间另给 expire_at）：说清是「还剩」还是「已过期」，未知就写未知。"""
    if hours is None:
        return "到期时间未知"
    try:
        value = float(hours)
    except (TypeError, ValueError):
        return "到期时间未知"
    if value <= 0:
        return f"已过期 {abs(value):.1f} 小时"
    return f"还剩 {value:.1f} 小时"


def _kinds_for(item: dict) -> list:
    """这个账号现在要人处理哪几件事。

    一个账号可以同时有两件事（例：登录已失效 + 续期也失败过），它们恢复路径不同，各记一条。
    同一根因不重复计：``status='expired'`` 的账号只报「登录失效」，不再叠一条「凭据已失效」。
    """
    account_status = str(item.get("account_status") or "")
    state = str(item.get("state") or "")
    out = []
    if account_status == "expired":
        out.append(NO_SESSION)
    elif state == "expired":
        out.append(EXPIRED)
    elif state == "expiring_soon":
        out.append(EXPIRING_SOON)
    try:
        fails = int(item.get("renew_fail_count") or 0)
    except (TypeError, ValueError):
        fails = 0
    if fails > 0:
        out.append(RENEW_FAILED)
    return out


def collect(now: datetime | None = None) -> list[dict]:
    """当前所有「要人处理」的凭据事件（只读聚合，一份实现）。

    数据源只有一处：``credential_watch.inspect_credentials``（已失效 / 即将到期 / 正常 +
    原因 + 有效到期时间 + 续期失败次数 + 下一步动作），加上它已经算好的 ``account_status``。
    """
    now_dt = _now(now)
    report = credential_watch.inspect_credentials(now=now_dt)
    day = now_dt.date().isoformat()
    out = []
    for item in report.get("items") or []:
        kinds = _kinds_for(item)
        if not kinds:
            continue
        reason = str(item.get("reason") or "")
        if RENEW_FAILED in kinds:
            fails = int(item.get("renew_fail_count") or 0)
            extra = f"续期已连续失败 {fails} 次"
            if item.get("renew_retry_at"):
                extra += f"，下次自动重试 {item['renew_retry_at']}"
            reason = f"{reason}；{extra}" if reason else extra
        for kind in kinds:
            out.append({
                "account_id": int(item["account_id"]),
                "kind": kind,
                "event_date": day,
                "alias": str(item.get("alias") or ""),
                "platform": str(item.get("platform") or ""),
                "reason": runlog.redact(reason)[:500],
                "expire_at": item.get("effective_expires_at"),
                "expires_in_hours": item.get("expires_in_hours"),
                "action": str(item.get("next_action") or ""),
                "action_label": str(item.get("action_label") or ""),
            })
    return out


def _key(item) -> tuple:
    """去重键的值（item 可以是待写入的 dict，也可以是库里读出来的行）。键的列只在 KEY_COLUMNS 里写一次。"""
    return tuple(item[col] for col in KEY_COLUMNS)


def _find(item: dict):
    """按去重键找已有行（列顺序取自 KEY_COLUMNS，改键只需改那一处）。"""
    where = " AND ".join(f"{col} = ?" for col in KEY_COLUMNS)
    return db.one(f"SELECT * FROM cred_alerts WHERE {where} ORDER BY id LIMIT 1", _key(item))


def refresh(now: datetime | None = None) -> dict:
    """把当前需处理项同步进未读台账（幂等）。

    - 键不存在 → 记一条未读；
    - 键已存在 → 只刷新展示字段（原因 / 到期时间 / 下一步），**不动 read_at 与 seen_at**，
      所以「点掉之后重启仍是已读」；
    - 账号当天已经处理好的（当天那条未读不再出现在当前清单里）→ 自动归档，不让角标一直挂着。
    """
    now_dt = _now(now)
    stamp = _stamp(now_dt)
    items = collect(now_dt)
    created = updated = archived = 0
    alive = set()
    for item in items:
        key = _key(item)
        if key in alive:
            continue
        alive.add(key)
        row = _find(item)
        payload = {"alias": item["alias"], "platform": item["platform"], "reason": item["reason"],
                   "expire_at": item["expire_at"], "expires_in_hours": item["expires_in_hours"],
                   "action": item["action"], "action_label": item["action_label"], "updated_at": stamp}
        if row is None:
            db.insert("cred_alerts", {**payload, "account_id": item["account_id"], "kind": item["kind"],
                                      "event_date": item["event_date"], "seen_at": stamp, "read_at": None})
            created += 1
            continue
        changes = {name: value for name, value in payload.items() if row[name] != value}
        if changes:
            db.update("cred_alerts", int(row["id"]), changes)
            updated += 1
    # 当天已不需要处理的未读 → 归档（read_at 写上），第二天若再出问题会记新的未读
    day = now_dt.date().isoformat()
    # 只归档凭据类：系统告警（SYSTEM_KINDS）由写入方自己归档，不能被这一轮同步顺手标成已读
    kind_slots = ",".join("?" for _ in KINDS)
    for row in db.all("SELECT id, account_id, kind, event_date FROM cred_alerts "
                      f"WHERE read_at IS NULL AND event_date = ? AND kind IN ({kind_slots})",
                      (day, *KINDS)):
        if _key(row) not in alive:
            db.update("cred_alerts", int(row["id"]), {"read_at": stamp})
            archived += 1
    return {"created": created, "updated": updated, "archived": archived, "candidates": len(items)}


def _entry(row) -> dict:
    kind = str(row["kind"] or "")
    return {
        "id": int(row["id"]),
        "account_id": int(row["account_id"]),
        "alias": str(row["alias"] or "") or f"#{int(row['account_id'])}",
        "platform": str(row["platform"] or ""),
        "kind": kind,
        "kind_label": KIND_LABELS.get(kind, "凭据告警"),
        "reason": str(row["reason"] or ""),
        "expire_at": row["expire_at"],
        "expires_in_hours": row["expires_in_hours"],
        "relative": _relative(row["expires_in_hours"]),
        "event_date": str(row["event_date"] or ""),
        "action": str(row["action"] or ""),
        "action_label": str(row["action_label"] or ""),
        "seen_at": row["seen_at"],
        "read_at": row["read_at"],
    }


def summary(now: datetime | None = None, sync: bool = True) -> dict:
    """首页告警条的数据：未读条数 + 未读清单（按事件日期倒序）。

    ``sync=True``（默认）先把当前状态同步进台账，所以接口拿到的永远是「此刻」的结论；
    台账里只存结论句，不含任何令牌 / Cookie / 凭据路径。
    """
    if sync:
        refresh(now)
    rows = db.all("SELECT * FROM cred_alerts WHERE read_at IS NULL "
                  "ORDER BY event_date DESC, id DESC")
    items = [_entry(row) for row in rows]
    kinds = {kind: 0 for kind in (*KINDS, *SYSTEM_KINDS)}
    for item in items:
        kinds[item["kind"]] = kinds.get(item["kind"], 0) + 1
    accounts = {item["account_id"] for item in items}
    return {
        "ok": True,
        "unread": len(items),
        "accounts": len(accounts),
        "kinds": kinds,
        "items": items,
        "generated_at": _stamp(now),
        "marker": "见 panel 首页告警条：没有通知渠道时这里是唯一出口",
    }


def record(kind: str, *, reason: str, alias: str = "", platform: str = "", action: str = "",
           action_label: str = "", account_id: int = 0, event_date: str | None = None,
           now: datetime | None = None) -> dict:
    """写一条**系统告警**（备份演练结论等）到同一个未读台账，去重键仍是 KEY_COLUMNS（含日期）。

    与 refresh() 的分工：系统告警不参与「当前状态同步」——它没有「自己会恢复」这回事，
    所以由写入方在结论转好时调 archive() 显式归档；refresh() 的归档只碰凭据类 KINDS。
    同一天同一条（同 key）重复写入只刷新原因，不新增未读；用户点掉之后当天再次出问题会重新变未读
    （点掉不等于永久静音）。
    """
    now_dt = _now(now)
    day = str(event_date or now_dt.date().isoformat())
    stamp = _stamp(now_dt)
    key = {"account_id": int(account_id), "kind": str(kind), "event_date": day}
    payload = {"alias": str(alias or ""), "platform": str(platform or ""),
               "reason": runlog.redact(str(reason or ""))[:500],
               "action": str(action or ""), "action_label": str(action_label or ""),
               "updated_at": stamp}
    row = _find(key)
    if row is None:
        row_id = db.insert("cred_alerts", {**payload, **key, "expire_at": None, "expires_in_hours": None,
                                           "seen_at": stamp, "read_at": None})
        return {"created": True, "id": int(row_id), "reopened": False}
    changes = {name: value for name, value in payload.items() if row[name] != value}
    reopened = row["read_at"] is not None
    if reopened:
        changes["read_at"] = None
    if changes:
        db.update("cred_alerts", int(row["id"]), changes)
    return {"created": False, "id": int(row["id"]), "reopened": reopened}


def archive(kind: str, *, account_id: int = 0, event_date: str | None = None,
            now: datetime | None = None) -> int:
    """把某类系统告警当天的未读行标为已读（结论转好时由写入方调用）。返回归档条数。"""
    stamp = _stamp(now)
    day = str(event_date or _now(now).date().isoformat())
    rows = db.all("SELECT id FROM cred_alerts WHERE read_at IS NULL AND account_id = ? "
                  "AND kind = ? AND event_date = ?", (int(account_id), str(kind), day))
    for row in rows:
        db.update("cred_alerts", int(row["id"]), {"read_at": stamp})
    return len(rows)


def mark_read(ids=None, all_rows: bool = False, now: datetime | None = None) -> dict:
    """标记已读（用户点开 / 点「标记已读」）。

    ``all_rows=True`` 清空全部未读；给了 ``ids`` 就只清这几条。返回清完之后的最新汇总，
    前端据此直接把角标改成新数字，不必再发一次请求。
    """
    stamp = _stamp(now)
    if all_rows:
        db.execute("UPDATE cred_alerts SET read_at = ? WHERE read_at IS NULL", (stamp,))
    for raw in ids or []:
        try:
            row_id = int(raw)
        except (TypeError, ValueError):
            continue
        db.update("cred_alerts", row_id, {"read_at": stamp})
    return summary(now=now, sync=False)
