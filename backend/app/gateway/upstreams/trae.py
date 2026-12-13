"""Trae 上游池。

事实来源：smart-open/TraeWorkAssistant（MIT）的 `api_server/routes.rs`、`payload.rs`、`sse.rs`、`mod.rs`
（2026-12-13 读取，代码为独立 Python 实现）。要点：

  POST https://trae-api-cn.mchost.guru/api/agent/v3/llm_utils_chat
  · 鉴权走 `x-ide-token`（账号 JWT），不发 Authorization
  · 一批客户端指纹头是硬性的（app-id / 版本 / 设备与机器 id / 包类型等），缺了上游不认
  · 请求体：content 字符串要换成 [{type:text,text:…}]；assistant 的 tool_calls[].function 改名
    function_call；tools[].function.parameters 由对象转成 JSON 字符串；补 config_name / model_name /
    function / conversation_id / session_id / project_id / workspace_id / prompt_max_tokens / mode 等固定字段
  · 响应是 `event:output` / `token_usage` / `done` / `error` 四种事件；正文在 output 的 response 字段
  · 业务码：4001 模型在该 function 下不可用（不算账号问题、不冷却）；4008 / 4054 限流；
    1005 套餐额度用尽；11128 渠道指纹拦截；11140 账号受限

红线：参考实现里对 11128 会做"身份句改写 + 指纹清洗"后重试，本项目不做（§3.4），收到即停并告警。
"""
from __future__ import annotations

import json
import uuid

from ..internal import Chunk, usage_numbers
from .base import Prepared, StreamParser, UpstreamError, load_common, register

HOST = "https://trae-api-cn.mchost.guru"
CHAT_PATH = "/api/agent/v3/llm_utils_chat"
APP_ID = "6eefa01c-1036-4c7e-9ca5-d891f63bfcd8"
IDE_VERSION = "0.1.50"
IDE_VERSION_CODE = "20260811"
PACKAGE_TYPE = "stable_cn"
DEFAULT_FUNCTION = "solo_work_lite"
WORKSPACE_ID = "e04cdd"
PROMPT_MAX_TOKENS = 168000
MODE = "FunctionCall"
UA = "TraeClient/TTNet"
MODEL_CONFIG = {                       # 模型名 → (config_name, model_name)；表外原样透传
    "deepseek-v4-flash": ("DeepSeek-V4-Flash", "deepseek_v4_flash__dev"),
    "glm-5.3-flash": ("glm-5.3-flash", "glm-5.3-flash__dev"),
    "doubao-seed-code": ("Doubao-Seed-Code", "Doubao-Seed-Code__dev"),
}
MODEL_CONFIG_LOW = {k.lower(): v for k, v in MODEL_CONFIG.items()}
AGENT_FUNCTIONS = {"doubao-seed-code", "glm-5.3-flash", "qwen3.8-flash", "deepseek-v4.1-flash",
                   "kimi-k2.8-preview"}
MODEL_UNAVAILABLE, PLAN_LIMIT, RATE_CODES = "4001", "1005", ("4008", "4054")


def uuid_like() -> str:
    """上游要的会话类 id：形如 UUID 的 32 位十六进制串。"""
    return str(uuid.uuid4())


def trace_ids() -> tuple[str, str, str]:
    first, second = uuid_like().replace("-", ""), uuid_like().replace("-", "")
    trace = f"00-{first}-{second}-01"
    return trace, f"04-{trace[3:35]}-{second}-01", f"req_{second}"


