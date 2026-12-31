"""F13 七态结果机：适配器结果码 → 七种展示态，限流带倒计时与下次重试时间。"""
import json
import os
from datetime import datetime, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import result_state as rs


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def add_account(alias="小A"):
    return db.insert("accounts", {"platform": "doubao", "alias": alias, "status": "active",
                                  "created_at": db.now(),
                                  "credential_ref": security.encrypt(json.dumps({"points": 100, "mock": True}))})


def add_record(account_id, result, code="", retry_after=0, finished_at=None, detail=None):
    payload = {"message": "测试", **(detail or {})}
    if retry_after:
        payload["retry_after"] = retry_after
    return db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": config.today().isoformat(), "result": result,
        "gained_points": 0, "points_before": 0, "points_after": 0, "streak_days": 0,
        "detail_json": json.dumps(payload, ensure_ascii=False), "code": code,
        "started_at": finished_at or db.now(), "finished_at": finished_at or db.now(), "attempts": 1})


def stream(client, body=None):
    r = client.post("/api/checkins/run-stream", json=body or {})
    assert r.status_code == 200, r.text
    return r, [json.loads(line[5:]) for line in r.text.split("\n\n") if line.startswith("data:")]


# ---- 结果码映射：七个态都能到达，且适配器现在会产出的结果码一个不漏 ----

@pytest.mark.parametrize("result,code,state", [
    ("ok", "", "ok"),
    ("already", "", "ok"),
    (None, "", "todo"),
    ("inactive", "", "none"),
    ("unsupported", "unsupported", "none"),
    ("no_entry", "", "none"),
    ("skipped", "free_plan", "none"),
    ("cooldown", "429", "limited"),
    ("cooldown", "network", "limited"),
    ("cooldown", "", "limited"),
    ("cooldown", "unconfirmed", "unconfirmed"),
    ("failed", "", "failed"),
    ("device_rejected", "", "failed"),
    ("restricted", "11140", "failed"),
    ("channel_blocked", "", "failed"),
    ("dry_run", "", "failed"),
    ("no_session", "401", "no_session"),
])
def test_state_of_maps_every_adapter_result(result, code, state):
    assert rs.state_of(result, code) == state


def test_state_of_covers_the_result_codes_adapters_can_produce():
    """适配器注释里列的结果码都要有明确归属，别让新码悄悄落进"失败"。"""
    known = ("ok", "already", "inactive", "failed", "cooldown", "device_rejected", "restricted",
             "channel_blocked", "no_session", "no_entry", "unsupported", "dry_run", "skipped")
    # 今日未签来自"今天没有记录"，待确认来自 cooldown + code=unconfirmed，都不在结果码清单里
    states = {rs.state_of(code_) for code_ in known} | {rs.state_of(None), rs.state_of("cooldown", "unconfirmed")}
    assert states == set(rs.STATES), "七态没有全部被用到"
    assert rs.state_of("某个以后新加的码") == "failed"        # 不认识的按失败算，不藏


def test_seven_states_are_exactly_seven():
    assert list(rs.STATES) == ["ok", "todo", "none", "limited", "unconfirmed", "failed", "no_session"]
    assert all(rs.STATES.values())                            # 每个态都有中文标签


# ---- 倒计时 ----

def test_remaining_seconds_counts_down_from_finished_at():
    done = datetime(2026, 12, 19, 10, 0, 0)
    assert rs.remaining_seconds(300, done, now=done) == 300
    assert rs.remaining_seconds(300, done, now=done + timedelta(seconds=120)) == 180
    assert rs.remaining_seconds(300, done, now=done + timedelta(seconds=400)) == 0     # 过点了不再倒数
    assert rs.remaining_seconds(0, done) == 0
    assert rs.remaining_seconds(300, "2026-12-19 10:00:00", now=done + timedelta(seconds=60)) == 240  # 老记录的空格分隔
    assert rs.remaining_seconds(300, None) == 300              # 没有时间戳就按全额算
    assert rs.remaining_seconds(300, "不是时间") == 300


def test_label_shows_minutes_for_limited_and_recheck_for_unconfirmed():
    assert rs.label("limited", 300) == "限流 5 分钟"
    assert rs.label("limited", 150) == "限流 3 分钟"           # 不满一分钟的进一位，不显示 2
    assert rs.label("limited", 61) == "限流 2 分钟"
    assert rs.label("limited", 7500) == "限流 2 小时 5 分钟"   # 过了一小时改成小时 + 分钟
    assert rs.label("limited", 3600) == "限流 1 小时"
    assert rs.label("limited", 0) == "限流（可再试）"
    assert rs.label("unconfirmed", 120) == "待确认（2 分钟后复核）"
    assert rs.label("unconfirmed", 0) == "待确认"
    # 未开窗和限流同属七态里的「限流」，文案要分开
    assert rs.label("limited", 7500, "window_closed") == "未开窗 2 小时 5 分钟"
    assert rs.label("limited", 0, "not_open") == "未开窗（可再试）"
    assert rs.label("ok") == "已签"
    assert rs.label("todo") == "今日未签"
    assert rs.label("none") == "无可领"
    assert rs.label("none", 0, "free_plan") == "已跳过"       # Qoder 免费套餐：无活动态但文案单独说「已跳过」
    assert rs.describe("skipped", "free_plan")["state"] == "none"
    assert rs.describe("skipped", "free_plan")["text"] == "已跳过"
    assert rs.label("failed") == "失败"
    assert rs.label("no_session") == "令牌失效"


