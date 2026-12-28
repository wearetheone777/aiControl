"""华为云首授权：授权码 + PKCE + DPoP + 本机回环回调（CodeArts 与 OfficeAce 共用一条链路）。

全部本地回放：STS 走 helpers.Fake 假传输，回环回调由测试自己 GET 本机 127.0.0.1 上那个端口，
不打华为云任何真实接口，也不开浏览器（open_browser 换成空函数）。
"""
import base64
import hashlib
import json
import os
import socket
import urllib.error
import urllib.request
import urllib.parse

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

from helpers import Fake  # noqa: E402

from app.adapters import huawei_oauth as ho  # noqa: E402
from app.adapters import registry  # noqa: E402
from app.adapters.factory import get_adapter  # noqa: E402
from app.logins import huawei as hwl  # noqa: E402
from app.logins.base import FAILED, OK, LoginError  # noqa: E402

STS = ("POST", "/v1/oauth2/tokens")
TOKEN_OK = {"credentials": {"access_key_id": "HWAUTH_AK", "secret_access_key": "HWAUTH_SK",
                            "security_token": "HWAUTH_ST",
                            "expiration": "2099-01-01T00:00:00.000Z"},
            "refresh_token": "HWAUTH_REFRESH"}


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _form(fake: Fake, index: int = 0) -> dict:
    return dict(urllib.parse.parse_qsl(fake.requests[index][4].decode("utf-8")))


def _free_port() -> int:
    """借系统要一个当前空闲的端口（拿来当"换端口"的第二个候选）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _occupied_port() -> tuple[int, socket.socket]:
    """占住一个端口，返回 (端口, 还开着的那只 socket)，用完由调用方关。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    return sock.getsockname()[1], sock


def _hit(url: str) -> tuple[int, str]:
    """模拟浏览器回到本机回调；4xx 也把响应体读回来。"""
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def _started_flow(transport=None, ports=None) -> hwl.HuaweiCloudLoginFlow:
    flow = hwl.HuaweiCloudLoginFlow("codearts", transport=transport, open_browser=lambda url: None,
                                    ports=ports or [_free_port()])
    flow.start()
    return flow


def test_pkce_and_dpop_follow_the_spec():
    """①PKCE / DPoP 参数合规范：challenge = S256(base64url)，DPoP 带 htm/htu/jti/iat。"""
    verifier, challenge = ho.generate_pkce_pair()
    assert 43 <= len(verifier) <= 128
    assert set(verifier) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
    assert challenge == _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    assert "=" not in challenge
    assert ho.generate_pkce_pair()[0] != verifier          # 每次都不一样

    jwk = ho.generate_dpop_key()
    assert jwk["kty"] == "EC" and jwk["crv"] == "P-256" and len(jwk["d"]) == 43

    url = ho.build_authorize_url(client_id=ho.CODEARTS_CLIENT_ID, port=10086,
                                 code_challenge=challenge, state="st-1")
    parts = urllib.parse.urlsplit(url)
    assert parts.scheme == "https" and parts.netloc == "codearts.huaweicloud.com"
    assert parts.path.endswith("/portal/authorize")
    query = dict(urllib.parse.parse_qsl(parts.query))
    assert query["client_id"] == ho.CODEARTS_CLIENT_ID == "codearts-agent"
    assert query["uri_scheme"] == ho.CODEARTS_CLIENT_ID
    assert query["port"] == "10086"
    assert query["code_challenge"] == challenge and query["code_challenge_method"].upper().startswith("S")
    assert query["state"] == "st-1"
    assert query["plugin-name"] == "snap_AIIDE" and query["plugin-version"] == "5.2.0"
    assert len(query["ticket_id"]) == 64

    now = 1_800_000_000
    proof = ho.dpop_jws(jwk, "POST", ho.STS_TOKEN_ENDPOINT, now=now)
    head, payload, sig = proof.split(".")
    header = json.loads(base64.urlsafe_b64decode(head + "=="))
    claims = json.loads(base64.urlsafe_b64decode(payload + "=="))
    assert header["alg"] == "ES256" and header["typ"] == "dpop+jwt" and "d" not in header["jwk"]
    assert claims["htm"] == "POST" and claims["htu"] == ho.STS_TOKEN_ENDPOINT
    assert claims["iat"] == now and len(claims["jti"]) == 32
    assert json.loads(base64.urlsafe_b64decode(ho.dpop_jws(jwk, "POST", ho.STS_TOKEN_ENDPOINT,
                                                          now=now).split(".")[1] + "=="))["jti"] != claims["jti"]
    assert len(base64.urlsafe_b64decode(sig + "==")) == 64


