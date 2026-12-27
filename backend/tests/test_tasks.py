"""任务体系的测试：run_action 统一入口、每日幂等、阶梯补跑、成长中心的只查不做与写请求额度、任务接口。

阶梯补跑的验收口径（docs/PLAN-github-fusion.md 的 P2）：配置"08:00 签到 + 22:00 前按阶梯补跑"，
模拟首轮 cooldown，下一阶梯自动补成功。平台响应一律用本地回放（helpers.Fake / Mock 适配器），不联网。
"""
import json
import os
import threading
import time
from datetime import datetime, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import Fake, demo
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters.factory import get_adapter
from app.db import init_db, reset_data
from app.main import app
from app.services import channel_service
from app.services import checkin_service as cs, credential_service as creds, growth_policy, runner
from app.services import task_service as ts

STATUS = ("POST", "/trae/api/v2/ug/checkin_credits/status")
CLAIM = ("POST", "/trae/api/v2/ug/checkin_credits/claim")
ENTITLE = ("POST", "/trae/api/v2/pay/user_current_entitlement_list")
WB_STATUS = ("POST", "/v2/billing/meter/checkin-activity-status")
WB_CLAIM = ("POST", "/v2/billing/meter/daily-checkin")
WB_RESOURCE = ("POST", "/billing/meter/get-user-resource-summary")
WB_CHANCES = ("GET", "/v2/activity/growth/lottery/chances")
WB_DRAW = ("POST", "/v2/activity/growth/lottery/draw")
TRA = {"token": "t1", "device_id": "1234567890123456"}
WB = {"accessToken": "a1", "refreshToken": "r1", "uid": "u1", "domain": "codebuddy.cn"}
UNCHECKED = {"code": 0, "checked_in": False, "credits": 200, "enable": True}
CHECKED = {"code": 0, "checked_in": True, "enable": True}
WB_OPEN = {"code": 0, "data": {"active": True, "today_checked_in": False, "daily_credit": 100}}
DEMO = {"points": 100, "signin_points": 10}
# 首轮：探测和签到各查一次状态都不通；补跑：探测 → 余额 → 查状态 → 领取 → 回查 → 余额
LADDER_FAKE = lambda: Fake({  # noqa: E731
    STATUS: [(503, "busy"), (503, "busy"), (200, UNCHECKED), (200, UNCHECKED), (200, CHECKED)],
    CLAIM: [(200, {"code": 0, "data": {"points": 200}})],
    ENTITLE: [(200, {"code": 0, "data": {"usage_summary": {"total_amount": 1000, "consumed_amount": 0}}}),
              (200, {"code": 0, "data": {"usage_summary": {"total_amount": 1000, "consumed_amount": 0}}}),
              (200, {"code": 0, "data": {"usage_summary": {"total_amount": 1200, "consumed_amount": 0}}})]})


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


@pytest.fixture(autouse=True)
def _no_inner_checkin_backoff(monkeypatch):
    """这个文件验的是任务级补跑阶梯（5 / 15 / 30 / 60 分钟）。

    签到内的退避重试（2026-12-28 新增）会让「首轮失败」当场再试、把 pending 吃掉，
    两层叠在一起就测不清阶梯了；签到内重试由 test_checkin_retry.py 单独覆盖，这里关掉
    （等价于把次数上限设成 1，即加退避之前的行为）。
    """
    from app.services import settings as st

    original_get = st.get
    monkeypatch.setattr(st, "get", lambda key: 1 if key == "checkin_retry_attempts" else original_get(key))


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


@pytest.fixture()
def jobs(monkeypatch):
    """记下调度器想挂 / 想撤的补跑作业，不真的挂：测试里不跑后台定时器。"""
    calls = []
    monkeypatch.setattr(ts.scheduler, "schedule_retry",
                        lambda task_id, when: calls.append(("schedule" if when else "cancel", task_id, when)))
    monkeypatch.setattr(ts.scheduler, "_add_retry_job", lambda task_id, when: calls.append(("add", task_id, when)))
    monkeypatch.setattr(ts.scheduler, "remove_retry_job", lambda task_id: calls.append(("remove", task_id, None)))
    return calls


@pytest.fixture()
def clock(monkeypatch):
    """固定"现在"：阶梯补跑算的都是相对这个时刻。"""
    now = {"t": datetime(2026, 12, 13, 8, 0, 0)}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    return now


def route_all(monkeypatch, fake):
    """编排、凭据服务、runner 里构造出来的每个适配器都走回放器：它们统一经 channel_service 构造，换这一处就够。"""
    factory = lambda platform, credential, dry_run, transport=None: get_adapter(  # noqa: E731
        platform, credential, dry_run, transport=fake)
    monkeypatch.setattr(channel_service, "get_adapter", factory)


def add(platform, cred, alias=None):
    return db.insert("accounts", {
        "platform": platform, "alias": alias or f"{platform}-号", "status": "active",
        "credential_ref": security.encrypt(json.dumps(demo(cred))), "created_at": db.now()})


def task_row(actions, **extra):
    return db.insert("tasks", {"name": "测试任务", "cron": "0 8 * * *", "enabled": 1,
                               "adapter_actions": json.dumps(actions), "created_at": db.now(), **extra})


def ledger():
    return [(r["change"], r["reason"], r["balance_after"]) for r in db.all("SELECT * FROM point_ledgers ORDER BY id")]


def last_run(task_id):
    return db.one("SELECT * FROM task_runs WHERE task_id = ? ORDER BY id DESC", (task_id,))


