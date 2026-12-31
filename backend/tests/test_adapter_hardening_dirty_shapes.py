"""适配器脏形状容错回归（2026-12-25 批）：非 JSON / HTML 错误页 / 空 dict / 字段类型错误。

覆盖 trae、qoder、officeace、lobsterai 四个今天未碰过的适配器；全部本地回放，不联网。
"""
import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

from helpers import Fake, jwt  # noqa: E402

from app.adapters import lobsterai as lb  # noqa: E402
from app.adapters import officeace, trae  # noqa: E402
from app.adapters.factory import get_adapter  # noqa: E402
from app.adapters.http import JsonClient, Reply  # noqa: E402
from app.adapters.trae import TokenRejected  # noqa: E402

TRAE_STATUS = ("POST", "/trae/api/v2/ug/checkin_credits/status")
TRAE_CLAIM = ("POST", "/trae/api/v2/ug/checkin_credits/claim")
TRAE_EXCHANGE_LEGACY = ("POST", "/cloudide/api/v3/trae/oauth/ExchangeToken")
TRAE_CRED = {"token": "t1", "device_id": "1234567890123456"}

QD_CAMPAIGNS = ("GET", "/sash/api/v1/me/campaigns")
QD_CLAIM = ("POST", "/sash/api/v1/me/campaigns/c-1/claim")
QD_PLAN = ("GET", "/api/v2/user/plan")
QD_PLAN_PAID = {"user_type": "personal_pro", "plan_tier_name": "Pro", "is_paid_plan": True}
QD_CRED = {"token": "q1", "edition": "cn", "machine_token": "mt"}

CURRENT = ("GET", "/api/subscription/current")
SUB = ("GET", officeace.ho.OFFICEACE_SUBSCRIPTION_PATH)
CLAIM = ("POST", officeace.ho.OFFICEACE_BONUS_CLAIM_PATH)

L_SLOT = ("GET", "/api/client-activities/slot")
L_CONTEXT = ("GET", "/api/client-activities/daily_checkin/context")
L_ACTION = ("POST", "/api/client-activities/daily_checkin/actions/check_in")
L_REFRESH = ("POST", "/api/auth/refresh")


def _trae(fake, **over):
    return get_adapter("trae", credential=json.dumps({**TRAE_CRED, **over}), transport=fake)


def _qoder(fake, **over):
    fake.routes.setdefault(("GET", "/sash/api/v2/me/usage"),
                           [(200, {"displayMode": "qoder", "qoderUsage": {"userQuota": {"total": 0, "used": 0, "remaining": 0}}})])
    fake.routes.setdefault(QD_PLAN, [(200, QD_PLAN_PAID)])
    return get_adapter("qoder", credential=json.dumps({**QD_CRED, **over}), transport=fake)


def _lobster(fake, days=30, **over):
    cred = {"accessToken": jwt(exp=int(time.time()) + days * 86400), "clientVersion": "2026.9.4", **over}
    return get_adapter("youdao", credential=json.dumps(cred), transport=fake)


def _oa_cloud(fake, monkeypatch, **over):
    monkeypatch.setattr(officeace.bridge, "adopt_from_magpie", lambda *a, **k: None)
    monkeypatch.setattr(officeace.ho, "sign_officeace_v11", lambda *a, **k: {"x-signed": "1"})
    cred = {"ak": "A", "sk": "S", "security_token": "ST", "expires_at": "2099-01-01T00:00:00Z", **over}
    return get_adapter("officeace", credential=json.dumps(cred), transport=fake)


# ---------------------------------------------------------------- trae

def test_trae_status_string_false_is_not_treated_as_checked_in():
    """checked_in 是字符串 "false"：要解析成未签到，不能被 bool() 当成已签到（之前会直接报 already）。"""
    probe = _trae(Fake({TRAE_STATUS: [(200, {"code": 0, "checked_in": "false", "enable": True})]})).probe()
    assert probe.result == "ok" and probe.detail["today_checked_in"] is False
    assert "未签到" in probe.message
    check_fake = Fake({
        TRAE_STATUS: [(200, {"code": 0, "checked_in": "false", "enable": True}),
                      (200, {"code": 0, "checked_in": True, "enable": True})],
        TRAE_CLAIM: [(200, {"code": 0, "credits": 50})],
        ("POST", "/trae/api/v2/pay/user_current_entitlement_list"): [
            (200, {"code": 0, "data": {"usage_summary": {"total_amount": 100, "consumed_amount": 0}}})],
    })
    res = _trae(check_fake).checkin()
    assert res.result == "ok" and TRAE_CLAIM[1] in check_fake.paths()


