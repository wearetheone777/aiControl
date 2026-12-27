"""切号与后台作业互斥：切号期间后台作业不启动新的一轮，切号结束（成功或失败）后恢复。

为什么需要：切号要关客户端、备份、还原、重启、校验，中间有几秒到一两分钟，客户端的登录态文件处于
「改到一半」。同一时刻若有一个后台作业（签到 / 余额同步 / 凭据巡视 / 到期前瞻 / 网关测活）正好在给
同一个客户端续期令牌、回写授权文件，两边就会互相覆盖——「切完一会儿就掉线」的一个来源就在这里。

做法（最小互斥，两层）：
1. 暂挂信号 = 数据目录下 `.switch-jobs.lock` 这把 OS 文件锁（和调度器 leader 锁、任务锁同一套助手）。
   切号流程（切换 / 建档 / 回滚）一开始就拿到它，结束时在 finally 里放掉；作业每一轮开跑前探一下：
   锁被人拿着就是「切号进行中」，这一轮不启动。
   - 不落任何持久标记：进程崩溃 / 被杀 / 重启时操作系统自动释放文件锁，不会留下永久暂挂。
   - 文件锁是跨进程的：桌面端、命令行、第二个实例共用同一个数据目录时同样互斥；同一进程里的第二个
     切号（另一个线程 / 又点了一次）拿不到锁就直接被拒绝，不排队。
2. 正在跑的那一轮不打断：作业的一轮用 job_round() 包起来计数，切号拿到锁后先等这些一轮自然结束
   （有上限，等不到就带着告警继续），绝不 kill 线程。

同一线程里的嵌套（切换流程校验失败时内部调用回滚）沿用外层那把锁，不会被自己挡住。

运行日志里的标志（来源 switcher / scheduler / task）：
  切号互斥：已暂挂后台作业（…）    切号开始
  切号互斥：恢复后台作业（…）      切号结束（成功、失败、抛异常都会走到）
  切号互斥：… 因切号而跳过本轮      作业在切号期间没有启动
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path

from .. import config
from ..services import runlog

LOCK_NAME = ".switch-jobs.lock"
BUSY_MESSAGE = "另一个切号操作正在进行，请等它结束后再试"
#: 拿到锁后最多等正在跑的作业轮多久（秒）。一轮通常几秒；等不到也不无限期卡住切号，带着告警继续。
DRAIN_WAIT_SECONDS = 15.0

_local = threading.local()            # depth：当前线程是不是已经持有锁（嵌套用）
_rounds = 0                           # 本进程里正在跑的作业轮数
_rounds_cond = threading.Condition()


class Gate:
    """suspend() 交给调用方的东西：held=False 表示别的切号正拿着锁，这次操作必须放弃。"""

    __slots__ = ("held",)

    def __init__(self, held: bool):
        self.held = held


def lock_path() -> Path:
    """互斥锁的落盘位置（按调用时的 DATA_DIR 算，和调度器 leader 锁一样）。"""
    return Path(config.DATA_DIR) / LOCK_NAME


def _acquire():
    # 延迟导入：task_service 顶层要导入本模块（作业侧每轮都要探锁），顶层互相导入会成环
    from ..services.task_service import _try_acquire_file_lock
    return _try_acquire_file_lock(lock_path())


def _release(handle) -> None:
    from ..services.task_service import _release_file_lock
    _release_file_lock(handle)


def suspended() -> bool:
    """此刻是否有切号在进行（任何进程、任何线程）。探一下锁：拿得到就立刻放掉，拿不到就是有人正拿着。"""
    path = lock_path()
    if not path.exists():             # 从没切过号：连锁文件都还没生成，不必每一轮都去开文件
        return False
    handle = _acquire()
    if handle is None:
        return True
    _release(handle)
    return False


def active_rounds() -> int:
    with _rounds_cond:
        return _rounds


def wait_rounds(timeout: float | None = None) -> int:
    """等正在跑的作业轮结束，最多等 timeout 秒（默认 DRAIN_WAIT_SECONDS）。返回还在跑的轮数（0 = 都结束了）。"""
    limit = DRAIN_WAIT_SECONDS if timeout is None else timeout
    with _rounds_cond:
        if not _rounds:
            return 0
        runlog.info("switcher", f"切号互斥：等 {_rounds} 轮正在跑的后台作业结束（最多 {limit:g} 秒，不打断）")
        _rounds_cond.wait_for(lambda: _rounds == 0, limit)
        left = _rounds
    if left:
        runlog.warn("switcher", f"切号互斥：等了 {limit:g} 秒仍有 {left} 轮后台作业没结束，继续切号（那一轮不会被中断）")
    return left


@contextmanager
def job_round():
    """后台作业的一轮：从开始到结束。切号拿到互斥锁后会等这一轮自然结束（有上限），见 wait_rounds。"""
    global _rounds
    with _rounds_cond:
        _rounds += 1
    try:
        yield
    finally:
        with _rounds_cond:
            _rounds -= 1
            _rounds_cond.notify_all()


@contextmanager
def suspend(label: str):
    """切号流程用它把后台作业暂挂到流程结束：with 退出就恢复，成功 / 失败 / 抛异常都一样。

    用法：
        with mutex.suspend("切换 zcode → 账号 u1") as gate:
            if not gate.held:
                return {"ok": False, "code": "switch_in_progress", ...}
            ...真正的切换...
    """
    depth = getattr(_local, "depth", 0)
    if depth:
        # 同一线程里的嵌套（切换流程内部调用回滚）：沿用外层那把锁，不重复暂挂 / 恢复
        _local.depth = depth + 1
        try:
            yield Gate(True)
        finally:
            _local.depth = depth
        return
    handle = _acquire()
    if handle is None:
        runlog.info("switcher", f"切号互斥：{label} 没有进行——{BUSY_MESSAGE}")
        yield Gate(False)
        return
    _local.depth = 1
    runlog.info("switcher", f"切号互斥：已暂挂后台作业（{label}），切号结束后恢复")
    try:
        wait_rounds()
        yield Gate(True)
    finally:
        _local.depth = 0
        _release(handle)
        runlog.info("switcher", f"切号互斥：恢复后台作业（{label}）")
