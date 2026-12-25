"""条目 3 回归：doctor「数据迁移」项把四表子集的计数说成全库计数。

缺陷形状：`db.legacy_backfill_pending()` 只看四张回填表（point_expiries / balance_snapshots /
balance_samples / account_profiles），doctor 却把它写成「库里仍有 {total} 行 owner_id=0 待归属」。
后果两面：① 真库实测这句说 561 行，实际归属表 1022 行（漏计 43%）；② 四张回填表清空后该项变成
ok「没有待归属的存量行」，而 notifications / point_ledgers / checkin_records 等仍有 0 号行 —— 误判成已收口。
"""
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import db
from app.db import init_db, reset_data
from app.services import doctor


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _account(owner: int = 0, alias: str = "无主账号") -> int:
    return db.insert("accounts", {"platform": "workbuddy", "alias": alias, "status": "active",
                                 "created_at": db.now(), "owner_id": owner})


def _expiry(account_id: int, owner: int = 0) -> int:
    return db.insert("point_expiries", {"account_id": account_id, "points": 10, "expire_at": "2026-12-31",
                                        "notified_flags": "{}", "status": "pending", "source": "reported",
                                        "ref_id": "", "label": "", "owner_id": owner})


def _ledger(account_id: int, owner: int = 0) -> int:
    return db.insert("point_ledgers", {"account_id": account_id, "ts": db.now(), "change": 5,
                                       "balance_after": 5, "reason": "signin", "ref_id": "", "note": "",
                                       "owner_id": owner})


def _checkin(account_id: int, owner: int = 0, day: str = "2026-12-25") -> int:
    return db.insert("checkin_records", {"account_id": account_id, "checkin_date": day, "started_at": db.now(),
                                         "result": "ok", "gained_points": 5, "points_before": 0,
                                         "points_after": 5, "streak_days": 1, "detail_json": "{}",
                                         "attempts": 1, "finished_at": db.now(), "owner_id": owner})


def _notice(owner: int = 0) -> int:
    return db.insert("notifications", {"channel": "webhook", "level": "info", "title": "测试", "payload": "",
                                       "status": "sent", "error": "", "event": "test", "dedup_key": "",
                                       "sent_at": db.now(), "owner_id": owner})


def _check(report: dict, key: str) -> dict:
    return next(item for item in report["checks"] if item["key"] == key)


def test_owner_zero_census_covers_every_owned_table():
    """census 必须覆盖全部归属表，而不是四张回填表；total 等于逐表之和。"""
    account_id = _account()
    _expiry(account_id)
    _ledger(account_id)
    _checkin(account_id)
    _notice()

    census = db.owner_zero_census()
    assert census is not None
    assert census["total"] == sum(census["tables"].values())
    for table in ("accounts", "point_expiries", "point_ledgers", "checkin_records", "notifications"):
        assert census["tables"].get(table, 0) >= 1, table
    assert census["total"] >= 5


def test_migration_check_does_not_claim_clean_while_other_owned_tables_are_unowned():
    """四张回填表干净、但别的归属表仍有 0 号行时，不能报 ok「没有待归属的存量行」。"""
    account_id = _account()
    _ledger(account_id)
    _checkin(account_id)
    _notice()
    init_db()                                  # 迁移会跑一次（四张回填表本来就空）
    report = doctor.run(include_host=False)
    item = _check(report, "migration")
    census = db.owner_zero_census()

    assert item["level"] == "warn", item["message"]
    assert str(census["total"]) in item["message"], (census["total"], item["message"])
    assert "notifications" in item["message"] or "通知" in item["message"]
    # 四张回填表这一侧的口径不能被改掉（仍然报 0 行待回填）
    assert db.legacy_backfill_pending()["total"] == 0


def test_migration_check_keeps_four_table_breakdown():
    """既有口径保留：四张回填表的逐表数字与「账号仍无主」分解照旧出现在 message 里。"""
    account_id = _account()
    _expiry(account_id)
    _expiry(account_id)
    init_db()
    report = doctor.run(include_host=False)
    item = _check(report, "migration")

    assert item["level"] == "warn"
    assert "point_expiries 2" in item["message"]
    assert "账号仍无主 2" in item["message"]
