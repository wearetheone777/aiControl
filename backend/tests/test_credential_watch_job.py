"""凭据到期前瞻周期巡检（credential_watch 常驻作业）：每日注册、默认只读不续期、通知带 dedup_key、失败不炸调度。"""
import base64
import json
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from helpers import Fake
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import channel_service, credential_service, notifier
from app.services import credential_watch as cw
from app.services import settings as st
from app.services import task_service as ts


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.delenv("AICTRL_CREDENTIAL_WATCH_AUTO_RENEW", raising=False)
    monkeypatch.delenv("AICTRL_CREDENTIAL_WATCH_CRON", raising=False)
    init_db()
    reset_data()
    yield
    reset_data()


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def jwt(payload: dict) -> str:
    seg = base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).decode("ascii").rstrip("=")
    return f"eyJhbGciOiJub25lIn0.{seg}.c2ln"


def add(alias="甲", platform="loomy", cred=None, status="active"):
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": status,
        "credential_ref": security.encrypt(json.dumps(cred or {}, ensure_ascii=False)),
        "created_at": db.now()})


def expired_cred():
    return {"token": "opaque-token", "expiresAt": int((config.now() - timedelta(hours=2)).timestamp())}


def renewable_expiring_cred():
    return {"token": jwt({"exp": int((config.now() + timedelta(hours=2)).timestamp())}),
            "refresh_token": jwt({"exp": int((config.now() + timedelta(days=10)).timestamp())})}


def test_credential_watch_job_is_registered_daily_before_morning_checkin(client):
    ts.scheduler.reload()
    job = ts.scheduler.sched.get_job("credential_watch")
    assert job is not None
    nxt = job.trigger.get_next_fire_time(None, datetime(2026, 12, 26, 0, 0, tzinfo=ZoneInfo(config.TIMEZONE)))
    assert (nxt.hour, nxt.minute) == (7, 30)
    assert ts.job_next_run(job) is not None


def test_job_is_readonly_by_default_and_never_renews(monkeypatch):
    monkeypatch.setattr(channel_service, "refresh_allowed_for", lambda a: True)
    calls = []
    monkeypatch.setattr(credential_service, "refresh_account", lambda aid: calls.append(aid) or {"ok": True})
    aid = add("可续但默认不续", platform="trae", cred=renewable_expiring_cred())
    before = db.one("SELECT credential_ref, credential_issued_at FROM accounts WHERE id = ?", (aid,))
    ts.Scheduler._credential_watch_job()
    assert calls == []
    assert db.one("SELECT COUNT(*) c FROM action_records WHERE action = 'credential_renew'")["c"] == 0
    after = db.one("SELECT credential_ref, credential_issued_at FROM accounts WHERE id = ?", (aid,))
    assert after["credential_ref"] == before["credential_ref"]
    assert after["credential_issued_at"] == before["credential_issued_at"]
    # 巡检确实跑了：给临期账号落了通知记录（未配渠道时 skipped，但 dedup_key 已经带上）
    row = db.one("SELECT event, dedup_key FROM notifications ORDER BY id DESC LIMIT 1")
    assert row is not None and row["event"] == "cred_expiring"
    assert row["dedup_key"] == f"cred_expiry_watch|{aid}|expiring_soon|24h"


def test_auto_renew_env_only_accepts_explicit_1(monkeypatch):
    monkeypatch.setattr(channel_service, "refresh_allowed_for", lambda a: True)
    calls = []
    monkeypatch.setattr(credential_service, "refresh_account", lambda aid: calls.append(aid) or {"ok": True})
    monkeypatch.setenv("AICTRL_CREDENTIAL_WATCH_AUTO_RENEW", "true")
    add("写了 true 不算", platform="trae", cred=renewable_expiring_cred())
    ts.Scheduler._credential_watch_job()
    assert calls == []


def test_job_notifies_expired_via_notifier_with_dedup_key_and_dedups_rerun(monkeypatch):
    st.update({"webhook_url": "https://hooks.example.com/aic"})
    fake = Fake({("POST", "/aic"): [(200, {"ok": True})]})
    monkeypatch.setattr(notifier, "TRANSPORT", httpx.MockTransport(fake))
    aid = add("已失效号", platform="loomy", cred=expired_cred())
    ts.Scheduler._credential_watch_job()
    rows = db.all("SELECT event, dedup_key, status FROM notifications WHERE event = 'cred_expiring'")
    assert len(rows) == 1
    assert rows[0]["dedup_key"] == f"cred_expiry_watch|{aid}|expired|gone"
    assert rows[0]["status"] == "sent"
    assert len(fake.requests) == 1
    ts.Scheduler._credential_watch_job()
    rows2 = db.all("SELECT event, dedup_key, status FROM notifications WHERE event = 'cred_expiring'")
    assert len(rows2) == 1 and len(fake.requests) == 1


def test_job_failure_is_swallowed_and_other_jobs_keep_running(client, monkeypatch):
    def boom(**kwargs):
        raise RuntimeError("巡检炸了")

    monkeypatch.setattr(cw, "run", boom)
    ts.scheduler.reload()
    assert ts.Scheduler._credential_watch_job() is None
    ids = {j.id for j in ts.scheduler.sched.get_jobs()}
    assert {"credential_watch", "cred_patrol", "report"} <= ids
    ts.Scheduler._credential_patrol_job()


def test_job_auto_renews_only_when_env_explicitly_enabled(monkeypatch):
    monkeypatch.setattr(channel_service, "refresh_allowed_for", lambda a: True)
    monkeypatch.setenv("AICTRL_CREDENTIAL_WATCH_AUTO_RENEW", "1")
    calls = []

    def fake_renew(aid):
        calls.append(aid)
        row = db.one("SELECT credential_ref FROM accounts WHERE id = ?", (aid,))
        cred = json.loads(security.decrypt(row["credential_ref"]))
        cred["token"] = jwt({"exp": int((config.now() + timedelta(hours=100)).timestamp())})
        db.update("accounts", aid, {"credential_ref": security.encrypt(json.dumps(cred)),
                                    "credential_issued_at": config.now().isoformat(timespec="seconds")})
        return {"ok": True, "result": "ok", "message": "accessToken 已续期", "code": "", "data": {}}

    monkeypatch.setattr(credential_service, "refresh_account", fake_renew)
    aid = add("显式开启续期", platform="trae", cred=renewable_expiring_cred())
    ts.Scheduler._credential_watch_job()
    assert calls == [aid]
    assert db.one("SELECT COUNT(*) c FROM action_records WHERE account_id = ? AND action = 'credential_renew'",
                  (aid,))["c"] == 1
    audit = db.all("SELECT action, detail FROM audit_logs WHERE action = 'credential.watch'")
    assert audit and '"auto_renew": true' in audit[-1]["detail"]


def test_job_leaves_runlog_trail_when_expired():
    from app.services import runlog
    # 真的挂上 runlog 处理器：跑完后能从「运行日志」的检索入口按关键词查到，而不是只验证调用过函数
    assert runlog.install() is True
    add("已失效留痕号", platform="loomy", cred=expired_cred())
    ts.Scheduler._credential_watch_job()
    out = runlog.read(q="凭据到期前瞻", level="WARN", limit=50)
    hits = [line for line in out["lines"] if line["source"] == "credential"]
    assert hits, out
    assert "只读" in hits[-1]["message"] and "已失效 1" in hits[-1]["message"]
    # 审计同样落库
    rows = db.all("SELECT action FROM audit_logs WHERE action = 'credential.watch'")
    assert len(rows) == 1
