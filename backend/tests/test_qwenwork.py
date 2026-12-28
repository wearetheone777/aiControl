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


def test_probe_resyncs_client_token_on_401(tmp_path, monkeypatch):
    """官方客户端自己续期后，库里的旧 token 会 401：从 auth-v2.dat 重读新 token 重试一次并挂回写。"""
    from app.adapters import local
    path = tmp_path / "QwenWorkCN" / "auth-v2.dat"
    fresh = {"token": "qw-new-token", "refreshToken": "r2", "uid": "u-9", "username": "张三",
             "email": "z@example.com", "planName": "个人基础版", "tier": "个人基础版",
             "expiresAt": "2027-01-21T00:00:00Z", "authFile": str(path)}
    monkeypatch.setattr(local, "read_qwenwork", lambda root, edition=None: dict(fresh))
    fake = Fake({CTX: [(401, {"errorCode": "INVALID_TOKEN"}), (200, ctx())]})
    res = qw(fake, authFile=str(path)).probe()
    assert res.result == "ok"
    upd = res.detail["credential_update"]
    assert upd["token"] == "qw-new-token" and upd["refreshToken"] == "r2" and upd["authFile"] == str(path)
    assert fake.paths() == [CTX[1], CTX[1]]
    assert fake.headers(0)["authorization"] == "Bearer qw-token-1"
    assert fake.headers(1)["authorization"] == "Bearer qw-new-token"


def test_without_auth_file_never_reads_local_client(monkeypatch):
    from app.adapters import local

    def boom(*a, **k):
        raise AssertionError("没有 authFile 指针不该读本机客户端文件")

    monkeypatch.setattr(local, "read_qwenwork", boom)
    fake = Fake({CTX: [(401, {"errorCode": "INVALID_TOKEN"})]})
    res = qw(fake).probe()
    assert res.result == "no_session" and len(fake.requests) == 1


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


def test_balance_points_detail_reports_wallet_expiry():
    """分池接口（/api/v1/adapter/user/wallets）给了到期时间：不再写死「无到期字段」。"""
    payload = {"code": "ok", "data": {
        "monthly_credits": {"total_balance": 104.0},
        "active_wallets": {"total": 2, "page_size": 20, "page_number": 1, "wallets": [
            {"balance": 94.3085, "valid_to": "2027-01-20T21:26:24.835+08:00"},
            {"balance": 9.6708, "valid_to": "2027-01-19T01:32:40.685+08:00"}]}}}
    fake = Fake({CTX: [(200, ctx())], ("GET", "/api/v1/adapter/user/wallets"): [(200, payload)]})
    out = qw(fake).points_detail()
    assert out["ok"] is True and "无到期字段" not in out["expiry_note"]
    assert out["expiries"][0] == {"expire_at": "2027-01-19", "points": 10, "label": "积分批次到期"}


def test_checkin_is_unsupported_and_sends_nothing():
    fake = Fake({})
    adapter = qw(fake)
    assert adapter.capabilities == ("probe", "balance", "task_center")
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
    assert "qwen_tasks" in catalog and catalog["qwen_tasks"]["platforms"] is None


def test_local_import_reads_qwenwork_auth_v2(tmp_path, monkeypatch):
    """本机千问办公客户端（国内 QwenWorkCN / 国际 QwenWork）的 auth-v2.dat 解密导入。"""
    import base64
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from app.adapters import local
    key, nonce = os.urandom(32), os.urandom(12)
    session = {"schemaVersion": 1, "token": "qw-access-1", "refreshToken": "qw-refresh-1",
               "expiresAt": "2026-12-28T18:05:21.150Z",
               "user": {"id": "u-1", "name": "150qianwenwork", "username": "9294o11",
                        "email": "phone_u-1@phone.local", "planName": "个人免费版", "tier": "个人免费版"}}
    sealed = AESGCM(key).encrypt(nonce, json.dumps(session).encode(), None)
    for name in ("QwenWorkCN", "QwenWork"):
        root = tmp_path / name
        root.mkdir()
        (root / "auth-v2.dat").write_bytes(b"v10" + nonce + sealed)
        (root / "auth.dat").write_text("legacy-format-not-used", encoding="utf-8")
        (root / "Local State").write_text(json.dumps({"os_crypt": {
            "encrypted_key": base64.b64encode(b"DPAPI" + b"k").decode()}}), encoding="utf-8")
    monkeypatch.setattr(local, "_dpapi_unprotect", lambda blob: key)
    monkeypatch.setenv("APPDATA", str(tmp_path))

    scanned = local.scan("qwenwork")
    assert [(it["edition"], it["ready"], it["label"]) for it in scanned] == [
        ("cn", True, "千问办公 150qianwenwork"), ("intl", True, "千问办公（国际版） 150qianwenwork")]
    cred_json, edition, label = local.credential_for("qwenwork", str(tmp_path / "QwenWorkCN"))
    cred = json.loads(cred_json)
    assert (cred["token"], cred["edition"], cred["uid"], cred["username"]) == (
        "qw-access-1", "cn", "u-1", "150qianwenwork")
    assert cred["planName"] == "个人免费版" and cred["expiresAt"] == "2026-12-28T18:05:21.150Z"
    assert cred["authFile"] == str(tmp_path / "QwenWorkCN" / "auth-v2.dat")
    assert edition == "cn" and label == "千问办公 150qianwenwork"
    assert registry.get_platform("qwenwork")["local_import"] is True

    # auth-v2.dat 损坏时如实报错，不静默回退到旧格式
    (tmp_path / "QwenWork" / "auth-v2.dat").write_bytes(b"broken")
    intl = {it["edition"]: it for it in local.scan("qwenwork")}["intl"]
    assert intl["ready"] is False and "格式" in intl["error"]


