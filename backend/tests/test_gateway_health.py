"""F32 网关账号池健康面板：余额 / 冷却倒计时 / 在途并发 / 7 日质量 / 最近失败。"""
import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.gateway import config as gw
from app.gateway import pool, usage
from app.main import app


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    pool._reset()
    yield
    reset_data()
    pool._reset()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        reset_data()
        pool._reset()
        yield c


def account(alias="号", platform="workbuddy", status="active", token="at-1", owner_id=None):
    cred = {"accessToken": token, "refreshToken": "rt-1", "uid": "u-1", "expiresAt": time.time() + 3600} \
        if token else {}
    data = {"platform": platform, "alias": alias, "status": status,
            "credential_ref": security.encrypt(json.dumps(cred)), "created_at": db.now()}
    if owner_id is not None:
        data["owner_id"] = owner_id
    return db.insert("accounts", data)


def ledger(account_id, balance):
    db.insert("point_ledgers", {"account_id": account_id, "ts": db.now(), "change": balance,
                                "balance_after": balance, "reason": "signin"})


def by_id():
    return {item["id"]: item for item in pool.health()["accounts"]}


def test_health_classifies_accounts_and_skips_deleted_or_other_platforms():
    gw.update({"gateway_keep_balance": 50, "gateway_account_concurrency": 1})
    ready = account("可用")
    low = account("余额不足")
    ledger(low, 10)
    rich = account("余额充足")
    ledger(rich, 500)
    expired = account("登录失效", status="expired")
    restricted = account("账号受限", status="restricted")
    disabled = account("已停用", status="disabled")
    no_tok = account("缺凭据", token="")
    deleted = account("回收站")
    db.update("accounts", deleted, {"status": "deleted", "deleted_at": db.now()})
    account("别的平台", platform="doubao")
    trae = account("Trae 号", platform="trae")

    out = pool.health()
    items = by_id()
    assert set(items) == {ready, low, rich, expired, restricted, disabled, no_tok, trae}
    assert items[ready]["status"] == "ready" and items[ready]["balance"] is None
    assert items[rich]["status"] == "ready" and items[rich]["balance"] == 500 and items[rich]["low_balance"] is False
    assert items[low]["status"] == "low_balance" and items[low]["balance"] == 10 and items[low]["low_balance"] is True
    assert items[expired]["status"] == "expired"
    assert items[restricted]["status"] == "restricted"
    assert items[disabled]["status"] == "disabled"
    assert items[no_tok]["status"] == "no_credential"
    assert items[trae]["platform"] == "trae"
    # 按池顺序排：workbuddy 在前，trae 在后；同池内按 id
    order = [item["id"] for item in out["accounts"]]
    assert order.index(ready) < order.index(trae)

    summary = out["summary"]
    assert summary["total"] == 8 and summary["ready"] == 3 and summary["low_balance"] == 1
    assert summary["expired"] == 1 and summary["restricted"] == 1 and summary["disabled"] == 1
    assert summary["no_credential"] == 1 and summary["cooling"] == 0 and summary["inflight"] == 0
    assert out["keep_balance"] == 50 and out["concurrency"] == 1 and out["days"] == 7


def test_health_reports_cooldown_probe_inflight_and_quality():
    gw.update({"gateway_probe_minutes": 30, "gateway_account_concurrency": 1})
    a = account("冷却号")
    pool.on_upstream_error("workbuddy", a, 429)
    cooling_id = account("冷却加质量")
    pool.on_upstream_error("workbuddy", cooling_id, 429)
    usage.record("workbuddy", "wb-pro", cooling_id, None, "openai", True, "ok",
                 usage={"input": 5, "output": 10}, ms=800, ttft_ms=100)
    usage.record("workbuddy", "wb-pro", cooling_id, None, "openai", True, "failed", "429", "too many", ms=50)
    usage.record("workbuddy", "wb-pro", cooling_id, None, "openai", True, "failed", "500", "boom", ms=20)

    items = by_id()
    item = items[cooling_id]
    assert item["status"] == "cooling"
    assert item["cooling"]["reason"] == "429"
    assert 0 < item["cooling"]["retry_after"] <= 60
    assert "next_probe" in item["cooling"] and item["cooling"]["next_probe"] <= 30 * 60
    assert item["calls"] == 3 and item["ok"] == 1 and item["failed"] == 2
    assert abs(item["ok_rate"] - 1 / 3) < 0.001 and item["avg_ms"] == 800
    assert item["last_failure"]["code"] == "500" and item["last_failure"]["error"] == "boom"
    assert item["last_failure"]["model"] == "wb-pro" and item["last_failure"]["ts"]
    assert items[a]["last_failure"] is None and items[a]["calls"] == 0 and items[a]["ok_rate"] is None

    # 余额耗尽到早上的冷却不安排测活
    b = account("等早上")
    pool.on_upstream_error("workbuddy", b, 200, balance_exhausted=True)
    entry = by_id()[b]["cooling"]
    assert entry["reason"] == pool.BALANCE_EXHAUSTED and "next_probe" not in entry

    # 在途并发：并发上限 1 时占满一个名额 → busy
    busy = account("忙碌号")
    assert pool.acquire(busy) is True
    try:
        out = pool.health()
        busy_item = by_id()[busy]
        assert busy_item["status"] == "busy" and busy_item["inflight"] == 1 and busy_item["concurrency"] == 1
        assert out["summary"]["busy"] == 1 and out["summary"]["inflight"] == 1
    finally:
        pool.release(busy)
    assert by_id()[busy]["status"] == "ready" and by_id()[busy]["inflight"] == 0


