"""签到编排与账号接口的测试：真实适配器接入后，每日幂等、补跑、凭据回写、未实装平台各自怎么表现。

回放器见 helpers.Fake；请求一律不联网。
"""
import json
import os
from datetime import datetime

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from helpers import Fake, demo
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters import local, qoder
from app.adapters.factory import get_adapter
from app.db import init_db, reset_data
from app.main import app
from app.services import channel_service
from app.services import checkin_service as cs, credential_service as creds, task_service as ts
from app.services import settings as st

STATUS = ("POST", "/trae/api/v2/ug/checkin_credits/status")
CLAIM = ("POST", "/trae/api/v2/ug/checkin_credits/claim")
ENTITLE = ("POST", "/trae/api/v2/pay/user_current_entitlement_list")
WB_STATUS = ("POST", "/v2/billing/meter/checkin-activity-status")
WB_CLAIM = ("POST", "/v2/billing/meter/daily-checkin")
WB_RESOURCE = ("POST", "/billing/meter/get-user-resource-summary")
WB_REFRESH = ("POST", "/v2/plugin/auth/token/refresh")
QD_CAMPAIGNS = ("GET", "/sash/api/v1/me/campaigns")
TRA = {"token": "t1", "device_id": "1234567890123456"}
WB = {"accessToken": "a1", "refreshToken": "r1", "uid": "u1", "domain": "codebuddy.cn", "session_owner": "aiControl"}
UNCHECKED = {"code": 0, "checked_in": False, "credits": 200, "enable": True}
CHECKED = {"code": 0, "checked_in": True, "enable": True}
WB_OPEN = {"code": 0, "data": {"active": True, "today_checked_in": False, "daily_credit": 100}}
WB_DONE = {"code": 0, "data": {"active": True, "today_checked_in": True, "daily_credit": 100, "today_credit": 100}}
WB_REFRESHED = {"accessToken": "new-access", "refreshToken": "new-refresh", "expiresIn": 3600, "domain": "codebuddy.cn"}


def balance(points):
    return {"code": 0, "data": {"usage_summary": {"total_amount": points, "consumed_amount": 0}}}


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def route_all(monkeypatch, fake):
    """编排和接口里构造出来的每个适配器都走回放器：账号的适配器统一由 channel_service 构造，换这一处就够。"""
    factory = lambda platform, credential, dry_run: get_adapter(platform, credential, dry_run, transport=fake)
    monkeypatch.setattr(channel_service, "get_adapter", factory)


def add(platform, cred, alias=None):
    return db.insert("accounts", {
        "platform": platform, "alias": alias or f"{platform}-号", "status": "active",
        "credential_ref": security.encrypt(json.dumps(demo(cred))), "created_at": db.now()})


def ledger():
    return [(r["change"], r["reason"], r["balance_after"]) for r in db.all("SELECT * FROM point_ledgers ORDER BY id")]


# ---------------------------------------------------------------- 每日幂等与补跑
def test_failed_morning_run_is_retried_at_noon_instead_of_reporting_already(monkeypatch):
    """原来当天只要有过记录（哪怕是失败的），补跑就直接报"今日已签到"。

    2026-12-28 的退避重试会让早上这次的可重试失败当场再试：这里把早上的上限设成 1
    （等价于加退避之前的行为），验证补跑口径没被新能力改坏；中午恢复默认，补跑照旧签上。
    """
    fake = Fake({STATUS: [(503, "busy"), (503, "busy"), (200, UNCHECKED), (200, UNCHECKED), (200, CHECKED)],
                 CLAIM: [(200, {"code": 0, "data": {"points": 200}})],
                 ENTITLE: [(200, balance(1000)), (200, balance(1000)), (200, balance(1200))]})
    route_all(monkeypatch, fake)
    account_id = add("trae", TRA)
    limits = {"n": 1}
    original_get = st.get

    def fake_get(key):
        return limits["n"] if key == "checkin_retry_attempts" else original_get(key)

    monkeypatch.setattr(st, "get", fake_get)
    morning = cs.run_checkin(account_id)
    assert (morning["result"], morning["attempts"]) == ("cooldown", 1)
    limits["n"] = 3
    noon = cs.run_checkin(account_id)
    assert (noon["result"], noon["gained_points"], noon["points_before"], noon["points_after"], noon["attempts"]) == \
        ("ok", 200, 1000, 1200, 2)
    assert cs.run_checkin(account_id)["result"] == "already"
    # 一天只有一条记录，补跑是原地更新
    rows = db.all("SELECT result, attempts, code FROM checkin_records")
    assert [tuple(r) for r in rows] == [("ok", 2, "0")]
    assert ledger() == [(200, "signin", 1200)]


