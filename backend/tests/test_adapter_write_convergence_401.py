"""写请求收口（2026-12-25）：401/403 只续期/同步不重发写请求，只读 GET 保留续期后重试。"""
import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

from helpers import Fake, jwt  # noqa: E402

from app.adapters.factory import get_adapter  # noqa: E402

NOW = int(time.time())

WB_STATUS = ("POST", "/v2/billing/meter/checkin-activity-status")
WB_CLAIM = ("POST", "/v2/billing/meter/daily-checkin")
WB_OPEN = {"code": 0, "data": {"active": True, "today_checked_in": False, "daily_credit": 100, "streak_days": 3}}

QW_PENDING = ("POST", "/api/marketing/v1/campaigns/task-center/tasks/T1/pending")
QW_TASKS = ("GET", "/api/marketing/v1/campaigns/task-center/tasks")

XHX_COMMUNITY = "/api/web/community/v1"
XHX_CONSENT = ("GET", XHX_COMMUNITY + "/winter/consent")
XHX_CONSENT_POST = ("POST", XHX_COMMUNITY + "/winter/consent")
XHX_CALENDAR = ("GET", XHX_COMMUNITY + "/activities/2026-winter/checkin/calendar")
XHX_SET = ("GET", "/api/web/office/v3/setting_info")
XHX_GRANT = ("POST", "/api/web/desktop/v1/login/points/grant")
XHX_TODAY = "2026-12-25"


def _raccoon_adapter(fake, tmp_path, monkeypatch, *, cookie="raccoon_token=old-token", fresh="new-token"):
    from app.adapters import local
    path = tmp_path / "auth.json"
    monkeypatch.setattr(local, "read_raccoon_desktop",
                        lambda p: {"cookie": f"raccoon_token={fresh}"})
    adapter = get_adapter("xiaohuanxiong",
                          credential=json.dumps({"cookie": cookie, "authFile": str(path)}),
                          transport=fake)
    adapter._winter_today = lambda: XHX_TODAY
    return adapter


# ---------------------------------------------------------------- WorkBuddy 签到 claim

def test_workbuddy_claim_401_sync_does_not_resend(tmp_path, monkeypatch):
    from app.adapters import local
    path = tmp_path / "workbuddy-desktop.info"
    path.write_text("{}", encoding="utf-8")
    old = jwt(exp=NOW + 10 * 86400)
    fresh_token = jwt(exp=NOW + 11 * 86400)
    cred = {"accessToken": old, "refreshToken": "r1", "uid": "u1", "domain": "codebuddy.cn",
            "expiresAt": int((NOW + 10 * 86400) * 1000), "authFile": str(path)}
    fresh = {"accessToken": fresh_token, "refreshToken": "r2", "uid": "u1", "edition": "cn",
             "domain": "www.workbuddy.cn", "expiresAt": int((NOW + 11 * 86400) * 1000)}
    monkeypatch.setattr(local, "workbuddy_auth_files", lambda: [path])
    monkeypatch.setattr(local, "read_workbuddy", lambda p, secret=None: dict(fresh))
    fake = Fake({WB_STATUS: [(200, WB_OPEN)], WB_CLAIM: [(401, {"code": 401})]})
    adapter = get_adapter("workbuddy", credential=json.dumps(cred), transport=fake)
    res = adapter.checkin()
    assert (res.result, res.code) == ("cooldown", "auth_refreshed")
    assert res.retry_after and res.retry_after > 0 and res.writes == 1
    assert "未自动重发" in res.message
    assert fake.paths() == [WB_STATUS[1], WB_CLAIM[1]]
    assert fake.paths().count(WB_CLAIM[1]) == 1
    # 独立会话硬约束：客户端同步只借 accessToken，不回写 credential_update
    assert not res.detail.get("credential_update")


# ---------------------------------------------------------------- QwenWork 任务中心 POST

def test_qwenwork_task_center_post_401_syncs_without_resending(tmp_path, monkeypatch):
    from app.adapters import local
    auth_file = tmp_path / "QwenWorkCN" / "auth-v2.dat"
    auth_file.parent.mkdir(parents=True)
    auth_file.write_text("{}", encoding="utf-8")
    fresh = {"token": "qw-new-token", "refreshToken": "r2", "uid": "u-9",
             "expiresAt": "2027-01-21T00:00:00Z", "authFile": str(auth_file)}
    monkeypatch.setattr(local, "read_qwenwork", lambda root, edition=None: dict(fresh))
    fake = Fake({QW_PENDING: [(401, {"errorCode": "INVALID_TOKEN"})]})
    adapter = get_adapter("qwenwork",
                          credential=json.dumps({"token": "qw-old-token", "edition": "cn",
                                                 "authFile": str(auth_file)}),
                          transport=fake)
    adapter.prepare()
    reply = adapter.task_center_pending("T1")
    assert reply.status == 401
    assert fake.paths() == [QW_PENDING[1]]
    assert fake.paths().count(QW_PENDING[1]) == 1
    assert getattr(reply, "result", "") == "cooldown"
    assert getattr(reply, "code", "") == "auth_refreshed"
    assert adapter.credential_update["token"] == "qw-new-token"
    assert getattr(reply, "credential_update", {}).get("token") == "qw-new-token"


