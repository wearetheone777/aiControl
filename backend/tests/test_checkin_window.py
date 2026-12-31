"""F14 当日守卫 + 窗口轮询：平台给出"下一次可领 / 开窗"的绝对时间（checkin_after）时，补跑阶梯按它排。

到点前不强行重试、到点自动补跑，而且时间点是绝对的——进程重启、补跑跨轮都不会飘。
"""
import json
import os
from datetime import datetime

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import Fake, demo
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters import qoder
from app.adapters.base import AdapterResult
from app.adapters.factory import get_adapter
from app.db import init_db, reset_data
from app.main import app
from app.services import channel_service
from app.services import checkin_service as cs
from app.services import result_state as rs
from app.services import runner
from app.services import task_service as ts

QD_CAMPAIGNS = ("GET", "/sash/api/v1/me/campaigns")
QD_CLAIM = ("POST", "/sash/api/v1/me/campaigns/c-1/claim")
QD_PLAN = ("GET", "/api/v2/user/plan")
QD_PLAN_PAID = {"user_type": "personal_pro", "plan_tier_name": "Pro", "is_paid_plan": True}
QD_CRED = {"token": "q1", "edition": "cn", "machine_token": "mt"}


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


@pytest.fixture()
def clock(monkeypatch):
    """固定"现在"：补跑计划与结果态都相对这个时刻算。"""
    now = {"t": datetime(2026, 12, 19, 8, 0, 0)}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    monkeypatch.setattr(qoder, "_now_cn", lambda: now["t"].replace(tzinfo=qoder.TZ_CN))
    return now


@pytest.fixture()
def jobs(monkeypatch):
    calls = []
    monkeypatch.setattr(ts.scheduler, "schedule_retry",
                        lambda task_id, when: calls.append(("schedule" if when else "cancel", task_id, when)))
    return calls


def add(platform, cred, alias=None):
    return db.insert("accounts", {"platform": platform, "alias": alias or f"{platform}-号", "status": "active",
                                  "credential_ref": security.encrypt(json.dumps(demo(cred))),
                                  "created_at": db.now()})


def task_row(actions, **extra):
    return db.insert("tasks", {"name": "窗口轮询任务", "cron": "0 8 * * *", "enabled": 1,
                               "adapter_actions": json.dumps(actions), "created_at": db.now(), **extra})


def route(monkeypatch, fake):
    # 签到流程签到前会调一次 adapter.balance()（Qoder → /sash/api/v2/me/usage）；没单独预设时给一份零额度回放
    fake.routes.setdefault(("GET", "/sash/api/v2/me/usage"),
                           [(200, {"qoderUsage": {"userQuota": {"total": 0, "used": 0, "remaining": 0,
                                                                "unit": "credits"}}})])
    fake.routes.setdefault(QD_PLAN, [(200, QD_PLAN_PAID)])
    monkeypatch.setattr(channel_service, "get_adapter",
                        lambda platform, credential, dry_run: get_adapter(platform, credential, dry_run, transport=fake))


# ---- 适配器回报的开窗时刻 ----

def test_adapter_result_carries_an_absolute_window_time(clock):
    fake = Fake({QD_PLAN: [(200, QD_PLAN_PAID)], QD_CAMPAIGNS: [(200, {"campaigns": []})]})
    res = get_adapter("qoder", credential=json.dumps(QD_CRED), transport=fake).checkin()
    assert (res.result, res.code) == ("cooldown", "not_open")
    assert res.checkin_after == "2026-12-19T10:05:00"      # 绝对时间，不是"还剩 N 秒"
    assert res.retry_after == 2 * 3600 + 5 * 60              # 两种口径同时给，老的调用方不受影响
    assert AdapterResult().checkin_after == ""              # 没给就是空串，不编一个时间


def test_the_window_time_reaches_the_record_and_the_panel(client, clock, monkeypatch):
    account_id = add("qoder", QD_CRED)
    route(monkeypatch, Fake({QD_CAMPAIGNS: [(200, {"campaigns": []})]}))
    out = cs.run_checkin(account_id)
    assert (out["result"], out["code"]) == ("cooldown", "not_open")
    assert out["checkin_after"] == "2026-12-19T10:05:00"
    row = db.one("SELECT * FROM checkin_records WHERE account_id = ?", (account_id,))
    assert db.loads(row["detail_json"], {})["checkin_after"] == "2026-12-19T10:05:00"    # 落库，重启还在
    account = client.get(f"/api/accounts/{account_id}").json()
    assert (account["today_state"], account["today_state_kind"]) == ("limited", "window")
    assert account["today_state_text"] == "未开窗 2 小时 5 分钟"
    assert account["today_retry_at"] == "2026-12-19T10:05:00"     # 按绝对时间算，不按"跑完 + N 秒"
    assert account["today_retry_after"] == 2 * 3600 + 5 * 60


# ---- 补跑按开窗时刻排 ----

def test_retry_waits_for_the_window_instead_of_the_stagger():
    options = {"stagger": [5, 15, 30, 60], "deadline": datetime.min.time().replace(hour=22)}
    # 阶梯只隔 5 分钟，但平台 10:05 才开窗 → 补跑排在开窗那一刻
    assert ts.plan_retry(options, [7500], datetime(2026, 12, 19, 8, 0), 0,
                         ["2026-12-19T10:05:00"]) == datetime(2026, 12, 19, 10, 5)


