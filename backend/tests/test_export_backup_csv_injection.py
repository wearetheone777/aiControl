"""CSV 导出公式注入防护（CWE-1236）回归测试。

锁定 _safe_cell 与各导出函数：以 = + - @ 制表符 回车开头的字符串必须前置单引号，
纯数字（含负数）保持原样以保护金额列；平台回读内容（别名、备注、错误信息）同样被转义。
"""
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import csv
import io

import pytest

from app import db
from app.db import init_db, reset_data
from app.services import export_service


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _rows(text):
    return list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))


def test_safe_cell_escapes_formula_prefixes():
    for raw in ("=SUM(A1)", "+1+1", "-foo", "@cmd", "\t tabbed", "\r carriage"):
        assert export_service._safe_cell(raw) == "'" + raw


def test_safe_cell_keeps_plain_numbers_and_negative_numbers():
    assert export_service._safe_cell("5") == "5"
    assert export_service._safe_cell("-5") == "-5"
    assert export_service._safe_cell("3.14") == "3.14"
    assert export_service._safe_cell("hello") == "hello"
    assert export_service._safe_cell("") == ""
    assert export_service._safe_cell(None) is None


def _seed_accounts_and_records():
    acc = db.insert("accounts", {"platform": "doubao", "alias": "=恶意别名", "status": "active", "created_at": db.now()})
    db.insert("accounts", {"platform": "trae", "alias": "正常别名", "status": "active", "created_at": db.now()})
    db.insert("point_ledgers", {"account_id": acc, "ts": db.now(), "change": 10, "balance_after": 10,
                                "reason": "signin", "note": "+备注注入"})
    db.insert("checkin_records", {"account_id": acc, "checkin_date": "2026-12-25", "result": "ok",
                                  "gained_points": 10, "points_before": 0, "points_after": 10,
                                  "streak_days": 3, "attempts": 1, "code": "=ERR"})
    task = db.insert("tasks", {"name": "日签", "cron": "0 8 * * *", "enabled": 1, "adapter_actions": "[]",
                               "options_json": "", "created_at": db.now()})
    db.insert("task_runs", {"task_id": task, "status": "ok", "kind": "schedule", "step": 0, "log": "@日志注入",
                            "results_json": "[]", "started_at": db.now(), "finished_at": db.now()})


def test_ledger_csv_escapes_alias_and_note():
    _seed_accounts_and_records()
    text = export_service.ledger_csv()
    rows = _rows(text)
    header, data = rows[0], rows[1]
    assert header == list(export_service.LEDGER_COLUMNS)
    note = data[7]
    assert note == "'+备注注入"
    # alias 以 = 开头被转义
    assert data[1] == "'=恶意别名"


def test_checkins_csv_escapes_alias_and_code():
    _seed_accounts_and_records()
    text = export_service.checkins_csv()
    rows = _rows(text)
    header, data = rows[0], rows[1]
    assert header == list(export_service.CHECKIN_COLUMNS)
    assert data[1] == "'=恶意别名"
    assert data[9] == "'=ERR"


def test_accounts_csv_escapes_alias():
    _seed_accounts_and_records()
    text = export_service.accounts_csv()
    rows = _rows(text)
    header, data = rows[0], rows[1]
    assert header == list(export_service.ACCOUNT_COLUMNS)
    assert data[1] == "'=恶意别名"


def test_task_runs_csv_escapes_log():
    _seed_accounts_and_records()
    text = export_service.task_runs_csv()
    rows = _rows(text)
    header, data = rows[0], rows[1]
    assert header == list(export_service.TASK_RUN_COLUMNS)
    assert data[12] == "'@日志注入"
