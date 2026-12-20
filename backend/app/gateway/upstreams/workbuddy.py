"""WorkBuddy 上游池。

事实来源：smart-open/TraeWorkAssistant（MIT）的 `api_server/wb_upstream.rs`、`wb_payload.rs`、`wb_sse.rs`
（2026-12-13 读取，代码为独立 Python 实现）。要点：

  POST https://copilot.tencent.com/v2/chat/completions（国际版 https://www.workbuddy.ai/v2/chat/completions）
  · 上游只接受流式：非流式回 code 11101 → 一律 stream:true，非流式请求在本地聚合
  · Origin / Referer 必带（缺了被网关拒）
  · 缺省的 X-User-Id / X-Enterprise-Id / X-Domain 要显式写成 X-No-* 占位（值 "1"）
  · 会话三头缺一即 400 code 11128（国际版硬校验，只查存在性）：
    X-Conversation-ID（同会话稳定）、X-Conversation-Request-ID、X-Conversation-Message-ID（每请求随机）
  · 绝不在 chat 请求里带 X-Refresh-Token
  · 请求体：role 小写、developer→system（上游不认 developer）、连续同角色合并（tool 除外）、
    首条必须是 system、tool_choice 对象形式归一成字符串、注入 conversation_id 与按账号隔离的 prompt_cache_key
  · 响应是标准 OpenAI chunk 流 + data: [DONE]；风控会以 choices 为空的帧直发 {"code":11128,"msg":…}

红线（§3.4）：参考实现里还有一层"身份句改写 / 指纹清洗"来躲上游的内容审核——那是对抗平台的渠道判定，
本项目不做；收到 11128 就停止、给该池冷却、告警，并把上游原话返回调用方。
"""
from __future__ import annotations

import hashlib
import secrets

from ...adapters import entries
from ...adapters.workbuddy import CN_ENDPOINT, INTL_ENDPOINT
from .base import Prepared, StreamParser, UpstreamError, openai_delta_chunk, register

CHAT_PATH = "/v2/chat/completions"
UA = "CLI/2.63.2 CodeBuddy/2.63.2"
CLI_VERSION = "2.63.2"
FALLBACK_SYSTEM = "你是一个得力助手"
NON_STREAM_CODE = "11101"
FINGERPRINT_CODE = "11128"


def _uuid() -> str:
    return secrets.token_hex(16)


def cache_key(uid: str, conv_id: str) -> str:
    """按账号硬隔离的上游前缀缓存键：跨账号命中等于把别人的对话内容喂给另一个账号。"""
    digest = hashlib.sha256(f"{uid}|{conv_id}".encode("utf-8")).hexdigest()
    return f"wb-{uid[:8]}-{digest[:16]}"


def merge_messages(messages: list) -> list:
    """连续同角色合并；tool 消息一律不参与（tool_call_id 要逐条保留）。role 小写、developer→system。"""
    out: list = []
    for message in messages:
        role = (message.role or "user").lower()
        if role == "developer":
            role = "system"
        if role == "tool":
            out.append({"role": "tool", "content": message.content, "tool_call_id": message.tool_call_id})
            continue
        if message.tool_calls:
            out.append({"role": role, "content": message.content,
                        "tool_calls": [{"id": c.get("id") or "", "type": "function",
                                        "function": {"name": c.get("name") or "",
                                                     "arguments": c.get("arguments") or "{}"}}
                                       for c in message.tool_calls]})
            continue
        if out and out[-1].get("role") == role and not out[-1].get("tool_calls") and "content" in out[-1] \
                and isinstance(out[-1]["content"], str):
            out[-1]["content"] = f"{out[-1]['content']}\n{message.content}" if message.content else out[-1]["content"]
            continue
        out.append({"role": role, "content": message.content})
    return out


def normalize_tool_choice(value):
    """对象形式上游会 400（code 11101）→ 归一成字符串。"""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        name = ((value.get("function") or {}).get("name") if isinstance(value.get("function"), dict) else None) \
            or value.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
        kind = str(value.get("type") or "auto").lower()
        return {"none": "none", "any": "required", "required": "required"}.get(kind, "auto")
    return "auto"


def build_body(req, uid: str, conv_id: str) -> dict:
    messages = merge_messages(req.messages)
    if messages and messages[0].get("role") != "system":
        messages.insert(0, {"role": "system", "content": FALLBACK_SYSTEM})
    body: dict = {"model": req.model_for_upstream, "messages": messages, "stream": True}
    if req.tools:
        body["tools"] = [{"type": "function", "function": {"name": tool.name, "description": tool.description,
                                                            "parameters": tool.parameters or {}}}
                         for tool in req.tools]
        choice = req.raw.get("tool_choice")
        if choice is not None:
            body["tool_choice"] = normalize_tool_choice(choice)
    if req.temperature is not None:
        body["temperature"] = req.temperature
    if req.max_tokens:
        body["max_tokens"] = req.max_tokens
    if req.raw.get("top_p") is not None:
        body["top_p"] = req.raw["top_p"]
    if req.raw.get("stop") is not None:
        body["stop"] = req.raw["stop"]
    body["conversation_id"] = conv_id
    if uid:
        body["prompt_cache_key"] = cache_key(uid, conv_id)
    return body


