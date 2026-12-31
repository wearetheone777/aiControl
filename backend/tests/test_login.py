"""浏览器登录的测试：Trae 的授权回调、登录窗口读 Cookie、WebSocket 分帧、登录接口。

不打开真浏览器，不联网：浏览器跳回调的动作用一次本机回环请求模拟，平台响应用回放器。
"""
import base64
import hashlib
import json
import os
import re
import socket
import ssl
import stat
import threading
import time
import urllib.parse
import urllib.request
import uuid

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from helpers import Fake, jwt
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters import http as http_adapter, local
from app.adapters.credentials import timestamp
from app.adapters.factory import get_adapter
from app.adapters.http import JsonClient
from app.db import init_db, reset_data
from app.logins import base as login_base
from app.logins import browser as login_browser
from app.logins import cdp, installation, manager
from app.logins import qoder as qoder_login
from app.logins.base import FAILED, OK, PENDING, LoginError, LoginFlow
from app.logins.browser import BrowserCookieFlow, cookie_matches
from app.logins.host import HostedCookieFlow
from app.logins.cdp import Cdp, WebSocket
from app.logins.qoder import QoderLoginFlow, build_login_url as qoder_login_url, make_pair
from app.logins.trae import TraeLoginFlow, build_login_url, parse_callback
from app.logins.workbuddy import WorkBuddyLoginFlow
from app.main import app
from app.services import credential_service as creds, login_service

STATUS = ("POST", "/trae/api/v2/ug/checkin_credits/status")
CLAIM = ("POST", "/trae/api/v2/ug/checkin_credits/claim")
ENTITLE = ("POST", "/trae/api/v2/pay/user_current_entitlement_list")
EXCHANGE = ("POST", "/cloudide/api/v3/trae/oauth/ExchangeToken")
DEVICE = "1234567890123456"
UNCHECKED = {"code": 0, "checked_in": False, "credits": 200, "enable": True}
CHECKED = {"code": 0, "checked_in": True, "enable": True}
NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


@pytest.fixture(autouse=True)
def no_probe(monkeypatch):
    # 登录成功后接口会顺带"测试连接"，那要连真实平台：这里一律换成固定结果
    monkeypatch.setattr(login_service.creds, "probe_account",
                        lambda account_id: {"ok": True, "result": "ok", "message": "", "data": {}})


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def start_trae(fake, **kwargs):
    flow = TraeLoginFlow(device_id=DEVICE, transport=fake, open_browser=lambda url: None, **kwargs)
    flow.start()
    return flow


def callback_port(flow) -> int:
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(flow.url).query))
    return urllib.parse.urlsplit(query["auth_callback_url"]).port


def visit(url: str) -> str:
    """模拟浏览器：把回调打到本机监听端口上。"""
    with NO_PROXY.open(url, timeout=5) as resp:
        return resp.read().decode("utf-8")


