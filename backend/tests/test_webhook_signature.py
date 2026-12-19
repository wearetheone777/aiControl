"""F98：自定义 Webhook 的可选 HMAC 签名、原始字节验签与秘密脱敏。"""
import hashlib
import hmac
import json
import os
from datetime import datetime

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from helpers import Fake

from app import config, db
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
    notifier._WEBHOOK_LAST.clear()
    yield
    reset_data()
    notifier._WEBHOOK_LAST.clear()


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
    assert URL in notifier._WEBHOOK_LAST             # 即使当前不限流，也给之后的限流配置留下发送时刻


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


def test_webhook_min_interval_schedules_exact_retry_without_dropping(wire):
    fake = wire([(200, ""), (200, "")])
    st.update({"webhook_url": URL, "webhook_min_interval": 60})
    assert notifier.channel("webhook").deliver(MSG, event="first")["status"] == "sent"
    out = notifier.channel("webhook").deliver(MSG, event="second")
    assert out["status"] == "failed" and out["retry_scheduled"] is True
    assert "发送间隔限制" in out["message"]
    assert len(fake.requests) == 1
    row = db.one("SELECT * FROM notifications ORDER BY id DESC LIMIT 1")
    delay = (datetime.fromisoformat(row["retry_at"]) - config.now()).total_seconds()
    assert 58 <= delay <= 60

    notifier._WEBHOOK_LAST[URL] -= 61
    assert notifier.channel("webhook").deliver(MSG, event="third")["status"] == "sent"
    assert len(fake.requests) == 2


def test_failed_webhook_send_does_not_consume_rate_limit_window(wire):
    fake = wire([(500, "busy"), (500, "busy"), (200, "")])
    st.update({"webhook_url": URL, "webhook_min_interval": 60})
    first = notifier.channel("webhook").deliver(MSG, event="first")
    assert first["status"] == "failed" and first["retry_scheduled"] is True
    assert URL not in notifier._WEBHOOK_LAST
    second = notifier.channel("webhook").deliver(MSG, event="second")
    assert second["status"] == "sent" and len(fake.requests) == 3


def test_webhook_interval_is_validated_and_public_as_number():
    for bad in (-1, 3601, "60", True):
        with pytest.raises(ValueError):
            st.update({"webhook_min_interval": bad})
    st.update({"webhook_min_interval": 15})
    field = next(item for item in notifier.channel("webhook").public()["fields"]
                 if item["key"] == "webhook_min_interval")
    assert field["type"] == "number" and field["value"] == 15 and field["secret"] is False
