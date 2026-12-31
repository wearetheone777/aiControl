"""凭据缺失 / 已知过期短路回归（2026-12-25 批）。

凭据为空、被删除（空串）、或已知过期（JWT exp / expires_at 已过）时，适配器必须在发请求前
返回明确原因，不浪费额度也不触发平台风控。
"""
import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

from helpers import Fake, jwt  # noqa: E402
from app.adapters import qoder, trae  # noqa: E402
from app.adapters import officeace  # noqa: E402
from app.adapters.factory import get_adapter  # noqa: E402

QD_CAMPAIGNS = ("GET", "/sash/api/v1/me/campaigns")
QD_USAGE = ("GET", "/sash/api/v2/me/usage")
QD_PLAN = ("GET", "/api/v2/user/plan")
QD_PLAN_PAID = {"user_type": "personal_pro", "plan_tier_name": "Pro", "is_paid_plan": True}
QD_REFRESH = ("POST", qoder.REFRESH_PATH)
QD_USAGE_BODY = {"displayMode": "qoder", "qoderUsage": {"userQuota": {"total": 0, "used": 0, "remaining": 0}}}

TRAE_STATUS = ("POST", "/trae/api/v2/ug/checkin_credits/status")
TRAE_CLAIM = ("POST", "/trae/api/v2/ug/checkin_credits/claim")
TRAE_ENTITLE = ("POST", "/trae/api/v2/pay/user_current_entitlement_list")
TRAE_EXCHANGE_PROOF = ("POST", "/trae/api/v3/oauth/ExchangeToken")
UNCHECKED = {"code": 0, "checked_in": False, "credits": 200, "enable": True}
ENTITLE = {"code": 0, "data": {"usage_summary": {"total_amount": 1200, "consumed_amount": 200}}}

SUB = ("GET", officeace.ho.OFFICEACE_SUBSCRIPTION_PATH)
CLAIM = ("POST", officeace.ho.OFFICEACE_BONUS_CLAIM_PATH)
SUB_BODY = {"skus": [], "bonus_skus": []}


def _expired_token():
    return jwt(data={"id": "u1"}, exp=int(time.time()) - 120)


def _qoder_fake():
    return Fake({QD_CAMPAIGNS: [(200, {"campaigns": []})], QD_USAGE: [(200, QD_USAGE_BODY)],
                 QD_PLAN: [(200, QD_PLAN_PAID)]})


def _trae_fake():
    return Fake({TRAE_STATUS: [(200, UNCHECKED)], TRAE_CLAIM: [(200, {"code": 0, "credits": 50})],
                 TRAE_ENTITLE: [(200, ENTITLE)]})


def _oa_cloud(fake, monkeypatch, **over):
    monkeypatch.setattr(officeace.bridge, "adopt_from_magpie", lambda *a, **k: None)
    monkeypatch.setattr(officeace.ho, "sign_officeace_v11", lambda *a, **k: {"x-signed": "1"})
    cred = {"ak": "A", "sk": "S", "security_token": "ST", **over}
    return get_adapter("officeace", credential=json.dumps(cred), transport=fake)


# ---------------------------------------------------------------- qoder

def test_qoder_expired_token_short_circuits_before_any_request():
    token = _expired_token()
    fake = _qoder_fake()
    adapter = get_adapter("qoder", credential=json.dumps({"token": token, "edition": "cn"}), transport=fake)
    for action in (adapter.probe, adapter.checkin, adapter.balance):
        res = action()
        assert (res.result, res.code) == ("no_session", "expired"), res.message
        assert res.session_valid is False and "过期" in res.message
    out = get_adapter("qoder", credential=json.dumps({"token": token, "edition": "cn"}), transport=fake).campaigns()
    assert out["ok"] is False and "过期" in out["error"]
    assert fake.requests == []


def test_qoder_expired_token_with_refresh_refreshes_before_campaign_request():
    token = _expired_token()
    fresh = jwt(data={"id": "u1"}, exp=int(time.time()) + 3600)
    fake = Fake({QD_REFRESH: [(200, {"token": fresh, "refreshToken": "r2"})],
                 QD_PLAN: [(200, QD_PLAN_PAID)],
                 QD_CAMPAIGNS: [(200, {"campaigns": []})]})
    adapter = get_adapter("qoder", credential=json.dumps({"token": token, "edition": "cn", "refresh_token": "r1"}),
                          transport=fake)
    res = adapter.probe()
    assert res.result == "ok"
    assert fake.paths() == [QD_REFRESH[1], QD_PLAN[1], QD_CAMPAIGNS[1]]
    assert res.detail["credential_update"]["token"] == fresh


