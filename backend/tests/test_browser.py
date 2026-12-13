"""P10 浏览器兜底测试：系统浏览器启动、会话、页面内请求、触发判定、通道回退。

不打真实浏览器、不联网：浏览器进程用假 spawn，页面用 StubPage，站点用假自定义平台
模板 + 假 httpx 回放器。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters.browser import BrowserSiteAdapter
from app.adapters.generic import detect_browser_reason
from app.adapters.http import Reply
from app.channels import browser
from app.db import init_db, reset_data
from app.main import app
from app.services import channel_service, host

TEMPLATE = {
    "base_url": "https://site.example.com",
    "headers": {},
    "steps": {
        "probe": {"method": "GET", "path": "/api/user/", "session": [{"path": "code", "eq": 401}]},
        "checkin": {"method": "POST", "path": "/api/sign_in", "body": {"day": "{today}"},
                    "success": [{"path": "code", "eq": 0}]},
        "balance": {"method": "GET", "path": "/api/user/", "points": "data.quota"},
    },
}


class FakeProcess:
    def __init__(self, *args):
        self.returncode = None
        self.pid = 4242


class StubPage:
    """页面替身：按 URL 回响应体，记录导航与请求。"""

    def __init__(self, routes=None, closed=0):
        self.routes = dict(routes or {})
        self.navigations, self.fetched, self.closed = [], [], closed

    def navigate(self, url):
        self.navigations.append(url)

    def eval(self, expression, **kwargs):
        # 表达式里含请求 URL，直接匹配 routes
        for url, payload in self.routes.items():
            if url in expression:
                status, text = payload
                return {"status": status, "text": text, "type": "application/json", "error": False}
        return {"status": 0, "text": "", "type": "", "error": True}

    def close(self):
        self.closed += 1


@pytest.fixture()
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    init_db()
    reset_data()
    return tmp_path


# ---------------------------------------------------------------- 浏览器引擎

def test_exe_candidates_list_windows_paths(monkeypatch):
    import sys
    if sys.platform != "win32":
        pytest.skip("Windows 路径用例")
    candidates = browser.exe_candidates()
    assert any("msedge" in c for c in candidates) and any("chrome" in c for c in candidates)


def test_find_exe_returns_none_without_browser(monkeypatch):
    monkeypatch.setattr(browser, "exe_candidates", lambda: ["/nonexistent/browser"])
    assert browser.find_exe() is None and browser.installed() is False


def test_profile_dir_is_per_account(data_dir):
    assert browser.profile_dir(7) == data_dir / "browser" / "7"


def test_looks_like_challenge():
    assert browser.looks_like_challenge("<html>Just a moment... cdn-cgi/challenge-platform/...")
    assert browser.looks_like_challenge("<script src=//challenges.cloudflare.com/turnstile/...")
    assert browser.looks_like_challenge("Turnstile widget here")
    assert not browser.looks_like_challenge("<html>欢迎回来，今日已签</html>")


def test_fetch_renders_headers_and_json_body():
    page = StubPage()
    expression_holder = {}

    def capture(expression, **kwargs):
        expression_holder["expr"] = expression
        return {"status": 200, "text": "{}", "type": "application/json", "error": False}

    page.eval = capture
    browser.fetch(page, "POST", "https://x.example/api", headers={"X-T": "1"}, json_body={"a": 1})
    expr = expression_holder["expr"]
    assert 'method: "POST"' in expr and "credentials" in expr and "include" in expr
    assert "X-T" in expr and "a" in expr


def test_fetch_reports_page_error_via_browser_error():
    page = StubPage()
    with pytest.raises(browser.BrowserError):
        browser.fetch(page, "GET", "https://x.example/api")


def test_wait_challenge_states():
    page = StubPage({})
    page.eval = lambda expression, **kw: {"challenge": False, "interactive": False, "title": "t"}
    assert browser.wait_challenge(page, timeout=0.1, interval=0.05) == "passed"

    page.eval = lambda expression, **kw: {"challenge": True, "interactive": True, "title": "t"}
    assert browser.wait_challenge(page, timeout=0.1, interval=0.05) == "human"

    page.eval = lambda expression, **kw: {"challenge": True, "interactive": False, "title": "t"}
    assert browser.wait_challenge(page, timeout=0.2, interval=0.05) == "timeout"


def test_open_session_reuses_running_session(monkeypatch, data_dir):
    """已有会话且页面可用时复用，不重复启动浏览器。"""
    monkeypatch.setattr(browser, "find_exe", lambda: "/fake/browser.exe")

    created = []

    # 替换 Browser.open：不真启动，只记一次调用并返回 StubPage
    def fake_open(self, url="about:blank"):
        created.append(url)
        self.page = StubPage()
        self._arm()
        return self.page

    monkeypatch.setattr(browser.Browser, "open", fake_open)

    first = browser.open_session(1)
    again = browser.open_session(1, url="https://x.example/", visible=True)
    assert first is again and len(created) == 1      # 复用，不开第二个
    browser.close_all()


# ---------------------------------------------------------------- 触发判定

def test_detect_browser_reason_three_conditions():
    assert detect_browser_reason(Reply(403, None, "<html>just a moment cdn-cgi/challenge-platform/x")) == "challenge"
    assert detect_browser_reason(Reply(200, None, "<!doctype html><html>登录</html>")) == "html_response"
    assert detect_browser_reason(Reply(200, None, "<html>你好</html>")) == "html_response"
    # 正常的 JSON 不触发
    assert detect_browser_reason(Reply(200, {"code": 0}, '{"code":0}')) == ""
    assert detect_browser_reason(Reply(401, {"code": 401}, '{"code":401}')) == ""


# ---------------------------------------------------------------- 浏览器适配器

def make_browser_adapter(page, account_id=1, dry_run=False):
    return BrowserSiteAdapter(template=TEMPLATE, platform_key="custom", platform_name="自建站点",
                              account_id=account_id, page=page, dry_run=dry_run)


def test_browser_adapter_probe_checkin_balance_with_fake_page():
    page = StubPage({
        "https://site.example.com/api/user/": (200, '{"code":0,"data":{"quota":100}}'),
        "https://site.example.com/api/sign_in": (200, '{"code":0,"msg":"ok"}'),
    })
    adapter = make_browser_adapter(page)
    probe = adapter.probe()
    assert probe.result == "ok" and probe.points_after == 100
    # 注入页面：probe 后不清，checkin 可以继续用同一页面
    checkin = adapter.checkin()
    assert checkin.result == "ok"
    balance = adapter.balance()
    assert balance.result == "ok" and balance.points_after == 100


def test_browser_adapter_no_session_says_login_required():
    page = StubPage({"https://site.example.com/api/user/": (401, '{"code":401}')})
    adapter = make_browser_adapter(page)
    result = adapter.probe()
    assert result.result == "no_session" and result.code == "browser_login_required"


def test_browser_adapter_releases_session_after_action():
    page = StubPage({})
    adapter = BrowserSiteAdapter(template=TEMPLATE, account_id=5, page=page)
    adapter.probe()
    assert browser.close_session(5) is False        # 注入的页面不产生会话，也没有会话可关


def test_browser_adapter_without_account_id_raises(monkeypatch, data_dir):
    adapter = BrowserSiteAdapter(template=TEMPLATE, account_id=None, page=None)
    with pytest.raises(browser.BrowserError, match="没有绑定账号"):
        adapter._ensure_page()


def test_browser_adapter_release_after_failure(monkeypatch, data_dir):
    sessions_closed = []
    monkeypatch.setattr(browser, "close_session", lambda account_id: sessions_closed.append(account_id) or True)
    page = StubPage({"https://site.example.com/api/user/": (500, "boom")})
    adapter = BrowserSiteAdapter(template=TEMPLATE, account_id=3, page=page, owned_page=True)
    adapter._ensure_page = lambda: page              # 注入页面，但仍视为自己管会话
    result = adapter.probe()
    assert result.result == "failed"
    assert sessions_closed == [3]                    # 失败也要放掉会话


def test_browser_adapter_dry_run_sends_no_write():
    page = StubPage({"https://site.example.com/api/sign_in": (200, '{"code":0}')})
    adapter = make_browser_adapter(page, dry_run=True)
    result = adapter.checkin()
    assert result.result == "dry_run"


# ---------------------------------------------------------------- 通道选择

def test_options_include_browser_for_templated_platform(monkeypatch):
    from app.adapters import registry
    monkeypatch.setattr(registry, "custom_keys", lambda: {"mynet"})
    from app.adapters.factory import custom_template
    monkeypatch.setattr(channel_service, "custom_template", lambda platform: TEMPLATE if platform == "mynet" else None)
    monkeypatch.setattr(browser, "installed", lambda: True)
    monkeypatch.setattr(host, "capable", lambda name: name in ("http", "browser_fallback", "cdp", "rpc"))
    items = {o["key"]: o for o in channel_service.options("mynet")}
    assert items["browser"]["available"] is True


def test_options_browser_unavailable_without_exe(monkeypatch):
    from app.adapters import registry
    monkeypatch.setattr(registry, "custom_keys", lambda: {"mynet"})
    from app.adapters.factory import custom_template
    monkeypatch.setattr(channel_service, "custom_template", lambda platform: TEMPLATE)
    monkeypatch.setattr(browser, "installed", lambda: False)
    monkeypatch.setattr(host, "capable", lambda name: True)
    items = {o["key"]: o for o in channel_service.options("mynet")}
    assert items["browser"]["available"] is False and "Chrome" in items["browser"]["reason"]


def test_check_choice_accepts_browser(monkeypatch):
    from app.adapters import registry
    from app.adapters.factory import custom_template
    monkeypatch.setattr(registry, "custom_keys", lambda: {"mynet"})
    monkeypatch.setattr(channel_service, "custom_template", lambda platform: TEMPLATE)
    monkeypatch.setattr(browser, "installed", lambda: True)
    channel_service.check_choice("mynet", "browser")


def test_chained_adapter_switches_to_browser_on_needs_browser(monkeypatch):
    """HTTP 认出 needs_browser（质询页）时，ChainedAdapter 要切到浏览器备用通道。"""
    from app.adapters.base import AdapterResult, BaseAdapter

    class FakeHttp(BaseAdapter):
        channel = "http"

        def probe(self):
            return AdapterResult(result="failed", code="challenge", needs_browser=True,
                                 message="人机验证页")

        checkin = balance = probe

    class FakeBrowser(BaseAdapter):
        channel = "browser"
        account_id = 1

        def probe(self):
            return AdapterResult(result="ok")

        checkin = balance = probe

    chain = channel_service.ChainedAdapter(FakeHttp(), [], allow=True, browser_backups=[lambda: FakeBrowser()])
    result = chain.probe()
    assert result.result == "ok" and result.detail["channel"] == "browser"
    assert result.detail["fallback_from"]["code"] == "challenge"


def test_chained_adapter_browser_switch_does_not_need_fallback_switch():
    """needs_browser 与「HTTP 走不通时改走客户端」开关无关：浏览器通道只在模板平台加。"""
    from app.adapters.base import AdapterResult, BaseAdapter

    class FakeHttp(BaseAdapter):
        channel = "http"

        def probe(self):
            return AdapterResult(result="failed", code="html_response", needs_browser=True)

        checkin = balance = probe

    class FakeBrowser(BaseAdapter):
        channel = "browser"

        def probe(self):
            return AdapterResult(result="ok")

        checkin = balance = probe

    chain = channel_service.ChainedAdapter(FakeHttp(), [], allow=False, browser_backups=[lambda: FakeBrowser()])
    assert chain.probe().result == "ok"


def test_build_preferred_browser_returns_browser_adapter(monkeypatch, data_dir):
    from app.adapters import registry
    monkeypatch.setattr(registry, "custom_keys", lambda: {"mynet"})
    monkeypatch.setattr(channel_service, "custom_template", lambda platform: TEMPLATE)
    monkeypatch.setattr(browser, "installed", lambda: True)
    monkeypatch.setattr(host, "capable", lambda name: True)
    monkeypatch.setattr(host, "flag", lambda name: False)
    db.insert("accounts", {"platform": "mynet", "alias": "自建", "status": "active",
                           "credential_ref": security.encrypt("{}"), "created_at": db.now(),
                           "channel": "browser"})
    adapter = channel_service.build(db.one("SELECT * FROM accounts"))
    assert isinstance(adapter, BrowserSiteAdapter) and adapter.channel == "browser"


# ---------------------------------------------------------------- 接口

@pytest.fixture()
def api(data_dir):
    with TestClient(app) as client:
        yield client


def test_browser_status_endpoint(api):
    response = api.get("/api/browser/status?account_id=3")
    payload = response.json()
    assert payload["account_id"] == 3 and payload["supported"] is True
    assert payload["running"] is False and "profile_exists" in payload


def test_browser_status_requires_account_id(api):
    response = api.get("/api/browser/status")
    payload = response.json()
    assert payload["account_id"] == 0 and payload["running"] is False


def test_browser_close_without_session(api):
    response = api.post("/api/browser/close", json={"account_id": 9})
    assert response.json()["ok"] is True


def test_browser_close_requires_account_id(api):
    assert api.post("/api/browser/close", json={}).status_code == 422


def test_browser_login_without_template_rejected(api, data_dir):
    account_id = db.insert("accounts", {"platform": "doubao", "alias": "无模板", "status": "active",
                                        "credential_ref": "", "created_at": db.now()})
    response = api.post("/api/browser/login", json={"account_id": account_id})
    assert response.status_code == 422 and "模板" in response.json()["detail"]


def test_browser_login_no_exe_rejected(api, monkeypatch):
    monkeypatch.setattr(browser, "installed", lambda: False)
    db.insert("custom_platforms", {"key": "mynet", "name": "自建", "fields": "[]", "template": json.dumps(TEMPLATE),
                                   "created_at": db.now()})
    db.insert("accounts", {"platform": "mynet", "alias": "自建号", "status": "active",
                           "credential_ref": "", "created_at": db.now()})
    response = api.post("/api/browser/login", json={"account_id": 1})
    assert response.status_code == 422 and "Chrome" in response.json()["detail"]
