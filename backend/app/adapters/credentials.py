"""凭据 JSON 的读取与整理：accounts.credential_ref 解密后的字符串统一在这里解析。"""
from __future__ import annotations

import base64
import json
import re
import time
from datetime import datetime
from urllib.parse import unquote


class CredentialError(ValueError):
    """凭据缺失或格式不对。属于配置问题，不是签到失败。"""


def timestamp(value) -> float:
    """把 Unix 秒、毫秒、ISO 8601 字符串统一成 Unix 秒；读不出来返回 0。"""
    if value is None or isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        # 毫秒时间戳比 2001 年的秒级时间戳还大，据此区分两种单位
        return float(value) / 1000 if value > 1e11 else float(value)
    text = str(value).strip()
    if not text:
        return 0.0
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def load(raw: str | None) -> dict:
    if raw is None or not raw.strip():
        raise CredentialError("凭据未配置")
    try:
        data = json.loads(raw)
    except ValueError:
        raise CredentialError("凭据不是合法的 JSON") from None
    if not isinstance(data, dict):
        raise CredentialError("凭据必须是 JSON 对象")
    return data


def pick(source: dict, *keys, default: str = "") -> str:
    """按顺序取第一个非空值，统一转成字符串。"""
    for key in keys:
        value = source.get(key)
        if value is not None and not isinstance(value, bool) and str(value).strip():
            return str(value).strip()
    return default


def nested(cred: dict, name: str) -> dict:
    """兼容嵌套与扁平两种写法：cred[name] 是对象就用它，否则把 cred 自己当作该对象。"""
    value = cred.get(name)
    return value if isinstance(value, dict) else cred


_SECTION_KEYS = {
    "auth": {"accessToken", "refreshToken", "expiresAt", "domain", "token", "refresh_token"},
    "account": {"uid", "enterpriseId", "nickname"},
}


def merge_update(cred: dict, patch: dict) -> dict:
    """把续期产生的新字段合回原凭据，保持原有形状（原来是嵌套就写回嵌套对象）。返回新 dict，不改入参。"""
    merged = dict(cred)
    rest = dict(patch)
    for section, keys in _SECTION_KEYS.items():
        if isinstance(merged.get(section), dict):
            part = {k: rest.pop(k) for k in list(rest) if k in keys}
            if part:
                merged[section] = {**merged[section], **part}
    merged.update(rest)
    return merged


def _jwt_payload(token: str) -> dict:
    try:
        segment = token.split(".")[1]
        padded = segment + "=" * (-len(segment) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded))
    except (ValueError, TypeError, IndexError):
        return {}
    return data if isinstance(data, dict) else {}


def jwt_exp(token: str) -> float:
    """JWT 的过期时间（Unix 秒）；不是 JWT 或没有 exp 时返回 0。"""
    value = _jwt_payload(token).get("exp")
    try:
        return float(value) if value is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def jwt_uid(token: str) -> str:
    payload = _jwt_payload(token)
    for key in ("uid", "userId", "user_id", "sub"):
        value = payload.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    # Trae 新版 accessToken 把用户 id 放在嵌套的 data.id 里（{"data": {"id": "2328120646465818", ...}}，2026-12 本机实测）
    nested = payload.get("data")
    if isinstance(nested, dict):
        for key in ("id", "uid", "userId", "user_id"):
            value = nested.get(key)
            if value is not None and str(value).strip():
                return str(value).strip()
    return ""


def jwt_claim(token: str, name: str) -> str:
    """JWT payload 里的某个字段（转成字符串）；不是 JWT 或没有这个字段返回空串。"""
    value = _jwt_payload(token).get(name)
    return str(value).strip() if value is not None and str(value).strip() else ""


