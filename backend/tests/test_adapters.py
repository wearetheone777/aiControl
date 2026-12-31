"""真实适配器与本机登录态导入的测试：用 httpx.MockTransport 回放各平台的响应形状，不联网。

响应形状取自参考实现的 README 与源码（均为 MIT）：
  Trae       L0NE-6/Trae-AutoCheckin
  WorkBuddy  Maquer/workbuddy-checkin、88lin/workbuddy-auto-signin
  Qoder      88lin/workbuddy-auto-signin、wallechfox/qoder-checkin
  百度搭子    Minatoxiaohu/agent-auto-signin、baidang201/agent-checkin-automation
"""
import base64
import ctypes
import hashlib
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.adapters import badazi, local, qoder, trae, workbuddy
from app.adapters.factory import get_adapter

NOW = time.time()


from helpers import Fake, b64, jwt  # noqa: E402  放在设置环境变量之后导入


# ---------------------------------------------------------------- Trae
TRAE_STATUS = ("POST", "/trae/api/v2/ug/checkin_credits/status")
TRAE_CLAIM = ("POST", "/trae/api/v2/ug/checkin_credits/claim")
TRAE_ENTITLE = ("POST", "/trae/api/v2/pay/user_current_entitlement_list")
TRAE_EXCHANGE_PROOF = ("POST", "/trae/api/v3/oauth/ExchangeToken")
TRAE_EXCHANGE_LEGACY = ("POST", "/cloudide/api/v3/trae/oauth/ExchangeToken")
TRAE_CRED = {"token": "t1", "device_id": "1234567890123456"}
UNCHECKED = {"code": 0, "checked_in": False, "credits": 200, "enable": True}
CHECKED = {"code": 0, "checked_in": True, "credits": 0, "enable": True}
ENTITLE = {"code": 0, "data": {"usage_summary": {"total_amount": 1200, "consumed_amount": 200}}}


def trae_adapter(fake, **cred):
    return get_adapter("trae", credential=json.dumps({**TRAE_CRED, **cred}), transport=fake)


def test_trae_checkin_claims_then_confirms_by_recheck():
    fake = Fake({TRAE_STATUS: [(200, UNCHECKED), (200, CHECKED)],
                 TRAE_CLAIM: [(200, {"code": 0, "data": {"points": 200}})],
                 TRAE_ENTITLE: [(200, ENTITLE)]})
    res = trae_adapter(fake).checkin()
    assert (res.result, res.gained_points, res.points_after, res.code) == ("ok", 200, 1000, "0")
    # 状态 → 领取 → 用同一个设备号回查 → 余额
    assert fake.paths() == [TRAE_STATUS[1], TRAE_CLAIM[1], TRAE_STATUS[1], TRAE_ENTITLE[1]]
    assert fake.headers()["authorization"] == "Cloud-IDE-JWT t1"
    assert fake.headers()["x-device-id"] == "1234567890123456"
    assert json.loads(fake.requests[1][4]) == {}


def test_trae_claim_code_zero_without_flip_is_not_counted_as_success():
    # 当日已签过的账号，领取接口对任何设备号都回 code=0：只认回查结果
    fake = Fake({TRAE_STATUS: [(200, UNCHECKED)], TRAE_CLAIM: [(200, {"code": 0})]})
    res = trae_adapter(fake).checkin()
    assert res.result == "cooldown" and res.retry_after == trae.COOLDOWN_SECONDS and res.gained_points == 0


@pytest.mark.parametrize("code,result", [(9004, "already"), (9095, "device_rejected"),
                                         (9074, "cooldown"), (1001, "no_session")])
def test_trae_claim_codes(code, result):
    fake = Fake({TRAE_STATUS: [(200, UNCHECKED)], TRAE_CLAIM: [(200, {"code": code})],
                 TRAE_ENTITLE: [(200, ENTITLE)]})
    res = trae_adapter(fake).checkin()
    assert res.result == result
    assert res.session_valid is (result != "no_session")


def test_trae_sibling_device_id_derives_and_skips_taken():
    """一个真机码一天只能签一个账号：被占用时给别的账号同源衍生（前缀不动、末 4 位递增）。"""
    base = "3357223577787019"
    assert trae.sibling_device_id(base) == "3357223577787020"
    # 已占用的 020 跳过，接着往后找
    assert trae.sibling_device_id(base, ["3357223577787020"]) == "3357223577787021"
    # 末 4 位回绕仍保持 12~20 位纯数字形态
    assert trae.sibling_device_id("3357223577789999") == "3357223577780000"
    # 非官方形态（hex / 太短 / 非数字）不衍生，交给登录流程照常报格式错误
    assert trae.sibling_device_id("1942097ad2664caeb07cd7a4a6446a57") == ""
    assert trae.sibling_device_id("abc") == ""


def test_trae_new_device_keypair_is_p256_pem():
    """衍生设备号在本机客户端里没有密钥：随账号生成一套 ECDSA P-256 密钥对用于 v3 DeviceProof。"""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    keys = trae.new_device_keypair()
    priv = serialization.load_pem_private_key(keys["device_private_key"].encode("ascii"), password=None)
    pub = serialization.load_pem_public_key(keys["device_public_key"].encode("ascii"))
    assert isinstance(priv, ec.EllipticCurvePrivateKey) and priv.curve.name == "secp256r1"
    assert pub.public_numbers() == priv.public_key().public_numbers()


def test_trae_does_not_claim_when_already_checked_in():
    fake = Fake({TRAE_STATUS: [(200, CHECKED)], TRAE_ENTITLE: [(200, ENTITLE)]})
    res = trae_adapter(fake).checkin()
    assert res.result == "already" and TRAE_CLAIM[1] not in fake.paths()


def test_trae_inactive_when_checkin_not_enabled():
    fake = Fake({TRAE_STATUS: [(200, {**UNCHECKED, "enable": False})]})
    assert trae_adapter(fake).checkin().result == "inactive"
    assert fake.paths() == [TRAE_STATUS[1]]


def test_trae_does_not_claim_when_status_unavailable():
    fake = Fake({TRAE_STATUS: [(503, "busy")]})
    res = trae_adapter(fake).checkin()
    assert res.result == "cooldown"
    assert fake.paths() == [TRAE_STATUS[1]]


def test_trae_probe_reports_dead_session():
    fake = Fake({TRAE_STATUS: [(200, {"code": 1001, "message": "unauthorized"})]})
    res = trae_adapter(fake).probe()
    assert res.result == "no_session" and res.session_valid is False and res.code == "1001"


def test_trae_balance_falls_back_to_entitlement_packs():
    body = {"data": {"user_entitlement_pack_list": [
        {"entitlement_base_info": {"quota": {"credits_limit": 500}}, "usage": {"credits_amount": 100}},
        {"entitlement_base_info": {"quota": {"credits_limit": 300}}, "usage": {"credits_amount": 300}}]}}
    fake = Fake({TRAE_ENTITLE: [(200, body)]})
    assert trae_adapter(fake).balance().points_after == 400


def test_trae_international_edition_has_no_checkin():
    fake = Fake({})
    assert trae_adapter(fake, edition="intl").checkin().result == "inactive"
    assert fake.requests == []


def test_trae_international_edition_does_not_call_cn_balance_or_probe():
    """#31 的 404：国际版 host 是 *.trae.ai，拿国内站的余额路径去请求就是 404。国际版不发请求，明确说不支持。"""
    fake = Fake({})
    adapter = trae_adapter(fake, edition="intl", host="https://growsg-normal.trae.ai")
    bal = adapter.balance()
    assert (bal.result, bal.code) == ("unsupported", "intl") and "国际版" in bal.message
    probe = adapter.probe()
    assert (probe.result, probe.code) == ("unsupported", "intl") and "国际版" in probe.message
    assert fake.requests == []


def test_trae_4014_syncs_current_client_account_and_checkins(monkeypatch):
    """令牌被服务端判未认证（4014）时，先用本机 Trae 客户端同账号（uid 一致）的令牌同步，再正常签到。"""
    stale = jwt(data={"id": "u1"}, exp=int(time.time()) + 3600)
    fresh = jwt(data={"id": "u1"}, exp=int(time.time()) + 7200)
    monkeypatch.setattr(local, "trae_storage_files", lambda: ["storage.json"])
    monkeypatch.setattr(local, "read_trae", lambda path: {"token": fresh, "device_id": "9999999999999999",
                                                          "edition": "cn", "refresh_token": "rfresh",
                                                          "host": "https://api.trae.cn"})
    fake = Fake({TRAE_STATUS: [(200, {"code": 4014, "enable": False, "checked_in": False}),
                               (200, UNCHECKED), (200, CHECKED)],
                 TRAE_CLAIM: [(200, {"code": 0, "data": {"points": 50}})],
                 TRAE_ENTITLE: [(200, ENTITLE)]})
    adapter = trae_adapter(fake, token=stale, uid="u1", refresh_token="")
    res = adapter.checkin()
    assert res.result == "ok" and res.gained_points == 50
    assert adapter.credential_update["token"] == fresh
    assert adapter.credential_update["device_id"] == "9999999999999999"
    assert fake.headers(1)["authorization"] == f"Cloud-IDE-JWT {fresh}"
    assert fake.headers(1)["x-device-id"] == "9999999999999999"


def test_trae_4014_with_other_account_in_client_is_no_session(monkeypatch):
    """客户端当前登录的是另一个账号（uid 不一致）时不能顶替；4014 要如实报登录失效，不再说成未开放签到。"""
    stale = jwt(data={"id": "u1"}, exp=int(time.time()) + 3600)
    other = jwt(data={"id": "u2"}, exp=int(time.time()) + 7200)
    monkeypatch.setattr(local, "trae_storage_files", lambda: ["storage.json"])
    monkeypatch.setattr(local, "read_trae", lambda path: {"token": other, "edition": "cn"})
    fake = Fake({TRAE_STATUS: [(200, {"code": 4014, "enable": False, "checked_in": False})]})
    adapter = trae_adapter(fake, token=stale, uid="u1", refresh_token="")
    res = adapter.checkin()
    assert (res.result, res.session_valid, res.code) == ("no_session", False, "4014")
    assert adapter.token == stale and "未开放" not in res.message


