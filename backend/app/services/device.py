"""原生壳能力的可选挂钩。

- 安卓：通过 Chaquopy 的 java 模块调 AppBridge；不在安卓壳里运行时静默跳过。
- 桌面（F74）：desktop_main.py 启动时把 AICTRL_HOST 设为 desktop，stdout 连着 Tauri 壳——系统通知
  打成一行 AIC_NOTIFY {"title": ..., "body": ...}，壳读到后弹出。不在壳里（浏览器模式、直接在
  终端里跑）时跳过。
- 安卓应用内登录页（F100）：open_login / login_navigate / login_done 经 AppBridge 交给原生 LoginActivity。
  老壳里没有这些方法（supports 先问一声）时，登录照旧走"后端自己开浏览器"那条路。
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


def supports(method: str) -> bool:
    """原生壳有没有这个方法。安卓上后端和 Java 壳打进同一个 APK，正常总是同时升级；
    这里仍然先问一声：壳里没有的方法，后端要走老路（把登录链接交给用户自己在浏览器里打开）。"""
    try:
        from java import jclass
        return getattr(jclass(_BRIDGE), method, None) is not None
    except Exception:
        return False


def notify(title: str, text: str) -> bool:
    """系统通知（签到没成功、积分过期预警等）：安卓走原生桥，桌面走壳的 stdout 协议。"""
    via_android = call("pushNotify", title, text)
    via_desktop = _desktop_notify(title, text)
    return via_android or via_desktop


# F73 账号状态：桌面壳的托盘菜单顶部显示今日签到进度（总览两行 + 各平台一行）。desktop_main.py 定期算一份
# 摘要交给这里，内容变了才写一行 AIC_STATUS {...}，壳读到后重建托盘菜单顶部的状态行、改悬停提示
_STATUS_PREFIX = "AIC_STATUS "
_STATUS_COUNTS = ("total", "active", "signed", "failed")
_last_status: dict | None = None


def _clean_status(summary: dict) -> dict:
    """摘要只留数字和平台名（各平台一行：name / signed / active），别的字段一律不带——这条线会落到壳的日志里。"""
    clean = {key: summary.get(key) for key in _STATUS_COUNTS}
    clean["platforms"] = [{key: p.get(key) for key in ("name", "signed", "active")}
                          for p in (summary.get("platforms") or []) if isinstance(p, dict)]
    return clean


def status(summary: dict) -> bool:
    """把账号状态摘要交给桌面壳（只在和上一次不同的时候写）。返回这次有没有写。"""
    global _last_status
    out = sys.stdout
    if os.environ.get("AICTRL_HOST") != "desktop" or out is None or out.isatty():
        return False
    summary = _clean_status(summary)
    if summary == _last_status:
        return False
    with _stdout_lock:
        try:
            out.write(_STATUS_PREFIX + json.dumps(summary, ensure_ascii=True) + "\n")
            out.flush()
        except (OSError, ValueError):      # 管道已经关了：壳在退出
            return False
    _last_status = summary
    return True


def reschedule() -> bool:
    """任务的调度时间变了，让原生壳重排后台作业。"""
    return call("rescheduleWork")


def open_login(session_id: str, description: str) -> bool:
    """请壳打开应用内登录页。description 是 logins.host.HostedLogin.describe() 的 JSON：
    只有要打开的地址、要拦截的回跳地址、要读 Cookie 的地址和时限，没有凭据。"""
    return call("openLogin", session_id, description)


def login_navigate(session_id: str, url: str) -> bool:
    """登录流程要让登录页访问一个地址（补建控制台会话），由壳把页面带过去。"""
    return call("loginNavigate", session_id, url)


def login_done(session_id: str, state: str, message: str) -> bool:
    """这次登录有了结论，请壳关掉登录页。只告诉它成没成（ok / failed / cancelled）和一句话原因。"""
    return call("loginDone", session_id, state, message)
