"""自动化动作 dry-run 预览 + 显式确认执行审计 + 执行结果回写（本地回放 / 临时库）。

不联网、不碰真实账号库；千问 / 成长任务用 monkeypatch / Fake 回放，小浣熊预览只读本地记录。
"""
import json
import os
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-dryrun")
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import Fake
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters.factory import get_adapter
from app.db import init_db, reset_data
from app.main import app
from app.services import growth_center, qwen_tasks, runner, xhx_tasks

CRED = {"mock": True}
QWEN_CRED = {"token": "qw-token-1", "edition": "cn"}
TASKS = "/api/marketing/v1/campaigns/task-center/tasks"
RULES = "/api/marketing/v1/campaigns/task-center/task-rules"
RULE = RULES + "/6J4TCAQ4I5HSPY4OQSBIWPMHKZ"
MODES = "/api/chat-modes"


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    growth_center.clear_cache()
    yield
    growth_center.clear_cache()
    reset_data()


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        growth_center.clear_cache()
        yield c


def add_account(platform, alias, status="active", cred=None):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": status,
                                  "credential_ref": security.encrypt(json.dumps(cred if cred is not None else CRED)),
                                  "created_at": db.now()})


def qwen_task(tid, name, points=30):
    return {"task_id": tid, "alias": "task-center", "name": name, "description": "说明",
            "prompt": "帮我写一段通知", "task_type": "EXECUTION", "task_status": "ENABLED",
            "priority": 1, "can_execute": True,
            "benefits": [{"benefit_type": "POINTS", "quantity": points, "period_type": "monthly_credits"}]}


def qwen_preview_routes():
    body = {"campaign": {"alias": "task-center"},
            "tasks": [qwen_task("rw_1", "任务一"), qwen_task("rw_2", "任务二")],
            "viewer_user_id": "u-1", "next_offset": None}
    return Fake({
        ("GET", TASKS): [(200, body)],
        ("GET", RULES): [(200, {"items": [{"rule_id": "6J4TCAQ4I5HSPY4OQSBIWPMHKZ",
                                           "rule_type": "OFFICE_DAILY_PER_USER"}]})],
        ("GET", RULE): [(200, {"rule_id": "6J4TCAQ4I5HSPY4OQSBIWPMHKZ",
                               "rule_type": "OFFICE_DAILY_PER_USER",
                               "params": {"limit": 3}, "progress": {"used": 0}})],
        ("GET", MODES): [(200, {"qwork": [{"key": "flash", "price_factor": 0.1, "enable": True,
                                           "is_default": True}]})],
    })


def qwen_use_fake(monkeypatch, fake):
    def build(a, dry_run=False, transport=None):
        return get_adapter("qwenwork", credential=security.decrypt(a["credential_ref"]),
                           dry_run=dry_run, transport=fake)
    monkeypatch.setattr(qwen_tasks.channel_service, "http_adapter", build)


def audit_rows(action="automation.run"):
    return db.all("SELECT * FROM audit_logs WHERE action = ? ORDER BY id", (action,))


# ---------------------------------------------------------------- 千问办公
def test_qwen_run_all_dry_run_previews_without_writes(client, monkeypatch):
    acc = add_account("qwenwork", "千问甲", cred=QWEN_CRED)
    fake = qwen_preview_routes()
    qwen_use_fake(monkeypatch, fake)
    today = config.today().isoformat()

    out = client.post("/api/qwenwork/task-center/run-all", json={"dry_run": True}).json()
    assert out["dry_run"] is True and out["ok"] is True
    assert out["action"] == "qwen_tasks" and out["action_name"] == "千问任务中心"
    assert out["platform"] == "qwenwork"
    assert out["summary"] == {"accounts": 1, "runnable": 1, "skipped": 0, "items": 2,
                              "will_run": 2, "skipped_items": 0,
                              "expected_points": 60, "expected_writes": 4}
    assert out["note"] and out["impact"] and "未真正执行" in out["message"]
    assert out["expected_consumption"] and out["risks"]
    acct = out["accounts"][0]
    assert acct["account_id"] == acc and acct["will_run"] is True
    assert acct["expected_points"] == 60 and acct["expected_writes"] == 4
    assert [it["key"] for it in acct["items"]] == ["rw_1", "rw_2"]
    assert all(it["will_run"] and it["expected_points"] == 30 and it["expected_writes"] == 2
               for it in acct["items"])
    assert acct["model"] == "flash"
    # 预览只发只读 GET，不写任何记录 / 流水 / 审计
    assert all(req[0] == "GET" for req in fake.requests)
    assert db.scalar("SELECT COUNT(*) FROM qwen_task_records") == 0
    assert db.scalar("SELECT COUNT(*) FROM action_records") == 0
    assert db.scalar("SELECT COUNT(*) FROM point_ledgers") == 0
    assert audit_rows() == []
    # 今天已完成的记录不重复预计
    qwen_tasks.save_record(acc, today, "rw_1", task_name="任务一", status="done", reward_points=30,
                           consumed_points=0, net_points=30, model="flash", message="完成")
    again = client.post("/api/qwenwork/task-center/run-all", json={"dry_run": True}).json()
    acct2 = again["accounts"][0]
    assert acct2["expected_points"] == 30 and acct2["expected_writes"] == 2
    assert [it["will_run"] for it in acct2["items"]] == [False, True]   # rw_1 今日已完成，rw_2 仍待执行
    # dry_run 必须是布尔值
    r = client.post("/api/qwenwork/task-center/run-all", json={"dry_run": "yes"})
    assert r.status_code == 422 and "dry_run" in r.json()["detail"]


