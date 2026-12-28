"""F07「会话即额度」站点适配器测试：小米 MiMo / LongCat / Meoo / Token Harbor / River AI / 办公小浣熊 / WPS 灵犀。

接口形状来自 techysy/CreditDaddy 的 cookieSites.js 与各客户端模块（只取事实），全部本地回放、不联网；
匿名实测到的真实失败形态（302 / 307 / 401 / 200+全空）也在 Fake 里回放。
"""
import json
import os
from datetime import datetime, timedelta, timezone

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

from helpers import Fake  # noqa: E402

from app import config  # noqa: E402
from app.adapters import registry, session_quota  # noqa: E402
from app.adapters.factory import REAL_ADAPTERS, get_adapter  # noqa: E402

COOKIE = "session=abc123; theme=dark"


def make(key, fake, cookie=COOKIE):
    return get_adapter(key, credential=json.dumps({"cookie": cookie}), transport=fake)


# ---------------------------------------------------------------- 小米 MiMo

MIMO_PROFILE = ("GET", "/api/v1/userProfile")
MIMO_BALANCE = ("GET", "/api/v1/balance")


def test_mimo_probe_and_balance_use_cookie_and_userid_referer():
    fake = Fake({MIMO_PROFILE: [(200, {"code": 0, "data": {"userId": "u-1", "userName": "mimo"}})],
                 MIMO_BALANCE: [(200, {"code": 0, "data": {"availableBalance": "12.6", "cashBalance": 10,
                                                          "giftBalance": 2.6}})]})
    adapter = make("mimo", fake)
    probe = adapter.probe()
    assert probe.result == "ok" and probe.detail == {"uid": "u-1", "username": "mimo"}
    assert fake.headers(0)["cookie"] == COOKIE
    res = adapter.balance()
    assert res.result == "ok" and (res.points_before, res.points_after) == (13, 13)
    detail = res.detail
    assert detail["points_exact"] == 12.6 and detail["cash"] == 10 and detail["voucher"] == 2.6
    assert detail["unit"] == "元" and "充值 10" in res.message and "赠送 2.6" in res.message
    assert f"userId=u-1" in fake.headers(2)["referer"]          # 第 3 个请求：余额（带 userId 的 Referer）


def test_mimo_auth_failures_and_missing_balance():
    # 匿名实测：假 Cookie 时两个接口都回 302 重定向到登录
    fake = Fake({MIMO_PROFILE: [(302, "<html>302 Found</html>")]})
    res = make("mimo", fake).probe()
    assert (res.result, res.session_valid, res.code) == ("no_session", False, "302")
    assert "platform.xiaomimimo.com" in res.message
    fake = Fake({MIMO_PROFILE: [(401, {})]})
    assert make("mimo", fake).probe().result == "no_session"
    fake = Fake({MIMO_PROFILE: [(200, {"data": {"name": "没有 uid"}})]})
    assert make("mimo", fake).probe().result == "failed"
    fake = Fake({MIMO_PROFILE: [(200, {"data": {"userId": "u-1"}})],
                 MIMO_BALANCE: [(200, {"data": {"other": 1}})]})
    res = make("mimo", fake).balance()
    assert res.result == "failed" and res.code == "no_credits"
    # 余额阶段 302：先慢一步的 profile 成功，balance 重定向 → no_session
    fake = Fake({MIMO_PROFILE: [(200, {"data": {"userId": "u-1"}})], MIMO_BALANCE: [(302, "")]})
    assert make("mimo", fake).balance().result == "no_session"


# ---------------------------------------------------------------- LongCat

LC_SUMMARY = ("POST", "/api/pay/quota/metering/token-packs/summary")
LC_ME = ("GET", "/api/v1/user-current")


def test_longcat_probe_uses_user_current_and_detects_logged_out_200():
    fake = Fake({LC_ME: [(200, {"code": 0, "message": "success",
                                "data": {"userId": 42, "name": "猫猫", "email": "a@b.c", "loginStatus": 1}})]})
    res = make("longcat", fake).probe()
    assert res.result == "ok" and res.detail["uid"] == "42" and "猫猫" in res.message
    # 匿名实测：未登录时 user-current 是 200 + code 0 + loginStatus 0 + 全空
    fake = Fake({LC_ME: [(200, {"code": 0, "message": "success",
                                "data": {"userId": None, "uid": None, "name": None, "email": None,
                                         "loginStatus": 0}})]})
    res = make("longcat", fake).probe()
    assert (res.result, res.session_valid) == ("no_session", False)


def test_longcat_balance_parses_lots_sorts_filters_and_reports_expiries():
    lot_a = {"status": "ACTIVE", "remainingToken": 600, "totalToken": 1000, "consumedToken": 400,
             "expireTime": "2027-01-05 01:00:00", "consumeOrder": 2, "grantCategory": "赠送", "source": "活动"}
    lot_b = {"status": "ACTIVE", "remainingToken": 250.6, "totalToken": 500, "consumedToken": 249.4,
             "expireTime": "2027-01-05 23:59:59", "consumeOrder": 1, "grantCategory": "购买", "source": "充值"}
    lots = [
        lot_a, lot_b,
        {"status": "EXPIRED", "remainingToken": 99, "totalToken": 99, "expireTime": "2026-01-01 00:00:00"},
        {"status": "ACTIVE", "remainingToken": "bad", "totalToken": 10},
    ]
    fake = Fake({LC_SUMMARY: [(200, {"code": 0, "data": {"currentLot": lot_b, "otherLots": [lot_a, lots[2], lots[3]]}})]})
    adapter = make("longcat", fake)
    res = adapter.balance()
    assert res.result == "ok"
    assert res.points_after == 851 and res.detail["total_points"] == 1500 and res.detail["used_points"] == 649.4
    packages = res.detail["packages"]
    assert [p["package_type"] for p in packages] == ["购买", "赠送"]          # 按 consumeOrder 排
    assert packages[0]["left"] == 250.6 and packages[0]["expire_at"] == "2027-01-05"
    assert packages[0]["unit"] == "Token" and packages[0]["status"] == "active"
    assert res.detail["expiries"] == [{"expire_at": "2027-01-05", "points": 851}]
    assert fake.requests[0][0] == "POST" and json.loads(fake.requests[0][4]) == {}
    assert fake.headers(0)["m-appkey"] == "fe_com.sankuai.friday.longcat.platform"
    assert fake.headers(0)["x-requested-with"] == "XMLHttpRequest"


def test_longcat_balance_auth_and_structure_errors():
    fake = Fake({LC_SUMMARY: [(401, {"code": 401, "msg": "用户未登录，请先登录", "data": None})]})
    res = make("longcat", fake).balance()
    assert (res.result, res.code) == ("no_session", "401")
    fake = Fake({LC_SUMMARY: [(200, {"code": 401, "msg": "用户未登录"})]})
    assert make("longcat", fake).balance().result == "no_session"
    fake = Fake({LC_SUMMARY: [(200, {"code": 0, "data": None})]})
    res = make("longcat", fake).balance()
    assert res.result == "failed" and res.code == "no_data"
    # 全部耗尽：data 里 currentLot=null、otherLots=[] → 余额 0 包 0 个，不算错
    fake = Fake({LC_SUMMARY: [(200, {"code": 0, "data": {"currentLot": None, "otherLots": []}})]})
    res = make("longcat", fake).balance()
    assert res.result == "ok" and res.points_after == 0 and res.detail["packages"] == []
    assert res.detail["expiries"] == []


# ---------------------------------------------------------------- Meoo 秒悟

