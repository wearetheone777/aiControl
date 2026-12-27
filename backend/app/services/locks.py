"""按账号串行化：同一个账号同一时刻只跑一个动作。

Trae、WorkBuddy 的 refreshToken 是一次性轮换，两个任务同时给同一个账号续期会互相作废；
成长中心的写请求额度也按账号计数，并发会让上限失准。锁只在进程内有效——同一账号不要
再让别的签到工具同时跑。用可重入锁：runner 持锁期间会再调到 checkin_service。

跨进程（面板 + 定时任务 + CLI 同时跑）用 process_lock：按账号的文件锁 + 退避轮询，
拿不到抛 LockBusy；同一线程可重入。实现见 services/process_lock.py。
"""
from __future__ import annotations

import threading

from .process_lock import DEFAULT_TIMEOUT as PROCESS_LOCK_TIMEOUT, LockBusy, lock_path, process_lock

_locks: dict[int, threading.RLock] = {}
_guard = threading.Lock()


def account_lock(account_id: int) -> threading.RLock:
    with _guard:
        return _locks.setdefault(account_id, threading.RLock())
