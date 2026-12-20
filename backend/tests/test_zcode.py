"""F04：ZCode（智谱 CLI / Z.ai）只读额度适配器测试。接口形状来自 techysy/CreditDaddy 的 src/zcodeClient.js（只取事实），本地回放。"""
import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

from helpers import Fake  # noqa: E402

from app import config  # noqa: E402
from app.adapters import zcode, registry  # noqa: E402
from app.adapters.factory import REAL_ADAPTERS, get_adapter  # noqa: E402
from app.services import runner  # noqa: E402

LIMIT = ("GET", "/api/monitor/usage/quota/limit")
SUBS = ("GET", "/api/biz/subscription/list")
BALANCE = ("GET", "/api/v1/zcode-plan/billing/balance")
CRED = {"token": "zc-token-1"}
TZ = ZoneInfo(config.TIMEZONE)


def ms(year, month, day):
    return int(datetime(year, month, day, tzinfo=TZ).timestamp() * 1000)


LIMITS_OK = {"code": 0, "data": {"limits": [
    {"type": "TOKENS_LIMIT", "usage": 100, "currentValue": 40, "nextResetTime": ms(2027, 1, 1)},
    {"type": "TIME_LIMIT", "usage": 300, "currentValue": 100, "remaining": 200, "nextResetTime": ms(2027, 1, 1)},
]}}
SUBS_OK = {"code": 0, "data": [{"status": "VALID", "productName": "Coding Plan Pro",
                                "endTime": "2027-02-01T00:00:00Z", "inCurrentPeriod": True}]}
BALANCE_OK = {"code": 0, "data": {
    "server_time": 1790000000,
    "plans": [{"plan_id": "start", "name": "ZCode Trust Build", "status": "active",
               "starts_at": 1789000000, "ends_at": 1791000000}],
    "balances": [{"show_name": "GLM-5.3-Flash", "unit_type": "token", "total_units": 100000000,
                  "used_units": 500000, "remaining_units": 99500000, "expire_at": 1791000000,
                  "period": "monthly"}]}}


def zc(fake, **cred):
    return get_adapter("zcode", credential=json.dumps({**CRED, **cred}), transport=fake)


def test_bigmodel_windows_take_priority_and_skip_zai():
    fake = Fake({LIMIT: [(200, LIMITS_OK)], SUBS: [(200, SUBS_OK)]})
    res = zc(fake).balance()
    assert res.result == "ok" and res.points_after == 200
    detail = res.detail
    assert (detail["total_points"], detail["used_points"], detail["unit"]) == (300, 100, "分钟")
    assert detail["plan"] == "Coding Plan Pro" and detail["plan_expire_at"] == "2027-02-01"
    assert detail["source"] == "bigmodel" and detail["is_subscribed"] is True
    packages = detail["packages"]
    assert [p["package_type"] for p in packages] == ["提示次数", "使用时长"]
    assert (packages[0]["total"], packages[0]["left"], packages[0]["used"], packages[0]["unit"]) == (100, 60, 40, "次")
    assert packages[0]["expire_at"] == "2027-01-01" and packages[0]["source"] == "ZCode 窗口额度"
    assert (packages[1]["total"], packages[1]["left"], packages[1]["used"]) == (300, 200, 100)
    assert packages[1]["status"] == "active"
    assert [r[1] for r in fake.requests] == ["open.bigmodel.cn", "open.bigmodel.cn"]
    assert fake.paths() == [LIMIT[1], SUBS[1]] and fake.headers(0)["authorization"] == "Bearer zc-token-1"
    assert fake.headers(0)["user-agent"] == "ZCode/3.14.3" and fake.headers(0)["x-request-id"]


def test_empty_bigmodel_limits_fall_through_to_zai_balance():
    fake = Fake({LIMIT: [(200, {"code": 0, "data": {"limits": []}})],
                 SUBS: [(200, {"code": 0, "data": []})],
                 BALANCE: [(200, BALANCE_OK)]})
    res = zc(fake, device_mid="mid-1").balance()
    assert res.result == "ok" and res.points_after == 99500000
    detail = res.detail
    assert (detail["total_points"], detail["used_points"], detail["unit"]) == (100000000, 500000, "Token")
    assert detail["plan"] == "ZCode Trust Build" and detail["source"] == "zcode.z.ai"
    package = detail["packages"][0]
    assert (package["package_type"], package["total"], package["left"], package["used"]) == \
        ("GLM-5.3-Flash", 100000000, 99500000, 500000)
    assert package["source"] == "ZCode 余额" and package["unit"] == "Token"
    assert package["expire_at"] == datetime.fromtimestamp(1791000000, TZ).date().isoformat()
    assert [r[1] for r in fake.requests] == ["open.bigmodel.cn", "open.bigmodel.cn", "zcode.z.ai"]
    assert fake.query(2) == {"app_version": "3.14.3"}
    headers = fake.headers(2)
    assert headers["http-referer"] == "https://zcode.z.ai" and headers["x-title"] == "Z Code@electron"
    assert headers["x-zcode-app-version"] == "3.14.3" and headers["x-release-channel"] == "stable"
    assert headers["x-client-language"] == "zh-CN" and headers["x-client-timezone"] == "Asia/Shanghai"
    assert headers["x-os-category"] in ("windows", "macos", "linux")
    assert headers["x-platform"].split("-")[0] in ("win32", "darwin", "linux")
    assert headers["x-device-mid"] == "mid-1" and headers["authorization"] == "Bearer zc-token-1"


