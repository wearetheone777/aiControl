"""MiniMax 改走自己的设备授权（mcode-public + PKCE）：不再借本机客户端登录态的回归测试。

全部离线：设备码、轮询、签到接口都用 httpx.MockTransport 回放，不打真实接口，也不读本机 client-auth 目录（MINIMAX_HOME 指到临时目录）。
覆盖：①device flow 全流程拿到凭据并入库；②新通道不读写客户端 auth.json；③并发两次 refresh 只发一次请求；
④旧导入账号 401 后引导重新授权而不是回退读文件；⑤旧 local_import 开关默认关。
"""
import json
import os
import threading
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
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
