"""MiniMax 改走自己的设备授权（mcode-public + PKCE）：不再借本机客户端登录态的回归测试。

全部离线：设备码、轮询、签到接口都用 httpx.MockTransport 回放，不打真实接口，也不读本机 client-auth 目录（MINIMAX_HOME 指到临时目录）。
覆盖：①device flow 全流程拿到凭据并入库；②新通道不读写客户端 auth.json；③并发两次 refresh 只发一次请求；
④旧导入账号 401 后引导重新授权而不是回退读文件；⑤旧 local_import 开关默认关。
"""
import json
import os
import threading
import time
from pathlib import Path

# 绝对路径：测试数据目录不能跟着当前工作目录跑
os.environ["AICTRL_DATA_DIR"] = str(Path(__file__).resolve().parent / ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest

from helpers import Fake

from app import db, security
from app.adapters import local, registry
from app.adapters.factory import get_adapter
from app.db import init_db, reset_data
from app.logins import manager
from app.logins.base import OK, PENDING
from app.logins.minimax import MiniMaxDeviceFlow
from app.services import login_service

DEVICE_CODE_PATH = "/oauth2/device/code"
TOKEN_PATH = "/oauth2/token"
STATUS_PATH = "/minimax-cloud/api/v1/signin/status"
DEVICE_CODE = ("POST", DEVICE_CODE_PATH)
TOKEN = ("POST", TOKEN_PATH)
STATUS = ("GET", STATUS_PATH)
#: 平台账号身份接口：授权后问「这个账号是哪一个」
IDENTITY = ("GET", "/v1/api/user/info")

UNCLAIMED = [
    {"day_no": 1, "points": 20, "bonus_points": 0, "status": 3, "is_today": False},
    {"day_no": 2, "points": 20, "bonus_points": 0, "status": 2, "is_today": True},
]

DEVICE_ANSWER = {"user_code": "ABCD-EFGH", "device_code": "dc-1",
                 "verification_uri": "https://account.minimax.cn/device",
                 "verification_uri_complete": "https://account.minimax.cn/device?user_code=ABCD-EFGH",
                 "expires_in": 600, "interval": 1}
TOKEN_ANSWER = {"access_token": "mm-access-dev", "refresh_token": "mm-refresh-dev",
                "expires_in": 43200, "token_type": "Bearer", "scope": "agent.default"}
# 新通道的凭据：自己的令牌，没有任何客户端文件指针
DEVICE_CRED = {"accessToken": "mm-access-1", "refreshToken": "mm-refresh-1",
               "expiresAtMs": int((time.time() + 10 * 3600) * 1000), "edition": "cn"}
#: 平台回的账号身份：realUserID 是账号 id，subUserName 是登录名（#38 = 150 号）
IDENTITY_ANSWER = {"data": {"userInfo": {"realUserID": "582338686046400520",
                                          "subUserName": "150minimax",
                                          "userEmail": "150minimax@example.com"}}}


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def panel(days):
    return (200, {"base_resp": {"status_code": 0, "status_msg": ""}, "data": {"days": days}})


def mm(fake, **cred):
    return get_adapter("minimax", credential=json.dumps({**DEVICE_CRED, **cred}), transport=fake)


def boom(*_args, **_kwargs):
    raise AssertionError("设备授权通道不应读写客户端的 auth 目录")


# ---------------------------------------------------- ⑥ 授权后身份落进凭据
def _authorized(fake, alias=""):
    """跑完一次设备授权：返回 (flow, 结果)。alias 是新建账号时给的名字。"""
    flow = MiniMaxDeviceFlow("cn", transport=fake, open_browser=lambda url: None)
    flow.start()
    flow.min_interval = flow.wait = 0.0
    flow.alias = alias
    out = flow.poll()
    assert out["status"] == OK, out
    return flow, out


def test_device_flow_lands_the_platform_identity(monkeypatch):
    monkeypatch.setattr(login_service.creds, "probe_account",
                        lambda account_id: {"ok": True, "result": "ok", "message": "", "data": {}})
    fake = Fake({DEVICE_CODE: [(200, DEVICE_ANSWER)], TOKEN: [(200, TOKEN_ANSWER)],
                 IDENTITY: [(200, IDENTITY_ANSWER)]})
    _flow, out = _authorized(fake)
    cred = out["credential"]
    # 平台给的标识落进既有字段：uid 是账号 id，username 是登录名
    assert cred["uid"] == "582338686046400520"
    assert cred["username"] == "150minimax"
    assert cred["accessToken"] == "mm-access-dev"
    # 身份接口在 agent 域上，签名与签到接口同一套
    assert IDENTITY[1] in fake.paths()
    assert [r[1] for r in fake.requests if r[2] == IDENTITY[1]] == ["agent.minimax.cn"]


def test_device_flow_without_platform_identity_lands_no_fake_identifier():
    """平台没给身份就什么都不落：不编造标识（别名也不该挂上假的后缀）。"""
    fake = Fake({DEVICE_CODE: [(200, DEVICE_ANSWER)], TOKEN: [(200, TOKEN_ANSWER)],
                 IDENTITY: [(200, {"data": {}})]})
    _flow, out = _authorized(fake)
    cred = out["credential"]
    assert "uid" not in cred and "username" not in cred


def test_device_flow_identity_failure_does_not_break_the_login():
    """身份接口取不到（404 / 结构变了）也不能把登录搞失败：令牌已经拿到了。"""
    fake = Fake({DEVICE_CODE: [(200, DEVICE_ANSWER)], TOKEN: [(200, TOKEN_ANSWER)],
                 IDENTITY: [(404, {"error": "not found"})]})
    _flow, out = _authorized(fake)
    assert out["status"] == OK
    assert out["credential"]["accessToken"] == "mm-access-dev"
    assert "uid" not in out["credential"]


def test_identity_failure_falls_back_to_jwt_uid_and_warns(monkeypatch, caplog):
    """身份接口抛异常：记 warning（只记异常类型与消息，绝不记令牌）+ 回退到 jwt_uid，不写假标识。"""
    import base64
    import logging

    from app.logins import minimax as login_minimax

    payload = base64.urlsafe_b64encode(json.dumps({"sub": "582338686046400520"}).encode()).decode().rstrip("=")
    token = f"hdr.{payload}.sig"
    calls = {"identity": 0, "fallback": 0}

    def fail_identity(*args, **kwargs):
        calls["identity"] += 1
        raise RuntimeError("identity upstream exploded")

    def fallback_identity(access):
        calls["fallback"] += 1
        from app.adapters.credentials import jwt_uid
        return {"uid": jwt_uid(access)} if jwt_uid(access) else {}

    monkeypatch.setattr(login_minimax, "fetch_identity", fail_identity)
    monkeypatch.setattr(login_minimax, "_fallback_identity", fallback_identity)
    fake = Fake({DEVICE_CODE: [(200, DEVICE_ANSWER)], TOKEN: [(200, {
        **TOKEN_ANSWER, "access_token": token})]})
    flow = MiniMaxDeviceFlow("cn", transport=fake, open_browser=lambda url: None)
    with caplog.at_level(logging.WARNING, logger="app.logins.minimax"):
        flow.start()
        flow.min_interval = flow.wait = 0.0
        out = flow.poll()
    assert out["status"] == OK
    assert calls == {"identity": 1, "fallback": 1}
    cred = out["credential"]
    assert cred["uid"] == "582338686046400520"
    assert "username" not in cred
    warns = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warns) == 1 and "RuntimeError" in warns[0] and "identity upstream exploded" in warns[0]
    assert token not in " ".join(warns) and "accessToken" not in " ".join(warns)


