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
    assert registry.has_checkin("officeace") is True and registry.PLATFORMS["officeace"]["local_import"] is True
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


# ---- _draft appended from 04-unit-tests-draft.md ----
# ====================================================================== 云端（华为云）链路与本地汇总边界
GET_SUB = ("GET", officeace.ho.OFFICEACE_SUBSCRIPTION_PATH)
POST_CLAIM = ("POST", officeace.ho.OFFICEACE_BONUS_CLAIM_PATH)

CLOUD_CRED = {"ak": "AK-test", "sk": "SK-test", "security_token": "st-1",
              "refresh_token": "rt-1", "expires_at": "2099-01-01T00:00:00Z"}


def cloud_body(**over):
    """云端 /v1/subscription 回包形状：skus.quotas（officeace_points）+ bonus_skus。"""
    return {"skus": [
        {"sku_name": "个人体验版", "sku_code": "officeace.personal.monthly",
         "quotas": [
             {"sku_attr_code": "officeace_points", "sku_value": 200, "current_value": 40,
              "expired_time": "2099-01-17T15:59:59Z"},
             {"sku_attr_code": "officeace_pages", "sku_value": 999, "current_value": 0,
              "expired_time": "2099-01-17T15:59:59Z"},          # 非积分 quota：忽略
         ]},
        {"sku_name": "试用积分包", "sku_code": "officeace.points.trial",
         "quotas": [{"sku_attr_code": "officeace_points", "sku_value": 50, "current_value": 0,
                     "expired_time": "2000-01-01T00:00:00Z"}]},  # .trial：过期时间被忽略，视为有效
        {"sku_name": "过期套餐", "sku_code": "officeace.old.monthly",
         "quotas": [{"sku_attr_code": "officeace_points", "sku_value": 100, "current_value": 10,
                     "expired_time": "2000-01-01T00:00:00Z"}]},  # 已过期：不计总额，保留在 packages
        {"sku_name": "零额度", "sku_code": "officeace.zero.monthly",
         "quotas": [{"sku_attr_code": "officeace_points", "sku_value": 0, "current_value": 0,
                     "expired_time": "2099-01-01T00:00:00Z"}]},  # sku_value<=0：整条跳过
    ], "bonus_skus": [
        {"activity_name": "每日签到有礼", "points": 50, "current_value": 0,
         "effective_time": "2099-01-01T00:00:00Z", "expired_time": "2099-01-01T23:59:59Z"},
    ], **over}


def cloud(fake, monkeypatch, dry_run=False, **cred_over):
    """云端模式适配器：签名/魔鹊桥/到期判断/未订购判定全部钉死，只回放 HTTP；用例内可再覆盖单个函数。"""
    monkeypatch.setattr(officeace.bridge, "adopt_from_magpie", lambda *a, **k: None)
    monkeypatch.setattr(officeace.ho, "is_near_expiry", lambda cred: False)
    monkeypatch.setattr(officeace.ho, "is_officeace_no_package", lambda status, text: False)
    monkeypatch.setattr(officeace.ho, "sign_officeace_v11",
                        lambda ak, sk, token, method, url, body="", **kw: {"x-test-signed": method})
    return get_adapter("officeace", credential=json.dumps({**CLOUD_CRED, **cred_over}),
                       dry_run=dry_run, transport=fake)


def test_is_cloud_credential_shapes():
    is_cloud = officeace.OfficeAceAdapter._is_cloud
    assert is_cloud({}) is False and is_cloud(None) is False
    assert is_cloud({"ak": "a", "sk": "s"}) is False                       # 缺 security_token：不算云端
    assert is_cloud({"ak": "a", "sk": "s", "security_token": "t"}) is True
    assert is_cloud({"ak": "a", "sk": "s", "securityToken": "t"}) is True  # 驼峰别名也认
    assert is_cloud({"refresh_token": "r"}) is False                       # refresh_token 不是云端专属标识
    assert is_cloud({"security_token": "t"}) is True                         # 临时凭据标识本身即表明云端


