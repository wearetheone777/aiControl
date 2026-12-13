"""本机进程枚举与客户端退出：只用标准库。

Windows 走 Toolhelp32 快照（ctypes），一次调用拿到全部进程名；macOS / Linux 走 ps。
接管客户端、取密钥、界面点击都要先知道"客户端在不在运行"，这里给出统一的问法。
退出客户端分两步：先礼貌请求（Windows 的 taskkill 不带 /F 是给窗口发关闭消息），
等不到再强制结束 —— 一上来就强杀可能丢掉客户端没写完的东西。
"""
from __future__ import annotations

import os
import subprocess
import sys

GRACE_SECONDS = 8.0      # 礼貌退出最多等多久

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # 64 位下句柄必须按 HANDLE 声明，否则会被默认的 c_int 截断，后面每次调用都失败
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _k32.Process32FirstW.restype = wintypes.BOOL
    _k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    _k32.Process32NextW.restype = wintypes.BOOL
    _k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    _k32.CloseHandle.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]

    class _Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]


def image_names() -> dict[str, list[int]]:
    """{进程名（小写，不带路径）: [pid, …]}。枚举失败时返回空字典。"""
    if sys.platform == "win32":
        snap = _k32.CreateToolhelp32Snapshot(0x00000002, 0)          # TH32CS_SNAPPROCESS
        if not snap or snap == 2 ** 64 - 1 or snap == -1:
            return {}
        out: dict[str, list[int]] = {}
        entry = _Entry()
        entry.dwSize = ctypes.sizeof(_Entry)
        try:
            ok = _k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                name = entry.szExeFile.lower()
                if name:
                    out.setdefault(name, []).append(int(entry.th32ProcessID))
                ok = _k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            _k32.CloseHandle(snap)
        return out
    try:
        # comm 只给可执行文件名；macOS 上路径含空格的也被截成最后一段
        text = subprocess.run(["ps", "-axo", "comm=", ], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    out = {}
    for line in text.splitlines():
        name = line.strip().rsplit("/", 1)[-1].lower()
        if name:
            out.setdefault(name, []).append(0)
    return out


def running(names) -> list[str]:
    """这几个进程名里当前在运行的是哪些（原样返回，不区分大小写）。"""
    wanted = {str(name).lower() for name in names if name}
    return [name for name in names if name and str(name).lower() in image_names()]


def pids_for(names) -> list[int]:
    wanted = {str(name).lower() for name in names if name}
    table = image_names()
    return [pid for name, pids in table.items() if name in wanted for pid in pids]


def _taskkill(names: list[str], force: bool) -> None:
    for name in names:
        try:
            # /T 连子进程一起：Electron 客户端一个窗口对应好几个进程
            subprocess.run(["taskkill", *( ["/F"] if force else []), "/IM", name, "/T"], capture_output=True,
                           timeout=15, **hidden_options())
        except (OSError, subprocess.SubprocessError):
            pass


def alive(names: list[str], exe: str = "") -> bool:
    """客户端是否在运行：Windows 看进程名；其他系统按可执行文件路径找。"""
    if sys.platform == "win32":
        return bool(running(names))
    return _posix_running(exe)


def quit(names: list[str], exe: str = "", app_name: str = "") -> bool:
    """让客户端退出，返回退出后它是否已经不在运行。"""
    names = [name for name in names if name]
    if not alive(names, exe):
        return True
    if sys.platform == "win32":
        _taskkill(names, force=False)
    elif sys.platform == "darwin" and app_name:
        _run(["osascript", "-e", f'quit app "{app_name}"'])
    else:
        _run(["pkill", "-f", exe])
    if _wait_gone(names, exe, GRACE_SECONDS):
        return True
    if sys.platform == "win32":
        _taskkill(names, force=True)
    else:
        _run(["pkill", "-9", "-f", exe])
    return _wait_gone(names, exe, GRACE_SECONDS)


def _run(args: list[str]) -> None:
    try:
        subprocess.run(args, capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        pass


def _posix_running(exe: str) -> bool:
    if not exe:
        return False
    try:
        text = subprocess.run(["ps", "-axo", "args="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return any(line.strip().startswith(exe) for line in text.splitlines())


def _wait_gone(names: list[str], exe: str, seconds: float) -> bool:
    import time
    deadline = time.monotonic() + seconds
    while True:
        if not alive(names, exe):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.4)


def hidden_options() -> dict:
    """拉起子进程时不弹控制台窗口（Windows）；其他系统没有这个概念。"""
    return {"creationflags": 0x08000000} if sys.platform == "win32" else {}


def expand(path: str) -> str:
    """配置里的路径可以带 %LOCALAPPDATA% 这类环境变量（也认 ~/.…）。"""
    return os.path.expandvars(os.path.expanduser(path))


def file_version(path: str) -> str:
    """可执行文件的版本号（Windows 版本资源）；读不到或其他系统返回空串。"""
    if sys.platform != "win32" or not path or not os.path.isfile(path):
        return ""
    try:
        ver = ctypes.WinDLL("version", use_last_error=True)
        size = ver.GetFileVersionInfoSizeW(str(path), None)
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(str(path), None, size, buf):
            return ""
        pointer, length = ctypes.c_void_p(), ctypes.c_uint()
        if not ver.VerQueryValueW(buf, "\\", ctypes.byref(pointer), ctypes.byref(length)) or length.value < 4:
            return ""
        words = ctypes.cast(pointer, ctypes.POINTER(ctypes.c_uint32))
        # VS_FIXEDFILEINFO 的 dwFileVersionMS / LS：各拆成高低两个 16 位
        return ".".join(f"{(words[i] >> 16) & 0xFFFF}.{words[i] & 0xFFFF}" for i in (2, 3))
    except (OSError, AttributeError, ValueError):
        return ""
