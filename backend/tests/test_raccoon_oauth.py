"""小浣熊：浏览器 OAuth 回环登录 + 滑块 / 风控口径的测试。

全部本地：OAuth 回调用一次 127.0.0.1 回环请求模拟，平台响应用回放器；不真实登录、不签到、不打开浏览器。
对照的开源实现行号写在 app/logins/raccoon.py 的模块注释里（magpie 的 opencode-raccoon-auth/index.mjs）。
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import Fake

from app import db, security
from app.adapters.base import AdapterResult, retryable
from app.adapters.factory import get_adapter
from app.db import init_db, reset_data
from app.logins.base import FAILED, OK, LoginError
from app.logins.raccoon import RaccoonLoginFlow
from app.services import channel_service, checkin_service as cs, login_service, result_state, xhx_desktop

# 回放路由（Fake 按 (方法, 路径) 认，查询串单独给）
TOKEN = ("POST", "/api/web/auth/v1/login_with_authorization_code")
ME = ("GET", "/api/web/auth/v1/user_info")
SETTING = ("GET", "/api/web/office/v3/setting_info")
GRANT = ("POST", "/api/web/desktop/v1/login/points/grant")
BALANCE = ("GET", "/api/web/points/v1/balance")
BILLS = ("GET", "/api/web/points/v2/bills")
CLAIM_URL = "https://www.xiaohuanxiong.com/work"
ACCESS = "eyJhbGciOiJub25lIn0.eyJzdWIiOiI0MiJ9.sig"
NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


@pytest.fixture(autouse=True)
def no_probe(monkeypatch):
    # 登录成功后接口会顺带"测试连接"，那要连真实平台：这里一律换成固定结果（同 test_login.py 的做法）
    monkeypatch.setattr(login_service.creds, "probe_account",
                        lambda account_id: {"ok": True, "result": "ok", "message": "登录态正常", "data": {}})


def visit(url: str) -> str:
    """模拟浏览器：把回调打到本机监听端口上。"""
    with NO_PROXY.open(url, timeout=5) as resp:
        return resp.read().decode("utf-8")


def query_of(url: str) -> dict:
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))


def redirect_port(url: str) -> int:
    return urllib.parse.urlsplit(query_of(url)["redirect"]).port


def setting_body(status: str, points: int = 300, enabled: bool = True) -> dict:
    return {"code": 0, "data": {"daily_point_claim": {"enabled": enabled, "status": status, "points": points}}}


def balance_body(points: int = 300) -> dict:
    return {"code": 0, "data": {"available_points": points, "daily_points": points, "monthly_points": 0,
                                "reward_points": 0, "topup_points": 0}}


def xhx(fake, cookie="raccoon_token=" + ACCESS):
    return get_adapter("xiaohuanxiong", credential=json.dumps({"cookie": cookie}), transport=fake)


# ---------------------------------------------------------------- ① 回环登录

def test_oauth_loopback_login_writes_credential_and_probe_ok(monkeypatch):
    """授权页 → 本机回环回调 → 换 token → 凭据落库 + 探活 ok（全程 mock）。"""
    fake = Fake({TOKEN: [(200, {"code": 0, "data": {"access_token": ACCESS, "refresh_token": "rt-1"}})],
                 ME: [(200, {"code": 0, "data": {"id": 42, "name": "浣熊"}})]})
    monkeypatch.setattr(login_service, "RaccoonLoginFlow",
                        lambda *a, **k: RaccoonLoginFlow(transport=fake, open_browser=lambda url: None))

    info = login_service.start("xiaohuanxiong")
    url = info["url"]
    query = query_of(url)
    # 授权参数对照 magpie :2158-2166 / :2288-2292：login_source=desktop、appname、64 位 hex state、回环 redirect
    assert urllib.parse.urlsplit(url).path == "/code/authorize"
    assert (query["login_source"], query["appname"]) == ("desktop", "办公小浣熊客户端")
    assert len(query["state"]) == 64 and set(query["state"]) <= set("0123456789abcdef")
    assert query["desktop_callback"] == "loopback"
    port = redirect_port(url)
    assert query["redirect"] == f"http://127.0.0.1:{port}/auth/callback"

    body = visit(f"http://127.0.0.1:{port}/auth/callback?code=CODE1&state={query['state']}")
    assert "登录成功" in body

    result = login_service.status(info["session_id"])
    assert result["status"] == OK, result
    assert result["probe"]["ok"] is True                     # 探活 ok

    row = db.one("SELECT * FROM accounts WHERE platform = 'xiaohuanxiong'")
    assert row is not None and row["alias"] == "浣熊"
    cred = json.loads(security.decrypt(row["credential_ref"]))
    assert cred["cookie"] == "raccoon_token=" + ACCESS        # access_token 就是 raccoon_token
    assert (cred["uid"], cred["source"], cred["refreshToken"]) == ("42", "oauth_loopback", "rt-1")
    assert fake.paths() == [TOKEN[1], ME[1]]


# ---------------------------------------------------------------- ② 失败文案

def test_login_state_mismatch_and_timeout_have_clear_messages():
    flow = RaccoonLoginFlow(transport=Fake({}), open_browser=lambda url: None)
    flow.start()
    try:
        # 粘贴来的回调链接 state 与本次不一致：明确拒绝，不拿别的会话的链接去换 token
        with pytest.raises(LoginError) as bad_paste:
            flow.submit("office-raccoon://auth/callback?code=c1&state=" + "0" * 64)
        assert "state" in str(bad_paste.value) and "不一致" in str(bad_paste.value)

        port = flow.port
        with pytest.raises(urllib.error.HTTPError) as bad_hit:
            visit(f"http://127.0.0.1:{port}/auth/callback?code=c1&state={'1' * 64}")
        assert bad_hit.value.code == 400
        told = flow.poll()
        assert told["status"] == FAILED and "state" in told["message"] and "不一致" in told["message"]
    finally:
        flow.close()

    # 超时：等待窗口给到已经过点（Windows 上 time.time() 只有约 15 毫秒精度，wait=0 可能刚好相等）
    late = RaccoonLoginFlow(transport=Fake({}), open_browser=lambda url: None, wait=-1)
    told = late.poll()
    assert told["status"] == FAILED and "超时" in told["message"] and "重新发起" in told["message"]
    late.close()


# ---------------------------------------------------------------- ③ 签到路径不变
class StubRaccoon:
    """只做通道打桩：checkin 结果由用例给定，其余按真适配器的形状回。"""

    platform_name = "办公小浣熊"
    platform_key = "xiaohuanxiong"

    def __init__(self, checkin_result):
        self.checkin_result = checkin_result
        self.seen = []

    def probe(self):
        return AdapterResult(result="ok", message="登录态正常", detail={"uid": "42", "username": "浣熊"})

    def balance(self):
        return AdapterResult(result="ok", points_before=300, points_after=300, message="余额查询成功：300",
                             detail={"points": 300})

    def daily_state(self):
        return {"enabled": True, "claimed": True, "status": "claimed", "points": 300}

    def checkin(self):
        self.seen.append("checkin")
        return self.checkin_result


@pytest.mark.parametrize("code", ["captcha_required", "manual_claim"])
def test_checkin_path_still_uses_client_grant_channel(monkeypatch, code):
    """滑块码也一样：先经官方客户端点「领取积分」真实发放，不因新登录退化成只提示不代领。"""
    aid = db.insert("accounts", {"platform": "xiaohuanxiong", "alias": "小浣熊", "status": "active",
                                  "created_at": db.now()})
    stub = StubRaccoon(AdapterResult(result="manual", code=code, message="需人工（阿里云滑块）：今日仍待领取",
                                     detail={"points": 300, "status": "claimable"}))
    monkeypatch.setattr(channel_service, "build", lambda a, dry_run=False: stub)
    called = []

    def client_claim(adapter, info=None):
        called.append(dict(info or {}))
        return {"ok": True, "code": "desktop_claimed", "points": 300,
                "message": "经官方桌面客户端领取每日积分 +300"}

    monkeypatch.setattr(xhx_desktop, "claim_daily_points", client_claim)

    out = cs.run_checkin(aid)
    assert called, "滑块 / 待领取场景必须仍然调官方客户端的领取通道"
    assert out["result"] == "ok" and out["message"].find("客户端") >= 0
    detail = db.loads(db.one("SELECT detail_json FROM checkin_records ORDER BY id DESC LIMIT 1")["detail_json"], {})
    assert detail["channel"] == "cdp" and detail["source"] == "platform_client"


# ---------------------------------------------------------------- ④ 滑块 = 需人工

def test_captcha_scenario_is_manual_not_failed():
    fake = Fake({SETTING: [(200, setting_body("claimable"))],
                 GRANT: [(200, {"code": 0, "data": {"granted": False, "popup": None}})],
                 BALANCE: [(200, balance_body())],
                 BILLS: [(200, {"code": 0, "data": {"items": [], "next_cursor": None}})]})
    res = xhx(fake).checkin()
    assert (res.result, res.code) == ("manual", "captcha_required")
    assert "需人工（滑块）" in res.message and CLAIM_URL in res.message
    assert res.detail["captcha"] == "aliyun_slider" and res.detail["claim_url"] == CLAIM_URL
    # 不是失败：不进连续失败计数 / 不排补跑阶梯，也不能被当成已领
    assert result_state.is_failure(res.result, res.code) is False
    assert result_state.outcome_of(res.result, res.code) == result_state.OUTCOME_PARTIAL
    assert retryable(res.result, res.code) is False


# ---------------------------------------------------------------- ⑤ 风控码

def test_risk_codes_200109_and_200114_map_to_restricted_with_platform_text():
    said = "检测到异常调用或非官方客户端访问，账号已临时限制使用，限制将在几小时后自动解除，期间不支持提前恢复"
    fake = Fake({BALANCE: [(429, {"code": 200109, "message": said})]})
    res = xhx(fake).balance()
    assert (res.result, res.code, res.session_valid) == ("restricted", "200109", True)
    assert said in res.message                       # 平台原文保留
    assert "风控" in res.message and "几小时后自动解除" in res.message

    fake = Fake({BALANCE: [(403, {"code": 200114, "message": "非官方客户端访问被拒绝"})]})
    res = xhx(fake).balance()
    assert (res.result, res.code) == ("restricted", "200114")
    assert "非官方客户端访问被拒绝" in res.message and "官方客户端" in res.message
    # 403 带风控码不能被当成「会话失效」：那会去续期重试，等于给已标记的账号再记一次异常调用
    assert res.session_valid is True and str(res.message).find("会话已失效") < 0
