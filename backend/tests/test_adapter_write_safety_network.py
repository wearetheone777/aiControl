"""写请求网络不确定语义回归（2026-12-25）：POST 超时 / 连接重置 / 5xx 不盲目自动重试，返回 write_result_unknown。"""
import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx  # noqa: E402
import pytest  # noqa: E402

from helpers import Fake, jwt  # noqa: E402
from app.adapters import base, officeace, trae  # noqa: E402
from app.adapters.factory import get_adapter  # noqa: E402

NOW = int(time.time())


def assert_unknown(res, *, message_word="结果未知"):
    assert (res.result, res.code) == ("failed", base.WRITE_UNKNOWN_CODE), (res.result, res.code, res.message)
    assert res.detail.get("write_result") == "unknown" and res.detail.get("confirm_required") is True
    assert message_word in res.message and "平台确认" in res.message
    assert base.retryable(res.result, res.code) is False


# ---------------------------------------------------------------- Trae
TRAE_STATUS = ("POST", "/trae/api/v2/ug/checkin_credits/status")
TRAE_CLAIM = ("POST", "/trae/api/v2/ug/checkin_credits/claim")
UNCHECKED = {"code": 0, "checked_in": False, "credits": 200, "enable": True}


def trae_adapter(fake, **cred):
    return get_adapter("trae", credential=json.dumps({"token": "t1", "device_id": "1234567890123456", **cred}),
                       transport=fake)


@pytest.mark.parametrize("body", [(503, {"code": 503, "message": "busy"}),
                                   (0, httpx.ReadTimeout("read timed out"))])
def test_trae_claim_5xx_or_timeout_is_result_unknown(body):
    fake = Fake({TRAE_STATUS: [(200, UNCHECKED)], TRAE_CLAIM: [body]})
    res = trae_adapter(fake).checkin()
    assert_unknown(res)
    assert fake.paths().count(TRAE_CLAIM[1]) == 1


def test_trae_status_connect_error_still_cooldown_network():
    """状态查询是只读：网络失败仍按 cooldown/network 重试，不套写结果未知。"""
    fake = Fake({TRAE_STATUS: [(0, httpx.ConnectError("boom"))]})
    res = trae_adapter(fake).checkin()
    assert (res.result, res.code) == ("cooldown", "network")


# ---------------------------------------------------------------- WorkBuddy
WB_STATUS = ("POST", "/v2/billing/meter/checkin-activity-status")
WB_STATUS_FALLBACK = ("POST", "/v2/billing/meter/checkin-status")
WB_CLAIM = ("POST", "/v2/billing/meter/daily-checkin")
WB_OPEN = {"code": 0, "data": {"active": True, "today_checked_in": False, "daily_credit": 100, "streak_days": 3}}
WB_CRED = {"accessToken": jwt(exp=NOW + 10 * 86400), "refreshToken": "r1", "uid": "u1",
           "domain": "codebuddy.cn", "session_owner": "aiControl"}


def wb_adapter(fake, **cred):
    return get_adapter("workbuddy", credential=json.dumps({**WB_CRED, **cred}), transport=fake)


@pytest.mark.parametrize("body", [(503, {"code": 503, "msg": "busy"}),
                                   (0, httpx.ReadTimeout("read timed out"))])
def test_workbuddy_claim_5xx_or_timeout_is_result_unknown(body):
    fake = Fake({WB_STATUS: [(200, WB_OPEN)], WB_CLAIM: [body]})
    res = wb_adapter(fake).checkin()
    assert_unknown(res)
    assert fake.paths().count(WB_CLAIM[1]) == 1


def test_workbuddy_status_5xx_still_cooldown():
    fake = Fake({WB_STATUS: [(503, {"code": 503})], WB_STATUS_FALLBACK: [(503, {"code": 503})]})
    res = wb_adapter(fake).checkin()
    assert res.result == "cooldown"


# ---------------------------------------------------------------- LobsterAI（有道）
L_SLOT = ("GET", "/api/client-activities/slot")
L_CONTEXT = ("GET", "/api/client-activities/daily_checkin/context")
L_ACTION = ("POST", "/api/client-activities/daily_checkin/actions/check_in")