def test_identity_unknown_explicitly_marks_unconfirmed(monkeypatch, caplog):
    """取身份彻底失败时返回 None 而非静默空 dict；不造假后缀，日志留痕「身份待确认」。"""
    import logging

    from app.logins import minimax as login_minimax

    def fail_identity(*args, **kwargs):
        raise RuntimeError("identity upstream down")

    monkeypatch.setattr(login_minimax, "fetch_identity", fail_identity)
    fake = Fake({DEVICE_CODE: [(200, DEVICE_ANSWER)], TOKEN: [(200, TOKEN_ANSWER)]})
    flow = MiniMaxDeviceFlow("cn", transport=fake, open_browser=lambda url: None)
    with caplog.at_level(logging.WARNING):
        flow.start()
        flow.min_interval = flow.wait = 0.0
        out = flow.poll()
    assert out["status"] == OK
    assert "uid" not in out["credential"] and "username" not in out["credential"]
    assert out.get("identity_unknown") is True
    # 落库后别名保持基础别名，不挂假后缀；日志有可观测告警
    monkeypatch.setattr(login_service.creds, "probe_account",
                        lambda account_id: {"ok": True, "result": "ok", "message": "", "data": {}})
    session_id = manager.register(flow)
    saved = login_service.status(session_id)
    row = db.one("SELECT alias FROM accounts WHERE id = ?", (saved["account"]["id"],))
    assert row["alias"] == "MiniMax"
    assert any(r.levelno >= logging.WARNING and "身份待确认" in r.getMessage() for r in caplog.records)


