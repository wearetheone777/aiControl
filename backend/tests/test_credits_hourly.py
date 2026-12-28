"""F133 积分中心「一天以内」按小时分桶：今日 0–23 时每小时签到得分 / 获得 / 消耗 / 笔数，空时段补 0。

不联网：直接喂 point_ledgers，核接口与 credit_service.hourly 的口径；同时确认 7 / 30 天仍是按天。
"""
import os
from datetime import datetime

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.main import app
from app.services import credit_service as credits


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


@pytest.fixture()
def client():
    with TestClient(app) as c:
        reset_data()
        yield c


@pytest.fixture()
def clock(monkeypatch):
    now = {"t": datetime(2026, 12, 23, 21, 0)}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    monkeypatch.setattr(config, "today", lambda: now["t"].date())
    return now


def acct(alias="测试号"):
    return db.insert("accounts", {"platform": "workbuddy", "alias": alias, "status": "active",
                                  "credential_ref": "", "created_at": db.now()})


def entry(account_id, ts, change, reason="signin"):
    return db.insert("point_ledgers", {
        "account_id": account_id, "ts": ts, "change": change, "balance_after": 100,
        "reason": reason, "ref_id": f"t:{account_id}:{ts}", "note": "测试"})


def hour_of(result, h):
    return next(b for b in result["hours"] if b["hour"] == h)


# ---------------------------------------------------------------- 服务口径
def test_hourly_always_returns_24_zero_filled_buckets(clock):
    out = credits.hourly()
    assert out["date"] == "2026-12-23" and out["granularity"] == "hour"
    assert [b["hour"] for b in out["hours"]] == list(range(24))
    assert out["hours"][0]["label"] == "00:00" and out["hours"][23]["label"] == "23:00"
    assert all(b["gained"] == 0 and b["spent"] == 0 and b["count"] == 0
               and b["signin_gained"] == 0 and b["signin_count"] == 0 for b in out["hours"])
    assert out["empty"] is True and out["total"]["active_hours"] == 0 and out["peak_hour"] is None


def test_hourly_separates_checkins_by_hour_and_keeps_other_changes(clock):
    a = acct()
    entry(a, "2026-12-23T00:22:29.314456", 100)          # 00 时 WorkBuddy 签到
    entry(a, "2026-12-23T00:23:59.523576", 400)          # 00 时 MiniMax 签到
    entry(a, "2026-12-23 04:11:17", 200)                 # 04 时豆包签到（空格分隔的老格式也认）
    entry(a, "2026-12-23T19:36:58", 25)                  # 19 时 WorkBuddy 签到
    entry(a, "2026-12-23T19:40:00", 10, "task")          # 19 时任务奖励（不算签到分）
    entry(a, "2026-12-23T19:50:00", -30, "adjust")       # 19 时余额校准（消耗）
    out = credits.hourly()
    h0, h4, h19 = hour_of(out, 0), hour_of(out, 4), hour_of(out, 19)
    assert (h0["signin_gained"], h0["signin_count"], h0["gained"], h0["count"]) == (500, 2, 500, 2)
    assert (h4["signin_gained"], h4["signin_count"]) == (200, 1)
    assert (h19["signin_gained"], h19["signin_count"]) == (25, 1)
    assert (h19["gained"], h19["spent"], h19["count"]) == (35, 30, 3)
    assert h0["gained"] == 500 and h0["spent"] == 0
    # 没有流水的时段补 0，桶数不缺
    zeros = [b["hour"] for b in out["hours"] if b["count"] == 0]
    assert len(zeros) == 21 and 1 in zeros and 23 in zeros
    assert out["empty"] is False and out["peak_hour"] == 0
    t = out["total"]
    assert (t["signin_gained"], t["signin_count"], t["gained"], t["spent"], t["count"]) == (725, 4, 735, 30, 6)
    assert t["active_hours"] == 3


