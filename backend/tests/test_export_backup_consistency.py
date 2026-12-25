"""导出口径一致性回归测试。

锁定：ledger CSV「变动后余额」列名带口径注释（本地流水累计，区别于面板平台余额快照）；
accounts CSV 末尾追加「今日到期积分」列，口径与面板 point_expiries（expire_at=今天）一致；
连签天数 / 获得积分与面板同源。
"""
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import csv
import io
from datetime import date, timedelta

import pytest

from app import config, db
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


def _seed():
    acc = db.insert("accounts", {"platform": "doubao", "alias": "豆包一号", "status": "active", "created_at": db.now()})
    db.insert("checkin_records", {"account_id": acc, "checkin_date": "2026-12-25", "result": "ok",
                                  "gained_points": 15, "points_before": 0, "points_after": 15,
                                  "streak_days": 7, "attempts": 1, "code": ""})
    db.insert("point_ledgers", {"account_id": acc, "ts": db.now(), "change": 15, "balance_after": 15,
                                "reason": "signin", "note": ""})
    # 今日到期积分：一笔今天到期 30 分，一笔明天到期 50 分（只应计今天那笔）
    today = config.today().isoformat()
    tomorrow = (date.fromisoformat(today) + timedelta(days=1)).isoformat()
    db.insert("point_expiries", {"account_id": acc, "points": 30, "expire_at": today, "source": "reported"})
    db.insert("point_expiries", {"account_id": acc, "points": 50, "expire_at": tomorrow, "source": "reported"})


def test_ledger_header_marks_local_ledger_balance_basis():
    _seed()
    text = export_service.ledger_csv()
    header = _rows(text)[0]
    # 「变动后余额」必须带口径注释，与面板平台余额快照区分
    assert "变动后余额(本地流水累计)" in header
    assert header == list(export_service.LEDGER_COLUMNS)


def test_accounts_header_has_today_expiry_column():
    _seed()
    text = export_service.accounts_csv()
    header = _rows(text)[0]
    assert "今日到期积分" in header
    assert header == list(export_service.ACCOUNT_COLUMNS)
    # 新列追加在末尾
    assert header[-1] == "今日到期积分"


def test_accounts_today_expiry_matches_point_expiries():
    _seed()
    text = export_service.accounts_csv()
    rows = _rows(text)
    header, data = rows[0], rows[1]
    idx = header.index("今日到期积分")
    # 只计今天到期的 30 分，明天到期的 50 分不计
    assert data[idx] == "30"


def test_checkins_streak_and_gained_match_panel_basis():
    _seed()
    text = export_service.checkins_csv()
    rows = _rows(text)
    header, data = rows[0], rows[1]
    # 连签天数 = 平台连续打卡天数（与面板 streak_days 同源），获得积分 = checkin_records.gained_points
    assert header[header.index("连签天数")] == "连签天数"
    assert data[header.index("连签天数")] == "7"
    assert data[header.index("获得积分")] == "15"
