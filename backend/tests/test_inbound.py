"""F98 入站回调：POST /api/inbound/event 只读、HMAC 验签、时间窗、重放、限流、不走面板令牌。"""
import json
import os
import time
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, main, security
from app.db import init_db, reset_data
from app.main import build_app
from app.services import inbound
from app.services import settings as st

SECRET = "inbound-secret"
DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


@pytest.fixture()
def client():
    init_db()
    with TestClient(main.app) as c:
        reset_data()
        inbound.reset_state()
        yield c
        inbound.reset_state()
    reset_data()


def signed_headers(raw: bytes, *, secret: str = SECRET, stamp: str | None = None) -> dict:
    stamp = str(int(time.time())) if stamp is None else stamp
    return {"Content-Type": "application/json", "X-AIControl-Timestamp": stamp,
            "X-AIControl-Signature": inbound.signature(secret, stamp, raw)}


def post_action(client, action: str, **kwargs):
    raw = json.dumps({"action": action}).encode("utf-8")
    return client.post("/api/inbound/event", content=raw, headers=signed_headers(raw, **kwargs))


def test_inbound_is_disabled_without_secret(client):
    r = post_action(client, "ping")
    assert r.status_code == 503 and r.json() == {"ok": False, "error": "inbound_disabled"}


def test_signed_ping_and_quota_card_are_read_only(client):
    st.update({"inbound_secret": SECRET})
    r = post_action(client, "ping")
    assert r.status_code == 200
    out = r.json()
    assert out["ok"] is True and out["action"] == "ping" and out["data"]["pong"] is True
    assert out["data"]["time"]

    r = post_action(client, "quota_card")
    assert r.status_code == 200
    out = r.json()
    assert out["ok"] and out["action"] == "quota_card"
    card = out["data"]["card"]
    assert (card["type"], card["version"], card["total"]["accounts"]) == ("quota_card", 1, 0)
    assert {"generated_at", "window_days", "platforms", "total"} <= set(card)
    # 与面板上预览的配额卡同一口径
    preview = client.get("/api/notify/quota-card").json()["data"]["card"]
    keys = ("type", "version", "window_days", "total", "platforms")
    assert {k: card[k] for k in keys} == {k: preview[k] for k in keys}
    # 只读白名单：别的动作（改数据的一律没有）400 并列出允许的动作
    r = post_action(client, "checkin")
    assert r.status_code == 400
    assert r.json() == {"ok": False, "error": "unknown_action", "actions": ["ping", "quota_card"]}


def test_signature_time_window_replay_and_size(client):
    st.update({"inbound_secret": SECRET})
    body = b'{"action": "ping"}'
    # 缺签名头
    r = client.post("/api/inbound/event", content=body, headers={"Content-Type": "application/json"})
    assert r.status_code == 401 and r.json()["error"] == "missing_signature"
    # 错密钥
    assert client.post("/api/inbound/event", content=body,
                       headers=signed_headers(body, secret="wrong")).json()["error"] == "bad_signature"
    # 改一个字节
    h = signed_headers(body)
    assert client.post("/api/inbound/event", content=body + b" ", headers=h).json()["error"] == "bad_signature"
    # 时间窗外（太旧 / 来自未来）
    now = time.time()
    assert post_action(client, "ping", stamp=str(int(now - 400))).json()["error"] == "timestamp_out_of_window"
    assert post_action(client, "ping", stamp=str(int(now + 400))).json()["error"] == "timestamp_out_of_window"
    # 时间戳不是 10 位 Unix 秒
    assert post_action(client, "ping", stamp="12345").json()["error"] == "bad_timestamp"
    # 重放：同一个签名第一次 200、第二次 409
    h = signed_headers(body)
    assert client.post("/api/inbound/event", content=body, headers=h).status_code == 200
    again = client.post("/api/inbound/event", content=body, headers=h)
    assert again.status_code == 409 and again.json()["error"] == "replay"
    # 坏 JSON
    raw = b"not json"
    r = client.post("/api/inbound/event", content=raw, headers=signed_headers(raw))
    assert r.status_code == 400 and r.json()["error"] == "bad_json"
    # 过大
    big = b"x" * (inbound.MAX_BYTES + 1)
    assert client.post("/api/inbound/event", content=big, headers=signed_headers(big)).status_code == 413


