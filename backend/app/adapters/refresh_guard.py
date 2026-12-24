"""同一账号同一时刻只能有一个刷新者（进程内单飞）。

refreshToken 多为一次性轮换：并发 401 的两个调用方各发一次续期请求，只有一次会成功，
另一次拿旧的 refreshToken 把刚换到的令牌作废。这里按账号做进程内单飞：第一个到达的
线程真正发请求，同一时刻到达的其他线程等它的结果并复用（新令牌应用到各自适配器上）。

只保护进程内并发；跨进程 / 跨客户端（桌面客户端、容器、wb2api）仍靠「续期只能有一方」的
归属判定（channel_service.refresh_allowed_for / externalSession / authFile）。
"""
from __future__ import annotations

import hashlib
import threading
import time


class _Flight:
    __slots__ = ("done", "result", "error", "waiters")

    def __init__(self):
        self.done = threading.Event()
        self.result = None
        self.error = None
        self.waiters = 0


class SingleFlight:
    """按 key 合并同一时刻的并发调用：只执行一次，结果 / 异常共享给等待者。

    stale 给出时还带一层「刚轮换完的复用」：第一个调用方用旧令牌换到新令牌并结束后，
    另一个拿着同一枚旧令牌、稍后才到（单飞窗口已关）的调用方直接复用刚换到的结果，
    不再拿已经作废的旧 refreshToken 去续第二次。复用窗口 recent_ttl 秒，只认同一枚旧令牌。
    """

    RECENT_LIMIT = 64

    def __init__(self, recent_ttl: float = 300.0):
        self._lock = threading.Lock()
        self._flights: dict[str, _Flight] = {}
        self._recent: dict[str, tuple[str, object, float]] = {}
        self.recent_ttl = float(recent_ttl)

    def run(self, key: str, fn, stale: str | None = None):
        with self._lock:
            flight = self._flights.get(key)
            if flight is None and stale is not None:
                hit = self._recent.get(key)
                if hit is not None and hit[0] == stale and time.monotonic() - hit[2] < self.recent_ttl:
                    return hit[1]
            owner = flight is None
            if owner:
                flight = _Flight()
                self._flights[key] = flight
            else:
                flight.waiters += 1
        if not owner:
            try:
                flight.done.wait()
                if flight.error is not None:
                    raise flight.error
                return flight.result
            finally:
                with self._lock:
                    flight.waiters -= 1
        try:
            flight.result = fn()
            return flight.result
        except BaseException as exc:      # 异常也共享给等待者，避免等待者永远挂住
            flight.error = exc
            raise
        finally:
            with self._lock:
                if flight.error is None and stale is not None:
                    self._recent[key] = (stale, flight.result, time.monotonic())
                    while len(self._recent) > self.RECENT_LIMIT:
                        self._recent.pop(next(iter(self._recent)))
                flight.done.set()
                if self._flights.get(key) is flight:
                    del self._flights[key]

    def waiters(self, key: str) -> int:
        with self._lock:
            flight = self._flights.get(key)
            return int(flight.waiters) if flight is not None else 0

    def reset(self) -> None:
        with self._lock:
            self._flights.clear()
            self._recent.clear()


_DEFAULT = SingleFlight()


def single_flight(key: str, fn, stale: str | None = None):
    """同一 key 同时只执行一次 fn，其余调用等待并拿到同一结果；stale 命中刚轮换完的结果时直接复用。"""
    return _DEFAULT.run(key, fn, stale=stale)


def waiters(key: str) -> int:
    """当前正在等这个 key 上单飞结果的线程数（排错 / 测试用）。"""
    return _DEFAULT.waiters(key)


def key_for(platform: str, account_id=None, seed: str = "") -> str:
    """单飞键：有账号 id 用账号 id；直接构造适配器时用平台 + 凭据种子指纹。"""
    if account_id not in (None, ""):
        return f"{platform}:account:{int(account_id)}"
    digest = hashlib.sha256(str(seed or "").encode("utf-8")).hexdigest()[:24]
    return f"{platform}:session:{digest}"


def reset() -> None:
    _DEFAULT.reset()