def headers_of(ctx) -> dict:
    trace, flow, request_id = trace_ids()
    device = str(ctx.extra.get("device_id") or ctx.extra.get("x_device_id") or "")
    machine = str(ctx.extra.get("machine_id") or device)
    return {
        "content-type": "application/json",
        "accept": "*/*",
        "user-agent": UA,
        "referer": HOST + CHAT_PATH,
        "x-ide-token": ctx.token,
        "x-app-id": APP_ID,
        "x-app-version": "default",
        "x-app-version-code": IDE_VERSION_CODE,
        "x-ide-version": IDE_VERSION,
        "x-ide-version-code": IDE_VERSION_CODE,
        "x-ide-version-type": "stable",
        "x-device-type": "windows",
        "x-device-brand": str(ctx.extra.get("device_brand") or "CREFG-XX"),
        "x-device-cpu": str(ctx.extra.get("device_cpu") or "Intel"),
        "x-device-id": device,
        "x-machine-id": machine,
        "x-os-version": str(ctx.extra.get("os_version") or "Windows 11 Home China"),
        "request-traffic-type": "prod",
        "package-type": PACKAGE_TYPE,
        "x-lgw-req-sdk-type": "3",
        "x-lscbd-aid": "787976",
        "x-lscbd-platform": "windows",
        "x-ss-dp": "787976",
        "app-version": IDE_VERSION,
        "x-custom-trace-id": trace[:16].replace("-", "")[:16],
        "x-flow-traceparent": flow,
        "x-tt-trace-id": trace,
        "x-request-id": request_id,
    }


def function_for(model: str) -> str:
    return "solo_agent" if str(model or "").lower() in AGENT_FUNCTIONS else DEFAULT_FUNCTION


def model_names(model: str) -> tuple[str, str]:
    hit = MODEL_CONFIG_LOW.get(str(model or "").lower())
    if hit:
        return hit
    return model, f"{model}__dev"


def _content_of(message) -> list:
    return [{"type": "text", "text": message.content}]


def build_body(req, ctx) -> dict:
    messages = []
    for message in req.messages:
        role = (message.role or "user").lower()
        if role in ("system", "developer"):
            role = "system"
        item: dict = {"role": role, "content": _content_of(message)}
        if message.role == "tool":
            item["tool_call_id"] = message.tool_call_id
        if message.tool_calls:
            calls = []
            for call in message.tool_calls:
                function = {"name": call.get("name") or "", "arguments": call.get("arguments") or "{}"}
                if not function["name"]:
                    continue                 # 名字为空的条目上游会拒，直接丢
                calls.append({"id": call.get("id") or "", "function_call": function})
            if calls:
                item["tool_calls"] = calls
        messages.append(item)
    config_name, model_name = model_names(req.model)
    body: dict = {"model": req.model, "messages": messages, "stream": True,
                  "config_name": config_name, "model_name": model_name,
                  "function": str(ctx.extra.get("function") or function_for(req.model)),
                  "max_tokens": int(req.max_tokens or 4096),
                  "conversation_id": uuid_like(), "session_id": uuid_like(), "project_id": uuid_like(),
                  "user_id": ctx.uid, "device_id": str(ctx.extra.get("device_id") or ""),
                  "machine_id": str(ctx.extra.get("machine_id") or ctx.extra.get("device_id") or ""),
                  "workspace_id": WORKSPACE_ID, "prompt_max_tokens": PROMPT_MAX_TOKENS,
                  "mode": MODE, "ide_version": IDE_VERSION, "ide_version_code": IDE_VERSION_CODE,
                  "app_id": APP_ID, "package_type": PACKAGE_TYPE}
    if req.tools:
        body["tools"] = [{"type": "function", "function": {"name": tool.name, "description": tool.description,
                                                          # Trae 要字符串，不是对象
                                                          "parameters": json.dumps(tool.parameters or {},
                                                                                   ensure_ascii=False)}}
                         for tool in req.tools]
        choice = req.raw.get("tool_choice")
        if isinstance(choice, str):
            body["tool_choice"] = choice
        elif isinstance(choice, dict):
            name = ((choice.get("function") or {}).get("name") if isinstance(choice.get("function"), dict) else None) \
                or choice.get("name")
            body["tool_choice"] = {"type": "function", "function": {"name": name or ""}} if name else \
                str(choice.get("type") or "auto")
    if req.temperature is not None:
        body["temperature"] = req.temperature
    return body