# ---------------------------------------------------------------- 阶梯补跑
def test_ladder_retries_after_cooldown_and_succeeds_on_the_next_step(client, clock, monkeypatch, jobs):
    """P2 验收：08:00 签到，22:00 前按阶梯补跑；首轮被限流，5 分钟后的第一阶梯自动补成功。"""
    route_all(monkeypatch, LADDER_FAKE())
    account_id = add("trae", TRA)
    task = client.post("/api/tasks", json={
        "name": "每日签到", "cron": "0 8 * * *", "adapter_actions": [{"platform": "all", "action": "checkin"}]}).json()
    assert task["options"] == {"stagger": [5, 15, 30, 60], "deadline": "22:00"} and task["retry_at"] is None

    first = client.post(f"/api/tasks/{task['id']}/run").json()
    assert first["message"] == "执行完成：failed，1 项将于 08:05 补跑"
    r = first["data"]
    assert (r["status"], r["ok"], r["failed"], r["pending"], r["retry_at"]) == ("failed", 0, 1, 1, "2026-12-13T08:05:00")
    assert "[WAIT] trae-号/trae 签到: 状态查询未成功（HTTP 503），本轮不发起领取，稍后自动重试，5 分钟后可再试" in r["log"]
    assert "待补跑 1 项：08:05 做第 1/4 次补跑" in r["log"]
    assert jobs == [("schedule", task["id"], datetime(2026, 12, 13, 8, 5))]
    assert db.one("SELECT result, attempts FROM checkin_records")[:] == ("cooldown", 1)
    assert ledger() == []            # 被限流的那一轮没有积分流水

    clock["t"] = datetime(2026, 12, 13, 8, 5, 20)
    ts.scheduler._retry_job(task["id"])      # 调度器到点后调用的就是它
    run = last_run(task["id"])
    assert (run["status"], run["kind"], run["step"], run["retry_at"]) == ("success", "retry", 1, None)
    assert db.one("SELECT result, attempts FROM checkin_records")[:] == ("ok", 2)     # 同一条记录原地更新
    assert ledger() == [(200, "signin", 1200)]
    assert db.one("SELECT retry_at, retry_step FROM tasks")[:] == (None, 0)
    assert jobs[-1] == ("cancel", task["id"], None)

    runs = client.get(f"/api/tasks/{task['id']}/runs").json()
    assert [(x["kind"], x["step"], x["status"], x["retry_at"]) for x in runs] == [
        ("retry", 1, "success", None), ("schedule", 0, "failed", "2026-12-13T08:05:00")]
    assert runs[1]["results"][0]["result"] == "cooldown" and runs[0]["results"][0]["gained_points"] == 200


def test_ladder_waits_out_the_platform_cooldown(client, clock, monkeypatch, jobs):
    """Trae 的 9074 要等 55 分钟：下一阶梯取"阶梯间隔"和"平台冷却"里更晚的那个，冷却期内不再发请求。"""
    fake = Fake({STATUS: [(200, UNCHECKED)], CLAIM: [(200, {"code": 9074})], ENTITLE: [(200, {"code": 0, "data": {}})]})
    route_all(monkeypatch, fake)
    add("trae", TRA)
    task_id = task_row([{"platform": "all", "action": "checkin"}])
    r = ts.run_task(task_id)
    assert (r["pending"], r["retry_at"]) == (1, "2026-12-13T08:55:00")
    assert "55 分钟后可再试" in r["log"] and jobs == [("schedule", task_id, datetime(2026, 12, 13, 8, 55))]


def test_ladder_stops_at_the_deadline_and_after_the_last_step(client, clock):
    failing = add("doubao", {**DEMO, "fail": True})
    task_id = task_row([{"platform": "all", "action": "checkin"}])

    clock["t"] = datetime(2026, 12, 13, 21, 50)
    assert ts.run_task(task_id)["retry_at"] == "2026-12-13T21:55:00"
    clock["t"] = datetime(2026, 12, 13, 21, 56)
    r = ts.run_task(task_id)
    assert r["retry_at"] is None and "已过补跑截止时间 22:00，今天不再补跑" in r["log"]

    clock["t"] = datetime(2026, 12, 13, 8, 0)
    outs = [ts.run_task(task_id, kind="retry", step=step) for step in (1, 2, 3)]
    assert [o["retry_at"] for o in outs] == ["2026-12-13T08:15:00", "2026-12-13T08:30:00", "2026-12-13T09:00:00"]
    final = ts.run_task(task_id, kind="retry", step=4)
    assert final["retry_at"] is None and "补跑次数已用完" in final["log"]
    assert db.one("SELECT attempts FROM checkin_records WHERE account_id = ?", (failing,))["attempts"] == 6   # 两次手动 + 四轮补跑


def test_custom_ladder_options(clock):
    failing = add("doubao", {**DEMO, "fail": True})
    task_id = task_row([{"platform": "all", "action": "checkin"}],
                       options_json=json.dumps({"stagger": [10, 20], "deadline": "08:12"}))
    assert ts.run_task(task_id)["retry_at"] == "2026-12-13T08:10:00"
    clock["t"] = datetime(2026, 12, 13, 8, 10)
    r = ts.run_task(task_id, kind="retry", step=1)
    # 第二轮按 20 分钟算落在 08:30，过了 08:12 的截止时间，所以不再排
    assert r["retry_at"] is None and "已过补跑截止时间 08:12" in r["log"] and "第 1/2 次补跑" in r["log"]
    assert db.one("SELECT attempts FROM checkin_records WHERE account_id = ?", (failing,))["attempts"] == 2


def test_retry_only_reruns_what_is_still_pending(client, clock, monkeypatch):
    fake = LADDER_FAKE()
    route_all(monkeypatch, fake)
    limited, demo = add("trae", TRA, alias="限流号"), add("doubao", DEMO, alias="演示号")
    task_id = task_row([{"platform": "all", "action": "checkin"}])
    first = ts.run_task(task_id)
    assert (first["status"], first["ok"], first["failed"], first["pending"]) == ("partial", 1, 1, 1)

    before = len(fake.requests)
    ts.scheduler._retry_job(task_id)
    log = last_run(task_id)["log"]
    assert "完成: 成功1 失败0 共1（另有 1 项当天已有结论，未重复执行）" in log and "[OK] 演示号" not in log
    assert len(fake.requests) > before                               # 只有被限流的那个账号又跑了一遍
    attempts = {r["account_id"]: r["attempts"] for r in db.all("SELECT account_id, attempts FROM checkin_records")}
    assert attempts == {limited: 2, demo: 1}


