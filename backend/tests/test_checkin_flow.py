"""签到编排与账号接口的测试：真实适配器接入后，每日幂等、补跑、凭据回写、未实装平台各自怎么表现。

回放器见 helpers.Fake；请求一律不联网。
"""
import json
import os
from datetime import datetime

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import Fake
from starlette.testclient import TestClient

from app import db, security
from app.adapters import local, qoder
from app.adapters.factory import get_adapter
from app.db import init_db, reset_data
from app.main import app
from app.services import checkin_service as cs, credential_service as creds, task_service as ts

STATUS = ("POST", "/trae/api/v2/ug/checkin_credits/status")
CLAIM = ("POST", "/trae/api/v2/ug/checkin_credits/claim")
ENTITLE = ("POST", "/trae/api/v2/pay/user_current_entitlement_list")
WB_STATUS = ("POST", "/v2/billing/meter/checkin-activity-status")
WB_CLAIM = ("POST", "/v2/billing/meter/daily-checkin")
WB_RESOURCE = ("POST", "/billing/meter/get-user-resource-summary")
WB_REFRESH = ("POST", "/v2/plugin/auth/token/refresh")
QD_CAMPAIGNS = ("GET", "/sash/api/v1/me/campaigns")
TRA = {"token": "t1", "device_id": "1234567890123456"}
WB = {"accessToken": "a1", "refreshToken": "r1", "uid": "u1", "domain": "codebuddy.cn"}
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
    """编排和接口里构造出来的每个适配器都走回放器。"""
    factory = lambda platform, credential, dry_run: get_adapter(platform, credential, dry_run, transport=fake)
    monkeypatch.setattr(cs, "get_adapter", factory)
    monkeypatch.setattr(creds, "get_adapter", factory)


def add(platform, cred, alias=None):
    return db.insert("accounts", {
        "platform": platform, "alias": alias or f"{platform}-号", "status": "active",
        "credential_ref": security.encrypt(json.dumps(cred)), "created_at": db.now()})


def ledger():
    return [(r["change"], r["reason"], r["balance_after"]) for r in db.all("SELECT * FROM point_ledgers ORDER BY id")]


# ---------------------------------------------------------------- 每日幂等与补跑
def test_failed_morning_run_is_retried_at_noon_instead_of_reporting_already(monkeypatch):
    """原来当天只要有过记录（哪怕是失败的），补跑就直接报"今日已签到"。"""
    fake = Fake({STATUS: [(503, "busy"), (503, "busy"), (200, UNCHECKED), (200, UNCHECKED), (200, CHECKED)],
                 CLAIM: [(200, {"code": 0, "data": {"points": 200}})],
                 ENTITLE: [(200, balance(1000)), (200, balance(1000)), (200, balance(1200))]})
    route_all(monkeypatch, fake)
    account_id = add("trae", TRA)

    morning = cs.run_checkin(account_id)
    assert (morning["result"], morning["attempts"]) == ("cooldown", 1)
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


def test_task_treats_no_activity_as_done_and_cooldown_as_pending(monkeypatch):
    monkeypatch.setattr(qoder, "_now_cn", lambda: datetime(2026, 12, 13, 9, 0, tzinfo=qoder.TZ_CN))
    fake = Fake({QD_CAMPAIGNS: [(200, {"campaigns": []})],
                 WB_STATUS: [(200, {"code": 0, "data": {"active": False, "today_checked_in": False}})],
                 WB_RESOURCE: [(200, {"code": 0, "data": {"TotalCredits": 5}})]})
    route_all(monkeypatch, fake)
    add("qoder", {"token": "q1", "edition": "cn"})
    add("workbuddy", {**WB, "domain": "workbuddy.ai"})      # 国际版：没有签到活动
    task_id = db.insert("tasks", {
        "name": "每日签到", "cron": "0 8 * * *", "enabled": 1,
        "adapter_actions": json.dumps([{"platform": "all", "action": "checkin"}]), "created_at": db.now()})
    r = ts.run_task(task_id)
    assert (r["ok"], r["failed"], r["status"]) == (1, 1, "partial")
    assert "到点再领" in r["log"] and "国际版没有每日签到活动" in r["log"]