MEOO_ME = ("GET", "/api/v1/user/me")
MEOO_ENT = ("GET", "/api/mc/entitlement/get")


def test_meoo_probe_and_200_null_is_logged_out():
    fake = Fake({MEOO_ME: [(200, {"success": True, "data": {"user_id": "u-9"}})]})
    res = make("meoo", fake).probe()
    assert res.result == "ok" and res.detail == {"uid": "u-9"}
    # 匿名实测：未登录时 user/me 是 200 + success true + data null + redirectUrl
    fake = Fake({MEOO_ME: [(200, {"success": True, "data": None,
                                  "redirectUrl": "http://meoo.com/api/auth/login_redirect?redirect=%2F"})]})
    res = make("meoo", fake).probe()
    assert (res.result, res.session_valid) == ("no_session", False)


def test_meoo_balance_grants_expiries_and_ignores_placeholder_dates():
    body = {"success": True, "data": {
        "planCode": "Free",
        "benefits": [{"typeCode": "daily_login", "quota": 2000}],
        "userPointInfo": {"account": {"availableBalance": "2000"}, "activeGrants": [
            {"sourceType": "DAILY_LOGIN", "grantDetails": [
                {"remainingAmount": 1500, "grantAmount": 2000, "effectiveDate": "2026-12-22T00:00:00+08:00",
                 "expiresDate": "2026-12-29T00:00:00+08:00"},
                {"remainingAmount": 500, "grantAmount": 500, "expiresDate": "9999-12-31"}]},
            {"sourceType": "INVITE_REWARD", "remainingAmount": 100, "grantAmount": 300}]}}}
    fake = Fake({MEOO_ENT: [(200, body)]})
    res = make("meoo", fake).balance()
    assert res.result == "ok" and (res.points_before, res.points_after) == (2000, 2000)
    detail = res.detail
    assert detail["points_exact"] == 2000 and detail["plan"] == "Meoo free"
    assert detail["daily_login_quota"] == 2000 and detail["is_subscribed"] is False
    packages = detail["packages"]
    assert [(p["package_type"], p["left"], p["total"], p["expire_at"]) for p in packages] == [
        ("每日首登", 1500, 2000, "2026-12-29"),
        ("每日首登", 500, 500, ""),          # 9999 年占位不是真到期日
        ("邀请奖励", 100, 300, "")]
    assert packages[0]["start_at"] == "2026-12-22" and packages[0]["unit"] == "秒悟积分"
    assert detail["expiries"] == [{"expire_at": "2026-12-29", "points": 1500}]


def test_meoo_auth_errors_and_failures():
    fake = Fake({MEOO_ENT: [(401, {"success": False, "error": {"code": "NEED_LOGIN", "message": "未登录"},
                                   "errCode": "NEED_LOGIN", "data": {}})]})
    res = make("meoo", fake).balance()
    assert (res.result, res.code) == ("no_session", "401")
    fake = Fake({MEOO_ENT: [(200, {"success": False, "errCode": "LOGIN_INVALID", "data": {}})]})
    assert make("meoo", fake).balance().result == "no_session"
    fake = Fake({MEOO_ENT: [(200, {"success": False, "errMsg": "系统繁忙", "data": None})]})
    res = make("meoo", fake).balance()
    assert res.result == "failed" and "系统繁忙" in res.message
    fake = Fake({MEOO_ENT: [(200, {"success": True, "data": {"userPointInfo": {"account": {}}}})]})
    res = make("meoo", fake).balance()
    assert res.result == "failed" and res.code == "no_credits"


# ---------------------------------------------------------------- Token Harbor

TH_DASH = ("GET", "/dashboard")


def _th_html(used=37, reset="Resets in 2h 15m"):
    return (f"<html><body><script>self.__next_f.push([1,\"userEmail\\\":\\\"dev@example.com\\\"\"])</script>"
            f"<div>Free allowance</div><div>{used}% used</div><div>{reset}</div></body></html>")


def test_tokenharbor_parses_percent_reset_and_reports_remaining():
    fake = Fake({TH_DASH: [(200, _th_html())]})
    adapter = make("tokenharbor", fake)
    res = adapter.balance()
    assert res.result == "ok" and (res.points_before, res.points_after) == (63, 63)
    detail = res.detail
    assert detail["used_percent"] == 37 and detail["remaining_percent"] == 63 and detail["unit"] == "%"
    assert "剩余 63%（已用 37%）" in res.message
    reset_at = datetime.strptime(detail["reset_at"], "%Y-%m-%d %H:%M")
    now = config.now()
    assert timedelta(hours=2, minutes=14) <= reset_at - now <= timedelta(hours=2, minutes=16)
    assert fake.headers(0)["cookie"] == COOKIE and "text/html" in fake.headers(0)["accept"]
    assert "Chrome/136" in fake.headers(0)["user-agent"]
    probe = adapter.probe()
    assert probe.result == "ok" and probe.detail.get("email", "").endswith("dev@example.com")


def test_tokenharbor_fallbacks_and_failures():
    assert session_quota.TokenHarborAdapter.parse_used_percent(_th_html(used=85, reset="Resets in 1d")) == 85
    # 兜底正则：Free allowance 后面第一个百分比，没有 used / of total 字样
    html = "<p>Free allowance</p><p>83% remaining</p>"
    assert session_quota.TokenHarborAdapter.parse_used_percent(html) == 83
    assert session_quota.TokenHarborAdapter.parse_used_percent("<html>nothing</html>") is None
    assert session_quota.TokenHarborAdapter.parse_reset_offset("Resets in 3d 4h") == timedelta(days=3, hours=4)
    assert session_quota.TokenHarborAdapter.parse_reset_offset("Resets in 0m") is None
    # 页面里有 Free allowance 但没有百分比：探针算登录正常，余额如实报失败（不编）
    fake = Fake({TH_DASH: [(200, "<div>Free allowance</div><div>loading…</div>")]})
    adapter = make("tokenharbor", fake)
    assert adapter.probe().result == "ok"
    res = adapter.balance()
    assert res.result == "failed" and res.code == "no_quota"
    # 匿名实测：307 JSON 重定向到 /login → 会话失效
    fake = Fake({TH_DASH: [(307, {"redirect": "/login?next=%2Fdashboard", "status": "307"})]})
    assert make("tokenharbor", fake).balance().result == "no_session"
    # 被挡到登录页（没有标记、页面主题是登录）
    fake = Fake({TH_DASH: [(200, "<html><body><h1>Sign in to Token Harbor</h1></body></html>")]})
    res = make("tokenharbor", fake).probe()
    assert res.result == "no_session"
    fake = Fake({TH_DASH: [(200, "<html><body>maintenance</body></html>")]})
    res = make("tokenharbor", fake).probe()
    assert res.result == "failed" and res.code == "no_marker"


# ---------------------------------------------------------------- River AI

RV_BILL = ("GET", "/api/billing/account")


def test_river_balance_uses_cookie_direct_and_parses_usd():
    fake = Fake({RV_BILL: [(200, {"data": {"balance_usd": 12.6}})]})
    adapter = make("river", fake)
    res = adapter.balance()
    assert res.result == "ok" and (res.points_before, res.points_after) == (13, 13)
    assert res.detail["points_exact"] == 12.6 and res.detail["unit"] == "美元" and "$12.6" in res.message
    assert fake.headers(0)["cookie"] == COOKIE and "Authorization" not in fake.headers(0)
    assert fake.headers(0)["referer"] == "https://console.river.ai/billing"
    probe = make("river", Fake({RV_BILL: [(200, {"data": {"balance_usd": 25}})]})).probe()
    assert probe.result == "ok" and probe.detail["points"] == 25
    # 平铺与兜底字段名
    assert session_quota.RiverAdapter.parse_balance({"balance_usd": 5}) == 5
    assert session_quota.RiverAdapter.parse_balance({"data": {"available_balance_usd": "0.5"}}) == 0.5


