"""自定义平台（请求模板）与加密备份的测试（融合计划 P6）。

验收口径：用假平台服务器验证自定义平台的成功 / 已签 / 失败三种判定；
备份文件导入另一个空库后账号还能签到。模板测试全走 httpx 回放，不联网；
地址一律用内网 IP 字面量（自定义平台允许内网自建服务，禁的是回环与链路本地）。
"""
import json
import os
from datetime import date, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from cryptography.fernet import Fernet
from helpers import Fake, demo
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters.generic import GenericAdapter, TemplateError, check_url, host_allowed, lookup, render, validate_template
from app.adapters import registry
from app.adapters.factory import get_adapter
from app.db import init_db, reset_data
from app.main import app
from app.services import backup_service, checkin_service as cs, credit_service as credits
from app.services import custom_service, runner
from app.services import settings as st

BASE = "https://10.0.0.8"
TEMPLATE = {
    "base_url": BASE,
    "headers": {"Authorization": "Bearer {token}"},
    "steps": {
        "probe": {"method": "GET", "path": "/api/user", "points": "data.quota",
                  "session": [{"path": "code", "eq": 401}]},
        "checkin": {"method": "POST", "path": "/api/sign_in", "body": {"day": "{today}"},
                    "success": [{"path": "code", "eq": 0}],
                    "already": [{"path": "msg", "contains": "已签"}],
                    "session": [{"path": "code", "eq": 401}],
                    "gained": "data.award"},
        "balance": {"method": "GET", "path": "/api/user", "points": "data.quota"},
    },
}
FIELDS = [{"key": "token", "label": "accessToken", "secret": True, "required": True}]
CRED = {"token": "tk-1"}
REAL_CLIENT = httpx.Client        # 打补丁前留住真类，否则第二次建回放器会拿到第一次的客户端


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    custom_service.refresh()
    yield


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        custom_service.refresh()
        yield c


@pytest.fixture()
def platform():
    """存一个可用的自定义平台，返回它的 key。"""
    custom_service.save({"key": "newapi", "name": "自建网关", "note": "New API",
                         "fields": FIELDS, "template": TEMPLATE})
    return "newapi"


@pytest.fixture()
def api_platform(client, platform):
    """接口向的测试要先进 client（它会清库），所以在这里重新存一遍平台。"""
    r = client.post("/api/platforms", json={"key": platform, "name": "自建网关", "fields": FIELDS,
                                            "template": TEMPLATE})
    assert r.status_code == 200, r.text
    return platform


@pytest.fixture()
def replay(monkeypatch):
    """让所有适配器发出的 HTTP 请求都走回放器：返回记下的请求，也据此判定没发过写请求。"""
    def setup(routes):
        fake = Fake(routes)
        shared = REAL_CLIENT(transport=httpx.MockTransport(fake), timeout=5)
        monkeypatch.setattr(httpx, "Client", lambda *args, **kwargs: shared)
        return fake
    return setup


def account(platform_key, alias="自定义-1", cred=None):
    return db.insert("accounts", {"platform": platform_key, "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(json.dumps(demo(cred or CRED))),
                                  "created_at": db.now()})


def month_end():
    today = config.today()
    return (date(today.year + (today.month == 12), (today.month % 12) + 1, 1) - timedelta(days=1)).isoformat()


