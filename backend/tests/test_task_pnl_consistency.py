"""任务盈亏对账 + 消耗闸：先红后绿回归。

覆盖：
  A. 千问任务每次执行（成功 / 失败 / 待确认 / 对账补记）都写全 qwen_task_records + action_records + point_ledgers（reason='task'，可负、保留 4 位小数），
     同 ref 幂等不叠加；对账后 action_records 同步更新。
  B. credit_service.daily_audit：本地流水净额 vs 平台余额变化，差额超阈值明确报出；只读不写库。
  C. 任务预检判断划不划算（预计消耗接近/超过奖励默认不执行）；每日消耗上限可配置，超限停止。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import Fake
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters.factory import get_adapter
from app.db import init_db, reset_data
from app.main import app
from app.services import credit_service, qwen_tasks, runner

CRED = {"token": "qw-token-1", "edition": "cn"}
TASKS = "/api/marketing/v1/campaigns/task-center/tasks"
RULES = "/api/marketing/v1/campaigns/task-center/task-rules"
RULE = RULES + "/6J4TCAQ4I5HSPY4OQSBIWPMHKZ"
MODES = "/api/chat-modes"
SESSION = "/api/chat-sessions"


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


def add_account(platform="qwenwork", cred=None, alias="千问测试号"):
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": "active",
        "credential_ref": security.encrypt(json.dumps(cred or CRED)), "created_at": db.now()})


def use_fake(monkeypatch, fake):
    def build(a, dry_run=False, transport=None):
        return get_adapter("qwenwork", credential=security.decrypt(a["credential_ref"]),
                           dry_run=dry_run, transport=fake)
    monkeypatch.setattr(qwen_tasks.channel_service, "http_adapter", build)
    monkeypatch.setattr(qwen_tasks, "_sleep", lambda s: None)


def task(tid="rw_1", name="任务", points=30, priority=1, **extra):
    row = {"task_id": tid, "alias": "task-center", "name": name, "description": "说明",
           "prompt": "帮我写一段通知", "task_type": "EXECUTION", "task_status": "ENABLED",
           "priority": priority, "can_execute": True,
           "benefits": [{"benefit_type": "POINTS", "quantity": points, "period_type": "monthly_credits"}]}
    row.update(extra)
    return row


def tasks_body(*rows):
    return {"tasks": list(rows), "viewer_user_id": "u-1", "next_offset": None}


def rules_body(used=0, limit=3):
    return {"items": [{"rule_id": "6J4TCAQ4I5HSPY4OQSBIWPMHKZ", "rule_type": "OFFICE_DAILY_PER_USER",
                       "params": {"limit": limit}, "progress": {"used": used}}]}


def modes_body():
    return {"qwork": [{"key": "flash", "price_factor": 0.1, "enable": True, "is_default": True}]}


def routes_for(rows, *, status="COMPLETED", consumed=-1.8752, used=0, limit=3, quota=588.055):
    """一次任务执行的回放：任务列表 → 规则 → 库存 → 建会话 → 会话/事件 → 账单 → 完成 → 余额。"""
    done_rows = [dict(r, status=status, completion_rewards={"points": 30}) for r in rows]
    routes = {
        ("GET", TASKS): [(200, tasks_body(*rows)), (200, tasks_body(*done_rows))],
        ("GET", RULES): [(200, rules_body(used, limit))],
        ("GET", RULE): [(200, {"rule_id": "6J4TCAQ4I5HSPY4OQSBIWPMHKZ", "rule_type": "OFFICE_DAILY_PER_USER",
                               "params": {"limit": limit}, "progress": {"used": used}})],
        ("GET", MODES): [(200, modes_body())],
        ("GET", "/user/v2/quota"): [(200, {"code": "ok", "data": {"remaining": quota}})],
    }
    for r in rows:
        routes[("POST", TASKS + f"/{r['task_id']}/pending")] = [(200, {"sold_out": False})]
        routes[("GET", "/user/billings/sessions/sess-1/turns/turn-1/details")] = [
            (200, {"code": "ok", "data": {"transaction_amount": consumed}})]
    routes[("POST", SESSION)] = [(200, {"id": "sess-1", "first_turn_id": "turn-1"})]
    routes[("GET", SESSION + "/sess-1")] = [(200, {"id": "sess-1", "session_status": "idle",
                                                   "extra_data": {"prompts": [{"meta": {"turnId": "turn-1"}}]}})]
    routes[("GET", SESSION + "/sess-1/events")] = [(200, {"items": [
        {"type": "method", "method": "session/prompt"},
        {"type": "result", "method": "prompt_response"}]})]
    return routes


# ---------------------------------------------------------------- A. 任务落点一致性
def test_failed_task_writes_negative_task_ledger_and_keeps_decimal(monkeypatch):
    aid = add_account()
    rows = [task("rw_fail", "会失败的任务")]
    routes = routes_for(rows)
    # 会话事件直接结束但任务未确认 → 走 not_confirmed / 失败分支；这里用会话超时模拟失败：
    # 让 events 返回失败结果，触发 session_failed 分支并回读账单 1.8752。
    routes[("GET", SESSION + "/sess-1/events")] = [(200, {"items": [
        {"type": "error", "method": "session_error"}]})]
    fake = Fake(routes)
    use_fake(monkeypatch, fake)
    units = qwen_tasks.run_account(aid, {})
    assert units[0]["result"] == "failed"
    rec = db.one("SELECT * FROM qwen_task_records WHERE account_id = ?", (aid,))
    assert rec["status"] == "failed" and rec["consumed_points"] == pytest.approx(1.8752)
    led = db.all("SELECT * FROM point_ledgers WHERE account_id = ? AND reason = 'task'", (aid,))
    assert len(led) == 1 and led[0]["change"] == pytest.approx(-1.8752)
    # action_records 同步：failed，detail 带消耗，gained=0
    act = db.one("SELECT * FROM action_records WHERE account_id = ? AND action = 'qwen_tasks'", (aid,))
    assert act["result"] == "failed" and act["gained_points"] == 0
    det = json.loads(act["detail_json"])
    assert det["consumed_points"] == pytest.approx(1.8752)
    assert det["net_points"] == pytest.approx(-1.8752)


def test_done_task_ledger_keeps_full_decimal_net_and_is_idempotent(monkeypatch):
    aid = add_account()
    fake = Fake(routes_for([task("rw_ok")], consumed=-1.8752))
    use_fake(monkeypatch, fake)
    qwen_tasks.run_account(aid, {})
    led = db.all("SELECT * FROM point_ledgers WHERE account_id = ? AND reason = 'task'", (aid,))
    assert len(led) == 1 and led[0]["change"] == pytest.approx(28.1248)
    # 再跑一遍（模拟重跑 / 对账）：不叠加
    fake2 = Fake(routes_for([task("rw_ok")], consumed=-1.8752))
    use_fake(monkeypatch, fake2)
    qwen_tasks.run_account(aid, {})
    led2 = db.all("SELECT * FROM point_ledgers WHERE account_id = ? AND reason = 'task'", (aid,))
    assert len(led2) == 1 and led2[0]["change"] == pytest.approx(28.1248)


def test_reconcile_updates_action_record_and_ledger_once(monkeypatch):
    aid = add_account()
    today = config.today().isoformat()
    # 预置一条 pending 记录（有消耗），平台已 COMPLETED
    qwen_tasks.save_record(aid, today, "rw_ok", task_name="任务", status="pending", reward_points=30,
                           consumed_points=1.5, net_points=-1.5, model="flash", session_id="sess-old",
                           message="待确认")
    db.insert("action_records", {"account_id": aid, "checkin_date": today, "action": "qwen_tasks",
                                 "target": "rw_ok", "result": "failed", "gained_points": 0, "writes": 0,
                                 "attempts": 1, "code": "not_confirmed",
                                 "detail_json": json.dumps({"name": "任务", "model": "flash", "consumed_points": 1.5}),
                                 "started_at": db.now(), "finished_at": db.now()})
    done = task("rw_ok", status="COMPLETED", completion_rewards={"points": 30})
    fake = Fake({("GET", TASKS): [(200, tasks_body(done))],
                 ("GET", RULES): [(200, rules_body(used=1))],
                 ("GET", RULE): [(200, {"rule_id": "6J4TCAQ4I5HSPY4OQSBIWPMHKZ", "rule_type": "OFFICE_DAILY_PER_USER",
                                        "params": {"limit": 3}, "progress": {"used": 1}})],
                 ("GET", MODES): [(200, modes_body())],
                 ("GET", "/user/v2/quota"): [(200, {"code": "ok", "data": {"remaining": 100}})],
                 ("POST", TASKS + "/rw_ok/pending"): [(200, {"sold_out": False})]})
    use_fake(monkeypatch, fake)
    qwen_tasks.run_account(aid, {})
    rec = db.one("SELECT * FROM qwen_task_records WHERE account_id = ? AND task_id = 'rw_ok'", (aid,))
    assert rec["status"] == "done" and rec["net_points"] == pytest.approx(28.5)
    led = db.all("SELECT * FROM point_ledgers WHERE account_id = ? AND reason = 'task'", (aid,))
    assert len(led) == 1 and led[0]["change"] == pytest.approx(28.5)
    act = db.one("SELECT * FROM action_records WHERE account_id = ? AND action = 'qwen_tasks'", (aid,))
    assert act["result"] == "ok" and act["gained_points"] == 30
    det = json.loads(act["detail_json"])
    assert det["reconciled"] is True and det["consumed_points"] == pytest.approx(1.5)
    assert det["net_points"] == pytest.approx(28.5)


# ---------------------------------------------------------------- B. 每日账目自检
def test_daily_audit_reports_diff_over_threshold_and_is_read_only():
    aid = add_account("trae", cred={"mock": True}, alias="Trae 测试")
    yesterday = (config.today() - __import__("datetime").timedelta(days=1)).isoformat()
    today = config.today().isoformat()
    db.insert("balance_snapshots", {"account_id": aid, "day": yesterday, "balance": 100, "source": "reported", "ts": db.now()})
    db.insert("balance_snapshots", {"account_id": aid, "day": today, "balance": 150, "source": "reported", "ts": db.now()})
    db.insert("point_ledgers", {"account_id": aid, "ts": today + "T00:30:00", "change": 30, "balance_after": 130,
                                "reason": "signin", "ref_id": f"signin:{aid}:{today}", "note": "测试"})
    before = (db.scalar("SELECT COUNT(*) FROM point_ledgers"), db.scalar("SELECT COUNT(*) FROM balance_snapshots"))
    out = credit_service.daily_audit(today, threshold=1)
    after = (db.scalar("SELECT COUNT(*) FROM point_ledgers"), db.scalar("SELECT COUNT(*) FROM balance_snapshots"))
    assert before == after
    row = next(r for r in out["accounts"] if r["account_id"] == aid)
    assert row["local_net"] == 30 and row["platform_delta"] == 50 and row["diff"] == -20
    assert row["anomaly"] is True
    assert out["summary"]["anomalies"] == 1
    # 阈值内不报
    ok = credit_service.daily_audit(today, threshold=30)
    assert next(r for r in ok["accounts"] if r["account_id"] == aid)["anomaly"] is False


# ---------------------------------------------------------------- C. 消耗闸
def test_preview_skips_unprofitable_task_when_expected_cost_reaches_reward(monkeypatch):
    aid = add_account()
    rows = [task("rw_low", "低奖励任务", points=1)]
    fake = Fake({
        ("GET", TASKS): [(200, tasks_body(*rows))],
        ("GET", RULES): [(200, rules_body())],
        ("GET", RULE): [(200, {"rule_id": "6J4TCAQ4I5HSPY4OQSBIWPMHKZ", "rule_type": "OFFICE_DAILY_PER_USER",
                               "params": {"limit": 3}, "progress": {"used": 0}})],
        ("GET", MODES): [(200, modes_body())],
    })
    use_fake(monkeypatch, fake)
    out = qwen_tasks.preview(aid, {"mode": "pro"})
    item = out["items"][0]
    assert item["will_run"] is False and item["worthwhile"] is False
    assert "不划算" in item["message"] or "不划算" in out.get("skip_reason", "")


def test_preview_reports_expected_consumption_and_budget(monkeypatch):
    aid = add_account()
    fake = Fake({
        ("GET", TASKS): [(200, tasks_body(task("rw_ok")))],
        ("GET", RULES): [(200, rules_body())],
        ("GET", RULE): [(200, {"rule_id": "6J4TCAQ4I5HSPY4OQSBIWPMHKZ", "rule_type": "OFFICE_DAILY_PER_USER",
                               "params": {"limit": 3}, "progress": {"used": 0}})],
        ("GET", MODES): [(200, modes_body())],
    })
    use_fake(monkeypatch, fake)
    out = qwen_tasks.preview(aid, {})
    assert out["items"][0]["will_run"] is True and out["items"][0]["worthwhile"] is True
    assert out["items"][0]["expected_consumption_points"] > 0
    assert out["consume_cap"] == 5.0 and out["consumed_today"] == 0


def test_run_account_stops_when_daily_consume_cap_reached(monkeypatch):
    aid = add_account()
    today = config.today().isoformat()
    # 今天已消耗 4.8 积分（4 条 task 流水）
    for i in range(4):
        db.insert("point_ledgers", {"account_id": aid, "ts": today + f"T0{i}:00:00", "change": -1.2,
                                    "balance_after": 100, "reason": "task",
                                    "ref_id": f"qwen_tasks:{aid}:{today}:old_{i}", "note": "千问任务消耗"})
    rows = [task("rw_1", "任务1")]
    fake = Fake(routes_for(rows))
    use_fake(monkeypatch, fake)
    units = qwen_tasks.run_account(aid, {"consume_cap": 5.0})
    assert units[0]["result"] == "inactive" and units[0]["code"] == "consume_cap"
    assert "消耗" in units[0]["message"] and "5" in units[0]["message"]
    assert not [r for r in fake.requests if r[2] == SESSION]


def test_consume_cap_is_configurable_via_option_and_settings(monkeypatch):
    aid = add_account()
    today = config.today().isoformat()
    db.insert("point_ledgers", {"account_id": aid, "ts": today + "T00:00:00", "change": -4.8,
                                "balance_after": 100, "reason": "task",
                                "ref_id": f"qwen_tasks:{aid}:{today}:old", "note": "千问任务消耗"})
    fake = Fake(routes_for([task("rw_1", "任务1")]))
    use_fake(monkeypatch, fake)
    # 选项把上限放宽到 10：可以执行
    units = qwen_tasks.run_account(aid, {"consume_cap": 10.0})
    assert units[0]["result"] == "ok"


def test_daily_audit_api_and_qwen_overview_consume_gate():
    aid = add_account("trae", cred={"mock": True}, alias="Trae 接口测试")
    from datetime import timedelta
    yesterday = (config.today() - timedelta(days=1)).isoformat()
    today = config.today().isoformat()
    db.insert("balance_snapshots", {"account_id": aid, "day": yesterday, "balance": 100, "source": "reported", "ts": db.now()})
    db.insert("balance_snapshots", {"account_id": aid, "day": today, "balance": 110, "source": "reported", "ts": db.now()})
    db.insert("point_ledgers", {"account_id": aid, "ts": today + "T00:10:00", "change": 5, "balance_after": 105,
                                "reason": "signin", "ref_id": f"signin:{aid}:{today}", "note": "测试"})
    qid = add_account(alias="千问接口测试")
    with TestClient(app) as client:
        r = client.get(f"/api/credits/daily-audit?date={today}")
        assert r.status_code == 200
        data = r.json()
        assert data["date"] == today and data["summary"]["anomalies"] >= 1
        row = next(x for x in data["accounts"] if x["account_id"] == aid)
        assert row["anomaly"] is True and row["diff"] == pytest.approx(-5)
        assert client.get("/api/credits/daily-audit?date=bad").status_code == 422
        ov = client.get("/api/qwenwork/task-center?days=7").json()
        assert ov["consume_gate"]["consume_cap"] == 5.0
        assert "consumed_today" in ov["consume_gate"]
        assert any(a["id"] == qid for a in ov["accounts"])

# ---------------------------------------------------------------- D. runner 选项校验（受控小改动）
def test_runner_qwen_options_accept_consume_cap_and_reject_invalid():
    # 从任务编排传 consume_cap 能通过校验
    runner.check_action_options("qwen_tasks", {"max_tasks": 2, "min_reward": 30, "mode": "flash",
                                               "consume_cap": 5.0})
    runner.check_action_options("qwen_tasks", {"consume_cap": 0})          # 0 = 不限
    runner.check_action_options("qwen_tasks", {"consume_cap": 12})         # 正整数也可以
    # 非法值被拒：负数 / 布尔 / 字符串 / None
    for bad in ({"consume_cap": -1}, {"consume_cap": True}, {"consume_cap": "5"},
                {"consume_cap": None}, {"consume_cap": float("nan")}, {"consume_cap": float("inf")}):
        with pytest.raises(ValueError):
            runner.check_action_options("qwen_tasks", bad)