def test_second_same_day_run_marks_what_it_did_not_rerun(client):
    """当天再跑一遍：已有结论的记 SKIP 且不再写积分，只查不做的记 DRY，免得看成又领了一遍。"""
    add("doubao", DEMO, alias="演示号")
    task_id = task_row([{"platform": "all", "action": "checkin"}, {"platform": "all", "action": "growth"}])
    first = ts.run_task(task_id)["log"]
    assert "[OK] 演示号/doubao 签到: 签到成功（+10）" in first
    assert "[OK] 演示号/doubao 成长中心·任务领奖: 任务领奖成功（+15）" in first
    assert "[DRY] 演示号/doubao 成长中心·补登卡: 补登卡：有可处理的内容（只查不做）" in first

    second = ts.run_task(task_id)
    assert [line.split("[SKIP] ", 1)[1] for line in second["log"].splitlines() if "[SKIP]" in line] == [
        "演示号/doubao 签到: 今日已签到（幂等跳过）",
        "演示号/doubao 成长中心·任务领奖: 任务领奖成功",
        "演示号/doubao 成长中心·小程序任务: 小程序任务成功",
        "演示号/doubao 成长中心·活动任务: 活动任务成功",
        "演示号/doubao 成长中心·礼包与补偿: 礼包与补偿成功",
        "演示号/doubao 成长中心·Buddy 旅行: Buddy 旅行成功",
    ]
    assert "[DRY] 演示号/doubao 成长中心·补登卡" in second["log"] and "[OK]" not in second["log"]
    assert "[DRY] 演示号/doubao 成长中心·领养 Buddy" in second["log"]
    assert "另有 6 项当天已有结论，未重复执行" in second["log"]
    assert [u["skipped"] for u in second["results"]] == [True, True, True, True, True, True, False, False, False, False, False]
    assert len(db.all("SELECT * FROM point_ledgers")) == 6       # 两遍跑下来只记了第一遍的六笔


def test_pending_retry_is_restored_after_restart(monkeypatch, jobs):
    clock_now = datetime(2026, 12, 13, 8, 0)
    monkeypatch.setattr(config, "now", lambda: clock_now)
    monkeypatch.setattr(ts.scheduler, "_running", True)
    task_id = task_row([{"platform": "all", "action": "checkin"}], retry_at="2026-12-13T08:05:00", retry_step=1)

    assert ts.scheduler._restore_retry(db.one("SELECT * FROM tasks")) == "2026-12-13T08:05:00"
    assert jobs == [("add", task_id, datetime(2026, 12, 13, 8, 5))]
    # 关机错过了补跑时间：启动时立即补
    db.update("tasks", task_id, {"retry_at": "2026-12-13T07:30:00"})
    ts.scheduler._restore_retry(db.one("SELECT * FROM tasks"))
    assert jobs[-1] == ("add", task_id, clock_now)
    # 别的日期遗留的补跑作废
    db.update("tasks", task_id, {"retry_at": "2026-12-12T23:50:00"})
    assert ts.scheduler._restore_retry(db.one("SELECT * FROM tasks")) is None and len(jobs) == 2


def test_pending_retry_can_be_cancelled(client, clock, monkeypatch, jobs):
    route_all(monkeypatch, LADDER_FAKE())
    add("trae", TRA)
    task_id = task_row([{"platform": "all", "action": "checkin"}])
    ts.run_task(task_id)
    # 改任务会重建调度，待执行的补跑跟着恢复
    client.put(f"/api/tasks/{task_id}", json={"name": "改名"})
    assert ("add", task_id, datetime(2026, 12, 13, 8, 5)) in jobs
    task = client.delete(f"/api/tasks/{task_id}/retry").json()
    assert (task["retry_at"], task["name"]) == (None, "改名") and jobs[-1] == ("remove", task_id, None)
    assert db.one("SELECT retry_step FROM tasks")["retry_step"] == 0


def test_second_run_while_busy_is_rejected(client):
    t = client.post("/api/tasks", json={"name": "t", "cron": "0 8 * * *",
                                        "adapter_actions": [{"platform": "all", "action": "checkin"}]}).json()
    lock = ts._task_lock(t["id"])
    lock.acquire()
    try:
        assert client.post(f"/api/tasks/{t['id']}/run").status_code == 409
    finally:
        lock.release()
    assert client.post(f"/api/tasks/{t['id']}/run").status_code == 200


# ---------------------------------------------------------------- 每日幂等与各动作
def test_growth_is_idempotent_per_day(client):
    account_id = add("doubao", DEMO)
    task_id = task_row([{"platform": "doubao", "action": "growth"}])
    first = ts.run_task(task_id)
    assert [u["target"] for u in first["results"]] == [
        "tasks", "mp_tasks", "activities", "gifts", "travel", "buddy_adopt", "buddy_box",
        "makeup_card", "streak_exchange", "blind_box"]
    assert (first["status"], first["ok"], first["failed"]) == ("success", 10, 0)
    # buddy_adopt 默认只查不做；它排在 travel 之后，不影响前面各项的落账顺序
    assert sorted(ledger()) == [(10, "growth", 25), (15, "growth", 15), (20, "growth", 45),
                                (20, "growth", 95), (30, "growth", 75)]
    assert db.scalar("SELECT COUNT(*) FROM action_records") == 5        # 只查不做/没到账的子项不落记录

    second = ts.run_task(task_id)
    assert second["skipped"] == 5 and all(u["skipped"] for u in second["results"][:5])
    assert len(ledger()) == 5 and db.scalar("SELECT COUNT(*) FROM action_records") == 5


def test_growth_write_cap_is_counted_per_account_per_day(client, clock):
    growth_policy.update({"daily_write_cap": 3})
    account_id = add("doubao", DEMO)
    task_id = task_row([{"platform": "doubao", "action": "growth"}])
    by = {u["target"]: u for u in ts.run_task(task_id)["results"]}
    assert (by["tasks"]["result"], by["tasks"]["writes"]) == ("ok", 2)
    # 额度只剩 1：小程序任务要 2 个写请求 → 写请求上限；活动任务只要 1 个 → 照常执行；之后的要写请求的项都被拦下
    assert (by["mp_tasks"]["result"], by["mp_tasks"]["code"], by["mp_tasks"]["retry_after"]) == ("cooldown", "write_cap", 16 * 3600)
    assert (by["activities"]["result"], by["activities"]["writes"]) == ("ok", 1)
    assert by["gifts"]["result"] == "cooldown" and by["travel"]["result"] == "cooldown"
    assert by["blind_box"]["result"] == "already"                       # 只查不做的子项照常查询，不占额度
    assert [row[:2] for row in ledger()] == [(15, "growth"), (20, "growth")]
    assert db.scalar("SELECT SUM(writes) FROM action_records") == 3

    by = {u["target"]: u for u in ts.run_task(task_id)["results"]}      # 已了结的跳过，没了的仍被上限拦着
    assert (by["gifts"]["result"], by["tasks"]["skipped"]) == ("cooldown", True)
    assert ts.run_task(task_id)["retry_at"] is None                     # 额度第二天才重置，今天不再补跑


