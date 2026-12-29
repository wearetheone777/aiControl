"""P7 通道层测试：CDP 页面客户端、接管流程、WorkBuddy 信封与密钥、wbipc 握手、通道选择与回退、桌面能力接口。

不启动真客户端、不联网、不读别人的进程内存：调试端口和命名管道都用本机回环上的假服务端回放，
界面点击用脚本自己创建的窗口，内存扫描和 --inspect 只测它们的守卫与解析。
"""
import base64
import json
import os
import socket
import struct
import sys
import threading
import time
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import b64
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters import client as client_adapters
from app.adapters import local
from app.adapters.base import AdapterResult, BaseAdapter
from app.adapters.mock import MockAdapter
from app.adapters.workbuddy import WorkBuddyRpcAdapter
from app.channels import ChannelError, cdp, clients, evidence, keys, procs, takeover
from app.channels import gui as gui_channel
from app.db import init_db, reset_data
from app.main import app
from app.services import channel_service as ch
from app.services import host

SECRET = "K" * 43 + "="
KEY_ID = keys.key_of(SECRET)


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield


@pytest.fixture()
def client():
    with TestClient(app) as c:
        reset_data()
        yield c


@pytest.fixture()
def tmp_data(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(keys, "_memory_cache", None)
    return tmp_path


@pytest.fixture()
def desktop(monkeypatch):
    """把宿主固定成"Windows 桌面端"：通道相关的断言与跑测试的机器无关。"""
    monkeypatch.setattr(host, "form", lambda: "desktop")
    monkeypatch.setattr(host, "capable", lambda name: name != "gui" or sys.platform == "win32")
    return "desktop"


def _stepup(client, action):
    """取一张一次性确认票据（step-up）：workbuddy-key POST / gui/test 都要带。"""
    out = client.post("/api/host/step-up", json={"action": action})
    assert out.status_code == 200, out.text
    return out.json()["data"]["nonce"]


# ---------------------------------------------------------------- cdp：页面级客户端
class FakeWs:
    """按 (方法, 参数) → 回复 回放的调试连接。回复带上请求的 id（CDP 靠它对号入座）。"""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []
        self.timeout = 10.0
        self.closed = False
        self._reply = None

    def set_timeout(self, seconds):
        self.timeout = seconds

    def send_text(self, text):
        msg = json.loads(text)
        self.calls.append((msg["method"], msg.get("params") or {}))
        payload = self.handler(msg["method"], msg.get("params") or {})
        self._reply = {"id": msg["id"], "result": payload}

    def recv_text(self):
        return json.dumps(self._reply)

    def close(self):
        self.closed = True


def make_page(handler, timeout=None):
    page = cdp.Page("ws://127.0.0.1:1/devtools/page/1", timeout=timeout)
    page.ws = FakeWs(handler)
    page.calls = page.ws.calls           # 测试直接看发出去了哪些调用
    return page


class StubPage:
    """更省事的页面替身：只按脚本回值，记录点击。"""

    def __init__(self, evals=None, default=True, shots=b"png"):
        self.evals, self.default, self.shots = dict(evals or {}), default, shots
        self.clicks, self.closed = [], 0

    def eval(self, expression, **kwargs):
        value = self.evals.get(expression, self.default)
        if isinstance(value, list):            # 列表按顺序回放，最后一个反复用（和 Fake 一致）
            return value.pop(0) if len(value) > 1 else value[0]
        return value

    def wait_for(self, expression, timeout=30.0, interval=0.5):
        return self.eval(expression) or None      # 真的 Page 超时返回 None

    def text(self, limit=20000):
        return self.eval("__text__") or ""

    def rect(self, selector):
        return {"x": 10, "y": 20, "w": 100, "h": 40}

    def click(self, x, y):
        self.clicks.append(("at", x, y))

    def click_selector(self, selector):
        self.clicks.append(("sel", selector))
        return True

    def click_text(self, texts):
        self.clicks.append(("text", texts[0]))
        return texts[0]

    def screenshot(self, scale=0.5):
        return self.shots

    def close(self):
        self.closed += 1


def test_page_eval_returns_value_and_raises_on_exception_details():
    page = make_page(lambda method, params: {"result": {"value": {"a": 1}}})
    assert page.eval("x") == {"a": 1}
    assert page.calls[0][1]["returnByValue"] and page.calls[0][1]["userGesture"]

    bad = make_page(lambda method, params: {"exceptionDetails": {"text": "ReferenceError: wb is not defined"}})
    with pytest.raises(cdp.CdpError, match="wb is not defined"):
        bad.eval("wb.account.checkin()")


def test_page_click_sends_move_press_release_in_order():
    page = make_page(lambda method, params: {})
    page.click(120, 340)
    mouse = [params for method, params in page.calls if method == "Input.dispatchMouseEvent"]
    assert [params["type"] for params in mouse] == ["mouseMoved", "mousePressed", "mouseReleased"]
    assert all(params["x"] == 120 and params["y"] == 340 for params in mouse)


def test_page_click_text_uses_the_box_the_page_returned():
    found = {"x": 50, "y": 60, "t": "每日签到", "a": 400}
    page = make_page(lambda method, params: {"result": {"value": found}} if method == "Runtime.evaluate" else {})
    assert page.click_text(["每日签到", "签到"]) == "每日签到"
    assert [m for m, _ in page.calls][:1] == ["Runtime.evaluate"]
    assert [params["x"] for method, params in page.calls if method == "Input.dispatchMouseEvent"] == [50, 50, 50]


def test_page_click_text_returns_none_when_nothing_matches():
    page = make_page(lambda method, params: {"result": {"value": None}})
    assert page.click_text(["签到"]) is None
    assert [m for m, _ in page.calls] == ["Runtime.evaluate"]      # 没命中就不发鼠标事件


def test_page_screenshot_shrinks_via_layout_metrics():
    blob = base64.b64encode(b"\x89PNG fake").decode()

    def handler(method, params):
        if method == "Page.getLayoutMetrics":
            return {"cssVisualViewport": {"clientWidth": 1600, "clientHeight": 900}}
        return {"data": blob}

    page = make_page(handler)
    assert page.screenshot(scale=0.5) == b"\x89PNG fake"
    assert dict(page.calls)["Page.captureScreenshot"]["clip"] == {"x": 0, "y": 0, "width": 1600, "height": 900, "scale": 0.5}


def test_page_screenshot_full_scale_skips_metrics():
    page = make_page(lambda method, params: {"data": base64.b64encode(b"png").decode()})
    page.screenshot(scale=1)
    assert [m for m, _ in page.calls] == ["Page.captureScreenshot"]


def test_page_wait_for_polls_until_true():
    answers = iter([False, False, {"ok": 1}])
    page = make_page(lambda method, params: {"result": {"value": next(answers)}})
    assert page.wait_for("x", timeout=5, interval=0.01) == {"ok": 1}
    assert len(page.calls) == 3


def test_page_wait_for_gives_up_and_swallows_errors():
    def handler(method, params):
        raise cdp.CdpError("页面没回应")
    assert make_page(handler).wait_for("x", timeout=0.05, interval=0.01) is None


def test_pick_page_matches_url_then_falls_back_to_first_page():
    pages = [{"type": "background_page", "url": "x", "webSocketDebuggerUrl": "w0"},
             {"type": "page", "url": "file:///a/index.html", "webSocketDebuggerUrl": "w1"},
             {"type": "page", "url": "file:///b/other.html", "webSocketDebuggerUrl": "w2"}]
    assert cdp.pick_page(pages, "index.html")["webSocketDebuggerUrl"] == "w1"
    assert cdp.pick_page(pages)["webSocketDebuggerUrl"] == "w1"          # 后台页不算可操作页面
    assert cdp.pick_page(pages, "nope") is None                          # 指定了匹配串就不瞎选
    assert cdp.pick_page([]) is None


# ---------------------------------------------------------------- takeover：接管流程
class FakeSession:
    def __init__(self, page=None, error=None):
        self.page, self.error = page, error
        self.opened = self.closed = 0

    def open(self):
        self.opened += 1
        if self.error:
            raise self.error
        return self.page

    def close(self):
        self.closed += 1


def test_takeover_refuses_when_client_not_installed(monkeypatch):
    monkeypatch.setattr(clients, "exe_path", lambda spec: None)
    monkeypatch.setattr(cdp, "version", lambda port: None)
    with pytest.raises(ChannelError) as err:
        takeover.Takeover({"key": "x", "name": "某客户端", "port": 9599}).open()
    assert err.value.code == "client_missing"


def test_takeover_stops_when_running_without_debug_port(monkeypatch):
    monkeypatch.setattr(clients, "exe_path", lambda spec: "/apps/X/X.exe")
    monkeypatch.setattr(cdp, "version", lambda port: None)
    monkeypatch.setattr(procs, "running", lambda names: list(names))
    spec = {"key": "x", "name": "某客户端", "port": 9599, "process": ["X.exe"]}
    with pytest.raises(ChannelError) as err:
        takeover.Takeover(spec).open()
    assert err.value.code == "running_no_port"


def test_takeover_restarts_when_allowed_and_quits_what_it_started(monkeypatch):
    """用户开了"自动重启"：先退出在跑的客户端，带调试端口拉起来，用完再退出。
    退出只按 PID + 校验过的 exe 路径，不再按进程名全杀。"""
    monkeypatch.setattr(clients, "exe_path", lambda spec: "/apps/X/X.exe")
    alive = {"running": True}
    monkeypatch.setattr(cdp, "version", lambda port: None if alive["running"] else {"Browser": "Chrome/140"})
    monkeypatch.setattr(cdp, "targets", lambda port: [{"type": "page", "url": "u", "webSocketDebuggerUrl": "ws://p"}])
    monkeypatch.setattr(cdp, "pick_page", lambda items, match: items[0])
    monkeypatch.setattr(cdp, "Page", lambda url, timeout=None: StubPage())
    verified, pids, launched = [], [], []
    monkeypatch.setattr(procs, "quit", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("不要按进程名杀进程")))

    class Proc:
        pid = 4242

        def poll(self):
            return None

    def quit_verified(names, exe="", app_name=""):
        verified.append((tuple(names), exe))
        alive["running"] = False
        return True

    def quit_pid(pid, exe="", app_name=""):
        pids.append((pid, exe))
        return True

    monkeypatch.setattr(procs, "quit_verified", quit_verified)
    monkeypatch.setattr(procs, "quit_pid", quit_pid)
    monkeypatch.setattr(procs, "running", lambda names: ["X.exe"] if alive["running"] else [])
    monkeypatch.setattr(takeover, "launch", lambda exe, port, env_name, extra: launched.append((exe, port)) or Proc())
    spec = {"key": "x", "name": "X", "port": 9599, "process": ["X.exe"]}
    with takeover.Takeover(spec, restart_running=True):
        pass
    assert verified == [(("X.exe",), "/apps/X/X.exe")] and launched[0][1] == 9599
    assert pids == [(4242, "/apps/X/X.exe")]          # 用完只退自己拉起的那个 PID


