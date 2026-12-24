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
from urllib.parse import parse_qsl, quote, unquote, urlsplit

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
