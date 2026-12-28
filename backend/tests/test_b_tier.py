"""P6 接入的三个真实适配器（豆包、有道 LobsterAI、智谱清言）及相关公共逻辑的测试。

接口都按各自的参考实现写（见各适配器的模块说明），这里用 httpx 回放验证判定，不联网；
三个平台都没有用真实账号在平台上联调过。
"""
import hashlib
import json
import os
import sqlite3
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from helpers import Fake, jwt
from starlette.testclient import TestClient

from app import config, db, security, seed
from app.adapters import local, registry
from app.adapters import doubao as dbapi
from app.adapters import lobsterai as lb
from app.adapters import zhipu as zp
from app.adapters.base import retryable
from app.adapters.factory import REAL_ADAPTERS, get_adapter
from app.adapters.mock import MockAdapter
from app.db import init_db, reset_data
from app.main import app
from app.services import checkin_service as cs, credential_service as creds
from app.services import login_service, runner

REAL_CLIENT = httpx.Client        # 打补丁前留住真类，否则第二次建回放器会拿到第一次的客户端


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    lb._version_cache.update(value="", at=0.0, trusted=False)      # 客户端版本号的进程内缓存不跨用例
    yield


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


@pytest.fixture()
def replay(monkeypatch):
    """让所有适配器发出的 HTTP 请求都走回放器：返回记下的请求，也据此判定没发过写请求。"""
    def setup(routes):
        fake = Fake(routes)
        shared = REAL_CLIENT(transport=httpx.MockTransport(fake), timeout=5)
        monkeypatch.setattr(httpx, "Client", lambda *args, **kwargs: shared)
        return fake
    return setup


def account(platform, cred, alias="测试号"):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(json.dumps(cred, ensure_ascii=False)),
                                  "created_at": db.now()})


def sent(fake, method, path):
    return [row for row in fake.requests if row[0] == method and row[2] == path]


# ====================================================================== 豆包
D_DETAIL, D_RECORDS = "/alice/ug/campaign/v3/detail/", "/alice/ug/campaign/quota/records/"
D_CHECKIN = "/alice/ug/campaign/landing/checkin/"      # 与活动页前端一致，带结尾斜杠
D_CLAIM = "/alice/ug/campaign/item/reward/claim/"
D_PROFILE = "/alice/profile/self_brief"
D_COOKIE = {"cookie": "sessionid=sess-1; sid_guard=guard-1; ttwid=other"}
D_OK = (200, {"code": 0, "data": {"checked_in": True, "reward_amount": 20}})


def Doubao(cred=D_COOKIE, dry_run=False):
    return get_adapter("doubao", credential=json.dumps(cred), dry_run=dry_run)


def d_detail(total=100, checked=False, streak=3, tasks=()):
    return (200, {"code": 0, "msg": "success", "data": {
        "progress": {"total_amount": total},
        "tasks": [{"campaign_code": "daily_signin", "title": "每日签到", "task_status": 2,
                   "daily_checkin": {"checked_in_today": checked, "continuous_days": streak,
                                     "total_days": 10, "last_checkin_date": "2026-12-12"}}, *tasks]}})


def d_records(*records):
    return (200, {"code": 0, "data": {"records": list(records)}})


def today_record():
    return {"task_code": "daily_signin", "amount": 20, "create_time_ms": int(time.time() * 1000)}


def test_doubao_credential_accepts_header_string_and_cookie_arrays():
    arrays = {"cookies": [
        {"name": "sessionid", "value": "s1", "domain": ".doubao.com"},
        {"name": "sid_guard", "value": "g1", "domain": "www.doubao.com"},
        {"name": "tracker", "value": "x", "domain": "example.net"},          # 别的站的 Cookie 不发出去
        "uid_tt=tt-1"]}
    assert dbapi.cookie_header_of(arrays) == "sessionid=s1; sid_guard=g1; uid_tt=tt-1"
    assert dbapi.cookie_header_of({"cookie": "Cookie: sessionid=s1; sid_guard=g1"}) == "sessionid=s1; sid_guard=g1"


@pytest.mark.parametrize("cred, why", [
    ({}, "缺少 cookie"), ({"cookie": "ttwid=abc"}, "没有 sessionid"),
    ({"cookies": [{"name": "x", "value": "y"}]}, "没有 sessionid")])
def test_doubao_rejects_credentials_without_a_session_cookie(cred, why):
    res = Doubao(cred).probe()
    assert res.result == "failed" and res.code == "no_credential" and why in res.message


def test_doubao_checkin_success_reads_back_balance_and_streak(replay):
    fake = replay({("POST", D_RECORDS): [d_records({"task_code": "share", "amount": 5, "create_time_ms": 1})],
                   ("POST", D_DETAIL): [d_detail(total=120, checked=True, streak=4)],
                   ("POST", D_CHECKIN): [D_OK]})
    res = Doubao().checkin()
    assert (res.result, res.gained_points, res.points_after, res.streak_days, res.writes) == ("ok", 20, 120, 4, 1)
    assert res.detail["points"] == 120 and "签到成功 +20" in res.message
    # 只发一次签到写请求：不再发合成的 landing/report 点击事件（社区排查：合成的上报无益）
    assert [row[2] for row in fake.requests] == [D_RECORDS, D_CHECKIN, D_DETAIL]
    records, checkin = sent(fake, "POST", D_RECORDS)[0], sent(fake, "POST", D_CHECKIN)[0]
    assert json.loads(checkin[4]) == {"scene": "pc_incentive_task_mvp_v3"}
    assert checkin[1] == "www.doubao.com" and "SamanthaDoubao/" in checkin[3]["user-agent"]
    assert "sessionid=sess-1" in checkin[3]["cookie"]                # 手填的 Cookie 串原样发出去
    # 缺了客户端信封参数接口会回 invalid param；web_tab_id 每个请求现生成，web_id / tea_uuid 按账号固定
    assert "aid=497858" in checkin[5] and "web_tab_id=" in checkin[5]
    assert "web_id=76" in checkin[5] and "tea_uuid=" in checkin[5]
    assert records[5].split("web_tab_id=")[1] != checkin[5].split("web_tab_id=")[1]
    assert ("web_id=76" in records[5]) and (records[5].split("web_id=")[1].split("&")[0]
                                           == checkin[5].split("web_id=")[1].split("&")[0])
    assert (records[5].split("tea_uuid=")[1].split("&")[0]
            == checkin[5].split("tea_uuid=")[1].split("&")[0])


