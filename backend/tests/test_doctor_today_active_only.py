"""条目 3（2026-12-26 批）：doctor「今日签到」只统计活跃账号。

问题：分子是 COUNT(DISTINCT account_id) FROM checkin_records WHERE checkin_date = 今天，完全不管账号状态；
分母却是 accounts.status = 'active'。回收站（软删除）账号当天签过到，分子就会大于分母，
doctor 会打出「2/1 个活跃账号今天已有结论」这种自相矛盾的读数，也把已删账号的历史结论算成今天的覆盖率。

设计：docs/superpowers/specs/2026-12-26-audit-fields-and-doctor-next-steps-design.md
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


def _account(status: str = "active", alias: str = "账号") -> int:
    row = {"platform": "demo", "alias": alias, "status": status,
           "created_at": db.now(), "credential_ref": "", "owner_id": 7}
    if status == "deleted":
        row["deleted_at"] = db.now()
        row["deleted_prev_status"] = "active"
    return _insert("accounts", row)


def _checkin(account_id: int, day: str) -> int:
    return _insert("checkin_records", {"account_id": account_id, "checkin_date": day, "result": "ok",
                                       "gained_points": 5, "points_before": 0, "points_after": 5,
                                       "streak_days": 1, "detail_json": "{}", "started_at": db.now(),
                                       "finished_at": db.now(), "attempts": 1, "code": "",
                                       "channel": "", "owner_id": 7})


def _today_item() -> dict:
    report = doctor.run(include_host=False)
    return next(item for item in report["checks"] if item["key"] == "today")


def test_today_checkin_ignores_recycle_bin_accounts():
    today = config.today().isoformat()
    _checkin(_account("active", "活跃号"), today)
    _checkin(_account("deleted", "已删号"), today)

    item = _today_item()

    assert item["level"] == "ok"
    assert "1/1" in item["message"], item["message"]
    assert "2/1" not in item["message"]


def test_today_checkin_still_counts_active_accounts_that_have_no_record():
    today = config.today().isoformat()
    _checkin(_account("active", "活跃号"), today)
    _account("active", "还没签")

    item = _today_item()

    assert "1/2" in item["message"], item["message"]


def test_today_checkin_marks_warn_when_no_active_account_checked_in():
    today = config.today().isoformat()
    _account("active", "还没签")
    _checkin(_account("deleted", "已删号"), today)     # 只有回收站账号有记录：不能算覆盖率

    item = _today_item()

    assert item["level"] == "warn"
    assert "1 个活跃账号今天还没有结论" in item["message"]