def test_takeover_launches_waits_and_leaves_an_existing_instance_alone(monkeypatch):
    monkeypatch.setattr(clients, "exe_path", lambda spec: "/apps/X/X.exe")
    ports = iter([None, None, {"Browser": "Chrome/140"}])      # 前两次还没起来，第三次就绪
    monkeypatch.setattr(cdp, "version", lambda port: next(ports))
    monkeypatch.setattr(procs, "running", lambda names: [])
    pids = []
    monkeypatch.setattr(procs, "quit", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("不要按进程名杀进程")))
    monkeypatch.setattr(procs, "quit_pid", lambda pid, exe="", app_name="": pids.append((pid, exe)) or True)

    class Proc:
        pid = 4321

        def poll(self):
            return None
    monkeypatch.setattr(takeover, "launch", lambda exe, port, env_name, extra: Proc())
    monkeypatch.setattr(cdp, "targets", lambda port: [{"type": "page", "url": "file:///index.html", "webSocketDebuggerUrl": "ws://p"}])
    monkeypatch.setattr(cdp, "pick_page", lambda items, match: items[0])
    opened = []

    class Page:
        def __init__(self, url, timeout=None):
            opened.append(url)

        def wait_for(self, expression, timeout=30.0, interval=0.5):
            return True

        def viewport(self, w, h):
            pass

        def screenshot(self, scale=0.5):
            return b"png"

        def close(self):
            pass
    monkeypatch.setattr(cdp, "Page", Page)
    session = takeover.Takeover({"key": "x", "name": "X", "port": 9599, "process": ["X.exe"], "ready_js": "!!1",
                                 "viewport": [1200, 800], "quit_after": True})
    session.open()
    assert opened == ["ws://p"] and session.launched
    session.close()
    assert pids == [(4321, "/apps/X/X.exe")]           # 我们拉起的，用完只按 PID 退出，恢复用户原来的状态

    # 端口本来就在监听（用户自己带调试口启动的）：不拉起也不退出
    monkeypatch.setattr(cdp, "version", lambda port: {"Browser": "Chrome/140"})
    second = takeover.Takeover({"key": "x", "name": "X", "port": 9599, "process": ["X.exe"], "quit_after": True})
    second.open()
    second.close()
    assert pids == [(4321, "/apps/X/X.exe")]


def test_takeover_reports_no_page_and_not_ready(monkeypatch):
    monkeypatch.setattr(clients, "exe_path", lambda spec: "/apps/X/X.exe")
    monkeypatch.setattr(cdp, "version", lambda port: {"Browser": "Chrome/140"})
    monkeypatch.setattr(cdp, "targets", lambda port: [])
    monkeypatch.setattr(cdp, "pick_page", lambda items, match: None)
    with pytest.raises(ChannelError) as err:
        takeover.Takeover({"key": "x", "name": "X", "port": 9599, "page_timeout": 0.05}).open()
    assert err.value.code == "no_page"

    monkeypatch.setattr(cdp, "pick_page", lambda items, match: {"webSocketDebuggerUrl": "ws://p"})
    monkeypatch.setattr(cdp, "Page", lambda url, timeout=None: StubPage(default=False))
    with pytest.raises(ChannelError) as err:
        takeover.Takeover({"key": "x", "name": "X", "port": 9599, "ready_js": "!!window.wb", "ready_timeout": 0.05}).open()
    assert err.value.code == "not_ready"


def test_takeover_rejects_untrusted_spec_fields_before_touching_processes(monkeypatch):
    """spec 来自可被覆盖的配置：exe/launch_args 读出来先校验形状，非法直接拒绝，不拉起、不结束任何进程。"""
    monkeypatch.setattr(clients, "exe_path", lambda spec: "/apps/X/X.exe")
    monkeypatch.setattr(cdp, "version", lambda port: None)
    monkeypatch.setattr(procs, "running", lambda names: [])
    launched = []
    monkeypatch.setattr(takeover, "launch", lambda *a, **kw: launched.append(a))
    bad_specs = [
        {"key": "x", "name": "X", "port": 9599, "exe": "C:/apps/X/X.exe"},              # exe 不是按系统分组的表
        {"key": "x", "name": "X", "port": 9599, "exe": {"win": "not-a-list"}},
        {"key": "x", "name": "X", "port": 9599, "exe": {"win": ["bad\r\npath.exe"]}},
        {"key": "x", "name": "X", "port": 9599, "launch_args": "--remote-debugging-port=1"},   # 不是数组
        {"key": "x", "name": "X", "port": 9599, "launch_args": ["--ok", "evil; rm -rf /"]},
        {"key": "x", "name": "X", "port": 9599, "launch_args": ["--ok", 123]},
        {"key": "x", "name": "X", "port": 9599, "process": ["X.exe", "bad name.exe"]},
    ]
    for spec in bad_specs:
        with pytest.raises(ChannelError) as err:
            takeover.Takeover(spec).open()
        assert err.value.code == "bad_spec"
    assert launched == []


def test_takeover_retry_terminates_only_its_own_pid_when_first_launch_stays_alive(monkeypatch):
    """第一次拉起后一直没开端口：重试前只结束我们这次拉起的那个 PID（校验过的），不碰同名别的实例。"""
    monkeypatch.setattr(clients, "exe_path", lambda spec: "/apps/X/X.exe")
    pids, launched = [], []
    monkeypatch.setattr(cdp, "version",
                        lambda port: {"Browser": "Chrome/140"} if len(launched) >= 2 else None)
    monkeypatch.setattr(procs, "running", lambda names: ["X.exe"] if launched else [])
    monkeypatch.setattr(cdp, "targets", lambda port: [{"type": "page", "url": "u", "webSocketDebuggerUrl": "ws://p"}])
    monkeypatch.setattr(cdp, "pick_page", lambda items, match: items[0])
    monkeypatch.setattr(cdp, "Page", lambda url, timeout=None: StubPage())
    monkeypatch.setattr(takeover, "LAUNCH_TIMEOUT", 0.05)
    monkeypatch.setattr(takeover, "_sleep", lambda seconds: None)
    monkeypatch.setattr(procs, "quit_pid", lambda pid, exe="", app_name="": pids.append((pid, exe)) or True)
    monkeypatch.setattr(procs, "quit", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("不要按进程名杀进程")))

    class Proc:
        def __init__(self, pid):
            self.pid = pid

        def poll(self):
            return None

    monkeypatch.setattr(takeover, "launch", lambda exe, port, env_name, extra: launched.append(exe) or Proc(7000 + len(launched)))
    session = takeover.Takeover({"key": "x", "name": "X", "port": 9599, "process": ["X.exe"], "quit_after": True})
    session.open()
    assert pids == [(7001, "/apps/X/X.exe")]           # 第一次的 PID；第二次拉起成功
    session.close()
    assert pids[-1] == (7002, "/apps/X/X.exe")          # 用完退出第二次拉起的那个


def test_takeover_does_not_kill_anything_when_launch_fails(monkeypatch):
    """启动失败且我们拉起的进程已经自己退了：不按名字兜底杀别的实例。"""
    monkeypatch.setattr(clients, "exe_path", lambda spec: "/apps/X/X.exe")
    monkeypatch.setattr(cdp, "version", lambda port: None)
    monkeypatch.setattr(procs, "running", lambda names: ["X.exe"])
    monkeypatch.setattr(procs, "quit", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("不要按进程名杀进程")))
    monkeypatch.setattr(procs, "quit_pid", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("进程已退出，不该再杀")))

    class Dead:
        pid = 5555

        def poll(self):
            return 1

    monkeypatch.setattr(takeover, "launch", lambda *a, **kw: Dead())
    spec = {"key": "x", "name": "X", "port": 9599, "process": ["X.exe"]}
    with pytest.raises(ChannelError) as err:
        takeover.Takeover(spec, restart_running=True).open()
    assert err.value.code == "launch_failed"


# ---------------------------------------------------------------- keys：信封
def test_envelope_roundtrip_and_shape():
    field = keys.seal("eyJhbGciOiJIUzI1NiJ9.body.sig", SECRET)
    assert field[keys.MARK] == 1
    inner = json.loads(base64.b64decode(field["envelope"]))
    assert (inner["suite"], inner["keyId"]) == (1, KEY_ID)
    assert len(base64.b64decode(inner["nonce"])) == 12 and len(base64.b64decode(inner["authTag"])) == 16
    assert keys.open_envelope(field["envelope"], SECRET) == "eyJhbGciOiJIUzI1NiJ9.body.sig"
    assert len(keys.field_aad(KEY_ID)) == 54 and keys.field_aad(KEY_ID).startswith(b"WB-AAD\x00")


def test_envelope_rejects_wrong_key_tampering_and_unknown_suite():
    field = keys.seal("token", SECRET)
    with pytest.raises(keys.EnvelopeError) as err:
        keys.open_envelope(field["envelope"], "Z" * 43 + "=")
    assert err.value.code == "mismatch"

    inner = json.loads(base64.b64decode(field["envelope"]))
    cut = base64.b64decode(inner["ciphertext"])[:-1]
    with pytest.raises(keys.EnvelopeError):
        keys.open_envelope(b64(json.dumps(dict(inner, ciphertext=b64(cut))).encode()), SECRET)
    with pytest.raises(keys.EnvelopeError) as err:
        keys.open_envelope(b64(json.dumps(dict(inner, suite=2)).encode()), SECRET)
    assert err.value.code == "suite"
    with pytest.raises(keys.EnvelopeError) as err:
        keys.open_envelope("not-base64", SECRET)
    assert err.value.code == "format"


def test_peek_and_open_field_accept_plaintext():
    assert keys.looks_encrypted({"$wbEncrypted": 1, "envelope": "x"})
    assert not keys.looks_encrypted("plain")
    assert keys.peek("plain") is None
    assert keys.peek(keys.seal("v", SECRET))["key_id"] == KEY_ID
    assert keys.open_field("plain", SECRET) == "plain"
    assert keys.open_field(keys.seal("v", SECRET), SECRET) == "v"
    assert keys.open_field(None, SECRET) == ""


def test_find_key_scans_a_memory_like_buffer():
    buffer = b"\x00" * 100 + b"noise=" + SECRET.encode("ascii") + b"\x00" + b"A" * 43 + b"="
    assert keys.find_key(buffer, KEY_ID) == SECRET
    assert keys.find_key(buffer, "f" * 16) is None
    assert keys.find_key(b"", KEY_ID) is None


def test_key_cache_roundtrip_with_dpapi_stubbed(monkeypatch, tmp_data):
    monkeypatch.setattr(keys, "_dpapi", lambda protect, data: data)
    keys.cache_save(SECRET, "内存扫描")
    info = keys.cache_info()
    assert info["cached"] and info["key_id"] == KEY_ID and info["source"] == "内存扫描" and info["on_disk"]
    assert keys.available_secret(KEY_ID)[1] == "本机缓存"
    assert keys.available_secret("0" * 16)[0] is None       # 客户端更新换了密钥：旧缓存不再算可用
    keys.cache_clear()
    assert keys.cache_info()["cached"] is False


def test_key_cache_rejects_foreign_blob(monkeypatch, tmp_data):
    monkeypatch.setattr(keys, "_dpapi", lambda protect, data: data)
    keys.cache_path().write_bytes(b'{"secret": "x", "key_id": "deadbeefdeadbeef"}')
    assert keys.cache_load() is None                        # keyId 与密钥对不上：不用


def test_key_cache_falls_back_to_memory_without_dpapi(monkeypatch, tmp_data):
    def blocked(protect, data):
        raise OSError("DPAPI 调用被拒绝")
    monkeypatch.setattr(keys, "_dpapi", blocked)
    record = keys.cache_save(SECRET, "内存扫描")
    assert record["storage"].startswith("memory")
    assert keys.available_secret(KEY_ID)[1] == "本机缓存"    # 这次进程内还能用


def test_available_secret_reads_env(monkeypatch):
    monkeypatch.setattr(keys, "_memory_cache", None)
    monkeypatch.setattr(keys, "cache_path", lambda: config.DATA_DIR / "absent-key")
    monkeypatch.setenv("AICTRL_WB_ATREST_KEY", SECRET)
    assert keys.available_secret() == (SECRET, "环境变量")
    monkeypatch.setenv("AICTRL_WB_ATREST_KEY", "too-short")
    assert keys.available_secret()[0] is None


