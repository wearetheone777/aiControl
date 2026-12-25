"""CodeArts / OfficeAce 华为云 OAuth 续期 + OfficeAce 云端签到 + magpie 凭据桥接（本地回放）。"""
import base64
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature  # noqa: E402
from cryptography.hazmat.primitives import hashes  # noqa: E402
from helpers import Fake  # noqa: E402

from app.adapters import codearts, huawei_oauth as ho, magpie_bridge as bridge, officeace  # noqa: E402
from app.adapters.factory import get_adapter  # noqa: E402
from app.adapters.http import JsonClient  # noqa: E402


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _jwk():
    key = ec.generate_private_key(ec.SECP256R1())
    nums = key.private_numbers()
    pub = nums.public_numbers
    size = 32
    return {
        "kty": "EC", "crv": "P-256",
        "x": _b64(pub.x.to_bytes(size, "big")), "y": _b64(pub.y.to_bytes(size, "big")),
        "d": _b64(nums.private_value.to_bytes(size, "big")),
    }


STS = ("POST", "/v1/oauth2/tokens")
DELIVERY = ("GET", "/v1/ops/delivery")
STATS = ("GET", "/snap-manager/v1/statistics/plugin")
SUB = ("GET", "/v1/subscription")
CLAIM = ("POST", "/v1/subscription/bonus/claim")
OK = {"code": 0, "message": "success", "data": []}
STATS_OK = {"metrics": [{"name": "usageTotalPackageCredit", "value": 50,
                         "package_credit_amount": 1000, "package_credit_used": 950,
                         "package_credit_remain": 50}]}
TOKEN_OK = {"credentials": {"access_key_id": "NEWAK", "secret_access_key": "NEWSK",
                            "security_token": "NEWST",
                            "expiration": "2099-01-01T00:00:00.000Z"},
            "refresh_token": "NEWREFRESH"}


def test_dpop_jws_is_es256_and_verifiable():
    jwk = _jwk()
    token = ho.dpop_jws(jwk, "POST", ho.STS_TOKEN_ENDPOINT, now=1700000000)
    head, payload, sig = token.split(".")
    h = json.loads(base64.urlsafe_b64decode(head + "=="))
    assert h["alg"] == "ES256" and h["typ"] == "dpop+jwt" and h["jwk"]["x"] == jwk["x"]
    assert "d" not in h["jwk"]
    body = json.loads(base64.urlsafe_b64decode(payload + "=="))
    assert body["htm"] == "POST" and body["htu"] == ho.STS_TOKEN_ENDPOINT and body["iat"] == 1700000000
    raw = base64.urlsafe_b64decode(sig + "==")
    assert len(raw) == 64
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    pub = ec.EllipticCurvePublicNumbers(
        int.from_bytes(base64.urlsafe_b64decode(jwk["x"] + "=="), "big"),
        int.from_bytes(base64.urlsafe_b64decode(jwk["y"] + "=="), "big"),
        ec.SECP256R1()).public_key()
    pub.verify(der, (head + "." + payload).encode(), ec.ECDSA(hashes.SHA256()))


def test_refresh_token_success_and_permanent_failure():
    fake = Fake({STS: [(200, TOKEN_OK)]})
    out = ho.refresh_huawei_token(JsonClient(fake), refresh_token="OLD", client_id="codearts-agent",
                                  code_verifier="verifier", dpop_private_key_jwk=_jwk())
    assert out["access_key_id"] == "NEWAK" and out["secret_access_key"] == "NEWSK"
    assert out["security_token"] == "NEWST" and out["refresh_token"] == "NEWREFRESH"
    assert ho.parse_timestamp(out["expires_at"]) > 0
    req = fake.requests[0]
    assert req[3]["dpop"].count(".") == 2
    body = req[4].decode()
    assert "grant_type=refresh_token" in body and "client_id=codearts-agent" in body and "code_verifier=verifier" in body
    assert "refresh_token=OLD" in body

    dead = Fake({STS: [(400, {"error": "invalid_grant", "error_description": "STS5.1806 refresh token has been used"})]})
    try:
        ho.refresh_huawei_token(JsonClient(dead), refresh_token="OLD", client_id="codearts-agent",
                                code_verifier="verifier", dpop_private_key_jwk=_jwk())
        assert False, "should raise"
    except ho.RefreshError as e:
        assert e.permanent is True


def _codearts_cred(**over):
    cred = {"ak": "OLD_AK", "sk": "OLD_SK", "security_token": "OLD_ST",
            "expires_at": "2020-01-01T00:00:00.000Z", "refresh_token": "OLDREFRESH",
            "code_verifier": "verifier", "dpop_private_key_jwk": _jwk(), "uid": "u-1",
            "oauth_client": "codearts-agent"}
    cred.update(over)
    return cred


