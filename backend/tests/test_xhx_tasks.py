"""小浣熊每日任务（每日积分 / 社区打卡 / 新人任务 / 邀请 / 余额）：服务、记录、面板接口测试。

全部走本地回放（helpers.Fake），不打真实接口。
"""
import json
import os
import sqlite3
from datetime import datetime, time, timedelta

# 独立临时库：本文件不依赖别的测试文件的数据，也避免和其他并行跑的 pytest 共用 .testdata 时互相清库
os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-xhx")
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import Fake, jwt
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters import session_quota
from app.adapters.factory import get_adapter
from app.channels import ChannelError
from app.db import init_db, reset_data
from app.main import app
from app.services import channel_service, runner, xhx_desktop, xhx_tasks

XHX_SET = ("GET", "/api/web/office/v3/setting_info")
XHX_GRANT = ("POST", "/api/web/desktop/v1/login/points/grant")
XHX_BAL = ("GET", "/api/web/points/v1/balance")
XHX_STATES = ("GET", "/api/web/points/v1/tasks")
XHX_CASES = ("GET", "/api/web/office/v3/activity_cases")
COMM = "/api/web/community/v1"


def _setting(status="claimed", enabled=True, points=300):
    return (200, {"code": 0, "data": {"daily_point_claim": {"enabled": enabled, "status": status, "points": points}}})


def _balance(points=1300):
    return (200, {"code": 0, "data": {"available_points": points, "daily_points": 300, "monthly_points": 0,
                                           "reward_points": points - 300, "topup_points": 0}})


def _states(complete=True):
    return (200, {"code": 0, "data": {
        "invite": {"granted_points": 3000, "invite_code": "invite-code", "register_reward_points": 3000,
                   "registered_invitee_count": 1, "remaining_reward_invitees": 19},
        "invitee_task_states": [{"key": "active_7d", "status": "completed"},
                                {"key": "first_payment", "status": "completed" if complete else "unfinished"}],
        "new_user_task_states": [{"key": "register_pack", "status": "completed"},
                                 {"key": "desktop_login", "status": "completed"},
                                 {"key": "mobile_login", "status": "completed"}]}})


def _community_routes(today, checked=False, draws=1):
    cal = {"biz_code": "success", "data": {"activity_status": "active", "cycles": [{
        "cycle_index": 2, "cycle_start": today, "cycle_end": today, "makeup_used": 0, "makeup_limit": 2,
        "days": [{"date": today, "status": "checked_auto" if checked else "today"}]}]}}
    routes = {
        ("GET", COMM + "/winter/consent"): [(200, {"biz_code": "success", "data": {"accepted": True}})],
        ("GET", COMM + "/activities/2026-winter/checkin/calendar"): [(200, cal)],
        ("GET", COMM + "/winter/checkin/rewards"): [(200, {"biz_code": "success", "data": []})],
        ("GET", COMM + "/activities/2026-winter/me/lottery-records"): [
            (200, {"biz_code": "success", "data": {"items": []}})],
    }
    if checked:
        routes[("GET", COMM + "/activities/2026-winter/me/assets")] = [
            (200, {"biz_code": "success", "data": {"draw_count": 0, "nut_balance": 52, "remaining_makeup_quota": 0}})]
    else:
        routes[("GET", COMM + "/activities/2026-winter/me/assets")] = [
            (200, {"biz_code": "success", "data": {"draw_count": draws, "nut_balance": 44, "remaining_makeup_quota": 0}}),
            (200, {"biz_code": "success", "data": {"draw_count": 0, "nut_balance": 52, "remaining_makeup_quota": 0}})]
        if draws:
            routes[("POST", COMM + "/activities/2026-winter/lottery/draw")] = [
                (200, {"biz_code": "success", "data": {"prize_name": "坚果 ×8", "prize_type": "nut",
                                                        "sector_code": "nut_8", "draw_count": 0, "nut_balance": 52}})]
    return routes


def full_fake(today, *, daily_status="claimed", grant=False, checked=False, draws=1, complete=True):
    routes = {
        XHX_SET: [_setting(daily_status)],
        XHX_GRANT: [(200, {"code": 0, "data": {"granted": grant, "popup": None}})],
        XHX_BAL: [_balance()],
        XHX_STATES: [_states(complete)],
        XHX_CASES: [(200, {"code": 0, "data": {"activity_code": "2026-winter", "cases": [
            {"date": today, "available": True, "name": "今日案例", "example_id": "ex-1"}]}})],
    }
    routes.update(_community_routes(today, checked=checked, draws=draws))
    return Fake(routes)


_NO_DESKTOP = "没找到商汤小浣熊桌面客户端"


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    init_db()
    reset_data()
    # 默认当这台机器没装官方桌面客户端（测试不能真去拉起商汤小浣熊）；要测自动路径的用例自己覆盖
    monkeypatch.setattr(xhx_desktop, "available", lambda: False)
    yield
    reset_data()


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def route_all(monkeypatch, fake):
    factory = lambda platform, credential, dry_run: get_adapter(platform, credential, dry_run, transport=fake)  # noqa: E731
    monkeypatch.setattr(channel_service, "get_adapter", factory)


def add(platform="xiaohuanxiong", cred=None, alias="小浣熊任务号"):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(json.dumps(cred or {"cookie": "raccoon_token=x"})),
                                  "created_at": db.now()})


def freeze_today(monkeypatch):
    today = config.today().isoformat()
    monkeypatch.setattr(session_quota.XiaoHuanXiongAdapter, "_winter_today", staticmethod(lambda: today))
    return today


# ------------------------------------------------------------------ 适配器
def test_task_states_reads_newcomer_invite_and_missing_fields():
    fake = Fake({XHX_STATES: [_states(complete=False)]})
    adapter = get_adapter("xiaohuanxiong", credential=json.dumps({"cookie": "raccoon_token=x"}), transport=fake)
    res = adapter.task_states()
    assert res.result == "ok"
    detail = res.detail
    assert [x["key"] for x in detail["newcomer"]] == ["register_pack", "desktop_login", "mobile_login"]
    assert all(x["completed"] for x in detail["newcomer"])
    assert detail["newcomer"][0]["name"] == "新人注册礼包" and detail["newcomer"][0]["points"] == 3000
    assert [x["key"] for x in detail["invitee"]] == ["active_7d", "first_payment"]
    assert detail["invitee"][1]["completed"] is False
    assert detail["invite"] == {"registered_invitee_count": 1, "granted_points": 3000,
                                "remaining_reward_invitees": 19, "register_reward_points": 3000}
    assert detail["done_count"] == 4 and detail["total_count"] == 5
    # 响应缺字段 → 失败报，不猜
    fake = Fake({XHX_STATES: [(200, {"code": 0, "data": {}})]})
    adapter = get_adapter("xiaohuanxiong", credential=json.dumps({"cookie": "raccoon_token=x"}), transport=fake)
    res = adapter.task_states()
    assert res.result == "failed" and res.code == "no_tasks"


# ------------------------------------------------------------------ 服务
def test_run_account_records_all_daily_tasks(monkeypatch):
    today = freeze_today(monkeypatch)
    fake = full_fake(today)
    route_all(monkeypatch, fake)
    aid = add()
    items = xhx_tasks.run_account(aid, force=True)
    rows = {r["task_key"]: r for r in db.all("SELECT * FROM xhx_task_records WHERE account_id = ?", (aid,))}
    assert list(rows) and set(rows) == set(xhx_tasks.TASK_KEYS)
    assert (rows["daily_points"]["status"], rows["daily_points"]["points"]) == ("done", 300)
    assert rows["community_checkin"]["status"] == "manual"  # 今日尚未在桌面端打卡：记需人工而非已完成
    cdetail = db.loads(rows["community_checkin"]["detail_json"], {})
    assert [d["prize"] for d in cdetail["draws"]] == ["坚果 ×8"]
    assert rows["community_daily"]["status"] == "manual"
    assert "今日案例" in rows["community_daily"]["message"]
    ddetail = db.loads(rows["community_daily"]["detail_json"], {})
    assert ddetail["launch_url"] == "office-raccoon://scenario?exampleId=ex-1&source=checkin"
    assert rows["newcomer_tasks"]["status"] == "done"
    assert rows["invite_friends"]["status"] == "done" and "已邀请 1 人" in rows["invite_friends"]["message"]
    assert rows["points_balance"]["status"] == "done"
    assert db.loads(rows["points_balance"]["detail_json"], {})["points"] == 1300
    by = {i["target"]: i for i in items}
    # 今天已到账（already）：面板积分额度 300，但本次没有新到账，runner 记的 gained_points 必须是 0（避免重复记流水）
    assert by["daily_points"]["result"] == "ok" and by["daily_points"]["gained_points"] == 0
    assert by["daily_points"]["detail"]["daily_points"] == 300
    assert by["community_checkin"]["result"] == "failed" and by["community_checkin"]["code"] == "desktop_required"
    assert by["community_daily"]["result"] == "failed" and by["community_daily"]["code"] == "desktop_required"
    assert by["invite_friends"]["result"] == "ok"


def test_run_account_daily_points_manual_when_grant_false_still_claimable(monkeypatch):
    today = freeze_today(monkeypatch)
    fake = Fake({XHX_SET: [_setting("claimable")],
                 XHX_GRANT: [(200, {"code": 0, "data": {"granted": False, "popup": None}})],
                 XHX_BAL: [_balance()]})
    route_all(monkeypatch, fake)
    aid = add()
    items = xhx_tasks.run_account(aid, {"tasks": ["daily_points"]}, force=True)
    row = db.one("SELECT * FROM xhx_task_records WHERE account_id = ? AND task_key = 'daily_points'", (aid,))
    assert (row["status"], row["points"]) == ("manual", 0)
    assert "滑块" in row["message"] and "网页端" in row["message"]
    assert items == [items[0]] and items[0]["code"] == "captcha_required"    # 滑块待领取：需人工，不是失败
    # 只跑了指定的那一项，其他项没有记录
    assert db.scalar("SELECT COUNT(*) FROM xhx_task_records WHERE account_id = ?", (aid,)) == 1


def test_run_account_daily_points_granted_counts_gain(monkeypatch):
    """今日未到账、grant 回 granted=true：面板 300 积分，本次新到账 gained_points=300（真实发放路径）。"""
    today = freeze_today(monkeypatch)
    fake = Fake({XHX_SET: [_setting("available")],
                 XHX_GRANT: [(200, {"code": 0, "data": {"granted": True, "popup": {"points": 300}}})],
                 XHX_BAL: [_balance()]})
    route_all(monkeypatch, fake)
    aid = add()
    items = xhx_tasks.run_account(aid, {"tasks": ["daily_points"]}, force=True)
    row = db.one("SELECT * FROM xhx_task_records WHERE account_id = ? AND task_key = 'daily_points'", (aid,))
    assert (row["status"], row["points"]) == ("done", 300)
    assert items[0]["result"] == "ok" and items[0]["gained_points"] == 300


