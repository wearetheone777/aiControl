"""百度搭子（DuMate）云端网关上游池。

事实来源：同作者仓库 wearetheone777/dumate2api（MIT）的 `src/web-pool.js` / `src/dumate-web.js` /
`src/dumate-models.js` / `src/modelmap.js`（2026-12-17 读取；头注释里的真机实测记录）：

  GET  https://console.bce.baidu.com/api/dumate/app/token/get（候选域还有 https://www.dumate.cn/...）
       Cookie: 网页端 / 桌面端登录 Cookie  →  {result: {token, expired_at}}
  POST https://dumate-svc.baidu.com/gateway/apis/v1/chat/completions
       Authorization: Bearer <app token>
       X-Dumate-Client-Type: web
       X-Dumate-Account-Id: global
  · app token 约 1 小时有效；服务端按 cookie 缓存，同一 cookie 返回同一张票
  · 请求/响应是 OpenAI 兼容的流式 SSE（reasoning_content / tool_calls / usage）；
    流式请求带 stream_options:{include_usage:true} 流尾才会给 usage（本网关出站恒流式）
  · 云端实测可用的路由名：model-text / kimi-k31 / glm-53 / glm-53-flash /
    deepseek-v4-pro / deepseek-v41-flash / qwen38-flash；其他名字云端回 404
  · 只读模型目录：GET https://dumate-svc.baidu.com/gateway/apis/v1/models（同 Bearer token）
  · token 提前 5 分钟刷新；chat 401 时作废缓存并由网关 `_attempt` 对同账号重试一次

凭据与签到 / 本机导入共用账号库里的 badazi 凭据：
  {"cookie": "...", "csrf": "..."}、{"local": true, "auth_dir": ...} 或 Electron cookies 数组。

红线：与其它池一致——不伪造设备指纹、不改写请求绕过上游判定；401 / 403 / 429 按统一错误表处置。
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

import httpx

from ...adapters.badazi import BROWSER_UA, resolve_cookie
from ...adapters.local import LocalImportError
from .base import (Prepared, StreamParser, UpstreamError, credential_of, load_common, openai_delta_chunk,
                   register)

POOL = "badazi"
CHAT_URL = "https://dumate-svc.baidu.com/gateway/apis/v1/chat/completions"
TOKEN_URLS = (
    "https://console.bce.baidu.com/api/dumate/app/token/get",
    "https://www.dumate.cn/api/dumate/app/token/get",
)
USER_AGENT = BROWSER_UA
# 云端网关实测可用的模型路由名（见 dumate2api src/modelmap.js DEFAULT_CLOUD_UPSTREAM）
MODELS = ("model-text", "glm-53", "glm-53-flash", "deepseek-v4-pro", "deepseek-v41-flash",
          "qwen38-flash", "kimi-k31")
REFRESH_SKEW = 5 * 60          # token 到期前多久重新换票
TOKEN_TIMEOUT = 15.0
FALLBACK_TTL = 50 * 60         # expired_at 解析失败时的兜底有效期

_tokens: dict[int, dict] = {}


def _reset_tokens() -> None:
    """测试用：清空进程内 token 缓存。"""
    _tokens.clear()


def _expire_ts(value) -> float:
    """把 expired_at（ISO 时间字符串，可能带 Z）转成 Unix 时间戳；解析失败返回 0。"""
    if not isinstance(value, str) or not value.strip():
        return 0.0
    text = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


async def fetch_token(cookie: str) -> tuple[str, float]:
    """用网页 Cookie 换 app token，返回 (token, 到期时间戳)。

    候选域只在「这一域本身不通」（网络错误 / 5xx / 2xx 非 JSON）时切换；401/403 是凭证问题，
    直接抛 401 让网关把账号标成登录失效并换号，不再把同一份 Cookie 报给第二个域。
    """
    headers = {"Cookie": cookie, "Accept": "application/json", "User-Agent": USER_AGENT,
               "X-Dumate-Client-Type": "web",
               "Referer": "https://console.bce.baidu.com/dumate/enterprise/console"}
    last_error = "未知错误"
    async with httpx.AsyncClient(timeout=TOKEN_TIMEOUT) as client:
        for url in TOKEN_URLS:
            try:
                resp = await client.get(url, headers=headers)
            except httpx.HTTPError as e:
                last_error = f"网络错误（{type(e).__name__}）"
                continue
            if resp.status_code in (401, 403):
                raise UpstreamError("百度搭子登录态已失效，请重新登录桌面端或浏览器登录后再试",
                                    status=401, code="401", upstream_status=401)
            if resp.status_code >= 500:
                last_error = f"HTTP {resp.status_code}"
                continue
            try:
                payload = resp.json()
            except ValueError:
                last_error = f"HTTP {resp.status_code} 返回非 JSON"
                if 200 <= resp.status_code < 300:
                    continue            # 被跳登录页 / 网关页：换另一个候选域
                break
            result = payload.get("result") if isinstance(payload, dict) else None
            token = result.get("token") if isinstance(result, dict) else None
            if resp.status_code == 200 and token:
                return str(token), _expire_ts(result.get("expired_at"))
            if resp.status_code == 200:
                message = (payload.get("message") or payload.get("msg")) if isinstance(payload, dict) else ""
                last_error = str(message or "响应里没有 result.token")[:160]
            else:
                last_error = f"HTTP {resp.status_code}"
            break
    raise UpstreamError(f"取百度搭子访问令牌失败：{last_error}", status=502, code="token_unavailable",
                        upstream_status=502)


def cached_token(account_id: int) -> str:
    entry = _tokens.get(int(account_id))
    if entry and float(entry.get("expires") or 0) - REFRESH_SKEW > time.time():
        return str(entry.get("token") or "")
    return ""


def invalidate_token(account_id: int) -> None:
    """chat 401 后作废缓存：网关会对同一账号重试一次，届时重新换票。"""
    _tokens.pop(int(account_id), None)


def build_body(req) -> dict:
    """构造云端网关请求体。出站恒为流式（非流式请求由网关在本地聚合）。"""
    messages = []
    for message in req.messages:
        item = message.as_openai()
        if item.get("role") == "developer":
            item["role"] = "system"
        messages.append(item)
    body: dict = {"model": req.model_for_upstream, "messages": messages, "stream": True,
                  "stream_options": {"include_usage": True}}
    if req.max_tokens:
        body["max_tokens"] = int(req.max_tokens)
    if req.temperature is not None:
        body["temperature"] = req.temperature
    # 透传其余 OpenAI 参数（含搭子的思考档位字段），不传值为 None 的键
    for key in ("top_p", "stop", "presence_penalty", "frequency_penalty", "seed", "response_format",
                "reasoning_effort", "thinking", "enable_thinking"):
        if key in req.raw and req.raw[key] is not None:
            body[key] = req.raw[key]
    if req.tools:
        body["tools"] = [{"type": "function", "function": {"name": tool.name, "description": tool.description,
                                                            "parameters": tool.parameters or {}}}
                         for tool in req.tools]
        if req.raw.get("tool_choice") is not None:
            body["tool_choice"] = req.raw["tool_choice"]
    return body


def build_headers(token: str) -> dict:
    return {"Content-Type": "application/json", "Accept": "text/event-stream",
            "Authorization": f"Bearer {token}", "X-Dumate-Client-Type": "web",
            "X-Dumate-Account-Id": "global"}


def build_prepared(req, token: str) -> Prepared:
    return Prepared(url=CHAT_URL, headers=build_headers(token), body=build_body(req))


def _error_message(payload, text: str) -> tuple[str, str]:
    code, message = "", ""
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            code = str(error.get("code") or "")
            message = str(error.get("message") or "")
        elif isinstance(error, str):
            message = error
        code = code or str(payload.get("code") or "")
        message = message or str(payload.get("message") or payload.get("msg") or "")
    message = message or " ".join(str(text or "").split())[:200]
    return code, message


class DuMateUpstream:
    pool = POOL
    label = "百度搭子"
    verified = True
    MODELS = MODELS

    @staticmethod
    def load(account_row):
        ctx = load_common(account_row)
        cred = dict(ctx.extra)
        # load_common 会把 cookie / cookies / local / auth_dir 都留在 extra 里
        try:
            cookie, csrf = resolve_cookie(cred)
        except LocalImportError as e:
            raise UpstreamError(str(e), status=400, code="no_credential") from None
        except Exception as e:
            raise UpstreamError(f"读取百度搭子登录态失败（{type(e).__name__}: {e}）", status=400,
                                code="no_credential") from None
        if not cookie:
            raise UpstreamError("这个账号没有可用的百度搭子 Cookie：请从本机客户端导入或重新浏览器登录",
                                status=400, code="no_credential")
        ctx.extra = {**cred, "cookie": cookie, "csrf": csrf}
        return ctx

    @staticmethod
    def has_credentials(account_row) -> bool:
        """有无可尝试的登录态（候选筛选用；不读本机 Cookie 罐，真正的解析在 load 里做）。"""
        cred = credential_of(account_row)
        if cred.get("local") or cred.get("cookie"):
            return True
        cookies = cred.get("cookies")
        return isinstance(cookies, list) and bool(cookies)

    @staticmethod
    def prepare(ctx, req) -> Prepared:
        """同步入口：只用已缓存的 token；首次换票走 prepare_async（网关调用）。"""
        token = cached_token(ctx.id)
        if not token:
            raise UpstreamError("百度搭子需要先换取访问令牌", status=502, code="token_missing")
        return build_prepared(req, token)

    @staticmethod
    async def prepare_async(ctx, req) -> Prepared:
        token = cached_token(ctx.id)
        if not token:
            cookie = str(ctx.extra.get("cookie") or "")
            if not cookie:
                raise UpstreamError("这个账号没有可用的百度搭子 Cookie", status=400, code="no_credential")
            token, expires = await fetch_token(cookie)
            _tokens[int(ctx.id)] = {"token": token, "expires": expires or (time.time() + FALLBACK_TTL)}
        return build_prepared(req, token)

    @staticmethod
    def invalidate_token(account_id: int) -> None:
        invalidate_token(account_id)

    @staticmethod
    def parser():
        return DuMateParser()

    @staticmethod
    def error(status: int, payload: dict, text: str, retry_after: float = 0.0) -> UpstreamError | None:
        code, message = _error_message(payload, text)
        blob = (json.dumps(payload, ensure_ascii=False) if payload else str(text or ""))[:300]
        low = f"{code} {message} {blob}".lower()
        if status == 401 or code in ("12153", "TOKEN_EXPIRE"):
            return UpstreamError("百度搭子登录态或访问令牌已失效，请重新登录后再试", status=401,
                                 code=code or "401", upstream_status=status)
        if status == 402 or "insufficient" in low or "余额不足" in message or "积分不足" in message:
            return UpstreamError(f"百度搭子额度不足：{message or blob}", status=402, code=code or "balance",
                                 balance_exhausted=True, upstream_status=status)
        if status == 429 or "rate limit" in low or "too many" in low or "限流" in message:
            return UpstreamError(f"账号被限流：{message or blob}", status=429, code=code or "429",
                                 retry_after=retry_after, upstream_status=status)
        if status == 404 or "not found" in low or "model_not_found" in low or "模型不存在" in message:
            # 模型名不对是请求配置问题：不冷却账号。上游状态按 400 喂给统一错误表，命中
            # MODEL_PROBLEM_CODES（model_unregistered），返回给调用方的状态码仍是 404。
            return UpstreamError(f"百度搭子没有这个模型：{message or blob}", status=404,
                                 code="model_unregistered", upstream_status=400)
        if status >= 500:
            return UpstreamError(f"上游异常（HTTP {status}）：{message or blob}", status=502, code=str(status),
                                 upstream_status=status)
        if status >= 400:
            return UpstreamError(f"上游拒绝（HTTP {status}）：{message or blob}", status=status,
                                 code=code or str(status), upstream_status=status)
        return None


class DuMateParser(StreamParser):
    """标准 OpenAI 兼容 chunk 流（含 reasoning_content / tool_calls / usage / [DONE]）。"""

    def feed(self, line: str) -> list:
        chunk = openai_delta_chunk(line)
        return [chunk] if chunk else []


register(DuMateUpstream)