# ---------------------------------------------------------------- 浏览器登录态（Cookie 凭据）
WEB_CTX = ("GET", "/user/v2/account-context")
COOKIE_CRED = {"cookie": "sid=q1; cna=c1", "edition": "cn"}


def qwc(fake, **cred):
    return get_adapter("qwenwork", credential=json.dumps({**COOKIE_CRED, **cred}), transport=fake)


def test_cookie_credential_probes_web_account_context():
    """浏览器导入的 Cookie 凭据：只带 Cookie 调 qwenwork.cn 的 /user/v2/account-context。"""
    fake = Fake({WEB_CTX: [(200, ctx())]})
    res = qwc(fake).probe()
    assert res.result == "ok" and res.detail == {"username": "张三", "uid": "u-9"}
    headers = fake.headers(0)
    assert headers["cookie"] == "sid=q1; cna=c1" and "authorization" not in headers
    assert headers["origin"] == "https://qwenwork.cn" and headers["referer"] == "https://qwenwork.cn/app/"
    assert headers["user-agent"].startswith("Mozilla/5.0") and "x-qwenwork-version" not in headers
    assert fake.requests[0][1] == "qwenwork.cn"
    assert fake.query(0) == {"include": "user,plan,quota", "allow_partial": "true"}


def test_cookie_credential_balance_and_task_center_carry_cookie():
    fake = Fake({WEB_CTX: [(200, ctx(quota={"total": None, "used": None, "remaining": 415.84, "exceeded": False}))],
                 ("POST", "/api/marketing/v1/campaigns/task-center/tasks/T1/pending"): [(200, {"sold_out": False})]})
    adapter = qwc(fake)
    res = adapter.balance()
    assert res.result == "ok" and res.points_before == 416
    assert res.detail["points_exact"] == 415.84 and res.detail["plan"] == "个人基础版"
    pending = adapter.task_center_pending("T1")
    assert pending.status == 200
    headers = fake.headers(1)
    assert headers["cookie"] == "sid=q1; cna=c1" and "authorization" not in headers
    assert headers["x-marketing-csrf"] == "1" and headers["content-type"] == "application/json"


def test_cookie_mode_401_is_no_session_and_never_reads_client(monkeypatch):
    from app.adapters import local

    def boom(*a, **k):
        raise AssertionError("Cookie 模式不该去读本机客户端文件")

    monkeypatch.setattr(local, "read_qwenwork", boom)
    fake = Fake({WEB_CTX: [(401, {"code": "unauthorized"})]})
    res = qwc(fake, authFile="C:/none/QwenWorkCN/auth-v2.dat").probe()
    assert (res.result, res.session_valid, res.code) == ("no_session", False, "401")
    assert "浏览器" in res.message and len(fake.requests) == 1


def test_token_wins_when_token_and_cookie_both_present():
    fake = Fake({CTX: [(200, ctx())]})
    res = qw(fake, cookie="sid=q1").probe()
    assert res.result == "ok" and fake.requests[0][1] == "gateway.qwenwork.cn"
    assert fake.headers(0)["authorization"] == "Bearer qw-token-1" and "cookie" not in fake.headers(0)


def test_token_with_crlf_is_rejected_before_any_request():
    """token 里带 CR/LF 会拼进 Authorization 头：直接当凭据不可用拒绝，不能发出去。"""
    for bad in ("qw-token\r\nX-Evil: 1", "qw-token\rrest", "qw-token\nrest"):
        fake = Fake({CTX: [(200, ctx())]})
        res = qw(fake, token=bad).probe()
        assert res.code == "no_credential" and "token" in res.message
        assert fake.requests == []
        assert qw(fake, token=bad, cookie="sid=q1").probe().code == "no_credential"
