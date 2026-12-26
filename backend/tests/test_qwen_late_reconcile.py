"""千问任务迟到对账：REWARD_WAIT / 会话超时之后才 COMPLETED 的记录，后续运行要把负净额改正为 reward-consumed。

背景（2026-12-26 生产库只读）：
- #46 的 rw_45eec5cc / rw_bd996455 在本地被「等待会话结束超时（300 秒）」判成 failed，各写了一条负消耗流水；
- 平台任务中心后来把两者都标成 COMPLETED（completion_rewards.points=30），但 _reconcile_today 只看当天，
  第二天及以后不会回扫，导致奖励永久留在账外。
本文件锁定：跨日对账必须按 session_id 对齐后原地改正同一条流水（不新增、不重复计），
并且同一 task_id 的更早失败尝试不能被后来另一次成功执行误补。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import Fake

from app import config, db, security
from app.adapters.factory import get_adapter
from app.db import init_db, reset_data
from app.services import qwen_tasks

CRED = {"token": "qw-token-1", "edition": "cn"}
TASKS = "/api/marketing/v1/campaigns/task-center/tasks"
RULES = "/api/marketing/v1/campaigns/task-center/task-rules"
RULE = RULES + "/6J4TCAQ4I5HSPY4OQSBIWPMHKZ"


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


def add_account() -> int:
    return db.insert("accounts", {
        "platform": "qwenwork", "alias": "千问迟到对账测试号", "status": "active",
        "credential_ref": security.encrypt(json.dumps(CRED)), "created_at": db.now()})


def use_fake(monkeypatch, fake):
    def build(a, dry_run=False, transport=None):
        return get_adapter("qwenwork", credential=security.decrypt(a["credential_ref"]),
                           dry_run=dry_run, transport=fake)
    monkeypatch.setattr(qwen_tasks.channel_service, "http_adapter", build)
    monkeypatch.setattr(qwen_tasks, "_sleep", lambda s: None)


def platform_task(tid: str, *, status="COMPLETED", points=30, session_id="", **extra):
    row = {"task_id": tid, "alias": "task-center", "name": "迟到完成的任务",
           "task_type": "EXECUTION", "task_status": "ENABLED", "can_execute": False,
           "status": status, "completion_rewards": {"points": points},
           "benefits": [{"benefit_type": "POINTS", "quantity": points, "period_type": "monthly_credits"}]}
    if session_id:
        row["session_id"] = session_id
    row.update(extra)
    return row


def tasks_body(*rows):
    return {"tasks": list(rows), "viewer_user_id": "u-1", "next_offset": None}


def quota_used_routes(task):
    """平台任务已 COMPLETED，但今天额度已用满：run_account 仍应先做迟到对账，再返回 already。"""
    return {
        ("GET", TASKS): [(200, tasks_body(task))],
        ("GET", RULES): [(200, {"items": [{"rule_id": "6J4TCAQ4I5HSPY4OQSBIWPMHKZ",
                                            "rule_type": "OFFICE_DAILY_PER_USER",
                                            "params": {"limit": 3}, "progress": {"used": 3}}]})],
        ("GET", RULE): [(200, {"rule_id": "6J4TCAQ4I5HSPY4OQSBIWPMHKZ",
                               "rule_type": "OFFICE_DAILY_PER_USER",
                               "params": {"limit": 3}, "progress": {"used": 3}})],
    }


def seed_unfinished(aid: int, day: str, task_id: str, *, status: str, consumed: float,
                    session_id: str, turn_id: str = "", reward: int = 30) -> int:
    qwen_tasks.save_record(aid, day, task_id, task_name="迟到完成的任务", status=status,
                           reward_points=reward, consumed_points=consumed, net_points=-consumed,
                           model="flash", session_id=session_id, turn_id=turn_id,
                           message="等待会话结束超时（300 秒）")
    ledger_id = db.insert("point_ledgers", {
        "account_id": aid, "ts": f"{day}T03:41:55.003979", "change": -consumed,
        "balance_after": 100, "reason": "task",
        "ref_id": f"qwen_tasks:{aid}:{day}:{task_id}", "note": f"千问办公任务中心 任务 {task_id}"})
    return int(ledger_id)


def test_late_completed_pending_record_is_reconciled_to_reward_minus_consumed(monkeypatch):
    """REWARD_WAIT 之后才 COMPLETED：昨天的 pending 负净额，今天的运行要原地改正为 +28.8。"""
    aid = add_account()
    yesterday = (config.today() - __import__("datetime").timedelta(days=1)).isoformat()
    task_id = "rw_late_pending"
    ledger_id = seed_unfinished(aid, yesterday, task_id, status="pending", consumed=1.2,
                                session_id="sess-late", turn_id="turn-late")
    routes = quota_used_routes(platform_task(task_id, session_id="sess-late"))
    # 平台最终账单比超时当时读到的部分账单更完整：2.5 而不是 1.2，对账必须用最终值
    routes[("GET", "/user/billings/sessions/sess-late/turns/turn-late/details")] = [
        (200, {"code": "ok", "data": {"transaction_amount": -2.5}})]
    fake = Fake(routes)
    use_fake(monkeypatch, fake)

    units = qwen_tasks.run_account(aid, {})

    assert units[0]["result"] == "already"      # 额度已满，不执行新任务
    rec = db.one("SELECT * FROM qwen_task_records WHERE account_id = ? AND task_id = ?", (aid, task_id))
    assert rec["status"] == "done" and rec["reward_points"] == 30
    assert rec["consumed_points"] == pytest.approx(2.5) and rec["net_points"] == pytest.approx(27.5)
    led = db.all("SELECT * FROM point_ledgers WHERE account_id = ? AND reason = 'task'", (aid,))
    assert len(led) == 1 and led[0]["id"] == ledger_id      # 同一条原地改正，不新增
    assert float(led[0]["change"]) == pytest.approx(27.5)
    act = db.one("SELECT * FROM action_records WHERE account_id = ? AND action = 'qwen_tasks' AND target = ?",
                 (aid, task_id))
    assert act is not None and act["result"] == "ok" and act["gained_points"] == 30
    detail = json.loads(act["detail_json"])
    assert detail["reconciled"] is True and detail["net_points"] == pytest.approx(27.5)


def test_late_completed_failed_session_timeout_is_reconciled(monkeypatch):
    """会话超时被误判 failed 的记录：平台后来 COMPLETED，同样要按 session 对齐补成 done。"""
    aid = add_account()
    yesterday = (config.today() - __import__("datetime").timedelta(days=1)).isoformat()
    task_id = "rw_late_failed"
    seed_unfinished(aid, yesterday, task_id, status="failed", consumed=1.3819,
                    session_id="sess-timeout", turn_id="turn-timeout")
    routes = quota_used_routes(platform_task(task_id, session_id="sess-timeout"))
    routes[("GET", "/user/billings/sessions/sess-timeout/turns/turn-timeout/details")] = [
        (200, {"code": "ok", "data": {"transaction_amount": -6.8449}})]
    fake = Fake(routes)
    use_fake(monkeypatch, fake)

    qwen_tasks.run_account(aid, {})

    rec = db.one("SELECT * FROM qwen_task_records WHERE account_id = ? AND task_id = ?", (aid, task_id))
    assert rec["status"] == "done" and rec["consumed_points"] == pytest.approx(6.8449)
    assert rec["net_points"] == pytest.approx(23.1551)
    led = db.all("SELECT * FROM point_ledgers WHERE account_id = ? AND reason = 'task'", (aid,))
    assert len(led) == 1 and float(led[0]["change"]) == pytest.approx(23.1551)


def test_reconcile_account_only_reads_platform_and_never_starts_tasks(monkeypatch):
    """手工补记入口只调 GET 任务列表，不允许发建会话 / 库存等写请求。"""
    aid = add_account()
    yesterday = (config.today() - __import__("datetime").timedelta(days=1)).isoformat()
    task_id = "rw_cli_reconcile"
    seed_unfinished(aid, yesterday, task_id, status="pending", consumed=1.0, session_id="sess-cli",
                    turn_id="turn-cli")
    fake = Fake({("GET", TASKS): [(200, tasks_body(platform_task(task_id, session_id="sess-cli")))],
                 ("GET", "/user/billings/sessions/sess-cli/turns/turn-cli/details"): [
                     (200, {"code": "ok", "data": {"transaction_amount": -1.0}})]})
    use_fake(monkeypatch, fake)

    out = qwen_tasks.reconcile_account(aid)

    assert out["result"] == "ok" and out["reconciled"] == 1
    assert all(req[0] == "GET" for req in fake.requests)      # 只有 GET，没有任务写请求
    rec = db.one("SELECT * FROM qwen_task_records WHERE account_id = ? AND task_id = ?", (aid, task_id))
    assert rec["status"] == "done" and rec["net_points"] == pytest.approx(29.0)


def test_write_ledger_update_non_last_row_keeps_historical_balance_after(monkeypatch):
    """对账更新非链尾流水时，只改 change，不用「当前最新余额」重算历史 balance_after。"""
    aid = add_account()
    day = (config.today() - __import__("datetime").timedelta(days=1)).isoformat()
    original_ts = f"{day}T03:41:55"
    first_id = db.insert("point_ledgers", {
        "account_id": aid, "ts": original_ts, "change": -1.2, "balance_after": 100,
        "reason": "task", "ref_id": f"qwen_tasks:{aid}:{day}:rw_x", "note": "任务"})
    last_id = db.insert("point_ledgers", {
        "account_id": aid, "ts": f"{day}T15:00:00", "change": 500, "balance_after": 600,
        "reason": "adjust", "ref_id": f"adjust:{aid}:{day}:1:1", "note": "余额校准"})

    qwen_tasks._write_ledger(aid, day, "rw_x", 28.8)

    first = db.one("SELECT * FROM point_ledgers WHERE id = ?", (first_id,))
    last = db.one("SELECT * FROM point_ledgers WHERE id = ?", (last_id,))
    assert float(first["change"]) == pytest.approx(28.8)
    assert float(first["balance_after"]) == pytest.approx(100)      # 历史链尾值保持不动
    assert str(first["ts"]).startswith(original_ts)                  # 原执行时间不被补记时刻覆盖
    assert float(last["change"]) == pytest.approx(500) and float(last["balance_after"]) == pytest.approx(600)


def test_late_reconcile_skips_older_attempt_when_platform_session_is_a_later_run(monkeypatch):
    """同一个 task_id 前一天失败、后一天重跑成功：前一天的记录不能被后一次 session 误补。"""
    aid = add_account()
    yesterday = (config.today() - __import__("datetime").timedelta(days=1)).isoformat()
    task_id = "rw_repeat"
    seed_unfinished(aid, yesterday, task_id, status="failed", consumed=1.5,
                    session_id="sess-old-attempt")
    fake = Fake(quota_used_routes(platform_task(task_id, session_id="sess-new-attempt")))
    use_fake(monkeypatch, fake)

    qwen_tasks.run_account(aid, {})

    rec = db.one("SELECT * FROM qwen_task_records WHERE account_id = ? AND task_id = ?", (aid, task_id))
    assert rec["status"] == "failed" and rec["net_points"] == pytest.approx(-1.5)
    led = db.all("SELECT * FROM point_ledgers WHERE account_id = ? AND reason = 'task'", (aid,))
    assert len(led) == 1 and float(led[0]["change"]) == pytest.approx(-1.5)
