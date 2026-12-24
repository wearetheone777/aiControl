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

# ---- F125 续期窗口与登录态体检（wb2api 的 keepalive_refresh_window / auth-audit）----

def _jwt(payload: dict) -> str:
    import base64
    seg = base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).decode("ascii").rstrip("=")
    return f"eyJhbGciOiJub25lIn0.{seg}.c2ln"


def test_refresh_token_inside_window_is_due_even_when_credential_is_young(clock):
    """刚写入的凭据，但续期令牌自己的 exp 只剩 3 天：进窗口就要续，不能等年龄满 15 天。"""
    exp = int((config.now() + timedelta(days=3)).timestamp())
    cred = {"token": "a", "refreshToken": _jwt({"sub": "u1", "exp": exp}), "uid": "u1"}
    fresh = add("快到期了", cred=cred, days_ago=0)
    add("还很远", cred={"token": "b", "refreshToken": _jwt({"sub": "u2", "exp": exp + 40 * 86400}), "uid": "u2"},
        days_ago=1)
    picked = creds.renew_candidates(15, window_days=7)
    assert [item["id"] for item in picked] == [fresh]
    assert picked[0]["refresh_window"] is True
    assert creds.renew_candidates(15, window_days=0) == []          # 窗口关掉就只剩年龄条件


def test_externally_managed_session_is_not_rotated(clock):
    """从外部工具（wb2api）收编来的登录态：续期归外部工具，凭据巡视不去抢轮换。"""
    exp = int((config.now() + timedelta(days=2)).timestamp())
    cred = {"token": "a", "refreshToken": _jwt({"sub": "u1", "exp": exp}), "uid": "u1",
            "externalSession": {"source": "workbuddy-u1.json"}}
    add("外部托管", cred=cred, days_ago=30)
    assert creds.renew_candidates(15, window_days=7) == []
    assert creds.audit()["reauth"] == 0                 # 有凭据且未过期：不算待重登


def test_audit_counts_reauth_and_tokens_about_to_expire(clock):
    exp_soon = int((config.now() + timedelta(days=2)).timestamp())
    exp_later = int((config.now() + timedelta(days=20)).timestamp())
    add("两天后到期", cred={"token": "a", "refreshToken": _jwt({"sub": "u1", "exp": exp_soon}), "uid": "u1"},
        days_ago=1)
    add("二十天后到期", cred={"token": "b", "refreshToken": _jwt({"sub": "u2", "exp": exp_later}), "uid": "u2"},
        days_ago=1)
    add("已失效", days_ago=1, status="expired")
    out = creds.audit()
    assert out["reauth"] == 1 and out["expired"] == 1
    assert (out["renew_soon"], out["urgent"]) == (1, 1)
    kinds = {item["kind"] for item in out["items"]}
    assert kinds == {"reauth", "urgent"}

# ---- P1-3 连续失败退避与通知 ----

class CountingFailAdapter:
    platform_name = "测试平台"

    def __init__(self, message="服务端拒绝了 refreshToken"):
        self.allow_refresh = True
        self.calls = 0
        self.message = message

    def refresh(self):
        self.calls += 1
        return AdapterResult(result="failed", code="refresh_rejected", message=self.message)


class CountingOkAdapter:
    platform_name = "测试平台"

    def __init__(self):
        self.allow_refresh = True
        self.calls = 0

    def refresh(self):
        self.calls += 1
        return AdapterResult(result="ok", message="已续期",
                             detail={"credential_update": {"token": "new-access", "refresh_token": "new-refresh"}})


def test_patrol_backoff_grows_and_caps_on_consecutive_failures(client, clock, monkeypatch):
    due = add("连续失败", days_ago=16)
    adapter = CountingFailAdapter()
    route_refresh(monkeypatch, adapter)
    expected_hours = [1, 2, 4, 8, 12, 12]          # 1h → 2h → 4h → 8h → 12h（封顶）
    for index, hours in enumerate(expected_hours, start=1):
        out = creds.patrol(15)
        assert (out["checked"], out["failed"]) == (1, 1), out
        assert adapter.calls == index
        row = db.one("SELECT renew_fail_count, renew_retry_at FROM accounts WHERE id = ?", (due,))
        assert int(row["renew_fail_count"]) == index
        assert row["renew_retry_at"] == (clock["t"] + timedelta(hours=hours)).isoformat(timespec="seconds")
        skipped = creds.patrol(15)                 # 退避窗口内：跳过，不再发续期请求
        assert (skipped["checked"], skipped["failed"], skipped["deferred"]) == (0, 0, 1)
        assert adapter.calls == index
        clock["t"] = clock["t"] + timedelta(hours=hours)      # 正好到点：允许重试


