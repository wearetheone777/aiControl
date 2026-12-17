"""数据维护工具：清理演示 / 测试账号与关联记录（真实账号不受影响）。"""
from __future__ import annotations

from .. import db, security
from ..adapters import registry
from ..adapters.factory import REAL_ADAPTERS, is_mock_credential

ACCOUNT_ROW_TABLES = ("checkin_records", "action_records", "point_ledgers", "point_expiries",
                      "balance_snapshots", "account_profiles")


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