def test_rerun_same_day_updates_record_and_keeps_earlier(monkeypatch):
    today = freeze_today(monkeypatch)
    route_all(monkeypatch, full_fake(today))
    aid = add()
    xhx_tasks.run_account(aid, {"tasks": ["daily_points"]}, force=True)
    xhx_tasks.run_account(aid, {"tasks": ["daily_points"]}, force=True)
    row = db.one("SELECT * FROM xhx_task_records WHERE account_id = ? AND task_key = 'daily_points'", (aid,))
    detail = db.loads(row["detail_json"], {})
    assert row["attempts"] == 2 and len(detail["earlier"]) == 1


def test_overview_groups_history_and_streak():
    aid = add()
    today = config.today()
    for offset, status in ((0, "done"), (1, "done")):
        day = (today - timedelta(days=offset)).isoformat()
        db.insert("xhx_task_records", {"account_id": aid, "run_date": day, "task_key": "daily_points",
                                       "task_name": "每日积分", "status": status, "points": 300, "message": "已到账",
                                       "attempts": 1, "detail_json": "{}", "started_at": db.now(),
                                       "finished_at": db.now(), "updated_at": db.now()})
    data = xhx_tasks.overview(days=7)
    assert [g["date"] for g in data["groups"]] == [today.isoformat(), (today - timedelta(days=1)).isoformat()]
    assert data["accounts"][0]["streak_days"] == 2 and data["accounts"][0]["today_points"] == 300
    assert data["summary"]["today"]["points"] == 300 and data["summary"]["window"]["points"] == 600


# ------------------------------------------------------------------ 接口
def test_api_run_and_overview_consistent(client, monkeypatch):
    today = freeze_today(monkeypatch)
    route_all(monkeypatch, full_fake(today))
    aid = add()
    r = client.post("/api/xiaohuanxiong/task-center/run", json={"account_id": aid})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True and len(body["data"]) == len(xhx_tasks.TASK_KEYS)
    data = client.get("/api/xiaohuanxiong/task-center?days=7").json()
    acct = data["accounts"][0]
    assert acct["id"] == aid and acct["today_points"] == 300 and acct["balance"] == 1300
    assert acct["total"] == len(xhx_tasks.TASK_KEYS) and acct["manual"] >= 1 and acct["done"] >= 4
    group = data["groups"][0]
    assert group["date"] == today and group["points"] == 300
    assert [t["key"] for t in group["accounts"][0]["tasks"]] == list(xhx_tasks.TASK_KEYS)
    assert data["summary"]["today"]["points"] == 300
    # 单任务重试：attempts 递增，记录仍在同一条
    r2 = client.post("/api/xiaohuanxiong/task-center/run", json={"account_id": aid, "tasks": ["daily_points"]})
    assert r2.status_code == 200 and len(r2.json()["data"]) == 1
    row = db.one("SELECT * FROM xhx_task_records WHERE account_id = ? AND task_key = 'daily_points'", (aid,))
    assert row["attempts"] == 2


def test_api_validation_and_non_xhx_account(client, monkeypatch):
    aid = add()
    r = client.post("/api/xiaohuanxiong/task-center/run", json={"account_id": aid, "tasks": ["nope"]})
    assert r.status_code == 422
    other = add("doubao", {"mock": True}, "别的平台")
    r = client.post("/api/xiaohuanxiong/task-center/run", json={"account_id": other})
    assert r.status_code == 404
    r = client.post("/api/xiaohuanxiong/task-center/run", json={"account_id": True})
    assert r.status_code == 422


# ------------------------------------------------------------------ 目录 / 模板 / 调度
def test_action_catalog_and_template_and_seed(client):
    cat = client.get("/api/actions").json()
    actions = {a["key"]: a for a in cat["actions"]}
    assert actions["xhx_tasks"]["scope"] == "account" and actions["xhx_tasks"]["name"] == "小浣熊每日任务"
    tpl = next(t for t in client.get("/api/tasks/templates").json() if t["key"] == "xhx_daily_tasks")
    assert tpl["actions"] == [{"platform": "xiaohuanxiong", "action": "xhx_tasks"}]
    from app import seed
    assert seed.ensure_xhx_daily_task() == []          # 没有小浣熊账号：不建
    add()
    ids = seed.ensure_xhx_daily_task()
    assert len(ids) == 1
    row = db.one("SELECT * FROM tasks WHERE id = ?", (ids[0],))
    assert (row["name"], row["cron"]) == ("小浣熊每日任务", "25 8 * * *")
    assert db.loads(row["adapter_actions"], []) == [{"platform": "xiaohuanxiong", "action": "xhx_tasks"}]
    assert seed.ensure_xhx_daily_task() == []           # 幂等


def test_runner_action_rejects_unknown_options(client):
    aid = add()
    with pytest.raises(ValueError):
        runner.check_action_options("xhx_tasks", {"tasks": ["nope"]})
    with pytest.raises(ValueError):
        runner.check_action_options("xhx_tasks", {"bogus": 1})
    runner.check_action_options("xhx_tasks", {"tasks": ["daily_points"]})

# ------------------------------------------------------------------ 桌面客户端自动化（每日积分 / 社区今日打卡）
def _cal_route(today, checked, sequence=None):
    cal = {"biz_code": "success", "data": {"activity_status": "active", "cycles": [{
        "cycle_index": 2, "cycle_start": today, "cycle_end": today, "makeup_used": 0, "makeup_limit": 2,
        "days": [{"date": today, "status": "checked_auto" if checked else "today"}]}]}}
    return [(200, cal) for _ in (sequence or [1])]


def test_run_account_daily_points_claims_via_desktop_client(monkeypatch):
    """HTTP 的 grant 回 granted=false：改请官方桌面客户端点「领取积分」，到账后记 done + 本次 gained 300。"""
    freeze_today(monkeypatch)
    fake = Fake({XHX_SET: [_setting("claimable")],
                 XHX_GRANT: [(200, {"code": 0, "data": {"granted": False, "popup": None}})],
                 XHX_BAL: [_balance()]})
    route_all(monkeypatch, fake)
    calls = []

    def desktop_claim(adapter, info=None, **kw):
        calls.append(adapter.token)
        return {"ok": True, "code": "desktop_claimed", "points": 300,
                "message": "经官方桌面客户端领取每日积分 +300"}

    monkeypatch.setattr(xhx_tasks.xhx_desktop, "claim_daily_points", desktop_claim)
    aid = add()
    items = xhx_tasks.run_account(aid, {"tasks": ["daily_points"]}, force=True)
    row = db.one("SELECT * FROM xhx_task_records WHERE account_id = ? AND task_key = 'daily_points'", (aid,))
    assert (row["status"], row["points"]) == ("done", 300)
    assert "官方桌面客户端" in row["message"]
    assert items[0]["result"] == "ok" and items[0]["gained_points"] == 300 and items[0]["code"] == ""
    detail = db.loads(row["detail_json"], {})
    assert detail["desktop"] == {"ok": True, "code": "desktop_claimed", "points": 300,
                                 "message": "经官方桌面客户端领取每日积分 +300"}
    assert detail["gain"] == 300 and len(calls) == 1


def test_run_account_daily_points_desktop_already_keeps_gain_zero(monkeypatch):
    """客户端回读已是 claimed（already）：记 done，但本次不算新到账（gained 0，避免重复记财务流水）。"""
    freeze_today(monkeypatch)
    fake = Fake({XHX_SET: [_setting("claimable")],
                 XHX_GRANT: [(200, {"code": 0, "data": {"granted": False, "popup": None}})],
                 XHX_BAL: [_balance()]})
    route_all(monkeypatch, fake)
    monkeypatch.setattr(xhx_tasks.xhx_desktop, "claim_daily_points", lambda adapter, **kw: {
        "ok": True, "code": "already", "points": 0, "message": "今日每日积分已到账（客户端回读）"})
    aid = add()
    items = xhx_tasks.run_account(aid, {"tasks": ["daily_points"]}, force=True)
    row = db.one("SELECT * FROM xhx_task_records WHERE account_id = ? AND task_key = 'daily_points'", (aid,))
    assert (row["status"], row["points"]) == ("done", 300)
    assert items[0]["result"] == "ok" and items[0]["gained_points"] == 0


def test_run_account_daily_points_desktop_failure_stays_manual(monkeypatch):
    freeze_today(monkeypatch)
    fake = Fake({XHX_SET: [_setting("claimable")],
                 XHX_GRANT: [(200, {"code": 0, "data": {"granted": False, "popup": None}})],
                 XHX_BAL: [_balance()]})
    route_all(monkeypatch, fake)
    aid = add()
    items = xhx_tasks.run_account(aid, {"tasks": ["daily_points"]}, force=True)
    row = db.one("SELECT * FROM xhx_task_records WHERE account_id = ? AND task_key = 'daily_points'", (aid,))
    assert (row["status"], row["points"]) == ("manual", 0)
    assert "自动经桌面客户端领取也没成功" in row["message"] and _NO_DESKTOP in row["message"]
    # 客户端那条也没成、剩下的只有网页端滑块：结果记需人工（manual），不记失败
    assert items[0]["result"] == "manual" and items[0]["code"] == "captcha_required"