def test_river_auth_failures_and_missing_field():
    fake = Fake({RV_BILL: [(401, {"error": "unauthorized", "message": "authentication required"})]})
    res = make("river", fake).balance()
    assert (res.result, res.session_valid, res.code) == ("no_session", False, "401")
    assert "console.river.ai" in res.message
    fake = Fake({RV_BILL: [(200, {"data": {"other": 1}})]})
    res = make("river", fake).balance()
    assert res.result == "failed" and res.code == "no_credits"


# ---------------------------------------------------------------- 公共约定

def test_all_five_are_registered_readonly_and_never_write_on_checkin():
    fakes = {
        "mimo": Fake({MIMO_PROFILE: [(200, {"data": {"userId": "u"}})]}),
        "longcat": Fake({LC_ME: [(200, {"code": 0, "data": {"userId": 1, "loginStatus": 1}})]}),
        "meoo": Fake({MEOO_ME: [(200, {"success": True, "data": {"user_id": "u"}})]}),
        "tokenharbor": Fake({TH_DASH: [(200, _th_html())]}),
        "river": Fake({RV_BILL: [(200, {"data": {"balance_usd": 1}})]}),
    }
    for key, fake in fakes.items():
        assert key in REAL_ADAPTERS
        entry = registry.PLATFORMS[key]
        assert entry["tier"] == "A" and entry["editions"]
        assert all(edition.get("checkin") is False for edition in entry["editions"].values())
        assert entry["fields"][0]["key"] == "cookie" and entry["fields"][0]["secret"] is True
        adapter = make(key, fake)
        assert adapter.capabilities == ("probe", "balance")
        res = adapter.checkin()
        assert res.result == "unsupported" and res.code == "unsupported"
        assert fake.requests == []                                  # 签到不发任何请求


def test_missing_cookie_is_credential_error_and_longcat_points_detail_works():
    fresh = get_adapter("longcat", credential=json.dumps({"cookie": "   "}), transport=Fake({}))
    res = fresh.probe()
    assert res.result == "failed" and res.code == "no_credential" and "缺少 cookie" in res.message

    fake = Fake({LC_SUMMARY: [(200, {"code": 0, "data": {
        "currentLot": {"status": "ACTIVE", "remainingToken": 300, "totalToken": 500, "consumedToken": 200,
                       "expireTime": "2027-02-01 00:00:00", "consumeOrder": 1, "grantCategory": "购买",
                       "source": "充值"}, "otherLots": []}})]})
    detail = make("longcat", fake).points_detail(days=7, limit=5)
    assert detail["ok"] is True
    assert detail["balance"]["points"] == 300 and detail["balance"]["points_exact"] == 300
    assert detail["packages_supported"] is True and detail["active_package_count"] == 1
    assert detail["expiries"] == [{"expire_at": "2027-02-01", "points": 300}]


# ---------------------------------------------------------------- 办公小浣熊（只读）

XHX_ME = ("GET", "/api/web/auth/v1/user_info")
XHX_BAL = ("GET", "/api/web/points/v1/balance")


def test_xiaohuanxiong_extracts_raccoon_token_and_reads_balance():
    cookie = "theme=dark; raccoon_token=tok%2Eabc.def; other=1"
    fake = Fake({XHX_ME: [(200, {"code": 0, "data": {"id": 42, "name": "浣熊"}})],
                 XHX_BAL: [(200, {"code": 0, "data": {
                     "available_points": "1234.6", "daily_points": 10, "monthly_points": 100,
                     "reward_points": 24.6, "topup_points": 1100, "topup_frozen": 5}})]})
    adapter = make("xiaohuanxiong", fake, cookie=cookie)
    probe = adapter.probe()
    assert probe.result == "ok" and probe.detail == {"uid": "42", "username": "浣熊"}
    # API 在裸域 xiaohuanxiong.com，Token 从 Cookie 的 raccoon_token 取出来拼 Bearer（URL 解码一次）
    assert fake.requests[0][1] == "xiaohuanxiong.com"
    assert fake.headers(0)["authorization"] == "Bearer tok.abc.def"
    assert fake.headers(0)["x-raccoon-language"] == "zh"
    res = adapter.balance()
    assert res.result == "ok" and (res.points_before, res.points_after) == (1235, 1235)
    detail = res.detail
    assert detail["points_exact"] == 1234.6 and detail["unit"] == "积分"
    assert detail["buckets"] == {"daily": 10.0, "monthly": 100.0, "reward": 24.6, "topup": 1100.0}
    assert detail["topup_frozen"] == 5 and "加油包 1100" in res.message
    # 整串本身就是裸 JWT 的凭据也认
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig"
    fake = Fake({XHX_ME: [(200, {"code": 0, "data": {"uid": "u-jwt"}})]})
    assert make("xiaohuanxiong", fake, cookie=jwt).probe().result == "ok"
    assert fake.headers(0)["authorization"] == f"Bearer {jwt}"


def test_xiaohuanxiong_auth_errors_and_missing_fields():
    # 匿名实测：假 Bearer → HTTP 401 code 200003 biz_code AUTH_AUTHORIZATION_VERIFY_FAILED
    fake = Fake({XHX_BAL: [(401, {"biz_code": "AUTH_AUTHORIZATION_VERIFY_FAILED", "code": 200003,
                                  "message": "authorization_verify_error"})]})
    res = make("xiaohuanxiong", fake, cookie="raccoon_token=x").balance()
    assert (res.result, res.session_valid, res.code) == ("no_session", False, "401")
    assert "xiaohuanxiong.com" in res.message
    fake = Fake({XHX_BAL: [(200, {"biz_code": "AUTH_AUTHORIZATION_EMPTY", "code": 200001, "data": None})]})
    assert make("xiaohuanxiong", fake, cookie="raccoon_token=x").balance().result == "no_session"
    fake = Fake({XHX_BAL: [(200, {"code": 500, "message": "系统繁忙"})]})
    res = make("xiaohuanxiong", fake, cookie="raccoon_token=x").balance()
    assert res.result == "failed" and "500" in res.message and "系统繁忙" in res.message
    fake = Fake({XHX_BAL: [(200, {"code": 0, "data": {"other": 1}})]})
    res = make("xiaohuanxiong", fake, cookie="raccoon_token=x").balance()
    assert res.result == "failed" and res.code == "no_credits"
    # 本机浏览器实测：Cookie 叫 xhx_token 也认；只带访客会话时是 HTTP 404 + code 200512 → no_session
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig"
    fake = Fake({XHX_ME: [(200, {"code": 0, "data": {"id": 7}})]})
    assert make("xiaohuanxiong", fake, cookie=f"xhx_token={jwt}").probe().result == "ok"
    assert fake.headers(0)["authorization"] == f"Bearer {jwt}"
    fake = Fake({XHX_BAL: [(404, {"biz_code": "PERMISSION_VISITOR_NO_PERMIT", "code": 200512,
                                  "message": "visitor_no_permit_error"})]})
    res = make("xiaohuanxiong", fake, cookie="raccoon_token=" + jwt).balance()
    assert (res.result, res.session_valid) == ("no_session", False) and "访客" in res.message
    # Cookie 里没有 raccoon_token 也不是 JWT → 凭据不可用
    res = make("xiaohuanxiong", Fake({}), cookie="theme=dark; foo=bar").probe()
    assert res.result == "failed" and res.code == "no_credential" and "raccoon_token" in res.message
