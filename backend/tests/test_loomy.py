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
INVITES = ("GET", "/api/v1/invitation-codes")
CRED = {"token": "lo-token-1"}
TODAY = config.today().isoformat()


def ok(data):
    return (200, {"success": True, "data": data})


def lo(fake, **cred):
    return get_adapter("loomy", credential=json.dumps({**CRED, **cred}), transport=fake)


def body_at(fake, index):
    return json.loads(fake.requests[index][4].decode("utf-8"))


def ok_inv(items):
    return (200, {"code": "000000", "data": {"list": items}})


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
    # 每日赠送积分当天不清零就作废：有剩余时挂今天到期（永久积分不挂）
    assert detail["packages"][1]["expire_at"] == config.today().isoformat() and detail["packages"][1]["status"] == "active"
    assert detail["packages"][0]["expire_at"] == "" and detail["expiries"] == [
        {"expire_at": config.today().isoformat(), "points": 400, "label": "每日赠送积分"}]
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


def test_invites_normalizes_both_wire_shapes_and_is_read_only():
    fake = Fake({INVITES: [ok_inv([
        {"inviteCode": "ABC123", "usedCount": 2, "maxUses": 15, "status": "active"},
        {"id": "x-1", "code": "XYZ", "usedCount": "1", "limit": 5, "status": ""},
        {"inviteCode": "", "code": ""},
    ])]})
    res = lo(fake).invites()
    assert res["ok"] is True and res["supported"] is True
    assert res["invites"] == [
        {"id": "ABC123", "code": "ABC123", "used": 2, "limit": 15, "status": "active"},
        {"id": "x-1", "code": "XYZ", "used": 1, "limit": 5, "status": ""},
    ]
    assert "只读展示" in res["note"]
    assert fake.requests[0][1] == "loomyad.xunfei.cn" and fake.headers(0)["token"] == "lo-token-1"
    assert fake.paths() == [INVITES[1]]
    assert CHECKIN[1] not in fake.paths() and FIRST[1] not in fake.paths()


def test_invites_empty_list_initializes_first_login_then_requeries():
    fake = Fake({INVITES: [ok_inv([]), ok_inv([{"inviteCode": "NEW1", "usedCount": 0, "maxUses": 15,
                                                "status": "active"}])],
                 FIRST: [ok({})]})
    res = lo(fake).invites()
    assert res["ok"] is True and [row["code"] for row in res["invites"]] == ["NEW1"]
    assert fake.paths() == [INVITES[1], FIRST[1], INVITES[1]]
    assert fake.requests[1][0] == "POST"


def test_invites_auth_lost_and_errors():
    for payload in ({"code": "100002", "desc": "会话失效"}, {"code": "020002"}):
        fake = Fake({INVITES: [(200, payload)]})
        res = lo(fake).invites()
        assert res["ok"] is False and res["supported"] is True and res["code"] == payload["code"]
        assert "会话已失效" in res["error"]
    fake = Fake({INVITES: [(401, {})]})
    res = lo(fake).invites()
    assert res["ok"] is False and res["code"] == "401"
    fake = Fake({INVITES: [(200, {"code": "999999", "desc": "boom"})]})
    res = lo(fake).invites()
    assert res["ok"] is False and "boom" in res["error"]
    fake = Fake({INVITES: [(500, "x")]})
    assert lo(fake).invites()["ok"] is False
    fake = Fake({})
    res = lo(fake, token="").invites()
    assert res["ok"] is False and "凭据不可用" in res["error"] and fake.requests == []


def test_base_overrides_route_workspace_and_points_calls():
    fake = Fake({INVITES: [ok_inv([{"inviteCode": "X1", "usedCount": 0, "maxUses": 1, "status": "active"}])]})
    res = lo(fake, points_base="http://127.0.0.1:9/").invites()
    assert res["ok"] is True and fake.requests[0][1] == "127.0.0.1"
    fake = Fake({SUMMARY: [ok({"permanent": 1, "daily": 0,
                               "dailyCheckIn": {"status": "claimed", "amount": 5000}})]})
    assert lo(fake, workspace_base="http://127.0.0.1:9/api/workspace/").probe().result == "ok"
    assert fake.requests[0][1] == "127.0.0.1" and fake.paths() == [SUMMARY[1]]


# ---------------------------------------------------------------- 本机导入（magpie plugin-auth）
def test_local_import_reads_loomy_entries_from_magpie_plugin_auth(tmp_path, monkeypatch):
    from app.adapters import local

    path = tmp_path / "plugin-auth.json"
    path.write_text(json.dumps({
        "reg": {"access": "not-a-loomy-entry"},
        "loomy": {"type": "oauth", "access": "lo-token-a", "webSession": "lo-web-a",
                  "uid": "u-1", "accountId": "acc-1", "phone": "15000009294"},
        "loomy#8n5y39": {"type": "oauth", "access": "lo-token-b", "webSession": "lo-web-b",
                        "uid": "u-2", "accountId": "acc-2", "phone": "15700001251"},
    }), encoding="utf-8")
    monkeypatch.setenv("AICTRL_MAGPIE_AUTH", str(path))

    items = local.scan("loomy")
    assert [(i["ready"], i["label"]) for i in items] == [
        (True, "讯飞 Loomy 150****9294"), (True, "讯飞 Loomy 157****1251")]
    assert items[0]["source"] == str(path) + "#loomy" and all("lo-token" not in json.dumps(i) for i in items)
    cred_json, edition, label = local.credential_for("loomy", str(path) + "#loomy#8n5y39")
    cred = json.loads(cred_json)
    assert (cred["token"], cred["webSession"], cred["uid"], cred["accountId"]) == (
        "lo-token-b", "lo-web-b", "u-2", "acc-2")
    assert edition == "cn" and label == "讯飞 Loomy 157****1251" and "_label" not in cred
    assert registry.get_platform("loomy")["local_import"] is True and "loomy" in local.PLATFORMS

    # 没有访问令牌的条目如实报错，不静默略过
    path.write_text(json.dumps({"loomy": {"type": "oauth", "webSession": "only-web"}}), encoding="utf-8")
    bad = local.scan("loomy")
    assert len(bad) == 1 and bad[0]["ready"] is False and "访问令牌" in bad[0]["error"]
    # magpie 文件不存在（或没有 Loomy 条目）时返回空列表
    monkeypatch.setenv("AICTRL_MAGPIE_AUTH", str(tmp_path / "missing.json"))
    assert local.scan("loomy") == []
