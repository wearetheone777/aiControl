"""条目 4：缺失归属的入口显式守卫（HostedLogin 启动捕获 / 写账号落库 / 网关 _owner_of）。"""
import json
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.gateway import server as gw_server
from app.logins.base import OK
from app.logins.host import HostedCookieFlow, HostedLogin
from app.logins import manager
from app.main import build_app
from app.services import auth, device, host, login_service

DOUBAO = "https://www.doubao.com/"


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    monkeypatch.setattr(config, "LOGIN_FAIL_THRESHOLD", 3)
    monkeypatch.setattr(config, "LOGIN_LOCKOUT_SECONDS", 60)
    auth._failed.clear()
    auth._locked.clear()
    init_db()
    reset_data()
    yield
    for session_id, _flow in manager.entries():
        manager.drop(session_id)
    reset_data()


@pytest.fixture()
def client():
    with TestClient(build_app()) as c:
        reset_data()
        yield c


def _android(monkeypatch):
    monkeypatch.setattr(host, "form", lambda: "android")
    monkeypatch.setattr(device, "supports", lambda method: True)
    monkeypatch.setattr(device, "call", lambda method, *args: True)
    monkeypatch.setattr(login_service, "creds", login_service.creds)
    monkeypatch.setattr(login_service, "_host_done", lambda session, status, message: None)
    monkeypatch.setattr(HostedLogin, "watch", lambda self: None)


def _seed_admin():
    result = auth.initialize("admin", "Admin@123")
    return int(result["user"]["id"])


def test_in_app_login_start_without_owner_scope_is_refused(monkeypatch):
    """multi 下没有用户作用域发起应用内登录：拒绝，不捕获 (None, None)，不建会话。"""
    _android(monkeypatch)
    with pytest.raises(login_service.LoginError):
        login_service.start("doubao", alias="无归属")
    assert manager.entries() == []
    assert db.scalar("SELECT COUNT(*) FROM accounts") == 0


def test_in_app_login_start_with_admin_scope_still_works(monkeypatch):
    admin_id = _seed_admin()
    _android(monkeypatch)
    with db.owner_scope(None, write_owner=admin_id):
        r = login_service.start("doubao", alias="管理员号")
    assert r["session_id"] and r["host"] == "webview"


def test_hosted_login_settle_without_scope_refuses_to_write_owner_zero(monkeypatch):
    """HostedLogin 被直接构造且 scope 缺失：poll 落库前守卫拒绝，账号不落 owner_id=0。"""
    _seed_admin()
    monkeypatch.setattr(login_service.creds, "probe_account",
                        lambda account_id: {"ok": True, "result": "ok", "message": "", "data": {}})
    flow = HostedCookieFlow(DOUBAO, {"sessionid": "doubao.com"}, login_service._doubao_credential)
    session = HostedLogin(flow, lambda f, result: login_service._write_account(f, result), tick=0)
    flow.host_cookies = [{"name": "sessionid", "value": "sid", "domain": "www.doubao.com", "path": "/"}]
    with pytest.raises(auth.AuthError) as ei:
        session.poll()
    assert ei.value.status == 403
    assert db.scalar("SELECT COUNT(*) FROM accounts") == 0
    assert db.scalar("SELECT COUNT(*) FROM accounts WHERE owner_id = 0") == 0


def test_owner_of_requires_valid_owner_in_multi_and_falls_back_to_zero_in_single(monkeypatch):
    for key in (None, {}, {"owner_id": None}, {"owner_id": 0}, {"owner_id": ""}):
        with pytest.raises(gw_server.Refused) as ei:
            gw_server._owner_of(key)
        assert ei.value.status == 403 and ei.value.code == "missing_owner"
    assert gw_server._owner_of({"owner_id": 7}) == 7

    monkeypatch.setattr(config, "AUTH_MODE", "single")
    for key in (None, {}, {"owner_id": None}, {"owner_id": 0}):
        assert gw_server._owner_of(key) == 0
    assert gw_server._owner_of({"owner_id": 3}) == 3


def test_gateway_rejects_key_without_owner_with_403_not_500(client, monkeypatch):
    monkeypatch.setattr(gw_server.gw, "enabled", lambda: True)
    monkeypatch.setattr(gw_server.gw, "ip_blocked", lambda peer: False)
    monkeypatch.setattr(gw_server.gw, "ip_allowed", lambda peer: True)
    monkeypatch.setattr(gw_server.keys, "verify", lambda token: {"id": 1, "owner_id": None})
    r = client.get("/gateway/v1/models", headers={"Authorization": "Bearer any-key"})
    assert r.status_code == 403, r.text
    assert r.json().get("error", {}).get("code") == "missing_owner"


def test_gateway_accepts_key_with_owner(client, monkeypatch):
    monkeypatch.setattr(gw_server.gw, "enabled", lambda: True)
    monkeypatch.setattr(gw_server.gw, "ip_blocked", lambda peer: False)
    monkeypatch.setattr(gw_server.gw, "ip_allowed", lambda peer: True)
    monkeypatch.setattr(gw_server.keys, "verify", lambda token: {"id": 2, "owner_id": 9})
    monkeypatch.setattr(gw_server.upstreams, "available_pools", lambda: [])
    r = client.get("/gateway/v1/models", headers={"Authorization": "Bearer any-key"})
    assert r.status_code == 200, r.text
    assert r.json()["object"] == "list"