def test_describe_returns_state_text_countdown_and_retry_at():
    done = datetime(2026, 12, 19, 10, 0, 0)
    out = rs.describe("cooldown", "429", 300, done.isoformat(), now=done + timedelta(seconds=120))
    assert out == {"state": "limited", "kind": "limited", "text": "限流 3 分钟", "retry_after": 180,
                   "retry_at": "2026-12-19T10:05:00"}
    assert rs.describe("cooldown", "429", 300, done.isoformat(), now=done + timedelta(seconds=900))["retry_at"] is None
    assert out["kind"] == rs.kind_of("limited", "429")
    assert rs.describe(None) == {"state": "todo", "kind": "todo", "text": "今日未签",
                                 "retry_after": 0, "retry_at": None}
    assert rs.describe("ok")["text"] == "已签"


def test_describe_prefers_the_absolute_window_time():
    """守卫给的 checkin_after（绝对时间）优先于"跑完 + N 秒"，进程重启后也指得对。"""
    done = datetime(2026, 12, 19, 8, 0, 0)
    out = rs.describe("cooldown", "window_closed", 7500, done.isoformat(),
                      now=done + timedelta(minutes=10), checkin_after="2026-12-19T10:05:00")
    assert (out["state"], out["kind"]) == ("limited", "window")
    assert (out["text"], out["retry_after"], out["retry_at"]) == ("未开窗 1 小时 55 分钟", 6900,
                                                                  "2026-12-19T10:05:00")


# ---- 接口：账号总览里带上七态 ----

def test_account_overview_reports_seven_states(client):
    cases = [
        ("ok", "", 0, "ok", "已签"),
        ("inactive", "", 0, "none", "无可领"),
        ("skipped", "free_plan", 0, "none", "已跳过"),
        ("failed", "", 0, "failed", "失败"),
        ("no_session", "401", 0, "no_session", "令牌失效"),
    ]
    for result, code, retry_after, state, text in cases:
        account_id = add_account(f"账号-{result}")
        add_record(account_id, result, code, retry_after)
        account = client.get(f"/api/accounts/{account_id}").json()
        assert (account["today_result"], account["today_state"], account["today_state_text"]) == (result, state, text)
        assert account["today_retry_at"] is None


def test_account_without_record_today_is_todo(client):
    account_id = add_account()
    account = client.get(f"/api/accounts/{account_id}").json()
    assert (account["today_result"], account["today_state"], account["today_state_text"]) == (None, "todo", "今日未签")


def test_cooldown_shows_minutes_and_retry_time_and_counts_down(client):
    account_id = add_account()
    add_record(account_id, "cooldown", "429", retry_after=300)
    account = client.get(f"/api/accounts/{account_id}").json()
    assert account["today_state"] == "limited"
    assert account["today_state_text"] == "限流 5 分钟"
    assert 0 < account["today_retry_after"] <= 300
    assert account["today_retry_at"] is not None             # 下次重试的绝对时间给面板显示

    # 时间往前挪 4 分钟 = 只剩 1 分钟
    row = db.one("SELECT id, finished_at FROM checkin_records WHERE account_id = ?", (account_id,))
    past = (datetime.fromisoformat(row["finished_at"]) - timedelta(minutes=4)).isoformat()
    db.update("checkin_records", row["id"], {"finished_at": past})
    account = client.get(f"/api/accounts/{account_id}").json()
    assert account["today_state_text"] == "限流 1 分钟"


def test_unconfirmed_is_its_own_state_not_plain_cooldown(client):
    account_id = add_account()
    add_record(account_id, "cooldown", "unconfirmed", retry_after=120)
    account = client.get(f"/api/accounts/{account_id}").json()
    assert account["today_state"] == "unconfirmed"
    assert account["today_state_text"] == "待确认（2 分钟后复核）"


def test_account_list_carries_the_same_states(client):
    ok_id, limited_id = add_account("已签的"), add_account("限流的")
    add_record(ok_id, "ok")
    add_record(limited_id, "cooldown", "429", retry_after=600)
    rows = {a["alias"]: a for a in client.get("/api/accounts").json()}
    assert (rows["已签的"]["today_state"], rows["已签的"]["today_state_text"]) == ("ok", "已签")
    assert (rows["限流的"]["today_state"], rows["限流的"]["today_state_text"]) == ("limited", "限流 10 分钟")


# ---- 批量签到进度弹窗：流式事件里也带同一套状态 ----

def test_stream_events_carry_the_seven_state_fields(client, monkeypatch):
    from app.services import checkin_service as cs
    a, b, c = add_account("限流的"), add_account("待确认的"), add_account("正常的")
    results = {
        a: {"result": "cooldown", "code": "429", "retry_after": 300, "gained_points": 0, "message": "被限流"},
        b: {"result": "cooldown", "code": "unconfirmed", "retry_after": 120, "gained_points": 0, "message": "读不到结果"},
    }
    real = cs.run_checkin
    monkeypatch.setattr(cs, "run_checkin", lambda account_id, **kw: results.get(account_id) or real(account_id, **kw))
    _, events = stream(client, {"ids": [a, b, c]})
    got = {e["id"]: e for e in events if e["type"] == "result"}
    assert (got[a]["state"], got[a]["state_text"]) == ("limited", "限流 5 分钟")
    assert got[a]["retry_at"] is not None
    assert (got[b]["state"], got[b]["state_text"]) == ("unconfirmed", "待确认（2 分钟后复核）")
    assert (got[c]["state"], got[c]["state_text"], got[c]["retry_at"]) == ("ok", "已签", None)
    assert events[-1] == {"type": "done", "total": 3, "ok": 1}
