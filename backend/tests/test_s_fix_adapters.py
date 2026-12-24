"""批次 A：S 级适配器终态与契约回归（F-01 / F-02 / F-06 / F-08 / F-09 / F-14）。全部本地回放，不碰真实账号。"""
import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

from helpers import Fake, jwt  # noqa: E402
from app.adapters import codearts, huawei_oauth as ho, officeace, workbuddy as wb_mod  # noqa: E402
from app.adapters.base import TERMINAL_RESULTS, retryable  # noqa: E402
from app.adapters.doubao_browser import DoubaoClickAdapter  # noqa: E402
from app.adapters.factory import get_adapter  # noqa: E402
from app.channels import browser as browser_channel, cdp as cdp_channel  # noqa: E402

GET_SUB = ("GET", ho.OFFICEACE_SUBSCRIPTION_PATH)
POST_CLAIM = ("POST", officeace.ho.OFFICEACE_BONUS_CLAIM_PATH)
CURRENT = ("GET", "/api/subscription/current")
L_SLOT = ("GET", "/api/client-activities/slot")
L_CONTEXT = ("GET", "/api/client-activities/daily_checkin/context")
L_ACTION = ("POST", "/api/client-activities/daily_checkin/actions/check_in")
DELIVERY = ("GET", codearts.OPS_DELIVERY_PATH)


def _oa(cred: dict, fake: Fake, monkeypatch):
    monkeypatch.setattr(officeace.bridge, "adopt_from_magpie", lambda *a, **k: None)
    monkeypatch.setattr(officeace.ho, "is_near_expiry", lambda c: False)
    monkeypatch.setattr(officeace.ho, "is_officeace_no_package", lambda s, t: False)
    monkeypatch.setattr(officeace.ho, "sign_officeace_v11",
                        lambda ak, sk, token, method, url, body="", **kw: {"x-signed": method})
    return get_adapter("officeace", credential=json.dumps(cred), transport=fake)


def test_f01_officeace_unparseable_2xx_is_unconfirmed_not_terminal(monkeypatch):
    cred = {"ak": "a", "sk": "s", "security_token": "st"}
    sub_body = {"skus": [], "bonus_skus": []}
    for raw in ("", "<html>not json</html>", '{"unexpected": 1}'):
        fake = Fake({POST_CLAIM: [(200, raw)], GET_SUB: [(200, sub_body)]})
        res = _oa(cred, fake, monkeypatch).checkin()
        assert res.result not in TERMINAL_RESULTS and res.result != "ok", raw
        assert res.code == "unconfirmed" and retryable(res.result, res.code) is True, raw

    fake = Fake({POST_CLAIM: [(200, {"bonus_skus": []})], GET_SUB: [(200, sub_body)]})
    assert _oa(cred, fake, monkeypatch).checkin().result == "already"


def test_f02_local_cookie_with_refresh_token_stays_local(monkeypatch):
    fake = Fake({CURRENT: [(200, {"planName": "本地套餐", "totalCredits": 100, "usedCredits": 20})]})
    ad = _oa({"cookie": "oc_sid=sid-123", "refresh_token": "rt-should-not-force-cloud"}, fake, monkeypatch)
    res = ad.probe()
    assert res.result == "ok" and ad.mode == "local"
    assert fake.requests and all(r[2] == CURRENT[1] for r in fake.requests)


def test_f06_workbuddy_growth_stop_keeps_wanted_keys_and_order(monkeypatch):
    cred = {"accessToken": jwt(exp=int(time.time()) + 10 * 86400), "uid": "u1", "domain": "codebuddy.cn"}
    ad = get_adapter("workbuddy", credential=json.dumps(cred))
    monkeypatch.setattr(ad, "_token_due", lambda: False)
    stop_res = wb_mod.AdapterResult(result="no_session", code="401", message="登录失效")

    def ok_tasks(mode, accept=True):
        return wb_mod.AdapterResult(result="already", message="已签")

    def boom(mode, accept=True):
        raise wb_mod._Stop(stop_res)

    monkeypatch.setattr(ad, "_task_rewards", ok_tasks)
    monkeypatch.setattr(ad, "_mp_tasks", boom)
    wanted = {"tasks": "auto", "mp_tasks": "auto", "activities": "auto"}
    out = ad.growth(wanted)
    assert list(out.keys()) == ["tasks", "mp_tasks", "activities"]
    assert out["tasks"].result == "already"
    assert out["mp_tasks"].result == "no_session" and out["activities"].code == "401"