def test_rate_limit_per_source(client):
    st.update({"inbound_secret": SECRET})
    codes = []
    for i in range(inbound.RATE_LIMIT + 1):
        raw = json.dumps({"action": "ping", "n": i}).encode("utf-8")
        r = client.post("/api/inbound/event", content=raw, headers=signed_headers(raw))
        codes.append(r.status_code)
        if r.status_code == 429:
            assert r.json()["error"] == "rate_limited" and int(r.headers["Retry-After"]) >= 1
    assert codes[:inbound.RATE_LIMIT] == [200] * inbound.RATE_LIMIT
    assert codes[-1] == 429 and len(codes) == inbound.RATE_LIMIT + 1


def test_inbound_bypasses_panel_token_but_other_api_does_not(client, monkeypatch):
    st.update({"inbound_secret": SECRET})
    monkeypatch.setattr(config, "API_TOKEN", "s3cret")
    with TestClient(build_app()) as c:
        assert c.get("/api/accounts").status_code == 401                  # 面板接口仍要 X-AIC-Token
        assert post_action(c, "ping").status_code == 200                  # 入站回调不要，只看签名
        r = c.post("/api/inbound/event", content=b'{"action":"ping"}', headers={"Content-Type": "application/json"})
        assert r.status_code == 401 and r.json().get("error") == "missing_signature"   # 不是令牌中间件的 401


def test_secret_is_encrypted_masked_and_validated(client):
    with pytest.raises(ValueError):
        st.update({"inbound_secret": "bad secret"})
    r = client.put("/api/notify/config", json={"inbound_secret": SECRET})
    assert r.status_code == 200
    assert r.json()["inbound_secret_set"] is True and SECRET not in r.text
    assert SECRET not in (db.scalar("SELECT value FROM settings WHERE key = 'inbound_secret'") or "")
    assert SECRET not in json.dumps(client.get("/api/notify/config").json())
    r = client.put("/api/notify/config", json={"inbound_secret": ""})
    assert r.json()["inbound_secret_set"] is False
    assert post_action(client, "ping").status_code == 503


def test_multi_user_admin_only_secret_and_inbound_needs_no_session(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(config, "SECRET_KEY_PATH", tmp_path / "data" / ".secret.key")
    security._fernet.cache_clear()
    init_db()
    reset_data()
    inbound.reset_state()
    try:
        with TestClient(build_app()) as c:
            c.post("/api/auth/init", json={"username": "admin", "password": "Admin@123"})
            token = c.post("/api/auth/login", json={"username": "admin", "password": "Admin@123"}).json()["token"]
            admin = {"Authorization": "Bearer " + token}
            r = c.put("/api/notify/config", headers=admin, json={"inbound_secret": SECRET})
            assert r.status_code == 200 and r.json()["inbound_secret_set"] is True
            r = c.post("/api/admin/users", headers=admin,
                       json={"username": "alice", "password": "Alice@123", "role": "user"})
            assert r.status_code == 200
            alice_token = c.post("/api/auth/login", json={"username": "alice", "password": "Alice@123"}).json()["token"]
            alice = {"Authorization": "Bearer " + alice_token}
            r = c.put("/api/notify/config", headers=alice, json={"inbound_secret": "alice-secret"})
            assert r.status_code == 200
            with db.owner_scope(None):
                assert st.get("inbound_secret") == SECRET          # 普通用户改不到整台设备的入站密钥
            # 多用户模式：没有会话令牌也能带签名调用（签名就是鉴权）；别的接口没会话仍 401
            assert post_action(c, "ping").status_code == 200
            assert c.get("/api/accounts").status_code == 401
            assert post_action(c, "quota_card").json()["data"]["card"]["total"]["accounts"] == 0
    finally:
        reset_data()
        security._fernet.cache_clear()


def test_panel_shows_inbound_card_only_to_admins():
    """入站密钥是整台设备的设置：多用户下普通用户看不到这个区块（单用户模式 canUseAdminApi() 恒为真）。"""
    src = (DIST / "js" / "pages" / "settings.js").read_text(encoding="utf-8")
    assert "${canUseAdminApi() ? inboundCard(cfg) : ''}" in src
    assert "key: 'inbound_secret'" in src