def test_action_the_platform_does_not_have_is_skipped_not_failed(client):
    account_id = add("trae", TRA)        # Trae 的真实适配器没有成长中心：不发任何请求
    unit = runner.run_action(account_id, "growth")[0]
    assert (unit["result"], unit["code"]) == ("unsupported", "unsupported") and "没有「成长中心」" in unit["message"]
    assert runner.run_action(account_id, "claim")[0]["result"] == "unsupported"
    task_id = task_row([{"platform": "all", "action": "growth"}, {"platform": "all", "action": "claim"}])
    r = ts.run_task(task_id)
    assert (r["status"], r["ok"], r["failed"]) == ("success", 2, 0) and db.scalar("SELECT COUNT(*) FROM action_records") == 0


def test_reconcile_is_another_idempotent_checkin_pass(client):
    done = add("doubao", DEMO)
    runner.run_action(done, "checkin")
    unit = runner.run_action(done, "reconcile")[0]
    assert (unit["result"], unit["action"], unit["skipped"]) == ("already", "reconcile", True)
    # 早上失败的账号，凭据修好之后由巡检补上
    broken = add("doubao", {**DEMO, "fail": True}, alias="失败号")
    assert runner.run_action(broken, "checkin")[0]["result"] == "failed"
    db.update("accounts", broken, {"credential_ref": json.dumps(demo(DEMO))})
    unit = runner.run_action(broken, "reconcile")[0]
    assert (unit["result"], unit["skipped"]) == ("ok", False) and len(ledger()) == 2


def test_balance_sync_calibrates_the_local_ledger(client):
    account_id = add("doubao", {**DEMO, "expire_in_days": 5, "expire_points": 40})
    cs.run_checkin(account_id)                                            # 本地余额 110
    db.update("accounts", account_id, {"credential_ref": json.dumps(demo(
        {"points": 90, "expire_in_days": 2, "expire_points": 40}))})       # 在别处花掉 20，且过期日提前了
    unit = runner.run_action(account_id, "balance_sync")[0]
    assert (unit["result"], unit["detail"]["points"]) == ("ok", 90)
    assert ledger() == [(10, "signin", 110), (-20, "adjust", 90)]
    assert cs.last_known_points(account_id) == (True, 90)
    assert {r["expire_at"] for r in db.all("SELECT expire_at FROM point_expiries")} == {
        (config.today() + timedelta(days=5)).isoformat(), (config.today() + timedelta(days=2)).isoformat()}
    # 补跑里：当天已经同步成功过的不再查
    assert runner.run_action(account_id, "balance_sync", only_pending=True)[0]["skipped"] is True
    assert [(r["action"], r["result"]) for r in db.all(
        "SELECT action, result FROM action_records WHERE account_id = ?", (account_id,))] == [("balance_sync", "ok")]


def test_lottery_action_draws_once_a_day_per_lottery(client):
    account_id = add("doubao", DEMO)
    cs.run_checkin(account_id)                                            # 余额 110
    lottery_id = db.insert("lotteries", {
        "platform": "doubao", "name": "测试抽奖", "cost_points": 10, "enabled": 1,
        "prizes": json.dumps([{"name": "+5 积分", "weight": 100}]), "created_at": db.now()})
    task_id = task_row([{"platform": "doubao", "action": "lottery"}])
    first = ts.run_task(task_id)["results"][0]
    assert (first["result"], first["target"], first["target_name"], first["gained_points"]) == (
        "ok", str(lottery_id), f"测试抽奖（#{lottery_id}）", -5)
    ts.run_task(task_id)
    assert db.scalar("SELECT COUNT(*) FROM lottery_records") == 1 and ledger() == [(10, "signin", 110), (-5, "lottery", 105)]


def test_lottery_action_managed_platform_records_no_chances_as_already(client, monkeypatch):
    """平台真实抽奖（百度搭子）：次数用完记 already 终态，当天不再请求，也不动本地积分流水。"""
    from app.adapters.base import AdapterResult
    account_id = add("badazi", {"cookie": "c=1", "csrf": "x"})
    db.insert("lotteries", {"platform": "badazi", "name": "百度搭子积分抽奖", "cost_points": 0, "enabled": 1,
                            "prizes": "[]", "created_at": db.now()})
    calls = []

    class Stub:
        capabilities = ("probe", "checkin", "balance", "lottery")
        platform_name = "百度搭子"

        def lottery_status(self):
            return {"ok": True, "supported": True, "remaining_draws": 0}

        def lottery(self, lottery=None):
            calls.append(lottery)
            return AdapterResult(result="already", code="no_draws", message="今日没有抽奖次数了",
                                 detail={"remaining_draws": 0})

    monkeypatch.setattr(channel_service, "build", lambda a, dry_run=False: Stub())
    first = runner.run_action(account_id, "lottery")[0]
    assert (first["result"], first["code"], first["message"]) == ("already", "no_draws", "今日没有抽奖次数了")
    again = runner.run_action(account_id, "lottery")[0]
    assert again["skipped"] is True and len(calls) == 1
    assert ledger() == []


def test_ensure_daily_lottery_backfills_only_pristine_default_task(client):
    from app import seed
    assert seed.ensure_daily_lottery() == []          # 没有启用中的平台抽奖活动：不动任何任务
    add("badazi", {"cookie": "c=1", "csrf": "x"})
    assert seed.ensure_platform_lotteries()           # 有百度搭子账号 → 建「百度搭子积分抽奖」
    default_id = db.insert("tasks", {"name": "每日全平台签到", "cron": "0 8 * * *", "enabled": 1,
                                     "adapter_actions": json.dumps(seed.DEFAULT_CHECKIN_ACTIONS),
                                     "created_at": db.now()})
    edited_id = db.insert("tasks", {"name": "我自己改的", "cron": "0 9 * * *", "enabled": 1,
                                    "adapter_actions": json.dumps([{"platform": "all", "action": "checkin"},
                                                                   {"platform": "all", "action": "expire_check"}]),
                                    "created_at": db.now()})
    assert seed.ensure_daily_lottery() == [default_id]
    assert seed.ensure_daily_lottery() == []          # 幂等
    actions = db.loads(db.one("SELECT adapter_actions FROM tasks WHERE id = ?", (default_id,))["adapter_actions"], [])
    assert actions == [{"platform": "all", "action": "checkin"}, {"platform": "all", "action": "lottery"}]
    untouched = db.loads(db.one("SELECT adapter_actions FROM tasks WHERE id = ?", (edited_id,))["adapter_actions"], [])
    assert untouched == [{"platform": "all", "action": "checkin"}, {"platform": "all", "action": "expire_check"}]