def test_retry_takes_the_later_of_window_and_cooldown():
    options = {"stagger": [5, 15], "deadline": datetime.min.time().replace(hour=22)}
    assert ts.plan_retry(options, [3 * 3600], datetime(2026, 12, 19, 8, 0), 0,
                         ["2026-12-19T10:05:00"]) == datetime(2026, 12, 19, 11, 0)   # 冷却更晚就按冷却
    assert ts.plan_retry(options, [600], datetime(2026, 12, 19, 8, 0), 0,
                         ["2026-12-19T10:05:00"]) == datetime(2026, 12, 19, 10, 5)   # 开窗更晚就按开窗


def test_window_beyond_the_deadline_stops_for_today():
    options = {"stagger": [5, 15], "deadline": datetime.min.time().replace(hour=9)}
    assert ts.plan_retry(options, [7500], datetime(2026, 12, 19, 8, 0), 0, ["2026-12-19T10:05:00"]) is None


def test_bad_window_values_are_ignored():
    options = {"stagger": [5, 15], "deadline": datetime.min.time().replace(hour=22)}
    assert ts.plan_retry(options, [600], datetime(2026, 12, 19, 8, 0), 0, ["不是时间", ""]) == \
        datetime(2026, 12, 19, 8, 10)
    assert ts.plan_retry(options, [600], datetime(2026, 12, 19, 8, 0), 0, None) == datetime(2026, 12, 19, 8, 10)


def test_task_run_schedules_the_retry_at_the_window_and_says_so(client, clock, jobs, monkeypatch):
    account_id = add("qoder", QD_CRED)
    task_id = task_row([{"account_id": account_id, "action": "checkin"}])
    fake = Fake({QD_CAMPAIGNS: [(200, {"campaigns": []})]})
    route(monkeypatch, fake)
    out = ts.run_task(task_id)
    assert (out["pending"], out["retry_at"]) == (1, "2026-12-19T10:05:00")
    assert jobs == [("schedule", task_id, datetime(2026, 12, 19, 10, 5))]
    run = db.one("SELECT * FROM task_runs WHERE task_id = ? ORDER BY id DESC LIMIT 1", (task_id,))
    assert "10:05 开窗后补跑" in run["log"]                     # 执行日志写清楚在等什么
    # 到了开窗时间再跑一次：同一份回放里活动已经下发，签到成功、不再排补跑
    clock["t"] = datetime(2026, 12, 19, 10, 5)
    fake.routes[QD_CLAIM] = [(200, {"data": {"status": "CLAIMED"}})]
    fake.routes[QD_CAMPAIGNS] = [(200, {"campaigns": [{
        "campaignId": "c-1", "campaignKey": "daily", "actionType": "CLAIM_BENEFIT", "claimStatus": "CLAIMABLE",
        "startAt": 1, "endAt": 9999999999, "benefit": {"kind": "CREDITS", "amount": 100}}]})]
    out = ts.run_task(task_id, kind="retry", step=1)
    assert (out["pending"], out["retry_at"]) == (0, None)
    assert db.one("SELECT result, gained_points FROM checkin_records WHERE account_id = ?",
                  (account_id,))[:] == ("ok", 100)


# ---- 面板与动作单元用同一份时间 ----

def test_units_carry_the_window_time(client, clock, monkeypatch):
    account_id = add("qoder", QD_CRED)
    route(monkeypatch, Fake({QD_CAMPAIGNS: [(200, {"campaigns": []})]}))
    units = runner.run_action(account_id, "checkin")
    assert [(u["code"], u["checkin_after"]) for u in units] == [("not_open", "2026-12-19T10:05:00")]
    row = db.one("SELECT * FROM checkin_records WHERE account_id = ?", (account_id,))
    assert db.loads(row["detail_json"], {})["checkin_after"] == "2026-12-19T10:05:00"


def test_other_actions_keep_the_window_time_in_their_records_too(client, clock, monkeypatch):
    """动作记录那条链路（领奖 / 巡检等）也带同一份 checkin_after，读回来还是同一个时刻。"""
    account_id = add("qoder", QD_CRED)
    account = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    res = AdapterResult(result="cooldown", code="not_open", retry_after=7500,
                        checkin_after="2026-12-19T10:05:00", message="活动 10:05 开窗")
    unit = runner._store(account, None, config.today().isoformat(), "claim", "", "领任务奖励", res)
    assert unit["checkin_after"] == "2026-12-19T10:05:00"
    row = db.one("SELECT * FROM action_records WHERE account_id = ?", (account_id,))
    assert db.loads(row["detail_json"], {})["checkin_after"] == "2026-12-19T10:05:00"
    assert runner._from_record(account, row)["checkin_after"] == "2026-12-19T10:05:00"


def test_stream_reports_the_unopened_window(client, clock, monkeypatch):
    """批量签到进度弹窗里也看得到"未开窗"，到点时间就是平台给的那个绝对时间。"""
    account_id = add("qoder", QD_CRED)
    route(monkeypatch, Fake({QD_CAMPAIGNS: [(200, {"campaigns": []})]}))
    r = client.post("/api/checkins/run-stream", json={"ids": [account_id]})
    events = [json.loads(line[5:]) for line in r.text.split("\n\n") if line.startswith("data:")]
    got = [e for e in events if e["type"] == "result"][0]
    assert (got["state"], got["state_kind"]) == ("limited", "window")
    assert got["state_text"] == "未开窗 2 小时 5 分钟"
    assert got["retry_at"] == "2026-12-19T10:05:00"


def test_result_state_keeps_window_and_rate_limit_apart():
    assert rs.kind_of("limited", "not_open") == "window"
    assert rs.kind_of("limited", "429") == "limited"
    out = rs.describe("cooldown", "not_open", 7500, None, now=datetime(2026, 12, 19, 8, 0),
                      checkin_after="2026-12-19T10:05:00")
    assert (out["text"], out["retry_at"]) == ("未开窗 2 小时 5 分钟", "2026-12-19T10:05:00")
