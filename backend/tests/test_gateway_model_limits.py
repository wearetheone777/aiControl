"""F53 模型级限流：只冷却账号 × 模型的 429，不影响同账号其他模型。"""
import asyncio
import json
import os
import time
from types import SimpleNamespace

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest

from app import db, security
from app.db import init_db, reset_data
from app.gateway import internal, pool, usage
from app.gateway import server as gw_server
from app.gateway.upstreams import base as upstreams


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    pool._reset()
    yield
    reset_data()
    pool._reset()


def account(alias="号"):
    cred = {"accessToken": "at-1", "refreshToken": "rt-1", "uid": "u-1", "expiresAt": time.time() + 3600}
    return db.insert("accounts", {"platform": "workbuddy", "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(json.dumps(cred)),
                                  "created_at": db.now()})


def candidates(model):
    return [item["id"] for item in pool.candidates("workbuddy", model=model)]


def test_429_with_model_only_filters_that_model_and_persists_across_restart():
    aid = account()
    decision = pool.on_upstream_error("workbuddy", aid, 429, "429", retry_after=180, model="model-a")
    assert decision["scope"] == "model" and decision["model"] == "model-a"
    assert decision["cooldown"] == 180 and decision["switch"] is True
    assert pool.account_ready(aid)[0] is True
    assert pool.model_ready(aid, "model-a")[0] is False
    assert pool.model_ready(aid, "model-b")[0] is True
    assert candidates("model-a") == [] and candidates("model-b") == [aid]

    pool._reset()
    assert pool.model_ready(aid, "model-a")[0] is False
    assert candidates("model-a") == [] and candidates("model-b") == [aid]


def test_other_errors_still_cool_the_whole_account():
    aid = account()
    decision = pool.on_upstream_error("workbuddy", aid, 500, "500", model="model-a")
    assert "scope" not in decision
    assert pool.account_ready(aid)[0] is False
    assert pool.model_ready(aid, "model-a")[0] is True
    assert candidates("model-a") == [] and candidates("model-b") == []


def test_balance_exhausted_429_cools_the_whole_account_not_just_one_model():
    aid = account()
    decision = pool.on_upstream_error("workbuddy", aid, 429, code="balance", balance_exhausted=True, model="model-a")
    assert "scope" not in decision
    assert pool.account_ready(aid)[0] is False
    assert pool.model_ready(aid, "model-b")[0] is True
    assert candidates("model-b") == []


def test_success_clears_only_the_successful_model_and_expired_model_returns():
    aid = account()
    pool.on_upstream_error("workbuddy", aid, 429, model="model-a")
    pool.on_upstream_error("workbuddy", aid, 429, model="model-b")
    pool.note_success(aid, "workbuddy", "model-a")
    assert pool.model_ready(aid, "model-a")[0] is True
    assert pool.model_ready(aid, "model-b")[0] is False
    assert candidates("model-a") == [aid] and candidates("model-b") == []

    with pool._lock:
        entry = pool._load()["accounts"][str(aid)]["models"]["model-b"]
        entry["until"] = time.time() - 1
        pool._save()
    assert candidates("model-b") == [aid]


def test_sticky_session_skips_a_model_scoped_cooldown():
    aid = account()
    pool.on_upstream_error("workbuddy", aid, 429, model="model-a")
    sticky = {"account_id": aid, "pool": "workbuddy", "until": time.time() + 600}
    assert pool._usable(sticky, "workbuddy", None, "model-a") is False
    assert pool._usable(sticky, "workbuddy", None, "model-b") is True


def test_health_lists_model_cooldowns_and_manual_revive_clears_them():
    aid = account()
    pool.on_upstream_error("workbuddy", aid, 429, retry_after=180, model="model-a")
    out = pool.health()
    item = next(row for row in out["accounts"] if row["id"] == aid)
    assert item["status"] == "ready" and item["cooling"] is None
    assert len(item["model_cooling"]) == 1
    cooling = item["model_cooling"][0]
    assert (cooling["model"], cooling["reason"]) == ("model-a", "429")
    assert 179 <= cooling["retry_after"] <= 180
    assert out["summary"]["ready"] == 1 and out["summary"]["cooling"] == 0
    assert out["summary"]["model_cooling"] == 1

    changed = pool.revive_account(aid)
    assert changed["changed"] is True
    assert pool.model_ready(aid, "model-a")[0] is True
    assert pool.health()["accounts"][0]["model_cooling"] == []


def test_account_probe_recovery_preserves_unprobed_model_cooldown():
    aid = account()
    pool.on_upstream_error("workbuddy", aid, 500)
    pool.on_upstream_error("workbuddy", aid, 429, model="model-a")
    pool.recover_account(aid)
    assert pool.account_ready(aid)[0] is True
    assert pool.model_ready(aid, "model-a")[0] is False
    assert pool.model_ready(aid, "model-b")[0] is True


def test_server_passes_request_model_into_error_policy(monkeypatch):
    captured = {}

    def fake_error(pool_name, account_id, status, code, retry_after, message, exhausted, model=""):
        captured.update(pool=pool_name, account_id=account_id, status=status, model=model)
        return {"switch": True}

    monkeypatch.setattr(pool, "on_upstream_error", fake_error)
    aid = account()
    req = SimpleNamespace(model="public-alias", model_for_upstream="model-a", stream=False)
    error = upstreams.UpstreamError("too many", status=429, code="429", upstream_status=429, retry_after=90)
    result = asyncio.run(gw_server._fail(None, "workbuddy", aid, req, "openai", None,
                                         internal.Accumulator(), error))
    assert result["switch"] is True
    assert captured == {"pool": "workbuddy", "account_id": aid, "status": 429, "model": "model-a"}
    assert db.scalar("SELECT COUNT(*) FROM gateway_usage WHERE model = 'public-alias'") == 1
