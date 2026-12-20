#!/usr/bin/env python3
"""aiControl 自定义 Webhook 的参考接收端（F98）：验签 + 时间窗 + 重放 + 限流，只用标准库。

    python tools/webhook_receiver.py --port 8787 --secret [WEBHOOK_SECRET]
    # 通知设置里「自定义 Webhook」的地址填 http://<这台机器>:8787/hook，签名密钥填同一个

接收方按这几条规矩收（对应 aiControl 发出来的 X-AIControl-Timestamp / X-AIControl-Signature）：
  1. 验签：timestamp 是 Unix 秒；签名头是 "sha256=" + hex(HMAC-SHA256(secret, timestamp + "." + 原始请求体字节))。
     必须按收到的原始字节验，不要先解析再 dumps（键序 / 空格一变就对不上）。
  2. 时间窗：|now - timestamp| <= --window 秒（默认 300；0 = 不检查）。太旧或来自"未来"的包一律拒收。
  3. 重放：同一个签名在 2 × window 秒内只收一次，再来回 409。发送端每次重试都会用新的 timestamp。
  4. 限流：每个来源 IP 每个 --rate-window 秒（默认 60）最多 --rate 次（默认 60；0 = 不限），
     超过回 429 并带 Retry-After。
  5. 请求体上限 64 KB，超了 413；不是 JSON 对象 400。

应答：200 {"ok": true, "event": ..., "card_type": ...}；缺签名头 / 验签失败 / 时间窗外 401；
重放 409；限流 429 + Retry-After；过大 413；坏 JSON 400。

配额卡（event == "quota_card"）的 JSON 在 card 字段里带整张卡（card.type == "quota_card"）。
请求体里没有任何凭据 / 账号令牌；签名密钥只在接收端本地比对，不会回显。

全部标准库，不引第三方依赖；可作为自己的服务的实现参考，或直接拿来当 n8n / Home Assistant 前面的
验签小门。改 / 删之前先读一遍，策略参数都在命令行上。
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import math
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BYTES = 64 * 1024
DEFAULT_WINDOW = 300
DEFAULT_RATE = 60
DEFAULT_RATE_WINDOW = 60.0


def sign(secret: str, timestamp: str, raw: bytes) -> str:
    """X-AIControl-Signature 头的值（与 notifier.WebhookChannel 的算法一致）。"""
    digest = hmac.new(secret.encode("utf-8"), str(timestamp).encode("ascii") + b"." + raw, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


class RateLimiter:
    """每个来源的滑动窗口计数；超了给 Retry-After 秒数（最早那次记录滑出窗口还要多久）。"""

    def __init__(self, limit: int = DEFAULT_RATE, per: float = DEFAULT_RATE_WINDOW, clock=time.time):
        self.limit = max(0, int(limit))
        self.per = max(0.001, float(per))
        self.clock = clock
        self._hits: dict[str, list[float]] = {}

    def allow(self, key: str, now: float | None = None) -> tuple[bool, float]:
        if self.limit <= 0:
            return True, 0.0
        now = self.clock() if now is None else now
        hits = [t for t in self._hits.get(key, []) if now - t < self.per]
        if len(hits) >= self.limit:
            self._hits[key] = hits
            return False, max(0.0, self.per - (now - hits[0]))
        hits.append(now)
        self._hits[key] = hits
        return True, 0.0


class Receiver:
    """验签 + 时间窗 + 重放 + 限流 + 大小上限。handle() 是纯函数式的（不看 socket），测试直接调它。"""

    def __init__(self, secret: str, *, window: int = DEFAULT_WINDOW, rate: int = DEFAULT_RATE,
                 rate_window: float = DEFAULT_RATE_WINDOW, max_bytes: int = MAX_BYTES, clock=time.time):
        if not secret:
            raise ValueError("secret 不能为空")
        self.secret = secret
        self.window = max(0, int(window))
        self.max_bytes = max(1, int(max_bytes))
        self.clock = clock
        self.limiter = RateLimiter(rate, rate_window, clock)
        # 时间窗关了（0）也要留一段防重放的时间：一份包发来两次仍应只收一次
        self.replay_ttl = float(self.window) * 2 if self.window else 300.0
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def handle(self, headers: dict, raw: bytes, source: str = "-") -> tuple[int, dict, dict]:
        """返回 (HTTP 状态码, JSON 应答体, 额外的响应头)。"""
        now = self.clock()
        ok, retry = self.limiter.allow(source, now)
        if not ok:
            return 429, {"ok": False, "error": "rate_limited"}, {"Retry-After": str(max(1, math.ceil(retry)))}
        raw = raw or b""
        if len(raw) > self.max_bytes:
            return 413, {"ok": False, "error": "too_large"}, {}
        hs = {str(key).lower(): str(value) for key, value in (headers or {}).items()}
        stamp = hs.get("x-aicontrol-timestamp", "")
        signature = hs.get("x-aicontrol-signature", "")
        if not stamp or not signature:
            return 401, {"ok": False, "error": "missing_signature"}, {}
        if not stamp.isdigit() or len(stamp) != 10:
            return 401, {"ok": False, "error": "bad_timestamp"}, {}
        if self.window and abs(now - int(stamp)) > self.window:
            return 401, {"ok": False, "error": "timestamp_out_of_window"}, {}
        if not hmac.compare_digest(signature, sign(self.secret, stamp, raw)):
            return 401, {"ok": False, "error": "bad_signature"}, {}
        with self._lock:
            for old in [sig for sig, expires in self._seen.items() if expires <= now]:
                self._seen.pop(old, None)
            if signature in self._seen:
                return 409, {"ok": False, "error": "replay"}, {}
            self._seen[signature] = now + self.replay_ttl
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return 400, {"ok": False, "error": "bad_json"}, {}
        if not isinstance(payload, dict):
            return 400, {"ok": False, "error": "bad_json"}, {}
        card = payload.get("card")
        return 200, {"ok": True, "event": str(payload.get("event") or ""),
                     "card_type": str(card.get("type") or "") if isinstance(card, dict) else ""}, {}


class _Handler(BaseHTTPRequestHandler):
    """POST 收包；收到就交给 Receiver.handle，然后按它给的状态码 / 应答体回话。"""
    protocol_version = "HTTP/1.1"
    server_version = "aiControlWebhookReceiver/1.0"

    def _reply(self, status: int, body: dict, extra: dict | None = None) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):     # noqa: N802  (http.server 的命名约定)
        receiver: Receiver = self.server.receiver
        try:
            length = max(0, int(self.headers.get("Content-Length") or 0))
        except ValueError:
            length = 0
        if length > receiver.max_bytes:
            self.close_connection = True      # 不读巨大请求体，直接回绝
            self._reply(413, {"ok": False, "error": "too_large"})
            return
        raw = self.rfile.read(length) if length else b""
        headers = {key.lower(): value for key, value in self.headers.items()}
        status, body, extra = receiver.handle(headers, raw, source=self.client_address[0])
        self._reply(status, body, extra)
        if status == 200:
            self.server.accepted.append(json.loads(raw.decode("utf-8")))
            if getattr(self.server, "verbose", False):
                print(f"[accepted] event={body.get('event') or '-'} card_type={body.get('card_type') or '-'}"
                      f" bytes={len(raw)}", flush=True)

    def do_GET(self):      # noqa: N802
        self._reply(405, {"ok": False, "error": "method_not_allowed"}, {"Allow": "POST"})


def make_server(host: str, port: int, receiver: Receiver, *, verbose: bool = False) -> ThreadingHTTPServer:
    """起一个只认 POST 的接收服务；返回的 server 上：.receiver、.verbose、.accepted（收下的 payload 列表）。"""
    server = ThreadingHTTPServer((host, port), _Handler)
    server.daemon_threads = True
    server.receiver = receiver
    server.verbose = verbose
    server.accepted = []
    return server


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="aiControl 自定义 Webhook 的参考接收端：验签 + 时间窗 + 重放 + 限流")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（别的机器要推过来就填 0.0.0.0）")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--secret", required=True, help="与 aiControl 通知设置里「签名密钥」填的相同")
    parser.add_argument("--window", type=int, default=DEFAULT_WINDOW, help="时间窗秒数（默认 300；0 = 不检查）")
    parser.add_argument("--rate", type=int, default=DEFAULT_RATE, help="每个来源 IP 每窗口最多收几次（默认 60；0 = 不限）")
    parser.add_argument("--rate-window", type=float, default=DEFAULT_RATE_WINDOW, help="限流窗口秒数（默认 60）")
    args = parser.parse_args(argv)
    receiver = Receiver(args.secret, window=args.window, rate=args.rate, rate_window=args.rate_window)
    server = make_server(args.host, args.port, receiver, verbose=True)
    print(f"listening on http://{args.host}:{args.port}/  (POST, 只收签名有效的包；Ctrl+C 退出)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
