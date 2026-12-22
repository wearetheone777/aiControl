"""界面点击通道（仅 Windows，ctypes）：找窗口、置前、按比例坐标点击、窗口截图。

给没有调试端口的客户端、原生弹窗、系统安全提示用：这些界面的背后没有网页，CDP 进不去，
只能像人一样去点。元素定位优先用无障碍树里的文字（可选依赖 uiautomation），没装就退回
"每个客户端一份比例坐标"：坐标按窗口客户区的比例记，换分辨率和缩放都不用改。

约束：
  · 需要已解锁的交互桌面会话（interactive() 为真），锁屏或计划任务的后台会话里点不了；
    CDP 通道在窗口最小化时照样能跑，所以能用 CDP 的客户端不走这里；
  · 置前和 SendInput 都会动用户当前的焦点和鼠标，只在通道真正执行时才做，不拿来做检测；
  · 进程或线程按"每显示器感知"取坐标，保证读到的是物理像素，和 SendInput 用的是同一套。
"""
from __future__ import annotations

import ctypes
import struct
import sys
import zlib
from itertools import chain

from . import ChannelError

WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON = 0x0201, 0x0202, 0x0001
SW_RESTORE = 9
_INPUT_MOUSE, _MOUSE_MOVE, _MOUSE_LEFT_DOWN, _MOUSE_LEFT_UP, _MOUSE_ABSOLUTE = 0, 0x0001, 0x0002, 0x0004, 0x8000
_SM_X, _SM_Y, _SM_W, _SM_H = 76, 77, 78, 79           # 虚拟屏幕（多显示器时是全部显示器的并集）
PW_RENDERFULLCONTENT = 2
_DESKTOP_READOBJECTS = 0x0001
UIA_PACKAGE = "uiautomation"
UIA_LIMIT = 3000                                      # 无障碍树最多走多少个节点

