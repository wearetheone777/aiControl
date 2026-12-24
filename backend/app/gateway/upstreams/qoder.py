"""Qoder 上游池。

事实来源：smart-open/TraeWorkAssistant（MIT）的 `tasks/qoder_sign.rs`、`tasks/qoder_upstream.rs`、
`tasks/qoder_common.rs`、`api_server/qoder_route.rs`（2026-12-13 读取，代码为独立 Python 实现）。

请求要先编码再签名：
  1. 请求体 JSON 序列化 → `encode_body`：标准 base64 → 三段轮转（尾段+中段+首段）→ 自定义字母表替换
     （`=` → `$`）；**签名基于编码后的字节**。
  2. `info` = base64(AES-128-CBC(身份 JSON))，key 与 iv 是同一段 16 字节（uuid4().hex 前 16 个字符）。
  3. `Cosy-Key` = base64(RSA-PKCS1v1.5(那 16 字节 AES 密钥))，公钥是上游固定的 1024 位模数 + 65537。
  4. 信封 JSON 手写键序 {version,requestId,info,cosyVersion,ideVersion} → base64 = payload。
  5. 签名 = MD5(payload \\n cosy_key \\n timestamp \\n body_bytes \\n sig_path) 小写十六进制；
     `Authorization: Bearer COSY.<payload>.<签名>`，sig_path 是去掉 `/algo` 前缀的路径。

响应每帧是 `{statusCodeValue, body}` 信封：statusCodeValue 非 200 即业务错误（HTTP 恒 200），
body 是内层 OpenAI chunk 的 JSON 字符串或 "[DONE]"。

两处推断已在代码里标注：AES 明文的具体形状（身份 JSON 的字段名）与 RSA 加密的对象（AES 密钥）
按参考实现的用法还原，**没有对真实服务联调过**——能力矩阵里这个池标 verified=false，
面板与文档都写"未联调"。
"""
from __future__ import annotations

import base64
import hashlib
import json
import time
import uuid

from cryptography.hazmat.primitives.asymmetric import padding as asym_padding
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7

from ..internal import Chunk, usage_numbers
from .base import Prepared, StreamParser, UpstreamError, load_common, register

HOST = "https://gateway.qoder.com.cn"
ALGO_PREFIX = "/algo"
CHAT_PATH = ALGO_PREFIX + "/api/v2/service/pro/sse/agent_chat_generation"
SIG_PATH = "/api/v2/service/pro/sse/agent_chat_generation"
COSY_VERSION = "1.1.38"
CLIENT_TYPE = "5"
DATA_POLICY = "disagree"
LOGIN_VERSION = "v2"
UA = "Qoder"
MAX_OUTPUT_TOKENS = 32768
RSA_MODULUS_HEX = ("c0f22307e5cd362e296bb04470f6de8fbf935ce24e8fcf511a0e2701329769c4a76e499bb938036a52af1eaf818cf79a"
                   "2600620e3ce87e371d2ca6d85803606a1b3fa5e874643c9ed2db7e85673ef7227fca56e2e7c08f0927609bb896a9f24b"
                   "e1782099a66016a5bfdc3f1ff756bfc9e88d7b5dc5be30bf45a0223a00ebcecf")
RSA_EXPONENT = 65537
STD_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
CUSTOM_ALPHABET = "_doRTgHZBKcGVjlvpC,@aFSx#DPuNJme&i*MzLOEn)sUrthbf%Y^w.(kIQyXqWA!"
_TRANSLATE = str.maketrans(STD_ALPHABET + "=", CUSTOM_ALPHABET + "$")


def encode_body(payload: bytes) -> bytes:
    """标准 base64 → 三段轮转 → 自定义字母表。"""
    text = base64.b64encode(payload).decode("ascii")
    third = len(text) // 3
    if third:
        text = text[-third:] + text[third:len(text) - third] + text[:third]
    return text.translate(_TRANSLATE).encode("ascii")


def aes_key() -> bytes:
    """16 字节同时作 key 与 iv：取 uuid4().hex 的前 16 个字符（参考实现同款做法）。"""
    return uuid.uuid4().hex[:16].encode("ascii")


def aes_info(key: bytes, plaintext: bytes) -> str:
    padded = PKCS7(128).padder()
    data = padded.update(plaintext) + padded.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.CBC(key)).encryptor()
    return base64.b64encode(encryptor.update(data) + encryptor.finalize()).decode("ascii")


def rsa_key_token(key: bytes) -> str:
    """RSA-PKCS1v1.5 加密那 16 字节 AES 密钥（推断：信封里只带 info 与 Cosy-Key，密钥必须靠公钥传递）。"""
    public = rsa.RSAPublicNumbers(RSA_EXPONENT, int(RSA_MODULUS_HEX, 16)).public_key()   # 参数序是 (e, n)
    return base64.b64encode(public.encrypt(key, asym_padding.PKCS1v15())).decode("ascii")


