"""华为云 OAuth（STS 临时凭据）续期与 OfficeAce V11-HMAC 签名。

CodeArts 与 OfficeAce 共用同一个华为云 IAM 账号体系：
  * STS 临时凭据 {access_key_id, secret_access_key, security_token, expiration} 约 1 小时有效；
  * refresh_token 一次性轮换（STS5.1806 = 已使用），续期要带 PKCE code_verifier 与 DPoP ES256 证明；
  * OfficeAce 的订阅接口用 V11-HMAC-SHA256 签名（派生密钥 + x-subscription-type: v2）。

这里只放纯算法与协议：不依赖 aiControl 的数据库/配置，方便单测回放。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from datetime import datetime, timezone
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

STS_TOKEN_ENDPOINT = "https://sts.cn-north-4.myhuaweicloud.com/v1/oauth2/tokens"
CODEARTS_CLIENT_ID = "codearts-agent"
OFFICEACE_CLIENT_ID = "pdp5_for_agentarts"

OFFICEACE_SUBSCRIPTION_BASE = "https://officeace.cn-southwest-2.huaweicloud-agentarts.com"
OFFICEACE_SUBSCRIPTION_PATH = "/v1/subscription"
OFFICEACE_BONUS_CLAIM_PATH = "/v1/subscription/bonus/claim"
OFFICEACE_REGION = "cn-southwest-2"
OFFICEACE_SERVICE = "apic"

REFRESH_LEAD_SECONDS = 20 * 60
_DEAD_REFRESH_RE = re.compile(r"ExpiredRefreshToken|STS5\.1806|invalid refresh token|refresh token has been used", re.I)


class RefreshError(Exception):
    """续期失败。permanent=True 表示 refresh_token 已失效/已被花掉，只能重新登录。"""

    def __init__(self, message: str, permanent: bool = False):
        super().__init__(message)
        self.permanent = permanent


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(text: str) -> bytes:
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode((text.replace("-", "+").replace("_", "/") + pad).encode("ascii"))


def parse_timestamp(value) -> float | None:
    """ISO 字符串 / 秒 / 毫秒 → unix 秒；认不出返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        if num <= 0:
            return None
        return num / 1000.0 if num > 1e11 else num
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return parse_timestamp(float(text))
    try:
        cleaned = text.replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def iso_utc(value) -> str:
    """ISO / 秒 / 毫秒 → 2026-12-24T02:52:34.096Z；认不出返回原样字符串。"""
    ts = parse_timestamp(value)
    if ts is None:
        return str(value or "")
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def _jwk_public(jwk: dict) -> dict:
    return {"kty": jwk.get("kty") or "EC", "crv": jwk.get("crv") or "P-256",
            "x": jwk.get("x"), "y": jwk.get("y")}


def _private_key(jwk: dict):
    if not isinstance(jwk, dict) or not all(k in jwk for k in ("x", "y", "d")):
        raise RefreshError("DPoP 私钥不完整（缺 x/y/d）", permanent=True)
    x = int.from_bytes(_b64url_decode(jwk["x"]), "big")
    y = int.from_bytes(_b64url_decode(jwk["y"]), "big")
    d = int.from_bytes(_b64url_decode(jwk["d"]), "big")
    pub = ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1())
    return ec.EllipticCurvePrivateNumbers(d, pub).private_key()


