"""跨接口口径契约回归（2026-12-25）：签到看板 / 账号概览 / 账号 CSV / 小浣熊任务中心 / 任务调度。

正向用例锁定已修复口径：
1) 同一账号「上午失败、之后重登」时，dashboard / daily / accounts / accounts.csv 的今日状态与增量一致
   （F147 换凭据后旧失败不再算今日失败）；
2) 小浣熊 task-center 的 streak_days 优先展示平台累计打卡天数（checkin_days / platform_checkin），
   而不是本机每日积分连续天数；没有社区记录才回落 local_daily_points；
3) 干净状态下 GET /api/tasks 的 next_run 与 GET /api/tasks/jobs/now 的调度器作业一致。

xfail(strict=True) 记录当前实现仍存在的口径差（本批只新增测试文件，不修改实现）：
- 演示账号余额：by-platform 排除演示账号，trend 合计却计入；
- 已删除账号流水：by-platform 排除回收站账号，trend / daily 却计入；
- no_entry 的失败计数：dashboard 计入 failed，daily 归 no_activity；
- 任务运行收尾不刷新 tasks.next_run：任务表仍是旧时间，调度器作业已滚到下次；
- 签到记录 detail 缺少 streak_source 时：daily 返回空串，accounts 回落 reported/local。
"""
import csv
import io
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


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(config, "SECRET_KEY_PATH", tmp_path / "data" / ".secret.key")
    from app import security as sec
    sec._fernet.cache_clear()
    init_db()
    reset_data()
    yield
    reset_data()
    sec._fernet.cache_clear()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def _add_account(platform="trae", alias="号", status="active", credential_ref="", **extra):
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": status,
        "credential_ref": credential_ref, "created_at": db.now(), **extra})


def _add_record(account_id, result, *, checkin_date=None, gained=0, before=0, after=0, streak=0,
                detail=None, attempts=1, code="", started=None, finished=None):
    today = checkin_date or config.today().isoformat()
    stamp = db.now()
    return db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": today, "result": result,
        "gained_points": gained, "points_before": before, "points_after": after,
        "streak_days": streak, "detail_json": json.dumps(detail or {}, ensure_ascii=False),
        "started_at": started or stamp, "finished_at": finished or stamp,
        "attempts": attempts, "code": code, "channel": ""})


def _accounts_csv(client):
    text = client.get("/api/accounts.csv").content.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    header = rows[0]
    return {int(row[0]): dict(zip(header, row)) for row in rows[1:] if row}


def _naive(value):
    if not value:
        return None
    return datetime.fromisoformat(str(value).replace(" ", "T")).replace(tzinfo=None)


# ---------------------------------------------------------------- 正向护栏
def test_relogin_after_morning_failure_is_consistent_across_dashboard_daily_csv(client):
    """上午失败的旧记录在重新登录后，不应再出现在任何「今日」口径里。"""
    now = config.now()
    failed_at = (now - timedelta(hours=2)).isoformat(sep="T", timespec="microseconds")
    issued_at = (now - timedelta(hours=1)).isoformat(sep="T", timespec="microseconds")
    today = config.today().isoformat()

    relogin = _add_account(alias="换登号")
    ok_one = _add_account(alias="正常号")
    _add_record(relogin, "failed", gained=0, before=100, after=100,
                detail={"message": "登录失效", "failed": ["登录失效"]}, code="expired",
                started=failed_at, finished=failed_at)
    _add_record(ok_one, "ok", gained=30, before=200, after=230, streak=2,
                detail={"streak_source": "reported", "message": "签到成功 +30"})
    # 失败记录之后重新登录写入新凭据：旧失败不再算今日失败
    db.update("accounts", relogin, {"credential_issued_at": issued_at})
    db.insert("point_ledgers", {"account_id": ok_one, "ts": today + "T08:01:00", "change": 30,
                                "balance_after": 230, "reason": "signin", "ref_id": "test-ok"})

    daily = client.get("/api/checkins/daily?date=" + today).json()
    accounts = {a["id"]: a for a in client.get("/api/accounts").json()}
    csv_rows = _accounts_csv(client)
    dash = client.get("/api/dashboard").json()

    daily_items = {item["account_id"]: item for item in daily["items"]}
    for aid in (relogin, ok_one):
        item = daily_items[aid]
        acc = accounts[aid]
        row = csv_rows[aid]
        daily_result = item["result"] or None
        csv_result = row["今日结果"] or None
        # 三处今日结果同口径
        assert daily_result == acc["today_result"] == csv_result
        # 三处今日增量同口径（CSV 空串代表未参与，按 0 计）
        csv_gained = int(row["今日获得积分"]) if row["今日获得积分"] else 0
        assert item["gained_points"] == acc["today_gained"] == csv_gained

    assert daily_items[relogin]["state"] == "not_run" and daily_items[relogin]["has_record"] is False
    assert accounts[relogin]["today_result"] is None and accounts[relogin]["today_gained"] == 0
    assert accounts[relogin]["today_state"] == "todo"
    assert csv_rows[relogin]["今日结果"] == "" and csv_rows[relogin]["今日获得积分"] == ""

    assert daily_items[ok_one]["state"] == "success" and daily_items[ok_one]["result"] == "ok"
    assert accounts[ok_one]["today_result"] == "ok" and accounts[ok_one]["today_gained"] == 30
    assert csv_rows[ok_one]["今日结果"] == "ok" and csv_rows[ok_one]["今日获得积分"] == "30"

    # 汇总口径一致：复登号的旧失败不进入任何汇总
    assert daily["summary"]["failed"] == 0
    assert daily["summary"]["success"] == 1
    assert daily["summary"]["gained_points"] == 30 == dash["today"]["gained_points"]
    assert daily["summary"]["ledger_points"] == 30 == dash["today"]["ledger_points"]
    assert dash["today"]["failed"] == daily["summary"]["failed"] == 0
    assert dash["today"]["success"] == daily["summary"]["success"] == 1