def test_community_daily_auto_via_desktop_client(monkeypatch):
    """今日未打卡 → 接管桌面客户端发首轮生成（替身返回成功）→ 回读日历已打卡 → 记 done。"""
    today = freeze_today(monkeypatch)
    fake = Fake({
        XHX_CASES: [(200, {"code": 0, "data": {"activity_code": "2026-winter", "cases": [
            {"date": today, "available": True, "name": "今日案例", "example_id": "ex-1",
             "prompt": "客户想减少每周人工汇总门店数据的时间"}]}})],
        ("GET", COMM + "/activities/2026-winter/checkin/calendar"): _cal_route(today, False) + _cal_route(today, True),
        ("GET", COMM + "/activities/2026-winter/me/assets"): [
            (200, {"biz_code": "success", "data": {"draw_count": 0, "nut_balance": 52, "remaining_makeup_quota": 0}})],
        ("GET", COMM + "/activities/2026-winter/me/lottery-records"): [
            (200, {"biz_code": "success", "data": {"items": []}})],
    })
    route_all(monkeypatch, fake)
    seen = []

    def desktop_checkin(adapter, case=None, info=None, **kw):
        seen.append(case or {})
        return {"ok": True, "code": "desktop_checkin",
                "message": "经官方桌面客户端用今日案例发首轮生成，打卡已计入（累计 6 天）"}

    monkeypatch.setattr(xhx_tasks.xhx_desktop, "community_daily_checkin", desktop_checkin)
    aid = add()
    items = xhx_tasks.run_account(aid, {"tasks": ["community_daily"]}, force=True)
    row = db.one("SELECT * FROM xhx_task_records WHERE account_id = ? AND task_key = 'community_daily'", (aid,))
    assert row["status"] == "done" and "今日社区打卡已完成" in row["message"]
    detail = db.loads(row["detail_json"], {})
    assert detail["today_checked_in"] is True
    assert detail["desktop"] == {"ok": True, "code": "desktop_checkin",
                                 "message": "经官方桌面客户端用今日案例发首轮生成，打卡已计入（累计 6 天）"}
    assert seen and seen[0].get("name") == "今日案例"
    assert items[0]["result"] == "ok"


def test_community_daily_desktop_unavailable_stays_manual(monkeypatch):
    today = freeze_today(monkeypatch)
    fake = Fake({
        XHX_CASES: [(200, {"code": 0, "data": {"activity_code": "2026-winter", "cases": [
            {"date": today, "available": True, "name": "今日案例", "example_id": "ex-1"}]}})],
        ("GET", COMM + "/activities/2026-winter/checkin/calendar"): _cal_route(today, False),
        ("GET", COMM + "/activities/2026-winter/me/assets"): [
            (200, {"biz_code": "success", "data": {"draw_count": 0, "nut_balance": 52, "remaining_makeup_quota": 0}})],
        ("GET", COMM + "/activities/2026-winter/me/lottery-records"): [
            (200, {"biz_code": "success", "data": {"items": []}})],
    })
    route_all(monkeypatch, fake)
    aid = add()
    items = xhx_tasks.run_account(aid, {"tasks": ["community_daily"]}, force=True)
    row = db.one("SELECT * FROM xhx_task_records WHERE account_id = ? AND task_key = 'community_daily'", (aid,))
    assert row["status"] == "manual" and "自动经桌面客户端" in row["message"]
    detail = db.loads(row["detail_json"], {})
    assert detail["launch_url"] == "office-raccoon://scenario?exampleId=ex-1&source=checkin"
    assert items[0]["result"] == "failed" and items[0]["code"] == "desktop_required"


def test_desktop_module_reports_missing_client(monkeypatch):
    from app.services import xhx_desktop
    monkeypatch.setattr(xhx_desktop, "exe_path", lambda: None)
    res = xhx_desktop.claim_daily_points(object())
    assert res["ok"] is False and res["code"] == "desktop_missing" and res["points"] == 0
    res = xhx_desktop.community_daily_checkin(object(), {})
    assert res["ok"] is False and res["code"] == "desktop_missing"


class _FakePage:
    """替身页面：记录被点的文字 / 被填的输入框，不碰真实客户端。"""

    def __init__(self, texts=(), composer="", fill_on=None):
        self.texts = list(texts)
        self.composer = composer
        self.fill_on = dict(fill_on or {})
        self.clicked = []
        self.sent = False

    def click_text(self, texts):
        for t in texts:
            if t in self.texts:
                self.clicked.append(t)
                if t in self.fill_on:
                    self.composer = self.fill_on[t]
                return t
        return None

    def eval(self, expression):
        # 首页正文里出现「去打卡」时，返回带该字样的正文；composer 部分拼在后面（对齐真实页面的 innerText 语义）
        lead = "去打卡 " if "去打卡" in self.texts else ""
        return lead + (self.composer or "")

    def click_selector(self, selector):
        self.sent = True
        return True


class _StubAdapter:
    """只提供 xhx_desktop 用到的两个只读方法。"""

    token = "tok"

    def __init__(self, key, states):
        self.key = key
        self.states = list(states)
        self.n = 0

    def _next(self):
        self.n += 1
        return self.states[min(self.n - 1, len(self.states) - 1)]

    def daily_state(self):
        return self._next() if self.key == "daily_state" else None

    def community_status(self):
        return self._next() if self.key == "community_status" else {}


def _yield_page(page):
    import contextlib

    @contextlib.contextmanager
    def ctx():
        yield page
    return ctx()


def test_desktop_claim_clicks_client_button_and_waits_for_claimed(monkeypatch):
    page = _FakePage(["首页", "领取积分"])
    monkeypatch.setattr(xhx_desktop, "available", lambda: True)
    monkeypatch.setattr(xhx_desktop, "_client_session", lambda adapter, info: _yield_page(page))
    monkeypatch.setattr(xhx_desktop.time, "sleep", lambda s: None)
    adapter = _StubAdapter("daily_state", [{"claimed": False}, {"claimed": True, "points": 300}])
    res = xhx_desktop.claim_daily_points(adapter)
    assert res == {"ok": True, "code": "desktop_claimed", "points": 300,
                   "message": "经官方桌面客户端领取每日积分 +300"}
    assert page.clicked == ["领取积分"]


def test_desktop_claim_reports_missing_button(monkeypatch):
    page = _FakePage(["首页"])
    monkeypatch.setattr(xhx_desktop, "available", lambda: True)
    monkeypatch.setattr(xhx_desktop, "_client_session", lambda adapter, info: _yield_page(page))
    monkeypatch.setattr(xhx_desktop.time, "sleep", lambda s: None)
    adapter = _StubAdapter("daily_state", [{"claimed": False}])
    res = xhx_desktop.claim_daily_points(adapter)
    assert res["ok"] is False and res["code"] == "claim_button_missing"


def test_desktop_community_sends_today_case_and_waits_for_calendar(monkeypatch):
    prompt = "客户想减少每周人工汇总门店数据的时间，先试两家门店；数据来源和系统对接未定。请做试点方案。"
    page = _FakePage(["首页", "去打卡"], fill_on={"去打卡": prompt})
    monkeypatch.setattr(xhx_desktop, "available", lambda: True)
    monkeypatch.setattr(xhx_desktop, "_client_session", lambda adapter, info: _yield_page(page))
    monkeypatch.setattr(xhx_desktop.time, "sleep", lambda s: None)
    adapter = _StubAdapter("community_status", [
        {"ok": True, "today_checked_in": False, "total_checkin_days": 5},
        {"ok": True, "today_checked_in": False, "total_checkin_days": 5},
        {"ok": True, "today_checked_in": True, "total_checkin_days": 6},
    ])
    res = xhx_desktop.community_daily_checkin(adapter, {"name": "今日案例", "prompt": prompt},
                                              timeout=600, poll=0)
    assert res["ok"] is True and res["code"] == "desktop_checkin" and "累计 6 天" in res["message"]
    assert page.sent is True and "去打卡" in page.clicked


def test_desktop_community_reports_unfilled_composer(monkeypatch):
    page = _FakePage(["首页", "去打卡"])          # 点了去打卡但输入框还是空的
    monkeypatch.setattr(xhx_desktop, "available", lambda: True)
    monkeypatch.setattr(xhx_desktop, "_client_session", lambda adapter, info: _yield_page(page))
    monkeypatch.setattr(xhx_desktop.time, "sleep", lambda s: None)
    adapter = _StubAdapter("community_status", [{"ok": True, "today_checked_in": False}])
    res = xhx_desktop.community_daily_checkin(adapter, {"name": "今日案例", "prompt": "客户想减少每周人工汇总门店数据"},
                                              timeout=1, poll=0)
    assert res["ok"] is False and res["code"] == "case_not_filled"

def test_overview_streak_with_no_done_today(monkeypatch):
    """今天未完成时按字符串日期回看昨天，不能把 date 和 str 混用（面板 500 回归）。"""
    aid = add()
    today = config.today()
    for offset, status in ((1, "done"), (2, "done"), (3, "manual")):
        day = (today - timedelta(days=offset)).isoformat()
        db.insert("xhx_task_records", {"account_id": aid, "run_date": day, "task_key": "daily_points",
                                       "task_name": "每日积分", "status": status, "points": 300,
                                       "message": "", "attempts": 1, "detail_json": "{}",
                                       "started_at": db.now(), "finished_at": db.now(), "updated_at": db.now()})
    data = xhx_tasks.overview(days=7)
    assert data["accounts"][0]["streak_days"] == 2


def test_desktop_spec_accepts_chinese_process_name():
    """商汤小浣熊.exe 含中文，接管规格校验要放行 Unicode 进程名（路径仍按 exe 白名单校验）。"""
    spec = xhx_desktop._spec()
    assert spec["process"] == ["商汤小浣熊.exe"]
    from app.channels import takeover
    assert takeover._checked_spec(spec) == spec



# ------------------------------------------------------------------ 2026-12-25：身份判重 / 平台累计打卡口径 / 客户端切号与单会话轮换
def _jwt_cred(sub: str, *, token_field: str = "raccoon_token", user_id: str = "", sid: str = "1") -> dict:
    token = jwt(sub=sub, sid=sid, iss="xiaohuanxiong.com/iam")
    if token_field == "xhx_token":
        tail = "; office_identity=personal" + (f"; user_id={user_id}" if user_id else "")
        cookie = f"xhx_token={token}{tail}"
    else:
        cookie = f"raccoon_token={token}"
    return {"cookie": cookie}


def test_xhx_identity_dedup_uses_jwt_sub_and_cookie_user_id():
    from app.api import accounts as accounts_api
    a = _jwt_cred("pu-01a27ee5-98e2-73db-bf70-35f4543cc30e")
    b = _jwt_cred("pu-01a27eef-f4c6-7c71-98d3-6a08d5aaddc6", token_field="xhx_token",
                  user_id="8570327", sid="2")
    b2 = _jwt_cred("pu-01a27eef-f4c6-7c71-98d3-6a08d5aaddc6", token_field="xhx_token",
                   user_id="8570327", sid="3")
    ids_a = accounts_api._credential_identities(a)
    ids_b = accounts_api._credential_identities(b)
    assert "pu-01a27ee5-98e2-73db-bf70-35f4543cc30e" in ids_a
    assert "pu-01a27eef-f4c6-7c71-98d3-6a08d5aaddc6" in ids_b and "8570327" in ids_b
    assert not (ids_a & ids_b)
    assert ids_b & accounts_api._credential_identities(b2)