def test_doubao_device_ids_are_derived_from_the_credential():
    """web_id / tea_uuid 按账号凭据确定性派生：同一账号每次一致，换会话就换一份。"""
    first = dbapi.device_ids("sessionid=sess-1; sid_guard=guard-1")
    assert first == dbapi.device_ids("sessionid=sess-1; sid_guard=guard-1")
    assert len(first["web_id"]) == 19 and first["web_id"].startswith("76") and first["web_id"].isdigit()
    assert len(first["tea_uuid"]) == 16 and first["tea_uuid"].isdigit()
    assert first != dbapi.device_ids("sessionid=sess-2; sid_guard=guard-1")


def test_doubao_today_record_in_ledger_means_already(replay):
    fake = replay({("POST", D_RECORDS): [d_records(today_record())], ("POST", D_DETAIL): [d_detail(total=120, checked=True)],
                   ("POST", D_CHECKIN): [D_OK]})
    res = Doubao().checkin()
    assert (res.result, res.points_after) == ("already", 120)
    assert [row[2] for row in fake.requests] == [D_RECORDS, D_DETAIL]      # 已签就不再上报、不再提交
    # 昨天的签到记录不算今天：照常走签到
    fake.requests.clear()
    fake.routes[("POST", D_RECORDS)] = [d_records({**today_record(), "create_time_ms": int(time.time() * 1000) - 86400000})]
    assert Doubao().checkin().result == "ok" and len(sent(fake, "POST", D_CHECKIN)) == 1


def test_doubao_idempotent_reply_is_already(replay):
    fake = replay({("POST", D_RECORDS): [d_records()],
                   ("POST", D_CHECKIN): [(200, {"code": 0, "data": {"idempotent": True, "reward_amount": 20}})],
                   ("POST", D_DETAIL): [d_detail(checked=True)]})
    res = Doubao().checkin()
    assert (res.result, res.writes) == ("already", 1) and len(sent(fake, "POST", D_CHECKIN)) == 1


def test_doubao_reply_without_confirmation_is_verified_against_the_ledger(replay):
    fake = replay({("POST", D_RECORDS): [d_records(), d_records(today_record())],
                   ("POST", D_CHECKIN): [(200, {"code": 0, "data": {}})],
                   ("POST", D_DETAIL): [d_detail(total=120, checked=True)]})
    res = Doubao().checkin()
    assert (res.result, res.gained_points) == ("ok", 20) and "额度流水" in res.message
    # 流水里也没有：不算成功；复核接口本身不通：按冷却处理，下一次先查流水
    fake.requests.clear()
    fake.routes[("POST", D_RECORDS)] = [d_records()]
    assert Doubao().checkin().result == "failed"
    fake.requests.clear()
    fake.routes[("POST", D_RECORDS)] = [d_records(), (503, "busy")]
    res = Doubao().checkin()
    assert (res.result, res.writes) == ("cooldown", 1) and retryable(res.result)


def test_doubao_temporary_rejection_is_verified_before_failing(replay):
    closed = (200, {"code": 710010702, "msg": "not allowed"})
    # 被拒后活动详情显示今天已签：按已签处理；只发一次写请求（不再换载荷重试）
    fake = replay({("POST", D_RECORDS): [d_records()],
                   ("POST", D_CHECKIN): [closed, closed, closed],
                   ("POST", D_DETAIL): [d_detail(checked=True, total=120)]})
    res = Doubao().checkin()
    assert (res.result, res.code, res.points_after) == ("already", "710010702", 120)
    assert len(sent(fake, "POST", D_CHECKIN)) == 1 and json.loads(sent(fake, "POST", D_CHECKIN)[0][4]) == {
        "scene": "pc_incentive_task_mvp_v3"}
    # 流水里出现记录也算
    fake.requests.clear()
    fake.routes[("POST", D_DETAIL)] = [d_detail(checked=False)]
    fake.routes[("POST", D_RECORDS)] = [d_records(), d_records(today_record())]
    assert Doubao().checkin().result == "already"
    # 详情说没签、流水里也没有：才是失败；710010702 不自动重试（反复裸请求会拖垮会话），
    # 并标记 needs_browser，让通道链改走「浏览器点击」通道
    fake.requests.clear()
    fake.routes[("POST", D_RECORDS)] = [d_records()]
    res = Doubao().checkin()
    assert (res.result, res.code) == ("failed", "710010702") and "710010702" in res.message
    assert "a_bogus" in res.message and "重新登录" in res.message
    assert res.needs_browser is True and retryable(res.result, res.code) is False and res.writes == 1


def test_doubao_business_failures_are_reported(replay):
    fake = replay({("POST", D_RECORDS): [d_records()],
                   ("POST", D_CHECKIN): [(200, {"code": 710010701, "msg": "活动未开始"})]})
    res = Doubao().checkin()
    assert (res.result, res.code) == ("failed", "710010701") and "活动未开始" in res.message
    # code=0 但 data.biz_error 带了业务失败：不能当成功
    fake.requests.clear()
    fake.routes[("POST", D_CHECKIN)] = [(200, {"code": 0, "data": {"biz_error": {"message": "名额已抢完"}}})]
    res = Doubao().checkin()
    assert res.result == "failed" and "名额已抢完" in res.message


def test_doubao_lost_session(replay):
    fake = replay({("POST", D_DETAIL): [(401, "unauthorized")]})
    res = Doubao().probe()
    assert (res.result, res.session_valid, res.code) == ("no_session", False, "401")
    fake.routes[("POST", D_DETAIL)] = [(200, {"code": 10001, "msg": "login required"})]
    assert Doubao().probe().code == "10001"
    fake.routes[("POST", D_RECORDS)] = [(200, {"code": 10002, "msg": "login required"})]
    assert Doubao().checkin().result == "no_session"


def test_doubao_dry_run_sends_no_write_request(replay):
    fake = replay({("POST", D_RECORDS): [d_records()],
                   ("POST", D_CHECKIN): [D_OK]})
    res = Doubao(dry_run=True).checkin()
    assert res.result == "dry_run" and [row[2] for row in fake.requests] == [D_RECORDS]


def test_doubao_probe_and_balance(replay):
    replay({("POST", D_DETAIL): [d_detail(total=120, checked=False, streak=6)]})
    probe, balance = Doubao().probe(), Doubao().balance()
    assert (probe.result, probe.message) == ("ok", "登录态正常，今日未签到")
    assert probe.detail["today_checked_in"] is False and probe.streak_days == 6
    assert (balance.result, balance.points_after, balance.detail["points"]) == ("ok", 120, 120)
    # 详情里没有额度总量：按没有余额接口处理，不写 0
    fake = replay({("POST", D_DETAIL): [(200, {"code": 0, "data": {"tasks": []}})]})
    assert Doubao().balance().result == "no_entry" and len(fake.requests) == 1