# ------------------------------------------------------------- ⑦ 别名带可辨识后缀
def _saved_account(flow, out, monkeypatch):
    """把授权结果按面板同一条路径落库，返回账号 id。"""
    monkeypatch.setattr(login_service.creds, "probe_account",
                        lambda account_id: {"ok": True, "result": "ok", "message": "", "data": {}})
    session_id = manager.register(flow)
    saved = login_service.status(session_id)
    return saved["account"]["id"]


def test_new_account_alias_carries_the_platform_identity(monkeypatch):
    fake = Fake({DEVICE_CODE: [(200, DEVICE_ANSWER)], TOKEN: [(200, TOKEN_ANSWER)],
                 IDENTITY: [(200, IDENTITY_ANSWER)]})
    flow, out = _authorized(fake, alias="MiniMax Code（国内版）")
    aid = _saved_account(flow, out, monkeypatch)
    row = db.one("SELECT alias FROM accounts WHERE id = ?", (aid,))
    # 分隔符用仓库既有的 ' · '（与「从浏览器登录态导入 · 千问办公」一致，翻译也按它切段）
    assert row["alias"] == "MiniMax Code（国内版） · 150minimax"


def test_existing_account_alias_gets_the_identity_suffix_and_replaces_the_old_one(monkeypatch):
    """已有账号重授权：别名挂上标识；换号后后缀是替换，不是叠成两层。"""
    aid = db.insert("accounts", {"platform": "minimax", "alias": "主号", "status": "active",
                                 "credential_ref": security.encrypt(json.dumps(DEVICE_CRED)),
                                 "created_at": db.now()})
    fake = Fake({DEVICE_CODE: [(200, DEVICE_ANSWER)], TOKEN: [(200, TOKEN_ANSWER)],
                 IDENTITY: [(200, IDENTITY_ANSWER)]})
    flow, out = _authorized(fake)
    flow.account_id = aid
    _saved_account(flow, out, monkeypatch)
    assert db.one("SELECT alias FROM accounts WHERE id = ?", (aid,))["alias"] == "主号 · 150minimax"
    # 换到另一个号（157 号）：后缀换掉，不叠成「主号 · 150minimax · 157minimaxcode」
    db.update("accounts", aid, {"alias": "主号 · 150minimax"})
    other = Fake({DEVICE_CODE: [(200, DEVICE_ANSWER)], TOKEN: [(200, TOKEN_ANSWER)],
                  IDENTITY: [(200, {"data": {"userInfo": {"realUserID": "582342570890473481",
                                                          "subUserName": "157minimaxcode"}}})]})
    flow2, out2 = _authorized(other)
    flow2.account_id = aid
    _saved_account(flow2, out2, monkeypatch)
    assert db.one("SELECT alias FROM accounts WHERE id = ?", (aid,))["alias"] == "主号 · 157minimaxcode"