def test_f08_codearts_refresh_retry_carries_credential_update(monkeypatch):
    monkeypatch.setattr(ho, "is_near_expiry", lambda c: False)
    monkeypatch.setattr("app.adapters.codearts.bridge.adopt_from_magpie", lambda *a, **k: None)
    monkeypatch.setattr(ho, "refresh_huawei_token", lambda http, **kw: {
        "access_key_id": "AK-new", "secret_access_key": "SK-new", "security_token": "st-new",
        "expires_at": "2099-02-02T08:00:00Z", "refresh_token": "rt-new"})
    fake = Fake({DELIVERY: [(401, "token expired"), (200, {"code": 0, "data": [{"campaignId": 1, "type": "USER_LOGIN", "status": "CLAIMED"}]})],
                 ("GET", codearts.STATS_PLUGIN_PATH): [(200, {"metrics": [{"name": "usageTotalPackageCredit", "package_credit_remain": 10}]})]})
    cred = {"ak": "AK-old", "sk": "SK-old", "security_token": "st-old", "refresh_token": "rt-old",
            "dpop_private_key_jwk": {"kty": "EC"}}
    res = get_adapter("codearts", credential=json.dumps(cred), transport=fake).probe()
    assert res.result != "no_session"
    upd = res.detail.get("credential_update") or {}
    assert (upd.get("ak"), upd.get("refresh_token"), upd.get("security_token")) == ("AK-new", "rt-new", "st-new")


class _BlankPage:
    """身份设置成功、navigate 正常，但页面永远读不出可识别状态。"""

    def __init__(self):
        self.eval_calls = 0

    def call(self, method, params=None, timeout=None):
        return {}

    def viewport(self, w, h):
        pass

    def navigate(self, url):
        self.url = url

    def eval(self, js):
        self.eval_calls += 1
        if "navigator.userAgent" in js:
            return "Mozilla/5.0 Chrome/147.0.0.0"
        return None


def test_f09_doubao_blank_pages_are_dropped_after_both_attempts(monkeypatch):
    closed = []
    monkeypatch.setattr(browser_channel, "close_session", lambda aid: closed.append(aid) or True)
    pages = [_BlankPage(), _BlankPage()]

    class _Sess:
        def __init__(self, p):
            self.page = p

    ad = DoubaoClickAdapter(
        credential=json.dumps({"cookie": "sessionid=s1"}),
        account_id=7, page=None, owned_page=True,
        opener=lambda *a, **k: _Sess(pages.pop(0)),
        sleep=lambda s: None)
    with pytest.raises(browser_channel.BrowserError) as ei:
        ad._prepare_page()
    assert ei.value.code == "browser_setup_failed"
    assert ad._page is None and closed == [7, 7]


def test_f14_lobsterai_unconfirmed_claim_is_not_already_terminal():
    cred = {"accessToken": jwt(exp=int(time.time()) + 20 * 86400), "clientVersion": "2026.12.1"}
    fake = Fake({
        L_SLOT: [(200, {"code": 0, "data": {"slotState": "available", "activity": {"activityCode": "daily_checkin", "configRevision": 1}}})],
        L_CONTEXT: [(200, {"code": 0, "data": {"state": {"claimedToday": False, "claimedDays": 2, "streakDays": 2}, "actions": ["check_in"]}})],
        L_ACTION: [(200, {"code": 0, "data": {}})],
    })
    res = get_adapter("youdao", credential=json.dumps(cred), transport=fake).checkin()
    assert res.result != "already" and res.result not in TERMINAL_RESULTS
    assert res.retryable if hasattr(res, "retryable") else True
    assert retryable(res.result, res.code) is True and res.writes == 1