def test_doubao_balance_prefers_remaining_and_marks_cumulative(replay):
    """豆包有剩余字段（consumable / remain）优先；只有累计发放 total_amount 时标「累计口径，不入账」。"""
    def detail(progress):
        return (200, {"code": 0, "msg": "success", "data": {"progress": progress, "tasks": []}})
    for key in ("consumable", "remain"):
        replay({("POST", D_DETAIL): [detail({"total_amount": 4100, key: 3845})]})
        res = Doubao().balance()
        assert (res.result, res.points_after, res.detail["points"]) == ("ok", 3845, 3845)
        assert res.detail["balance_basis"] == "remaining" and res.detail["cumulative_issued"] == 4100
        assert not res.detail.get("expiry_note")
    replay({("POST", D_DETAIL): [detail({"total_amount": 4100})]})
    res = Doubao().balance()
    assert (res.result, res.points_after) == ("ok", 4100)
    assert res.detail["balance_basis"] == "cumulative" and res.detail["expiry_note"] == "累计口径，不入账"
    replay({("POST", D_DETAIL): [detail({"total_amount": 4100})],
            ("POST", D_RECORDS): [d_records()]})
    pd = Doubao().points_detail()
    assert pd["balance"]["points"] == 4100 and pd["expiry_note"] == "累计口径，不入账"


def d_profile(nickname="测飞的企鹅150", user_name="user_VsDVNZo7nE"):
    return (200, {"code": 0, "data": {"profile_brief": {"nickname": nickname, "user_name": user_name}}})


def test_doubao_probe_fetches_real_nickname_for_internal_username(replay):
    """凭据里存的是内部登录名 user_xxx：探活时顺手从账号资料接口取真实昵称，经 credential_update 回写；
    已有昵称的凭据不多发这次请求。"""
    fake = replay({("POST", D_DETAIL): [d_detail(total=120)], ("POST", D_PROFILE): [d_profile()]})
    res = Doubao({**D_COOKIE, "username": "user_VsDVNZo7nE"}).probe()
    assert res.result == "ok" and res.detail["credential_update"]["username"] == "测飞的企鹅150"
    assert [row[2] for row in fake.requests] == [D_DETAIL, D_PROFILE]
    fake.requests.clear()
    res = Doubao({**D_COOKIE, "username": "最好的权威157"}).probe()
    assert "credential_update" not in res.detail and [row[2] for row in fake.requests] == [D_DETAIL]


def test_nickname_refresh_persists_doubao_nickname(replay, monkeypatch):
    """昵称服务：从账号资料接口取真实昵称写回凭据 username，其它字段（cookie 等）不变。"""
    from app.services import account_identity, nickname_service
    monkeypatch.setattr(local, "doubao_work_profiles", lambda: [])
    aid = account("doubao", {"cookie": "sessionid=s; uid_tt=u1", "username": "user_VsDVNZo7nE"},
                  alias="豆包工作（Default）")
    replay({("POST", D_PROFILE): [d_profile()]})
    out = nickname_service.refresh_account(aid)
    assert out["after"] == "测飞的企鹅150" and out["saved"] is True and out["error"] == ""
    cred = json.loads(security.decrypt(db.one("SELECT credential_ref FROM accounts WHERE id = ?", (aid,))["credential_ref"]))
    assert cred["username"] == "测飞的企鹅150" and cred["cookie"] == "sessionid=s; uid_tt=u1"
    assert account_identity.username_of("doubao", json.dumps(cred)) == "测飞的企鹅150"


def test_nickname_refresh_endpoint_and_checkin_board_show_real_nickname(client, replay, monkeypatch):
    """接口 /api/accounts/nicknames/refresh 抓取保存昵称；账号详情与签到看板显示昵称而不是 user_xxx。"""
    monkeypatch.setattr(local, "doubao_work_profiles", lambda: [])
    aid = account("doubao", {"cookie": "sessionid=s; uid_tt=u1", "username": "user_VsDVNZo7nE"},
                  alias="豆包工作（Default）")
    replay({("POST", D_PROFILE): [d_profile()]})
    out = client.post(f"/api/accounts/nicknames/refresh?account_id={aid}").json()
    assert out["after"] == "测飞的企鹅150" and out["saved"] is True
    assert client.get(f"/api/accounts/{aid}").json()["username"] == "测飞的企鹅150"
    board = client.get("/api/checkins/daily").json()
    item = next(x for x in board["items"] if x["account_id"] == aid)
    assert item["username"] == "测飞的企鹅150" and item["alias"] == "豆包工作（Default）"


def test_doubao_identity_prefers_display_name_and_hides_internal_id(monkeypatch):
    """豆包身份解析：本机配置的显示名优先；存的是内部登录名又没有本机资料时返回空串（回退别名）。"""
    from app.services import account_identity
    monkeypatch.setattr(local, "doubao_work_profiles", lambda: ["/fake/profile"])
    monkeypatch.setattr(local, "read_doubao_work",
                        lambda p: {"cookie": "uid_tt=abc; sessionid=s", "username": "测飞的企鹅150"})
    cred = {"cookie": "uid_tt=abc; sessionid=x", "username": "user_VsDVNZo7nE"}
    assert account_identity.username_of("doubao", json.dumps(cred)) == "测飞的企鹅150"
    monkeypatch.setattr(local, "doubao_work_profiles", lambda: [])
    assert account_identity.username_of("doubao", json.dumps(cred)) == ""
    assert account_identity.username_of("doubao", json.dumps({**cred, "username": "最好的权威157"})) == "最好的权威157"


def test_workbuddy_identity_prefers_nickname_over_phone():
    """WorkBuddy：JWT 里同时有 nickname 和手机号 preferred_username 时显示昵称，不裸显手机号。"""
    from helpers import jwt
    from app.services import account_identity
    token = jwt(nickname="如约而至", preferred_username="15091559294", email="")
    assert account_identity.username_of("workbuddy", json.dumps({"accessToken": token})) == "如约而至"
    phone_only = jwt(preferred_username="15700001111", email="")
    assert account_identity.username_of("workbuddy", json.dumps({"accessToken": phone_only})) == "15700001111"


def test_doubao_claim_only_takes_tasks_that_have_a_task_id(replay):
    tasks = [{"campaign_code": "invite", "title": "邀请好友", "task_status": 2, "task_id": 123,
              "reward_summaries": [{"reward_amount": 50}]},
             {"campaign_code": "chat", "title": "对话三次", "task_status": 3, "task_id": "9"},
             {"campaign_code": "share", "title": "分享", "task_status": 2},             # 没有 task_id：领不了
             {"campaign_code": "old", "title": "领过的", "task_status": 4, "task_id": 7}]
    fake = replay({("POST", D_DETAIL): [d_detail(tasks=tasks)],
                   ("POST", D_CLAIM): [(200, {"code": 0}), (200, {"code": 710010801, "msg": "已领取"})]})
    res = Doubao().claim()
    assert (res.result, res.gained_points, res.writes) == ("ok", 50, 2)
    assert [json.loads(row[4])["task_id"] for row in sent(fake, "POST", D_CLAIM)] == ["123", "9"]   # task_id 必须是字符串
    assert len(res.detail["failures"]) == 1 and "已领取" in res.detail["failures"][0]
    # 写请求上限只够领一项：先到手的先领
    fake.requests.clear()
    fake.routes[("POST", D_CLAIM)] = [(200, {"code": 0})]
    res = Doubao().claim(1)
    assert (res.writes, res.gained_points) == (1, 50) and "写请求上限" in res.detail["failures"][0]