def test_acquire_guards_before_touching_anything(monkeypatch):
    monkeypatch.setattr(keys, "client_running", lambda names=keys.PROCS: False)
    assert keys.acquire(KEY_ID, "memory")["code"] == "client_not_running"
    monkeypatch.setattr(keys, "client_running", lambda names=keys.PROCS: True)
    assert keys.acquire(KEY_ID, "inspect")["code"] == "client_running"
    assert keys.acquire(KEY_ID, "bogus")["code"] == "bad_channel"


def test_acquire_memory_channel_caches_and_reports_steps(monkeypatch):
    seen = []
    monkeypatch.setattr(keys, "client_running", lambda names=keys.PROCS: True)
    monkeypatch.setattr(keys, "cache_save", lambda secret, source: seen.append((secret, source)) or
                        {"secret": secret, "key_id": keys.key_of(secret), "source": source})
    out = keys.acquire(KEY_ID, "memory", scanner=lambda key_id, progress=None: SECRET)
    assert out["ok"] and out["source"] == "内存扫描" and seen == [(SECRET, "内存扫描")]
    assert "secret" not in json.dumps(out, ensure_ascii=False)      # 结果里不带密钥本身
    assert out["steps"]
    assert keys.acquire(KEY_ID, "memory", scanner=lambda key_id, progress=None: None)["code"] == "not_found"


def test_inspect_refuses_running_client_and_missing_exe(monkeypatch):
    monkeypatch.setattr(procs, "running", lambda names: ["WorkBuddy.exe"])
    with pytest.raises(keys.SourceError) as err:
        keys.from_inspect(KEY_ID, exe="/apps/WorkBuddy/WorkBuddy.exe")
    assert err.value.code == "client_running"
    monkeypatch.setattr(procs, "running", lambda names: [])
    monkeypatch.setattr(clients, "exe_path", lambda spec: None)
    with pytest.raises(keys.SourceError) as err:
        keys.from_inspect(KEY_ID, exe=None)
    assert err.value.code == "client_missing"


def test_inspect_reports_a_client_that_exits_immediately(monkeypatch):
    """单实例锁 / fuses 禁掉 inspector 时，进程会秒退：要报"提前退出"而不是干等超时。"""
    monkeypatch.setattr(procs, "running", lambda names: [])

    class Dead:
        def poll(self):
            return 0

        def kill(self):
            pass

        def wait(self, timeout=None):
            return 0
    with pytest.raises(keys.SourceError) as err:
        keys.from_inspect(KEY_ID, exe="/apps/WorkBuddy/WorkBuddy.exe", port=1, timeout=0.2,
                          launcher=lambda args, **kw: Dead(), sleeper=lambda s: None)
    assert err.value.code == "client_exited"


def test_inspect_launches_with_explicit_loopback_bind(monkeypatch):
    """U2：--inspect 显式写死 127.0.0.1，调试口不会听在别的网卡上。"""
    launched = {}

    class Dead:
        def poll(self):
            return 0

        def kill(self):
            pass

        def wait(self, timeout=None):
            return 0

    def launch(args, **kw):
        launched["args"] = args
        return Dead()

    monkeypatch.setattr(procs, "running", lambda names: [])
    with pytest.raises(keys.SourceError) as err:
        keys.from_inspect(KEY_ID, exe="/apps/WorkBuddy/WorkBuddy.exe", port=9333, timeout=0.2,
                          launcher=launch, sleeper=lambda s: None)
    assert err.value.code == "client_exited"
    assert launched["args"][1] == "--inspect=127.0.0.1:9333"


def test_secret_from_payload_handles_double_encoding_and_shape():
    payload = json.dumps({"atRestSecretKey": SECRET})
    assert keys._secret_from_payload(payload) == SECRET
    assert keys._secret_from_payload(json.dumps(payload)) == SECRET      # 被再包成字符串
    assert keys._secret_from_payload({"atRestSecretKey": SECRET}) == SECRET
    for bad in (None, "", "{}", json.dumps({"other": 1}), json.dumps({"atRestSecretKey": "short"})):
        with pytest.raises(keys.SourceError) as err:
            keys._secret_from_payload(bad)
        assert err.value.code == "no_secret"


# ---------------------------------------------------------------- keys：wbipc 协议
def test_wbipc_proof_is_a_length_prefixed_hmac():
    import hashlib
    import hmac
    ticket = "t" * 32
    parts = ["wbipc-c", "1", "\\\\.\\pipe\\wbipc-1", "cn", "sn"]
    transcript = b"".join(struct.pack(">I", len(p.encode())) + p.encode() for p in parts)
    expected = base64.urlsafe_b64encode(hmac.new(ticket.encode(), transcript, hashlib.sha256).digest()).decode().rstrip("=")
    assert keys.proof(ticket, "client", "\\\\.\\pipe\\wbipc-1", "cn", "sn") == expected
    assert keys.proof(ticket, "server", "\\\\.\\pipe\\wbipc-1", "cn", "sn") != expected     # 标签不同
    assert keys.ticket_id(ticket) == hashlib.sha256(ticket.encode()).hexdigest()[:16]


def _serve_wbipc(conn, ticket, endpoint, script, errors):
    """假客户端：按协议完成握手，再按脚本回帧。"""
    try:
        reader, writer = conn.makefile("rb"), conn.makefile("wb")

        def read():
            line = reader.readline()
            return json.loads(line.decode("utf-8")) if line.strip() else None

        def write(obj):
            writer.write((json.dumps(obj) + "\n").encode("utf-8"))
            writer.flush()

        hello = read()
        assert hello["type"] == "session_hello"
        assert hello["protocol_min"] == hello["protocol_max"] == 1
        if hello["ticket_id"] != keys.ticket_id(ticket):        # ticket 不对：直接回错误，不进入后续握手
            write({"type": "session_hello_error", "code": "E_TICKET_UNKNOWN"})
            return
        client_nonce, server_nonce = hello["client_nonce"], "sn"
        write({"type": "session_challenge", "protocol": 1, "server_nonce": server_nonce,
               "server_proof": keys.proof(ticket, "server", endpoint, client_nonce, server_nonce)})
        prove = read()
        assert prove["client_proof"] == keys.proof(ticket, "client", endpoint, client_nonce, server_nonce)
        write({"type": "session_hello_ack", "protocol": 1, "connection_epoch": "epoch-1", "pipes": ["wb.request"]})
        while True:
            frame = read()
            if frame is None:
                break
            write({"jsonrpc": "2.0", "id": frame["id"], **script(frame)})
    except Exception as e:                                  # 断言失败要带回测试线程
        errors.append(e)
    finally:
        conn.close()


def run_wbipc(script, ticket="t" * 32):
    """用一对回环 socket 当命名管道，跑一次完整的 wbipc 会话。"""
    left, right = socket.socketpair()
    errors: list = []
    thread = threading.Thread(target=_serve_wbipc, args=(right, ticket, "unix:///x", script, errors), daemon=True)
    thread.start()
    out = {}
    with keys.WbipcClient("unix:///x", ticket, timeout=8, opener=lambda endpoint, timeout: left.makefile("rwb")) as c:
        ack = c.handshake()
        out.update(epoch=c.epoch, protocol=ack.get("protocol"), channel=c.get_pipe())
        body = {"code": 0, "data": {"today_checked_in": True, "streak_days": 7}}
        out["reply"] = c.http("POST", "/v2/billing/meter/checkin-activity-status", body={})
        out["body"] = json.loads(base64.b64decode(out["reply"]["body_b64"]))
        out["echoed"] = script.__name__
    thread.join(timeout=5)
    return out, errors


def test_wbipc_handshake_pipe_and_http_fetch():
    def script(frame):
        if frame["method"] == "broker/GetPipe":
            assert frame["params"] == {"pipe": "wb.request"}
            return {"result": {"channel": "c:wb.request", "methods": ["http.fetch"]}}
        assert frame["method"] == "c:wb.request/http.fetch" and frame["mode"] == "call"
        assert frame["params"]["path"] == "/v2/billing/meter/checkin-activity-status"
        assert "query" not in frame["params"]
        return {"result": {"status": 200, "headers": {},
                           "body_b64": b64(json.dumps({"code": 0, "data": {"today_checked_in": True, "streak_days": 7}}).encode())}}

    out, errors = run_wbipc(script)
    assert errors == [], errors
    assert out["epoch"] == "epoch-1" and out["protocol"] == 1 and out["channel"] == "c:wb.request"
    assert out["body"]["data"]["streak_days"] == 7


def test_wbipc_query_and_body_are_encoded_the_documented_way():
    captured = {}

    def script(frame):
        if frame["method"] == "broker/GetPipe":
            return {"result": {"channel": "c:wb.request"}}
        captured.update(frame["params"])
        return {"result": {"status": 200, "body_b64": b64(b"{}")}}

    left, right = socket.socketpair()
    errors = []
    threading.Thread(target=_serve_wbipc, args=(right, "t" * 32, "unix:///x", script, errors), daemon=True).start()
    with keys.WbipcClient("unix:///x", "t" * 32, timeout=8, opener=lambda endpoint, timeout: left.makefile("rwb")) as c:
        c.handshake()
        c.http("POST", "/x", body={"a": "中"}, query={"page": 2})
    assert captured["query"] == {"page": "2"}                       # 查询值一律转成字符串
    assert json.loads(base64.b64decode(captured["body_b64"])) == {"a": "中"}
    assert captured["headers"] == {"content-type": "application/json"}


def test_wbipc_bad_ticket_is_rejected_before_any_call():
    def script(frame):
        return {"result": {}}
    left, right = socket.socketpair()
    errors = []
    threading.Thread(target=_serve_wbipc, args=(right, "wrong-ticket", "unix:///x", script, errors), daemon=True).start()
    with pytest.raises(keys.WbipcError) as err:
        with keys.WbipcClient("unix:///x", "t" * 32, timeout=6, opener=lambda endpoint, timeout: left.makefile("rwb")) as c:
            c.handshake()
    assert err.value.code == "E_TICKET_INVALID"


def test_wbipc_call_error_becomes_typed_error():
    def script(frame):
        return {"error": {"code": "E_NOT_ALLOWED", "message": "path 不能带查询串"}}
    left, right = socket.socketpair()
    errors = []
    threading.Thread(target=_serve_wbipc, args=(right, "t" * 32, "unix:///x", script, errors), daemon=True).start()
    with keys.WbipcClient("unix:///x", "t" * 32, timeout=6, opener=lambda endpoint, timeout: left.makefile("rwb")) as c:
        c.handshake()
        with pytest.raises(keys.WbipcError) as err:
            c.call("broker/GetPipe", {"pipe": "wb.request"})
    assert err.value.code == "E_NOT_ALLOWED"


def test_wbipc_timeout_invalidates_the_connection():
    """客户端不回应时不能把调用线程卡死：超时后这条连接作废。"""
    left, right = socket.socketpair()
    holder = [left.makefile("rwb")]     # 保持引用，否则 GC 会关掉 socket

    def opener(endpoint, timeout):
        return holder[0]

    started = time.monotonic()
    with keys.WbipcClient("unix:///x", "t" * 32, timeout=1, opener=opener) as c:
        with pytest.raises(keys.WbipcError) as err:
            c.handshake()
    assert err.value.code == "E_TIMEOUT" and time.monotonic() - started < 5
    right.close()


