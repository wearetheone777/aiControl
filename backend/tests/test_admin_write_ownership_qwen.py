"""条目 2 回归：管理员代操作千问办公任务中心时，任务记录与积分流水的归属。

同 checkin 那条缺陷：save_record 走 `db.insert`（管理员名下），_write_ledger 走原生
INSERT（owner_id=0）。管理员替用户跑任务，用户既看不到任务记录，也看不到这笔流水。
"""
import json
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest
from helpers import demo

from app import config, db, security
from app.db import init_db, reset_data
from app.services import qwen_tasks

ADMIN = 1
USER = 2


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    reset_data()
    yield
    reset_data()


def _account(owner=USER):
    with db.owner_scope(owner, write_owner=owner):
        return db.insert("accounts", {
            "platform": "qwenwork", "alias": f"qwen-{owner}", "status": "active",
            "credential_ref": security.encrypt(json.dumps(demo({"token": "t"}))), "created_at": db.now()})


def _owners(table, where="1 = 1", params=()):
    with db.owner_scope(None):
        return [int(r["owner_id"]) for r in db.all(f"SELECT owner_id FROM {table} WHERE {where} ORDER BY id", params)]


def test_admin_triggered_qwen_task_writes_to_account_owner():
    account_id = _account(USER)
    with db.owner_scope(None, write_owner=ADMIN):
        record_id = qwen_tasks.save_record(account_id, "2026-12-25", "task-1", task_name="写周报",
                                           status="ok", reward_points=10)
        qwen_tasks._write_ledger(account_id, "2026-12-25", "task-1", 10)

    assert _owners("qwen_task_records", "id = ?", (record_id,)) == [USER]
    assert _owners("point_ledgers") == [USER]


def test_single_mode_qwen_ownership_is_unchanged(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "single")
    account_id = _account(0)
    record_id = qwen_tasks.save_record(account_id, "2026-12-25", "task-1", status="ok", reward_points=10)
    qwen_tasks._write_ledger(account_id, "2026-12-25", "task-1", 10)
    assert _owners("qwen_task_records", "id = ?", (record_id,)) == [0]
    assert _owners("point_ledgers") == [0]