def test_first_failure_leaves_no_ledger_and_no_fake_success(monkeypatch):
    fake = Fake({STATUS: [(503, "busy")], ENTITLE: [(200, balance(1000))]})
    route_all(monkeypatch, fake)
    account_id = add("trae", TRA)
    r = cs.run_checkin(account_id)
    assert (r["result"], r["gained_points"]) == ("cooldown", 0)
    assert ledger() == []
    overview = cs.account_overview(account_id)
    assert overview["today_result"] == "cooldown" and overview["fail_list"][0]["result"] == "cooldown"


def test_no_activity_is_terminal_for_the_day(monkeypatch):
    fake = Fake({WB_STATUS: [(200, {"code": 0, "data": {"active": False, "today_checked_in": False}})],
                 WB_RESOURCE: [(200, {"code": 0, "data": {"TotalCredits": 5}})]})
    route_all(monkeypatch, fake)
    account_id = add("workbuddy", WB)
    assert cs.run_checkin(account_id)["result"] == "inactive"
    assert cs.run_checkin(account_id)["result"] == "inactive"
    assert fake.paths().count(WB_STATUS[1]) == 2      # 探测一次、签到内部再查一次；第二次运行没有再发请求
    assert ledger() == []


def test_device_already_used_is_terminal_and_not_counted_as_signed(monkeypatch):
    fake = Fake({STATUS: [(200, UNCHECKED)], CLAIM: [(200, {"code": 9095})], ENTITLE: [(200, balance(1000))]})
    route_all(monkeypatch, fake)
    account_id = add("trae", TRA)
    assert cs.run_checkin(account_id)["result"] == "device_rejected"
    assert cs.run_checkin(account_id)["result"] == "device_rejected"
    assert len(fake.requests) == 4          # 探测、余额、查状态、领取；第二次直接返回，没有再发请求
    assert ledger() == []


def test_stale_failure_after_new_credential_is_not_reported_as_today_failure(client, monkeypatch):
    """换凭据之前留下的当天失败记录：账号概览 / 每日签到看板 / 总览 / 待办都不再算今日失败。"""
    from app.services import checkin_board
    fake = Fake({WB_STATUS: [(401, {"code": 12153, "msg": "revoked"})]})
    route_all(monkeypatch, fake)
    account_id = add("workbuddy", {**WB, "uid": "u-stale-1234"})
    assert cs.run_checkin(account_id)["result"] == "no_session"

    # 还没换凭据（credential_issued_at 早于 / 等于记录）：照旧显示今日失败
    ov = cs.account_overview(account_id)
    assert ov["today_result"] == "no_session" and ov["today_state"] == "no_session"
    assert ov["fail_list"] and ov["fail_list"][0]["date"] == config.today().isoformat()
    board = checkin_board.board()
    item = next(i for i in board["items"] if i["account_id"] == account_id)
    assert item["state"] == "failed" and item["result"] == "no_session"

    # 换了新凭据（写入时刻晚于那条失败记录），但当天还没重跑：不再算今日失败，显示「今日未签」
    db.update("accounts", account_id, {
        "credential_ref": security.encrypt(json.dumps({**WB, "uid": "u-stale-1234", "accessToken": "fresh"})),
        "credential_issued_at": "2099-01-01T00:00:00"})
    ov = cs.account_overview(account_id)
    assert ov["today_result"] is None and ov["today_state"] == "todo"
    assert ov["today_state_text"] == "今日未签"
    assert ov["fail_list"] == []
    board = checkin_board.board()
    item = next(i for i in board["items"] if i["account_id"] == account_id)
    assert item["state"] == "not_run" and item["has_record"] is False
    assert board["summary"]["failed"] == 0 and board["summary"]["not_run"] >= 1

    dash = client.get("/api/dashboard").json()
    assert dash["today"]["failed"] == 0
    todos = client.get("/api/dashboard/todos").json()
    keys = {i["key"] for i in todos["items"]}
    assert "checkin_failed" not in keys