def test_qoder_missing_token_with_refresh_refreshes_before_request():
    fresh = jwt(data={"id": "u1"}, exp=int(time.time()) + 3600)
    fake = Fake({QD_REFRESH: [(200, {"token": fresh, "refreshToken": "r2"})],
                 QD_PLAN: [(200, QD_PLAN_PAID)],
                 QD_CAMPAIGNS: [(200, {"campaigns": []})]})
    adapter = get_adapter("qoder", credential=json.dumps({"edition": "cn", "refresh_token": "r1"}), transport=fake)
    res = adapter.probe()
    assert res.result == "ok"
    assert fake.paths() == [QD_REFRESH[1], QD_PLAN[1], QD_CAMPAIGNS[1]]


# ---------------------------------------------------------------- trae

def test_trae_expired_token_short_circuits_before_any_request():
    fake = _trae_fake()
    cred = {"token": _expired_token(), "device_id": "1234567890123456"}
    for action in ("probe", "checkin", "balance"):
        adapter = get_adapter("trae", credential=json.dumps(cred), transport=fake)
        res = getattr(adapter, action)()
        assert (res.result, res.code) == ("no_session", "expired"), (action, res.message)
        assert res.session_valid is False and "过期" in res.message
    assert fake.requests == []


def test_trae_expired_token_with_refresh_refreshes_before_status_request():
    fresh = jwt(data={"id": "u1"}, exp=int(time.time()) + 3600)
    keys = trae.new_device_keypair()
    fake = Fake({TRAE_EXCHANGE_PROOF: [(200, {"Result": {"Token": fresh, "RefreshToken": "rt-new"}})],
                 TRAE_STATUS: [(200, UNCHECKED)]})
    cred = {"token": _expired_token(), "device_id": "1234567890123456", "refresh_token": "rt-old",
            "machine_id": "m1", "uid": "u1", **keys}
    res = get_adapter("trae", credential=json.dumps(cred), transport=fake).probe()
    assert res.result == "ok"
    assert fake.paths() == [TRAE_EXCHANGE_PROOF[1], TRAE_STATUS[1]]
    assert fake.headers(1)["authorization"] == f"Cloud-IDE-JWT {fresh}"


# ---------------------------------------------------------------- officeace

def test_officeace_cloud_expired_credential_short_circuits_before_request(monkeypatch):
    fake = Fake({SUB: [(200, SUB_BODY)], CLAIM: [(200, {"bonus_skus": []})]})
    cred = {"expires_at": "2020-01-01T00:00:00.000Z"}
    for action in ("probe", "balance", "checkin"):
        adapter = _oa_cloud(fake, monkeypatch, **cred)
        res = getattr(adapter, action)()
        assert (res.result, res.code) == ("no_session", "expired"), (action, res.message)
        assert res.session_valid is False and "过期" in res.message
    assert fake.requests == []


def test_officeace_cloud_expired_credential_after_failed_refresh_short_circuits(monkeypatch):
    monkeypatch.setattr(officeace.ho, "refresh_huawei_token",
                        lambda *a, **k: (_ for _ in ()).throw(officeace.ho.RefreshError("refresh used", permanent=True)))
    fake = Fake({SUB: [(200, SUB_BODY)], CLAIM: [(200, {"bonus_skus": []})]})
    adapter = _oa_cloud(fake, monkeypatch, expires_at="2020-01-01T00:00:00.000Z", refresh_token="rt-1")
    res = adapter.probe()
    assert (res.result, res.code) == ("no_session", "expired")
    assert "过期" in res.message
    assert fake.requests == []


# ---------------------------------------------------------------- 空 / 被删凭据

@pytest.mark.parametrize("platform", ["qoder", "trae", "officeace", "doubao", "youdao"])
def test_empty_credential_short_circuits_before_request(platform):
    fake = Fake({})
    res = get_adapter(platform, credential=json.dumps({}), transport=fake).probe()
    assert (res.result, res.code) == ("failed", "no_credential"), res.message
    assert res.message and fake.requests == []


@pytest.mark.parametrize("platform", ["qoder", "trae"])
def test_deleted_credential_short_circuits_before_request(platform):
    fake = Fake({})
    res = get_adapter(platform, credential="", transport=fake).probe()
    assert (res.result, res.code) == ("failed", "no_credential")
    assert fake.requests == []