def test_api_manual_add_rejects_same_xhx_identity_with_new_token(client):
    c1 = _jwt_cred("pu-01a27eef-f4c6-7c71-98d3-6a08d5aaddc6", token_field="xhx_token",
                   user_id="8570327", sid="1")
    c2 = _jwt_cred("pu-01a27eef-f4c6-7c71-98d3-6a08d5aaddc6", token_field="xhx_token",
                   user_id="8570327", sid="2")
    r1 = client.post("/api/accounts", json={"platform": "xiaohuanxiong", "alias": "小浣熊157手机",
                                            "credential_ref": json.dumps(c1)})
    assert r1.status_code == 200, r1.text
    r2 = client.post("/api/accounts", json={"platform": "xiaohuanxiong", "alias": "小浣熊157手机重复",
                                            "credential_ref": json.dumps(c2)})
    assert r2.status_code == 409 and "已经存在" in r2.text
    assert db.scalar("SELECT COUNT(*) FROM accounts WHERE platform = 'xiaohuanxiong'") == 1


def test_import_local_replaces_same_xhx_account_instead_of_creating_duplicate(client, monkeypatch):
    from app.adapters import local as local_mod
    c1 = _jwt_cred("pu-01a27eef-f4c6-7c71-98d3-6a08d5aaddc6", token_field="xhx_token",
                   user_id="8570327", sid="1")
    c2 = _jwt_cred("pu-01a27eef-f4c6-7c71-98d3-6a08d5aaddc6", token_field="xhx_token",
                   user_id="8570327", sid="2")
    payload = iter([json.dumps(c1, ensure_ascii=False), json.dumps(c2, ensure_ascii=False)])
    monkeypatch.setattr(local_mod, "credential_for",
                        lambda platform, source: (next(payload), "cn", "商汤小浣熊（桌面客户端）"))
    r1 = client.post("/api/accounts/import", json={"platform": "xiaohuanxiong", "source": "C:/fake/auth.json"})
    assert r1.status_code == 200, r1.text
    r2 = client.post("/api/accounts/import", json={"platform": "xiaohuanxiong", "source": "C:/fake/auth.json"})
    assert r2.status_code == 200, r2.text
    assert r1.json()["id"] == r2.json()["id"] and r2.json().get("replaced") is True
    rows = db.all("SELECT * FROM accounts WHERE platform = 'xiaohuanxiong'")
    assert len(rows) == 1
    stored = json.loads(security.decrypt(rows[0]["credential_ref"]))
    assert stored["cookie"] == c2["cookie"]


def _insert_xhx_record(account_id, run_date, task_key, status="done", points=0, message="", detail=None):
    db.insert("xhx_task_records", {
        "account_id": account_id, "run_date": run_date, "task_key": task_key,
        "task_name": xhx_tasks.TASK_BY_KEY.get(task_key, {}).get("name", task_key),
        "status": status, "points": int(points or 0), "message": message, "attempts": 1,
        "detail_json": json.dumps(detail or {}, ensure_ascii=False),
        "started_at": db.now(), "finished_at": db.now(), "updated_at": db.now()})


def test_overview_streak_reads_platform_total_checkin_days():
    """streak_days 口径 = 平台侧累计打卡天数，不能被本地每日积分连续天数或 days 窗口截断。"""
    aid = add()
    today = config.today()
    for offset in (0, 1):
        _insert_xhx_record(aid, (today - timedelta(days=offset)).isoformat(), "daily_points", "done", 300)
    _insert_xhx_record(aid, today.isoformat(), "community_checkin", "done",
                       detail={"today_checked_in": True, "total_checkin_days": 7})
    card = xhx_tasks.overview(days=7)["accounts"][0]
    assert card["streak_days"] == 7
    assert card["streak_source"] == "platform_checkin"
    assert card["daily_points_streak"] == 2
    assert xhx_tasks.overview(days=1)["accounts"][0]["streak_days"] == 7


def test_overview_streak_platform_total_outside_window_and_local_fallback():
    aid = add()
    yesterday = (config.today() - timedelta(days=1)).isoformat()
    _insert_xhx_record(aid, yesterday, "community_daily", "done",
                       detail={"today_checked_in": True, "total_checkin_days": 7})
    card = xhx_tasks.overview(days=1)["accounts"][0]
    assert card["streak_days"] == 7 and card["streak_source"] == "platform_checkin"
    other = add(alias="没有平台累计记录")
    _insert_xhx_record(other, config.today().isoformat(), "daily_points", "done", 300)
    card2 = next(c for c in xhx_tasks.overview(days=7)["accounts"] if c["id"] == other)
    assert card2["streak_days"] == 1 and card2["streak_source"] == "local_daily_points"


def test_client_session_quits_backs_up_verifies_and_restores(monkeypatch, tmp_path):
    auth = tmp_path / "auth.json"
    orig_token = jwt(sub="pu-account-a", sid="a")
    target_token = jwt(sub="pu-account-b", sid="b")
    fresh_token = jwt(sub="pu-account-b", sid="b2")
    original_text = json.dumps({"access_token": orig_token, "office_identity": "personal"})
    auth.write_text(original_text, encoding="utf-8")
    monkeypatch.setattr(xhx_desktop, "_auth_path", lambda: auth)
    monkeypatch.setattr(xhx_desktop, "exe_path", lambda: r"C:\fake\商汤小浣熊.exe")
    monkeypatch.setattr(xhx_desktop.time, "sleep", lambda s: None)
    events = []
    monkeypatch.setattr(xhx_desktop.procs, "running",
                        lambda names: ["商汤小浣熊.exe"] if names else [])

    def quit_verified(names, exe, *a, **kw):
        events.append(("quit", tuple(names), exe))
        return True

    monkeypatch.setattr(xhx_desktop.procs, "quit_verified", quit_verified)

    class Adapter:
        token = target_token
        cookie = f"xhx_token={target_token}; office_identity=personal; user_id=8570327"

    class Page:
        def eval(self, expression):
            if "getWebAuth" in expression:
                return {"ok": True, "accessToken": target_token, "accountId": "8570327"}
            return ""

    class Holder:
        def __init__(self, spec, restart_running=False):
            self.closed = False
            events.append(("takeover", restart_running))

        def open(self):
            cur = json.loads(auth.read_text(encoding="utf-8"))
            events.append(("open", cur.get("access_token") == target_token))
            return Page()

        def close(self):
            # 模拟客户端在退出前把令牌续期了
            auth.write_text(json.dumps({"access_token": fresh_token, "office_identity": "personal"}),
                            encoding="utf-8")
            self.closed = True
            events.append(("close", self.closed))

    monkeypatch.setattr(xhx_desktop.takeover, "Takeover", Holder)
    info = {}
    with xhx_desktop._client_session(Adapter(), info) as page:
        assert isinstance(page, Page)
        cur = json.loads(auth.read_text(encoding="utf-8"))
        assert cur["access_token"] == target_token
        backup = tmp_path / "auth.json.aicontrol-backup"
        assert backup.read_text(encoding="utf-8") == original_text
    assert events[0] == ("quit", ("商汤小浣熊.exe",), r"C:\fake\商汤小浣熊.exe")
    assert ("open", True) in events and ("close", True) in events
    assert json.loads(auth.read_text(encoding="utf-8"))["access_token"] == orig_token
    assert info["switched"] is True and info["identity"]["sub"] == "pu-account-b"
    assert not info.get("restore_error")
    update = info["credential_update"]["cookie"]
    assert update.startswith(f"xhx_token={fresh_token}") and "user_id=8570327" in update


def test_client_session_identity_mismatch_restores_auth(monkeypatch, tmp_path):
    auth = tmp_path / "auth.json"
    original_text = json.dumps({"access_token": jwt(sub="pu-account-a"), "office_identity": "personal"})
    auth.write_text(original_text, encoding="utf-8")
    target_token = jwt(sub="pu-account-b")
    other_token = jwt(sub="pu-account-c")
    monkeypatch.setattr(xhx_desktop, "_auth_path", lambda: auth)
    monkeypatch.setattr(xhx_desktop, "exe_path", lambda: r"C:\fake\商汤小浣熊.exe")
    monkeypatch.setattr(xhx_desktop.time, "sleep", lambda s: None)
    monkeypatch.setattr(xhx_desktop.procs, "running", lambda names: [])

    class Adapter:
        token = target_token
        cookie = f"raccoon_token={target_token}"

    class Page:
        def eval(self, expression):
            if "getWebAuth" in expression:
                return {"ok": True, "accessToken": other_token, "accountId": "999"}
            return ""

    closed = []

    class Holder:
        def __init__(self, spec, restart_running=False):
            pass

        def open(self):
            return Page()

        def close(self):
            closed.append(True)

    monkeypatch.setattr(xhx_desktop.takeover, "Takeover", Holder)
    info = {}
    with pytest.raises(ChannelError) as exc:
        with xhx_desktop._client_session(Adapter(), info):
            pytest.fail("身份不一致时不应该进入会话")
    assert exc.value.code == "identity_mismatch"
    assert auth.read_text(encoding="utf-8") == original_text
    assert closed and info["switched"] is True


def test_desktop_claim_reclicks_when_first_click_does_not_land(monkeypatch):
    page = _FakePage(["首页", "领取积分"])
    monkeypatch.setattr(xhx_desktop, "available", lambda: True)
    monkeypatch.setattr(xhx_desktop, "_client_session", lambda adapter, info: _yield_page(page))
    monkeypatch.setattr(xhx_desktop.time, "sleep", lambda s: None)
    adapter = _StubAdapter("daily_state", [{"claimed": False}] * 6 + [{"claimed": True, "points": 300}])
    res = xhx_desktop.claim_daily_points(adapter)
    assert res["ok"] is True and res["code"] == "desktop_claimed"
    assert page.clicked.count("领取积分") >= 2


def test_desktop_claim_timeout_is_bounded(monkeypatch):
    page = _FakePage(["首页", "领取积分"])
    monkeypatch.setattr(xhx_desktop, "available", lambda: True)
    monkeypatch.setattr(xhx_desktop, "_client_session", lambda adapter, info: _yield_page(page))
    monkeypatch.setattr(xhx_desktop.time, "sleep", lambda s: None)
    adapter = _StubAdapter("daily_state", [{"claimed": False}])
    res = xhx_desktop.claim_daily_points(adapter, timeout=10)
    assert res["ok"] is False and res["code"] == "claim_timeout"


