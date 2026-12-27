"""鉴权 / 续期失败的三段式分类：临时失败、被吊销、已过期。

为什么要分开（2026-12-27 WorkBuddy #33 / #67 事故）：平台回的是 invalid_token / Session has been
revoked，却被当成普通续期失败计入退避、到点再试——而被吊销的会话越试越糟（刷新令牌轮换的重用检测
会把整条会话族作废）。三类失败各有各的去处：

- transient（网络 / 5xx / 超时）：令牌没毛病，只是这一下没通。进重试队列（renew_fail_count / renew_retry_at）。
- revoked（平台原文含 revoked / invalid_token / invalid_grant / please login again，或服务端明确拒绝会话）：
  终态，不重试；凭据面板写真实原因，只能人工重登。
- expired（按本地到期时间判定已过期）：只读来源直接终态；能续的来源允许续一次。

纯函数、不依赖别的模块：适配器与服务层共用同一套判定，免得两边各判各的。
"""
from __future__ import annotations

import re

TRANSIENT = "transient"
REVOKED = "revoked"
EXPIRED = "expired"
KINDS = (TRANSIENT, REVOKED, EXPIRED)

#: 平台原文（error / error_description / msg / WWW-Authenticate）里出现这些词就是「被吊销 / 被拒绝」，不是网络问题。
#: 一律按小写比对。
REVOKED_MARKERS = (
    "revoked", "revoke", "invalid_token", "invalid-grant", "invalid_grant",
    "login again", "log in again", "session not found",
)
#: 适配器没给出明确分类时，按结果码兜底归为临时失败的几种（网络 / 超时 / 调用异常 / 另一进程正在续）
TRANSIENT_CODES = frozenset({"network", "timeout", "connect_timeout", "exception", "renew_transient", "renew_busy"})
#: 平台拒绝鉴权时可能放原文的响应头
_AUTH_HEADER = "www-authenticate"


def is_revoked_text(*texts) -> bool:
    """这几段文字里有没有「被吊销 / 被拒绝」的意思。"""
    for text in texts:
        low = str(text or "").lower()
        if any(marker in low for marker in REVOKED_MARKERS):
            return True
    return False


def auth_error_of(status: int, body, text: str = "", headers=None) -> dict:
    """平台拒绝了一次请求时，把原文取出来（只要文字、截断、不含令牌）。

    返回 {"http_status", "platform_error", "platform_error_description", "auth_failure"}，auth_failure 在
    原文带吊销字样时是 "revoked"，否则是空串（交给上层按结果类型判）。原文先看响应体的
    error / error_description（其次 message / msg），再看 WWW-Authenticate 头里的同名参数——
    WorkBuddy 把 `Session has been revoked, please login again` 放在这个头里，不在响应体里。
    """
    data = body if isinstance(body, dict) else {}
    head = {str(k).lower(): str(v) for k, v in (headers or {}).items()}.get(_AUTH_HEADER, "")
    params = _auth_params(head)
    error = _squash(data.get("error")) or _squash(params.get("error"))     # 只认 OAuth 式的 error 码；HTTP 状态另存
    description = (_squash(data.get("error_description")) or _squash(data.get("message"))
                   or _squash(data.get("msg")) or _squash(params.get("error_description")))
    return {"http_status": int(status or 0),
            "platform_error": error[:64],
            "platform_error_description": description[:200],
            "auth_failure": REVOKED if is_revoked_text(error, description, text) else ""}


def _squash(value) -> str:
    return " ".join(str(value or "").split())


_AUTH_PARAM = re.compile(r'([A-Za-z][A-Za-z0-9_-]*)\s*=\s*"([^"]*)"')


def _auth_params(header: str) -> dict:
    """`Bearer realm="copilot", error="invalid_token", error_description="a, b"` → {"error": ..., "error_description": ...}。

    按带引号的 key=value 取，不按逗号切：原文自己就带逗号（Session has been revoked, please login again）。
    """
    return {name.lower(): value for name, value in _AUTH_PARAM.findall(header or "")}


def classify_failure(out: dict | None, access_expired: bool = False) -> str:
    """一次续期 / 鉴权失败属于哪一类：transient / revoked / expired；没失败（或根本没做）返回空串。

    判定顺序：
    1. 适配器给了明确分类（detail.auth_failure）就以它为准；
    2. result=no_entry 表示「没做」（只读来源不允许续期等）：按本地到期时间判 expired，否则不算失败；
    3. 平台原文 / 文案里带吊销字样 → revoked。只有服务端回了 no_session、却没给原文的，不在这里断定是吊销——
       没有证据不能把账号判死，按最后一条走（照旧退避、到阈值发通知）；
    4. cooldown（稍后重试）/ 网络类结果码 → transient；
    5. 其余说不清的失败：令牌按本地时间已经过期就归 expired，否则按 transient 退避（宁可多试，不可漏续）。
    """
    out = out if isinstance(out, dict) else {}
    data = out.get("data") if isinstance(out.get("data"), dict) else {}
    declared = str(data.get("auth_failure") or "")
    if declared in KINDS:
        return declared
    if out.get("ok"):
        return ""
    result = str(out.get("result") or "")
    code = str(out.get("code") or "")
    if result == "no_entry":
        return EXPIRED if access_expired else ""
    if is_revoked_text(data.get("platform_error"), data.get("platform_error_description"), out.get("message")):
        return REVOKED
    if result == "cooldown" or code in TRANSIENT_CODES:
        return TRANSIENT
    return EXPIRED if access_expired else TRANSIENT
