"""三种入口的请求归一、上游事件的统一表示、三种出口的渲染。

内部只有一套中间格式：ChatRequest（进）与 Chunk（出）。上游只管把自己的事件翻成 Chunk，
出口只管把 Chunk 翻成各协议要求的事件序列——新增一个上游或一种协议都不用改另一边。

为什么要归一化：OpenAI 的 messages、Anthropic 的 system 独立参数、Codex Responses 的 input items
形状都不一样；工具声明的字段名也不同（OpenAI 的 function.name、Anthropic 的 name/input_schema）。
统一成 Message / Tool 之后，上游适配层拿到的是同一种结构，各家要求的差别（比如 WorkBuddy 要求
首条必须是 system、Trae 要求把 parameters 转成字符串）就在上游里就地处理。
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import dataclass, field

PROTOCOLS = ("openai", "anthropic", "codex")
TEXT_TYPES = ("text", "input_text", "output_text", "text/plain")


class BadRequest(ValueError):
    """调用方的请求本身有问题：直接回 400，不换号也不重试。"""


@dataclass
class Message:
    role: str                      # system / user / assistant / tool
    content: str = ""
    name: str = ""
    tool_calls: list = field(default_factory=list)   # [{"id","name","arguments"}]
    tool_call_id: str = ""

    def as_openai(self) -> dict:
        out: dict = {"role": self.role, "content": self.content}
        if self.name:
            out["name"] = self.name
        if self.tool_calls:
            out["tool_calls"] = [{"id": c.get("id") or f"call_{i}", "type": "function",
                                  "function": {"name": c.get("name") or "",
                                               "arguments": c.get("arguments") or "{}"}}
                                 for i, c in enumerate(self.tool_calls)]
        if self.tool_call_id:
            out["tool_call_id"] = self.tool_call_id
        return out


@dataclass
class Tool:
    name: str
    description: str = ""
    parameters: dict = field(default_factory=dict)


@dataclass
class ChatRequest:
    model: str = ""
    pool: str = ""                                  # 模型名前缀指定的池，空表示按默认顺序
    messages: list = field(default_factory=list)
    tools: list = field(default_factory=list)
    temperature: float | None = None
    max_tokens: int | None = None
    stream: bool = False
    session_key: str = ""                         # 显式会话标识；没有时退回首条用户消息的哈希
    session_hint: str = ""                        # F45：没带显式标识时能认出终端用户的线索，见 session_hint_of
    protocol: str = "openai"
    raw: dict = field(default_factory=dict)
    upstream_model: str = ""                        # 模型路由改写后的上游真实模型名（空则用 model）
    effort: str = ""                                # F48 补：归一后的推理档位（"" / none / low / medium / high），见 effort_of
    client_ip: str = ""                             # F123：调用方来源 IP（只记日志，不参与选号）
    user_agent: str = ""                            # F123：调用方 User-Agent（只记日志，截断到 200 字）


    @property
    def model_for_upstream(self) -> str:
        return self.upstream_model or self.model

    @property
    def system(self) -> list:
        return [m for m in self.messages if m.role == "system"]

    @property
    def rest(self) -> list:
        return [m for m in self.messages if m.role != "system"]


@dataclass
class Chunk:
    """上游事件翻成内部增量。"""

    text: str = ""
    reasoning: str = ""                            # 思考链增量：模型可能只出思考不出正文
    tool: dict | None = None                       # {"index","id","name","arguments_delta"}
    usage: dict | None = None                      # {"input","output","cached","credits"}
    finish: str = ""                               # stop / tool_calls / length
    error: str = ""
    done: bool = False


@dataclass
class Accumulator:
    """把增量合起来：非流式响应要用它出完整消息，用量表也从这里取 token 数。"""

    text: list = field(default_factory=list)
    tools: dict = field(default_factory=dict)       # index -> {"id","name","arguments"}
    usage: dict = field(default_factory=dict)
    finish: str = ""
    started: float = field(default_factory=time.monotonic)
    first_token_ms: int = 0
    reasoning: list = field(default_factory=list)
    reasoning_cjk: int = 0       # P1-5：累计思考链字符数（CJK 按 1 token、其余 4 字符 1 token 估算）
    reasoning_other: int = 0
    saw_frame: bool = False      # 收到过任何有效数据帧（有收尾帧或用量就不算"空响应"）

    def add(self, chunk: Chunk) -> None:
        streamed = chunk.text or chunk.reasoning or chunk.tool
        if chunk.text or chunk.reasoning or chunk.tool or chunk.usage or chunk.finish:
            self.saw_frame = True
        if streamed and not self.first_token_ms:
            # 首字耗时 = 第一个有效增量（含思考链）到达的时刻，只出思考的模型才不会虚高
            self.first_token_ms = int((time.monotonic() - self.started) * 1000)
        if chunk.reasoning:
            self.reasoning.append(chunk.reasoning)
            cjk, other = _reasoning_chars(chunk.reasoning)
            self.reasoning_cjk += cjk
            self.reasoning_other += other
        if chunk.text:
            self.text.append(chunk.text)
        if chunk.tool:
            index = int(chunk.tool.get("index") or 0)
            slot = self.tools.setdefault(index, {"id": "", "name": "", "arguments": ""})
            for key in ("id", "name"):
                if chunk.tool.get(key):
                    slot[key] = chunk.tool[key]
            slot["arguments"] += chunk.tool.get("arguments_delta") or ""
        if chunk.usage:
            for key, value in chunk.usage.items():
                # P1-5：reasoning / reasoning_reported 显式 0 也要保留，才能区分「上游报了 0」和「没报」
                if value or key in ("reasoning", "reasoning_reported"):
                    self.usage[key] = value
        if chunk.finish:
            self.finish = chunk.finish

    @property
    def content(self) -> str:
        return "".join(self.text)

    @property
    def thinking(self) -> str:
        return "".join(self.reasoning)

    @property
    def reasoning_estimate(self) -> int:
        """P1-5：按已累计的思考链文本粗估推理 token 数（护栏按它判预算）。"""
        if not self.reasoning_cjk and not self.reasoning_other:
            return 0
        return self.reasoning_cjk + int(math.ceil(self.reasoning_other / 4.0))

    @property
    def tool_calls(self) -> list:
        return [dict(self.tools[k], index=k) for k in sorted(self.tools) if self.tools[k]["name"] or self.tools[k]["arguments"]]

    def assistant_message(self) -> Message:
        return Message(role="assistant", content=self.content, tool_calls=self.tool_calls)

    @property
    def finish_reason(self) -> str:
        if self.finish:
            return self.finish
        return "tool_calls" if self.tool_calls else "stop"

    @property
    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)


# ---------------------------------------------------------------- 入口归一
def _blocks_to_text(blocks) -> str:
    """Anthropic / Codex 的内容可能是字符串，也可能是 [{type:text,text:…}] 块数组。"""
    if isinstance(blocks, str):
        return blocks
    if blocks is None:
        return ""
    if isinstance(blocks, list):
        parts = []
        for block in blocks:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                if block.get("type") in TEXT_TYPES or "text" in block:
                    parts.append(str(block.get("text") or ""))
                elif block.get("type") in ("tool_result", "function_call_output"):
                    parts.append(str(block.get("content") or block.get("output") or ""))
        return "\n".join(part for part in parts if part)
    return str(blocks)


def _tool_calls_of(item) -> list:
    """tool_calls 必须是数组、每个元素是对象：字符串 / 数字元素以前会 AttributeError 500。"""
    raw = item.get("tool_calls")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise BadRequest("messages[].tool_calls 必须是数组")
    calls = []
    for call in raw:
        if not isinstance(call, dict):
            raise BadRequest("messages[].tool_calls 的元素必须是对象")
        function = call.get("function") if isinstance(call.get("function"), dict) else {}
        calls.append({"id": call.get("id") or "", "name": function.get("name") or call.get("name") or "",
                      "arguments": function.get("arguments") or call.get("arguments") or ""})
    return calls


def _messages_from_openai(body: dict) -> list:
    out = []
    for item in body.get("messages") or []:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "user")
        if role == "developer":
            role = "system"
        if role == "function":                     # 老式函数返回
            out.append(Message(role="tool", content=_blocks_to_text(item.get("content")),
                               name=str(item.get("name") or ""), tool_call_id=str(item.get("name") or "")))
            continue
        if role == "tool":
            out.append(Message(role="tool", content=_blocks_to_text(item.get("content")),
                               tool_call_id=str(item.get("tool_call_id") or "")))
            continue
        out.append(Message(role=role, content=_blocks_to_text(item.get("content")), name=str(item.get("name") or ""),
                           tool_calls=_tool_calls_of(item)))
    return out


def _messages_from_anthropic(body: dict) -> list:
    out = []
    system = body.get("system")
    if system:
        out.append(Message(role="system", content=_blocks_to_text(system)))
    for item in body.get("messages") or []:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "user")
        blocks = item.get("content")
        if isinstance(blocks, list):
            for block in blocks:
                if not isinstance(block, dict):
                    out.append(Message(role=role, content=str(block)))
                    continue
                kind = block.get("type")
                if kind == "tool_use":
                    out.append(Message(role="assistant",
                                       tool_calls=[{"id": block.get("id") or "", "name": block.get("name") or "",
                                                    "arguments": json.dumps(block.get("input") or {}, ensure_ascii=False)}]))
                elif kind == "tool_result":
                    out.append(Message(role="tool", content=_blocks_to_text(block.get("content")),
                                       tool_call_id=str(block.get("tool_use_id") or "")))
                elif kind == "thinking":
                    continue
                else:
                    out.append(Message(role=role, content=_blocks_to_text([block])))
        else:
            out.append(Message(role=role, content=_blocks_to_text(blocks)))
    return out


def _messages_from_codex(body: dict) -> list:
    out = []
    instructions = body.get("instructions")
    if instructions:
        out.append(Message(role="system", content=_blocks_to_text(instructions)))
    for item in body.get("input") or []:
        if isinstance(item, str):
            out.append(Message(role="user", content=item))
            continue
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        role = str(item.get("role") or "user")
        if kind == "function_call":
            out.append(Message(role="assistant",
                               tool_calls=[{"id": item.get("call_id") or "", "name": item.get("name") or "",
                                            "arguments": item.get("arguments") or ""}]))
        elif kind == "function_call_output":
            out.append(Message(role="tool", content=_blocks_to_text(item.get("output")),
                               tool_call_id=str(item.get("call_id") or "")))
        elif role == "assistant" and kind in (None, "message", "output_message"):
            out.append(Message(role="assistant", content=_blocks_to_text(item.get("content")),
                               tool_calls=_tool_calls_of(item)))
        else:
            out.append(Message(role="system" if role == "developer" else role, content=_blocks_to_text(item.get("content"))))
    return out


def _tools_of(body: dict, protocol: str) -> list:
    out = []
    for tool in body.get("tools") or []:
        if not isinstance(tool, dict):
            continue
        if protocol == "anthropic":
            out.append(Tool(name=str(tool.get("name") or ""), description=str(tool.get("description") or ""),
                            parameters=tool.get("input_schema") if isinstance(tool.get("input_schema"), dict) else {}))
            continue
        function = tool.get("function") if isinstance(tool.get("function"), dict) else tool
        if protocol == "codex" and tool.get("type") == "namespace":
            out += _tools_of({"tools": tool.get("tools") or []}, "codex")
            continue
        parameters = function.get("parameters")
        out.append(Tool(name=str(function.get("name") or ""), description=str(function.get("description") or ""),
                        parameters=parameters if isinstance(parameters, dict) else {}))
    return [tool for tool in out if tool.name]


def split_model(model: str) -> tuple[str, str]:
    """模型名可以带池前缀（trae/gpt-4o），用来指定走哪个池。"""
    text = str(model or "").strip()
    if "/" in text:
        pool, _, rest = text.partition("/")
        return rest.strip() or text, pool.strip().lower()
    return text, ""


# ---------------------------------------------------------------- 推理档位（F48 补）
# 三种入口表达"想让它想多深"的方式各不相同，这里归一成同一组取值放进 ChatRequest.effort：
#   ""      调用方没指定，或指定了认不出的值——认不出不回 400，今天能跑通的请求不能因此被拒
#   none    明确关闭推理
#   low / medium / high
EFFORT_LEVELS = ("none", "low", "medium", "high")

# 各入口的档位字面量 → 归一档位（大小写不敏感）。minimal / xhigh / max 在归一集合里没有对应的档：
# minimal 比 low 还低，xhigh / max 比 high 还高，都就近并入相邻的那一档。
#   · OpenAI：chat 的 reasoning_effort、Responses 的 reasoning.effort —— minimal / low / medium / high / xhigh
#   · Anthropic：output_config.effort —— low / medium / high，较新的模型另有 xhigh / max
#     （取值范围按 AWS Bedrock 与 LiteLLM 的 Anthropic 文档核对，2026-12-20；官方文档在本地区不可达）
_EFFORT_ALIASES = {"none": "none", "minimal": "low", "low": "low", "medium": "medium",
                   "high": "high", "xhigh": "high", "max": "high"}

# Anthropic 的老式扩展思考（thinking.type = enabled）只给一个 token 预算、没有档位名，按预算分档。
# 界线是经验值、可以调（tests/test_gateway_effort.py 里有边界用例）：预算下限是 1024，常见客户端的预设
# 大致落在 4k（轻）/ 10k（较重）/ 32k（最重）几档，再往上只有高预算模型才用得到——
# 所以 < 8k 记 low、< 32k 记 medium、其余记 high。
THINKING_MEDIUM_FROM = 8192
THINKING_HIGH_FROM = 32768


def effort_level(value) -> str:
    """档位字面量 → 归一档位；不是字符串或认不出时返回空串。"""
    if not isinstance(value, str):
        return ""
    return _EFFORT_ALIASES.get(value.strip().lower(), "")


def _effort_openai(body: dict) -> str:
    return effort_level(body.get("reasoning_effort"))


def _effort_codex(body: dict) -> str:
    reasoning = body.get("reasoning")
    return effort_level(reasoning.get("effort")) if isinstance(reasoning, dict) else ""


def _effort_anthropic(body: dict) -> str:
    """output_config.effort 是明确的档位名，优先；它给不出档位时才按 thinking 的 token 预算分档。"""
    output_config = body.get("output_config")
    explicit = effort_level(output_config.get("effort")) if isinstance(output_config, dict) else ""
    if explicit:
        return explicit
    thinking = body.get("thinking")
    if not isinstance(thinking, dict) or str(thinking.get("type") or "").strip().lower() != "enabled":
        return ""          # disabled 是明确关闭；adaptive 等类型没有预算，档位只在 output_config.effort 里
    budget = thinking.get("budget_tokens")
    if not isinstance(budget, int) or isinstance(budget, bool) or budget <= 0:
        return ""
    if budget < THINKING_MEDIUM_FROM:
        return "low"
    if budget < THINKING_HIGH_FROM:
        return "medium"
    return "high"


def _reasoning_chars(text: str) -> tuple[int, int]:
    """把文本分成 CJK 字符数与其他字符数（P1-5 估算用）。"""
    cjk = sum(1 for ch in str(text or "") if ord(ch) >= 0x2E80)
    return cjk, max(0, len(str(text or "")) - cjk)


def estimate_reasoning_tokens(text: str) -> int:
    """P1-5：按文本粗估推理 token 数——CJK 字符按 1 token、其余每 4 字符 1 token 向上取整。

    只用于两处：上游 usage 没报 reasoning_tokens 时落库估算（标 reasoning_estimated=1），
    以及推理 token 预算护栏在流式过程里按累计思考文本计数。
    """
    if not text:
        return 0
    cjk, other = _reasoning_chars(text)
    if not cjk and not other:
        return 0
    return cjk + int(math.ceil(other / 4.0))


_EFFORT_READERS = {"openai": _effort_openai, "anthropic": _effort_anthropic, "codex": _effort_codex}


def effort_of(body: dict, protocol: str) -> str:
    """按入口协议从请求里读出推理档位并归一；读不出返回空串，不抛错。"""
    reader = _EFFORT_READERS.get(protocol)
    return reader(body) if reader else ""


# 审计补（2026-12-25）：入参护栏边界值。模型名最长 200；max_tokens 与 gateway/config._CAPS_LIMITS 的上限一致。
MAX_MODEL_LENGTH = 200
MAX_TOKENS_LIMIT = 1_000_000


def _clean_model(raw) -> tuple[str, str]:
    """取模型名并做边界校验：必须是字符串、去首尾空白后非空、≤200 字、不含控制字符与内部空白。

    \"bad\\nmodel\" / NUL / 超长这类值以前会原样发给上游并回显进响应体，现在提前 400。
    """
    if not isinstance(raw, str):
        raise BadRequest("model 必须是字符串")
    text = raw.strip()
    if not text:
        raise BadRequest("缺少 model")
    if len(text) > MAX_MODEL_LENGTH:
        raise BadRequest(f"model 太长（上限 {MAX_MODEL_LENGTH} 字）")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise BadRequest("model 含非法字符（空白 / 控制字符）")
    return split_model(text)


def _clean_max_tokens(body: dict) -> int | None:
    """max_tokens / max_output_tokens 边界校验：只收有限的正整数或有限正浮点（向下取整）。

    以前 Infinity / 1e309 会把 int() 抛 OverflowError 变 500；负数与超大值则静默放行或原样发上游。
    现在显式给错值一律 BadRequest；没给（缺键 / None）返回 None。
    """
    raw = body.get("max_tokens")
    if raw is None:
        raw = body.get("max_output_tokens")
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise BadRequest("max_tokens 必须是数字")
    if not math.isfinite(float(raw)):
        raise BadRequest("max_tokens 必须是有限数字")
    if raw <= 0:
        raise BadRequest("max_tokens 必须大于 0")
    if raw > MAX_TOKENS_LIMIT:
        raise BadRequest(f"max_tokens 不能超过 {MAX_TOKENS_LIMIT}")
    return int(raw)


def _check_messages_field(body: dict, key: str) -> None:
    """messages / input 给了非数组（字符串、对象、数字）直接 400，别让归一循环静默变空再报没用户消息。"""
    value = body.get(key)
    if value is not None and not isinstance(value, list):
        raise BadRequest(f"{key} 必须是数组")


def normalize(body: dict, protocol: str, headers=None) -> ChatRequest:
    """入口请求 → 内部格式。协议不认识或没有用户内容时抛 BadRequest。

    headers 是入站请求头：F45 用它在客户端没带显式会话标识时找会话线索（X-Session-Id 等）。
    推理档位（effort）由 effort_of 归一；认不出的值当作没指定，不让请求失败。
    审计补：model / max_tokens / messages / tools / tool_calls 的边界值都在这里 400（带 BadRequest），
    不让坏形状掉进 500。
    """
    if protocol not in PROTOCOLS:
        raise BadRequest(f"不支持的协议：{protocol}")
    if not isinstance(body, dict):
        raise BadRequest("请求体必须是 JSON 对象")
    if protocol == "codex":
        _check_messages_field(body, "input")
    else:
        _check_messages_field(body, "messages")
    if body.get("tools") is not None and not isinstance(body.get("tools"), list):
        raise BadRequest("tools 必须是数组")
    messages = {"openai": _messages_from_openai, "anthropic": _messages_from_anthropic,
                "codex": _messages_from_codex}[protocol](body)
    messages = [m for m in messages if m.content or m.tool_calls or m.role == "system"]
    if not any(m.role in ("user", "tool") for m in messages):
        raise BadRequest("请求里没有用户消息")
    model, pool = _clean_model(body.get("model"))
    max_tokens = _clean_max_tokens(body)
    temperature = body.get("temperature")
    return ChatRequest(
        model=model, pool=pool, messages=messages, tools=_tools_of(body, protocol),
        temperature=float(temperature) if isinstance(temperature, (int, float)) and not isinstance(temperature, bool)
        and math.isfinite(float(temperature)) else None,
        max_tokens=max_tokens,
        stream=bool(body.get("stream")), session_key=session_key_of(body, messages),
        session_hint=("" if explicit_session_of(body) else session_hint_of(body, messages, headers)),
        protocol=protocol, raw=body, effort=effort_of(body, protocol))


def explicit_session_of(body: dict) -> str:
    """调用方显式带来的会话 / 终端用户标识；没有返回空串。"""
    for key in ("user", "session_id", "conversation_id", "prompt_cache_key"):
        value = body.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:120]
    return ""


def session_key_of(body: dict, messages: list) -> str:
    """会话粘连的键：调用方给的会话 id 优先，否则取首条用户消息的哈希。"""
    explicit = explicit_session_of(body)
    if explicit:
        return explicit
    first = next((m for m in messages if m.role == "user"), None)
    return hashlib.sha1(((first.content if first else "")[:512]).encode("utf-8")).hexdigest()[:16]


# F45：没带显式会话标识时，按这个顺序找能稳定认出终端用户的线索——越靠前越明确；
# 系统提示词放最后，它是"这个客户端"级别的线索，不是某一次会话的
HINT_HEADERS = ("x-session-id", "x-conversation-id")


def session_hint_of(body: dict, messages: list, headers=None) -> str:
    """没有显式会话标识时，从请求里挑一条能稳定认出终端用户的线索；一条都没有返回空串。

    线索只用来派生会话 id（见 pool.derive_session_id），不直接当粘连键：它是调用方可控的，
    必须和 Key id、服务端密钥一起过 HMAC 才能跨 Key 隔离。
    """
    metadata = body.get("metadata")
    user_id = metadata.get("user_id") if isinstance(metadata, dict) else None
    if isinstance(user_id, str) and user_id.strip():
        return "uid:" + user_id.strip()[:120]
    seen = {str(name).lower(): value for name, value in (headers or {}).items()}
    for name in HINT_HEADERS:
        value = seen.get(name)
        if isinstance(value, str) and value.strip():
            return "hdr:" + value.strip()[:120]
    system = "\n".join(m.content for m in messages if m.role == "system")
    if system.strip():
        return "sys:" + hashlib.sha256(system.encode("utf-8")).hexdigest()
    return ""


# ---------------------------------------------------------------- 出口：OpenAI
def openai_completion(request: ChatRequest, acc: Accumulator, model: str, created: int | None = None) -> dict:
    message = acc.assistant_message().as_openai()
    if acc.thinking:
        message["reasoning_content"] = acc.thinking      # 只出思考的模型：正文为空但思考要还给调用方
    return {"id": f"chatcmpl-{int(time.time() * 1000)}", "object": "chat.completion",
            "created": created or int(time.time()), "model": model,
            "choices": [{"index": 0, "finish_reason": acc.finish_reason, "message": message}],
            "usage": _usage_of(acc, request)}


def openai_reasoning_chunk(model: str, text: str, created: int) -> str:
    """思考链增量：非标准字段，不认识它的客户端会原样忽略。"""
    return openai_chunk(model, {"reasoning_content": text}, "", None, created)


def openai_chunk(model: str, delta: dict, finish: str = "", usage: dict | None = None, created: int | None = None) -> str:
    payload = {"id": f"chatcmpl-{int(time.time() * 1000)}", "object": "chat.completion.chunk",
               "created": created or int(time.time()), "model": model,
               "choices": [{"index": 0, "delta": delta, "finish_reason": finish or None}]}
    if usage:
        payload["usage"] = usage
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def openai_first_chunk(model: str, created: int) -> str:
    return openai_chunk(model, {"role": "assistant", "content": ""}, "", None, created)


def openai_tool_delta(model: str, index: int, call: dict, created: int) -> str:
    delta = {"tool_calls": [{"index": index, **({"id": call["id"], "type": "function",
                                                 "function": {"name": call["name"], "arguments": ""}} if call.get("name")
                                                else {"function": {"arguments": call.get("arguments_delta", "")}})}]}
    return openai_chunk(model, delta, "", None, created)


def openai_final(model: str, finish: str, usage: dict | None, created: int) -> str:
    return openai_chunk(model, {}, finish, usage, created) + "data: [DONE]\n\n"


def openai_error(message: str) -> str:
    return f"data: {json.dumps({'error': {'message': message, 'type': 'upstream_error'}}, ensure_ascii=False)}\n\n"


# ---------------------------------------------------------------- 出口：Anthropic
def anthropic_message(model: str, acc: Accumulator, usage: dict) -> dict:
    content = []
    if acc.thinking:
        content.append({"type": "thinking", "thinking": acc.thinking, "signature": ""})
    if acc.content:
        content.append({"type": "text", "text": acc.content})
    for call in acc.tool_calls:
        content.append({"type": "tool_use", "id": call["id"] or f"toolu_{call['index']}", "name": call["name"],
                        "input": _json_or_text(call["arguments"])})
    return {"id": f"msg_{int(time.time() * 1000)}", "type": "message", "role": "assistant", "model": model,
            "content": content or [{"type": "text", "text": ""}], "stop_reason": _anthropic_stop(acc.finish_reason),
            "stop_sequence": None, "usage": {"input_tokens": int(usage.get("input") or 0),
                                             "output_tokens": int(usage.get("output") or 0)}}


def _anthropic_stop(reason: str) -> str:
    return {"tool_calls": "tool_use", "length": "max_tokens"}.get(reason, reason or "end_turn")


def _json_or_text(arguments: str):
    try:
        return json.loads(arguments or "{}")
    except ValueError:
        return {"input": arguments}


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def anthropic_start(model: str) -> str:
    return _sse("message_start", {"type": "message_start",
                                  "message": {"id": f"msg_{int(time.time() * 1000)}", "type": "message",
                                              "role": "assistant", "model": model, "content": [],
                                              "usage": {"input_tokens": 0, "output_tokens": 0}}}) \
        + _sse("content_block_start", {"type": "content_block_start", "index": 0,
                                       "content_block": {"type": "text", "text": ""}})


def anthropic_thinking_delta(text: str) -> str:
    return _sse("content_block_delta", {"type": "content_block_delta", "index": 0,
                                        "delta": {"type": "thinking_delta", "thinking": text}})


def anthropic_text(model: str, text: str) -> str:
    return _sse("content_block_delta", {"type": "content_block_delta", "index": 0,
                                        "delta": {"type": "text_delta", "text": text}})


def anthropic_tool_start(index: int, call: dict) -> str:
    return _sse("content_block_start", {"type": "content_block_start", "index": index,
                                        "content_block": {"type": "tool_use", "id": call.get("id") or f"toolu_{index}",
                                                           "name": call.get("name") or "", "input": {}}})


def anthropic_tool_delta(index: int, arguments: str) -> str:
    return _sse("content_block_delta", {"type": "content_block_delta", "index": index,
                                        "delta": {"type": "input_json_delta", "partial_json": arguments}})


def anthropic_stop(acc: Accumulator, usage: dict) -> str:
    return _sse("content_block_stop", {"type": "content_block_stop", "index": max(len(acc.tools), 1) - 1}) \
        + _sse("message_delta", {"type": "message_delta", "delta": {"stop_reason": _anthropic_stop(acc.finish_reason),
                                                                    "stop_sequence": None},
                                 "usage": {"output_tokens": int(usage.get("output") or 0)}}) \
        + _sse("message_stop", {"type": "message_stop"})


def anthropic_error(message: str) -> str:
    return _sse("error", {"type": "error", "error": {"type": "upstream_error", "message": message}})


# ---------------------------------------------------------------- 出口：Codex Responses
def codex_response(model: str, acc: Accumulator, usage: dict, response_id: str) -> dict:
    output = []
    if acc.thinking:
        output.append({"type": "reasoning", "id": f"rs_{response_id}",
                       "summary": [{"type": "summary_text", "text": acc.thinking}]})
    if acc.content:
        output.append({"type": "message", "role": "assistant",
                       "content": [{"type": "output_text", "text": acc.content, "annotations": []}]})
    for call in acc.tool_calls:
        output.append({"type": "function_call", "call_id": call["id"] or f"call_{call['index']}",
                       "name": call["name"], "arguments": call["arguments"] or "{}"})
    return {"id": response_id, "object": "response", "model": model, "status": "completed",
            "output": output, "usage": _usage_of(acc, None)}


def codex_created(model: str, response_id: str) -> str:
    return _sse("response.created", {"type": "response.created",
                                     "response": {"id": response_id, "object": "response", "model": model,
                                                  "status": "in_progress", "output": []}})


def codex_reasoning_delta(response_id: str, text: str) -> str:
    return _sse("response.reasoning_summary_text.delta",
                {"type": "response.reasoning_summary_text.delta", "item_id": response_id,
                 "output_index": 0, "summary_index": 0, "delta": text})


def codex_text_delta(response_id: str, index: int, text: str) -> str:
    return _sse("response.output_text.delta", {"type": "response.output_text.delta", "item_id": response_id,
                                               "output_index": index, "content_index": 0, "delta": text})


def codex_item_start(item: dict, index: int) -> str:
    return _sse("response.output_item.added", {"type": "response.output_item.added", "output_index": index, "item": item})


def codex_item_done(item: dict, index: int) -> str:
    return _sse("response.output_item.done", {"type": "response.output_item.done", "output_index": index, "item": item})


def codex_completed(model: str, acc: Accumulator, usage: dict, response_id: str) -> str:
    return _sse("response.completed", {"type": "response.completed",
                                       "response": {"id": response_id, "object": "response", "model": model,
                                                    "status": "completed", "output": [], "usage": _usage_of(acc, None)}})


def codex_error(message: str) -> str:
    return _sse("response.failed", {"type": "response.failed",
                                    "response": {"status": "failed", "error": {"type": "upstream_error",
                                                                               "message": message}}})


# ---------------------------------------------------------------- 公共小工具
def _usage_of(acc: Accumulator, request: ChatRequest | None) -> dict:
    usage = acc.usage or {}
    out = {"prompt_tokens": int(usage.get("input") or 0), "completion_tokens": int(usage.get("output") or 0),
           "total_tokens": int(usage.get("input") or 0) + int(usage.get("output") or 0)}
    if usage.get("cached"):
        out["prompt_tokens_details"] = {"cached_tokens": int(usage["cached"])}
    return out


def usage_numbers(usage: dict) -> dict:
    """把各家用量字段统一成内部记法，供用量表落库。

    P1-5 推理 token：OpenAI chat 在 completion_tokens_details.reasoning_tokens、Responses 在
    output_tokens_details.reasoning_tokens，部分上游直接给顶层 reasoning_tokens / thinking_tokens；
    有任何一种字段就原样取（即使报 0 也标 reasoning_reported=True），没有就不标、由调用方决定是否估算。
    """
    if not isinstance(usage, dict):
        return {}
    details = usage.get("prompt_tokens_details") if isinstance(usage.get("prompt_tokens_details"), dict) else {}
    completion_details = usage.get("completion_tokens_details") if isinstance(usage.get("completion_tokens_details"), dict) else {}
    output_details = usage.get("output_tokens_details") if isinstance(usage.get("output_tokens_details"), dict) else {}
    reasoning_keys = ("reasoning_tokens", "reasoning_token", "thinking_tokens", "reasoning")
    reported = any(key in usage for key in reasoning_keys) or "reasoning_tokens" in completion_details \
        or "reasoning_tokens" in output_details
    raw_reasoning = (usage.get("reasoning_tokens") or usage.get("reasoning_token")
                     or usage.get("thinking_tokens") or usage.get("reasoning")
                     or completion_details.get("reasoning_tokens")
                     or output_details.get("reasoning_tokens") or 0)
    try:
        reasoning = max(0, int(raw_reasoning or 0))
    except (TypeError, ValueError):
        reasoning = 0
    out = {"input": int(usage.get("input") or usage.get("input_tokens") or usage.get("prompt_tokens") or 0),
           "output": int(usage.get("output") or usage.get("output_tokens") or usage.get("completion_tokens") or 0),
           # 缓存命中各家用名不同：OpenAI 的 cached_tokens、Trae/Qoder 的 cache_read_token
           "cached": int(usage.get("cached") or usage.get("cached_tokens") or details.get("cached_tokens")
                         or usage.get("cache_read_token") or usage.get("cache_read_input_tokens") or 0),
           "credits": float(usage.get("credits") or usage.get("credit") or 0)
                      if isinstance(usage.get("credits") or usage.get("credit"), (int, float)) else 0.0,
           "reasoning": reasoning}
    if reported:
        out["reasoning_reported"] = True
    return out


def sse_line(data: str) -> str:
    return f"data: {data}\n\n"


def sse_data_of(line: str) -> str | None:
    """取 SSE 的 data 载荷；event:/id:/retry:/注释/空行都返回 None（各上游都按行发 data）。"""
    text = str(line or "").strip()
    if not text or text.startswith(":") or not text.lower().startswith("data:"):
        return None
    return text[5:].strip()


def sse_comment(text: str) -> str:
    """SSE 注释帧：用来做 keep-alive，客户端会忽略但连接不会被认为空闲。"""
    return f": {text}\n\n"


def error_body(message: str, code: str = "gateway_error", status: int = 502) -> dict:
    return {"error": {"message": message, "type": code, "code": code, "status": status}}
