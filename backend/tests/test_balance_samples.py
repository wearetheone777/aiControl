"""F128 余额采样（30 分钟桶）+ 余额趋势按账号明细 + 采样序列 API。

不联网：直接喂 balance_snapshots / balance_samples / point_ledgers，验证口径。
"""
import os
from datetime import datetime, timedelta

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
    now = {"t": datetime(2026, 12, 13, 9, 10)}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    monkeypatch.setattr(config, "today", lambda: now["t"].date())
    return now


def add(alias="号"):
    return db.insert("accounts", {"platform": "workbuddy", "alias": alias, "status": "active",
                                  "credential_ref": "", "created_at": db.now()})


def day(offset):
    return (config.today() + timedelta(days=offset)).isoformat()


def sample(account_id, ts, balance, source="reported"):
    bucket = ts[:14] + ("00" if int(ts[14:16]) < 30 else "30") + ":00"
    db.insert("balance_samples", {"account_id": account_id, "ts": ts, "bucket": bucket,
                                  "balance": balance, "source": source})


# ---------------------------------------------------------------- 采样写入
def test_snapshot_records_a_30minute_sample_and_updates_same_bucket(clock):
    acc = add()
    credits.snapshot(acc, 100, "checkin")
    rows = db.all("SELECT * FROM balance_samples")
    assert len(rows) == 1 and rows[0]["balance"] == 100 and rows[0]["bucket"] == "2026-12-13T09:00:00"
    clock["t"] = datetime(2026, 12, 13, 9, 25)
    credits.snapshot(acc, 130, "reported")
    rows = db.all("SELECT * FROM balance_samples")
    assert len(rows) == 1 and rows[0]["balance"] == 130 and rows[0]["source"] == "reported"   # 同桶覆盖
    clock["t"] = datetime(2026, 12, 13, 9, 40)
    credits.snapshot(acc, 90, "reported")
    rows = db.all("SELECT balance, bucket FROM balance_samples ORDER BY bucket")
    assert [(r["balance"], r["bucket"]) for r in rows] == [(130, "2026-12-13T09:00:00"), (90, "2026-12-13T09:30:00")]
    assert credits.snapshot(acc, None) is False and len(db.all("SELECT * FROM balance_samples")) == 2


def test_prune_samples_drops_points_older_than_30_days(clock):
    acc = add()
    sample(acc, (config.today() - timedelta(days=40)).isoformat() + "T09:00:00", 1)
    sample(acc, (config.today() - timedelta(days=2)).isoformat() + "T09:00:00", 2)
    assert credits.prune_samples() == 1
    assert db.scalar("SELECT COUNT(*) FROM balance_samples") == 1


# ---------------------------------------------------------------- 趋势按账号明细
def test_trend_includes_per_account_stats(clock):
    a, b = add("甲"), add("乙")
    for i, bal in ((-2, 100), (-1, 80), (0, 150)):
        db.insert("balance_snapshots", {"account_id": a, "day": day(i), "balance": bal,
                                        "source": "x", "ts": day(i) + " 09:00:00"})
    db.insert("point_ledgers", {"account_id": a, "ts": day(-1) + " 10:00:00", "change": 30,
                                "balance_after": 80, "reason": "signin", "ref_id": "r1", "note": ""})
    db.insert("point_ledgers", {"account_id": a, "ts": day(0) + " 08:00:00", "change": -20,
                                "balance_after": 150, "reason": "lottery", "ref_id": "r2", "note": ""})
    sample(a, day(-2) + "T09:00:00", 100)
    sample(a, day(-1) + "T09:00:00", 80)
    sample(a, day(0) + "T09:00:00", 150)
    credits.snapshot(b, 500)

    out = credits.trend(None, 7)
    stats = {s["account_id"]: s for s in out["accounts"]}
    sa = stats[a]
    assert sa["alias"] == "甲" and sa["current"] == 150
    assert (sa["min"], sa["max"], sa["net_change"]) == (80, 150, 50)
    assert sa["observed"] == 3 and sa["samples"] == 3
    assert sa["today_gained"] == 0 and sa["today_spent"] == 20
    assert sa["month_gained"] == 30 and sa["month_spent"] == 20
    # 采样差值估算（下界）：今天只有一个采样点 → 今日估算 0；本月 100→80 消耗 20、80→150 到账 70
    assert sa["est_today_spent"] == 0 and sa["est_today_gained"] == 0
    assert sa["est_month_spent"] == 20 and sa["est_month_gained"] == 70
    assert stats[b]["current"] == 500 and stats[b]["samples"] == 1
    assert stats[b]["net_change"] == 0


def test_trend_single_account_scope(clock):
    a, b = add("甲"), add("乙")
    credits.snapshot(a, 10)
    credits.snapshot(b, 20)
    out = credits.trend(a, 7)
    assert [s["account_id"] for s in out["accounts"]] == [a]
    assert out["accounts"][0]["current"] == 10


# ---------------------------------------------------------------- 采样序列 API
def test_balance_history_aggregates_and_filters(clock):
    a, b = add("甲"), add("乙")
    sample(a, day(-1) + "T09:00:00", 100)
    sample(b, day(-1) + "T09:00:00", 50)
    sample(a, day(0) + "T09:00:00", 90)
    sample(a, day(0) + "T09:30:00", 70)
    out = credits.balance_history(1)
    assert out["days"] == 1 and out["empty"] is False and out["sampled"] == 2      # 只看今天：a 两个桶
    assert [p["bucket"] for p in out["total"]] == [day(0) + "T09:00:00", day(0) + "T09:30:00"]
    assert [p["balance"] for p in out["total"]] == [90, 70]
    assert out["series"][0]["account_id"] == a and out["series"][0]["alias"] == "甲"

    both = credits.balance_history(2)
    assert [(p["bucket"], p["balance"]) for p in both["total"]] == [
        (day(-1) + "T09:00:00", 150), (day(0) + "T09:00:00", 140), (day(0) + "T09:30:00", 120)]
    only_a = credits.balance_history(2, a)
    assert [s["account_id"] for s in only_a["series"]] == [a]
    assert [p["balance"] for p in only_a["total"]] == [100, 90, 70]
    assert credits.balance_history(2, b)["total"][-1]["balance"] == 50          # 乙没有新采样就沿用


def test_sample_endpoints(client, clock):
    acc = add("甲")
    credits.snapshot(acc, 123)
    trend = client.get(f"/api/credits/trend?account_id={acc}&days=7").json()
    assert trend["accounts"][0]["current"] == 123 and trend["accounts"][0]["samples"] == 1
    hist = client.get("/api/credits/balance-history?days=1").json()
    assert hist["sampled"] == 1 and hist["total"][0]["balance"] == 123
    assert client.get("/api/credits/balance-history?days=999").json()["days"] == 30