class _ConsentRetryPage:
    def __init__(self, prompt):
        self.prompt = prompt
        self.consent = False
        self.clicks = []
        self.composer = ""
        self.sent = False
        self.checkin_clicks = 0

    def click_text(self, texts):
        for t in texts:
            if t == "同意并继续" and not self.consent:
                self.consent = True
                self.clicks.append(t)
                return t
            if t == "去打卡":
                self.checkin_clicks += 1
                self.clicks.append(t)
                if self.consent:
                    self.composer = self.prompt
                return t
            if t == "首页":
                self.clicks.append(t)
                return t
        return None

    def eval(self, expression):
        return "去打卡 " + ("请先同意活动规则 " if not self.consent else "") + (self.composer or "")

    def click_selector(self, selector):
        self.sent = True
        return True


def test_desktop_community_accepts_consent_and_retries_until_filled(monkeypatch):
    prompt = "客户想减少每周人工汇总门店数据的时间，先试两家门店"
    page = _ConsentRetryPage(prompt)
    monkeypatch.setattr(xhx_desktop, "available", lambda: True)
    monkeypatch.setattr(xhx_desktop, "_client_session", lambda adapter, info: _yield_page(page))
    monkeypatch.setattr(xhx_desktop.time, "sleep", lambda s: None)
    adapter = _StubAdapter("community_status", [
        {"ok": True, "today_checked_in": False, "total_checkin_days": 6},
        {"ok": True, "today_checked_in": True, "total_checkin_days": 7},
    ])
    res = xhx_desktop.community_daily_checkin(adapter, {"name": "今日案例", "prompt": prompt},
                                              timeout=600, poll=0)
    assert res["ok"] is True and res["code"] == "desktop_checkin" and "累计 7 天" in res["message"]
    assert "同意并继续" in page.clicks and page.checkin_clicks >= 2 and page.sent


def test_run_account_claim_and_checkin_share_one_client_session(monkeypatch):
    import contextlib
    today = freeze_today(monkeypatch)
    fake = Fake({
        XHX_SET: [_setting("claimable")],
        XHX_GRANT: [(200, {"code": 0, "data": {"granted": False, "popup": None}})],
        XHX_BAL: [_balance()],
        XHX_CASES: [(200, {"code": 0, "data": {"activity_code": "2026-winter", "cases": [
            {"date": today, "available": True, "name": "今日案例", "example_id": "ex-1",
             "prompt": "客户想减少每周人工汇总门店数据的时间"}]}})],
        ("GET", COMM + "/activities/2026-winter/checkin/calendar"):
            [(200, {"biz_code": "success", "data": {"activity_status": "active", "cycles": [{
                "cycle_index": 2, "cycle_start": today, "cycle_end": today, "makeup_used": 0,
                "makeup_limit": 2, "days": [{"date": today, "status": status}]}]}})
             for status in ("today", "checked_auto")],
        ("GET", COMM + "/activities/2026-winter/me/assets"): [
            (200, {"biz_code": "success", "data": {"draw_count": 0, "nut_balance": 52,
                                                   "remaining_makeup_quota": 0}})],
        ("GET", COMM + "/activities/2026-winter/me/lottery-records"): [
            (200, {"biz_code": "success", "data": {"items": []}})],
    })
    route_all(monkeypatch, fake)
    monkeypatch.setattr(xhx_tasks.xhx_desktop, "available", lambda: True)
    opened = []

    @contextlib.contextmanager
    def fake_session(adapter, info):
        opened.append(adapter.token)
        yield object()

    monkeypatch.setattr(xhx_tasks.xhx_desktop, "_client_session", fake_session)
    monkeypatch.setattr(xhx_tasks.xhx_desktop, "claim_daily_points_on",
                        lambda page, adapter, **kw: {"ok": True, "code": "desktop_claimed", "points": 300,
                                                     "message": "经官方桌面客户端领取每日积分 +300"})
    monkeypatch.setattr(xhx_tasks.xhx_desktop, "community_daily_checkin_on",
                        lambda page, adapter, case, **kw: {"ok": True, "code": "desktop_checkin",
                                                           "message": "经官方桌面客户端打卡（累计 7 天）"})
    aid = add()
    items = xhx_tasks.run_account(aid, {"tasks": ["daily_points", "community_daily"]}, force=True)
    rows = {r["task_key"]: r for r in db.all(
        "SELECT * FROM xhx_task_records WHERE account_id = ?", (aid,))}
    assert len(opened) == 1
    assert (rows["daily_points"]["status"], rows["daily_points"]["points"]) == ("done", 300)
    assert rows["community_daily"]["status"] == "done"
    by = {i["target"]: i for i in items}
    assert by["daily_points"]["gained_points"] == 300 and by["daily_points"]["result"] == "ok"
    assert by["community_daily"]["result"] == "ok"


def test_run_rotation_processes_accounts_in_order_and_continues_after_error(monkeypatch):
    a1 = add(alias="轮换A")
    a2 = add(alias="轮换B")
    calls = []

    def fake_run(account_id, opts=None, *, force=False):
        calls.append(account_id)
        if account_id == a2:
            raise RuntimeError("boom")
        return [xhx_tasks._item("daily_points", "ok", "完成")]

    monkeypatch.setattr(xhx_tasks, "run_account", fake_run)
    out = xhx_tasks.run_rotation([a1, a2], {"tasks": ["daily_points"]})
    assert calls == [a1, a2]
    assert [i["account_id"] for i in out] == [a1, a2]
    assert out[0]["result"] == "ok" and out[1]["code"] == "exception" and "boom" in out[1]["message"]
    assert out[1]["alias"] == "轮换B"


def test_scheduled_task_runs_xhx_accounts_in_rotation_order(monkeypatch):
    from app import seed
    from app.services import task_service
    a1 = add(alias="定时轮换A")
    a2 = add(alias="定时轮换B")
    task_id = seed.ensure_xhx_daily_task()[0]
    calls = []

    def fake_run(account_id, opts=None, *, force=False):
        calls.append(account_id)
        return [xhx_tasks._item("daily_points", "ok", "完成")]

    monkeypatch.setattr(xhx_tasks, "run_account", fake_run)
    monkeypatch.setattr(task_service.notifier, "failed_event", lambda *a, **kw: {})
    out = task_service.run_task(task_id, kind="schedule")
    assert calls == [a1, a2]
    assert out["status"] == "success" and out["ok"] == 2
    row = db.one("SELECT last_run, retry_at FROM tasks WHERE id = ?", (task_id,))
    assert row["last_run"]

# ------------------------------------------------------------------ 签到记录 / 积分账本同步
def test_run_account_claim_writes_checkin_and_ledger_to_service_db(monkeypatch):
    """每日积分真领到：checkin_records + signin 流水落到服务使用的库（config.DB_PATH）。"""
    today = freeze_today(monkeypatch)
    fake = Fake({
        XHX_SET: [_setting("claimable")],
        XHX_GRANT: [(200, {"code": 0, "data": {"granted": True, "popup": {"points": 300}}})],
        XHX_BAL: [_balance(1200), _balance(1500)],
    })
    route_all(monkeypatch, fake)
    aid = add()
    items = xhx_tasks.run_account(aid, {"tasks": ["daily_points"]}, force=True)
    assert items[0]["result"] == "ok" and items[0]["gained_points"] == 300
    rec = db.one("SELECT * FROM checkin_records WHERE account_id = ? AND checkin_date = ?", (aid, today))
    assert rec is not None
    assert (rec["result"], rec["gained_points"], rec["points_before"], rec["points_after"], rec["code"]) == \
        ("ok", 300, 1200, 1500, "")
    detail = db.loads(rec["detail_json"], {})
    assert detail["source"] == "http_grant" and detail["succeeded"]
    ledger = db.all("SELECT * FROM point_ledgers WHERE account_id = ? ORDER BY id", (aid,))
    assert [(r["reason"], r["change"], r["balance_after"], r["ref_id"]) for r in ledger] == [
        ("signin", 300, 1500, f"signin:{aid}:{today}")]
    snap = db.one("SELECT * FROM balance_snapshots WHERE account_id = ? AND day = ?", (aid, today))
    assert snap["balance"] == 1500 and snap["source"] == "reported"
    # 写库目标 = 服务使用的库：连接文件与 config.DB_PATH 是同一个文件，另开连接能读到这两张表的写入
    files = [r[2] for r in db.conn().execute("PRAGMA database_list").fetchall() if r[1] == "main"]
    assert files and os.path.samefile(files[0], config.DB_PATH)
    raw = sqlite3.connect(str(config.DB_PATH))
    try:
        assert raw.execute("SELECT COUNT(*) FROM checkin_records WHERE account_id = ? AND checkin_date = ?",
                           (aid, today)).fetchone()[0] == 1
        assert raw.execute("SELECT COUNT(*) FROM point_ledgers WHERE account_id = ? AND ref_id = ?",
                           (aid, f"signin:{aid}:{today}")).fetchone()[0] == 1
    finally:
        raw.close()