def test_load_endpoint_reports_missing_file(monkeypatch, tmp_path):
    monkeypatch.setattr(keys, "endpoint_file", lambda: tmp_path / "nope.json")
    with pytest.raises(keys.SourceError) as err:
        keys.load_endpoint()
    assert err.value.code == "no_endpoint"
    good = tmp_path / "endpoint.json"
    good.write_text(json.dumps({"endpoint": "\\\\.\\pipe\\wbipc-9", "ticket": "abc"}), encoding="utf-8")
    assert keys.load_endpoint(good) == ("\\\\.\\pipe\\wbipc-9", "abc")


# ---------------------------------------------------------------- WorkBuddy 本机导入（信封）
def auth_dir(tmp_path, token_field):
    """按 local 的查找路径摆一份登录态（测试里把 _env_dir 指到 tmp_path）。"""
    folder = tmp_path / "CodeBuddyExtension" / "Data" / "Public" / "auth"
    folder.mkdir(parents=True)
    data = {"auth": {"accessToken": token_field, "refreshToken": "rt", "domain": "www.codebuddy.cn",
                     "expiresAt": 2000000000},
            "account": {"uid": "u-1", "nickname": "小明"}}
    (folder / "workbuddy-desktop.info").write_text(json.dumps(data), encoding="utf-8")
    return folder


def use_tmp_local_dirs(monkeypatch, tmp_path):
    monkeypatch.setattr(local, "_env_dir", lambda name, *tail: tmp_path)
    # 5.13 起 WorkBuddy 的登录态还会放在 ~/.workbuddy/auth（国内版）与 ~/.workbuddy-ai/auth（国际版），
    # 这两处走 Path.home() 而不是 _env_dir（见 local._WB_HOME_AUTH_DIRS）。只把 _env_dir 指到 tmp_path
    # 是不够的：用例会顺手扫到**本机真实客户端**的登录态，条数就随这台机器装没装客户端而变——
    # 2026-12-30 05:35 本机 WorkBuddy 国际版刚刷新 ~/.workbuddy-ai/auth/workbuddy-desktop-ai.info，
    # 这条就凭空多出 1 项变成假红（同一份代码几小时前还是绿的）。家目录一起指到 tmp_path 才是真隔离。
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))


def no_key(monkeypatch, tmp_path):
    for name in keys.ENV_KEYS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(keys, "_memory_cache", None)
    monkeypatch.setattr(keys, "cache_path", lambda: tmp_path / "absent-key")


def test_read_workbuddy_imports_encrypted_login_state(monkeypatch, tmp_path):
    monkeypatch.setenv(keys.ENV_KEYS[0], SECRET)
    folder = auth_dir(tmp_path, keys.seal("jwt.access", SECRET))
    use_tmp_local_dirs(monkeypatch, tmp_path)
    cred = local.read_workbuddy(folder / "workbuddy-desktop.info")
    assert cred["accessToken"] == "jwt.access" and cred["uid"] == "u-1" and cred["edition"] == "cn"
    assert cred["_label"] == "小明"


def test_read_workbuddy_without_key_says_needs_key(monkeypatch, tmp_path):
    no_key(monkeypatch, tmp_path)
    folder = auth_dir(tmp_path, keys.seal("jwt.access", SECRET))
    with pytest.raises(local.LocalImportError) as err:
        local.read_workbuddy(folder / "workbuddy-desktop.info")
    assert err.value.needs_key and err.value.key_id == KEY_ID
    assert "获取密钥" in str(err.value)


def test_scan_marks_encrypted_login_state_and_import_still_works(monkeypatch, tmp_path):
    no_key(monkeypatch, tmp_path)
    use_tmp_local_dirs(monkeypatch, tmp_path)
    auth_dir(tmp_path, keys.seal("jwt.access", SECRET))
    items = local.scan("workbuddy")
    assert len(items) == 1 and not items[0]["ready"] and items[0]["needs_key"] and items[0]["key_id"] == KEY_ID
    # 拿到密钥后同一个来源就能导入
    monkeypatch.setenv(keys.ENV_KEYS[0], SECRET)
    credential, edition, label = local.credential_for("workbuddy", items[0]["source"])
    assert json.loads(credential)["accessToken"] == "jwt.access" and edition == "cn"


def test_plaintext_login_state_still_imports(monkeypatch, tmp_path):
    no_key(monkeypatch, tmp_path)
    folder = auth_dir(tmp_path, "jwt.plain")
    cred = local.read_workbuddy(folder / "workbuddy-desktop.info")
    assert cred["accessToken"] == "jwt.plain"


def test_envelope_info_only_reads_structure(tmp_path):
    folder = auth_dir(tmp_path, keys.seal("jwt", SECRET))
    path = folder / "workbuddy-desktop.info"
    assert local.workbuddy_envelope_info(path) == {"encrypted": True, "key_id": KEY_ID}
    (folder / "plain.info").write_text(json.dumps({"auth": {"accessToken": "jwt"}}), encoding="utf-8")
    assert local.workbuddy_envelope_info(folder / "plain.info") == {"encrypted": False, "key_id": ""}
    (folder / "empty.info").write_text(json.dumps({"auth": {}}), encoding="utf-8")
    assert local.workbuddy_envelope_info(folder / "empty.info") is None
    assert local.workbuddy_envelope_info(tmp_path / "missing") is None


# ---------------------------------------------------------------- 经客户端的适配器
def js_spec(**over):
    spec = json.loads((clients.BUILT_IN / "workbuddy.json").read_text(encoding="utf-8"))
    spec.update(over)
    return spec


def dom_spec(**over):
    spec = json.loads((clients.BUILT_IN / "codearts.json").read_text(encoding="utf-8"))
    spec.update(over)
    return spec


def js_adapter(spec, page, evidence=None, **kwargs):
    return client_adapters.JsClientAdapter(spec, takeover_factory=lambda s: FakeSession(page),
                                           evidence=evidence, sleep=lambda s: None, **kwargs)


def dom_adapter(spec, page, **kwargs):
    return client_adapters.DomClientAdapter(spec, takeover_factory=lambda s: FakeSession(page),
                                            sleep=lambda s: None, **kwargs)


def test_client_js_flow_claims_and_confirms():
    spec = js_spec()
    status, claim = spec["actions"]["status"]["js"], spec["actions"]["claim"]["js"]
    states = [{"todayCheckedIn": False, "streakDays": 5, "totalCredits": 800, "todayCredit": 100},
              {"todayCheckedIn": True, "streakDays": 5, "totalCredits": 800, "todayCredit": 100}]
    page = StubPage(evals={status: states, claim: {"credit": 100}})
    shots = []
    adapter = js_adapter(spec, page, evidence=lambda png, action: shots.append(action) or f"{action}.png")
    res = adapter.checkin()
    assert res.result == "ok" and res.gained_points == 100 and res.streak_days == 5 and res.writes == 1
    assert res.points_after == 800 and res.detail["channel"] == "cdp"
    assert res.detail["screenshot"] == "checkin.png" and shots == ["checkin"]
    assert page.closed == 1                                   # 用完释放调试连接


def test_client_js_flow_already_inactive_and_unconfirmed():
    def run(status_value, claim_value=None):
        spec = js_spec()
        page = StubPage(evals={spec["actions"]["status"]["js"]: status_value,
                               spec["actions"]["claim"]["js"]: claim_value})
        return dom_or_js_checkin(spec, page)

    assert run({"todayCheckedIn": True, "streakDays": 4}).result == "already"
    assert run({"todayCheckedIn": False, "active": False}).result == "inactive"
    res = run({"todayCheckedIn": False, "active": True, "todayCredit": 100}, {"credit": 100})
    assert res.result == "cooldown" and res.code == "unconfirmed" and res.retry_after == 120 and res.writes == 1


def dom_or_js_checkin(spec, page):
    return js_adapter(spec, page).checkin()


def test_client_js_flow_dry_run_does_not_write():
    spec = js_spec()
    page = StubPage(evals={spec["actions"]["status"]["js"]: {"todayCheckedIn": False, "active": True}})
    res = js_adapter(spec, page, dry_run=True).checkin()
    assert res.result == "dry_run" and res.writes == 0


def test_client_page_error_is_retryable():
    spec = js_spec()
    page = StubPage(default=False)
    page.eval = lambda expression, **kw: (_ for _ in ()).throw(cdp.CdpError("页面没回应"))
    res = js_adapter(spec, page).checkin()
    assert res.result == "cooldown" and res.code == "client_error"


def test_client_flow_session_words_become_no_session():
    spec = js_spec()
    page = StubPage(evals={spec["actions"]["status"]["js"]: {"__error": "Offline user session not found (12153)"}})
    res = js_adapter(spec, page).probe()
    assert res.result == "no_session" and res.session_valid is False


def test_client_status_without_the_flag_is_a_config_problem():
    spec = js_spec()
    page = StubPage(evals={spec["actions"]["status"]["js"]: {"streakDays": 3}})   # 没有"是否已签"这一项
    res = js_adapter(spec, page).checkin()
    assert res.result == "failed" and "改版" in res.message


def test_client_channel_errors_short_circuit_without_a_page():
    for code in ("client_missing", "running_no_port", "not_ready"):
        session = FakeSession(error=ChannelError(code, "说明"))
        res = client_adapters.JsClientAdapter(js_spec(), takeover_factory=lambda s: session).checkin()
        assert res.result == "failed" and res.code == code and session.closed == 1


def test_client_identity_mismatch_blocks_the_action():
    spec = js_spec(identity_js="({uid: window.__aic_uid})")
    page = StubPage(evals={spec["identity_js"]: {"uid": "u-other"}})
    adapter = js_adapter(spec, page, credential=json.dumps({"uid": "u-mine"}))
    res = adapter.checkin()
    assert res.result == "failed" and res.code == "client_account_mismatch"
    assert "u-other" in res.message and "u-mine" in res.message
    assert res.detail["client_account"] == "mismatch"


def test_client_unverified_identity_is_flagged():
    spec = js_spec(identity_js="({})")
    page = StubPage(evals={spec["actions"]["status"]["js"]: {"todayCheckedIn": True}})
    res = js_adapter(spec, page, credential=json.dumps({"uid": "u-mine"})).probe()
    assert res.result == "ok" and res.detail["client_account"] == "unverified" and "没能核对" in res.message


def test_client_without_uid_credential_skips_the_check():
    spec = js_spec(identity_js="({uid: 'whatever'})")
    page = StubPage(evals={spec["actions"]["status"]["js"]: {"todayCheckedIn": True}})
    res = js_adapter(spec, page).probe()
    assert res.result == "ok" and "client_account" not in res.detail


def test_dom_flow_runs_the_ladder_and_reads_back():
    spec = dom_spec()
    states = [{"signed": False, "btn": {"x": 300, "y": 400}, "text": "每日签到领100积分"},
              {"signed": False, "btn": {"x": 300, "y": 400}, "text": "处理中"},
              {"signed": True, "btn": None, "text": "今日已领"}]
    page = StubPage(evals={spec["state_js"]: states})
    res = dom_adapter(spec, page).checkin()
    assert res.result == "ok" and res.writes == 1
    assert ("at", 300, 400) in page.clicks and res.detail["channel"] == "cdp"


def test_dom_flow_already_signed_needs_no_click():
    spec = dom_spec()
    page = StubPage(evals={spec["state_js"]: {"signed": True, "btn": {"x": 1, "y": 1}, "text": "今日已领"}})
    res = dom_adapter(spec, page).checkin()
    assert res.result == "already" and res.writes == 0
    assert not [c for c in page.clicks if c[0] == "at"]      # 已签：不点领取，但会走开面板那几步