def _ec_keypair():
    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
    public = key.public_key().public_bytes(serialization.Encoding.PEM,
                                           serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    return private, public


def test_trae_4014_refreshes_with_device_proof_and_claims_50(monkeypatch):
    """4014 是鉴权失败：用设备私钥签 DeviceProof 走 v3 ExchangeToken 续期，回查确认后记 ok +50。"""
    private, public = _ec_keypair()
    monkeypatch.setattr(local, "trae_storage_files", lambda: [])
    monkeypatch.setattr(local, "trae_device_keys", lambda did: {})
    stale = jwt(data={"id": "u1"}, exp=int(time.time()) + 3600)
    fake = Fake({TRAE_STATUS: [(200, {"code": 4014, "enable": False, "checked_in": False}),
                               (200, {**UNCHECKED, "credits": 0}), (200, CHECKED)],
                 TRAE_EXCHANGE_PROOF: [(200, {"Result": {"Token": "at-new", "RefreshToken": "rt-new"}})],
                 TRAE_CLAIM: [(200, {"code": 0, "credits": 50})],
                 TRAE_ENTITLE: [(200, ENTITLE)]})
    adapter = trae_adapter(fake, token=stale, uid="u1", refresh_token="rt-old",
                           device_id="1234567890123456", device_private_key=private,
                           device_public_key=public, machine_id="m1")
    res = adapter.checkin()
    assert (res.result, res.gained_points, res.code) == ("ok", 50, "0")
    assert res.detail["today_credits"] == 50
    assert res.detail["credential_update"]["token"] == "at-new"
    assert res.detail["credential_update"]["refresh_token"] == "rt-new"
    assert fake.requests[1][1] == "api.trae.cn" and fake.requests[1][2] == TRAE_EXCHANGE_PROOF[1]
    body = json.loads(fake.requests[1][4])
    assert body["ClientID"] == "ono9krqynydwx5"
    assert body["DeviceInfo"]["DeviceID"] == "1234567890123456"
    assert body["DeviceInfo"]["MachineID"] == "m1"
    assert body["DeviceInfo"]["PlatformCode"] == "IDE_PC"
    proof = body["DeviceProof"]
    canonical = "\n".join(["POST", TRAE_EXCHANGE_PROOF[1], body["ClientID"], "rt-old",
                            str(proof["Timestamp"]), proof["Nonce"]])
    serialization.load_pem_public_key(public.encode()).verify(
        base64.b64decode(proof["Signature"]), canonical.encode(), ec.ECDSA(hashes.SHA256()))
    assert fake.headers(1)["x-cloudide-token"] == ""
    assert fake.headers(2)["authorization"] == "Cloud-IDE-JWT at-new"


def test_trae_refresh_falls_back_to_local_device_keys(monkeypatch):
    """旧凭据里没带设备私钥时，按 device_id 从本机 Trae 客户端 storage.json 找密钥来签。"""
    private, public = _ec_keypair()
    monkeypatch.setattr(local, "trae_storage_files", lambda: [])
    monkeypatch.setattr(local, "trae_device_keys",
                        lambda did: {"device_id": did, "device_private_key": private,
                                     "device_public_key": public, "machine_id": "m-local"}
                        if did == "1234567890123456" else {})
    stale = jwt(data={"id": "u1"}, exp=int(time.time()) + 3600)
    fake = Fake({TRAE_STATUS: [(200, {"code": 4014, "enable": False, "checked_in": False}),
                               (200, CHECKED)],
                 TRAE_EXCHANGE_PROOF: [(200, {"Result": {"Token": "at-local", "RefreshToken": "rt-local"}})],
                 TRAE_ENTITLE: [(200, ENTITLE)]})
    adapter = trae_adapter(fake, token=stale, uid="u1", refresh_token="rt-old")
    res = adapter.checkin()
    assert res.result == "already"
    upd = adapter.credential_update
    assert (upd["token"], upd["refresh_token"], upd["device_private_key"], upd["machine_id"]) == \
        ("at-local", "rt-local", private.strip(), "m-local")
    assert json.loads(fake.requests[1][4])["DeviceInfo"]["MachineID"] == "m-local"


def test_trae_refresh_rejected_20101_is_no_session(monkeypatch):
    """refreshToken 也失效（20101）时如实报登录失效，不能再说成未开放签到。"""
    private, public = _ec_keypair()
    monkeypatch.setattr(local, "trae_storage_files", lambda: [])
    branch = {"ResponseMetadata": {"Error": {"Code": "20101",
                                             "Message": "Token 无效：refresh token is invalid."}}}
    fake = Fake({TRAE_STATUS: [(200, {"code": 4014, "enable": False, "checked_in": False})],
                 TRAE_EXCHANGE_PROOF: [(401, branch)],
                 TRAE_EXCHANGE_LEGACY: [(401, branch)]})
    stale = jwt(data={"id": "u1"}, exp=int(time.time()) + 3600)
    adapter = trae_adapter(fake, token=stale, uid="u1", refresh_token="rt-dead",
                           device_id="1234567890123456", device_private_key=private,
                           device_public_key=public, machine_id="m1")
    res = adapter.checkin()
    assert (res.result, res.session_valid, res.code) == ("no_session", False, "4014")
    assert "自动续期被拒绝" in res.message and "未开放" not in res.message
    assert fake.paths()[:3] == [TRAE_STATUS[1], TRAE_EXCHANGE_PROOF[1], TRAE_EXCHANGE_LEGACY[1]]


def test_trae_probe_business_error_is_not_reported_ok():
    fake = Fake({TRAE_STATUS: [(200, {"code": 5001, "checked_in": False, "enable": False, "message": "busy"})]})
    res = trae_adapter(fake).probe()
    assert (res.result, res.code) == ("failed", "5001")


def test_trae_other_error_code_with_enable_false_is_failed_not_inactive():
    fake = Fake({TRAE_STATUS: [(200, {"code": 5001, "enable": False, "checked_in": False, "message": "busy"})]})
    res = trae_adapter(fake).checkin()
    assert (res.result, res.code) == ("failed", "5001")
    assert fake.paths() == [TRAE_STATUS[1]]


def test_network_failure_is_retryable():
    fake = Fake({TRAE_STATUS: [(0, httpx.ConnectError("boom"))]})
    res = trae_adapter(fake).checkin()
    assert (res.result, res.code, res.retry_after) == ("cooldown", "network", 300)


def test_missing_credential_is_a_configuration_problem():
    res = get_adapter("trae", credential='{"device_id": "1"}').checkin()
    assert (res.result, res.code) == ("failed", "no_credential")
    assert get_adapter("trae", credential="not json").checkin().code == "no_credential"


# ---------------------------------------------------------------- WorkBuddy
WB_STATUS = ("POST", "/v2/billing/meter/checkin-activity-status")
WB_STATUS_FALLBACK = ("POST", "/v2/billing/meter/checkin-status")
WB_CLAIM = ("POST", "/v2/billing/meter/daily-checkin")
WB_RESOURCE = ("POST", "/billing/meter/get-user-resource-summary")
WB_REFRESH = ("POST", "/v2/plugin/auth/token/refresh")
WB_CRED = {"accessToken": jwt(exp=int(NOW) + 10 * 86400), "refreshToken": "r1", "uid": "u1", "domain": "codebuddy.cn",
           "session_owner": "aiControl"}
WB_OPEN = {"code": 0, "data": {"active": True, "today_checked_in": False, "daily_credit": 100, "streak_days": 3}}
WB_DONE = {"code": 0, "data": {"active": True, "today_checked_in": True, "daily_credit": 100,
                               "today_credit": 100, "streak_days": 3}}
WB_TOTAL = {"code": 0, "data": {"TotalCredits": 1234}}
WB_REFRESHED = {"accessToken": "new-access", "refreshToken": "new-refresh", "expiresIn": 3600, "domain": "codebuddy.cn"}


def wb_adapter(fake, **cred):
    return get_adapter("workbuddy", credential=json.dumps({**WB_CRED, **cred}), transport=fake)


def test_workbuddy_checkin_success_and_balance():
    fake = Fake({WB_STATUS: [(200, WB_OPEN), (200, WB_DONE)], WB_CLAIM: [(200, {"code": 0})],
                 WB_RESOURCE: [(200, WB_TOTAL)]})
    res = wb_adapter(fake).checkin()
    assert (res.result, res.gained_points, res.streak_days, res.points_after) == ("ok", 100, 3, 1234)
    assert fake.requests[0][1] == "copilot.tencent.com"
    assert fake.paths() == [WB_STATUS[1], WB_CLAIM[1], WB_STATUS[1], WB_RESOURCE[1]]
    assert fake.headers()["authorization"] == f"Bearer {WB_CRED['accessToken']}"
    assert fake.headers()["x-user-id"] == "u1"


def test_workbuddy_skips_claim_when_already_checked_in():
    fake = Fake({WB_STATUS: [(200, WB_DONE)], WB_RESOURCE: [(200, WB_TOTAL)]})
    res = wb_adapter(fake).checkin()
    assert res.result == "already" and WB_CLAIM[1] not in fake.paths()


def test_workbuddy_treats_already_message_as_already():
    fake = Fake({WB_STATUS: [(200, WB_OPEN)], WB_CLAIM: [(400, {"code": 40001, "msg": "今日已签到"})],
                 WB_RESOURCE: [(200, WB_TOTAL)]})
    assert wb_adapter(fake).checkin().result == "already"


def test_workbuddy_claim_in_flight_is_retried_later():
    fake = Fake({WB_STATUS: [(200, WB_OPEN)], WB_CLAIM: [(429, {"code": 10001, "msg": "请求处理中"})]})
    res = wb_adapter(fake).checkin()
    assert (res.result, res.retry_after) == ("cooldown", 60)


def test_workbuddy_inactive_when_activity_closed():
    fake = Fake({WB_STATUS: [(200, {"code": 0, "data": {"active": False, "today_checked_in": False}})]})
    assert wb_adapter(fake).checkin().result == "inactive"


def test_workbuddy_refreshes_only_through_the_single_refresh_entry():
    """白名单 + 刷新唯一入口：动作（probe / checkin）遇 401 不自动续期，显式 refresh() 才换新令牌。"""
    fake = Fake({WB_STATUS: [(401, {"code": 401}), (200, WB_OPEN), (200, WB_DONE)], WB_CLAIM: [(200, {"code": 0})],
                 WB_RESOURCE: [(200, WB_TOTAL)], WB_REFRESH: [(200, WB_REFRESHED)]})
    adapter = wb_adapter(fake)
    res = adapter.checkin()
    assert res.result == "no_session" and WB_REFRESH[1] not in fake.paths()
    manual = adapter.refresh()
    assert manual.result == "ok"
    assert manual.detail["credential_update"]["accessToken"] == "new-access"
    assert manual.detail["credential_update"]["refreshToken"] == "new-refresh"
    assert fake.headers(1)["x-refresh-token"] == "r1"


def test_workbuddy_renews_token_before_it_expires():
    expired = jwt(exp=int(NOW) - 60)
    fake = Fake({WB_STATUS: [(200, {"code": 0, "data": {"active": False, "today_checked_in": False}})],
                 WB_REFRESH: [(200, WB_REFRESHED)]})
    adapter = wb_adapter(fake, accessToken=expired)
    res = adapter.checkin()
    assert res.result == "inactive" and fake.paths() == [WB_STATUS[1]]
    assert WB_REFRESH[1] not in fake.paths()


def test_workbuddy_dead_session_is_not_retried():
    fake = Fake({WB_STATUS: [(401, {"code": 12153, "msg": "Offline user session not found"})]})
    res = wb_adapter(fake).checkin()
    assert (res.result, res.code, res.session_valid) == ("no_session", "12153", False)
    assert WB_REFRESH[1] not in fake.paths()


def test_workbuddy_falls_back_to_second_status_endpoint():
    fake = Fake({WB_STATUS: [(404, "not found")], WB_STATUS_FALLBACK: [(200, {"active": True, "todayCheckedIn": False})]})
    res = wb_adapter(fake).probe()
    assert res.result == "ok" and res.detail["today_checked_in"] is False


def test_workbuddy_international_edition_checkin_and_balance():
    """国际版同一组接口也有每日签到活动（2026-12-17 真实账号实测），活动开关以状态接口 active 为准。"""
    fake = Fake({WB_STATUS: [(200, WB_OPEN), (200, WB_DONE)], WB_CLAIM: [(200, {"code": 0})],
                 WB_RESOURCE: [(200, WB_TOTAL)]})
    adapter = wb_adapter(fake, domain="workbuddy.ai")
    res = adapter.checkin()
    assert (res.result, res.points_after) == ("ok", 1234)
    assert fake.requests[0][1] == "www.workbuddy.ai"
    assert WB_CLAIM[1] in fake.paths()


def test_workbuddy_international_edition_accepts_numeric_string_credits():
    """国际版的 TotalCredits 是数字字符串（"364.1200001"），余额与奖励仍按数值解析。"""
    fake = Fake({WB_RESOURCE: [(200, {"code": 0, "data": {"TotalCredits": "364.1200001"}})]})
    adapter = wb_adapter(fake, domain="workbuddy.ai")
    res = adapter.balance()
    assert (res.result, res.points_after) == ("ok", 364)


WB_PACKAGES = {"code": 0, "data": {"TotalCredits": "514.1100001", "IsPaidUser": False, "Packages": [
    {"PackageCode": "TCACA_code_007_x", "CycleTotalCapacity": 415, "CycleRemainCapacity": 314.1200001,
     "CycleUsedCapacity": 100.8799999, "CycleFrozenCapacity": 0, "CapacityUnit": "credit", "TotalCount": 14},
    {"PackageCode": "TCACA_code_035_y", "CycleTotalCapacity": 100, "CycleRemainCapacity": 0,
     "CycleUsedCapacity": 100, "CycleFrozenCapacity": 0, "CapacityUnit": "credits", "TotalCount": 1},
    {"PackageCode": "TCACA_code_053_z", "CycleTotalCapacity": 200, "CycleRemainCapacity": 199.99,
     "CycleUsedCapacity": 0.01, "CycleFrozenCapacity": 0, "CapacityUnit": "credits", "TotalCount": 6},
]}}


def test_workbuddy_points_detail_exposes_packages_from_resource_summary():
    """F31 补：resource-summary 的 data.Packages 归一化成统一积分包形状，走既有积分中心渲染。"""
    fake = Fake({WB_RESOURCE: [(200, WB_PACKAGES)]})
    detail = wb_adapter(fake).points_detail(days=7)
    assert detail["ok"] is True and detail["supported"] is True
    assert detail["balance"] == {"points": 514, "points_exact": 514, "total": 715.0, "used": 200.89,
                                 "is_subscribed": False}
    assert detail["packages_supported"] is True and detail["active_package_count"] == 2
    pk = detail["packages"]
    assert [p["left"] for p in pk] == [314.12, 199.99, 0.0]          # 按余量从多到少
    assert (pk[0]["total"], pk[0]["used"], pk[0]["frozen"]) == (415.0, 100.88, 0.0)
    assert pk[0]["product"] == "TCACA_code_007_x" and pk[0]["unit"] == "credit"
    assert pk[0]["expire_at"] == "" and pk[0]["package_type"] == ""   # 平台没给到期日 / 类型，不编
    assert (pk[0]["status"], pk[2]["status"]) == ("active", "exhausted")
    assert detail["records_supported"] is False and detail["expiries"] == []
    assert fake.paths() == [WB_RESOURCE[1]]


def test_workbuddy_balance_without_packages_keeps_old_detail():
    """没 Packages 的老响应（或平台没给）不影响余额；积分包字段仍是空的、packages_supported 为 False。"""
    fake = Fake({WB_RESOURCE: [(200, WB_TOTAL)]})
    res = wb_adapter(fake).balance()
    assert (res.result, res.points_after) == ("ok", 1234)
    assert "packages" not in res.detail and res.detail["points"] == 1234
    detail = wb_adapter(Fake({WB_RESOURCE: [(200, WB_TOTAL)]})).points_detail()
    assert detail["ok"] is True and detail["packages"] == [] and detail["packages_supported"] is False


"""F31 三腿：resource-summary 的 CreditGroups 按 Kind 归类成今日 / 长期 / 赠送包，逐包明细照旧。"""
WB_GROUPS = {"code": 0, "data": {"TotalCredits": "900", "IsPaidUser": True, "SubscriptionPackageName": "标准版",
    "CreditGroups": [
        {"Kind": "plan_base", "Name": "套餐基础积分", "CycleTotalCapacity": 4000,
         "CycleRemainCapacity": 3000, "CycleUsedCapacity": 1000},
        {"Kind": "plan_bonus", "Name": "套餐赠送积分", "CycleTotalCapacity": 2000,
         "CycleRemainCapacity": 1500, "CycleUsedCapacity": 500},
        {"Kind": "addon", "Name": "购买积分", "CycleTotalCapacity": 500,
         "CycleRemainCapacity": 300, "CycleUsedCapacity": 200},
        {"Kind": "benefit", "Name": "平台奖励积分", "CycleTotalCapacity": 800,
         "CycleRemainCapacity": 600, "CycleUsedCapacity": 200},
    ],
    "Packages": [
        {"PackageCode": "TCACA_code_007_x", "CycleTotalCapacity": 100, "CycleRemainCapacity": 80,
         "CycleUsedCapacity": 20, "CycleFrozenCapacity": 0, "CapacityUnit": "credits", "TotalCount": 1}]}}


def test_workbuddy_points_detail_groups_credit_legs_and_keeps_packages():
    fake = Fake({WB_RESOURCE: [(200, WB_GROUPS)]})
    detail = wb_adapter(fake).points_detail(days=7)
    assert detail["ok"] is True and detail["credit_legs"] == [
        {"key": "today", "name": "今日", "kinds": ["benefit"], "total": 800.0, "left": 600.0, "used": 200.0},
        {"key": "longterm", "name": "长期", "kinds": ["plan_base"], "total": 4000.0, "left": 3000.0, "used": 1000.0},
        {"key": "gift", "name": "赠送包", "kinds": ["plan_bonus", "addon"],
         "total": 2500.0, "left": 1800.0, "used": 700.0},
    ]
    # 逐包明细仍然可用（两条腿互不替代）
    assert detail["packages_supported"] is True and detail["active_package_count"] == 1
    assert detail["packages"][0]["product"] == "TCACA_code_007_x" and detail["packages"][0]["left"] == 80.0
    assert detail["balance"]["points"] == 900 and fake.paths() == [WB_RESOURCE[1]]


def test_workbuddy_credit_legs_unknown_kind_and_missing_leg_stay_unknown():
    body = {"code": 0, "data": {"TotalCredits": 100, "CreditGroups": [
        {"Kind": "benefit", "CycleTotalCapacity": 100, "CycleRemainCapacity": 40, "CycleUsedCapacity": 60},
        {"Kind": "future_kind", "CycleTotalCapacity": 999, "CycleRemainCapacity": 999, "CycleUsedCapacity": 0},
    ]}}
    detail = wb_adapter(Fake({WB_RESOURCE: [(200, body)]})).points_detail()
    legs = {g["key"]: g for g in detail["credit_legs"]}
    assert (legs["today"]["total"], legs["today"]["left"], legs["today"]["used"]) == (100.0, 40.0, 60.0)
    # 平台没返回的腿是未知（None），不填 0；无法识别的 Kind 不硬塞进三腿
    for key in ("longterm", "gift"):
        assert legs[key]["total"] is None and legs[key]["left"] is None and legs[key]["used"] is None
    no_groups = wb_adapter(Fake({WB_RESOURCE: [(200, WB_TOTAL)]})).points_detail()
    assert no_groups["credit_legs"] == []


def test_workbuddy_accepts_nested_credential_shape():
    nested = {"auth": {"accessToken": WB_CRED["accessToken"], "refreshToken": "r2", "domain": "codebuddy.cn"},
              "account": {"uid": "u9", "enterpriseId": "e1"}}
    fake = Fake({WB_STATUS: [(200, WB_OPEN), (200, WB_DONE)], WB_CLAIM: [(200, {"code": 0})],
                 WB_RESOURCE: [(200, WB_TOTAL)]})
    assert get_adapter("workbuddy", credential=json.dumps(nested), transport=fake).checkin().result == "ok"
    assert fake.headers()["x-enterprise-id"] == "e1" and fake.headers()["x-tenant-id"] == "e1"


def _wb_client_fixture(tmp_path, monkeypatch, **overrides):
    path = tmp_path / "workbuddy-desktop.info"
    path.write_text("{}", encoding="utf-8")
    fresh = {"accessToken": jwt(exp=int(NOW) + 11 * 86400), "refreshToken": "r2", "uid": "u1",
             "edition": "cn", "domain": "www.workbuddy.cn",
             "expiresAt": int((NOW + 11 * 86400) * 1000)}
    fresh.update(overrides)
    monkeypatch.setattr(local, "workbuddy_auth_files", lambda: [path])
    monkeypatch.setattr(local, "read_workbuddy", lambda p, secret=None: dict(fresh))
    return path, fresh


def test_workbuddy_borrows_client_token_on_401_without_persisting(tmp_path, monkeypatch):
    """客户端自己续期轮换后账号库旧令牌 401：借客户端当前 accessToken 重试一次，但**不**接管它的 refreshToken、
    也不回写 credential_update（独立会话：两边共用同一条一次性 refreshToken 会互相吊销）。"""
    path, fresh = _wb_client_fixture(tmp_path, monkeypatch)
    old = jwt(exp=int(NOW) + 10 * 86400)
    fake = Fake({WB_STATUS: [(401, {"code": 401}), (200, WB_OPEN), (200, WB_DONE)],
                 WB_CLAIM: [(200, {"code": 0})], WB_RESOURCE: [(200, WB_TOTAL)]})
    adapter = wb_adapter(fake, accessToken=old, expiresAt=int((NOW + 10 * 86400) * 1000), authFile=str(path))
    res = adapter.checkin()
    assert res.result == "ok"
    assert not res.detail.get("credential_update")          # 不写回账号库
    assert adapter.refresh_token != "r2"                   # 不接管客户端的 refreshToken
    assert fake.paths()[:2] == [WB_STATUS[1], WB_STATUS[1]]
    assert WB_REFRESH[1] not in fake.paths()
    assert fake.headers(1)["authorization"] == "Bearer " + fresh["accessToken"]


def test_workbuddy_client_sync_ignores_other_account_or_older_token(tmp_path, monkeypatch):
    old_token = jwt(exp=int(NOW) + 10 * 86400)
    cred = {**WB_CRED, "accessToken": old_token, "expiresAt": int((NOW + 10 * 86400) * 1000),
            "authFile": str(tmp_path / "workbuddy-desktop.info")}
    path, _ = _wb_client_fixture(tmp_path, monkeypatch, uid="someone-else")
    adapter = get_adapter("workbuddy", credential=json.dumps(cred), transport=Fake({}))
    adapter.prepare()
    assert adapter._sync_from_client() is False
    _wb_client_fixture(tmp_path, monkeypatch, expiresAt=int((NOW + 9 * 86400) * 1000))
    adapter = get_adapter("workbuddy", credential=json.dumps(cred), transport=Fake({}))
    adapter.prepare()
    assert adapter._sync_from_client() is False


def test_workbuddy_without_client_pointer_never_reads_local_files(monkeypatch):
    """aiControl 自己的凭据（白名单）没有 authFile 指针：不读本机客户端文件，刷新只走唯一入口。"""
    def boom(*a, **k):
        raise AssertionError("不该读本机客户端文件")
    monkeypatch.setattr(local, "read_workbuddy", boom)
    monkeypatch.setattr(local, "workbuddy_auth_files", boom)
    fake = Fake({WB_STATUS: [(401, {"code": 401}), (401, {"code": 401})],
                 WB_CLAIM: [(200, {"code": 0})], WB_RESOURCE: [(200, WB_TOTAL)],
                 WB_REFRESH: [(200, WB_REFRESHED)]})
    adapter = wb_adapter(fake)
    res = adapter.checkin()
    assert res.result == "no_session" and WB_REFRESH[1] not in fake.paths()
    assert adapter.refresh().result == "ok" and WB_REFRESH[1] in fake.paths()


# ---------------------------------------------------------------- Qoder
QD_CAMPAIGNS = ("GET", "/sash/api/v1/me/campaigns")
QD_CLAIM = ("POST", "/sash/api/v1/me/campaigns/c-1/claim")
QD_PLAN = ("GET", "/api/v2/user/plan")
QD_PLAN_PAID = {"user_type": "personal_pro", "plan_tier_name": "Pro", "is_paid_plan": True}
QD_PLAN_FREE = {"user_type": "personal_standard", "plan_tier_name": "Free", "is_paid_plan": False}
QD_CRED = {"token": "q1", "edition": "cn", "machine_token": "mt"}
QD_CLAIMED = {"data": {"status": "CLAIMED", "benefit": {"amount": 100}}}


def campaign(status):
    return {"campaignId": "c-1", "campaignKey": "daily", "actionType": "CLAIM_BENEFIT", "claimStatus": status,
            "startAt": int(NOW) - 3600, "endAt": int(NOW) + 20 * 3600, "benefit": {"kind": "CREDITS", "amount": 100}}


def qoder_adapter(fake, **cred):
    # 签到成功 / 已签后会调一次 /sash/api/v2/me/usage 补真实余额；没单独预设的用例给零额度默认回放
    fake.routes.setdefault(("GET", "/sash/api/v2/me/usage"), [(200, QD_USAGE_ZERO)])
    fake.routes.setdefault(QD_PLAN, [(200, QD_PLAN_PAID)])
    return get_adapter("qoder", credential=json.dumps({**QD_CRED, **cred}), transport=fake)


def at(monkeypatch, hour, minute=0):
    monkeypatch.setattr(qoder, "_now_cn", lambda: datetime(2026, 12, 13, hour, minute, tzinfo=qoder.TZ_CN))


def test_qoder_claims_claimable_campaigns():
    fake = Fake({QD_CAMPAIGNS: [(200, {"campaigns": [campaign("CLAIMABLE")]})], QD_CLAIM: [(200, QD_CLAIMED)]})
    res = qoder_adapter(fake).checkin()
    assert (res.result, res.gained_points) == ("ok", 100)
    assert res.detail["campaigns"] == ["daily"]
    assert fake.requests[0][1] == "openapi.qoder.com.cn"
    headers = fake.headers(1)
    assert headers["authorization"] == "Bearer q1" and headers["cosy-clienttype"] == "10"
    assert headers["cosy-machinetoken"] == "mt"


def test_qoder_already_claimed_sends_no_claim():
    fake = Fake({QD_CAMPAIGNS: [(200, {"campaigns": [campaign("CLAIMED")]})]})
    res = qoder_adapter(fake).checkin()
    assert res.result == "already" and fake.paths() == [QD_PLAN[1], QD_CAMPAIGNS[1], "/sash/api/v2/me/usage"]


def test_qoder_checkin_refreshes_balance_after_claim():
    """F31 补：签到成功 / 已签后回填平台真实余额（/sash/api/v2/me/usage），points_after 不再靠本地推算。"""
    fake = Fake({QD_CAMPAIGNS: [(200, {"campaigns": [campaign("CLAIMABLE")]})], QD_CLAIM: [(200, QD_CLAIMED)]})
    fake.routes[("GET", "/sash/api/v2/me/usage")] = [(200, QD_USAGE_INTL)]
    res = qoder_adapter(fake).checkin()
    assert (res.result, res.gained_points, res.points_after) == ("ok", 100, 1185)
    assert fake.paths()[-1] == "/sash/api/v2/me/usage" and res.detail["points"] == 1185


def test_qoder_before_window_is_retried_not_finished(monkeypatch):
    at(monkeypatch, 9, 0)
    fake = Fake({QD_CAMPAIGNS: [(200, {"campaigns": []})]})
    res = qoder_adapter(fake).checkin()
    assert res.result == "cooldown" and 3600 < res.retry_after <= 3900
    # F14：除了"还剩多少秒"，还给出开窗的绝对时间，补跑按它排（进程重启后也不会飘）
    assert res.checkin_after == "2026-12-13T10:05:00"


def test_qoder_campaign_not_delivered_yet_is_retried(monkeypatch):
    at(monkeypatch, 11, 0)
    fake = Fake({QD_CAMPAIGNS: [(200, {"campaigns": []})]})
    res = qoder_adapter(fake).checkin()
    assert (res.result, res.code, res.retry_after) == ("cooldown", "not_delivered", 3600)


def test_qoder_locked_campaign_is_retried_with_reason(monkeypatch):
    at(monkeypatch, 15, 0)
    fake = Fake({QD_CAMPAIGNS: [(200, {"campaigns": [campaign("LOCKED")]})]})
    res = qoder_adapter(fake).checkin()
    assert res.result == "cooldown" and "daily=LOCKED" in res.message


def test_qoder_late_without_campaigns_is_inactive(monkeypatch):
    at(monkeypatch, 23, 30)
    fake = Fake({QD_CAMPAIGNS: [(200, {"campaigns": []})]})
    assert qoder_adapter(fake).checkin().result == "inactive"


@pytest.mark.parametrize("status,result", [(401, "no_session"), (403, "inactive"), (429, "cooldown"), (502, "cooldown")])
def test_qoder_http_status_mapping(status, result):
    fake = Fake({QD_CAMPAIGNS: [(status, {})]})
    assert qoder_adapter(fake).checkin().result == result


def test_qoder_claim_not_confirmed_is_failure():
    fake = Fake({QD_CAMPAIGNS: [(200, {"campaigns": [campaign("CLAIMABLE")]})],
                 QD_CLAIM: [(200, {"data": {"status": "PENDING"}})]})
    res = qoder_adapter(fake).checkin()
    assert res.result == "failed" and res.gained_points == 0


def test_qoder_international_edition_uses_its_own_host(monkeypatch):
    from datetime import datetime
    from app.adapters import qoder as qd
    # 结果依赖"今天 10:05 开窗后 / 23 点收尾前"：固定到开窗前的上午，避免测试在 23 点后跑时从 cooldown 变 inactive
    monkeypatch.setattr(qd, "_now_cn", lambda: datetime(2026, 12, 17, 9, 0, tzinfo=qd.TZ_CN))
    fake = Fake({QD_CAMPAIGNS: [(200, {"campaigns": []})]})
    res = qoder_adapter(fake, edition="intl").checkin()
    assert res.result == "cooldown" and fake.requests[0][1] == "openapi.qoder.sh"


def test_qoder_free_plan_skips_without_any_checkin_request():
    """普通（免费）用户：只看套餐接口就直接跳过，不查活动、不发领取，不算失败。"""
    fake = Fake({QD_PLAN: [(200, QD_PLAN_FREE)]})
    res = qoder_adapter(fake).checkin()
    assert (res.result, res.code, res.writes) == ("skipped", "free_plan", 0)
    assert fake.paths() == [QD_PLAN[1]]
    assert "跳过" in res.message and "Free" in res.message
    probe_fake = Fake({QD_PLAN: [(200, QD_PLAN_FREE)]})
    probe = qoder_adapter(probe_fake).probe()
    assert probe.result == "ok" and probe.detail.get("checkin_eligible") is False
    assert probe_fake.paths() == [QD_PLAN[1]]


def test_qoder_paid_plan_still_checks_campaigns():
    fake = Fake({QD_CAMPAIGNS: [(200, {"campaigns": [campaign("CLAIMABLE")]})], QD_CLAIM: [(200, QD_CLAIMED)]})
    res = qoder_adapter(fake).checkin()
    assert res.result == "ok" and fake.paths()[:2] == [QD_PLAN[1], QD_CAMPAIGNS[1]]


@pytest.mark.parametrize("payload,expected", [
    (QD_PLAN_FREE, True),
    (QD_PLAN_PAID, False),
    ({"plan_tier_name": "Free"}, True),
    ({"user_type": "personal_standard"}, True),
    ({"user_type": "personal_standard", "is_paid_plan": True}, False),   # is_paid_plan 优先于类型名
    ({"plan_tier_name": "Pro"}, False),
    ({"is_paid_plan": False}, None),                                        # 只有付费标记否定，看不出套餐
    ({}, None),
    ([], None),
    ("Free", None),
])
def test_qoder_plan_is_free_judgment(payload, expected):
    """只有明确免费才跳过；付费 / 判断不了都不拦（返回 False / None）。"""
    assert qoder.plan_is_free(payload) is expected


def test_qoder_plan_401_refreshes_token_once_and_continues(monkeypatch):
    at(monkeypatch, 12, 0)
    fresh = jwt(exp=int(NOW) + 3600)
    fake = Fake({
        QD_PLAN: [(401, {}), (200, QD_PLAN_PAID)],
        ("POST", qoder.REFRESH_PATH): [(200, {"token": fresh, "refreshToken": "r2"})],
        QD_CAMPAIGNS: [(200, {"campaigns": [campaign("CLAIMABLE")]})],
        QD_CLAIM: [(200, QD_CLAIMED)],
    })
    adapter = qoder_adapter(fake, token=jwt(exp=int(NOW) + 3600), refresh_token="r1")
    res = adapter.checkin()
    assert res.result == "ok"
    assert fake.paths()[:4] == [QD_PLAN[1], qoder.REFRESH_PATH, QD_PLAN[1], QD_CAMPAIGNS[1]]
    assert adapter.credential_update["token"] == fresh


def test_qoder_plan_401_without_refresh_is_no_session_and_sends_nothing_else():
    fake = Fake({QD_PLAN: [(401, {})]})
    res = qoder_adapter(fake).checkin()
    assert (res.result, res.code, res.session_valid) == ("no_session", "401", False)
    assert fake.paths() == [QD_PLAN[1]]


def test_qoder_plan_403_is_explicit_no_session_not_silent_skip():
    fake = Fake({QD_PLAN: [(403, {})]})
    res = qoder_adapter(fake).checkin()
    assert (res.result, res.code) == ("no_session", "403")
    assert "套餐接口" in res.message
    assert fake.paths() == [QD_PLAN[1]]


@pytest.mark.parametrize("status,retry_after", [(429, 60), (502, 300)])
def test_qoder_plan_rate_limited_or_5xx_cools_down_without_campaign_request(status, retry_after):
    fake = Fake({QD_PLAN: [(status, {})]})
    res = qoder_adapter(fake).checkin()
    assert (res.result, res.code, res.retry_after) == ("cooldown", str(status), retry_after)
    assert fake.paths() == [QD_PLAN[1]]


@pytest.mark.parametrize("plan_reply", [(404, {}), (200, ["Free"]), (200, "not-json"), (200, {})])
def test_qoder_plan_unknown_shape_falls_back_to_campaigns(monkeypatch, plan_reply):
    """套餐接口变形 / 旧版没有该接口：判断不了就不拦截，照常查活动（避免把付费账号误跳过）。"""
    at(monkeypatch, 12, 0)
    fake = Fake({QD_PLAN: [plan_reply], QD_CAMPAIGNS: [(200, {"campaigns": [campaign("CLAIMABLE")]})],
                 QD_CLAIM: [(200, QD_CLAIMED)]})
    res = qoder_adapter(fake).checkin()
    assert res.result == "ok" and fake.paths()[:2] == [QD_PLAN[1], QD_CAMPAIGNS[1]]
    assert "skipped" not in (res.result, res.code)


def test_qoder_dry_run_never_claims():
    fake = Fake({QD_CAMPAIGNS: [(200, {"campaigns": [campaign("CLAIMABLE")]})]})
    fake.routes.setdefault(QD_PLAN, [(200, QD_PLAN_PAID)])
    res = get_adapter("qoder", credential=json.dumps(QD_CRED), dry_run=True, transport=fake).checkin()
    assert res.result == "dry_run" and fake.paths() == [QD_PLAN[1], QD_CAMPAIGNS[1]]


QD_USAGE = ("GET", "/sash/api/v2/me/usage")
QD_USAGE_INTL = {"displayMode": "qoder", "qoderUsage": {
    "userType": "personal_standard", "usageType": "credits", "totalUsagePercentage": 0.01,
    "isQuotaExceeded": False, "expiresAt": 253402214400000, "refreshAt": 253402214400000,
    "userQuota": {"total": 0, "used": 0, "remaining": 0, "percentage": 0, "unit": "credits"},
    "addOnQuota": {"total": 1200, "used": 15, "remaining": 1185, "percentage": 0.01, "unit": "credits"}}}
QD_USAGE_ZERO = {"displayMode": "qoder", "qoderUsage": {
    "userType": "personal_standard", "usageType": "credits", "isQuotaExceeded": True,
    "userQuota": {"total": 0, "used": 0, "remaining": 0, "percentage": 0, "unit": "credits"}}}


def test_qoder_points_detail_exposes_quota_packages_from_usage():
    """F31 补：/sash/api/v2/me/usage 的 userQuota / addOnQuota → 余额与积分包（2026-12-20 真实返回形状）。"""
    fake = Fake({QD_USAGE: [(200, QD_USAGE_INTL)]})
    detail = qoder_adapter(fake).points_detail(days=7)
    assert detail["ok"] is True and detail["supported"] is True
    assert detail["balance"]["points"] == 1185
    assert (detail["balance"]["total"], detail["balance"]["used"]) == (1200, 15)
    assert detail["packages_supported"] is True and detail["active_package_count"] == 1
    pkg = detail["packages"][0]
    assert (pkg["package_type"], pkg["total"], pkg["used"], pkg["left"]) == ("addon_quota", 1200.0, 15.0, 1185.0)
    assert pkg["status"] == "active" and pkg["expire_at"] == "" and pkg["unit"] == "credits"
    assert detail["records_supported"] is False
    assert fake.paths() == [QD_USAGE[1]] and fake.requests[0][1] == "openapi.qoder.com.cn"


def test_qoder_balance_zero_quota_is_ok_without_packages():
    """国内版实测形状：userQuota 全 0（isQuotaExceeded=True）→ 余额 0、没有积分包，不是失败。"""
    res = qoder_adapter(Fake({QD_USAGE: [(200, QD_USAGE_ZERO)]})).balance()
    assert (res.result, res.points_after) == ("ok", 0)
    assert "packages" not in res.detail
    detail = qoder_adapter(Fake({QD_USAGE: [(200, QD_USAGE_ZERO)]})).points_detail()
    assert detail["ok"] is True and detail["packages"] == [] and detail["packages_supported"] is False


def test_qoder_balance_auth_and_bad_reply():
    assert qoder_adapter(Fake({QD_USAGE: [(401, {})]})).balance().result == "no_session"
    assert qoder_adapter(Fake({QD_USAGE: [(429, {})]})).balance().result == "cooldown"
    res = qoder_adapter(Fake({QD_USAGE: [(200, {"displayMode": "qoder"})]})).balance()
    assert res.result == "failed" and "余额查询失败" in res.message


def test_qoder_campaigns_lists_schedule_with_dates_and_status():
    """F06：活动档期——这次拿到的所有活动（含非 CLAIM_BENEFIT 的）的起止日期 / 状态 / 奖励 / 是否在档期。"""
    from datetime import datetime, timedelta, timezone
    tz8 = timezone(timedelta(hours=8))
    day = lambda ts: datetime.fromtimestamp(ts, tz8).date().isoformat()
    payload = {"campaigns": [
        {"campaignId": "c-1", "campaignKey": "act-20261203-279", "actionType": "VIEW_DETAILS",
         "claimStatus": "CLAIMABLE", "startAt": NOW - 7200, "endAt": NOW - 3600},
        {"campaignId": "c-2", "campaignKey": "daily", "actionType": "CLAIM_BENEFIT", "claimStatus": "CLAIMED",
         "startAt": NOW - 3600, "endAt": NOW + 3600, "benefit": {"kind": "CREDITS", "amount": 100}},
        {"campaignId": "c-3", "campaignKey": "future", "actionType": "CLAIM_BENEFIT", "claimStatus": "LOCKED",
         "startAt": NOW + 3600, "endAt": NOW + 7200, "benefit": {"kind": "CREDITS", "amount": 50}}]}
    out = qoder_adapter(Fake({QD_CAMPAIGNS: [(200, payload)]})).campaigns()
    assert out["ok"] is True and out["supported"] is True and out["edition"] == "cn"
    assert out["today"] == qoder._day(time.time()) and "10:00" in out["note"] and "限领" not in out["note"]
    rows = {r["key"]: r for r in out["campaigns"]}
    assert set(rows) == {"act-20261203-279", "daily", "future"}
    gone = rows["act-20261203-279"]
    assert (gone["action"], gone["status"], gone["amount"], gone["active"]) == ("VIEW_DETAILS", "CLAIMABLE", 0, False)
    assert (gone["start_at"], gone["end_at"]) == (day(NOW - 7200), day(NOW - 3600))
    daily = rows["daily"]
    assert (daily["action"], daily["status"], daily["amount"], daily["active"]) == ("CLAIM_BENEFIT", "CLAIMED", 100, True)
    assert (daily["start_at"], daily["end_at"]) == (day(NOW - 3600), day(NOW + 3600))
    assert rows["future"]["active"] is False and rows["future"]["status"] == "LOCKED"


def test_qoder_campaigns_intl_note_and_auth_error():
    out = qoder_adapter(Fake({QD_CAMPAIGNS: [(200, {"campaigns": []})]}), edition="intl").campaigns()
    assert out["ok"] is True and out["edition"] == "intl" and "限领" in out["note"]
    assert out["campaigns"] == [] and len(out["today"]) == 10      # 没有活动也照样给 UTC+8 的今天（月历要用）
    bad = qoder_adapter(Fake({QD_CAMPAIGNS: [(401, {})]})).campaigns()
    assert bad["ok"] is False and bad["supported"] is True and "登录" in bad["error"]


# ---------------------------------------------------------------- Qoder PAT（F02 补）
QD_PAT_EXCHANGE = ("POST", "/api/v1/jobToken/exchange")


def test_qoder_pat_exchanges_job_token_for_checkin():
    """pt- 开头是 PAT：先兑换成 job token，再用 job token 取活动 / 领取 / 余额，不把 PAT 当 Bearer。"""
    fake = Fake({QD_PAT_EXCHANGE: [(200, {"token": "jt-1", "expires_at": int(NOW) + 3600})],
                 QD_CAMPAIGNS: [(200, {"campaigns": [campaign("CLAIMABLE")]})],
                 QD_CLAIM: [(200, QD_CLAIMED)],
                 QD_USAGE: [(200, QD_USAGE_ZERO)]})
    res = qoder_adapter(fake, token="pt-secret").checkin()
    assert res.result == "ok" and res.gained_points == 100
    assert fake.paths() == [QD_PAT_EXCHANGE[1], QD_PLAN[1], QD_CAMPAIGNS[1], QD_CLAIM[1], QD_USAGE[1]]
    exchange = fake.requests[0]
    assert json.loads(exchange[4]) == {"personal_token": "pt-secret"}
    assert exchange[3]["user-agent"] == "qodercli/1.0.0"
    assert exchange[3]["cosy-clienttype"] == "5" and exchange[3]["cosy-version"] == "1.0.0"
    assert fake.headers(1)["authorization"] == "Bearer jt-1"
    assert not res.detail.get("credential_update")


@pytest.mark.parametrize("status,body,result", [
    (401, {}, "no_session"), (403, {}, "no_session"), (429, {}, "cooldown"),
    (503, {}, "cooldown"), (400, {"msg": "bad pat"}, "failed"), (200, {"msg": "no token"}, "failed"),
])
def test_qoder_pat_exchange_failures_map_to_results(status, body, result):
    fake = Fake({QD_PAT_EXCHANGE: [(status, body)]})
    res = qoder_adapter(fake, token="pt-bad").checkin()
    assert res.result == result and QD_CAMPAIGNS[1] not in fake.paths()
    if result == "failed":
        assert res.code == "pat_exchange" and "PAT" in res.message


def test_qoder_pat_exchange_failure_surfaces_in_probe_and_campaigns():
    probe = qoder_adapter(Fake({QD_PAT_EXCHANGE: [(401, {})]}), token="pt-bad").probe()
    assert probe.result == "no_session" and "PAT" in probe.message
    out = qoder_adapter(Fake({QD_PAT_EXCHANGE: [(401, {})]}), token="pt-bad").campaigns()
    assert out["ok"] is False and out["supported"] is True and "PAT" in out["error"]


def test_qoder_pat_reexchanges_when_job_token_rejected():
    fake = Fake({QD_PAT_EXCHANGE: [(200, {"token": "jt-1"}), (200, {"token": "jt-2"})],
                 QD_USAGE: [(401, {}), (200, QD_USAGE_INTL)]})
    res = qoder_adapter(fake, token="pt-secret").balance()
    assert res.result == "ok" and res.points_after == 1185
    assert fake.paths() == [QD_PAT_EXCHANGE[1], QD_USAGE[1], QD_PAT_EXCHANGE[1], QD_USAGE[1]]
    assert fake.headers(1)["authorization"] == "Bearer jt-1"
    assert fake.headers(3)["authorization"] == "Bearer jt-2"


def test_qoder_pat_never_uses_device_refresh():
    fake = Fake({QD_PAT_EXCHANGE: [(200, {"token": "jt-1"}), (200, {"token": "jt-2"})],
                 QD_CAMPAIGNS: [(401, {}), (200, {"campaigns": [campaign("CLAIMED")]})],
                 QD_USAGE: [(200, QD_USAGE_ZERO)]})
    res = qoder_adapter(fake, token="pt-secret", refresh_token="r1").checkin()
    assert res.result == "already" and qoder.REFRESH_PATH not in fake.paths()
    manual = qoder_adapter(Fake({}), token="pt-secret", refresh_token="r1").refresh()
    assert manual.result == "failed" and manual.code == "pat_no_refresh"


# ---------------------------------------------------------------- 百度搭子
DM_INFO = ("GET", "/api/dumate/points/loginBonusInfo")
DM_CLAIM = ("POST", "/api/dumate/points/loginBonus")
DM_CRED = {"cookie": "BDUSS=abc; bce-user-info=\"csrf1\"", "csrf": "csrf1"}
DM_OPEN = {"code": 0, "success": True, "result": {"hasIssued": False, "totalPoints": 1500, "signInDays": ["d1"]}}


DM_QUOTA_OK = {"code": 0, "success": True, "result": {"totalPoints": 0, "usedPoints": 0,
                                                      "incremental": [], "subscription": []}}


def dumate_adapter(fake, **cred):
    # 签到成功 / 已签后会补一次真实余额；没显式预设的用例给一个零余额的默认回放
    if DM_QUOTA not in fake.routes:
        fake.routes[DM_QUOTA] = [(200, DM_QUOTA_OK)]
    return get_adapter("badazi", credential=json.dumps({**DM_CRED, **cred}), transport=fake)


DM_ISSUED = {"code": 0, "success": True, "result": {"hasIssued": True, "totalPoints": 2000, "signInDays": ["d1"]}}
DM_OPEN_PAIR = [(200, DM_OPEN), (200, DM_OPEN)]          # 双端各读一次：网页端 + 客户端都未领
DM_ISSUED_PAIR = [(200, DM_ISSUED), (200, DM_ISSUED)]


def test_dumate_claim_reports_server_amount():
    # 双端各读一次状态 → 客户端形状头领取（+500，两端都变已领）→ 双端回查确认 → 余额
    fake = Fake({DM_INFO: [*DM_OPEN_PAIR, *DM_ISSUED_PAIR],
                 DM_CLAIM: [(200, {"code": 0, "success": True, "result": True})]})
    res = dumate_adapter(fake).checkin()
    assert (res.result, res.gained_points, res.detail["gained_source"]) == ("ok", 500, "server")
    assert fake.paths() == [DM_INFO[1], DM_INFO[1], DM_CLAIM[1], DM_INFO[1], DM_INFO[1], DM_QUOTA[1]]
    assert fake.headers(0)["x-dumate-client-type"] == "web"
    assert fake.headers(1)["x-dumate-client-type"] == "desktop"
    claim_headers = fake.headers(2)
    assert claim_headers["x-dumate-client-type"] == "desktop"
    assert claim_headers["dumate-version"] == badazi.DUMATE_VERSION
    assert "qianfan-desktop-app/" in claim_headers["user-agent"]      # 410105 版本闸门认的桌面 UA
    assert claim_headers["cookie"] == DM_CRED["cookie"] and claim_headers["csrftoken"] == "csrf1"
    assert json.loads(fake.requests[2][4]) == {}


def test_dumate_claim_without_totals_uses_documented_daily_points():
    # 服务端没回总积分（差值读不出来）：按平台标注的客户端那一端额度 300 兜底，布尔 true 不当积分
    bare_open = {"code": 0, "success": True, "result": {"hasIssued": False}}
    bare_issued = {"code": 0, "success": True, "result": {"hasIssued": True}}
    fake = Fake({DM_INFO: [(200, bare_open), (200, bare_open), (200, bare_issued), (200, bare_issued)],
                 DM_CLAIM: [(200, {"code": 0, "success": True, "result": True})]})
    res = dumate_adapter(fake).checkin()
    assert (res.result, res.gained_points, res.detail["gained_source"]) == ("ok", 300, "documented_daily_points")
    assert res.detail["claimed_ends"] == ["desktop"]


def test_dumate_skips_claim_when_both_ends_already_issued():
    fake = Fake({DM_INFO: [(200, DM_ISSUED)]})
    res = dumate_adapter(fake).checkin()
    assert res.result == "already"
    assert fake.paths() == [DM_INFO[1], DM_INFO[1], DM_QUOTA[1]]


def test_dumate_probe_reports_both_ends():
    web_issued = {"code": 0, "success": True, "result": {"hasIssued": True, "totalPoints": 11000, "signInDays": ["d1", "d2"]}}
    fake = Fake({DM_INFO: [(200, web_issued), (200, DM_OPEN)]})
    res = dumate_adapter(fake).probe()
    assert res.result == "ok" and res.detail["issued_web"] is True and res.detail["issued_desktop"] is False
    assert res.detail["today_checked_in"] is False and res.detail["login_bonus_total"] == 11000


def test_dumate_claim_prefers_desktop_end_and_only_claims_pending():
    # 网页端已领、客户端未领：只对客户端发一次写请求，不重复打网页端
    web_issued = {"code": 0, "success": True, "result": {"hasIssued": True, "totalPoints": 1500}}
    after = {"code": 0, "success": True, "result": {"hasIssued": True, "totalPoints": 1800}}
    fake = Fake({DM_INFO: [(200, web_issued), (200, DM_OPEN), (200, after), (200, after)],
                 DM_CLAIM: [(200, {"code": 0, "success": True, "result": True})]})
    res = dumate_adapter(fake).checkin()
    assert (res.result, res.gained_points, res.detail["claimed_ends"]) == ("ok", 300, ["desktop"])
    assert fake.paths().count(DM_CLAIM[1]) == 1


@pytest.mark.parametrize("reply", [(401, {}), (403, {}), (200, {"code": "Unauthorized"})])
def test_dumate_session_invalid(reply):
    fake = Fake({DM_INFO: [reply]})
    res = dumate_adapter(fake).checkin()
    assert res.result == "no_session" and res.session_valid is False


def test_dumate_rechecks_after_failed_claim():
    # 领取接口报错但回查发现今天已经领到了（服务端幂等 / 并发领取）：按已到账记成功
    fake = Fake({DM_INFO: [*DM_OPEN_PAIR, *DM_ISSUED_PAIR],
                 DM_CLAIM: [(500, {"success": False, "message": "server error"})]})
    res = dumate_adapter(fake).checkin()
    assert res.result == "ok" and res.gained_points == 500


def test_dumate_failed_claim_with_relogin_hint():
    fake = Fake({DM_INFO: [(200, DM_OPEN), (200, DM_OPEN)],
                 DM_CLAIM: [(400, {"success": False, "message": {"global": "登录已过期，请重新登录"}})]})
    res = dumate_adapter(fake).checkin()
    assert res.result == "no_session" and "重新登录" in res.message


def test_dumate_reads_encrypted_cookie_jar_from_local_client(tmp_path, monkeypatch):
    key, iv = os.urandom(32), os.urandom(12)
    cookies = [{"name": "BDUSS", "value": "abc", "domain": ".baidu.com"},
               {"name": "bce-user-info", "value": "\"csrf1\"", "domain": "console.bce.baidu.com"},
               {"name": "other", "value": "x", "domain": "example.com"}]
    sealed = AESGCM(key).encrypt(iv, json.dumps(cookies).encode(), None)
    monkeypatch.setenv("APPDATA", str(tmp_path))          # 客户端数据目录：auth_dir 只允许指向它
    base = tmp_path / "qianfan-desktop-app"
    base.mkdir()
    (base / ".cookie-key").write_bytes(key)
    (base / "auth.json").write_text(json.dumps({"cookies": b64(iv + sealed[-16:] + sealed[:-16])}), encoding="utf-8")
    cookie, csrf = local.read_dumate_cookies(str(base), confined=True)
    assert cookie == "BDUSS=abc; bce-user-info=\"csrf1\"" and csrf == "csrf1"
    fake = Fake({DM_INFO: [*DM_OPEN_PAIR, *DM_ISSUED_PAIR],
                 DM_CLAIM: [(200, {"code": 0, "success": True, "result": True})],
                 DM_QUOTA: [(200, DM_QUOTA_OK)]})
    res = get_adapter("badazi", credential=json.dumps({"local": True, "auth_dir": str(base)}), transport=fake).checkin()
    assert res.result == "ok"
    # 客户端数据目录里的 device_id.json / channel_distributor 会进桌面形状头
    claim_headers = fake.headers(fake.paths().index(DM_CLAIM[1]))
    assert claim_headers["x-dumate-client-type"] == "desktop"


def test_dumate_lists_and_imports_every_saved_profile(tmp_path, monkeypatch):
    """客户端 auth.json 存了两个账号档案：scan/import 要列出非当前登录的第二个档案，凭据按 profile_uid 解密。"""
    key = os.urandom(32)

    def sealed(cookies):
        iv = os.urandom(12)
        blob = AESGCM(key).encrypt(iv, json.dumps(cookies).encode(), None)
        return b64(iv + blob[-16:] + blob[:-16])

    monkeypatch.setenv("APPDATA", str(tmp_path))
    base = tmp_path / "qianfan-desktop-app"
    base.mkdir()
    (base / ".cookie-key").write_bytes(key)
    first = [{"name": "BDUSS", "value": "first", "domain": ".baidu.com"},
             {"name": "bce-user-info", "value": "\"csrf-a\"", "domain": "console.bce.baidu.com"}]
    second = [{"name": "BDUSS", "value": "second", "domain": ".baidu.com"},
              {"name": "bce-user-info", "value": "\"csrf-b\"", "domain": "console.bce.baidu.com"}]
    (base / "auth.json").write_text(json.dumps({
        "cookies": sealed(first),
        "activeProfileId": "p-a",
        "accountProfiles": [
            {"profileId": "p-a", "bceAccountId": "uidA", "bceUserId": "uidA", "displayName": "主号",
             "encryptedCookies": sealed(first)},
            {"profileId": "p-b", "bceAccountId": "uidB", "bceUserId": "uidB", "displayName": "副号",
             "encryptedCookies": sealed(second)},
        ]}), encoding="utf-8")
    items = local.scan("badazi")
    assert [item["label"] for item in items] == ["百度搭子", "百度搭子（副号）"]
    assert all(item["ready"] for item in items)
    assert items[1]["source"] == f"{base}#uidB"
    credential, edition, label = local.credential_for("badazi", items[1]["source"])
    assert edition == "cn" and label == "百度搭子（副号）"
    assert json.loads(credential) == {"local": True, "edition": "cn", "profile_uid": "uidB"}
    assert local.read_dumate_cookies(profile_uid="uidB") == ("BDUSS=second; bce-user-info=\"csrf-b\"", "csrf-b")
    assert local.read_dumate_cookies() == ("BDUSS=first; bce-user-info=\"csrf-a\"", "csrf-a")
    # 面板上的账号昵称也要按档案取：带 profile_uid 的是副号，当前登录形状仍是主号
    from app.services import account_identity
    assert account_identity.username_of("badazi", credential) == "副号"
    assert account_identity.username_of("badazi", json.dumps({"local": True, "edition": "cn"})) == "主号"
    # 凭据走适配器：带 profile_uid 的 local 凭据读到的是副号档案的 Cookie
    adapter = get_adapter("badazi", credential=credential, transport=Fake({}))
    adapter.prepare()
    assert "BDUSS=second" in adapter.cookie and adapter.csrf == "csrf-b"
    with pytest.raises(local.LocalImportError):
        local.read_dumate_cookies(profile_uid="uid-missing")


def test_dumate_reads_device_id_and_channel_from_client_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    base = tmp_path / "qianfan-desktop-app"
    (base / "qianfan_desk_xdg" / "data" / "sts").mkdir(parents=True)
    (base / "qianfan_desk_xdg" / "data" / "sts" / "device_id.json").write_text(
        json.dumps({"device_id": "1|windows.abc"}), encoding="utf-8")
    (base / "channel_distributor").write_text("official", encoding="utf-8")
    assert local.read_dumate_extras(str(base), confined=True) == {"device_id": "1|windows.abc", "channel": "official"}
    other = tmp_path / "other"
    other.mkdir()
    assert local.read_dumate_extras(str(other), confined=True) == {}    # 客户端目录外不读


def test_dumate_desktop_headers_carry_device_id_and_channel():
    fake = Fake({DM_INFO: [*DM_OPEN_PAIR, *DM_ISSUED_PAIR],
                 DM_CLAIM: [(200, {"code": 0, "success": True, "result": True})]})
    res = dumate_adapter(fake, device_id="1|windows.abc", channel="official").checkin()
    assert res.result == "ok"
    headers = fake.headers(2)
    assert headers["x-dumate-device-id"] == "1|windows.abc" and headers["x-dumate-channel"] == "official"
    assert "x-dumate-device-id" not in fake.headers(0)         # 网页端那一支不带设备号


def test_dumate_auth_dir_is_confined_to_client_dir(tmp_path, monkeypatch):
    """U41：凭据里的 auth_dir 只能指向客户端数据目录；任意目录 / UNC / 符号链接外逃都拒绝。"""
    from app.adapters.credentials import CredentialError
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    default = tmp_path / "roaming" / "qianfan-desktop-app"
    default.mkdir(parents=True)
    other = tmp_path / "other"
    other.mkdir()
    (other / ".cookie-key").write_bytes(os.urandom(32))
    with pytest.raises(local.LocalImportError, match="只能指向"):
        local.read_dumate_cookies(str(other), confined=True)
    for bad in ("\\\\attacker\\share\\qianfan-desktop-app", "//attacker/share", "relative/dir",
                "\\\\?\\C:\\Windows"):
        with pytest.raises(local.LocalImportError):
            local.read_dumate_cookies(bad, confined=True)
    # 客户端目录本身放行（里面没有 auth.json 时报「未找到」，不是被拦截）
    with pytest.raises(local.LocalImportError) as err:
        local.read_dumate_cookies(str(default), confined=True)
    assert "未找到百度搭子登录凭据" in str(err.value)
    # 凭据走适配器：目录外直接是凭据错误，不会去读那个目录
    adapter = get_adapter("badazi", credential=json.dumps({"local": True, "auth_dir": str(other)}), transport=Fake({}))
    with pytest.raises(CredentialError):
        adapter.prepare()
    # 符号链接（能建的话）指到目录外也要拒绝
    link = default / "link"
    try:
        link.symlink_to(other, target_is_directory=True)
    except (OSError, NotImplementedError):
        link = None
    if link is not None:
        with pytest.raises(local.LocalImportError, match="只能指向"):
            local.read_dumate_cookies(str(link), confined=True)



DM_QUOTA = ("GET", "/api/dumate/points/quota_overview")
DM_QUOTA_OPEN = {"code": 0, "success": True, "result": {
    "totalPoints": 15690.00, "usedPoints": 11160.63, "isSubscribed": False,
    "incremental": [
        {"totalPoints": 500.00, "usedPoints": 0, "expireDate": 1797597000, "packageType": "grant_point",
         "product": "dumate", "status": "active"},
        {"totalPoints": 300.00, "usedPoints": 300.00, "expireDate": 1797597000, "packageType": "event_bonus",
         "product": "dumate", "status": "used"},
    ],
    "subscription": []}}


def test_dumate_cookie_header_prefers_most_specific_domain():
    cookies = [
        {"name": "BDUSS", "value": "parent", "domain": ".baidu.com", "path": "/"},
        {"name": "bce-user-info", "value": "\"stale\"", "domain": ".baidu.com", "path": "/"},
        {"name": "BDUSS", "value": "console", "domain": "console.bce.baidu.com", "path": "/"},
        {"name": "bce-user-info", "value": "\"csrf-console\"", "domain": "console.bce.baidu.com", "path": "/"},
        {"name": "other", "value": "x", "domain": "example.com", "path": "/"},
    ]
    cookie, csrf = local.cookie_header(cookies)
    assert cookie == 'BDUSS=console; bce-user-info="csrf-console"'
    assert csrf == "csrf-console"


def test_dumate_balance_reads_real_quota_overview():
    fake = Fake({DM_QUOTA: [(200, DM_QUOTA_OPEN)]})
    res = dumate_adapter(fake).balance()
    assert res.result == "ok" and res.points_after == 4529 and res.points_before == 4529
    assert res.detail["points"] == 4529 and res.detail["points_exact"] == 4529.37
    assert res.detail["total_points"] == 15690.0 and res.detail["used_points"] == 11160.63
    assert res.detail["package_count"] == 1                    # used 的包不算
    package = res.detail["packages"][0]
    assert package["left"] == 500.0 and package["expire_at"] and package["product"] == "dumate"
    assert fake.paths() == [DM_QUOTA[1]]


def test_dumate_balance_without_used_points_is_not_zero():
    fake = Fake({DM_QUOTA: [(200, {"code": 0, "success": True, "result": {"totalPoints": 800}})]})
    res = dumate_adapter(fake).balance()
    assert res.result == "no_entry" and "没有返回总量或已用量" in res.message


def test_dumate_balance_session_invalid():
    fake = Fake({DM_QUOTA: [(401, {})]})
    res = dumate_adapter(fake).balance()
    assert res.result == "no_session" and res.session_valid is False


def test_dumate_checkin_refreshes_real_balance():
    quota = {"code": 0, "success": True, "result": {"totalPoints": 1000.0, "usedPoints": 123.45,
                                                    "incremental": [], "subscription": []}}
    fake = Fake({DM_INFO: [*DM_OPEN_PAIR, *DM_ISSUED_PAIR],
                 DM_CLAIM: [(200, {"code": 0, "success": True, "result": True})],
                 DM_QUOTA: [(200, quota)]})
    res = dumate_adapter(fake).checkin()
    assert (res.result, res.gained_points, res.points_after) == ("ok", 500, 876)
    assert res.detail["points"] == 876 and res.detail["points_exact"] == 876.55
    assert fake.paths() == [DM_INFO[1], DM_INFO[1], DM_CLAIM[1], DM_INFO[1], DM_INFO[1], DM_QUOTA[1]]


def test_dumate_already_refreshes_real_balance():
    quota = {"code": 0, "success": True, "result": {"totalPoints": 2000.0, "usedPoints": 500.0,
                                                    "incremental": [], "subscription": []}}
    fake = Fake({DM_INFO: [(200, {"code": 0, "success": True, "result": {"hasIssued": True}})],
                 DM_QUOTA: [(200, quota)]})
    res = dumate_adapter(fake).checkin()
    assert res.result == "already" and res.points_after == 1500
    assert fake.paths() == [DM_INFO[1], DM_INFO[1], DM_QUOTA[1]]


DM_USAGE = ("GET", "/api/dumate/points/records/usage")
DM_CHARGE = ("GET", "/api/dumate/points/records/charge")
DM_USAGE_OPEN = {"code": 0, "success": True, "result": {
    "totalCount": 12, "consumedPoints": 123.45,
    "list": [
        {"createdAt": 1797517500, "pointsChange": "-0.08", "reason": "", "operationName": "",
         "conversationName": "", "skillAPICode": "", "skillAPICallCnt": 0,
         "ext": {"product": "dumate", "serviceName": ""}},
        {"createdAt": 1797517499, "pointsChange": "-8.57", "reason": "对话", "operationName": "",
         "conversationName": "帮我写个函数", "skillAPICode": "search", "skillAPICallCnt": 2,
         "ext": {"product": "dumate", "serviceName": "dumate-chat"}},
    ]}}
DM_CHARGE_OPEN = {"code": 0, "success": True, "result": {
    "totalCount": 3,
    "list": [
        {"createdAt": 1797517400, "expiredAt": 1800145510, "packageType": "event_bonus",
         "source": "growth_plan_2026_bonus", "changeType": "reward", "pointsChange": "10.00",
         "packageId": "pkg-1"},
        {"createdAt": 1797517300, "expiredAt": 1800100000, "packageType": "grant_point",
         "source": "login_bonus", "changeType": "free_grant", "pointsChange": "500.00",
         "packageId": "pkg-2"},
    ]}}


def test_dumate_points_detail_returns_balance_packages_and_records():
    fake = Fake({DM_QUOTA: [(200, DM_QUOTA_OPEN)], DM_USAGE: [(200, DM_USAGE_OPEN)],
                 DM_CHARGE: [(200, DM_CHARGE_OPEN)]})
    detail = dumate_adapter(fake).points_detail(days=7, limit=10)
    assert detail["ok"] is True and detail["supported"] is True and detail["days"] == 7
    assert detail["balance"] == {"points": 4529, "points_exact": 4529.37, "total": 15690.0,
                                 "used": 11160.63, "is_subscribed": False}
    assert len(detail["packages"]) == 2 and detail["active_package_count"] == 1
    assert detail["expiries"] and detail["expiries"][0]["points"] == 500
    assert detail["usage"]["ok"] and detail["usage"]["total_count"] == 12
    assert detail["usage"]["consumed_points"] == 123.45 and len(detail["usage"]["items"]) == 2
    first_usage = detail["usage"]["items"][1]
    assert first_usage["change"] == -8.57 and first_usage["reason"] == "对话"
    assert first_usage["skill_code"] == "search" and first_usage["skill_calls"] == 2
    assert detail["charge"]["ok"] and detail["charge"]["total_count"] == 3
    first_charge = detail["charge"]["items"][0]
    assert first_charge["change"] == 10.0 and first_charge["source"] == "growth_plan_2026_bonus"
    assert first_charge["expires_at"] and first_charge["package_type"] == "event_bonus"
    # 记录接口带秒级 startAt / endAt / page / limit
    usage_req = next(row for row in fake.requests if row[2] == DM_USAGE[1])
    query = dict(part.split("=") for part in usage_req[5].split("&"))
    assert int(query["endAt"]) - int(query["startAt"]) == 7 * 86400
    assert query["page"] == "1" and query["limit"] == "10"


def test_dumate_points_detail_keeps_balance_when_one_record_source_fails():
    fake = Fake({DM_QUOTA: [(200, DM_QUOTA_OPEN)], DM_USAGE: [(500, {"success": False})],
                 DM_CHARGE: [(200, DM_CHARGE_OPEN)]})
    detail = dumate_adapter(fake).points_detail()
    assert detail["ok"] is True and detail["balance"]["points"] == 4529
    assert detail["usage"]["ok"] is False and detail["usage"]["items"] == []
    assert detail["charge"]["ok"] is True


def test_dumate_points_detail_fails_cleanly_without_credentials():
    adapter = get_adapter("badazi", credential=json.dumps({"edition": "cn"}))
    detail = adapter.points_detail()
    assert detail["ok"] is False and detail["supported"] is True and "凭据不可用" in detail["error"]


def test_trae_points_detail_uses_real_balance_and_marks_records_unsupported():
    fake = Fake({TRAE_ENTITLE: [(200, ENTITLE)]})
    detail = trae_adapter(fake).points_detail(days=7)
    assert detail["ok"] is True and detail["supported"] is True and detail["days"] == 7
    assert detail["balance"] == {"points": 1000, "points_exact": 1000, "total": 1200, "used": 200,
                                 "is_subscribed": False}
    assert detail["packages_supported"] is False and detail["records_supported"] is False
    assert detail["usage"]["ok"] is False and "逐笔消耗" in detail["usage"]["error"]
    assert detail["charge"]["ok"] is False and "逐笔发放" in detail["charge"]["error"]
    assert fake.paths() == [TRAE_ENTITLE[1]]


TRAE_ENTITLE_PACKS = {"code": 0, "data": {
    "usage_summary": {"total_amount": 600, "consumed_amount": 197.2916},
    "user_entitlement_pack_list": [
        {"display_desc": "免费", "entitlement_base_info": {"quota": {"enable_solo_agent": True},
                                                            "start_time": 1796054400, "end_time": 1798732799},
         "expire_time": 1798732799, "status": 1, "usage": {}},
        {"display_desc": "每月登录赠送", "group_name": "每月登录积分", "group_type": 3,
         "entitlement_base_info": {"quota": {"credits_limit": 500}, "start_time": 1796054400, "end_time": 1798732799},
         "expire_time": 1798732799, "status": 1, "usage": {}},
        {"display_desc": "签到奖励", "group_name": "每日签到", "group_type": 1,
         "entitlement_base_info": {"quota": {"credits_limit": 100}, "start_time": 1795104014, "end_time": 1797782414},
         "expire_time": 1797782414, "status": 1, "usage": {"credits_amount": 100}},
        {"display_desc": "签到奖励", "group_name": "每日签到", "group_type": 1,
         "entitlement_base_info": {"quota": {"credits_limit": 100}, "start_time": 1795276805, "end_time": 1797955205},
         "expire_time": 1797955205, "status": 1, "usage": {"credits_amount": 97.2916}},
    ]}}


def test_trae_points_detail_exposes_packages_from_entitlement_list():
    """F31 补：user_entitlement_pack_list（有 credits_limit 的）→ 积分包：额度 / 已用 / 到期日 / 分组名。"""
    fake = Fake({TRAE_ENTITLE: [(200, TRAE_ENTITLE_PACKS)]})
    detail = trae_adapter(fake).points_detail()
    assert detail["ok"] is True and detail["packages_supported"] is True and detail["records_supported"] is False
    assert (detail["balance"]["points"], detail["balance"]["total"], detail["balance"]["used"]) == (403, 600, 197)
    pk = detail["packages"]
    assert [p["package_type"] for p in pk] == ["每日签到", "每日签到", "每月登录积分"]   # 按到期日排；「免费」不算积分包
    assert [p["left"] for p in pk] == [0.0, 2.71, 500.0]
    assert (pk[0]["status"], pk[1]["status"]) == ("exhausted", "active")
    assert (pk[1]["expire_at"], pk[1]["start_at"]) == ("2026-12-23", "2026-11-22")
    assert (pk[1]["total"], pk[1]["used"], pk[1]["product"]) == (100.0, 97.29, "签到奖励")
    assert detail["active_package_count"] == 2 and len(detail["packages"]) == 3
    # F31 补：按到期日聚合未用完的包（point_expiries 要整数分），交给 register_expiry 做真实过期提醒
    assert detail["expiries"] == [{"expire_at": "2026-12-23", "points": 3},
                                  {"expire_at": "2026-12-31", "points": 500}]


def test_points_detail_marks_platforms_without_balance_as_no_balance():
    # MiniMax 2026-12-22 起已有余额接口（credit/details + 会员摘要），这里换用仍无余额接口的有道
    adapter = get_adapter("youdao", credential=json.dumps({"cookie": "x"}))
    detail = adapter.points_detail()
    assert detail["ok"] is False and detail["code"] == "no_balance" and detail["supported"] is True
    assert "暂未提供余额接口" in detail["error"] and detail["balance"] is None


DM_LOTTERY_STATUS = ("GET", "/api/dumate/activity/growth-plan/draw/status")
DM_LOTTERY_DRAW = ("POST", "/api/dumate/activity/growth-plan/draw")

DM_DRAW_STATUS_BODY = {"code": 0, "success": True, "result": {
    "remaining_draws": 1,
    "prizes": [
        {"prize_id": 1, "prize_name": "MacBook Air", "prize_type": "PHYSICAL", "prize_value": 9999,
         "icon": "https://example.com/a.png"},
        {"prize_id": 4, "prize_name": "1000积分", "prize_type": "POINTS", "prize_value": 1000},
    ],
    "my_prizes": [
        {"draw_record_id": "dr-1", "prize_name": "10积分", "prize_type": "POINTS", "prize_value": 10,
         "status": "SUCCESS", "draw_time": "2026-12-17T00:25:10.775162Z"},
    ],
    "winning_records": [
        {"user_display_name": "雪平PPT设计", "prize_name": "MacBook Air", "prize_type": "PHYSICAL",
         "draw_time": "2026-07-15T14:03:05.755417Z"},
    ],
}}


def test_dumate_lottery_status_normalizes_prizes_and_records():
    fake = Fake({DM_LOTTERY_STATUS: [(200, DM_DRAW_STATUS_BODY)]})
    status = dumate_adapter(fake).lottery_status()
    assert status["ok"] is True and status["supported"] is True and status["remaining_draws"] == 1
    assert status["prizes"][0] == {"id": 1, "name": "MacBook Air", "type": "PHYSICAL", "value": 9999,
                                   "status": "", "draw_time": "", "record_id": "", "icon": "https://example.com/a.png"}
    assert status["my_prizes"][0]["name"] == "10积分" and status["my_prizes"][0]["record_id"] == "dr-1"
    assert status["my_prizes"][0]["type"] == "POINTS" and status["my_prizes"][0]["status"] == "SUCCESS"
    assert status["winning_records"][0]["user"] == "雪平PPT设计"
    assert fake.paths() == [DM_LOTTERY_STATUS[1]]


def test_dumate_lottery_draw_posts_request_id_and_reads_real_balance():
    draw_reply = {"code": 0, "success": True, "result": {
        "prize_name": "10积分", "prize_type": "POINTS", "prize_value": 10, "draw_record_id": "dr-9",
        "status": "SUCCESS", "remaining_draws": 0}}
    quota = {"code": 0, "success": True, "result": {"totalPoints": 2000.0, "usedPoints": 1500.0,
                                                    "incremental": [], "subscription": []}}
    fake = Fake({DM_LOTTERY_STATUS: [(200, DM_DRAW_STATUS_BODY)], DM_LOTTERY_DRAW: [(200, draw_reply)],
                 DM_QUOTA: [(200, quota)]})
    res = dumate_adapter(fake).lottery({"name": "百度搭子积分抽奖"})
    assert res.result == "ok" and res.gained_points == 10 and res.points_after == 500 and res.writes == 1
    assert res.detail["prize"] == "10积分" and res.detail["platform_managed"] is True
    assert res.detail["remaining_draws"] == 0 and res.detail["draw_record_id"] == "dr-9"
    assert "剩余 0 次" in res.message
    posted = [row for row in fake.requests if row[0] == "POST"]
    assert len(posted) == 1 and posted[0][2] == DM_LOTTERY_DRAW[1]
    body = json.loads(posted[0][4])
    assert body.get("request_id") and len(body["request_id"]) == 36
    # 幂等键同时放请求头 X-Bce-Request-Id 与 body（dumate2api draw() / DuMate-Daily draw_once 的请求形状）
    assert posted[0][3].get("x-bce-request-id") == body["request_id"]
    assert body.get("x-bce-request-id") == body["request_id"] and body.get("source") == "pc"


def test_dumate_lottery_without_chances_does_not_draw():
    status = {"code": 0, "success": True, "result": {"remaining_draws": 0, "prizes": [],
                                                     "my_prizes": [], "winning_records": []}}
    fake = Fake({DM_LOTTERY_STATUS: [(200, status)]})
    res = dumate_adapter(fake).lottery()
    assert res.result == "already" and res.code == "no_draws" and "没有抽奖次数" in res.message
    assert [row[2] for row in fake.requests] == [DM_LOTTERY_STATUS[1]]      # 没发抽奖写请求


def test_dumate_lottery_blank_remaining_is_unknown_not_zero():
    """上游没报剩余次数（空串 / 缺字段）不能读成 0 次：照样发一次抽奖，别被「抽完了」误判提前停抽。"""
    blank = {"code": 0, "success": True, "result": {"remaining_draws": "", "prizes": [], "my_prizes": [],
                                                     "winning_records": []}}
    draw_reply = {"code": 0, "success": True, "result": {"prize_name": "谢谢参与", "prize_type": "NONE",
                                                          "draw_record_id": "dr-1", "remaining_draws": ""}}
    fake = Fake({DM_LOTTERY_STATUS: [(200, blank)], DM_LOTTERY_DRAW: [(200, draw_reply)]})
    adapter = dumate_adapter(fake)
    status = adapter.lottery_status()
    assert status["ok"] is True and status["remaining_draws"] is None
    res = adapter.lottery()
    assert res.result == "ok" and res.detail["remaining_draws"] is None
    assert fake.paths()[-1] == DM_LOTTERY_DRAW[1] and fake.paths().count(DM_LOTTERY_DRAW[1]) == 1


def test_dumate_lottery_draw_without_chances_reply_is_already():
    # 状态没报次数 → 发了一次抽奖 → 平台回「次数已用完」：归类 already（不是 failed）
    status = {"code": 0, "success": True, "result": {"remaining_draws": None, "prizes": [], "my_prizes": [],
                                                     "winning_records": []}}
    reply = {"success": False, "message": "今日抽奖次数已用完"}
    fake = Fake({DM_LOTTERY_STATUS: [(200, status)], DM_LOTTERY_DRAW: [(200, reply)]})
    res = dumate_adapter(fake).lottery()
    assert res.result == "already" and "没有抽奖次数" in res.message and "次数已用完" in res.message


def test_dumate_lottery_physical_prize_tells_user_to_claim_in_client():
    draw_reply = {"code": 0, "success": True, "result": {
        "prize_name": "MacBook Air", "prize_type": "PHYSICAL", "prize_value": 9999, "draw_record_id": "dr-7",
        "need_contact": True, "status": "PENDING", "remaining_draws": 0}}
    fake = Fake({DM_LOTTERY_STATUS: [(200, DM_DRAW_STATUS_BODY)], DM_LOTTERY_DRAW: [(200, draw_reply)]})
    res = dumate_adapter(fake).lottery()
    assert res.result == "ok" and res.gained_points == 0 and res.detail["need_contact"] is True
    assert "客户端填写联系方式" in res.message


def test_dumate_lottery_dry_run_only_reads_status():
    fake = Fake({DM_LOTTERY_STATUS: [(200, DM_DRAW_STATUS_BODY)]})
    adapter = get_adapter("badazi", credential=json.dumps(DM_CRED), dry_run=True, transport=fake)
    res = adapter.lottery()
    assert res.result == "dry_run" and "剩余 1 次" in res.message
    assert [row[2] for row in fake.requests] == [DM_LOTTERY_STATUS[1]]

# ---------------------------------------------------------------- 本机导入
def encrypt_icube(plain: str, header: bytes) -> str:
    """local._decrypt_icube 的逆运算，用来造一份和客户端同格式的 storage.json。"""
    random = os.urandom(32)
    key_iv = hashlib.sha512(hashlib.sha512(random).digest() + local._SALTS[header]).digest()
    data = hashlib.sha512(plain.encode()).digest() + plain.encode()
    data += bytes([16 - len(data) % 16]) * (16 - len(data) % 16)
    encryptor = Cipher(algorithms.AES(key_iv[:16]), modes.CBC(key_iv[16:32])).encryptor()
    return b64(header + random + encryptor.update(data) + encryptor.finalize())


def test_import_trae_decrypts_storage_and_finds_device_id(tmp_path):
    session = {"accessToken": "trae-token", "refreshToken": "trae-refresh", "host": "https://api.trae.cn"}
    (tmp_path / "storage.json").write_text(json.dumps({
        local._TRAE_STORAGE_KEY: encrypt_icube(json.dumps(session), local._TRAE_HEADER),
        "iCubeAuthInfo://icube-dc:1234567890123456": "1"}), encoding="utf-8")
    cred = local.read_trae(tmp_path / "storage.json")
    assert (cred["token"], cred["refresh_token"], cred["device_id"]) == ("trae-token", "trae-refresh", "1234567890123456")
    assert cred["edition"] == "cn" and cred["host"] == "https://api.trae.cn"


def test_import_trae_reads_device_signing_keys(tmp_path):
    private, public = _ec_keypair()
    session = {"accessToken": "trae-token", "refreshToken": "trae-refresh", "host": "https://api.trae.cn"}
    storage = {
        local._TRAE_STORAGE_KEY: encrypt_icube(json.dumps(session), local._TRAE_HEADER),
        "iCubeAuthInfo://icube-dc:1234567890123456": encrypt_icube(
            json.dumps({"privateKeyPEM": private, "publicKeyPEM": public}), local._TRAE_HEADER),
        "telemetry.machineId": "machine-1",
    }
    (tmp_path / "storage.json").write_text(json.dumps(storage), encoding="utf-8")
    cred = local.read_trae(tmp_path / "storage.json")
    assert cred["device_id"] == "1234567890123456"
    assert (cred["device_private_key"], cred["device_public_key"], cred["machine_id"]) == \
        (private.strip(), public.strip(), "machine-1")


def test_trae_device_keys_finds_key_by_device_id(tmp_path, monkeypatch):
    private, public = _ec_keypair()
    storage = {"iCubeAuthInfo://icube-dc:1234567890123456": encrypt_icube(
        json.dumps({"privateKeyPEM": private, "publicKeyPEM": public}), local._TRAE_HEADER)}
    path = tmp_path / "storage.json"
    path.write_text(json.dumps(storage), encoding="utf-8")
    monkeypatch.setattr(local, "_trae_storage_files", lambda: [path])
    found = local.trae_device_keys("1234567890123456")
    assert (found["device_public_key"], found["device_id"]) == (public.strip(), "1234567890123456")
    assert local.trae_device_keys("9999999999999999") == {}


def test_import_trae_reads_account_username(tmp_path):
    session = {"accessToken": "trae-token", "host": "https://api.trae.cn",
               "account": {"username": "最好的权威157", "email": ""}}
    (tmp_path / "storage.json").write_text(json.dumps({
        local._TRAE_STORAGE_KEY: encrypt_icube(json.dumps(session), local._TRAE_HEADER),
        "iCubeAuthInfo://icube-dc:1234567890123456": "1"}), encoding="utf-8")
    assert local.read_trae(tmp_path / "storage.json")["username"] == "最好的权威157"


def test_import_trae_international_is_recognized_by_host(tmp_path):
    """Trae 国际版的登录信息里 host 是 *.trae.ai；按国内版处理会拿错接口和签到活动判断。"""
    session = {"accessToken": "intl-token", "refreshToken": "intl-refresh", "host": "https://growsg-normal.trae.ai"}
    (tmp_path / "storage.json").write_text(json.dumps({
        local._TRAE_STORAGE_KEY: encrypt_icube(json.dumps(session), local._TRAE_HEADER),
        "iCubeAuthInfo://icube-dc:1234567890123456": "1"}), encoding="utf-8")
    cred = local.read_trae(tmp_path / "storage.json")
    assert cred["edition"] == "intl" and cred["host"] == "https://growsg-normal.trae.ai"


def test_import_trae_ignores_unknown_host(tmp_path):
    """登录信息里的 host 被改成不认识的值时，不把请求引到任意地址。"""
    session = {"accessToken": "t", "host": "https://evil.example.com"}
    (tmp_path / "storage.json").write_text(json.dumps({
        local._TRAE_STORAGE_KEY: encrypt_icube(json.dumps(session), local._TRAE_HEADER)}), encoding="utf-8")
    cred = local.read_trae(tmp_path / "storage.json")
    assert cred["edition"] == "cn" and "host" not in cred


def test_import_workbuddy_reads_plain_credentials(tmp_path):
    path = tmp_path / "workbuddy-desktop.info"
    path.write_text(json.dumps({"auth": {"accessToken": "wb", "refreshToken": "r", "domain": "codebuddy.cn"},
                                "account": {"uid": "u1", "nickname": "小明"}}), encoding="utf-8")
    cred = local.read_workbuddy(path)
    assert cred["accessToken"] == "wb" and cred["edition"] == "cn" and cred["_label"] == "小明"
    assert cred["authFile"] == str(path)


def test_import_workbuddy_reports_encrypted_envelope(tmp_path):
    path = tmp_path / "workbuddy-desktop.info"
    path.write_text(json.dumps({"auth": {"accessToken": {"$wbEncrypted": 1, "envelope": "e"}}, "account": {"uid": "u1"}}),
                     encoding="utf-8")
    with pytest.raises(local.LocalImportError, match="加密信封"):
        local.read_workbuddy(path)


def test_scan_and_import_round_trip_without_leaking_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    base = tmp_path / "qianfan-desktop-app"
    base.mkdir()
    key, iv = os.urandom(32), os.urandom(12)
    sealed = AESGCM(key).encrypt(iv, json.dumps([{"name": "BDUSS", "value": "secret-cookie", "domain": ".baidu.com"}]).encode(), None)
    (base / ".cookie-key").write_bytes(key)
    (base / "auth.json").write_text(json.dumps({"cookies": b64(iv + sealed[-16:] + sealed[:-16])}), encoding="utf-8")

    items = local.scan("badazi")
    assert [(i["ready"], i["source"]) for i in items] == [(True, str(base))]
    assert "secret-cookie" not in json.dumps(items)       # 扫描结果里不带密钥
    credential, edition, label = local.credential_for("badazi", str(base))
    # 入库的凭据只是一个"运行时读本机 Cookie 罐"的标记，不含 Cookie 本身
    assert json.loads(credential) == {"local": True, "edition": "cn"} and edition == "cn" and label
    assert local.scan("trae") == []                        # 没装客户端就如实返回空


def dpapi_protect(data: bytes) -> bytes:
    buffer = ctypes.create_string_buffer(data, len(data))
    source = local._DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = local._DataBlob()
    assert ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(source), None, None, None, None, 0x01, ctypes.byref(target))
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(target.pbData)


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI 只在 Windows 上可用")
def test_import_qoder_decrypts_auth_store(tmp_path):
    key, nonce = os.urandom(32), os.urandom(12)
    sealed = AESGCM(key).encrypt(nonce, json.dumps({"token": "q-token", "refreshToken": "qr",
                                                     "user": {"name": "aliyun8745841618", "email": ""}}).encode(), None)
    (tmp_path / "auth.v1.dat").write_bytes(b"v10" + nonce + sealed)
    (tmp_path / "Local State").write_text(json.dumps({"os_crypt": {"encrypted_key": b64(b"DPAPI" + dpapi_protect(key))}}),
                                             encoding="utf-8")
    (tmp_path / "auth.machine-id").write_text("mid-1", encoding="utf-8")
    cred = local.read_qoder(tmp_path, "intl")
    assert (cred["token"], cred["refresh_token"], cred["edition"], cred["machine_id"]) == ("q-token", "qr", "intl", "mid-1")
    assert cred["username"] == "aliyun8745841618"


