"""F100 应用内登录页（外部宿主完成登录）的测试：安卓宿主下发起登录、宿主把登录页状态交回后端、
巡检落库并通知宿主、超时 / 取消 / 非法输入、多用户下的鉴权与归属，以及桌面宿主行为不变。

不打开真浏览器、不联网、不需要安卓：原生壳用假的顶替（能力矩阵说这是安卓、AppBridge 的方法都在），
平台响应用回放器。
"""
import importlib.util
import json
import os
import socket
import threading
import time
import types
import urllib.parse
import urllib.request
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import Fake, jwt
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters.http import JsonClient
from app.db import init_db, reset_data
from app.logins import browser as login_browser
from app.logins import host as login_host
from app.logins import manager, qoder as qoder_login
from app.logins.base import OK, PENDING
from app.logins.host import HostedCookieFlow, HostedLogin, normalize_cookies
from app.logins.qoder import QoderLoginFlow
from app.logins.trae import TraeLoginFlow
from app.logins.workbuddy import WorkBuddyLoginFlow
from app.main import app
from app.services import device, host, login_service

DEVICE = "1234567890123456"
EXCHANGE = ("POST", "/cloudide/api/v3/trae/oauth/ExchangeToken")
Q_POLL = ("GET", "/api/v1/deviceToken/poll")
Q_USER = ("GET", "/api/v1/userinfo")
WB_STATE = ("POST", "/v2/plugin/auth/state")
STATE_OK = (200, {"code": 0, "msg": "ok", "data": {"state": "st-1", "authUrl": "https://login.example/codebuddy?x=1"}})
BOOTSTRAP = Path(__file__).resolve().parents[2] / "android" / "app" / "src" / "main" / "python" / "bootstrap.py"
REAL_WATCH = HostedLogin.watch
CONSOLE, PASSPORT, BAIDU = "https://console.bce.baidu.com/", "https://login.bce.baidu.com/", "https://baidu.com/"
DOUBAO = "https://www.doubao.com/"
NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))
MISSING_DUMATE = "还没登录或页面还在跳转；还缺 bce-user-info, bce-long-term-sessionid"


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    for session_id, _flow in manager.entries():      # 关掉本用例留下的流程（本机回调端口、巡检线程）
        manager.drop(session_id)


@pytest.fixture(autouse=True)
def no_probe(monkeypatch):
    # 登录成功后要"测试连接"，那要连真实平台：一律换成固定结果
    monkeypatch.setattr(login_service.creds, "probe_account",
                        lambda account_id: {"ok": True, "result": "ok", "message": "", "data": {}})


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


class Shell:
    """假的安卓原生壳：记下后端调过哪些 AppBridge 方法。"""

    def __init__(self):
        self.calls = []
        self.open_fails = False

    def __call__(self, method, *args):
        self.calls.append((method, *args))
        return not (method == "openLogin" and self.open_fails)

    def named(self, method):
        return [call for call in self.calls if call[0] == method]


@pytest.fixture()
def android(monkeypatch):
    """安卓宿主：能力矩阵认它是安卓、原生壳的方法都在。巡检线程默认不起（要验证它的用例自己起）。"""
    shell = Shell()
    monkeypatch.setattr(host, "form", lambda: "android")
    monkeypatch.setattr(device, "supports", lambda method: True)
    monkeypatch.setattr(device, "call", shell)
    monkeypatch.setattr(login_service.local, "qoder_machine_id", lambda edition: "")   # 不读本机客户端的文件
    monkeypatch.setattr(HostedLogin, "watch", lambda self: None)
    return shell


