"""F42 按号出站代理的端到端核对：用本地真实代理证明「绑了代理的账号，请求真的从代理走」。

test_proxies.py / test_proxy_group_cooldown.py 都靠 httpx.MockTransport 回放，只能证明 set_proxy 被调用过、
make_client 收到了 proxy= 参数，证明不了字节真的走了代理。这个文件不起任何回放传输、不设 TRANSPORT 钩子：
  · 本地代理（LocalProxy）：标准库 socketserver 起在 127.0.0.1 临时端口。明文 HTTP 按绝对 URI 转发——请求行是
    「GET http://主机:端口/路径 HTTP/1.1」，记下 (方法, 完整 URL, 请求头, 请求体, 转发时用的本机端口)；
    CONNECT 只记目标并回 502，不挖隧道。
  · 本地源站（LocalOrigin）：同样起在 127.0.0.1 临时端口，对 GET / POST 回同一段 JSON，记下请求行、头、体、对端地址。
  · 代理和账号走正式的 proxy_service 写进临时库，适配器走正式的 channel_service.build，网关 / 官方抽奖用它们自己的客户端。

全程不联网：目标要么是本地源站，要么是被代理拦下的 CONNECT。本机若配了系统 / 环境代理（Windows 注册表里就配着
127.0.0.1:7897，httpx 默认 trust_env 会读），默认钉成不走；要验证环境代理的用例把它指向本地的「诱饵」代理。
"""
import base64
import json
import os
import select
import socket
import socketserver
import struct
import threading
import time
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters import http as http_adapter
from app.adapters.factory import REAL_ADAPTERS
from app.adapters.http import JsonClient, NetworkError
from app.adapters.trae import STATUS_PATH, TraeAdapter
from app.db import init_db, reset_data
from app.gateway import pool
from app.gateway import config as gw
from app.logins.qoder import QoderLoginFlow
from app.logins.trae import TraeLoginFlow
from app.logins.workbuddy import WorkBuddyLoginFlow
from app.main import app
from app.services import channel_service, official_lottery, proxy_service

_IO_TIMEOUT = 5.0            # 辅助服务器处理一个连接最多等这么久：客户端半路不走也要退出线程
_HOP_BY_HOP = ("connection", "keep-alive", "proxy-connection", "proxy-authorization", "te", "trailer",
               "transfer-encoding", "upgrade")     # 只和这一跳有关的头，代理不转给源站
# 源站对任何请求都回这一段。它同时是 Trae 状态接口认识的「今日未签到」应答，真实适配器的 probe() 才能把它解析成 ok
ORIGIN_BODY = {"from": "origin", "code": 0, "checked_in": False, "credits": 7, "enable": True,
               "ip": "203.0.113.7"}       # ip 键给 proxy_service.probe 的本地出口检测用（TEST-NET-3 地址）
# 网关选号用的凭据形状（带到期时间，选号按它排）；不是真令牌
WB_CRED = {"accessToken": "at-1", "refreshToken": "rt-1", "uid": "u-10002000", "domain": "www.codebuddy.cn",
           "expiresAt": time.time() + 3600}


# ---------------------------------------------------------------- 辅助服务器
def _read_head(stream) -> list[bytes]:
    """读到空行为止：请求行 + 头，每行都带行尾。"""
    lines = []
    while True:
        line = stream.readline(65536)
        if not line or line in (b"\r\n", b"\n"):
            return lines
        lines.append(line)


def _split_head(lines):
    """第一行拆成 (方法, 目标)；其余各头拆成 (原名, 去空白的值) 列表。"""
    method, target, _version = lines[0].decode("latin-1").rstrip("\r\n").split(" ", 2)
    headers = []
    for line in lines[1:]:
        name, _, value = line.decode("latin-1").partition(":")
        headers.append((name.strip(), value.strip()))
    return method, target, headers


class _QuickBind:
    daemon_threads = True      # 3.12 的 ThreadingTCPServer 默认不是守护线程，server_close() 还会等它们收工
    block_on_close = False

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name, self.server_port = host, port      # 不做反向解析：getfqdn 在有些机器上要等几秒


