"""F04：mirasim 只读适配器测试。接口形状来自 techysy/CreditDaddy 的 src/mirasimClient.js（只取事实），本地回放。"""
import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

from helpers import Fake  # noqa: E402

from app import config  # noqa: E402
from app.adapters import mirasim, registry  # noqa: E402
from app.adapters.factory import REAL_ADAPTERS, get_adapter  # noqa: E402
from app.services import runner  # noqa: E402

ME = ("GET", "/auth/me")
ACT = ("GET", "/v1/credits/activity")
CRED = {"token": "mi-token-1"}
TZ = ZoneInfo(config.TIMEZONE)


def ms(year, month, day):
    return int(datetime(year, month, day, tzinfo=TZ).timestamp() * 1000)


def mi(fake, **cred):
    return get_adapter("mirasim", credential=json.dumps({**CRED, **cred}), transport=fake)


def test_probe_reads_profile_from_auth_host():
    fake = Fake({ME: [(200, {"id": "u-1", "name": "张三", "email": "z@example.com", "plan": "pro",
                             "plan_exp": 1790000000})]})
    res = mi(fake).probe()
    assert res.result == "ok" and res.detail == {"username": "张三", "uid": "u-1", "plan": "pro"}
    assert fake.requests[0][1] == "auth.mirasim.ai"
    assert fake.headers(0)["authorization"] == "Bearer mi-token-1"
    assert fake.paths() == [ME[1]]


def test_probe_401_500_and_empty():
    fake = Fake({ME: [(401, {"detail": "unauthorized"})]})
    res = mi(fake).probe()
    assert (res.result, res.session_valid, res.code) == ("no_session", False, "401")
    fake = Fake({ME: [(500, "boom")]})
    assert mi(fake).probe().result == "failed"
    fake = Fake({ME: [(200, {})]})
    assert mi(fake).probe().result == "failed"
    fake = Fake({ME: [(200, {"email": "only@example.com", "id": 7})]})
    res = mi(fake).probe()
    assert res.result == "ok" and res.detail == {"username": "only@example.com", "uid": "7"}


def test_balance_maps_lots_units_expiry_and_expiries():
    activity = {"balance": {"remaining": 765, "lots": [
        {"kind": "carry", "credits": 1000, "remaining": 765,
         "grantedAt": ms(2026, 12, 1), "expiresAt": ms(2027, 2, 22)},
        {"kind": "token_pack", "credits": 500, "remaining": 0,
         "grantedAt": ms(2026, 11, 1), "expiresAt": ms(2027, 1, 1)},
        {"kind": "code", "credits": 100, "remaining": 60, "reward": {"campaign": "invite"},
         "grantedAt": ms(2026, 12, 10), "expiresAt": ms(2027, 3, 1)},
    ]}}
    fake = Fake({ACT: [(200, activity)]})
    res = mi(fake).balance()
    assert res.result == "ok" and (res.points_before, res.points_after) == (8, 8)
    detail = res.detail
    assert (detail["points_exact"], detail["total_points"], detail["used_points"]) == (7.65, 11.0, 3.35)
    assert fake.requests[0][1] == "relay.mirasim.ai"
    packages = detail["packages"]
    assert [p["product"] for p in packages] == ["token_pack", "carry", "code"]   # 按到期日排
    assert packages[0] == {"total": 5.0, "left": 0.0, "used": 5.0, "expire_at": "2027-01-01",
                           "start_at": "2026-11-01", "package_type": "Token 包", "source": "mirasim 额度",
                           "product": "token_pack", "unit": "额度", "status": "exhausted"}
    assert (packages[1]["total"], packages[1]["left"], packages[1]["used"]) == (10.0, 7.65, 2.35)
    assert packages[1]["package_type"] == "原有余额" and packages[1]["status"] == "active"
    assert (packages[2]["total"], packages[2]["left"], packages[2]["used"]) == (1.0, 0.6, 0.4)
    assert packages[2]["package_type"] == "邀请奖励"
    assert detail["expiries"] == [{"expire_at": "2027-02-22", "points": 8},
                                  {"expire_at": "2027-03-01", "points": 1}]


def test_balance_without_remaining_sums_lots_and_clamps_negative():
    fake = Fake({ACT: [(200, {"balance": {"lots": [{"kind": "carry", "credits": 200, "remaining": 100}]}})]})
    res = mi(fake).balance()
    assert res.result == "ok" and res.points_after == 1
    assert (res.detail["points_exact"], res.detail["total_points"], res.detail["used_points"]) == (1.0, 2.0, 1.0)
    fake = Fake({ACT: [(200, {"balance": {"remaining": -5, "lots": [
        {"kind": "carry", "credits": 200, "remaining": -5, "expiresAt": ms(2027, 1, 1)}]}})]})
    res = mi(fake).balance()
    assert res.result == "ok" and res.points_after == 0 and res.detail["points_exact"] == 0.0
    assert res.detail["expiries"] == []


def test_balance_errors_and_region_rate_limit():
    fake = Fake({ACT: [(429, {"error": "region"})]})
    res = mi(fake).balance()
    assert (res.result, res.code, res.retry_after) == ("cooldown", "429", 300)
    assert "代理" in res.message and "429" in res.message
    fake = Fake({ACT: [(401, {})]})
    assert mi(fake).balance().result == "no_session"
    fake = Fake({ACT: [(500, "boom")]})
    assert mi(fake).balance().result == "failed"
    fake = Fake({ACT: [(200, {"balance": {"lots": []}})]})
    res = mi(fake).balance()
    assert (res.result, res.code) == ("failed", "no_balance")


def test_checkin_is_unsupported_and_sends_nothing():
    fake = Fake({})
    adapter = mi(fake)
    assert adapter.capabilities == ("probe", "balance")
    res = adapter.checkin()
    assert (res.result, res.code) == ("unsupported", "unsupported")
    assert fake.requests == []


def test_missing_token_is_a_credential_problem():
    fake = Fake({})
    res = mi(fake, token="").probe()
    assert (res.result, res.code) == ("failed", "no_credential")
    assert fake.requests == []


def test_mirasim_is_registered_readonly_platform():
    assert REAL_ADAPTERS["mirasim"] is mirasim.MirasimAdapter
    assert registry.get_platform("mirasim")["tier"] == "A"
    assert registry.has_checkin("mirasim") is False
    catalog = {action["key"]: action for action in runner.catalog()["actions"]}
    assert "mirasim" in catalog["balance_sync"]["platforms"]
    assert "mirasim" not in catalog["checkin"]["platforms"]
