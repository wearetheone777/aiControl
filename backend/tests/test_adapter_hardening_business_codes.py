"""业务成功码零值 / 字符串口径回归（2026-12-25 批）。

统一到 F160 Reply.business_ok 口径：数字 0 / 0.0、字符串 "0" / "00" 或按平台惯例缺省算成功；
false、空串、null、小数（非零）与「HTTP 200 但业务码非 0」都不算成功。
"""
import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

from helpers import Fake, jwt  # noqa: E402
from app.adapters import zcode  # noqa: E402
from app.adapters.factory import get_adapter  # noqa: E402

TRAE_STATUS = ("POST", "/trae/api/v2/ug/checkin_credits/status")
TRAE_CLAIM = ("POST", "/trae/api/v2/ug/checkin_credits/claim")
TRAE_ENTITLE = ("POST", "/trae/api/v2/pay/user_current_entitlement_list")
TRAE_CRED = {"token": "t1", "device_id": "1234567890123456"}
UNCHECKED = {"code": 0, "checked_in": False, "credits": 200, "enable": True}
CHECKED = {"code": 0, "checked_in": True, "credits": 0, "enable": True}
ENTITLE = {"code": 0, "data": {"usage_summary": {"total_amount": 1200, "consumed_amount": 200}}}

L_SLOT = ("GET", "/api/client-activities/slot")
D_DETAIL = ("POST", "/alice/ug/campaign/v3/detail/")


def _trae(fake, **over):
    return get_adapter("trae", credential=json.dumps({**TRAE_CRED, **over}), transport=fake)


def _lobster(fake, **over):
    cred = {"accessToken": jwt(exp=int(time.time()) + 30 * 86400), "clientVersion": "2026.9.4", **over}
    return get_adapter("youdao", credential=json.dumps(cred), transport=fake)


def _doubao(fake):
    return get_adapter("doubao", credential=json.dumps({"cookie": "sessionid=s1"}), transport=fake)


# ---------------------------------------------------------------- trae

@pytest.mark.parametrize("bad_code", [False, "", None, "false", 0.9, "0.9"])
def test_trae_false_or_empty_code_is_not_success(bad_code):
    fake = Fake({TRAE_STATUS: [(200, {"code": bad_code, "checked_in": False, "enable": True})]})
    probe = _trae(fake).probe()
    assert probe.result == "failed", bad_code
    check_fake = Fake({TRAE_STATUS: [(200, {"code": bad_code, "checked_in": False, "enable": True})]})
    check = _trae(check_fake).checkin()
    assert check.result == "failed"
    assert TRAE_CLAIM[1] not in check_fake.paths()


@pytest.mark.parametrize("good_code", ["0", "00", 0.0])
def test_trae_string_and_float_zero_are_success(good_code):
    fake = Fake({TRAE_STATUS: [(200, {"code": good_code, "checked_in": False, "enable": True}),
                               (200, {"code": good_code, "checked_in": True, "enable": True})],
                 TRAE_CLAIM: [(200, {"code": good_code, "credits": 50})],
                 TRAE_ENTITLE: [(200, ENTITLE)]})
    res = _trae(fake).checkin()
    assert res.result == "ok", good_code and res.message


# ---------------------------------------------------------------- lobsterai

@pytest.mark.parametrize("good_code", [0, 0.0, "0", "00", "  0  "])
def test_lobsterai_zero_variants_are_success(good_code):
    fake = Fake({L_SLOT: [(200, {"code": good_code, "data": {"slotState": "disabled"}})]})
    res = _lobster(fake).probe()
    assert res.result == "inactive" and "slotState=disabled" in res.message


def test_lobsterai_missing_code_is_success():
    fake = Fake({L_SLOT: [(200, {"data": {"slotState": "disabled"}})]})
    res = _lobster(fake).probe()
    assert res.result == "inactive" and "slotState=disabled" in res.message


@pytest.mark.parametrize("bad_code", ["", False, None, "false", 40001, "40001"])
def test_lobsterai_empty_false_null_nonzero_are_failed(bad_code):
    fake = Fake({L_SLOT: [(200, {"code": bad_code, "msg": "bad"})]})
    res = _lobster(fake).probe()
    assert res.result == "failed", bad_code


# ---------------------------------------------------------------- doubao

@pytest.mark.parametrize("bad_code", [False, 0.9, "", None, "false"])
def test_doubao_false_or_fractional_code_is_not_success(bad_code):
    fake = Fake({D_DETAIL: [(200, {"code": bad_code, "data": {}})]})
    res = _doubao(fake).probe()
    assert res.result == "failed", bad_code


@pytest.mark.parametrize("good_code", [0, 0.0, "0", "00"])
def test_doubao_zero_variants_are_success(good_code):
    fake = Fake({D_DETAIL: [(200, {"code": good_code, "data": {}})]})
    res = _doubao(fake).probe()
    assert res.result == "ok", good_code and res.message


# ---------------------------------------------------------------- zcode body_ok

def test_zcode_body_ok_zero_and_success_flag_semantics():
    assert zcode.body_ok({"code": 0}, 200) is True
    assert zcode.body_ok({"code": 0.0}, 200) is True
    assert zcode.body_ok({"code": "0"}, 200) is True
    assert zcode.body_ok({"code": "00"}, 200) is True
    assert zcode.body_ok({"code": "200"}, 200) is True
    assert zcode.body_ok({"code": 0, "success": True}, 200) is True
    assert zcode.body_ok({"code": 0, "success": "false"}, 200) is False
    assert zcode.body_ok({"code": False}, 200) is False
    assert zcode.body_ok({"code": ""}, 200) is False
    assert zcode.body_ok({"code": 1}, 200) is False
    assert zcode.body_ok({"code": 0}, 500) is False
    assert zcode.body_ok({}, 200) is False
    assert zcode.body_ok(None, 200) is False