def build_headers(ctx, base: str, conv_id: str) -> dict:
    headers = {
        "content-type": "application/json",
        "accept": "text/event-stream",
        "user-agent": UA,
        "origin": base,
        "referer": base + CHAT_PATH,
        "X-Requested-With": "XMLHttpRequest",
        "Authorization": f"Bearer {ctx.token}",
        "X-Product": "SaaS",
        "X-IDE-Type": "CLI",
        "X-IDE-Name": "CLI",
        "X-IDE-Version": CLI_VERSION,
        "X-Request-ID": _uuid(),
        # 会话三头缺一即 11128：ID 同会话稳定（前缀缓存不被打散），另两个每请求随机
        "X-Conversation-ID": conv_id,
        "X-Conversation-Request-ID": _uuid(),
        "X-Conversation-Message-ID": _uuid(),
    }
    # 缺省字段显式占位（上游按"头是否存在"决定走不走企业逻辑）
    headers["X-User-Id" if ctx.uid else "X-No-User-Id"] = ctx.uid or "1"
    headers["X-Enterprise-Id" if ctx.enterprise_id else "X-No-Enterprise-Id"] = ctx.enterprise_id or "1"
    headers["X-Domain" if ctx.domain else "X-No-Department-Info"] = ctx.domain or "1"
    return headers


class WorkBuddyUpstream:
    pool = "workbuddy"
    label = "WorkBuddy"

    @staticmethod
    def entry_plan(ctx, prepared):
        """F43：入口主备。凭据里的 endpoint 排第一顺位，其后是平台登记的主 / 备入口。"""
        edition = "intl" if ctx.intl else "cn"
        registered = entries.entries_for("workbuddy", edition)
        base = str(ctx.extra.get("endpoint") or "").rstrip("/") or (INTL_ENDPOINT if ctx.intl else CN_ENDPOINT)
        bases = tuple(dict.fromkeys([base, *registered]))
        suffix = prepared.url[len(base):] if prepared.url.startswith(base) else CHAT_PATH
        return "workbuddy", edition, bases, suffix

    @staticmethod
    def load(account_row):
        from .base import load_common
        ctx = load_common(account_row)
        if not ctx.token:
            raise UpstreamError("这个账号没有可用的 accessToken", status=400, code="no_credential")
        return ctx

    @staticmethod
    def prepare(ctx, req) -> Prepared:
        base = str(ctx.extra.get("endpoint") or "").rstrip("/") or (INTL_ENDPOINT if ctx.intl else CN_ENDPOINT)
        conv_id = str(req.raw.get("conversation_id") or "").strip() or hashlib.sha1(
            req.session_key.encode("utf-8")).hexdigest()[:32]
        return Prepared(url=base + CHAT_PATH, headers=build_headers(ctx, base, conv_id),
                        body=build_body(req, ctx.uid, conv_id), conv_id=conv_id)

    @staticmethod
    def parser():
        return WorkBuddyParser()

    @staticmethod
    def error(status: int, payload: dict, text: str, retry_after: float = 0.0) -> UpstreamError | None:
        code = str(payload.get("code") or "") if isinstance(payload, dict) else ""
        message = str((payload or {}).get("msg") or (payload or {}).get("message") or text[:200] or f"HTTP {status}")
        if code == FINGERPRINT_CODE or "request illegal" in message.lower() or "渠道限制" in message:
            return UpstreamError(f"上游按请求指纹拦截（11128）：{message}", status=403, code=FINGERPRINT_CODE,
                                 upstream_status=status)
        if status == 401 or code in ("12153",):
            return UpstreamError("账号登录态已失效，需要重新登录该账号", status=401, code=code or "401",
                                 upstream_status=status)
        if status == 429:
            return UpstreamError(f"账号被限流：{message}", status=429, code=code or "429", retry_after=retry_after,
                                 upstream_status=status)
        if code in (NON_STREAM_CODE, "11102") or "service info not found" in message:
            # 模型名/参数问题：账号健康，不换号也不冷却
            return UpstreamError(f"上游不接受这个请求（{code}）：{message}", status=400, code=code or NON_STREAM_CODE,
                                 upstream_status=status)
        if status >= 500:
            return UpstreamError(f"上游异常（HTTP {status}）：{message}", status=502, code=str(status),
                                 upstream_status=status)
        if status == 403 or code == "11140":
            return UpstreamError(f"账号受限（11140）：{message}", status=403, code="11140", upstream_status=status)
        if status >= 400:
            return UpstreamError(f"上游拒绝（HTTP {status}）：{message}", status=status, code=code,
                                 upstream_status=status)
        return None


class WorkBuddyParser(StreamParser):
    """标准 OpenAI chunk 流；额外识别 choices 为空的风控帧。"""

    def feed(self, line: str) -> list:
        chunk = openai_delta_chunk(line)
        return [chunk] if chunk else []

    def finish(self) -> list:
        return []


register(WorkBuddyUpstream)
