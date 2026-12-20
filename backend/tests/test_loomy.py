"""F04：讯飞 Loomy 适配器测试。接口形状来自 techysy/CreditDaddy 的 src/loomyClient.js（只取事实），本地回放。"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

from helpers import Fake  # noqa: E402

from app import config  # noqa: E402
from app.adapters import loomy, registry  # noqa: E402
from app.adapters.factory import REAL_ADAPTERS, get_adapter  # noqa: E402
from app.services import runner  # noqa: E402

SUMMARY = ("GET", "/api/workspace/auth/points-summary")
CHECKIN = ("POST", "/api/workspace/points/daily-check-in")
FIRST = ("POST", "/api/workspace/points/first-login")
CRED = {"token": "lo-token-1"}
TODAY = config.today().isoformat()


def ok(data):
    return (200, {"success": True, "data": data})


def lo(fake, **cred):
    return get_adapter("loomy", credential=json.dumps({**CRED, **cred}), transport=fake)


def body_at(fake, index):
    return json.loads(fake.requests[index][4].decode("utf-8"))


def test_probe_reads_summary_with_loomy_headers():
    fake = Fake({SUMMARY: [ok({"permanent": 1200, "daily": 0,
                               "dailyCheckIn": {"status": "available", "amount": 5000, "businessDate": TODAY}})]})
    res = lo(fake).probe()
    assert res.result == "ok" and res.points_after == 1200
    headers = fake.headers(0)
    assert headers["token"] == "lo-token-1" and headers["x-loomy-client"] == "loomy-desktop/2.0.0"
    assert fake.requests[0][1] == "loomy.xunfei.cn"
    assert fake.paths() == [SUMMARY[1]]


def test_auth_and_error_mapping():
    fake = Fake({SUMMARY: [(401, {"success": False, "message": "unauthorized"})]})
    res = lo(fake).probe()
    assert (res.result, res.session_valid, res.code) == ("no_session", False, "401")
    fake = Fake({SUMMARY: [(200, {"success": False, "code": "UNAUTHENTICATED"})]})
    assert lo(fake).probe().result == "no_session"
    # 2026-12-21 匿名实测的真实形态：假 token → HTTP 401 {"success":false,"code":"100002","error":"会话失效"}
    fake = Fake({SUMMARY: [(200, {"success": False, "code": "100002", "error": "会话失效"})]})
    assert lo(fake).probe().result == "no_session"
    fake = Fake({SUMMARY: [(500, "boom")]})
    assert lo(fake).probe().result == "failed"
    fake = Fake({SUMMARY: [(200, {"success": False, "message": "data broken"})]})
    res = lo(fake).probe()
    assert res.result == "failed" and "data broken" in res.message
    fake = Fake({SUMMARY: [(200, "not json")]})
    assert lo(fake).probe().result == "failed"


def test_balance_claimed_splits_permanent_and_daily():
    fake = Fake({SUMMARY: [ok({"permanent": 1000, "daily": 400,
                               "dailyCheckIn": {"status": "claimed", "amount": 5000, "businessDate": TODAY,
                                                "resetsAt": "2026-12-21T16:00:00Z"}})]})
    res = lo(fake).balance()
    assert res.result == "ok" and res.points_after == 1400
    detail = res.detail
    assert (detail["points_exact"], detail["total_points"], detail["used_points"]) == (1400, 6000, 4600)
    assert [p["package_type"] for p in detail["packages"]] == ["永久积分", "每日赠送积分"]
    assert (detail["packages"][0]["total"], detail["packages"][0]["left"]) == (1000, 1000)
    assert (detail["packages"][1]["total"], detail["packages"][1]["left"], detail["packages"][1]["used"]) == \
        (5000, 400, 4600)
    assert detail["packages"][1]["expire_at"] == "" and detail["packages"][1]["status"] == "active"
    assert detail["checkin"] == {"done": True, "status": "claimed", "reward": 5000.0,
                                 "business_date": TODAY, "resets_at": "2026-12-21T16:00:00Z"}


def test_balance_waiting_checkin_does_not_assume_daily_limit():
    fake = Fake({SUMMARY: [ok({"permanent": 1200, "daily": 0,
                               "dailyCheckIn": {"status": "available", "amount": 5000}})]})
    detail = lo(fake).balance().detail
    assert (detail["points_exact"], detail["total_points"], detail["used_points"]) == (1200, 1200, 0)
    assert [p["package_type"] for p in detail["packages"]] == ["永久积分"]
    assert detail["checkin"]["done"] is False and detail["checkin"]["status"] == "available"


def test_balance_uses_explicit_daily_limit_and_consumed():
    fake = Fake({SUMMARY: [ok({"permanent": 0, "daily": 100, "dailyLimitPoints": 5000, "dailyConsumedPoints": 4900,
                               "dailyCheckIn": {"status": "claimed", "amount": 5000}})]})
    res = lo(fake).balance()
    assert res.points_after == 100
    assert (res.detail["total_points"], res.detail["used_points"]) == (5000, 4900)
    package = res.detail["packages"][0]
    assert package["package_type"] == "每日赠送积分"
    assert (package["total"], package["left"], package["used"]) == (5000, 100, 4900)


def test_balance_initializes_first_login_when_summary_is_empty():
    fake = Fake({SUMMARY: [ok({}), ok({"permanent": 300, "daily": 0,
                                       "dailyCheckIn": {"status": "claimed", "amount": 5000}})],
                 FIRST: [ok({})]})
    res = lo(fake).balance()
    assert res.result == "ok" and res.points_after == 300
    assert fake.paths() == [SUMMARY[1], FIRST[1], SUMMARY[1]]
    assert fake.requests[1][0] == "POST"


def test_checkin_already_does_not_post():
    fake = Fake({SUMMARY: [ok({"permanent": 1000, "daily": 400,
                               "dailyCheckIn": {"status": "claimed", "amount": 5000, "businessDate": TODAY}})]})
    res = lo(fake).checkin()
    assert res.result == "already" and res.points_after == 1400
    assert CHECKIN[1] not in fake.paths()


def test_checkin_posts_business_date_and_reports_gained():
    fake = Fake({
        SUMMARY: [ok({"permanent": 1200, "daily": 0,
                      "dailyCheckIn": {"status": "available", "amount": 5000, "businessDate": TODAY}}),
                  ok({"permanent": 1200, "daily": 5000,
                      "dailyCheckIn": {"status": "claimed", "amount": 5000, "businessDate": TODAY}})],
        CHECKIN: [ok({"dailyCheckIn": {"status": "claimed", "amount": 5000}})],
    })
    res = lo(fake).checkin()
    assert (res.result, res.gained_points, res.writes, res.points_after) == ("ok", 5000, 1, 6200)
    assert fake.paths() == [SUMMARY[1], CHECKIN[1], SUMMARY[1]]
    assert body_at(fake, 1) == {"businessDate": TODAY}
    headers = fake.headers(1)
    assert headers["content-type"] == "application/json" and headers["origin"] == "https://loomy.xunfei.cn"


def test_checkin_retries_once_when_server_date_changed():
    later = "2026-12-22"
    fake = Fake({
        SUMMARY: [ok({"permanent": 1200, "daily": 0,
                      "dailyCheckIn": {"status": "available", "amount": 5000, "businessDate": TODAY}}),
                  ok({"permanent": 1200, "daily": 0,
                      "dailyCheckIn": {"status": "available", "amount": 5000, "businessDate": later}}),
                  ok({"permanent": 1200, "daily": 5000,
                      "dailyCheckIn": {"status": "claimed", "amount": 5000, "businessDate": later}})],
        CHECKIN: [(200, {"success": False, "code": "DAILY_CHECK_IN_DATE_CHANGED", "message": "date changed"}),
                  ok({"dailyCheckIn": {"status": "claimed", "amount": 5000}})],
    })
    res = lo(fake).checkin()
    assert res.result == "ok" and res.gained_points == 5000
    assert body_at(fake, 1) == {"businessDate": TODAY} and body_at(fake, 3) == {"businessDate": later}
    assert fake.paths() == [SUMMARY[1], CHECKIN[1], SUMMARY[1], CHECKIN[1], SUMMARY[1]]


def test_checkin_verification_required_and_rejected():
    base = {"permanent": 1200, "daily": 0,
            "dailyCheckIn": {"status": "available", "amount": 5000, "businessDate": TODAY}}
    fake = Fake({SUMMARY: [ok(base)], CHECKIN: [(200, {"success": False, "message": "需要验证",
                                                       "code": "FREE_REWARD_VERIFICATION_REQUIRED"})]})
    res = lo(fake).checkin()
    assert (res.result, res.code) == ("failed", "FREE_REWARD_VERIFICATION_REQUIRED")
    assert "Loomy 客户端内手动领取" in res.message
    fake = Fake({SUMMARY: [ok(base)], CHECKIN: [(200, {"success": False, "message": "被拒",
                                                       "code": "FREE_REWARD_REJECTED"})]})
    res = lo(fake).checkin()
    assert (res.result, res.code) == ("failed", "FREE_REWARD_REJECTED")
    assert "暂不满足领取条件" in res.message


def test_checkin_inactive_and_dry_run_do_not_post():
    fake = Fake({SUMMARY: [ok({"permanent": 0, "daily": 0, "dailyCheckIn": {"status": "inactive"}})]})
    res = lo(fake).checkin()
    assert res.result == "inactive" and CHECKIN[1] not in fake.paths()
    fake = Fake({SUMMARY: [ok({"permanent": 1200, "daily": 0,
                               "dailyCheckIn": {"status": "available", "amount": 5000, "businessDate": TODAY}})]})
    adapter = get_adapter("loomy", credential=json.dumps(CRED), dry_run=True, transport=fake)
    res = adapter.checkin()
    assert res.result == "dry_run" and CHECKIN[1] not in fake.paths()


def test_missing_token_is_a_credential_problem():
    fake = Fake({})
    res = lo(fake, token="").probe()
    assert (res.result, res.code) == ("failed", "no_credential")
    assert fake.requests == []


def test_loomy_is_registered_with_checkin_and_balance():
    assert REAL_ADAPTERS["loomy"] is loomy.LoomyAdapter
    assert registry.get_platform("loomy")["tier"] == "A"
    assert registry.has_checkin("loomy") is True
    catalog = {action["key"]: action for action in runner.catalog()["actions"]}
    assert "loomy" in catalog["checkin"]["platforms"]
    assert "loomy" in catalog["balance_sync"]["platforms"]