def test_doubao_claim_with_nothing_to_take(replay):
    fake = replay({("POST", D_DETAIL): [d_detail(tasks=[{"campaign_code": "share", "title": "分享", "task_status": 2}])],
                   ("POST", D_CLAIM): [(200, {"code": 0})]})
    assert Doubao().claim().result == "already" and not sent(fake, "POST", D_CLAIM)
    fake.routes[("POST", D_CLAIM)] = [(200, {"code": 500, "msg": "busy"})]
    fake.routes[("POST", D_DETAIL)] = [d_detail(tasks=[{"campaign_code": "a", "title": "A", "task_status": 2, "task_id": 1}])]
    res = Doubao().claim()
    assert (res.result, res.code) == ("failed", "claim_failed")


def test_doubao_checkin_through_the_service(replay, monkeypatch):
    from app.channels import browser as browser_channel
    monkeypatch.setattr(browser_channel, "installed", lambda: False)   # 单测不拉真浏览器，这份用例走 HTTP 适配器
    # 探测、签到前余额、签到后余额各查一次详情：前两次还没签，第三次已签
    replay({("POST", D_RECORDS): [d_records()],
            ("POST", D_CHECKIN): [D_OK],
            ("POST", D_DETAIL): [d_detail(total=100, checked=False, streak=2), d_detail(total=100, checked=False, streak=2),
                                 d_detail(total=120, checked=True, streak=3)]})
    account_id = account("doubao", D_COOKIE)
    out = cs.run_checkin(account_id)
    assert (out["result"], out["gained_points"], out["points_before"], out["points_after"]) == ("ok", 20, 100, 120)
    assert (out["streak_days"], out["streak_source"]) == (3, "reported")       # 连续天数是平台报的
    assert db.scalar("SELECT change FROM point_ledgers WHERE account_id = ? AND reason = 'signin'", (account_id,)) == 20
    assert db.scalar("SELECT balance FROM balance_snapshots WHERE account_id = ?", (account_id,)) == 120
    assert "claim" in runner._supported_actions()["doubao"]


def test_doubao_auto_channel_checks_in_through_the_official_page_first(replay, monkeypatch):
    """自动通道：豆包签到先用官方活动页点击（页面自带签名），不再先打一次裸 HTTP 写接口。"""
    from app.adapters.base import AdapterResult
    from app.adapters import doubao_browser as dbb
    from app.channels import browser as browser_channel
    from app.services import channel_service as ch, host

    monkeypatch.setattr(host, "capable", lambda name: True)
    monkeypatch.setattr(browser_channel, "installed", lambda: True)
    clicked = []

    class FakeClick:
        channel = "browser"
        platform_key, platform_name = "doubao", "豆包"
        capabilities = ("probe", "checkin", "balance")

        def __init__(self, **kw):
            self.kw = kw

        def checkin(self):
            clicked.append("browser")
            return AdapterResult(result="ok", message="签到成功（假页面点击）", detail={"channel": "browser"})

        def probe(self):
            return AdapterResult(result="ok")

        balance = probe

    monkeypatch.setattr(dbb, "DoubaoClickAdapter", FakeClick)
    fake = replay({("POST", D_DETAIL): [d_detail(total=120, checked=False)]})
    account_id = account("doubao", D_COOKIE)
    adapter = ch.build(db.one("SELECT * FROM accounts WHERE id = ?", (account_id,)))
    res = adapter.checkin()
    assert res.result == "ok" and clicked == ["browser"]
    assert res.detail["preferred_channel"] == "browser" and res.detail["channel"] == "browser"
    assert not sent(fake, "POST", D_CHECKIN)               # 没有先打裸 HTTP 写接口
    # 只读动作照旧走 HTTP（不拉浏览器）
    assert adapter.probe().result == "ok" and clicked == ["browser"]


def test_doubao_points_detail_returns_grants_and_marks_usage_unsupported(replay):
    """F111：豆包真实积分详情——额度总量 + quota/records 的逐笔发放（按天数窗口过滤、按 limit 截断）；消耗流水不支持。"""
    now_ms = int(time.time() * 1000)
    recent, older = now_ms - 3600 * 1000, now_ms - 7200 * 1000
    old = now_ms - 40 * 86400 * 1000
    replay({("POST", D_DETAIL): [d_detail(total=2900)], ("POST", D_RECORDS): [d_records(
        {"amount": "200", "create_time_ms": recent, "record_id": "r1", "task_code": "daily_signin",
         "task_name": "每日签到", "unit": "POINT"},
        {"amount": "100", "create_time_ms": older, "record_id": "r2", "task_code": "select_work_fields",
         "task_name": "选择工作领域", "unit": "POINT"},
        {"amount": "200", "create_time_ms": old, "record_id": "r3", "task_code": "daily_signin",
         "task_name": "每日签到", "unit": "POINT"})]})
    out = Doubao().points_detail(days=7, limit=1)
    assert out["ok"] is True and out["supported"] is True and (out["days"], out["limit"]) == (7, 1)
    assert out["balance"]["points"] == 2900
    assert out["packages"] == [] and out["packages_supported"] is False and out["expiries"] == []
    assert out["usage"]["ok"] is False and "逐笔消耗" in out["usage"]["error"]
    assert out["charge"]["ok"] is True and out["charge"]["total_count"] == 2      # 40 天前那条在窗口外
    items = out["charge"]["items"]
    assert len(items) == 1                                                      # limit=1，最新的在前
    assert (items[0]["change"], items[0]["source"], items[0]["change_type"]) == (200.0, "每日签到", "daily_signin")
    assert items[0]["package_id"] == "r1" and items[0]["ts"]


def test_doubao_points_detail_keeps_balance_when_records_fail(replay):
    replay({("POST", D_DETAIL): [d_detail(total=150)], ("POST", D_RECORDS): [(500, "busy")]})
    out = Doubao().points_detail()
    assert out["ok"] is True and out["balance"]["points"] == 150
    assert out["charge"]["ok"] is False and out["charge"]["items"] == []