def _lobster(fake, **over):
    cred = {"accessToken": jwt(exp=NOW + 30 * 86400), "clientVersion": "2026.9.4", **over}
    return get_adapter("youdao", credential=json.dumps(cred), transport=fake)


def _lobster_routes(action_reply):
    return {L_SLOT: [(200, {"code": 0, "data": {"slotState": "available",
                                                "activity": {"activityCode": "daily_checkin", "configRevision": 1}}})],
            L_CONTEXT: [(200, {"code": 0, "data": {"state": {"claimedToday": False, "claimedDays": 2, "streakDays": 2},
                                                   "actions": ["check_in"]}})],
            L_ACTION: [action_reply]}


@pytest.mark.parametrize("body", [(503, {"code": 503, "msg": "busy"}),
                                   (0, httpx.ReadTimeout("read timed out"))])
def test_lobsterai_checkin_5xx_or_timeout_is_result_unknown(body):
    fake = Fake(_lobster_routes(body))
    res = _lobster(fake).checkin()
    assert_unknown(res)
    assert fake.paths().count(L_ACTION[1]) == 1
    action = [r for r in fake.requests if r[2] == L_ACTION[1]][0]
    body_json = json.loads(action[4])
    assert len(body_json["idempotencyKey"]) == 36


def test_lobsterai_get_slot_5xx_stays_cooldown():
    fake = Fake({L_SLOT: [(503, {"code": 503, "msg": "busy"})]})
    res = _lobster(fake).probe()
    assert res.result == "cooldown"


# ---------------------------------------------------------------- Loomy
LM_SUMMARY = ("GET", "/api/workspace/auth/points-summary")
LM_CHECKIN = ("POST", "/api/workspace/points/daily-check-in")
LM_TODAY = time.strftime("%Y-%m-%d")


def _lm_ok(data):
    return (200, {"success": True, "data": data})


def _loomy(fake):
    return get_adapter("loomy", credential=json.dumps({"token": "lo-token-1"}), transport=fake)


def _loomy_routes(checkin_reply=None):
    routes = {LM_SUMMARY: [_lm_ok({"permanent": 1200, "daily": 0,
                                   "dailyCheckIn": {"status": "available", "amount": 5000,
                                                    "businessDate": LM_TODAY}})]}
    if checkin_reply is not None:
        routes[LM_CHECKIN] = [checkin_reply]
    return routes


@pytest.mark.parametrize("body", [(503, "boom"), (0, httpx.ReadTimeout("read timed out"))])
def test_loomy_checkin_5xx_or_timeout_is_result_unknown(body):
    fake = Fake(_loomy_routes(body))
    res = _loomy(fake).checkin()
    assert_unknown(res)
    assert fake.paths().count(LM_CHECKIN[1]) == 1


def test_loomy_get_summary_500_stays_failed():
    fake = Fake({LM_SUMMARY: [(500, "boom")]})
    res = _loomy(fake).probe()
    assert res.result == "failed" and res.code == "500"


# ---------------------------------------------------------------- CodeArts
DELIVERY = ("GET", "/v1/ops/delivery")
CA_CLAIM = ("POST", "/v1/ops/claim")
DAILY_ELIGIBLE = [{"campaignId": 1, "type": "USER_LOGIN", "status": "ELIGIBLE", "claimable": True,
                   "benefitAmount": 100}]
CA_CRED = {"ak": "AK_TEST123", "sk": "SK_TEST456", "uid": "u-1"}


def _ca(fake):
    return get_adapter("codearts", credential=json.dumps(CA_CRED), transport=fake)


@pytest.mark.parametrize("body", [(503, {"error": "busy"}), (0, httpx.ReadTimeout("read timed out"))])
def test_codearts_claim_5xx_or_timeout_is_result_unknown(body):
    fake = Fake({DELIVERY: [(200, {"code": 0, "data": DAILY_ELIGIBLE})], CA_CLAIM: [body]})
    res = _ca(fake).checkin()
    assert_unknown(res)
    claim_reqs = [r for r in fake.requests if r[2] == CA_CLAIM[1]]
    assert len(claim_reqs) == 1
    assert json.loads(claim_reqs[0][4])["idempotentKey"].startswith("claim_")


