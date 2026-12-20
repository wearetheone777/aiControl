"""F04：千问办公（QwenWork）只读适配器测试。接口形状来自 techysy/CreditDaddy 的 src/qwenworkClient.js（只取事实），本地回放。"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

from helpers import Fake  # noqa: E402

from app.adapters import qwenwork, registry  # noqa: E402
from app.adapters.factory import REAL_ADAPTERS, get_adapter  # noqa: E402
from app.services import runner  # noqa: E402

CTX = ("GET", "/api/v1/adapter/user/account-context")
CRED = {"token": "qw-token-1", "edition": "cn"}


def ctx(user=None, plan=None, quota=None, wrap=True):
    data = {"user": user if user is not None else {"id": "u-9", "name": "张三", "email": "z@example.com",
                                                   "is_biz": False},
            "plan": plan if plan is not None else {"name": "个人基础版"},
            "quota": quota if quota is not None else {"total": None, "used": None, "remaining": 899.99,
                                                      "exceeded": False}}
    return {"code": "ok", "data": data} if wrap else data


def qw(fake, **cred):
    return get_adapter("qwenwork", credential=json.dumps({**CRED, **cred}), transport=fake)


def test_probe_reads_user_and_sends_client_headers():
    fake = Fake({CTX: [(200, ctx())]})
    res = qw(fake).probe()
    assert res.result == "ok" and res.detail == {"username": "张三", "uid": "u-9"}
    headers = fake.headers(0)
    assert headers["authorization"] == "Bearer qw-token-1"
    assert headers["user-agent"] == "qoderwork/2.1.0"
    assert headers["x-qwenwork-version"] == "2.1.0"
    assert headers["x-qwenwork-release-version"] == "2.1.0-26111906"
    assert headers["x-qwenwork-build"] == "26111906"
    assert headers["x-qwenwork-channel"] == "stable"
    assert headers["x-qwenwork-platform"] in ("win32", "darwin", "linux") and headers["x-qwenwork-arch"]
    assert fake.requests[0][1] == "gateway.qwenwork.cn"
    assert fake.query(0) == {"include": "user,plan,quota,page,data_sharing"}


def test_intl_edition_uses_intl_gateway():
    fake = Fake({CTX: [(200, ctx())]})
    assert qw(fake, edition="intl").probe().result == "ok"
    assert fake.requests[0][1] == "gateway.qwenwork.ai"
    fake = Fake({CTX: [(200, ctx())]})
    assert qw(fake, edition="").probe().result == "ok"          # 不写版本按国内版
    assert fake.requests[0][1] == "gateway.qwenwork.cn"


def test_probe_accepts_unwrapped_data_and_falls_back_to_email():
    payload = ctx(user={"id": "u-1", "name": "", "email": "a@b.c"}, wrap=False)
    fake = Fake({CTX: [(200, payload)]})
    res = qw(fake).probe()
    assert res.result == "ok" and res.detail["username"] == "a@b.c"


def test_probe_auth_and_errors():
    for status in (401, 403):
        fake = Fake({CTX: [(status, {"errorCode": "INVALID_TOKEN", "errorMessage": "token is invalid"})]})
        res = qw(fake).probe()
        assert (res.result, res.session_valid, res.code) == ("no_session", False, str(status))
    fake = Fake({CTX: [(500, "boom")]})
    assert qw(fake).probe().result == "failed"
    fake = Fake({CTX: [(200, {"code": "ok", "data": {"plan": {}, "quota": {}}})]})
    assert qw(fake).probe().result == "failed"


def test_personal_quota_uses_remaining_when_total_used_null():
    fake = Fake({CTX: [(200, ctx())]})
    res = qw(fake).balance()
    assert res.result == "ok" and (res.points_before, res.points_after) == (900, 900)
    detail = res.detail
    assert (detail["points_exact"], detail["total_points"], detail["used_points"]) == (899.99, None, None)
    assert detail["plan"] == "个人基础版" and detail["exceeded"] is False and detail["is_subscribed"] is False
    package = detail["packages"][0]
    assert (package["total"], package["left"], package["used"]) == (899.99, 899.99, None)
    assert package["package_type"] == "个人基础版" and package["source"] == "千问办公积分"
    assert package["unit"] == "积分" and package["status"] == "active" and package["expire_at"] == ""


def test_team_quota_falls_back_to_total_minus_used():
    fake = Fake({CTX: [(200, ctx(user={"id": "u-1", "name": "团队", "is_biz": True},
                                      quota={"total": 1000, "used": 200, "remaining": None, "exceeded": False}))]})
    res = qw(fake).balance()
    assert res.result == "ok" and res.points_after == 800
    assert (res.detail["total_points"], res.detail["used_points"]) == (1000, 200)
    assert res.detail["is_subscribed"] is True
    package = res.detail["packages"][0]
    assert (package["total"], package["left"], package["used"]) == (1000, 800, 200)


def test_zero_balance_is_exhausted_and_exceeded_flag():
    fake = Fake({CTX: [(200, ctx(quota={"total": None, "used": None, "remaining": 0, "exceeded": False}))]})
    res = qw(fake).balance()
    assert res.result == "ok" and res.points_after == 0
    assert res.detail["exceeded"] is True and res.detail["packages"][0]["status"] == "exhausted"
    fake = Fake({CTX: [(200, ctx(quota={"total": 100, "used": 10, "remaining": 90, "exceeded": True}))]})
    assert qw(fake).balance().detail["exceeded"] is True


def test_missing_quota_or_all_null_is_failed():
    fake = Fake({CTX: [(200, {"code": "ok", "data": {"user": {"id": "u"}, "plan": {}}})]})
    res = qw(fake).balance()
    assert (res.result, res.code) == ("failed", "no_quota")
    fake = Fake({CTX: [(200, ctx(quota={"total": None, "used": None, "remaining": None}))]})
    res = qw(fake).balance()
    assert (res.result, res.code) == ("failed", "no_balance")
    fake = Fake({CTX: [(401, {"errorCode": "INVALID_TOKEN"})]})
    assert qw(fake).balance().result == "no_session"


def test_checkin_is_unsupported_and_sends_nothing():
    fake = Fake({})
    adapter = qw(fake)
    assert adapter.capabilities == ("probe", "balance")
    res = adapter.checkin()
    assert (res.result, res.code) == ("unsupported", "unsupported")
    assert fake.requests == []


def test_missing_token_and_bad_edition():
    fake = Fake({})
    res = qw(fake, token="").probe()
    assert (res.result, res.code) == ("failed", "no_credential")
    res = qw(fake, edition="global").probe()
    assert (res.result, res.code) == ("failed", "no_credential")
    assert "edition" in res.message and fake.requests == []


def test_qwenwork_is_registered_readonly_platform():
    assert REAL_ADAPTERS["qwenwork"] is qwenwork.QwenWorkAdapter
    assert registry.get_platform("qwenwork")["tier"] == "A"
    assert registry.has_checkin("qwenwork") is False and registry.has_checkin("qwenwork", "intl") is False
    catalog = {action["key"]: action for action in runner.catalog()["actions"]}
    assert "qwenwork" in catalog["balance_sync"]["platforms"]
    assert "qwenwork" not in catalog["checkin"]["platforms"]
