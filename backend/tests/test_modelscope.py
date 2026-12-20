"""F04：ModelScope（魔搭）只读适配器测试。接口形状来自 techysy/CreditDaddy 的 src/modelscopeClient.js（只取事实），本地回放。"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

from helpers import Fake  # noqa: E402

from app import config  # noqa: E402
from app.adapters import modelscope, registry  # noqa: E402
from app.adapters.factory import REAL_ADAPTERS, get_adapter  # noqa: E402
from app.services import runner  # noqa: E402

BALANCE = ("GET", "/openapi/v1/magicubes/balance")
TX = ("GET", "/openapi/v1/magicubes/transactions")
COOKIE = "session-id=abc; csrftoken=x"
CRED = {"cookie": COOKIE}


def ms(fake, **cred):
    return get_adapter("modelscope", credential=json.dumps({**CRED, **cred}), transport=fake)


def test_probe_reads_total_balance_and_sends_cookie():
    fake = Fake({BALANCE: [(200, {"data": {"total_balance": 1234, "available_balance": 1200}})]})
    res = ms(fake).probe()
    assert res.result == "ok" and res.points_after == 1234
    assert res.detail == {"points": 1234, "points_exact": 1234}
    headers = fake.headers(0)
    assert headers["cookie"] == COOKIE
    assert headers["referer"].startswith("https://modelscope.cn/magicube/usage")
    assert "Mozilla/5.0" in headers["user-agent"]
    assert fake.paths() == [BALANCE[1]]


def test_balance_parsers_and_fallbacks():
    assert modelscope.balance_of({"data": {"available_balance": 899.99}}) == 899.99
    assert modelscope.balance_of({"data": {"balance": {"amount": 50}}}) == 50
    assert modelscope.balance_of({"result": {"totalBalance": "12"}}) == 12
    assert modelscope.balance_of({"amount": 7}) == 7
    assert modelscope.balance_of({"data": {"total_balance": None}}) is None
    assert modelscope.balance_of({"data": {"total_balance": True}}) is None
    assert modelscope.balance_of({}) is None
    fake = Fake({BALANCE: [(200, {"data": {"available_balance": 899.99}})]})
    res = ms(fake).balance()
    assert (res.result, res.points_before, res.points_after, res.detail["points_exact"]) == ("ok", 900, 900, 899.99)


def test_probe_401_is_no_session_and_garbage_is_failed():
    fake = Fake({BALANCE: [(401, {"success": False, "code": "InvalidAuthentication"})]})
    res = ms(fake).probe()
    assert (res.result, res.session_valid, res.code) == ("no_session", False, "401")
    fake = Fake({BALANCE: [(200, {"data": {}})]})
    assert ms(fake).probe().result == "failed"
    fake = Fake({BALANCE: [(500, "boom")]})
    res = ms(fake).balance()
    assert res.result == "failed" and res.code == "500"


def test_missing_cookie_is_a_credential_problem():
    fake = Fake({})
    res = ms(fake, cookie="").probe()
    assert (res.result, res.code) == ("failed", "no_credential")
    assert fake.requests == []


def test_checkin_is_unsupported_and_sends_nothing():
    fake = Fake({})
    adapter = ms(fake)
    assert adapter.capabilities == ("probe", "balance")
    res = adapter.checkin()
    assert (res.result, res.code) == ("unsupported", "unsupported")
    assert fake.requests == []


def test_points_detail_maps_earn_spend_expire_and_window():
    today = config.today().isoformat()
    records = [
        {"type": "EARN", "expire_days": 1, "total_amount": 200, "date": today},
        {"type": "EARN", "expire_days": 90, "total_amount": 50, "date": today},
        {"type": "EARN", "expire_days": 90, "amount": 50, "gmt_created": f"{today} 12:00:00"},
        {"type": "SPEND_CONFIRM", "total_amount": 10, "date": today},
        {"type": "EXPIRE", "total_amount": 5, "date": today},
        {"type": "EARN", "total_amount": 1, "date": "2020-01-01"},
        {"type": "SOMETHING_ELSE", "total_amount": 7, "date": today},
    ]
    fake = Fake({BALANCE: [(200, {"data": {"total_balance": 300, "available_balance": 300}})],
                 TX: [(200, {"data": {"records": records}})]})
    detail = ms(fake).points_detail(days=7, limit=2)
    assert detail["ok"] is True and detail["records_supported"] is True
    assert detail["balance"] == {"points": 300, "points_exact": 300, "total": None, "used": None,
                                 "is_subscribed": False}
    charge, usage = detail["charge"], detail["usage"]
    assert (charge["ok"], charge["total_count"], len(charge["items"])) == (True, 3, 2)
    assert charge["items"][0]["change"] == 200 and charge["items"][0]["change_type"] == "EARN"
    assert charge["items"][0]["source"] == "魔粒发放" and charge["items"][0]["change"] == 200
    assert charge["items"][1]["change"] == 50
    assert (usage["ok"], usage["total_count"], len(usage["items"])) == (True, 2, 2)
    assert {item["change"] for item in usage["items"]} == {-10, -5}
    assert {item["source"] for item in usage["items"]} == {"魔粒消耗", "魔粒过期"}
    assert fake.query(1) == {"page": "1", "page_size": "50"}
    assert detail["packages"] == [] and detail["packages_supported"] is False
    assert detail["expiries"] == []


def test_points_detail_keeps_balance_when_transactions_fail():
    fake = Fake({BALANCE: [(200, {"data": {"total_balance": 300}})], TX: [(500, "boom")]})
    detail = ms(fake).points_detail()
    assert detail["ok"] is True and detail["balance"]["points"] == 300
    assert detail["records_supported"] is False
    assert detail["charge"]["ok"] is False and detail["usage"]["ok"] is False
    assert "500" in detail["charge"]["error"]


def test_points_detail_session_lost_is_not_ok():
    fake = Fake({BALANCE: [(401, {"success": False})]})
    detail = ms(fake).points_detail()
    assert detail["ok"] is False and detail["code"] == "401" and "失效" in detail["error"]
    assert detail["balance"] is None


def test_modelscope_is_registered_readonly_platform():
    assert REAL_ADAPTERS["modelscope"] is modelscope.ModelScopeAdapter
    assert registry.get_platform("modelscope")["tier"] == "A"
    assert registry.has_checkin("modelscope") is False
    catalog = {action["key"]: action for action in runner.catalog()["actions"]}
    assert "modelscope" in catalog["balance_sync"]["platforms"]
    assert "modelscope" not in catalog["checkin"]["platforms"]