XHX_SET = ("GET", "/api/web/office/v3/setting_info")
XHX_GRANT = ("POST", "/api/web/desktop/v1/login/points/grant")
XHX_BILLS = ("GET", "/api/web/points/v2/bills")
XHX_BAL_OK = {"code": 0, "data": {"available_points": 1300, "daily_points": 300, "monthly_points": 0,
                                  "reward_points": 1000, "topup_points": 0}}


def _xhx_setting(status="available", enabled=True, points=300):
    return {"code": 0, "data": {"daily_point_claim": {"enabled": enabled, "status": status, "points": points}}}


def test_xiaohuanxiong_checkin_already_when_daily_points_arrived():
    """setting_info 的 daily_point_claim 已是 claimed：直接已签，不发领取写请求。"""
    fake = Fake({XHX_SET: [(200, _xhx_setting("claimed"))], XHX_BAL: [(200, XHX_BAL_OK)]})
    res = make("xiaohuanxiong", fake, cookie="raccoon_token=x").checkin()
    assert res.result == "already" and XHX_GRANT[1] not in fake.paths()
    headers = fake.headers(0)
    assert headers["x-client-platform"] == "web" and headers["x-client-version"] == "v1.3.3"
    assert headers["x-client-device-id"] and headers["x-raccoon-language"] == "zh"


def test_xiaohuanxiong_checkin_grants_daily_points_via_desktop_endpoint():
    """未到账 → POST desktop/v1/login/points/grant（空 body，desktop-windows 形状）→ granted=true 记成功。"""
    fake = Fake({XHX_SET: [(200, _xhx_setting())],
                 XHX_GRANT: [(200, {"code": 0, "data": {"granted": True, "popup": {"points": 300}}})],
                 XHX_BAL: [(200, XHX_BAL_OK)]})
    res = make("xiaohuanxiong", fake, cookie="raccoon_token=x").checkin()
    assert (res.result, res.gained_points, res.points_after) == ("ok", 300, 1300)
    grant = fake.headers(1)
    assert grant["x-client-platform"] == "desktop-windows" and grant["x-client-version"] == "v1.3.3"
    assert grant["x-client-device-id"] == fake.headers(0)["x-client-device-id"]   # 同一账号设备号稳定
    assert json.loads(fake.requests[1][4]) == {}
    assert fake.paths() == [XHX_SET[1], XHX_GRANT[1], XHX_BAL[1], XHX_BILLS[1]]


def test_xiaohuanxiong_checkin_grant_is_idempotent_when_state_now_claimed():
    """grant 回 granted=false 后回读 setting_info 已是 claimed：今天确实发过了，按已签到处理。"""
    fake = Fake({XHX_SET: [(200, _xhx_setting("available")), (200, _xhx_setting("claimed"))],
                 XHX_GRANT: [(200, {"code": 0, "data": {"granted": False, "popup": None}})],
                 XHX_BAL: [(200, XHX_BAL_OK)]})
    res = make("xiaohuanxiong", fake, cookie="raccoon_token=x").checkin()
    assert res.result == "already" and res.detail["granted"] is False and res.detail["status"] == "claimed"
    assert fake.paths() == [XHX_SET[1], XHX_GRANT[1], XHX_SET[1], XHX_BAL[1], XHX_BILLS[1]]


def test_xiaohuanxiong_checkin_grant_false_but_still_claimable_is_manual():
    """真实账号 #41（2026-12-24）：grant 回 granted=false 但状态仍是 claimable、余额没变 → 不能误报已签，
    如实标「需人工（滑块）」并给领取链接。

    2026-12-29 口径：这条原来判 failed/manual_claim，等于把「只剩人去过滑块」算成失败（连续失败计数 /
    补跑阶梯 / 失败告警都围着它空转）。改成 manual + captcha_required；checkin_service 仍会先经官方客户端
    点「领取积分」真实发放，改的只是最后的归类，不是领取路径。"""
    fake = Fake({XHX_SET: [(200, _xhx_setting("claimable"))],
                 XHX_GRANT: [(200, {"code": 0, "data": {"granted": False, "popup": None}})],
                 XHX_BAL: [(200, XHX_BAL_OK)]})
    res = make("xiaohuanxiong", fake, cookie="raccoon_token=x").checkin()
    assert (res.result, res.code) == ("manual", "captcha_required")     # 需人工，不是失败
    assert res.detail["granted"] is False and res.detail["daily_points"] == 300
    assert "需人工（滑块）" in res.message and "网页端" in res.message and res.detail["claim_url"].startswith("https://")
    assert fake.paths() == [XHX_SET[1], XHX_GRANT[1], XHX_SET[1], XHX_BAL[1], XHX_BILLS[1]]


def test_xiaohuanxiong_checkin_disabled_and_dry_run_and_auth_lost():
    fake = Fake({XHX_SET: [(200, _xhx_setting("available", enabled=False))]})
    res = make("xiaohuanxiong", fake, cookie="raccoon_token=x").checkin()
    assert res.result == "inactive" and XHX_GRANT[1] not in fake.paths()
    fake = Fake({XHX_SET: [(200, _xhx_setting())]})
    dry = get_adapter("xiaohuanxiong", credential=json.dumps({"cookie": "raccoon_token=x"}),
                      transport=fake, dry_run=True).checkin()
    assert dry.result == "dry_run" and XHX_GRANT[1] not in fake.paths()
    lost = {"biz_code": "AUTH_AUTHORIZATION_VERIFY_FAILED", "code": 200003, "message": "authorization_verify_error"}
    fake = Fake({XHX_SET: [(200, lost)]})
    res = make("xiaohuanxiong", fake, cookie="raccoon_token=x").checkin()
    assert (res.result, res.session_valid) == ("no_session", False)


def test_xiaohuanxiong_device_id_is_derived_per_account_and_org_uses_org_endpoint():
    tok_a = "eyJhbGciOiJIUzI1NiJ9.eyJpc3MiOiJ4aWFvaHVhbnhpb25nLmNvbS9pYW0iLCJzdWIiOiJwdS0xIn0.sig"
    tok_b = "eyJhbGciOiJIUzI1NiJ9.eyJpc3MiOiJ4aWFvaHVhbnhpb25nLmNvbS9pYW0iLCJzdWIiOiJwdS0yIn0.sig"
    seen = []
    for token in (tok_a, tok_a, tok_b):
        fake = Fake({XHX_SET: [(200, _xhx_setting("claimed"))], XHX_BAL: [(200, XHX_BAL_OK)]})
        make("xiaohuanxiong", fake, cookie=f"raccoon_token={token}").checkin()
        seen.append(fake.headers(0)["x-client-device-id"])
    assert seen[0] == seen[1] and seen[0] != seen[2] and len(seen[0]) == 36
    # 团队 / 企业号（office_identity 非 personal）走 org 版 setting_info，并带 X-Org-Code
    fake = Fake({("GET", "/api/web/org/user/office/v1/setting_info"): [(200, _xhx_setting("claimed"))],
                 XHX_BAL: [(200, XHX_BAL_OK)]})
    adapter = get_adapter("xiaohuanxiong", transport=fake,
                          credential=json.dumps({"cookie": f"raccoon_token={tok_a}", "office_identity": "org-77"}))
    assert adapter.checkin().result == "already"
    assert fake.headers(0)["x-org-code"] == "org-77"


