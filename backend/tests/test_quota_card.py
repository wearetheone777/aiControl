"""F98 配额卡：结构、文字版、GET 预览 / POST 推送、Webhook 的 card 字段（含签名覆盖整份字节）。"""
import hashlib
import hmac
import json
import os
from datetime import datetime, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from helpers import Fake
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import notifier, quota_card
from app.services import settings as st

CRED = {"token": "t-quota"}
EMPTY_TOTAL = {"accounts": 0, "active": 0, "balance": 0, "unknown": 0,
               "gained": 0, "spent": 0, "expiring": 0, "expiring_7d": 0}


@pytest.fixture()
def client(monkeypatch):
    init_db()
    with TestClient(app) as c:
        reset_data()
        monkeypatch.setattr(notifier, "RETRY_DELAY", 0)
        notifier._WEBHOOK_LAST.clear()
        yield c
        notifier._WEBHOOK_LAST.clear()
        reset_data()


def add(platform, alias):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": "active", "created_at": db.now(),
                                  "credential_ref": security.encrypt(json.dumps(CRED))})


def snap(account_id, offset, balance):
    day = (config.today() - timedelta(days=offset)).isoformat()
    return db.insert("balance_snapshots", {"account_id": account_id, "day": day, "balance": balance,
                                           "source": "reported", "ts": db.now()})


def expiry(account_id, points, offset):
    day = (config.today() - timedelta(days=offset)).isoformat()
    return db.insert("point_expiries", {"account_id": account_id, "points": points, "expire_at": day,
                                        "notified_flags": "{}", "status": "pending", "source": "reported"})


def wire(monkeypatch, route):
    fake = Fake({("POST", "/hook"): route})
    monkeypatch.setattr(notifier, "TRANSPORT", httpx.MockTransport(fake))
    return fake


def test_empty_card_structure_and_text(client):
    card = quota_card.build()
    assert (card["type"], card["version"], card["window_days"]) == ("quota_card", 1, 30)
    assert card["platforms"] == [] and card["total"] == EMPTY_TOTAL
    assert 0 <= (config.now() - datetime.fromisoformat(card["generated_at"])).total_seconds() < 60
    assert quota_card.lines(card) == ["共 0 个账号（0 个启用）· 已知余额 0 分", "还没有可统计的账号"]


def test_card_mirrors_credit_by_platform(client):
    a1, a2, b1 = add("trae", "小A"), add("trae", "小B"), add("workbuddy", "W1")
    db.update("accounts", a2, {"status": "disabled"})
    snap(a1, 3, 100)
    snap(a1, 0, 160)                 # 取最近一天的快照
    snap(b1, 1, 400)
    expiry(a1, 60, -5)
    expiry(b1, 300, -50)             # 50 天后才到期，不在 30 天窗口里

    card = quota_card.build()
    wb, trae = card["platforms"]     # 与 /api/credits/by-platform 同口径：按余额从多到少
    assert card["total"] == {"accounts": 3, "active": 2, "balance": 560, "unknown": 1,
                             "gained": 0, "spent": 0, "expiring": 60, "expiring_7d": 60}
    assert (trae["key"], trae["accounts"], trae["active"], trae["balance"], trae["unknown"]) == ("trae", 2, 1, 160, 1)
    assert (trae["expiring"], trae["expiring_7d"], wb["next_expire"]) == (60, 60, None)
    assert card["window_days"] == 30
    lines = quota_card.lines(card)
    assert lines[0].startswith("共 3 个账号（2 个启用）· 已知余额 560 分 · 1 个账号暂无余额")
    assert any("30 天内将过期 60 分" in line for line in lines[1:])
    assert quota_card.build(days=7)["window_days"] == 7


def test_get_previews_without_sending(client):
    add("trae", "小A")
    r = client.get("/api/notify/quota-card")
    assert r.status_code == 200
    out = r.json()
    assert (out["ok"], out["message"]) == (True, "配额卡预览")
    data = out["data"]
    assert data["card"]["type"] == "quota_card" and data["card"]["total"]["accounts"] == 1
    assert data["title"] == "配额卡" and data["lines"] and "channels" not in data
    assert db.one("SELECT COUNT(*) AS n FROM notifications")["n"] == 0


def test_post_without_channels_says_not_configured(client):
    r = client.post("/api/notify/quota-card")
    out = r.json()
    assert (out["ok"], out["message"]) == (False, "没有配置通知渠道")
    row = db.one("SELECT * FROM notifications ORDER BY id DESC LIMIT 1")
    assert (row["event"], row["status"], row["channel"]) == ("quota_card", "skipped", "none")


def test_push_to_signed_webhook_carries_card_and_signature_covers_bytes(client, monkeypatch):
    fake = wire(monkeypatch, [(200, "")])
    st.update({"webhook_url": "https://example.test/hook", "webhook_secret": "sign-secret"})
    a = add("trae", "小A")
    snap(a, 0, 160)

    out = client.post("/api/notify/quota-card").json()
    assert (out["ok"], out["message"]) == (True, "配额卡已推送")
    assert out["data"]["channels"]["webhook"]["status"] == "sent"
    assert out["data"]["card"]["total"]["balance"] == 160
    assert len(fake.requests) == 1
    headers = fake.headers()
    raw = fake.requests[0][4]
    raw = raw if isinstance(raw, bytes) else raw.encode("utf-8")
    stamp = headers["x-aicontrol-timestamp"]
    expected = hmac.new(b"sign-secret", stamp.encode("ascii") + b"." + raw, hashlib.sha256).hexdigest()
    assert headers["x-aicontrol-signature"] == f"sha256={expected}"
    payload = json.loads(raw)
    assert payload["event"] == "quota_card" and payload["title"] == "配额卡"
    assert payload["card"]["type"] == "quota_card" and payload["card"]["version"] == 1
    assert payload["card"]["total"]["balance"] == 160 and payload["card"]["platforms"][0]["key"] == "trae"
    assert payload["card"]["generated_at"] == out["data"]["card"]["generated_at"]
    row = db.one("SELECT * FROM notifications ORDER BY id DESC LIMIT 1")
    assert (row["event"], row["status"], row["channel"]) == ("quota_card", "sent", "webhook")
    # 配额卡不是告警：通知记录的「只看告警」筛选里不出现
    assert all(n["event"] != "quota_card" for n in client.get("/api/notify?event=alerts").json())
    assert any(n["event"] == "quota_card" for n in client.get("/api/notify?event=quota_card").json())


def test_plain_webhook_payload_has_no_card_key(client, monkeypatch):
    """没带配额卡的通知，Webhook 的 JSON 形状保持原样（不多出 card 键）。"""
    fake = wire(monkeypatch, [(200, "")])
    st.update({"webhook_url": "https://example.test/hook", "webhook_secret": "sign-secret"})
    out = notifier.channel("webhook").deliver(notifier.message("标题", ["一行"], "warn"), event="checkin_failed")
    assert out["status"] == "sent"
    payload = json.loads(fake.requests[0][4])
    assert "card" not in payload and set(payload) == {"source", "event", "level", "title", "text", "lines", "time"}


def test_quota_card_push_does_not_fire_device_notification(client, monkeypatch):
    """配额卡是主动推送，不是告警：不额外弹安卓系统通知（和日报一样）。"""
    calls = []
    monkeypatch.setattr(notifier.device, "notify", lambda *a, **k: calls.append(a))
    quota_card.push()
    assert calls == []
    notifier.emit("checkin_failed", notifier.message("签到没成功", ["原因"], "warn"), dedup_key="x-failed")
    assert len(calls) == 1