def test_seed_default_checkin_task_includes_daily_lottery(client):
    from app import seed
    reset_data()
    seed.seed()
    assert seed.DEFAULT_CHECKIN_ACTIONS == [{"platform": "all", "action": "checkin"}]
    actions = db.loads(db.scalar("SELECT adapter_actions FROM tasks WHERE name = '每日全平台签到'"), [])
    assert actions == [{"platform": "all", "action": "checkin"}, {"platform": "all", "action": "lottery"}]


def test_restricted_and_channel_blocked_are_final_for_the_day(client, monkeypatch):
    for reply, result in (((403, {"code": 11140, "msg": "account restricted"}), "restricted"),
                          ((200, {"code": "11-128"}), "channel_blocked")):
        reset_data()
        fake = Fake({WB_STATUS: [(200, WB_OPEN)], WB_RESOURCE: [(200, {"code": 0, "data": {"TotalCredits": 50}})],
                     WB_CLAIM: [reply]})
        route_all(monkeypatch, fake)
        account_id = add("workbuddy", WB)
        assert cs.run_checkin(account_id)["result"] == result
        assert cs.run_checkin(account_id)["result"] == result and len(fake.requests) == 4     # 第二次不再发请求
        r = ts.run_task(task_row([{"platform": "all", "action": "checkin"}]))
        assert (r["status"], r["pending"], r["retry_at"]) == ("failed", 0, None)            # 不进补跑阶梯
        overview = cs.account_overview(account_id)
        assert overview["fail_list"][0]["result"] == result
        assert client.get(f"/api/accounts/{account_id}").json()["status"] == ("restricted" if result == "restricted" else "active")


# ---------------------------------------------------------------- 只查不做
def test_inspect_only_item_cannot_be_executed(client, monkeypatch):
    """P2 验收：设成"只查不做"的成长中心动作，后端拒绝写请求。"""
    fake = Fake({WB_CHANCES: [(200, {"code": 0, "data": {"balance": 2}})],
                 WB_DRAW: [(200, {"code": 0, "data": {"prize_name": "+10 积分"}})]})
    route_all(monkeypatch, fake)
    account_id = add("workbuddy", WB)
    run = lambda body: client.post(f"/api/accounts/{account_id}/actions/run", json={"action": "growth", **body})  # noqa: E731

    denied = run({"items": ["blind_box"], "mode": "auto"})
    assert denied.status_code == 422 and "「开盲盒」是只查不做" in denied.json()["detail"]
    assert fake.requests == [] and db.scalar("SELECT COUNT(*) FROM action_records") == 0     # 拒绝在先，一个请求都没发
    task = client.post("/api/tasks", json={"name": "t", "cron": "0 8 * * *", "adapter_actions": [
        {"platform": "workbuddy", "action": "growth", "options": {"items": {"blind_box": "auto"}}}]})
    assert task.status_code == 422 and "任务里不能设为「自动执行」" in task.json()["detail"]

    looked = run({"items": ["blind_box"], "mode": "inspect"}).json()["data"][0]
    assert (looked["result"], looked["writes"], looked["detail"]["actionable"]) == ("already", 0, True)
    assert [r[2] for r in fake.requests] == [WB_CHANCES[1]] and "有 2 次抽奖机会" in looked["message"]
    assert db.scalar("SELECT COUNT(*) FROM action_records") == 0                            # 只查不落记录

    client.put("/api/actions/growth", json={"items": {"blind_box": "auto"}})
    done = run({"items": ["blind_box"], "mode": "auto"}).json()["data"][0]
    assert (done["result"], done["writes"]) == ("ok", 1) and [r[2] for r in fake.requests][-1] == WB_DRAW[1]
    record = client.get(f"/api/accounts/{account_id}/actions").json()
    assert [(r["action"], r["target"], r["result"], r["writes"]) for r in record] == [("growth", "blind_box", "ok", 1)]


def test_growth_policy_is_the_ceiling_for_tasks(client):
    saved = client.put("/api/actions/growth", json={"items": {"travel": "inspect", "tasks": "off"}, "daily_write_cap": 30}).json()
    assert {i["key"]: i["mode"] for i in saved["items"]} == {
        "tasks": "off", "mp_tasks": "auto", "activities": "auto", "gifts": "auto",
        "travel": "inspect", "buddy_adopt": "inspect", "buddy_box": "inspect", "makeup_card": "inspect",
        "streak_exchange": "inspect", "blind_box": "inspect"}
    assert saved["daily_write_cap"] == 30 and client.get("/api/actions").json()["growth"]["daily_write_cap"] == 30
    # 任务只能比全局设置更保守：可以把自动的降成只查，不能把只查的升成自动
    ok = client.post("/api/tasks", json={"name": "t", "cron": "0 8 * * *", "adapter_actions": [
        {"platform": "all", "action": "growth", "options": {"items": {"blind_box": "inspect"}}}]})
    assert ok.status_code == 200
    account_id = add("doubao", DEMO)
    task_id = task_row([{"platform": "doubao", "action": "growth", "options": {"items": {"blind_box": "inspect"}}}])
    assert [u["target"] for u in ts.run_task(task_id)["results"]] == ["blind_box"]          # 点了名就只跑点名的
    assert client.post(f"/api/accounts/{account_id}/actions/run",
                       json={"action": "growth", "items": ["travel"], "mode": "auto"}).status_code == 422
    closed = client.post(f"/api/accounts/{account_id}/actions/run",
                         json={"action": "growth", "items": ["tasks"], "mode": "policy"})
    assert closed.status_code == 422 and "都已关闭" in closed.json()["detail"]


def test_growth_policy_api_validates_input(client):
    for body, word in (({"items": {"nope": "auto"}}, "未知的成长中心子项"),
                       ({"items": {"blind_box": "sometimes"}}, "只能是"),
                       ({"daily_write_cap": 0}, "1–200"), ({"daily_write_cap": True}, "1–200"),
                       ({"daily_write_cap": 201}, "1–200"), ({"foo": 1}, "未知的设置项")):
        r = client.put("/api/actions/growth", json=body)
        assert r.status_code == 422 and word in r.json()["detail"], body
    assert client.get("/api/actions").json()["growth"]["daily_write_cap"] == 20


