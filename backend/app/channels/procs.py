"""本机进程枚举与客户端退出：只用标准库。

Windows 走 Toolhelp32 快照（ctypes），一次调用拿到全部进程名；macOS / Linux 走 ps。
接管客户端、取密钥、界面点击都要先知道"客户端在不在运行"，这里给出统一的问法。
退出客户端分两步：先礼貌请求（Windows 的 taskkill 不带 /F 是给窗口发关闭消息），
等不到再强制结束 —— 一上来就强杀可能丢掉客户端没写完的东西。
"""
from __future__ import annotations

import os
import re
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
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]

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


def image_path(pid: int) -> str:
    """这个 PID 的可执行文件完整路径；读不到返回空串（进程不存在 / 没权限）。"""
    if not isinstance(pid, int) or pid <= 0:
        return ""
    if sys.platform == "win32":
        handle = _k32.OpenProcess(0x1000, False, pid)     # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if not _k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return ""
            return buf.value
        finally:
            _k32.CloseHandle(handle)
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            first = fh.read().split(b"\0", 1)[0].decode("utf-8", "replace")
        if first:
            return first
    except OSError:
        pass
    try:
        text = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True,
                              timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    return text.strip()


def _norm_path(path: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(expand(path))))


def same_exe(pid: int, exe: str) -> bool:
    """PID 对应的可执行文件是不是配置里的 exe：路径规范化后精确相等，不认进程名。"""
    if not exe:
        return False
    actual = image_path(pid)
    return bool(actual) and _norm_path(actual) == _norm_path(exe)


def pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if sys.platform == "win32":
        return any(pid in pids for pids in image_names().values())
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _signal_pid(pid: int, force: bool) -> None:
    if sys.platform == "win32":
        args = ["taskkill", "/PID", str(pid), "/T"] + (["/F"] if force else [])
        try:
            subprocess.run(args, capture_output=True, timeout=15, **hidden_options())
        except (OSError, subprocess.SubprocessError):
            pass
        return
    import signal
    try:
        os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
    except OSError:
        pass


def _wait_pid_gone(pid: int, seconds: float) -> bool:
    import time
    deadline = time.monotonic() + seconds
    while True:
        if not pid_alive(pid):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.4)


def quit_pid(pid: int, exe: str = "", grace: float = GRACE_SECONDS) -> bool:
    """只结束这一个 PID（先礼貌请求再强杀）；给了 exe 时先核对可执行文件路径，对不上就不动。"""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if exe and not same_exe(pid, exe):
        return False
    if not pid_alive(pid):
        return True
    _signal_pid(pid, force=False)
    if _wait_pid_gone(pid, grace):
        return True
    _signal_pid(pid, force=True)
    return _wait_pid_gone(pid, grace)


def pids_for_exe(exe: str) -> list[int]:
    """按可执行文件路径找 PID（非 Windows：ps 的命令行首段）；找不到返回空。"""
    if not exe or sys.platform == "win32":
        return []
    try:
        text = subprocess.run(["ps", "-axo", "pid=,args="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for line in text.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        if _norm_path(parts[1].split()[0]) == _norm_path(exe):
            out.append(int(parts[0]))
    return out


def quit_verified(names, exe: str, grace: float = GRACE_SECONDS) -> bool:
    """退出「用户已手动开启自动重启」时还在跑的客户端：只结束 exe 路径对得上的那些 PID。

    Windows 先按进程名枚举候选 PID 再逐个核对 exe；其它系统按可执行文件路径找。不按进程名直接杀。
    """
    exe = (exe or "").strip()
    if not exe:
        return False
    if sys.platform == "win32":
        pids = [pid for pid in pids_for(names) if pid > 0 and same_exe(pid, exe)]
    else:
        pids = pids_for_exe(exe)
    for pid in pids:
        quit_pid(pid, exe, grace)
    return not any(pid_alive(pid) for pid in pids)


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


# 非 Windows 上没配 %USERPROFILE% 时的退路：客户端模板沿用了 Windows 写法，Linux 上只有 HOME
_WIN_VAR_FALLBACK = {"USERPROFILE": "HOME"}
# 三种写法一趟扫完：%NAME%、${NAME}、$NAME（先 % 后花括号，再裸 $）
_VAR_ANY = re.compile(r"%([^%]+)%|\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def _is_windows() -> bool:
    return os.name == "nt"


def _env_value(name: str) -> str | None:
    """环境变量取值；非 Windows 上 %USERPROFILE% 没配就退回 HOME。

    客户端路径模板是从 Windows 客户端现场抄下来的，Linux 上通常只有 HOME——退回 HOME 才能定位到
    ~/.zcode 这类目录。Windows 上不兜底：没配就是没配，模板原样留着（不猜一个路径出来）。
    """
    value = os.environ.get(name)
    if value is not None:
        return value
    if not _is_windows():
        fallback = _WIN_VAR_FALLBACK.get(name.upper())
        if fallback:
            return os.environ.get(fallback)
    return None


def _substitute(match: "re.Match[str]") -> str:
    """%NAME% / ${NAME} / $NAME 三选一（单趟替换，不回头再展开变量值里的字符）。"""
    name = match.group(1) or match.group(2) or match.group(3) or ""
    value = _env_value(name)
    return match.group(0) if value is None else value


def expand_path_template(template: str) -> str:
    """路径模板 → 本机路径：%VAR% / $VAR / ${VAR} / ~ 统一在这里展开（全项目唯一入口）。

    配置里的客户端路径（switcher/clients/*.json 等）是从桌面客户端现场抄下来的，既有
    %USERPROFILE%\\ 这种 Windows 写法，也有 ~/.zcode 这种 POSIX 写法。规则：

    - %NAME%、$NAME、${NAME} 在**任何平台**上按环境变量展开（deb / AppImage 也要能定位客户端目录）；
    - 未知变量原样保留：展开成空串会静默得到一个错路径，宁可让它显眼地留着；
    - 非 Windows 上 %USERPROFILE% 缺环境变量时退回 HOME；
    - 开头的 ~ 展开成当前用户家目录；
    - 非 Windows 上把反斜杠分隔符换成正斜杠（模板抄自 Windows 客户端，反斜杠在 POSIX 上只是
      普通字符，不换就永远定位不到客户端目录）。Windows 上一切照旧，与改前的
      os.path.expandvars(os.path.expanduser(path)) 逐字节一致。
    """
    text = str(template or "")
    if not text:
        return ""
    text = _VAR_ANY.sub(_substitute, text)
    if text.startswith("~"):
        text = os.path.expanduser(text)
    if not _is_windows():
        text = text.replace("\\", "/")
    return text


def expand(path: str) -> str:
    """旧名保留：内部统一走 expand_path_template，不要再各处各展 expandvars / expanduser。"""
    return expand_path_template(path)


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