def test_qwen_preview_respects_used_quota_and_single_endpoint(client, monkeypatch):
    acc = add_account("qwenwork", "千问乙", cred=QWEN_CRED)
    fake = Fake({
        ("GET", TASKS): [(200, {"tasks": [qwen_task("rw_1", "任务一")]})],
        ("GET", RULES): [(200, {"items": [{"rule_id": "R", "rule_type": "OFFICE_DAILY_PER_USER"}]})],
        ("GET", RULES + "/R"): [(200, {"rule_id": "R", "rule_type": "OFFICE_DAILY_PER_USER",
                                       "params": {"limit": 3}, "progress": {"used": 3}})],
        ("GET", MODES): [(200, {"qwork": []})],
    })
    qwen_use_fake(monkeypatch, fake)
    out = client.post("/api/qwenwork/task-center/run", json={"account_id": acc, "dry_run": True}).json()
    assert out["dry_run"] is True and out["accounts"][0]["will_run"] is False
    assert "额度已用完" in out["accounts"][0]["skip_reason"]
    assert out["summary"]["expected_writes"] == 0
    assert client.post("/api/qwenwork/task-center/run", json={"account_id": acc, "dry_run": 1}).status_code == 422


def test_qwen_confirmed_run_writes_audit_and_keeps_default_behavior(client, monkeypatch):
    acc = add_account("qwenwork", "千问丙", cred=QWEN_CRED)
    calls = []

    def fake_run(account_id, action, opts, force=False):
        calls.append((account_id, action, opts, force))
        return [{"action": "qwen_tasks", "target": "rw_1", "result": "ok", "gained_points": 30}]

    monkeypatch.setattr(runner, "run_action", fake_run)
    out = client.post("/api/qwenwork/task-center/run-all", json={}).json()
    assert "dry_run" not in out and out["ok"] is True and len(out["data"]) == 1
    assert calls == [(acc, "qwen_tasks", {}, True)]
    rows = audit_rows()
    assert len(rows) == 1 and "千问" in rows[0]["detail"]
    # 第二次确认执行照常执行并各记一条审计（默认行为不变）
    client.post("/api/qwenwork/task-center/run-all", json={"dry_run": False})
    assert len(audit_rows()) == 2 and len(calls) == 2