def test_incomplete_cloud_credentials_fail_before_any_request():
    # 只有 refresh_token 不足以认定云端：按本地账号处理，缺 oc_sid
    fake = Fake({})
    res = get_adapter("officeace", credential=json.dumps({"refresh_token": "r"}), transport=fake).probe()
    assert (res.result, res.code) == ("failed", "no_credential") and "oc_sid" in res.message
    assert fake.requests == []
    # 有 security_token 但缺 ak/sk：识别为云端凭据，快速失败报缺华为云临时凭据，一个请求都不发
    fake = Fake({})
    res = get_adapter("officeace", credential=json.dumps({"security_token": "st"}), transport=fake).probe()
    assert (res.result, res.code) == ("failed", "no_credential") and "华为云临时凭据" in res.message
    assert fake.requests == []
    # 只有 ak+sk、没有 security_token：识别成本地账号，改报缺 oc_sid
    res = get_adapter("officeace", credential=json.dumps({"ak": "a", "sk": "s"}), transport=Fake({})).probe()
    assert (res.result, res.code) == ("failed", "no_credential") and "oc_sid" in res.message


def test_cloud_probe_and_balance_summarize_skus_and_bonus(monkeypatch):
    fake = Fake({GET_SUB: [(200, cloud_body())]})
    ad = cloud(fake, monkeypatch)
    res = ad.probe()
    assert (res.result, res.message) == ("ok", "登录态正常（个人体验版）")
    assert res.detail["plan"] == "个人体验版" and res.detail["edition"] == "cn"
    assert res.detail["expires_at"] == ""                        # 云端汇总固定不带过期日
    assert fake.headers(0)["x-test-signed"] == "GET"             # 签名头原样进入请求

    bal = ad.balance()
    assert (bal.result, bal.points_after, bal.detail["points_exact"]) == ("ok", 260, 260.0)
    assert (bal.detail["total_points"], bal.detail["used_points"]) == (300.0, 40.0)
    assert bal.detail["is_subscribed"] is True
    # 过期套餐不进总额但保留在明细；trial 忽略过期时间、expire_at 为空排到最后
    assert [(p["package_type"], p["left"], p["status"], p["expire_at"]) for p in bal.detail["packages"]] == [
        ("过期套餐", 90.0, "expired", "2000-01-01"),
        ("每日签到有礼", 50.0, "active", "2099-01-01"),
        ("个人体验版", 160.0, "active", "2099-01-17"),
        ("试用积分包", 50.0, "active", "")]
    assert bal.detail["expiries"] == [{"expire_at": "2099-01-01", "points": 50},
                                      {"expire_at": "2099-01-17", "points": 160}]
    assert "260 积分" in bal.message and "3 笔赠送积分未用完" in bal.message


def test_cloud_probe_refreshes_on_401_and_retries_once(monkeypatch):
    def fake_refresh(http, **kw):
        assert kw["refresh_token"] == "rt-1"
        return {"access_key_id": "AK-2", "secret_access_key": "SK-2", "security_token": "st-2",
                "expires_at": "2099-02-02T08:00:00Z", "refresh_token": "rt-2"}
    monkeypatch.setattr(officeace.ho, "refresh_huawei_token", fake_refresh)
    fake = Fake({GET_SUB: [(401, "token expired"), (200, cloud_body())]})
    ad = cloud(fake, monkeypatch)
    res = ad.probe()
    assert res.result == "ok"
    upd = res.detail["credential_update"]
    assert (upd["ak"], upd["security_token"], upd["refresh_token"]) == ("AK-2", "st-2", "rt-2")
    assert len(fake.requests) == 2 and all(r[2] == GET_SUB[1] for r in fake.requests)   # 只重试一次
    assert ad._refresh_done is True
    assert ad.refresh().result == "ok" and len(fake.requests) == 2   # 同次运行刚续过：不再发刷新请求


def test_cloud_probe_reports_no_session_when_refresh_does_not_help(monkeypatch):
    monkeypatch.setattr(officeace.ho, "refresh_huawei_token", lambda http, **kw: {
        "access_key_id": "AK-2", "secret_access_key": "SK-2", "security_token": "st-2",
        "expires_at": "2099-02-02T08:00:00Z", "refresh_token": "rt-2"})
    fake = Fake({GET_SUB: [(401, "expired"), (401, "still expired")]})
    res = cloud(fake, monkeypatch).probe()
    assert (res.result, res.code, res.session_valid) == ("no_session", "401", False)
    assert len(fake.requests) == 2                              # 刷新后重试一次就停，不无限循环


