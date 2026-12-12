"""安卓原生能力的可选挂钩。桌面端没有 java 模块（Chaquopy），一律静默跳过。"""
from __future__ import annotations

_BRIDGE = "com.aicontrol.app.AppBridge"


def call(method: str, *args) -> bool:
    """调用原生壳的静态方法；不在安卓壳里运行时返回 False。"""
    try:
        from java import jclass
        getattr(jclass(_BRIDGE), method)(*args)
        return True
    except Exception:
        return False


def notify(title: str, text: str) -> bool:
    """系统通知（积分过期预警等）。"""
    return call("pushNotify", title, text)


def reschedule() -> bool:
    """任务的调度时间变了，让原生壳重排后台作业。"""
    return call("rescheduleWork")