# ---------------------------------------------------------------- 百度搭子抽奖
DM_LOTTERY_STATUS = ("GET", "/api/dumate/activity/growth-plan/draw/status")
DM_LOTTERY_DRAW = ("POST", "/api/dumate/activity/growth-plan/draw")
DM_DRAW_STATUS_BODY = {"code": 0, "success": True, "result": {"remaining_draws": 1, "prizes": [],
                                                              "my_prizes": [], "winning_records": []}}
DM_CRED = {"cookie": "BDUSS=abc; bce-user-info=\"csrf1\"", "csrf": "csrf1"}


def _dm():
    return get_adapter("badazi", credential=json.dumps(DM_CRED), transport=FAKE_DM)


@pytest.mark.parametrize("body", [(503, {"success": False}), (0, httpx.ReadTimeout("read timed out"))])
def test_dumate_lottery_draw_5xx_or_timeout_is_result_unknown(body):
    global FAKE_DM
    FAKE_DM = Fake({DM_LOTTERY_STATUS: [(200, DM_DRAW_STATUS_BODY)], DM_LOTTERY_DRAW: [body]})
    res = _dm().lottery()
    assert_unknown(res)
    assert res.detail.get("request_id")
    assert FAKE_DM.paths().count(DM_LOTTERY_DRAW[1]) == 1


# ---------------------------------------------------------------- WPS 灵犀
LX_TASKS = ("GET", "/api/public/v1/tasks")
LX_CLAIM = ("POST", "/api/public/v1/tasks/daily_check_in/claim")
LX_COOKIE = "wps_sid=s1; kso_sid=s2; uid=1234567; rtk=r1"


def _lingxi_tasks(status="available", reward=100):
    return {"result": "ok", "data": {"tasks": [
        {"task_key": "daily_check_in", "status": status, "reward_amount": reward},
        {"task_key": "other_task", "status": "available"}]}}


def _lx(fake):
    return get_adapter("lingxi", credential=json.dumps({"cookie": LX_COOKIE}), transport=fake)


def test_lingxi_claim_500_is_result_unknown_keeping_http_500_text():
    fake = Fake({LX_TASKS: [(200, _lingxi_tasks())], LX_CLAIM: [(500, "boom")]})
    res = _lx(fake).checkin()
    assert_unknown(res)
    assert "HTTP 500" in res.message
    assert fake.paths().count(LX_CLAIM[1]) == 1


def test_lingxi_claim_timeout_is_result_unknown():
    fake = Fake({LX_TASKS: [(200, _lingxi_tasks())], LX_CLAIM: [(0, httpx.ReadTimeout("read timed out"))]})
    res = _lx(fake).checkin()
    assert_unknown(res)
    assert fake.paths().count(LX_CLAIM[1]) == 1


# ---------------------------------------------------------------- OfficeAce（兼容既有 cooldown 断言 + 未知标记）
OA_SUB = ("GET", officeace.ho.OFFICEACE_SUBSCRIPTION_PATH)
OA_CLAIM = ("POST", officeace.ho.OFFICEACE_BONUS_CLAIM_PATH)


def _oa_cloud(fake, monkeypatch, **over):
    monkeypatch.setattr(officeace.bridge, "adopt_from_magpie", lambda *a, **k: None)
    monkeypatch.setattr(officeace.ho, "sign_officeace_v11", lambda *a, **k: {"x-signed": "1"})
    cred = {"ak": "A", "sk": "S", "security_token": "ST", "expires_at": "2099-01-01T00:00:00Z", **over}
    return get_adapter("officeace", credential=json.dumps(cred), transport=fake)


def test_officeace_claim_503_and_network_keep_cooldown_but_mark_unknown(monkeypatch):
    res = _oa_cloud(Fake({OA_CLAIM: [(503, {"error": "boom"})]}), monkeypatch).checkin()
    assert (res.result, res.code, res.retry_after) == ("cooldown", "503", 300)
    assert res.detail.get("write_result") == "unknown" and "结果未知" in res.message and "平台确认" in res.message
    res2 = _oa_cloud(Fake({OA_CLAIM: [(0, httpx.ConnectError("down"))]}), monkeypatch).checkin()
    assert (res2.result, res2.code, res2.retry_after) == ("cooldown", "network", 300)
    assert res2.detail.get("write_result") == "unknown" and "结果未知" in res2.message