# ---------------------------------------------------------------- 模板与地址
def test_template_validation_reports_every_problem():
    assert validate_template(TEMPLATE) == []
    assert any("base_url" in p for p in validate_template({"steps": {"probe": {"path": "/x"}}}))
    assert any("https" in p for p in validate_template({"base_url": "http://10.0.0.8", "steps": {"probe": {"path": "/x"}}}))
    assert any("steps" in p for p in validate_template({"base_url": BASE, "steps": {}}))
    assert any("不认识的步骤" in p for p in validate_template({"base_url": BASE, "steps": {"poke": {"path": "/x"}}}))
    assert any("方法不支持" in p for p in validate_template({"base_url": BASE, "steps": {"checkin": {"path": "/x", "method": "TRACE"}}}))
    assert any("看不懂" in p for p in validate_template({"base_url": BASE, "steps": {"probe": {"path": "/x", "success": [{"path": "a", "op": "regex", "value": 1}]}}}))
    assert any("path" in p for p in validate_template({"base_url": BASE, "steps": {"probe": {"path": "/x", "already": [{"op": "eq", "value": 1}]}}}))
    assert any("缺比较值" in p for p in validate_template({"base_url": BASE, "steps": {"probe": {"path": "/x", "already": [{"path": "a", "eq": None}]}}}))
    assert any("body" in p for p in validate_template({"base_url": BASE, "steps": {"probe": {"path": "/x", "body": "nope"}}}))


@pytest.mark.parametrize("url,expect", [
    ("http://10.0.0.8/api", "https"),
    ("https://127.0.0.1:8123/api", "本机"),
    ("https://localhost/api", "本机"),
    ("https://[::1]/api", "本机"),
    ("https://169.254.169.254/latest/meta-data", "链路本地"),
    ("https:///api", "主机名"),
])
def test_blocked_addresses(url, expect):
    with pytest.raises(TemplateError) as e:
        check_url(url)
    assert expect in str(e.value)


def test_self_hosted_gateway_on_the_lan_is_allowed():
    assert host_allowed("10.0.0.8") and host_allowed("192.168.1.20") and host_allowed("172.16.5.5")
    assert check_url("https://newapi.lan.internal/api/user") == "https://newapi.lan.internal/api/user"


def test_placeholders_render_and_keep_types():
    ctx = {"token": "tk", "amount": 30, "today": "2026-12-13", "unix": 1796000000}
    assert render("Bearer {token}", ctx) == "Bearer tk"
    assert render("{amount}", ctx) == 30
    assert render({"q": "{amount}", "d": "{today}", "x": "{missing}"}, ctx) == {"q": 30, "d": "2026-12-13", "x": ""}
    assert render([{"n": "{token}"}], ctx) == [{"n": "tk"}]
    assert render("固定值", ctx) == "固定值"


def test_lookup_walks_dot_paths_and_envelopes():
    body = {"code": 0, "data": {"user": {"quota": 128}}}
    assert lookup(body, "data.user.quota") == 128
    assert lookup({"code": 0, "data": {"quota": 5}}, "quota") == 5      # 信封里能找到
    assert lookup(body, "quota") is None                                 # 隔了两层就不猜
    assert lookup(body, "data.missing.quota") is None
    assert lookup(body, "") is body


# ---------------------------------------------------------------- 三种判定
def test_checkin_success_is_confirmed_by_the_reply(platform, replay):
    fake = replay({("POST", "/api/sign_in"): [(200, {"code": 0, "msg": "ok", "data": {"award": 20}})],
                   ("GET", "/api/user"): [(200, {"code": 0, "data": {"quota": 148}})]})
    res = get_adapter(platform, credential=json.dumps(CRED)).checkin()
    assert res.result == "ok" and res.gained_points == 20 and res.points_after == 148
    assert res.writes == 1
    assert json.loads(fake.requests[0][4]) == {"day": db.now()[:10]}
    assert fake.headers(0)["authorization"] == "Bearer tk-1"


def test_checkin_already_is_not_a_failure(platform, replay):
    replay({("POST", "/api/sign_in"): [(200, {"code": 7, "msg": "今天已签到"})],
            ("GET", "/api/user"): [(200, {"code": 0, "data": {"quota": 100}})]})
    res = get_adapter(platform, credential=json.dumps(CRED)).checkin()
    assert res.result == "already" and res.message == "今天已签到"      # 用平台自己的说法，不叠两遍

    # 平台只回业务码、没有可读文案时，落到自己的一句说明，而不是把响应原文糊上去
    custom_service.save({"key": "codeonly", "name": "只回码的平台", "fields": FIELDS,
                         "template": {**TEMPLATE, "steps": {
                             "checkin": {"method": "POST", "path": "/api/sign_in",
                                         "already": [{"path": "code", "eq": 7}],
                                         "success": [{"path": "code", "eq": 0}]}}}})
    replay({("POST", "/api/sign_in"): [(200, {"code": 7})]})
    res = get_adapter("codeonly", credential=json.dumps(CRED)).checkin()
    assert res.result == "already" and res.message == "今天已经签过了"


