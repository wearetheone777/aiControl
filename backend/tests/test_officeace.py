"""OfficeAce 只读积分适配器测试：回放真实 /api/subscription/current 形状 + 本机会话文件读取。"""
import base64
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx  # noqa: E402
from helpers import Fake  # noqa: E402

from app.adapters import officeace, registry  # noqa: E402
from app.adapters.factory import REAL_ADAPTERS, get_adapter  # noqa: E402

CURRENT = ("GET", "/api/subscription/current")
CRED = {"cookie": "oc_sid=sess-1", "edition": "cn"}


def body(**over):
    """2026-12-22 本机真实回包（个人体验版：总 350 / 已用 19.765 / 两笔赠送积分）。"""
    return {"planId": "officeace.personal.package.trial", "planName": "个人体验版", "tier": "trial",
            "status": "active", "expiresAt": "2027-01-17T15:59:59Z",
            "usedCredits": 19.765119296465418, "totalCredits": 350,
            "bonusSkus": [
                {"activityId": "daily", "activityName": "每日签到有礼", "points": 50, "currentValue": 0,
                 "effectiveTime": "2026-12-22T00:00:00Z", "expiredTime": "2026-12-22T23:59:59Z"},
                {"activityId": "bonus-new-user-2026", "activityName": "新用户专属福利", "points": 300,
                 "currentValue": 19.765119296465418, "effectiveTime": "2026-12-17T15:02:54Z",
                 "expiredTime": "2027-01-16T15:02:54Z"},
            ], **over}


def oa(fake, **cred):
    return get_adapter("officeace", credential=json.dumps({**CRED, **cred}), transport=fake)


def test_probe_and_balance_reads_subscription_credits():
    fake = Fake({CURRENT: [(200, body())]})
    res = oa(fake).probe()
    assert res.result == "ok" and res.detail["plan"] == "个人体验版" and res.detail["expires_at"] == "2027-01-17"
    assert fake.requests[0][1] == "127.0.0.1" and fake.requests[0][2] == CURRENT[1]
    assert fake.headers(0)["cookie"] == "oc_sid=sess-1"

    adapter = oa(fake)
    bal = adapter.balance()
    assert (bal.result, bal.points_after) == ("ok", 330)
    assert bal.detail["points_exact"] == 330.23 and bal.detail["total_points"] == 350.0
    assert round(bal.detail["used_points"], 3) == 19.765 and bal.detail["plan"] == "个人体验版"
    assert "330.23 积分" in bal.message and "个人体验版" in bal.message and "2 笔赠送积分未用完" in bal.message
    pkgs = bal.detail["packages"]
    assert [(p["package_type"], p["left"], p["expire_at"]) for p in pkgs] == [
        ("每日签到有礼", 50.0, "2026-12-22"), ("新用户专属福利", 280.235, "2027-01-16")]
    assert bal.detail["expiries"] == [{"expire_at": "2026-12-22", "points": 50},
                                      {"expire_at": "2027-01-16", "points": 280}]
    detail = adapter.points_detail()
    assert detail["ok"] is True and detail["packages_supported"] is True and detail["active_package_count"] == 2


def test_unlimited_credits_and_http_error():
    fake = Fake({CURRENT: [(200, body(unlimitedCredits=True))]})
    bal = oa(fake).balance()
    assert bal.result == "ok" and bal.detail.get("unlimited") is True and "不限积分" in bal.message
    fake = Fake({CURRENT: [(500, "boom")]})
    res = oa(fake).balance()
    assert res.result == "failed" and res.code == "500"


def test_service_down_and_session_expired():
    fake = Fake({CURRENT: [(0, httpx.ConnectError("connection refused"))]})
    res = oa(fake).probe()
    assert (res.result, res.code) == ("failed", "service_down") and "OfficeAce" in res.message
    fake = Fake({CURRENT: [(401, {"detail": "unauthorized"})]})
    res = oa(fake).probe()
    assert (res.result, res.session_valid, res.code) == ("no_session", False, "401")
    # 凭据缺 oc_sid / 平台注册信息
    res = get_adapter("officeace", credential=json.dumps({"cookie": ""})).probe()
    assert (res.result, res.code) == ("failed", "no_credential")
    assert REAL_ADAPTERS["officeace"] is officeace.OfficeAceAdapter
    assert registry.has_checkin("officeace") is False and registry.PLATFORMS["officeace"]["local_import"] is True
    adapter = oa(Fake({CURRENT: [(200, body())]}))
    assert adapter.checkin().result == "unsupported"


def test_session_expired_resyncs_client_cookie_on_401(tmp_path, monkeypatch):
    """OfficeAce 客户端换会话后库里旧 oc_sid 会 401：从 session.cookie 重读新值重试一次并挂回写。"""
    from app.adapters import local
    path = tmp_path / "session.cookie"
    fresh = {"cookie": "oc_sid=sess-2", "edition": "cn", "expiresAt": 1800222222.5, "authFile": str(path)}
    monkeypatch.setattr(local, "read_officeace_session", lambda p=None: dict(fresh))
    fake = Fake({CURRENT: [(401, {"detail": "unauthorized"}), (200, body())]})
    res = oa(fake, authFile=str(path)).probe()
    assert res.result == "ok"
    upd = res.detail["credential_update"]
    assert upd["cookie"] == "oc_sid=sess-2" and upd["authFile"] == str(path)
    assert upd["expiresAt"] == 1800222222.5
    assert fake.paths() == [CURRENT[1], CURRENT[1]]
    assert fake.headers(0)["cookie"] == "oc_sid=sess-1"
    assert fake.headers(1)["cookie"] == "oc_sid=sess-2"


def test_without_auth_file_never_reads_local_session(monkeypatch):
    from app.adapters import local

    def boom(*a, **k):
        raise AssertionError("没有 authFile 指针不该读本机客户端文件")

    monkeypatch.setattr(local, "read_officeace_session", boom)
    fake = Fake({CURRENT: [(401, {"detail": "unauthorized"})]})
    res = oa(fake).probe()
    assert res.result == "no_session" and len(fake.requests) == 1


def test_local_import_reads_dpapi_session_cookie(tmp_path, monkeypatch):
    from app.adapters import local
    session = tmp_path / "session.cookie"
    blob = b"\x01\x00\x00\x00" + b"dpapi-bytes"
    session.write_text("OC-DPAPI-1\n" + base64.b64encode(blob).decode(), encoding="utf-8")
    monkeypatch.setattr(local, "_dpapi_unprotect", lambda data: json.dumps(
        {"value": "sess-9", "expires": 1800112170.5}).encode("utf-8"))
    monkeypatch.setattr(local, "_officeace_session_file", lambda: session)
    items = local.scan("officeace")
    assert [(i["ready"], i["label"], i["source"]) for i in items] == [
        (True, "OfficeAce（桌面客户端）", str(session))]
    cred_json, edition, label = local.credential_for("officeace", str(session))
    cred = json.loads(cred_json)
    assert cred["cookie"] == "oc_sid=sess-9" and cred["edition"] == "cn" and cred["expiresAt"] == 1800112170.5
    assert cred["authFile"] == str(session)
    assert edition == "cn" and label == "OfficeAce（桌面客户端）"
    session.write_text("OC-DPAPI-1\n" + base64.b64encode(blob).decode(), encoding="utf-8")
    monkeypatch.setattr(local, "_dpapi_unprotect", lambda data: json.dumps({"value": ""}).encode())
    bad = local.scan("officeace")[0]
    assert bad["ready"] is False and "oc_sid" in bad["error"]