def test_cloud_checkin_success_reads_back_balance(monkeypatch):
    fake = Fake({POST_CLAIM: [(200, {"bonus_skus": [{"activity_name": "每日签到有礼", "points": 50}]})],
                 GET_SUB: [(200, cloud_body())]})
    res = cloud(fake, monkeypatch).checkin()
    assert (res.result, res.gained_points, res.writes) == ("ok", 50, 1)
    assert res.message == "每日签到有礼 +50"
    assert res.points_after == 260 and res.detail["points"] == 260    # 领取后回读订阅余额
    assert [r[2] for r in fake.requests] == [POST_CLAIM[1], GET_SUB[1]]   # 一次写 + 一次回读


def test_cloud_checkin_already_and_unparseable_replies(monkeypatch):
    fake = Fake({POST_CLAIM: [(200, {"bonus_skus": []})], GET_SUB: [(200, cloud_body())]})
    res = cloud(fake, monkeypatch).checkin()
    assert (res.result, res.gained_points) == ("already", 0) and "今日已签到" in res.message

    fake = Fake({POST_CLAIM: [(200, "")], GET_SUB: [(200, cloud_body())]})
    res = cloud(fake, monkeypatch).checkin()
    assert (res.result, res.code) == ("cooldown", "unconfirmed") and res.writes == 1

    fake = Fake({POST_CLAIM: [(200, "<html>not json</html>")], GET_SUB: [(200, cloud_body())]})
    res = cloud(fake, monkeypatch).checkin()
    assert (res.result, res.code) == ("cooldown", "unconfirmed")


def test_cloud_checkin_cooldowns_and_network(monkeypatch):
    fake = Fake({POST_CLAIM: [(429, "rate limited")]})
    res = cloud(fake, monkeypatch).checkin()
    assert (res.result, res.code, res.retry_after) == ("cooldown", "429", 60)
    fake = Fake({POST_CLAIM: [(503, "boom")]})
    res = cloud(fake, monkeypatch).checkin()
    assert (res.result, res.code, res.retry_after) == ("cooldown", "503", 300)
    fake = Fake({POST_CLAIM: [(0, httpx.ConnectError("down"))]})
    res = cloud(fake, monkeypatch).checkin()
    assert (res.result, res.code, res.retry_after) == ("cooldown", "network", 300)


def test_cloud_checkin_without_package_is_inactive(monkeypatch):
    fake = Fake({POST_CLAIM: [(403, "no package")]})
    ad = cloud(fake, monkeypatch)
    monkeypatch.setattr(officeace.ho, "is_officeace_no_package", lambda status, text: True)
    res = ad.checkin()
    assert (res.result, res.code) == ("inactive", "no_package") and "个人体验版" in res.message
    assert len(fake.requests) == 1 and fake.requests[0][0] == "POST"   # 不刷新、不回读余额


def test_cloud_checkin_dry_run_sends_no_request(monkeypatch):
    fake = Fake({})
    assert cloud(fake, monkeypatch, dry_run=True).checkin().result == "dry_run"
    assert fake.requests == []


