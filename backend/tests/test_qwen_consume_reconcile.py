"""千问任务「消耗侧」对账：失败 / pending 但实际消耗未入账或只记了部分账单的补齐。

背景（2026-12-26 生产库只读 + 平台只读 GET 取证）：
- #46 记录 id 18（task rw_45eec5cc-f9fb-4f63-ae83-740a24b46891，run_date 2026-12-25，
  session c89b2f59-361c-4d2d-be9c-5bdb57d9c1ec）status=failed、consumed=1.5482、net=-1.5482，
  但 point_ledgers 没有对应流水。它产生于 03:55–04:01（本地），早于 56247b4（05:22）引入失败分支写流水；
  且 1.5482 只是 300 秒超时瞬间的部分账单，平台最终 session_amount / transaction_amount 均为 -4.838（40 笔）。
  该 task 当天确实未 COMPLETED（奖励 +30 是 12-26 另一次 session eaa1696e 发放），因此只能补成本、不能补奖励。
- 同批 12-25 的 #39 记录 13 / 15 / 19 同样缺流水（最终消耗 3.3001 / 2.0318 / 0.0947）；
  12-26 的 #39 记录 22 已有 -1.04 流水，平台最终账单为 -1.1029，属于部分账单少记差额。
"""
import json
import os
from datetime import timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import Fake
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters.factory import get_adapter
from app.db import init_db, reset_data
from app.main import app
from app.services import qwen_tasks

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


def add_account() -> int:
    return db.insert("accounts", {
        "platform": "qwenwork", "alias": "千问消耗对账测试号", "status": "active",
        "credential_ref": security.encrypt(json.dumps(CRED)), "created_at": db.now()})


def use_fake(monkeypatch, fake):
    def build(a, dry_run=False, transport=None):
        return get_adapter("qwenwork", credential=security.decrypt(a["credential_ref"]),
                           dry_run=dry_run, transport=fake)
    monkeypatch.setattr(qwen_tasks.channel_service, "http_adapter", build)
    monkeypatch.setattr(qwen_tasks, "_sleep", lambda s: None)


def platform_task(tid: str, *, status="FAILED", points=30, session_id="", **extra):
    row = {"task_id": tid, "alias": "task-center", "name": "任务",
           "task_type": "EXECUTION", "task_status": "ENABLED", "can_execute": True,
           "status": status, "benefits": [{"benefit_type": "POINTS", "quantity": points}]}
    if status == "COMPLETED":
        row["completion_rewards"] = {"points": points}
    if session_id:
        row["session_id"] = session_id
    row.update(extra)
    return row


def tasks_body(*rows):
    return {"tasks": list(rows), "viewer_user_id": "u-1", "next_offset": None}


def billing_url(sid, tid):
    return f"/user/billings/sessions/{sid}/turns/{tid}/details"


def seed_failed(aid: int, day: str, task_id: str, *, session_id: str, turn_id: str,
                consumed: float = 0.0, net: float | None = None, status: str = "failed") -> None:
    qwen_tasks.save_record(
        aid, day, task_id, task_name="任务", status=status, reward_points=30,
        consumed_points=consumed,
        net_points=round(-consumed, 4) if net is None else net,
        model="flash", session_id=session_id, turn_id=turn_id,
        finished_at=f"{day}T04:01:00", message="等待会话结束超时（300 秒）")