def test_relogin_after_inactive_allows_same_day_rerun(monkeypatch):
    """当天被误判成 inactive 后换了凭据（重新登录 / 导入），旧结论作废，当天可以重跑并记成 ok。"""
    fake = Fake({STATUS: [(200, {"code": 0, "checked_in": False, "credits": 0, "enable": False})],
                 ENTITLE: [(200, balance(1000))]})
    route_all(monkeypatch, fake)
    account_id = add("trae", TRA)
    assert cs.run_checkin(account_id)["result"] == "inactive"
    db.update("accounts", account_id, {
        "credential_ref": security.encrypt(json.dumps({**TRA, "token": "t2"})),
        "credential_issued_at": "2099-01-01T00:00:00"})
    fake2 = Fake({STATUS: [(200, UNCHECKED), (200, UNCHECKED), (200, CHECKED)],
                  CLAIM: [(200, {"code": 0, "credits": 50})],
                  ENTITLE: [(200, balance(1000)), (200, balance(1050))]})
    route_all(monkeypatch, fake2)
    second = cs.run_checkin(account_id)
    assert (second["result"], second["gained_points"], second["points_after"]) == ("ok", 50, 1050)
    rows = db.all("SELECT result, attempts FROM checkin_records WHERE account_id = ?", (account_id,))
    assert [tuple(r) for r in rows] == [("ok", 2)]
    assert ledger() == [(50, "signin", 1050)]


def test_task_treats_no_activity_as_done_and_cooldown_as_pending(monkeypatch):
    monkeypatch.setattr(qoder, "_now_cn", lambda: datetime(2026, 12, 13, 9, 0, tzinfo=qoder.TZ_CN))
    fake = Fake({("GET", "/api/v2/user/plan"): [(200, {"user_type": "personal_pro", "plan_tier_name": "Pro", "is_paid_plan": True})],
                 QD_CAMPAIGNS: [(200, {"campaigns": []})],
                 ("GET", "/sash/api/v2/me/usage"): [(200, {"qoderUsage": {"userQuota": {
                     "total": 0, "used": 0, "remaining": 0, "unit": "credits"}}})],
                 WB_STATUS: [(200, {"code": 0, "data": {"active": False, "today_checked_in": False}})],
                 WB_RESOURCE: [(200, {"code": 0, "data": {"TotalCredits": 5}})]})
    route_all(monkeypatch, fake)
    add("qoder", {"token": "q1", "edition": "cn"})
    add("workbuddy", {**WB, "domain": "workbuddy.ai"})      # 国际版同一组接口：活动未开启按 inactive 处理
    task_id = db.insert("tasks", {
        "name": "每日签到", "cron": "0 8 * * *", "enabled": 1,
        "adapter_actions": json.dumps([{"platform": "all", "action": "checkin"}]), "created_at": db.now()})
    # cooldown 只有在「今天还能再跑一轮」时才算 pending（整轮 partial）：过了 22:00 补跑截止，
    # plan_retry 返回 None，整轮就如实落 failed。断言的是「冷却=还有机会」这条口径，与几点跑无关，
    # 所以把时刻固定在当天 09:00（截止之前），否则每天 22:00 之后跑必红（2026-12-29 22:27 实测）。
    real_today = config.today()
    monkeypatch.setattr(config, "now",
                        lambda: datetime(real_today.year, real_today.month, real_today.day, 9, 0))
    r = ts.run_task(task_id)
    assert (r["ok"], r["failed"], r["status"]) == (1, 1, "partial")
    assert "到点再领" in r["log"] and "签到活动未开启" in r["log"]