def test_checkin_http_failure_and_business_failure(platform, replay):
    replay({("POST", "/api/sign_in"): [(500, {"msg": "内部错误"})],
            ("GET", "/api/user"): [(200, {"code": 0, "data": {"quota": 1}})]})
    res = get_adapter(platform, credential=json.dumps(CRED)).checkin()
    assert (res.result, res.code) == ("failed", "500") and "内部错误" in res.message

    replay({("POST", "/api/sign_in"): [(200, {"code": 4001, "msg": "未到活动时间"})],
            ("GET", "/api/user"): [(200, {"code": 0, "data": {"quota": 1}})]})
    res = get_adapter(platform, credential=json.dumps(CRED)).checkin()
    assert res.result == "failed" and "成功标志" in res.message


def test_session_expired_is_reported_as_no_session(platform, replay):
    replay({("GET", "/api/user"): [(401, {"code": 401, "msg": "登录过期"})]})
    res = get_adapter(platform, credential=json.dumps(CRED)).probe()
    assert res.result == "no_session" and res.session_valid is False


def test_network_error_becomes_cooldown(platform, monkeypatch):
    def boom(request):
        raise httpx.ConnectError("connection refused")

    shared = httpx.Client(transport=httpx.MockTransport(boom), timeout=5)
    monkeypatch.setattr(httpx, "Client", lambda *args, **kwargs: shared)
    res = get_adapter(platform, credential=json.dumps(CRED)).probe()
    assert res.result == "cooldown" and res.retry_after and "网络不可达" in res.message


def test_dry_run_sends_no_write_request(platform, replay):
    fake = replay({("POST", "/api/sign_in"): [(200, {"code": 0, "data": {}})],
                   ("GET", "/api/user"): [(200, {"code": 0, "data": {"quota": 5}})]})
    res = get_adapter(platform, credential=json.dumps(CRED), dry_run=True).checkin()
    assert res.result == "dry_run" and fake.requests == []


def test_balance_without_points_path_is_recognised_by_common_field_names(platform, replay):
    """没配 points 路径时按常见字段名自动认余额：本仓库接过的平台用过的名字都要认得出。"""
    custom_service.save({"key": "bare", "name": "只读站", "fields": FIELDS,
                         "template": {"base_url": BASE, "steps": {"balance": {"method": "GET", "path": "/x"}}}})
    fake = replay({("GET", "/x"): [(200, {"data": {"quota": 77}})]})
    res = get_adapter("bare", credential=json.dumps(CRED)).balance()
    assert (res.result, res.points_after, res.detail["points"]) == ("ok", 77, 77)
    for body, expected in (
            ({"data": {"TotalCredits": "1,024".replace(",", "")}}, 1024),          # 字符串数字、驼峰命名
            ({"result": {"left_score": 12345}}, 12345),                            # 不替用户换算精度，认出来是多少就是多少
            ({"data": {"used_quota": 5, "quota": 500}}, 500),                      # 用掉的额度不是余额
            ({"balance": 10, "data": {"credits": 20}}, 10),                        # 两个都像余额：取更靠外层的
            ({"data": {"records": [{"points": 50}], "balance": 300}}, 300)):       # 不进数组：流水里的 points 不是余额
        fake.routes[("GET", "/x")] = [(200, body)]
        assert get_adapter("bare", credential=json.dumps(CRED)).balance().points_after == expected, body


