"""条目 4：越权写操作回归。

用户 A 建账号与任务后，用户 B 尝试修改/删除 A 的资源。验证跨用户写被 owner
过滤挡住，返回 404（而非 500 或静默成功）；服务层 scoped 写 0 行受影响。
"""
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


def _make_user(c, admin, username, password):
    r = c.post("/api/admin/users", json={"username": username, "password": password, "role": "user"},
               headers=_hdr(admin))
    assert r.status_code == 200, r.text
    return r.json()


def _seed(c, ta):
    """alice 建账号 + 任务。"""
    acct = c.post("/api/accounts", json={"platform": "doubao", "alias": "alice-acct",
                                          "credential_ref": json.dumps({"mock": True})},
                  headers=_hdr(ta)).json()
    task = c.post("/api/tasks", json={"name": "alice-task", "cron": "0 8 * * *"},
                  headers=_hdr(ta)).json()
    return acct["id"], task["id"]


def test_cross_user_write_blocked_returns_404(client):
    """B 改/删 A 的账号与任务都得到 404，不产生 500 或静默成功。"""
    admin = _init(client)
    alice = _make_user(client, admin, "alice", "Alice@123")
    bob = _make_user(client, admin, "bob", "Bob@123")
    ta = client.post("/api/auth/login", json={"username": "alice", "password": "Alice@123"}).json()["token"]
    tb = client.post("/api/auth/login", json={"username": "bob", "password": "Bob@123"}).json()["token"]
    acct_id, task_id = _seed(client, ta)

    # B 改 A 的账号
    r = client.put(f"/api/accounts/{acct_id}", json={"alias": "hacked", "credential_ref": json.dumps({"x": 1})},
                   headers=_hdr(tb))
    assert r.status_code == 404, r.text
    # B 删 A 的账号
    r = client.delete(f"/api/accounts/{acct_id}", headers=_hdr(tb))
    assert r.status_code == 404, r.text
    # B 改 A 的任务
    r = client.put(f"/api/tasks/{task_id}", json={"name": "hacked"},
                   headers=_hdr(tb))
    assert r.status_code == 404, r.text
    # B 删 A 的任务
    r = client.delete(f"/api/tasks/{task_id}", headers=_hdr(tb))
    assert r.status_code == 404, r.text

    # A 的数据未被改动
    with db.owner_scope(None):
        row = db.one("SELECT alias FROM accounts WHERE id = ?", (acct_id,))
        assert row["alias"] == "alice-acct"
        trow = db.one("SELECT name FROM tasks WHERE id = ?", (task_id,))
        assert trow["name"] == "alice-task"


def test_cross_user_service_layer_write_zero_rows(client):
    """服务层 scoped 写：B 的作用域下改/删 A 的行，影响 0 行，不静默成功。"""
    admin = _init(client)
    alice = _make_user(client, admin, "alice", "Alice@123")
    bob = _make_user(client, admin, "bob", "Bob@123")
    ta = client.post("/api/auth/login", json={"username": "alice", "password": "Alice@123"}).json()["token"]
    acct_id, task_id = _seed(client, ta)

    with db.owner_scope(bob["id"], write_owner=bob["id"]):
        # UPDATE 带 owner 条件 → 影响 0 行
        before = db.one("SELECT alias FROM accounts WHERE id = ?", (acct_id,))
        db.update("accounts", acct_id, {"alias": "hacked"})
        after = db.one("SELECT alias FROM accounts WHERE id = ?", (acct_id,))
        assert before is None  # B 的作用域下看不到 A 的行
        assert after is None
        # DELETE 带 owner 条件 → 0 行
        cur = db.execute("DELETE FROM accounts WHERE id = ?", (acct_id,))
        assert cur.rowcount == 0
        cur = db.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        assert cur.rowcount == 0

    # A 的数据完好
    with db.owner_scope(None):
        assert db.one("SELECT alias FROM accounts WHERE id = ?", (acct_id,))["alias"] == "alice-acct"
        assert db.one("SELECT name FROM tasks WHERE id = ?", (task_id,))["name"] == "alice-task"


def test_admin_can_still_write(client):
    """对照：管理员能改/删任意用户的资源（读全部、写归自己）。"""
    admin = _init(client)
    alice = _make_user(client, admin, "alice", "Alice@123")
    ta = client.post("/api/auth/login", json={"username": "alice", "password": "Alice@123"}).json()["token"]
    acct_id, _ = _seed(client, ta)
    # 管理员改 alice 的账号
    r = client.put(f"/api/accounts/{acct_id}", json={"alias": "admin-renamed"},
                   headers=_hdr(admin))
    assert r.status_code == 200, r.text
    with db.owner_scope(None):
        assert db.one("SELECT alias FROM accounts WHERE id = ?", (acct_id,))["alias"] == "admin-renamed"
