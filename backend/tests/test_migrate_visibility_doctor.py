"""本批（迁移结果可见性）：doctor 只读展示启动时算出来的迁移标记。"""
import os
from pathlib import Path

os.environ.setdefault("AICTRL_DATA_DIR", str(Path(__file__).resolve().parent / ".testdata"))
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


def _orphan_account(expiries: int = 2) -> int:
    aid = db.insert("accounts", {"platform": "workbuddy", "alias": "无主账号", "status": "active",
                                 "created_at": db.now(), "owner_id": 0})
    for i in range(expiries):
        db.insert("point_expiries", {"account_id": aid, "points": 10 + i, "expire_at": "2026-12-31",
                                     "notified_flags": "{}", "status": "pending", "source": "reported",
                                     "ref_id": "", "label": "", "owner_id": 0})
    return aid


def _check(report: dict, key: str) -> dict:
    return next(item for item in report["checks"] if item["key"] == key)


def test_doctor_reports_legacy_backfill_mark():
    """线上那种「561 行全按 no_owner 跳过」的情形，doctor 必须看得见。"""
    _orphan_account(2)
    init_db()
    report = doctor.run(include_host=False)
    item = _check(report, "migration")
    assert "legacy_owner_backfill:skipped=2" in item["message"]
    assert item["level"] == "warn"
    assert "owner" in item["hint"].lower() or "归属" in item["hint"]


def test_doctor_does_not_trigger_migration(monkeypatch):
    """doctor 是只读自检：绝不能顺手跑一次迁移。"""
    def _boom():
        raise AssertionError("doctor 不应该调用 db.migrate()")

    monkeypatch.setattr(db, "migrate", _boom)
    report = doctor.run(include_host=False)
    _check(report, "migration")            # 检查项本身照常出现


def test_doctor_migration_check_without_state(monkeypatch, tmp_path):
    """没有迁移记录（比如状态文件被删 / 从没启动过）时，用只读重算照样报出待归属行。"""
    _orphan_account(2)
    init_db()
    monkeypatch.setattr(db, "last_migration_state", lambda: None)
    report = doctor.run(include_host=False)
    item = _check(report, "migration")
    assert "2" in item["message"] and item["level"] == "warn"
