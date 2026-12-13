"""按账号串行化：同一个账号同一时刻只跑一个动作。

Trae、WorkBuddy 的 refreshToken 是一次性轮换，两个任务同时给同一个账号续期会互相作废；
成长中心的写请求额度也按账号计数，并发会让上限失准。锁只在进程内有效——同一账号不要
再让别的签到工具同时跑。用可重入锁：runner 持锁期间会再调到 checkin_service。
"""
from __future__ import annotations

import threading

_locks: dict[int, threading.RLock] = {}
_guard = threading.Lock()


def account_lock(account_id: int) -> threading.RLock:
    with _guard:
        return _locks.setdefault(account_id, threading.RLock())