def test_xhx_streak_prefers_platform_cumulative_over_local_streak(client):
    """小浣熊面板 streak_days 必须等于平台累计打卡天数，不是本地每日积分连续天数。"""
    from app.services import xhx_tasks

    today = config.today()
    stamps = db.now()

    def xhx_record(account_id, run_date, task_key, status="done", points=0, detail=None):
        db.insert("xhx_task_records", {
            "account_id": account_id, "run_date": run_date, "task_key": task_key,
            "task_name": task_key, "status": status, "points": points, "message": "",
            "attempts": 1, "detail_json": json.dumps(detail or {}, ensure_ascii=False),
            "started_at": stamps, "finished_at": stamps, "updated_at": stamps})

    platform_account = _add_account(platform=xhx_tasks.PLATFORM, alias="平台累计号")
    local_account = _add_account(platform=xhx_tasks.PLATFORM, alias="本地回退号")
    for offset in (0, 1):
        day = (today - timedelta(days=offset)).isoformat()
        xhx_record(platform_account, day, "daily_points", points=50)
        xhx_record(local_account, day, "daily_points", points=50)
    # 社区记录在更早日期、不在默认 7 天窗口内也能作为平台累计真值
    xhx_record(platform_account, (today - timedelta(days=10)).isoformat(),
               "community_checkin", detail={"total_checkin_days": 7})

    out = client.get("/api/xiaohuanxiong/task-center?days=7").json()
    cards = {card["id"]: card for card in out["accounts"]}

    platform_card = cards[platform_account]
    assert platform_card["daily_points_streak"] == 2
    assert platform_card["checkin_days"] == 7
    assert platform_card["streak_days"] == 7
    assert platform_card["streak_source"] == "platform_checkin"
    assert platform_card["streak_days"] != platform_card["daily_points_streak"]

    fallback_card = cards[local_account]
    assert fallback_card["checkin_days"] is None
    assert fallback_card["streak_days"] == fallback_card["daily_points_streak"] == 2
    assert fallback_card["streak_source"] == "local_daily_points"


def test_tasks_next_run_matches_scheduler_snapshot_in_clean_state(client):
    """新建 / reload 后，任务表的 next_run 应与调度器作业的真实 next_run 一致。"""
    created = client.post("/api/tasks", json={
        "name": "契约检查任务", "cron": "0 8 * * *",
        "adapter_actions": [], "enabled": True}).json()
    task = next(t for t in client.get("/api/tasks").json() if t["id"] == created["id"])
    jobs = {j["id"]: j for j in client.get("/api/tasks/jobs/now").json()["jobs"]}
    job = jobs.get(f"task_{task['id']}")
    assert task["next_run"] is not None and job is not None
    assert _naive(task["next_run"]) == _naive(job["next_run"])