# ---------------------------------------------------------------- 凭据
def test_refreshed_token_is_written_back_to_the_account(monkeypatch):
    fake = Fake({WB_STATUS: [(401, {"code": 401}), (200, WB_OPEN), (200, WB_DONE)], WB_REFRESH: [(200, WB_REFRESHED)],
                 WB_RESOURCE: [(200, {"code": 0, "data": {"TotalCredits": 50}})]})
    route_all(monkeypatch, fake)
    account_id = add("workbuddy", WB)
    assert cs.run_checkin(account_id)["result"] == "already"
    stored = json.loads(security.decrypt(db.one("SELECT credential_ref FROM accounts WHERE id = ?", (account_id,))[0]))
    assert stored == {**WB, "accessToken": "new-access", "refreshToken": "new-refresh",
                      "expiresAt": pytest.approx(stored["expiresAt"], abs=5)}
    assert fake.headers(1)["x-refresh-token"] == "r1"


def test_nested_credential_keeps_its_shape_after_refresh(monkeypatch):
    nested = {"auth": {"accessToken": "a1", "refreshToken": "r1", "domain": "codebuddy.cn"},
              "account": {"uid": "u1", "nickname": "小明"}}
    fake = Fake({WB_STATUS: [(401, {"code": 401}), (200, {"code": 0, "data": {"active": False, "today_checked_in": False}})],
                 WB_REFRESH: [(200, WB_REFRESHED)], WB_RESOURCE: [(200, {"code": 0, "data": {"TotalCredits": 5}})]})
    route_all(monkeypatch, fake)
    account_id = add("workbuddy", nested)
    cs.run_checkin(account_id)
    stored = json.loads(security.decrypt(db.one("SELECT credential_ref FROM accounts WHERE id = ?", (account_id,))[0]))
    assert stored["auth"]["accessToken"] == "new-access"
    assert stored["account"] == {"uid": "u1", "nickname": "小明"}


def test_dead_session_marks_expired_and_new_credential_reactivates(client, monkeypatch):
    fake = Fake({WB_STATUS: [(401, {"code": 12153, "msg": "Offline user session not found"})]})
    route_all(monkeypatch, fake)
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
    # Trae 现在是真适配器：演示凭据必须写明 "mock": true 才走演示
    assert cs.run_checkin(add("trae", {"points": 100, "signin_points": 10}))["code"] == "no_credential"
    demo = cs.run_checkin(add("trae", {"mock": True, "points": 100, "signin_points": 10}, alias="演示"))
    assert (demo["result"], demo["gained_points"]) == ("ok", 10)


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
    assert db.migrate() == ["checkin_records.attempts", "checkin_records.code"]
    assert db.migrate() == []            # 幂等
    assert {r["name"] for r in db.conn().execute("PRAGMA table_info(checkin_records)")} >= {"attempts", "code"}


# ---------------------------------------------------------------- 接口
def test_platform_catalog_marks_real_adapters(client):
    plats = {p["key"]: p for p in client.get("/api/dashboard/platforms").json()}
    assert plats["trae"]["real"] is True and plats["trae"]["tier"] == "A" and plats["trae"]["local_import"] is True
    assert plats["doubao"]["real"] is False and plats["doubao"]["verified"] is True and plats["doubao"]["tier"] == "B"
    assert plats["kimi"]["tier"] == "none" and plats["kimi"]["tier_label"] == "无签到机制"
    assert plats["qoder"]["editions"]["intl"]["checkin"] is True
    assert plats["workbuddy"]["editions"]["intl"]["checkin"] is False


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
    assert stored == TRA
    assert client.post("/api/accounts/import", json={"platform": "kimi", "source": "x"}).status_code == 422
    assert client.post("/api/accounts", json={"platform": "no-such-platform", "alias": "x"}).status_code == 422