class _ProxyHandler(socketserver.BaseRequestHandler):
    """明文 HTTP：把绝对 URI 请求原样转给目标，再把应答写回客户端；CONNECT：只记目标、回 502。

    只支持测试里用到的 GET / POST，请求体按 Content-Length 读（不处理 chunked）。每条连接只服务一个请求。
    """

    def handle(self):
        proxy = self.server.proxy
        self.request.settimeout(_IO_TIMEOUT)
        stream = self.request.makefile("rb")
        try:
            head = _read_head(stream)
            if not head:
                return
            method, target, headers = _split_head(head)
            lowered = {name.lower(): value for name, value in headers}
            if method == "CONNECT":
                host, _, port = target.rpartition(":")
                proxy.connects.append((host, int(port)))
                self.request.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            length = int(lowered.get("content-length") or 0)
            body = stream.read(length) if length else b""
            parts = urlsplit(target)                            # 代理请求行是绝对 URI
            path = (parts.path or "/") + (("?" + parts.query) if parts.query else "")
            upstream = socket.create_connection((parts.hostname, parts.port or 80), timeout=_IO_TIMEOUT)
            from_port = upstream.getsockname()[1]               # 源站看到的对端端口就是它
            try:
                forwarded = [f"{method} {path} HTTP/1.1"]
                forwarded += [f"{name}: {value}" for name, value in headers if name.lower() not in _HOP_BY_HOP]
                forwarded.append("Connection: close")
                upstream.sendall(("\r\n".join(forwarded) + "\r\n\r\n").encode("latin-1") + body)
                reply = upstream.makefile("rb")
                status_line = reply.readline().rstrip(b"\r\n")
                header_lines = _read_head(reply)
                size = 0
                for line in header_lines:
                    name, _, value = line.decode("latin-1").partition(":")
                    if name.strip().lower() == "content-length":
                        size = int(value.strip())
                payload = reply.read(size)
                reply.close()
            finally:
                upstream.close()
            # 先记账再应答：客户端拿到应答时记录一定已经在了，断言不用等
            proxy.records.append({"method": method, "url": target, "headers": lowered, "body": body,
                                  "from_port": from_port})
            keep = [line for line in header_lines
                    if line.split(b":", 1)[0].strip().lower() not in (b"connection", b"keep-alive")]
            self.request.sendall(status_line + b"\r\n" + b"".join(keep)
                                 + b"Connection: close\r\n\r\n" + payload)
        except Exception as e:        # 辅助服务器出错要留痕：用例收尾时能看到，不让线程悄悄死掉
            proxy.errors.append(f"{type(e).__name__}: {e}")
            try:
                self.request.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass


class _SilentHandler(socketserver.BaseRequestHandler):
    """收下连接但永不应答：模拟挂掉的代理（端口开着、不回话）。"""

    def handle(self):
        self.server.gate.wait(_IO_TIMEOUT * 4)


class _ProxyServer(_QuickBind, socketserver.ThreadingTCPServer):
    pass


class _OriginHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = _IO_TIMEOUT

    def _answer(self):
        origin = self.server.origin
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        origin.requests.append({"line": self.requestline, "method": self.command, "target": self.path,
                                "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body,
                                "peer": self.client_address})
        payload = json.dumps(ORIGIN_BODY).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)
        self.close_connection = True        # 回完就收线程，不给客户端留长连接

    do_GET = do_POST = _answer

    def log_message(self, *args):           # 测试里不往 stderr 打访问日志
        pass


class _OriginServer(_QuickBind, ThreadingHTTPServer):
    pass


class _Server:
    def __init__(self, server):
        self.server = server
        self.port = server.server_address[1]
        self.errors = []
        self.thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self):
        """停掉 serve_forever 线程、关掉监听套接字；处理线程是守护线程，各自收尾。"""
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(_IO_TIMEOUT)
        assert not self.thread.is_alive() and self.errors == [], self.errors


class LocalProxy(_Server):
    """本地 HTTP 代理。records 是转发过的明文请求，connects 是被拦下的 CONNECT 目标；silent=True 时只收不应。"""

    def __init__(self, silent: bool = False):
        self.records, self.connects = [], []
        server = _ProxyServer(("127.0.0.1", 0), _SilentHandler if silent else _ProxyHandler)
        server.proxy = self
        server.gate = threading.Event()
        super().__init__(server)

    def close(self):
        self.server.gate.set()
        super().close()


class LocalOrigin(_Server):
    """本地源站：对任何 GET / POST 回 ORIGIN_BODY，记下收到的请求。"""

    def __init__(self):
        self.requests = []
        server = _OriginServer(("127.0.0.1", 0), _OriginHandler)
        server.origin = self
        super().__init__(server)


