"""F16 按令牌年龄续期：凭据（含续期令牌）满 15 天主动续一次，每 6 小时巡视；客户端托管的账号不插手。"""
import json
import os
from datetime import datetime, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import demo
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters.base import AdapterResult
from app.db import init_db, reset_data
from app.main import app
from app.services import channel_service
from app.services import credential_service as creds
from app.services import settings, task_service as ts

REFRESH_CRED = {"token": "old-access", "refresh_token": "old-refresh", "uid": "u1"}
NO_REFRESH_CRED = {"token": "old-access", "uid": "u1"}


@pytest.fixture(autouse=True)
def clean():
    """每个用例都从空库开始：年龄 / 候选这些断言都按"只有我这个用例建的账号"来算。"""
    init_db()
    reset_data()
    yield


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


@pytest.fixture()
def clock(monkeypatch):
    """固定"现在"：令牌年龄按它算。"""
    now = {"t": datetime(2026, 12, 19, 9, 0)}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    return now


class FakeAdapter:
    """只实现续期：返回预设结果，其余动作这里用不到。"""
    platform_name = "测试平台"

    def __init__(self, result):
        self.result = result
        self.allow_refresh = True

    def refresh(self):
        return self.result


def route_refresh(monkeypatch, adapter):
    monkeypatch.setattr(channel_service, "get_adapter", lambda *a, **k: adapter)


def add(alias="甲", cred=None, days_ago=None, status="active", issued=True):
    fields = {"platform": "trae", "alias": alias, "status": status,
              "credential_ref": security.encrypt(json.dumps(demo(cred or REFRESH_CRED))),
              "created_at": db.now()}
    if days_ago is not None and issued:
        fields["credential_issued_at"] = (config.now() - timedelta(days=days_ago)).isoformat(timespec="seconds")
    elif days_ago is not None:
        fields["created_at"] = (config.now() - timedelta(days=days_ago)).isoformat(timespec="seconds")
    return db.insert("accounts", fields)


# ---- 年龄 ----

def test_age_counts_from_the_credential_timestamp(clock):
    fresh = db.one("SELECT * FROM accounts WHERE id = ?", (add("新的", days_ago=1),))
    old = db.one("SELECT * FROM accounts WHERE id = ?", (add("旧的", days_ago=20),))
    assert creds.credential_age_days(fresh) == 1
    assert creds.credential_age_days(old) == 20


def test_age_falls_back_to_account_creation_for_old_rows(clock):
    account_id = add("补列前的", days_ago=18, issued=False)
    row = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    assert row["credential_issued_at"] is None                 # 老库补出来的列是空的
    assert creds.credential_age_days(row) == 18                # 回落用建号时间


def test_age_is_none_when_it_cannot_be_told(clock):
    account_id = db.insert("accounts", {"platform": "trae", "alias": "没时间", "status": "active",
                                        "credential_ref": security.encrypt(json.dumps(REFRESH_CRED))})
    row = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    assert creds.credential_age_days(row) is None
    bad = dict(row)
    bad["credential_issued_at"] = "不是时间"
    assert creds.credential_age_days(bad) is None


def test_writing_a_credential_stamps_the_time_and_clearing_does_not(client, clock):
    account_id = add("甲", days_ago=30)
    client.put(f"/api/accounts/{account_id}", json={"credential_ref": json.dumps({"token": "new"})})
    row = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    assert row["credential_issued_at"].startswith("2026-12-19T09:00")     # 换凭据 = 年龄从这一刻起算
    client.put(f"/api/accounts/{account_id}", json={"credential_ref": ""})
    row = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    assert row["credential_ref"] == ""
    assert row["credential_issued_at"].startswith("2026-12-19T09:00")     # 清掉凭据不刷新时间
    assert creds.credential_fields("") == {"credential_ref": ""}


# ---- 巡视对象 ----

def test_candidates_are_due_renewable_and_not_client_managed(clock, monkeypatch):
    due = add("到期了", days_ago=16)
    add("还年轻", days_ago=2)
    add("没有续期令牌", cred=NO_REFRESH_CRED, days_ago=40)
    add("停用了", days_ago=40, status="disabled")
    db.insert("accounts", {"platform": "trae", "alias": "没凭据", "status": "active", "created_at": db.now()})
    managed = add("客户端在登录", days_ago=40)
    monkeypatch.setattr(channel_service, "refresh_allowed_for",
                        lambda a: a["id"] != managed)
    picked = creds.renew_candidates(15)
    assert [item["id"] for item in picked] == [due]
    assert picked[0]["age_days"] == 16


