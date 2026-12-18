"""原生壳能力的可选挂钩。

- 安卓：通过 Chaquopy 的 java 模块调 AppBridge；不在安卓壳里运行时静默跳过。
- 桌面（F74）：desktop_main.py 启动时把 AICTRL_HOST 设为 desktop，stdout 连着 Tauri 壳——系统通知
  打成一行 AIC_NOTIFY {"title": ..., "body": ...}，壳读到后弹出。不在壳里（浏览器模式、直接在
  终端里跑）时跳过。
"""
from __future__ import annotations

import json
import os
import sys
import threading

_BRIDGE = "com.aicontrol.app.AppBridge"
_NOTIFY_PREFIX = "AIC_NOTIFY "
_stdout_lock = threading.Lock()     # 多个任务同时发通知时，行与行不绞在一起


def call(method: str, *args) -> bool:
    """调用原生壳的静态方法；不在安卓壳里运行时返回 False。"""
    try:
        from java import jclass
        getattr(jclass(_BRIDGE), method)(*args)
        return True
    except Exception:
        return False


def _desktop_notify(title: str, text: str) -> bool:
    """把系统通知写到连着桌面壳的 stdout。

    只发 ASCII（ensure_ascii），不受控制台编码影响；文本先过一遍脱敏，通知里万一夹着令牌也不落到
    壳的日志里。stdout 是终端（没人解析协议）时什么都不打。
    """
    out = sys.stdout
    if os.environ.get("AICTRL_HOST") != "desktop" or out is None or out.isatty():
        return False
    from . import runlog
    line = _NOTIFY_PREFIX + json.dumps(
        {"title": runlog.redact(title)[:200] or "aiControl", "body": runlog.redact(text)[:1000]},
        ensure_ascii=True)
    with _stdout_lock:
        try:
            out.write(line + "\n")
            out.flush()
        except (OSError, ValueError):      # 管道已经关了：壳在退出，通知没人收
            return False
    return True


def notify(title: str, text: str) -> bool:
    """系统通知（签到没成功、积分过期预警等）：安卓走原生桥，桌面走壳的 stdout 协议。"""
    via_android = call("pushNotify", title, text)
    via_desktop = _desktop_notify(title, text)
    return via_android or via_desktop


def reschedule() -> bool:
    """任务的调度时间变了，让原生壳重排后台作业。"""
    return call("rescheduleWork")