def port_open(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
        return True
    except OSError:
        return False


# ---------------------------------------------------------------- Trae：授权链接与回调
def test_trae_login_url_points_back_at_the_local_callback():
    url = build_login_url("m" * 32, DEVICE, 18080)
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    assert url.startswith("https://www.trae.cn/authorization?")
    assert query["auth_callback_url"] == "http://127.0.0.1:18080/authorize"
    assert (query["client_id"], query["device_id"], query["x_device_id"], query["auth_type"]) == (
        "en1oxy7wnw8j9n", DEVICE, DEVICE, "local")


def test_trae_parse_callback_accepts_every_documented_shape():
    user = urllib.parse.quote(json.dumps({"UserID": "u1", "ScreenName": "小明"}))
    jwt = urllib.parse.quote(json.dumps({"Token": "at1", "RefreshToken": "rt9"}))
    assert parse_callback(f"http://127.0.0.1:1/authorize?refreshToken=rt1&userInfo={user}") | {
        "accessToken": ""} == {"refreshToken": "rt1", "accessToken": "", "uid": "u1", "nickname": "小明"}
    assert parse_callback(f"http://127.0.0.1:1/authorize?userJwt={jwt}") == {
        "refreshToken": "rt9", "accessToken": "at1", "uid": "", "nickname": ""}
    assert parse_callback("http://127.0.0.1:1/authorize?data=rt2")["refreshToken"] == "rt2"
    # 粘贴会带进 BOM / 零宽字符，不能因此解析失败
    assert parse_callback("\ufeffhttp://127.0.0.1:1/authorize?refresh_token=rt3")["refreshToken"] == "rt3"


def test_trae_login_receives_callback_and_exchanges_token():
    fake = Fake({EXCHANGE: [(200, {"Result": {"Token": "at1", "RefreshToken": "rt2"}})]})
    flow = start_trae(fake)
    try:
        assert flow.poll()["status"] == PENDING
        port = callback_port(flow)
        assert port_open(port)
        user = urllib.parse.quote(json.dumps({"UserID": "u1", "ScreenName": "小明"}))
        assert "登录成功" in visit(f"http://127.0.0.1:{port}/authorize?refreshToken=rt1&userInfo={user}")
        result = flow.poll()
    finally:
        flow.close()
    assert (result["status"], result["label"]) == (OK, "小明")
    assert {k: result["credential"][k] for k in ("token", "refresh_token", "device_id", "edition")} == {
        "token": "at1", "refresh_token": "rt2", "device_id": DEVICE, "edition": "cn"}
    assert (result["credential"]["username"], result["credential"]["uid"]) == ("小明", "u1")   # 面板认账号用
    assert fake.requests[0][1] == "api.trae.com.cn"
    body = json.loads(fake.requests[0][4])
    assert (body["ClientID"], body["RefreshToken"], body["UserID"]) == ("en1oxy7wnw8j9n", "rt1", "u1")
    time.sleep(0.3)
    assert not port_open(port)          # 回调端口用完就关，不留监听


def test_trae_login_uses_token_carried_by_callback_without_exchange():
    fake = Fake({})
    flow = start_trae(fake)
    try:
        port = callback_port(flow)
        jwt = urllib.parse.quote(json.dumps({"Token": "at9", "RefreshToken": "rt9"}))
        visit(f"http://127.0.0.1:{port}/authorize?userJwt={jwt}")
        result = flow.poll()
    finally:
        flow.close()
    assert result["status"] == OK and result["credential"]["token"] == "at9"
    assert fake.requests == []


def test_trae_login_accepts_pasted_callback_link():
    flow = start_trae(Fake({EXCHANGE: [(200, {"Result": {"Token": "at2", "RefreshToken": "rt2"}})]}))
    try:
        flow.submit(" http://127.0.0.1:18080/authorize?data=rt7 ")
        assert flow.poll()["status"] == OK
        with pytest.raises(LoginError):
            flow.submit("这不是链接")
    finally:
        flow.close()


def test_trae_login_rejects_bad_device_id():
    flow = TraeLoginFlow(device_id="abc", transport=Fake({}), open_browser=lambda url: None)
    with pytest.raises(LoginError, match="设备号"):
        flow.start()
    assert flow._server is None


def test_trae_login_times_out_and_can_be_cancelled():
    expired = start_trae(Fake({}), wait=0)
    time.sleep(0.05)
    assert expired.poll()["status"] == FAILED
    assert not port_open(expired.port if hasattr(expired, "port") else callback_port(expired))

    cancelled = start_trae(Fake({}))
    cancelled.cancel()
    assert cancelled.poll()["status"] == FAILED
    assert not port_open(callback_port(cancelled))


def test_trae_login_reports_rejected_refresh_token():
    flow = start_trae(Fake({EXCHANGE: [(200, {"ResponseMetadata": {"Error": {"Code": "20101", "Message": "expired"}}})]}))
    try:
        flow.deliver("http://127.0.0.1:1/authorize?refreshToken=bad")
        result = flow.poll()
    finally:
        flow.close()
    assert result["status"] == FAILED and "20101" in result["message"]


# ---------------------------------------------------------------- Trae：适配器续期
def trae_with(fake, **cred):
    return get_adapter("trae", credential=json.dumps({"token": "stale", "device_id": DEVICE, "refresh_token": "rt-old", **cred}),
                       transport=fake)


def test_trae_adapter_renews_solo_refresh_token_and_reports_new_credential():
    fake = Fake({STATUS: [(200, {"code": 1001}), (200, UNCHECKED), (200, CHECKED)],
                 EXCHANGE: [(200, {"Result": {"Token": "at-new", "RefreshToken": "rt-new"}})],
                 CLAIM: [(200, {"code": 0, "data": {"points": 200}})],
                 ENTITLE: [(200, {"data": {"usage_summary": {"total_amount": 1000, "consumed_amount": 0}}})]})
    res = trae_with(fake).checkin()
    assert res.result == "ok"
    assert res.detail["credential_update"] == {"token": "at-new", "refresh_token": "rt-new"}
    assert fake.paths()[:2] == [STATUS[1], EXCHANGE[1]]
    assert fake.headers(2)["authorization"] == "Cloud-IDE-JWT at-new"


def test_trae_adapter_without_refresh_token_does_not_call_exchange():
    fake = Fake({STATUS: [(200, {"code": 1001})]})
    res = trae_with(fake, refresh_token="").checkin()
    assert res.result == "no_session" and fake.paths() == [STATUS[1]]


def test_trae_adapter_says_when_refresh_is_rejected():
    fake = Fake({STATUS: [(200, {"code": 1001})],
                 EXCHANGE: [(200, {"ResponseMetadata": {"Error": {"Code": "20403", "Message": "device mismatch"}}})]})
    res = trae_with(fake).checkin()
    assert (res.result, res.session_valid) == ("no_session", False)
    assert "续期被拒绝" in res.message


# ---------------------------------------------------------------- 登录窗口读 Cookie
def test_cookie_flow_waits_for_login_cookies(tmp_path):
    state = {"cookies": [{"name": "other", "value": "x", "domain": "console.bce.baidu.com"}]}
    flow = BrowserCookieFlow("https://example.test/login", tmp_path / "profile", {"bce-user-info": "baidu.com"},
                             lambda cookies: {"n": len(cookies)}, launch=lambda url: None, cookies=lambda: state["cookies"])
    flow.start()
    waiting = flow.poll()
    assert waiting["status"] == PENDING and "bce-user-info" in waiting["message"]
    state["cookies"].append({"name": "bce-user-info", "value": "\"csrf\"", "domain": ".baidu.com"})
    done = flow.poll()
    assert (done["status"], done["credential"]) == (OK, {"n": 2})
    assert not (tmp_path / "profile").exists()        # F97：登录后删掉一次性浏览器档案


def test_cookie_flow_removes_profile_after_cancel_timeout_and_window_close(tmp_path):
    cancelled = BrowserCookieFlow("https://example.test/login", tmp_path / "cancel", {"sid": "example.test"},
                                  dict, launch=lambda url: None, cookies=lambda: [])
    cancelled.start()
    cookie_file = cancelled.profile_dir / "Cookies"
    cookie_file.write_text("secret", encoding="utf-8")
    cookie_file.chmod(stat.S_IREAD)
    cancelled.cancel()
    assert not (tmp_path / "cancel").exists()
    cancelled.close()                                  # 幂等

    timed = BrowserCookieFlow("https://example.test/login", tmp_path / "timeout", {"sid": "example.test"},
                              dict, launch=lambda url: None, cookies=lambda: [])
    timed.start()
    timed.deadline = 0
    assert timed.poll()["status"] == "failed"
    assert not (tmp_path / "timeout").exists()

    closed = BrowserCookieFlow("https://example.test/login", tmp_path / "closed", {"sid": "example.test"},
                               dict, launch=lambda url: None, cookies=lambda: [])
    closed.start()
    closed.close()
    assert not (tmp_path / "closed").exists()


def test_hosted_cookie_flow_has_no_backend_profile_to_delete(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    keep = tmp_path / "must-survive"
    keep.mkdir()
    flow = HostedCookieFlow("https://example.test/login", {"sid": "example.test"}, dict)
    assert flow.profile_dir is None
    flow.close()
    assert keep.is_dir() and tmp_path.is_dir()


def test_cookie_domain_must_match():
    cookies = [{"name": "BDUSS", "value": "v", "domain": "example.com"}]
    assert cookie_matches(cookies, "BDUSS", "baidu.com") is None
    cookies.append({"name": "BDUSS", "value": "v", "domain": ".baidu.com"})
    assert cookie_matches(cookies, "BDUSS", "baidu.com")["value"] == "v"


def test_badazi_login_opens_bce_login_page_and_waits_for_console_session():
    flow = login_service.build_flow("badazi", alias="主号")
    assert isinstance(flow, BrowserCookieFlow)
    assert flow.url == login_service.DUMATE_URL
    parts = urllib.parse.urlsplit(flow.url)
    assert (parts.scheme, parts.netloc, parts.path) == ("https", "login.bce.baidu.com", "/")
    assert urllib.parse.parse_qs(parts.query)["redirect"] == [login_service.DUMATE_CONSOLE_URL]
    assert set(flow.want) == {"bce-user-info", "bce-long-term-sessionid"}
    assert flow.settle_urls == list(login_service.DUMATE_SETTLE_URLS)
    assert flow.settle_cookie == ("BDUSS", "baidu.com")


def test_badazi_browser_login_creates_account_with_platform_and_username(client, monkeypatch, tmp_path):
    monkeypatch.setattr(login_service, "_profile_dir", lambda *args: tmp_path / "profile")
    monkeypatch.setattr(login_service.creds, "probe_account",
                        lambda account_id: {"ok": True, "result": "ok", "data": {"points": 5}})
    flow = login_service.build_flow("badazi")
    assert flow.platform == "badazi"
    flow._launch = lambda url: None
    flow._cookies = lambda: [
        {"name": "BDUSS", "value": "bd", "domain": ".baidu.com", "path": "/"},
        {"name": "bce-long-term-sessionid", "value": "sess", "domain": ".baidu.com", "path": "/"},
        {"name": "bce-user-info", "value": "\"csrf\"", "domain": "console.bce.baidu.com", "path": "/"},
        {"name": "bce-login-display-name", "value": "usecanwe777", "domain": "console.bce.baidu.com", "path": "/"},
    ]
    flow.start()
    session_id = manager.register(flow)
    done = client.get("/api/login/status", params={"session_id": session_id}).json()
    assert done["status"] == OK and done["probe"]["ok"] is True
    assert (done["account"]["platform"], done["account"]["alias"], done["account"]["username"]) == (
        "badazi", "百度搭子 DuMate", "usecanwe777")


def test_cookie_flow_settles_console_session_after_login(tmp_path):
    state = {"cookies": [
        {"name": "BDUSS", "value": "bd", "domain": ".baidu.com"},
        {"name": "bce-user-info", "value": "\"csrf\"", "domain": ".baidu.com"},
    ]}
    visited = []

    def navigate(url):
        visited.append(url)
        state["cookies"].append({"name": "bce-long-term-sessionid", "value": "sess", "domain": ".baidu.com"})

    flow = BrowserCookieFlow(login_service.DUMATE_URL, tmp_path / "profile", login_service.DUMATE_WANT,
                             lambda cookies: {"n": len(cookies)}, launch=lambda url: None,
                             cookies=lambda: state["cookies"], settle_urls=login_service.DUMATE_SETTLE_URLS,
                             settle_cookie=("BDUSS", "baidu.com"), navigate=navigate)
    flow.start()
    done = flow.poll()
    assert (done["status"], done["credential"]) == (OK, {"n": 3})
    assert visited == [login_service.DUMATE_SETTLE_URLS[0]]


def test_cookie_flow_only_settles_after_login_then_tries_next_settle_url(tmp_path):
    state = {"cookies": [{"name": "bce-user-info", "value": "x", "domain": ".baidu.com"}]}
    visited = []
    flow = BrowserCookieFlow(login_service.DUMATE_URL, tmp_path / "profile", login_service.DUMATE_WANT,
                             dict, launch=lambda url: None, cookies=lambda: state["cookies"],
                             settle_urls=login_service.DUMATE_SETTLE_URLS,
                             settle_cookie=("BDUSS", "baidu.com"), navigate=visited.append)
    flow.start()
    assert flow.poll()["status"] == PENDING and visited == []
    state["cookies"].append({"name": "BDUSS", "value": "bd", "domain": ".baidu.com"})
    waiting = flow.poll()
    assert waiting["status"] == PENDING and "控制台会话" in waiting["message"]
    assert visited == [login_service.DUMATE_SETTLE_URLS[0]]
    assert flow.poll()["status"] == PENDING and visited == list(login_service.DUMATE_SETTLE_URLS)


def test_cookie_flow_fails_when_the_window_is_closed(tmp_path):
    class Closed:
        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    flow = BrowserCookieFlow("https://example.test/login", tmp_path, {"bce-user-info": "baidu.com"}, dict,
                             launch=lambda url: None)
    flow.start()
    flow._process = Closed()
    flow._cdp = None
    result = flow.poll()          # 没有浏览器在监听调试端口，窗口又被关了
    assert result["status"] == FAILED and "关" in result["message"]


# ---------------------------------------------------------------- WebSocket 分帧
def server_frame(opcode: int, payload: bytes, final: bool = True) -> bytes:
    head = bytes([(0x80 if final else 0) | opcode])
    length = len(payload)
    if length < 126:
        return head + bytes([length]) + payload
    if length < 1 << 16:
        return head + bytes([126]) + length.to_bytes(2, "big") + payload
    return head + bytes([127]) + length.to_bytes(8, "big") + payload


def read_client_frame(conn) -> bytes:
    header = conn.recv(2)
    length = header[1] & 0x7F
    if length == 126:
        length = int.from_bytes(conn.recv(2), "big")
    mask = conn.recv(4)
    payload = b""
    while len(payload) < length:
        payload += conn.recv(length - len(payload))
    return bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


class ScriptedSocketServer(threading.Thread):
    """回环上的最小 WebSocket 服务端，按脚本回帧，用来验证客户端的分帧、ping 和大包处理。"""

    def __init__(self, script):
        super().__init__(daemon=True)
        self.script = script
        self.port = None
        self.seen = []

    def run(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        self.port = server.getsockname()[1]
        conn, _ = server.accept()
        data = b""
        while b"\r\n\r\n" not in data:
            data += conn.recv(4096)
        key = re.search(rb"Sec-WebSocket-Key: (\S+)", data).group(1)
        accept = base64.b64encode(hashlib.sha1(key + cdp._GUID.encode()).digest()).decode()
        conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
        for step in self.script:
            kind, value = step
            if kind == "text":
                conn.sendall(server_frame(0x1, value.encode()))
            elif kind == "frag":
                conn.sendall(server_frame(0x1, value[0].encode(), final=False))
                conn.sendall(server_frame(0x0, value[1].encode()))
            elif kind == "ping":
                conn.sendall(server_frame(0x9, value))
            elif kind == "echo":     # 读一条客户端消息，先推一条事件，再回带同一个 id 的结果
                request = json.loads(read_client_frame(conn))
                self.seen.append(request)
                conn.sendall(server_frame(0x1, json.dumps({"method": "Network.someEvent"}).encode()))
                conn.sendall(server_frame(0x1, json.dumps({"id": request["id"], "result": {"cookies": []}}).encode()))
        # 先半关闭、等对端读完再关：带着没读的数据直接 close 会发 RST，把最后几帧冲掉
        conn.shutdown(socket.SHUT_WR)
        conn.settimeout(5)
        try:
            while conn.recv(4096):
                pass
        except OSError:
            pass
        conn.close()
        server.close()


def start_server(script):
    server = ScriptedSocketServer(script)
    server.start()
    for _ in range(100):
        if server.port:
            break
        time.sleep(0.02)
    return server


def test_websocket_handles_ping_fragments_and_long_messages():
    long_text = "x" * 200_000          # 超过 65535 字节，走 64 位长度
    server = start_server([("ping", b"hb"), ("frag", ["ab", "cd"]), ("text", long_text)])
    ws = WebSocket(f"ws://127.0.0.1:{server.port}/devtools/browser/abc")
    assert ws.recv_text() == "abcd"
    assert ws.recv_text() == long_text
    ws.close()
    server.join(timeout=5)


def test_cdp_call_ignores_events_and_returns_its_own_result(monkeypatch):
    server = start_server([("echo", None)])
    monkeypatch.setattr(Cdp, "connect", lambda self: setattr(self, "ws", WebSocket(f"ws://127.0.0.1:{server.port}/devtools/browser/abc")))
    cdp_client = Cdp(server.port)
    assert cdp_client.cookies() == []
    assert server.seen[0]["method"] == "Storage.getCookies"
    cdp_client.close()
    server.join(timeout=5)


# ---------------------------------------------------------------- 接口
class FakeFlow(LoginFlow):
    platform, kind = "trae", "oauth"

    def start(self):
        self.url = "https://example.test/login"

    def finish(self, outcome):
        return outcome


def fake_builder(flows):
    """替换 login_service.build_flow：每次发起给一个新的假流程，并照实记下目标账号和别名。"""
    def build(platform, options, account_id=None, alias=""):
        flow = FakeFlow()
        flow.account_id, flow.alias = account_id, alias
        flows.append(flow)
        return flow
    return build


def test_login_api_writes_credential_into_a_new_account(client, monkeypatch):
    flows = []
    monkeypatch.setattr(login_service, "build_flow", fake_builder(flows))
    monkeypatch.setattr(login_service.creds, "probe_account", lambda account_id: {"ok": True, "result": "ok", "data": {"points": 5}})

    r = client.post("/api/login/start", json={"platform": "trae", "alias": "主号", "options": {"device_id": DEVICE}}).json()
    assert (r["kind"], r["url"], r["message"]) == ("oauth", "https://example.test/login", "在浏览器里完成登录")
    session = r["session_id"]
    assert client.get("/api/login/status", params={"session_id": session}).json()["status"] == "pending"

    flow = flows[0]
    flow.deliver({"status": OK, "message": "登录成功", "label": "昵称", "credential": {"token": "t", "device_id": DEVICE}})
    done = client.get("/api/login/status", params={"session_id": session}).json()
    assert (done["status"], done["account"]["alias"], done["probe"]["ok"]) == ("ok", "主号", True)
    assert "credential" not in done and '"t"' not in json.dumps(done["account"])
    stored = json.loads(security.decrypt(db.one("SELECT credential_ref FROM accounts")["credential_ref"]))
    # 本项目登录拿到的会话来源类型是 local（可续期 / 可回写），见 services/session_source.py
    assert stored == {"token": "t", "device_id": DEVICE, "session_owner": "aiControl", "session_source": "local"}
    assert client.get("/api/login/status", params={"session_id": session}).status_code == 404   # 结束后会话作废


def test_login_api_overwrites_the_target_account(client, monkeypatch):
    flows = []
    monkeypatch.setattr(login_service, "build_flow", fake_builder(flows))
    monkeypatch.setattr(login_service.creds, "probe_account", lambda account_id: {"ok": False, "result": "failed", "message": "x"})
    account_id = db.insert("accounts", {"platform": "trae", "alias": "旧号", "status": "expired",
                                         "credential_ref": security.encrypt('{"token": "old"}'), "created_at": db.now(),
                                         "credential_issued_at": "2026-01-01T00:00:00"})
    session = client.post("/api/login/start", json={"platform": "trae", "account_id": account_id}).json()["session_id"]
    flows[0].deliver({"status": FAILED, "message": "平台拒绝"})
    assert client.get("/api/login/status", params={"session_id": session}).json()["status"] == "failed"
    assert db.scalar("SELECT COUNT(*) FROM accounts") == 1

    session = client.post("/api/login/start", json={"platform": "trae", "account_id": account_id}).json()["session_id"]
    flows[1].deliver({"status": OK, "message": "登录成功", "credential": {"token": "new", "device_id": DEVICE}})
    done = client.get("/api/login/status", params={"session_id": session}).json()
    assert (done["account"]["id"], done["account"]["alias"], done["account"]["status"], done["probe"]["ok"]) == (
        account_id, "旧号", "active", False)
    assert json.loads(security.decrypt(db.one("SELECT credential_ref FROM accounts")["credential_ref"]))["token"] == "new"
    issued = db.one("SELECT credential_issued_at FROM accounts")["credential_issued_at"]
    assert issued and issued != "2026-01-01T00:00:00"     # 换凭据刷新签发时间：当天旧终态可重跑


def test_login_api_runs_the_real_trae_flow_end_to_end(client, monkeypatch):
    opened = []
    monkeypatch.setattr(login_base.LoginFlow, "open_browser", lambda self: opened.append(self.url))
    # 没登记登录方式的平台：如实拒绝；账号 id 传整数或数字字符串都认
    refused = client.post("/api/login/start", json={"platform": "kimi"})
    assert refused.status_code == 422 and "不支持浏览器登录" in refused.json()["detail"]
    assert client.post("/api/login/start", json={"platform": "trae", "account_id": "abc"}).status_code == 422
    session = client.post("/api/login/start", json={"platform": "trae", "alias": "浏览器登录的号",
                                                     "options": {"device_id": "abc"}})
    assert session.status_code == 422 and "设备号" in session.json()["detail"]

    session = client.post("/api/login/start", json={"platform": "trae", "alias": "浏览器登录的号",
                                                     "options": {"device_id": DEVICE}}).json()["session_id"]
    assert opened and opened[0].startswith("https://www.trae.cn/authorization?")
    port = callback_port(manager.get(session))
    jwt = urllib.parse.quote(json.dumps({"Token": "at-browser", "RefreshToken": "rt-browser"}))
    visit(f"http://127.0.0.1:{port}/authorize?userJwt={jwt}")
    done = client.get("/api/login/status", params={"session_id": session}).json()
    assert done["status"] == "ok" and done["account"]["alias"] == "浏览器登录的号"
    stored = json.loads(security.decrypt(db.one("SELECT credential_ref FROM accounts")["credential_ref"]))
    assert (stored["token"], stored["refresh_token"], stored["device_id"]) == ("at-browser", "rt-browser", DEVICE)


def test_trae_login_derives_a_free_device_id_when_the_real_one_is_taken(monkeypatch):
    """本机真机码已被别的 Trae 账号占用：同源衍生独立设备号 + 自己的一套设备密钥，避免撞 9095。"""
    monkeypatch.setattr(local, "trae_device_keys", lambda did: {})
    db.insert("accounts", {"platform": "trae", "alias": "占着真机码的号", "status": "active",
                           "credential_ref": security.encrypt(json.dumps({"token": "t", "device_id": DEVICE})),
                           "created_at": db.now(), "credential_issued_at": db.now()})
    flow = login_service.build_flow("trae", {"device_id": DEVICE}, alias="新号")
    try:
        assert flow.device_id == "1234567890123457"                 # 前缀不动、末 4 位 +1
        assert DEVICE in flow.hint and flow.device_id in flow.hint   # 面板提示换了设备号
        assert flow.device_material["device_private_key"].startswith("-----BEGIN PRIVATE KEY-----")
        assert flow.device_material["device_public_key"].startswith("-----BEGIN PUBLIC KEY-----")
        assert flow.device_material["machine_id"]
    finally:
        flow.close()


def test_trae_relogin_of_the_same_account_keeps_its_device_id(monkeypatch):
    """重新登录同一个账号（account_id 指定）不把自己的设备号当成别人占用。"""
    monkeypatch.setattr(local, "trae_device_keys", lambda did: {})
    account_id = db.insert("accounts", {"platform": "trae", "alias": "自己的号", "status": "active",
                                        "credential_ref": security.encrypt(json.dumps({"token": "t", "device_id": DEVICE})),
                                        "created_at": db.now(), "credential_issued_at": db.now()})
    flow = login_service.build_flow("trae", {"device_id": DEVICE}, account_id=account_id, alias="自己的号")
    try:
        assert flow.device_id == DEVICE and DEVICE not in flow.hint
    finally:
        flow.close()


def test_login_api_pasted_callback_and_cancel(client, monkeypatch):
    monkeypatch.setattr(login_base.LoginFlow, "open_browser", lambda self: None)
    session = client.post("/api/login/start", json={"platform": "trae", "options": {"device_id": DEVICE}}).json()["session_id"]
    bad = client.post("/api/login/callback", json={"session_id": session, "url": "not-a-link"})
    assert bad.status_code == 422
    # 回调里只有 refreshToken，要再去平台换 accessToken：换成回放器，不走真实网络
    manager.get(session).http = JsonClient(Fake({EXCHANGE: [(200, {"Result": {"Token": "at-pasted", "RefreshToken": "rt-pasted"}})]}))
    pasted = client.post("/api/login/callback", json={"session_id": session, "url": "http://127.0.0.1:2/authorize?data=rt"})
    assert (pasted.status_code, pasted.json()["status"]) == (200, "ok")
    stored = json.loads(security.decrypt(db.one("SELECT credential_ref FROM accounts")["credential_ref"]))
    assert (stored["token"], stored["refresh_token"]) == ("at-pasted", "rt-pasted")
    assert client.post("/api/login/cancel", json={"session_id": "nope"}).status_code == 404

    session = client.post("/api/login/start", json={"platform": "trae", "options": {"device_id": DEVICE}}).json()["session_id"]
    assert client.post("/api/login/cancel", json={"session_id": session}).json()["ok"] is True
    assert client.get("/api/login/status", params={"session_id": session}).status_code == 404


# ---------------------------------------------------------------- Qoder：设备授权
Q_POLL = ("GET", "/api/v1/deviceToken/poll")
Q_USER = ("GET", "/api/v1/userinfo")
Q_CAMPAIGNS = ("GET", "/sash/api/v1/me/campaigns")
Q_PLAN = ("GET", "/api/v2/user/plan")
Q_PLAN_PAID = {"user_type": "personal_pro", "plan_tier_name": "Pro", "is_paid_plan": True}


def qoder_flow(fake, edition="cn", **kwargs):
    flow = QoderLoginFlow(edition, transport=fake, open_browser=lambda url: None, **kwargs)
    flow.start()
    return flow


def asap(flow):
    """把"离上次请求的间隔"清零：测试里不等那几秒。"""
    flow._last_poll = flow._last_call = 0.0
    return flow.poll()


def test_qoder_login_url_carries_the_pkce_pair():
    verifier, challenge = make_pair()
    assert len(verifier) == 43 and "=" not in verifier
    assert challenge == base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    url = qoder_login_url("cn", challenge, "machine-1", "nonce-1")
    assert url.startswith("https://qoder.cn/device/selectAccounts?")
    assert dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query)) == {
        "challenge": challenge, "challenge_method": "S256", "machine_id": "machine-1", "nonce": "nonce-1"}
    assert qoder_login_url("intl", "c", "m", "n").startswith("https://qoder.com/device/selectAccounts?")


def test_qoder_login_polls_until_the_account_is_authorized():
    fake = Fake({Q_POLL: [(404, ""), (202, ""), (200, {"token": "dt-1", "user_id": "u9", "refresh_token": "r1",
                                                       "expires_in": 3600})],
                 Q_USER: [(200, {"name": "小 Q", "email": "q@example.com"})]})
    flow = qoder_flow(fake, machine_id="machine-from-client")
    assert flow.poll()["status"] == PENDING and fake.requests == []       # 离上次请求不到 2 秒：不发
    assert asap(flow)["status"] == PENDING
    waiting = asap(flow)
    assert waiting["status"] == PENDING and "选择账号授权" in waiting["message"]
    assert (fake.requests[0][1], fake.query(0)["verifier"], fake.query(0)["nonce"], fake.query(0)["challenge_method"]) == (
        "openapi.qoder.com.cn", flow.verifier, flow.nonce, "S256")
    assert fake.headers(0)["user-agent"] == "Go-http-client/2.0" and "authorization" not in fake.headers(0)
    done = asap(flow)
    assert (done["status"], done["label"]) == (OK, "小 Q")
    assert done["credential"] == {"token": "dt-1", "edition": "cn", "refresh_token": "r1", "uid": "u9",
                                  "expires_at": pytest.approx(time.time() + 3600, abs=5),
                                  "machine_id": "machine-from-client"}
    assert fake.headers(3)["authorization"] == "Bearer dt-1"
    assert flow.poll()["status"] == OK                                  # 有结论之后再问，还是同一个结果


def test_qoder_login_stops_on_denial_but_rides_out_transient_errors():
    denied = asap(qoder_flow(Fake({Q_POLL: [(403, {"message": "device blocked"})]})))
    assert denied == {"status": FAILED, "message": "Qoder 拒绝了这次授权（HTTP 403 device blocked）"}
    no_token = asap(qoder_flow(Fake({Q_POLL: [(200, {"ok": True})]})))
    assert no_token["status"] == FAILED and "没有 token" in no_token["message"]

    busy = qoder_flow(Fake({Q_POLL: [(503, "busy")]}))
    states = [asap(busy)["status"] for _ in range(qoder_login.MAX_TRANSIENT)]
    assert states == [PENDING] * (qoder_login.MAX_TRANSIENT - 1) + [FAILED]
    assert "连续" in busy.poll()["message"]
    offline = asap(qoder_flow(Fake({Q_POLL: [(0, httpx.ConnectError("down"))]})))
    assert offline["status"] == PENDING and "暂时连不上" in offline["message"]


def test_qoder_login_without_a_client_machine_id_uses_the_install_id(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(installation, "_cached", "")
    first = installation.install_id()
    assert str(uuid.UUID(first)) == first and (tmp_path / "install-id").read_text(encoding="utf-8") == first
    monkeypatch.setattr(installation, "_cached", "")
    assert installation.install_id() == first                    # 下次启动读到的还是同一个，不每次登录换号

    fake = Fake({Q_POLL: [(200, {"token": "dt-2", "expires_at": "2030-01-01T00:00:00Z"})], Q_USER: [(500, "")]})
    flow = qoder_flow(fake, edition="intl")
    assert dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(flow.url).query))["machine_id"] == first
    done = asap(flow)
    assert (done["status"], done["label"]) == (OK, None)          # 资料接口不通不影响登录，只是没有昵称
    assert done["credential"] == {"token": "dt-2", "edition": "intl", "refresh_token": "", "uid": "",
                                  "expires_at": timestamp("2030-01-01T00:00:00Z")}
    assert "machine_id" not in done["credential"] and fake.requests[0][1] == "openapi.qoder.sh"
    with pytest.raises(LoginError, match="版本"):
        QoderLoginFlow("eu", transport=Fake({}))