# ====================================================================== 有道 LobsterAI
L_SLOT = "/api/client-activities/slot"
L_CONTEXT = "/api/client-activities/daily_checkin/context"
L_ACTION = "/api/client-activities/daily_checkin/actions/check_in"
L_REFRESH = "/api/auth/refresh"
L_UPDATE = "/openapi/get/luna/hardware/lobsterai/prod/update"
L_VERSION = (200, {"code": 0, "data": {"value": {"version": "2026.12.1"}}})
L_OPEN = {"claimedToday": False, "rewardCredits": 50, "totalDays": 7, "claimedDays": 2, "streakDays": 2}
L_DONE = {"claimedToday": True, "rewardCredits": 50, "totalDays": 7, "claimedDays": 3, "streakDays": 3}


def l_slot(state="available"):
    return (200, {"code": 0, "msg": "ok", "data": {"slotState": state,
                                                   "activity": {"activityCode": "daily_checkin", "configRevision": 7}}})


def l_context(state):
    return (200, {"code": 0, "data": {"configRevision": 8, "state": state, "actions": ["check_in", "share"]}})


def l_token(days, **claims):
    return jwt(exp=time.time() + days * 86400, sub="u1", **claims)


def Lobster(rt="", days=20, dry_run=False, **extra):
    cred = {"accessToken": l_token(days), **extra}
    if rt:
        cred["refreshToken"] = rt
    return get_adapter("youdao", credential=json.dumps(cred), dry_run=dry_run)


def test_lobsterai_checkin_success_is_confirmed_by_reading_context_again(replay):
    fake = replay({("GET", L_UPDATE): [L_VERSION], ("GET", L_SLOT): [l_slot()],
                   ("GET", L_CONTEXT): [l_context(L_OPEN), l_context(L_DONE)],
                   ("POST", L_ACTION): [(200, {"code": 0, "data": {"creditsGranted": 50}})]})
    res = Lobster().checkin()
    assert (res.result, res.gained_points, res.streak_days, res.writes) == ("ok", 50, 3, 1)
    assert res.message == "签到成功 +50 分（连登 3 天），本期还剩 4 天"
    action = sent(fake, "POST", L_ACTION)[0]
    body = json.loads(action[4])
    assert body["configRevision"] == 8 and body["payload"] == {} and len(body["idempotencyKey"]) == 36
    assert action[3]["authorization"].startswith("Bearer ") and action[3]["user-agent"] == "LobsterAI/2026.12.1"
    slot = sent(fake, "GET", L_SLOT)[0]
    assert "placement=desktop_sidebar" in slot[5] and "clientVersion=2026.12.1" in slot[5] and "platform=win32" in slot[5]
    assert len(sent(fake, "GET", L_UPDATE)) == 1


def test_lobsterai_already_checked_in(replay):
    fake = replay({("GET", L_UPDATE): [L_VERSION], ("GET", L_SLOT): [l_slot()], ("GET", L_CONTEXT): [l_context(L_DONE)]})
    res = Lobster().checkin()
    assert (res.result, res.streak_days) == ("already", 3) and not sent(fake, "POST", L_ACTION)


def test_lobsterai_no_check_in_action_today_is_inactive(replay):
    fake = replay({("GET", L_UPDATE): [L_VERSION], ("GET", L_SLOT): [l_slot()],
                   ("GET", L_CONTEXT): [(200, {"code": 0, "data": {"state": L_OPEN, "actions": ["share"]}})]})
    assert Lobster().checkin().result == "inactive" and not sent(fake, "POST", L_ACTION)


def test_lobsterai_slot_not_served(replay):
    # 版本号可信（取自官方更新接口）：没投放活动就是平台的真实状态，按"没有活动"处理
    fake = replay({("GET", L_UPDATE): [L_VERSION], ("GET", L_SLOT): [l_slot("disabled")]})
    res = Lobster().checkin()
    assert res.result == "inactive" and "slotState=disabled" in res.message and res.code == ""
    # 版本号没取到：说不准是没投放还是版本不对，按失败留着以后重试
    lb._version_cache.update(value="", at=0.0, trusted=False)
    fake.routes[("GET", L_UPDATE)] = [(503, "busy")]
    res = Lobster().checkin()
    assert (res.result, res.code) == ("failed", "client_version_unverified") and "clientVersion" in res.message
    assert (lb._version_cache["value"], lb._version_cache["trusted"]) == (lb.DEFAULT_VERSION, False)
    # 凭据里指定了版本号：可信，也不用再问更新接口
    fake.requests.clear()
    res = Lobster(clientVersion="2026.9.4").checkin()
    assert res.result == "inactive" and "clientVersion=2026.9.4" in res.message and not sent(fake, "GET", L_UPDATE)


def test_lobsterai_envelope_and_server_errors(replay):
    fake = replay({("GET", L_UPDATE): [L_VERSION], ("GET", L_SLOT): [(200, {"code": 40001, "msg": "param invalid"})]})
    res = Lobster().checkin()
    assert (res.result, res.code) == ("failed", "40001") and "param invalid" in res.message
    fake.routes[("GET", L_SLOT)] = [(503, "busy")]
    res = Lobster().checkin()
    assert (res.result, res.code, res.retry_after) == ("cooldown", "503", 300) and retryable(res.result)
    fake.routes[("GET", L_SLOT)] = [(404, "nope")]
    assert Lobster().probe().code == "404"


def test_lobsterai_readback_decides_when_the_reply_carries_no_credit_amount(replay):
    fake = replay({("GET", L_UPDATE): [L_VERSION], ("GET", L_SLOT): [l_slot()],
                   ("GET", L_CONTEXT): [l_context(L_OPEN), (503, "busy")],
                   ("POST", L_ACTION): [(200, {"code": 0, "data": {}})]})
    res = Lobster().checkin()
    assert (res.result, res.writes) == ("cooldown", 1) and retryable(res.result)   # 回读没做成：不下结论
    # 响应里直接给了发放数额（藏在 result 里）：回读失败也按成功算
    fake.requests.clear()
    fake.routes[("GET", L_CONTEXT)] = [l_context(L_OPEN), (503, "busy")]
    fake.routes[("POST", L_ACTION)] = [(200, {"code": 0, "data": {"result": {"credits": 30}}})]
    assert Lobster().checkin().gained_points == 30
    # 既没给数额、回读也没变化：未确认发放，不算已领终态，稍后复核
    fake.requests.clear()
    fake.routes[("GET", L_CONTEXT)] = [l_context(L_OPEN)]
    fake.routes[("POST", L_ACTION)] = [(200, {"code": 0, "data": {}})]
    out = Lobster().checkin()
    assert (out.result, out.code) == ("cooldown", "unconfirmed") and retryable(out.result, out.code)


def test_lobsterai_dry_run_sends_no_write_request(replay):
    fake = replay({("GET", L_UPDATE): [L_VERSION], ("GET", L_SLOT): [l_slot()], ("GET", L_CONTEXT): [l_context(L_OPEN)]})
    assert Lobster(dry_run=True).checkin().result == "dry_run" and not sent(fake, "POST", L_ACTION)


