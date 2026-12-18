"""F24：通知瞬时失败的 5 分钟异步重试（自动重发、次数封顶、成功转 sent、配置错误不排）。"""
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

from datetime import timedelta

import httpx
import pytest
from helpers import Fake
from app import config, db
from app.db import init_db, reset_data
from app.services import notifier, settings as st

MSG = notifier.message("标题", ["一行内容"], "warn")


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


@pytest.fixture()
def hook(monkeypatch):
    """配好 Webhook 渠道，回放脚本可改；RETRY_DELAY 归零免得测试真睡一秒。"""
    monkeypatch.setattr(notifier, "RETRY_DELAY", 0)
    st.update({"webhook_url": "https://hooks.example.com/aic"})
    ch = notifier.channel("webhook")

    def setup(codes):
        fake = Fake({("POST", "/aic"): codes})
        monkeypatch.setattr(notifier, "TRANSPORT", httpx.MockTransport(fake))
        return fake

    return setup


def row():
    return db.one("SELECT * FROM notifications ORDER BY id DESC LIMIT 1")


def later(minutes=6):
    return config.now() + timedelta(minutes=minutes)


def calls(fake):
    return len(fake.requests)


def test_transient_failure_schedules_retry(hook):
    hook([(500, "boom")])
    out = notifier.channel("webhook").deliver(MSG, event="test")
    assert out["status"] == "failed" and out.get("retry_scheduled") is True
    r = row()
    assert r["status"] == "failed" and r["retry_count"] == 0
    target = (config.now() + timedelta(seconds=notifier.ASYNC_RETRY_SECONDS)).isoformat(timespec="minutes")
    assert r["retry_at"] and r["retry_at"][:16] == target


def test_permanent_failure_not_scheduled(hook):
    hook([(401, {"msg": "unauthorized"})])
    out = notifier.channel("webhook").deliver(MSG, event="test")
    assert out["status"] == "failed" and not out.get("retry_scheduled")
    assert row()["retry_at"] is None


def test_retry_due_success_turns_sent(hook):
    fake = hook([(500, "boom"), (500, "boom"), (200, {"ok": True})])   # 首发+同步重试失败，异步重发成功
    notifier.channel("webhook").deliver(MSG, event="test")
    assert calls(fake) == 2
    out = notifier.retry_due(now=later())
    assert out == {"checked": 1, "sent": 1, "failed": 0, "done": 0}
    r = row()
    assert r["status"] == "sent" and r["retry_at"] is None and r["retry_count"] == 1
    assert calls(fake) == 3


def test_retry_reschedules_then_exhausts(hook):
    hook([(500, "boom")])                                   # 永远失败
    notifier.channel("webhook").deliver(MSG, event="test")
    first = row()["retry_at"]
    for i in range(notifier.ASYNC_RETRY_MAX):
        out = notifier.retry_due(now=later(minutes=6 + 6 * i))
        assert out["checked"] == 1 and out["failed"] == 1
        r = row()
        assert r["status"] == "failed" and r["retry_count"] == i + 1
        if i + 1 < notifier.ASYNC_RETRY_MAX:
            assert r["retry_at"] and r["retry_at"] > first   # 还失败就再排下一次
        else:
            assert r["retry_at"] is None                      # 次数用尽，不再排（deliver 里判过顶）
    out = notifier.retry_due(now=later(minutes=60))
    assert out["checked"] == 0


def test_retry_skips_future_and_other_statuses(hook):
    db.insert("notifications", {"channel": "webhook", "title": "没排队", "status": "failed",
                                "error": "x", "sent_at": db.now()})
    db.insert("notifications", {"channel": "webhook", "title": "未到点", "status": "failed", "error": "x",
                                "sent_at": db.now(), "retry_at": later(60).isoformat(timespec="microseconds")})
    db.insert("notifications", {"channel": "webhook", "title": "已发出", "status": "sent", "error": "",
                                "sent_at": db.now(), "retry_at": later(-60).isoformat(timespec="microseconds")})
    out = notifier.retry_due()
    assert out["checked"] == 0


def test_manual_resend_clears_schedule(hook):
    hook([(500, "boom"), (500, "boom"), (200, {"ok": True})])
    notifier.channel("webhook").deliver(MSG, event="test")
    r = row()
    assert r["retry_at"] is not None
    out = notifier.resend_failed(r["id"])
    assert out["ok"] is True
    after = row()
    assert after["status"] == "sent" and after["retry_at"] is None


def test_skipped_unaffected():
    out = notifier.channel("bark").deliver(MSG, event="test")     # 没配置
    assert out["status"] == "skipped"
    assert row()["retry_at"] is None


def test_schedule_job_enabled_and_shortcircuits():
    from app.services import task_service as ts
    ts.Scheduler._notify_retry_job()     # 没有到点行：安静跑过，不炸