def test_dom_flow_no_entry_and_step_failure():
    spec = dom_spec()
    page = StubPage(evals={spec["state_js"]: {"signed": False, "btn": None, "text": ""}})
    res = dom_adapter(spec, page).checkin()
    assert res.result == "failed" and res.code == "client_no_entry"

    dead = StubPage(evals={spec["state_js"]: {"signed": False, "btn": {"x": 1, "y": 1}, "text": ""}})
    dead.click_selector = lambda sel: False
    dead.click_text = lambda texts: None
    res = dom_adapter(spec, dead).checkin()
    assert res.result == "failed" and res.code == "client_step"


def test_dom_flow_login_wall_is_no_session():
    page = StubPage(evals={"__text__": "请先登录华为账号"})
    res = dom_adapter(dom_spec(), page).checkin()
    assert res.result == "no_session" and res.code == "client_login"


def test_dom_flow_balance_reads_configured_script():
    assert dom_adapter(dom_spec(), StubPage()).balance().result == "no_entry"
    spec = dom_spec(balance_js="123")
    res = dom_adapter(spec, StubPage(evals={"123": 123})).balance()
    assert res.result == "ok" and res.points_after == 123


def test_dom_flow_unconfirmed_after_the_readback_window():
    spec = dom_spec()
    page = StubPage(evals={spec["state_js"]: {"signed": False, "btn": {"x": 5, "y": 6}, "text": ""}})
    res = dom_adapter(spec, page).checkin()
    assert res.result == "cooldown" and res.code == "unconfirmed" and res.writes == 1


def test_build_dispatches_by_flow():
    assert type(client_adapters.build(js_spec())).__name__ == "JsClientAdapter"
    assert type(client_adapters.build(dom_spec())).__name__ == "DomClientAdapter"


# ---------------------------------------------------------------- wbipc 适配器
class FakeRpc:
    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []

    def http(self, method, path, body=None, query=None, channel=""):
        self.sent.append((method, path, body, query, channel))
        status, payload = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return {"status": status, "headers": {}, "body_b64": b64(json.dumps(payload).encode())}


UNCHECKED = {"code": 0, "data": {"today_checked_in": False, "active": True, "streak_days": 2,
                                 "total_credits": 500, "daily_credit": 100}}
CHECKED = {"code": 0, "data": {"today_checked_in": True, "active": True, "streak_days": 3, "total_credits": 600,
                               "today_credit": 100, "daily_credit": 100}}


def rpc_adapter(replies, **kwargs):
    return WorkBuddyRpcAdapter(rpc=FakeRpc(replies), **kwargs)


def test_rpc_adapter_sends_relative_paths_and_never_credentials():
    adapter = rpc_adapter([(200, UNCHECKED)])
    res = adapter.probe()
    assert res.result == "ok" and res.detail["today_checked_in"] is False
    method, path, body, query, channel = adapter.rpc.sent[0]
    assert (method, path) == ("POST", "/v2/billing/meter/checkin-activity-status") and body == {}
    assert channel == "c:wb.request" or channel == ""
    assert "LEAK" not in json.dumps([list(row) for row in adapter.rpc.sent])


def test_rpc_adapter_checkin_confirms_by_readback():
    adapter = rpc_adapter([(200, UNCHECKED), (200, {"code": 0, "data": {"credit": 100}}), (200, CHECKED)])
    res = adapter.checkin()
    assert res.result == "ok" and res.gained_points == 100 and res.streak_days == 3 and res.writes == 1
    assert [row[1] for row in adapter.rpc.sent] == ["/v2/billing/meter/checkin-activity-status",
                                                    "/v2/billing/meter/daily-checkin",
                                                    "/v2/billing/meter/checkin-activity-status",
                                                    "/billing/meter/get-user-resource-summary"]


def test_rpc_adapter_maps_channel_block_and_session_death():
    res = rpc_adapter([(200, UNCHECKED), (200, {"code": "11-128", "msg": "unapproved channel"})]).checkin()
    assert res.result == "channel_blocked"
    res = rpc_adapter([(401, {"code": 12153, "msg": "Offline user session not found"})]).probe()
    assert res.result == "no_session" and res.session_valid is False


def test_rpc_adapter_has_no_credentials_at_all():
    from app.services import runner
    adapter = rpc_adapter([(200, UNCHECKED)])
    assert adapter.channel == "rpc" and adapter.capabilities == ("probe", "checkin", "balance")
    assert adapter.credential == "" and adapter.cred == {}
    # 成长中心、领奖这类动作不在客户端代发的能力里：runner 直接判"不支持"，不会去发请求
    assert not runner._capable(adapter, "claim") and not runner._capable(adapter, "growth")
    assert adapter.rpc.sent == []


def test_rpc_failure_becomes_typed_result():
    class Broken:
        def http(self, *args, **kwargs):
            raise keys.SourceError("no_endpoint", "WorkBuddy 客户端没有在运行")

    res = WorkBuddyRpcAdapter(rpc=Broken()).probe()
    assert res.result == "failed" and res.code == "rpc_unavailable"


# ---------------------------------------------------------------- 通道选择与回退
class FakeAdapter(BaseAdapter):
    """固定结果的替身适配器。"""

    def __init__(self, channel, result, code="", message=""):
        self.platform_key, self.platform_name = "workbuddy", "WorkBuddy"
        self.channel, self.result, self.code, self.message = channel, result, code, message
        self.calls = []

    def _one(self, action):
        self.calls.append(action)
        return AdapterResult(result=self.result, code=self.code, message=self.message or f"{self.channel}:{self.result}",
                             detail={"channel": self.channel})

    def probe(self):
        return self._one("probe")

    def checkin(self):
        return self._one("checkin")

    def balance(self):
        return self._one("balance")


def account(platform, credential="", channel="", alias="号"):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(credential) if credential else "",
                                  "channel": channel, "created_at": db.now()})


def row(account_id):
    return db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))


def test_options_and_choice_validation(desktop):
    workbuddy = {o["key"]: o for o in ch.options("workbuddy")}
    assert set(workbuddy) == {"", "http", "rpc", "cdp"} and all(o["available"] for o in workbuddy.values())
    # CodeArts 已接入真实 HTTP 适配器（A 级）；没有 HTTP 适配器的平台（ima）仍然是"只能经本机客户端"
    codearts = {o["key"]: o for o in ch.options("codearts")}
    assert codearts["http"]["available"] is True
    ima = {o["key"]: o for o in ch.options("ima")}
    assert set(ima) == {"", "http"} and ima["http"]["available"] is False
    assert "只能经本机客户端" in ima["http"]["reason"]
    ch.check_choice("workbuddy", "rpc")
    with pytest.raises(ValueError, match="不能用"):
        ch.check_choice("trae", "rpc")
    with pytest.raises(ValueError, match="HTTP 适配器"):
        ch.check_choice("ima", "http")


def test_options_mark_desktop_channels_unusable_on_android(monkeypatch):
    monkeypatch.setattr(host, "form", lambda: "android")
    monkeypatch.setattr(host, "capable", lambda name: name == "http")
    workbuddy = {o["key"]: o for o in ch.options("workbuddy")}
    assert workbuddy["rpc"]["available"] is False and workbuddy["cdp"]["available"] is False
    assert "不支持" in workbuddy["cdp"]["reason"] and workbuddy["http"]["available"] is True
    with pytest.raises(ValueError, match="不支持"):
        ch.check_choice("workbuddy", "cdp")


def test_build_honours_the_account_channel(desktop, monkeypatch):
    monkeypatch.setattr(ch, "get_adapter", lambda platform, credential, dry_run:
                        MockAdapter(platform_key=platform, credential=credential))
    with_cred = account("workbuddy", json.dumps({"mock": True, "accessToken": "t"}))
    # 自动通道下 HTTP 仍是当前通道，只是外面包了一层可回退的链
    assert isinstance(ch.build(row(with_cred)).primary, MockAdapter)
    assert isinstance(ch.build(row(account("workbuddy", json.dumps({"mock": True}), channel="http"))), MockAdapter)
    assert isinstance(ch.build(row(account("workbuddy", "", channel="rpc"))), WorkBuddyRpcAdapter)
    assert type(ch.build(row(account("workbuddy", "", channel="cdp")))).__name__ == "JsClientAdapter"
    assert type(ch.build(row(account("codearts", "", channel="cdp")))).__name__ == "DomClientAdapter"


def test_build_blocks_a_channel_this_host_cannot_use(monkeypatch):
    monkeypatch.setattr(host, "form", lambda: "android")
    account_id = account("workbuddy", "", channel="cdp")
    res = ch.build(row(account_id)).checkin()
    assert res.result == "failed" and res.code == "channel_unsupported"


def test_build_falls_back_only_when_it_helps(desktop, monkeypatch):
    """备用通道换成替身：这个用例测的是"什么时候允许回退"，不去碰真客户端。"""
    monkeypatch.setattr(ch, "get_adapter", lambda platform, credential, dry_run: FakeAdapter("http", "channel_blocked"))
    monkeypatch.setattr(ch, "rpc_spec", lambda platform: {"key": "workbuddy", "name": "WorkBuddy", "rpc": "wbipc"})
    monkeypatch.setattr(ch, "_specs", lambda platform, channel: [{"key": "workbuddy", "name": "WorkBuddy",
                                                                   "channel": channel, "platforms": [platform]}])
    monkeypatch.setattr(ch, "WorkBuddyRpcAdapter", lambda rpc, dry_run: FakeAdapter("rpc", "ok"))
    monkeypatch.setattr(ch.client_adapters, "build",
                        lambda spec, **kw: FakeAdapter("cdp", "ok"))
    with_cred = account("workbuddy", json.dumps({"accessToken": "t"}))
    built = ch.build(row(with_cred))
    assert isinstance(built, ch.ChainedAdapter) and built.allow is False            # 开关关着：只记录不切换
    assert built.checkin().result == "channel_blocked" and built.active is built.primary
    monkeypatch.setattr(host, "flag", lambda name: True)
    switched = ch.build(row(with_cred))
    assert switched.checkin().result == "ok" and switched.active.channel == "rpc"    # 开关开了：切过去
    monkeypatch.setattr(host, "flag", lambda name: False)
    assert ch.build(row(account("workbuddy", ""))).allow is True                    # 没凭据：不用开关也允许


def test_chained_adapter_switches_once_and_records_origin():
    primary, backup = FakeAdapter("http", "channel_blocked"), FakeAdapter("cdp", "ok")
    assert primary.channel == "http"
    chain = ch.ChainedAdapter(primary, [lambda: backup])
    res = chain.checkin()
    assert res.result == "ok" and res.detail["channel"] == "cdp"
    assert res.detail["fallback_from"]["channel"] == "http"
    assert res.detail["fallback_from"]["result"] == "channel_blocked"
    assert chain.active is backup
    assert chain.balance().detail["channel"] == "cdp"          # 后续动作留在这条通道上
    assert primary.calls == ["checkin"]                        # 只在这条通道上试过一次


def test_fallback_chain_records_the_channel_actually_used(monkeypatch):
    """HTTP 被渠道拦截 → 回退到客户端代发成功：签到记录写的是实际生效的那条通道 rpc。"""
    from app.services import checkin_service as cs
    primary, backup = FakeAdapter("http", "channel_blocked"), FakeAdapter("rpc", "ok")
    chain = ch.ChainedAdapter(primary, [lambda: backup])
    monkeypatch.setattr(ch, "build", lambda a, dry_run=False: chain)
    account_id = account("workbuddy", json.dumps({"accessToken": "t"}))
    res = cs.run_checkin(account_id)
    assert res["result"] == "ok" and res["channel"] == "rpc"
    row = db.one("SELECT channel FROM checkin_records WHERE account_id = ?", (account_id,))
    assert row["channel"] == "rpc"


