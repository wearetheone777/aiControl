"""F02 补：本地抓包代理（MITM，只绑 127.0.0.1）—— 本机 CA 签发、HTTPS 抓包转发、转 HAR 交 har_import 出草稿。

全程本机回环：假上游是本进程起的 HTTPS 服务（自签证书，代理侧 `verify_upstream=False` 才去连），
不走外网、不碰真实数据目录（CA 落在 tmp_path）。
"""
import ipaddress
import json
import os
import ssl
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import httpx  # noqa: E402
import pytest  # noqa: E402
from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app.db import init_db, reset_data  # noqa: E402
from app.main import app  # noqa: E402
from app.services import capture_proxy, har_import  # noqa: E402

TOKEN = "sk-captureSecretToken1234567890"
SESSION = "s3ss10nCapturedValue9876"


@pytest.fixture(autouse=True)
def _isolated_ca(tmp_path, monkeypatch):
    monkeypatch.setattr(capture_proxy.config, "DATA_DIR", tmp_path / "data")
    capture_proxy.reset_for_tests()
    yield
    capture_proxy.reset_for_tests()


def _self_signed(host: str, directory):
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    try:
        san = x509.IPAddress(ipaddress.ip_address(host))
    except ValueError:
        san = x509.DNSName(host)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([san]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_path, key_path = directory / "upstream.pem", directory / "upstream.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return str(cert_path), str(key_path)


class _Upstream:
    """本机假上游：HTTPS + 两个接口（查余额 / 签到），记录收到的请求。"""

    def __init__(self, directory):
        self.requests = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, obj):
                data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                owner.requests.append(("GET", self.path, self.headers.get("Authorization", "")))
                if self.path.startswith("/api/user/self"):
                    self._send({"success": True, "data": {"quota": 12345, "name": "u"}})
                else:
                    self._send({"ok": True})

            def do_POST(self):
                size = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(size) if size else b""
                owner.requests.append(("POST", self.path, body.decode("utf-8")))
                self._send({"success": True, "message": "签到成功", "data": {"quota_awarded": 500}})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cert_path, key_path = _self_signed("127.0.0.1", directory)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert_path, key_path)
        self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _client_for(port: int, directory):
    ca_file = directory / "capture-ca.pem"
    ca_file.write_text(capture_proxy.ca_pem(), encoding="ascii")
    return httpx.Client(proxy=f"http://127.0.0.1:{port}", verify=ssl.create_default_context(cafile=str(ca_file)),
                        timeout=15)


# ---------------------------------------------------------------- CA

def test_ca_is_generated_once_and_issues_host_certs(tmp_path):
    key, cert = capture_proxy.load_ca()
    assert cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == "aiControl Capture CA"
    assert (capture_proxy.ca_dir() / "ca.pem").read_text("ascii").startswith("-----BEGIN CERTIFICATE-----")
    key2, cert2 = capture_proxy.load_ca()
    assert capture_proxy.ca_fingerprint(cert) == capture_proxy.ca_fingerprint(cert2)
    issue_cert, issue_key = capture_proxy._issue_host_cert(key, cert, "api.example.com")
    assert issue_cert.issuer == cert.subject
    san = issue_cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == ["api.example.com"]
    ip_cert, ip_key = capture_proxy._issue_host_cert(key, cert, "10.0.0.8")
    assert ip_cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(
        x509.IPAddress) == [ipaddress.ip_address("10.0.0.8")]


# ---------------------------------------------------------------- 端到端抓包

def test_https_capture_forwards_and_feeds_har_draft(tmp_path):
    upstream = _Upstream(tmp_path)
    proxy = capture_proxy.CaptureProxy(verify_upstream=False)
    try:
        status = proxy.start()
        assert status["running"] is True and status["port"] > 0
        with _client_for(status["port"], tmp_path) as client:
            base = f"https://127.0.0.1:{upstream.port}"
            r1 = client.get(f"{base}/api/user/self",
                            headers={"Authorization": f"Bearer {TOKEN}", "Cookie": f"session={SESSION}"})
            assert r1.status_code == 200 and r1.json()["data"]["quota"] == 12345
            r2 = client.post(f"{base}/api/user/sign_in", headers={"Authorization": f"Bearer {TOKEN}"},
                             json={"day": "2026-12-22"})
            assert r2.status_code == 200 and r2.json()["message"] == "签到成功"
        # 转发是原样的：上游收到同样的方法 / 路径 / 头 / 请求体
        assert [r[:2] for r in upstream.requests] == [("GET", "/api/user/self"), ("POST", "/api/user/sign_in")]
        assert upstream.requests[0][2] == f"Bearer {TOKEN}"
        assert json.loads(upstream.requests[1][2]) == {"day": "2026-12-22"}

        flows = proxy.flows()
        assert flows["total"] == 2 and flows["running"] is True
        rows = flows["items"]
        assert [(r["method"], r["path"], r["status"], r["scheme"], r["host"]) for r in rows] == [
            ("GET", "/api/user/self", 200, "https", "127.0.0.1"),
            ("POST", "/api/user/sign_in", 200, "https", "127.0.0.1")]

        draft = har_import.draft(proxy.har())
        blob = json.dumps(draft, ensure_ascii=False)
        assert TOKEN not in blob and SESSION not in blob              # 凭据不进草稿，只留占位符
        assert draft["template"]["base_url"] == f"https://127.0.0.1:{upstream.port}"
        assert draft["template"]["steps"]["checkin"]["method"] == "POST"
        assert draft["template"]["steps"]["checkin"]["path"] == "/api/user/sign_in"
        assert draft["template"]["steps"]["balance"]["path"] == "/api/user/self"
        assert draft["template"]["steps"]["balance"]["points"] == "data.quota"
        assert any(f["key"] == "token" for f in draft["fields"])
    finally:
        proxy.stop()
        upstream.close()