def envelope(request_id: str, info: str) -> str:
    """手写键序的信封 JSON：签名算的是它的 base64，键序变了签名就对不上。"""
    body = ('{"version":"v1","requestId":"' + request_id + '","info":"' + info
            + '","cosyVersion":"' + COSY_VERSION + '","ideVersion":""}')
    return base64.b64encode(body.encode("utf-8")).decode("ascii")


def sign(payload: str, cosy_key: str, timestamp: int, encoded_body: bytes) -> str:
    digest = hashlib.md5()
    digest.update(payload.encode("utf-8"))
    digest.update(b"\n")
    digest.update(cosy_key.encode("utf-8"))
    digest.update(b"\n")
    digest.update(str(timestamp).encode("ascii"))
    digest.update(b"\n")
    digest.update(encoded_body)
    digest.update(b"\n")
    digest.update(SIG_PATH.encode("ascii"))
    return digest.hexdigest()


def machine_os() -> str:
    import platform
    import sys
    if sys.platform == "darwin":
        return "aarch64_darwin" if platform.machine().lower() in ("arm64", "aarch64") else "x86_64_darwin"
    return "aarch64_windows" if platform.machine().lower() in ("arm64", "aarch64") else "x86_64_windows"


def build_messages(req) -> list:
    out = []
    for message in req.messages:
        role = (message.role or "user").lower()
        if role in ("system", "developer"):
            out.append({"role": "system", "content": message.content})
            continue
        if role == "tool":
            out.append({"role": "tool", "content": message.content, "tool_call_id": message.tool_call_id})
            continue
        item: dict = {"role": role, "content": message.content}
        if message.tool_calls:
            item["tool_calls"] = [{"id": c.get("id") or "", "type": "function",
                                   "function": {"name": c.get("name") or "",
                                                "arguments": c.get("arguments") or "{}"}}
                                  for c in message.tool_calls]
        out.append(item)
    return out


def build_body(req, ctx, last_user: str) -> dict:
    request_id = str(uuid.uuid4())
    record = hashlib.sha256(f"qoder-record|{req.model_for_upstream}|{last_user}".encode("utf-8")).hexdigest()[:16]
    session = hashlib.sha256(f"qoder-session|{ctx.uid}|{req.model_for_upstream}".encode("utf-8")).hexdigest()[:16] + "-" + uuid.uuid4().hex[:8]
    parameters: dict = {"max_tokens": min(int(req.max_tokens or MAX_OUTPUT_TOKENS), MAX_OUTPUT_TOKENS)}
    # 推理档位（F48 补）：三种入口归一后的 req.effort 优先（Anthropic 的 thinking 预算、Responses 的
    # reasoning.effort 也从这里带上）；它为空——调用方没指定，或带了认不出的值——时退回请求里原样的
    # reasoning_effort。openai 入口因此只有一处变化：minimal / xhigh / 大小写变体现在发的是归一后的
    # low / high；其余（low / medium / high / none 原值、认不出的值原样透传、不带就不发）与改动前一致
    effort = req.effort or req.raw.get("reasoning_effort")
    if effort:
        parameters["reasoning_effort"] = str(effort)
    return {"request_id": request_id, "request_set_id": record, "chat_record_id": record,
            "session_id": session, "stream": True, "chat_task": "FREE_INPUT", "is_reply": True,
            "is_retry": False, "source": 1, "version": "3", "session_type": "qodercli",
            "agent_id": "agent_common", "task_id": "common", "code_language": "", "chat_prompt": "",
            "image_urls": None, "aliyun_user_type": "", "system": "",
            "messages": build_messages(req),
            "tools": [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                       "parameters": t.parameters or {}}} for t in req.tools],
            "parameters": parameters,
            "chat_context": {"chatPrompt": "", "imageUrls": None,
                             "extra": {"context": [], "modelConfig": {"key": req.model_for_upstream, "is_reasoning": False},
                                       "originalContent": last_user},
                             "features": [], "text": last_user},
            "model_config": {"key": req.model_for_upstream, "is_reasoning": False, "is_vl": False, "source": "system",
                             "format": "openai"},
            "business": {"product": "cli", "version": "1.0.0", "type": "agent", "stage": "start",
                         "id": str(uuid.uuid4()), "name": last_user[:30],
                         "begin_at": int(time.time() * 1000)}}