def test_qoder_free_plan_is_skipped_settled_not_failed_and_not_retried(monkeypatch):
    """Qoder 免费（普通）账号：先查套餐 → 直接跳过；无活动/领取请求，不算失败，不进补跑。"""
    fake = Fake({
        ("GET", "/api/v2/user/plan"): [(200, {"user_type": "personal_standard", "plan_tier_name": "Free",
                                               "is_paid_plan": False})],
        ("GET", "/sash/api/v2/me/usage"): [(200, {"qoderUsage": {"userQuota": {
            "total": 0, "used": 0, "remaining": 0, "unit": "credits"}}})],
    })
    route_all(monkeypatch, fake)
    account_id = add("qoder", {"token": "q1", "edition": "cn"})
    task_id = db.insert("tasks", {
        "name": "每日签到", "cron": "0 8 * * *", "enabled": 1,
        "adapter_actions": json.dumps([{"platform": "all", "action": "checkin"}]), "created_at": db.now()})
    r = ts.run_task(task_id)
    assert (r["status"], r["failed"], r["pending"] if "pending" in r else 0) == ("success", 0, 0)
    assert r["retry_at"] in (None, "")
    assert "跳过" in r["log"]
    # 只查了套餐与余额（签到前读数），没有触发活动列表 / 领取
    assert QD_CAMPAIGNS[1] not in fake.paths() and "/sash/api/v1/me/campaigns/c-1/claim" not in fake.paths()
    from app.services import checkin_board
    row = next(i for i in checkin_board.board()["items"] if i["account_id"] == account_id)
    assert (row["state"], row["result"], row["code"], row["state_text"]) == ("no_activity", "skipped", "free_plan", "已跳过")
    assert row["retry_at"] is None and row["rerun"]["allowed"] is False
    board = checkin_board.board()
    assert board["summary"]["failed"] == 0 and board["summary"]["retrying"] == 0
    before = len(fake.requests)
    again = cs.run_checkin(account_id)
    assert (again["result"], again["code"]) == ("skipped", "free_plan")
    assert len(fake.requests) == before      # 当天已有终态结论，再跑不再发任何请求


# ---------------------------------------------------------------- 凭据
def test_refreshed_token_is_written_back_to_the_account(monkeypatch):
    """刷新只走唯一入口：手动 refresh_account 拿到的新令牌写回账号；run_checkin 的 401 不自动续期。"""
    fake = Fake({WB_STATUS: [(401, {"code": 401}), (200, WB_OPEN), (200, WB_DONE)], WB_REFRESH: [(200, WB_REFRESHED)],
                 WB_RESOURCE: [(200, {"code": 0, "data": {"TotalCredits": 50}})]})
    route_all(monkeypatch, fake)
    account_id = add("workbuddy", WB)
    assert cs.run_checkin(account_id)["result"] == "no_session"
    assert WB_REFRESH[1] not in fake.paths()
    out = creds.refresh_account(account_id)
    assert out["ok"] is True
    stored = json.loads(security.decrypt(db.one("SELECT credential_ref FROM accounts WHERE id = ?", (account_id,))[0]))
    assert stored["accessToken"] == "new-access" and stored["refreshToken"] == "new-refresh"
    assert stored["session_owner"] == "aiControl" and stored["uid"] == "u1"
    assert fake.headers(1)["x-refresh-token"] == "r1"


def test_nested_credential_keeps_its_shape_after_refresh(monkeypatch):
    nested = {"auth": {"accessToken": "a1", "refreshToken": "r1", "domain": "codebuddy.cn"},
              "account": {"uid": "u1", "nickname": "小明"}, "session_owner": "aiControl"}
    fake = Fake({WB_STATUS: [(401, {"code": 401})],
                 WB_REFRESH: [(200, WB_REFRESHED)], WB_RESOURCE: [(200, {"code": 0, "data": {"TotalCredits": 5}})]})
    route_all(monkeypatch, fake)
    account_id = add("workbuddy", nested)
    out = creds.refresh_account(account_id)
    assert out["ok"] is True
    stored = json.loads(security.decrypt(db.one("SELECT credential_ref FROM accounts WHERE id = ?", (account_id,))[0]))
    assert stored["auth"]["accessToken"] == "new-access"
    assert stored["account"] == {"uid": "u1", "nickname": "小明"}


