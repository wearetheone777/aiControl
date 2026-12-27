"""跨进程文件锁：同一账号的刷新 / 写入在多个进程之间互斥。

为什么（2026-12-27）：进程内的单飞（adapters.refresh_guard）与账号线程锁（services.locks.account_lock）管不住
「面板 + 定时任务 + CLI」同时跑——两个进程各拿同一枚 refreshToken 去续，后到的那个会把先到刚换到的令牌
作废（服务端按重放处理，整条会话族被吊销）。

做法：每个账号一个锁文件（DATA_DIR/locks/account-<id>.lock），Windows 用 msvcrt.locking、其它平台用
fcntl.flock，非阻塞抢锁 + 带抖动的退避轮询，超过 timeout 还拿不到就抛 LockBusy（调用方按「跳过」处理，
不算失败、不进重试队列）。同一线程可重入：refresh_account 持锁期间写回凭据（save_credential）不会再死锁。
进程崩溃时句柄随进程关闭，锁自动释放，不会永久卡死。

只用标准库，不加第三方依赖（同一份后端要打进 APK / 桌面端）。
"""
from __future__ import annotations

import os
import random
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .. import config

DEFAULT_TIMEOUT = 10.0        # 与 SQLite 连接的 busy timeout 一致：另一个进程的一次续期不该超过这么久
POLL = 0.05


class LockBusy(RuntimeError):
    """等待超时仍没拿到跨进程锁：另一个进程正拿着这个账号在刷新 / 写入。"""


_held = threading.local()     # 当前线程已持有的账号 id（同线程重入用）


def lock_path(account_id: int) -> Path:
    return Path(config.DATA_DIR) / "locks" / f"account-{int(account_id)}.lock"


def _try_lock(fh) -> bool:
    if os.name == "nt":
        import msvcrt
        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    import fcntl
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(fh) -> None:
    if os.name == "nt":
        import msvcrt
        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    else:
        import fcntl
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass


@contextmanager
def process_lock(account_id: int, timeout: float | None = None):
    """拿着账号的跨进程锁执行 with 块；拿不到（超时）抛 LockBusy。同一线程可重入。"""
    key = int(account_id)
    held = getattr(_held, "keys", None)
    if held is None:
        held = _held.keys = set()
    if key in held:
        yield                                       # 重入：本线程已经拿着
        return
    wait = DEFAULT_TIMEOUT if timeout is None else max(0.0, float(timeout))
    path = lock_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+b")
    if os.name == "nt":
        fh.seek(0, os.SEEK_END)
        if fh.tell() == 0:                          # Windows 的字节区间锁要求文件里至少有一个字节
            fh.write(b"0")
            fh.flush()
    deadline = time.monotonic() + wait
    try:
        while not _try_lock(fh):
            if time.monotonic() >= deadline:
                raise LockBusy(f"账号 #{key} 的跨进程锁在 {wait:g} 秒内没有拿到（另一个进程正在刷新 / 写入）")
            time.sleep(POLL * (0.5 + random.random()))
        held.add(key)
        try:
            yield
        finally:
            held.discard(key)
            _unlock(fh)
    finally:
        fh.close()
