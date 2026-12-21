"""F02 补：本地抓包代理（只绑 127.0.0.1、只捕获不落盘）。

给不想手工导出 HAR 的用户：在面板里点「开始抓包」，把系统 / 浏览器的 HTTP 代理设成
`127.0.0.1:<端口>` 并信任本机 CA 证书，然后在浏览器里正常操作一遍目标平台的签到页面；
代理把经手的 HTTPS 请求用本机 CA 现场签发的站点证书解开，把「方法 + 地址 + 请求头 + 请求体 +
响应状态 + 响应体」记进内存环形缓冲。再点「用抓到的请求生成草稿」，把记录转成 HAR 交给
`services/har_import.draft()`（F08）——凭据换成占位符、挑出签到 / 查余额接口，和手工导入 HAR
是同一条路。

边界：
  - 只监听 127.0.0.1，不对外；只有管理员能开（`api/capture.py` 全部 `admin=True`）。
  - 只捕获：不改请求 / 响应内容；抓到的内容只在内存里，不写日志、不落盘，停掉 / 清空 / 进程退出就没了。
  - 上游证书照常校验（`ssl.create_default_context()`），校验不过的站点不会被静默放行。
  - CA 私钥放在数据目录 `capture-ca/`（只给当前用户读）；只用来给抓包时现签的站点证书签名。
  - 被宿主应用内 WebView / 安卓 APK 自带的 HTTP 客户端不走系统代理时抓不到（看不到流量）。
"""
from __future__ import annotations

import ipaddress
import re
import socket
import ssl
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .. import config

DEFAULT_MAX_FLOWS = 200
MAX_FLOWS_LIMIT = 1000
MAX_BODY_BYTES = 256 * 1024          # 单个请求 / 响应体只留这么多（转发照常完整转）
MAX_HEADER_BYTES = 64 * 1024
HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")
STATIC_EXT = (".js", ".mjs", ".css", ".map", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico", ".bmp",
              ".woff", ".woff2", ".ttf", ".eot", ".otf")


class CaptureError(ValueError):
    """参数不对 / 代理起不来。"""


# ---------------------------------------------------------------- 本机 CA

_ca_lock = threading.Lock()


def ca_dir() -> Path:
    path = config.DATA_DIR / "capture-ca"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _new_ca():
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "aiControl Capture CA"),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "aiControl")])
    cert = (x509.CertificateBuilder()
            .subject_name(name).issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                         data_encipherment=False, key_agreement=False, key_cert_sign=True,
                                         crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    return key, cert


def load_ca():
    """读取（没有就生成）本机抓包 CA。返回 (私钥, 证书)。"""
    with _ca_lock:
        directory = ca_dir()
        key_path, cert_path = directory / "ca.key", directory / "ca.pem"
        try:
            key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
            cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
            if not isinstance(key, ec.EllipticCurvePrivateKey):
                raise ValueError("不是 EC 密钥")
            return key, cert
        except (OSError, ValueError, TypeError):
            key, cert = _new_ca()
            key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                                   serialization.PrivateFormat.PKCS8,
                                                   serialization.NoEncryption()))
            cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
            return key, cert


def ca_fingerprint(cert) -> str:
    return cert.fingerprint(hashes.SHA256()).hex(":").upper()


def ca_pem() -> str:
    _, cert = load_ca()
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii")


def _issue_host_cert(ca_key, ca_cert, host: str):
    """给一个站点现签一张 30 天有效的服务器证书（SAN 带主机名 / IP）。"""
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    try:
        san = x509.IPAddress(ipaddress.ip_address(host))
    except ValueError:
        san = x509.DNSName(host)
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host[:64])]))
            .issuer_name(ca_cert.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(hours=1))
            .not_valid_after(now + timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([san]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                         data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                         crl_sign=False, encipher_only=False, decipher_only=False), critical=False)
            .sign(ca_key, hashes.SHA256()))
    return cert, key


# ---------------------------------------------------------------- 报文读写