def test_xiaohuanxiong_resyncs_desktop_client_token_on_session_lost(tmp_path, monkeypatch):
    """桌面客户端自己续期后，库里的旧 Bearer 会 200003：从 auth.json 重读新令牌重试一次并挂回写。"""
    from app.adapters import local
    path = tmp_path / "auth.json"
    path.write_text("{}", encoding="utf-8")
    fresh = {"cookie": "raccoon_token=fresh.tok", "edition": "cn", "office_identity": "personal",
             "authFile": str(path)}
    monkeypatch.setattr(local, "read_raccoon_desktop", lambda p=None: dict(fresh))
    lost = {"biz_code": "AUTH_AUTHORIZATION_VERIFY_FAILED", "code": 200003, "message": "authorization_verify_error"}
    fake = Fake({XHX_ME: [(200, lost), (200, {"code": 0, "data": {"id": 42, "name": "浣熊"}})]})
    adapter = get_adapter("xiaohuanxiong", transport=fake, credential=json.dumps(
        {"cookie": "raccoon_token=stale.tok", "authFile": str(path)}))
    res = adapter.probe()
    assert res.result == "ok" and res.detail["uid"] == "42"
    upd = res.detail["credential_update"]
    assert upd["cookie"] == "raccoon_token=fresh.tok" and upd["office_identity"] == "personal"
    assert upd["authFile"] == str(path)
    assert fake.paths() == [XHX_ME[1], XHX_ME[1]]
    assert fake.headers(0)["authorization"] == "Bearer stale.tok"
    assert fake.headers(1)["authorization"] == "Bearer fresh.tok"


def test_xiaohuanxiong_without_auth_file_never_reads_local_client(monkeypatch):
    from app.adapters import local

    def boom(*a, **k):
        raise AssertionError("没有 authFile 指针不该读本机客户端文件")

    monkeypatch.setattr(local, "read_raccoon_desktop", boom)
    lost = {"biz_code": "AUTH_AUTHORIZATION_VERIFY_FAILED", "code": 200003, "message": "authorization_verify_error"}
    fake = Fake({XHX_ME: [(200, lost)]})
    res = make("xiaohuanxiong", fake, cookie="raccoon_token=x").probe()
    assert res.result == "no_session" and len(fake.requests) == 1


# ---------------------------------------------------------------- WPS 灵犀（签到 + 余额）

LX_TASKS = ("GET", "/api/public/v1/tasks")
LX_BAL = ("GET", "/api/public/v1/credits/balance")
LX_CLAIM = ("POST", "/api/public/v1/tasks/daily_check_in/claim")
LX_COOKIE = "wps_sid=s1; kso_sid=s2; uid=1234567; rtk=r1"


def _lingxi_tasks(status="available", days=None, reward=100):
    days = days if days is not None else [{"status": "available", "reward": reward}]
    return {"result": "ok", "data": {"tasks": [
        {"task_key": "daily_check_in", "status": status, "reward_amount": reward,
         "extra": {"check_in_days": days}},
        {"task_key": "other_task", "status": "available"}]}}


def _lx(key, fake, cookie=LX_COOKIE, dry_run=False):
    return get_adapter(key, credential=json.dumps({"cookie": cookie}), transport=fake, dry_run=dry_run)


def test_lingxi_probe_reads_task_status_and_cookie_uid():
    fake = Fake({LX_TASKS: [(200, _lingxi_tasks("available", [{"claimed": True, "reward": 100},
                                                               {"reward": 100}]))]})
    res = _lx("lingxi", fake).probe()
    assert res.result == "ok" and "今日未签到" in res.message
    assert res.detail == {"uid": "1234567", "checked_in": False, "streak_days": 1}
    assert fake.headers(0)["cookie"] == LX_COOKIE and "lingxi.kdocs.cn" in fake.headers(0)["referer"]
    fake = Fake({LX_TASKS: [(200, _lingxi_tasks("claimed", [{"claimed": True}, {"status": "available"}]))]})
    res = _lx("lingxi", fake).probe()
    assert res.result == "ok" and res.detail["checked_in"] is True and "今日已签到" in res.message
    # 匿名实测：假 Cookie → HTTP 401 result UserUnauthorized
    fake = Fake({LX_TASKS: [(401, {"hint": "用户无权限", "result": "UserUnauthorized", "v7code": 401020001})]})
    res = _lx("lingxi", fake).probe()
    assert (res.result, res.session_valid, res.code) == ("no_session", False, "401")
    assert "lingxi.kdocs.cn" in res.message
    fake = Fake({LX_TASKS: [(200, {"result": "ok", "data": {"other": []}})]})
    res = _lx("lingxi", fake).probe()
    assert res.result == "failed" and res.code == "no_tasks"
    fake = Fake({LX_TASKS: [(200, "<html>oops</html>")]})
    assert _lx("lingxi", fake).probe().result == "failed"


def test_lingxi_balance_buckets_packs_and_expiries():
    ms = int(datetime(2027, 1, 10, 12, tzinfo=timezone.utc).timestamp() * 1000)
    body = {"result": "ok", "data": {
        "total_balance": 250, "total_bonus": 200, "total_purchased": 50,
        "bonus_credits": [
            {"balance": 100, "value": 200, "consumed": 100, "expire_time": ms, "sku_key": "ai_credits_grant"},
            {"balance": 0, "value": 0}],
        "purchased_credits": [
            {"balance": 50, "value": 50, "consumed": 0, "expire_time": "2027-03-01T00:00:00Z", "sku_key": "ai_credits_pack"},
            {"balance": 150, "value": 150, "consumed": 0, "expire_time": None, "sku_key": "ai_credits_pack"}]}}
    fake = Fake({LX_BAL: [(200, body)]})
    res = _lx("lingxi", fake).balance()
    assert res.result == "ok" and (res.points_before, res.points_after) == (250, 250)
    detail = res.detail
    assert detail["points_exact"] == 250 and detail["unit"] == "灵点"
    packages = detail["packages"]
    assert [(p["package_type"], p["left"], p["expire_at"]) for p in packages] == [
        ("活动赠送", 100.0, "2027-01-10"), ("ai_credits_pack", 50.0, "2027-03-01"),
        ("ai_credits_pack", 150.0, "")]
    assert detail["expiries"] == [{"expire_at": "2027-01-10", "points": 100},
                                  {"expire_at": "2027-03-01", "points": 50}]
    # total_balance 缺失时用 total_bonus + total_purchased 兜底
    fake = Fake({LX_BAL: [(200, {"data": {"total_bonus": "30", "total_purchased": 20}})]})
    res = _lx("lingxi", fake).balance()
    assert res.result == "ok" and res.points_after == 50
    fake = Fake({LX_BAL: [(200, {"data": {"other": 1}})]})
    assert _lx("lingxi", fake).balance().code == "no_credits"
    fake = Fake({LX_BAL: [(401, {"result": "UserUnauthorized"})]})
    assert _lx("lingxi", fake).balance().result == "no_session"


def test_lingxi_checkin_already_does_not_post_claim():
    days = [{"claimed": True}] * 6 + [{"status": "available", "reward": 200}]
    fake = Fake({LX_TASKS: [(200, _lingxi_tasks("claimed", days))],
                 LX_BAL: [(200, {"data": {"total_balance": 500}})]})
    res = _lx("lingxi", fake).checkin()
    assert res.result == "already" and res.code == "" and "+200 灵点" in res.message
    assert res.detail["streak_days"] == 6 and res.points_after == 500       # _with_balance 回填
    assert not [r for r in fake.requests if r[0] == "POST"]                  # 绝不盲打 claim