def test_loopback_callback_exchanges_code_and_stores_full_credential():
    """②回环收到 code → 换 token → 凭据形状正确（含续期要用的 verifier / DPoP 私钥 / oauth_client）。"""
    fake = Fake({STS: [(200, TOKEN_OK)]})
    flow = _started_flow(fake)
    try:
        assert flow.port >= ho.MIN_CALLBACK_PORT
        status, page = _hit(f"{flow.callback_url}?code=THE_CODE&state={flow.state}")
        assert status == 200 and "授权完成" in page
        result = flow.poll()
    finally:
        flow.close()

    assert result["status"] == OK
    cred = result["credential"]
    assert cred["mode"] == "cloud"
    assert (cred["ak"], cred["sk"], cred["security_token"]) == ("HWAUTH_AK", "HWAUTH_SK", "HWAUTH_ST")
    assert cred["refresh_token"] == "HWAUTH_REFRESH"
    assert cred["expires_at"].startswith("2099-01-01")
    assert cred["code_verifier"] == flow.verifier
    assert cred["dpop_private_key_jwk"] == flow.dpop_jwk
    assert cred["oauth_client"] == ho.CODEARTS_CLIENT_ID

    form = _form(fake)
    assert form["grant_type"] == "authorization_code" and form["code"] == "THE_CODE"
    assert form["code_verifier"] == flow.verifier
    assert form["client_id"] == ho.CODEARTS_CLIENT_ID
    assert form["redirect_uri"] == f"http://127.0.0.1:{flow.port}/oauth/callback"
    assert fake.headers(0)["dpop"].count(".") == 2

    # 落库形状直接能喂适配器：OfficeAce 认出是云端（有签到），AK/SK 都到位
    adapter = get_adapter("officeace", json.dumps(cred))
    adapter.prepare()
    assert adapter.mode == "cloud"
    assert (adapter.ak, adapter.sk, adapter.security_token) == ("HWAUTH_AK", "HWAUTH_SK", "HWAUTH_ST")


def test_state_mismatch_is_rejected():
    """③回调的 state 与本次授权不一致：直接拒，且不再拿它去换令牌。"""
    fake = Fake({STS: [(200, TOKEN_OK)]})
    flow = _started_flow(fake)
    try:
        status, page = _hit(f"{flow.callback_url}?code=THE_CODE&state=someone-else")
        assert status == 400 and "state" in page
        result = flow.poll()
    finally:
        flow.close()
    assert result["status"] == FAILED
    assert result["message"] == hwl.STATE_MISMATCH_MESSAGE
    assert "state" in result["message"]
    assert fake.requests == []                      # 一个令牌请求都没发

    # 从地址栏粘回来的链接同样要过 state 校验
    other = hwl.HuaweiCloudLoginFlow("officeace", transport=fake, open_browser=lambda url: None)
    other.start()
    try:
        with pytest.raises(LoginError) as caught:
            other.submit(f"http://127.0.0.1:{other.port}/oauth/callback?code=C&state=nope")
    finally:
        other.close()
    assert str(caught.value) == hwl.STATE_MISMATCH_MESSAGE
    assert fake.requests == []


