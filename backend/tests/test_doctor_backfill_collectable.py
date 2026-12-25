"""条目 2：doctor 的迁移项把「0 号行」与「现在真能被回填收掉多少」分开说清。

背景：doctor 现在只会报全库 owner_id=0 的总数（1022 行），不区分其中多少能被
backfill-legacy / migrate 的四表回填真的收走。而回填对账号自身 owner_id=0 的行一律记 no_owner 跳过，
所以「账号未落定 → 回填空转」这层因果关系必须写在自检结论里，否则会以为跑完回填就收口了。

本文件锁定：四张回填表可收数、可选两表（point_ledgers 仅 ref_id != ''）可收数与无天然键跳过数、
账号未落定时的提示、以及「四表已清零但可选表仍有可回填行」必须 warn 而不是 ok。

设计：docs/superpowers/specs/2026-12-25-assign-owner-batch-tool-design.md
"""
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db
from app.db import init_db, reset_data
from app.services import doctor

OWNER = 7


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _insert(table: str, row: dict) -> int:
    cols = ", ".join(row)
    marks = ", ".join("?" * len(row))
    return int(db.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(row.values())).lastrowid)


def _account(owner: int = 0, alias: str = "账号") -> int:
    return _insert("accounts", {"platform": "demo", "alias": alias, "status": "active",
                                "created_at": db.now(), "credential_ref": "", "owner_id": owner})


def _ledger(account_id: int, owner: int = 0, ref: str = "signin:1:2026-12-25") -> int:
    return _insert("point_ledgers", {"account_id": account_id, "ts": "2026-12-25T09:00:00", "change": 5,
                                     "balance_after": 5, "reason": "signin", "ref_id": ref, "note": "",
                                     "owner_id": owner})


def _checkin(account_id: int, owner: int = 0, day: str = "2026-12-25") -> int:
    return _insert("checkin_records", {"account_id": account_id, "checkin_date": day, "result": "ok",
                                       "gained_points": 5, "points_before": 0, "points_after": 5,
                                       "streak_days": 1, "detail_json": "{}", "started_at": db.now(),
                                       "finished_at": db.now(), "attempts": 1, "code": "", "channel": "",
                                       "owner_id": owner})


def _expiry(account_id: int, owner: int = 0) -> int:
    return _insert("point_expiries", {"account_id": account_id, "points": 10, "expire_at": "2027-01-31",
                                      "notified_flags": "{}", "status": "pending", "source": "reported",
                                      "ref_id": "", "label": "", "owner_id": owner})


def _migration_item() -> dict:
    report = doctor.run(include_host=False)
    return next(item for item in report["checks"] if item["key"] == "migration")


# ── 只读计数口径 ──────────────────────────────────────────────────────────────
def test_optional_backfill_pending_counts_only_rows_with_natural_key():
    owned = _account(OWNER)
    _ledger(owned, 0, ref="signin:1:2026-12-25")
    _ledger(owned, 0, ref="adjust:1:2026-12-25:1:0")
    _ledger(owned, 0, ref="")                       # 无天然键：整类不动
    _checkin(owned, 0)

    pending = db.optional_backfill_pending()

    ledgers = pending["tables"]["point_ledgers"]
    assert ledgers["candidates"] == 3
    assert ledgers["collectable"] == 2
    assert ledgers["skipped_no_ref"] == 1
    assert pending["tables"]["checkin_records"]["collectable"] == 1
    assert pending["collectable"] == 3
    assert pending["skipped_no_ref"] == 1
    assert pending["no_owner"] == 0


def test_optional_backfill_pending_marks_rows_of_unowned_accounts():
    unowned = _account(0)
    _ledger(unowned, 0, ref="signin:2:2026-12-25")
    _checkin(unowned, 0)

    pending = db.optional_backfill_pending()

    assert pending["collectable"] == 0
    assert pending["no_owner"] == 2
    assert pending["tables"]["point_ledgers"]["no_owner"] == 1
    assert pending["tables"]["checkin_records"]["no_owner"] == 1


def test_legacy_backfill_collectable_subtracts_skips():
    owned = _account(OWNER)
    unowned = _account(0)
    _expiry(owned, 0)
    _expiry(unowned, 0)

    out = db.legacy_backfill_collectable()

    assert out["total"] == 2
    assert out["collectable"] == 1
    assert out["no_owner"] == 1
    assert out["no_account"] == 0


# ── doctor 消息与等级 ─────────────────────────────────────────────────────────
def test_doctor_warns_when_four_tables_are_clean_but_optional_rows_are_collectable():
    """四表已清零、但可选表还有能收的行 → 不能报 ok（这正是「以为收口了」的误判）。"""
    owned = _account(OWNER)
    _ledger(owned, 0, ref="signin:3:2026-12-25")
    _checkin(owned, 0)

    assert db.legacy_backfill_pending()["total"] == 0     # 四张回填表本来就空
    item = _migration_item()

    assert item["level"] == "warn", item["message"]
    assert "可被回填收掉" in item["message"]
    assert "2 行" in item["message"]
    assert "backfill-legacy" in item["message"]


def test_doctor_explains_backfill_is_noop_until_accounts_are_assigned():
    unowned = _account(0)
    _expiry(unowned, 0)
    _ledger(unowned, 0, ref="signin:4:2026-12-25")

    item = _migration_item()

    assert item["level"] == "warn"
    assert "先给账号定归属" in item["message"]
    assert "assign-owner" in item["message"]
    assert "空转" in item["message"]
    # 既有四表分解口径保留
    assert "账号仍无主 1" in item["message"]


def test_doctor_reports_ok_only_when_nothing_is_left():
    item = _migration_item()
    assert item["level"] == "ok", item["message"]
    assert "可被回填收掉" not in item["message"]