def test_community_checkin_action_persists_draw_records(client, monkeypatch):
    """F119：社区打卡动作走 runner——每次抽奖结果落进 action_records.detail_json，社区奖励不进积分流水；
    当天已了结后再跑不重复请求（幂等）。"""
    from app.adapters import session_quota
    monkeypatch.setattr(session_quota.XiaoHuanXiongAdapter, "_winter_today", staticmethod(lambda: "2026-12-23"))
    c = "/api/web/community/v1"
    cal = {"biz_code": "success", "data": {"activity_status": "active", "cycles": [{
        "cycle_index": 2, "cycle_start": "2026-12-21", "cycle_end": "2026-12-27", "makeup_used": 0,
        "makeup_limit": 2, "days": [{"date": "2026-12-22", "status": "missed"},
                                    {"date": "2026-12-23", "status": "checked_auto"}]}]}}
    fake = Fake({
        ("GET", c + "/winter/consent"): [(200, {"biz_code": "success", "data": {"accepted": True}})],
        ("GET", c + "/activities/2026-winter/checkin/calendar"): [(200, cal)],
        ("GET", c + "/activities/2026-winter/me/assets"): [
            (200, {"biz_code": "success", "data": {"draw_count": 1, "nut_balance": 44, "remaining_makeup_quota": 0}}),
            (200, {"biz_code": "success", "data": {"draw_count": 0, "nut_balance": 52, "remaining_makeup_quota": 0}})],
        ("GET", c + "/winter/checkin/rewards"): [(200, {"biz_code": "success", "data": []})],
        ("POST", c + "/activities/2026-winter/lottery/draw"): [(200, {"biz_code": "success", "data": {
            "prize_name": "坚果 ×8", "prize_type": "nut", "sector_code": "nut_8",
            "draw_count": 0, "nut_balance": 52}})],
    })
    route_all(monkeypatch, fake)
    aid = add("xiaohuanxiong", {"cookie": "raccoon_token=x"}, "社区打卡")
    units = runner.run_action(aid, "community_checkin", force=True)
    assert units[0]["result"] == "already" and units[0]["action"] == "community_checkin"
    row = db.one("SELECT * FROM action_records WHERE account_id = ? AND action = 'community_checkin'", (aid,))
    assert row and row["result"] == "already" and row["writes"] == 1
    detail = db.loads(row["detail_json"], {})
    assert detail["today_checked_in"] is True and detail["draw_count"] == 0 and detail["nut_balance"] == 52
    assert [d["prize"] for d in detail["draws"]] == ["坚果 ×8"]
    assert detail["draws"][0]["prize_type"] == "nut" and detail["draws"][0]["at"]
    assert db.scalar("SELECT COUNT(*) FROM point_ledgers WHERE account_id = ?", (aid,)) == 0   # 社区奖励不进积分流水
    seen = len(fake.requests)
    again = runner.run_action(aid, "community_checkin")
    assert again[0]["skipped"] is True and len(fake.requests) == seen


# ---------------------------------------------------------------- 接口
def test_action_catalog(client):
    cat = client.get("/api/actions").json()
    actions = {a["key"]: a for a in cat["actions"]}
    assert list(actions) == ["checkin", "reconcile", "balance_sync", "claim", "community_checkin", "growth",
                             "lottery", "qwen_tasks", "xhx_tasks", "expire_check"]
    assert actions["growth"]["platforms"] == ["workbuddy"]
    assert actions["claim"]["platforms"] == ["doubao", "workbuddy"]
    assert actions["community_checkin"]["platforms"] == ["xiaohuanxiong"]
    assert actions["community_checkin"]["scope"] == "account"
    assert actions["checkin"]["platforms"] == ["badazi", "codearts", "doubao", "lingxi", "loomy", "minimax",
                                                "officeace", "qoder", "trae", "workbuddy", "xiaohuanxiong",
                                                "youdao", "zhipu"]
    # 补签走的就是签到；抽奖看有没有启用的活动、过期检查是全局的：这两个不看适配器
    assert actions["reconcile"]["platforms"] == actions["checkin"]["platforms"]
    assert actions["lottery"]["platforms"] is None and actions["expire_check"]["platforms"] is None
    assert actions["qwen_tasks"]["platforms"] is None and actions["qwen_tasks"]["scope"] == "account"
    assert actions["xhx_tasks"]["platforms"] is None and actions["xhx_tasks"]["scope"] == "account"
    assert actions["expire_check"]["scope"] == "global" and actions["checkin"]["scope"] == "account"
    items = {i["key"]: i for i in cat["growth"]["items"]}
    assert {k: i["mode"] for k, i in items.items()} == {
        "tasks": "auto", "mp_tasks": "auto", "activities": "auto", "gifts": "auto",
        "travel": "auto", "buddy_adopt": "inspect", "buddy_box": "inspect", "makeup_card": "inspect",
        "streak_exchange": "inspect", "blind_box": "inspect"}
    assert items["blind_box"]["irreversible"] is True and items["tasks"]["irreversible"] is False
    assert items["buddy_box"]["irreversible"] is True and items["mp_tasks"]["irreversible"] is False
    assert all(i["mode"] == i["default"] for i in items.values())


def test_task_options_and_actions_are_validated(client):
    base = {"name": "t", "cron": "0 8 * * *"}
    bad = [
        ({"options": {"stagger": []}}, "stagger"),
        ({"options": {"stagger": [5, "x"]}}, "stagger"),
        ({"options": {"stagger": [0]}}, "stagger"),
        ({"options": {"deadline": "25:00"}}, "deadline"),
        ({"options": {"foo": 1}}, "未知的任务选项"),
        ({"adapter_actions": [{"platform": "all", "action": "teleport"}]}, "未知动作"),
        ({"adapter_actions": [{"platform": "nope", "action": "checkin"}]}, "未知平台"),
        ({"adapter_actions": [{"platform": "all", "action": "checkin", "account_id": "1"}]}, "正整数"),
        ({"adapter_actions": [{"platform": "all", "action": "growth", "options": {"items": {"bogus": "auto"}}}]}, "未知的成长中心子项"),
        ({"adapter_actions": [{"platform": "all", "action": "checkin", "options": {"x": 1}}]}, "不认识这些选项"),
    ]
    for extra, word in bad:
        r = client.post("/api/tasks", json={**base, **extra})
        assert r.status_code == 422 and word in r.json()["detail"], extra
    ok = client.post("/api/tasks", json={
        **base, "options": {"stagger": [10], "deadline": "23:30"},
        "adapter_actions": [{"platform": "workbuddy", "action": "growth", "options": {"items": {"tasks": "inspect"}}},
                            {"platform": "all", "action": "expire_check"}]}).json()
    assert ok["options"] == {"stagger": [10], "deadline": "23:30"}
    assert ok["adapter_actions"][0]["options"] == {"items": {"tasks": "inspect"}}
    assert client.put(f"/api/tasks/{ok['id']}", json={"options": {"stagger": [0]}}).status_code == 422


