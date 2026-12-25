"""通知归属隔离：普通用户读得到自己的、读不到别人的；后台重试不改已有行的归属。"""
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
from app.db import init_db, reset_data
from app.main import build_app
from app.services import notifier


class FakeChannel(notifier.Channel):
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

    return {"admin_token": admin_token, "alice_id": alice_id, "ta": ta, "bob_id": bob_id, "tb": tb,
            "alice_acc": add_account(ta, "alice-acc"), "bob_acc": add_account(tb, "bob-acc")}


def _rows():
    with db.owner_scope(None):
        return [dict(r) for r in db.all(
            "SELECT id, owner_id, event, status, payload, retry_at FROM notifications ORDER BY id")]


def test_user_reads_own_notification_but_not_another_users(client, monkeypatch):
    monkeypatch.setattr(notifier, "CHANNELS", (FakeChannel(),))
    w = _world(client)
    notifier.emit("checkin_failed", notifier.message("签到没成功", ["bob 的账号"], "warn"),
                  account_id=w["bob_acc"], dedup_key="iso-1")

    alice = client.get("/api/notify", headers=_hdr(w["ta"])).json()
    bob = client.get("/api/notify", headers=_hdr(w["tb"])).json()
    admin = client.get("/api/notify", headers=_hdr(w["admin_token"])).json()
    assert alice == []
    assert [n["title"] for n in bob] == ["签到没成功"]
    assert [n["title"] for n in admin] == ["签到没成功"]          # 管理员读全部（含别人的）


def test_retry_keeps_row_owner(client, monkeypatch):
    """后台重发只改状态与重试计数，已有行的 owner 不能被改成 0 或操作者。"""
    w = _world(client)
    monkeypatch.setattr(notifier, "CHANNELS", (BoomChannel(),))
    notifier.emit("checkin_failed", notifier.message("签到没成功", ["alice 的账号"], "warn"),
                  account_id=w["alice_acc"], dedup_key="retry-1")
    before = _rows()
    assert before[0]["status"] == "failed" and before[0]["retry_at"]
    assert before[0]["owner_id"] == w["alice_id"]

    monkeypatch.setattr(notifier, "CHANNELS", (FakeChannel(),))
    out = notifier.retry_due(now=config.now() + timedelta(minutes=10))
    assert out["sent"] == 1

    after = _rows()
    assert after[0]["owner_id"] == w["alice_id"]
    assert after[0]["status"] == "sent"
    assert client.get("/api/notify", headers=_hdr(w["tb"])).json() == []
    assert [n["title"] for n in client.get("/api/notify", headers=_hdr(w["ta"])).json()] == ["签到没成功"]


def test_system_row_retry_stays_system(client, monkeypatch):
    """历史 owner=0 的系统行：重发也不改归属（不会突然变成某个用户的通知）。"""
    w = _world(client)
    with db.owner_scope(None):
        db.execute(
            "INSERT INTO notifications (channel, level, title, payload, status, event, dedup_key, retry_at, owner_id) "
            "VALUES ('webhook', 'warn', '历史系统行', '历史系统行', 'failed', 'checkin_failed', 'legacy', ?, 0)",
            ((config.now() - timedelta(minutes=1)).isoformat(timespec="microseconds"),))
    monkeypatch.setattr(notifier, "CHANNELS", (FakeChannel(),))
    out = notifier.retry_due(now=config.now() + timedelta(minutes=10))
    assert out["sent"] == 1
    rows = _rows()
    assert rows[0]["owner_id"] == 0
    assert client.get("/api/notify", headers=_hdr(w["ta"])).json() == []