def test_balance_without_points_path_does_not_write_zero(platform, replay):
    """既没配 points 路径、响应里也认不出余额字段：宁可说查不到，也不能把 0 当成余额记进账本。"""
    custom_service.save({"key": "bare", "name": "只读站", "fields": FIELDS,
                         "template": {"base_url": BASE, "steps": {"balance": {"method": "GET", "path": "/x"}}}})
    fake = replay({("GET", "/x"): [(200, {"data": {"something_else": 77, "quota": "not-a-number", "credits": True}})]})
    res = get_adapter("bare", credential=json.dumps(CRED)).balance()
    assert (res.result, res.code) == ("no_entry", "no_points_path") and res.points_after is None
    assert "没认出余额字段" in res.message
    # 模板里写了路径就以路径为准，自动识别不插手
    fake.routes[("GET", "/x")] = [(200, {"balance": 10, "data": {"mine": 20}})]
    custom_service.save({"key": "bare", "name": "只读站", "fields": FIELDS,
                         "template": {"base_url": BASE, "steps": {"balance": {"method": "GET", "path": "/x", "points": "data.mine"}}}})
    assert get_adapter("bare", credential=json.dumps(CRED)).balance().points_after == 20


def test_missing_steps_say_so(replay):
    custom_service.save({"key": "onlyread", "name": "只查不签", "fields": FIELDS,
                         "template": {"base_url": BASE, "steps": {"balance": {"method": "GET", "path": "/u", "points": "q"}}}})
    replay({("GET", "/u"): [(200, {"q": 9})]})
    adapter = get_adapter("onlyread", credential=json.dumps(CRED))
    assert adapter.capabilities == ("balance",)
    assert adapter.probe().result == "ok" and adapter.probe().detail["points"] == 9
    assert adapter.checkin().result == "no_entry"


def test_credential_missing_is_a_config_problem(replay):
    custom_service.save({"key": "needcred", "name": "要凭据", "fields": FIELDS,
                         "template": {"base_url": BASE, "steps": {"probe": {"method": "GET", "path": "/u"}}}})
    res = get_adapter("needcred", credential="").probe()
    assert res.result == "failed" and res.code == "no_credential"


# ---------------------------------------------------------------- 接进主流程
def test_custom_platform_account_checks_in_end_to_end(platform, replay):
    """自定义平台账号走完整签到链路：签到记录、流水、余额快照都落库。"""
    replay({("GET", "/api/user"): [(200, {"code": 0, "data": {"quota": 120}})],
            ("POST", "/api/sign_in"): [(200, {"code": 0, "data": {"award": 20}})]})
    account_id = account(platform)
    out = cs.run_checkin(account_id)
    assert out["result"] == "ok" and out["gained_points"] == 20 and out["points_after"] == 120
    assert db.scalar("SELECT COUNT(*) FROM checkin_records WHERE account_id = ?", (account_id,)) == 1
    assert db.scalar("SELECT change FROM point_ledgers WHERE account_id = ? AND reason = 'signin'", (account_id,)) == 20
    assert db.scalar("SELECT balance FROM balance_snapshots WHERE account_id = ?", (account_id,)) == 120
    assert cs.account_overview(account_id)["custom"] is True


def test_custom_account_deletable_after_checkin(client, api_platform, replay):
    """签过到的自定义平台账号带着余额快照：账号要删得掉，删掉后平台才能删（回归：曾因快照外键报 500）。"""
    replay({("GET", "/api/user"): [(200, {"code": 0, "data": {"quota": 120}})],
            ("POST", "/api/sign_in"): [(200, {"code": 0, "data": {"award": 20}})]})
    account_id = client.post("/api/accounts", json={"platform": api_platform, "alias": "删得掉",
                                                    "credential_ref": json.dumps(CRED)}).json()["id"]
    assert cs.run_checkin(account_id)["result"] == "ok"
    assert db.scalar("SELECT COUNT(*) FROM balance_snapshots WHERE account_id = ?", (account_id,)) == 1

    assert client.delete(f"/api/accounts/{account_id}").json()["ok"] is True
    assert client.delete(f"/api/platforms/{api_platform}").json()["ok"] is True


