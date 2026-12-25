"""条目 2：共享/私有资源归属判定回归。

核对 auth.py 的转移/清空/孤儿扫描表集合与 db.OWNED_TABLES 一致。此前
proxies、qwen_task_records、gateway_model_rules、xhx_task_records、qoder_rotations
这 5 张 OWNED_TABLES 被 owner_scope 隔离（私有），却不在 _TRANSFER_TABLES/
_ORPHAN_TABLES/_purge_data 里，用户删除后会留下 owner_id 指向已删用户的孤儿行，
且 orphan_owners() 检测不到。本文件锁定补齐后 purge/transfer 都正确处理这些表。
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

# 此前漏管的 5 张 OWNED_TABLES
_GAP_TABLES = ("proxies", "qwen_task_records", "gateway_model_rules", "xhx_task_records", "qoder_rotations")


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


def _seed_gap_tables(c, ta, owner_id):
    """在 owner 作用域里给 5 张此前漏管的表各写一行（含一个账号作外键参照）。"""
    r = c.post("/api/accounts", json={"platform": "doubao", "alias": "seed-acct", "credential_ref": "{}"},
               headers=_hdr(ta))
    assert r.status_code == 200, r.text
    acct_id = r.json()["id"]
    # 用 owner_scope(None) + 显式 owner_id 写种子数据：gateway_model_rules 的列名 accounts
    # 与表名 accounts 在 db_scope 的 _unrecognized 里会碰撞触发 fail-closed（db_scope 的
    # 列名/表名歧义，非本批范围），绕开重写器直接写即可。
    with db.owner_scope(None):
        db.insert("proxies", {"label": "p1", "url_ref": "ref1", "enabled": 1, "owner_id": owner_id})
        db.insert("gateway_model_rules", {"name": "r1", "mode": "deny", "models": "[]", "accounts": "[]",
                                          "owner_id": owner_id})
        db.insert("qwen_task_records", {"account_id": acct_id, "run_date": "2026-12-25", "task_id": "t1",
                                        "task_name": "n", "status": "done", "owner_id": owner_id})
        db.insert("xhx_task_records", {"account_id": acct_id, "run_date": "2026-12-25", "task_key": "k1",
                                        "task_name": "n", "status": "done", "owner_id": owner_id})
        db.insert("qoder_rotations", {"run_date": "2026-12-25", "device_key": "d1", "account_id": acct_id,
                                       "status": "done", "result": "ok", "owner_id": owner_id})
    return acct_id


def _orphan_rows_in_gap_tables(owner_id):
    """统计 5 张表里 owner_id 仍等于给定值的行数（应清零）。"""
    total = 0
    with db.owner_scope(None):
        for t in _GAP_TABLES:
            total += int(db.scalar(f"SELECT COUNT(*) FROM {t} WHERE owner_id = ?", (owner_id,)) or 0)
    return total


def test_purge_removes_all_previously_unmanaged_owned_tables(client):
    """purge 模式删除用户后，5 张此前漏管的表不留孤儿行，orphan_owners 也查不到。"""
    admin = _init(client)
    alice = _make_user(client, admin, "alice", "Alice@123")
    ta = client.post("/api/auth/login", json={"username": "alice", "password": "Alice@123"}).json()["token"]
    _seed_gap_tables(client, ta, alice["id"])
    # 先确认数据确实写进去了
    assert _orphan_rows_in_gap_tables(alice["id"]) == 5

    summary = auth.delete_user(alice["id"], mode="purge")
    assert summary["proxies"] == 1
    assert summary["gateway_model_rules"] == 1
    # 5 张表清零，且 orphan_owners 不再报这个 owner
    assert _orphan_rows_in_gap_tables(alice["id"]) == 0
    assert all(o["owner_id"] != alice["id"] for o in auth.orphan_owners())


def test_transfer_moves_all_previously_unmanaged_owned_tables(client):
    """transfer 模式把用户数据转给另一用户后，5 张表的 owner_id 跟随转移。"""
    admin = _init(client)
    alice = _make_user(client, admin, "alice", "Alice@123")
    bob = _make_user(client, admin, "bob", "Bob@123")
    ta = client.post("/api/auth/login", json={"username": "alice", "password": "Alice@123"}).json()["token"]
    _seed_gap_tables(client, ta, alice["id"])
    assert _orphan_rows_in_gap_tables(alice["id"]) == 5

    auth.delete_user(alice["id"], mode="transfer", to_user_id=bob["id"])
    # alice 的数据应整体归到 bob
    assert _orphan_rows_in_gap_tables(alice["id"]) == 0
    with db.owner_scope(None):
        for t in _GAP_TABLES:
            n = int(db.scalar(f"SELECT COUNT(*) FROM {t} WHERE owner_id = ?", (bob["id"],)) or 0)
            assert n == 1, f"{t} 转移后应有 1 行归 bob，实际 {n}"


def test_orphan_scan_detects_gap_tables(client):
    """orphan_owners 现在能扫描到 5 张此前漏管表里的孤儿数据。"""
    admin = _init(client)
    # 先建一个真实账号，供 qoder_rotations 的 account_id 外键参照
    r = client.post("/api/accounts", json={"platform": "doubao", "alias": "ref-acct", "credential_ref": "{}"},
                    headers=_hdr(admin))
    assert r.status_code == 200, r.text
    acct_id = r.json()["id"]
    # 直接造一个不存在的 owner_id 的孤儿行（绕过用户删除流程）
    with db.owner_scope(None):
        db.insert("proxies", {"label": "orphan", "url_ref": "r", "enabled": 1, "owner_id": 99999})
        db.insert("qoder_rotations", {"run_date": "2026-12-25", "device_key": "d", "account_id": acct_id,
                                       "status": "done", "result": "ok", "owner_id": 99999})
    orphans = auth.orphan_owners()
    owners = {o["owner_id"] for o in orphans}
    assert 99999 in owners
    entry = next(o for o in orphans if o["owner_id"] == 99999)
    assert entry["proxies"] == 1
    assert entry["qoder_rotations"] == 1