def test_qoder_login_times_out_and_can_be_cancelled():
    flow = qoder_flow(Fake({}), wait=0)
    time.sleep(0.05)
    assert flow.poll()["status"] == FAILED and "超时" in flow.poll()["message"]
    cancelled = qoder_flow(Fake({}))
    cancelled.cancel()
    assert cancelled.poll() == {"status": FAILED, "message": "已取消"}


# ---------------------------------------------------------------- WorkBuddy：state 轮询
WB_STATE = ("POST", "/v2/plugin/auth/state")
WB_TOKEN = ("GET", "/v2/plugin/auth/token")
WB_ACCOUNT = ("GET", "/v2/plugin/login/account")
WB_STATUS = ("POST", "/v2/billing/meter/checkin-activity-status")
STATE_OK = (200, {"code": 0, "msg": "ok", "data": {"state": "st-1", "authUrl": "https://login.example/codebuddy?x=1"}})


def wb_flow(fake, edition="cn", **kwargs):
    flow = WorkBuddyLoginFlow(edition, transport=fake, open_browser=lambda url: None, **kwargs)
    flow.start()
    return flow


def test_workbuddy_login_opens_the_url_returned_with_the_state():
    fake = Fake({WB_STATE: [STATE_OK]})
    flow = wb_flow(fake)
    assert (flow.url, flow.state) == ("https://login.example/codebuddy?x=1", "st-1")
    headers = fake.headers(0)
    assert (fake.requests[0][1], headers["x-domain"], headers["x-no-authorization"], headers["x-no-user-id"],
            headers["user-agent"]) == ("www.codebuddy.cn", "www.codebuddy.cn", "true", "true",
                                       "CLI/2.108.1 CodeBuddy/2.108.1")
    assert wb_flow(Fake({WB_STATE: [STATE_OK]}), "intl").base == "https://www.workbuddy.ai"
    with pytest.raises(LoginError, match="版本"):
        wb_flow(Fake({}), "eu")