def test_refresh_action_states(monkeypatch):
    # 本地只读账号：如实说没有续期能力
    assert oa(Fake({CURRENT: [(200, body())]})).refresh().code == "readonly"
    # 云端但没 refresh_token：no_entry，一个请求都不发
    fake = Fake({})
    res = cloud(fake, monkeypatch, refresh_token="", expires_at="2000-01-01T00:00:00Z").refresh()
    assert (res.result, res.code) == ("no_entry", "no_refresh_token") and fake.requests == []
    # 客户端托管（allow_refresh=False）：不在这里续期
    ad = cloud(Fake({}), monkeypatch)
    ad.allow_refresh = False
    assert (ad.refresh().result, ad.refresh().code) == ("no_entry", "refresh_managed_by_client")
    # 续期成功：新凭据随 credential_update 带回
    monkeypatch.setattr(officeace.ho, "refresh_huawei_token", lambda http, **kw: {
        "access_key_id": "AK-2", "secret_access_key": "SK-2", "security_token": "st-2",
        "expires_at": "2099-02-02T08:00:00Z", "refresh_token": "rt-2"})
    res = cloud(Fake({}), monkeypatch).refresh()
    assert res.result == "ok" and "2099-02-02" in res.message
    assert res.detail["credential_update"]["refresh_token"] == "rt-2"
    # refresh_token 已被服务端作废（永久失效）：no_session，补跑阶梯不再重试
    def denied(http, **kw):
        raise officeace.ho.RefreshError("refresh token 已过期", permanent=True)
    monkeypatch.setattr(officeace.ho, "refresh_huawei_token", denied)
    res = cloud(Fake({}), monkeypatch).refresh()
    assert (res.result, res.code, res.session_valid) == ("no_session", "refresh_failed", False)


def test_balance_without_total_falls_back_to_active_package_sum():
    data = body(totalCredits=None, usedCredits=None, bonusSkus=[
        "junk", None,                                             # 非 dict 项跳过
        {"activityName": "签到包", "points": 50, "currentValue": 0,
         "effectiveTime": "2026-12-22T00:00:00Z", "expiredTime": "2026-12-22T23:59:59Z"},
        {"activityName": "福利包", "points": 300, "currentValue": 100,
         "effectiveTime": "2026-12-17T00:00:00Z", "expiredTime": "2027-01-16T00:00:00Z"}])
    bal = oa(Fake({CURRENT: [(200, data)]})).balance()
    assert bal.result == "ok" and bal.points_after == 250          # totalCredits 缺失：按未过期包求和兜底
    assert bal.detail["points_exact"] == 250.0
    assert [(p["package_type"], p["left"]) for p in bal.detail["packages"]] == [("签到包", 50.0), ("福利包", 200.0)]
    assert bal.detail["expiries"] == [{"expire_at": "2026-12-22", "points": 50},
                                      {"expire_at": "2027-01-16", "points": 200}]
    assert "250 积分" in bal.message and "2 笔赠送积分未用完" in bal.message


def test_balance_clamps_negative_remaining_when_used_exceeds_total():
    bal = oa(Fake({CURRENT: [(200, body(totalCredits=100, usedCredits=200, bonusSkus=[]))]})).balance()
    assert (bal.result, bal.points_after) == ("ok", 0)             # max(0, 100-200)：不出现负余额
    assert bal.detail["points_exact"] == 0.0 and bal.detail["expiries"] == []
    assert "0 积分" in bal.message and "赠送积分" not in bal.message


def test_package_with_9999_placeholder_expiry_sorts_last_and_is_not_grouped():
    data = body(totalCredits=None, usedCredits=None, bonusSkus=[
        {"activityName": "永久包", "points": 70, "currentValue": 0,
         "effectiveTime": "2026-12-01T00:00:00Z", "expiredTime": "9999-12-31T23:59:59Z"},
        {"activityName": "限时包", "points": 30, "currentValue": 0,
         "effectiveTime": "2026-12-22T00:00:00Z", "expiredTime": "2026-12-30T23:59:59Z"}])
    bal = oa(Fake({CURRENT: [(200, data)]})).balance()
    assert [(p["package_type"], p["expire_at"], p["status"]) for p in bal.detail["packages"]] == [
        ("限时包", "2026-12-30", "active"), ("永久包", "", "active")]   # 9999 占位 → 无过期日，排序垫底
    assert bal.detail["expiries"] == [{"expire_at": "2026-12-30", "points": 30}]   # 不进过期分组
    assert bal.points_after == 100


def test_num_and_day_of_edge_cases():
    assert officeace._day_of("2027-01-17T15:59:59Z") == "2027-01-17"
    assert officeace._day_of("9999-12-31") == "" and officeace._day_of(None) == "" and officeace._day_of("nope") == ""
    assert officeace._num(50) == 50.0 and officeace._num("12.5") == 12.5
    for bad in (True, False, None, "", "abc", float("nan"), float("inf"), float("-inf")):
        assert officeace._num(bad) is None