class _Socks5Handler(socketserver.BaseRequestHandler):
    """最小 SOCKS5 服务端（RFC 1928 / RFC 1929）：可选用户名密码认证，CONNECT 后把字节双向隧道到目标。

    只实现测试用到的无认证 / 用户名密码两种方法与 CONNECT 命令；每条连接只服务一次连接请求。
    记录认证结果、目标（host, port）与 atyp（1=IPv4、3=域名），以及通向目标的出站套接字端口。
    """

    def _save(self, record: dict):
        socks = self.server.socks
        if record not in socks.records:
            socks.records.append(record)

    def _recv_exact(self, size: int) -> bytes:
        data = b""
        while len(data) < size:
            chunk = self.request.recv(size - len(data))
            if not chunk:
                raise ConnectionError("客户端提前断开")
            data += chunk
        return data

    def handle(self):
        socks = self.server.socks
        self.request.settimeout(_IO_TIMEOUT)
        record = {"auth": "", "user": "", "password": "", "atyp": None, "target": None, "from_port": None}
        upstream = None
        try:
            version, count = self._recv_exact(2)
            methods = self._recv_exact(count)
            if version != 5:
                raise ValueError(f"不是 SOCKS5 握手（version={version}）")
            if socks.user is not None:
                if 2 not in methods:
                    record["auth"] = "client_no_userpass"
                    self._save(record)
                    self.request.sendall(b"\x05\xff")
                    return
                self.request.sendall(b"\x05\x02")
                sub_version, ulen = self._recv_exact(2)
                user = self._recv_exact(ulen).decode("utf-8", "replace")
                plen = self._recv_exact(1)[0]
                password = self._recv_exact(plen).decode("utf-8", "replace")
                record.update(user=user, password=password)
                if sub_version != 1 or user != socks.user or password != socks.password:
                    record["auth"] = "rejected"
                    self._save(record)
                    self.request.sendall(b"\x01\x01")
                    return
                record["auth"] = "ok"
                self.request.sendall(b"\x01\x00")
            else:
                if 0 not in methods:
                    record["auth"] = "client_no_noauth"
                    self._save(record)
                    self.request.sendall(b"\x05\xff")
                    return
                record["auth"] = "no_auth"
                self.request.sendall(b"\x05\x00")
            version, command, _reserved, atyp = self._recv_exact(4)
            if version != 5 or command != 1:
                self.request.sendall(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
                return
            if atyp == 1:
                host = socket.inet_ntoa(self._recv_exact(4))
            elif atyp == 3:
                length = self._recv_exact(1)[0]
                host = self._recv_exact(length).decode("idna")
            elif atyp == 4:
                host = socket.inet_ntop(socket.AF_INET6, self._recv_exact(16))
            else:
                self.request.sendall(b"\x05\x08\x00\x01\x00\x00\x00\x00\x00\x00")
                return
            port = struct.unpack("!H", self._recv_exact(2))[0]
            record["atyp"], record["target"] = atyp, (host, port)
            upstream = socket.create_connection((host, port), timeout=_IO_TIMEOUT)
            record["from_port"] = upstream.getsockname()[1]
            socks.records.append(record)
            self.request.sendall(b"\x05\x00\x00\x01" + socket.inet_aton("127.0.0.1") + struct.pack("!H", 0))
            self._tunnel(upstream)
        except Exception as e:
            socks.errors.append(f"{type(e).__name__}: {e}")
        finally:
            if upstream is not None:
                upstream.close()
            self._save(record)

    def _tunnel(self, upstream: socket.socket):
        peers = [self.request, upstream]
        while True:
            readable, _, _ = select.select(peers, [], [], _IO_TIMEOUT)
            if not readable:
                return
            for sock in readable:
                chunk = sock.recv(65536)
                if not chunk:
                    return
                (upstream if sock is self.request else self.request).sendall(chunk)


class _Socks5Server(_QuickBind, socketserver.ThreadingTCPServer):
    pass


class LocalSocks5(_Server):
    """本地 SOCKS5 代理：records 记每次握手（认证方式 / 账号 / 目标 / 出站端口），errors 留辅助服务端异常。"""

    def __init__(self, user: str | None = None, password: str | None = None):
        self.records = []
        server = _Socks5Server(("127.0.0.1", 0), _Socks5Handler)
        server.socks = self
        self.user, self.password = user, password
        super().__init__(server)

    def url(self, scheme: str = "socks5", auth: str = "") -> str:
        return f"{scheme}://{auth}127.0.0.1:{self.port}"


# ---------------------------------------------------------------- 夹具
@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    pool._reset()
    yield
    reset_data()
    pool._reset()


@pytest.fixture(scope="module", autouse=True)
def warm_tls_context():
    """JsonClient 用的根证书上下文整个进程只建一次（本机实测 0.7 秒以上）；先建好，用例耗时才反映代理链路本身。"""
    http_adapter._ssl_context()


@pytest.fixture(autouse=True)
def no_ambient_proxy(monkeypatch):
    """钉住「直连」的含义。httpx 默认 trust_env，会读环境变量和 Windows 系统代理（本机注册表里就配着
    127.0.0.1:7897）；不钉的话「没绑代理 → 直连」的用例会随机器环境变。NO_PROXY=* 让 httpx 忽略全部环境代理。"""
    monkeypatch.setenv("NO_PROXY", "*")
    assert httpx._utils.get_environment_proxies() == {}


@pytest.fixture()
def proxy():
    server = LocalProxy()
    yield server
    server.close()


@pytest.fixture()
def decoy():
    """本地「诱饵」代理：给需要环境代理的用例当 HTTPS_PROXY / HTTP_PROXY，绑定万一失效请求也只落在它上面，出不了本机。"""
    server = LocalProxy()
    yield server
    server.close()


@pytest.fixture()
def origin():
    server = LocalOrigin()
    yield server
    server.close()


@pytest.fixture()
def env_proxy_is_decoy(monkeypatch, decoy):
    """把环境代理指向诱饵：之后凡是没绑定代理的 httpx 客户端都会把请求交给诱饵。"""
    monkeypatch.delenv("NO_PROXY")
    monkeypatch.setenv("HTTP_PROXY", decoy.url)
    monkeypatch.setenv("HTTPS_PROXY", decoy.url)
    return decoy


# ---------------------------------------------------------------- 小工具
def bind(server: LocalProxy, **over) -> int:
    """把本地代理登记进代理池：走正式的 proxy_service，地址加密落库。"""
    return proxy_service.create({"label": "本地出口", "url": server.url, **over})["id"]


def account(proxy_id=None, platform="trae", cred=None, **over) -> int:
    """账号行的写法同 test_proxies：状态 active、通道 http、凭据加密落库。"""
    data = {"platform": platform, "alias": "代理号", "status": "active", "channel": "http",
            "credential_ref": security.encrypt(json.dumps({"token": "x"} if cred is None else cred)),
            "created_at": db.now(), **over}
    if proxy_id is not None:
        data["proxy_id"] = proxy_id
    return db.insert("accounts", data)


def row_of(account_id: int):
    return db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))


