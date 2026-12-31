"""写请求安全回归（2026-12-25）：Qoder PAT / MiniMax POST 401 只续期不重发；写请求 5xx/网络返回结果未知。"""
import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx  # noqa: E402

from helpers import Fake, jwt  # noqa: E402
from app.adapters import base  # noqa: E402
from app.adapters.factory import get_adapter  # noqa: E402

NOW = int(time.time())
QD_CAMPAIGNS = ("GET", "/sash/api/v1/me/campaigns")
QD_CLAIM = ("POST", "/sash/api/v1/me/campaigns/c-1/claim")
QD_USAGE = ("GET", "/sash/api/v2/me/usage")
QD_PLAN = ("GET", "/api/v2/user/plan")
QD_PLAN_PAID = {"user_type": "personal_pro", "plan_tier_name": "Pro", "is_paid_plan": True}
QD_PAT_EXCHANGE = ("POST", "/api/v1/jobToken/exchange")
QD_REFRESH = ("POST", "/api/v1/deviceToken/refresh")
QD_USAGE_ZERO = {"displayMode": "qoder", "qoderUsage": {"userQuota": {"total": 0, "used": 0, "remaining": 0}}}

STATUS = ("GET", "/minimax-cloud/api/v1/signin/status")
CLAIM = ("POST", "/minimax-cloud/api/v1/signin/claim")
TOKEN = ("POST", "/oauth2/token")
SUMMARY = ("POST", "/matrix/api/v1/commerce/get_membership_info")
CREDITS = ("GET", "/minimax-cloud/api/v1/credit/details")


def campaign(status):
    return {"campaignId": "c-1", "campaignKey": "daily", "actionType": "CLAIM_BENEFIT", "claimStatus": status,
            "startAt": NOW - 3600, "endAt": NOW + 20 * 3600, "benefit": {"kind": "CREDITS", "amount": 100}}


def qoder(fake, **cred):
    fake.routes.setdefault(QD_USAGE, [(200, QD_USAGE_ZERO)])
    fake.routes.setdefault(QD_PLAN, [(200, QD_PLAN_PAID)])
    return get_adapter("qoder", credential=json.dumps({"edition": "cn", "machine_token": "mt", **cred}), transport=fake)


# ---------------------------------------------------------------- 条目 1：Qoder PAT 401 不重发 claim

def test_qoder_pat_claim_401_reexchanges_without_resending_claim():
    fake = Fake({QD_PAT_EXCHANGE: [(200, {"token": "jt-1"}), (200, {"token": "jt-2"})],
                 QD_CAMPAIGNS: [(200, {"campaigns": [campaign("CLAIMABLE")]})],
                 QD_CLAIM: [(401, {})]})
    res = qoder(fake, token="pt-secret").checkin()
    assert (res.result, res.code) == ("cooldown", "auth_refreshed")
    assert res.retry_after and res.retry_after > 0
    assert "未自动重发" in res.message
    assert fake.paths().count(QD_CLAIM[1]) == 1
    assert fake.paths().count(QD_PAT_EXCHANGE[1]) == 2
    upd = res.detail.get("credential_update") or {}
    # PAT 兑换只产生短期 job token：不覆盖凭据里的 PAT，新 job token 带在 credential_update 里
    assert upd.get("jobToken") == "jt-2" and upd.get("token") == "pt-secret"


def test_qoder_pat_claim_401_writes_new_personal_token_when_upstream_rotates_it():
    fake = Fake({QD_PAT_EXCHANGE: [(200, {"token": "jt-1"}),
                                   (200, {"token": "jt-2", "personal_token": "pt-new"})],
                 QD_CAMPAIGNS: [(200, {"campaigns": [campaign("CLAIMABLE")]})],
                 QD_CLAIM: [(401, {})]})
    res = qoder(fake, token="pt-secret").checkin()
    assert (res.result, res.code) == ("cooldown", "auth_refreshed")
    assert fake.paths().count(QD_CLAIM[1]) == 1
    upd = res.detail.get("credential_update") or {}
    assert upd.get("token") == "pt-new" and upd.get("jobToken") == "jt-2"


def test_qoder_device_token_claim_401_refreshes_without_resending_claim():
    fresh = jwt(data={"id": "u1"}, exp=NOW + 3600)
    fake = Fake({QD_CAMPAIGNS: [(200, {"campaigns": [campaign("CLAIMABLE")]})],
                 QD_CLAIM: [(401, {})],
                 QD_REFRESH: [(200, {"token": fresh, "refreshToken": "r2"})]})
    res = qoder(fake, token="q-old", refresh_token="r1").checkin()
    assert (res.result, res.code) == ("cooldown", "auth_refreshed")
    assert fake.paths().count(QD_CLAIM[1]) == 1
    upd = res.detail.get("credential_update") or {}
    assert upd.get("token") == fresh and upd.get("refresh_token") == "r2"