# ---------------------------------------------------------------- 小浣熊
def test_xhx_dry_run_previews_tasks_points_and_no_records(client, monkeypatch):
    acc = add_account("xiaohuanxiong", "小浣熊甲")
    out = client.post("/api/xiaohuanxiong/task-center/run", json={"dry_run": True}).json()
    assert out["dry_run"] is True and out["ok"] is True and out["action"] == "xhx_tasks"
    acct = out["accounts"][0]
    assert acct["account_id"] == acc and acct["will_run"] is True
    by = {it["key"]: it for it in acct["items"]}
    assert set(by) == set(xhx_tasks.TASK_KEYS)
    assert by["daily_points"]["will_run"] and by["daily_points"]["expected_points"] == 300
    assert by["daily_points"]["expected_writes"] == 1
    assert by["newcomer_tasks"]["expected_writes"] == 0
    assert acct["expected_points"] == 300 and acct["expected_writes"] >= 1
    assert out["summary"]["expected_points"] == 300
    assert any("社区" in r or "桌面" in r or "转盘" in r for r in out["risks"])
    assert db.scalar("SELECT COUNT(*) FROM xhx_task_records") == 0
    assert db.scalar("SELECT COUNT(*) FROM action_records") == 0
    assert audit_rows() == []
    # 只选单项重试
    one = client.post("/api/xiaohuanxiong/task-center/run",
                      json={"account_id": acc, "tasks": ["daily_points"], "dry_run": True}).json()
    assert [it["key"] for it in one["accounts"][0]["items"]] == ["daily_points"]
    # 今日已完成的每日积分不再预计积分 / 写请求
    xhx_tasks._save_record(acc, config.today().isoformat(), "daily_points", "done", points=300, message="已到账")
    done = client.post("/api/xiaohuanxiong/task-center/run", json={"dry_run": True}).json()
    dp = next(it for it in done["accounts"][0]["items"] if it["key"] == "daily_points")
    assert dp["will_run"] is False and done["summary"]["expected_points"] == 0
    assert client.post("/api/xiaohuanxiong/task-center/run", json={"dry_run": "1"}).status_code == 422


def test_xhx_confirmed_run_writes_audit(client, monkeypatch):
    add_account("xiaohuanxiong", "小浣熊乙")
    calls = []

    def fake_run(account_id, action, opts, force=False):
        calls.append((account_id, action, opts, force))
        return [{"action": "xhx_tasks", "target": "daily_points", "result": "ok", "gained_points": 300}]

    monkeypatch.setattr(runner, "run_action", fake_run)
    out = client.post("/api/xiaohuanxiong/task-center/run", json={}).json()
    assert out["ok"] is True and len(calls) == 1
    rows = audit_rows()
    assert len(rows) == 1 and "小浣熊" in rows[0]["detail"]


# ---------------------------------------------------------------- 成长任务 / 旅行
def _scan(acc, claimable=True, travel_state="arrived"):
    tasks = [{"code": "first_buddy", "title": "领养第一只 Buddy", "state": "claimable" if claimable else "in_progress",
              "claimable": claimable, "to_accept": False, "current": 1, "target": 1, "progress_known": True,
              "reward_credit": 100, "reward_energy": 0, "reward_buddy": False, "guidance": "",
              "description": "", "source": "default"}]
    return {"fetched_at": "2026-12-24T04:00:00", "days": 7, "note": "", "accounts": [{
        "account_id": acc, "alias": "WB 甲", "status": "active", "ok": True, "intl": False,
        "fetched_at": "2026-12-24T04:00:00", "tasks": tasks,
        "summary": {"total": 1, "claimable": 1 if claimable else 0, "to_accept": 0, "in_progress": 0,
                    "claimed": 0, "locked": 0}, "runs": [], "history": []}]}, {
        "accounts": [{"account_id": acc, "ok": True, "state": travel_state, "has_buddy": True,
                      "buddy_name": "咪咪", "reward_credit": 50}]}


