"""小浣熊每日任务（每日积分 / 社区打卡 / 新人任务 / 邀请 / 余额）：服务、记录、面板接口测试。

全部走本地回放（helpers.Fake），不打真实接口。
"""
import json
import os
from datetime import timedelta

# 独立临时库：本文件不依赖别的测试文件的数据，也避免和其他并行跑的 pytest 共用 .testdata 时互相清库
os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-xhx")
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import Fake
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters import session_quota
from app.adapters.factory import get_adapter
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
    assert items == [items[0]] and items[0]["code"] == "manual_claim"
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
    assert items[0]["result"] == "failed" and items[0]["code"] == "manual_claim"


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