def test_deleted_account_is_left_alone(monkeypatch):
    """回收站里的账号一个字节都不改：凭据、别名、状态全部保持原样。"""
    aid = db.insert("accounts", {"platform": "minimax", "alias": "回收站里的号", "status": "deleted",
                                 "credential_ref": security.encrypt(json.dumps(DEVICE_CRED)),
                                 "created_at": db.now()})
    before = dict(db.one("SELECT alias, status, credential_ref FROM accounts WHERE id = ?", (aid,)))
    fake = Fake({DEVICE_CODE: [(200, DEVICE_ANSWER)], TOKEN: [(200, TOKEN_ANSWER)],
                 IDENTITY: [(200, IDENTITY_ANSWER)]})
    flow, out = _authorized(fake)
    flow.account_id = aid
    monkeypatch.setattr(login_service.creds, "probe_account",
                        lambda account_id: {"ok": True, "result": "ok", "message": "", "data": {}})
    session_id = manager.register(flow)
    saved = login_service.status(session_id)
    assert saved["status"] == "failed" and "回收站" in saved["message"]
    after = dict(db.one("SELECT alias, status, credential_ref FROM accounts WHERE id = ?", (aid,)))
    assert after == before


def test_alias_suffix_is_opt_in_per_platform(monkeypatch):
    """没开 alias_identity 的平台：别名是用户自己起的，不擅自改（标识照样落进凭据）。"""
    aid = db.insert("accounts", {"platform": "trae", "alias": "我的 Trae 号", "status": "active",
                                 "credential_ref": security.encrypt(json.dumps(
                                     {"accessToken": "trae-access", "username": "somebody"})),
                                 "created_at": db.now()})
    fake = Fake({DEVICE_CODE: [(200, DEVICE_ANSWER)], TOKEN: [(200, TOKEN_ANSWER)],
                 IDENTITY: [(200, IDENTITY_ANSWER)]})
    flow, out = _authorized(fake)
    flow.platform = "trae"
    flow.account_id = aid
    _saved_account(flow, out, monkeypatch)
    assert db.one("SELECT alias FROM accounts WHERE id = ?", (aid,))["alias"] == "我的 Trae 号"