def test_qoder_claim_5xx_is_result_unknown_not_retryable():
    fake = Fake({QD_CAMPAIGNS: [(200, {"campaigns": [campaign("CLAIMABLE")]})],
                 QD_CLAIM: [(503, {"msg": "busy"})]})
    res = qoder(fake, token="q1").checkin()
    assert (res.result, res.code) == ("failed", base.WRITE_UNKNOWN_CODE)
    assert res.detail.get("write_result") == "unknown" and res.detail.get("confirm_required") is True
    assert "结果未知" in res.message and "平台确认" in res.message
    assert base.retryable(res.result, res.code) is False
    assert fake.paths().count(QD_CLAIM[1]) == 1


def test_qoder_claim_read_timeout_is_result_unknown():
    fake = Fake({QD_CAMPAIGNS: [(200, {"campaigns": [campaign("CLAIMABLE")]})],
                 QD_CLAIM: [(0, httpx.ReadTimeout("read timed out"))]})
    res = qoder(fake, token="q1").checkin()
    assert (res.result, res.code) == ("failed", base.WRITE_UNKNOWN_CODE)
    assert "结果未知" in res.message and base.retryable(res.result, res.code) is False
    assert fake.paths().count(QD_CLAIM[1]) == 1


# ---------------------------------------------------------------- 条目 2：MiniMax POST 401 只续期不重发

MM_CRED = {"accessToken": "mm-access-1", "refreshToken": "mm-refresh-1",
           "expiresAtMs": 4102444800000, "edition": "cn"}
UNCLAIMED = [{"day_no": 1, "points": 20, "bonus_points": 0, "status": 3, "is_today": False},
             {"day_no": 2, "points": 20, "bonus_points": 0, "status": 2, "is_today": True}]
REFRESHED = {"access_token": "mm-access-2", "refresh_token": "mm-refresh-2", "expires_in": 43200,
             "token_type": "Bearer", "scope": "agent.default"}


def mm(fake, **cred):
    return get_adapter("minimax", credential=json.dumps({**MM_CRED, **cred}), transport=fake)


def ok(data):
    return (200, {"base_resp": {"status_code": 0, "status_msg": ""}, "data": data})


def test_minimax_claim_401_refreshes_but_does_not_resend_write():
    fake = Fake({STATUS: [ok({"days": UNCLAIMED})],
                 CLAIM: [(401, {"error": "unauthorized"})],
                 TOKEN: [(200, REFRESHED)]})
    res = mm(fake).checkin()
    assert (res.result, res.code) == ("cooldown", "auth_refreshed")
    assert res.retry_after and res.retry_after > 0
    assert "未自动重发" in res.message
    assert fake.paths().count(CLAIM[1]) == 1 and fake.paths().count(TOKEN[1]) == 1
    upd = res.detail.get("credential_update") or {}
    assert (upd.get("accessToken"), upd.get("refreshToken")) == ("mm-access-2", "mm-refresh-2")


def test_minimax_read_get_401_still_refreshes_and_retries():
    fake = Fake({STATUS: [(401, {"error": "unauthorized"}), ok({"days": UNCLAIMED})],
                 TOKEN: [(200, REFRESHED)]})
    res = mm(fake).probe()
    assert res.result == "ok"
    assert fake.paths() == [STATUS[1], TOKEN[1], STATUS[1]]
    assert fake.headers(2)["authorization"] == "Bearer mm-access-2"


def test_minimax_balance_summary_post_401_refreshes_without_resending():
    fake = Fake({SUMMARY: [(401, {"error": "unauthorized"})],
                 TOKEN: [(200, REFRESHED)]})
    res = mm(fake).balance()
    assert (res.result, res.code) == ("cooldown", "auth_refreshed")
    assert fake.paths().count(SUMMARY[1]) == 1
    assert res.detail["credential_update"]["accessToken"] == "mm-access-2"


def test_minimax_claim_5xx_and_timeout_are_result_unknown():
    for body in [(503, {"error": "busy"}), (0, httpx.ReadTimeout("read timed out"))]:
        fake = Fake({STATUS: [ok({"days": UNCLAIMED})], CLAIM: [body]})
        res = mm(fake).checkin()
        assert (res.result, res.code) == ("failed", base.WRITE_UNKNOWN_CODE), body
        assert res.detail.get("write_result") == "unknown"
        assert "结果未知" in res.message and base.retryable(res.result, res.code) is False
        assert fake.paths().count(CLAIM[1]) == 1
