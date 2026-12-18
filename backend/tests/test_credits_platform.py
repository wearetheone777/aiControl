"""F30 分平台汇总：每个平台的账号数、余额合计、近 N 天积分进出、将过期积分；演示与回收站账号不计。"""
import json
import os
from datetime import timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def day(offset):
    """offset 为正是过去第几天，为负是将来第几天。"""
    return (config.today() - timedelta(days=offset)).isoformat()


def add(platform, alias, status="active", cred=None):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": status, "created_at": db.now(),
                                  "credential_ref": security.encrypt(json.dumps(cred or {"token": f"t-{alias}"}))})


def snap(account_id, offset, balance):
    return db.insert("balance_snapshots", {"account_id": account_id, "day": day(offset), "balance": balance,
                                           "source": "reported", "ts": db.now()})


def ledger(account_id, offset, change, reason="signin"):
    return db.insert("point_ledgers", {"account_id": account_id, "ts": f"{day(offset)}T08:00:00", "change": change,
                                       "balance_after": 0, "reason": reason})


def expiry(account_id, points, offset):
    return db.insert("point_expiries", {"account_id": account_id, "points": points, "expire_at": day(offset),
                                        "notified_flags": "{}", "status": "pending", "source": "reported"})


def test_by_platform_sums_balances_flows_and_expiries(client):
    a1, a2, b1 = add("trae", "小A"), add("trae", "小B", status="disabled"), add("workbuddy", "W1")
    snap(a1, 3, 100)
    snap(a1, 0, 160)                 # 取最近一天的快照
    snap(b1, 1, 400)
    ledger(a1, 2, 50)
    ledger(a1, 1, 10)
    ledger(a1, 0, -30, "adjust")
    ledger(b1, 40, 999)              # 窗口之外
    expiry(a1, 60, -5)
    expiry(a1, 100, -20)
    expiry(b1, 300, -50)             # 50 天后才到期，不在 30 天窗口里

    out = client.get("/api/credits/by-platform?days=30").json()
    wb, trae = out["platforms"]      # 按余额从多到少
    assert (out["days"], trae["key"], trae["name"] != "") == (30, "trae", True)
    assert (trae["accounts"], trae["active"], trae["balance"], trae["unknown"]) == (2, 1, 160, 1)
    assert (trae["gained"], trae["spent"], trae["expiring"], trae["expiring_7d"], trae["next_expire"]) \
        == (60, 30, 160, 60, day(-5))
    assert (wb["balance"], wb["gained"], wb["spent"], wb["expiring"], wb["next_expire"]) == (400, 0, 0, 0, None)
    assert out["total"] == {"accounts": 3, "active": 2, "balance": 560, "unknown": 1, "gained": 60, "spent": 30,
                            "expiring": 160, "expiring_7d": 60}


def test_window_follows_days_and_is_clamped(client):
    acc = add("trae", "小A")
    ledger(acc, 20, 7)
    ledger(acc, 3, 2)
    assert client.get("/api/credits/by-platform?days=7").json()["total"]["gained"] == 2
    assert client.get("/api/credits/by-platform?days=5000").json()["days"] == 365


def test_demo_and_trashed_accounts_are_left_out(client):
    real = add("trae", "真号", cred={"token": "t1", "device_id": "1234567890123456"})
    demo = add("doubao", "演示号", cred={"points": 100, "signin_points": 10, "mock": True})
    gone = add("trae", "已删", status="deleted", cred={"token": "t2", "device_id": "1234567890123456"})
    for acc in (real, demo, gone):
        snap(acc, 0, 500)
        ledger(acc, 1, 10)
    out = client.get("/api/credits/by-platform").json()
    assert [row["key"] for row in out["platforms"]] == ["trae"]
    assert (out["total"]["accounts"], out["total"]["balance"], out["total"]["gained"]) == (1, 500, 10)


def test_by_platform_with_no_accounts(client):
    out = client.get("/api/credits/by-platform").json()
    assert out == {"days": 30, "platforms": [], "total": {"accounts": 0, "active": 0, "balance": 0, "unknown": 0,
                                                          "gained": 0, "spent": 0, "expiring": 0, "expiring_7d": 0}}