def test_one_run_refreshes_once_and_keeps_using_the_new_token(monkeypatch):
    """唯一入口续期一次后，同一轮后续动作接着用新令牌，不会拿旧 refreshToken 反复续。"""
    seen = []

    def platform(request: httpx.Request) -> httpx.Response:
        if request.url.path == WB_REFRESH[1]:
            seen.append(("refresh", request.headers.get("x-refresh-token")))
            return httpx.Response(200, json={**WB_REFRESHED, "expiresIn": 30 * 86400})
        if request.headers.get("authorization") != "Bearer new-access":
            return httpx.Response(401, json={"code": 401})
        seen.append(("ok", request.url.path))
        body = {WB_STATUS[1]: WB_DONE, WB_RESOURCE[1]: {"code": 0, "data": {"TotalCredits": 50}}}[request.url.path]
        return httpx.Response(200, json=body)

    route_all(monkeypatch, platform)
    account_id = add("workbuddy", WB)
    assert creds.refresh_account(account_id)["ok"] is True
    assert [row for row in seen if row[0] == "refresh"] == [("refresh", "r1")]
    assert cs.run_checkin(account_id)["result"] == "already"
    assert [row[1] for row in seen if row[0] == "ok"][:2] == [WB_STATUS[1], WB_RESOURCE[1]]


def test_dead_session_marks_expired_and_new_credential_reactivates(client, monkeypatch):
    """旧令牌 401 → 判失效；换上新令牌重新验证通过 → 状态回 active。

    2026-12-29 起「重新导入的验证」排在写库之后（#39 千问办公根因修复，验证必须验新凭据）：
    回放器要按令牌区分——旧令牌 401、新令牌 200 才是真实平台的形状。原先只预设一条 401 的回放
    依赖的是「验证跑在写库前、失败又被随后的 db.update 覆盖」这个缺陷行为。
    """

    def platform(request):
        fresh = request.headers.get("authorization") == "Bearer fresh"
        if request.url.path == WB_STATUS[1]:
            if not fresh:
                return httpx.Response(401, json={"code": 12153, "msg": "Offline user session not found"})
            return httpx.Response(200, json=WB_DONE)
        if request.url.path == WB_RESOURCE[1]:
            return httpx.Response(200, json={"code": 0, "data": {"TotalCredits": 5}})
        raise AssertionError(f"未预设的请求：{request.method} {request.url}")

    route_all(monkeypatch, platform)
    account_id = client.post("/api/accounts", json={"platform": "workbuddy", "alias": "wb", "credential_ref": json.dumps(WB)}).json()["id"]
    r = client.post("/api/checkins/run", params={"account_id": account_id}).json()["data"][0]
    assert r["result"] == "no_session"
    assert client.get(f"/api/accounts/{account_id}").json()["status"] == "expired"
    client.put(f"/api/accounts/{account_id}", json={"credential_ref": json.dumps({**WB, "accessToken": "fresh"})})
    assert client.get(f"/api/accounts/{account_id}").json()["status"] == "active"


# ---------------------------------------------------------------- 没有实装的平台不再伪造成功
def test_unimplemented_platform_reports_instead_of_faking_success():
    account_id = add("kimi", {"token": "abc"})
    r = cs.run_checkin(account_id)
    assert (r["result"], r["code"]) == ("no_entry", "unimplemented")
    assert "尚未实装" in r["message"] and ledger() == []
    assert cs.account_overview(account_id)["real"] is False


def test_real_platform_rejects_demo_credential_unless_explicit():
    """已实装真实签到的平台：演示凭据必须写明 "mock": true 才走演示；不写就按真实平台处理，如实报凭据不可用。"""
    implicit = {"points": 100, "signin_points": 10}
    for platform in ("trae", "doubao", "zhipu", "youdao"):
        raw = db.insert("accounts", {"platform": platform, "alias": f"{platform}-隐式演示", "status": "active",
                                     "credential_ref": security.encrypt(json.dumps(implicit)), "created_at": db.now()})
        assert cs.run_checkin(raw)["code"] == "no_credential", platform
    out = cs.run_checkin(add("trae", {"mock": True, **implicit}, alias="演示"))
    assert (out["result"], out["gained_points"]) == ("ok", 10)