def test_hourly_can_be_scoped_to_one_account_or_all(clock):
    a, b = acct("甲"), acct("乙")
    entry(a, "2026-12-23T09:10:00", 50)
    entry(b, "2026-12-23T09:20:00", 80)
    entry(b, "2026-12-23T09:30:00", 20)
    out_b = credits.hourly(None, b)
    assert (hour_of(out_b, 9)["signin_gained"], hour_of(out_b, 9)["signin_count"]) == (100, 2)
    assert out_b["account_id"] == b
    out_all = credits.hourly()
    assert (hour_of(out_all, 9)["signin_gained"], hour_of(out_all, 9)["signin_count"]) == (150, 3)


def test_hourly_only_reads_the_requested_day(clock):
    a = acct()
    entry(a, "2026-12-22T23:59:59", 999)
    entry(a, "2026-12-23T00:00:01", 5)
    today = credits.hourly()
    assert today["total"]["signin_gained"] == 5 and today["total"]["count"] == 1
    yesterday = credits.hourly("2026-12-22")
    assert yesterday["date"] == "2026-12-22"
    assert (hour_of(yesterday, 23)["signin_gained"], hour_of(yesterday, 23)["signin_count"]) == (999, 1)
    assert yesterday["total"]["count"] == 1


def test_negative_signin_entry_counts_as_spend_not_as_checkin_points(clock):
    a = acct()
    entry(a, "2026-12-23T08:00:00", -40)
    out = credits.hourly()
    h8 = hour_of(out, 8)
    assert (h8["signin_gained"], h8["signin_count"], h8["spent"], h8["count"]) == (0, 1, 40, 1)
    assert out["total"]["signin_gained"] == 0 and out["peak_hour"] is None


# ---------------------------------------------------------------- 接口
def test_hourly_api_returns_hour_buckets(client, clock):
    a = acct()
    entry(a, "2026-12-23T19:36:00", 25)
    out = client.get("/api/credits/hourly").json()
    assert out["date"] == "2026-12-23" and len(out["hours"]) == 24
    h19 = hour_of(out, 19)
    assert (h19["label"], h19["signin_gained"], h19["signin_count"], h19["count"]) == ("19:00", 25, 1, 1)
    only = client.get(f"/api/credits/hourly?account_id={a}").json()
    assert only["account_id"] == a and only["total"]["signin_gained"] == 25
    other = client.get("/api/credits/hourly?account_id=999").json()
    assert other["total"]["count"] == 0 and len(other["hours"]) == 24
    past = client.get("/api/credits/hourly?date=2026-12-22").json()
    assert past["date"] == "2026-12-22" and past["empty"] is True


def test_hourly_api_rejects_a_bad_date(client, clock):
    r = client.get("/api/credits/hourly?date=2026-13-99")
    assert r.status_code == 422
    assert client.get("/api/credits/hourly?date=昨天").status_code == 422


def test_trend_for_seven_and_thirty_days_stays_daily(client, clock):
    """7 / 30 天等其它范围不受影响：仍是按天一个点（date 字段），没有小时桶。"""
    a = acct()
    entry(a, "2026-12-23T00:22:00", 100)
    entry(a, "2026-12-23T19:36:00", 25)
    week = client.get("/api/credits/trend?days=7").json()
    assert week["days"] == 7 and len(week["points"]) == 7
    assert all("date" in p and "hours" not in p for p in week["points"])
    # known：这天有没有可沿用的余额快照（false = 未知，面板断开而不是画成 0）
    assert week["points"][-1] == {"date": "2026-12-23", "balance": week["points"][-1]["balance"],
                                  "gained": 125, "spent": 0, "observed": week["points"][-1]["observed"],
                                  "known": week["points"][-1]["known"]}
    month = client.get("/api/credits/trend?days=30").json()
    assert month["days"] == 30 and len(month["points"]) == 30
    assert sum(p["gained"] for p in month["points"]) == 125
