"""网络错误分类与写请求防重复提交回归（2026-12-25 批）。

officeace 云端请求层不再把所有网络异常压成通用"不可达"；trae / officeace / lobsterai
的写请求（claim / check_in）收到 401/403 时只续期凭据，不自动重发已发出的写请求。
"""
import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx  # noqa: E402
import pytest  # noqa: E402

from helpers import Fake, jwt  # noqa: E402
from app.adapters import lobsterai as lb  # noqa: E402
from app.adapters import officeace, trae  # noqa: E402
from app.adapters.factory import get_adapter  # noqa: E402

SUB = ("GET", officeace.ho.OFFICEACE_SUBSCRIPTION_PATH)
CLAIM = ("POST", officeace.ho.OFFICEACE_BONUS_CLAIM_PATH)
TRAE_STATUS = ("POST", "/trae/api/v2/ug/checkin_credits/status")
TRAE_CLAIM = ("POST", "/trae/api/v2/ug/checkin_credits/claim")
TRAE_EXCHANGE_PROOF = ("POST", "/trae/api/v3/oauth/ExchangeToken")
UNCHECKED = {"code": 0, "checked_in": False, "credits": 200, "enable": True}

L_SLOT = ("GET", "/api/client-activities/slot")
L_CONTEXT = ("GET", "/api/client-activities/daily_checkin/context")
L_ACTION = ("POST", "/api/client-activities/daily_checkin/actions/check_in")
L_REFRESH = ("POST", "/api/auth/refresh")


def _oa_cloud(fake, monkeypatch, **over):
    monkeypatch.setattr(officeace.bridge, "adopt_from_magpie", lambda *a, **k: None)
    monkeypatch.setattr(officeace.ho, "sign_officeace_v11", lambda *a, **k: {"x-signed": "1"})
    cred = {"ak": "A", "sk": "S", "security_token": "ST", "expires_at": "2099-01-01T00:00:00Z", **over}
    return get_adapter("officeace", credential=json.dumps(cred), transport=fake)


def _lobster(fake, days=30, **over):
    cred = {"accessToken": jwt(exp=int(time.time()) + days * 86400), "clientVersion": "2026.9.4", **over}
    return get_adapter("youdao", credential=json.dumps(cred), transport=fake)


# ---------------------------------------------------------------- officeace 网络分类