def test_lobsterai_has_no_balance_endpoint(replay):
    replay({("GET", L_UPDATE): [L_VERSION]})
    assert "balance" not in Lobster().capabilities and Lobster().balance().result == "no_entry"
    assert "youdao" not in next(a for a in runner.catalog()["actions"] if a["key"] == "balance_sync")["platforms"]


def test_lobsterai_refreshes_before_expiry_and_keeps_the_new_tokens(replay):
    fake = replay({("GET", L_UPDATE): [L_VERSION],
                   ("POST", L_REFRESH): [(200, {"code": 0, "data": {"accessToken": l_token(30), "refreshToken": l_token(180)}})],
                   ("GET", L_SLOT): [l_slot()], ("GET", L_CONTEXT): [l_context(L_DONE)]})
    adapter = Lobster(rt=l_token(170), days=3)                 # accessToken 只剩 3 天：不足 7 天，先续期
    res = adapter.probe()
    assert res.result == "ok" and res.detail["expires_in_days"] >= 29
    update = res.detail["credential_update"]
    assert update["refreshToken"] and update["accessToken"] != json.loads(adapter.credential)["accessToken"]
    refresh = sent(fake, "POST", L_REFRESH)[0]
    body = json.loads(refresh[4])
    assert set(body) == {"refreshToken", "firstKeyfrom", "latestKeyfrom", "version", "uuid"} and body["version"] == "0.1.0"
    assert "authorization" not in refresh[3]                  # 续期不带旧的 accessToken
    assert sent(fake, "GET", L_SLOT)[0][3]["authorization"] == f"Bearer {update['accessToken']}"
    # 同一次运行里的后续动作不再重复轮换；手动续期发现刚续过，也不再发一次
    assert adapter.checkin().result == "already" and adapter.refresh().result == "ok"
    assert len(sent(fake, "POST", L_REFRESH)) == 1


def test_lobsterai_rotated_tokens_survive_a_network_failure_after_the_refresh(monkeypatch):
    """续期成功后紧接着断网：新令牌必须随结果带回去。续期令牌是一次性轮换的，丢了账号就失效。"""
    fake = Fake({("GET", L_UPDATE): [(0, httpx.ConnectError("down"))],
                 ("POST", L_REFRESH): [(200, {"code": 0, "data": {"accessToken": l_token(30), "refreshToken": l_token(180)}})],
                 ("GET", L_SLOT): [(0, httpx.ConnectError("down"))]})
    shared = REAL_CLIENT(transport=httpx.MockTransport(fake), timeout=5)
    monkeypatch.setattr(httpx, "Client", lambda *args, **kwargs: shared)
    res = Lobster(rt=l_token(170), days=3).probe()
    assert (res.result, res.code) == ("cooldown", "network")
    assert res.detail["credential_update"]["refreshToken"] and res.detail["credential_update"]["accessToken"]
    assert lb._version_cache["trusted"] is False                 # 更新接口不通：版本号按不可信处理，签到本身不因此失败


def test_lobsterai_rejected_refresh_keeps_the_still_valid_token_but_says_so(replay):
    fake = replay({("GET", L_UPDATE): [L_VERSION], ("GET", L_SLOT): [l_slot()], ("GET", L_CONTEXT): [l_context(L_DONE)],
                   ("POST", L_REFRESH): [(200, {"code": 40101, "msg": "refresh token expired"})]})
    old = l_token(3)
    adapter = Lobster(rt=l_token(170), **{"accessToken": old})
    res = adapter.probe()
    # accessToken 还有 3 天，照样能用；但续期已被拒，到期就会断，提前说清楚
    assert res.result == "ok" and res.detail["refresh_rejected"] is True and "自动续期被拒绝" in res.message
    assert sent(fake, "GET", L_SLOT)[0][3]["authorization"] == f"Bearer {old}"
    assert (adapter.refresh().result, adapter.refresh().code) == ("no_session", "refresh_rejected")
    assert len(sent(fake, "POST", L_REFRESH)) == 1               # 被拒之后这次运行里不再反复去试
    # 没有 refreshToken、令牌又过期：如实报登录态失效，不冒充"被拒绝"
    fake.routes[("GET", L_SLOT)] = [(401, "unauthorized")]
    res = Lobster(days=-1).probe()
    assert (res.result, res.code) == ("no_session", "401") and "被拒绝" not in res.message


def test_lobsterai_refreshes_once_on_401_then_retries(replay):
    fake = replay({("GET", L_UPDATE): [L_VERSION],
                   ("POST", L_REFRESH): [(200, {"code": 0, "data": {"accessToken": l_token(30)}})],
                   ("GET", L_SLOT): [(401, "expired"), l_slot()], ("GET", L_CONTEXT): [l_context(L_DONE)]})
    res = Lobster(rt="rt-1").probe()                           # accessToken 还有 20 天：平时不续期
    assert res.result == "ok" and len(sent(fake, "POST", L_REFRESH)) == 1
    assert res.detail["credential_update"]["refreshToken"] == "rt-1"     # 服务端没回新的 refreshToken 就沿用旧的


def test_lobsterai_credential_status_reads_both_token_lifetimes(client):
    account_id = account("youdao", {"accessToken": l_token(3), "refreshToken": l_token(150)})
    row = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    status = creds.credential_status(row)
    assert status["renewable"] is True and 2 <= status["expires_in_days"] <= 3
    assert 149 <= status["refresh_expires_in_days"] <= 150
    assert creds.expiry_risk_detail(row)["kind"] == "refresh"


def test_lobsterai_credential_is_required():
    for cred in ({}, {"refreshToken": "rt"}, {"clientVersion": "1.2"}):
        assert get_adapter("youdao", credential=json.dumps(cred)).probe().code == "no_credential"


def test_lobsterai_login_state_can_be_imported_from_the_desktop_client(tmp_path, monkeypatch):
    path = tmp_path / "LobsterAI" / "lobsterai.sqlite"
    path.parent.mkdir()
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO kv VALUES (?, ?)", ("auth_tokens", json.dumps(
        {"accessToken": "at-1", "refreshToken": "rt-1", "uid": 7})))
    conn.commit()
    conn.close()
    monkeypatch.setattr(local, "_lobsterai_db_files", lambda: [path])

    assert [(i["ready"], i["label"], i["source"]) for i in local.scan("youdao")] == [(True, "有道 LobsterAI", str(path))]
    cred, edition, name = local.credential_for("youdao", str(path))
    assert (json.loads(cred), edition, name) == ({"accessToken": "at-1", "refreshToken": "rt-1", "edition": "cn"}, "cn",
                                                "有道 LobsterAI")
    assert "youdao" in local.PLATFORMS and registry.get_platform("youdao")["local_import"] is True

    # 登出后库里没有登录态、或格式变了：如实报告，不抛到接口层
    conn = sqlite3.connect(path)
    conn.execute("UPDATE kv SET value = ?", ('{"uid": 7}',))
    conn.commit()
    conn.close()
    item = local.scan("youdao")[0]
    assert item["ready"] is False and "没有登录态" in item["error"]
    with pytest.raises(local.LocalImportError):
        local.read_lobsterai(tmp_path / "missing.sqlite")
    monkeypatch.setattr(local, "_lobsterai_db_files", lambda: [])
    assert local.scan("youdao") == []                        # 没装桌面端：如实返回空


