"""条目 3：用户身份在请求链路上的传递回归。

检查依赖归属过滤的函数在归属缺失时的默认行为：缺 owner 即拒绝/返回空，而不是
退化成「查全部」。锁定 auth.require_owner_scope 守卫与 resolve_session 对
owner_id=0 失效会话的拒绝，避免普通用户被绑到全局 owner_id=0 作用域。
"""
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.main import build_app
from app.services import auth


@pytest.fixture(autouse=True)
def _force_multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    monkeypatch.setattr(config, "LOGIN_FAIL_THRESHOLD", 3)
    monkeypatch.setattr(config, "LOGIN_LOCKOUT_SECONDS", 60)


@pytest.fixture()
def client():
    auth._failed.clear()
    auth._locked.clear()
    init_db()
    with TestClient(build_app()) as c:
        reset_data()
        yield c


def _init(c):
    r = c.post("/api/auth/init", json={"username": "admin", "password": "Admin@123"})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _hdr(token):
    return {"Authorization": "Bearer " + token}


def test_require_owner_scope_rejects_missing_owner():
    """multi 模式：owner 缺失（None / 0）即拒绝，有效 owner 放行。"""
    for bad in (None, 0):
        with pytest.raises(auth.AuthError) as ei:
            auth.require_owner_scope(bad)
        assert ei.value.status == 403
    assert auth.require_owner_scope(5) == 5
    assert auth.require_owner_scope(1) == 1


def test_require_owner_scope_single_mode_passthrough():
    """single 模式本就无隔离，缺归属不拒绝（保持原行为）。"""
    old = config.AUTH_MODE
    config.AUTH_MODE = "single"
    try:
        assert auth.require_owner_scope(None) == 0
        assert auth.require_owner_scope(7) == 7
    finally:
        config.AUTH_MODE = old


def test_resolve_session_rejects_zero_owner(client):
    """owner_id=0 的失效会话被拒绝（返回 None），不退化成查全局/查全部。"""
    admin = _init(client)
    admin_id = client.get("/api/auth/me", headers=_hdr(admin)).json()["id"]
    bad_token = "bad-token-zero-owner"
    # 直接插一条 owner_id=0 的会话（老库遗留形态），user_id 指向真实管理员
    with db.owner_scope(None):
        db.insert("sessions", {"token_hash": auth._token_hash(bad_token), "user_id": admin_id,
                               "owner_id": 0, "expires_at": "2099-01-01T00:00:00",
                               "created_at": db.now()})
    assert auth.resolve_session(bad_token) is None
    # 该会话也不能通过 HTTP 鉴权（401）
    assert client.get("/api/accounts", headers=_hdr(bad_token)).status_code == 401


def test_resolve_session_accepts_valid_owner(client):
    """有效会话（owner_id=管理员 id）正常解析，不受影响。"""
    token = _init(client)
    resolved = auth.resolve_session(token)
    assert resolved is not None
    row, owner_id = resolved
    assert owner_id != 0
    assert row["username"] == "admin"


def test_missing_owner_scope_does_not_return_all(client):
    """无 owner 作用域时，守卫拒绝；带有效作用域才放行，杜绝「缺归属查全部」。"""
    admin = _init(client)
    admin_id = client.get("/api/auth/me", headers=_hdr(admin)).json()["id"]
    # 给 admin 造一条账号数据（owner_id = admin id）
    client.post("/api/accounts", json={"platform": "doubao", "alias": "a1", "credential_ref": "{}"},
                headers=_hdr(admin))
    # 无作用域下直接查 accounts 会返回全部（db_scope 不激活）；守卫应在此之前拒绝
    # 模拟一个本应用户作用域的读取：先守卫再取数
    with pytest.raises(auth.AuthError):
        auth.require_owner_scope(None)  # 缺归属即拒绝，不会走到「查全部」
    # 带有效作用域时正常取到自己的数据
    with db.owner_scope(admin_id, write_owner=admin_id):
        assert len(db.all("SELECT id FROM accounts")) == 1
