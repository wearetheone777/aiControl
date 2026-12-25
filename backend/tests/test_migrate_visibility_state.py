"""本批（迁移结果可见性）：init_db() 收下 migrate() 的返回值，迁移标记能被读到、写进启动日志。"""
import json
import logging
import os
from pathlib import Path

os.environ.setdefault("AICTRL_DATA_DIR", str(Path(__file__).resolve().parent / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db
from app.db import init_db, reset_data


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _orphan_account(expiries: int = 2) -> int:
    """造一个「账号自己仍无主（owner_id=0）」的账号 + N 行 owner_id=0 的到期行。

    这正是线上 single 模式的形状：users 表空、账号 owner_id 全 0，回填按 no_owner 全部跳过。
    """
    aid = db.insert("accounts", {"platform": "workbuddy", "alias": "无主账号", "status": "active",
                                 "created_at": db.now(), "owner_id": 0})
    for i in range(expiries):
        db.insert("point_expiries", {"account_id": aid, "points": 10 + i, "expire_at": "2026-12-31",
                                     "notified_flags": "{}", "status": "pending", "source": "reported",
                                     "ref_id": "", "label": "", "owner_id": 0})
    return aid


def _capture_run_log():
    """挂一个临时 handler 到启动日志记录器上：不改 runlog 的文件处理器，也不写文件。"""
    records: list[str] = []

    class _Collect(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = _Collect()
    logger = logging.getLogger("aicontrol.run")
    handler.setLevel(logging.INFO)
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    return records, handler, logger


def test_init_db_returns_applied_marks():
    """init_db() 不再丢弃 migrate() 的返回值：返回值里带着本次启动算出来的迁移标记。"""
    _orphan_account(2)
    applied = init_db()
    assert isinstance(applied, list)
    assert "legacy_owner_backfill:skipped=2" in applied


def test_init_db_exposes_legacy_backfill_skip_mark():
    """被跳过的 561 行那种情况必须能被查到，而不是随着返回值一起被丢掉。"""
    _orphan_account(3)
    init_db()
    state = db.last_migration_state()
    assert state is not None
    assert "legacy_owner_backfill:skipped=3" in state["applied"]


def test_init_db_writes_skip_mark_to_startup_log():
    """启动日志（面板「运行日志」读的那个记录器）里要能看到同一标记。"""
    _orphan_account(2)
    records, handler, logger = _capture_run_log()
    try:
        init_db()
    finally:
        logger.removeHandler(handler)
    joined = "\n".join(records)
    assert "legacy_owner_backfill:skipped=2" in joined


def test_migration_state_roundtrip_and_corrupt_file(monkeypatch):
    """状态文件可回读；坏文件当「没有记录」，不能让 doctor / 启动抛异常。"""
    _orphan_account(1)
    init_db()
    path = Path(config.DATA_DIR) / "migration-state.json"
    assert path.is_file()
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert "legacy_owner_backfill:skipped=1" in on_disk["applied"]

    monkeypatch.setattr(db, "_LAST_MIGRATION", None)     # 清掉内存记事，逼它读文件
    assert "legacy_owner_backfill:skipped=1" in db.last_migration_state()["applied"]

    path.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(db, "_LAST_MIGRATION", None)
    assert db.last_migration_state() is None


def test_legacy_backfill_pending_is_read_only():
    """doctor 用的只读重算：报出仍无主的行，且不改任何行。"""
    _orphan_account(2)
    before = db.scalar("SELECT COUNT(*) FROM point_expiries WHERE owner_id = 0")
    pending = db.legacy_backfill_pending()
    assert pending is not None
    assert pending["no_owner"] == 2
    assert pending["tables"]["point_expiries"] == 2
    assert db.scalar("SELECT COUNT(*) FROM point_expiries WHERE owner_id = 0") == before


def test_empty_migration_does_not_pollute_startup_log():
    """没有需要补的东西时不写迁移日志：每次启动刷一条 applied=0 是噪声，也会打乱运行日志顺序。"""
    init_db()                                    # 先把库迁到最新、也没有待归属行
    records, handler, logger = _capture_run_log()
    try:
        assert init_db() == []                   # 这次真的没有可补的
    finally:
        logger.removeHandler(handler)
    assert not [message for message in records if message.startswith("迁移完成")]