# ====================================================================== 智谱清言
Z_CHECKIN, Z_MEMBER = "/chatglm/member-api/member/daily_login_score", "/chatglm/member-api/member/member_info"


def Zhipu(token="t", dry_run=False, **extra):
    return get_adapter("zhipu", credential=json.dumps({"token": token, "device_id": "d", **extra}), dry_run=dry_run)


def test_zhipu_signature_matches_the_frontend_algorithm():
    ts = zp.signed_timestamp(1234567890123)
    assert ts == "1234567890193" and len(ts) == 13           # 倒数第二位换成"其余各位之和 % 10"
    # 这组值和参考实现的 JS（md5(`${ts}-${nonce}-${secret}`)）逐位对过
    assert zp.sign(ts, "0" * 32) == "11d415b0b97ea03ac41661a2dbc88d46"
    assert zp.sign(ts, "0" * 32) == hashlib.md5(f"{ts}-{'0' * 32}-{zp.APP_SECRET}".encode()).hexdigest()


def test_zhipu_headers_are_signed_on_every_request(replay):
    fake = replay({("POST", Z_CHECKIN): [(200, {"status": 10000, "result": {"score": 25}})],
                   ("GET", Z_MEMBER): [(200, {"status": 0, "result": {"left_score": 12345}})]})
    token = jwt(device_id="dev-1")
    res = get_adapter("zhipu", credential=json.dumps({"token": token})).checkin()
    assert (res.result, res.gained_points, res.points_after, res.writes) == ("ok", 25, 123, 1)
    for row in fake.requests:
        headers = row[3]
        assert len(headers["x-timestamp"]) == 13 and len(headers["x-nonce"]) == 32
        assert headers["x-sign"] == zp.sign(headers["x-timestamp"], headers["x-nonce"])
        assert (headers["authorization"], headers["x-device-id"], headers["app-name"], headers["x-app-platform"]) == (
            f"Bearer {token}", "dev-1", "chatglm", "pc")
    assert fake.headers(0)["x-sign"] != fake.headers(1)["x-sign"]      # 每个请求现算签名，互不相同
    assert json.loads(fake.requests[0][4]) == {} and fake.requests[0][1] == "chatglm.cn"


def test_zhipu_points_are_converted_from_hundredths(replay):
    replay({("POST", Z_CHECKIN): [(200, {"status": 10000, "result": {"score": 2500}})],
            ("GET", Z_MEMBER): [(200, {"status": 0, "result": {"data": {"left_score": 500000}}})]})
    res = Zhipu().checkin()
    assert (res.gained_points, res.points_after) == (25, 5000)        # 数值大于 1000 按 1/100 精度换算


def test_zhipu_already_and_failed(replay):
    fake = replay({("POST", Z_CHECKIN): [(200, {"status": 10001, "message": "今日已领取"})],
                   ("GET", Z_MEMBER): [(200, {"status": 0, "result": {"left_score": 30000}})]})
    assert Zhipu().checkin().result == "already"
    fake.routes[("POST", Z_CHECKIN)] = [(200, {"status": 40004, "message": "活动未开始"})]
    res = Zhipu().checkin()
    assert (res.result, res.code, res.writes) == ("failed", "40004", 1) and "40004" in res.message


def test_zhipu_empty_or_non_json_response_is_not_a_success(replay):
    """空响应 / WAF HTML 页 / 没有 status 的 JSON 都不能算签到成功；显式 status=0 仍然算成功。"""
    fake = replay({("POST", Z_CHECKIN): [(200, ""), (200, "<html><body>WAF blocked</body></html>"),
                                         (200, {"message": "ok"})],
                   ("GET", Z_MEMBER): [(200, {"status": 0, "result": {"left_score": 30000}})]})
    for _ in range(3):
        res = Zhipu().checkin()
        assert (res.result, res.writes) == ("failed", 1)
    fake.routes[("POST", Z_CHECKIN)] = [(200, {"status": 0, "result": {"score": 25}})]
    res = Zhipu().checkin()
    assert (res.result, res.code, res.gained_points) == ("ok", "0", 25)


def test_zhipu_lost_session_or_device_mismatch(replay):
    replay({("POST", Z_CHECKIN): [(400, {"status": 40003, "message": "bad request(40003)"})],
            ("GET", Z_MEMBER): [(401, "unauthorized")]})
    adapter = Zhipu()
    res = adapter.checkin()
    assert (res.result, res.session_valid, res.code) == ("no_session", False, "40003")
    assert "24 小时" in res.message and "不自动续期" in res.message
    assert adapter.probe().code == "401"


def test_zhipu_dry_run_never_sends_the_claim(replay):
    fake = replay({("GET", Z_MEMBER): [(200, {"status": 0, "result": {"left_score": 12345}})],
                   ("POST", Z_CHECKIN): [(200, {"status": 10000})]})
    res = Zhipu(dry_run=True).checkin()
    assert res.result == "dry_run" and [row[2] for row in fake.requests] == [Z_MEMBER]


def test_zhipu_probe_and_balance(replay):
    replay({("GET", Z_MEMBER): [(200, {"status": 0, "result": {"left_score": 12345}})]})
    adapter = Zhipu()
    assert (adapter.probe().message, adapter.balance().points_after) == ("登录态正常，当前积分 123", 123)
    assert "balance" in adapter.capabilities


def test_zhipu_needs_a_token_and_a_device_id():
    for cred in ({}, {"device_id": "d"}, {"token": "not-a-jwt"}):
        assert get_adapter("zhipu", credential=json.dumps(cred)).probe().code == "no_credential"
    # 设备 ID 必须和签发 token 时的一致：默认从 token 里取，凭据里手填的优先
    adapter = get_adapter("zhipu", credential=json.dumps({"token": jwt(device_id="from-token")}))
    adapter.prepare()
    assert adapter.device_id == "from-token"
    adapter = get_adapter("zhipu", credential=json.dumps({"token": jwt(device_id="from-token"), "device_id": "manual"}))
    adapter.prepare()
    assert adapter.device_id == "manual"