def closed_port() -> int:
    """占一个临时端口再放掉：此刻没有监听的本地端口。"""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def goes_via_proxy(client: JsonClient, origin: LocalOrigin, proxy: LocalProxy, path: str, method="GET"):
    """用适配器的 HTTP 客户端发一次请求，断言它真的经过代理：代理记下绝对 URI、源站看到的对端是代理转发用的套接字、
    客户端拿到源站的应答。"""
    records = len(proxy.records)
    reply = client.request(method, origin.url + path, **({"json_body": {}} if method == "POST" else {}))
    assert reply.status == 200 and reply.body == ORIGIN_BODY
    assert len(proxy.records) == records + 1
    seen = proxy.records[-1]
    assert (seen["method"], seen["url"]) == (method, origin.url + path)
    assert seen["headers"]["host"] == f"127.0.0.1:{origin.port}"
    got = origin.requests[-1]
    assert got["line"] == f"{method} {path} HTTP/1.1"          # 源站收到的是普通请求行，Host 还是它自己
    assert got["peer"] == ("127.0.0.1", seen["from_port"])
    assert seen["from_port"] != proxy.port                      # 是代理另起的出站连接，不是它的监听端口
    return reply


def goes_direct(client: JsonClient, origin: LocalOrigin, proxy: LocalProxy, path: str):
    """用适配器的 HTTP 客户端发一次请求，断言它是直连：到达源站（普通请求行），代理这边没有新记录，客户端上也没挂代理。"""
    assert client._proxy is None and client._client._mounts == {}
    before, seen = len(origin.requests), len(proxy.records)
    assert client.get(origin.url + path).status == 200
    assert len(origin.requests) == before + 1 and origin.requests[-1]["line"] == f"GET {path} HTTP/1.1"
    assert len(proxy.records) == seen and proxy.connects == []


def raw_client(**kwargs) -> httpx.Client:
    """不经 JsonClient 直接建 httpx 客户端（核实 httpx 自身的路由行为时用）。TLS 校验沿用进程里建好的那份根证书
    上下文：免得每次构造都重新加载根证书（本机实测每次 0.7 秒以上），这和被测的路由行为无关。"""
    return httpx.Client(verify=http_adapter._ssl_context(), **kwargs)


# ---------------------------------------------------------------- 绑了代理 → 真的走代理
def test_bound_proxy_actually_carries_the_adapters_requests(proxy, origin):
    """绑了代理 → 请求确实从代理走。适配器走正式的 channel_service.build，没有任何回放传输。

    三件事同时成立才算数：代理记下了这次请求（目标是源站的主机端口，请求行是绝对 URI）；源站看到的对端是代理
    转发时用的那个套接字，不是客户端自己；客户端拿到的是源站那段 JSON。靠 MockTransport 的用例一条都证明不了。
    """
    proxy_id = bind(proxy)
    account_id = account(proxy_id)
    assert proxy_service.for_account(row_of(account_id)) == proxy.url
    adapter = channel_service.build(row_of(account_id))
    assert isinstance(adapter, TraeAdapter) and adapter.http._transport is None
    assert adapter.http._proxy == proxy.url

    goes_via_proxy(adapter.http, origin, proxy, "/e2e/probe")
    assert len(origin.requests) == 1

    # POST 带请求体也一样：体原样转给源站
    goes_via_proxy(adapter.http, origin, proxy, "/e2e/post", method="POST")
    assert proxy.records[-1]["body"] == b"{}" and origin.requests[-1]["body"] == b"{}"


def test_real_adapter_action_reaches_the_origin_through_the_proxy(proxy, origin):
    """更贴近真实动作：Trae 适配器的 probe() 发它自己的状态查询（POST + 平台请求头），经代理到源站，
    源站那段 JSON 被解析成「登录态正常，今日未签到」。Trae 的接口地址允许凭据里的 host 字段覆盖，这里指向本地源站。"""
    proxy_id = bind(proxy)
    account_id = account(proxy_id, cred={"token": "x", "host": origin.url})
    adapter = channel_service.build(row_of(account_id))
    result = adapter.probe()
    assert result.result == "ok" and result.code == "" and result.attempts == 1
    assert result.message == "登录态正常，今日未签到"
    assert result.detail["today_checked_in"] is False and result.detail["today_credits"] == 7

    assert [(r["method"], r["url"], r["body"]) for r in proxy.records] == [("POST", origin.url + STATUS_PATH, b"{}")]
    got = origin.requests[0]
    assert got["line"] == f"POST {STATUS_PATH} HTTP/1.1"
    assert got["headers"]["authorization"] == "Cloud-IDE-JWT x"     # 适配器自己的请求头原样到了源站
    assert got["peer"] == ("127.0.0.1", proxy.records[0]["from_port"])