def test_trae_status_unexpected_checked_in_shape_is_failed_without_claim():
    fake = Fake({TRAE_STATUS: [(200, {"code": 0, "checked_in": ["no"], "enable": True})]})
    res = _trae(fake).checkin()
    assert res.result == "failed" or res.result == "cooldown"
    assert res.result not in ("ok", "already")
    assert TRAE_CLAIM[1] not in fake.paths()


def test_trae_malformed_exchange_error_shape_does_not_raise_attribute_error():
    """续期错误响应 ResponseMetadata / Error 非对象：必须翻成 TokenRejected，不能抛 AttributeError。"""
    fake = Fake({TRAE_EXCHANGE_LEGACY: [(401, {"ResponseMetadata": "oops"})]})
    try:
        trae.exchange_token(JsonClient(fake), "rt-1", host="https://api.trae.cn")
        assert False, "should raise TokenRejected"
    except TokenRejected as e:
        assert "401" in str(e) or "oops" in str(e)


def test_trae_balance_bad_usage_shape_does_not_crash():
    body = {"code": 0, "data": {"user_entitlement_pack_list": [
        {"entitlement_base_info": {"quota": {"credits_limit": 500}}, "usage": "not-a-dict"},
        {"entitlement_base_info": {"quota": {"credits_limit": 300}}, "usage": {"credits_amount": 50}},
    ]}}
    fake = Fake({("POST", "/trae/api/v2/pay/user_current_entitlement_list"): [(200, body)]})
    res = _trae(fake).balance()
    # 非 dict usage 按 0 已用处理（500 + 300 - 50），至少不能抛异常
    assert res.result == "ok" and res.points_after == 750


# ---------------------------------------------------------------- qoder

def test_qoder_campaigns_non_list_returns_explicit_failure_not_type_error():
    for bad in (5, True, "oops", {"a": 1}):
        fake = Fake({QD_CAMPAIGNS: [(200, {"campaigns": bad})]})
        probe = _qoder(fake).probe()
        assert probe.result == "failed" and probe.code == "bad_shape", bad
        assert fake.requests and fake.paths() == [QD_PLAN[1], QD_CAMPAIGNS[1]]
        fake2 = Fake({QD_CAMPAIGNS: [(200, {"campaigns": bad})]})
        res = _qoder(fake2).checkin()
        assert res.result == "failed" and res.code == "bad_shape", bad
        assert QD_CLAIM[1] not in fake2.paths()
        out = _qoder(Fake({QD_CAMPAIGNS: [(200, {"campaigns": bad})]})).campaigns()
        assert out["ok"] is False and "格式异常" in out["error"], bad


def test_qoder_html_error_page_with_http_200_is_failed_not_ok_or_retry():
    raw = "<<html><body>请登录 / 风控验证</body></html>"
    probe_fake = Fake({QD_CAMPAIGNS: [(200, raw)]})
    probe = _qoder(probe_fake).probe()
    assert probe.result == "failed" and probe.code == "bad_response" and "登录页" in probe.message
    check_fake = Fake({QD_CAMPAIGNS: [(200, raw)]})
    res = _qoder(check_fake).checkin()
    assert res.result == "failed" and res.code == "bad_response"
    assert QD_CLAIM[1] not in check_fake.paths()
    out = _qoder(Fake({QD_CAMPAIGNS: [(200, raw)]})).campaigns()
    assert out["ok"] is False and "JSON" in out["error"]


def test_qoder_empty_dict_or_other_case_fields_never_claim():
    # 空 dict / 字段名大小写不同 / 嵌套层级不同：不得发起领取，也不得当作正常响应
    for body in ({}, {"Campaigns": [{"campaignId": "c-1", "actionType": "CLAIM_BENEFIT",
                                     "claimStatus": "CLAIMABLE", "benefit": {"amount": 100}}]},
                 {"data": {"campaigns": [{"campaignId": "c-1", "actionType": "CLAIM_BENEFIT",
                                          "claimStatus": "CLAIMABLE", "benefit": {"amount": 100}}]}}):
        fake = Fake({QD_CAMPAIGNS: [(200, body)]})
        res = _qoder(fake).checkin()
        assert res.result not in ("ok",)
        assert QD_CLAIM[1] not in fake.paths()
        probe = _qoder(Fake({QD_CAMPAIGNS: [(200, body)]})).probe()
        assert probe.result == "failed" and probe.code == "bad_shape", body