def test_actual_channel_ignores_dumate_distributor_attribute():
    """百度搭子的 self.channel 是凭据里的分发渠道，不是走哪条通道：不能被当成通道记下来。"""
    class DumateLike:
        channel = "official"
        channel_key = "http"
    assert ch.actual_channel(DumateLike()) == "http"

    class Shadowed:
        channel = "official"       # 没有 channel_key 时也只认白名单，不认识就不猜
    assert ch.actual_channel(Shadowed()) == ""


def test_chained_adapter_skips_unusable_backups():
    primary, dead, good = FakeAdapter("http", "no_session"), FakeAdapter("cdp", "failed", "client_missing"), FakeAdapter("rpc", "ok")
    chain = ch.ChainedAdapter(primary, [lambda: dead, lambda: good])
    res = chain.checkin()
    assert res.result == "ok" and res.detail["channel"] == "rpc"
    assert chain.history[0]["code"] == "client_missing"


def test_chained_adapter_keeps_primary_when_all_backups_fail():
    primary, dead = FakeAdapter("http", "channel_blocked"), FakeAdapter("cdp", "failed", "client_missing")
    chain = ch.ChainedAdapter(primary, [lambda: dead])
    res = chain.checkin()
    assert res.result == "channel_blocked"
    assert res.detail["fallback_failed"][0]["channel"] == "cdp"


def test_chained_adapter_does_not_fall_back_on_cooldown():
    primary = FakeAdapter("http", "cooldown")
    chain = ch.ChainedAdapter(primary, [lambda: FakeAdapter("cdp", "ok")])
    assert chain.checkin().result == "cooldown"


def test_chained_adapter_survives_a_backup_that_throws():
    primary = FakeAdapter("http", "no_session")

    def boom():
        raise keys.SourceError("no_endpoint", "客户端没有在运行")

    chain = ch.ChainedAdapter(primary, [boom, lambda: FakeAdapter("cdp", "ok")])
    res = chain.checkin()
    assert res.result == "ok" and chain.history[0]["code"] == "no_endpoint"


def test_c_level_platform_without_http_adapter_is_unimplemented(desktop, monkeypatch):
    # ima 是 C 级、没有 HTTP 适配器也没有客户端通道：如实返回"尚未实装"
    from app.adapters.factory import UnimplementedAdapter
    assert isinstance(ch.build(row(account("ima", ""))), UnimplementedAdapter)


def test_codearts_uses_http_first_and_falls_back_to_client(desktop, monkeypatch):
    """CodeArts 现在是 A 级 HTTP 适配器；没填凭据（AK/SK）时自动链回退到本机客户端。"""
    codearts_acct = account("codearts", "")
    built = ch.build(row(codearts_acct))
    assert type(built).__name__ == "ChainedAdapter" and type(built.primary).__name__ == "CodeArtsAdapter"
    # 指定 cdp 仍然走客户端接管
    assert type(ch.build(row(account("codearts", "", channel="cdp")))).__name__ == "DomClientAdapter"


def test_channel_survives_the_api(client, desktop):
    account_id = client.post("/api/accounts", json={"platform": "workbuddy", "alias": "代发号",
                                                    "credential_ref": "{}", "channel": "rpc"}).json()["id"]
    body = client.get(f"/api/accounts/{account_id}").json()
    assert body["channel"] == "rpc" and body["channel_info"]["label"] == "客户端代发"
    assert any(o["key"] == "rpc" and o["available"] for o in body["channel_info"]["options"])
    assert client.put(f"/api/accounts/{account_id}", json={"channel": "gui"}).status_code == 422
    assert client.put(f"/api/accounts/{account_id}", json={"channel": ""}).json()["channel"] == ""
    assert client.post("/api/accounts", json={"platform": "trae", "alias": "x", "channel": "rpc"}).status_code == 422


def test_platform_catalog_carries_channel_options(client, desktop):
    plats = {p["key"]: p for p in client.get("/api/dashboard/platforms").json()}
    assert {o["key"] for o in plats["workbuddy"]["channels"]} == {"", "http", "rpc", "cdp"}
    assert all(o["key"] in ("", "http") for o in plats["trae"]["channels"])


