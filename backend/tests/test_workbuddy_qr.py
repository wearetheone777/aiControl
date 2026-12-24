"""WorkBuddy 微信扫码登录（F02 补）回放测试：用 httpx.MockTransport 模拟各步响应，不联网。"""
import base64
import json
import os
import threading
import time
import urllib.parse

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import httpx
import pytest

from app.logins import workbuddy_qr
from app.logins.base import FAILED, OK, PENDING, LoginError, LoginFlow
from app.services import login_service

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


def base_handler(wechat_calls=None, verify_status="ready_to_login", wechat_login=None, token_first_wait=True,
                 release=None):
    state = {"wx": 0, "token": 0, "account": 0, "release": release or threading.Event()}

    def handler(request: httpx.Request):
        host, path = request.url.host, request.url.path
        q = urllib.parse.parse_qs(request.url.query.decode())
        if host in ("www.codebuddy.cn", "www.workbuddy.ai") and path == "/v2/plugin/auth/state":
            return httpx.Response(200, json={"code": 0, "data": {
                "state": "STATE-PLUGIN", "authUrl": f"https://{host}/login?platform=WorkBuddy&state=STATE-PLUGIN"}})
        if host in ("www.codebuddy.cn", "www.workbuddy.ai") and path == "/auth-v2/realms/copilot/signin/wechat/login":
            if wechat_login is not None:
                return wechat_login(request)
            assert q.get("state") == ["STATE-PLUGIN"]
            return httpx.Response(200, json={
                "session_state": "SESSION1",
                "qrcode_url": "https://open.weixin.qq.com/connect/qrconnect?appid=wxd1&state=SESSION1"})
        if host == "open.weixin.qq.com" and path == "/connect/qrconnect":
            return httpx.Response(200, text='<img class="js_qrcode_img" src="/connect/qrcode/UUID123"/>')
        if host == "open.weixin.qq.com" and path == "/connect/qrcode/UUID123":
            return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})
        if host == "lp.open.weixin.qq.com" and path == "/connect/l/qrconnect":
            state["wx"] += 1
            n = state["wx"]
            if n == 1:
                return httpx.Response(200, text="window.wx_errcode=408;window.wx_code='';")
            if n == 2:
                return httpx.Response(200, text="window.wx_errcode=404;window.wx_code='';")
            if wechat_calls == "release":
                state["release"].wait(timeout=3)
            return httpx.Response(200, text="window.wx_errcode=405;window.wx_code='WXCODE';")
        if host == "www.codebuddy.cn" and path == "/auth-v2/realms/copilot/signin/verify":
            if verify_status == "invalid_grant":
                return httpx.Response(400, json={"errno": "system_error", "error": "invalid_grant",
                                                 "error_description": "exchange wechat access token: invalid code"})
            assert (q.get("session_state"), q.get("type"), q.get("code")) == (["SESSION1"], ["wechat"], ["WXCODE"])
            if verify_status != "ready_to_login":
                return httpx.Response(200, json={"status": verify_status, "accounts": [{"uid": "a"}]})
            return httpx.Response(200, json={"status": "ready_to_login", "ticket": "T1",
                                             "identity": {"nickname": "微信号"}})
        if host == "www.codebuddy.cn" and path == "/auth-v2/realms/copilot/signin/finalize":
            assert (q.get("ticket"), q.get("response_type"), q.get("session_state")) == (["T1"], ["token"], ["SESSION1"])
            return httpx.Response(200, json={"access_token": "at", "refresh_token": "rt", "expires_in": 3600,
                                             "enterprise_id": "e1"})
        if host == "www.codebuddy.cn" and path == "/console/login/enterprise":
            assert q.get("state") == ["STATE-PLUGIN"] and request.method == "POST"
            return httpx.Response(200, json={"code": 0})
        if host == "www.codebuddy.cn" and path == "/v2/plugin/auth/token":
            state["token"] += 1
            if token_first_wait and state["token"] == 1:
                return httpx.Response(200, json={"code": 11217, "msg": "等待用户登录"})
            return httpx.Response(200, json={"code": 0, "data": {
                "accessToken": "at-1", "refreshToken": "rt-1", "expiresIn": 3600, "domain": "www.codebuddy.cn"}})
        if host == "www.codebuddy.cn" and path == "/v2/plugin/login/account":
            state["account"] += 1
            if state["account"] == 1:
                return httpx.Response(200, json={"code": 12151, "msg": "not ready"})
            return httpx.Response(200, json={"code": 0, "data": {"uid": "u1", "nickname": "测试号",
                                                                 "enterpriseId": "e1"}})
        return httpx.Response(404, text="unexpected " + host + path + "?" + request.url.query.decode())
    return handler


def make_flow(handler, **kwargs):
    calls = []

    def record(request):
        calls.append((request.method, request.url.host, request.url.path, request.url.query.decode()))
        return handler(request)

    options = {"transport": httpx.MockTransport(record), "poll_interval": 0.01, "wait": 5, "qr_ttl": 5}
    options.update(kwargs)
    return workbuddy_qr.WorkBuddyQrFlow(**options), calls