def test_run_account_client_claim_updates_failed_record_and_calibrates_ledger(monkeypatch):
    """03:35 的 manual_claim 失败行 → 平台客户端领取后原地改 ok，账本补 signin +300 与余额校准。"""
    today = freeze_today(monkeypatch)
    fake = Fake({
        XHX_SET: [_setting("claimable")],
        XHX_GRANT: [(200, {"code": 0, "data": {"granted": False, "popup": None}})],
        XHX_BAL: [_balance(12244), _balance(12244), _balance(12291)],
    })
    route_all(monkeypatch, fake)
    monkeypatch.setattr(xhx_tasks.xhx_desktop, "claim_daily_points", lambda adapter, **kw: {
        "ok": True, "code": "desktop_claimed", "points": 300,
        "message": "经官方桌面客户端领取每日积分 +300"})
    aid = add()
    db.insert("point_ledgers", {"account_id": aid, "ts": f"{today}T03:35:53.776432", "change": -31,
                                "balance_after": 12244, "reason": "adjust",
                                "ref_id": f"adjust:{aid}:{today}:112:1", "note": "余额校准"})
    rec_id = db.insert("checkin_records", {
        "account_id": aid, "checkin_date": today, "result": "failed", "gained_points": 0,
        "points_before": 12244, "points_after": 12244, "streak_days": 0,
        "detail_json": json.dumps({"message": "每日积分仍待领取", "failed": ["每日积分仍待领取"]}, ensure_ascii=False),
        "started_at": f"{today}T03:35:53.297203", "finished_at": f"{today}T03:35:53.776432",
        "attempts": 1, "code": "manual_claim", "channel": "http"})
    db.insert("xhx_task_records", {"account_id": aid, "run_date": today, "task_key": "community_daily",
                                   "task_name": "社区今日打卡", "status": "done", "points": 0, "message": "已打卡",
                                   "attempts": 1, "detail_json": json.dumps({"total_checkin_days": 7}),
                                   "started_at": db.now(), "finished_at": db.now(), "updated_at": db.now()})
    items = xhx_tasks.run_account(aid, {"tasks": ["daily_points"]}, force=True)
    assert items[0]["result"] == "ok" and items[0]["gained_points"] == 300
    rec = db.one("SELECT * FROM checkin_records WHERE id = ?", (rec_id,))
    assert (rec["result"], rec["gained_points"], rec["points_before"], rec["points_after"],
            rec["streak_days"], rec["code"], rec["channel"], rec["attempts"]) == \
        ("ok", 300, 12244, 12291, 7, "", "cdp", 2)
    detail = db.loads(rec["detail_json"], {})
    assert detail["source"] == "platform_client" and detail["source_label"] == "平台客户端领取"
    assert detail["total_checkin_days"] == 7 and detail["streak_source"] == "platform_checkin"
    assert detail["gain"] == 300
    assert detail["earlier"] and detail["earlier"][0]["status"] == "failed"
    assert detail["earlier"][0]["code"] == "manual_claim"
    ledger = db.all("SELECT * FROM point_ledgers WHERE account_id = ? ORDER BY id", (aid,))
    assert [(r["reason"], r["change"], r["balance_after"]) for r in ledger] == [
        ("adjust", -31, 12244), ("signin", 300, 12544), ("adjust", -253, 12291)]
    assert ledger[1]["ref_id"] == f"signin:{aid}:{today}"
    assert ledger[-1]["balance_after"] == rec["points_after"]
    snap = db.one("SELECT * FROM balance_snapshots WHERE account_id = ? AND day = ?", (aid, today))
    assert snap["balance"] == 12291 and snap["source"] == "reported"
    # 当天重跑（平台已到账 already）：不降级记录、不重复记流水
    fake2 = Fake({XHX_SET: [_setting("claimed")], XHX_BAL: [_balance(12291)]})
    route_all(monkeypatch, fake2)
    items2 = xhx_tasks.run_account(aid, {"tasks": ["daily_points"]}, force=True)
    assert items2[0]["gained_points"] == 0
    rec2 = db.one("SELECT * FROM checkin_records WHERE id = ?", (rec_id,))
    assert (rec2["result"], rec2["gained_points"], rec2["points_after"], rec2["attempts"]) == ("ok", 300, 12291, 2)
    assert db.scalar("SELECT COUNT(*) FROM point_ledgers WHERE account_id = ? AND reason = 'signin'", (aid,)) == 1


def test_run_account_already_syncs_checkin_record_without_ledger(monkeypatch):
    """平台已到账（already）：同步 checkin_records 为 already，不冒领不写 signin 流水。"""
    today = freeze_today(monkeypatch)
    fake = Fake({XHX_SET: [_setting("claimed")], XHX_BAL: [_balance(1300)]})
    route_all(monkeypatch, fake)
    aid = add()
    items = xhx_tasks.run_account(aid, {"tasks": ["daily_points"]}, force=True)
    assert items[0]["result"] == "ok" and items[0]["gained_points"] == 0
    rec = db.one("SELECT * FROM checkin_records WHERE account_id = ? AND checkin_date = ?", (aid, today))
    assert rec is not None
    assert (rec["result"], rec["gained_points"], rec["points_before"], rec["points_after"]) == \
        ("already", 0, 1300, 1300)
    assert db.scalar("SELECT COUNT(*) FROM point_ledgers WHERE account_id = ?", (aid,)) == 0


def test_runner_xhx_tasks_does_not_double_write_ledger(monkeypatch):
    """定时任务走 runner.run_action(xhx_tasks)：账本只能由 xhx_tasks 同步写一笔 signin，不能双记。"""
    freeze_today(monkeypatch)
    fake = Fake({XHX_SET: [_setting("claimable")],
                 XHX_GRANT: [(200, {"code": 0, "data": {"granted": True, "popup": {"points": 300}}})],
                 XHX_BAL: [_balance(1200), _balance(1500)]})
    route_all(monkeypatch, fake)
    aid = add()
    units = runner.run_action(aid, "xhx_tasks", {"tasks": ["daily_points"]}, force=True)
    assert len(units) == 1 and units[0]["result"] == "ok" and units[0]["gained_points"] == 300
    ledger = db.all("SELECT * FROM point_ledgers WHERE account_id = ? ORDER BY id", (aid,))
    assert [(r["reason"], r["change"], r["balance_after"]) for r in ledger] == [("signin", 300, 1500)]


def test_api_daily_checkin_and_task_center_agree_after_claim(client, monkeypatch):
    """签到日报与任务中心读同一份落库结果：今天成功 +300、累计打卡 7 天口径一致。"""
    today = freeze_today(monkeypatch)
    fake = Fake({XHX_SET: [_setting("claimable")],
                 XHX_GRANT: [(200, {"code": 0, "data": {"granted": True, "popup": {"points": 300}}})],
                 XHX_BAL: [_balance(1200), _balance(1500)]})
    route_all(monkeypatch, fake)
    aid = add(alias="小浣熊同步")
    db.insert("xhx_task_records", {"account_id": aid, "run_date": today, "task_key": "community_daily",
                                   "task_name": "社区今日打卡", "status": "done", "points": 0, "message": "已打卡",
                                   "attempts": 1, "detail_json": json.dumps({"total_checkin_days": 7}),
                                   "started_at": db.now(), "finished_at": db.now(), "updated_at": db.now()})
    run = client.post("/api/xiaohuanxiong/task-center/run", json={"account_id": aid, "tasks": ["daily_points"]})
    assert run.status_code == 200, run.text
    daily = client.get(f"/api/checkins/daily?date={today}").json()
    acct_daily = next(x for x in daily["items"] if x["account_id"] == aid)
    center = client.get("/api/xiaohuanxiong/task-center?days=7").json()
    card = next(c for c in center["accounts"] if c["id"] == aid)
    assert (acct_daily["state"], acct_daily["result"], acct_daily["gained_points"]) == ("success", "ok", 300)
    assert acct_daily["points_before"] == 1200 and acct_daily["points_after"] == 1500
    assert acct_daily["streak_days"] == 7
    assert (card["today_points"], card["streak_days"], card["streak_source"]) == (300, 7, "platform_checkin")
    assert acct_daily["streak_days"] == card["streak_days"]


# ------------------------------------------------------------------ 全自动（2026-12-26）
class _DomPage:
    """按表达式区分 innerText / textContent 的替身页面：真实客户端 innerText 只有 310 字，
    「去打卡」只出现在 textContent 里（2026-12-26 实机取证）。"""

    def __init__(self, inner="", text="", composer="", appear_after=None, fill_on_click=None):
        self.inner = inner
        self.text = text
        self.composer = composer
        self.appear_after = appear_after
        self.fill_on_click = fill_on_click
        self.body_reads = 0
        self.clicked = []
        self.sent = False

    def eval(self, expression):
        if "ProseMirror" in expression:
            self.body_reads += 1
            if self.appear_after is not None and self.body_reads <= self.appear_after:
                return ""
            return self.composer
        self.body_reads += 1
        if self.appear_after is not None and self.body_reads <= self.appear_after:
            return ""
        # 精确模拟真实客户端：innerText 只有 310 字（没有「去打卡」），textContent 才是全量
        return self.text if "textContent" in expression else self.inner

    def click_text(self, texts):
        for t in texts:
            if t in self.text and t in texts:
                if self.appear_after is not None and self.body_reads <= self.appear_after:
                    continue
                self.clicked.append(t)
                if self.fill_on_click and t in self.fill_on_click:
                    self.composer = self.fill_on_click[t]
                return t
        return None

    def click_selector(self, selector):
        self.sent = True
        return True


def _grant_false():
    return (200, {"code": 0, "data": {"granted": False, "popup": None}})


def _route_plain(monkeypatch, fake):
    route_all(monkeypatch, fake)

    def fake_probe(self):
        from app.adapters.base import AdapterResult
        return AdapterResult(result="ok", message="登录态可用")

    monkeypatch.setattr(session_quota.XiaoHuanXiongAdapter, "probe", fake_probe)


def test_checkin_desktop_claim_succeeds_when_http_grant_false(monkeypatch):
    """HTTP 发放 granted=false 且仍 claimable 时，签到主流程自己改经官方客户端领取并落 cdp。"""
    from app.services import checkin_service as cs
    aid = add()
    fake = Fake({XHX_SET: [_setting("available")], XHX_GRANT: [_grant_false()],
                 XHX_BAL: [_balance(1300), _balance(1600)]})
    _route_plain(monkeypatch, fake)
    monkeypatch.setattr(xhx_desktop, "available", lambda: True)
    monkeypatch.setattr(xhx_desktop, "claim_daily_points",
                        lambda adapter, **kw: {"ok": True, "code": "desktop_claimed", "points": 300,
                                               "message": "经官方桌面客户端领取每日积分 +300"})
    out = cs.run_checkin(aid)
    assert out["result"] == "ok" and out["gained_points"] == 300, out
    assert out["channel"] == "cdp"
    row = db.one("SELECT * FROM checkin_records WHERE account_id = ?", (aid,))
    assert (row["result"], row["gained_points"], row["channel"]) == ("ok", 300, "cdp")
    assert row["points_after"] == 1600
    ledger = db.one("SELECT * FROM point_ledgers WHERE ref_id = ?", (f"signin:{aid}:{row['checkin_date']}",))
    assert ledger is not None and int(ledger["change"]) == 300


def test_checkin_desktop_claim_transient_failure_is_retryable(monkeypatch):
    """客户端点击超时属于瞬时失败：记 failed + retry_after，交给补跑阶梯，不再停在「需人工」。"""
    from app.services import checkin_service as cs
    aid = add()
    fake = Fake({XHX_SET: [_setting("available")], XHX_GRANT: [_grant_false()], XHX_BAL: [_balance(1300)]})
    _route_plain(monkeypatch, fake)
    monkeypatch.setattr(xhx_desktop, "available", lambda: True)
    monkeypatch.setattr(xhx_desktop, "claim_daily_points",
                        lambda adapter, **kw: {"ok": False, "code": "claim_timeout", "points": 0,
                                               "message": "已点客户端「领取积分」，90 秒内回读仍未到账"})
    out = cs.run_checkin(aid)
    assert out["result"] == "failed" and out["code"] == "claim_timeout", out
    assert out["retry_after"] == 900
    row = db.one("SELECT * FROM checkin_records WHERE account_id = ?", (aid,))
    detail = db.loads(row["detail_json"], {})
    assert row["gained_points"] == 0 and detail["retry_after"] == 900
    assert "90 秒内回读仍未到账" in detail["message"]