def test_workbuddy_login_reports_a_rejected_start():
    with pytest.raises(LoginError, match="系统繁忙"):
        wb_flow(Fake({WB_STATE: [(200, {"code": 500, "msg": "系统繁忙"})]}))
    with pytest.raises(LoginError, match="HTTP 503"):
        wb_flow(Fake({WB_STATE: [(503, "")]}))
    with pytest.raises(LoginError, match="连不上"):
        wb_flow(Fake({WB_STATE: [(0, httpx.ConnectError("down"))]}))


def test_workbuddy_login_waits_for_the_user_then_reads_the_account():
    access = jwt(sub="u1", exp=int(time.time()) + 7200)
    fake = Fake({WB_STATE: [STATE_OK],
                 WB_TOKEN: [(200, {"code": 11217, "msg": "not ready"}), (429, ""),
                            (200, {"code": 0, "data": {"accessToken": access, "refreshToken": "r1", "expiresIn": 3600,
                                                       "domain": "www.codebuddy.cn"}})],
                 WB_ACCOUNT: [(200, {"code": 12151, "msg": "wait"}),
                              (200, {"code": 0, "data": {"uid": "u1", "nickname": "阿岩", "enterpriseId": "e1"}})]})
    flow = wb_flow(fake)
    assert flow.poll()["status"] == PENDING and len(fake.requests) == 1      # 离上次请求不到 3 秒：不发
    assert asap(flow)["status"] == PENDING and asap(flow)["status"] == PENDING
    got = asap(flow)
    assert (got["status"], "已拿到登录态" in got["message"]) == (PENDING, True)
    assert fake.paths() == [WB_STATE[1], WB_TOKEN[1], WB_TOKEN[1], WB_TOKEN[1]]   # 拿到 token 后不紧接着再发请求
    assert fake.query(1) == {"state": "st-1"} and "authorization" not in fake.headers(1)
    assert asap(flow)["status"] == PENDING                                   # 账号信息还没就绪（12151）：再等一轮
    done = asap(flow)
    assert (done["status"], done["label"]) == (OK, "阿岩")
    assert done["credential"] == {"accessToken": access, "refreshToken": "r1", "domain": "www.codebuddy.cn",
                                  "uid": "u1", "enterpriseId": "e1", "nickname": "阿岩", "edition": "cn",
                                  "expiresAt": pytest.approx(time.time() + 3600, abs=5)}
    assert fake.headers(4)["authorization"] == f"Bearer {access}"
    assert flow.poll()["status"] == OK


