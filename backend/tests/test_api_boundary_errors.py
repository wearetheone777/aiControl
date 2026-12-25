"""关键 API 错误路径回归：坏查询参数与未知资源的拒绝口径。

覆盖几个此前没有直接验证的错误分支：/api/checkins/run 与 /api/credits/expiry-sync 的
account_id 非整数 → 422，/api/accounts/{id}/points 的 days / limit 非整数 → 422，
以及未知账号 → 404。全部走 TestClient + 临时库，不联网。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-apierr")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app import db, security  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def _account(platform="workbuddy"):
    return db.insert("accounts", {
        "platform": platform, "alias": "接口号", "status": "active",
        "credential_ref": security.encrypt(json.dumps({"token": "t"})), "created_at": db.now()})


# ---------------------------------------------------------------- checkins/run

def test_checkins_run_rejects_non_integer_account_id(client):
    r = client.post("/api/checkins/run", params={"account_id": "abc"})
    assert r.status_code == 422
    assert "account_id" in r.json()["detail"]


def test_checkins_run_rejects_float_account_id(client):
    r = client.post("/api/checkins/run", params={"account_id": "1.5"})
    assert r.status_code == 422


def test_checkins_run_unknown_account_returns_empty_not_error(client):
    """未知账号 id：不报错，返回成功 0/0 的空结果（与「没有可跑账号」一致）。"""
    r = client.post("/api/checkins/run", params={"account_id": 999999})
    assert r.status_code == 200
    body = r.json()
    assert body["data"] == []
    assert body["ok"] is False


# ---------------------------------------------------------------- credits/expiry-sync

def test_credits_expiry_sync_rejects_non_integer_account_id(client):
    r = client.post("/api/credits/expiry-sync", params={"account_id": "abc"})
    assert r.status_code == 422
    assert "account_id" in r.json()["detail"]


def test_credits_expiry_sync_unknown_account_is_skipped_without_error(client):
    """未知账号：同步不报错，该账号不在结果里（静默跳过），不整体 500。"""
    r = client.post("/api/credits/expiry-sync", params={"account_id": 999999})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["accounts"] == []          # 未知账号不进入逐账号结果
    assert body["total"] == 0


# ---------------------------------------------------------------- accounts/{id}/points

def test_account_points_rejects_non_integer_days(client):
    aid = _account()
    r = client.get(f"/api/accounts/{aid}/points", params={"days": "abc"})
    assert r.status_code == 422
    assert "days" in r.json()["detail"]


def test_account_points_rejects_non_integer_limit(client):
    aid = _account()
    r = client.get(f"/api/accounts/{aid}/points", params={"limit": "x"})
    assert r.status_code == 422
    assert "limit" in r.json()["detail"]


def test_account_points_unknown_account_is_404(client):
    r = client.get("/api/accounts/999999/points")
    assert r.status_code == 404


def test_account_points_non_integer_path_id_is_404(client):
    """路径里的 account_id 非整数：path_int 统一回 404（资源不存在）。"""
    r = client.get("/api/accounts/abc/points")
    assert r.status_code == 404


# ---------------------------------------------------------------- credits/by-platform 与 balance-history

def test_credits_by_platform_rejects_non_integer_days(client):
    r = client.get("/api/credits/by-platform", params={"days": "abc"})
    assert r.status_code == 422


def test_credits_balance_history_rejects_non_integer_days(client):
    r = client.get("/api/credits/balance-history", params={"days": "abc"})
    assert r.status_code == 422