def test_body_text_reads_text_content_when_inner_text_is_empty(monkeypatch):
    """真实客户端 document.body.innerText 只有 310 字、「去打卡」只在 textContent 里。"""
    page = _DomPage(inner="", text="打卡抽好礼 去打卡 升级11302")
    assert "去打卡" in xhx_desktop._body_text(page)


def test_community_checkin_works_when_inner_text_is_empty(monkeypatch):
    prompt = "店铺收到评价：包装盒压坏，客服回复慢。请做一张内部复盘图文卡。"
    page = _DomPage(inner="", text="去打卡", fill_on_click={"去打卡": prompt})
    monkeypatch.setattr(xhx_desktop, "available", lambda: True)
    monkeypatch.setattr(xhx_desktop, "_client_session", lambda adapter, info: _yield_page(page))
    monkeypatch.setattr(xhx_desktop.time, "sleep", lambda s: None)
    adapter = _StubAdapter("community_status", [{"ok": True, "today_checked_in": True, "total_checkin_days": 8}])
    res = xhx_desktop.community_daily_checkin(adapter, {"name": "今日案例", "prompt": prompt}, timeout=60, poll=0)
    assert res["ok"] is True and "去打卡" in page.clicked and page.sent is True, res


def test_community_checkin_nudges_home_at_most_three_times(monkeypatch):
    """等横幅出现时不能每 1.5 秒点一次「首页」（会把懒加载的卡片反复打断）。"""
    prompt = "客户想减少每周人工汇总门店数据的时间，先试两家门店。"
    page = _DomPage(inner="", text="首页 去打卡", composer="", appear_after=12,
                    fill_on_click={"去打卡": prompt})
    monkeypatch.setattr(xhx_desktop, "available", lambda: True)
    monkeypatch.setattr(xhx_desktop, "_client_session", lambda adapter, info: _yield_page(page))
    monkeypatch.setattr(xhx_desktop.time, "sleep", lambda s: None)
    adapter = _StubAdapter("community_status", [{"ok": True, "today_checked_in": True, "total_checkin_days": 8}])
    res = xhx_desktop.community_daily_checkin(adapter, {"name": "今日案例", "prompt": prompt}, timeout=60, poll=0)
    assert page.clicked.count("首页") <= 3, page.clicked
    assert res["ok"] is True, res


def test_xhx_tasks_transient_desktop_failure_is_retryable(monkeypatch):
    """「商汤每日任务」里客户端领取瞬时失败也要可补跑（manual 不会被补跑阶梯重试）。"""
    today = config.today().isoformat()
    fake = Fake({XHX_SET: [_setting("available")], XHX_GRANT: [_grant_false()], XHX_BAL: [_balance(1300)]})
    route_all(monkeypatch, fake)
    monkeypatch.setattr(session_quota.XiaoHuanXiongAdapter, "_winter_today", staticmethod(lambda: today))
    monkeypatch.setattr(xhx_desktop, "available", lambda: True)
    monkeypatch.setattr(xhx_desktop, "claim_daily_points",
                        lambda adapter, **kw: {"ok": False, "code": "claim_timeout", "points": 0,
                                               "message": "已点客户端「领取积分」，90 秒内回读仍未到账"})
    aid = add()
    items = xhx_tasks.run_account(aid, {"tasks": ["daily_points"]}, force=True)
    item = {i["target"]: i for i in items}["daily_points"]
    assert item["result"] == "failed" and item["code"] == "claim_timeout", item
    assert item.get("retry_after") == 900
    row = db.one("SELECT * FROM xhx_task_records WHERE account_id = ? AND task_key = 'daily_points'", (aid,))
    assert row["status"] == "failed"


def test_failed_item_after_retry_deadline_has_no_retry_at(monkeypatch):
    """过了当天补跑截止（默认 22:00）：可补跑的失败也不再排补跑，整轮如实落 failed。

    和上一条用例是一对：那条锁「截止前还有补跑机会」，这条锁「截止后没有」。
    两处都固定时钟，免得断言随跑测试的时刻漂移。
    """
    from app import seed
    from app.services import task_service
    add(alias="截止后号")
    task_id = seed.ensure_xhx_daily_task()[0]

    def fake_run(account_id, opts=None, *, force=False):
        return [xhx_tasks._item("community_daily", "failed", "自动经桌面客户端打卡失败：没找到商汤小浣熊桌面客户端",
                                code="desktop_required")]

    monkeypatch.setattr(xhx_tasks, "run_account", fake_run)
    monkeypatch.setattr(task_service.notifier, "failed_event", lambda *a, **kw: {})
    real_today = config.today()
    monkeypatch.setattr(config, "now", lambda: datetime.combine(real_today, time(22, 30)))
    out = task_service.run_task(task_id, kind="schedule")
    assert out["retry_at"] is None, out
    assert out["status"] == "failed" and out["failed"] == 1
    assert "已过补跑截止时间 22:00" in out["log"], out["log"]
    # 层级与结果码照旧：失败原因不因为「今天不补跑了」而丢
    unit = out["results"][0]
    assert unit["failure"]["kind"] == "temporary" and unit["failure"]["code"] == "desktop_required"


# ------------------------------------------------------------------ 失败分层：需平台业务条件 vs 真失败
def test_newcomer_partial_stays_manual_not_failed(monkeypatch):
    """新人任务 4/5（未完成：30 日内首次付费）→ manual：不算失败、不重试，平台原文照带。"""
    today = freeze_today(monkeypatch)
    route_all(monkeypatch, full_fake(today, complete=False))
    aid = add()
    items = {i["target"]: i for i in xhx_tasks.run_account(aid, {"tasks": ["newcomer_tasks"]}, force=True)}
    item = items["newcomer_tasks"]
    assert item["result"] == "manual" and item["code"] == "unfinished", item
    assert "已完成 4/5" in item["message"] and "30 日内首次付费" in item["message"]
    row = db.one("SELECT * FROM xhx_task_records WHERE account_id = ? AND task_key = 'newcomer_tasks'", (aid,))
    assert row["status"] == "manual"


def test_manual_result_is_not_retryable():
    from app.adapters import base
    # 老口径：同一件事被记成 failed，于是补跑阶梯连排 4 次、每次 1 秒空转（2026-12-28 面板「连续失败 4 次」）
    assert base.retryable("failed", "unfinished") is True
    # 需平台业务条件：补跑阶梯一次都不该再排
    assert base.retryable("manual", "unfinished") is False
    # 真失败仍然可重试，别顺手把瞬时失败也堵死
    assert base.retryable("failed", "desktop_required") is True


def test_task_with_only_manual_item_is_partial_and_not_retried(monkeypatch):
    """任务里只剩需平台条件的项：结论 partial、不排补跑、不告警，日志写明分层与耗时。"""
    from app import seed
    from app.services import task_service
    add(alias="需平台条件号")
    task_id = seed.ensure_xhx_daily_task()[0]

    def fake_run(account_id, opts=None, *, force=False):
        return [xhx_tasks._item("newcomer_tasks", "manual", "新人任务已完成 4/5；未完成：30 日内首次付费",
                                code="unfinished")]

    monkeypatch.setattr(xhx_tasks, "run_account", fake_run)
    alerts = []
    monkeypatch.setattr(task_service.notifier, "failed_event", lambda *a, **kw: alerts.append(a))
    out = task_service.run_task(task_id, kind="schedule")
    # 返回体保持既有键集（对外契约不动）：manual 的条数只出现在日志摘要里
    assert (out["status"], out["ok"], out["failed"]) == ("partial", 0, 0), out
    assert out["retry_at"] is None and out["pending"] == 0, out
    assert alerts == []
    log = out["log"]
    assert "[MANUAL]" in log and "需平台业务条件" in log, log
    assert "[FAIL]" not in log
    assert "需平台条件 1 项" in log
    row = db.one("SELECT retry_at, retry_step FROM tasks WHERE id = ?", (task_id,))
    assert row["retry_at"] is None and int(row["retry_step"] or 0) == 0
    unit = out["results"][0]
    assert unit["failure"] == {"kind": "manual", "label": task_service.LAYER_TEXT["manual"],
                               "code": "unfinished", "retryable": False}
    assert isinstance(unit["elapsed_ms"], int) and unit["elapsed_ms"] >= 0


def test_failed_item_logs_layer_code_and_duration(monkeypatch):
    """真失败仍要能看出层级：日志行带「分类 + 结果码 + 耗时」，unit 落 failure 字段。"""
    from app import seed
    from app.services import task_service
    add(alias="客户端没起来号")
    task_id = seed.ensure_xhx_daily_task()[0]

    def fake_run(account_id, opts=None, *, force=False):
        return [xhx_tasks._item("community_daily", "failed", "自动经桌面客户端打卡失败：没找到商汤小浣熊桌面客户端",
                                code="desktop_required")]

    monkeypatch.setattr(xhx_tasks, "run_account", fake_run)
    monkeypatch.setattr(task_service.notifier, "failed_event", lambda *a, **kw: {})
    # 补跑阶梯判的是「今天还有没有机会」：过了 22:00 截止 plan_retry 必然返回 None，
    # 于是 retry_at 为空、整轮直接落 failed（日志原文「已过补跑截止时间 22:00，今天不再补跑」）。
    # 这条用例要锁的是「失败项的层级 / 结果码 / 耗时」，与几点跑无关，所以把时刻固定在当天 09:00
    # （截止之前）；否则每天 22:00 之后跑必红（2026-12-29 22:27 实测）。
    real_today = config.today()
    monkeypatch.setattr(config, "now", lambda: datetime.combine(real_today, time(9, 0)))
    out = task_service.run_task(task_id, kind="schedule")
    assert out["status"] == "failed" and out["failed"] == 1
    assert out["retry_at"], out
    log = out["log"]
    # 可补跑的失败在日志里是 WAIT（等补跑），不是 FAIL（要人处理）——沿用既有口径
    assert "[WAIT]" in log and "临时失败" in log and "码 desktop_required" in log, log
    # 耗时只进 unit：日志里不出现，两次运行的日志才可比
    unit = out["results"][0]
    assert unit["failure"] == {"kind": "temporary", "label": task_service.LAYER_TEXT["temporary"],
                               "code": "desktop_required", "retryable": True}
    assert unit["elapsed_ms"] >= 0