def test_workbuddy_login_falls_back_to_token_only():
    fake = Fake({WB_STATE: [STATE_OK],
                 WB_TOKEN: [(200, {"code": 0, "data": {"accessToken": "opaque-token"}})],
                 WB_ACCOUNT: [(403, "")]})
    flow = wb_flow(fake)
    asap(flow)
    for _ in range(7):
        assert asap(flow)["status"] == PENDING                            # 账号信息一直拿不到：最多等 8 轮
    done = asap(flow)
    assert (done["status"], done["label"]) == (OK, None)
    assert done["credential"] == {"accessToken": "opaque-token", "refreshToken": "", "domain": "www.codebuddy.cn",
                                  "uid": "", "enterpriseId": "", "nickname": "", "edition": "cn"}


def test_workbuddy_login_stops_when_authorization_fails():
    flow = wb_flow(Fake({WB_STATE: [STATE_OK], WB_TOKEN: [(200, {"code": 400, "msg": "state expired"})]}))
    assert asap(flow) == {"status": FAILED, "message": "WorkBuddy 授权没有成功：state expired"}
    offline = wb_flow(Fake({WB_STATE: [STATE_OK], WB_TOKEN: [(0, httpx.ConnectError("down"))]}))
    assert asap(offline)["status"] == PENDING