def test_health_endpoint_returns_contract(client):
    a = account("接口号")
    ledger(a, 300)
    usage.record("workbuddy", "wb-pro", a, None, "openai", False, "ok", usage={"input": 2, "output": 3}, ms=400)
    r = client.get("/api/gateway/pool-health")
    assert r.status_code == 200
    data = r.json()
    assert data["summary"]["total"] == 1 and data["accounts"][0]["alias"] == "接口号"
    item = data["accounts"][0]
    assert item["status"] == "ready" and item["balance"] == 300
    assert item["ok_rate"] == 1.0 and item["calls"] == 1 and item["avg_ms"] == 400


def test_health_is_owner_scoped_in_multi_mode(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    a = account("一号", owner_id=1)
    b = account("二号", owner_id=2)
    with db.owner_scope(1):
        out = pool.health()
    assert [item["id"] for item in out["accounts"]] == [a]
    assert out["accounts"][0]["alias"] == "一号"
    assert out["summary"]["total"] == 1
    with db.owner_scope(2):
        assert [item["id"] for item in pool.health()["accounts"]] == [b]
    with db.owner_scope(None):
        assert {item["id"] for item in pool.health()["accounts"]} == {a, b}


# ---------------------------------------------------------------- F53 账号级测活与一键复活
def mock_account(alias="模拟号", no_session=False):
    cred = {"mock": True, "points": 500}
    if no_session:
        cred["no_session"] = True
    return db.insert("accounts", {"platform": "workbuddy", "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(json.dumps(cred)),
                                  "created_at": db.now()})


def test_revive_account_clears_cooldown_and_is_idempotent():
    a = account("复活号")
    pool.on_upstream_error("workbuddy", a, 429)
    assert pool.account_ready(a)[0] is False
    out = pool.revive_account(a)
    assert out["ok"] is True and out["changed"] is True and "解除" in out["message"]
    assert pool.account_ready(a)[0] is True and pool.account_state(a) == {}
    again = pool.revive_account(a)
    assert again["changed"] is False and "没有冷却" in again["message"]
    with pytest.raises(LookupError):
        pool.revive_account(99999)


def test_probe_account_recovers_or_marks_expired():
    ok_acct = mock_account("测活通过")
    pool.on_upstream_error("workbuddy", ok_acct, 429)
    out = pool.probe_account(ok_acct)
    assert out["ok"] is True and out["result"] == "ok" and out["changed"] is True
    assert "解除冷却" in out["message"] and pool.account_ready(ok_acct)[0] is True
    rows = db.all("SELECT * FROM notifications WHERE event = 'gateway_recovered'")
    assert len(rows) == 1 and "测活通过" in rows[0]["title"]

    # 没在冷却的账号测活通过：不记恢复通知
    ready_acct = mock_account("正常号")
    out2 = pool.probe_account(ready_acct)
    assert out2["ok"] is True and out2["result"] == "ok" and out2["changed"] is False
    assert len(db.all("SELECT * FROM notifications WHERE event = 'gateway_recovered'")) == 1

    dead = mock_account("失效号", no_session=True)
    pool.on_upstream_error("workbuddy", dead, 429)
    out3 = pool.probe_account(dead)
    assert out3["result"] == "no_session" and out3["changed"] is True
    assert db.one("SELECT status FROM accounts WHERE id = ?", (dead,))["status"] == "expired"
    assert pool.account_ready(dead)[0] is False      # 冷却保留，等人工或续期链路
    with pytest.raises(LookupError):
        pool.probe_account(99999)


def test_revive_and_probe_endpoints(client):
    a = account("接口复活")
    pool.on_upstream_error("workbuddy", a, 429)
    r = client.post(f"/api/gateway/pool-health/{a}/revive")
    assert r.status_code == 200 and r.json()["changed"] is True
    assert pool.account_ready(a)[0] is True

    m = mock_account("接口测活")
    r = client.post(f"/api/gateway/pool-health/{m}/probe")
    assert r.status_code == 200 and r.json()["result"] == "ok"
    assert client.post("/api/gateway/pool-health/99999/revive").status_code == 404
    assert client.post("/api/gateway/pool-health/99999/probe").status_code == 404
    d = account("回收站测活")
    db.update("accounts", d, {"status": "deleted", "deleted_at": db.now()})
    assert client.post(f"/api/gateway/pool-health/{d}/revive").status_code == 404


def test_revive_and_probe_respect_owner_scope_in_multi_mode(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    mine = account("我的号", owner_id=1)
    theirs = account("别人的号", owner_id=2)
    pool.on_upstream_error("workbuddy", theirs, 429)
    with db.owner_scope(1):
        with pytest.raises(LookupError):
            pool.revive_account(theirs)
        with pytest.raises(LookupError):
            pool.probe_account(theirs)
        assert pool.revive_account(mine)["ok"] is True
    with db.owner_scope(2):
        assert pool.revive_account(theirs)["changed"] is True