# ------------------------------------------------------------------ 风控 / 滑块：根因收口（2026-12-29）
# 背景（证据：backend/data 库内记录 + REAL-WORLD-VERIFICATION）：
#   小浣熊每日积分的 HTTP 发放 POST desktop/v1/login/points/grant 带着 X-Client-Platform: desktop-windows
#   这类「官方客户端」头，但请求本身不是官方客户端发的——平台风控码 200109 的原文就是
#   「检测到异常调用或非官方客户端访问」。合规路径只有一条：让官方客户端自己点「领取积分」
#   （滑块由客户端内部完成，aiControl 不识别、不伪造、不代答）。因此必须做到三件事：
#     1) 客户端可用时先走客户端，不再先发那条裸 HTTP 发放；
#     2) 平台已经回 200109 时，仍然先试客户端（唯一合规通道），而不是直接判死；
#     3) 200109 是「几小时后自动解除」的临时限制 → 退避重试，不能当成当天终态一次打光。


def test_daily_points_client_first_skips_http_grant(monkeypatch):
    """装了官方客户端且今日未到账：先点客户端「领取积分」，不再先发裸 HTTP 发放（风控诱因）。"""
    today = freeze_today(monkeypatch)
    fake = Fake({XHX_SET: [_setting("claimable")], XHX_GRANT: [_grant_false()], XHX_BAL: [_balance(1300)]})
    route_all(monkeypatch, fake)
    monkeypatch.setattr(session_quota.XiaoHuanXiongAdapter, "_winter_today", staticmethod(lambda: today))
    monkeypatch.setattr(xhx_desktop, "available", lambda: True)
    calls = []

    def desktop_claim(adapter, info=None, **kw):
        calls.append(1)
        return {"ok": True, "code": "desktop_claimed", "points": 300,
                "message": "经官方桌面客户端领取每日积分 +300"}

    monkeypatch.setattr(xhx_desktop, "claim_daily_points", desktop_claim)
    aid = add()
    items = {i["target"]: i for i in xhx_tasks.run_account(aid, {"tasks": ["daily_points"]}, force=True)}
    item = items["daily_points"]
    assert item["result"] == "ok" and item["gained_points"] == 300, item
    assert len(calls) == 1
    # 关键断言：那条带着「官方客户端」头的裸发放没有发出去
    posted = [(m, p) for (m, _host, p, *_rest) in fake.requests]
    assert ("POST", "/api/web/desktop/v1/login/points/grant") not in posted, posted
    row = db.one("SELECT * FROM xhx_task_records WHERE account_id = ? AND task_key = 'daily_points'", (aid,))
    assert row["status"] == "done" and "官方桌面客户端" in row["message"]


def test_risk_code_200109_asks_for_client_but_200114_does_not():
    """200109 是「非官方客户端访问」的临时限制：必须再走一次官方客户端；200114 平台已拒绝，试了也一样。"""
    from app.adapters.base import AdapterResult
    from app.services import checkin_service as cs
    assert cs._xhx_try_client(AdapterResult(result="restricted", code="200109")) is True
    assert cs._xhx_try_client(AdapterResult(result="restricted", code="200114")) is False
    assert cs._xhx_try_client(AdapterResult(result="manual", code="captcha_required")) is True
    assert cs._xhx_try_client(AdapterResult(result="failed", code="desktop_required")) is False


def test_daily_points_200109_still_tries_desktop_client(monkeypatch):
    """平台已在风控（读接口也回 200109）时，客户端真实点击仍能签上：不判死、不交回人工。"""
    freeze_today(monkeypatch)
    fake = Fake({XHX_SET: [(429, {"code": 200109, "message": "检测到异常调用或非官方客户端访问"})],
                 XHX_BAL: [_balance(1300), _balance(1600)]})
    route_all(monkeypatch, fake)
    monkeypatch.setattr(xhx_desktop, "available", lambda: True)
    monkeypatch.setattr(xhx_desktop, "claim_daily_points", lambda adapter, **kw: {
        "ok": True, "code": "desktop_claimed", "points": 300,
        "message": "经官方桌面客户端领取每日积分 +300"})
    aid = add()
    item = {i["target"]: i for i in xhx_tasks.run_account(aid, {"tasks": ["daily_points"]}, force=True)}["daily_points"]
    assert item["result"] == "ok" and item["gained_points"] == 300, item
    row = db.one("SELECT * FROM xhx_task_records WHERE account_id = ? AND task_key = 'daily_points'", (aid,))
    assert row["status"] == "done" and "官方桌面客户端" in row["message"]


def test_daily_points_200109_desktop_failure_backs_off_not_terminal(monkeypatch):
    """200109 且客户端也没成：记可补跑的失败 + 按平台说的「几小时后」退避，不当当天终态。"""
    freeze_today(monkeypatch)
    fake = Fake({XHX_SET: [_setting("claimable")],
                 XHX_GRANT: [(429, {"code": 200109, "message": "检测到异常调用或非官方客户端访问"})],
                 XHX_BAL: [_balance(1300)]})
    route_all(monkeypatch, fake)
    # 客户端这条试过但没成（这台机器没装），平台的风控码不能因此丢掉
    monkeypatch.setattr(xhx_desktop, "available", lambda: False)
    aid = add()
    item = {i["target"]: i for i in xhx_tasks.run_account(aid, {"tasks": ["daily_points"]}, force=True)}["daily_points"]
    from app.adapters import base
    assert item["result"] == "failed", item                      # 不是终态
    assert base.retryable(item["result"], item["code"]) is True
    assert item["retry_after"] == xhx_desktop.RISK_BACKOFF_SECONDS
    assert "200109" in item["message"] and "自动解除" in item["message"]
    assert "经桌面客户端领取也没成功" in item["message"]          # 说清试过哪条合规通道
    row = db.one("SELECT * FROM xhx_task_records WHERE account_id = ? AND task_key = 'daily_points'", (aid,))
    assert row["status"] == "failed"


def test_daily_points_200114_stays_terminal_and_says_platform_must_clear(monkeypatch):
    """200114 是平台拒绝为该账号服务：不再试客户端、不再退避重试，文案要说清「平台侧解除前无效」。"""
    freeze_today(monkeypatch)
    fake = Fake({XHX_SET: [_setting("claimable")],
                 XHX_GRANT: [(403, {"code": 200114, "message": "非官方客户端访问被拒绝"})],
                 XHX_BAL: [_balance(1300)]})
    route_all(monkeypatch, fake)
    # 客户端这条路不走（装没装都一样）：200114 是平台拒绝服务，点了也不会变
    monkeypatch.setattr(xhx_desktop, "available", lambda: False)
    called = []
    monkeypatch.setattr(xhx_desktop, "claim_daily_points",
                        lambda adapter, **kw: called.append(1) or {"ok": True, "code": "desktop_claimed",
                                                                   "points": 300, "message": "不该走到这里"})
    aid = add()
    item = {i["target"]: i for i in xhx_tasks.run_account(aid, {"tasks": ["daily_points"]}, force=True)}["daily_points"]
    from app.adapters import base
    assert called == []
    assert item["result"] == "restricted" and item["code"] == "200114", item
    assert base.retryable(item["result"], item["code"]) is False
    assert "200114" in item["message"] and "平台侧" in item["message"]
    assert item["retry_after"] == 0


def test_client_channel_transient_codes_are_retryable(monkeypatch):
    """客户端起不来 / 页面没就绪属于可修复的瞬时问题：要能补跑，不能停在「需人工」。"""
    for code in ("running_no_port", "launch_failed", "port_timeout", "no_page", "not_ready",
                 "desktop_unavailable", "identity_unverified"):
        assert code in xhx_desktop.TRANSIENT_CODES, code
    freeze_today(monkeypatch)
    fake = Fake({XHX_SET: [_setting("claimable")], XHX_GRANT: [_grant_false()], XHX_BAL: [_balance(1300)]})
    route_all(monkeypatch, fake)
    monkeypatch.setattr(xhx_desktop, "available", lambda: True)
    monkeypatch.setattr(xhx_desktop, "claim_daily_points", lambda adapter, **kw: {
        "ok": False, "code": "running_no_port", "points": 0,
        "message": "客户端已在运行但没有可接管的调试端口"})
    aid = add()
    item = {i["target"]: i for i in xhx_tasks.run_account(aid, {"tasks": ["daily_points"]}, force=True)}["daily_points"]
    assert item["result"] == "failed" and item["code"] == "running_no_port", item
    assert item["retry_after"] == xhx_desktop.RETRY_SECONDS


def test_desktop_explain_names_the_next_action():
    """每种客户端失败都要给出可执行的下一步，而不是「需人工」三个字。"""
    missing = xhx_desktop.explain("desktop_missing")
    assert missing["next_action"] == "install_client" and "客户端" in missing["next_action_hint"]
    mismatch = xhx_desktop.explain("identity_mismatch")
    assert mismatch["next_action"] == "check_client_login" and "登录" in mismatch["next_action_hint"]
    timeout = xhx_desktop.explain("claim_timeout")
    assert timeout["next_action"] == "retry_later" and "补跑" in timeout["next_action_hint"]
    launch = xhx_desktop.explain("launch_failed")
    assert launch["next_action"] == "restart_client" and launch["next_action_hint"]


def test_checkin_service_200109_becomes_cooldown_with_backoff(monkeypatch):
    """全平台签到路径同样：200109 → cooldown + 退避（不落 restricted 终态）。"""
    from app.services import checkin_service as cs
    aid = add()
    fake = Fake({XHX_SET: [_setting("available")],
                 XHX_GRANT: [(429, {"code": 200109, "message": "检测到异常调用或非官方客户端访问"})],
                 XHX_BAL: [_balance(1300)]})
    _route_plain(monkeypatch, fake)
    out = cs.run_checkin(aid)
    assert out["result"] == "cooldown", out
    assert out["retry_after"] == xhx_desktop.RISK_BACKOFF_SECONDS
    assert "200109" in out["message"] and "自动解除" in out["message"]
    row = db.one("SELECT * FROM checkin_records WHERE account_id = ?", (aid,))
    assert row["result"] == "cooldown"
    assert db.loads(row["detail_json"], {})["risk_code"] == "200109"


def test_checkin_service_200114_keeps_restricted_terminal(monkeypatch):
    """200114 仍然按终态处理：平台侧不解除，重试不会变——但要说清这一条。"""
    from app.services import checkin_service as cs
    aid = add()
    fake = Fake({XHX_SET: [_setting("available")],
                 XHX_GRANT: [(403, {"code": 200114, "message": "非官方客户端访问被拒绝"})],
                 XHX_BAL: [_balance(1300)]})
    _route_plain(monkeypatch, fake)
    out = cs.run_checkin(aid)
    assert out["result"] == "restricted" and out["code"] == "200114", out
    assert "平台侧" in out["message"]