def start(client, **body):
    r = client.post("/api/login/start", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def complete(client, session_id, url="", cookies=None):
    return client.post("/api/login/complete", json={"session_id": session_id, "url": url, "cookies": cookies or []})


def status(client, session_id):
    return client.get("/api/login/status", params={"session_id": session_id})


def stored_credential():
    return json.loads(security.decrypt(db.one("SELECT credential_ref FROM accounts")["credential_ref"]))


def dumate_cookies(*names):
    """百度搭子登录后的 Cookie：BDUSS 在通行证域，其余在 console 域。"""
    values = {"BDUSS": ("bd", BAIDU), "bce-user-info": ("\"csrf\"", CONSOLE),
              "bce-long-term-sessionid": ("sess", CONSOLE), "bce-login-display-name": ("usecanwe777", CONSOLE)}
    return [{"name": name, "value": values[name][0], "url": values[name][1]} for name in names]


DUMATE_LOGGED_IN = ("BDUSS", "bce-user-info", "bce-long-term-sessionid", "bce-login-display-name")


def cookie_dict(header):
    return dict(part.split("=", 1) for part in header.split("; "))


def port_open(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
        return True
    except OSError:
        return False


def watch(session, tick=0.02):
    session._tick = tick
    REAL_WATCH(session)


def wait_until(condition, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


def qoder_via(monkeypatch, fake):
    """Qoder 的流程换成回放器，轮询间隔清零（不等那两秒）。"""
    monkeypatch.setattr(qoder_login, "POLL_INTERVAL", 0)
    monkeypatch.setattr(login_service, "QoderLoginFlow",
                        lambda edition, machine_id="", open_browser=None: QoderLoginFlow(
                            edition, machine_id=machine_id, transport=fake, open_browser=open_browser))


def no_browser(monkeypatch):
    opened = []
    monkeypatch.setattr("app.logins.base.LoginFlow.open_browser", lambda self: opened.append(self.url))
    return opened


# ---------------------------------------------------------------- 能力矩阵
def test_in_app_login_page_is_an_android_capability(monkeypatch):
    monkeypatch.setattr(host, "form", lambda: "desktop")
    assert host.capable("login_webview") is False and login_service.in_app_login() is False
    monkeypatch.setattr(host, "form", lambda: "android")
    assert host.capable("login_webview") is True
    assert login_service.in_app_login() is False             # 测试进程里没有 java 模块（不是安卓壳）：不认
    monkeypatch.setattr(device, "supports", lambda method: method == "openLogin")
    assert login_service.in_app_login() is True
    monkeypatch.setattr(device, "supports", lambda method: method == "somethingElse")
    assert login_service.in_app_login() is False             # 壳里没有这个方法：走老路


def test_capabilities_advertise_the_in_app_login_page_on_android_only(client, monkeypatch):
    """面板按能力矩阵摆入口：应用内登录页这一项只在安卓宿主上为真，别的宿主报"不支持"。"""
    monkeypatch.setattr(host, "form", lambda: "android")
    data = client.get("/api/capabilities").json()
    assert data["capabilities"]["login_webview"] is True
    assert data["labels"]["login_webview"] == {
        "name": "应用内登录页", "hint": host.CAPABILITIES["login_webview"][1], "later": False}
    for form in ("desktop", "browser"):
        monkeypatch.setattr(host, "form", lambda: form)
        assert client.get("/api/capabilities").json()["capabilities"]["login_webview"] is False


# ---------------------------------------------------------------- 安卓宿主下发起：交给壳，不找浏览器
def test_android_start_hands_the_page_to_the_shell_instead_of_a_browser(client, android, monkeypatch):
    monkeypatch.setattr(login_browser, "find_browser", lambda: pytest.fail("安卓上不该去找系统浏览器"))

    r = start(client, platform="badazi", alias="主号")
    assert (r["platform"], r["kind"], r["host"]) == ("badazi", "cookie", "webview")
    assert r["url"] == login_service.DUMATE_URL and r["callback"] == ""
    assert r["message"] == login_service.HOSTED_HINT and 0 < r["expires_in"] <= 300
    # 宿主每回报 Cookie 时顺带要问的地址：入口页、要补访问的 console、目标域本身
    assert {login_service.DUMATE_URL, CONSOLE, BAIDU} <= set(r["cookie_urls"])

    method, session_id, payload = android.calls[0]
    assert method == "openLogin" and session_id == r["session_id"]
    described = json.loads(payload)
    assert (described["url"], described["cookie_urls"], described["callback"]) == (r["url"], r["cookie_urls"], "")
    assert described["title"] == "登录 百度搭子 DuMate" and described["session_id"] == session_id
    assert set(described) == {"session_id", "platform", "kind", "url", "callback", "cookie_urls",
                              "expires_in", "title", "message"}

    session = manager.get(session_id)
    assert isinstance(session, HostedLogin) and isinstance(session.flow, HostedCookieFlow)
    assert (session.platform, session.alias, session.kind) == ("badazi", "主号", "cookie")
    waiting = status(client, session_id).json()
    assert waiting == {"status": PENDING, "message": MISSING_DUMATE}
    # 应用内登录页没有"浏览器配置目录"这回事
    assert not (config.DATA_DIR / "browser-profiles" / "badazi").exists()


def test_android_trae_login_keeps_the_callback_port_and_names_it_for_the_shell(client, android, monkeypatch):
    opened = no_browser(monkeypatch)

    r = start(client, platform="trae", options={"device_id": DEVICE})
    assert (r["kind"], r["host"], r["cookie_urls"]) == ("oauth", "webview", [])
    callback = urllib.parse.urlsplit(r["callback"])
    assert (callback.scheme, callback.hostname, callback.path) == ("http", "127.0.0.1", "/authorize")
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(r["url"]).query)["auth_callback_url"] == [r["callback"]]
    assert port_open(callback.port)                  # 本机回调端口照样听着：壳没拦到回跳时页面自己也能跳回来
    assert opened == []                              # 地址交给壳去打开，后端不自己开系统浏览器
    described = json.loads(android.calls[0][2])
    assert described["callback"] == r["callback"] and described["url"] == r["url"]


def test_android_device_flows_open_the_page_and_finish_by_polling(client, android, monkeypatch):
    fake = Fake({Q_POLL: [(202, ""), (200, {"token": "dt-9", "user_id": "u9", "refresh_token": "r9"})],
                 Q_USER: [(500, "")]})
    qoder_via(monkeypatch, fake)
    opened = no_browser(monkeypatch)

    r = start(client, platform="qoder", options={"edition": "intl"})
    session_id, flow = r["session_id"], manager.get(r["session_id"]).flow
    assert (r["kind"], r["host"], r["callback"]) == ("device", "webview", "") and r["url"].startswith("https://qoder.com/device/")
    assert isinstance(flow, QoderLoginFlow) and flow.edition == "intl"
    assert flow._open is not None and opened == []    # 不自己开系统浏览器

    # 壳只报"页面还开着"，没有任何回跳 / Cookie：进度全靠后端自己轮询平台
    first = complete(client, session_id, "https://qoder.com/device/selectAccounts").json()
    assert (first["status"], first["message"]) == (PENDING, login_service.HOSTED_HINT)
    assert db.scalar("SELECT COUNT(*) FROM accounts") == 0

    done = complete(client, session_id, "https://qoder.com/device/selectAccounts")
    assert done.status_code == 200 and done.json() == {"status": OK, "message": "登录成功"}
    assert "dt-9" not in done.text and "r9" not in done.text
    assert android.named("loginDone") == [("loginDone", session_id, "ok", "登录成功")]

    final = status(client, session_id).json()
    assert (final["status"], final["account"]["platform"], final["account"]["alias"]) == (OK, "qoder", "u9")
    assert final["probe"]["ok"] is True and "credential" not in final and "dt-9" not in json.dumps(final)
    assert stored_credential()["token"] == "dt-9"
    assert status(client, session_id).status_code == 404          # 面板读过后会话作废


def test_android_workbuddy_login_wires_the_state_flow(client, android, monkeypatch):
    fake = Fake({WB_STATE: [STATE_OK]})
    monkeypatch.setattr(login_service, "WorkBuddyLoginFlow",
                        lambda edition, open_browser=None: WorkBuddyLoginFlow(edition, transport=fake, open_browser=open_browser))
    opened = no_browser(monkeypatch)
    r = start(client, platform="workbuddy", options={"edition": "cn"})
    assert (r["kind"], r["url"], r["host"]) == ("device", STATE_OK[1]["data"]["authUrl"], "webview")
    assert opened == [] and manager.get(r["session_id"]).flow._open is not None
    assert complete(client, r["session_id"]).json()["status"] == PENDING
    assert client.post("/api/login/cancel", json={"session_id": r["session_id"]}).json()["ok"] is True


def test_android_with_an_old_shell_falls_back_to_the_browser_path(client, monkeypatch):
    """能力矩阵说是安卓、但壳里没有 openLogin（老壳）：一切照桌面 / 浏览器模式的老路走，不去碰原生壳。"""
    monkeypatch.setattr(host, "form", lambda: "android")
    monkeypatch.setattr(device, "supports", lambda method: False)
    monkeypatch.setattr(device, "call", lambda *args: pytest.fail("老壳不该被调到原生方法"))
    opened = no_browser(monkeypatch)

    r = start(client, platform="trae", options={"device_id": DEVICE})
    assert (r["host"], r["callback"], r["cookie_urls"]) == ("", "", [])
    assert opened == [r["url"]] and type(manager.get(r["session_id"])) is TraeLoginFlow
    assert client.post("/api/login/complete", json={"session_id": r["session_id"], "cookies": []}).status_code == 422

    monkeypatch.setattr(login_browser, "find_browser", lambda: None)
    refused = client.post("/api/login/start", json={"platform": "badazi"})
    assert refused.status_code == 422 and "Chrome" in refused.json()["detail"]


# ---------------------------------------------------------------- Cookie 类：宿主把 Cookie 报回来 → 走原来的 finish
def test_android_cookie_login_writes_the_account_once_and_never_echoes_credentials(client, android):
    r = start(client, platform="badazi", alias="主号")
    session_id = r["session_id"]

    partial = complete(client, session_id, PASSPORT, [{"name": "BAIDUID", "value": "n", "url": PASSPORT}])
    assert partial.status_code == 200 and partial.json() == {"status": PENDING, "message": MISSING_DUMATE}
    assert db.scalar("SELECT COUNT(*) FROM accounts") == 0 and android.named("loginDone") == []

    done = complete(client, session_id, "https://console.bce.baidu.com/ai/", dumate_cookies(*DUMATE_LOGGED_IN))
    assert done.json() == {"status": OK, "message": "登录成功"}
    for secret in ("bd", "sess", "csrf", "usecanwe777"):
        assert secret not in done.text                         # 交回登录态的接口不回显任何 Cookie 值

    session = manager.get(session_id)
    assert session.settled and session.flow.host_cookies == []  # 有了结论：登录态不再留在内存里
    final = status(client, session_id).json()
    assert (final["status"], final["account"]["platform"], final["account"]["alias"],
            final["account"]["username"]) == (OK, "badazi", "主号", "usecanwe777")
    assert final["probe"]["ok"] is True and "credential" not in final
    stored = stored_credential()
    assert cookie_dict(stored["cookie"]) == {
        "BDUSS": "bd", "bce-user-info": "\"csrf\"", "bce-long-term-sessionid": "sess",
        "bce-login-display-name": "usecanwe777"}
    # session_source 是来源类型标记（本项目登录 = local），不是凭据内容
    assert stored["csrf"] == "csrf" and set(stored) == {"cookie", "csrf", "session_owner", "session_source"}
    # 落库只发生在交回的那一次；面板来读时拿的是同一份结论
    assert db.scalar("SELECT COUNT(*) FROM accounts") == 1
    assert android.named("loginDone") == [("loginDone", session_id, "ok", "登录成功")]
    assert status(client, session_id).status_code == 404
    # 再报也不会再建账号
    assert complete(client, session_id, CONSOLE, dumate_cookies("BDUSS")).status_code == 404
    assert db.scalar("SELECT COUNT(*) FROM accounts") == 1


def test_android_cookie_login_overwrites_the_target_account(client, android):
    account_id = db.insert("accounts", {"platform": "badazi", "alias": "旧号", "status": "expired",
                                         "credential_ref": security.encrypt('{"cookie": "BDUSS=old"}'), "created_at": db.now()})
    r = start(client, platform="badazi", account_id=account_id)
    assert complete(client, r["session_id"], CONSOLE, dumate_cookies(*DUMATE_LOGGED_IN)).json()["status"] == OK
    final = status(client, r["session_id"]).json()
    assert (final["account"]["id"], final["account"]["alias"], final["account"]["status"]) == (account_id, "旧号", "active")
    assert db.scalar("SELECT COUNT(*) FROM accounts") == 1 and cookie_dict(stored_credential()["cookie"])["BDUSS"] == "bd"


def test_android_cookie_login_asks_the_shell_to_visit_the_console(client, android):
    """已登录但 console 域的会话 Cookie 还没种下：桌面端是把窗口带到 console，应用内是请壳把页面带过去。"""
    r = start(client, platform="badazi")
    session_id = r["session_id"]
    waiting = complete(client, session_id, PASSPORT, dumate_cookies("BDUSS", "bce-user-info")).json()
    assert waiting == {"status": PENDING, "message": "已检测到登录，正在建立控制台会话…"}
    assert android.named("loginNavigate") == [("loginNavigate", session_id, CONSOLE)]
    assert db.scalar("SELECT COUNT(*) FROM accounts") == 0

    # 壳把页面带到 console 后报回：会话 Cookie 齐了
    done = complete(client, session_id, CONSOLE, dumate_cookies("BDUSS", "bce-user-info", "bce-long-term-sessionid")).json()
    assert done == {"status": OK, "message": "登录成功"}
    assert cookie_dict(stored_credential()["cookie"]) == {
        "BDUSS": "bd", "bce-user-info": "\"csrf\"", "bce-long-term-sessionid": "sess"}


def test_android_doubao_login_only_keeps_the_session_cookies(client, android):
    r = start(client, platform="doubao", alias="豆包主号")
    assert DOUBAO in r["cookie_urls"] and "https://doubao.com/" in r["cookie_urls"]
    # 没登录时 Doubao 也会种一堆埋点 Cookie：只认会话类的那条
    noise = [{"name": name, "value": "x", "url": DOUBAO} for name in ("msToken", "ttwid", "s_v_web_id")]
    waiting = complete(client, r["session_id"], DOUBAO, noise).json()
    assert waiting["status"] == PENDING and "还缺 sessionid" in waiting["message"]
    logged_in = noise + [{"name": "sessionid", "value": "sid-secret", "url": DOUBAO},
                         {"name": "sid_tt", "value": "tt-secret", "url": DOUBAO}]
    done = complete(client, r["session_id"], DOUBAO, logged_in)
    assert done.json() == {"status": OK, "message": "登录成功"} and "sid-secret" not in done.text
    assert status(client, r["session_id"]).json()["account"]["alias"] == "豆包主号"
    assert stored_credential() == {"cookie": "sessionid=sid-secret; sid_tt=tt-secret", "session_owner": "aiControl", "session_source": "local"}


def test_a_failed_save_is_not_published_and_is_retried_on_the_next_report(client, android):
    """落库那一步出了岔子：这一下抛给调用者，但不公布半截结论、不通知壳；下一拍重试，账号仍然只建一份。"""
    r = start(client, platform="doubao")
    session = manager.get(r["session_id"])
    real_settle, attempts = session._settle, []

    def flaky(flow, result):
        attempts.append(1)
        raise RuntimeError("database is locked")

    session._settle = flaky
    cookies = [{"name": "sessionid", "value": "sid-secret", "url": DOUBAO}]
    with pytest.raises(RuntimeError, match="locked"):
        login_service.host_complete(r["session_id"], DOUBAO, cookies)
    assert attempts == [1] and not session.settled and android.named("loginDone") == []
    assert db.scalar("SELECT COUNT(*) FROM accounts") == 0

    session._settle = real_settle
    again = login_service.host_complete(r["session_id"], DOUBAO, cookies)
    assert again == {"status": OK, "message": "登录成功"} and stored_credential() == {"cookie": "sessionid=sid-secret", "session_owner": "aiControl", "session_source": "local"}
    assert status(client, r["session_id"]).json()["status"] == OK
    assert db.scalar("SELECT COUNT(*) FROM accounts") == 1 and len(android.named("loginDone")) == 1


# ---------------------------------------------------------------- oauth：拦到回跳地址
def test_android_trae_callback_is_handed_back_without_loading_it(client, android, monkeypatch):
    no_browser(monkeypatch)
    r = start(client, platform="trae", options={"device_id": DEVICE})
    session_id, callback = r["session_id"], r["callback"]
    fake = Fake({EXCHANGE: [(200, {"Result": {"Token": "at-host", "RefreshToken": "rt-host"}})]})
    manager.get(session_id).flow.http = JsonClient(fake)

    still_logging_in = complete(client, session_id, "https://www.trae.cn/authorization?x=1").json()
    assert still_logging_in["status"] == PENDING
    # 别的域名上同样路径的链接不算回跳
    elsewhere = f"https://example.test{urllib.parse.urlsplit(callback).path}?refreshToken=rt-evil"
    assert complete(client, session_id, elsewhere).json()["status"] == PENDING
    assert fake.requests == [] and db.scalar("SELECT COUNT(*) FROM accounts") == 0

    # 登录页跳回本机回调地址：链接按"粘贴回调链接"同一条路交给流程，refreshToken 去换 accessToken
    user = urllib.parse.quote(json.dumps({"UserID": "u1", "ScreenName": "小明"}))
    done = complete(client, session_id, f"{callback}?refreshToken=rt1&userInfo={user}")
    assert done.json() == {"status": OK, "message": "登录成功"} and "rt1" not in done.text and "at-host" not in done.text
    assert json.loads(fake.requests[0][4])["RefreshToken"] == "rt1"
    final = status(client, session_id).json()
    assert (final["status"], final["account"]["alias"]) == (OK, "小明")
    stored = stored_credential()
    assert (stored["token"], stored["refresh_token"], stored["device_id"], stored["edition"]) == (
        "at-host", "rt-host", DEVICE, "cn")
    assert android.named("loginDone") == [("loginDone", session_id, "ok", "登录成功")]
    assert not port_open(urllib.parse.urlsplit(callback).port)      # 结论出了，本机回调端口跟着关


def test_android_host_login_still_accepts_a_pasted_callback(client, android, monkeypatch):
    no_browser(monkeypatch)
    r = start(client, platform="trae", options={"device_id": DEVICE})
    fake = Fake({EXCHANGE: [(200, {"Result": {"Token": "at-pasted", "RefreshToken": "rt2"}})]})
    manager.get(r["session_id"]).flow.http = JsonClient(fake)
    bad = client.post("/api/login/callback", json={"session_id": r["session_id"], "url": "这不是链接"})
    assert bad.status_code == 422
    pasted = client.post("/api/login/callback", json={"session_id": r["session_id"], "url": r["callback"] + "?data=rt2"})
    assert pasted.status_code == 200 and pasted.json()["status"] == OK
    assert stored_credential()["refresh_token"] == "rt2"


# ---------------------------------------------------------------- 巡检线程：没人报，结论也落库并通知壳
def test_watcher_settles_the_login_without_any_report_and_tells_the_shell(client, android, monkeypatch):
    """设备授权类：用户在页面里点了授权，壳什么都报不了（也没有可报的）。巡检线程替面板轮询平台。"""
    qoder_via(monkeypatch, Fake({Q_POLL: [(202, ""), (200, {"token": "dt-w", "user_id": "u1"})], Q_USER: [(500, "")]}))
    no_browser(monkeypatch)
    r = start(client, platform="qoder")
    session = manager.get(r["session_id"])
    watch(session)
    try:
        assert wait_until(lambda: bool(android.named("loginDone")))
    finally:
        session.close()
    session._thread.join(timeout=5)
    assert android.named("loginDone") == [("loginDone", r["session_id"], "ok", "登录成功")]
    # 面板这才知道：拿到的是同一份结论，账号只有一份
    final = status(client, r["session_id"]).json()
    assert final["status"] == OK and final["account"]["alias"] == "u1" and final["probe"]["ok"] is True
    assert db.scalar("SELECT COUNT(*) FROM accounts") == 1
    assert not session._thread.is_alive()                           # 有了结论线程就退


def test_concurrent_readers_settle_a_host_login_exactly_once(client, android, monkeypatch):
    """巡检线程、壳的报回、面板的轮询同时挤进来：账号只能建一份，壳只被通知一次，谁拿到的都是整份结论。"""
    qoder_via(monkeypatch, Fake({Q_POLL: [(200, {"token": "dt-race", "user_id": "u1"})], Q_USER: [(500, "")]}))
    monkeypatch.setattr(login_service.creds, "probe_account",
                        lambda account_id: (time.sleep(0.05), {"ok": True, "result": "ok", "message": "", "data": {}})[1])
    r = start(client, platform="qoder")
    session_id = r["session_id"]
    session = manager.get(session_id)
    watch(session)

    verdicts, finished, gate = [], [], threading.Barrier(5)
    shell_verdicts = []

    def reader(use_shell):
        gate.wait()
        while True:
            try:
                result = login_service.host_complete(session_id, "https://qoder.com/device/selectAccounts") \
                    if use_shell else login_service.status(session_id)
            except LookupError:
                return
            verdicts.append(result["status"])
            if result["status"] != PENDING:
                finished.append(result)

    threads = [threading.Thread(target=reader, args=(index % 2 == 0,), daemon=True) for index in range(4)]
    for t in threads:
        t.start()
    gate.wait()
    for t in threads:
        t.join(timeout=15)
    try:
        assert not any(t.is_alive() for t in threads)
        assert finished and len(finished) == verdicts.count(OK) and "failed" not in verdicts
        panels = [item for item in finished if "account" in item]            # 面板的读法：整份结论
        shells = [item for item in finished if "account" not in item]        # 壳的读法：只有进度
        assert panels and {item["account"]["id"] for item in panels} == {db.scalar("SELECT id FROM accounts")}
        assert all(item["probe"]["ok"] is True for item in panels)
        assert all(set(item) == {"status", "message"} for item in shells) or not shells
        assert all("credential" not in item and "dt-race" not in json.dumps(item) for item in finished)
        assert db.scalar("SELECT COUNT(*) FROM accounts") == 1
        assert len(android.named("loginDone")) == 1
    finally:
        session.close()


def test_watcher_reports_a_timeout_to_the_shell(client, android):
    r = start(client, platform="doubao")
    session = manager.get(r["session_id"])
    session.flow.deadline = time.time() - 1
    watch(session)
    try:
        assert wait_until(lambda: bool(android.named("loginDone")))
    finally:
        session.close()
    done = android.named("loginDone")[0]
    assert done[:3] == ("loginDone", r["session_id"], "failed") and "超时" in done[3]
    final = status(client, r["session_id"]).json()
    assert final == {"status": "failed", "message": done[3]} and db.scalar("SELECT COUNT(*) FROM accounts") == 0


def test_watcher_survives_a_failing_poll_and_logs_it(client, android, monkeypatch):
    """问进度时出了岔子：巡检线程不能死——记一次运行日志，下一拍接着问，直到有了结论才退。"""
    logged = []
    monkeypatch.setattr(login_service.runlog, "exception",
                        lambda source, message: logged.append((source, message)), raising=False)
    r = start(client, platform="doubao")
    session = manager.get(r["session_id"])
    real_poll, asked = session.flow.poll, []

    def flaky():
        asked.append(1)
        if len(asked) == 1:
            raise RuntimeError("database is locked")
        return real_poll()

    session.flow.poll = flaky
    session.flow.deadline = time.time() - 1           # 第二拍按超时给出结论
    watch(session)
    try:
        assert wait_until(lambda: not session._thread.is_alive() and session.settled)
    finally:
        session.close()
    assert len(asked) == 2 and len(logged) == 1 and logged[0][0] == "login"
    assert "巡检" in logged[0][1]
    assert session._result["status"] == "failed" and "超时" in session._result["message"]
    assert db.scalar("SELECT COUNT(*) FROM accounts") == 0


# ---------------------------------------------------------------- 取消、壳打不开、重开、清理
def test_cancel_from_the_page_leaves_the_verdict_for_the_panel(client, android):
    r = start(client, platform="badazi")
    session_id = r["session_id"]
    # 登录页上点「取消」（壳内走 bootstrap.login_cancel，和面板的取消是同一个入口）
    assert client.post("/api/login/cancel", json={"session_id": session_id}).json() == {"ok": True, "message": "已取消"}
    assert android.named("loginDone") == [("loginDone", session_id, "cancelled", "已取消")]
    # 壳慢半拍才报回：拿到的是"已取消"，不是"会话不存在"
    late = complete(client, session_id, CONSOLE, dumate_cookies(*DUMATE_LOGGED_IN))
    assert late.json() == {"status": "failed", "message": "已取消"}
    # 面板那边的轮询也拿到"已取消"，读走后会话作废
    assert status(client, session_id).json() == {"status": "failed", "message": "已取消"}
    assert status(client, session_id).status_code == 404
    assert complete(client, session_id, CONSOLE, dumate_cookies("BDUSS")).status_code == 404
    assert client.post("/api/login/open", json={"session_id": session_id}).status_code == 404
    assert db.scalar("SELECT COUNT(*) FROM accounts") == 0


def test_cancel_after_success_keeps_the_successful_verdict(client, android):
    r = start(client, platform="badazi")
    session_id = r["session_id"]
    assert complete(client, session_id, CONSOLE, dumate_cookies(*DUMATE_LOGGED_IN)).json()["status"] == OK
    # 取消和成功撞在一起：账号已经建了，不能报成"已取消"
    assert client.post("/api/login/cancel", json={"session_id": session_id}).json()["ok"] is True
    assert status(client, session_id).json()["status"] == OK
    assert len(android.named("loginDone")) == 1 and db.scalar("SELECT COUNT(*) FROM accounts") == 1


def test_shell_that_cannot_open_degrades_per_flow_kind(client, android, monkeypatch):
    android.open_fails = True
    no_browser(monkeypatch)
    # 回跳这一类在系统浏览器里一样能完成：退回"自己打开链接"，host 为空，面板照旧显示链接
    trae = start(client, platform="trae", options={"device_id": DEVICE})
    assert (trae["host"], trae["callback"], trae["cookie_urls"]) == ("", "", [])
    assert trae["message"] == "在浏览器里登录 Trae；登录完成后页面会自动跳回本机"
    session = manager.get(trae["session_id"])
    callback = urllib.parse.urlsplit(session.callback)
    assert session.url == trae["url"] and port_open(callback.port)
    access = jwt(sub="u3", exp=int(time.time()) + 600)
    token = urllib.parse.quote(json.dumps({"Token": access, "RefreshToken": "rt-fallback"}))
    with NO_PROXY.open(f"{session.callback}?userJwt={token}", timeout=5) as resp:    # 系统浏览器跳回本机
        assert "登录成功" in resp.read().decode("utf-8")
    final = status(client, trae["session_id"]).json()
    assert final["status"] == OK and stored_credential()["token"] == access
    # Cookie 类的登录态只能从应用内登录页带回来：页面打不开就明说，不让面板干等
    refused = client.post("/api/login/start", json={"platform": "badazi"})
    assert refused.status_code == 422 and "应用内登录页没能打开" in refused.json()["detail"]
    assert "手填凭据" in refused.json()["detail"] and manager.entries() == []


def test_panel_can_ask_the_shell_to_open_the_page_again(client, android):
    r = start(client, platform="badazi")
    reopened = client.post("/api/login/open", json={"session_id": r["session_id"]})
    assert reopened.json() == {"ok": True, "message": "登录页已打开"}
    opened = android.named("openLogin")
    assert len(opened) == 2 and opened[0][1] == opened[1][1] == r["session_id"]
    assert json.loads(opened[1][2])["url"] == r["url"]
    android.open_fails = True
    failed = client.post("/api/login/open", json={"session_id": r["session_id"]})
    assert failed.status_code == 422 and "没能打开" in failed.json()["detail"]


def test_reopen_refuses_a_finished_login(client, android):
    r = start(client, platform="badazi")
    complete(client, r["session_id"], CONSOLE, dumate_cookies(*DUMATE_LOGGED_IN))
    finished = client.post("/api/login/open", json={"session_id": r["session_id"]})
    assert finished.status_code == 422 and "已经结束" in finished.json()["detail"]
    assert len(android.named("openLogin")) == 1


def test_reopen_refuses_a_login_that_already_timed_out(client, android):
    """时限已经过了、巡检还没来得及报超时：这时重开，用户刚开始填就会被超时收掉——直接让他重新发起。"""
    r = start(client, platform="doubao")
    manager.get(r["session_id"]).flow.deadline = time.time() - 1
    late = client.post("/api/login/open", json={"session_id": r["session_id"]})
    assert late.status_code == 422 and "超时" in late.json()["detail"]
    assert len(android.named("openLogin")) == 1            # 没有真的去重开


def test_a_late_report_after_success_only_gets_the_progress(client, android):
    """登录已经有结论、面板还没来读：壳这时才报回（慢半拍）拿到的是进度，不是带账号信息和测试结果的整份响应。"""
    r = start(client, platform="badazi")
    session_id = r["session_id"]
    assert complete(client, session_id, CONSOLE, dumate_cookies(*DUMATE_LOGGED_IN)).json() == {"status": OK, "message": "登录成功"}
    late = complete(client, session_id, CONSOLE, dumate_cookies("BDUSS"))
    assert late.status_code == 200 and late.json() == {"status": OK, "message": "登录成功"}
    full = status(client, session_id).json()                # 整份响应只交给面板
    assert full["account"]["alias"] == "百度搭子 DuMate" and full["probe"]["ok"] is True
    assert "credential" not in full and db.scalar("SELECT COUNT(*) FROM accounts") == 1


def test_unread_verdicts_are_swept_after_a_while(client, android):
    first = start(client, platform="badazi")
    client.post("/api/login/cancel", json={"session_id": first["session_id"]})
    assert manager.get(first["session_id"]) is not None            # 留着等面板来读
    manager.get(first["session_id"]).done_at = time.time() - login_host.KEEP - 1
    second = start(client, platform="badazi")
    assert manager.get(first["session_id"]) is None and manager.get(second["session_id"]) is not None
    fresh = start(client, platform="badazi")
    assert client.post("/api/login/cancel", json={"session_id": second["session_id"]}).json()["ok"] is True
    assert manager.get(fresh["session_id"]) is not None             # 刚有结论的不受影响


# ---------------------------------------------------------------- 非法输入、非宿主会话
def test_host_endpoints_reject_bad_input(client, android):
    assert complete(client, "nope").status_code == 404
    assert complete(client, "nope", cookies="BDUSS=bd").status_code == 422
    assert client.post("/api/login/complete", json={"url": "", "cookies": []}).status_code == 422
    assert client.post("/api/login/open", json={"session_id": "nope"}).status_code == 404

    r = start(client, platform="badazi")
    session = manager.get(r["session_id"])
    # 形状不对的 Cookie 条目跳过就好：不让一条坏数据毁掉整次登录
    odd = complete(client, r["session_id"], "", ["junk", {"name": "BDUSS"}, {"name": "x", "value": 1},
                                                  {"name": "BDUSS", "value": "bd", "url": BAIDU}])
    assert odd.status_code == 200 and odd.json()["status"] == PENDING
    assert session.flow.host_cookies == [{"name": "BDUSS", "value": "bd", "domain": "baidu.com", "path": "/"}]
    # 交回的地址不是回跳地址就不当作回调（Cookie 类流程根本没有回跳地址）
    not_callback = complete(client, r["session_id"], "http://127.0.0.1:1/authorize?data=x")
    assert not_callback.status_code == 200 and not_callback.json()["status"] == PENDING
    assert android.named("loginDone") == []


def test_host_endpoints_refuse_sessions_started_the_desktop_way(client, monkeypatch):
    no_browser(monkeypatch)
    session_id = start(client, platform="trae", options={"device_id": DEVICE})["session_id"]
    refused = complete(client, session_id, "http://127.0.0.1:2/authorize?data=rt")
    assert refused.status_code == 422 and "应用内登录页" in refused.json()["detail"]
    reopened = client.post("/api/login/open", json={"session_id": session_id})
    assert reopened.status_code == 422 and "应用内登录页" in reopened.json()["detail"]
    assert client.post("/api/login/cancel", json={"session_id": session_id}).json()["ok"] is True


# ---------------------------------------------------------------- 桌面宿主：行为不变
def test_desktop_host_never_touches_the_shell_and_keeps_its_response_shape(client, monkeypatch):
    monkeypatch.setattr(host, "form", lambda: "desktop")
    monkeypatch.setattr(device, "supports", lambda method: pytest.fail("桌面宿主不该去问原生壳"))
    monkeypatch.setattr(device, "call", lambda *args: pytest.fail("桌面宿主不该调原生壳"))
    opened = no_browser(monkeypatch)

    r = start(client, platform="trae", alias="桌面号", options={"device_id": DEVICE})
    assert set(r) == {"session_id", "platform", "kind", "url", "message", "expires_in", "host", "callback", "cookie_urls"}
    assert (r["kind"], r["host"], r["callback"], r["cookie_urls"]) == ("oauth", "", "", [])
    assert r["message"] == "在浏览器里登录 Trae；登录完成后页面会自动跳回本机"
    flow = manager.get(r["session_id"])
    assert type(flow) is TraeLoginFlow and flow.callback_url.startswith("http://127.0.0.1:")
    assert opened == [r["url"]]                                     # 照旧：后端自己开系统浏览器
    flow.http = JsonClient(Fake({EXCHANGE: [(200, {"Result": {"Token": "at", "RefreshToken": "rt"}})]}))
    flow.deliver(flow.callback_url + "?data=rt")
    done = status(client, r["session_id"]).json()
    assert (done["status"], done["account"]["alias"], done["probe"]["ok"]) == (OK, "桌面号", True)
    assert stored_credential()["token"] == "at" and status(client, r["session_id"]).status_code == 404
    again = start(client, platform="trae", options={"device_id": DEVICE})
    assert client.post("/api/login/cancel", json={"session_id": again["session_id"]}).json()["ok"] is True
    assert status(client, again["session_id"]).status_code == 404   # 桌面的取消照旧立刻作废


def test_desktop_cookie_login_still_uses_the_browser_window(client, monkeypatch, tmp_path):
    monkeypatch.setattr(host, "form", lambda: "desktop")
    monkeypatch.setattr(device, "call", lambda *args: pytest.fail("桌面宿主不该调原生壳"))
    monkeypatch.setattr(login_browser, "find_browser", lambda: "C:/fake/chrome.exe")
    monkeypatch.setattr(login_service, "_profile_dir", lambda *args: tmp_path / "profile")
    launched = []
    monkeypatch.setattr(login_browser, "launch_browser", lambda *args: launched.append(args[3]) or "proc")
    monkeypatch.setattr(login_browser, "Cdp", lambda port: pytest.fail("没登录就去连调试端口"))

    r = start(client, platform="doubao")
    flow = manager.get(r["session_id"])
    assert (type(flow).__name__, r["host"]) == ("BrowserCookieFlow", "") and launched == [r["url"]]
    assert (tmp_path / "profile").is_dir()
    flow._process = None
    client.post("/api/login/cancel", json={"session_id": r["session_id"]})


# ---------------------------------------------------------------- 宿主报回的 Cookie 快照
def test_normalize_cookies_turns_urls_into_domains_and_skips_junk():
    cookies = normalize_cookies([
        {"name": "BDUSS", "value": "bd", "url": "https://login.bce.baidu.com/?redirect=x"},
        {"name": "bce-user-info", "value": "\"csrf\"", "domain": ".baidu.com"},
        {"name": "path", "value": "v", "url": "https://console.bce.baidu.com/ai/", "path": "/ai"},
        "junk", {"name": "BDUSS"}, {"name": "x", "value": 1}, {"name": "y", "value": "z", "url": "not a url"},
        {"name": "bad", "value": "v", "url": "https://[::1"},
        {"name": "", "value": "v", "url": "https://a.test/"}, {"name": "big", "value": "x" * 16385, "url": "https://a.test/"},
    ])
    assert cookies == [
        {"name": "BDUSS", "value": "bd", "domain": "login.bce.baidu.com", "path": "/"},
        {"name": "bce-user-info", "value": "\"csrf\"", "domain": ".baidu.com", "path": "/"},
        {"name": "path", "value": "v", "domain": "console.bce.baidu.com", "path": "/ai"},
    ]
    assert normalize_cookies(None) == normalize_cookies({"name": "a"}) == []
    assert len(normalize_cookies([{"name": "c", "value": "v", "url": "https://a.test/"}] * 500)) == login_host.COOKIE_LIMIT


def test_lookup_only_maps_session_not_found_not_any_lookup_error():
    """_lookup 只把「登录会话不存在」映射成 404；别的 LookupError（代码 bug）不能被伪装成 404。"""
    from app.api import login as login_api
    from app.web import ApiError

    with pytest.raises(ApiError) as err:
        login_api._lookup(login_service.status, "nope")
    assert err.value.status == 404

    def broken():
        raise LookupError("代码里的 bug")

    with pytest.raises(LookupError):
        login_api._lookup(broken)


def test_validated_cookies_drops_bad_types_and_oversized_entries():
    """cookies 逐项校验 name/value/domain/path/url 的类型与长度：坏条目跳过，只把清洗过的条目交给登录流程。"""
    from app.api import login as login_api

    good = {"name": "BDUSS", "value": "bd", "domain": ".baidu.com", "path": "/"}
    cleaned = login_api._validated_cookies({"cookies": [
        "junk",
        {"name": "BDUSS"},
        {"name": "a", "value": 1},
        {"name": 1, "value": "v"},
        {"name": "a", "value": "v", "domain": 5},
        {"name": "a", "value": "v", "path": []},
        {"name": "a", "value": "v", "url": 1},
        {"name": "a", "value": "x" * (login_host.VALUE_LIMIT + 1)},
        {"name": "a" * 300, "value": "v"},
        {"name": "a", "value": "v", "domain": "d" * 300},
        {"name": "a", "value": "v", "path": "p" * 2000},
        {"name": "a", "value": "v", "url": "u" * 3000},
        {"name": "extra", "value": "w", "unknown": object()},
        good,
    ]})
    assert cleaned == [{"name": "extra", "value": "w"}, good]
    capped = login_api._validated_cookies({"cookies": [{"name": "a", "value": "v"}] * 500})
    assert len(capped) == login_host.COOKIE_LIMIT
    assert login_api._validated_cookies({}) == []


def test_complete_accepts_wellformed_cookies_then_reports_missing_session(client):
    r = client.post("/api/login/complete", json={"session_id": "nope", "cookies": [
        {"name": "a", "value": "v", "domain": "example.com", "path": "/"},
        {"name": "b", "value": "w", "url": "https://example.com/"}]})
    assert r.status_code == 404


def test_hosted_login_without_a_scope_still_settles():
    """没给 owner 作用域（直接构造）时照常问进度、落库：作用域是可选的装饰，不是前提。"""
    flow = HostedCookieFlow(DOUBAO, {"sessionid": "doubao.com"}, login_service._doubao_credential)
    settled = []
    session = HostedLogin(flow, lambda f, result: settled.append(result) or result)
    flow.host_cookies = [{"name": "sessionid", "value": "sid", "domain": "www.doubao.com", "path": "/"}]
    assert session.report(DOUBAO) == {"status": OK, "message": "登录成功"}
    assert len(settled) == 1 and settled[0]["credential"] == {"cookie": "sessionid=sid"} and session.settled
    assert session.poll()["status"] == OK and len(settled) == 1   # 只落一次


# ---------------------------------------------------------------- 壳内直连的入口（bootstrap.py）
def load_bootstrap():
    spec = importlib.util.spec_from_file_location("aic_test_bootstrap", BOOTSTRAP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.skipif(not BOOTSTRAP.is_file(), reason="安卓工程不在这份检出里")
def test_bootstrap_bridge_reports_pages_and_cancels(client, android, monkeypatch):
    monkeypatch.setenv("AICTRL_HOST", "browser")      # bootstrap 导入时会 setdefault 成 android，不能带进别的用例
    bootstrap = load_bootstrap()
    bootstrap._server, bootstrap._port = types.SimpleNamespace(started=lambda: True), 8123    # 假装服务已经在跑
    assert bootstrap.status()["running"] is True

    r = start(client, platform="badazi")
    session_id = r["session_id"]
    waiting = bootstrap.login_report(session_id, PASSPORT, json.dumps(dumate_cookies("BDUSS")))
    assert waiting == {"status": PENDING, "message": "已检测到登录，正在建立控制台会话…"}
    done = bootstrap.login_report(session_id, CONSOLE, json.dumps(dumate_cookies(*DUMATE_LOGGED_IN)))
    assert done == {"status": OK, "message": "登录成功"}
    assert bootstrap.login_cancel(session_id) == {"ok": True, "message": "已取消"}      # 已有结论：不动它
    assert status(client, session_id).json()["status"] == OK

    gone = start(client, platform="badazi")
    assert bootstrap.login_cancel(gone["session_id"]) == {"ok": True, "message": "已取消"}
    assert bootstrap.login_report(gone["session_id"], "", "[]") == {"status": "failed", "message": "已取消"}
    missing = "登录会话不存在或已经结束，请重新发起"
    assert bootstrap.login_report("no-such-session", "", "not json") == {"status": "failed", "message": missing}
    assert bootstrap.login_cancel("no-such-session") == {"status": "failed", "message": missing}
    assert bootstrap.login_report(42, "", '{"name": "a"}') == {"status": "failed", "message": missing}
    assert bootstrap.login_report("no-such-session", "", json.dumps(dumate_cookies("BDUSS"))) == {
        "status": "failed", "message": missing}                                        # 任何路径都不把 Cookie 带回去


@pytest.mark.skipif(not BOOTSTRAP.is_file(), reason="安卓工程不在这份检出里")
def test_bootstrap_bridge_waits_for_the_server_instead_of_importing_the_backend_early(monkeypatch):
    """进程被回收后登录页先于面板服务恢复：服务没起来时只回"稍后再报"，不去导入后端——
    后端在导入时读环境变量（数据目录等），那时还没设好，抢先导入会让它一直用错的目录。"""
    monkeypatch.setenv("AICTRL_HOST", "browser")
    bootstrap = load_bootstrap()
    assert bootstrap.status()["running"] is False

    def unexpected(*args):
        pytest.fail("服务没起来时不该去调后端")

    bootstrap._login_call = unexpected
    assert bootstrap.login_report("s", "https://a.test/", "[]") == {"status": PENDING, "message": bootstrap.NOT_RUNNING}
    assert bootstrap.login_cancel("s") == {"status": "failed", "message": "登录会话不存在或已经结束，请重新发起"}


# ---------------------------------------------------------------- 多用户模式（AICTRL_AUTH=multi）：鉴权与归属
@pytest.fixture()
def multi(monkeypatch):
    """multi 模式下的一套客户端。TokenMiddleware 是建 app 时按模式挂的，所以要重建 app。
    初始化管理员并登录，回 (客户端, 管理员的请求头, 管理员的 owner_id)。"""
    from app.main import build_app
    from app.services import auth

    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    auth._failed.clear()
    auth._locked.clear()
    init_db()
    with TestClient(build_app()) as c:
        reset_data()
        assert c.post("/api/auth/init", json={"username": "admin", "password": "Admin@123"}).status_code == 200
        token = c.post("/api/auth/login", json={"username": "admin", "password": "Admin@123"}).json()["token"]
        yield c, {"Authorization": "Bearer " + token}, int(db.scalar("SELECT owner_id FROM users WHERE username = 'admin'"))


def test_host_login_endpoints_are_admin_only_in_multi_mode(multi, android):
    """登录接口是宿主级的：没登录 401，普通用户 403；两个新入口（交回登录态、重开登录页）也一样。"""
    c, admin, _owner = multi
    added = c.post("/api/admin/users", json={"username": "alice", "password": "Alice@123", "role": "user"}, headers=admin)
    assert added.status_code == 200, added.text
    alice = {"Authorization": "Bearer " + c.post("/api/auth/login", json={
        "username": "alice", "password": "Alice@123"}).json()["token"]}
    r = c.post("/api/login/start", json={"platform": "doubao"}, headers=admin)
    assert r.status_code == 200, r.text
    session_id = r.json()["session_id"]
    probes = (
        ("POST", "/api/login/start", {"platform": "doubao"}),
        ("GET", "/api/login/status", None),
        ("POST", "/api/login/complete", {"session_id": session_id, "cookies": []}),
        ("POST", "/api/login/open", {"session_id": session_id}),
        ("POST", "/api/login/cancel", {"session_id": session_id}),
    )
    for who, expected in (({}, 401), (alice, 403)):
        for method, path, body in probes:
            got = c.request(method, path, params={"session_id": session_id} if body is None else None,
                            json=body, headers=who)
            assert got.status_code == expected, (path, expected, got.status_code, got.text)
    # 一次都没被动过：会话还在等
    waiting = c.get("/api/login/status", params={"session_id": session_id}, headers=admin).json()
    assert waiting["status"] == PENDING and android.named("loginDone") == []
    # 管理员自己照常
    assert c.post("/api/login/open", json={"session_id": session_id}, headers=admin).json()["ok"] is True
    done = c.post("/api/login/complete", json={"session_id": session_id, "cookies": [
        {"name": "sessionid", "value": "sid", "url": DOUBAO}]}, headers=admin)
    assert done.json() == {"status": OK, "message": "登录成功"}


def test_host_login_in_multi_mode_is_written_under_the_admin_who_started_it(multi, android, monkeypatch):
    """落库多半发生在巡检线程和壳的报回线程里，都没有请求上下文：要按发起登录的管理员的 owner 写，
    不能落到 owner_id=0（那样除了管理员谁都看不到，清理时还会被当成无主数据）。"""
    c, admin, owner = multi
    qoder_via(monkeypatch, Fake({Q_POLL: [(200, {"token": "dt-owner", "user_id": "u1"})], Q_USER: [(500, "")]}))
    r = c.post("/api/login/start", json={"platform": "qoder", "options": {"edition": "intl"}}, headers=admin)
    assert r.status_code == 200, r.text
    session = manager.get(r.json()["session_id"])
    watch(session)                                            # 巡检线程：没有任何请求上下文
    try:
        assert wait_until(lambda: bool(android.named("loginDone")))
    finally:
        session.close()
    assert db.one("SELECT owner_id FROM accounts WHERE alias = 'u1'")["owner_id"] == owner

    # 壳的报回线程（bootstrap.login_report 就跑在这种线程上）
    second = c.post("/api/login/start", json={"platform": "doubao", "alias": "壳线程"}, headers=admin).json()["session_id"]
    verdicts = {}
    shell_thread = threading.Thread(target=lambda: verdicts.update(login_service.host_complete(
        second, DOUBAO, [{"name": "sessionid", "value": "sid-owner", "url": DOUBAO}])), daemon=True)
    shell_thread.start()
    shell_thread.join(timeout=15)
    assert verdicts == {"status": OK, "message": "登录成功"}
    assert [(row["alias"], row["owner_id"]) for row in db.all("SELECT alias, owner_id FROM accounts ORDER BY id")] == [
        ("u1", owner), ("壳线程", owner)]
    # 管理员在面板里照常读到整份结论（管理员读全部）
    final = c.get("/api/login/status", params={"session_id": second}, headers=admin).json()
    assert final["status"] == OK and final["account"]["alias"] == "壳线程" and final["probe"]["ok"] is True
    assert db.scalar("SELECT COUNT(*) FROM accounts WHERE owner_id = 0") == 0