def test_growth_tasks_dry_run_preview_respects_policy_and_no_writes(client, monkeypatch):
    acc = add_account("workbuddy", "WB 甲")
    tasks_ov, travel_ov = _scan(acc)
    monkeypatch.setattr(growth_center, "tasks_overview", lambda refresh=False, days=7: tasks_ov)
    monkeypatch.setattr(growth_center, "travel_overview", lambda refresh=False: travel_ov)
    monkeypatch.setattr(growth_center, "run_tasks", lambda *a, **k: pytest.fail("dry_run 不能真正执行"))
    monkeypatch.setattr(growth_center, "run_travel", lambda *a, **k: pytest.fail("dry_run 不能真正执行"))
    saved = client.put("/api/actions/growth", json={
        "items": {"tasks": "auto", "mp_tasks": "off", "activities": "off", "gifts": "off",
                  "travel": "auto", "buddy_adopt": "off"},
        "daily_write_cap": 12}).json()
    assert saved["daily_write_cap"] == 12
    assert {i["key"]: i["mode"] for i in saved["items"]}["tasks"] == "auto"

    out = client.post("/api/growth/tasks/run", json={"dry_run": True}).json()
    assert out["dry_run"] is True and out["ok"] is True
    assert out["action"] == "growth" and out["platform"] == "workbuddy"
    acct = out["accounts"][0]
    assert acct["account_id"] == acc and acct["will_run"] is True
    assert [it["key"] for it in acct["items"]] == ["tasks"]
    assert acct["expected_points"] == 100 and acct["expected_writes"] == 1
    assert acct["highlights"][0]["name"] == "领养第一只 Buddy"
    assert out["summary"]["expected_points"] == 100 and out["summary"]["expected_writes"] == 1
    assert db.scalar("SELECT COUNT(*) FROM action_records") == 0
    assert audit_rows() == []

    travel = client.post("/api/growth/travel/run", json={"dry_run": True}).json()
    assert travel["dry_run"] is True and travel["action"] == "growth_travel"
    ta = travel["accounts"][0]
    assert [it["key"] for it in ta["items"]] == ["travel"]
    assert ta["expected_points"] == 50 and ta["expected_writes"] == 1
    assert audit_rows() == [] and db.scalar("SELECT COUNT(*) FROM action_records") == 0
    assert client.post("/api/growth/tasks/run", json={"dry_run": "true"}).status_code == 422


def test_growth_policy_off_and_inactive_accounts_are_skipped_in_preview(client, monkeypatch):
    inactive = add_account("workbuddy", "WB 停用", status="expired")
    active = add_account("workbuddy", "WB 启用")
    tasks_ov, travel_ov = _scan(active)
    monkeypatch.setattr(growth_center, "tasks_overview", lambda refresh=False, days=7: {"accounts": []})
    out = client.post("/api/growth/tasks/run", json={"dry_run": True}).json()
    by = {a["account_id"]: a for a in out["accounts"]}
    assert by[inactive]["will_run"] is False and "未启用" in by[inactive]["skip_reason"]
    assert by[active]["will_run"] is True
    # 全部子项关掉：跳过并说明
    client.put("/api/actions/growth", json={"items": {"tasks": "off", "mp_tasks": "off", "activities": "off",
                                                       "gifts": "off"}})
    off = client.post("/api/growth/tasks/run", json={"dry_run": True, "items": ["tasks"]}).json()
    a_off = next(a for a in off["accounts"] if a["account_id"] == active)
    assert a_off["will_run"] is False and "都已关闭" in a_off["skip_reason"]


def test_growth_confirmed_run_writes_audit(client, monkeypatch):
    acc = add_account("workbuddy", "WB 丙")
    calls = []

    def fake_run(account_id, action, opts, force=False):
        calls.append((account_id, action, opts, force))
        return [{"target": "tasks", "name": "任务领奖", "result": "ok", "gained_points": 100, "message": "完成"}]

    monkeypatch.setattr(runner, "run_action", fake_run)
    client.put("/api/actions/growth", json={"items": {"tasks": "auto", "mp_tasks": "off",
                                                       "activities": "off", "gifts": "off"}})
    out = client.post("/api/growth/tasks/run", json={}).json()
    assert out["ok"] is True and len(out["accounts"]) == 1
    assert calls and calls[0][0] == acc and calls[0][1] == "growth"
    rows = audit_rows()
    assert len(rows) == 1 and "成长" in rows[0]["detail"]


# ---------------------------------------------------------------- 通用账号动作
def test_account_action_dry_run_previews_and_confirmed_run_audits(client, monkeypatch):
    acc = add_account("workbuddy", "WB 丁")
    body = {"action": "growth", "items": ["tasks"], "mode": "policy", "dry_run": True}
    out = client.post(f"/api/accounts/{acc}/actions/run", json=body).json()
    assert out["dry_run"] is True and out["action"] == "growth"
    acct = out["accounts"][0]
    assert acct["account_id"] == acc and [it["key"] for it in acct["items"]] == ["tasks"]
    assert acct["items"][0]["mode"] == "auto" and acct["expected_writes"] == 1
    assert db.scalar("SELECT COUNT(*) FROM action_records") == 0 and audit_rows() == []
    # 只查不做子项：预计写请求 0
    inspect = client.post(f"/api/accounts/{acc}/actions/run",
                          json={"action": "growth", "items": ["tasks"], "mode": "inspect",
                                "dry_run": True}).json()
    assert inspect["accounts"][0]["expected_writes"] == 0
    assert inspect["accounts"][0]["items"][0]["mode"] == "inspect"

    calls = []
    monkeypatch.setattr(runner, "run_action", lambda account_id, action, opts, force=False: (
        calls.append((account_id, action, opts, force)),
        [{"target": "tasks", "result": "ok", "gained_points": 100, "message": "完成"}])[1])
    real = client.post(f"/api/accounts/{acc}/actions/run",
                       json={"action": "growth", "items": ["tasks"], "mode": "auto"}).json()
    assert real["ok"] is True and len(calls) == 1
    rows = audit_rows()
    assert len(rows) == 1 and "成长中心" in rows[0]["detail"] and f"#{acc}" in rows[0]["detail"]
    # 参数校验
    assert client.post(f"/api/accounts/{acc}/actions/run",
                       json={"action": "growth", "items": ["tasks"], "dry_run": "no"}).status_code == 422