class QoderUpstream:
    pool = "qoder"
    label = "Qoder"
    verified = False
    # P1-5：上游接受 parameters.reasoning_effort（F48 有真实证据），允许网关默认档位注入
    supports_reasoning_effort = True

    @staticmethod
    def load(account_row):
        ctx = load_common(account_row)
        if not ctx.token:
            raise UpstreamError("这个账号没有可用的 accessToken", status=400, code="no_credential")
        if not ctx.uid:
            raise UpstreamError("这个账号的凭据里没有 uid：Qoder 的签名头要带 Cosy-User", status=400,
                                code="no_credential")
        return ctx

    @staticmethod
    def prepare(ctx, req) -> Prepared:
        last_user = next((m.content for m in reversed(req.messages) if m.role == "user"), "")
        plain = json.dumps(build_body(req, ctx, last_user), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        encoded = encode_body(plain)
        key = aes_key()
        identity = json.dumps({"security_oauth_token": ctx.token, "uid": ctx.uid,
                               "name": ctx.nickname or "", "email": ""}, ensure_ascii=False).encode("utf-8")
        payload = envelope(str(uuid.uuid4()), aes_info(key, identity))
        cosy_key = rsa_key_token(key)
        timestamp = int(time.time())
        machine = str(ctx.extra.get("machine_id") or "")
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "User-Agent": UA,
            "Authorization": f"Bearer COSY.{payload}.{sign(payload, cosy_key, timestamp, encoded)}",
            "Cosy-Key": cosy_key,
            "Cosy-User": ctx.uid,
            "Cosy-Date": str(timestamp),
            "Cosy-Version": COSY_VERSION,
            "Cosy-Machineid": machine,
            "Cosy-Machinetoken": machine,
            "Cosy-Machinetype": "5",
            "Cosy-Machineos": machine_os(),
            "Cosy-Clienttype": CLIENT_TYPE,
            "Cosy-Clientip": "127.0.0.1",
            "Cosy-Bodyhash": hashlib.md5(encoded).hexdigest(),
            "Cosy-Bodylength": str(len(encoded)),
            "Cosy-Sigpath": SIG_PATH,
            "Cosy-Data-Policy": DATA_POLICY,
            "Cosy-Organization-Id": "",
            "Cosy-Organization-Tags": "",
            "Login-Version": LOGIN_VERSION,
            "X-Request-Id": str(uuid.uuid4()),
            "x-model-key": req.model_for_upstream,
            "x-model-source": str(ctx.extra.get("source") or "system"),
        }
        return Prepared(url=HOST + CHAT_PATH, headers=headers, body={}, body_bytes=encoded)

    @staticmethod
    def parser():
        return QoderParser()

    @staticmethod
    def error(status: int, payload: dict, text: str, retry_after: float = 0.0) -> UpstreamError | None:
        if status == 401:
            return UpstreamError("账号登录态已失效，需要重新登录 Qoder", status=401, code="TOKEN_EXPIRE",
                                 upstream_status=401)
        if status == 429:
            return UpstreamError(f"账号被限流：{text[:120]}", status=429, code="429", retry_after=retry_after,
                                 upstream_status=429)
        if status >= 500:
            return UpstreamError(f"上游异常（HTTP {status}）", status=502, code=str(status), upstream_status=status)
        if status >= 400:
            return UpstreamError(f"上游拒绝（HTTP {status}）：{text[:160]}", status=status, code=str(status),
                                 upstream_status=status)
        return None


class QoderParser(StreamParser):
    """外层 {statusCodeValue, body} 信封；body 是内层 OpenAI chunk 的 JSON 字符串或 [DONE]。"""

    def feed(self, line: str) -> list:
        text = str(line or "").strip()
        if not text.startswith("data:"):
            return []
        raw = text[5:].strip()
        try:
            outer = json.loads(raw)
        except ValueError:
            return []
        if not isinstance(outer, dict):
            return []
        code = outer.get("statusCodeValue")
        if code is not None and int(code) != 200:
            body = outer.get("body")
            message = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
            status = int(code) if 100 <= int(code) <= 599 else 502
            raise UpstreamError(f"Qoder 上游回了 {code}：{message[:160]}", status=status, code=str(code),
                                upstream_status=status)
        inner = outer.get("body")
        if inner is None:
            return []
        if isinstance(inner, str):
            if inner.strip() == "[DONE]":
                return [Chunk(done=True)]
            try:
                inner = json.loads(inner)
            except ValueError:
                return []
        if not isinstance(inner, dict):
            return []
        return _openai_chunks(inner)


def _openai_chunks(data: dict) -> list:
    chunk = Chunk()
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0] if isinstance(choices[0], dict) else {}
        delta = first.get("delta") if isinstance(first.get("delta"), dict) else {}
        chunk.text = str(delta.get("content") or "")
        chunk.reasoning = str(delta.get("reasoning_content") or "")
        for index, call in enumerate(delta.get("tool_calls") or []):
            if not isinstance(call, dict):
                continue
            function = call.get("function") if isinstance(call.get("function"), dict) else {}
            chunk.tool = {"index": int(call.get("index", index) or 0), "id": call.get("id") or "",
                          "name": function.get("name") or "", "arguments_delta": function.get("arguments") or ""}
        if first.get("finish_reason"):
            chunk.finish = str(first["finish_reason"])
    if isinstance(data.get("usage"), dict):
        numbers = usage_numbers(data["usage"])
        numbers["credits"] = float(data["usage"].get("credits") or data["usage"].get("credit") or 0)
        chunk.usage = numbers
    return [chunk] if (chunk.text or chunk.reasoning or chunk.tool or chunk.finish or chunk.usage) else []


register(QoderUpstream)