# ---------------------------------------------------------------- 登录凭据 ↔ 适配器
def test_login_credentials_work_with_the_checkin_adapters():
    """登录流程写出的凭据原样交给适配器：能查到登录态，过期天数也对得上。"""
    fake = Fake({Q_PLAN: [(200, Q_PLAN_PAID)], Q_CAMPAIGNS: [(200, {"campaigns": []})]})
    device_token = {"token": "dt-1", "edition": "cn", "refresh_token": "r1", "expires_at": int(time.time()) + 20 * 86400}
    res = get_adapter("qoder", credential=json.dumps(device_token), transport=fake).probe()
    assert (res.result, res.detail["expires_in_days"]) == ("ok", 20)
    assert fake.headers(0)["authorization"] == "Bearer dt-1" and "cosy-machineid" not in fake.headers(0)
    db.insert("accounts", {"platform": "qoder", "alias": "q", "status": "active",
                           "credential_ref": security.encrypt(json.dumps(device_token)), "created_at": db.now()})
    assert creds.credential_status(db.one("SELECT * FROM accounts")) == {
        "has_credential": True, "edition": "cn", "expires_in_days": 20,
        "renewable": True, "refresh_expires_in_days": None}

    access = jwt(sub="u1", exp=int(time.time()) + 6 * 86400)
    fake = Fake({WB_STATUS: [(200, {"code": 0, "data": {"today_checked_in": False}})]})
    res = get_adapter("workbuddy", credential=json.dumps({
        "accessToken": access, "refreshToken": "r1", "domain": "www.codebuddy.cn", "uid": "u1", "edition": "cn",
        "expiresAt": int(time.time()) + 6 * 86400}), transport=fake).probe()
    assert (res.result, res.detail["edition"], res.detail["expires_in_days"]) == ("ok", "cn", 6)
    assert fake.headers(0)["x-user-id"] == "u1"

    fake = Fake({STATUS: [(200, UNCHECKED)]})
    res = get_adapter("trae", credential=json.dumps({"token": jwt(sub="u2"), "refresh_token": "r2", "device_id": DEVICE,
                                                     "edition": "cn"}), transport=fake).probe()
    assert res.result == "ok" and fake.headers(0)["x-device-id"] == DEVICE