def test_generic_checkin_and_lottery_preview_are_read_only(client):
    acc = add_account("workbuddy", "WB 戊")
    checkin = client.post(f"/api/accounts/{acc}/actions/run",
                          json={"action": "checkin", "dry_run": True}).json()
    assert checkin["dry_run"] is True and checkin["accounts"][0]["items"][0]["will_run"] is True
    assert checkin["accounts"][0]["items"][0]["expected_writes"] == 1
    bal = client.post(f"/api/accounts/{acc}/actions/run",
                      json={"action": "balance_sync", "dry_run": True}).json()
    assert bal["accounts"][0]["expected_writes"] == 0
    lot = client.post(f"/api/accounts/{acc}/actions/run",
                      json={"action": "lottery", "dry_run": True}).json()
    assert lot["accounts"][0]["will_run"] is False and "抽奖活动" in lot["accounts"][0]["skip_reason"]
    assert db.scalar("SELECT COUNT(*) FROM action_records") == 0
    assert db.scalar("SELECT COUNT(*) FROM checkin_records") == 0


# ---------------------------------------------------------------- 可视化回写 last_run
def test_task_visualization_exposes_last_run_status_and_failure_reason(client, monkeypatch):
    wb = add_account("workbuddy", "WB 己")
    qw = add_account("qwenwork", "千问己", cred=QWEN_CRED)
    xh = add_account("xiaohuanxiong", "小浣熊己")
    today = config.today().isoformat()

    def fake_tasks(refresh=False, days=7):
        return {"fetched_at": "2026-12-24T04:00:00", "days": days, "note": "", "accounts": [{
            "account_id": wb, "alias": "WB 己", "status": "active", "ok": True, "intl": False,
            "fetched_at": "2026-12-24T04:00:00", "tasks": [],
            "summary": {"total": 0, "claimable": 0, "to_accept": 0, "in_progress": 0, "claimed": 0, "locked": 0},
            "runs": [{"target": "tasks", "name": "任务领奖", "result": "failed", "status_label": "失败",
                      "points": 0, "time": "2026-12-24T03:00:00", "message": "平台拒绝：次数用完"}],
            "history": []}]}

    monkeypatch.setattr(growth_center, "tasks_overview", fake_tasks)
    monkeypatch.setattr(growth_center, "travel_overview", lambda refresh=False: {"accounts": []})
    qwen_tasks.save_record(qw, today, "rw_1", task_name="任务一", status="failed", reward_points=30,
                           consumed_points=0, net_points=0, model="flash", message="会话执行失败",
                           finished_at=today + "T02:00:00")
    xhx_tasks._save_record(xh, today, "daily_points", "failed", message="登录凭据已失效")

    data = client.get("/api/task-visualization?days=7").json()
    by = {p["key"]: p for p in data["platforms"]}
    wb_acct = by["workbuddy"]["accounts"][0]
    assert wb_acct["last_run"]["status"] == "failed" and wb_acct["last_run"]["status_label"] == "失败"
    assert wb_acct["last_run"]["message"] == "平台拒绝：次数用完"
    assert wb_acct["last_run"]["time"] == "2026-12-24T03:00:00"
    qw_acct = by["qwenwork"]["accounts"][0]
    assert qw_acct["last_run"]["status"] == "failed" and qw_acct["last_run"]["status_label"] == "失败"
    assert "会话执行失败" in qw_acct["last_run"]["message"]
    xh_acct = by["xiaohuanxiong"]["accounts"][0]
    assert xh_acct["last_run"]["status"] == "failed" and xh_acct["last_run"]["status_label"] == "失败"
    assert "登录凭据已失效" in xh_acct["last_run"]["message"]