def test_codearts_near_expiry_auto_refresh_then_signs_with_new_key():
    fake = Fake({STS: [(200, TOKEN_OK)], DELIVERY: [(200, OK)], STATS: [(200, STATS_OK)]})
    adapter = get_adapter("codearts", credential=json.dumps(_codearts_cred()), transport=fake)
    res = adapter.probe()
    assert res.result == "inactive"
    assert fake.requests[0][1] == "sts.cn-north-4.myhuaweicloud.com"
    upd = res.detail["credential_update"]
    assert upd["ak"] == "NEWAK" and upd["sk"] == "NEWSK" and upd["security_token"] == "NEWST"
    assert upd["refresh_token"] == "NEWREFRESH" and upd["expires_at"].startswith("2099-01-01")
    # 后面请求用新 AK 签名
    assert "Access=NEWAK" in fake.requests[1][3]["authorization"]


def test_codearts_manual_refresh_and_dead_token():
    fake = Fake({STS: [(200, TOKEN_OK)]})
    adapter = get_adapter("codearts", credential=json.dumps(_codearts_cred(expires_at="2099-01-01T00:00:00.000Z")),
                          transport=fake)
    res = adapter.refresh()
    assert res.result == "ok" and res.detail["credential_update"]["ak"] == "NEWAK"
    dead = get_adapter("codearts", credential=json.dumps(_codearts_cred(
        expires_at="2099-01-01T00:00:00.000Z")), transport=Fake({STS: [(400, {"error": "invalid_grant"})]}))
    res2 = dead.refresh()
    assert res2.result == "no_session" and res2.session_valid is False


def _oa_cloud_cred(**over):
    cred = {"ak": "HST_AK", "sk": "HST_SK", "security_token": "HST_ST",
            "expires_at": "2099-01-01T00:00:00.000Z", "refresh_token": "REFRESH",
            "code_verifier": "verifier", "dpop_private_key_jwk": _jwk(),
            "uid": "dom-1", "account_id": "dom-1", "oauth_client": "codearts-agent"}
    cred.update(over)
    return cred


SUB_BODY = {
    "skus": [{"sku_name": "个人体验版", "sku_code": "officeace.personal.package",
              "quotas": [{"sku_attr_code": "officeace_points", "sku_value": 350,
                          "current_value": 19.765, "expired_time": "2099-01-01T00:00:00Z"}]}],
    "bonus_skus": [{"activity_name": "每日签到有礼", "points": 50, "current_value": 0,
                    "effective_time": "2026-12-24T00:00:00Z", "expired_time": "2026-12-24T23:59:59Z"},
                   {"activity_name": "新用户专属福利", "points": 300, "current_value": 19.765,
                    "effective_time": "2026-12-17T15:02:54Z", "expired_time": "2099-01-16T15:02:54Z"}],
}


def test_officeace_cloud_probe_balance_signature_headers():
    fake = Fake({SUB: [(200, SUB_BODY)]})
    adapter = get_adapter("officeace", credential=json.dumps(_oa_cloud_cred()), transport=fake)
    res = adapter.probe()
    assert res.result == "ok" and res.detail["plan"] == "个人体验版"
    headers = fake.headers(0)
    assert headers["authorization"].startswith("V11-HMAC-SHA256 Credential=HST_AK/")
    assert headers["x-subscription-type"] == "v2" and headers["x-security-token"] == "HST_ST"
    assert fake.requests[0][1] == "officeace.cn-southwest-2.huaweicloud-agentarts.com"
    bal = adapter.balance()
    # 批次六条目 2：已过期赠分包不计入可用余额口径。
    # SUB_BODY 里「每日签到有礼 50 分」的 expired_time=2026-12-24T23:59:59Z，
    # 在 2026-12-25 已过期：平台对过期包的剩余点数不再可用，应从 total/remaining
    # 中剔除（否则面板会把不可用的 50 分计入余额，用户去用会被平台拒绝）。
    # 因此期望值为 650/610（350 套餐剩余 + 300 新用户福利剩余），而非过期前的 700/660。
    assert bal.result == "ok" and bal.points_after == 610
    assert bal.detail["total_points"] == 650 and round(bal.detail["used_points"], 3) == 39.53
    assert bal.detail["plan"] == "个人体验版" and len(bal.detail["packages"]) == 3


def test_officeace_cloud_checkin_claimed_already_and_no_package():
    fake = Fake({CLAIM: [(200, {"bonus_skus": [{"activity_name": "每日签到有礼", "points": 50}]})],
                 SUB: [(200, SUB_BODY)]})
    adapter = get_adapter("officeace", credential=json.dumps(_oa_cloud_cred()), transport=fake)
    res = adapter.checkin()
    assert (res.result, res.gained_points) == ("ok", 50) and "每日签到有礼 +50" in res.message
    assert fake.requests[0][0] == "POST" and fake.requests[0][2] == "/v1/subscription/bonus/claim"
    assert fake.headers(0)["content-type"] == "application/json;charset=utf8"

    fake2 = Fake({CLAIM: [(200, {"bonus_skus": []})]})
    res2 = get_adapter("officeace", credential=json.dumps(_oa_cloud_cred()), transport=fake2).checkin()
    assert res2.result == "already"

    fake3 = Fake({CLAIM: [(403, {"error_code": "OfficeAce.11020604", "error_msg": "未订购套餐"})]})
    res3 = get_adapter("officeace", credential=json.dumps(_oa_cloud_cred()), transport=fake3).checkin()
    assert (res3.result, res3.code) == ("inactive", "no_package")