def test_proxy_credentials_round_trip_and_reach_the_proxy(proxy, origin):
    """带用户名密码的代理：库里加密、接口只回脱敏地址；真正发请求时 for_account 解出完整地址，httpx 把它变成
    Proxy-Authorization 交给代理。"""
    url = f"http://e2e-user:e2e-pass@127.0.0.1:{proxy.port}"
    proxy_id = proxy_service.create({"label": "带密码", "url": url})["id"]
    assert proxy_service.public(proxy_service._row(proxy_id))["url"] == f"http://***@127.0.0.1:{proxy.port}"

    client = JsonClient(proxy=proxy_service.for_account(row_of(account(proxy_id))))
    try:
        assert client.get(origin.url + "/auth").status == 200
    finally:
        client._client.close()
    expected = "Basic " + base64.b64encode(b"e2e-user:e2e-pass").decode("ascii")
    assert proxy.records[0]["headers"]["proxy-authorization"] == expected
    assert len(origin.requests) == 1


def test_https_targets_reach_the_bound_proxy_as_connect(proxy, origin, env_proxy_is_decoy):
    """https 目标：httpx 先向代理发「CONNECT 主机:端口」。本地代理不挖隧道、回 502，httpx 抛 ProxyError，
    JsonClient 翻成既有的 NetworkError。目标用保留的 .invalid 域名：除了本地代理，没有任何请求能出本机。"""
    decoy = env_proxy_is_decoy
    client = JsonClient(proxy=proxy.url)
    try:
        assert client._proxy == proxy.url                      # 前提：绑定此刻生效，请求只会交给本地代理
        with pytest.raises(NetworkError) as exc:
            client.get("https://e2e.invalid/v1/probe")
        assert "ProxyError" in str(exc.value)
    finally:
        client._client.close()
    assert proxy.connects == [("e2e.invalid", 443)] and proxy.records == []
    assert decoy.connects == [] and decoy.records == [] and origin.requests == []


# ---------------------------------------------------------------- 没绑 / 停用 / 过期 → 直连
def test_unbound_disabled_and_expired_accounts_go_direct(proxy, origin):
    """没绑代理 / 代理停用 / 代理过期 → 直连：同一个请求源站照样收到，代理一条记录都没有。

    三种情况都走正式的 channel_service.build：for_account 回 None，适配器的客户端上没有挂任何代理。
    """
    plain = account()
    assert proxy_service.for_account(row_of(plain)) is None
    goes_direct(channel_service.build(row_of(plain)).http, origin, proxy, "/plain")

    proxy_id = bind(proxy)
    account_id = account(proxy_id)
    proxy_service.update(proxy_id, {"enabled": False})
    assert proxy_service.for_account(row_of(account_id)) is None
    goes_direct(channel_service.build(row_of(account_id)).http, origin, proxy, "/disabled")

    yesterday = (config.today() - timedelta(days=1)).isoformat()
    proxy_service.update(proxy_id, {"enabled": True, "expires_at": yesterday})
    assert proxy_service.for_account(row_of(account_id)) is None
    goes_direct(channel_service.build(row_of(account_id)).http, origin, proxy, "/expired")

    # 到期日是今天：还没过期，照旧走代理
    proxy_service.update(proxy_id, {"expires_at": config.today().isoformat()})
    assert proxy_service.for_account(row_of(account_id)) == proxy.url
    goes_via_proxy(channel_service.build(row_of(account_id)).http, origin, proxy, "/last-day")
    assert [r["target"] for r in origin.requests] == ["/plain", "/disabled", "/expired", "/last-day"]


# ---------------------------------------------------------------- 代理不通
def test_unreachable_proxy_fails_as_the_existing_network_error(proxy, origin, env_proxy_is_decoy):
    """代理不通（端口没人听）：请求得到适配器既有的失败形态，不挂死。

    适配器动作统一成 cooldown / network / 300 秒后再试，消息里带原始异常；源站什么都没收到。
    耗时：Windows 对本机被拒绝的连接要重发几次 SYN 才报错，实测固定 2 秒左右（Linux 上立即），
    远小于 20 秒的客户端超时；真要等到超时，下面的耗时就过不了。
    """
    decoy = env_proxy_is_decoy
    dead_port = closed_port()
    dead = proxy_service.create({"label": "坏出口", "url": f"http://127.0.0.1:{dead_port}"})["id"]
    account_id = account(dead)
    adapter = channel_service.build(row_of(account_id))
    assert adapter.http._proxy == f"http://127.0.0.1:{dead_port}"   # 前提：此刻生效的是这个不通的出口

    started = time.monotonic()
    result = adapter.probe()                                   # 真实动作：Trae 的状态查询还没出本机就被拒了
    elapsed = time.monotonic() - started
    assert (result.result, result.code, result.retry_after) == ("cooldown", "network", http_adapter.NETWORK_RETRY_AFTER)
    assert "网络不可达" in result.message and "ConnectError" in result.message
    assert elapsed < http_adapter.DEFAULT_TIMEOUT
    assert origin.requests == [] and proxy.records == [] and decoy.records == [] and decoy.connects == []


def test_blackholed_proxy_times_out_as_network_error(origin):
    """代理端口开着但不回话：按客户端给的超时失败（ReadTimeout → NetworkError），不会无限等。
    JsonClient 的 timeout 就是适配器传的那一个（正式构造默认 20 秒）；这里给 0.5 秒只为跑得快。"""
    silent = LocalProxy(silent=True)
    try:
        client = JsonClient(proxy=silent.url, timeout=0.5)
        started = time.monotonic()
        with pytest.raises(NetworkError) as exc:
            client.get(origin.url + "/e2e/probe")
        elapsed = time.monotonic() - started
        client._client.close()
        assert "ReadTimeout" in str(exc.value) and 0.5 <= elapsed < 5
        assert silent.records == [] and origin.requests == []
    finally:
        silent.close()