# ---------------------------------------------------------------- 写操作幂等（按账号 / 日期 / 目标唯一）
def test_write_records_are_idempotent_per_account_day_and_target(client, monkeypatch):
    from app.adapters.base import AdapterResult
    qw = add_account("qwenwork", "千问幂等", cred=QWEN_CRED)
    xh = add_account("xiaohuanxiong", "小浣熊幂等")
    today = config.today().isoformat()
    qwen_tasks.save_record(qw, today, "rw_1", task_name="任务一", status="running",
                           reward_points=30, consumed_points=0, net_points=0, model="flash", message="发起")
    qwen_tasks.save_record(qw, today, "rw_1", task_name="任务一", status="done",
                           reward_points=30, consumed_points=0.4, net_points=29.6, model="flash",
                           finished_at=db.now(), message="完成")
    rows = db.all("SELECT * FROM qwen_task_records WHERE account_id = ? AND run_date = ? AND task_id = 'rw_1'",
                  (qw, today))
    assert len(rows) == 1 and rows[0]["status"] == "done"
    qwen_tasks._write_ledger(qw, today, "rw_1", 29.6)
    qwen_tasks._write_ledger(qw, today, "rw_1", 29.6)
    assert db.scalar("SELECT COUNT(*) FROM point_ledgers WHERE ref_id = ?",
                     (f"qwen_tasks:{qw}:{today}:rw_1",)) == 1

    xhx_tasks._save_record(xh, today, "daily_points", "failed", message="第一次失败")
    xhx_tasks._save_record(xh, today, "daily_points", "done", points=300, message="第二次成功")
    xrows = db.all("SELECT * FROM xhx_task_records WHERE account_id = ? AND run_date = ? AND task_key = 'daily_points'",
                   (xh, today))
    assert len(xrows) == 1 and xrows[0]["status"] == "done" and xrows[0]["attempts"] == 2

    # 账号动作记录同样按（账号, 日期, 动作, 目标）原地更新：重复确认执行不新增行
    wb = add_account("workbuddy", "WB 幂等")

    class ClaimAdapter:
        capabilities = ("claim",)
        platform_name = "WorkBuddy"

        def claim(self, budget):
            return AdapterResult(result="ok", gained_points=10, writes=1, message="领取完成")

    monkeypatch.setattr(runner.channel_service, "build", lambda a, dry_run=False: ClaimAdapter())
    for _ in range(2):
        r = client.post(f"/api/accounts/{wb}/actions/run", json={"action": "claim"})
        assert r.status_code == 200 and r.json()["ok"] is True
    arows = db.all("SELECT * FROM action_records WHERE account_id = ? AND checkin_date = ? AND action = 'claim'",
                   (wb, today))
    assert len(arows) == 1 and arows[0]["attempts"] == 2 and arows[0]["result"] == "ok"
    assert len(audit_rows()) == 2

# ---------------------------------------------------------------- 前端接线与 i18n（静态检查）
def test_frontend_preview_flow_and_i18n_are_wired():
    root = Path(__file__).resolve().parents[2]
    js = root / "frontend" / "dist" / "js"
    api = (js / "api.js").read_text("utf-8")
    app = (js / "app.js").read_text("utf-8")
    growth = (js / "pages" / "growth.js").read_text("utf-8")
    accounts = (js / "pages" / "accounts.js").read_text("utf-8")
    tv = (js / "pages" / "task-visual.js").read_text("utf-8")
    en = (js / "i18n-en.js").read_text("utf-8")
    assert api.count("dry_run") >= 3
    assert "previewAndRun" in app and "'preview-confirm'" in app and "'preview-cancel'" in app
    assert app.count("previewAndRun(") >= 5           # qt-run / qt-run-all / xhx-* 全部走预览
    assert "previewAndRun" in growth and "dry_run: true" in growth
    assert "previewAndRun" in accounts and "dry_run: true" in accounts
    assert "最近执行：" in tv
    for key in ("确认执行", "执行前预览", "预计积分", "预计写请求", "风险提示：", "最近执行："):
        assert key in en, f"英文词典缺少：{key}"
