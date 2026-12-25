"""条目 1：official_lottery 裸路由鉴权与 owner 归属绑定回归（P1）。

multi 模式下 A 不能按 B 的账号 id / 默认账号拿到 B 的百度搭子凭据与代理；
/app 与 /api/dumate/* 都必须先过会话鉴权并在 owner 作用域内选账号。
"""
import json
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest
from starlette.testclient import TestClient

from app import config
from app.db import init_db, reset_data
from app.main import build_app
from app.services import auth
from app.services import official_lottery as off


@pytest.fixture(autouse=True)
def _force_multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    monkeypatch.setattr(config, "LOGIN_FAIL_THRESHOLD", 3)
    monkeypatch.setattr(config, "LOGIN_LOCKOUT_SECONDS", 60)


@pytest.fixture()
def client():
    auth._failed.clear()
    auth._locked.clear()
    off._CACHE.clear()
    init_db()
    with TestClient(build_app()) as c:
        reset_data()
        yield c
    off._CACHE.clear()


def _hdr(token):
    return {"Authorization": "Bearer " + token}


def _init(c):
    r = c.post("/api/auth/init", json={"username": "admin", "password": "Admin@123"})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _make_user(c, admin, username, password):
    r = c.post("/api/admin/users", json={"username": username, "password": password, "role": "user"},
               headers=_hdr(admin))
    assert r.status_code == 200, r.text
    return r.json()


def _login(c, username, password):
    r = c.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _add_badazi(c, token, alias, cookie, csrf):
    cred = json.dumps({"cookie": f"BDUSS={cookie}; bce-user-info=\"{csrf}\"", "csrf": csrf})
    r = c.post("/api/accounts", json={"platform": "badazi", "alias": alias, "credential_ref": cred},
               headers=_hdr(token))
    assert r.status_code == 200, r.text
    return r.json()["id"]


class FakeResp:
    status_code = 200
    content = b'{"success":true,"result":{"ok":true}}'
    text = content.decode()
    headers = {"content-type": "application/json; charset=utf-8"}


def _patch_upstream(monkeypatch):
    """把上游都换成回放：页面与代理都不出网，记录每次转发实际用的账号与 Cookie。"""
    monkeypatch.setattr(off, "_start_prefetch", lambda account: None)
    monkeypatch.setattr(off, "_fetch_page",
                        lambda url, account=None: (200, "<!doctype html><title>百度搭子</title><body>official</body>",
                                                   "text/html; charset=utf-8"))
    calls = []

    def fake_forward(method, path_query, headers, body, account=None):
        calls.append((method, path_query, headers, body, account))
        return FakeResp()

    monkeypatch.setattr(off, "_forward", fake_forward)
    return calls


def test_multi_unauthenticated_official_page_is_rejected(client, monkeypatch):
    _patch_upstream(monkeypatch)
    r = client.get("/app/booster")
    assert r.status_code == 401


def test_user_cannot_use_another_users_badazi_account_by_id(client, monkeypatch):
    calls = _patch_upstream(monkeypatch)
    admin = _init(client)
    alice = _make_user(client, admin, "alice", "Alice@123")
    bob = _make_user(client, admin, "bob", "Bob@123")
    ta = _login(client, "alice", "Alice@123")
    tb = _login(client, "bob", "Bob@123")
    a_id = _add_badazi(client, ta, "alice-badazi", "alice-bduss", "alice-csrf")
    b_id = _add_badazi(client, tb, "bob-badazi", "bob-bduss", "bob-csrf")

    # A 用 B 的账号 id 打开官方页：按不存在处理，不能拿到 B 的页面会话
    r = client.get(f"/app/booster?account_id={b_id}", headers=_hdr(ta))
    assert r.status_code == 404, r.text

    # A 用 B 的账号 id 调代理接口：拒绝，且上游一次都没收到 B 的 Cookie
    r = client.get(f"/api/dumate/user/info?account_id={b_id}", headers=_hdr(ta))
    assert r.status_code == 401, r.text
    assert all("bob-bduss" not in (c[2].get("Cookie") or "") for c in calls)

    # A 自己请求不带 account_id：只用 A 自己的账号（不是默认第一个/别人的）
    calls.clear()
    off._CACHE.clear()
    r = client.get("/api/dumate/user/info", headers=_hdr(ta))
    assert r.status_code == 200, r.text
    assert calls and "alice-bduss" in calls[-1][2]["Cookie"]
    assert calls[-1][4]["id"] == a_id and calls[-1][4]["owner_id"] == alice["id"]

    # A 浏览器里残留 B 的账号 cookie：忽略，仍回落到 A 自己的默认账号
    calls.clear()
    off._CACHE.clear()
    client.cookies.set(off.ACCOUNT_COOKIE, str(b_id))
    try:
        r = client.get("/api/dumate/user/info", headers=_hdr(ta))
    finally:
        client.cookies.clear()
    assert r.status_code == 200, r.text
    assert calls and "alice-bduss" in calls[-1][2]["Cookie"]
    assert calls[-1][4]["id"] == a_id

    # A 打开自己的账号正常出页面并写 cookie
    r = client.get(f"/app/booster?account_id={a_id}", headers=_hdr(ta))
    assert r.status_code == 200 and f"aic_official_acct={a_id}" in r.headers.get("set-cookie", "")


def test_user_without_own_badazi_account_gets_nothing_instead_of_others(client, monkeypatch):
    calls = _patch_upstream(monkeypatch)
    admin = _init(client)
    _make_user(client, admin, "bob", "Bob@123")
    _make_user(client, admin, "carol", "Carol@123")
    tb = _login(client, "bob", "Bob@123")
    tc = _login(client, "carol", "Carol@123")
    _add_badazi(client, tb, "bob-badazi", "bob-bduss", "bob-csrf")

    r = client.get("/api/dumate/user/info", headers=_hdr(tc))
    assert r.status_code == 401, r.text
    assert calls == []
    r = client.get("/app/booster", headers=_hdr(tc))
    assert r.status_code == 200
    assert r.headers.get("set-cookie") is None or "aic_official_acct" not in r.headers.get("set-cookie", "")