@pytest.mark.parametrize("exc,code,word", [
    (httpx.ConnectTimeout("connect timed out"), "timeout", "超时"),
    (httpx.ReadTimeout("read timed out"), "timeout", "超时"),
    (httpx.ConnectError("Connection refused"), "connect_refused", "拒绝"),
    (httpx.ConnectError("[Errno 11001] getaddrinfo failed"), "dns_error", "DNS"),
    (httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"), "tls_error", "TLS"),
    (httpx.ConnectError("boom"), "network", "连接"),
])
def test_officeace_cloud_network_errors_are_classified(monkeypatch, exc, code, word):
    res = _oa_cloud(Fake({SUB: [(0, exc)]}), monkeypatch).probe()
    assert res.result == "cooldown" and res.retry_after == 300
    assert res.code == code
    assert word in res.message and "不可达" not in res.message
    assert res.message.count("OfficeAce") >= 1


def test_officeace_cloud_read_error_stays_generic_network(monkeypatch):
    res = _oa_cloud(Fake({SUB: [(0, httpx.ReadError("connection reset by peer"))]}), monkeypatch).probe()
    assert (res.result, res.code) == ("cooldown", "network")
    assert "Reset" in res.message or "reset" in res.message


def test_officeace_cloud_checkin_http_status_mapping(monkeypatch):
    cases = [(429, "cooldown", "429"), (503, "cooldown", "503"),
             (400, "failed", "400"), (401, "no_session", "401")]
    for status, result, code in cases:
        res = _oa_cloud(Fake({CLAIM: [(status, {"error": "x"})]}), monkeypatch).checkin()
        assert (res.result, res.code) == (result, code), status


def test_officeace_claim_401_refreshes_but_does_not_resend_write(monkeypatch):
    seen = {}

    def fake_refresh(http, **kw):
        seen.update(kw)
        return {"access_key_id": "NEWAK", "secret_access_key": "NEWSK", "security_token": "NEWST",
                "expires_at": "2099-01-01T00:00:00Z", "refresh_token": "NEWR"}

    monkeypatch.setattr(officeace.ho, "refresh_huawei_token", fake_refresh)
    fake = Fake({CLAIM: [(401, {"error": "expired"})]})
    adapter = _oa_cloud(fake, monkeypatch, refresh_token="R1", code_verifier="v1")
    res = adapter.checkin()
    assert res.result == "cooldown" and res.code == "auth_refreshed"
    assert res.retry_after and res.retry_after > 0
    assert len([row for row in fake.requests if row[2] == CLAIM[1]]) == 1
    assert "已续期" in res.message and "未自动重发" in res.message
    upd = res.detail.get("credential_update") or {}
    assert upd.get("ak") == "NEWAK" and upd.get("security_token") == "NEWST"
    assert seen.get("refresh_token") == "R1"


# ---------------------------------------------------------------- trae 写请求不重发

def test_trae_claim_401_refreshes_but_does_not_resend_claim():
    keys = trae.new_device_keypair()
    cred = {"token": "t1", "device_id": "1234567890123456", "refresh_token": "rt-old",
            "machine_id": "m1", **keys}
    fake = Fake({TRAE_STATUS: [(200, UNCHECKED)],
                 TRAE_CLAIM: [(401, {"code": 401, "message": "unauthorized"})],
                 TRAE_EXCHANGE_PROOF: [(200, {"Result": {"Token": "at-new", "RefreshToken": "rt-new"}})]})
    adapter = get_adapter("trae", credential=json.dumps(cred), transport=fake)
    res = adapter.checkin()
    assert res.result == "cooldown" and res.code == "auth_refreshed"
    assert res.retry_after and res.retry_after > 0
    assert fake.paths().count(TRAE_CLAIM[1]) == 1
    assert "未自动重发" in res.message
    upd = res.detail.get("credential_update") or {}
    assert upd.get("token") == "at-new" and upd.get("refresh_token") == "rt-new"


# ---------------------------------------------------------------- lobsterai 写请求不重发

def test_lobsterai_checkin_401_refreshes_but_does_not_resend_write():
    new_access = jwt(exp=int(time.time()) + 30 * 86400)
    fake = Fake({
        L_SLOT: [(200, {"code": 0, "data": {"slotState": "available",
                                            "activity": {"activityCode": "daily_checkin", "configRevision": 1}}})],
        L_CONTEXT: [(200, {"code": 0, "data": {"state": {"claimedToday": False, "claimedDays": 2, "streakDays": 2},
                                               "actions": ["check_in"]}})],
        L_ACTION: [(401, {"code": 401, "msg": "expired"})],
        L_REFRESH: [(200, {"code": 0, "data": {"accessToken": new_access, "refreshToken": "rt-new"}})],
    })
    res = _lobster(fake, refreshToken="rt-old").checkin()
    assert res.result == "cooldown" and res.code == "auth_refreshed"
    assert fake.paths().count(L_ACTION[1]) == 1
    assert "未自动重发" in res.message
    upd = res.detail.get("credential_update") or {}
    assert upd.get("accessToken") == new_access and upd.get("refreshToken") == "rt-new"


def test_lobsterai_get_401_still_refreshes_and_retries_read():
    new_access = jwt(exp=int(time.time()) + 30 * 86400)
    fake = Fake({
        L_SLOT: [(401, "expired"), (200, {"code": 0, "data": {"slotState": "disabled"}})],
        L_REFRESH: [(200, {"code": 0, "data": {"accessToken": new_access, "refreshToken": "rt-new"}})],
    })
    res = _lobster(fake, refreshToken="rt-old").probe()
    assert res.result == "inactive" and "slotState=disabled" in res.message
    assert fake.paths().count(L_SLOT[1]) == 2
    assert fake.paths().count(L_REFRESH[1]) == 1
