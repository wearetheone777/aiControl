"""百度搭子扫码登录（F02 补）回放测试：用 httpx.MockTransport 模拟百度 Passport 各步响应，不联网。"""
import base64
import json
import threading
import time
import urllib.parse

import httpx
import pytest

from app.logins import dumate_qr
from app.logins.base import FAILED, OK, PENDING, LoginError, LoginFlow
from app.services import login_service

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32
QR_DATA = "data:image/png;base64," + base64.b64encode(PNG).decode()


def jsonp(payload) -> str:
    return "tangram_cb(" + json.dumps(payload, ensure_ascii=False) + ")"


def base_handler(unicast, confirm_redirect=True):
    """按步骤回放：取码 → 二维码图片 → unicast（由调用方给）→ qrbdusslogin → 回跳 → 控制台。"""
    def handler(request: httpx.Request):
        host, path = request.url.host, request.url.path
        if host == "passport.baidu.com" and path == "/v2/api/getqrcode":
            return httpx.Response(200, text=jsonp({"errno": 0, "sign": "SIGN1",
                                                   "imgurl": "https://passport.baidu.com/v2/api/qrcode?sign=SIGN1"}))
        if path == "/v2/api/qrcode":
            return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})
        if host == "passport.baidu.com" and path == "/channel/unicast":
            return unicast(request)
        if host == "passport.baidu.com" and path == "/v3/login/main/qrbdusslogin":
            headers = [("content-type", "application/javascript"),
                       ("set-cookie", "BDUSS=bduss1; Path=/; Domain=.baidu.com"),
                       ("set-cookie", "BAIDUID=bid1; Path=/; Domain=.baidu.com")]
            return httpx.Response(200, text=jsonp({"errInfo": {"no": 0},
                                                   "data": {"u": "https://console.bce.baidu.com/callback"}}),
                                  headers=headers)
        if host == "console.bce.baidu.com" and path == "/callback":
            if not confirm_redirect:
                return httpx.Response(200, text="no console redirect")
            headers = [("location", "https://console.bce.baidu.com/dumate/channel"),
                       ("set-cookie", "bce-sessionid=sess1; Path=/; Domain=console.bce.baidu.com")]
            return httpx.Response(302, headers=headers)
        if host == "console.bce.baidu.com" and path == "/dumate/channel":
            return httpx.Response(200, text="ok", headers=[("set-cookie", 'bce-user-info="uid1"; Path=/; Domain=.baidu.com')])
        if host == "login.bce.baidu.com" and path == "/passport-portrait":
            return httpx.Response(200, json={"success": True, "result": {"username": "tester", "portraitUrl": "p.png"}})
        if host == "login.bce.baidu.com" and path == "/postlogin/passport/wap":
            headers = [("location", "https://console.bce.baidu.com/home"),
                       ("set-cookie", "bce-sessionid=quicksess; Path=/; Domain=console.bce.baidu.com")]
            return httpx.Response(302, headers=headers)
        if host == "console.bce.baidu.com" and path == "/home":
            return httpx.Response(200, text="home ok")
        if host == "console.bce.baidu.com" and path == "/api/dumate/app/token/get":
            headers = [("set-cookie", "bce-login-accountid=acct%2F1; Path=/; Domain=console.bce.baidu.com")]
            return httpx.Response(200, json={"success": True}, headers=headers)
        return httpx.Response(404, text="unexpected " + host + path)
    return handler


def make_flow(handler, **kwargs):
    calls = []

    def record(request):
        calls.append((request.url.host, request.url.path, dict(request.headers), request.url.query.decode()))
        return handler(request)

    options = {"transport": httpx.MockTransport(record), "poll_interval": 0.01, "wait": 5, "qr_ttl": 5}
    options.update(kwargs)
    return dumate_qr.DumateQrFlow(**options), calls