def test_patrol_success_clears_backoff_state(client, clock, monkeypatch):
    due = add("会成功", days_ago=16)
    route_refresh(monkeypatch, CountingFailAdapter())
    assert creds.patrol(15)["failed"] == 1
    clock["t"] = clock["t"] + timedelta(hours=1)
    ok = CountingOkAdapter()
    route_refresh(monkeypatch, ok)
    out = creds.patrol(15)
    assert (out["checked"], out["renewed"], out["failed"]) == (1, 1, 0)
    assert ok.calls == 1
    row = db.one("SELECT renew_fail_count, renew_retry_at FROM accounts WHERE id = ?", (due,))
    assert int(row["renew_fail_count"]) == 0 and not row["renew_retry_at"]
    # 再失败一次：从 1h 重新起算，不继承上一轮的连续失败
    db.update("accounts", due, {"credential_issued_at": (clock["t"] - timedelta(days=20)).isoformat(timespec="seconds")})
    fail = CountingFailAdapter()
    route_refresh(monkeypatch, fail)
    out = creds.patrol(15)
    assert (out["checked"], out["failed"]) == (1, 1)
    row = db.one("SELECT renew_fail_count, renew_retry_at FROM accounts WHERE id = ?", (due,))
    assert int(row["renew_fail_count"]) == 1
    assert row["renew_retry_at"] == (clock["t"] + timedelta(hours=1)).isoformat(timespec="seconds")


def test_patrol_notifies_once_after_three_consecutive_failures(client, clock, monkeypatch):
    add("失败通知", days_ago=16)
    route_refresh(monkeypatch, CountingFailAdapter(message="续期失败：Bearer leak-me-123"))

    def notes():
        return db.all("SELECT event, payload FROM notifications WHERE event = 'cred_patrol_failed'")

    creds.patrol(15)
    assert notes() == []                           # 第 1 次失败：不通知
    clock["t"] = clock["t"] + timedelta(hours=1)
    creds.patrol(15)
    assert notes() == []                           # 第 2 次失败：不通知
    clock["t"] = clock["t"] + timedelta(hours=2)
    creds.patrol(15)
    rows = notes()
    assert len(rows) == 1                          # 连续失败 3 次：发一次
    payload = rows[0]["payload"]
    assert "连续" in payload and "失败通知" in payload
    assert "leak-me-123" not in payload and "***" in payload       # 脱敏后落库
    clock["t"] = clock["t"] + timedelta(hours=4)
    creds.patrol(15)
    assert len(notes()) == 1                       # 同一轮连续失败不重复刷屏


def test_refresh_account_serializes_concurrent_calls_per_account(client, clock, monkeypatch):
    """同一账号两个线程同时手动续期：账号锁串行执行，不并发发两次续期请求。"""
    import threading
    import time as _time
    due = add("并发续期", days_ago=16)
    active = {"now": 0, "max": 0}
    lock = threading.Lock()
    started = threading.Barrier(2)

    class SlowAdapter:
        platform_name = "测试平台"

        def __init__(self):
            self.allow_refresh = True

        def refresh(self):
            with lock:
                active["now"] += 1
                active["max"] = max(active["max"], active["now"])
            _time.sleep(0.15)
            with lock:
                active["now"] -= 1
            return AdapterResult(result="ok", message="已续期")

    route_refresh(monkeypatch, SlowAdapter())
    results = []

    def worker():
        started.wait(5)
        results.append(creds.refresh_account(due))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert len(results) == 2 and all(r["ok"] for r in results)
    assert active["max"] == 1

