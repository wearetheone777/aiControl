"""条目 1：lotteries 平台抽奖配置归属语义修正回归。

lotteries 语义是全平台共享的抽奖活动配置（seed 启动建 owner=0 行），却被放进
db.OWNED_TABLES 按 owner 隔离。本文件锁定修正后：普通用户能看到平台抽奖配置、
A 配的 B 能看到、迁移把 owner≠0 的既有行统一为 0 且不丢配置。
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
        reset_data()


def _init(c):
    r = c.post("/api/auth/init", json={"username": "admin", "password": "Admin@123"})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _hdr(token):
    return {"Authorization": "Bearer " + token}


def _make_user(c, admin, username, password):
    r = c.post("/api/admin/users", json={"username": username, "password": password, "role": "user"},
               headers=_hdr(admin))
    assert r.status_code == 200, r.text
    return r.json()


def _login(c, username, password):
    return c.post("/api/auth/login", json={"username": username, "password": password}).json()["token"]


def test_user_sees_platform_lottery_with_owner_zero(client):
    """multi 模式下，普通用户能看到启动时建的 owner=0 平台抽奖配置。"""
    admin = _init(client)
    _make_user(client, admin, "alice", "Alice@123")
    ta = _login(client, "alice", "Alice@123")
    # 模拟启动时 seed.ensure_platform_lotteries 建的 owner=0 平台抽奖配置
    with db.owner_scope(None):
        db.insert("lotteries", {"platform": "badazi", "name": "百度搭子积分抽奖", "cost_points": 0,
                                 "enabled": 1, "prizes": "[]", "created_at": db.now(), "owner_id": 0})
    r = client.get("/api/lottery", headers=_hdr(ta))
    assert r.status_code == 200, r.text
    names = [x["name"] for x in r.json()]
    assert "百度搭子积分抽奖" in names


def test_lottery_created_by_one_user_visible_to_another(client):
    """A 配的抽奖配置 B 也能看到，用户之间不再互相隔离。"""
    admin = _init(client)
    _make_user(client, admin, "alice", "Alice@123")
    _make_user(client, admin, "bob", "Bob@123")
    ta = _login(client, "alice", "Alice@123")
    tb = _login(client, "bob", "Bob@123")
    r = client.post("/api/lottery", headers=_hdr(ta),
                    json={"platform": "doubao", "name": "A的抽奖", "cost_points": 5})
    assert r.status_code == 200, r.text
    r2 = client.get("/api/lottery", headers=_hdr(tb))
    assert r2.status_code == 200, r2.text
    names = [x["name"] for x in r2.json()]
    assert "A的抽奖" in names


def test_migrate_unifies_lotteries_owner_to_zero_without_losing_rows(client):
    """迁移把 owner≠0 的既有行统一为 0，用户已配的抽奖配置不丢。"""
    admin = _init(client)
    alice = _make_user(client, admin, "alice", "Alice@123")
    bob = _make_user(client, admin, "bob", "Bob@123")
    with db.owner_scope(None):
        db.insert("lotteries", {"platform": "doubao", "name": "alice的", "cost_points": 0, "enabled": 1,
                                 "prizes": "[]", "created_at": db.now(), "owner_id": alice["id"]})
        db.insert("lotteries", {"platform": "doubao", "name": "bob的", "cost_points": 0, "enabled": 1,
                                 "prizes": "[]", "created_at": db.now(), "owner_id": bob["id"]})
        db.insert("lotteries", {"platform": "badazi", "name": "平台的", "cost_points": 0, "enabled": 1,
                                 "prizes": "[]", "created_at": db.now(), "owner_id": 0})
    applied = db.migrate()
    assert "lotteries.owner_global" in applied
    with db.owner_scope(None):
        rows = db.all("SELECT owner_id, name FROM lotteries ORDER BY name")
        assert len(rows) == 3                      # 配置不丢
        assert all(int(r["owner_id"]) == 0 for r in rows)   # 统一为全局口径
