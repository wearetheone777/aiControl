"""数据维护工具：清理演示 / 测试账号、账号回收站的过期彻底删除（真实账号不受影响）。"""
from __future__ import annotations

from datetime import timedelta

from .. import config, db, security
from ..adapters import registry
from ..adapters.factory import REAL_ADAPTERS, is_mock_credential

ACCOUNT_ROW_TABLES = ("checkin_records", "action_records", "point_ledgers", "point_expiries",
                      "balance_snapshots", "account_profiles")

# F61 回收站：软删除的账号停在这个状态，超过保留天数由 purge_expired_trash() 彻底删除
DELETED_STATUS = "deleted"
TRASH_RETENTION_DAYS = 30


def _cutoff_iso() -> str:
    """保留期起点的 ISO 时间串（与 db.now() 同格式，字典序即时间序）。"""
    return (config.now() - timedelta(days=TRASH_RETENTION_DAYS)).isoformat(timespec="microseconds")


def soft_delete(account_id: int) -> dict:
    """把账号放进回收站：状态改为 deleted，记下删除时间与删除前的状态（恢复时回到它）。

    已经是 deleted 的幂等返回，不覆盖更早的删除时间（否则反复删会一直续期、永不自动清理）。
    """
    row = db.one("SELECT id, alias, status, deleted_prev_status FROM accounts WHERE id = ?", (account_id,))
    if row is None:
        raise LookupError(account_id)
    if row["status"] == DELETED_STATUS:
        return {"ok": True, "already": True, "alias": row["alias"],
                "message": "该账号已在回收站里"}
    db.update("accounts", account_id, {"status": DELETED_STATUS, "deleted_at": db.now(),
                                       "deleted_prev_status": row["status"] or "active"})
    return {"ok": True, "already": False, "alias": row["alias"],
            "message": f"已移入回收站（{TRASH_RETENTION_DAYS} 天内可恢复）"}


def restore(account_id: int) -> dict:
    """从回收站恢复账号：回到删除前的状态（没有记录就回到 active）。"""
    row = db.one("SELECT id, alias, status, deleted_prev_status FROM accounts WHERE id = ?", (account_id,))
    if row is None:
        raise LookupError(account_id)
    if row["status"] != DELETED_STATUS:
        return {"ok": False, "alias": row["alias"], "message": "该账号不在回收站里"}
    back = row["deleted_prev_status"] or "active"
    db.update("accounts", account_id, {"status": back, "deleted_at": None, "deleted_prev_status": ""})
    return {"ok": True, "alias": row["alias"], "status": back, "message": "已恢复"}


def trash_list() -> list[dict]:
    """回收站内容：删除时间、剩余可恢复天数、是否已到期（到期后下次清理会彻底删除）。"""
    now = config.now()
    out = []
    for row in db.all("SELECT * FROM accounts WHERE status = ? ORDER BY deleted_at DESC, id DESC",
                      (DELETED_STATUS,)):
        deleted = db.iso(row["deleted_at"])
        days_left = None
        if deleted:
            try:
                elapsed = (now - _parse(deleted)).days
                days_left = max(0, TRASH_RETENTION_DAYS - elapsed)
            except ValueError:
                days_left = TRASH_RETENTION_DAYS
        out.append({"id": row["id"], "platform": row["platform"], "alias": row["alias"],
                    "deleted_at": deleted, "days_left": days_left,
                    "expired": days_left == 0,
                    "platform_name": registry.platform_name(row["platform"]),
                    "prev_status": row["deleted_prev_status"] or "active"})
    return out


def purge_expired_trash() -> dict:
    """彻底删除保留期已过的回收站账号（连带关联记录）。启动与打开回收站时调用。"""
    cutoff = _cutoff_iso()
    ids = [int(row["id"]) for row in db.all(
        "SELECT id FROM accounts WHERE status = ? AND deleted_at IS NOT NULL AND deleted_at < ?",
        (DELETED_STATUS, cutoff))]
    removed = purge_accounts(ids) if ids else {"accounts": [], "removed": {}}
    return {"purged": len(ids), "ids": removed.get("accounts", [])}


def purge_accounts(ids: list[int]) -> dict:
    """彻底删除给定账号及其关联记录（外键 NOT NULL，逐表清干净再删主行）。"""
    ids = [int(i) for i in ids]
    if not ids:
        return {"accounts": [], "removed": {}}
    marks = ",".join("?" for _ in ids)
    params = tuple(ids)
    removed: dict[str, int] = {}
    with db.tx() as c:
        for table in ACCOUNT_ROW_TABLES:
            cur = c.execute(f"DELETE FROM {table} WHERE account_id IN ({marks})", params)
            removed[table] = max(cur.rowcount or 0, 0)
        c.execute(f"UPDATE lottery_records SET account_id = NULL WHERE account_id IN ({marks})", params)
        cur = c.execute(f"DELETE FROM accounts WHERE id IN ({marks})", params)
        removed["accounts"] = max(cur.rowcount or 0, 0)
    return {"accounts": ids, "removed": removed}


def _parse(text: str):
    from datetime import datetime
    return datetime.fromisoformat(text)



def is_demo_account(row) -> bool:
    """账号凭据带 mock 标记即演示账号（与工厂选择 MockAdapter 的判定同源）。"""
    cred_text = ""
    if row["credential_ref"]:
        try:
            cred_text = security.decrypt(row["credential_ref"])
        except Exception:
            cred_text = ""
    known = row["platform"] in REAL_ADAPTERS or row["platform"] in registry.custom_keys()
    return is_mock_credential(cred_text, strict=known)


def demo_account_ids() -> list[int]:
    return [int(row["id"]) for row in db.all("SELECT id, platform, credential_ref FROM accounts ORDER BY id")
            if is_demo_account(row)]


def purge_demo_accounts() -> dict:
    """删除全部演示账号（mock 凭据）及其签到 / 积分 / 过期 / 快照 / 动作记录与只提到它们的通知。"""
    ids = demo_account_ids()
    if not ids:
        return {"accounts": [], "aliases": [], "removed": {}}
    marks = ",".join("?" for _ in ids)
    params = tuple(ids)
    aliases = [row["alias"] for row in db.all(f"SELECT alias FROM accounts WHERE id IN ({marks})", params)]
    removed: dict[str, int] = {}
    with db.tx() as c:
        for table in ACCOUNT_ROW_TABLES:
            cur = c.execute(f"DELETE FROM {table} WHERE account_id IN ({marks})", params)
            removed[table] = max(cur.rowcount or 0, 0)
        c.execute(f"UPDATE lottery_records SET account_id = NULL WHERE account_id IN ({marks})", params)
        cur = c.execute(f"DELETE FROM accounts WHERE id IN ({marks})", params)
        removed["accounts"] = max(cur.rowcount or 0, 0)
        notices = 0
        for alias in aliases:
            if not alias:
                continue
            cur = c.execute("DELETE FROM notifications WHERE title LIKE ? OR payload LIKE ?",
                            (f"%{alias}%", f"%{alias}%"))
            notices += max(cur.rowcount or 0, 0)
        removed["notifications"] = notices
    return {"accounts": ids, "aliases": aliases, "removed": removed}