def _chromium_v10(key: bytes, value: str, host_key: str) -> bytes:
    """造一条 Chromium v10 Cookie：前置 32 字节 host 哈希 + AES-GCM(nonce || 密文)。"""
    plain = hashlib.sha256(host_key.encode("utf-8")).digest() + value.encode("utf-8")
    nonce = os.urandom(12)
    return b"v10" + nonce + AESGCM(key).encrypt(nonce, plain, None)


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI 只在 Windows 上可用")
def test_import_doubao_work_reads_chromium_cookies(tmp_path):
    """豆包工作客户端（Chromium 内核）：从 Cookies 库解出 .doubao.com 的会话 Cookie，丢掉过期的与其它站点的。"""
    import sqlite3
    key = os.urandom(32)
    user_data = tmp_path / "User Data"
    profile = user_data / "Default"
    (profile / "Network").mkdir(parents=True)
    (user_data / "Local State").write_text(
        json.dumps({"os_crypt": {"encrypted_key": b64(b"DPAPI" + dpapi_protect(key))}}), encoding="utf-8")
    conn = sqlite3.connect(str(profile / "Network" / "Cookies"))
    conn.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, encrypted_value BLOB, expires_utc INTEGER)")
    future = int((time.time() + 30 * 86400) * 1e6) + 11644473600000000
    past = int((time.time() - 86400) * 1e6) + 11644473600000000
    rows = [
        (".doubao.com", "sessionid", "", _chromium_v10(key, "s-1", ".doubao.com"), future),
        (".doubao.com", "sid_guard", "", _chromium_v10(key, "g-1", ".doubao.com"), 0),
        (".doubao.com", "old_one", "", _chromium_v10(key, "old", ".doubao.com"), past),
        (".doubao.com", "ttwid", "", _chromium_v10(key, "not-session", ".doubao.com"), future),
        (".example.com", "sessionid", "", _chromium_v10(key, "other", ".example.com"), future),
    ]
    conn.executemany("INSERT INTO cookies VALUES (?,?,?,?,?)", rows)
    conn.commit()
    conn.close()

    (profile / "Preferences").write_text(json.dumps({"saman": {"last_user": {"user_name": "user_VsDVNZo7nE"}}}),
                                         encoding="utf-8")
    cred = local.read_doubao_work(profile)
    assert cred["edition"] == "cn" and cred["_label"] == "豆包工作（Default）"
    # 内部登录名 user_xxx 不是昵称：没拿到显示名时不写进 username，面板回退到别名
    assert "username" not in cred
    names = [part.split("=")[0].strip() for part in cred["cookie"].split(";")]
    assert names == ["sessionid", "sid_guard"]
    assert "s-1" in cred["cookie"] and "g-1" in cred["cookie"] and "old" not in cred["cookie"]


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI 只在 Windows 上可用")
def test_import_doubao_work_reports_empty_profile(tmp_path):
    """没有会话 Cookie 时给出可理解的提示，不抛底层异常。"""
    user_data = tmp_path / "User Data"
    profile = user_data / "Default"
    (profile / "Network").mkdir(parents=True)
    (user_data / "Local State").write_text(
        json.dumps({"os_crypt": {"encrypted_key": b64(b"DPAPI" + dpapi_protect(os.urandom(32)))}}), encoding="utf-8")
    conn = __import__("sqlite3").connect(str(profile / "Network" / "Cookies"))
    conn.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, encrypted_value BLOB, expires_utc INTEGER)")
    conn.commit()
    conn.close()
    with pytest.raises(local.LocalImportError, match="没有找到登录后的会话 Cookie"):
        local.read_doubao_work(profile)


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI 只在 Windows 上可用")
def test_doubao_work_lists_every_profile_with_its_account(tmp_path, monkeypatch):
    """豆包工作多配置（Default / Profile 2 …）：扫描按配置逐个列出账号名、uid 与是否当前激活。"""
    key = os.urandom(32)
    user_data = tmp_path / "DoubaoWork" / "User Data"
    profiles = {"Default": ("测飞的企鹅150", "user_VsDVNZo7nE", "4145634057916876", "s-150"),
                "Profile 2": ("最好的权威157", "536831148", "749227367479018", "s-157")}
    for name, (_dn, _un, _uid, value) in profiles.items():
        (user_data / name / "Network").mkdir(parents=True)
        conn = __import__("sqlite3").connect(str(user_data / name / "Network" / "Cookies"))
        conn.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, encrypted_value BLOB, expires_utc INTEGER)")
        conn.execute("INSERT INTO cookies VALUES (?,?,?,?,?)",
                     (".doubao.com", "sessionid", "", _chromium_v10(key, value, ".doubao.com"), 0))
        conn.commit()
        conn.close()
    (user_data / "Local State").write_text(json.dumps({
        "os_crypt": {"encrypted_key": b64(b"DPAPI" + dpapi_protect(key))},
        "profile": {"last_used": "Profile 2", "info_cache": {
            name: {"name": name, "saman": {"display_name": dn, "user_name": un, "user_id": uid}}
            for name, (dn, un, uid, _value) in profiles.items()}}}), encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    assert [p.name for p in local.doubao_work_profiles()] == ["Default", "Profile 2"]
    items = local.scan("doubao")
    assert [(i["ready"], i["label"]) for i in items] == [
        (True, "豆包工作（测飞的企鹅150）"), (True, "豆包工作（最好的权威157）")]
    assert "uid 4145634057916876" in items[0]["note"]
    assert "uid 749227367479018" in items[1]["note"] and "客户端当前激活配置" in items[1]["note"]
    assert "s-157" not in json.dumps(items)           # 扫描结果里不带 Cookie 值
    first, _edition, _label = local.credential_for("doubao", items[1]["source"])
    assert json.loads(first)["username"] == "最好的权威157"
    assert "sessionid=s-157" in json.loads(first)["cookie"]


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI 只在 Windows 上可用")
def test_read_doubao_work_falls_back_to_linked_profile_when_active_is_locked(tmp_path, monkeypatch):
    """当前激活配置的 Cookie 库被客户端独占（PermissionError）：改用同账号内嵌配置（aha）里的那一份。"""
    key = os.urandom(32)
    user_data = tmp_path / "DoubaoWork" / "User Data"
    owner = user_data / "Profile 2"
    linked = user_data / "aha" / "users" / "57e6a571" / "profile_ai_explorer"
    for profile, value in ((owner, "s-owner"), (linked, "s-linked")):
        (profile / "Network").mkdir(parents=True)
        conn = __import__("sqlite3").connect(str(profile / "Network" / "Cookies"))
        conn.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, encrypted_value BLOB, expires_utc INTEGER)")
        conn.execute("INSERT INTO cookies VALUES (?,?,?,?,?)",
                     (".doubao.com", "sessionid", "", _chromium_v10(key, value, ".doubao.com"), 0))
        conn.commit()
        conn.close()
    saman = {"display_name": "最好的权威157", "user_name": "536831148", "user_id": "749227367479018"}
    (user_data / "Local State").write_text(json.dumps({
        "os_crypt": {"encrypted_key": b64(b"DPAPI" + dpapi_protect(key))},
        "profile": {"last_used": "Profile 2", "info_cache": {
            "Profile 2": {"name": "最好的权威157", "saman": saman},
            "aha\\users\\57e6a571\\profile_ai_explorer": {"name": "最好的权威157", "saman": saman}}}}),
        encoding="utf-8")
    real_rows = local._doubao_work_store_rows

    def locked_owner(store):
        if Path(store) == owner:
            raise PermissionError(13, "used by another process")
        return real_rows(store)

    monkeypatch.setattr(local, "_doubao_work_store_rows", locked_owner)
    cred = local.read_doubao_work(owner)
    assert cred["_label"] == "豆包工作（最好的权威157）" and cred["username"] == "最好的权威157"
    assert "sessionid=s-linked" in cred["cookie"] and "s-owner" not in cred["cookie"]
    assert "被客户端占用" in cred["_note"] and "profile_ai_explorer" in cred["_note"]


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI 只在 Windows 上可用")
def test_read_doubao_work_explains_locked_profile_without_linked_copy(tmp_path, monkeypatch):
    """整份账号都没有可读副本时，报清楚是客户端独占占用、该怎么解，而不是底层的 PermissionError。"""
    key = os.urandom(32)
    user_data = tmp_path / "DoubaoWork" / "User Data"
    profile = user_data / "Profile 2"
    (profile / "Network").mkdir(parents=True)
    conn = __import__("sqlite3").connect(str(profile / "Network" / "Cookies"))
    conn.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, encrypted_value BLOB, expires_utc INTEGER)")
    conn.commit()
    conn.close()
    (user_data / "Local State").write_text(json.dumps({
        "os_crypt": {"encrypted_key": b64(b"DPAPI" + dpapi_protect(key))},
        "profile": {"last_used": "Profile 2", "info_cache": {
            "Profile 2": {"saman": {"display_name": "最好的权威157", "user_id": "749227367479018"}}}}}),
        encoding="utf-8")

    def locked(_store):
        raise PermissionError(13, "used by another process")

    monkeypatch.setattr(local, "_doubao_work_store_rows", locked)
    with pytest.raises(local.LocalImportError, match="独占"):
        local.read_doubao_work(profile)