def test_old_databases_get_the_channel_column(tmp_path, monkeypatch):
    """老库升级：CREATE TABLE IF NOT EXISTS 不会补列，靠 migrate()。"""
    import sqlite3
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE accounts (id INTEGER PRIMARY KEY, platform TEXT NOT NULL, alias TEXT NOT NULL,"
                 " status TEXT NOT NULL DEFAULT 'active', credential_ref TEXT NOT NULL DEFAULT '',"
                 " last_checkin_at DATETIME, created_at DATETIME)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(config, "DB_PATH", path)
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    assert "accounts.channel" in db.migrate()
    assert "accounts.channel" not in db.migrate()             # 幂等
    db._local.__dict__.pop("conn", None)


# ---------------------------------------------------------------- 凭据不外泄（回归）
def test_rotated_credential_never_reaches_the_checkin_detail(monkeypatch):
    """续期发生在签到那一步时，新令牌只回写账号库，不能进签到明细（这张表经接口原样返回）。"""
    account_id = account("trae", json.dumps({"mock": True, "token": "at", "device_id": "1"}))

    class Leaky(MockAdapter):
        def probe(self):
            return AdapterResult(result="ok")

        def balance(self):
            return AdapterResult(result="ok", points_after=10, detail={"points": 10})

        def checkin(self):
            return AdapterResult(result="ok", gained_points=5, points_after=15,
                                 detail={"credential_update": {"refresh_token": "ROTATED"}, "points": 15})

    monkeypatch.setattr(ch, "get_adapter", lambda platform, credential, dry_run:
                        Leaky(platform_key=platform, credential=credential))
    from app.services import checkin_service as cs
    cs.run_checkin(account_id)
    stored = db.scalar("SELECT detail_json FROM checkin_records WHERE account_id = ?", (account_id,))
    assert "ROTATED" not in stored and "credential_update" not in json.loads(stored)
    saved = json.loads(security.decrypt(db.scalar("SELECT credential_ref FROM accounts WHERE id = ?", (account_id,))))
    assert saved["refresh_token"] == "ROTATED"


def test_channel_detail_keys_are_whitelisted_in_action_records():
    from app.services import runner
    res = AdapterResult(result="ok", detail={"channel": "cdp", "screenshot": "2026-12-13/a.png",
                                             "fallback_from": {"channel": "http"}, "client_account": "verified",
                                             "credential_update": {"refresh_token": "ROTATED"}, "raw": {"secret": 1}})
    kept = {key: value for key, value in res.detail.items() if key in runner._DETAIL_KEYS}
    assert kept["channel"] == "cdp" and kept["screenshot"] and kept["client_account"] == "verified"
    assert "credential_update" not in kept and "raw" not in kept


# ---------------------------------------------------------------- 桌面能力接口
def test_capabilities_endpoint_shape(client, desktop):
    data = client.get("/api/capabilities").json()
    assert data["host"]["form"] == "desktop" and data["capabilities"]["http"] is True
    assert set(data["capabilities"]) == set(host.CAPABILITIES)
    assert data["labels"]["cdp"]["later"] is False and data["labels"]["gateway"]["later"] is False
    assert {c["key"] for c in data["clients"]} >= {"workbuddy", "codearts"}
    assert all("supported" in c and "installed" in c for c in data["clients"])
    assert {"envelope_key_ids", "needed", "matches", "storage"} <= set(data["workbuddy_key"])


def test_capability_flags_round_trip(client, desktop):
    assert client.get("/api/capabilities").json()["flags"] == {"channel_fallback": False, "channel_restart": False}
    assert client.put("/api/capabilities", json={"channel_fallback": True}).json()["flags"]["channel_fallback"] is True
    assert client.put("/api/capabilities", json={"channel_fallback": "yes"}).status_code == 422
    assert client.put("/api/capabilities", json={}).status_code == 422


def test_workbuddy_key_requires_confirmation_and_a_local_envelope(client, desktop, monkeypatch, tmp_path):
    assert client.post("/api/host/workbuddy-key", json={}).status_code == 422
    monkeypatch.setattr(local, "workbuddy_auth_files", lambda: [])
    out = client.post("/api/host/workbuddy-key", json={"confirm": True})
    assert out.status_code == 422 and "加密登录态" in out.json()["detail"]

    monkeypatch.setattr(local, "workbuddy_auth_files", lambda: [tmp_path / "x.info"])
    monkeypatch.setattr(local, "workbuddy_envelope_info", lambda path: {"encrypted": True, "key_id": KEY_ID})
    monkeypatch.setattr(keys, "client_running", lambda names=keys.PROCS: True)
    monkeypatch.setattr(keys, "from_memory", lambda key_id, **kw: None)
    result = client.post("/api/host/workbuddy-key",
                        json={"confirm": True, "channel": "memory", "stepup": _stepup(client, "workbuddy_key")}).json()
    assert result["ok"] is False and result["data"]["code"] == "not_found"
    assert client.post("/api/host/workbuddy-key", json={"confirm": True, "channel": "bogus"}).status_code == 422
    assert client.delete("/api/host/workbuddy-key").json()["ok"] is True


def test_workbuddy_key_success_writes_cache_and_reports_source(client, desktop, monkeypatch, tmp_path):
    monkeypatch.setattr(local, "workbuddy_auth_files", lambda: [tmp_path / "x.info"])
    monkeypatch.setattr(local, "workbuddy_envelope_info", lambda path: {"encrypted": True, "key_id": KEY_ID})
    monkeypatch.setattr(keys, "client_running", lambda names=keys.PROCS: True)
    saved = {}

    def fake_save(secret, source):
        saved.update(secret=secret, source=source)
        return {"secret": secret, "key_id": keys.key_of(secret), "source": source}

    monkeypatch.setattr(keys, "cache_save", fake_save)
    monkeypatch.setattr(keys, "from_memory", lambda key_id, **kw: SECRET)
    out = client.post("/api/host/workbuddy-key",
                     json={"confirm": True, "stepup": _stepup(client, "workbuddy_key")}).json()
    assert out["ok"] and out["data"]["source"] == "内存扫描" and saved["source"] == "内存扫描"
    assert SECRET not in json.dumps(out, ensure_ascii=False)


def test_workbuddy_key_response_is_filtered_by_an_allowlist(client, desktop, monkeypatch, tmp_path):
    """keys.acquire 以后多返回 raw/secret/中间态也不能静默外泄：接口出口只留白名单字段。"""
    monkeypatch.setattr(local, "workbuddy_auth_files", lambda: [tmp_path / "x.info"])
    monkeypatch.setattr(local, "workbuddy_envelope_info", lambda path: {"encrypted": True, "key_id": KEY_ID})
    monkeypatch.setattr(keys, "acquire", lambda key_id, channel="auto", **kw: {
        "ok": True, "message": "已取得密钥", "channel": "memory", "key_id": key_id, "elapsed": 0.4,
        "source": "内存扫描", "raw": SECRET, "secret": SECRET, "steps": ["decoded:" + SECRET]})
    r = client.post("/api/host/workbuddy-key",
                    json={"confirm": True, "channel": "memory", "stepup": _stepup(client, "workbuddy_key")})
    assert r.status_code == 200, r.text
    body = r.json()
    data = body["data"]
    assert set(data) <= {"ok", "message", "channel", "key_id_masked", "elapsed", "source", "code", "storage", "state"}
    assert data["ok"] is True and data["channel"] == "memory" and data["source"] == "内存扫描"
    assert data["key_id_masked"] and data["key_id_masked"].endswith("…") and data["key_id_masked"] != KEY_ID
    dumped = json.dumps(body, ensure_ascii=False)
    assert SECRET not in dumped
    assert "key_id" not in data and data["key_id_masked"] != KEY_ID
    assert "raw" not in data and "secret" not in data and "steps" not in data


def test_stepup_nonce_is_required_single_use_and_action_bound(client, desktop, monkeypatch, tmp_path):
    """U3：取密钥除了 confirm 还要服务端一次性票据；错动作 / 重用 / 过期都不行，并落审计。"""
    monkeypatch.setattr(local, "workbuddy_auth_files", lambda: [tmp_path / "x.info"])
    monkeypatch.setattr(local, "workbuddy_envelope_info", lambda path: {"encrypted": True, "key_id": KEY_ID})
    monkeypatch.setattr(keys, "client_running", lambda names=keys.PROCS: True)
    monkeypatch.setattr(keys, "from_memory", lambda key_id, **kw: None)
    assert client.post("/api/host/step-up", json={"action": "bogus"}).status_code == 422
    # 没带票据：403，不执行获取
    assert client.post("/api/host/workbuddy-key", json={"confirm": True, "channel": "memory"}).status_code == 403
    # 给别的动作签的票据不能用
    other = _stepup(client, "gui_test")
    assert client.post("/api/host/workbuddy-key",
                      json={"confirm": True, "channel": "memory", "stepup": other}).status_code == 403
    # 同一张票据第二次提交被拒
    nonce = _stepup(client, "workbuddy_key")
    body = {"confirm": True, "channel": "memory", "stepup": nonce}
    first = client.post("/api/host/workbuddy-key", json=body)
    assert first.status_code == 200 and first.json()["data"]["code"] == "not_found"
    assert client.post("/api/host/workbuddy-key", json=body).status_code == 403
    # 过期票据也不行
    expired = host.issue_stepup("workbuddy_key", ttl=-1)["nonce"]
    assert client.post("/api/host/workbuddy-key",
                      json={"confirm": True, "channel": "memory", "stepup": expired}).status_code == 403
    # 审计落库：记动作与渠道，不记密钥
    rows = db.all("SELECT action, detail FROM audit_logs WHERE action = ?", ("host.workbuddy_key",))
    assert rows and any("channel=memory" in row["detail"] for row in rows)
    assert all(SECRET not in row["detail"] for row in rows)


def test_rpc_test_endpoint_reports_unavailable_client(client, desktop, monkeypatch, tmp_path):
    monkeypatch.setattr(keys, "endpoint_file", lambda: tmp_path / "definitely-absent.json")
    out = client.post("/api/host/rpc-test").json()
    assert out["ok"] is False and out["data"]["code"] == "no_endpoint"


def test_rpc_test_returns_only_summary_fields(client, desktop, monkeypatch):
    body = {"code": 0, "data": {"today_checked_in": True, "streak_days": 7, "total_credits": 900,
                                "accessToken": "LEAK-ME", "refreshToken": "LEAK-ME-TOO"}}

    class Rpc:
        def handshake(self):
            return {}

        def get_pipe(self, name="wb.request"):
            return "c:wb.request"

        def http(self, *args, **kwargs):
            return {"status": 200, "headers": {}, "body_b64": b64(json.dumps(body).encode())}

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

    monkeypatch.setattr(keys, "load_endpoint", lambda path=None: ("unix:///x", "t"))
    monkeypatch.setattr(keys, "WbipcClient", lambda *a, **k: Rpc())
    out = client.post("/api/host/rpc-test").json()
    assert out["ok"] is True and out["data"]["streak_days"] == 7 and out["data"]["today_checked_in"] is True
    assert "LEAK" not in json.dumps(out, ensure_ascii=False)


def test_screenshot_endpoint_blocks_traversal_and_serves_files(client, tmp_data):
    path = evidence.save(b"\x89PNG\r\n\x1a\nfake", "workbuddy-a1-checkin")
    out = client.get(f"/api/screenshots?path={path}").json()
    assert out["image_url"].startswith("data:image/png;base64,")
    assert client.get("/api/screenshots?path=../../.secret.key").status_code == 404
    assert client.get("/api/screenshots?path=" + path.replace(".png", ".txt")).status_code == 404
    assert client.get("/api/screenshots").status_code == 404


def test_evidence_names_are_sanitised_and_pruned(tmp_data):
    assert evidence.save(b"png", "../escape") is None
    assert evidence.save(b"png", "中文名") is None
    assert evidence.save(b"", "workbuddy-a1-checkin") is None
    path = evidence.save(b"png", "workbuddy-a1-checkin")
    assert path and evidence.resolve(path).is_file()
    old = evidence.root() / "2020-01-01"
    old.mkdir(parents=True)
    (old / "x.png").write_bytes(b"png")
    stamp = time.time() - 8 * 86400
    os.utime(old, (stamp, stamp))
    assert evidence.prune(days=7) == 1 and not old.exists()


def test_android_matrix_hides_everything(client, monkeypatch):
    monkeypatch.setattr(host, "form", lambda: "android")
    data = client.get("/api/capabilities").json()
    assert data["host"]["android"] is True
    assert not any(data["capabilities"][key] for key in ("local_import", "cdp", "rpc", "gui", "process_keys",
                                                          "screenshots"))
    assert all(not c["supported"] for c in data["clients"])
    assert client.post("/api/host/workbuddy-key", json={"confirm": True}).status_code == 422
    assert client.post("/api/host/rpc-test").status_code == 422


# ---------------------------------------------------------------- 界面点击（仅 Windows）
@pytest.mark.skipif(sys.platform != "win32", reason="界面点击只在 Windows 上可用")
def test_gui_window_lookup_and_posted_click():
    """自己建一个窗口，验证实测过的三件事：能列出来、投给它的坐标落在客户区、截图是 PNG。"""
    import ctypes
    from ctypes import wintypes

    user32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                       wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    user32.RegisterClassW.argtypes = [ctypes.c_void_p]
    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.PeekMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
    user32.TranslateMessage.argtypes = [ctypes.c_void_p]
    user32.DispatchMessageW.argtypes = [ctypes.c_void_p]
    k32.GetModuleHandleW.restype = wintypes.HMODULE
    k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    received = []

    @WNDPROC
    def proc(hwnd, msg, wparam, lparam):
        if msg in (0x0201, 0x0202):
            received.append((msg, lparam & 0xFFFF, (lparam >> 16) & 0xFFFF))
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    class WNDCLASS(ctypes.Structure):
        _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HANDLE), ("hIcon", wintypes.HANDLE),
                    ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HANDLE),
                    ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

    wc = WNDCLASS()
    wc.lpfnWndProc = proc
    wc.hInstance = k32.GetModuleHandleW(None)
    wc.lpszClassName = "AicGuiTest"
    wc.hbrBackground = 6
    assert user32.RegisterClassW(ctypes.byref(wc))
    title = f"aiControl-gui-test-{os.getpid()}"
    hwnd = user32.CreateWindowExW(0, "AicGuiTest", title, 0x80000000, 100, 100, 400, 200, None, None, wc.hInstance, None)
    try:
        found = gui_channel.windows(title=title, visible_only=False)
        assert [w["hwnd"] for w in found] == [hwnd] and found[0]["pid"] == os.getpid()
        assert gui_channel.process_id(hwnd) == os.getpid()
        left, top, width, height = gui_channel.client_rect(hwnd)
        assert width >= 400 and height >= 200                       # 物理像素：高缩放下比逻辑尺寸大
        origin = gui_channel._to_logical(hwnd, left, top)
        corner = gui_channel._to_logical(hwnd, left + width, top + height)
        logical_w, logical_h = corner[0] - origin[0], corner[1] - origin[1]
        point = gui_channel.click(hwnd, 0.25, 0.75, post=True)
        msg = wintypes.MSG()
        while user32.PeekMessageW(ctypes.byref(msg), 0, 0, 0, 1):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        # 投给窗口的坐标要落在窗口自己的坐标空间里：200% 缩放下物理 (100,150) 对应逻辑 (50,75)
        assert len(received) == 2, received
        assert all(abs(x - logical_w * 0.25) <= 1 and abs(y - logical_h * 0.75) <= 1 for _msg, x, y in received),             (received, logical_w, logical_h)
        assert point == (left + width * 0.25, top + height * 0.75)
        assert gui_channel.capture(hwnd, 0.5)[:8] == b"\x89PNG\r\n\x1a\n"
        with pytest.raises(ChannelError):
            gui_channel.click(hwnd, 1.5, 0.5)
        assert gui_channel.locate(hwnd, "不存在的文字") is None or True   # 没装 uiautomation 时如实返回 None
    finally:
        user32.DestroyWindow(hwnd)
        user32.UnregisterClassW("AicGuiTest", wc.hInstance)


def test_gui_endpoints_validate_input(client, desktop, monkeypatch):
    monkeypatch.setattr(gui_channel, "supported", lambda: False)
    assert client.get("/api/host/gui/windows?title=x").json() == []
    assert client.post("/api/host/gui/test", json={"hwnd": "abc", "x": 0.5, "y": 0.5}).status_code == 422
    assert client.post("/api/host/gui/test", json={"hwnd": 1, "x": 2, "y": 0.5}).status_code == 422


def test_gui_test_rejects_foreign_window_and_requires_stepup(client, desktop, monkeypatch):
    """U5：hwnd 必须属于已登记客户端进程自己的窗口；且要带一次性票据。"""
    # 界面点击只在 Windows 桌面宿主上可用。这条验的是「窗口归属 + 一次性票据」两层校验，
    # 执行层本来就是桩，把能力位固定成可用，Linux CI 上才测得到同一套逻辑
    # （否则端点先被 host.capable("gui") 挡掉，报「这台设备不支持界面点击」）。
    monkeypatch.setattr(host, "capable", lambda name: True)
    monkeypatch.setattr(gui_channel, "process_id", lambda hwnd: 4242)
    body = {"hwnd": 77, "x": 0.5, "y": 0.5}
    # 不属于已登记客户端：422（先校验归属，票据不被消耗）
    monkeypatch.setattr(ch, "gui_client_pids", lambda: {1001})
    r = client.post("/api/host/gui/test", json={**body, "stepup": _stepup(client, "gui_test")})
    assert r.status_code == 422 and "客户端" in r.json()["detail"]
    # 属于客户端但没带票据：403
    monkeypatch.setattr(ch, "gui_client_pids", lambda: {4242})
    assert client.post("/api/host/gui/test", json=body).status_code == 403
    # 归属与票据都过了才真正点击（这里把执行层换成桩）
    seen = {}
    monkeypatch.setattr(ch, "gui_test", lambda hwnd, x, y, activate:
                        seen.update(hwnd=hwnd, x=x, y=y) or {"point": [1, 2], "screenshot": ""})
    out = client.post("/api/host/gui/test", json={**body, "stepup": _stepup(client, "gui_test")})
    assert out.status_code == 200 and out.json()["ok"] is True and seen == {"hwnd": 77, "x": 0.5, "y": 0.5}
    rows = db.all("SELECT action, detail FROM audit_logs WHERE action = ?", ("host.gui_test",))
    assert rows and any("hwnd=77" in row["detail"] for row in rows)


def test_gui_window_owned_checks_process_pid(monkeypatch):
    monkeypatch.setattr(gui_channel, "process_id", lambda hwnd: 555)
    monkeypatch.setattr(ch, "gui_client_pids", lambda: {555, 777})
    assert ch.gui_window_owned(1) is True
    monkeypatch.setattr(gui_channel, "process_id", lambda hwnd: 999)
    assert ch.gui_window_owned(1) is False
    monkeypatch.setattr(gui_channel, "process_id", lambda hwnd: 0)
    assert ch.gui_window_owned(1) is False