# ---------------------------------------------------------------- 换出口
def test_set_proxy_switches_the_exit_both_ways(proxy, origin):
    """换出口：同一个 JsonClient 上 set_proxy 从无到有、从有到无，各自的走向正确；设成同一个值不重建客户端。"""
    client = JsonClient()
    try:
        goes_direct(client, origin, proxy, "/direct-1")

        client.set_proxy(proxy.url)                            # 无 → 有
        assert client._proxy == proxy.url
        goes_via_proxy(client, origin, proxy, "/via-proxy")

        current = client._client
        client.set_proxy(proxy.url)                            # 同一个出口：不关连接池、不重建
        assert client._client is current

        client.set_proxy(None)                                  # 有 → 无
        assert client._proxy is None
        goes_direct(client, origin, proxy, "/direct-2")
        assert [r["url"] for r in proxy.records] == [origin.url + "/via-proxy"]
        assert [r["target"] for r in origin.requests] == ["/direct-1", "/via-proxy", "/direct-2"]
    finally:
        client._client.close()


# ---------------------------------------------------------------- 网关与官方抽奖
def test_gateway_forwards_through_the_bound_proxy(proxy, env_proxy_is_decoy):
    """网关上游（gateway/server.py 里 proxy_service.for_account → make_client）：真实的 httpx.AsyncClient 把请求交给账号绑定的代理。

    网关上游地址是写死的 https 平台域名，代理收到的是 CONNECT；本地代理不挖隧道、回 502，网关按既有形态回
    503 no_available_account（连不上上游（ProxyError）），用量记 failed / network，账号状态不动。
    这个用例不允许出现「绑定失效 → 直连真实平台」：发请求前先断言绑定成立；环境代理同时指向诱饵，
    绑定万一失效请求也只会落在诱饵上。耗时主要在网关自己新建 AsyncClient 时加载根证书（每次约 1–2 秒）。
    """
    decoy = env_proxy_is_decoy
    with TestClient(app) as client:
        reset_data()                                           # 起服务后再清库、再开网关：清库会把设置一起清掉
        pool._reset()
        gw.update({"gateway_enabled": True})
        proxy_id = bind(proxy)
        account_id = account(proxy_id, platform="workbuddy", cred=WB_CRED)
        assert proxy_service.for_account(row_of(account_id)) == proxy.url

        out = client.post("/gateway/v1/chat/completions",
                          json={"model": "wb", "messages": [{"role": "user", "content": "你好"}]})
        assert out.status_code == 503
        error = out.json()["error"]
        assert error["code"] == "no_available_account" and "连不上上游（ProxyError）" in error["message"]

        assert proxy.connects == [("copilot.tencent.com", 443)] and proxy.records == []
        assert decoy.connects == [] and decoy.records == []
        usage = db.all("SELECT account_id, status, code FROM gateway_usage")
        assert [(r["account_id"], r["status"], r["code"]) for r in usage] == [(account_id, "failed", "network")]
        assert row_of(account_id)["status"] == "active"        # 网络不通不是账号的问题


def test_official_lottery_fetch_uses_the_bound_proxy(proxy, origin):
    """官方抽奖的同源代理（official_lottery._client）：取页面用的客户端同样按账号绑定走代理；没给账号、
    账号的代理停用时直连。"""
    proxy_id = bind(proxy)
    account_id = account(proxy_id, platform="badazi", cred={"cookie": "sid=x"})
    row = row_of(account_id)
    assert proxy_service.for_account(row) == proxy.url

    status, text, content_type = official_lottery._fetch_page(origin.url + "/app/booster", row)
    assert status == 200 and json.loads(text) == ORIGIN_BODY
    assert [r["url"] for r in proxy.records] == [origin.url + "/app/booster"]
    assert origin.requests[0]["line"] == "GET /app/booster HTTP/1.1"
    assert origin.requests[0]["peer"] == ("127.0.0.1", proxy.records[0]["from_port"])

    official_lottery._fetch_page(origin.url + "/no-account", None)
    proxy_service.update(proxy_id, {"enabled": False})
    official_lottery._fetch_page(origin.url + "/disabled", row)
    assert len(proxy.records) == 1
    assert [r["target"] for r in origin.requests] == ["/app/booster", "/no-account", "/disabled"]


# ---------------------------------------------------------------- 环境代理
def test_bound_proxy_wins_over_environment_proxy(proxy, origin, env_proxy_is_decoy):
    """绑定的代理优先于环境 / 系统代理。

    httpx 默认 trust_env：没绑代理的客户端沿用环境代理（诱饵收到了请求），这是 httpx 的既有行为，也是本机系统代理
    对 aiControl 生效的方式；绑了代理之后 proxy= 这一个参数独占路由，环境代理被完全忽略。
    注入了 transport 的客户端连环境代理也不读（httpx：只有 transport 为 None 时才读环境代理）。
    """
    decoy = env_proxy_is_decoy
    with httpx.Client(timeout=_IO_TIMEOUT) as plain:
        assert plain.get(origin.url + "/env").json() == ORIGIN_BODY
    assert [r["url"] for r in decoy.records] == [origin.url + "/env"] and proxy.records == []

    client = JsonClient(proxy=proxy.url)
    try:
        assert client.get(origin.url + "/bound").body == ORIGIN_BODY      # Reply.body 是解析后的 JSON
    finally:
        client._client.close()
    assert [r["url"] for r in proxy.records] == [origin.url + "/bound"] and len(decoy.records) == 1

    def replay(request):
        return httpx.Response(200, json={"via": "transport"})

    with httpx.Client(transport=httpx.MockTransport(replay)) as injected:
        assert injected.get(origin.url + "/replay").json() == {"via": "transport"}
    assert len(decoy.records) == 1 and len(proxy.records) == 1


