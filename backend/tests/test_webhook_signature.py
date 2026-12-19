"""F98：自定义 Webhook 的可选 HMAC 签名、原始字节验签与秘密脱敏。"""
import hashlib
import hmac
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from helpers import Fake

from app import db
from app.db import init_db, reset_data
from app.services import notifier
from app.services import settings as st

MSG = notifier.message("标题", ["第一行", "第二行"], "warn")
URL = "https://example.test/hook"


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    init_db()
    reset_data()
    monkeypatch.setattr(notifier, "RETRY_DELAY", 0)
    yield
    reset_data()


@pytest.fixture()
def wire(monkeypatch):
    def setup(route):
        fake = Fake({("POST", "/hook"): route})
        monkeypatch.setattr(notifier, "TRANSPORT", httpx.MockTransport(fake))
        return fake
    return setup


def test_signed_webhook_sends_raw_json_and_verifiable_hmac(wire):
    fake = wire([(200, {"ok": True})])
    st.update({"webhook_url": URL, "webhook_token": "bearer-1", "webhook_secret": "sign-secret"})
    out = notifier.channel("webhook").deliver(MSG, event="checkin_failed")
    assert (out["status"], out["message"]) == ("sent", "Webhook 已调用")
    headers = fake.headers()
    sent = fake.requests[0][4]
    raw = sent if isinstance(sent, bytes) else sent.encode("utf-8")
    stamp = headers["x-aicontrol-timestamp"]
    expected = hmac.new(b"sign-secret", stamp.encode("ascii") + b"." + raw, hashlib.sha256).hexdigest()
    assert headers["x-aicontrol-signature"] == f"sha256={expected}"
    assert headers["authorization"] == "Bearer bearer-1" and headers["content-type"] == "application/json"
    assert str(int(stamp)).isdigit() and len(stamp) == 10
    payload = json.loads(raw)
    assert payload["source"] == "aiControl" and payload["event"] == "checkin_failed"
    assert payload["title"] == "标题" and payload["lines"] == ["第一行", "第二行"]
    # 签名覆盖的正是线上发出的字节（键排序、UTF-8、无多余空格）
    assert raw.decode("utf-8") == json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def test_unsigned_webhook_keeps_old_contract(wire):
    fake = wire([(200, "")])
    st.update({"webhook_url": URL})
    assert notifier.channel("webhook").deliver(MSG, event="test")["status"] == "sent"
    assert "x-aicontrol-signature" not in fake.headers() and "x-aicontrol-timestamp" not in fake.headers()
    assert json.loads(fake.requests[0][4])["event"] == "test"


def test_webhook_secret_is_encrypted_masked_and_validated():
    with pytest.raises(ValueError):
        st.update({"webhook_secret": "bad secret"})
    st.update({"webhook_url": URL, "webhook_secret": "sign-secret"})
    channel = notifier.channel("webhook").public()
    field = next(item for item in channel["fields"] if item["key"] == "webhook_secret")
    assert field["secret"] is True and field["set"] is True and "value" not in field
    assert "sign-secret" not in json.dumps(channel, ensure_ascii=False)
    assert "sign-secret" not in db.scalar("SELECT value FROM settings WHERE key = 'webhook_secret'")
    st.update({"webhook_secret": ""})
    assert next(item for item in notifier.channel("webhook").public()["fields"]
                if item["key"] == "webhook_secret")["set"] is False
