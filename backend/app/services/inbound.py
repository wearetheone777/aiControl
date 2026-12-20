"""F98 入站回调：外部系统带 HMAC 签名调用 aiControl（只读）。

路由在 api/inbound.py（POST /api/inbound/event）。这一条不走面板令牌（TokenMiddleware 对它放行，
见 web.INBOUND_PATH），改由这里验签；密钥是设置项 inbound_secret（加密落库、不回显、
整台设备一份：GLOBAL_KEYS，多用户下只有管理员能设；没设 = 接口关闭，回 503）。

签名算法和自定义 Webhook 的出站签名是同一套（方向反过来、各用各的密钥）：
  X-AIControl-Timestamp  10 位 Unix 秒
  X-AIControl-Signature  "sha256=" + hex(HMAC-SHA256(secret, timestamp + "." + 原始请求体字节))
  - 时间窗：|now - timestamp| <= 300 秒
  - 重放：同一个签名 600 秒内只收一次（409）
  - 限流：每个来源 IP 每 60 秒最多 30 次（429 + Retry-After）
  - 请求体最多 64 KB（413）；不是 JSON 对象 400

动作白名单只有两个、都只读，没有任何写操作（不能签到、不能跑任务、不能改设置）：
  {"action": "ping"}        → {"ok": true, "action": "ping", "data": {"pong": true, "time": ...}}
  {"action": "quota_card"}  → {"ok": true, "action": "quota_card", "data": {"card": 配额卡}}
配额卡与面板上「推送配额卡」的是同一张（quota_card.build()，设备级汇总，不含账号别名与凭据）。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import threading
import time

from .. import config
from . import quota_card as quota_card_service
from . import settings

WINDOW_SECONDS = 300
RATE_LIMIT = 30
RATE_WINDOW = 60.0
MAX_BYTES = 64 * 1024
ACTIONS = ("ping", "quota_card")

_LOCK = threading.Lock()
_SEEN: dict[str, float] = {}          # 签名 → 过期时刻（防重放）
_HITS: dict[str, list[float]] = {}    # 来源 IP → 最近窗口内的请求时刻（限流）


def _rate_ok(source: str, now: float) -> tuple[bool, float]:
    hits = [t for t in _HITS.get(source, []) if now - t < RATE_WINDOW]
    if len(hits) >= RATE_LIMIT:
        _HITS[source] = hits
        return False, max(0.0, RATE_WINDOW - (now - hits[0]))
    hits.append(now)
    _HITS[source] = hits
    return True, 0.0


def signature(secret: str, stamp: str, raw: bytes) -> str:
    """X-AIControl-Signature 头的值（与自定义 Webhook 出站签名同一算法）。"""
    digest = hmac.new(secret.encode("utf-8"), str(stamp).encode("ascii") + b"." + raw, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def reset_state() -> None:
    """测试用：清掉重放缓存与限流计数。"""
    with _LOCK:
        _SEEN.clear()
        _HITS.clear()


def handle(headers: dict, raw: bytes, source: str = "-", now: float | None = None) -> tuple[int, dict, dict]:
    """验签并分派。返回 (HTTP 状态码, JSON 应答体, 额外响应头)。headers 的键大小写都行。"""
    now = time.time() if now is None else now
    hs = {str(key).lower(): str(value) for key, value in (headers or {}).items()}
    with _LOCK:
        allowed, retry = _rate_ok(source, now)
    if not allowed:
        return 429, {"ok": False, "error": "rate_limited"}, {"Retry-After": str(max(1, math.ceil(retry)))}
    raw = raw or b""
    if len(raw) > MAX_BYTES:
        return 413, {"ok": False, "error": "too_large"}, {}
    secret = settings.get("inbound_secret") or ""
    if not secret:
        return 503, {"ok": False, "error": "inbound_disabled"}, {}
    stamp = hs.get("x-aicontrol-timestamp", "")
    given = hs.get("x-aicontrol-signature", "")
    if not stamp or not given:
        return 401, {"ok": False, "error": "missing_signature"}, {}
    if not stamp.isdigit() or len(stamp) != 10:
        return 401, {"ok": False, "error": "bad_timestamp"}, {}
    if abs(now - int(stamp)) > WINDOW_SECONDS:
        return 401, {"ok": False, "error": "timestamp_out_of_window"}, {}
    if not hmac.compare_digest(given, signature(secret, stamp, raw)):
        return 401, {"ok": False, "error": "bad_signature"}, {}
    with _LOCK:
        for old in [sig for sig, expires in _SEEN.items() if expires <= now]:
            _SEEN.pop(old, None)
        if given in _SEEN:
            return 409, {"ok": False, "error": "replay"}, {}
        _SEEN[given] = now + WINDOW_SECONDS * 2
    try:
        payload = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, ValueError):
        return 400, {"ok": False, "error": "bad_json"}, {}
    if not isinstance(payload, dict):
        return 400, {"ok": False, "error": "bad_json"}, {}
    action = payload.get("action")
    if action not in ACTIONS:
        return 400, {"ok": False, "error": "unknown_action", "actions": list(ACTIONS)}, {}
    if action == "ping":
        return 200, {"ok": True, "action": "ping",
                     "data": {"pong": True, "time": config.now().isoformat(timespec="seconds")}}, {}
    return 200, {"ok": True, "action": "quota_card", "data": {"card": quota_card_service.build()}}, {}