def wait_poll(flow, status, timeout=4.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = flow.poll()
        if last["status"] == status:
            return last
        time.sleep(0.01)
    raise AssertionError(f"等不到 {status}，最后一次：{last}")


def test_workbuddy_qr_full_flow_builds_credential():
    release = threading.Event()
    flow, calls = make_flow(base_handler(wechat_calls="release", release=release))
    flow.start()
    assert flow.kind == "qr" and flow.platform == "workbuddy"
    assert flow.qr.startswith("data:image/png;base64,") and base64.b64encode(PNG).decode() in flow.qr
    deadline = time.time() + 4
    while time.time() < deadline and flow.state != "scanned":
        time.sleep(0.01)
    seen = flow.poll()
    assert seen["status"] == PENDING and seen["qr_status"] == "scanned"
    assert seen["message"] == "已扫码，请在手机上确认"
    release.set()
    done = wait_poll(flow, OK, timeout=6.0)
    assert done["credential"]["accessToken"] == "at-1"
    assert done["credential"]["refreshToken"] == "rt-1"
    assert done["credential"]["domain"] == "www.codebuddy.cn"
    assert done["credential"]["uid"] == "u1" and done["credential"]["nickname"] == "测试号"
    assert done["credential"]["edition"] == "cn" and done["credential"]["expiresAt"] > time.time()
    assert done["label"] == "测试号"
    paths = [c[2] for c in calls]
    assert paths[:4] == ["/v2/plugin/auth/state", "/auth-v2/realms/copilot/signin/wechat/login",
                         "/connect/qrconnect", "/connect/qrcode/UUID123"]
    assert "/auth-v2/realms/copilot/signin/verify" in paths
    assert "/auth-v2/realms/copilot/signin/finalize" in paths
    assert "/console/login/enterprise" in paths
    assert "/v2/plugin/auth/token" in paths and "/v2/plugin/login/account" in paths
    verify = next(c for c in calls if c[2] == "/auth-v2/realms/copilot/signin/verify")
    assert "type=wechat" in verify[3] and "code=WXCODE" in verify[3]


def test_workbuddy_qr_intl_says_use_browser():
    def wechat(request):
        return httpx.Response(400, json={"errno": "system_error", "error": "invalid_request",
                                         "error_description": "wechat oauth not configured for host: www.workbuddy.ai"})
    flow, _ = make_flow(base_handler(wechat_login=wechat), edition="intl")
    with pytest.raises(LoginError, match="浏览器登录"):
        flow.start()
    with pytest.raises(LoginError, match="版本"):
        workbuddy_qr.WorkBuddyQrFlow("eu")


def test_workbuddy_qr_verify_failures_are_reported():
    flow, _ = make_flow(base_handler(verify_status="invalid_grant"))
    flow.start()
    failed = wait_poll(flow, FAILED)
    assert "invalid code" in failed["message"] and "领取微信登录结果失败" in failed["message"]

    flow2, _ = make_flow(base_handler(verify_status="account_select_required"))
    flow2.start()
    assert "浏览器登录" in wait_poll(flow2, FAILED)["message"]

    flow3, _ = make_flow(base_handler(verify_status="register_required"))
    flow3.start()
    assert "注册" in wait_poll(flow3, FAILED)["message"]


def test_workbuddy_qr_cancel_expire_and_missing_uuid():
    def cancelled(request):
        if request.url.host == "lp.open.weixin.qq.com":
            return httpx.Response(200, text="window.wx_errcode=403;window.wx_code='';")
        return base_handler()(request)
    flow, _ = make_flow(cancelled)
    flow.start()
    assert "取消" in wait_poll(flow, FAILED)["message"]

    def expired(request):
        if request.url.host == "lp.open.weixin.qq.com":
            return httpx.Response(200, text="window.wx_errcode=402;window.wx_code='';")
        return base_handler()(request)
    flow2, _ = make_flow(expired)
    flow2.start()
    assert "过期" in wait_poll(flow2, FAILED)["message"]

    def no_uuid(request):
        if request.url.host == "open.weixin.qq.com" and request.url.path == "/connect/qrconnect":
            return httpx.Response(200, text="<html>no qr here</html>")
        return base_handler()(request)
    flow3, _ = make_flow(no_uuid)
    with pytest.raises(LoginError, match="uuid"):
        flow3.start()


class StubQrFlow(LoginFlow):
    platform = "workbuddy"
    kind = "qr"
    hint = "请用微信扫码登录"

    def __init__(self, edition="cn"):
        super().__init__(wait=60)
        self.edition = edition
        self.qr = "data:image/png;base64,AAA"
        self.state = "waiting"

    def start(self):
        self.hint = "请用微信扫码登录"

    def poll(self):
        return {"status": PENDING, "message": self.hint, "qr": self.qr, "qr_status": self.state}

    def finish(self, outcome):
        raise NotImplementedError


def test_login_service_builds_workbuddy_qr_flow_and_registry_lists_it(monkeypatch):
    from app.adapters import registry
    assert registry.get_platform("workbuddy")["login"].get("qr") is True
    assert isinstance(login_service.build_flow("workbuddy", {"method": "qr"}), workbuddy_qr.WorkBuddyQrFlow)
    monkeypatch.setattr(login_service, "WorkBuddyQrFlow", StubQrFlow)
    monkeypatch.setattr(login_service, "in_app_login", lambda: True)      # 应用内登录也走纯 HTTP 扫码
    info = login_service.start("workbuddy", {"method": "qr", "edition": "cn"})
    assert info["kind"] == "qr" and info["host"] == "" and info["qr"] == "data:image/png;base64,AAA"
    assert info["session_id"]
    status = login_service.status(info["session_id"])
    assert status["status"] == PENDING and status["qr_status"] == "waiting"
    assert login_service.cancel(info["session_id"])["ok"] is True