class _Reader:
    """带缓冲的套接字读：按 HTTP 报文边界精确取字节（TLS 升级后继续用同一个缓冲）。"""

    def __init__(self, sock):
        self.sock = sock
        self.buf = b""

    def _fill(self) -> None:
        chunk = self.sock.recv(65536)
        if not chunk:
            raise EOFError
        self.buf += chunk

    def read_until(self, sep: bytes, limit: int = MAX_HEADER_BYTES) -> bytes:
        while True:
            idx = self.buf.find(sep)
            if idx >= 0:
                out, self.buf = self.buf[:idx], self.buf[idx + len(sep):]
                return out
            if len(self.buf) > limit:
                raise ValueError("报文头部过大")
            self._fill()

    def read_exact(self, size: int) -> bytes:
        while len(self.buf) < size:
            self._fill()
        out, self.buf = self.buf[:size], self.buf[size:]
        return out

    def read_line(self) -> bytes:
        return self.read_until(b"\r\n", 8192)

    def read_to_eof(self, limit: int = 8 * 1024 * 1024) -> bytes:
        parts = [self.buf]
        total = len(self.buf)
        self.buf = b""
        while total < limit:
            try:
                chunk = self.sock.recv(65536)
            except (socket.timeout, OSError):
                break
            if not chunk:
                break
            parts.append(chunk)
            total += len(chunk)
        return b"".join(parts)


def _read_head(reader: _Reader):
    """读起始行 + 头部；连接在报文之间正常关闭返回 None。"""
    try:
        line = reader.read_line()
    except EOFError:
        return None
    while line == b"":
        line = reader.read_line()
    headers: list[tuple[str, str]] = []
    while True:
        raw = reader.read_line()
        if not raw:
            break
        text = raw.decode("latin-1")
        if ":" in text:
            name, value = text.split(":", 1)
            headers.append((name.strip(), value.strip()))
        else:
            headers.append((text, ""))
    return line.decode("latin-1"), headers


def _header(headers, name: str, default: str = "") -> str:
    lowered = name.lower()
    for key, value in headers:
        if key.lower() == lowered:
            return value
    return default


def _read_body(reader: _Reader, headers, *, response: bool, method: str, status: int) -> bytes:
    lowered = {k.lower(): v for k, v in headers}
    if response and (method == "HEAD" or status in (204, 304) or 100 <= status < 200):
        return b""
    if "chunked" in lowered.get("transfer-encoding", "").lower():
        parts = []
        while True:
            size_line = reader.read_line().decode("latin-1").split(";")[0].strip()
            try:
                size = int(size_line, 16)
            except ValueError:
                raise ValueError("chunked 编码不合法") from None
            if size == 0:
                while True:                          # trailer，直到空行
                    if not reader.read_line():
                        break
                break
            parts.append(reader.read_exact(size))
            reader.read_exact(2)                     # 块尾 CRLF
        return b"".join(parts)
    if "content-length" in lowered:
        try:
            size = int(lowered["content-length"])
        except ValueError:
            size = 0
        return reader.read_exact(size) if size > 0 else b""
    if response:
        return reader.read_to_eof()
    return b""


def _text_of(data: bytes) -> str | None:
    if not data:
        return ""
    if len(data) > MAX_BODY_BYTES:
        data = data[:MAX_BODY_BYTES]
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _status_of(status_line: str) -> tuple[int, str]:
    parts = status_line.split(" ", 2)
    try:
        code = int(parts[1])
    except (IndexError, ValueError):
        code = 0
    return code, parts[2] if len(parts) > 2 else ""


def normalize_hosts(hosts) -> list[str]:
    """主机名过滤：去掉 `*.` / `.` 前缀、小写去重；空列表 = 全部。"""
    if hosts is None:
        return []
    if not isinstance(hosts, list) or not all(isinstance(h, str) for h in hosts):
        raise CaptureError("hosts 必须是主机名数组")
    out: list[str] = []
    for raw in hosts:
        host = raw.strip().lower()
        if host.startswith("*."):
            host = host[2:]
        host = host.lstrip(".")
        if not host or not HOST_RE.fullmatch(host):
            raise CaptureError(f"主机名不合法：{raw}")
        if host not in out:
            out.append(host)
    if len(out) > 50:
        raise CaptureError("最多 50 个主机名")
    return out


def _host_matches(host: str, filters: list[str]) -> bool:
    if not filters:
        return True
    host = host.lower()
    return any(host == f or host.endswith("." + f) for f in filters)


# ---------------------------------------------------------------- 代理本体