def test_threshold_is_configurable(clock):
    add("十天", days_ago=10)
    assert [item["age_days"] for item in creds.renew_candidates(15)] == []
    assert [item["age_days"] for item in creds.renew_candidates(7)] == [10]


# ---- 巡视 ----

def test_patrol_renews_due_accounts_and_resets_their_age(client, clock, monkeypatch):
    due = add("到期了", days_ago=16)
    route_refresh(monkeypatch, FakeAdapter(AdapterResult(
        result="ok", message="已续期", detail={"credential_update": {"token": "new-access"}})))
    out = creds.patrol(15)
    assert (out["checked"], out["renewed"], out["failed"]) == (1, 1, 0)
    assert out["items"][0]["ok"] is True and out["items"][0]["age_days"] == 16
    row = db.one("SELECT * FROM accounts WHERE id = ?", (due,))
    assert json.loads(security.decrypt(row["credential_ref"]))["token"] == "new-access"
    assert row["credential_issued_at"].startswith("2026-12-19T09:00")     # 年龄重新起算
    assert creds.renew_candidates(15) == []                               # 下一轮就不会再续


def test_patrol_records_failures_without_touching_the_account(client, clock, monkeypatch):
    due = add("续期被拒", days_ago=16,
              cred={"token": "t", "refresh_token": "r", "mock": True})
    route_refresh(monkeypatch, FakeAdapter(AdapterResult(
        result="failed", code="refresh_rejected", message="服务端拒绝了 refreshToken")))
    out = creds.patrol(15)
    assert (out["renewed"], out["failed"]) == (0, 1)
    assert out["items"][0]["ok"] is False and "拒绝" in out["items"][0]["message"]
    assert db.one("SELECT status FROM accounts WHERE id = ?", (due,))["status"] == "active"


def test_patrol_can_list_without_renewing(client, clock, monkeypatch):
    add("到期了", days_ago=16)
    calls = []
    monkeypatch.setattr(creds, "refresh_account", lambda account_id: calls.append(account_id))
    out = creds.patrol(15, do_refresh=False)
    assert calls == [] and out["checked"] == 1 and out["items"][0]["ok"] is None
    assert "演练" in out["items"][0]["message"]


# ---- 调度与设置 ----

def test_scheduler_hangs_the_patrol_job_every_six_hours_by_default(client):
    ts.scheduler.reload()
    job = ts.scheduler.sched.get_job("cred_patrol")
    assert job is not None
    assert job.trigger.interval.total_seconds() == 6 * 3600
    settings.update({"credential_patrol_hours": 0})
    ts.scheduler.reload()
    assert ts.scheduler.sched.get_job("cred_patrol") is None       # 0 = 关闭
    settings.update({"credential_patrol_hours": 3})
    ts.scheduler.reload()
    assert ts.scheduler.sched.get_job("cred_patrol").trigger.interval.total_seconds() == 3 * 3600


def test_settings_expose_and_validate_the_two_numbers(client):
    cfg = client.get("/api/notify/config").json()
    assert (cfg["credential_patrol_hours"], cfg["credential_renew_age_days"]) == (6, 15)
    r = client.put("/api/notify/config", json={"credential_patrol_hours": 12, "credential_renew_age_days": 10})
    assert r.status_code == 200, r.text
    assert (r.json()["credential_patrol_hours"], r.json()["credential_renew_age_days"]) == (12, 10)
    assert client.put("/api/notify/config", json={"credential_patrol_hours": 999}).status_code == 422
    assert client.put("/api/notify/config", json={"credential_renew_age_days": 0}).status_code == 422


def test_patrol_job_logs_one_line_only_when_something_happened(client, clock, monkeypatch):
    out = ts.Scheduler._credential_patrol_job()
    assert out is None                                            # 没有到年龄的：安静
    add("到期了", days_ago=16)
    route_refresh(monkeypatch, FakeAdapter(AdapterResult(
        result="ok", message="已续期", detail={"credential_update": {"token": "n"}})))
    ts.Scheduler._credential_patrol_job()                          # 不抛异常就算过（日志走 runlog）
