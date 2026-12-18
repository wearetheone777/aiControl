"""宿主能力探测性能：调试端口没开时 clients.listening 必须快速返回 False（别让设置页等 4 秒）。"""
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

from app.channels import clients


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):                                    # noqa: N802
        body = json.dumps({"Browser": "TestClient/1.0"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _closed_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def test_listening_is_fast_false_for_closed_port():
    port = _closed_port()
    started = time.time()
    assert clients.listening({"port": port}) is False
    elapsed = time.time() - started
    assert elapsed < 1.0, f"closed port probe took {elapsed:.2f}s"


def test_listening_true_for_open_cdp_port_and_no_port():
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        assert clients.listening({"port": port}) is True
    finally:
        server.shutdown()
        server.server_close()
    assert clients.listening({}) is False
    assert clients.listening({"port": 0}) is False