def days_left(expires_at: float, now: float | None = None) -> int | None:
    """距过期还有多少天（向上取整）；未知过期时间返回 None。

    now 只是「以哪一刻为基准」：不传就是当前墙钟（behavior 与改动前完全一致）。
    为什么要这个参数（2026-12-29）：日报把「现在」冻结成某个时刻渲染，但这里偷偷读
    time.time()，测试基线一过那个时刻就整体少一天——日报测试变成定时炸弹。凡是有明确
    「现在」的调用方（日报 / 周报 / 巡检传进来的 now）都应把 now 透传进来，别各自读墙钟。
    """
    if not expires_at:
        return None
    base = time.time() if now is None else float(now)
    seconds = expires_at - base
    return -(-int(seconds) // 86400) if seconds >= 0 else 0


def expiry_detail(expires_at: float, now: float | None = None) -> dict:
    left = days_left(expires_at, now)
    return {"expires_at": expires_at or None, "expires_in_days": left}

# ---------------------------------------------------------------- 会话所有权（白名单）
SESSION_OWNER_KEY = "session_owner"
OWNER_AICONTROL = "aiControl"
OWNER_EXTERNAL = "external"


def _credential_layers(cred: dict) -> tuple:
    """凭据里可能出现所有权标记的对象层：顶层 + auth / account / extra 三个嵌套段。

    审计补（2026-12-25）：以前只查顶层与 auth，account / extra 层带 external 标记会被
    白名单误判成 aiControl——嵌套层同样参与黑名单兜底，白名单仍只认顶层或 auth 的显式值。
    """
    layers = [cred]
    for name in ("auth", "account", "extra"):
        section = cred.get(name)
        if isinstance(section, dict):
            layers.append(section)
    return tuple(layers)


def session_owner_of(cred) -> str:
    """凭据的会话归属：只有白名单值 aiControl 才允许 aiControl 续期，其余一律 external。

    判定顺序（黑名单兜底 + 白名单默认拒绝）：
    1. 凭据不是字典：external；
    2. 任意一层（顶层 / auth / account / extra）带 externalSession / authFile 标记，或任一层
       显式写 session_owner=external：external；
    3. 顶层或 auth 段显式写 session_owner=aiControl：aiControl；
    4. 其余（老凭据没这个字段、手工粘贴来源不明）：external —— 不猜是自己的会话。
    """
    if not isinstance(cred, dict):
        return OWNER_EXTERNAL
    layers = _credential_layers(cred)
    for source in layers:
        if source.get("externalSession") or source.get("authFile"):
            return OWNER_EXTERNAL
    for source in layers:
        owner = str(source.get(SESSION_OWNER_KEY) or "").strip()
        if owner == OWNER_EXTERNAL:
            return OWNER_EXTERNAL
    auth = cred.get("auth") if isinstance(cred.get("auth"), dict) else {}
    for source in (cred, auth):
        if str(source.get(SESSION_OWNER_KEY) or "").strip() == OWNER_AICONTROL:
            return OWNER_AICONTROL
    return OWNER_EXTERNAL


def session_owner_allows_refresh(cred) -> bool:
    """白名单判定：只有 session_owner=aiControl 且无外部/客户端指针的凭据才允许续期。"""
    return session_owner_of(cred) == OWNER_AICONTROL and not bool(session_owner_markers(cred))


def session_owner_markers(cred) -> dict:
    """阻止续期的标记摘要（只用于提示，不含令牌）：externalSession / authFile（任意嵌套层）。"""
    if not isinstance(cred, dict):
        return {}
    out = {}
    for source in _credential_layers(cred):
        if source.get("externalSession"):
            out["externalSession"] = True
        if source.get("authFile"):
            out["authFile"] = True
    return out


# ---------------------------------------------------------------- 身份指纹（跨扁平和嵌套形状）
# 与 api/accounts 的判重口径一致：能唯一认出一个账号的字段。这里做成纯函数，扁平写法
# {"accessToken": …, "uid": …} 与客户端 auth 文件的嵌套写法 {"auth": {"accessToken": …}, "account": {"uid": …}}
# 得到同一组身份，避免同一账号在两种形状之间被认成两个。
_IDENTITY_KEYS = ("uid", "account_id", "accountId", "user_id", "userId")
_TOKEN_KEYS = ("accessToken", "access_token", "token")
_COOKIE_TOKEN_RE = re.compile(r"(?:^|;\s*)(?:raccoon_token|xhx_token)=([^;]+)")
_JWT_RE = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")


def _claim_ok(value: str) -> bool:
    """太短的值（如 "u1"）容易撞；纯数字的 user_id（如小浣熊 8570327）从 6 位起算身份。"""
    return len(value) >= 8 or (value.isdigit() and len(value) >= 6)


def _identity_sections(cred: dict) -> tuple:
    sections = [cred]
    for name in ("auth", "account"):
        part = cred.get(name)
        if isinstance(part, dict):
            sections.append(part)
    return tuple(sections)


def identity_claims(cred) -> set[str]:
    """从凭据里提取身份指纹集合：uid / userId / account_id 与 token 的 JWT uid。

    扁平写法与嵌套写法（auth / account 段）都给同一组结果；提取不到返回空集合。
    只读、不联网、不碰账号库。
    """
    out: set[str] = set()
    if not isinstance(cred, dict):
        return out
    sections = _identity_sections(cred)
    for source in sections:
        for key in _IDENTITY_KEYS:
            value = str(source.get(key) or "").strip()
            if value and _claim_ok(value):
                out.add(value)
    for source in sections:
        for key in _TOKEN_KEYS:
            token = str(source.get(key) or "").strip()
            if token:
                uid = jwt_uid(token)
                if uid and _claim_ok(uid):
                    out.add(uid)
    cookie = str(cred.get("cookie") or "")
    if cookie:
        for name in ("user_id", "uid"):
            match = re.search(rf"(?:^|;\s*){name}=([^;]+)", cookie)
            if match:
                value = unquote(match.group(1).strip()).strip('"')
                if value and _claim_ok(value):
                    out.add(value)
        token_match = _COOKIE_TOKEN_RE.search(cookie)
        token = (unquote(token_match.group(1).strip()).strip('"') if token_match
                 else (cookie.strip() if _JWT_RE.match(cookie.strip()) else ""))
        if token:
            uid = jwt_uid(token)
            if uid and _claim_ok(uid):
                out.add(uid)
    return out


def mark_owner(cred: dict, owner: str = OWNER_AICONTROL) -> dict:
    """给凭据补 session_owner（不覆盖已有字段之外的内容），返回新 dict。"""
    out = dict(cred) if isinstance(cred, dict) else {}
    if owner in (OWNER_AICONTROL, OWNER_EXTERNAL):
        out[SESSION_OWNER_KEY] = owner
    return out