def wait_poll(flow, status, timeout=4.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = flow.poll()
        if last["status"] == status:
            return last
        time.sleep(0.01)
    raise AssertionError(f"等不到 {status}，最后一次：{last}")


def test_dumate_qr_full_flow_builds_credential():
    state = {"n": 0, "release": threading.Event()}

    def unicast(request):
        state["n"] += 1
        if state["n"] == 1:
            return httpx.Response(200, text=jsonp({"errno": 1}))
        if state["n"] == 2:
            return httpx.Response(200, text=jsonp({"errno": 0, "channel_v": json.dumps({"status": 1})}))
        state["release"].wait(timeout=3)
        return httpx.Response(200, text=jsonp({"errno": 0, "channel_v": json.dumps(
            {"status": 0, "v": "V1", "u": "https://console.bce.baidu.com/callback"})}))

    flow, calls = make_flow(base_handler(unicast))
    flow.start()
    assert flow.kind == "qr" and flow.platform == "badazi" and flow.qr == QR_DATA
    deadline = time.time() + 4
    while time.time() < deadline and flow.state != "scanned":
        time.sleep(0.01)
    seen = flow.poll()
    assert seen["status"] == PENDING and seen["qr_status"] == "scanned"
    assert seen["message"] == "已扫码，请在手机上确认" and seen["qr"] == QR_DATA
    state["release"].set()
    done = wait_poll(flow, OK)
    assert done["credential"]["csrf"] == "uid1"
    cookie = done["credential"]["cookie"]
    assert "bce-sessionid=sess1" in cookie and "BDUSS=bduss1" in cookie and "bce-user-info" in cookie
    paths = [c[1] for c in calls]
    assert paths[:3] == ["/v2/api/getqrcode", "/v2/api/qrcode", "/channel/unicast"]
    login_call = next(c for c in calls if c[1] == "/v3/login/main/qrbdusslogin")
    query = urllib.parse.parse_qs(login_call[3])
    assert query["bduss"] == ["V1"] and query["u"] == ["https://console.bce.baidu.com/callback"]


def test_dumate_qr_quick_login_fallback_and_user_info_heal():
    def unicast(request):
        return httpx.Response(200, text=jsonp({"errno": 0, "channel_v": json.dumps(
            {"status": 0, "v": "V1", "u": "https://console.bce.baidu.com/callback"})}))

    flow, calls = make_flow(base_handler(unicast, confirm_redirect=False))
    flow.start()
    done = wait_poll(flow, OK)
    assert done["label"] == "tester"
    assert done["credential"]["csrf"] == "acct/1"
    assert "bce-sessionid=quicksess" in done["credential"]["cookie"]
    paths = [c[1] for c in calls]
    assert "/passport-portrait" in paths and "/postlogin/passport/wap" in paths
    assert "/api/dumate/app/token/get" in paths


def test_dumate_qr_expired_and_cancelled():
    def waiting(request):
        return httpx.Response(200, text=jsonp({"errno": 0, "channel_v": json.dumps({"status": 1})}))

    flow, _ = make_flow(base_handler(waiting), qr_ttl=0.05)
    flow.start()
    expired = wait_poll(flow, FAILED)
    assert "过期" in expired["message"]

    flow2, _ = make_flow(base_handler(waiting))
    flow2.start()
    flow2.cancel()
    assert flow2.poll()["message"] == "已取消"


def test_dumate_qr_risk_control_and_start_failures():
    risk_flow, _ = make_flow(base_handler(lambda request: httpx.Response(200, text=jsonp({"errno": 50000}))))
    risk_flow.start()
    assert "风控" in wait_poll(risk_flow, FAILED)["message"]

    def fail_next(request):
        raise httpx.ConnectError("boom", request=request)

    broken, _ = make_flow(fail_next)
    with pytest.raises(LoginError, match="获取登录二维码失败"):
        broken.start()

    bad_errno, _ = make_flow(lambda request: httpx.Response(200, text=jsonp({"errno": 1})))
    with pytest.raises(LoginError, match="获取登录二维码失败"):
        bad_errno.start()

    def bad_image(request):
        if request.url.path == "/v2/api/getqrcode":
            return httpx.Response(200, text=jsonp({"errno": 0, "sign": "S", "imgurl": "passport.baidu.com/v2/api/qrcode?sign=S"}))
        return httpx.Response(200, content=PNG, headers={"content-type": "text/html"})

    wrong_image, _ = make_flow(bad_image)
    with pytest.raises(LoginError, match="获取二维码图片失败"):
        wrong_image.start()

    def confirm_rejected(request):
        if request.url.path == "/v3/login/main/qrbdusslogin":
            return httpx.Response(200, text=jsonp({"errInfo": {"no": 200}}))
        return base_handler(lambda r: httpx.Response(200, text=jsonp(
            {"errno": 0, "channel_v": json.dumps({"status": 0, "v": "V1", "u": "u"})})))(request)

    rejected, _ = make_flow(confirm_rejected)
    rejected.start()
    assert "errInfo.no=200" in wait_poll(rejected, FAILED)["message"]


class StubQrFlow(LoginFlow):
    platform = "badazi"
    kind = "qr"
    hint = "请用百度 App 扫码登录"

    def __init__(self):
        super().__init__(wait=60)
        self.qr = "data:image/png;base64,AAA"
        self.state = "waiting"

    def start(self):
        self.hint = "请用百度 App 扫码登录"

    def poll(self):
        return {"status": PENDING, "message": self.hint, "qr": self.qr, "qr_status": self.state}

    def finish(self, outcome):
        raise NotImplementedError


def test_login_service_builds_qr_flow_and_returns_qr(monkeypatch):
    assert isinstance(login_service.build_flow("badazi", {"method": "qr"}), dumate_qr.DumateQrFlow)
    monkeypatch.setattr(login_service, "DumateQrFlow", StubQrFlow)
    monkeypatch.setattr(login_service, "in_app_login", lambda: True)      # 安卓壳也走纯 HTTP 扫码，不包 HostedLogin
    info = login_service.start("badazi", {"method": "qr"})
    assert info["kind"] == "qr" and info["host"] == "" and info["qr"] == "data:image/png;base64,AAA"
    assert info["session_id"]
    status = login_service.status(info["session_id"])
    assert status["status"] == PENDING and status["qr_status"] == "waiting"
    assert login_service.cancel(info["session_id"])["ok"] is True