def test_custom_platform_shows_up_in_the_platform_catalog_and_actions(api_platform, client):
    listed = client.get("/api/dashboard/platforms").json()
    entry = next(p for p in listed if p["key"] == api_platform)
    assert (entry["tier"], entry["tier_label"], entry["real"], entry["custom"]) == ("X", "自定义平台", True, True)
    actions = client.get("/api/actions").json()["actions"]
    assert api_platform in next(a for a in actions if a["key"] == "checkin")["platforms"]
    assert api_platform not in next(a for a in actions if a["key"] == "growth")["platforms"]


def test_custom_platform_validity_rule_is_honoured(replay):
    """模板里声明了积分时效规则，估算过期就按它算。"""
    custom_service.save({"key": "monthly", "name": "月底清零站", "fields": FIELDS,
                         "template": {**TEMPLATE, "validity": {"kind": "month_end", "note": "月底清零"}}})
    assert registry.get_platform("monthly")["validity"]["kind"] == "month_end"
    account_id = account("monthly", "月结站")
    db.insert("point_ledgers", {"account_id": account_id, "ts": db.now(), "change": 60, "balance_after": 60,
                                "reason": "checkin", "ref_id": "t-1", "note": "领"})
    credits.apply_expiry_rules(account_id)
    row = db.one("SELECT * FROM point_expiries WHERE account_id = ?", (account_id,))
    assert row and row["source"] == "rule" and row["points"] == 60 and row["expire_at"] == month_end()


def test_custom_platform_crud_and_guardrails(client, api_platform):
    rows = client.get("/api/platforms").json()
    assert [r["key"] for r in rows] == [api_platform] and rows[0]["steps"] == ["balance", "checkin", "probe"]
    assert rows[0]["accounts"] == 0

    assert client.post("/api/platforms", json={"key": "trae", "name": "撞名", "fields": FIELDS,
                                               "template": TEMPLATE}).status_code == 422
    assert client.post("/api/platforms", json={"key": "ok2", "name": "坏模板", "fields": FIELDS,
                                               "template": {"base_url": "http://10.0.0.8", "steps": {}}}).status_code == 422
    assert client.post("/api/platforms", json={"key": "ok2", "name": "没字段", "fields": [],
                                               "template": TEMPLATE}).status_code == 422
    assert client.post("/api/platforms", json={"key": "Bad Key", "name": "x", "fields": FIELDS,
                                               "template": TEMPLATE}).status_code == 422
    assert client.put(f"/api/platforms/{api_platform}", json={"note": "改备注"}).json()["data"]["note"] == "改备注"

    account_id = client.post("/api/accounts", json={"platform": api_platform, "alias": "占用中的号",
                                                    "credential_ref": json.dumps(CRED)}).json()["id"]
    assert client.get("/api/platforms").json()[0]["accounts"] == 1
    assert client.delete(f"/api/platforms/{api_platform}").status_code == 409
    client.delete(f"/api/accounts/{account_id}")
    assert client.delete(f"/api/platforms/{api_platform}").json()["ok"] is True
    assert client.get("/api/platforms").json() == []
    assert client.delete("/api/platforms/nope").status_code == 404


def test_platform_test_endpoint_is_read_only(client, api_platform, replay):
    fake = replay({("GET", "/api/user"): [(200, {"code": 0, "data": {"quota": 66}})],
                   ("POST", "/api/sign_in"): [(200, {"code": 0, "data": {"award": 1}})]})
    r = client.post(f"/api/platforms/{api_platform}/test", json={"credential": json.dumps(CRED), "action": "all"})
    data = r.json()
    assert data["ok"] is True and data["data"]["steps"]["probe"]["points"] == 66
    assert data["data"]["steps"]["checkin"]["result"] == "dry_run"
    assert fake.paths() == ["/api/user", "/api/user"]                   # probe + balance，签到只查不做

    gone = client.post("/api/platforms/nope/test", json={"credential": "{}"})
    assert gone.status_code == 404
    bad = client.post(f"/api/platforms/{api_platform}/test", json={"credential": json.dumps(CRED), "action": "poke"})
    assert bad.status_code == 422