def test_unimplemented_platform_lottery_does_not_charge_points():
    account_id = add("kimi", {"token": "abc"})
    lottery_id = db.insert("lotteries", {
        "platform": "kimi", "name": "抽奖", "cost_points": 10, "enabled": 1,
        "prizes": json.dumps([{"name": "+5", "weight": 100}]), "created_at": db.now()})
    r = cs.run_lottery(account_id, db.one("SELECT * FROM lotteries WHERE id = ?", (lottery_id,)))
    assert r["ok"] is False and ledger() == []


# ---------------------------------------------------------------- 老库升级
def test_migrate_adds_new_columns_to_old_database():
    with db.tx() as c:
        c.execute("DROP TABLE checkin_records")
        c.execute("""CREATE TABLE checkin_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL REFERENCES accounts(id),
            checkin_date DATE NOT NULL, result TEXT NOT NULL,
            gained_points INTEGER NOT NULL DEFAULT 0, points_before INTEGER NOT NULL DEFAULT 0,
            points_after INTEGER NOT NULL DEFAULT 0, streak_days INTEGER NOT NULL DEFAULT 0,
            detail_json TEXT, started_at DATETIME, finished_at DATETIME,
            UNIQUE (account_id, checkin_date))""")
        c.execute("DROP TABLE custom_platforms")
        c.execute("""CREATE TABLE custom_platforms (
            key TEXT PRIMARY KEY, name TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
            fields TEXT NOT NULL DEFAULT '[]', template TEXT NOT NULL DEFAULT '{}',
            created_at DATETIME, updated_at DATETIME)""")
        c.execute("INSERT INTO custom_platforms (key, name) VALUES ('old', '老平台')")
    applied = db.migrate()
    assert {"checkin_records.attempts", "checkin_records.code", "checkin_records.channel",
            "checkin_records.owner_id", "custom_platforms.composite_pk"} <= set(applied)
    assert db.migrate() == []            # 幂等
    assert {r["name"] for r in db.conn().execute("PRAGMA table_info(checkin_records)")} >= \
        {"attempts", "code", "channel", "owner_id"}
    platform = db.conn().execute("SELECT owner_id, name FROM custom_platforms WHERE key = 'old'").fetchone()
    assert platform["owner_id"] == 0 and platform["name"] == "老平台"


# ---------------------------------------------------------------- 签到通道落库
def test_checkin_records_the_channel_used_and_api_returns_it(monkeypatch, client):
    """签到记录写"这次实际走的通道"：HTTP 适配器记 http，/api/checkins 原样带出来。"""
    fake = Fake({WB_STATUS: [(200, {"code": 0, "data": {"active": False, "today_checked_in": False}})],
                 WB_RESOURCE: [(200, {"code": 0, "data": {"TotalCredits": 5}})]})
    route_all(monkeypatch, fake)
    account_id = add("workbuddy", WB)
    r = cs.run_checkin(account_id)
    assert r["result"] == "inactive" and r["channel"] == "http"
    row = db.one("SELECT channel, detail_json FROM checkin_records WHERE account_id = ?", (account_id,))
    assert row["channel"] == "http"
    assert json.loads(row["detail_json"])["channel"] == "http"
    recs = client.get(f"/api/checkins?account_id={account_id}").json()
    assert recs[0]["result"] == "inactive" and recs[0]["channel"] == "http"
    assert cs.account_overview(account_id)["today_channel"] == "http"