def test_doubao_metadata_allows_local_import():
    from app.adapters import registry
    assert "doubao" in local.PLATFORMS and registry.get_platform("doubao")["local_import"] is True


def test_workbuddy_auth_files_prefers_new_home_auth_dir(tmp_path, monkeypatch):
    """5.13 起 auth 迁到 ~/.workbuddy/auth：同名文件取最近修改的那份，旧目录过期文件不再列出；sidecar 不算登录态。"""
    legacy, new = tmp_path / "legacy", tmp_path / "home_auth"
    legacy.mkdir()
    new.mkdir()
    old_file = legacy / "workbuddy-desktop.info"
    old_file.write_text("{}", encoding="utf-8")
    new_file = new / "workbuddy-desktop.info"
    new_file.write_text("{}", encoding="utf-8")
    os.utime(old_file, (1000, 1000))
    os.utime(new_file, (2000, 2000))
    ai_file = legacy / "workbuddy-desktop-ai.info"
    ai_file.write_text("{}", encoding="utf-8")
    (new / "workbuddy-desktop.info.5d63bdd69323e571.observation.json").write_text("{}", encoding="utf-8")
    (legacy / "workbuddy-desktop.info.logout-origin.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(local, "_workbuddy_auth_dirs", lambda: [legacy, new])
    files = local.workbuddy_auth_files()
    assert new_file in files and ai_file in files
    assert old_file not in files
    assert all("observation" not in p.name and "logout-origin" not in p.name for p in files)


def test_loomy_daily_grant_expires_today_and_permanent_never():
    """Loomy 每日赠送积分当天不清零就作废（挂今天到期），永久积分不挂到期；每日积分用完不挂。"""
    from app import config
    from app.adapters import loomy
    info = loomy.points_of({"permanent": 6254, "daily": 5000,
                            "dailyCheckIn": {"status": "claimed", "amount": 5000}})
    daily = next(p for p in info["packages"] if p["package_type"] == "每日赠送积分")
    perm = next(p for p in info["packages"] if p["package_type"] == "永久积分")
    assert daily["expire_at"] == config.today().isoformat()
    assert perm["expire_at"] == ""
    assert loomy._expiry_groups(info["packages"]) == [
        {"expire_at": config.today().isoformat(), "points": 5000, "label": "每日赠送积分"}]
    spent = loomy.points_of({"permanent": 6254, "daily": 0,
                            "dailyCheckIn": {"status": "claimed", "amount": 5000}})
    assert next(p for p in spent["packages"] if p["package_type"] == "每日赠送积分")["expire_at"] == ""
    assert loomy._expiry_groups(spent["packages"]) == []


def test_raccoon_bill_expiries_share_the_daily_pool():
    """小浣熊积分批次：每日批次只分每日积分池（少掉的是花掉的），其余批次分开摊；没到期时间的批次不挂日期。"""
    from datetime import datetime, timedelta, timezone
    from app.adapters.session_quota import XiaoHuanXiongAdapter
    tz = timezone(timedelta(hours=8))
    today = datetime.now(tz).date()
    d0 = (today + timedelta(days=0)).isoformat() + "T23:59:59+08:00"
    d1 = (today + timedelta(days=1)).isoformat() + "T23:59:59+08:00"
    bills = [{"points": 300, "expire_at": d0, "biz_type": "daily_grant"},
             {"points": 300, "expire_at": d1, "biz_type": "daily_grant"},
             {"points": 5000, "expire_at": "", "biz_type": "reward_grant"}]
    out = XiaoHuanXiongAdapter._bill_expiries(bills, 554, 554)
    assert out == [{"expire_at": today.isoformat(), "points": 254, "label": "积分批次到期"},
                   {"expire_at": (today + timedelta(days=1)).isoformat(), "points": 300, "label": "积分批次到期"}]
    # 平台没报每日积分池：所有批次一起按余额摊（先到期的先花掉）
    out2 = XiaoHuanXiongAdapter._bill_expiries(bills, 400, None)
    assert out2 == [{"expire_at": today.isoformat(), "points": 100, "label": "积分批次到期"},
                    {"expire_at": (today + timedelta(days=1)).isoformat(), "points": 300, "label": "积分批次到期"}]