def test_account_api_rejects_unknown_platform(client):
    assert client.post("/api/accounts", json={"platform": "ghost", "alias": "x",
                                              "credential_ref": "{}"}).status_code == 422


# ---------------------------------------------------------------- 加密备份
def test_backup_roundtrip_into_an_empty_database(client):
    """导出 → 清库 → 导入 → 账号还能签到（P6 验收第 3 条）。"""
    st.update({"webhook_url": "https://hooks.example.com/aic", "daily_report_time": "20:15",
               "expire_warn_days": 9})
    db.insert("accounts", {"platform": "doubao", "alias": "豆包-备份", "status": "active",
                           "credential_ref": security.encrypt(json.dumps(demo({"points": 50, "signin_points": 7}))),
                           "created_at": db.now()})
    envelope = backup_service.export("correct horse")
    assert envelope["format"] == "aictrl-backup"
    text = json.dumps(envelope, ensure_ascii=False)
    assert "correct horse" not in text and "signin_points" not in text      # 口令与凭据都不落明文

    reset_data()
    assert db.scalar("SELECT COUNT(*) FROM accounts") == 0
    summary = backup_service.import_backup(envelope, "correct horse", "replace")
    assert summary["accounts"] == 1 and summary["settings"] >= 3
    assert st.get("daily_report_time") == "20:15" and st.get("webhook_url") == "https://hooks.example.com/aic"

    restored = db.one("SELECT * FROM accounts WHERE alias = '豆包-备份'")
    assert json.loads(security.decrypt(restored["credential_ref"]))["signin_points"] == 7
    out = cs.run_checkin(restored["id"])
    assert out["result"] == "ok" and out["gained_points"] == 7


def test_backup_reports_credentials_unreadable_under_the_local_key(monkeypatch):
    """数据目录搬过机器、没带上 .secret.key 时：导出不能把解不开的密文当好凭据，要报出来；
    还原后这些账号是"未配置凭据"，而不是存一段注定签不了的密文。"""
    from app import security
    from app.config import SECRET_KEY_PATH

    account("doubao", "搬家前的号", {"token": "real-secret"})
    # 对照：历史明文凭据不靠本机密钥，换机器后照样能用，不能被误判成解不开
    db.insert("accounts", {"platform": "doubao", "alias": "老明文", "status": "active",
                           "credential_ref": '{"token": "plain"}', "created_at": db.now()})
    original = SECRET_KEY_PATH.read_bytes()
    try:
        SECRET_KEY_PATH.write_bytes(Fernet.generate_key())      # 新机器：另一把本机密钥
        security._fernet.cache_clear()

        envelope = backup_service.export("pw")
        assert envelope["summary"]["unreadable"] == 1
        rows = backup_service._decrypt(envelope, "pw")["accounts"]
        broken, plain = rows
        assert broken["unreadable"] is True and broken["credential"] == ""
        assert "gAAAAA" not in json.dumps(rows) and "real-secret" not in json.dumps(rows)   # 解开的负载里没有废密文
        assert plain["unreadable"] is False and plain["credential"] == '{"token": "plain"}'
        assert backup_service.preview(envelope, "pw")["unreadable_credentials"] == 1

        db.conn().execute("DELETE FROM accounts")
        summary = backup_service.import_backup(envelope, "pw", "merge")
        assert (summary["accounts"], summary["unreadable"]) == (2, 1)
        assert "1 个账号的凭据在导出的机器上就解不开" in summary["message"]
        restored = {r["alias"]: r["credential_ref"] for r in db.all("SELECT alias, credential_ref FROM accounts")}
        assert restored["搬家前的号"] == ""
        plain_restored = json.loads(security.decrypt(restored["老明文"]))
        assert plain_restored == {"token": "plain", "session_owner": "external"}
    finally:
        SECRET_KEY_PATH.write_bytes(original)
        security._fernet.cache_clear()