# ---------------------------------------------------------------- 发现但未修（strict xfail）
@pytest.mark.xfail(strict=True, reason="发现但未修：by-platform 排除演示账号，trend 合计 current 计入演示账号")
def test_credit_total_balance_excludes_demo_account_consistently(client):
    today = config.today().isoformat()
    normal = _add_account(alias="正常号", credential_ref=security.encrypt(json.dumps({"token": "t-normal"})))
    demo = _add_account(alias="演示号", credential_ref=security.encrypt(json.dumps({"mock": True})))
    for aid, balance in ((normal, 100), (demo, 999)):
        db.insert("balance_snapshots", {"account_id": aid, "day": today, "balance": balance,
                                        "source": "reported", "ts": db.now()})
    by_platform = client.get("/api/credits/by-platform?days=30").json()
    trend = client.get("/api/credits/trend?days=7").json()
    # 最小复现：by_platform.total.balance=100，trend.current=1099
    assert by_platform["total"]["balance"] == trend["current"]


@pytest.mark.xfail(strict=True, reason="发现但未修：by-platform 排除回收站账号，trend/daily 却计入其当日流水")
def test_deleted_account_today_ledger_counted_consistently(client):
    today = config.today().isoformat()
    gone = _add_account(alias="已删号", status="deleted")
    db.insert("point_ledgers", {"account_id": gone, "ts": today + "T08:00:00", "change": 50,
                                "balance_after": 50, "reason": "signin"})
    by_platform = client.get("/api/credits/by-platform?days=1").json()
    trend = client.get("/api/credits/trend?days=7").json()
    daily = client.get("/api/checkins/daily").json()
    # 最小复现：by_platform gained=0，trend 当日 gained=50，daily ledger_points=50
    assert by_platform["total"]["gained"] == trend["points"][-1]["gained"] == daily["summary"]["ledger_points"]


# 2026-12-28 修好（原为 strict xfail「发现但未修：no_entry 在 dashboard 计入 failed，在 daily 归 no_activity」）：
# dashboard 今日失败不再把 no_entry 算进去，与签到页「无活动」同口径，本用例转成普通回归。
def test_dashboard_and_daily_failed_counts_agree_for_no_entry(client):
    today = config.today().isoformat()
    aid = _add_account(alias="无入口号")
    _add_record(aid, "no_entry", checkin_date=today)
    dash = client.get("/api/dashboard").json()
    daily = client.get("/api/checkins/daily").json()
    # 最小复现：dashboard today.failed=1，daily summary.failed=0 / no_activity=1
    assert dash["today"]["failed"] == daily["summary"]["failed"]


@pytest.mark.xfail(strict=True, reason="发现但未修：run_task 收尾不刷新 tasks.next_run，任务表仍为旧时间而调度器作业已滚到下次")
def test_tasks_next_run_refreshes_after_scheduled_run(client):
    from app.services.task_service import run_task, scheduler

    created = client.post("/api/tasks", json={
        "name": "运行后刷新检查", "cron": "0 8 * * *",
        "adapter_actions": [], "enabled": True}).json()
    tid = created["id"]
    job = scheduler.sched.get_job(f"task_{tid}")
    assert job is not None
    # 模拟定时触发后 APScheduler 把作业 next_run_time 滚到下一次，再执行任务收尾回写
    job.modify(next_run_time=job.next_run_time + timedelta(days=1))
    run_task(tid)
    task = next(t for t in client.get("/api/tasks").json() if t["id"] == tid)
    jobs = {j["id"]: j for j in client.get("/api/tasks/jobs/now").json()["jobs"]}
    # 最小复现：GET /api/tasks next_run=旧时间，/api/tasks/jobs/now task_<id>=下次时间
    assert _naive(task["next_run"]) == _naive(jobs[f"task_{tid}"]["next_run"])


@pytest.mark.xfail(strict=True, reason="发现但未修：旧记录缺 detail.streak_source 时 daily 返回空串，accounts 回落 reported/local")
def test_streak_source_label_consistent_between_daily_and_accounts(client):
    today = config.today().isoformat()
    aid = _add_account(alias="旧记录号")
    _add_record(aid, "ok", checkin_date=today, gained=10, before=0, after=10, streak=3, detail={})
    daily = client.get("/api/checkins/daily").json()
    accounts = client.get("/api/accounts").json()
    item = next(x for x in daily["items"] if x["account_id"] == aid)
    acc = next(x for x in accounts if x["id"] == aid)
    # 最小复现：daily.streak_source=""，accounts.streak_source="reported"
    assert item["streak_days"] == acc["streak_days"] == 3
    assert item["streak_source"] == acc["streak_source"]
