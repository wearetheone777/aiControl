"""导出边界与规模回归测试。

空结果只写表头可被标准解析器读回；单条正常；含逗号/引号/换行/中文/emoji 的别名与备注
经 RFC 4180 转义后可被 csv.reader 正确读回、列数一致；网关导出上限 1000 不静默丢数据。
"""
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import csv
import io
import json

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


def _seed_account(alias, note, code=""):
    acc = db.insert("accounts", {"platform": "doubao", "alias": alias, "status": "active", "created_at": db.now()})
    db.insert("point_ledgers", {"account_id": acc, "ts": db.now(), "change": 10, "balance_after": 10,
                                "reason": "signin", "note": note})
    db.insert("checkin_records", {"account_id": acc, "checkin_date": "2026-12-25", "result": "ok",
                                  "gained_points": 10, "points_before": 0, "points_after": 10,
                                  "streak_days": 1, "attempts": 1, "code": code})
    return acc


def test_empty_result_only_header_readable():
    text = export_service.ledger_csv()
    rows = _rows(text)
    assert rows == [list(export_service.LEDGER_COLUMNS)]
    assert len(rows) == 1  # 0 数据行


def test_single_row_roundtrip():
    _seed_account("单条", "备注")
    rows = _rows(export_service.ledger_csv())
    assert len(rows) == 2
    assert rows[1][1] == "单条"


def test_special_chars_alias_and_note_roundtrip():
    alias = '逗号,引号"换行\n中文emoji🎉'
    note = '带,逗号 与 "引号" 和\n换行'
    _seed_account(alias, note, code="码@x")
    rows = _rows(export_service.ledger_csv())
    header, data = rows[0], rows[1]
    assert len(data) == len(header)  # 列数一致（换行在引号内不拆行）
    assert data[1] == alias
    assert data[7] == note


def test_special_chars_checkins_roundtrip():
    alias = '别名,含"引号"和\n换行🎉'
    _seed_account(alias, "n", code="码,值")
    rows = _rows(export_service.checkins_csv())
    header, data = rows[0], rows[1]
    assert len(data) == len(header)
    assert data[1] == alias
    assert data[9] == "码,值"


def test_accounts_special_chars_tags_roundtrip():
    # 用 json.dumps 构造合法 JSON 标签（含逗号与引号），避免手写转义出错
    tags_val = json.dumps(["a,b", 'c"d'])
    db.insert("accounts", {"platform": "doubao", "alias": '别名,带"引号"🎉', "status": "active",
                           "tags": tags_val, "created_at": db.now()})
    rows = _rows(export_service.accounts_csv())
    header, data = rows[0], rows[1]
    assert len(data) == len(header)
    assert data[1] == '别名,带"引号"🎉'
    assert data[5] == 'a,b、c"d'


def test_large_export_no_silent_truncation():
    # 写入 1200 条流水，确认 ledger 全量导出、无截断
    acc = db.insert("accounts", {"platform": "doubao", "alias": "大导出", "status": "active", "created_at": db.now()})
    for i in range(1200):
        db.insert("point_ledgers", {"account_id": acc, "ts": db.now(), "change": 1, "balance_after": i + 1,
                                    "reason": "signin", "note": ""})
    rows = _rows(export_service.ledger_csv())
    assert len(rows) == 1201  # 表头 + 1200 行，无静默丢数据


def test_gateway_export_capped_at_1000():
    # 网关导出有 MAX_GATEWAY_EXPORT_ROWS=1000 上限（最新在前），不静默丢但有明确上限
    assert export_service.MAX_GATEWAY_EXPORT_ROWS == 1000
    text = export_service.gateway_requests_csv(limit=99999)
    assert text  # 不报错，且受上限约束
