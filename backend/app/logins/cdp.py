"""最小 Chrome DevTools Protocol 客户端：纯标准库的 WebSocket，只连本机调试端口。

只实现用得到的部分：握手、文本帧收发（含分片和 ping）、同步调用一个方法。
连的是浏览器级端点（/json/version 给的 webSocketDebuggerUrl），可以直接调 Storage.getCookies，
不依赖任何页面。不引入 Playwright / Node，安卓端同一份代码也能跑。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import urllib.request
from urllib.parse import urlsplit

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_TEXT, OP_CLOSE, OP_PING, OP_PONG = 0x1, 0x8, 0x9, 0xA


class CdpError(Exception):
    """连不上调试端口，或浏览器回了错误。"""


class WebSocket:
    """RFC 6455 的客户端最小实现：只发文本帧，收文本帧（分片拼接），回 ping。"""

    def __init__(self, url: str, timeout: float = 10.0):
        parts = urlsplit(url)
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


class Cdp:
    """浏览器级调试连接：call(方法, 参数) 返回 result。"""

    def __init__(self, port: int):
        self.port = port
        self.ws: WebSocket | None = None
        self._next_id = 0

    def connect(self) -> None:
        # 调试端口只在本机回环上，绕开系统代理设置
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(f"http://127.0.0.1:{self.port}/json/version", timeout=5) as resp:
                version = json.loads(resp.read().decode("utf-8"))
            self.ws = WebSocket(version["webSocketDebuggerUrl"])
        except (OSError, ValueError, KeyError, CdpError) as e:
            self.ws = None
            raise CdpError(f"连不上浏览器调试端口：{type(e).__name__}: {e}") from None

    def call(self, method: str, params: dict | None = None) -> dict:
        if self.ws is None:
            self.connect()
        self._next_id += 1
        self.ws.send_text(json.dumps({"id": self._next_id, "method": method, "params": params or {}}))
        while True:
            message = json.loads(self.ws.recv_text())
            if message.get("id") != self._next_id:
                continue                      # 事件通知，跳过
            if "error" in message:
                raise CdpError(f"{method} 失败：{message['error'].get('message', message['error'])}")
            return message.get("result") or {}

    def cookies(self) -> list[dict]:
        return self.call("Storage.getCookies").get("cookies") or []

    def close(self) -> None:
        if self.ws is not None:
            self.ws.close()
            self.ws = None
