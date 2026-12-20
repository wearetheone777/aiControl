"""F106 桌面壳开机自启：登录系统后自动启动 aiControl 桌面壳（Tauri 壳 exe 路径由壳经 --shell-exe 传进来）。

只在桌面形态（AICTRL_HOST=desktop）且壳 exe 路径存在时可用；浏览器模式 / 安卓不可用。
  · Windows：当前用户注册表 HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run 的 aiControl 值 = "壳 exe 路径"
    （不需要管理员权限；取消勾选就删掉这个值）；
  · Linux：~/.config/autostart/aicontrol.desktop（XDG autostart）；
  · macOS：~/Library/LaunchAgents/com.aicontrol.desktop.plist（RunAtLoad）。
不写系统级 / 全局位置，不需要管理员权限；只动自己这一项。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from xml.sax.saxutils import escape

APP_ID = "com.aicontrol.desktop"
# 测试 / 冒烟可以把注册表位置指到临时子键（AICTRL_AUTOSTART_RUN_KEY），生产用当前用户的 Run 项
WIN_RUN_KEY = os.environ.get("AICTRL_AUTOSTART_RUN_KEY") or r"Software\Microsoft\Windows\CurrentVersion\Run"
WIN_VALUE = "aiControl"
DESKTOP_ENTRY = "aicontrol.desktop"
PLIST_NAME = f"{APP_ID}.plist"


class AutostartError(Exception):
    """开关开机自启失败（系统接口报错 / 这台设备不支持）。"""


def shell_exe() -> str:
    return str(os.environ.get("AICTRL_SHELL_EXE") or "").strip()


def _norm(path: str) -> str:
    text = str(path or "").strip().strip('"').strip()
    if not text:
        return ""
    return os.path.normcase(os.path.normpath(text))


def _same_target(value: str, exe: str) -> bool:
    return bool(exe) and _norm(value) == _norm(exe)


def _platform_kind() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "linux"
    return sys.platform


def _available_reason(exe: str) -> str:
    if os.environ.get("AICTRL_HOST") != "desktop":
        return "不是在桌面壳里运行的（浏览器模式 / 安卓没有桌面壳）"
    if not exe:
        return "桌面壳没有传 --shell-exe（旧版壳不支持开机自启）"
    if not os.path.isfile(exe):
        return f"找不到桌面壳程序：{exe}"
    if _platform_kind() not in ("windows", "linux", "macos"):
        return f"这个系统（{_platform_kind()}）不支持开机自启"
    return ""


def available() -> bool:
    return not _available_reason(shell_exe())


# ---------------------------------------------------------------- Windows：注册表 Run
def _win_state(exe: str) -> bool:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY, 0, winreg.KEY_READ) as key:
            value, _kind = winreg.QueryValueEx(key, WIN_VALUE)
    except OSError:
        return False
    return _same_target(str(value), exe)


def _win_apply(enabled: bool, exe: str) -> None:
    import winreg
    if enabled:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, WIN_VALUE, 0, winreg.REG_SZ, f'"{exe}"')
        return
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, WIN_VALUE)
    except FileNotFoundError:
        pass


# ---------------------------------------------------------------- Linux：XDG autostart
def _linux_file() -> Path:
    return Path.home() / ".config" / "autostart" / DESKTOP_ENTRY


def _linux_text(exe: str) -> str:
    return ("[Desktop Entry]\nType=Application\nName=aiControl\n"
            f"Exec=\"{exe}\"\nX-GNOME-Autostart-enabled=true\n")


def _linux_state(path: Path, exe: str) -> bool:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return False
    return f'Exec="{exe}"' in text


def _linux_apply(path: Path, enabled: bool, exe: str) -> None:
    if enabled:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_linux_text(exe), encoding="utf-8")
        return
    try:
        path.unlink()
    except FileNotFoundError:
        pass


# ---------------------------------------------------------------- macOS：LaunchAgent plist
def _macos_file() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / PLIST_NAME


def _macos_text(exe: str) -> str:
    return ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
            "<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" "
            "\"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n"
            "<plist version=\"1.0\">\n<dict>\n"
            f"  <key>Label</key><string>{APP_ID}</string>\n"
            f"  <key>ProgramArguments</key><array><string>{escape(exe)}</string></array>\n"
            "  <key>RunAtLoad</key><true/>\n"
            "</dict>\n</plist>\n")


def _macos_state(path: Path, exe: str) -> bool:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return False
    return f"<string>{escape(exe)}</string>" in text


def _macos_apply(path: Path, enabled: bool, exe: str) -> None:
    if enabled:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_macos_text(exe), encoding="utf-8")
        return
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _enabled(exe: str) -> bool:
    kind = _platform_kind()
    if kind == "windows":
        return _win_state(exe)
    if kind == "linux":
        return _linux_state(_linux_file(), exe)
    if kind == "macos":
        return _macos_state(_macos_file(), exe)
    return False


def status() -> dict:
    """{"available", "enabled", "target", "platform", "reason"}。"""
    exe = shell_exe()
    reason = _available_reason(exe)
    if reason:
        return {"available": False, "enabled": False, "target": exe, "platform": _platform_kind(), "reason": reason}
    return {"available": True, "enabled": _enabled(exe), "target": exe, "platform": _platform_kind(), "reason": ""}


def set_enabled(enabled: bool) -> dict:
    """打开 / 关闭开机自启；失败抛 AutostartError。返回操作后的 status()。"""
    exe = shell_exe()
    reason = _available_reason(exe)
    if reason:
        raise AutostartError(reason)
    try:
        kind = _platform_kind()
        if kind == "windows":
            _win_apply(bool(enabled), exe)
        elif kind == "linux":
            _linux_apply(_linux_file(), bool(enabled), exe)
        elif kind == "macos":
            _macos_apply(_macos_file(), bool(enabled), exe)
    except OSError as e:
        raise AutostartError(f"设置开机自启失败：{type(e).__name__}: {e}") from None
    return status()