def test_lingxi_checkin_available_posts_claim_with_today_and_uses_day_reward():
    fake = Fake({LX_TASKS: [(200, _lingxi_tasks("available", [{"claimed": True}, {"reward": 100}]))],
                 LX_CLAIM: [(200, {"result": "ok", "data": {"total_claimed_credits": 300}})],
                 LX_BAL: [(200, {"data": {"total_balance": 120}})]})
    res = _lx("lingxi", fake).checkin()
    assert res.result == "ok" and res.gained_points == 100 and res.points_after == 120
    assert "+100 灵点" in res.message and "300" not in res.message        # 周期累计 300 不能当当天额
    claim = [r for r in fake.requests if r[0] == "POST"][0]
    assert claim[2] == "/api/public/v1/tasks/daily_check_in/claim"
    assert claim[5].startswith("date=") and claim[5].endswith(config.today().isoformat())
    assert claim[3]["cookie"] == LX_COOKIE


def test_lingxi_checkin_dry_run_inactive_and_claim_failures():
    fake = Fake({LX_TASKS: [(200, _lingxi_tasks("available"))]})
    res = _lx("lingxi", fake, dry_run=True).checkin()
    assert res.result == "dry_run" and not [r for r in fake.requests if r[0] == "POST"]
    fake = Fake({LX_TASKS: [(200, _lingxi_tasks("locked"))]})
    res = _lx("lingxi", fake).checkin()
    assert res.result == "inactive" and res.code == "not_available"
    fake = Fake({LX_TASKS: [(200, {"data": {"tasks": [{"task_key": "other"}]}})]})
    res = _lx("lingxi", fake).checkin()
    assert res.result == "inactive" and res.code == "no_task"
    fake = Fake({LX_TASKS: [(200, _lingxi_tasks("available"))],
                 LX_CLAIM: [(200, {"result": "failed", "code": "4001", "message": "触发风控，稍后再试"})]})
    res = _lx("lingxi", fake).checkin()
    assert res.result == "failed" and "被拒" in res.message and "风控" in res.message
    fake = Fake({LX_TASKS: [(200, _lingxi_tasks("available"))], LX_CLAIM: [(401, {"result": "UserUnauthorized"})]})
    res = _lx("lingxi", fake).checkin()
    assert res.result == "no_session" and res.session_valid is False
    fake = Fake({LX_TASKS: [(200, _lingxi_tasks("available"))], LX_CLAIM: [(500, "boom")]})
    res = _lx("lingxi", fake).checkin()
    assert res.result == "failed" and "HTTP 500" in res.message


def test_new_two_registrations():
    assert "xiaohuanxiong" in REAL_ADAPTERS and "lingxi" in REAL_ADAPTERS
    assert registry.PLATFORMS["xiaohuanxiong"]["editions"]["cn"]["checkin"] is True
    assert registry.PLATFORMS["lingxi"]["editions"]["cn"]["checkin"] is True
    assert registry.has_checkin("lingxi") is True and registry.has_checkin("xiaohuanxiong") is True
    assert get_adapter("lingxi", credential=json.dumps({"cookie": LX_COOKIE}), transport=Fake({})).capabilities == (
        "probe", "checkin", "balance")
    assert get_adapter("xiaohuanxiong", credential=json.dumps({"cookie": "raccoon_token=x"}),
                       transport=Fake({})).capabilities == ("probe", "checkin", "balance", "community_checkin")


def test_xiaohuanxiong_local_import_reads_desktop_client_auth(tmp_path, monkeypatch):
    """商汤小浣熊桌面客户端（@raccoonoffice-desktop）的 ~/.office-raccoon/agent/config/auth.json 导入。"""
    from app.adapters import local
    auth = tmp_path / ".office-raccoon" / "agent" / "config" / "auth.json"
    auth.parent.mkdir(parents=True)
    auth.write_text(json.dumps({"access_token": "eyJ.a.b", "office_identity": "personal"}), encoding="utf-8")
    monkeypatch.setattr(local, "_raccoon_desktop_auth_file", lambda: auth)
    items = local.scan("xiaohuanxiong")
    assert [(i["ready"], i["label"], i["source"]) for i in items] == [
        (True, "商汤小浣熊（桌面客户端）", str(auth))]
    cred_json, edition, label = local.credential_for("xiaohuanxiong", str(auth))
    cred = json.loads(cred_json)
    assert cred["cookie"] == "raccoon_token=eyJ.a.b" and cred["edition"] == "cn" and edition == "cn"
    assert cred["authFile"] == str(auth)
    assert registry.PLATFORMS["xiaohuanxiong"]["local_import"] is True
    auth.write_text(json.dumps({"office_identity": "personal"}), encoding="utf-8")
    bad = local.scan("xiaohuanxiong")[0]
    assert bad["ready"] is False and "access_token" in bad["error"]
    monkeypatch.setattr(local, "_raccoon_desktop_auth_file", lambda: tmp_path / "nope" / "auth.json")
    assert local.scan("xiaohuanxiong") == []

# ---------------------------------------------------------------- 小浣熊社区 21 天打卡（2026-winter）

XHX_COMMUNITY = "/api/web/community/v1"
XHX_CONSENT = ("GET", XHX_COMMUNITY + "/winter/consent")
XHX_CONSENT_POST = ("POST", XHX_COMMUNITY + "/winter/consent")
XHX_CALENDAR = ("GET", XHX_COMMUNITY + "/activities/2026-winter/checkin/calendar")
XHX_MAKEUP = ("POST", XHX_COMMUNITY + "/activities/2026-winter/checkin/makeup")
XHX_ASSETS = ("GET", XHX_COMMUNITY + "/activities/2026-winter/me/assets")
XHX_REWARDS = ("GET", XHX_COMMUNITY + "/winter/checkin/rewards")
XHX_CLAIM = ("POST", XHX_COMMUNITY + "/winter/checkin/rewards/7/claim")
XHX_DRAW = ("POST", XHX_COMMUNITY + "/activities/2026-winter/lottery/draw")
XHX_CASES = ("GET", "/api/web/office/v3/activity_cases")
XHX_TODAY = "2026-12-23"


def _winter_calendar(today_status="today", today=XHX_TODAY):
    """真实日历形状（2026-12-23 实测）：status ∈ checked_auto / checked_makeup / missed / today / future。"""
    return {"biz_code": "success", "data": {
        "activity_status": "active",
        "cycles": [{"cycle_index": 2, "cycle_start": "2026-12-21", "cycle_end": "2026-12-27",
                    "consecutive_days": 1, "makeup_used": 0, "makeup_limit": 2,
                    "days": [{"date": "2026-12-21", "status": "checked_auto"},
                             {"date": "2026-12-22", "status": "missed"},
                             {"date": today, "status": today_status},
                             {"date": "2026-12-24", "status": "future"}]}]}}


def _community(fake, cookie="raccoon_token=x", dry_run=False):
    adapter = get_adapter("xiaohuanxiong", credential=json.dumps({"cookie": cookie}), transport=fake,
                          dry_run=dry_run)
    adapter._winter_today = lambda: XHX_TODAY
    return adapter