# ---------------------------------------------------------------- httpx：transport 与 proxy 同时给时谁优先
def test_httpx_proxy_takes_precedence_over_injected_transport(proxy, origin):
    """核实 httpx 0.29.0 的实际行为（上一轮子代理报告过，当时没有核实）。断言全部来自实测。

    结论：httpx.Client(transport=…, proxy=…) 同时给两者时，**代理优先，注入的 transport 被完全绕过**——对 http:// 地址，
    请求真的发给了代理（本地代理记下绝对 URI，注入的回放函数一次都没被调用）。
    原因（读 httpx/_client.py 源码）：proxy= 被包成一个挂在 "all://" 模式上的 HTTPTransport（里面是 httpcore.HTTPProxy），
    路由时先查挂载表，"all://" 对任何协议的地址都匹配；transport= 只是存成默认传输，没有代理匹配时才轮到它。
    注入的 transport 只在这两种情况下才会被用到：
      · 没给 proxy（并且因为 transport 不为 None，httpx 连环境代理也一并不读）；
      · 显式 mounts={"某个模式": None} 把这个模式指回默认传输。
    非 http(s) 协议也不例外：mock:// 这种地址同样落到代理上，httpx 直接抛 UnsupportedProtocol（实测），不会回退到注入的 transport。
    所以对 JsonClient 来说，「账号绑了代理 + 注入了回放 transport」= 回放被绕过、请求真的去连代理地址。
    """
    calls = []

    def replay(request):
        calls.append(str(request.url))
        return httpx.Response(200, json={"via": "transport"})

    target = origin.url + "/probe"
    with httpx.Client(transport=httpx.MockTransport(replay), proxy=proxy.url) as client:
        assert client.get(target).json() == ORIGIN_BODY
        assert calls == [] and [r["url"] for r in proxy.records] == [target]

        with pytest.raises(httpx.UnsupportedProtocol):
            client.get("mock://e2e.invalid/x")                 # 非 http(s) 协议也不回退到注入的 transport
        assert calls == [] and len(proxy.records) == 1

    with httpx.Client(transport=httpx.MockTransport(replay)) as client:        # 不给 proxy：才走 transport
        assert client.get(target).json() == {"via": "transport"}
    with httpx.Client(transport=httpx.MockTransport(replay), proxy=proxy.url,  # 显式指回默认传输：才走 transport
                      mounts={"all://": None}) as client:
        assert client.get(target).json() == {"via": "transport"}
    assert calls == [target, target] and len(proxy.records) == 1


def test_production_never_hands_json_client_a_replay_transport():
    """JsonClient 在生产里 transport 恒为 None（上一条结论因此只影响测试）：正式构造路径都不带 transport。

    会给 JsonClient 传 transport 的只有 adapters.factory.get_adapter 和 channel_service.http_adapter 的 transport= 参数，
    而它们的生产调用方一律不传（channel_service.build、api/accounts、api/lottery、gateway.pool 的 sweep_probe /
    probe_account、services/login_service 构造三个登录流程）；channel_service.http_adapter 收到 transport 时
    还会刻意不套账号代理。这里把正式构造出来的客户端逐个看一遍。
    """
    checked = 0
    for platform in sorted(REAL_ADAPTERS):
        row = row_of(account(platform=platform))
        for adapter in (channel_service.build(row), channel_service.http_adapter(row)):
            assert isinstance(adapter.http, JsonClient) and adapter.http._transport is None, platform
            adapter.http._client.close()
            checked += 1
    assert checked == 2 * len(REAL_ADAPTERS)

    for flow in (TraeLoginFlow(""), QoderLoginFlow("cn", machine_id="e2e-machine"), WorkBuddyLoginFlow("cn")):
        assert isinstance(flow.http, JsonClient) and flow.http._transport is None
        flow.http._client.close()