def test_run_results_carry_each_action_result(client):
    a = add("doubao", DEMO, alias="一号")
    b = add("doubao", {**DEMO, "no_session": True}, alias="失效号")
    task = client.post("/api/tasks", json={"name": "t", "cron": "0 8 * * *", "adapter_actions": [
        {"platform": "all", "action": "checkin"}, {"platform": "all", "action": "balance_sync"}]}).json()
    r = client.post(f"/api/tasks/{task['id']}/run").json()["data"]
    # 失效号签到时被标成 expired，后面的刷新余额就不再轮到它
    assert (r["status"], r["ok"], r["failed"], r["skipped"]) == ("partial", 2, 1, 0)
    assert r["retry_at"] is None                                               # 登录失效要人处理，不进补跑阶梯
    got = client.get(f"/api/tasks/{task['id']}/runs").json()[0]
    assert [(u["alias"], u["action"], u["result"]) for u in got["results"]] == [
        ("一号", "checkin", "ok"), ("失效号", "checkin", "no_session"), ("一号", "balance_sync", "ok")]
    assert got["results"][0]["gained_points"] == 10 and got["results"][0]["message"] == "签到成功"
    assert client.get("/api/accounts/999999/actions").status_code == 404
    assert client.post("/api/accounts/999999/actions/run", json={"action": "checkin"}).status_code == 404
    assert client.post(f"/api/accounts/{a}/actions/run", json={"action": "expire_check"}).status_code == 422
    # 登录失效的账号先去更新凭据，不在这里硬跑
    r = client.post(f"/api/accounts/{b}/actions/run", json={"action": "checkin"})
    assert r.status_code == 409 and "登录态已失效" in r.json()["detail"]


def test_migrate_adds_retry_columns_to_old_database():
    with db.tx() as c:
        c.execute("DROP TABLE task_runs")
        c.execute("DROP TABLE tasks")
        c.execute("""CREATE TABLE tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, cron TEXT NOT NULL DEFAULT '0 8 * * *',
            enabled INTEGER NOT NULL DEFAULT 1, adapter_actions TEXT NOT NULL DEFAULT '[]',
            last_run DATETIME, next_run DATETIME, created_at DATETIME)""")
        c.execute("""CREATE TABLE task_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL REFERENCES tasks(id),
            status TEXT NOT NULL DEFAULT 'running', log TEXT NOT NULL DEFAULT '', started_at DATETIME, finished_at DATETIME)""")
    assert {"tasks.options_json", "tasks.retry_at", "tasks.retry_step", "task_runs.kind",
            "task_runs.step", "task_runs.results_json", "task_runs.retry_at",
            "tasks.owner_id", "task_runs.owner_id"} <= set(db.migrate())
    assert db.migrate() == []            # 幂等
    task_id = db.insert("tasks", {"name": "老任务", "cron": "0 8 * * *", "adapter_actions": "[]", "created_at": db.now()})
    task = db.one("SELECT * FROM tasks WHERE id = ?", (task_id,))
    assert ts.public_options(task) == {"stagger": [5, 15, 30, 60], "deadline": "22:00"}
    # 手工改坏的值回落到默认
    db.update("tasks", task_id, {"options_json": json.dumps({"stagger": "soon"})})
    assert ts.public_options(db.one("SELECT * FROM tasks WHERE id = ?", (task_id,))) == {"stagger": [5, 15, 30, 60], "deadline": "22:00"}


# ---------------------------------------------------------------- 并发与收尾（安全加固）
def test_jobs_now_reads_a_locked_snapshot_not_private_state(client):
    """jobs/now 只经由调度器的加锁快照取 running + jobs，同一时刻一致；直接读 _running 的口径去掉。"""
    client.post("/api/tasks", json={"name": "t", "cron": "0 8 * * *",
                                    "adapter_actions": [{"platform": "all", "action": "checkin"}]})
    out = client.get("/api/tasks/jobs/now").json()
    assert set(out) == {"jobs", "running"} and isinstance(out["running"], bool)
    snap = ts.scheduler.snapshot()
    assert set(snap) == {"jobs", "running"} and isinstance(snap["jobs"], list)

    holding, entered, release = threading.Event(), threading.Event(), threading.Event()

    def hold():
        with ts._state_lock:
            entered.set()
            release.wait(timeout=15)

    th = threading.Thread(target=hold)
    th.start()
    assert entered.wait(timeout=15)
    got = {}

    def take():
        got["snap"] = ts.scheduler.snapshot()
        got["done"] = True

    taker = threading.Thread(target=take)
    taker.start()
    time.sleep(0.15)
    assert "done" not in got                      # 持有同一把锁时快照等待，不会无锁直读
    release.set()
    th.join(timeout=15)
    taker.join(timeout=15)
    assert got["done"] and isinstance(got["snap"]["running"], bool)


def test_delete_and_update_are_rejected_while_the_task_is_running(client):
    t = client.post("/api/tasks", json={"name": "运行中任务", "cron": "0 8 * * *",
                                        "adapter_actions": [{"platform": "all", "action": "checkin"}]}).json()
    lock = ts._task_lock(t["id"])
    lock.acquire()
    try:
        assert client.delete(f"/api/tasks/{t['id']}").status_code == 409
        assert client.put(f"/api/tasks/{t['id']}", json={"name": "改名"}).status_code == 409
    finally:
        lock.release()
    assert client.get(f"/api/tasks/{t['id']}").json()["name"] == "运行中任务"
    assert client.put(f"/api/tasks/{t['id']}", json={"name": "改名"}).json()["name"] == "改名"
    assert client.delete(f"/api/tasks/{t['id']}").json()["ok"] is True


def test_reload_waits_for_run_write_back_under_the_same_lock(client, monkeypatch, jobs):
    """scheduler.reload 与执行线程收尾回写 last_run/retry_at 共用同一把状态锁，不会互相覆盖。"""
    add("doubao", DEMO)
    t = client.post("/api/tasks", json={"name": "签到", "cron": "0 8 * * *",
                                        "adapter_actions": [{"platform": "all", "action": "checkin"}]}).json()
    entered, release = threading.Event(), threading.Event()
    real = ts._write_back_locked

    def gated(*args, **kwargs):
        entered.set()
        assert release.wait(timeout=15), "测试没有放行"
        return real(*args, **kwargs)

    monkeypatch.setattr(ts, "_write_back_locked", gated)
    out = {}
    worker = threading.Thread(target=lambda: out.update(ts.run_task(t["id"])))
    worker.start()
    assert entered.wait(timeout=15)
    reload_done = threading.Event()

    def do_reload():
        ts.scheduler.reload()
        reload_done.set()

    reloader = threading.Thread(target=do_reload)
    reloader.start()
    assert not reload_done.wait(timeout=0.2)       # 收尾持锁期间 reload 等待
    release.set()
    worker.join(timeout=15)
    reloader.join(timeout=15)
    assert reload_done.is_set() and out["status"] == "success"
    row = db.one("SELECT last_run, next_run FROM tasks WHERE id = ?", (t["id"],))
    assert row["last_run"] is not None and row["next_run"] is not None