def test_auth_failures_on_both_chains_are_no_session():
    fake = Fake({LIMIT: [(200, {"code": 401, "msg": "令牌已过期或验证不正确", "success": False})],
                 BALANCE: [(200, {"code": 401, "msg": "unauthorized", "success": False})]})
    res = zc(fake).balance()
    assert (res.result, res.session_valid, res.code) == ("no_session", False, "401")
    fake = Fake({LIMIT: [(401, "unauthorized")], BALANCE: [(401, "unauthorized")]})
    assert zc(fake).balance().result == "no_session"


def test_no_plan_plus_empty_zai_is_ok_zero():
    fake = Fake({LIMIT: [(200, {"code": 500, "msg": "当前用户不存在coding plan", "success": False})],
                 BALANCE: [(200, {"code": 0, "data": {"plans": [], "balances": []}})]})
    res = zc(fake).balance()
    assert res.result == "ok" and res.points_after == 0
    assert res.detail["packages"] == [] and "没有查到有效的额度套餐" in res.message


def test_other_errors_are_failed_and_401_wins_over_other_errors():
    fake = Fake({LIMIT: [(200, {"code": 500, "msg": "服务忙", "success": False})],
                 BALANCE: [(200, {"code": 500, "msg": "z.ai 挂了", "success": False})]})
    res = zc(fake).balance()
    assert res.result == "failed" and "z.ai 挂了" in res.message
    fake = Fake({LIMIT: [(200, {"code": 0, "data": {"limits": []}})], SUBS: [(200, {"code": 0, "data": []})],
                 BALANCE: [(500, "boom")]})
    res = zc(fake).balance()
    assert res.result == "failed" and "500" in res.message
    fake = Fake({LIMIT: [(200, {"code": 401, "msg": "bad", "success": False})], BALANCE: [(500, "boom")]})
    assert zc(fake).balance().result == "no_session"


def test_normalize_balance_filters_expired_one_time_but_keeps_recurring():
    now = 1_800_000_000
    body = {"data": {"plans": [], "balances": [
        {"show_name": "过期包", "unit_type": "token", "total_units": 300, "used_units": 0, "remaining_units": 300,
         "expire_at": now - 3600, "period": "one_time"},
        {"show_name": "周期包", "unit_type": "token", "total_units": 100, "used_units": 10, "remaining_units": 90,
         "period_end": now - 3600, "period": "monthly"},
        {"show_name": "有效包", "unit_type": "token", "total_units": 500, "used_units": 0, "remaining_units": 500,
         "expire_at": now + 3600, "period": "one_time"},
    ]}}
    norm = zcode.normalize_balance(body, now=now)
    by_name = {p["name"]: p for p in norm["parts"]}
    assert "过期包" not in by_name and "周期包" in by_name and "有效包" in by_name
    assert norm["total"] == 600 and norm["remaining"] == 590
    # 周期包的 period_end 是重置点（过期也保留，照参考实现）：recurring=True，到期列拿 period_end
    assert by_name["周期包"]["recurring"] is True and by_name["周期包"]["expires_at"] != ""
    assert by_name["有效包"]["recurring"] is False and by_name["有效包"]["expires_at"] != ""


def test_normalize_balance_derives_from_active_plans_and_marks_pending():
    now = 1_800_000_000
    body = {"data": {"balances": [], "plans": [
        {"name": "过期活动", "status": "active", "ends_at": now - 3600,
         "entitlements": [{"unit_type": "token", "grant_units": 700, "show_name": "过期派生", "period": "one_time"}]},
        {"name": "有效活动", "status": "active", "starts_at": now - 60, "ends_at": now + 3600,
         "entitlements": [{"unit_type": "token", "grant_units": 300, "show_name": "有效派生", "effective_at": now - 60}]},
        {"name": "待生效活动", "status": "active", "starts_at": now + 600, "ends_at": now + 7200,
         "entitlements": [{"unit_type": "token", "grant_units": 200, "show_name": "待生效", "effective_at": now + 600}]},
    ]}}
    norm = zcode.normalize_balance(body, now=now)
    by_name = {p["name"]: p for p in norm["parts"]}
    assert "过期派生" not in by_name and "有效派生" in by_name and "待生效" in by_name
    assert by_name["有效派生"]["remaining"] == 300 and by_name["有效派生"]["pending"] is False
    assert by_name["待生效"]["remaining"] == 0 and by_name["待生效"]["pending"] is True
    assert norm["total"] == 500 and norm["remaining"] == 300


def test_probe_reports_ok_and_passes_no_session_through():
    fake = Fake({LIMIT: [(200, LIMITS_OK)], SUBS: [(200, SUBS_OK)]})
    res = zc(fake).probe()
    assert res.result == "ok" and res.points_after == 200 and res.message.startswith("登录态正常")
    fake = Fake({LIMIT: [(401, "no")], BALANCE: [(401, "no")]})
    assert zc(fake).probe().result == "no_session"


def test_checkin_is_unsupported_and_sends_nothing():
    fake = Fake({})
    adapter = zc(fake)
    assert adapter.capabilities == ("probe", "balance")
    res = adapter.checkin()
    assert (res.result, res.code) == ("unsupported", "unsupported")
    assert fake.requests == []


def test_missing_token_is_a_credential_problem():
    fake = Fake({})
    res = zc(fake, token="").probe()
    assert (res.result, res.code) == ("failed", "no_credential")
    assert fake.requests == []


def test_zcode_is_registered_readonly_platform():
    assert REAL_ADAPTERS["zcode"] is zcode.ZCodeAdapter
    assert registry.get_platform("zcode")["tier"] == "A"
    assert registry.has_checkin("zcode") is False
    catalog = {action["key"]: action for action in runner.catalog()["actions"]}
    assert "zcode" in catalog["balance_sync"]["platforms"]
    assert "zcode" not in catalog["checkin"]["platforms"]
