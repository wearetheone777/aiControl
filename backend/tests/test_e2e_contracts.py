"""跨接口口径契约回归（2026-12-25）：签到看板 / 账号概览 / 账号 CSV / 小浣熊任务中心 / 任务调度。

正向用例锁定已修复口径：
1) 同一账号「上午失败、之后重登」时，dashboard / daily / accounts / accounts.csv 的今日状态与增量一致
   （F147 换凭据后旧失败不再算今日失败）；
2) 小浣熊 task-center 的 streak_days 优先展示平台累计打卡天数（checkin_days / platform_checkin），
   而不是本机每日积分连续天数；没有社区记录才回落 local_daily_points；
3) 干净状态下 GET /api/tasks 的 next_run 与 GET /api/tasks/jobs/now 的调度器作业一致。

2026-12-28 修好的四条口径差（原为 xfail，标记已移除，现在是用例钉住的普通回归）：
- 演示账号：by-platform / trend / hourly / 签到看板 / 总览一律不计（余额与流水都不计）；
- 回收站账号：同样一律不计当日流水，「今日积分」各处合计同一口径；
- 任务运行收尾回写 tasks.next_run：任务表不再停在旧时间，与调度器作业一致；
- 签到记录 detail 缺 streak_source：daily 与 accounts 都回落到空串（来源不明不编）。
no_entry 的失败计数在上一轮已修好（dashboard 不再计入 failed，与签到页「无活动」同口径）。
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


def test_daily_report_totals_ignore_trashed_accounts(client):
    """日报的积分合计与积分中心同一口径：回收站账号的流水不计。

    演示账号照旧计入——日报是「账号活动报告」，MockAdapter 的模拟流水也是它在本机跑出来的活动，
    这条只钉「回收站账号不进今日 / 近 7 天合计」这一条规则。
    """
    from app.services import notifier

    today = config.today().isoformat()
    gone = _add_account(alias="已删号", status="deleted")
    kept = _add_account(alias="在册号")
    db.insert("point_ledgers", {"account_id": gone, "ts": today + "T08:00:00", "change": 50,
                                "balance_after": 50, "reason": "signin"})
    db.insert("point_ledgers", {"account_id": kept, "ts": today + "T08:10:00", "change": 7,
                                "balance_after": 7, "reason": "signin"})

    text = notifier.plain(notifier.report_message())
    # 原来：今日积分 +57、近 7 天获得 +57（回收站账号那 50 也算了进去）
    assert "今日积分：+7（签到 +7）" in text
    assert "近 7 天积分：获得 +7、消耗 0，净 +7" in text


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


# ---------------------------------------------------------------- 2026-12-28 修好的四条口径差（原 xfail，现在是回归）
def test_credit_total_balance_excludes_demo_account_consistently(client):
    """演示账号（mock 凭据）的余额与流水不进任何合计：分平台汇总 / 余额趋势 / 按小时同一口径。

    原为 strict xfail（by-platform 排除演示账号，trend 合计 current 却把它算进来）；现在两处都不计，
    而「明确只看这一个账号」的请求照常返回它的数据，不因统计口径被抹掉。
    """
    today = config.today().isoformat()
    normal = _add_account(alias="正常号", credential_ref=security.encrypt(json.dumps({"token": "t-normal"})))
    demo = _add_account(alias="演示号", credential_ref=security.encrypt(json.dumps({"mock": True})))
    for aid, balance in ((normal, 100), (demo, 999)):
        db.insert("balance_snapshots", {"account_id": aid, "day": today, "balance": balance,
                                        "source": "reported", "ts": db.now()})
    db.insert("point_ledgers", {"account_id": normal, "ts": today + "T08:00:00", "change": 20,
                                "balance_after": 120, "reason": "signin"})
    db.insert("point_ledgers", {"account_id": demo, "ts": today + "T08:05:00", "change": 500,
                                "balance_after": 1499, "reason": "signin"})

    by_platform = client.get("/api/credits/by-platform?days=30").json()
    trend = client.get("/api/credits/trend?days=7").json()
    hourly = client.get("/api/credits/hourly").json()
    # 余额合计：原来 by_platform=100、trend.current=1099；现在都只算真号
    assert by_platform["total"]["balance"] == trend["current"] == 100
    # 今日进出：演示账号的 500 分也不进合计
    assert by_platform["total"]["gained"] == trend["points"][-1]["gained"] == hourly["total"]["gained"] == 20
    # 趋势的按账号明细同样不带演示账号
    assert [item["account_id"] for item in trend["accounts"]] == [normal]

    # 明确指定账号时不做统计口径过滤：演示账号自己看自己的余额仍然有数
    only_demo = client.get(f"/api/credits/trend?account_id={demo}&days=7").json()
    assert only_demo["current"] == 999 and only_demo["points"][-1]["gained"] == 500


def test_deleted_account_today_ledger_counted_consistently(client):
    """回收站账号的当日流水不进任何「今日积分」合计：五处接口同一口径。

    原为 strict xfail（by-platform 排除回收站账号，trend / daily 却计入其当日流水）。现在
    分平台汇总 / 余额趋势 / 按小时 / 签到看板 / 总览都按同一份账号口径算，在册账号的流水照常计入。
    """
    today = config.today().isoformat()
    gone = _add_account(alias="已删号", status="deleted")
    kept = _add_account(alias="在册号")
    db.insert("point_ledgers", {"account_id": gone, "ts": today + "T08:00:00", "change": 50,
                                "balance_after": 50, "reason": "signin"})
    db.insert("point_ledgers", {"account_id": kept, "ts": today + "T08:10:00", "change": 7,
                                "balance_after": 7, "reason": "signin"})

    by_platform = client.get("/api/credits/by-platform?days=1").json()
    trend = client.get("/api/credits/trend?days=7").json()
    daily = client.get("/api/checkins/daily").json()
    dash = client.get("/api/dashboard").json()
    hourly = client.get("/api/credits/hourly").json()
    # 最小复现曾是：by_platform=0、trend=50、daily=50；现在五处都只算在册号的 7
    assert (by_platform["total"]["gained"] == trend["points"][-1]["gained"]
            == daily["summary"]["ledger_points"] == dash["today"]["ledger_points"]
            == hourly["total"]["gained"] == 7)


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


def test_tasks_next_run_refreshes_after_scheduled_run(client):
    """运行收尾要把 tasks.next_run 刷新成调度器里的下一次，不能停在触发时的旧时间。

    原为 strict xfail（run_task 收尾只写 last_run / retry_at，任务表仍是旧时间）。"""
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
    # 收尾后任务表必须跟着调度器滚到下一次（原来 GET /api/tasks 还是触发前的旧时间）
    assert _naive(task["next_run"]) == _naive(jobs[f"task_{tid}"]["next_run"])
    assert _naive(task["next_run"]) == _naive(job.next_run_time)


def test_streak_source_label_consistent_between_daily_and_accounts(client):
    """连签来源标签两处同口径：缺字段都回落到空串，有来源都原样透传。

    原为 strict xfail（旧记录缺 detail.streak_source 时 daily=""、accounts 回落 reported）。
    口径取 daily 那一侧：来源不明就不编——老记录里的天数可能是平台报的、也可能是本机推算的，
    没有证据就不能标成 reported。显式写了来源的记录两处都要照抄。
    """
    today = config.today().isoformat()
    legacy = _add_account(alias="旧记录号")
    _add_record(legacy, "ok", checkin_date=today, gained=10, before=0, after=10, streak=3, detail={})
    reported = _add_account(alias="报连登号")
    _add_record(reported, "ok", checkin_date=today, gained=12, before=0, after=12, streak=5,
                detail={"streak_source": "reported"})

    daily = client.get("/api/checkins/daily").json()
    accounts = client.get("/api/accounts").json()
    items = {x["account_id"]: x for x in daily["items"]}
    accs = {x["id"]: x for x in accounts}

    # 缺字段：天数照旧显示，来源两处都是空串（不编成 reported / local）
    assert items[legacy]["streak_days"] == accs[legacy]["streak_days"] == 3
    assert items[legacy]["streak_source"] == accs[legacy]["streak_source"] == ""
    # 显式来源：两处一致透传
    assert items[reported]["streak_days"] == accs[reported]["streak_days"] == 5
    assert items[reported]["streak_source"] == accs[reported]["streak_source"] == "reported"

def test_balance_history_total_matches_trend_and_skips_demo_and_trash(client):
    """余额历史的日内合计与 trend 合计同一口径：演示账号与回收站账号的采样都不计。"""
    today = config.today().isoformat()
    kept = _add_account(alias="在册号", credential_ref=security.encrypt(json.dumps({"token": "t-k"})))
    demo = _add_account(alias="演示号", credential_ref=security.encrypt(json.dumps({"mock": True})))
    gone = _add_account(alias="已删号", status="deleted")
    for aid, balance in ((kept, 300), (demo, 900), (gone, 700)):
        db.insert("balance_snapshots", {"account_id": aid, "day": today, "balance": balance,
                                        "source": "reported", "ts": db.now()})
        db.insert("balance_samples", {"account_id": aid, "ts": today + "T09:00:00",
                                      "bucket": today + "T09:00:00", "balance": balance,
                                      "source": "reported"})

    trend = client.get("/api/credits/trend?days=7").json()
    history = client.get("/api/credits/balance-history?days=1").json()
    assert trend["current"] == history["total"][-1]["balance"] == 300
    assert [row["account_id"] for row in history["series"]] == [kept]