def test_orphaned_running_runs_are_marked_interrupted(client):
    t = client.post("/api/tasks", json={"name": "t", "cron": "0 8 * * *",
                                        "adapter_actions": [{"platform": "all", "action": "checkin"}]}).json()
    def insert_running():
        return db.insert("task_runs", {"task_id": t["id"], "status": "running", "kind": "schedule", "step": 0,
                                       "log": "", "results_json": "[]", "started_at": db.now()})
    run_id = insert_running()
    assert ts.mark_interrupted(run_id, "测试收尾") is True
    row = db.one("SELECT * FROM task_runs WHERE id = ?", (run_id,))
    assert row["status"] == "interrupted" and row["finished_at"] and "[INTERRUPTED]" in row["log"]
    assert ts.mark_interrupted(run_id, "再标一次") is False          # 幂等：已收尾的不改
    stale = insert_running()
    assert ts.recover_interrupted_runs() == 1
    assert db.one("SELECT status FROM task_runs WHERE id = ?", (stale,))["status"] == "interrupted"


# ---------------------------------------------------------------- P1-4 积分到期自动同步
WB_PACKAGES = ("POST", "/v2/billing/meter/get-user-resource")
WB_PKG_BODY = {"code": 0, "msg": "OK", "data": {"Response": {"Data": {"Accounts": [
    {"PackageName": "Buddy AI个人国内运营裂变包", "PackageCode": "TCACA_1", "CapacityUnit": "credits",
     "CycleCapacitySize": 100, "CycleCapacityRemain": 62, "CycleCapacityUsed": 38,
     "DeductionEndTime": 1798128653000, "CreateTime": 1795536654000, "DealName": "deal-1",
     "AccountAttributes": [{"Key": "grantReason", "Value": "Buddy 加油站签到", "Type": 0}]},
]}}}}


def test_balance_sync_also_syncs_workbuddy_package_expiries(client, clock, monkeypatch):
    from app.services import credit_service as credits
    credits.reset_expiry_sync_state()
    fake = Fake({WB_RESOURCE: [(200, {"code": 0, "data": {"TotalCredits": 123}})],
                 WB_PACKAGES: [(200, WB_PKG_BODY)]})
    route_all(monkeypatch, fake)
    account_id = add("workbuddy", WB)
    unit = runner.run_action(account_id, "balance_sync")[0]
    assert unit["result"] == "ok" and unit["detail"]["points"] == 123
    rows = db.all("SELECT points, expire_at, label, ref_id FROM point_expiries WHERE account_id = ?", (account_id,))
    assert [(r["points"], r["expire_at"], r["label"], r["ref_id"]) for r in rows] == [
        (62, "2026-12-25 00:10:53", "Buddy 加油站签到", "wbpkg:deal-1")]
    assert fake.paths().count(WB_PACKAGES[1]) == 1


def test_balance_sync_stays_ok_when_workbuddy_package_sync_fails(client, clock, monkeypatch):
    """逐包同步失败只记 action_records（expiry_sync），余额同步结果仍是 ok，不中断后续任务。"""
    from app.services import credit_service as credits
    credits.reset_expiry_sync_state()
    fake = Fake({WB_RESOURCE: [(200, {"code": 0, "data": {"TotalCredits": 123}})],
                 WB_PACKAGES: [(401, "denied")],
                 ("POST", "/billing/meter/get-user-resource"): [(401, "denied")],
                 ("POST", "/v2/plugin/auth/token/refresh"): [(200, {"accessToken": "new", "refreshToken": "r2"})]})
    route_all(monkeypatch, fake)
    account_id = add("workbuddy", WB)
    unit = runner.run_action(account_id, "balance_sync")[0]
    assert unit["result"] == "ok"
    rows = db.all("SELECT action, result, code FROM action_records WHERE account_id = ? ORDER BY id", (account_id,))
    assert [(r["action"], r["result"], r["code"]) for r in rows] == [
        ("balance_sync", "ok", ""), ("expiry_sync", "no_session", "401")]
    assert "/v2/plugin/auth/token/refresh" not in fake.paths()


def test_expire_check_task_syncs_expiries_before_scanning_and_throttles(client, clock, monkeypatch):
    from app.services import credit_service as credits
    credits.reset_expiry_sync_state()
    fake = Fake({WB_PACKAGES: [(200, WB_PKG_BODY)]})
    route_all(monkeypatch, fake)
    account_id = add("workbuddy", WB)
    first = ts.run_task(task_row([{"platform": "all", "action": "expire_check"}]))
    assert first["status"] == "success" and fake.paths() == [WB_PACKAGES[1]]
    assert db.scalar("SELECT COUNT(*) FROM point_expiries WHERE account_id = ? AND ref_id = 'wbpkg:deal-1'",
                     (account_id,)) == 1
    second = ts.run_task(task_row([{"platform": "all", "action": "expire_check"}]))
    assert second["status"] == "success" and fake.paths() == [WB_PACKAGES[1]]     # 10 分钟内不再请求


def test_keepalive_template_skips_workbuddy_package_sync(client, clock, monkeypatch):
    from app.services import credit_service as credits
    credits.reset_expiry_sync_state()
    fake = Fake({WB_RESOURCE: [(200, {"code": 0, "data": {"TotalCredits": 50}})]})
    route_all(monkeypatch, fake)
    account_id = add("workbuddy", WB)
    task = client.post("/api/tasks/templates/keepalive", json={"account_id": account_id}).json()
    assert task["adapter_actions"] == [{"platform": "all", "action": "balance_sync",
                                        "account_id": account_id, "options": {"expiry": False}}]
    r = client.post(f"/api/tasks/{task['id']}/run", json={}).json()
    assert r["data"]["status"] == "success"
    assert fake.paths() == [WB_RESOURCE[1]]                       # 没有发逐包请求
    assert db.scalar("SELECT COUNT(*) FROM point_expiries WHERE account_id = ?", (account_id,)) == 0