def test_officeace_cloud_refresh_uses_office_oauth_client():
    fake = Fake({STS: [(200, TOKEN_OK)], SUB: [(200, SUB_BODY)]})
    adapter = get_adapter("officeace", credential=json.dumps(_oa_cloud_cred(
        expires_at="2020-01-01T00:00:00.000Z", oauth_client="pdp5_for_agentarts")), transport=fake)
    res = adapter.probe()
    assert res.result == "ok"
    assert fake.requests[0][1] == "sts.cn-north-4.myhuaweicloud.com"
    assert "client_id=pdp5_for_agentarts" in fake.requests[0][4].decode()
    assert fake.requests[1][1] == "officeace.cn-southwest-2.huaweicloud-agentarts.com"
    upd = res.detail["credential_update"]
    assert upd["ak"] == "NEWAK" and upd["refresh_token"] == "NEWREFRESH"


def test_magpie_bridge_adopt_and_mirror_roundtrip(tmp_path, monkeypatch):
    path = tmp_path / "plugin-auth.json"
    jwk = _jwk()
    entry_codearts = {"type": "oauth", "refresh": "R1", "expires": 1798051954096, "accountId": "iam::u1", "uid": "iam::u1",
                      "access": json.dumps({"access_key_id": "AK1", "secret_access_key": "SK1",
                                            "security_token": "ST1", "expires_at": "2026-12-24T02:52:34.096Z",
                                            "refresh_token": "R1", "code_verifier": "v1",
                                            "dpop_private_key_jwk": jwk, "oauth_client": "codearts-agent",
                                            "session_id": "s1", "user_phone": "15000000000"})}
    entry_office = {"type": "oauth", "refresh": "R2", "expires": 1798050133044, "accountId": "dom-2", "uid": "dom-2",
                    "access": json.dumps({"access": "AK2", "secret": "SK2", "securityToken": "ST2",
                                          "expiresAt": "2026-12-24T02:22:13.044Z", "refreshToken": "R2",
                                          "codeVerifier": "v2", "dpopPrivateJwk": jwk,
                                          "oauth_client": "codearts-agent", "session_id": "s2",
                                          "user_phone": "15000000001", "modelAppKey": "mk", "modelAppSecret": "ms"})}
    path.write_text(json.dumps({"codearts#a": entry_codearts, "officeace#a": entry_office, "keep": {"x": 1}}),
                    encoding="utf-8")
    monkeypatch.setenv("AICTRL_MAGPIE_AUTH", str(path))
    cred = bridge.entry_to_credential("codearts", "codearts#a", entry_codearts)
    assert cred["ak"] == "AK1" and cred["sk"] == "SK1" and cred["refresh_token"] == "R1"
    assert cred["uid"] == "iam::u1" and cred["magpie_key"] == "codearts#a"
    adopted = bridge.adopt_from_magpie("codearts", {"magpie_key": "codearts#a", "refresh_token": "R0",
                                                    "expires_at": "2026-12-23T18:00:00.000Z"})
    assert adopted and adopted["refresh_token"] == "R1"
    assert bridge.adopt_from_magpie("codearts", {"magpie_key": "codearts#a", "refresh_token": "R1",
                                                 "expires_at": "2099-01-01T00:00:00.000Z"}) is None
    new_cred = {**cred, "ak": "AK9", "sk": "SK9", "security_token": "ST9", "refresh_token": "R9",
                "expires_at": "2026-12-24T03:30:00.000Z"}
    assert bridge.mirror_to_magpie("codearts", new_cred) is True
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["keep"] == {"x": 1}
    acc = json.loads(data["codearts#a"]["access"])
    assert acc["access_key_id"] == "AK9" and acc["refresh_token"] == "R9" and data["codearts#a"]["refresh"] == "R9"
    assert acc["user_phone"] == "15000000000" and data["codearts#a"]["uid"] == "iam::u1"

    oc = bridge.entry_to_credential("officeace", "officeace#a", entry_office)
    assert oc["ak"] == "AK2" and oc["sk"] == "SK2" and oc["security_token"] == "ST2"
    assert oc["refresh_token"] == "R2" and oc["model_app_key"] == "mk"
    assert bridge.mirror_to_magpie("officeace", {**oc, "ak": "AK8", "security_token": "ST8"}) is True
    oa_acc = json.loads(json.loads(path.read_text(encoding="utf-8"))["officeace#a"]["access"])
    assert oa_acc["access"] == "AK8" and oa_acc["secret"] == "SK2" and oa_acc["securityToken"] == "ST8"
    assert oa_acc["modelAppKey"] == "mk" and oa_acc["accountId"] == "dom-2"