def test_legacy_records_without_channel_stay_unknown_instead_of_guessing(client):
    """加列之前写入的老记录没有通道：接口给空串，不拿账号现在的设置去冒充当时的通道。"""
    account_id = add("workbuddy", WB)
    db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": "2026-12-20", "result": "ok", "gained_points": 100,
        "points_before": 1000, "points_after": 1100, "streak_days": 3,
        "detail_json": json.dumps({"message": "签到成功", "failed": []}, ensure_ascii=False),
        "attempts": 1, "code": "", "started_at": db.now(), "finished_at": db.now()})
    rec = client.get(f"/api/checkins?account_id={account_id}").json()[0]
    assert rec["channel"] == "" and rec["detail_json"]["message"] == "签到成功"


# ---------------------------------------------------------------- 接口
def test_platform_catalog_marks_real_adapters(client):
    plats = {p["key"]: p for p in client.get("/api/dashboard/platforms").json()}
    assert plats["trae"]["real"] is True and plats["trae"]["tier"] == "A" and plats["trae"]["local_import"] is True
    # P6 接入的三个平台：都有真实适配器；豆包走浏览器登录，有道 LobsterAI 可从桌面端导入
    for key in ("doubao", "zhipu", "youdao"):
        assert plats[key]["real"] is True and plats[key]["tier"] == "A", key
    assert plats["doubao"]["local_import"] is True and plats["youdao"]["local_import"] is True
    assert plats["minimax"]["real"] is True and plats["minimax"]["verified"] is True and plats["minimax"]["tier"] == "A"
    assert plats["kimi"]["tier"] == "none" and plats["kimi"]["tier_label"] == "无签到机制"
    assert plats["qoder"]["editions"]["intl"]["checkin"] is True
    assert plats["workbuddy"]["editions"]["intl"]["checkin"] is True


def test_probe_endpoint_is_read_only(client, monkeypatch):
    fake = Fake({STATUS: [(200, UNCHECKED)], ENTITLE: [(200, balance(1000))]})
    route_all(monkeypatch, fake)
    account_id = client.post("/api/accounts", json={"platform": "trae", "alias": "trae", "credential_ref": json.dumps(TRA)}).json()["id"]
    r = client.post(f"/api/accounts/{account_id}/probe").json()
    assert r["ok"] is True and r["data"]["points"] == 1000 and r["data"]["today_checked_in"] is False
    assert fake.paths() == [STATUS[1], ENTITLE[1]]       # 只查，不领
    assert db.scalar("SELECT COUNT(*) FROM checkin_records") == 0
    got = client.get(f"/api/accounts/{account_id}/credential").json()
    assert got == {"has_credential": True, "edition": None, "expires_in_days": None,
                   "renewable": False, "refresh_expires_in_days": None}
    assert "t1" not in client.get(f"/api/accounts/{account_id}").text
    refresh = client.post(f"/api/accounts/{account_id}/refresh").json()
    assert (refresh["result"], refresh["code"]) == ("failed", "no_refresh_token")   # 凭据里没有 refresh_token 就如实回报


def test_import_endpoints_never_echo_credentials(client, monkeypatch):
    source = r"C:\Users\me\AppData\Roaming\Trae CN\User\globalStorage\storage.json"
    monkeypatch.setattr(local, "scan", lambda platform: [
        {"platform": platform, "edition": "cn", "label": "Trae（Trae CN）", "source": source, "ready": True, "error": "", "note": ""}])
    monkeypatch.setattr(local, "credential_for", lambda platform, src: (json.dumps(TRA), "cn", "Trae（Trae CN）"))

    assert client.get("/api/import/scan", params={"platform": "trae"}).json()[0]["ready"] is True
    r = client.post("/api/accounts/import", json={"platform": "trae", "source": source})
    assert r.status_code == 200
    assert (r.json()["alias"], r.json()["real"], r.json()["has_credential"]) == ("Trae（Trae CN）", True, True)
    assert "t1" not in r.text
    stored = json.loads(security.decrypt(db.one("SELECT credential_ref FROM accounts")["credential_ref"]))
    assert stored == {**TRA, "session_owner": "external"}
    assert client.post("/api/accounts/import", json={"platform": "kimi", "source": "x"}).status_code == 422
    assert client.post("/api/accounts", json={"platform": "no-such-platform", "alias": "x"}).status_code == 422