def test_xiaohuanxiong_community_already_checked_reads_only():
    """今日已打卡：只读请求（consent → 日历 → 资产 → 奖励 → 回读日历），不发任何写请求。"""
    fake = Fake({
        XHX_CONSENT: [(200, {"biz_code": "success", "data": {"accepted": True}})],
        XHX_CALENDAR: [(200, _winter_calendar(today_status="checked_auto"))],
        XHX_ASSETS: [(200, {"biz_code": "success", "data": {
            "draw_count": 0, "nut_balance": 44, "remaining_makeup_quota": 0}})],
        XHX_REWARDS: [(200, {"biz_code": "success", "data": [
            {"id": 34, "days": 3, "prize_name": "10 元会员优惠券", "available": False, "claimed": True},
            {"id": 35, "days": 7, "prize_name": "坚果 ×40", "available": False, "claimed": False}]})],
    })
    res = _community(fake).community_checkin()
    assert res.result == "already" and res.writes == 0
    assert res.detail["today_checked_in"] is True and res.detail["total_checkin_days"] == 2
    assert "今日已打卡" in res.message and f"累计 2 天" in res.message
    assert fake.paths() == [XHX_CONSENT[1], XHX_CALENDAR[1], XHX_ASSETS[1], XHX_REWARDS[1], XHX_CALENDAR[1]]
    headers = fake.headers(0)
    assert headers["authorization"] == "Bearer x"
    assert headers["origin"] == "https://community.xiaohuanxiong.com"
    assert headers["referer"].endswith("/2026-winter")


def test_xiaohuanxiong_community_pending_reports_desktop_link_and_never_forges_turn():
    """今日待打卡：不发写请求、不调用 local_turns（伪造进度），只回桌面端唤起链接与今日案例名。"""
    fake = Fake({
        XHX_CONSENT: [(200, {"biz_code": "success", "data": {"accepted": True}})],
        XHX_CALENDAR: [(200, _winter_calendar())],
        XHX_ASSETS: [(200, {"biz_code": "success", "data": {
            "draw_count": 0, "nut_balance": 10, "remaining_makeup_quota": 0}})],
        XHX_REWARDS: [(200, {"biz_code": "success", "data": []})],
        XHX_CASES: [(200, {"code": 0, "data": {"activity_code": "2026-winter", "cases": [
            {"activity_code": "2026-winter", "date": XHX_TODAY, "case_id": 160, "example_id": "abc-123",
             "name": "部门工作总结与请示起草", "available": True}]}})],
    })
    res = _community(fake).community_checkin()
    assert res.result == "failed" and res.code == "desktop_required" and res.writes == 0
    assert res.detail["actionable"] is True and res.detail["today_checked_in"] is False
    assert "部门工作总结与请示起草" in res.message
    assert "office-raccoon://scenario?exampleId=abc-123&source=checkin" in res.message
    assert XHX_MAKEUP[1] not in fake.paths() and XHX_CLAIM[1] not in fake.paths() and XHX_DRAW[1] not in fake.paths()
    assert all("local_turns" not in path for path in fake.paths())
    cases_index = fake.paths().index(XHX_CASES[1])
    assert fake.query(cases_index) == {"activity_code": "2026-winter", "date": XHX_TODAY}


def test_xiaohuanxiong_community_consent_makeup_reward_and_lottery():
    """同意规则 → 补签当前周期 missed（有补卡额度）→ 领达标累计奖励 → 用抽奖次数转盘 → 回读日历。"""
    fake = Fake({
        XHX_CONSENT: [(200, {"biz_code": "success", "data": {"accepted": False}})],
        XHX_CONSENT_POST: [(200, {"biz_code": "success", "data": {"accepted": True}})],
        XHX_CALENDAR: [(200, _winter_calendar(today_status="checked_auto"))],
        XHX_ASSETS: [(200, {"biz_code": "success", "data": {
            "draw_count": 1, "nut_balance": 0, "remaining_makeup_quota": 1}}),
            (200, {"biz_code": "success", "data": {
                "draw_count": 0, "nut_balance": 8, "remaining_makeup_quota": 0}})],
        XHX_MAKEUP: [(200, {"biz_code": "success", "data": {"result": "SUCCESS"}})],
        XHX_REWARDS: [(200, {"biz_code": "success", "data": [
            {"id": 7, "prize_name": "坚果 ×40", "available": True, "claimed": False},
            {"id": 8, "prize_name": "小浣熊盲盒", "available": False, "claimed": False}]})],
        XHX_CLAIM: [(200, {"biz_code": "success", "data": {"reward_order_id": 9}})],
        XHX_DRAW: [(200, {"biz_code": "success", "data": {
            "prize_name": "坚果 ×8", "prize_type": "nut", "sector_code": "nut_8",
            "draw_count": 0, "nut_balance": 8}})],
    })
    res = _community(fake).community_checkin(max_writes=5)
    assert res.result == "already" and res.writes == 4
    notes = "；".join(res.detail["notes"])
    draws = res.detail["draws"]
    assert [d["prize"] for d in draws] == ["坚果 ×8"]
    assert draws[0]["prize_type"] == "nut" and draws[0]["sector"] == "nut_8" and draws[0]["at"]
    assert res.detail["draw_count"] == 0 and res.detail["nut_balance"] == 8
    assert "已同意活动规则" in notes
    assert "补签 2026-12-22 成功" in notes
    assert "已领取累计奖励「坚果 ×40」" in notes
    assert "转盘抽奖：坚果 ×8" in notes
    def at(method, path):
        return next(i for i, row in enumerate(fake.requests) if row[0] == method and row[2] == path)

    assert at(*XHX_CONSENT_POST) < at(*XHX_MAKEUP) < at(*XHX_CLAIM) < at(*XHX_DRAW) < len(fake.requests) - 1
    assert json.loads(fake.requests[at(*XHX_MAKEUP)][4]) == {"target_date": "2026-12-22"}
    assert json.loads(fake.requests[at(*XHX_CONSENT_POST)][4]) == {"accepted": True}
    assert json.loads(fake.requests[at(*XHX_DRAW)][4])["request_id"]
    assert fake.paths()[-1] == XHX_CALENDAR[1]        # 最后回读日历确认


def test_xiaohuanxiong_community_inactive_lost_and_dry_run():
    inactive = Fake({XHX_CONSENT: [(200, {"biz_code": "success", "data": {"accepted": True}})],
                     XHX_CALENDAR: [(200, {"biz_code": "success", "data": {"activity_status": "ended",
                                                                          "cycles": []}})]})
    res = _community(inactive).community_checkin()
    assert res.result == "inactive" and res.code == "event_inactive" and res.writes == 0
    # 匿名实测：401 authorization_empty；假令牌 500 invalid token（code 200003）→ 都按会话失效
    anon = Fake({XHX_CONSENT: [(401, {"biz_code": "authorization_empty", "details": "authorization empty"})]})
    res = _community(anon).community_checkin()
    assert (res.result, res.session_valid) == ("no_session", False) and "community.xiaohuanxiong.com" not in res.message
    bad = Fake({XHX_CONSENT: [(500, {"biz_code": "internal_server_error",
                                     "message": "rpc error: code = Code(200003) desc = invalid token"})]})
    res = _community(bad).community_checkin()
    assert (res.result, res.session_valid) == ("no_session", False)
    # dry_run：有待抽次数也不提交
    dry_fake = Fake({
        XHX_CONSENT: [(200, {"biz_code": "success", "data": {"accepted": True}})],
        XHX_CALENDAR: [(200, _winter_calendar())],
        XHX_ASSETS: [(200, {"biz_code": "success", "data": {"draw_count": 2, "remaining_makeup_quota": 0}})],
        XHX_REWARDS: [(200, {"biz_code": "success", "data": []})],
        XHX_CASES: [(200, {"code": 0, "data": {"activity_code": "2026-winter", "cases": []}})],
    })
    res = _community(dry_fake, dry_run=True).community_checkin()
    assert res.result == "dry_run" and res.writes == 0
    assert all(row[0] == "GET" for row in dry_fake.requests)       # dry_run 一条写请求都不发