if sys.platform == "win32":
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    for _name, _args, _rest in (
            ("GetWindowTextW", [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
            ("GetWindowTextLengthW", [wintypes.HWND], ctypes.c_int),
            ("GetClassNameW", [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
            ("GetWindowThreadProcessId", [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
            ("GetWindowRect", [wintypes.HWND, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL),
            ("GetClientRect", [wintypes.HWND, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL),
            ("ClientToScreen", [wintypes.HWND, ctypes.POINTER(wintypes.POINT)], wintypes.BOOL),
            ("PhysicalToLogicalPointForPerMonitor", [wintypes.HWND, ctypes.POINTER(wintypes.POINT)], wintypes.BOOL),
            ("IsIconic", [wintypes.HWND], wintypes.BOOL),
            ("IsWindowVisible", [wintypes.HWND], wintypes.BOOL),
            ("IsWindow", [wintypes.HWND], wintypes.BOOL),
            ("GetForegroundWindow", [], wintypes.HWND),
            ("SetForegroundWindow", [wintypes.HWND], wintypes.BOOL),
            ("BringWindowToTop", [wintypes.HWND], wintypes.BOOL),
            ("ShowWindow", [wintypes.HWND, ctypes.c_int], wintypes.BOOL),
            ("AttachThreadInput", [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL], wintypes.BOOL),
            ("GetCurrentThreadId", [], wintypes.DWORD),
            ("PostMessageW", [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], wintypes.BOOL),
            ("SendInput", [wintypes.UINT, ctypes.c_void_p, ctypes.c_int], wintypes.UINT),
            ("GetSystemMetrics", [ctypes.c_int], ctypes.c_int),
            ("GetWindowDC", [wintypes.HWND], wintypes.HDC),
            ("ReleaseDC", [wintypes.HWND, wintypes.HDC], ctypes.c_int),
            ("PrintWindow", [wintypes.HWND, wintypes.HDC, wintypes.UINT], wintypes.BOOL),
            ("OpenInputDesktop", [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
            ("CloseDesktop", [wintypes.HANDLE], wintypes.BOOL),
            ("GetProcessWindowStation", [], wintypes.HANDLE),
            ("SetThreadDpiAwarenessContext", [ctypes.c_void_p], ctypes.c_void_p)):
        try:
            _fn = getattr(_user32, _name)
            _fn.argtypes, _fn.restype = _args, _rest
        except AttributeError:
            pass                                  # 老系统没有的接口，用到时再如实返回"不支持"
    _gdi32.CreateCompatibleDC.restype, _gdi32.CreateCompatibleDC.argtypes = wintypes.HDC, [wintypes.HDC]
    _gdi32.CreateCompatibleBitmap.restype = wintypes.HDC
    _gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    _gdi32.SelectObject.restype, _gdi32.SelectObject.argtypes = wintypes.HGDIOBJ, [wintypes.HDC, wintypes.HGDIOBJ]
    _gdi32.DeleteObject.argtypes, _gdi32.DeleteDC.argtypes = [wintypes.HGDIOBJ], [wintypes.HDC]
    _gdi32.GetDIBits.restype = ctypes.c_int
    _gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HGDIOBJ, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                                 ctypes.c_void_p, wintypes.UINT]

    class _MouseInput(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]

    class _Input(ctypes.Structure):
        class _Union(ctypes.Union):
            _fields_ = [("mi", _MouseInput)]
        _anonymous_ = ("union",)
        _fields_ = [("type", wintypes.DWORD), ("union", _Union)]

    _EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def supported() -> bool:
    return sys.platform == "win32"


def interactive() -> bool:
    """当前进程是否跑在已解锁的交互桌面会话里。锁屏、服务会话（会话 0）里都点不了。"""
    if not supported():
        return False
    try:
        desktop = _user32.OpenInputDesktop(0, False, _DESKTOP_READOBJECTS)
    except AttributeError:
        return True                               # 没有这个接口的老系统：只按"是 Windows"算
    if not desktop:
        return False
    _user32.CloseDesktop(desktop)
    return True


class _Dpi:
    """进入"每显示器感知"的坐标上下文；老系统没有这个接口时什么都不做。"""

    def __enter__(self):
        self.previous = None
        if supported() and hasattr(_user32, "SetThreadDpiAwarenessContext"):
            try:
                self.previous = _user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
            except (AttributeError, OSError):
                self.previous = None
        return self

    def __exit__(self, *exc) -> None:
        if self.previous:
            _user32.SetThreadDpiAwarenessContext(self.previous)


def windows(title: str = "", class_name: str = "", visible_only: bool = True) -> list[dict]:
    """顶层窗口清单，按标题（包含即可）和窗口类名筛选。默认只列可见的、有标题的。"""
    if not supported():
        return []
    found: list[dict] = []
    want_title, want_class = title.lower(), class_name.lower()

    def describe(hwnd: int) -> dict:
        length = _user32.GetWindowTextLengthW(hwnd)
        buffer = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buffer, length + 1)
        name = ctypes.create_unicode_buffer(256)
        _user32.GetClassNameW(hwnd, name, 256)
        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        rect = wintypes.RECT()
        _user32.GetWindowRect(hwnd, ctypes.byref(rect))
        return {"hwnd": int(hwnd), "title": buffer.value, "class": name.value, "pid": int(pid.value),
                "rect": [rect.left, rect.top, rect.right, rect.bottom], "minimized": bool(_user32.IsIconic(hwnd)),
                "visible": bool(_user32.IsWindowVisible(hwnd))}

    def visit(hwnd, _lparam):
        item = describe(hwnd)
        if not item["title"] or (visible_only and not item["visible"]):
            return True
        if want_title and want_title not in item["title"].lower():
            return True
        if want_class and want_class != item["class"].lower():
            return True
        found.append(item)
        return True

    with _Dpi():
        _user32.EnumWindows(_EnumProc(visit), 0)
    return found


def find(title: str = "", class_name: str = "", visible_only: bool = False) -> dict | None:
    """按标题（包含）找第一个窗口；找不到返回 None。"""
    hits = windows(title, class_name, visible_only)
    return hits[0] if hits else None


def process_id(hwnd: int) -> int:
    """窗口所属进程的 PID（GetWindowThreadProcessId）；窗口不在了或不是 Windows 返回 0。"""
    if not supported() or not hwnd or not _user32.IsWindow(hwnd):
        return 0
    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def client_rect(hwnd: int) -> tuple[int, int, int, int]:
    """客户区在屏幕上的位置：(左, 上, 宽, 高)，物理像素。"""
    if not supported():
        raise ChannelError("unsupported_host", "界面点击只在 Windows 上可用")
    if not _user32.IsWindow(hwnd):
        raise ChannelError("no_window", "窗口已经不在了")
    with _Dpi():
        rect, origin = wintypes.RECT(), wintypes.POINT(0, 0)
        _user32.GetClientRect(hwnd, ctypes.byref(rect))
        _user32.ClientToScreen(hwnd, ctypes.byref(origin))
    return origin.x, origin.y, rect.right - rect.left, rect.bottom - rect.top


def foreground(hwnd: int) -> bool:
    """把窗口还原并置到前台；返回它现在是不是前台窗口（置不上去时不硬来，交给调用方决定）。"""
    if not supported():
        raise ChannelError("unsupported_host", "界面点击只在 Windows 上可用")
    if not _user32.IsWindow(hwnd):
        raise ChannelError("no_window", "窗口已经不在了")
    if _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, SW_RESTORE)
    if int(_user32.GetForegroundWindow() or 0) == hwnd:
        return True
    # 前台锁：只有前台进程能直接设前台窗口。把自己这个线程附到当前前台线程的输入队列上，就能设了
    current = _user32.GetCurrentThreadId()
    holder = _user32.GetWindowThreadProcessId(_user32.GetForegroundWindow(), None)
    attached = bool(holder) and int(holder) != int(current) and _user32.AttachThreadInput(current, holder, True)
    try:
        _user32.BringWindowToTop(hwnd)
        _user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            _user32.AttachThreadInput(current, holder, False)
    return int(_user32.GetForegroundWindow() or 0) == hwnd


def click(hwnd: int, x_ratio: float, y_ratio: float, post: bool = False) -> tuple[int, int]:
    """按客户区的比例点一下左键（0~1），返回点的屏幕坐标。

    post=True 时把鼠标消息直接投给这个窗口（不移动真实鼠标、不抢焦点）；测试和"窗口被挡住也要点"时用。
    默认走 SendInput：和真实鼠标同一条路，任何界面都认。
    """
    if not (0.0 <= x_ratio <= 1.0 and 0.0 <= y_ratio <= 1.0):
        raise ChannelError("bad_ratio", "坐标比例要在 0 到 1 之间")
    left, top, width, height = client_rect(hwnd)
    x, y = int(left + width * x_ratio), int(top + height * y_ratio)
    if post:
        # 消息里的坐标要换成目标窗口自己的坐标空间：高 DPI 下不感知缩放的窗口按逻辑像素算，
        # 直接投物理像素会点偏（本机实测 200% 缩放时偏出一倍）
        origin_x, origin_y = _to_logical(hwnd, left, top)
        point_x, point_y = _to_logical(hwnd, x, y)
        local = (point_y - origin_y) << 16 | (point_x - origin_x)
        _user32.PostMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, local)
        _user32.PostMessageW(hwnd, WM_LBUTTONUP, 0, local)
        return x, y
    click_at(x, y)
    return x, y


def _to_logical(hwnd: int, x: int, y: int) -> tuple[int, int]:
    """屏幕物理坐标 → 这个窗口眼里的逻辑坐标。没有这个接口的老系统上两者本来就一样。"""
    if not hasattr(_user32, "PhysicalToLogicalPointForPerMonitor"):
        return x, y
    point = wintypes.POINT(x, y)
    return (point.x, point.y) if _user32.PhysicalToLogicalPointForPerMonitor(hwnd, ctypes.byref(point)) else (x, y)


def click_at(x: int, y: int) -> None:
    """在屏幕坐标 (x, y) 上点一下左键（SendInput，物理像素）。"""
    if not supported():
        raise ChannelError("unsupported_host", "界面点击只在 Windows 上可用")
    base_x, base_y = _user32.GetSystemMetrics(_SM_X), _user32.GetSystemMetrics(_SM_Y)
    span_x, span_y = _user32.GetSystemMetrics(_SM_W) - 1, _user32.GetSystemMetrics(_SM_H) - 1
    nx = int((x - base_x) * 65535 / span_x)
    ny = int((y - base_y) * 65535 / span_y)
    events = (_Input * 3)()
    for index, (flags, dx, dy) in enumerate(((_MOUSE_MOVE | _MOUSE_ABSOLUTE, nx, ny), (_MOUSE_LEFT_DOWN, nx, ny),
                                             (_MOUSE_LEFT_UP, nx, ny))):
        events[index].type, events[index].mi.dx, events[index].mi.dy = _INPUT_MOUSE, dx, dy
        events[index].mi.dwFlags = flags
    if _user32.SendInput(3, events, ctypes.sizeof(_Input)) != 3:
        raise ChannelError("input_blocked", "系统拒绝了模拟输入（可能被安全软件拦截，或当前不是交互桌面会话）")


def locate(hwnd: int, text: str, contains: bool = False) -> dict | None:
    """用无障碍树按文字找元素，返回它在客户区里的比例坐标 {"x", "y", "rect"}。

    要装可选依赖 uiautomation（pip install uiautomation）；没装、或树里找不到，返回 None，调用方退回比例坐标。
    """
    if not supported():
        return None
    try:
        import uiautomation                                  # type: ignore[import-not-found]
    except ImportError:
        return None
    left, top, width, height = client_rect(hwnd)
    if width <= 0 or height <= 0:
        return None
    try:
        root = uiautomation.ControlFromHandle(hwnd)
    except Exception:
        return None
    queue, seen = [root], 0
    while queue and seen < UIA_LIMIT:
        node = queue.pop(0)
        seen += 1
        try:
            name, rect = node.Name, node.BoundingRectangle
        except Exception:
            continue                       # 元素在遍历过程中消失（界面刷新了）
        if name and (text in name if contains else name.strip() == text) and rect:
            x = (rect.left + rect.right) / 2 - left
            y = (rect.top + rect.bottom) / 2 - top
            if 0 <= x <= width and 0 <= y <= height:
                return {"x": x / width, "y": y / height, "name": name, "text": text}
        try:
            queue.extend(node.GetChildren())
        except Exception:
            continue
    return None


def capture(hwnd: int, scale: float = 0.5) -> bytes | None:
    """窗口截图（PrintWindow，被挡住也能截），PNG；失败返回 None。"""
    if not supported() or not _user32.IsWindow(hwnd):
        return None
    with _Dpi():
        rect = wintypes.RECT()
        _user32.GetWindowRect(hwnd, ctypes.byref(rect))
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width <= 0 or height <= 0:
        return None
    window_dc = _user32.GetWindowDC(hwnd)
    memory_dc = _gdi32.CreateCompatibleDC(window_dc)
    bitmap = _gdi32.CreateCompatibleBitmap(window_dc, width, height)
    old = _gdi32.SelectObject(memory_dc, bitmap)
    try:
        if not _user32.PrintWindow(hwnd, memory_dc, PW_RENDERFULLCONTENT):
            return None
        header = ctypes.create_string_buffer(struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0))
        pixels = ctypes.create_string_buffer(width * height * 4)
        _gdi32.GetDIBits(memory_dc, bitmap, 0, height, pixels, header, 0)
    finally:
        _gdi32.SelectObject(memory_dc, old)
        _gdi32.DeleteObject(bitmap)
        _gdi32.DeleteDC(memory_dc)
        _user32.ReleaseDC(hwnd, window_dc)
    return _png(_shrink(pixels.raw, width, height, scale), max(1, int(width * scale)), max(1, int(height * scale)))


def _shrink(bgra: bytes, width: int, height: int, scale: float) -> bytes:
    """最邻近缩放（不足一屏像素就取一个），免得截图文件太大。"""
    if scale >= 1.0:
        return bgra
    new_w, new_h = max(1, int(width * scale)), max(1, int(height * scale))
    out = bytearray(new_w * new_h * 4)
    for y in range(new_h):
        row = int(y / scale) * width * 4
        for x in range(new_w):
            source, target = row + int(x / scale) * 4, (y * new_w + x) * 4
            out[target:target + 4] = bgra[source:source + 4]
    return bytes(out)


def _png(bgra: bytes, width: int, height: int) -> bytes:
    """BGRA 位图 → PNG（纯标准库）。每行去掉 alpha、交换成 RGB，再加 PNG 的行头。"""
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    raw = bytearray()
    for y in range(height):
        row = bgra[y * width * 4:(y + 1) * width * 4]
        raw += b"\x00" + bytes(chain.from_iterable(zip(row[2::4], row[1::4], row[0::4])))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b""))
