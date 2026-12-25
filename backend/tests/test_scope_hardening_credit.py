"""条目 3：管理员替别人的账号同步到期 / 写快照时，子表行归属必须是账号属主。"""
import json
import os
from datetime import timedelta
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.adapters.base import AdapterResult
from app.db import init_db, reset_data
from app.main import build_app
from app.services import auth, credit_service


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


def _add(c, token, platform, alias, cred):
    r = c.post("/api/accounts", json={"platform": platform, "alias": alias,
                                       "credential_ref": json.dumps(cred)}, headers=_hdr(token))
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _days(n):
    return (config.today() + timedelta(days=n)).isoformat()


def test_admin_sync_expiries_writes_children_under_account_owner(client, monkeypatch):
    admin_token = _init(client)
    alice = _make_user(client, admin_token, "alice", "Alice@123")
    ta = _login(client, "alice", "Alice@123")
    admin_id = int(db.scalar("SELECT owner_id FROM users WHERE username = 'admin'"))
    alice_id = int(alice["id"])
    assert alice_id != admin_id

    ca_id = _add(client, ta, "codearts", "alice-ca", {"token": "ca-token"})
    wb_id = _add(client, ta, "workbuddy", "alice-wb",
                 {"accessToken": "a1", "refreshToken": "r1", "uid": "sync-alice-0001", "domain": "codebuddy.cn"})

    class _Fake:
        def __init__(self, row):
            self.row = row

        def balance(self):
            return AdapterResult(result="ok", points_after=120, message="ok",
                                 detail={"points": 120, "expire_at": _days(10), "expire_points": 12})

        def package_detail(self):
            return {"ok": True, "remain": 30, "fetched_at": "2026-12-25 09:00:00",
                    "packages": [{"deal_name": "D-alice", "remain": 30, "end_time": "2026-12-31 20:00:00",
                                  "source": "成长计划奖励", "status": "active"}]}

    monkeypatch.setattr("app.services.channel_service.http_adapter", lambda row: _Fake(row))
    monkeypatch.setattr("app.services.maintenance.is_demo_account", lambda row: False)

    # 管理员视角触发（owner=None 读全部，write_owner=管理员 id）：替 alice 的账号同步
    with db.owner_scope(None, write_owner=admin_id):
        res = credit_service.sync_expiries()
    by = {x["account_id"]: x for x in res["accounts"]}
    assert by[ca_id]["ok"] is True and by[wb_id]["ok"] is True

    with db.owner_scope(None):
        pe = db.all("SELECT account_id, owner_id, ref_id FROM point_expiries WHERE account_id IN (?, ?)", (ca_id, wb_id))
        assert pe, "应写出 point_expiries 行"
        assert {int(r["owner_id"]) for r in pe} == {alice_id}, [dict(r) for r in pe]
        assert any(str(r["ref_id"]).startswith("wbpkg:D-alice") for r in pe)
        for table in ("balance_snapshots", "balance_samples"):
            rows = db.all(f"SELECT account_id, owner_id FROM {table} WHERE account_id IN (?, ?)", (ca_id, wb_id))
            assert rows, table
            assert {int(r["owner_id"]) for r in rows} == {alice_id}, (table, [dict(r) for r in rows])
        for table in ("point_expiries", "balance_snapshots", "balance_samples"):
            assert db.scalar(f"SELECT COUNT(*) FROM {table} WHERE owner_id = ?", (admin_id,)) == 0
            assert db.scalar(f"SELECT COUNT(*) FROM {table} WHERE owner_id = 0") == 0

    # 直接调 sync_package_expiries / snapshot（管理员作用域下）也要落到账号属主
    with db.owner_scope(None, write_owner=admin_id):
        credit_service.sync_package_expiries(wb_id, [
            {"deal_name": "D-alice-2", "remain": 7, "end_time": "2026-12-30 20:00:00",
             "source": "成长计划奖励", "status": "active"}])
        credit_service.snapshot(ca_id, 130, "reported")
    with db.owner_scope(None):
        row = db.one("SELECT owner_id FROM point_expiries WHERE ref_id = ?", ("wbpkg:D-alice-2",))
        assert row and int(row["owner_id"]) == alice_id
        snap = db.one("SELECT owner_id FROM balance_snapshots WHERE account_id = ? ORDER BY id DESC LIMIT 1", (ca_id,))
        assert snap and int(snap["owner_id"]) == alice_id