class TraeUpstream:
    pool = "trae"
    label = "Trae"

    @staticmethod
    def load(account_row):
        ctx = load_common(account_row)
        if not ctx.token:
            raise UpstreamError("这个账号没有可用的 JWT（x-ide-token）", status=400, code="no_credential")
        if not str(ctx.extra.get("device_id") or "").strip():
            raise UpstreamError("这个账号的凭据里没有设备号：Trae 要求 x-device-id 是客户端注册过的那个",
                                status=400, code="no_credential")
        return ctx

    @staticmethod
    def prepare(ctx, req) -> Prepared:
        return Prepared(url=HOST + CHAT_PATH, headers=headers_of(ctx), body=build_body(req, ctx))

    @staticmethod
    def parser():
        return TraeParser()

    @staticmethod
    def error(status: int, payload: dict, text: str, retry_after: float = 0.0) -> UpstreamError | None:
        code = str((payload or {}).get("code") or (payload or {}).get("error_code") or "")
        message = str((payload or {}).get("msg") or (payload or {}).get("message") or text[:200] or f"HTTP {status}")
        if code == "11128" or "request illegal" in message.lower():
            return UpstreamError(f"上游按请求指纹拦截（11128）：{message}", status=403, code="11128",
                                 upstream_status=status)
        if code == "11140" or "已被限制使用" in message:
            return UpstreamError(f"账号受限（11140）：{message}", status=403, code="11140", upstream_status=status)
        if code == MODEL_UNAVAILABLE or "model config is empty" in message.lower():
            # 模型在这个 function 下不可用：是配置问题，不该冷却账号
            return UpstreamError(f"这个模型在 Trae 当前配置下不可用（4001）：{message}", status=400,
                                 code=MODEL_UNAVAILABLE, upstream_status=status)
        if code == PLAN_LIMIT or "plan limit" in message.lower():
            return UpstreamError(f"套餐额度用尽（1005）：{message}", status=429, code=code, balance_exhausted=True,
                                 upstream_status=status)
        if code in RATE_CODES or status == 429:
            return UpstreamError(f"账号被限流：{message}", status=429, code=code or "429", retry_after=retry_after,
                                 upstream_status=status)
        if status == 401:
            return UpstreamError("账号登录态已失效，需要重新登录 Trae", status=401, code="401", upstream_status=401)
        if status >= 500:
            return UpstreamError(f"上游异常（HTTP {status}）：{message}", status=502, code=str(status),
                                 upstream_status=status)
        if status >= 400:
            return UpstreamError(f"上游拒绝（HTTP {status}）：{message}", status=status, code=code,
                                 upstream_status=status)
        return None


class TraeParser(StreamParser):
    """`event:output` / `token_usage` / `done` / `error` 四种事件；正文在 output 的 response 字段。"""

    def __init__(self):
        self.event = ""

    def feed(self, line: str) -> list:
        text = str(line or "").strip()
        if not text:
            return []
        if text.startswith("event:"):
            self.event = text[6:].strip().lower()
            return []
        if not text.startswith("data:"):
            return []
        try:
            payload = json.loads(text[5:].strip())
        except ValueError:
            return []
        if not isinstance(payload, dict):
            return []
        event = self.event or str(payload.get("event") or "").lower()
        if event == "error" or payload.get("error_code") or payload.get("code"):
            raise UpstreamError(str(payload.get("message") or payload.get("msg") or "上游返回错误"),
                                code=str(payload.get("code") or payload.get("error_code") or ""),
                                upstream_status=200)
        if event == "token_usage" or (event not in ("output", "thought", "done", "turn_completion")
                                      and any(k in payload for k in ("prompt_tokens", "completion_tokens",
                                                                    "input_tokens", "output_tokens",
                                                                    "cache_read_token"))):
            return [Chunk(usage=usage_numbers(payload))]
        if event in ("output", "thought"):
            chunk = Chunk()
            chunk.text = str(payload.get("response") or payload.get("thought") or "")
            reasoning = str(payload.get("reasoning_content") or "")
            if reasoning and not chunk.text:
                chunk.text = ""              # 思考内容不作为正文下发，只保留可见输出
            for index, call in enumerate(payload.get("tool_calls") or []):
                if not isinstance(call, dict):
                    continue
                function = call.get("function_call") or call.get("function") or {}
                chunk.tool = {"index": int(call.get("index", index) or 0), "id": call.get("id") or "",
                              "name": function.get("name") or "",
                              "arguments_delta": function.get("arguments") or ""}
            return [chunk] if (chunk.text or chunk.tool) else []
        if event == "token_usage":
            return [Chunk(usage=usage_numbers(payload))]
        if event in ("done", "turn_completion"):
            return [Chunk(finish=str(payload.get("finish_reason") or "stop"), done=True)]
        return []


register(TraeUpstream)
