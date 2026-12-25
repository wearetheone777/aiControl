"""到期时间边界回归：畸形到期串的容错、跨日/跨月的 days_left、到期登记的坏日期过滤。

覆盖 checkin_service._expire_text_ok / register_expiry、credit_service._expire_end、
checkin_service.expiry_list 对畸形日期串的处理——此前到期测试都用合法日期，没有验证
坏日期串不导致崩溃、不污染登记、不被误计入清单。全部本地落临时库，不联网。
"""
import os
from datetime import date, datetime, time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-expiry")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

from app import db  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.services import checkin_service as cs  # noqa: E402
from app.services import credit_service as credits  # noqa: E402


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _account():
    return db.insert("accounts", {"platform": "workbuddy", "alias": "到期号", "status": "active",
                                  "created_at": db.now()})


# ---------------------------------------------------------------- _expire_text_ok：畸形串拒收

def test_expire_text_ok_rejects_malformed_and_accepts_valid():
    ok = cs._expire_text_ok
    # 合法：纯日期、带空格时分秒、带 T 时分秒
    assert ok("2026-12-25") is True
    assert ok("2026-12-25 12:30:00") is True
    assert ok("2026-12-25T12:30:00") is True
    # 畸形：月份越界、非日期、太短、带非法时分、非字符串
    assert ok("2026-13-01") is False
    assert ok("not-a-date") is False
    assert ok("2026-12-25 25:00:00") is False
    assert ok("2026-12-25T99:99:99") is False
    assert ok("") is False
    assert ok("2026-12-2") is False          # 长度不足 10
    assert ok(None) is False
    assert ok(12345) is False


# ---------------------------------------------------------------- _expire_end：解析与回退

def test_expire_end_parses_date_and_datetime_forms():
    end, precise = credits._expire_end("2026-12-25")
    assert precise is False
    assert end == datetime(2026, 12, 25, 23, 59, 59)      # 纯日期按当天 23:59:59 估算
    end, precise = credits._expire_end("2026-12-25 10:30:00")
    assert precise is True
    assert end == datetime(2026, 12, 25, 10, 30, 0)       # 带时分秒按精确时刻
    end, precise = credits._expire_end("2026-12-25T10:30:00")
    assert precise is True and end == datetime(2026, 12, 25, 10, 30, 0)


def test_expire_end_returns_none_for_malformed():
    for bad in ("garbage", "2026-13-01", "2026-12-25 99:99:99", "", None, 123):
        end, precise = credits._expire_end(bad)
        assert end is None and precise is False, bad


# ---------------------------------------------------------------- register_expiry：坏日期过滤

def test_register_expiry_drops_items_with_bad_expire_dates():
    """expiries 里混入坏日期串：坏的被丢弃，合法的照常登记，不抛异常。"""
    aid = _account()
    detail = {"expiries": [
        {"expire_at": "2026-13-01", "points": 10},     # 坏日期，应丢弃
        {"expire_at": "not-a-date", "points": 20},     # 坏日期，应丢弃
        {"expire_at": "2026-12-30", "points": 5},      # 合法，应登记
    ]}
    with db.tx() as c:
        cs.register_expiry(c, aid, detail)
    rows = db.all("SELECT expire_at, points FROM point_expiries WHERE account_id = ?", (aid,))
    assert len(rows) == 1
    assert rows[0]["expire_at"] == "2026-12-30"
    assert rows[0]["points"] == 5


def test_register_expiry_skips_non_dict_expiry_items():
    """expiries 列表里混入非 dict 元素：跳过，不崩溃。"""
    aid = _account()
    detail = {"expiries": ["not-a-dict", 42, None, {"expire_at": "2026-12-30", "points": 5}]}
    with db.tx() as c:
        cs.register_expiry(c, aid, detail)
    rows = db.all("SELECT expire_at, points FROM point_expiries WHERE account_id = ?", (aid,))
    assert len(rows) == 1 and rows[0]["expire_at"] == "2026-12-30"


def test_register_expiry_skips_non_positive_points():
    """points <= 0 或非数字的条目不登记。"""
    aid = _account()
    detail = {"expiries": [
        {"expire_at": "2026-12-30", "points": 0},
        {"expire_at": "2026-12-30", "points": -5},
        {"expire_at": "2026-12-30", "points": "abc"},
        {"expire_at": "2026-12-30", "points": 5},
    ]}
    with db.tx() as c:
        cs.register_expiry(c, aid, detail)
    rows = db.all("SELECT points FROM point_expiries WHERE account_id = ?", (aid,))
    assert len(rows) == 1 and rows[0]["points"] == 5


# ---------------------------------------------------------------- expiry_list：坏日期行跳过

def test_expiry_list_skips_rows_with_bad_expire_at():
    """point_expiries 里有坏日期串的行：expiry_list 跳过它，不崩溃、不误计入清单。"""
    aid = _account()
    db.insert("point_expiries", {"account_id": aid, "points": 10, "expire_at": "2026-13-01",
                                 "notified_flags": "{}", "status": "pending", "source": "reported",
                                 "ref_id": "pkg:2026-13-01", "label": ""})
    db.insert("point_expiries", {"account_id": aid, "points": 20, "expire_at": "2026-12-30",
                                 "notified_flags": "{}", "status": "pending", "source": "reported",
                                 "ref_id": "pkg:2026-12-30", "label": ""})
    items = cs.expiry_list()
    assert len(items) == 1
    assert items[0]["expire_at"] == "2026-12-30"
    assert items[0]["points"] == 20


# ---------------------------------------------------------------- 跨日/跨月 days_left

def test_expiry_days_left_crosses_month_boundary(monkeypatch):
    """到期日在下个月第一天：days_left 按自然日正确计算（跨月不出错）。"""
    from app import config
    monkeypatch.setattr(config, "today", lambda: date(2026, 12, 25))
    aid = _account()
    db.insert("point_expiries", {"account_id": aid, "points": 10, "expire_at": "2027-01-01",
                                 "notified_flags": "{}", "status": "pending", "source": "reported",
                                 "ref_id": "pkg:2027-01-01", "label": ""})
    item = cs.expiry_list()[0]
    assert item["days_left"] == 7                   # 12-25 → 01-01 是 7 天
    assert item["precise"] is False


def test_expire_level_boundaries():
    """expire_level 的红/橙/绿阈值边界。"""
    from app import config
    assert cs.expire_level(config.EXPIRE_RED_DAYS) == "red"
    assert cs.expire_level(config.EXPIRE_RED_DAYS + 1) == "orange"
    assert cs.expire_level(config.EXPIRE_ORANGE_DAYS) == "orange"
    assert cs.expire_level(config.EXPIRE_ORANGE_DAYS + 1) == "green"
    assert cs.expire_level(-1) == "red"             # 已过期未标记也算红