class CaptureProxy:
    """本机 HTTP 代理：只绑 127.0.0.1，HTTPS 走 CONNECT + 现场签发证书解开后转发。"""

    def __init__(self, hosts=None, port: int = 0, max_flows: int = DEFAULT_MAX_FLOWS,
                 verify_upstream: bool = True):
        self.hosts = normalize_hosts(hosts)
        if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port <= 65535:
            raise CaptureError("端口要在 0–65535 之间（0 = 自动挑空闲端口）")
        if not isinstance(max_flows, int) or isinstance(max_flows, bool) or not 1 <= max_flows <= MAX_FLOWS_LIMIT:
            raise CaptureError(f"最多保留的请求数要在 1–{MAX_FLOWS_LIMIT} 之间")
        self._want_port = port
        self.max_flows = max_flows
        self.port = 0
        self.verify_upstream = verify_upstream
        self.started_at: str | None = None
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._flows: list[dict] = []
        self._seq = 0
        self._lock = threading.Lock()
        self._ca_key, self._ca_cert = None, None
        self._ctxs: dict[str, ssl.SSLContext] = {}
        self._ctx_lock = threading.Lock()
        self._up_ctx: ssl.SSLContext | None = None

    # ---- 生命周期
    def start(self) -> dict:
        if self._sock is not None:
            return self.status()
        self._ca_key, self._ca_cert = load_ca()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            srv.bind(("127.0.0.1", self._want_port))
        except OSError as e:
            srv.close()
            raise CaptureError(f"代理端口起不来：{e.strerror or e}") from None
        srv.listen(64)
        srv.settimeout(0.5)
        self._sock = srv
        self.port = srv.getsockname()[1]
        self.started_at = config.now().strftime("%Y-%m-%d %H:%M:%S")
        self._stop.clear()
        self._thread = threading.Thread(target=self._accept_loop, name="capture-proxy", daemon=True)
        self._thread.start()
        return self.status()

    def stop(self) -> dict:
        self._stop.set()
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2)
        return self.status()

    @property
    def running(self) -> bool:
        return self._sock is not None

    def clear(self) -> int:
        with self._lock:
            count = len(self._flows)
            self._flows.clear()
        return count

    def status(self) -> dict:
        with self._lock:
            count = len(self._flows)
        return {"running": self.running, "host": "127.0.0.1", "port": self.port if self.running else 0,
                "hosts": list(self.hosts), "flow_count": count, "max_flows": self.max_flows,
                "started_at": self.started_at if self.running else None,
                "ca_fingerprint": ca_fingerprint(self._ca_cert) if self._ca_cert is not None else ""}

    # ---- TLS 上下文
    def _upstream_context(self) -> ssl.SSLContext:
        if self._up_ctx is None:
            ctx = ssl.create_default_context()
            if not self.verify_upstream:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            self._up_ctx = ctx
        return self._up_ctx

    def _on_sni(self, sslobj, server_name, _ctx):
        host = (server_name or "").strip().lower()
        if host:
            try:
                sslobj.context = self._context_for(host)
            except Exception:
                pass

    def _context_for(self, host: str) -> ssl.SSLContext:
        host = (host or "localhost").strip().lower().strip("[]")
        with self._ctx_lock:
            cached = self._ctxs.get(host)
            if cached is not None:
                return cached
            cert, key = _issue_host_cert(self._ca_key, self._ca_cert, host)
            directory = ca_dir() / "hosts"
            directory.mkdir(parents=True, exist_ok=True)
            tag = re.sub(r"[^a-z0-9.-]", "_", host)[:80] or "host"
            cert_path, key_path = directory / f"{tag}.pem", directory / f"{tag}.key"
            cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
            key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                                   serialization.PrivateFormat.PKCS8,
                                                   serialization.NoEncryption()))
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(str(cert_path), str(key_path))
            ctx.sni_callback = self._on_sni
            self._ctxs[host] = ctx
            return ctx

    # ---- 连接循环
    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            sock = self._sock
            if sock is None:
                break
            try:
                conn, _ = sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.settimeout(30)
            except OSError:
                pass
            threading.Thread(target=self._serve, args=(conn,), name="capture-conn", daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        try:
            reader = _Reader(conn)
            head = _read_head(reader)
            if head is None:
                return
            start, headers = head
            parts = start.split(" ", 2)
            if len(parts) < 3:
                return
            method, target, version = parts[0].upper(), parts[1], parts[2]
            if method == "CONNECT":
                self._tunnel(conn, reader, target)
            else:
                self._plain(conn, reader, method, target, version, headers)
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _tunnel(self, conn: socket.socket, reader: _Reader, target: str) -> None:
        host, _, port_text = target.rpartition(":")
        if not host:
            host, port = target, 443
        else:
            host = host.strip("[]")
            try:
                port = int(port_text)
            except ValueError:
                return
        try:
            conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        except OSError:
            return
        try:
            tls = self._context_for(host).wrap_socket(conn, server_side=True)
        except (ssl.SSLError, OSError):
            return
        try:
            tls.settimeout(30)
            inner = _Reader(tls)
            head = _read_head(inner)
            if head is None:
                return
            start, headers = head
            parts = start.split(" ", 2)
            if len(parts) < 3:
                return
            method, path, version = parts[0].upper(), parts[1], parts[2]
            body = _read_body(inner, headers, response=False, method=method, status=0)
            self._forward(tls, "https", host, port, method, path, version, headers, body)
        finally:
            try:
                tls.close()
            except OSError:
                pass

    def _plain(self, conn: socket.socket, reader: _Reader, method: str, target: str, version: str, headers) -> None:
        parts = urlsplit(target)
        if parts.scheme != "http" or not parts.hostname:
            return
        host = parts.hostname
        port = parts.port or 80
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        body = _read_body(reader, headers, response=False, method=method, status=0)
        self._forward(conn, "http", host, port, method, path, version, headers, body)

    def _forward(self, client: socket.socket, scheme: str, host: str, port: int, method: str, path: str,
                 version: str, headers, body: bytes) -> None:
        host = host.lower()
        default_port = 443 if scheme == "https" else 80
        url = f"{scheme}://{host}" + (f":{port}" if port != default_port else "") + path
        host_header = host + (f":{port}" if port != default_port else "")
        started = time.monotonic()
        upstream: socket.socket | None = None
        status, reason, resp_headers, resp_body = 0, "", [], b""
        try:
            upstream = socket.create_connection((host, port), timeout=15)
            if scheme == "https":
                upstream = self._upstream_context().wrap_socket(upstream, server_hostname=host)
            out = [f"{method} {path} HTTP/1.1\r\n"]
            for key, value in headers:
                low = key.lower()
                if low in ("proxy-connection", "connection", "keep-alive", "host", "content-length",
                           "transfer-encoding", "accept-encoding", "if-none-match", "if-modified-since"):
                    continue
                out.append(f"{key}: {value}\r\n")
            out.append(f"Host: {host_header}\r\n")
            out.append("Connection: close\r\n")
            if body:
                out.append(f"Content-Length: {len(body)}\r\n")
            out.append("\r\n")
            upstream.sendall("".join(out).encode("latin-1") + body)
            up_reader = _Reader(upstream)
            head = _read_head(up_reader)
            if head is not None:
                status_line, resp_headers = head
                status, reason = _status_of(status_line)
                resp_body = _read_body(up_reader, resp_headers, response=True, method=method, status=status)
        except (OSError, ssl.SSLError, ValueError, EOFError):
            status, reason, resp_headers, resp_body = 502, "Bad Gateway", [], b""
        finally:
            if upstream is not None:
                try:
                    upstream.close()
                except OSError:
                    pass

        self._record(scheme, host, port, method, path, url, headers, body, status, resp_headers, resp_body,
                     int((time.monotonic() - started) * 1000))
        self._reply(client, status, reason, resp_headers, resp_body, method)

    @staticmethod
    def _reply(client: socket.socket, status: int, reason: str, headers, body: bytes, method: str) -> None:
        lines = [f"HTTP/1.1 {status} {reason or ''}\r\n"]
        for key, value in headers:
            low = key.lower()
            if low in ("connection", "keep-alive", "transfer-encoding", "content-length", "proxy-authenticate",
                       "upgrade"):
                continue
            lines.append(f"{key}: {value}\r\n")
        if method != "HEAD":
            lines.append(f"Content-Length: {len(body)}\r\n")
        lines.append("Connection: close\r\n\r\n")
        try:
            client.sendall("".join(lines).encode("latin-1") + (b"" if method == "HEAD" else body))
        except OSError:
            pass

    # ---- 记录
    def _record(self, scheme, host, port, method, path, url, req_headers, req_body, status, resp_headers, resp_body,
                duration_ms) -> None:
        if not _host_matches(host, self.hosts):
            return
        bare = path.split("?", 1)[0].lower()
        if method == "OPTIONS" or bare.endswith(STATIC_EXT):
            return                                           # 静态资源和预检不进缓冲，免得把接口挤出去
        req_text = _text_of(req_body)
        resp_text = _text_of(resp_body)
        flow = {
            "ts": config.now().strftime("%Y-%m-%d %H:%M:%S"),
            "scheme": scheme, "host": host, "port": port, "method": method, "path": path[:512], "url": url,
            "req_headers": [[k, v] for k, v in req_headers],
            "req_mime": _header(req_headers, "content-type"),
            "req_body": req_text,
            "status": status,
            "resp_headers": [[k, v] for k, v in resp_headers],
            "resp_mime": _header(resp_headers, "content-type"),
            "resp_body": resp_text,
            "duration_ms": duration_ms,
        }
        with self._lock:
            self._seq += 1
            flow["id"] = self._seq
            self._flows.append(flow)
            if len(self._flows) > self.max_flows:
                del self._flows[: len(self._flows) - self.max_flows]

    def flows(self, limit: int = 100) -> dict:
        with self._lock:
            items = list(self._flows[-limit:])
        rows = []
        for f in items:
            lower_path = f["path"].split("?", 1)[0].lower()
            rows.append({"id": f["id"], "ts": f["ts"], "method": f["method"], "scheme": f["scheme"],
                         "host": f["host"], "path": f["path"], "status": f["status"],
                         "mime": (f["resp_mime"] or "").split(";")[0].strip(),
                         "req_size": len(f["req_body"] or ""), "resp_size": len(f["resp_body"] or "")})
        return {"running": self.running, "port": self.port if self.running else 0, "hosts": list(self.hosts),
                "total": len(self._flows), "max_flows": self.max_flows, "items": rows}

    def har(self) -> dict:
        with self._lock:
            items = list(self._flows)
        entries = []
        for f in items:
            request = {"method": f["method"], "url": f["url"],
                       "headers": [{"name": k, "value": v} for k, v in f["req_headers"]]}
            if f.get("req_body"):
                request["postData"] = {"mimeType": f.get("req_mime") or "application/json", "text": f["req_body"]}
            response = {"status": f["status"],
                        "headers": [{"name": k, "value": v} for k, v in f["resp_headers"]],
                        "content": {"mimeType": f.get("resp_mime") or "", "text": f.get("resp_body") or ""}}
            entries.append({"startedDateTime": f["ts"], "time": f["duration_ms"], "request": request,
                            "response": response})
        return {"log": {"version": "1.2", "creator": {"name": "aiControl capture-proxy", "version": "1.0"},
                        "entries": entries}}


# ---------------------------------------------------------------- 进程内单例（面板用）

_singleton: CaptureProxy | None = None
_singleton_lock = threading.Lock()


def _proxy() -> CaptureProxy | None:
    return _singleton


def start(hosts=None, port: int = 0, max_flows: int = DEFAULT_MAX_FLOWS) -> dict:
    global _singleton
    clean_hosts = normalize_hosts(hosts)
    if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port <= 65535:
        raise CaptureError("端口要在 0–65535 之间（0 = 自动挑空闲端口）")
    if not isinstance(max_flows, int) or isinstance(max_flows, bool) or not 1 <= max_flows <= MAX_FLOWS_LIMIT:
        raise CaptureError(f"最多保留的请求数要在 1–{MAX_FLOWS_LIMIT} 之间")
    with _singleton_lock:
        old = _singleton
        if old is not None and old.running:
            old.stop()
        proxy = CaptureProxy(hosts=clean_hosts, port=port, max_flows=max_flows)
        status = proxy.start()
        _singleton = proxy
        return status


def stop() -> dict:
    global _singleton
    with _singleton_lock:
        proxy = _singleton
    if proxy is None:
        return {"running": False, "host": "127.0.0.1", "port": 0, "hosts": [], "flow_count": 0,
                "max_flows": DEFAULT_MAX_FLOWS, "started_at": None, "ca_fingerprint": ""}
    return proxy.stop()


def status() -> dict:
    proxy = _proxy()
    if proxy is None:
        _, cert = load_ca()
        return {"running": False, "host": "127.0.0.1", "port": 0, "hosts": [], "flow_count": 0,
                "max_flows": DEFAULT_MAX_FLOWS, "started_at": None, "ca_fingerprint": ca_fingerprint(cert)}
    return proxy.status()


def flows(limit: int = 100) -> dict:
    proxy = _proxy()
    if proxy is None:
        return {"running": False, "port": 0, "hosts": [], "total": 0, "max_flows": DEFAULT_MAX_FLOWS, "items": []}
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        limit = 100
    return proxy.flows(min(limit, MAX_FLOWS_LIMIT))


def clear() -> int:
    proxy = _proxy()
    return proxy.clear() if proxy is not None else 0


def draft() -> dict:
    from . import har_import

    proxy = _proxy()
    if proxy is None or not proxy._flows:
        raise CaptureError("还没有抓到请求：先开始抓包，把浏览器代理指过来操作一遍")
    return har_import.draft(proxy.har())


def reset_for_tests() -> None:
    """测试 / 冒烟用：停掉单例并把状态清空。"""
    global _singleton
    with _singleton_lock:
        old, _singleton = _singleton, None
    if old is not None:
        old.stop()
