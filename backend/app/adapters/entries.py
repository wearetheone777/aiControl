"""平台入口（base URL）的主备选择与按入口熔断。

每个平台按版本（cn / intl）登记一组入口：第一个是主入口，后面是备用入口。适配器发请求前
问这里「现在该走哪个入口」，请求结束后回报入口健康：

  · 入口级故障 = 连接没建起来（DNS 失败、连接被拒、连接超时）或网关 502 / 503 / 504。
    业务 4xx / 429 / 500 是账号或服务本身的问题，不算入口故障。
  · 同一入口连续 FAIL_THRESHOLD 次入口级故障后熔断 COOLDOWN_SECONDS 秒，期间的请求改走下一个
    健康入口；全部都在熔断期时按最早解封的排前面，不把流量直接掐死。
  · 熔断到期后放行（半开）：成功就清零；再失败立刻重新熔断，冷却时间翻倍，封顶 MAX_COOLDOWN_SECONDS。
  · 状态只在进程内（重启清零），不进备份、不进 /healthz；和账号级冷却、网关选号互不影响。
  · 适配器（`adapters/http.py` 的 `HttpAdapter.send`）和网关流式上游（`gateway/server.py`
    的 `_attempt`，WorkBuddy 池）共用同一份入口健康：适配器探到主入口不通，网关紧接着也会走备用。

2026-12-20 匿名只读实测：www.codebuddy.cn 与 copilot.tencent.com 对 WorkBuddy 国内版的
checkin-status / checkin-activity-status / resource-summary / growth tasks 返回同一套 JSON 信封
（401 invalid_token），所以国内版把 www.codebuddy.cn 登记为备用入口。国际版：真实账号 #5 的
只读 probe 在 www.workbuddy.ai 与 www.codebuddy.ai 都返回 ok（同一份令牌，不触发续期）；
www.codebuddy.cn 对该令牌回 no_session（401），所以国际版备用入口是 www.codebuddy.ai。
api.trae.com.cn 只是 OAuth 换票入口（同路径返回 404），不是 Trae 接口的备用入口，没有登记；
Trae 目前只有主入口。
"""
from __future__ import annotations

import threading
import time

DEFAULT_ENTRIES: dict[str, dict[str, tuple[str, ...]]] = {
    "workbuddy": {
        "cn": ("https://copilot.tencent.com", "https://www.codebuddy.cn"),
        "intl": ("https://www.workbuddy.ai", "https://www.codebuddy.ai"),
    },
    "trae": {
        "cn": ("https://api.trae.cn",),
        "intl": (),
    },
}
FAIL_THRESHOLD = 2
COOLDOWN_SECONDS = 300.0
MAX_COOLDOWN_SECONDS = 1800.0
DOWN_STATUSES = (502, 503, 504)

_lock = threading.Lock()
_state: dict[tuple[str, str, str], dict] = {}


def _edition(platform: str, edition: str) -> str:
    variants = DEFAULT_ENTRIES.get(platform) or {}
    return edition if edition in variants else "cn"


def entries_for(platform: str, edition: str = "cn") -> tuple[str, ...]:
    """平台在某个版本下的入口（主在前）。没登记的平台返回空元组。"""
    variants = DEFAULT_ENTRIES.get(platform) or {}
    return tuple(variants.get(_edition(platform, edition)) or ())


def _key(platform: str, edition: str, base: str) -> tuple[str, str, str]:
    return platform, edition, str(base).rstrip("/")


def _open_until(key: tuple[str, str, str], now: float) -> float:
    record = _state.get(key)
    if record and record["open_until"] > now:
        return record["open_until"]
    return 0.0


def candidates(platform: str, edition: str, bases, now: float | None = None) -> list[str]:
    """本次请求可以尝试的入口顺序：没熔断的按登记顺序在前；全部熔断时按最早解封的排。"""
    now = time.time() if now is None else now
    ordered = [str(b).rstrip("/") for b in bases if str(b).strip()]
    with _lock:
        healthy = [b for b in ordered if not _open_until(_key(platform, edition, b), now)]
        if healthy:
            return healthy
        return sorted(ordered, key=lambda b: (_state.get(_key(platform, edition, b), {}).get("open_until", 0.0),
                                              ordered.index(b)))


def pick(platform: str, edition: str, bases, now: float | None = None) -> str:
    return candidates(platform, edition, bases, now)[0]


def note_failure(platform: str, edition: str, base: str, reason: str = "", now: float | None = None) -> dict:
    """记一次入口级故障；达到阈值就熔断（半开后再失败则冷却翻倍）。返回该入口的状态副本。"""
    now = time.time() if now is None else now
    key = _key(platform, edition, base)
    with _lock:
        record = _state.get(key)
        if record is None:
            record = {"fails": 0, "cooldown": 0.0, "open_until": 0.0, "last_error": "", "opened_at": 0.0}
            _state[key] = record
        record["fails"] += 1
        record["last_error"] = str(reason)[:160]
        if record["fails"] >= FAIL_THRESHOLD:
            record["cooldown"] = min(COOLDOWN_SECONDS if not record["cooldown"] else record["cooldown"] * 2,
                                     MAX_COOLDOWN_SECONDS)
            record["open_until"] = now + record["cooldown"]
            record["opened_at"] = now
        return dict(record)


def note_success(platform: str, edition: str, base: str) -> None:
    """入口有响应（任何 <500 的 HTTP 状态）就清零它的故障计数并解除熔断。"""
    with _lock:
        _state.pop(_key(platform, edition, base), None)


def is_open(platform: str, edition: str, base: str, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    with _lock:
        return _open_until(_key(platform, edition, base), now) > 0


def reset() -> None:
    """清空全部入口状态（测试用；也可给诊断工具做手动复位）。"""
    with _lock:
        _state.clear()


def snapshot(now: float | None = None) -> dict[str, dict]:
    """诊断用：{platform:edition:base: {fails, cooldown, open, open_until, last_error}}。"""
    now = time.time() if now is None else now
    with _lock:
        out = {}
        for (platform, edition, base), record in _state.items():
            opened = record["open_until"] > now
            out[f"{platform}:{edition}:{base}"] = {
                "fails": record["fails"], "cooldown": record["cooldown"], "open": opened,
                "open_until": record["open_until"] if opened else 0.0, "last_error": record["last_error"],
            }
        return out
