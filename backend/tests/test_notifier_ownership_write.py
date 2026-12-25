"""系统级通知归属矩阵：每个发通知入口在多用户下该写到谁名下（先红后绿）。

三类场景分别锁：
  1. 有明确接收用户（带 account_id）—— 落账号 owner，与当前作用域无关；
  2. 系统级广播（无账号）—— 有作用域落操作者，无作用域按用户扇出；
  3. 一条消息混多个账号（过期预警）—— 按账号 owner 拆成多条。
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
from app.services import notifier


class FakeChannel(notifier.Channel):
    """恒成功的渠道：只记发送次数，不走网络。"""
    key, name, icon = "webhook", "假渠道", "bell"

    def __init__(self):
        self.sent = []

    def configured(self):
        return True

    def send(self, msg, transport=None):
        self.sent.append(msg)
        return "已发送"


class BoomChannel(FakeChannel):
    def send(self, msg, transport=None):
        raise notifier.SendError("HTTP 502：bad gateway")


@pytest.fixture(autouse=True)
def _force_multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    monkeypatch.setattr(notifier.device, "notify", lambda *a, **k: None)


@pytest.fixture()
def fake(monkeypatch):
    channel = FakeChannel()
    monkeypatch.setattr(notifier, "CHANNELS", (channel,))
    return channel


@pytest.fixture()
def client():
    from app.services import auth
    auth._failed.clear()
    auth._locked.clear()
    init_db()
    with TestClient(build_app()) as c:
        reset_data()
        yield c


def _hdr(token):
    return {"Authorization": "Bearer " + token}


def _me_id(c, token):
    return c.get("/api/auth/me", headers=_hdr(token)).json()["id"]


def _world(c):
    """admin + alice + bob，各有一个自己的账号。"""
    admin = c.post("/api/auth/init", json={"username": "admin", "password": "Admin@123"}).json()
    admin_token = admin["token"]

    def add_user(name):
        r = c.post("/api/admin/users", json={"username": name, "password": "y" * 10, "role": "user"},
                   headers=_hdr(admin_token))
        assert r.status_code == 200, r.text
        token = c.post("/api/auth/login", json={"username": name, "password": "y" * 10}).json()["token"]
        return _me_id(c, token), token

    alice_id, ta = add_user("alice")
    bob_id, tb = add_user("bob")

    def add_account(token, alias):
        r = c.post("/api/accounts", json={"platform": "doubao", "alias": alias,
                                         "credential_ref": json.dumps({"points": 100, "mock": True})},
                   headers=_hdr(token))
        assert r.status_code == 200, r.text
        return r.json()["id"]

    return {"admin_id": _me_id(c, admin_token), "admin_token": admin_token,
            "alice_id": alice_id, "ta": ta, "bob_id": bob_id, "tb": tb,
            "alice_acc": add_account(ta, "alice-acc"), "bob_acc": add_account(tb, "bob-acc")}


def _rows():
    with db.owner_scope(None):
        return [dict(r) for r in db.all(
            "SELECT id, owner_id, event, status, payload, retry_at FROM notifications ORDER BY id")]


# ---------------------------------------------------------------- 1. 有明确接收用户
def test_background_account_alert_lands_on_account_owner(client, fake):
    """凭据巡视这类后台作业没有作用域，但消息讲的是 alice 的账号 —— 要落 alice。"""
    w = _world(client)
    notifier.emit("cred_patrol_failed", notifier.message("续期失败：alice-acc", ["一行"], "critical"),
                  account_id=w["alice_acc"], dedup_key="patrol-1")
    rows = _rows()
    assert [r["owner_id"] for r in rows] == [w["alice_id"]], rows
    assert rows[0]["status"] == "sent"


def test_admin_triggered_alert_about_other_users_account_goes_to_account_owner(client, fake):
    """管理员在面板触发、目标是 alice 的账号：归 alice，不能塞到管理员名下。"""
    w = _world(client)
    with db.owner_scope(None, write_owner=w["admin_id"]):
        notifier.failed_event({"id": w["alice_acc"], "alias": "alice-acc", "platform": "doubao"},
                              [("签到", "失败")])
    assert [r["owner_id"] for r in _rows()] == [w["alice_id"]]


def test_task_scope_alert_stays_with_task_owner(client, fake):
    """任务线程本来就在自己的作用域里：账号 owner 与作用域一致，不能被改动。"""
    w = _world(client)
    with db.owner_scope(w["alice_id"]):
        notifier.failed_event({"id": w["alice_acc"], "alias": "alice-acc", "platform": "doubao"},
                              [("签到", "失败")])
    assert [r["owner_id"] for r in _rows()] == [w["alice_id"]]


# ---------------------------------------------------------------- 2. 系统级广播
def test_system_broadcast_without_scope_fans_out_per_user(client, fake):
    """后台线程里的系统广播：每个用户各一行（各用各的渠道），不再是一条谁都看不见的 0。"""
    w = _world(client)
    notifier.emit("quota_card", notifier.message("配额卡", ["一行"], "info"),
                  dedup_key="card-1", always=True)
    rows = _rows()
    assert sorted(r["owner_id"] for r in rows) == sorted([w["admin_id"], w["alice_id"], w["bob_id"]])
    assert all(r["owner_id"] != 0 for r in rows)
    assert len(fake.sent) == 3


def test_admin_broadcast_stays_with_operator(client, fake):
    """管理员点「推送配额卡」：这是他自己的操作，只归他，不往所有用户渠道里灌。"""
    w = _world(client)
    with db.owner_scope(None, write_owner=w["admin_id"]):
        notifier.emit("quota_card", notifier.message("配额卡", ["一行"], "info"),
                      dedup_key="card-2", always=True)
    assert [r["owner_id"] for r in _rows()] == [w["admin_id"]]
    assert len(fake.sent) == 1


# ---------------------------------------------------------------- 3. 混了多个账号的一条消息
def test_expire_warning_splits_per_account_owner(client, fake):
    """过期预警一条消息里混了两个人的账号：按 owner 拆开，谁的通知里只出现自己的账号。"""
    w = _world(client)
    targets = [{"alias": "alice-acc", "platform": "豆包", "points": 10, "expire_at": "2026-12-30",
                "days_left": 2, "estimated": False, "account_id": w["alice_acc"]},
               {"alias": "bob-acc", "platform": "豆包", "points": 20, "expire_at": "2026-12-30",
                "days_left": 2, "estimated": False, "account_id": w["bob_acc"]}]
    with db.owner_scope(None, write_owner=w["admin_id"]):
        notifier.emit("expire_critical", notifier.expire_message(targets, "critical"), dedup_key="")
    rows = _rows()
    assert sorted(r["owner_id"] for r in rows) == sorted([w["alice_id"], w["bob_id"]])
    by_owner = {r["owner_id"]: r["payload"] for r in rows}
    assert "alice-acc" in by_owner[w["alice_id"]] and "bob-acc" not in by_owner[w["alice_id"]]
    assert "bob-acc" in by_owner[w["bob_id"]] and "alice-acc" not in by_owner[w["bob_id"]]


# ---------------------------------------------------------------- 4. single 模式不变
def test_single_mode_broadcast_still_writes_owner_zero(client, fake, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "single")
    notifier.emit("quota_card", notifier.message("配额卡", ["一行"], "info"),
                  dedup_key="card-3", always=True)
    rows = _rows()
    assert [r["owner_id"] for r in rows] == [0]
    assert len(fake.sent) == 1