# ---------------------------------------------------------------- F42 补：SOCKS5 出口
def test_socks5_proxy_carries_the_adapters_requests(origin):
    """socks5:// 绑定到账号后，适配器请求真的经 SOCKS5 CONNECT 隧道到源站（不是直连、也不是 HTTP 代理）。

    三件事同时成立：SOCKS5 服务端记下 CONNECT 的目标；源站看到的对端是 SOCKS5 服务端另起的出站端口；
    客户端拿到源站那段 JSON。证书 / 解析都不联网，目标始终是 127.0.0.1 上的本地源站。
    """
    socks = LocalSocks5()
    try:
        proxy_id = proxy_service.create({"label": "本地 SOCKS5", "url": socks.url()})["id"]
        account_id = account(proxy_id)
        assert proxy_service.for_account(row_of(account_id)) == socks.url()
        adapter = channel_service.build(row_of(account_id))
        assert adapter.http._proxy == socks.url()

        reply = adapter.http.request("POST", origin.url + "/socks5", json_body={})
        assert reply.status == 200 and reply.body == ORIGIN_BODY
        seen = socks.records[-1]
        assert seen["auth"] == "no_auth" and seen["atyp"] == 1
        assert seen["target"] == ("127.0.0.1", origin.port)
        got = origin.requests[-1]
        assert got["line"] == "POST /socks5 HTTP/1.1"
        assert got["peer"] == ("127.0.0.1", seen["from_port"])
        assert seen["from_port"] != socks.port          # 是 SOCKS5 服务端另起的出站连接
        assert got["headers"]["host"] == f"127.0.0.1:{origin.port}"
        assert got["body"] == b"{}"
        assert adapter.http.get(origin.url + "/socks5-get").status == 200
        assert len(socks.records) == 2 and origin.requests[-1]["line"] == "GET /socks5-get HTTP/1.1"
    finally:
        socks.close()


def test_socks5_username_password_reaches_the_authenticated_proxy(origin):
    """带用户名密码的 SOCKS5：库里加密、接口只回脱敏地址；发请求时凭据真的送到服务端并通过 RFC 1929 认证。"""
    socks = LocalSocks5(user="s5-user", password="s5-pass")
    try:
        url = socks.url(auth="s5-user:s5-pass@")
        proxy_id = proxy_service.create({"label": "带密码 SOCKS5", "url": url})["id"]
        assert proxy_service.public(proxy_service._row(proxy_id))["url"] == f"socks5://***@127.0.0.1:{socks.port}"
        assert "s5-pass" not in json.dumps(proxy_service.public(proxy_service._row(proxy_id)))

        client = JsonClient(proxy=proxy_service.for_account(row_of(account(proxy_id))))
        try:
            assert client.get(origin.url + "/socks5-auth").status == 200
        finally:
            client._client.close()
        seen = socks.records[-1]
        assert (seen["auth"], seen["user"], seen["password"]) == ("ok", "s5-user", "s5-pass")
        assert seen["target"] == ("127.0.0.1", origin.port)
        assert origin.requests[-1]["line"] == "GET /socks5-auth HTTP/1.1"
    finally:
        socks.close()


def test_socks5_rejected_credentials_fail_as_the_existing_network_error(origin):
    """SOCKS5 密码不对：按适配器既有的网络错误形态失败（cooldown / network），源站一条请求都没收到。"""
    socks = LocalSocks5(user="s5-user", password="right-pass")
    try:
        url = socks.url(auth="s5-user:wrong-pass@")
        proxy_id = proxy_service.create({"label": "密码错的 SOCKS5", "url": url})["id"]
        account_id = account(proxy_id, cred={"token": "x", "host": origin.url})
        adapter = channel_service.build(row_of(account_id))
        assert adapter.http._proxy == url
        result = adapter.probe()
        assert (result.result, result.code, result.retry_after) == ("cooldown", "network", http_adapter.NETWORK_RETRY_AFTER)
        assert "网络不可达" in result.message and "ProxyError" in result.message
        assert socks.records[-1]["auth"] == "rejected" and socks.records[-1]["target"] is None
        assert origin.requests == []
    finally:
        socks.close()


def test_socks5h_resolves_the_target_hostname_at_the_proxy(origin):
    """socks5h://：目标域名交给代理解析（SOCKS5 请求里是域名类型，不是 IP），隧道打通后请求到达源站。"""
    socks = LocalSocks5()
    try:
        proxy_id = proxy_service.create({"label": "本地 SOCKS5h", "url": socks.url("socks5h")})["id"]
        client = JsonClient(proxy=proxy_service.for_account(row_of(account(proxy_id))))
        try:
            assert client.get(f"http://localhost:{origin.port}/remote-dns").status == 200
        finally:
            client._client.close()
        seen = socks.records[-1]
        assert seen["atyp"] == 3 and seen["target"] == ("localhost", origin.port)
        assert origin.requests[-1]["line"] == "GET /remote-dns HTTP/1.1"
    finally:
        socks.close()


def test_socks5_probe_reaches_the_exit_check_through_the_proxy(origin, monkeypatch):
    """面板「测试代理」同一条正式路径 proxy_service.probe 经 SOCKS5 拿到出口：PROBE_URL 指向本地源站，不联网。"""
    socks = LocalSocks5()
    try:
        monkeypatch.setattr(proxy_service, "PROBE_URL", origin.url + "/ip")
        proxy_id = proxy_service.create({"label": "本地 SOCKS5 检测", "url": socks.url()})["id"]
        out = proxy_service.probe(proxy_id)
        assert out["ok"] is True, out
        assert out["data"]["last_ok"] is True and out["data"]["last_ip"] == "203.0.113.7"
        assert "203.0.113.7" in out["message"]
        seen = socks.records[-1]
        assert seen["target"] == ("127.0.0.1", origin.port)
        assert origin.requests[-1]["line"] == "GET /ip HTTP/1.1"
        assert origin.requests[-1]["peer"] == ("127.0.0.1", seen["from_port"])
    finally:
        socks.close()

