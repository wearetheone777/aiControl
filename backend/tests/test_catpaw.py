"""F04：妙手（美团 CatPaw）只读适配器测试。接口形状来自 techysy/CreditDaddy 的 src/catpawClient.js（只取事实），本地回放。"""
import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

from helpers import Fake  # noqa: E402

from app import config  # noqa: E402
from app.adapters import catpaw, registry  # noqa: E402
from app.adapters.factory import REAL_ADAPTERS, get_adapter  # noqa: E402
from app.services import runner  # noqa: E402

PROFILE = ("GET", "/api/gateway/auth/current-user")
BALANCE = ("GET", "/api/gateway/credit/balance")
CRED = {"token": "cp-token-1"}
TZ = ZoneInfo(config.TIMEZONE)


def ms(year, month, day, hour=0):
    return int(datetime(year, month, day, hour, tzinfo=TZ).timestamp() * 1000)


def cp(fake, **cred):
    return get_adapter("catpaw", credential=json.dumps({**CRED, **cred}), transport=fake)


def test_probe_reads_profile_and_sends_auth_token_header():
    fake = Fake({PROFILE: [(200, {"code": 0, "message": "ok",
                                  "data": {"userId": 12345, "name": "张三", "mobile": "138****0000"}})]})
    res = cp(fake).probe()
    assert res.result == "ok"
    assert res.detail == {"uid": "12345", "username": "张三"}
    assert fake.headers(0)["x-auth-token"] == "cp-token-1"
    assert fake.paths() == [PROFILE[1]]


def test_probe_401_and_business_auth_errors_are_no_session():
    fake = Fake({PROFILE: [(401, {"code": 401, "message": "unauthorized"})]})
    res = cp(fake).probe()
    assert (res.result, res.session_valid, res.code) == ("no_session", False, "401")
    assert "妙手客户端重新登录" in res.message
    fake = Fake({PROFILE: [(200, {"code": 401, "message": "未登录"})]})
    res = cp(fake).probe()
    assert (res.result, res.session_valid) == ("no_session", False)
    fake = Fake({PROFILE: [(200, {"code": 1001, "message": "登录失效，请重新登录"})]})
    assert cp(fake).probe().result == "no_session"
    # 2026-12-21 匿名实测的真实失败形态：HTTP 200 时 code 4011 / Authentication failed 也按登录失效
    fake = Fake({PROFILE: [(200, {"code": 4011, "message": "Authentication failed", "data": None})]})
    assert cp(fake).probe().result == "no_session"


def test_probe_business_error_garbage_and_missing_userid_are_failed():
    fake = Fake({PROFILE: [(200, {"code": 500, "message": "系统繁忙"})]})
    res = cp(fake).probe()
    assert res.result == "failed" and "500" in res.message and "系统繁忙" in res.message
    fake = Fake({PROFILE: [(200, "oops")]})
    assert cp(fake).probe().result == "failed"
    fake = Fake({PROFILE: [(200, {"code": 0, "data": {"name": "没有 uid"}})]})
    assert cp(fake).probe().result == "failed"
    fake = Fake({PROFILE: [(500, "boom")]})
    assert cp(fake).probe().result == "failed"


def test_balance_reads_credits_plan_and_refresh_date():
    body = {"code": 0, "message": "ok", "data": {
        "availableCredits": "1234.6",
        "userPlan": {"planName": "专业版", "pro": True, "expireTime": ms(2027, 2, 1),
                     "nextRefreshTime": ms(2027, 1, 1), "status": "active", "autoRenew": True}}}
    fake = Fake({BALANCE: [(200, body)]})
    res = cp(fake).balance()
    assert res.result == "ok" and (res.points_before, res.points_after) == (1235, 1235)
    detail = res.detail
    assert detail["points_exact"] == 1234.6 and detail["total_points"] == 1234.6
    assert detail["used_points"] is None and detail["is_subscribed"] is True
    assert detail["plan"] == "专业版" and detail["plan_expire_at"] == "2027-02-01"
    package = detail["packages"][0]
    assert (package["total"], package["left"], package["used"]) == (1234.6, 1234.6, None)
    assert package["expire_at"] == "2027-01-01" and package["package_type"] == "专业版"
    assert package["source"] == "妙手套餐额度" and package["unit"] == "Credits" and package["status"] == "active"


def test_balance_plan_name_fallback_and_exhausted_package():
    fake = Fake({BALANCE: [(200, {"code": 0, "data": {"availableCredits": 0, "userPlan": {"pro": False}}})]})
    res = cp(fake).balance()
    assert res.result == "ok" and res.points_after == 0 and res.detail["plan"] == "体验版"
    assert res.detail["packages"][0]["status"] == "exhausted"
    assert res.detail["packages"][0]["expire_at"] == ""
    assert "plan_expire_at" not in res.detail


def test_balance_missing_credits_and_auth_lost():
    fake = Fake({BALANCE: [(200, {"code": 0, "data": {"availableCredits": None}})]})
    res = cp(fake).balance()
    assert (res.result, res.code) == ("failed", "no_credits")
    fake = Fake({BALANCE: [(401, {"code": 401})]})
    assert cp(fake).balance().result == "no_session"
    fake = Fake({BALANCE: [(200, {"code": 403, "message": "无权限"})]})
    res = cp(fake).balance()
    assert res.result == "failed" and "403" in res.message


def test_checkin_is_unsupported_and_sends_nothing():
    fake = Fake({})
    adapter = cp(fake)
    assert adapter.capabilities == ("probe", "balance")
    res = adapter.checkin()
    assert (res.result, res.code) == ("unsupported", "unsupported")
    assert fake.requests == []


def test_missing_token_is_a_credential_problem():
    fake = Fake({})
    res = cp(fake, token="").probe()
    assert (res.result, res.code) == ("failed", "no_credential")
    assert fake.requests == []


def test_points_detail_inherits_balance_and_packages():
    body = {"code": 0, "data": {"availableCredits": 88,
                                "userPlan": {"planName": "专业版", "nextRefreshTime": ms(2027, 1, 1)}}}
    fake = Fake({BALANCE: [(200, body)]})
    detail = cp(fake).points_detail(days=7, limit=5)
    assert detail["ok"] is True and detail["balance"]["points"] == 88
    assert detail["packages_supported"] is True and detail["active_package_count"] == 1
    assert detail["expiries"] == []          # 下次刷新时间只展示在积分包行里，不写过期提醒


def test_catpaw_is_registered_readonly_platform():
    assert REAL_ADAPTERS["catpaw"] is catpaw.CatPawAdapter
    assert registry.get_platform("catpaw")["tier"] == "A"
    assert registry.has_checkin("catpaw") is False
    catalog = {action["key"]: action for action in runner.catalog()["actions"]}
    assert "catpaw" in catalog["balance_sync"]["platforms"]
    assert "catpaw" not in catalog["checkin"]["platforms"]
