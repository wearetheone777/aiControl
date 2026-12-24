"""CodeArts（华为云码道）上游池。

事实来源：smart-open/TraeWorkAssistant（MIT）的 `tasks/codearts_sign.rs`、`api_server/codearts_route.rs`
（2026-12-13 读取，代码为独立 Python 实现）。要点：

  POST https://snap-access.cn-north-4.myhuaweicloud.com/api/v2/chat/completions
  · 凭据是长期有效的 AK/SK（OAuth 临时凭据另带 x-security-token 与 x-sdk-content-sha256）
  · 请求体 OpenAI 兼容，但 stream 恒为 true、model 要换成目录里的 id、role 不能为空、
    max_tokens 超过该模型上限时要夹到上限（超限上游不回"值太大"而是整条请求失败）
  · 签名 SDK-HMAC-SHA256：会话头（user-session-id / x-session-affinity）先落地再签名，
    因为签名覆盖的就是最终发出去的头集合
  · 单账号只有 3 个在途会话；TM.00001041 / 「并发会话数已达上限」是容量信号，
    只短冷却几十秒，不能按账号故障熔断整池

`x-session-affinity` 同一对话保持稳定（换来上游前缀缓存命中），`user-session-id` 每请求一份。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from urllib.parse import quote, urlsplit

from .base import Prepared, StreamParser, UpstreamError, credential_of, load_common, register

HOST = "snap-access.cn-north-4.myhuaweicloud.com"
CHAT_PATH = "/api/v2/chat/completions"
CHAT_URL = f"https://{HOST}{CHAT_PATH}"
ALGORITHM = "SDK-HMAC-SHA256"
ACCOUNT_SESSIONS = 3          # 码道单账号在途会话上限
CONCURRENCY_MARKERS = ("TM.00001041", "并发会话数已达上限")
MODEL_UNREGISTERED = "InferHub.002002009.404"
# 目录里各模型的输出上限（超出要夹住）；未收录的模型不夹
MODEL_MAX_TOKENS = {}


def _hex(data: bytes) -> str:
    return data.hex()


def pct_encode(value: str) -> str:
    """RFC3986：unreserved 保留，其余 %XX（大写）。"""
    return quote(value, safe="-_.~")


def canonical_query(query: str) -> str:
    pairs = []
    for chunk in (query or "").split("&"):
        if not chunk:
            continue
        key, _, value = chunk.partition("=")
        pairs.append((pct_encode(key), pct_encode(value)))
    pairs.sort()
    return "&".join(f"{key}={value}" for key, value in pairs)


def sign_request(ak: str, sk: str, method: str, url: str, body: bytes, extra=None, sdk_date: str = "",
                 security_token: str = "") -> dict:
    """返回要发的头（含 Authorization）。extra 是参与签名的业务头，必须先定下来再签。"""
    sdk_date = sdk_date or time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    parts = urlsplit(url)
    host = parts.netloc or HOST
    headers = [(k.strip().lower(), str(v).strip()) for k, v in (extra or []) if k and k.lower() != "authorization"]
    headers.append(("host", host))
    if not any(k == "content-type" for k, _ in headers):
        headers.append(("content-type", "application/json"))
    headers = [h for h in headers if h[0] != "x-sdk-date"]
    headers.append(("x-sdk-date", sdk_date))
    if security_token:
        headers = [h for h in headers if h[0] not in ("x-security-token", "x-sdk-content-sha256")]
        headers.append(("x-security-token", security_token.strip()))
        headers.append(("x-sdk-content-sha256", _hex(hashlib.sha256(body).digest())))
    headers.sort(key=lambda item: item[0])
    signed_headers = ";".join(k for k, _ in headers)
    canonical_headers = "".join(f"{k}:{v}\n" for k, v in headers)
    uri = parts.path or "/"
    if not uri.endswith("/"):
        uri += "/"
    payload_hash = _hex(hashlib.sha256(body).digest())
    canonical = "\n".join((method.upper(), uri, canonical_query(parts.query), canonical_headers,
                           signed_headers, payload_hash))
    digest = _hex(hashlib.sha256(canonical.encode("utf-8")).digest())
    string_to_sign = f"{ALGORITHM}\n{sdk_date}\n{digest}"
    signature = _hex(hmac.new(sk.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha256).digest())
    out = {"Authorization": f"{ALGORITHM} Access={ak}, SignedHeaders={signed_headers}, Signature={signature}",
           "x-sdk-date": sdk_date, "content-type": "application/json"}
    for key, value in headers:
        if key not in ("host", "content-type", "x-sdk-date"):
            out[key] = value
    if security_token:
        out["x-security-token"] = security_token.strip()
        out["x-sdk-content-sha256"] = _hex(hashlib.sha256(body).digest())
    return out


def normalize_roles(messages: list) -> list:
    out = []
    for message in messages:
        role = str(message.get("role") or "").strip().lower() or "user"    # 空 role 上游直接报错
        item = dict(message)
        item["role"] = "system" if role == "developer" else role
        out.append(item)
    return out


def build_body(req) -> tuple[dict, bytes]:
    body = {"model": req.model_for_upstream, "messages": normalize_roles([m.as_openai() for m in req.messages]),
            "stream": True}
    limit = MODEL_MAX_TOKENS.get(req.model_for_upstream)
    if req.max_tokens:
        body["max_tokens"] = min(int(req.max_tokens), limit) if limit else int(req.max_tokens)
    if req.temperature is not None:
        body["temperature"] = req.temperature
    if req.tools:
        body["tools"] = [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                           "parameters": t.parameters or {}}} for t in req.tools]
    if req.raw.get("tool_choice") is not None:
        body["tool_choice"] = req.raw["tool_choice"]
    payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return body, payload


def affinity_of(session_key: str) -> str:
    """同一对话稳定的亲和 id（换账号也不变，上游按它命中前缀缓存）。"""
    return hashlib.sha256(f"ca-affinity|{session_key}".encode("utf-8")).hexdigest()[:32]


class CodeArtsUpstream:
    pool = "codearts"
    label = "CodeArts"
    verified = False
    account_sessions = ACCOUNT_SESSIONS

    @staticmethod
    def has_credentials(account_row) -> bool:
        """候选筛选看 ak 与 sk（凭据里没有 token 字段）；OAuth 临时凭据另带 security_token。"""
        cred = credential_of(account_row)
        ak = str(cred.get("ak") or cred.get("access_key_id") or cred.get("accessKeyId") or "").strip()
        sk = str(cred.get("sk") or cred.get("secret_access_key") or cred.get("secretAccessKey") or "").strip()
        return bool(ak and sk)

    @staticmethod
    def load(account_row):
        ctx = load_common(account_row)
        ak = str(ctx.extra.get("ak") or ctx.extra.get("access_key_id") or ctx.token or "").strip()
        sk = str(ctx.extra.get("sk") or ctx.extra.get("secret_access_key") or "").strip()
        if not (ak and sk):
            raise UpstreamError("这个账号的凭据里要同时有 ak 与 sk（华为云长期密钥或 OAuth 临时凭据）",
                                status=400, code="no_credential")
        ctx.token, ctx.extra = ak, dict(ctx.extra, ak=ak, sk=sk)
        return ctx

    @staticmethod
    def prepare(ctx, req) -> Prepared:
        body, payload = build_body(req)
        extra = [("user-session-id", uuid.uuid4().hex), ("x-session-affinity", affinity_of(req.session_key))]
        headers = sign_request(ctx.extra["ak"], ctx.extra["sk"], "POST", CHAT_URL, payload, extra,
                               security_token=str(ctx.extra.get("security_token") or ""))
        return Prepared(url=CHAT_URL, headers=headers, body=body, body_bytes=payload)

    @staticmethod
    def parser():
        return CodeArtsParser()

    @staticmethod
    def error(status: int, payload: dict, text: str, retry_after: float = 0.0) -> UpstreamError | None:
        blob = json.dumps(payload, ensure_ascii=False) if payload else text
        if any(marker in blob for marker in CONCURRENCY_MARKERS):
            # 容量信号：短冷却几十秒，不按账号故障处理
            return UpstreamError("这个账号的在途会话已满（3 个），稍后自动重试", status=429, code="concurrency",
                                 retry_after=20, upstream_status=status)
        if MODEL_UNREGISTERED in blob or "model is not registered" in blob:
            return UpstreamError(f"这个模型在 CodeArts 未注册：{blob[:120]}", status=404, code="model_unregistered",
                                 upstream_status=status)
        if status == 401 or "APIG.0301" in blob:
            return UpstreamError("签名或凭据被拒（APIG.0301 / 401）：请核对该账号的 AK/SK", status=401,
                                 code="401", upstream_status=status)
        if status == 429:
            return UpstreamError(f"账号被限流：{blob[:120]}", status=429, code="429", retry_after=retry_after,
                                 upstream_status=status)
        if status >= 500:
            return UpstreamError(f"上游异常（HTTP {status}）", status=502, code=str(status), upstream_status=status)
        if status >= 400:
            return UpstreamError(f"上游拒绝（HTTP {status}）：{blob[:160]}", status=status, code=str(status),
                                 upstream_status=status)
        return None


class CodeArtsParser(StreamParser):
    """OpenAI 兼容 chunk 流。"""

    def feed(self, line: str) -> list:
        from .base import openai_delta_chunk
        chunk = openai_delta_chunk(line)
        return [chunk] if chunk else []


register(CodeArtsUpstream)
