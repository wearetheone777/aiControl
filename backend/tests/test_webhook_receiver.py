"""F98 参考接收端（tools/webhook_receiver.py）：验签、时间窗、重放、限流；aiControl 真发过去能收下。"""
import importlib.util
import json
import os
import threading
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest

from app.db import init_db, reset_data
from app.services import notifier, quota_card
from app.services import settings as st

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("webhook_receiver", ROOT / "tools" / "webhook_receiver.py")
wr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wr)

SECRET = "sign-secret"
NOW = 1_800_000_000.0


def signed(raw: bytes, *, secret: str = SECRET, timestamp=None, now: float = NOW) -> dict:
    stamp = str(int(now if timestamp is None else timestamp))
    return {"X-AIControl-Timestamp": stamp, "X-AIControl-Signature": wr.sign(secret, stamp, raw)}


@pytest.fixture()
def clean_db():
    init_db()
    reset_data()
    notifier._WEBHOOK_LAST.clear()
    yield
    notifier._WEBHOOK_LAST.clear()
    reset_data()


def test_valid_signature_accepted_then_replay_rejected():
    receiver = wr.Receiver(SECRET, clock=lambda: NOW)
    raw = json.dumps({"source": "aiControl", "event": "quota_card",
                      "card": {"type": "quota_card", "version": 1}}).encode("utf-8")
    headers = signed(raw)
    status, body, extra = receiver.handle(headers, raw, "1.2.3.4")
    assert (status, body, extra) == (200, {"ok": True, "event": "quota_card", "card_type": "quota_card"}, {})
    again = receiver.handle(headers, raw, "1.2.3.4")
    assert again[0] == 409 and again[1]["error"] == "replay"


def test_missing_wrong_signature_and_tampered_body_rejected():
    receiver = wr.Receiver(SECRET, clock=lambda: NOW)
    raw = b'{"event":"test"}'
    assert receiver.handle({}, raw)[1]["error"] == "missing_signature"
    assert receiver.handle({"X-AIControl-Timestamp": str(int(NOW))}, raw)[1]["error"] == "missing_signature"
    assert receiver.handle(signed(raw, secret="other"), raw)[1]["error"] == "bad_signature"
    headers = signed(raw)
    assert receiver.handle(headers, raw + b" ", "ip-2")[1]["error"] == "bad_signature"   # 改了一个字节
    assert receiver.handle({"X-AIControl-Timestamp": "abc", "X-AIControl-Signature": "sha256=x"}, raw)[1]["error"] \
        == "bad_timestamp"
    assert receiver.handle(headers, raw, "ip-3")[0] == 200


def test_timestamp_window_rejects_stale_and_future_packets():
    receiver = wr.Receiver(SECRET, window=300, clock=lambda: NOW)
    raw = b'{"event":"x"}'
    assert receiver.handle(signed(raw, timestamp=NOW - 301), raw, "a")[1]["error"] == "timestamp_out_of_window"
    assert receiver.handle(signed(raw, timestamp=NOW + 301), raw, "a")[1]["error"] == "timestamp_out_of_window"
    assert receiver.handle(signed(raw, timestamp=NOW - 300), raw, "a")[0] == 200    # 边界内收
    open_window = wr.Receiver(SECRET, window=0, clock=lambda: NOW)
    assert open_window.handle(signed(raw, timestamp=NOW - 99999), raw, "a")[0] == 200  # 0 = 不检查时间窗


def test_rate_limit_per_source_returns_429_with_retry_after():
    now = [NOW]
    receiver = wr.Receiver(SECRET, rate=2, rate_window=60, clock=lambda: now[0])

    def call(tag, source="1.2.3.4"):
        raw = json.dumps({"event": tag}).encode("utf-8")
        return receiver.handle(signed(raw, now=now[0]), raw, source)

    assert call("e1")[0] == 200 and call("e2")[0] == 200
    status, body, extra = call("e3")
    assert (status, body["error"], int(extra["Retry-After"])) == (429, "rate_limited", 60)
    assert call("other-ip", "5.6.7.8")[0] == 200          # 别的来源不受影响
    now[0] += 60
    assert call("e4")[0] == 200
    unlimited = wr.Receiver(SECRET, rate=0, clock=lambda: NOW)
    for i in range(3):
        raw = json.dumps({"event": f"u{i}"}).encode("utf-8")
        assert unlimited.handle(signed(raw, now=NOW), raw, "a")[0] == 200


def test_bad_json_and_oversized_body_rejected():
    receiver = wr.Receiver(SECRET, clock=lambda: NOW, max_bytes=48)
    for raw in (b"not json", b"[1,2]"):
        status, body, _ = receiver.handle(signed(raw), raw, "a")
        assert (status, body["error"]) == (400, "bad_json")
    big = json.dumps({"event": "x", "pad": "y" * 60}).encode("utf-8")
    assert receiver.handle(signed(big), big, "a")[0] == 413


def test_ai_control_signed_webhook_received_by_reference_server(clean_db, monkeypatch):
    """端到端：aiControl 的 WebhookChannel（配了签名密钥）真发到参考接收端并被验签收下。"""
    monkeypatch.setattr(notifier, "RETRY_DELAY", 0)
    server = wr.make_server("127.0.0.1", 0, wr.Receiver(SECRET))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        st.update({"webhook_url": f"http://127.0.0.1:{port}/hook", "webhook_secret": SECRET})
        out = notifier.channel("webhook").deliver(quota_card.message(), event="quota_card")
        assert out["status"] == "sent", out
        assert len(server.accepted) == 1
        payload = server.accepted[0]
        assert payload["source"] == "aiControl" and payload["event"] == "quota_card"
        assert payload["card"]["type"] == "quota_card" and payload["card"]["version"] == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
