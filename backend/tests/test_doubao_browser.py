"""豆包浏览器点击通道测试：用假页面替身（不启动浏览器、不联网）。"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest

from app.adapters.doubao_browser import DoubaoClickAdapter

CRED = json.dumps({"cookie": "sessionid=s1; sid_guard=g1"})


class StubPage:
    """假页面：call 记录方法；eval 按 _STATE_JS 里的标记返回状态；点到按钮后 signed 变真。"""

    def __init__(self, state, after_click=None, on_click=None):
        self.state = dict(state)
        self.after_click = after_click
        self.calls = []
        self.clicked = None
        self.toasts = []
        self._on_click = on_click

    def eval(self, expression, **kwargs):
        if "navigator.userAgent" in expression:
            return "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36"
        return json.dumps({**self.state, "toasts": self.toasts})

    def call(self, method, params=None):
        self.calls.append((method, params or {}))
        if method == "Input.dispatchMouseEvent":
            p = params or {}
            if p.get("type") == "mousePressed":
                self.clicked = (p.get("x"), p.get("y"))
                if self._on_click:
                    self._on_click(self)
                if self.after_click:
                    self.state = dict(self.after_click)
        if method == "Page.captureScreenshot":
            return {"data": ""}
        return {}

    def navigate(self, url):
        self.navigated = url

    def close(self):
        pass


def adapter(page, **kw):
    return DoubaoClickAdapter(credential=CRED, page=page, owned_page=False, sleep=lambda s: None, **kw)


CARD_READY = {"hasCard": True, "cardText": "每日签到\n+200 额度\n立即签到", "canSign": True,
              "btn": {"x": 1122.0, "y": 450.0, "label": "立即签到"}, "signed": False,
              "loginWall": False, "clientOnly": False, "regionBan": False, "toasts": []}


def test_probe_reads_signed_state():
    page = StubPage({**CARD_READY, "signed": True, "canSign": False, "btn": None})
    res = adapter(page).probe()
    assert res.result == "ok" and res.detail["today_checked_in"] is True
    assert any(m == "Emulation.setUserAgentOverride" for m, _ in page.calls)
    cookies = [p for m, p in page.calls if m == "Network.setCookie"]
    assert {c["name"] for c in cookies} == {"sessionid", "sid_guard"}
    assert page.calls[0][0] == "Emulation.setUserAgentOverride" or any(
        m == "Emulation.setUserAgentOverride" for m, _ in page.calls)


def test_probe_reports_login_wall():
    page = StubPage({"hasCard": False, "loginWall": True, "clientOnly": False, "regionBan": False})
    res = adapter(page).probe()
    assert res.result == "no_session" and res.code == "browser_login_required"


def test_checkin_skips_click_when_already_signed():
    page = StubPage({**CARD_READY, "signed": True, "canSign": False, "btn": None})
    res = adapter(page).checkin()
    assert res.result == "already" and page.clicked is None


def test_checkin_clicks_native_button_and_confirms():
    page = StubPage(CARD_READY, after_click={**CARD_READY, "signed": True, "canSign": False, "btn": None})
    res = adapter(page).checkin()
    assert res.result == "ok" and res.writes == 1 and res.detail["channel"] == "browser"
    assert page.clicked == (1122.0, 450.0)
    pressed = [p for m, p in page.calls if m == "Input.dispatchMouseEvent" and p.get("type") == "mousePressed"]
    assert pressed and pressed[0]["button"] == "left" and pressed[0]["clickCount"] == 1


def test_checkin_reports_platform_rejection_without_retrying():
    def toast(page):
        page.toasts = ["签到失败，请稍后重试"]

    page = StubPage(CARD_READY, on_click=toast)
    res = adapter(page).checkin()
    assert res.result == "failed" and res.code == "710010702" and res.writes == 1
    assert "签到失败" in res.message
    # 只点了一次：不再反复点
    pressed = [p for m, p in page.calls if m == "Input.dispatchMouseEvent" and p.get("type") == "mousePressed"]
    assert len(pressed) == 1


def test_checkin_dry_run_does_not_click():
    page = StubPage(CARD_READY)
    res = adapter(page, dry_run=True).checkin()
    assert res.result == "dry_run" and page.clicked is None


def test_missing_credential_reports_no_credential():
    page = StubPage(CARD_READY)
    res = DoubaoClickAdapter(credential="", page=page, owned_page=False, sleep=lambda s: None).probe()
    assert res.result == "failed" and res.code == "no_credential"


def test_browser_option_available_for_doubao(monkeypatch):
    from app.adapters import registry
    from app.channels import browser as browser_channel
    from app.services import channel_service as ch, host
    monkeypatch.setattr(host, "capable", lambda name: True)
    monkeypatch.setattr(browser_channel, "installed", lambda: True)
    items = {o["key"]: o for o in ch.options("doubao")}
    assert "browser" in items and items["browser"]["available"]
    assert "原生" in items["browser"]["hint"] or "活动页" in items["browser"]["hint"]


def test_chained_adapter_switches_to_doubao_browser_on_710010702():
    """HTTP 签到被 710010702 拒绝（needs_browser=True）时，自动链切到浏览器点击通道。"""
    from app.adapters.base import AdapterResult, BaseAdapter
    from app.services import channel_service as ch

    class FakeHttp(BaseAdapter):
        channel = "http"

        def probe(self):
            return AdapterResult(result="ok")

        def checkin(self):
            return AdapterResult(result="failed", code="710010702", needs_browser=True, message="风控拒绝")

        balance = probe

    class FakeBrowser(BaseAdapter):
        channel = "browser"

        def checkin(self):
            return AdapterResult(result="ok", message="签到成功", detail={"channel": "browser"})

        probe = balance = checkin

    chain = ch.ChainedAdapter(FakeHttp(), [], allow=True, browser_backups=[lambda: FakeBrowser()])
    res = chain.checkin()
    assert res.result == "ok" and res.detail["channel"] == "browser"
    assert res.detail["fallback_from"]["code"] == "710010702"