def test_port_busy_switches_to_another_port():
    """④端口被占：换到下一个 ≥10000 的空闲端口；候选全占才报可操作的文案。"""
    busy_port, holder = _occupied_port()
    try:
        spare = _free_port()
        flow = _started_flow(ports=[busy_port, spare])
        try:
            assert flow.port != busy_port and flow.port >= ho.MIN_CALLBACK_PORT
            assert flow.port_busy >= 1
        finally:
            flow.close()
        with pytest.raises(LoginError) as caught:
            hwl.bind_callback(lambda: object(), ports=[busy_port], tries=3)
        assert str(caught.value) == hwl.PORT_BUSY_MESSAGE
        assert "10000" in str(caught.value) and "占用" in str(caught.value)
    finally:
        holder.close()


def test_manual_ak_sk_credential_still_works():
    """⑤老的 AK/SK 手填路径还在：两家平台都保留字段，凭据照旧能准备成云端账号。"""
    for platform in ("codearts", "officeace"):
        keys = [f["key"] for f in registry.PLATFORMS[platform]["fields"]]
        assert "ak" in keys and "sk" in keys
        assert registry.PLATFORMS[platform]["login"]["kind"] == "oauth"

    fake = Fake({("GET", "/v1/ops/delivery"): [(200, {"code": 0, "data": []})]})
    ca = get_adapter("codearts", json.dumps({"ak": "AK", "sk": "SK", "security_token": "ST"}), transport=fake)
    ca.prepare()
    assert (ca.ak, ca.sk, ca.security_token) == ("AK", "SK", "ST")
    assert ca._signed("GET", "/v1/ops/delivery").status == 200
    assert "SDK-HMAC-SHA256" in fake.headers(0)["authorization"]

    oa = get_adapter("officeace", json.dumps({"ak": "AK", "sk": "SK", "security_token": "ST"}))
    oa.prepare()
    assert oa.mode == "cloud" and (oa.ak, oa.sk, oa.security_token) == ("AK", "SK", "ST")


def test_providers_differ_only_by_provider_parameter():
    """⑥两家只差 provider 参数：同一条链路、同一个 OAuth 客户端、同样的凭据形状。"""
    fake = Fake({STS: [(200, TOKEN_OK)]})
    flows = {}
    for provider in ("codearts", "officeace"):
        flow = hwl.HuaweiCloudLoginFlow(provider, transport=fake, open_browser=lambda url: None,
                                        ports=[_free_port()])
        flow.start()
        flows[provider] = flow
    try:
        code, oa = flows["codearts"], flows["officeace"]
        assert (code.platform, oa.platform) == ("codearts", "officeace")
        assert code.label != oa.label
        assert code.client_id == oa.client_id == ho.CODEARTS_CLIENT_ID
        a, b = urllib.parse.urlsplit(code.url), urllib.parse.urlsplit(oa.url)
        assert (a.scheme, a.netloc, a.path) == (b.scheme, b.netloc, b.path)
        qa, qb = dict(urllib.parse.parse_qsl(a.query)), dict(urllib.parse.parse_qsl(b.query))
        assert set(qa) == set(qb)
        assert {k for k in qa if qa[k] != qb[k]} == {"port", "code_challenge", "state", "ticket_id"}

        results = {}
        for provider, flow in flows.items():
            _hit(f"{flow.callback_url}?code=CODE_{provider}&state={flow.state}")
            results[provider] = flow.poll()
    finally:
        for flow in flows.values():
            flow.close()
    assert results["codearts"]["status"] == results["officeace"]["status"] == OK
    assert sorted(results["codearts"]["credential"]) == sorted(results["officeace"]["credential"])

    with pytest.raises(LoginError):
        hwl.HuaweiCloudLoginFlow("minimax")

    # 面板点「浏览器登录」走的就是这条：login_service 按平台名造同一条流程（这里只造不 start，
    # 不占端口也不开浏览器）
    from app.services import login_service
    for platform in ("codearts", "officeace"):
        built = login_service.build_flow(platform)
        assert isinstance(built, hwl.HuaweiCloudLoginFlow) and built.platform == platform