def test_backup_rejects_wrong_passphrase_and_foreign_files():
    envelope = backup_service.export("right")
    for payload, passphrase, mode, expect in (
            (envelope, "wrong", "merge", "口令"),
            ({"format": "other"}, "right", "merge", "不是 aiControl"),
            ({**envelope, "version": 9}, "right", "merge", "版本"),
            (envelope, "", "merge", "口令"),
            (envelope, "right", "overwrite", "mode")):
        with pytest.raises(backup_service.BackupError) as e:
            backup_service.import_backup(payload, passphrase, mode)
        assert expect in str(e.value)


def test_backup_merge_keeps_local_rows_and_reports_the_difference():
    st.update({"webhook_url": "https://hooks.example.com/aic"})
    account("doubao", "同号", {"points": 1})
    account("doubao", "只在备份里", {"points": 2})
    envelope = backup_service.export("pw")

    db.conn().execute("DELETE FROM accounts WHERE alias = '只在备份里'")
    db.conn().execute("UPDATE accounts SET credential_ref = ? WHERE alias = '同号'",
                      (security.encrypt(json.dumps({"points": 99})),))
    db.conn().execute("DELETE FROM settings WHERE key = 'webhook_url'")

    info = backup_service.preview(envelope, "pw")
    assert (info["accounts"], info["accounts_new"], info["accounts_same"]) == (2, 1, 1)
    assert info["settings_new"] == 1

    summary = backup_service.import_backup(envelope, "pw", "merge")
    assert summary["accounts"] == 1 and summary["accounts_skipped"] == 1
    same = db.one("SELECT credential_ref FROM accounts WHERE alias = '同号'")
    assert json.loads(security.decrypt(same["credential_ref"]))["points"] == 99      # 本机版本保留


def test_backup_carries_custom_platforms_and_names_the_missing_ones(platform):
    account(platform, "网关-1")
    account("ghostx", "没平台的号", {"points": 3})      # 直接写库：模拟备份里带着本机不认识的平台
    envelope = backup_service.export("pw")
    assert envelope["summary"]["custom_platforms"] == 1

    reset_data()
    info = backup_service.preview(envelope, "pw")
    assert info["custom_platforms_new"] == 1 and info["missing_platforms"] == ["ghostx"]
    summary = backup_service.import_backup(envelope, "pw", "replace")
    assert summary["custom_platforms"] == 1 and summary["accounts"] == 2
    assert registry.get_platform(platform)["custom"] is True
    assert isinstance(get_adapter(platform, credential=json.dumps(CRED)), GenericAdapter)


def test_backup_api_export_and_import(client):
    account("doubao", "甲", {"points": 10})
    r = client.post("/api/backup/export", json={"passphrase": "pw123"})
    assert r.json()["ok"] is True and r.json()["data"]["filename"].endswith(".json")
    envelope = r.json()["data"]["file"]

    assert client.post("/api/backup/export", json={"passphrase": ""}).status_code == 422
    preview = client.post("/api/backup/preview", json={"file": envelope, "passphrase": "pw123"}).json()
    assert preview["data"]["accounts"] == 1

    reset_data()
    bad = client.post("/api/backup/import", json={"file": envelope, "passphrase": "bad", "mode": "replace"})
    assert bad.status_code == 422
    done = client.post("/api/backup/import", json={"file": envelope, "passphrase": "pw123", "mode": "replace"}).json()
    assert done["ok"] is True and done["accounts"] == 1
    assert [a["alias"] for a in client.get("/api/accounts").json()] == ["甲"]