# ---------------------------------------------------------------- 1. 失败分支写流水抛异常
def test_failed_branch_survives_ledger_exception_and_reconcile_repairs(monkeypatch):
    """_write_ledger 抛异常时失败分支不能把整条记录变成崩溃：先保住 task 记录，再由对账补流水。"""
    aid = add_account()
    rows = [platform_task("rw_fail_exc")]
    routes = {
        ("GET", TASKS): [(200, tasks_body(*rows)), (200, tasks_body(platform_task(
            "rw_fail_exc", status="FAILED", session_id="sess-1")))],
        ("GET", RULES): [
            (200, {"items": [{"rule_id": "6J4TCAQ4I5HSPY4OQSBIWPMHKZ", "rule_type": "OFFICE_DAILY_PER_USER",
                              "params": {"limit": 3}, "progress": {"used": 0}}]}),
            (200, {"items": [{"rule_id": "6J4TCAQ4I5HSPY4OQSBIWPMHKZ", "rule_type": "OFFICE_DAILY_PER_USER",
                              "params": {"limit": 3}, "progress": {"used": 3}}]})],
        ("GET", RULE): [
            (200, {"rule_id": "6J4TCAQ4I5HSPY4OQSBIWPMHKZ", "rule_type": "OFFICE_DAILY_PER_USER",
                   "params": {"limit": 3}, "progress": {"used": 0}}),
            (200, {"rule_id": "6J4TCAQ4I5HSPY4OQSBIWPMHKZ", "rule_type": "OFFICE_DAILY_PER_USER",
                   "params": {"limit": 3}, "progress": {"used": 3}})],
        ("GET", MODES): [(200, {"qwork": [{"key": "flash", "price_factor": 0.1}]})],
        ("POST", TASKS + "/rw_fail_exc/pending"): [(200, {"sold_out": False})],
        ("POST", SESSION): [(200, {"id": "sess-1", "first_turn_id": "turn-1"})],
        ("GET", SESSION + "/sess-1"): [(200, {"extra_data": {"prompts": [{"meta": {"turnId": "turn-1"}}]}})],
        ("GET", SESSION + "/sess-1/events"): [(200, {"items": [{"type": "error", "method": "session_error"}]})],
        ("GET", billing_url("sess-1", "turn-1")): [(200, {"code": "ok", "data": {"transaction_amount": -1.5482}})],
    }
    fake = Fake(routes)
    use_fake(monkeypatch, fake)
    orig_write_ledger = qwen_tasks._write_ledger
    boom = {"fail": True}

    def flaky(*args, **kwargs):
        if boom["fail"]:
            raise RuntimeError("simulated ledger write crash")
        return orig_write_ledger(*args, **kwargs)

    monkeypatch.setattr(qwen_tasks, "_write_ledger", flaky)
    units = qwen_tasks.run_account(aid, {})

    assert units[0]["result"] == "failed" and units[0]["code"] == "session_failed"
    rec = db.one("SELECT * FROM qwen_task_records WHERE account_id = ?", (aid,))
    assert rec["status"] == "failed" and rec["consumed_points"] == pytest.approx(1.5482)
    assert db.all("SELECT * FROM point_ledgers WHERE account_id = ?", (aid,)) == []

    # 第二次运行（异常已恢复）：对账把漏记的负消耗补成一条流水，且不因平台后续状态变化乱发奖励
    boom["fail"] = False
    qwen_tasks.run_account(aid, {})
    leds = db.all("SELECT * FROM point_ledgers WHERE account_id = ? AND reason = 'task'", (aid,))
    assert len(leds) == 1 and float(leds[0]["change"]) == pytest.approx(-1.5482)
    assert leds[0]["ref_id"] == f"qwen_tasks:{aid}:{rec['run_date']}:rw_fail_exc"

    # 第三次运行：幂等，不新增也不叠加
    qwen_tasks.run_account(aid, {})
    leds2 = db.all("SELECT * FROM point_ledgers WHERE account_id = ? AND reason = 'task'", (aid,))
    assert len(leds2) == 1 and leds2[0]["id"] == leds[0]["id"]


# ---------------------------------------------------------------- 2. 对账读最终账单补齐缺流水 / 少记消耗
def test_reconcile_account_repairs_missing_failed_consumption_using_final_billing(monkeypatch):
    """#46 场景：failed 记录缺流水，记录里 1.5482 是部分账单，平台最终账单 4.838 → 补 -4.838，保持 failed。"""
    aid = add_account()
    yesterday = (config.today() - timedelta(days=1)).isoformat()
    tid = "rw_45eec5cc-f9fb-4f63-ae83-740a24b46891"
    seed_failed(aid, yesterday, tid, session_id="sess-final", turn_id="turn-final",
                consumed=1.5482, net=-1.5482, status="failed")
    fake = Fake({
        ("GET", TASKS): [(200, tasks_body(platform_task(tid, status="FAILED")))],
        ("GET", billing_url("sess-final", "turn-final")): [
            (200, {"code": "ok", "data": {"transaction_amount": -4.838}})],
    })
    use_fake(monkeypatch, fake)

    out = qwen_tasks.reconcile_account(aid, days=30)
    assert out["result"] == "ok" and out["reconciled"] == 1
    assert out["items"][0]["kind"] == "consume_missing"
    assert out["items"][0]["consumed"] == pytest.approx(4.838)
    assert out["items"][0]["net"] == pytest.approx(-4.838)

    rec = db.one("SELECT * FROM qwen_task_records WHERE account_id = ?", (aid,))
    assert rec["status"] == "failed"      # 平台未完成：绝不补奖励、不改判 done
    assert rec["consumed_points"] == pytest.approx(4.838)
    assert rec["net_points"] == pytest.approx(-4.838)
    leds = db.all("SELECT * FROM point_ledgers WHERE account_id = ?", (aid,))
    assert len(leds) == 1 and float(leds[0]["change"]) == pytest.approx(-4.838)
    assert leds[0]["ref_id"] == f"qwen_tasks:{aid}:{yesterday}:{tid}"
    # 补记流水必须落在原执行日，否则 daily_audit 在 run_date 当天看不到这笔成本
    assert str(leds[0]["ts"])[:10] == yesterday

    # 幂等：再跑一次不新增、不改金额
    out2 = qwen_tasks.reconcile_account(aid, days=30)
    assert out2["reconciled"] == 0
    leds2 = db.all("SELECT * FROM point_ledgers WHERE account_id = ?", (aid,))
    assert len(leds2) == 1 and leds2[0]["id"] == leds[0]["id"]
    assert all(req[0] == "GET" for req in fake.requests)