# ====================================================================== 公共：种子、登录、工厂
def test_seed_no_longer_seeds_demo_accounts_for_real_platforms(client):
    seed.seed()
    seeded = {r["platform"] for r in db.all("SELECT DISTINCT platform FROM accounts")}
    # 所有原来放过示例的平台都已实装真实适配器：新库不再播种演示账号
    assert seeded == set() and not seeded & set(REAL_ADAPTERS)
    assert seed.SAMPLES == []
    # 演示抽奖挂在没有真实适配器的平台上；CodeArts 接入真实适配器后，演示抽奖换个平台
    lottery_platform = db.scalar("SELECT platform FROM lotteries WHERE name LIKE '%每日抽奖'")
    assert lottery_platform not in REAL_ADAPTERS


def test_untouched_demo_accounts_from_old_seeds_keep_working_as_demos(client):
    # 早期版本的种子：豆包、智谱清言各有一个隐式演示凭据的示例账号（明文落库）
    for platform, alias, cred in seed._RETIRED:
        db.insert("accounts", {"platform": platform, "alias": alias, "status": "active",
                               "credential_ref": json.dumps(cred), "created_at": db.now()})
    edited = db.insert("accounts", {"platform": "doubao", "alias": "豆包-演示", "status": "active",
                                    "credential_ref": json.dumps({**seed._RETIRED[0][2], "points": 999}),
                                    "created_at": db.now()})
    real = account("doubao", D_COOKIE, alias="真号")
    untouched = db.scalar("SELECT id FROM accounts WHERE alias = '智谱清言-演示' AND id != ?", (edited,))

    assert seed.retire_demos() == 4 and seed.retire_demos() == 0      # 幂等（含 CodeArts 旧示例）
    stored = {r["id"]: json.loads(security.decrypt(r["credential_ref"])) for r in db.all("SELECT id, credential_ref FROM accounts")}
    assert stored[edited] == {**seed._RETIRED[0][2], "points": 999}   # 用户改过的账号不动
    assert stored[real] == D_COOKIE and stored[untouched]["mock"] is True

    def adapter_of(account_id):
        a = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
        return get_adapter(a["platform"], credential=security.decrypt(a["credential_ref"]))

    # 原样的示例账号照旧走演示适配器；真实凭据走真实适配器；改过又没补标记的如实报凭据不可用
    assert isinstance(adapter_of(untouched), MockAdapter) and isinstance(adapter_of(real), dbapi.DoubaoAdapter)
    assert adapter_of(edited).probe().code == "no_credential"


def test_renamed_old_demo_account_still_marked_as_demo(client):
    """用户改过别名 / 平台的旧演示账号，凭据形状没动也要补上 mock 标记，不能被真实适配器当成真号。"""
    renamed = db.insert("accounts", {"platform": "trae", "alias": "Trae-工作号", "status": "active",
                                     "credential_ref": json.dumps(seed._RETIRED[0][2]), "created_at": db.now()})
    assert seed.retire_demos() == 1
    stored = json.loads(security.decrypt(
        db.one("SELECT credential_ref FROM accounts WHERE id = ?", (renamed,))["credential_ref"]))
    assert stored["mock"] is True


def test_doubao_browser_login_waits_for_the_session_cookie(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    flow = login_service.build_flow("doubao", alias="豆包·主号")
    assert flow.kind == "cookie" and flow.url == "https://www.doubao.com/" and flow.want == {"sessionid": "doubao.com"}
    assert flow.profile_dir == login_service._profile_dir("doubao", "豆包·主号", None)
    # 只留会话类 Cookie，埋点的、别的站的都不进账号库
    cookies = [{"name": "sessionid", "value": "s1", "domain": ".doubao.com"},
               {"name": "sid_guard", "value": "g1", "domain": "www.doubao.com"},
               {"name": "ttwid", "value": "t1", "domain": ".doubao.com"},
               {"name": "other", "value": "x", "domain": "example.net"}]
    assert flow._extract(cookies) == {"cookie": "sessionid=s1; sid_guard=g1"}
    # 登录没完成时一直等；等到 sessionid 才算完成
    flow._launch = lambda url: None
    flow._cookies = lambda: [c for c in cookies if c["name"] != "sessionid"]
    flow.start()
    assert flow.poll()["status"] == "pending"
    flow._cookies = lambda: cookies
    done = flow.poll()
    assert (done["status"], done["credential"]) == ("ok", {"cookie": "sessionid=s1; sid_guard=g1"})
    # MiniMax 现在有自己的设备授权（不借客户端登录态），不再是「没有登录流程」的平台
    assert login_service.build_flow("minimax").kind == "device"
    # 没有浏览器登录流程的平台如实拒绝
    for platform in ("youdao", "zhipu"):
        with pytest.raises(login_service.LoginError):
            login_service.build_flow(platform)


def test_cookie_login_gives_each_account_its_own_browser_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    root = tmp_path / "browser-profiles"
    # 纯英文数字的别名：目录名就是别名，老账号的目录不变
    assert login_service._profile_dir("badazi", "main.account-1", None) == root / "badazi" / "main.account-1"
    # 中文别名：目录名取哈希。以前会被过滤成空、全落进 default，后登录的账号一开窗口就是前一个账号的登录态
    first = login_service._profile_dir("doubao", "豆包·主号", None)
    second = login_service._profile_dir("doubao", "豆包·小号", None)
    assert first.parent == second.parent == root / "doubao" and first != second and first.name.startswith("alias-")
    assert login_service._profile_dir("doubao", "豆包·主号", 5) == first      # 同一个别名每次都是同一个目录
    assert login_service._profile_dir("doubao", "", 7) == root / "doubao" / "account-7"
    assert login_service._profile_dir("doubao", "", None) == root / "doubao" / "default"


def test_new_adapters_are_reachable_from_the_panel(client):
    plats = {p["key"]: p for p in client.get("/api/dashboard/platforms").json()}
    assert all(plats[key]["real"] and plats[key]["tier"] == "A" for key in ("doubao", "zhipu", "youdao"))
    assert plats["doubao"]["login"]["kind"] == "cookie" and plats["doubao"]["fields"][0]["key"] == "cookie"
    assert "24 小时" in plats["zhipu"]["note"] and plats["youdao"]["local_import"] is True
    # 拿真实凭据的形状建账号：三个平台都能建，且不会误走演示适配器
    for platform, cred in (("doubao", D_COOKIE), ("youdao", {"accessToken": l_token(20)}), ("zhipu", {"token": "t", "device_id": "d"})):
        account_id = client.post("/api/accounts", json={"platform": platform, "alias": f"{platform}-号",
                                                        "credential_ref": json.dumps(cred)}).json()["id"]
        a = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
        adapter = get_adapter(a["platform"], credential=security.decrypt(a["credential_ref"]))
        assert not isinstance(adapter, MockAdapter)