def test_qoder_claim_html_error_page_is_not_counted_as_claimed():
    campaign = {"campaignId": "c-1", "campaignKey": "daily", "actionType": "CLAIM_BENEFIT",
                "claimStatus": "CLAIMABLE", "startAt": int(time.time()) - 60,
                "endAt": int(time.time()) + 3600, "benefit": {"amount": 100}}
    fake = Fake({QD_CAMPAIGNS: [(200, {"campaigns": [campaign]})], QD_CLAIM: [(200, "<html>error</html>")]})
    res = _qoder(fake).checkin()
    assert res.result == "failed" and res.gained_points == 0
    assert "JSON" in res.message or "错误页" in res.message


# ---------------------------------------------------------------- officeace

def test_officeace_local_anomalous_bodies_are_failed_not_ok():
    for body in ({}, {"error": "login required"}, {"unexpected": 1}):
        fake = Fake({CURRENT: [(200, body)]})
        res = get_adapter("officeace", credential=json.dumps({"cookie": "oc_sid=sid-1"}), transport=fake).probe()
        assert res.result == "failed" and res.code == "bad_response", body
        assert "登录态正常" not in res.message
        bal = get_adapter("officeace", credential=json.dumps({"cookie": "oc_sid=sid-1"}),
                          transport=Fake({CURRENT: [(200, body)]})).balance()
        assert bal.result == "failed" and bal.code == "bad_response", body


def test_officeace_local_bad_bonus_skus_shape_does_not_crash():
    body = {"planName": "个人版", "totalCredits": 100, "usedCredits": 10, "bonusSkus": 5}
    fake = Fake({CURRENT: [(200, body)]})
    res = get_adapter("officeace", credential=json.dumps({"cookie": "oc_sid=sid-1"}), transport=fake).probe()
    assert res.result == "failed" and res.code == "bad_response"


def test_officeace_cloud_anomalous_bodies_are_failed_not_ok(monkeypatch):
    for body in ({}, {"error": "bad gateway page"}, {"skus": 5}, {"skus": "oops"},
                 {"bonus_skus": "oops"}):
        res = _oa_cloud(Fake({SUB: [(200, body)]}), monkeypatch).probe()
        assert res.result == "failed" and res.code == "bad_response", body
        bal = _oa_cloud(Fake({SUB: [(200, body)]}), monkeypatch).balance()
        assert (bal.result, bal.code) == ("failed", "bad_response"), body


def test_officeace_cloud_valid_empty_lists_are_still_ok(monkeypatch):
    res = _oa_cloud(Fake({SUB: [(200, {"skus": [], "bonus_skus": []})]}), monkeypatch).probe()
    assert res.result == "ok"


# ---------------------------------------------------------------- lobsterai

def test_lobsterai_http_200_non_json_body_is_failed_not_inactive():
    for raw in ("<html>login page</html>", [], {}, "plain text"):
        fake = Fake({L_SLOT: [(200, raw)]})
        probe = _lobster(fake).probe()
        assert (probe.result, probe.code) == ("failed", "bad_response"), raw
        assert "没有活动" not in probe.message and "未投放" not in probe.message
        fake2 = Fake({L_SLOT: [(200, raw)]})
        res = _lobster(fake2).checkin()
        assert (res.result, res.code) == ("failed", "bad_response"), raw
        assert L_ACTION[1] not in fake2.paths()


def test_lobsterai_malformed_refresh_reply_does_not_mark_refresh_rejected():
    """续期接口回 HTML 200：不是"refreshToken 被拒绝"，不能永久标记 rejected。"""
    fake = Fake({L_REFRESH: [(200, "<html>gateway</html>")], L_SLOT: [(401, "unauthorized")]})
    res = _lobster(fake, days=3, refreshToken="rt-1").probe()
    assert res.result == "no_session"
    assert "被拒绝" not in res.message