def test_reconcile_account_aligns_partial_consumption_ledger_without_touching_balance_chain(monkeypatch):
    """已有 -1.04 流水但平台最终账单 -1.1029：原地更新同一条 change，非链尾不动 balance_after 与 ts。"""
    aid = add_account()
    day = (config.today() - timedelta(days=1)).isoformat()
    tid = "rw_partial"
    seed_failed(aid, day, tid, session_id="sess-p", turn_id="turn-p", consumed=1.04, net=-1.04)
    ref = f"qwen_tasks:{aid}:{day}:{tid}"
    lid = db.insert("point_ledgers", {
        "account_id": aid, "ts": f"{day}T03:31:22", "change": -1.04, "balance_after": 55.96,
        "reason": "task", "ref_id": ref, "note": "千问办公任务中心 任务"})
    tail_id = db.insert("point_ledgers", {
        "account_id": aid, "ts": f"{day}T15:00:00", "change": 532, "balance_after": 588,
        "reason": "adjust", "ref_id": f"adjust:{aid}:{day}:1:1", "note": "余额校准"})

    fake = Fake({
        ("GET", TASKS): [(200, tasks_body(platform_task(tid, status="FAILED")))],
        ("GET", billing_url("sess-p", "turn-p")): [
            (200, {"code": "ok", "data": {"transaction_amount": -1.1029}})],
    })
    use_fake(monkeypatch, fake)

    out = qwen_tasks.reconcile_account(aid, days=30)
    assert out["result"] == "ok" and out["reconciled"] == 1
    leds = db.all("SELECT * FROM point_ledgers WHERE account_id = ? ORDER BY id", (aid,))
    assert len(leds) == 2
    assert leds[0]["id"] == lid and float(leds[0]["change"]) == pytest.approx(-1.1029)
    assert float(leds[0]["balance_after"]) == pytest.approx(55.96)
    assert str(leds[0]["ts"]).startswith(f"{day}T03:31:22")
    assert float(leds[1]["balance_after"]) == pytest.approx(588)
    rec = db.one("SELECT * FROM qwen_task_records WHERE account_id = ?", (aid,))
    assert rec["consumed_points"] == pytest.approx(1.1029) and rec["net_points"] == pytest.approx(-1.1029)

    # 第二次幂等
    out2 = qwen_tasks.reconcile_account(aid, days=30)
    assert out2["reconciled"] == 0 and out2["items"] == []


def test_reconcile_keeps_already_correct_consumption_untouched(monkeypatch):
    """已有正确流水：即使 adapter 读账单失败或返回同值，也不新增、不覆盖。"""
    aid = add_account()
    day = (config.today() - timedelta(days=1)).isoformat()
    tid = "rw_ok_fail"
    seed_failed(aid, day, tid, session_id="sess-ok", turn_id="turn-ok", consumed=1.1029, net=-1.1029)
    lid = db.insert("point_ledgers", {
        "account_id": aid, "ts": f"{day}T03:31:22", "change": -1.1029, "balance_after": 100.0,
        "reason": "task", "ref_id": f"qwen_tasks:{aid}:{day}:{tid}", "note": "原流水"})
    fake = Fake({("GET", TASKS): [(200, tasks_body(platform_task(tid, status="FAILED")))]})
    use_fake(monkeypatch, fake)

    out = qwen_tasks.reconcile_account(aid, days=30)
    assert out["reconciled"] == 0 and out["items"] == []
    led = db.one("SELECT * FROM point_ledgers WHERE id = ?", (lid,))
    assert float(led["change"]) == pytest.approx(-1.1029)
    assert float(led["balance_after"]) == pytest.approx(100.0)