def test_login_api_wires_every_platform_to_its_flow(client, monkeypatch):
    monkeypatch.setattr(login_base.LoginFlow, "open_browser", lambda self: None)
    monkeypatch.setattr(login_service.local, "qoder_machine_id", lambda edition: "")     # 不读本机客户端的文件
    monkeypatch.setattr(installation, "_cached", "11111111-2222-3333-4444-555555555555")
    assert client.post("/api/login/start", json={"platform": "qoder", "options": {"edition": "mars"}}).status_code == 422

    started = client.post("/api/login/start", json={"platform": "qoder", "options": {"edition": "intl"}}).json()
    assert started["kind"] == "device" and started["url"].startswith("https://qoder.com/device/")
    flow = manager.get(started["session_id"])
    assert isinstance(flow, QoderLoginFlow) and flow.edition == "intl"
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(flow.url).query))
    assert (query["machine_id"], query["challenge_method"]) == ("11111111-2222-3333-4444-555555555555", "S256")
    assert client.post("/api/login/cancel", json={"session_id": started["session_id"]}).json()["ok"] is True

    # WorkBuddy 的第一步要向平台要 state：把它的 HTTP 客户端换成回放器，只验证接线
    monkeypatch.setattr(login_service, "WorkBuddyLoginFlow",
                        lambda edition: WorkBuddyLoginFlow(edition, transport=Fake({WB_STATE: [STATE_OK]})))
    started = client.post("/api/login/start", json={"platform": "workbuddy", "options": {"edition": "intl"}}).json()
    assert (started["kind"], started["url"]) == ("device", STATE_OK[1]["data"]["authUrl"])
    assert isinstance(manager.get(started["session_id"]), WorkBuddyLoginFlow)
    paste = client.post("/api/login/callback", json={"session_id": started["session_id"], "url": "http://x"})
    assert paste.status_code == 422 and "粘贴" in paste.json()["detail"]     # 轮询型流程没有回调链接可粘

    # 百度搭子要开浏览器窗口：没装 Chrome / Edge 时如实说明
    monkeypatch.setattr(login_browser, "find_browser", lambda: None)
    monkeypatch.setattr(login_service, "BrowserCookieFlow",
                        lambda *args, **kwargs: BrowserCookieFlow(*args, launch=None, cookies=lambda: [], **kwargs))
    refused = client.post("/api/login/start", json={"platform": "badazi"})
    assert refused.status_code == 422 and "Chrome" in refused.json()["detail"]


# ---------------------------------------------------------------- HTTP 客户端
def test_json_client_shares_one_verified_ssl_context(monkeypatch):
    """新建客户端不再各建一次 TLS 上下文（那一步在 Windows 上要 0.7 秒以上）；校验保持开启。"""
    monkeypatch.setattr(http_adapter, "_SSL_CONTEXT", None)
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    first, second = JsonClient(), JsonClient()
    context = http_adapter._ssl_context()
    pool = lambda client: client._client._transport._pool
    assert first._client is not second._client and http_adapter._ssl_context() is context
    assert pool(first)._ssl_context is pool(second)._ssl_context is context
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