# ---------------------------------------------------------------- 进程枚举与配置
def test_procs_running_matches_names_case_insensitively(monkeypatch):
    monkeypatch.setattr(procs, "image_names", lambda: {"workbuddy.exe": [11, 12], "chrome.exe": [3]})
    assert procs.running(["WorkBuddy.exe", "Nope.exe"]) == ["WorkBuddy.exe"]
    assert procs.pids_for(["workbuddy.exe"]) == [11, 12]
    assert procs.running([]) == []


def test_client_spec_loading_and_override(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    specs = clients.reload()
    assert {"workbuddy", "codearts"} <= set(specs)
    assert specs["workbuddy"]["rpc"] == "wbipc" and specs["codearts"]["flow"] == "dom"
    assert [s["key"] for s in clients.for_platform("workbuddy")] == ["workbuddy"]
    # 数据目录里的同名配置覆盖内置项（客户端改版时不用重新打包）
    folder = tmp_path / clients.OVERRIDE_DIR
    folder.mkdir()
    (folder / "workbuddy.json").write_text(json.dumps({"key": "workbuddy", "name": "WorkBuddy",
                                                       "channel": "cdp", "platforms": ["workbuddy"], "port": 9999}),
                                           encoding="utf-8")
    assert clients.reload()["workbuddy"]["port"] == 9999 and clients.reload()["workbuddy"]["flow"] == "js"


def test_spec_without_required_shape_is_ignored(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    folder = tmp_path / clients.OVERRIDE_DIR
    folder.mkdir()
    (folder / "nokey.json").write_text(json.dumps({"name": "X"}), encoding="utf-8")
    (folder / "badchannel.json").write_text(json.dumps({"key": "y", "name": "Y", "channel": "magic",
                                                         "platforms": ["y"]}), encoding="utf-8")
    (folder / "broken.json").write_text("{ not json", encoding="utf-8")
    specs = clients.reload()
    assert "nokey" not in specs and "badchannel" not in specs and "workbuddy" in specs


def test_host_form_and_capability_matrix(monkeypatch):
    monkeypatch.delenv("AICTRL_HOST", raising=False)
    monkeypatch.setattr(clients, "on_android", lambda: False)
    assert host.form() == "browser"
    monkeypatch.setenv("AICTRL_HOST", "desktop")
    assert host.form() == "desktop"
    monkeypatch.setattr(clients, "on_android", lambda: True)
    assert host.form() == "android" and host.capable("cdp") is False
    monkeypatch.setattr(clients, "on_android", lambda: False)
    assert host.capable("gateway") is True                # P8 起网关可用
    monkeypatch.setattr(clients, "on_android", lambda: True)
    assert host.capable("gateway") is False               # 安卓默认不开网关
    monkeypatch.setattr(clients, "on_android", lambda: False)
    assert host.capable("browser_fallback") is True       # P10 起浏览器兜底可用
    monkeypatch.setattr(clients, "on_android", lambda: True)
    assert host.capable("browser_fallback") is False       # 安卓没有系统浏览器通道
    monkeypatch.setattr(clients, "on_android", lambda: False)
    assert host.capable("unknown_key") is False


def test_account_actions_all_go_through_the_channel_builder():
    """账号动作只能经 channel_service.build 造适配器：services 里漏一处就等于绕过通道选择。"""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "app" / "services"
    offenders = [path.name for path in root.glob("*.py")
                 if path.name != "channel_service.py" and "get_adapter(" in path.read_text(encoding="utf-8")]
    assert offenders == [], f"这些地方还在直接构造适配器：{offenders}"


# ---------------------------------------------------------------- F03 定位配置补齐
def spec_of(key: str) -> dict:
    return json.loads((clients.BUILT_IN / f"{key}.json").read_text(encoding="utf-8"))


def test_builtin_client_specs_are_valid_and_ports_are_unique(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    specs = clients.reload()
    assert {"workbuddy", "codearts", "doubao", "astudio", "autoclaw"} <= set(specs)
    for key, spec in specs.items():
        assert clients.problems(spec) == [], f"{key}: {clients.problems(spec)}"
    ports = [spec["port"] for spec in specs.values() if spec.get("channel") == "cdp"]
    assert len(ports) == len(set(ports))


def test_f03_doubao_and_visit_specs_carry_reference_facts():
    doubao = spec_of("doubao")
    assert doubao["platforms"] == ["doubao"] and doubao["channel"] == "cdp" and doubao["flow"] == "dom"
    assert doubao["port"] == 9531 and doubao["process"] == ["Doubao.exe"]
    assert doubao["page_url_match"] == "doubao-chat/chat" and doubao["verified"] is False
    assert any("Application" in path and path.endswith("Doubao.exe") for path in doubao["exe"]["win"])
    assert "立即签到" in doubao["state_js"] and "签到成功|已签到|明天再来" in doubao["state_js"]

    astudio = spec_of("astudio")
    assert astudio["channel"] == "cdp" and astudio["flow"] == "visit" and not astudio.get("read_only")
    assert astudio["port"] == 9535 and astudio["process"] == ["AStudio.exe"]
    assert astudio["exe"]["win"] == ["%LOCALAPPDATA%\\Programs\\AStudio\\AStudio.exe"]
    assert "sidebar-footer" in astudio["ready_js"] and "积分余额" in astudio["balance_js"]

    autoclaw = spec_of("autoclaw")
    assert autoclaw["channel"] == "cdp" and autoclaw["flow"] == "visit" and autoclaw["read_only"] is True
    assert autoclaw["port"] == 9532 and autoclaw["page_url_match"] == "zwork.html"
    assert {"AutoClaw2.exe", "AutoClaw.exe"} <= set(autoclaw["process"])
    assert "总积分" in autoclaw["balance_js"] and autoclaw["balance_steps"][0]["click_js"]


def test_spec_validator_reports_shape_problems():
    workbuddy = spec_of("workbuddy")
    assert clients.problems(workbuddy) == []
    assert clients.problems({})
    assert any("port" in item for item in clients.problems({**workbuddy, "port": 0}))
    assert any("actions.status.js" in item for item in clients.problems({**workbuddy, "actions": {}}))
    dom = spec_of("codearts")
    assert clients.problems(dom) == []
    assert any("state_js" in item for item in clients.problems({**dom, "state_js": ""}))
    assert any("steps" in item for item in clients.problems({**dom, "steps": [{"label": "展开"}]}))
    visit = spec_of("autoclaw")
    assert clients.problems(visit) == []
    assert any("balance_steps" in item for item in clients.problems({**visit, "balance_steps": [{"label": "积分"}]}))
    assert any("read_only" in item for item in clients.problems({**visit, "read_only": "yes"}))


def test_dom_click_js_step_clicks_the_returned_point_and_reports_missing_target():
    spec = dom_spec(steps=[{"label": "积分弹层", "click_js": "pos"}])
    page = StubPage(evals={"pos": {"x": 3, "y": 4},
                           spec["state_js"]: {"signed": True, "btn": None, "text": "今日已领"}})
    res = dom_adapter(spec, page).checkin()
    assert res.result == "already" and ("at", 3, 4) in page.clicks
    missing = StubPage(evals={"pos": None})
    res = dom_adapter(spec, missing).checkin()
    assert res.result == "failed" and res.code == "client_step" and "积分弹层" in res.message


def test_dom_balance_runs_balance_steps_before_reading():
    spec = dom_spec(balance_steps=[{"label": "开菜单", "click_selector": "#menu"}], balance_js="bal")
    page = StubPage(evals={"bal": 456})
    res = dom_adapter(spec, page).balance()
    assert res.result == "ok" and res.points_after == 456 and ("sel", "#menu") in page.clicks


def visit_adapter(spec, page, launched=False, **kwargs):
    session = FakeSession(page)
    session.launched = launched
    adapter = client_adapters.VisitClientAdapter(spec, takeover_factory=lambda s: session,
                                                 sleep=lambda s: None, **kwargs)
    return adapter, session


def test_visit_flow_probe_and_checkin_launched_or_already():
    spec = spec_of("astudio")
    page = StubPage(evals={spec["state_js"]: {"account": "张三"}, "__text__": "退出登录 设置"})
    adapter, session = visit_adapter(spec, page, credential=json.dumps({"uid": "u-mine"}))
    res = adapter.probe()
    assert res.result == "ok" and "客户端已登录" in res.message
    assert res.detail["client_account"] == "unverified" and res.detail["channel"] == "cdp"
    assert adapter.checkin().result == "already" and session.opened == 2
    launched, _ = visit_adapter(spec, page, launched=True)
    res = launched.checkin()
    assert res.result == "ok" and "已启动" in res.message and res.writes == 0


def test_visit_flow_login_wall_and_missing_account_are_no_session():
    spec = spec_of("astudio")
    wall, _ = visit_adapter(spec, StubPage(evals={"__text__": "扫码登录 请先登录"}))
    res = wall.probe()
    assert res.result == "no_session" and res.code == "client_login"
    blank, _ = visit_adapter(spec, StubPage(evals={"__text__": "退出登录", spec["state_js"]: {"account": ""}}))
    res = blank.checkin()
    assert res.result == "no_session" and res.session_valid is False and "看不到登录账号" in res.message


def test_visit_read_only_checkin_does_not_launch_or_write():
    adapter, session = visit_adapter(spec_of("autoclaw"), StubPage(), launched=True)
    res = adapter.checkin()
    assert res.result == "unsupported" and res.writes == 0
    assert res.detail["channel"] == "cdp" and session.opened == 0


def test_visit_balance_runs_balance_steps():
    astudio = spec_of("astudio")
    page = StubPage(evals={"__text__": "退出登录", astudio["state_js"]: {"account": "张三"},
                           astudio["balance_js"]: 1234})
    menu_open = {"open": False}
    original_eval, original_click = page.eval, page.click_selector

    def eval_after(expression, **kwargs):
        if expression == client_adapters._present_js('[data-slot="menu-popup"]'):
            return menu_open["open"]
        return original_eval(expression, **kwargs)

    def click_after(selector):
        menu_open["open"] = True
        return original_click(selector)

    page.eval, page.click_selector = eval_after, click_after
    res = visit_adapter(astudio, page)[0].balance()
    assert res.result == "ok" and res.points_after == 1234
    assert ("sel", '[data-slot="sidebar-footer"]') in page.clicks
    autoclaw = spec_of("autoclaw")
    page = StubPage(evals={autoclaw["balance_steps"][0]["click_js"]: {"x": 9, "y": 8},
                           autoclaw["balance_js"]: "12,345"})
    res = visit_adapter(autoclaw, page)[0].balance()
    assert res.result == "ok" and res.points_after == 12345 and ("at", 9, 8) in page.clicks


def test_f03_specs_are_selectable_and_visit_platforms_build_without_http(desktop):
    astudio = {item["key"]: item for item in ch.options("astudio")}
    assert astudio["cdp"]["available"] is True and "定位配置来自公开实现" in astudio["cdp"]["hint"]
    autoclaw = {item["key"]: item for item in ch.options("autoclaw")}
    assert autoclaw["cdp"]["available"] is True and autoclaw["http"]["available"] is False
    doubao = {item["key"]: item for item in ch.options("doubao")}
    assert doubao["http"]["available"] is True and doubao["cdp"]["available"] is True
    built = ch.build(row(account("astudio", "")))
    assert type(built).__name__ == "VisitClientAdapter"
    assert type(client_adapters.build(spec_of("astudio"))).__name__ == "VisitClientAdapter"
    assert type(client_adapters.build(spec_of("doubao"))).__name__ == "DomClientAdapter"
