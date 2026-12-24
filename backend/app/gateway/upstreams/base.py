"""上游适配层：把内部 ChatRequest 翻成各家的请求，再把各家的事件流翻回 Chunk。

约定（server 按这个驱动，不关心上游细节）：
  load(account_row)        解密账号凭据 → AccountCtx；缺关键字段抛 UpstreamError(code="no_credential")
  prepare(ctx, req)        → Prepared(url, headers, json_body, conv_id)
  stream()                 每个请求一个解析器实例（有状态：工具调用增量要按 index 合并）
  parser.feed(line)        → list[Chunk]；遇到上游错误帧抛 UpstreamError
  parser.finish()          → 流结束时的收尾 Chunk（可空列表）

上游错误统一成 UpstreamError：带 HTTP 状态、业务码、Retry-After、是否"余额耗尽"，
pool.on_upstream_error 据此决定冷却 / 换号 / 禁用。

推理档位（F48 补）：入口归一出的 ChatRequest.effort（"" / none / low / medium / high）目前只有 Qoder 往
请求体里带（qoder.build_body，字符串形式）；百度搭子只透传调用方原样带的 OpenAI 参数，不做归一。
WorkBuddy / Trae / CodeArts 没有证据表明上游接受推理档位参数——**不要默认往这三个上游的请求体里加
reasoning_effort 之类的字段**，上游可能整条拒绝；要加得先有真实联调证据并补回放用例。
P1-5 的默认推理档位设置（gateway_reasoning_effort_default）只对类上声明 supports_reasoning_effort = True
的上游生效（目前只有 Qoder），默认关闭、不注入。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from ... import security
from ...adapters.credentials import timestamp
from ..internal import Chunk


class UpstreamError(Exception):
    """上游拒绝或传输失败。status 用于回给调用方，code 用于分类处置。"""

    def __init__(self, message: str, status: int = 502, code: str = "", retry_after: float = 0.0,
                 balance_exhausted: bool = False, upstream_status: int = 0):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = str(code or "")
        self.retry_after = float(retry_after or 0)
        self.balance_exhausted = balance_exhausted
        self.upstream_status = upstream_status or status


@dataclass
class AccountCtx:
    """一次调用需要的账号上下文（凭据只在内存里，不进日志、不回传）。"""

    id: int
    alias: str
    platform: str
    token: str = ""
    uid: str = ""
    domain: str = ""
    enterprise_id: str = ""
    nickname: str = ""
    intl: bool = False
    expires_at: float = 0.0
    extra: dict = field(default_factory=dict)

    @property
    def base(self) -> str:
        return self.extra.get("base") or ""


def credential_of(account_row) -> dict:
    try:
        data = json.loads(security.decrypt(account_row["credential_ref"]) or "{}")
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def load_common(account_row) -> AccountCtx:
    """各池共用的凭据读取：扁平与嵌套（auth / account）两种写法都认。"""
    cred = credential_of(account_row)
    auth = cred.get("auth") if isinstance(cred.get("auth"), dict) else cred
    account = cred.get("account") if isinstance(cred.get("account"), dict) else cred
    token = str(auth.get("accessToken") or auth.get("access_token") or auth.get("token") or "").strip()
    domain = str(auth.get("domain") or "").strip().lower()
    expires = timestamp(auth.get("expiresAt") or auth.get("expires_at") or 0)
    return AccountCtx(id=int(account_row["id"]), alias=str(account_row["alias"] or ""),
                      platform=str(account_row["platform"]), token=token,
                      uid=str(account.get("uid") or account.get("userId") or ""),
                      domain=domain, enterprise_id=str(account.get("enterpriseId") or ""),
                      nickname=str(account.get("nickname") or ""),
                      intl=str(cred.get("edition") or "") == "intl" or domain.endswith("workbuddy.ai"),
                      expires_at=float(expires or 0),
                      extra={k: v for k, v in cred.items() if k not in ("accessToken", "token", "auth", "account")})


@dataclass
class Prepared:
    url: str
    headers: dict
    body: dict
    conv_id: str = ""
    body_bytes: bytes | None = None      # 不为空时按原始字节发（Qoder 的编码体），忽略 body


class StreamParser:
    """上游事件 → Chunk 的基类：默认按标准 OpenAI chunk 解析（WorkBuddy 即此形）。"""

    def feed(self, line: str) -> list:
        raise NotImplementedError

    def finish(self) -> list:
        return []


def openai_delta_chunk(line: str) -> Chunk | None:
    """标准 OpenAI SSE 行 → Chunk；[DONE] 与非 data 行返回 None。"""
    from ..internal import sse_data_of
    payload = sse_data_of(line)
    if payload is None:
        return None
    if payload == "[DONE]":
        return Chunk(done=True)
    try:
        data = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    choices = data.get("choices")
    if choices is None and (data.get("code") or data.get("error")):
        raise UpstreamError(str(data.get("msg") or data.get("message") or "上游返回错误"),
                            code=str(data.get("code") or ""), upstream_status=200)
    chunk = Chunk()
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
    usage = data.get("usage")
    if isinstance(usage, dict):
        from ..internal import usage_numbers
        chunk.usage = usage_numbers(usage)
    return chunk if (chunk.text or chunk.reasoning or chunk.tool or chunk.finish or chunk.usage) else None


def sse_lines(response_lines):
    """把 async 迭代器里的行原样转发（各池都用同一套行协议）。"""
    for line in response_lines:
        yield line


POOLS: dict[str, type] = {}


def register(cls):
    POOLS[cls.pool] = cls
    return cls


def get(pool: str):
    return POOLS.get(pool)


def available_pools() -> list[str]:
    return sorted(POOLS)


def json_body_size(body: dict) -> int:
    return len(json.dumps(body, ensure_ascii=False))
