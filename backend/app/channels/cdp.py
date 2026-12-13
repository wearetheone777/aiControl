"""Chrome DevTools Protocol 客户端：纯标准库的 WebSocket，只连本机调试端口。

两种连接，同一条协议：
  Cdp    浏览器级（/json/version 给的 webSocketDebuggerUrl），不依赖任何页面，
         可以直接调 Storage.getCookies —— 浏览器登录读 Cookie 用的就是它；
  Page   页面级（/json/list 里某个 target 的 webSocketDebuggerUrl），在那一页里执行 JS、
         取元素坐标、发鼠标事件、截图 —— 接管桌面客户端（channels/takeover.py）用的它是。

握手、文本帧收发（含分片和 ping）、同步调用一个方法都在 WebSocket 里。不引入 Playwright / Node，
安卓端同一份代码也能跑（但安卓上没有可接管的客户端，能力矩阵里 CDP 一栏是"不支持"）。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import time
import urllib.request
from urllib.parse import urlsplit

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_TEXT, OP_CLOSE, OP_PING, OP_PONG = 0x1, 0x8, 0x9, 0xA

# 调试端口只在本机回环上，绕开系统代理设置
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# 按文字找可点元素：文案完全相等、可见、尺寸不小于 4px；同一段文字常嵌着三四层，取面积最小的那个（最深的节点）
_CLICK_TEXT_JS = """(() => {
    const wanted = %s;
    const cands = [];
    for (const el of document.querySelectorAll('button,a,[role=button],div,span,li,label,p')) {
        const t = (el.innerText || '').trim();
        if (!wanted.includes(t)) continue;
        const r = el.getBoundingClientRect();
        if (r.width < 4 || r.height < 4) continue;
        cands.push({x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2), t, a: r.width * r.height});
    }
    if (!cands.length) return null;
    cands.sort((a, b) => a.a - b.a);
    return cands[0];
})()"""
_RECT_JS = """(() => {
    const el = document.querySelector(%s);
    if (!el) return null;
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return null;
    return {x: r.x, y: r.y, w: r.width, h: r.height};
})()"""


class CdpError(Exception):
    """连不上调试端口，或浏览器回了错误。"""


class WebSocket:
    """RFC 6455 的客户端最小实现：只发文本帧，收文本帧（分片拼接），回 ping。"""

    def __init__(self, url: str, timeout: float = 10.0):
        parts = urlsplit(url)
        self._timeout = timeout
        self._sock = socket.create_connection((parts.hostname, parts.port or 80), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        request = (f"GET {parts.path} HTTP/1.1\r\nHost: {parts.hostname}:{parts.port}\r\n"
                   "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self._sock.sendall(request.encode())
        self._buffer = b""
        status, headers = self._read_handshake()
        if " 101 " not in status:
            self._sock.close()
            raise CdpError(f"浏览器拒绝了调试连接：{status.strip()}")
        expected = base64.b64encode(hashlib.sha1((key + _GUID).encode()).digest()).decode()
        if headers.get("sec-websocket-accept") != expected:
            self._sock.close()
            raise CdpError("浏览器握手校验不通过")

    @property
    def timeout(self) -> float:
        return self._timeout

    def set_timeout(self, seconds: float) -> None:
        """单个调用可以有自己的等待上限（页面里的 JS 可能要跑几十秒）。"""
        self._timeout = seconds
        self._sock.settimeout(seconds)

    def _read_exact(self, size: int) -> bytes:
        while len(self._buffer) < size:
            try:
                chunk = self._sock.recv(65536)
            except OSError as e:              # 浏览器退出时会直接重置连接，不抛裸的 socket 错误
                raise CdpError(f"调试连接断开：{type(e).__name__}") from None
            if not chunk:
                raise CdpError("调试连接被关闭")
            self._buffer += chunk
        data, self._buffer = self._buffer[:size], self._buffer[size:]
        return data

    def _read_handshake(self) -> tuple[str, dict]:
        while b"\r\n\r\n" not in self._buffer:
            try:
                chunk = self._sock.recv(65536)
            except OSError as e:
                raise CdpError(f"浏览器没有回应调试握手：{type(e).__name__}") from None
            if not chunk:
                raise CdpError("浏览器没有回应调试握手")
            self._buffer += chunk
        head, self._buffer = self._buffer.split(b"\r\n\r\n", 1)
        lines = head.decode("latin-1").split("\r\n")
        headers = {}
        for line in lines[1:]:
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()
        return lines[0], headers

    @staticmethod
    def _frame(opcode: int, payload: bytes) -> bytes:
        # 客户端发出的帧必须掩码
        mask = os.urandom(4)
        length = len(payload)
        head = bytes([0x80 | opcode])
        if length < 126:
            head += bytes([0x80 | length])
        elif length < 1 << 16:
            head += bytes([0x80 | 126]) + struct.pack("!H", length)
        else:
            head += bytes([0x80 | 127]) + struct.pack("!Q", length)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return head + mask + masked

    def _read_frame(self) -> tuple[int, bool, bytes]:
        first, second = self._read_exact(2)
        opcode, final = first & 0x0F, bool(first & 0x80)
        length = second & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._read_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._read_exact(8))[0]
        if second & 0x80:                      # 服务端帧按规范不掩码；真遇到就按规范解
            mask = self._read_exact(4)
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(self._read_exact(length)))
        else:
            payload = self._read_exact(length)
        return opcode, final, payload

    def send_text(self, text: str) -> None:
        try:
            self._sock.sendall(self._frame(OP_TEXT, text.encode("utf-8")))
        except OSError as e:
            raise CdpError(f"调试连接发不出去：{type(e).__name__}") from None

    def recv_text(self) -> str:
        parts = []
        while True:
            opcode, final, payload = self._read_frame()
            if opcode == OP_CLOSE:
                raise CdpError("浏览器关闭了调试连接")
            if opcode == OP_PING:
                try:
                    self._sock.sendall(self._frame(OP_PONG, payload))
                except OSError as e:
                    raise CdpError(f"调试连接发不出去：{type(e).__name__}") from None
                continue
            if opcode == OP_PONG:
                continue
            parts.append(payload)              # OP_TEXT 或续帧（OP_CONT = 0）
            if final:
                return b"".join(parts).decode("utf-8")

    def close(self) -> None:
        try:
            self._sock.sendall(self._frame(OP_CLOSE, b""))
        except OSError:
            pass
        self._sock.close()


# ---------------------------------------------------------------- 调试端口的 HTTP 接口
def http_json(port: int, path: str, timeout: float = 5.0) -> dict | list:
    """/json/version、/json/list 这类接口。连不上（没开调试端口、进程没起来）抛 CdpError。"""
    try:
        with _NO_PROXY.open(f"http://127.0.0.1:{port}{path}", timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError) as e:
        raise CdpError(f"连不上调试端口 {port}：{type(e).__name__}") from None


def version(port: int) -> dict | None:
    """浏览器（或客户端）的主进程信息；调试端口没在监听返回 None。"""
    try:
        data = http_json(port, "/json/version")
    except CdpError:
        return None
    return data if isinstance(data, dict) else None


def targets(port: int) -> list[dict]:
    """当前所有调试 target（页面、后台页、worker…）。端口没开返回空列表。"""
    try:
        data = http_json(port, "/json/list")
    except CdpError:
        return []
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# ---------------------------------------------------------------- 连接
class _Connection:
    """一条 WebSocket 上的同步调用：call(方法, 参数) 返回 result。

    页面会不停推事件通知，这里只认带当前 id 的那一条回复。每个调用可以单独给等待上限；
    超时后这条连接不再可信（可能只读到半帧），直接关掉。
    """

    timeout = 10.0

    def __init__(self):
        self.ws: WebSocket | None = None
        self._next_id = 0

    def connect(self) -> None:
        raise NotImplementedError

    def call(self, method: str, params: dict | None = None, timeout: float | None = None) -> dict:
        if self.ws is None:
            self.connect()
        self._next_id += 1
        limit = timeout or self.timeout
        if limit != self.ws.timeout:
            self.ws.set_timeout(limit)
        try:
            self.ws.send_text(json.dumps({"id": self._next_id, "method": method, "params": params or {}}))
            while True:
                message = json.loads(self.ws.recv_text())
                if message.get("id") != self._next_id:
                    continue                      # 事件通知，跳过
                if "error" in message:
                    raise CdpError(f"{method} 失败：{message['error'].get('message', message['error'])}")
                return message.get("result") or {}
        except CdpError as e:
            if "TimeoutError" in str(e):
                self.close()
                raise CdpError(f"{method} 超时（{int(limit)} 秒内没有回应）") from None
            raise

    def close(self) -> None:
        if self.ws is not None:
            self.ws.close()
            self.ws = None


class Cdp(_Connection):
    """浏览器级调试连接。"""

    def __init__(self, port: int, timeout: float = 10.0):
        super().__init__()
        self.port = port
        self.timeout = timeout

    def connect(self) -> None:
        try:
            info = http_json(self.port, "/json/version")
            self.ws = WebSocket(info["webSocketDebuggerUrl"], self.timeout)
        except CdpError:
            raise
        except (OSError, ValueError, KeyError, TypeError) as e:
            self.ws = None
            raise CdpError(f"连不上浏览器调试端口：{type(e).__name__}: {e}") from None

    def cookies(self) -> list[dict]:
        return self.call("Storage.getCookies").get("cookies") or []


class Page(_Connection):
    """页面级调试连接：在一个页面 target 里执行 JS、点击、截图。"""

    timeout = 30.0

    def __init__(self, ws_url: str, timeout: float | None = None):
        super().__init__()
        self.url = ws_url
        if timeout:
            self.timeout = timeout

    def connect(self) -> None:
        self.ws = WebSocket(self.url, self.timeout)

    def eval(self, expression: str, await_promise: bool = True, timeout: float | None = None):
        """在页面里执行一段 JS，返回可按值传递的结果；页面里抛了异常时转成 CdpError。"""
        result = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True,
                                                 "awaitPromise": await_promise, "userGesture": True}, timeout)
        details = result.get("exceptionDetails")
        if details:
            raise CdpError(f"页面脚本执行出错：{_exception_text(details)}")
        return (result.get("result") or {}).get("value")

    def wait_for(self, expression: str, timeout: float = 30.0, interval: float = 0.5):
        """等一段 JS 的结果为真。客户端刚启动时界面是逐步渲染的，连上调试端口时往往还是空白。"""
        waited = 0.0
        while True:
            try:
                value = self.eval(expression)
                if value:
                    return value
            except CdpError:
                pass                                   # 上下文还没就绪，继续等
            if waited >= timeout:
                return None
            time.sleep(interval)
            waited += interval

    def navigate(self, url: str, timeout: float | None = None) -> str:
        """导航到指定地址，返回主框架的 frameId（不等加载完成，调用方自己 wait_for 判据）。"""
        result = self.call("Page.navigate", {"url": url}, timeout)
        if result.get("errorText"):
            raise CdpError(f"导航到 {url} 失败：{result['errorText']}")
        return str(result.get("frameId") or "")

    def text(self, limit: int = 20000) -> str:
        """页面可见文字（截断），用来判断"点了之后界面有没有变化"。"""
        return (self.eval("(document.body && document.body.innerText) || ''") or "")[:limit]

    def rect(self, selector: str) -> dict | None:
        """元素在视口里的位置；不存在或尺寸为 0 返回 None。"""
        return self.eval(_RECT_JS % json.dumps(selector))

    def click(self, x: float, y: float) -> None:
        """在视口坐标 (x, y) 上点一下左键：和真实鼠标走同一条路，比 el.click() 更容易被前端框架认出来。"""
        for kind, button, count, buttons in (("mouseMoved", "none", 0, 0), ("mousePressed", "left", 1, 1),
                                             ("mouseReleased", "left", 1, 0)):
            self.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": button,
                                                   "clickCount": count, "buttons": buttons})

    def click_selector(self, selector: str) -> bool:
        rect = self.rect(selector)
        if not rect:
            return False
        self.click(rect["x"] + rect["w"] / 2, rect["y"] + rect["h"] / 2)
        return True

    def click_text(self, texts: list[str]) -> str | None:
        """按文字点击，返回点中的那段文字；页面上没有返回 None。"""
        hit = self.eval(_CLICK_TEXT_JS % json.dumps([str(t) for t in texts], ensure_ascii=False))
        if not hit:
            return None
        self.click(hit["x"], hit["y"])
        return hit["t"]

    def viewport(self, width: int = 1280, height: int = 800) -> None:
        """把视口固定成正常尺寸。窗口最小化时元素的坐标是负的，不固定就点不到。"""
        self.call("Emulation.setDeviceMetricsOverride",
                  {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False})

    def screenshot(self, scale: float = 0.5) -> bytes:
        """当前视口的截图（PNG）。scale 小于 1 时等比缩小，留证够看、文件也小。"""
        params = {"format": "png"}
        if scale != 1:
            metrics = self.call("Page.getLayoutMetrics")
            css = (metrics.get("cssVisualViewport") or metrics.get("visualViewport") or {})
            width, height = css.get("clientWidth") or 1280, css.get("clientHeight") or 720
            params["clip"] = {"x": 0, "y": 0, "width": width, "height": height, "scale": scale}
        return base64.b64decode(self.call("Page.captureScreenshot", params, timeout=15)["data"])


def _exception_text(details: dict) -> str:
    exception = details.get("exception") or {}
    text = exception.get("description") or exception.get("value") or details.get("text") or "未知错误"
    return " ".join(str(text).split())[:300]


def pick_page(pages: list[dict], url_match: str = "") -> dict | None:
    """从 target 列表里选要操作的那一页：先按地址片段匹配，匹配不到就取第一个页面。"""
    real = [item for item in pages if item.get("type") == "page" and item.get("webSocketDebuggerUrl")]
    if not real:
        return None
    for item in real:
        if url_match and url_match in str(item.get("url") or ""):
            return item
    return real[0] if not url_match else None