def dpop_jws(private_jwk: dict, method: str, url: str, now: int | None = None) -> str:
    """ES256 DPoP 证明（htm/htu/iat/jti），JWS 签名格式 r||s。"""
    header = {"alg": "ES256", "typ": "dpop+jwt", "jwk": _jwk_public(private_jwk)}
    payload = {"htm": method.upper(), "htu": url, "iat": int(now if now is not None else time.time()),
               "jti": secrets.token_hex(16)}
    signing_input = (_b64url(json.dumps(header, separators=(",", ":")).encode("utf-8")) + "." +
                     _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8")))
    der = _private_key(private_jwk).sign(signing_input.encode("ascii"), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    raw = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return signing_input + "." + _b64url(raw)


def refresh_huawei_token(http, *, refresh_token: str, client_id: str, code_verifier: str = "",
                         dpop_private_key_jwk: dict | None = None) -> dict:
    """用一次性 refresh_token 换新的 STS 临时凭据；http 需提供 request(method, url, headers, form=...).

    返回新的凭据片段（含续期后的 refresh_token，若 STS 没回新值就沿用旧的）。
    失败抛 RefreshError；permanent=True 只能重新登录。
    """
    token = str(refresh_token or "").strip()
    if not token:
        raise RefreshError("缺少 refresh_token", permanent=True)
    if not dpop_private_key_jwk:
        raise RefreshError("缺少 DPoP 私钥（dpop_private_key_jwk）", permanent=True)
    try:
        proof = dpop_jws(dpop_private_key_jwk, "POST", STS_TOKEN_ENDPOINT)
    except RefreshError:
        raise
    except Exception as e:
        raise RefreshError(f"DPoP 签名失败：{type(e).__name__}: {e}", permanent=True) from None
    form = {"grant_type": "refresh_token", "refresh_token": token, "client_id": client_id}
    if code_verifier:
        form["code_verifier"] = code_verifier
    try:
        reply = http.request("POST", STS_TOKEN_ENDPOINT,
                             {"DPoP": proof, "Content-Type": "application/x-www-form-urlencoded"},
                             form=form)
    except Exception as e:
        raise RefreshError(f"STS 请求失败（网络）：{type(e).__name__}: {e}", permanent=False) from None
    status = getattr(reply, "status", 0)
    body = getattr(reply, "body", None)
    text = getattr(reply, "text", "") or ""
    data = body if isinstance(body, dict) else {}
    creds = data.get("credentials") if isinstance(data.get("credentials"), dict) else None
    if not (200 <= int(status or 0) < 300) or not creds:
        combined = f"{status} {text[:400]}"
        permanent = data.get("error") == "invalid_grant" or bool(_DEAD_REFRESH_RE.search(combined))
        raise RefreshError(f"STS 续期失败（HTTP {status}）：{text[:200] or '无响应内容'}", permanent=permanent)
    return {
        "access_key_id": creds.get("access_key_id") or creds.get("accessKeyId") or "",
        "secret_access_key": creds.get("secret_access_key") or creds.get("secretAccessKey") or "",
        "security_token": creds.get("security_token") or creds.get("securityToken") or "",
        "expires_at": iso_utc(creds.get("expiration") or creds.get("expires_at")),
        "refresh_token": data.get("refresh_token") or token,
    }


def is_near_expiry(cred: dict, lead_seconds: int = REFRESH_LEAD_SECONDS) -> bool:
    ts = parse_timestamp(cred.get("expires_at") or cred.get("expiresAt"))
    if ts is None:
        return False
    return ts - time.time() <= lead_seconds


# ---- 首授权：授权码 + PKCE + DPoP（本机回环收回调）----------------------------------
#
# 参数事实来自 magpie 的 @magpie-community/opencode-codearts-auth（index.mjs）：
#   * 授权页 `https://codearts.huaweicloud.com/portal/authorize`（:80 portal，:1002-1007 的参数表）
#   * 回调路径 `/oauth/callback`（:182）、回环端口 >= 10000（:195）、OAuth 客户端 `codearts-agent`（:181）
#   * 授权页要 theme / locale / uri_scheme / client_id / port / code_challenge / ticket_id /
#     plugin-name / plugin-version（:1001-1008），`code_challenge_method` 它自己的写法是`SHA-256`
#   * PKCE：48 字节随机 verifier，S256 challenge（:511-515）
#   * DPoP：ES256(P-256) 证明，htm/htu/jti/iat（:518-525 生成密钥，:802-813 POST 时带 DPoP 头）
# 两家平台共用这条链路：授权页和 STS 认的都是 `codearts-agent` 这一个客户端（:940-948 两家都走
# exchangeAuthorizationCode），所以新凭据把 oauth_client 一起写进去，续期照它走，不再各猜一个。

AUTH_PORTAL = "https://codearts.huaweicloud.com/portal"
AUTH_PATH = "/authorize"
CALLBACK_PATH = "/oauth/callback"
MIN_CALLBACK_PORT = 10000
MAX_CALLBACK_PORT = 65535
# 授权页按这张表校验收到的调用方；值抄自 magpie index.mjs:184-187（是华为真 IDE 扩展的身份）
LOGIN_PLUGIN_NAME = "snap_AIIDE"
LOGIN_PLUGIN_VERSION = "5.2.0"
OAUTH_THEME = "2"
OAUTH_LOCALE = "zh-cn"
# 授权码一次性、约 5 分钟有效（只在报错文案里说明，不用它判时效）
AUTH_CODE_TTL_HINT = "5 分钟"


def generate_pkce_pair() -> tuple[str, str]:
    """PKCE：48 字节随机 verifier（base64url，64 字符）+ 它的 SHA-256 challenge（base64url，无填充）。"""
    verifier = _b64url(secrets.token_bytes(48))
    return verifier, _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def generate_dpop_key() -> dict:
    """新的 ES256（P-256）DPoP 私钥 JWK；随凭据一起保存，续期时用同一把钥匙签。"""
    numbers = ec.generate_private_key(ec.SECP256R1()).private_numbers()
    pub = numbers.public_numbers
    return {"kty": "EC", "crv": "P-256",
            "x": _b64url(pub.x.to_bytes(32, "big")), "y": _b64url(pub.y.to_bytes(32, "big")),
            "d": _b64url(numbers.private_value.to_bytes(32, "big"))}


def build_authorize_url(*, client_id: str, port: int, code_challenge: str, state: str,
                        ticket_id: str = "", locale: str = OAUTH_LOCALE) -> str:
    """浏览器的授权页地址（参数与真 IDE 一致）。`code_challenge_method` 用华为云自己的写法 SHA-256。"""
    query = [
        ("theme", OAUTH_THEME), ("locale", locale),
        ("uri_scheme", client_id), ("client_id", client_id), ("port", str(port)),
        ("code_challenge", code_challenge), ("code_challenge_method", "SHA-256"),
        ("ticket_id", ticket_id or secrets.token_hex(32)),
        ("plugin-name", LOGIN_PLUGIN_NAME), ("plugin-version", LOGIN_PLUGIN_VERSION),
        ("state", state),
    ]
    return f"{AUTH_PORTAL}{AUTH_PATH}?" + urlencode(query)


def callback_url(port: int) -> str:
    return f"http://127.0.0.1:{int(port)}{CALLBACK_PATH}"


def parse_callback(raw_url: str) -> dict:
    """回调地址（浏览器跳回来的，或用户从地址栏粘回来的）→ 各字段；认不出的字段给空串。"""
    parts = urlsplit(str(raw_url or "").strip())
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    return {"path": parts.path or "",
            "code": (query.get("code") or "").strip(),
            "state": (query.get("state") or "").strip(),
            "error": (query.get("error") or "").strip(),
            "error_description": (query.get("error_description") or "").strip()}


def _creds_of(reply, prefix: str) -> dict:
    """STS 的答复 → 凭据片段；不是 2xx 或缺 credentials 就按 prefix 报错。"""
    status = getattr(reply, "status", 0)
    body = getattr(reply, "body", None)
    text = getattr(reply, "text", "") or ""
    data = body if isinstance(body, dict) else {}
    creds = data.get("credentials") if isinstance(data.get("credentials"), dict) else None
    if not (200 <= int(status or 0) < 300) or not creds:
        # invalid_grant / 已经花掉的令牌是终态；其余（DPoP 被拒、临时 5xx）还能重试
        permanent = data.get("error") == "invalid_grant" or bool(_DEAD_REFRESH_RE.search(f"{status} {text[:400]}"))
        raise RefreshError(f"{prefix}（HTTP {status}）：{text[:200] or '无响应内容'}", permanent=permanent)
    return {
        "access_key_id": creds.get("access_key_id") or creds.get("accessKeyId") or "",
        "secret_access_key": creds.get("secret_access_key") or creds.get("secretAccessKey") or "",
        "security_token": creds.get("security_token") or creds.get("securityToken") or "",
        "expires_at": iso_utc(creds.get("expiration") or creds.get("expires_at")),
        "refresh_token": data.get("refresh_token") or "",
    }


def exchange_authorization_code(http, *, code: str, code_verifier: str, client_id: str, callback: str,
                               dpop_private_key_jwk: dict | None = None) -> dict:
    """授权码换 STS 临时凭据（PKCE + DPoP）。失败抛 RefreshError：授权码只能用一次，只能重新授权。

    http 需提供 request(method, url, headers, form=...)；`callback` 必须与授权时那个回环地址逐字一致。
    """
    grant = str(code or "").strip()
    if not grant:
        raise RefreshError("回调里没有授权码", permanent=True)
    if not dpop_private_key_jwk:
        raise RefreshError("缺少 DPoP 私钥（dpop_private_key_jwk）", permanent=True)
    try:
        proof = dpop_jws(dpop_private_key_jwk, "POST", STS_TOKEN_ENDPOINT)
    except RefreshError:
        raise
    except Exception as e:
        raise RefreshError(f"DPoP 签名失败：{type(e).__name__}: {e}", permanent=True) from None
    form = {"grant_type": "authorization_code", "code": grant, "client_id": client_id,
            "redirect_uri": callback, "code_verifier": code_verifier}
    try:
        reply = http.request("POST", STS_TOKEN_ENDPOINT,
                             {"DPoP": proof, "Content-Type": "application/x-www-form-urlencoded"},
                             form=form)
    except Exception as e:
        raise RefreshError(f"STS 请求失败（网络）：{type(e).__name__}: {e}", permanent=False) from None
    return _creds_of(reply, f"华为云 STS 拒绝了授权码（授权码只能用一次且 {AUTH_CODE_TTL_HINT}内有效）")


def oauth_credential(*, token: dict, code_verifier: str, dpop_private_key_jwk: dict, client_id: str) -> dict:
    """首授权拿到的整套凭据（写进账号的形状）：STS 三件套 + 到期时间 + refresh_token
    + 续期要用的 PKCE verifier / DPoP 私钥 / 签发它的 OAuth 客户端。"""
    return {
        "mode": "cloud",                      # 显式云端：OfficeAce 的本地只读凭据绝不能被当成这条
        "ak": token.get("access_key_id", ""),
        "sk": token.get("secret_access_key", ""),
        "security_token": token.get("security_token", ""),
        "expires_at": token.get("expires_at") or "",
        "refresh_token": token.get("refresh_token", ""),
        "code_verifier": code_verifier,
        "dpop_private_key_jwk": dpop_private_key_jwk,
        "oauth_client": client_id,
    }


# ---- OfficeAce V11-HMAC-SHA256 ----

def _rfc3986(value: str) -> str:
    return quote(str(value), safe="-_.~")


def _oa_sdk_date(now: datetime | None = None) -> str:
    dt = now or datetime.now(timezone.utc)
    return dt.strftime("%Y%m%dT%H%M%SZ")


def sign_officeace_v11(access: str, secret: str, security_token: str, method: str, url: str,
                       body: str = "", *, project_id: str = "", x_sdk_date: str | None = None) -> dict:
    """V11-HMAC-SHA256 签名，返回要发送的完整请求头（含 Host 之外头）。"""
    parts = urlsplit(url)
    host = parts.netloc
    xdate = x_sdk_date or _oa_sdk_date()
    path = "/".join(_rfc3986(unquote(seg)) for seg in parts.path.split("/"))
    canonical_uri = path if path.endswith("/") else path + "/"
    query = "&".join(f"{_rfc3986(k)}={_rfc3986(v)}" for k, v in sorted(parse_qsl(parts.query, keep_blank_values=True)))
    original = {
        "x-subscription-type": "v2",
        "X-Sdk-Date": xdate,
        "X-Security-Token": str(security_token or "").strip(),
        "Host": host,
    }
    if method.upper() == "POST":
        original["Content-Type"] = "application/json;charset=utf8"
    if project_id:
        original["X-Project-ID"] = str(project_id).strip()
    lower = {k.lower(): " ".join(str(v).strip().split()) for k, v in original.items()}
    signed_headers = sorted(lower)
    canonical_headers = "".join(f"{h}:{lower[h]}\n" for h in signed_headers)
    payload_hash = hashlib.sha256((body or "").encode("utf-8")).hexdigest()
    canonical_request = "\n".join([method.upper(), canonical_uri, query, canonical_headers,
                                    ";".join(signed_headers), payload_hash])
    scope = f"{xdate[:8]}/{OFFICEACE_REGION}/{OFFICEACE_SERVICE}"
    string_to_sign = "\n".join(["V11-HMAC-SHA256", xdate, scope,
                                 hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()])
    u1 = hmac.new(str(access).encode("utf-8"), str(secret).encode("utf-8"), hashlib.sha256).digest()
    derived_hex = hmac.new(u1, scope.encode("utf-8") + b"\x01", hashlib.sha256).digest()[:32].hex()
    signature = hmac.new(derived_hex.encode("utf-8"), string_to_sign.encode("utf-8"),
                         hashlib.sha256).hexdigest()
    headers = dict(original)
    headers["Authorization"] = (f"V11-HMAC-SHA256 Credential={access}/{scope}, "
                                f"SignedHeaders={';'.join(signed_headers)}, Signature={signature}")
    return headers


def is_officeace_no_package(status: int, text: str) -> bool:
    """OfficeAce 未订购套餐的拒绝（新账号没开个人体验版）。"""
    if "OfficeAce.11020604" in (text or "") or "未订购套餐" in (text or ""):
        return True
    try:
        j = json.loads(text or "{}")
        return j.get("error_code") == "OfficeAce.11020604" or j.get("error_msg") == "未订购套餐"
    except Exception:
        return False