def test_run_account_reconciles_missing_consumption_without_realigning_done_consumption(monkeypatch):
    """自动对账（run_account 内）只补缺流水；平台任务 COMPLETED 时按既有逻辑对齐奖励，
    平台未 COMPLETED 时只补缺流水、不因部分账单少读去改动已有 done 任务的消耗。"""
    aid = add_account()
    yesterday = (config.today() - timedelta(days=1)).isoformat()
    # 已 done 且流水正确：对账不应擅自用后续平台账单改它的消耗
    qwen_tasks.save_record(aid, yesterday, "rw_done_1", task_name="已完成", status="done", reward_points=30,
                           consumed_points=1.0, net_points=29.0, model="flash",
                           session_id="sess-done", turn_id="turn-done", finished_at=f"{yesterday}T04:00:00")
    db.insert("point_ledgers", {
        "account_id": aid, "ts": f"{yesterday}T04:00:00", "change": 29.0, "balance_after": 100,
        "reason": "task", "ref_id": f"qwen_tasks:{aid}:{yesterday}:rw_done_1", "note": "done"})
    # 缺流水的 failed 记录（平台任务列表里 status 为 null / FAILED）
    seed_failed(aid, yesterday, "rw_miss", session_id="sess-miss", turn_id="turn-miss",
                consumed=0.5, net=-0.5, status="failed")
    fake = Fake({
        ("GET", TASKS): [(200, tasks_body(
            platform_task("rw_done_1", status="COMPLETED", session_id="sess-other"),
            platform_task("rw_miss", status="FAILED", session_id="sess-miss")))],
        ("GET", RULES): [(200, {"items": [{"rule_id": "6J4TCAQ4I5HSPY4OQSBIWPMHKZ",
                                            "rule_type": "OFFICE_DAILY_PER_USER",
                                            "params": {"limit": 3}, "progress": {"used": 3}}]})],
        ("GET", RULE): [(200, {"rule_id": "6J4TCAQ4I5HSPY4OQSBIWPMHKZ",
                               "rule_type": "OFFICE_DAILY_PER_USER",
                               "params": {"limit": 3}, "progress": {"used": 3}})],
        ("GET", billing_url("sess-miss", "turn-miss")): [
            (200, {"code": "ok", "data": {"transaction_amount": -1.2}})],
        ("GET", billing_url("sess-done", "turn-done")): [
            (200, {"code": "ok", "data": {"transaction_amount": -9.9}})],
    })
    use_fake(monkeypatch, fake)

    qwen_tasks.run_account(aid, {})
    rows = {r["task_id"]: r for r in db.all("SELECT * FROM qwen_task_records WHERE account_id = ?", (aid,))}
    assert rows["rw_done_1"]["status"] == "done" and rows["rw_done_1"]["consumed_points"] == pytest.approx(1.0)
    assert rows["rw_miss"]["status"] == "failed" and rows["rw_miss"]["consumed_points"] == pytest.approx(1.2)
    leds = db.all("SELECT * FROM point_ledgers WHERE account_id = ? AND reason = 'task' ORDER BY id", (aid,))
    assert len(leds) == 2 and float(leds[1]["change"]) == pytest.approx(-1.2)


def test_pending_record_net_points_are_aligned_to_negative_consumption(monkeypatch):
    """历史 pending 记录 net_points 写成 reward-consumed（+29.9053），流水缺失：
    补流水后 net_points 与流水一致为 -consumed（奖励未到账就不计入）。"""
    aid = add_account()
    day = (config.today() - timedelta(days=1)).isoformat()
    seed_failed(aid, day, "rw_pend", session_id="sess-pend", turn_id="turn-pend",
                consumed=0.0947, net=29.9053, status="pending")
    fake = Fake({
        ("GET", TASKS): [(200, tasks_body(platform_task("rw_pend", status="FAILED")))],
        ("GET", billing_url("sess-pend", "turn-pend")): [
            (200, {"code": "ok", "data": {"transaction_amount": -0.0947}})],
    })
    use_fake(monkeypatch, fake)

    qwen_tasks.reconcile_account(aid, days=30)
    rec = db.one("SELECT * FROM qwen_task_records WHERE account_id = ?", (aid,))
    assert rec["status"] == "pending"
    assert rec["net_points"] == pytest.approx(-0.0947) and rec["consumed_points"] == pytest.approx(0.0947)
    led = db.one("SELECT * FROM point_ledgers WHERE account_id = ?", (aid,))
    assert float(led["change"]) == pytest.approx(-0.0947)
    act = db.one("SELECT * FROM action_records WHERE account_id = ? AND action = 'qwen_tasks'", (aid,))
    assert act is not None and act["result"] == "failed" and act["gained_points"] == 0


def test_reconcile_api_route(monkeypatch):
    """POST /api/qwenwork/task-center/reconcile 走 reconcile_account 对账并返回汇总。"""
    aid = add_account()
    called = []
    def fake_reconcile(account_id, days=None):
        called.append((account_id, days))
        return {"account_id": account_id, "result": "ok", "reconciled": 1, "items": [{"task_id": "rw_x"}]}
    monkeypatch.setattr(qwen_tasks, "reconcile_account", fake_reconcile)
    with TestClient(app) as client:
        r = client.post("/api/qwenwork/task-center/reconcile", json={"account_id": aid, "days": 30})
        assert r.status_code == 200
        assert r.json()["reconciled"] == 1
        assert called == [(aid, 30)]
        assert client.post("/api/qwenwork/task-center/reconcile", json={}).status_code == 422
