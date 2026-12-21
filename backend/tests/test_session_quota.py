"""F07「会话即额度」站点只读适配器测试：小米 MiMo / LongCat / Meoo / Token Harbor / River AI。

接口形状来自 techysy/CreditDaddy 的 cookieSites.js 与各客户端模块（只取事实），全部本地回放、不联网；
匿名实测到的真实失败形态（302 / 307 / 401 / 200+全空）也在 Fake 里回放。
"""
import json
import os
from datetime import datetime, timedelta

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