# ------------------------------------------------------------- ⑧ CLI：只读的引导
def test_cli_login_dry_run_prints_the_root_cause_and_writes_nothing(capsys):
    from app import cli
    before = [dict(r) for r in db.all("SELECT id, alias, status FROM accounts ORDER BY id")]
    assert cli.main(["login", "minimax", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "根因" in out and "157" in out and "150" in out
    assert "设备授权" in out
    assert [dict(r) for r in db.all("SELECT id, alias, status FROM accounts ORDER BY id")] == before


def test_cli_login_refuses_to_touch_a_deleted_account(capsys):
    from app import cli
    aid = db.insert("accounts", {"platform": "minimax", "alias": "回收站里的号", "status": "deleted",
                                 "credential_ref": security.encrypt(json.dumps(DEVICE_CRED)),
                                 "created_at": db.now()})
    before = dict(db.one("SELECT alias, status, credential_ref FROM accounts WHERE id = ?", (aid,)))
    assert cli.main(["login", "minimax", "--account", str(aid), "--dry-run"]) == 1
    assert "回收站" in capsys.readouterr().out
    assert dict(db.one("SELECT alias, status, credential_ref FROM accounts WHERE id = ?", (aid,))) == before


# ---------------------------------------------------------------- ① 全流程
def test_device_flow_authorizes_and_saves_credential(monkeypatch):
    monkeypatch.setattr(login_service.creds, "probe_account",
                        lambda account_id: {"ok": True, "result": "ok", "message": "", "data": {}})
    fake = Fake({DEVICE_CODE: [(200, DEVICE_ANSWER)],
                 TOKEN: [(400, {"error": "authorization_pending"}),
                         (400, {"error": "slow_down"}),
                         (200, TOKEN_ANSWER)]})
    opened = []
    flow = MiniMaxDeviceFlow("cn", transport=fake, open_browser=opened.append)
    flow.start()
    # 上游给的 interval=1 秒比本地下限（2 秒）还小，按下限走；测试不等这个节奏
    assert flow.wait == 2.0
    flow.min_interval = flow.wait = 0.0
    # 设备码请求的参数来源见 logins/minimax.py 顶部注释（magpie 插件行号）
    device_body = fake.requests[0][4].decode()
    assert "client_id=mcode-public" in device_body and "code_challenge_method=S256" in device_body
    assert "audience=agent-backend" in device_body and "scope=agent.default" in device_body
    assert fake.requests[0][1] == "account.minimax.cn"
    assert "ABCD-EFGH" in flow.hint and opened == [flow.url]
    assert flow.url == DEVICE_ANSWER["verification_uri_complete"]
    # 轮询：authorization_pending / slow_down 都继续等，拿到令牌才算完成
    assert flow.poll()["status"] == PENDING          # authorization_pending
    assert flow.poll()["status"] == PENDING          # slow_down：再退避 5 秒
    assert flow.wait == 5.0
    flow.wait = 0.0
    out = flow.poll()
    assert out["status"] == OK
    cred = out["credential"]
    assert (cred["accessToken"], cred["refreshToken"], cred["edition"]) == ("mm-access-dev", "mm-refresh-dev", "cn")
    assert cred["expiresAtMs"] > time.time() * 1000
    assert "authFile" not in cred
    poll_body = fake.requests[1][4].decode()
    assert "grant_type=urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Adevice_code" in poll_body
    assert "code_verifier=" in poll_body and "device_code=dc-1" in poll_body
    # 拿到凭据后按面板同一条路径入库（login_service.status → _write_account）
    session_id = manager.register(flow)
    saved = login_service.status(session_id)
    account_id = saved["account"]["id"]
    row = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    stored = json.loads(security.decrypt(row["credential_ref"]) or "{}")
    assert (row["platform"], stored["accessToken"]) == ("minimax", "mm-access-dev")
    assert "authFile" not in stored


# ---------------------------------------------------- ② 不碰客户端 auth.json
def test_device_channel_never_touches_client_auth(monkeypatch):
    monkeypatch.setattr(local, "read_minimax", boom)
    monkeypatch.setattr(local, "save_minimax_auth", boom)
    monkeypatch.setattr(local, "minimax_auth_files", boom)
    monkeypatch.delenv("AICTRL_MINIMAX_LOCAL_IMPORT", raising=False)
    # 扫描：默认根本不去列 ~/.minimax/auth
    assert local.scan("minimax") == []
    # 探活 + 续期：只用自己那枚令牌
    fake = Fake({STATUS: [panel(UNCLAIMED)],
                 TOKEN: [(200, {"access_token": "mm-access-2", "refresh_token": "mm-refresh-2",
                                "expires_in": 43200})]})
    soon = {**DEVICE_CRED, "expiresAtMs": int((time.time() + 60) * 1000)}
    res = mm(fake, **soon).probe()
    assert res.result == "ok"
    assert fake.paths() == [TOKEN_PATH, STATUS_PATH]      # 只打自己的续期端点
    assert fake.requests[0][1] == "account.minimax.cn"
    assert res.detail["credential_update"]["accessToken"] == "mm-access-2"


# ------------------------------------------------------------ ③ 续期单飞
def test_concurrent_refresh_hits_token_endpoint_once():
    gate = GatedTransport()
    first, second = mm(gate), mm(gate)      # 同一账号（同一份凭据）的两个调用方
    results = []

    def run(adapter):
        results.append(adapter.probe().result)

    threads = [threading.Thread(target=run, args=(a,)) for a in (first, second)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert results == ["ok", "ok"]
    assert gate.token_calls == 1             # 只有一个真的发了续期，另一个等结果
    assert (first.access, second.access) == (gate.current, gate.current)


class GatedTransport:
    """两个并发 401 都要续期：第一个到 barrier 的等第二个，之后才各自交回 401。

    续期端点按次数发新令牌并记账，用来证明「同一时刻只有一个续期请求」。
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.barrier = threading.Barrier(2)
        self.token_calls = 0
        self.current = "mm-access-1"
        self.first = {}

    def __call__(self, request):
        if request.url.path == TOKEN_PATH:
            with self.lock:
                self.token_calls += 1
                self.current = f"mm-access-new-{self.token_calls}"
                body = {"access_token": self.current, "refresh_token": f"mm-refresh-new-{self.token_calls}",
                        "expires_in": 43200}
            return httpx.Response(200, json=body)
        if request.url.path == STATUS_PATH:
            me = threading.get_ident()
            with self.lock:
                first_time = me not in self.first
                if first_time:
                    self.first[me] = True
            if first_time:
                try:
                    self.barrier.wait(timeout=5)
                except threading.BrokenBarrierError:
                    pass
                return httpx.Response(401, json={"error": "unauthorized"})
            return httpx.Response(200, json={"base_resp": {"status_code": 0}, "data": {"days": UNCLAIMED}})
        raise AssertionError(f"未预设的请求：{request.method} {request.url}")


# ------------------------------------------- ④ 旧账号 401 后引导重新授权
def _legacy_auth(tmp_path, access="mm-access-1", refresh="mm-refresh-1"):
    region = tmp_path / "auth" / "prod" / "cn" / "mcode-public"
    region.mkdir(parents=True, exist_ok=True)
    auth = region / "auth.json"
    auth.write_text(json.dumps({"schemaVersion": 1, "records": {"k": {
        "accessToken": access, "refreshToken": refresh,
        "expiresAtMs": int((time.time() - 60) * 1000)}}}), encoding="utf-8")
    return auth


def test_legacy_import_account_401_guides_device_flow(monkeypatch, tmp_path):
    auth = _legacy_auth(tmp_path)
    reads = []
    monkeypatch.setattr(local, "read_minimax", lambda path: reads.append(path) or {
        "accessToken": "client-new", "refreshToken": "client-new-r"})
    fake = Fake({STATUS: [(401, {"error": "unauthorized"})],
                 TOKEN: [(200, {"access_token": "x", "refresh_token": "y", "expires_in": 43200})]})
    res = mm(fake, authFile=str(auth)).probe()
    assert (res.result, res.session_valid, res.code) == ("no_session", False, "reauth_required")
    assert "设备授权" in res.message
    assert TOKEN_PATH not in fake.paths()      # 不共用客户端那枚一次性 refresh
    assert reads == []                         # 不静默回退读客户端文件
    rec = json.loads(auth.read_text(encoding="utf-8"))["records"]["k"]
    assert (rec["accessToken"], rec["refreshToken"]) == ("mm-access-1", "mm-refresh-1")


# ------------------------------------------------ ⑤ 旧 local_import 开关默认关
def test_local_import_switch_defaults_off(monkeypatch, tmp_path):
    monkeypatch.delenv("AICTRL_MINIMAX_LOCAL_IMPORT", raising=False)
    assert registry.get_platform("minimax")["local_import"] is False
    assert registry.local_import_allowed("minimax") is False
    assert local.minimax_local_import_enabled() is False
    # 默认关：连候选都不列（scan 连客户端 auth 目录都不去列）
    monkeypatch.setenv("MINIMAX_HOME", str(tmp_path))
    _legacy_auth(tmp_path)
    assert local.scan("minimax") == []
    # 显式开启后才出现候选，并在标签上直说互踢风险
    monkeypatch.setenv("AICTRL_MINIMAX_LOCAL_IMPORT", "1")
    assert registry.local_import_allowed("minimax") is True
    assert local.minimax_local_import_enabled() is True
    items = local.scan("minimax")
    assert len(items) == 1 and "互踢" in items[0]["label"]
