"""条目 3：迁移后的守门与用户视角回归。

守门口径与 `test_legacy_ownership_no_new_orphans.py` 完全一致（不削弱）：
`orphan_total()` = `OWNED_TABLES` 里 `owner_id = 0` 行数总和，豁免 `settings` / `custom_platforms` 两张合法全局表。
"""
import json
import os
from datetime import timedelta
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db
from app.db import OWNED_TABLES, init_db, reset_data
from app.services import checkin_service as cs
from app.services import credit_service as cds

OWNER = 7
EXEMPT = {"settings", "custom_platforms"}
FOUR = ("point_expiries", "balance_snapshots", "balance_samples", "account_profiles")


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    reset_data()
    yield
    reset_data()


def _insert(table: str, row: dict) -> int:
    cols = ", ".join(row)
    marks = ", ".join("?" * len(row))
    return int(db.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(row.values())).lastrowid)


def _account(owner: int, alias: str = "甲账号") -> int:
    account_id = db.insert("accounts", {"platform": "demo", "alias": alias, "status": "active",
                                       "created_at": db.now(), "credential_ref": ""})
    db.update("accounts", account_id, {"owner_id": owner})
    return account_id


def _day(offset: int) -> str:
    return (config.today() + timedelta(days=offset)).isoformat()


def orphan_total() -> int:
    return sum(int(db.scalar(f"SELECT COUNT(*) FROM {table} WHERE owner_id = 0"))
               for table in OWNED_TABLES if table not in EXEMPT)


def orphans_by_table() -> dict[str, int]:
    return {table: int(db.scalar(f"SELECT COUNT(*) FROM {table} WHERE owner_id = 0"))
            for table in sorted(OWNED_TABLES) if table not in EXEMPT}


def _seed(account_id: int) -> None:
    _insert("point_expiries", {"account_id": account_id, "points": 100, "expire_at": _day(1),
                               "notified_flags": "{}", "status": "pending", "source": "reported",
                               "ref_id": f"pkg:{_day(1)}", "label": "旧包", "owner_id": 0})
    _insert("point_expiries", {"account_id": account_id, "points": 60, "expire_at": _day(3),
                               "notified_flags": "{}", "status": "pending", "source": "reported",
                               "ref_id": f"pkg:{_day(3)}", "label": "新包", "owner_id": OWNER})
    _insert("balance_snapshots", {"account_id": account_id, "day": _day(-1), "balance": 500,
                                  "source": "checkin", "ts": f"{_day(-1)}T08:00:00", "owner_id": 0})
    _insert("balance_snapshots", {"account_id": account_id, "day": _day(0), "balance": 540,
                                  "source": "checkin", "ts": f"{_day(0)}T08:00:00", "owner_id": OWNER})
    _insert("balance_samples", {"account_id": account_id, "ts": f"{_day(0)}T10:00:00",
                                "bucket": f"{_day(0)}T10:00:00", "balance": 520,
                                "source": "checkin", "owner_id": 0})
    _insert("balance_samples", {"account_id": account_id, "ts": f"{_day(0)}T11:00:00",
                                "bucket": f"{_day(0)}T11:00:00", "balance": 540,
                                "source": "checkin", "owner_id": OWNER})
    _insert("account_profiles", {"account_id": account_id, "client_key": "wb", "uid": "u-wb",
                                 "snapshot_dir": "/snap/wb", "files": 3,
                                 "created_at": db.now(), "updated_at": db.now(), "owner_id": 0})
    _insert("account_profiles", {"account_id": account_id, "client_key": "xhx", "uid": "u-xhx",
                                 "snapshot_dir": "/snap/xhx", "files": 2,
                                 "created_at": db.now(), "updated_at": db.now(), "owner_id": OWNER})


def test_orphan_total_zero_after_backfill():
    """四张表的 0 号行被收干，守门断言回到 0（豁免仍是那两张全局表）。"""
    account_id = _account(OWNER)
    _seed(account_id)
    before = orphans_by_table()
    assert {t: before[t] for t in FOUR} == {t: 1 for t in FOUR}

    db.migrate()

    assert EXEMPT == {"settings", "custom_platforms"} and EXEMPT <= set(OWNED_TABLES)
    assert orphans_by_table() == {t: (0 if t in FOUR else before[t]) for t in before}
    assert orphan_total() == 0


def test_owner_sees_own_rows_without_duplicates_after_backfill():
    """迁移后用户能看到自己那份（到期 160 / 余额两天 / 采样两点 / 绑定两个），且天然键无重复。"""
    account_id = _account(OWNER)
    _seed(account_id)

    db.migrate()

    with db.owner_scope(OWNER, write_owner=OWNER):
        expiries = cs.expiry_list()
        assert sorted(int(e["points"]) for e in expiries) == [60, 100]
        assert sum(int(e["points"]) for e in expiries) == 160
        snaps = [r["day"] for r in db.all(
            "SELECT day FROM balance_snapshots WHERE account_id = ? ORDER BY day", (account_id,))]
        assert snaps == [_day(-1), _day(0)]
        history = cds.balance_history(days=2, account_id=account_id)
        series = history["series"] if "series" in history else []
        points = [p for item in series for p in item.get("points", [])]
        assert sorted((p["bucket"] if isinstance(p, dict) else p[0]) for p in points) == [
            f"{_day(0)}T10:00:00", f"{_day(0)}T11:00:00"]
        keys = sorted(r["client_key"] for r in db.all(
            "SELECT client_key FROM account_profiles WHERE account_id = ?", (account_id,)))
        assert keys == ["wb", "xhx"]

    for table, key_cols in (("point_expiries", "account_id, expire_at, points"),
                            ("balance_snapshots", "account_id, day"),
                            ("balance_samples", "account_id, bucket"),
                            ("account_profiles", "account_id, client_key")):
        dup = db.all(f"SELECT {key_cols}, COUNT(*) AS n FROM {table} GROUP BY {key_cols} HAVING n > 1")
        assert dup == [], f"{table} 回填后出现同天然键重复行"


def test_other_owned_tables_untouched():
    """本批只管四张表：其他 owned 表的 0 号行本批不动（留给后续批次，避免大范围改口径）。"""
    account_id = _account(OWNER)
    ledger = _insert("point_ledgers", {"account_id": account_id, "ts": db.now(), "change": 10,
                                       "balance_after": 100, "reason": "signin", "owner_id": 0})
    note = _insert("notifications", {"channel": "local", "level": "info", "title": "历史通知",
                                     "payload": json.dumps({}, ensure_ascii=False), "status": "sent",
                                     "event": "legacy", "dedup_key": "legacy", "owner_id": 0})

    db.migrate()

    assert _owners("point_ledgers") == {ledger: 0}
    assert _owners("notifications") == {note: 0}


def _owners(table: str) -> dict[int, int]:
    return {int(r["id"]): int(r["owner_id"]) for r in db.all(f"SELECT id, owner_id FROM {table} ORDER BY id")}