def test_qwenwork_task_center_get_401_still_syncs_and_retries(tmp_path, monkeypatch):
    from app.adapters import local
    auth_file = tmp_path / "QwenWorkCN" / "auth-v2.dat"
    auth_file.parent.mkdir(parents=True)
    auth_file.write_text("{}", encoding="utf-8")
    fresh = {"token": "qw-new-token", "refreshToken": "r2", "uid": "u-9",
             "expiresAt": "2027-01-21T00:00:00Z", "authFile": str(auth_file)}
    monkeypatch.setattr(local, "read_qwenwork", lambda root, edition=None: dict(fresh))
    fake = Fake({QW_TASKS: [(401, {"errorCode": "INVALID_TOKEN"}), (200, {"tasks": []})]})
    adapter = get_adapter("qwenwork",
                          credential=json.dumps({"token": "qw-old-token", "edition": "cn",
                                                 "authFile": str(auth_file)}),
                          transport=fake)
    adapter.prepare()
    reply = adapter.task_center_tasks()
    assert reply.status == 200
    assert fake.paths() == [QW_TASKS[1], QW_TASKS[1]]
    assert fake.headers(0)["authorization"] == "Bearer qw-old-token"
    assert fake.headers(1)["authorization"] == "Bearer qw-new-token"


# ---------------------------------------------------------------- 小浣熊社区 POST / 每日 grant

def test_xiaohuanxiong_community_post_401_syncs_without_resending(tmp_path, monkeypatch):
    fake = Fake({
        XHX_CONSENT: [(200, {"biz_code": "success", "data": {"accepted": False}})],
        XHX_CONSENT_POST: [(401, {"biz_code": "authorization_empty", "details": "authorization empty"})],
        XHX_CALENDAR: [(200, {"biz_code": "success", "data": {"activity_status": "active", "cycles": []}})],
    })
    adapter = _raccoon_adapter(fake, tmp_path, monkeypatch)
    res = adapter.community_checkin()
    assert (res.result, res.code) == ("cooldown", "auth_refreshed")
    assert res.retry_after and res.retry_after > 0 and res.writes == 1
    assert "未自动重发" in res.message
    posts = [r for r in fake.requests if r[0] == "POST" and r[2] == XHX_CONSENT_POST[1]]
    assert len(posts) == 1
    assert XHX_CALENDAR[1] not in fake.paths()          # 写结果未确认后不再继续后续步骤
    upd = res.detail.get("credential_update") or {}
    assert upd.get("cookie") == "raccoon_token=new-token"


def test_xiaohuanxiong_daily_grant_401_syncs_without_resending(tmp_path, monkeypatch):
    fake = Fake({
        XHX_SET: [(200, {"code": 0, "data": {"daily_point_claim": {
            "enabled": True, "status": "claimable", "points": 300}}})],
        XHX_GRANT: [(401, {"biz_code": "authorization_empty", "details": "authorization empty"})],
    })
    adapter = _raccoon_adapter(fake, tmp_path, monkeypatch)
    res = adapter.checkin()
    assert (res.result, res.code) == ("cooldown", "auth_refreshed")
    assert res.retry_after and res.retry_after > 0 and res.writes == 1
    assert "未自动重发" in res.message
    assert fake.paths() == [XHX_SET[1], XHX_GRANT[1]]
    assert fake.paths().count(XHX_GRANT[1]) == 1
    upd = res.detail.get("credential_update") or {}
    assert upd.get("cookie") == "raccoon_token=new-token"


def test_xiaohuanxiong_community_get_401_still_syncs_and_retries(tmp_path, monkeypatch):
    calendar = {"biz_code": "success", "data": {"activity_status": "active", "cycles": [
        {"cycle_start": "2026-12-21", "cycle_end": "2026-12-27",
         "days": [{"date": XHX_TODAY, "status": "checked_auto"}]}]}}
    fake = Fake({
        XHX_CALENDAR: [(401, {"biz_code": "authorization_empty"}), (200, calendar)],
    })
    adapter = _raccoon_adapter(fake, tmp_path, monkeypatch)
    out = adapter.community_today()
    assert out["ok"] is True and out["today_checked_in"] is True
    assert fake.paths() == [XHX_CALENDAR[1], XHX_CALENDAR[1]]
    assert fake.headers(0)["authorization"] == "Bearer old-token"
    assert fake.headers(1)["authorization"] == "Bearer new-token"