def test_host_filter_ring_buffer_and_static_skip(tmp_path):
    upstream = _Upstream(tmp_path)
    proxy = capture_proxy.CaptureProxy(hosts=["127.0.0.1"], max_flows=2, verify_upstream=False)
    try:
        port = proxy.start()["port"]
        with _client_for(port, tmp_path) as client:
            base = f"https://127.0.0.1:{upstream.port}"
            client.get(f"{base}/app.js")                       # 静态资源不进缓冲
            client.options(f"{base}/api/user/self")            # 预检不进缓冲
            for i in range(3):
                client.get(f"{base}/api/user/self?n={i}", headers={"Authorization": f"Bearer {TOKEN}"})
        flows = proxy.flows()
        assert flows["total"] == 2                             # 环形缓冲只留最近 2 条
        assert [r["path"] for r in flows["items"]] == ["/api/user/self?n=1", "/api/user/self?n=2"]
        assert proxy.clear() == 2 and proxy.flows()["total"] == 0
    finally:
        proxy.stop()
    # 主机名过滤：不在名单里的不记
    other = capture_proxy.CaptureProxy(hosts=["api.example.com"], verify_upstream=False)
    try:
        port = other.start()["port"]
        with _client_for(port, tmp_path) as client:
            client.get(f"https://127.0.0.1:{upstream.port}/api/user/self",
                       headers={"Authorization": f"Bearer {TOKEN}"})
        assert other.flows()["total"] == 0
    finally:
        other.stop()
        upstream.close()


def test_untrusted_upstream_is_rejected_with_502(tmp_path):
    upstream = _Upstream(tmp_path)
    proxy = capture_proxy.CaptureProxy()                        # 默认校验上游证书：自签证书过不了
    try:
        port = proxy.start()["port"]
        with _client_for(port, tmp_path) as client:
            r = client.get(f"https://127.0.0.1:{upstream.port}/api/user/self",
                           headers={"Authorization": f"Bearer {TOKEN}"})
        assert r.status_code == 502
        flows = proxy.flows()
        assert flows["total"] == 1 and flows["items"][0]["status"] == 502
    finally:
        proxy.stop()
        upstream.close()


def test_host_and_port_validation():
    assert capture_proxy.normalize_hosts(["*.Example.com", ".api.example.com", "example.com"]) == [
        "example.com", "api.example.com"]
    assert capture_proxy.normalize_hosts(None) == []
    with pytest.raises(capture_proxy.CaptureError):
        capture_proxy.normalize_hosts(["http://bad host"])
    with pytest.raises(capture_proxy.CaptureError):
        capture_proxy.normalize_hosts(["*.example.com:443"])
    with pytest.raises(capture_proxy.CaptureError):
        capture_proxy.CaptureProxy(port=70000)
    with pytest.raises(capture_proxy.CaptureError):
        capture_proxy.CaptureProxy(max_flows=0)


# ---------------------------------------------------------------- 接口

@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        capture_proxy.reset_for_tests()
        yield c
    capture_proxy.reset_for_tests()


def test_api_start_status_flows_stop_and_ca(client):
    st = client.get("/api/capture/status").json()
    assert st["running"] is False and st["ca_fingerprint"] and len(st["ca_fingerprint"].split(":")) == 32
    started = client.post("/api/capture/start", json={"hosts": ["*.example.com"], "max_flows": 10})
    assert started.status_code == 200
    data = started.json()
    assert data["running"] is True and data["port"] > 0 and data["hosts"] == ["example.com"] and data["max_flows"] == 10
    flows = client.get("/api/capture/flows").json()
    assert flows["total"] == 0 and flows["running"] is True and flows["port"] == data["port"]
    assert client.post("/api/capture/stop", json={}).json()["running"] is False
    pem = client.get("/api/capture/ca.pem")
    assert pem.status_code == 200 and pem.text.startswith("-----BEGIN CERTIFICATE-----")
    assert "attachment" in pem.headers.get("content-disposition", "")


def test_api_rejects_bad_params_and_empty_draft(client):
    for body, needle in (({"hosts": "example.com"}, "hosts"),
                         ({"hosts": ["bad host"]}, "主机名"), ({"port": "80"}, "port"),
                         ({"max_flows": 0}, "max_flows")):
        r = client.post("/api/capture/start", json=body)
        assert r.status_code == 422 and needle in r.json()["detail"]
    r = client.post("/api/capture/draft", json={})
    assert r.status_code == 422 and "还没有抓到请求" in r.json()["detail"]
    cleared = client.post("/api/capture/clear", json={}).json()
    assert cleared["ok"] is True and cleared["cleared"] == 0