XHX_RECORDS = ("GET", XHX_COMMUNITY + "/activities/2026-winter/me/lottery-records")


def test_xiaohuanxiong_community_draws_two_uses_fresh_request_ids_and_records_detail():
    """剩余 2 次抽奖：每次新 request_id，结果写进 detail["draws"]（奖品 / 类型 / 扇区 / 时间），回读资产确认剩余 0。"""
    fake = Fake({
        XHX_CONSENT: [(200, {"biz_code": "success", "data": {"accepted": True}})],
        XHX_CALENDAR: [(200, _winter_calendar(today_status="checked_auto"))],
        XHX_ASSETS: [(200, {"biz_code": "success", "data": {
            "draw_count": 2, "nut_balance": 44, "remaining_makeup_quota": 0, "total_checkin_days": 5}}),
            (200, {"biz_code": "success", "data": {
                "draw_count": 0, "nut_balance": 52, "remaining_makeup_quota": 0, "total_checkin_days": 5}})],
        XHX_REWARDS: [(200, {"biz_code": "success", "data": []})],
        XHX_DRAW: [(200, {"biz_code": "success", "data": {
            "prize_name": "坚果 ×8", "prize_type": "nut", "sector_code": "nut_8",
            "draw_count": 1, "nut_balance": 52, "reward_order_id": 798632}}),
            (200, {"biz_code": "success", "data": {
                "prize_name": "会员 8 折优惠券", "prize_type": "virtual", "sector_code": "member_coupon",
                "draw_count": 0, "nut_balance": 52, "reward_order_id": 798633, "redeem_code": "SECRET-CODE"}})],
    })
    res = _community(fake).community_checkin()
    assert res.result == "already" and res.writes == 2
    detail = res.detail
    assert [d["prize"] for d in detail["draws"]] == ["坚果 ×8", "会员 8 折优惠券"]
    assert [d["prize_type"] for d in detail["draws"]] == ["nut", "virtual"]
    assert [d["sector"] for d in detail["draws"]] == ["nut_8", "member_coupon"]
    assert all(d["at"] for d in detail["draws"])
    assert detail["draw_count"] == 0 and detail["nut_balance"] == 52
    assert "坚果 ×8" in res.message and "会员 8 折优惠券" in res.message
    # 兑换码这类敏感字段不落 detail / message
    assert "SECRET-CODE" not in json.dumps(detail, ensure_ascii=False) and "SECRET-CODE" not in res.message
    draw_reqs = [r for r in fake.requests if r[0] == "POST" and r[2].endswith("/lottery/draw")]
    assert len(draw_reqs) == 2
    ids = [json.loads(r[4])["request_id"] for r in draw_reqs]
    assert len(set(ids)) == 2 and all(len(i) == 36 for i in ids)
    # 抽完后回读资产确认剩余次数
    assert fake.paths().count(XHX_ASSETS[1]) == 2


def test_xiaohuanxiong_community_draw_failure_is_readable_and_retryable():
    """转盘失败：原因写进 message / notes，不盲目重试（只打一次 POST），结果留在 failed 等补跑（draw_failed）。"""
    fake = Fake({
        XHX_CONSENT: [(200, {"biz_code": "success", "data": {"accepted": True}})],
        XHX_CALENDAR: [(200, _winter_calendar(today_status="checked_auto"))],
        XHX_ASSETS: [(200, {"biz_code": "success", "data": {
            "draw_count": 1, "nut_balance": 44, "remaining_makeup_quota": 0}})],
        XHX_REWARDS: [(200, {"biz_code": "success", "data": []})],
        XHX_DRAW: [(200, {"biz_code": "lottery_limit", "message": "抽奖过于频繁，请稍后再试"})],
    })
    res = _community(fake).community_checkin()
    assert res.result == "failed" and res.code == "draw_failed"
    assert res.detail["actionable"] is True and res.detail["draw_count"] == 1
    assert "转盘抽奖未完成" in res.message and "抽奖过于频繁" in res.message
    assert "剩余抽奖 1 次" in res.message
    draw_reqs = [r for r in fake.requests if r[0] == "POST" and r[2].endswith("/lottery/draw")]
    assert len(draw_reqs) == 1

def test_xiaohuanxiong_community_draws_capped_at_ten_and_leaves_retry():
    """剩余抽奖 >10：单次只抽 10 次（每次新 request_id），回读仍有剩余 → 可重试的 draw_failed，不误判终态。"""
    fake = Fake({
        XHX_CONSENT: [(200, {"biz_code": "success", "data": {"accepted": True}})],
        XHX_CALENDAR: [(200, _winter_calendar(today_status="checked_auto"))],
        XHX_ASSETS: [(200, {"biz_code": "success", "data": {"draw_count": 12, "nut_balance": 0,
                                                            "remaining_makeup_quota": 0}}),
                     (200, {"biz_code": "success", "data": {"draw_count": 2, "nut_balance": 16,
                                                            "remaining_makeup_quota": 0}})],
        XHX_REWARDS: [(200, {"biz_code": "success", "data": []})],
        XHX_DRAW: [(200, {"biz_code": "success", "data": {"prize_name": "坚果 ×8", "prize_type": "nut",
                                                          "draw_count": 11, "nut_balance": 8}})],
    })
    res = _community(fake).community_checkin(max_writes=20)
    assert res.result == "failed" and res.code == "draw_failed" and res.writes == 10
    assert len(res.detail["draws"]) == 10 and res.detail["draw_count"] == 2
    assert "还剩 2 次抽奖未抽" in res.message
    draw_reqs = [r for r in fake.requests if r[0] == "POST" and r[2].endswith("/lottery/draw")]
    assert len(draw_reqs) == 10
    assert len({json.loads(r[4])["request_id"] for r in draw_reqs}) == 10



def test_xiaohuanxiong_community_status_reads_calendar_assets_and_official_draws():
    """面板只读状态：今日 / 累计打卡、剩余抽奖、坚果余额与官方抽奖记录（最近 20 条）；全程只发 GET。"""
    fake = Fake({
        XHX_CALENDAR: [(200, _winter_calendar(today_status="checked_auto"))],
        XHX_ASSETS: [(200, {"biz_code": "success", "data": {
            "draw_count": 0, "nut_balance": 52, "remaining_makeup_quota": 0, "total_checkin_days": 5}})],
        XHX_RECORDS: [(200, {"biz_code": "success", "data": {
            "paging": {"offset": 0, "limit": 20, "total": 2},
            "items": [{"prize_name": "会员 8 折优惠券", "created_at": "2026-12-23T02:42:40.181886+08:00"},
                      {"prize_name": "坚果 ×8", "created_at": "2026-12-23T02:42:38.923602+08:00"}]}})],
    })
    st = _community(fake).community_status()
    assert st["ok"] is True and st["supported"] is True and st["activity"] == "2026-winter"
    assert st["today"] == XHX_TODAY and st["today_checked_in"] is True
    assert st["total_checkin_days"] == 5 and st["draw_count"] == 0 and st["nut_balance"] == 52
    assert st["draws"] == [
        {"prize": "会员 8 折优惠券", "at": "2026-12-23T02:42:40.181886+08:00"},
        {"prize": "坚果 ×8", "at": "2026-12-23T02:42:38.923602+08:00"}]
    assert all(r[0] == "GET" for r in fake.requests)
    # 会话失效：支持这个接口但读不到，如实返回错误（不是抛异常）
    anon = Fake({XHX_CALENDAR: [(401, {"biz_code": "authorization_empty"})]})
    st = _community(anon).community_status()
    assert st["ok"] is False and st["supported"] is True and st["session_valid"] is False


