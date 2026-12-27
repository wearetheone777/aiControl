"""会话来源可插拔 + 单写多读（2026-12-27 WorkBuddy #33 / #67 事故之后）。

每一项都先红后绿。全部用独立数据目录（AICTRL_DATA_DIR=.testdata-session2）与临时 HOME，
不碰真实 ~/.zcode、真实 WorkBuddy 凭据、生产库；平台回包一律用 httpx.MockTransport 回放。

第 3+4 项（本文件第一段）：三段式错误分类 + 平台原文落库 + 改误导文案。
"""
import base64
import json
import os
import time
from datetime import timedelta

# 独立数据目录：必须在 import app 之前设好（app.config 首次导入时就固定 DATA_DIR / DB_PATH）
os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-session2")

import httpx
import pytest

os.environ.setdefault("AICTRL_SEED", "0")

from app import config, db, security  # noqa: E402
from app.adapters import factory  # noqa: E402
from app.adapters.base import AdapterResult  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.services import channel_service  # noqa: E402
from app.services import checkin_service as cs  # noqa: E402
from app.services import credential_service as creds  # noqa: E402

NOW = time.time()
REVOKED_HEADER = ('Bearer realm="copilot", error="invalid_token", '
                  'error_description="Session has been revoked, please login again"')
HEX_SECRET = "deadbeef" * 5          # 40 位十六进制：runlog.redact 会换成 ***


def _jwt(exp: int, **claims) -> str:
    def seg(part):
        return base64.urlsafe_b64encode(json.dumps(part).encode()).rstrip(b"=").decode()
    return f"{seg({'alg': 'none'})}.{seg({'exp': exp, **claims})}.sig"


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def _no_local_files(*_args, **_kwargs):
    raise AssertionError("不该读本机客户端文件")


@pytest.fixture(autouse=True)
def world(tmp_path, monkeypatch):
    """每个用例一套独立的临时数据目录；不读真实 HOME 里的任何客户端文件。"""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SECRET_KEY_PATH", data / ".secret.key")
    security._fernet.cache_clear()
    from app.adapters import local
    monkeypatch.setattr(local, "workbuddy_auth_files", lambda: [])
    monkeypatch.setattr(local, "read_workbuddy", _no_local_files)
    init_db()
    reset_data()
    yield
    reset_data()
    security._fernet.cache_clear()


class Replay:
    """按 (方法, 路径) 回放；没登记的路径一律 500，并记下每次请求。"""

    def __init__(self, routes=None):
        self.routes = dict(routes or {})
        self.seen = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.seen.append(path)                  # 只记路径：断言直接拿 REFRESH_PATH 比（带方法前缀会让 not in 永远为真）
        steps = self.routes.get((request.method, path))
        if not steps:
            return httpx.Response(500, json={"code": 500, "msg": "未登记的回放路径"})
        step = steps.pop(0) if len(steps) > 1 else steps[0]      # 登记了多步就依次出队，只有一步时反复回放
        status, body = step[0], step[1]
        return httpx.Response(status, json=body, headers=step[2] if len(step) > 2 else {})


STATUS = ("POST", "/v2/billing/meter/checkin-activity-status")
CLAIM = ("POST", "/v2/billing/meter/daily-checkin")
REFRESH = ("POST", "/v2/plugin/auth/token/refresh")
REFRESH_PATH = REFRESH[1]


def route(replay, key, *steps):
    """覆盖一条路径的回放：route(replay, REFRESH, (503, {...}))。"""
    replay.routes[key] = list(steps)
    return replay


def wb_account(cred=None, **overrides):
    """一个由 aiControl 自己登录的 WorkBuddy 账号（session_owner=aiControl，可续期）。"""
    base = {"accessToken": _jwt(int(NOW) + 10 * 86400), "refreshToken": "r1", "uid": "u1",
            "domain": "codebuddy.cn", "expiresAt": int((NOW + 10 * 86400) * 1000),
            "session_owner": "aiControl"}
    base.update(cred or {})
    row = {"platform": "workbuddy", "alias": overrides.pop("alias", "如约而至"), "status": "active",
           "credential_ref": security.encrypt(json.dumps(base)),
           "credential_issued_at": (config.now() - timedelta(days=20)).isoformat(timespec="seconds"),
           "created_at": db.now(), **overrides}
    return db.insert("accounts", row)


def route_http(monkeypatch, replay, dry_run=False):
    def get_adapter(platform, credential=None, dry_run=dry_run, **_):
        return factory.get_adapter(platform, credential=credential, transport=replay, dry_run=dry_run)
    monkeypatch.setattr(channel_service, "get_adapter", get_adapter)
    return replay


# ------------------------------------------------------------------ 第 4 项：平台原文落库 + 文案

def test_revoked_401_keeps_platform_text_and_does_not_claim_a_renewal(monkeypatch):
    """#33 / #67 的现场：平台回 401 + WWW-Authenticate 里写明 Session has been revoked。
    动作路径没有发过续期请求——文案不能再写「且续期失败」，原文要进签到记录。"""
    aid = wb_account()
    replay = route_http(monkeypatch, Replay({STATUS: [(401, {"code": 401}, {"WWW-Authenticate": REVOKED_HEADER})]}))
    out = cs.run_checkin(aid)
    assert out["result"] == "no_session", out
    assert "登录态被服务端吊销（未尝试续期）" in out["message"], out["message"]
    assert "续期失败" not in out["message"] and "Session has been revoked, please login again" in out["message"]
    assert REFRESH_PATH not in replay.seen                       # 真的没发续期请求
    detail = json.loads(db.one("SELECT detail_json FROM checkin_records WHERE account_id = ?", (aid,))["detail_json"])
    assert detail["platform_error"] == "invalid_token"
    assert detail["platform_error_description"] == "Session has been revoked, please login again"
    assert detail["auth_failure"] == "revoked" and detail["refresh_attempted"] is False
    assert db.scalar("SELECT status FROM accounts WHERE id = ?", (aid,)) == "expired"


def test_plain_401_without_revocation_text_says_expired_not_renewal_failed(monkeypatch):
    """平台只回 401、没说是吊销：不臆断「被吊销」，但同样不能再写「且续期失败」。"""
    aid = wb_account()
    route_http(monkeypatch, Replay({STATUS: [(401, {"code": 401}, {})]}))
    out = cs.run_checkin(aid)
    assert out["result"] == "no_session"
    assert out["message"].startswith("登录态失效（未尝试续期）"), out["message"]
    assert "续期失败" not in out["message"]
    detail = json.loads(db.one("SELECT detail_json FROM checkin_records WHERE account_id = ?", (aid,))["detail_json"])
    assert detail["http_status"] == 401 and detail["platform_error"] == ""


def test_platform_text_is_redacted_before_it_is_stored(monkeypatch):
    """平台原文里夹着令牌样的长串：落库前过一遍 runlog.redact，明文不进签到记录。"""
    aid = wb_account()
    leaky = f'Bearer realm="copilot", error="invalid_token", error_description="revoked {HEX_SECRET}"'
    route_http(monkeypatch, Replay({STATUS: [(401, {"code": 401}, {"WWW-Authenticate": leaky})]}))
    cs.run_checkin(aid)
    stored = db.one("SELECT detail_json, code FROM checkin_records WHERE account_id = ?", (aid,))
    assert HEX_SECRET not in stored["detail_json"] and stored["code"] == "401"
    detail = json.loads(stored["detail_json"])
    assert HEX_SECRET not in detail["platform_error_description"] and "***" in detail["platform_error_description"]


def test_error_text_from_json_body_is_captured_too(monkeypatch):
    """有的网关把 error / error_description 放在响应体里：两种位置都认。"""
    aid = wb_account()
    route_http(monkeypatch, Replay({STATUS: [(401, {"error": "invalid_grant", "error_description": "refresh token is revoked"}, {})]}))
    out = cs.run_checkin(aid)
    assert out["result"] == "no_session"
    detail = json.loads(db.one("SELECT detail_json FROM checkin_records WHERE account_id = ?", (aid,))["detail_json"])
    assert (detail["platform_error"], detail["platform_error_description"]) == ("invalid_grant", "refresh token is revoked")


# ------------------------------------------------------------------ 第 3 项：三段式分类

def test_refresh_revoked_is_terminal_and_never_enters_the_retry_queue(monkeypatch):
    """被吊销：直接终态——不写 renew_fail_count / renew_retry_at，凭据面板能看到平台原文。"""
    from app.services import credential_watch
    aid = wb_account()
    route_http(monkeypatch, Replay({REFRESH: [(401, {"code": 401}, {"WWW-Authenticate": REVOKED_HEADER})]}))
    out = creds.refresh_account(aid)
    assert out["ok"] is False and out["result"] == "no_session"
    row = db.one("SELECT status, renew_fail_count, renew_retry_at FROM accounts WHERE id = ?", (aid,))
    assert (row["status"], row["renew_fail_count"], row["renew_retry_at"]) == ("expired", 0, None)
    assert "Session has been revoked, please login again" in out["message"]
    assert "服务端拒绝了 refreshToken" not in out["message"]
    shown = credential_watch.inspect_credentials(account_id=aid)["items"][0]["auth_failure"]
    assert shown["kind"] == "revoked"
    assert shown["reason"] == "Session has been revoked, please login again"
    assert shown["refresh_attempted"] is True


def test_refresh_transient_failure_goes_to_the_retry_queue_only(monkeypatch):
    """临时失败（5xx）：进重试队列（计数 + 下次可重试时间），不改账号状态、不写成被吊销。"""
    aid = wb_account()
    route_http(monkeypatch, Replay({REFRESH: [(503, {"code": 503, "msg": "upstream unavailable"}, {})]}))
    out = creds.refresh_account(aid)
    assert out["ok"] is False and out["result"] == "cooldown"
    row = db.one("SELECT status, renew_fail_count, renew_retry_at FROM accounts WHERE id = ?", (aid,))
    assert row["status"] == "active" and row["renew_retry_at"] is None      # 手动续期本身不排退避，巡视才排
    assert creds.classify_failure(out) == "transient"
    result = creds.patrol(do_refresh=True)
    row = db.one("SELECT status, renew_fail_count, renew_retry_at FROM accounts WHERE id = ?", (aid,))
    assert (row["status"], row["renew_fail_count"]) == ("active", 1) and row["renew_retry_at"]
    assert result["failed"] == 1 and result.get("revoked", 0) == 0


def test_patrol_does_not_back_off_a_revoked_session(monkeypatch):
    """巡视里遇到被吊销：计入 revoked，不排退避重试；之前排下的退避也清掉。"""
    aid = wb_account()
    db.update("accounts", aid, {"renew_fail_count": 2,
                                "renew_retry_at": (config.now() - timedelta(minutes=1)).isoformat(timespec="seconds")})
    route_http(monkeypatch, Replay({REFRESH: [(401, {"code": 401}, {"WWW-Authenticate": REVOKED_HEADER})]}))
    result = creds.patrol(do_refresh=True)
    assert result["checked"] == 1 and result.get("revoked") == 1
    row = db.one("SELECT status, renew_fail_count, renew_retry_at FROM accounts WHERE id = ?", (aid,))
    assert (row["status"], row["renew_fail_count"], row["renew_retry_at"]) == ("expired", 2, None)


def test_classify_failure_three_buckets():
    from app.adapters import authfail
    assert creds.classify_failure({"ok": True, "result": "ok"}) == ""
    assert creds.classify_failure({"ok": False, "result": "cooldown", "code": "network"}) == "transient"
    assert creds.classify_failure({"ok": False, "result": "failed", "code": "exception", "message": "续期调用异常"}) == "transient"
    assert creds.classify_failure({"ok": False, "result": "failed", "code": "refresh_rejected",
                                   "message": "invalid_grant: refresh token revoked"}) == "revoked"
    assert creds.classify_failure({"ok": False, "result": "no_session", "code": "401",
                                   "data": {"platform_error": "invalid_token",
                                            "platform_error_description": "Session has been revoked"}}) == "revoked"
    # 服务端只回了 no_session、没给原文：没有证据就不能断定是吊销，照旧进重试队列（到阈值发通知）
    assert creds.classify_failure({"ok": False, "result": "no_session", "code": "401", "message": "x"}) == "transient"
    assert creds.classify_failure({"ok": False, "result": "no_entry", "code": "token_expired"},
                                  access_expired=True) == "expired"
    assert authfail.classify_failure({"ok": False, "result": "failed", "code": "?"}, access_expired=True) == "expired"
    # 适配器明确给了分类就以它为准
    assert creds.classify_failure({"ok": False, "result": "failed", "code": "x",
                                   "data": {"auth_failure": "transient"}}) == "transient"


def test_expired_access_token_of_a_readonly_source_is_expired_not_revoked():
    """只读来源（外部导入）的 accessToken 按本地到期时间已经过期：归「已过期」，不进重试队列。"""
    aid = wb_account({"accessToken": _jwt(int(NOW) - 3600), "expiresAt": int((NOW - 3600) * 1000),
                      "session_owner": "external"})
    out = creds.refresh_account(aid)
    assert out["ok"] is False
    assert creds.classify_failure(out, account_id=aid) == "expired"


def test_renew_evidence_row_follows_the_account_owner(monkeypatch):
    """多用户：被吊销时落下的续期记录归属账号属主，不产生无主行（调度线程里没有 owner 作用域）。"""
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    reset_data()
    aid = wb_account()
    db.update("accounts", aid, {"owner_id": 11})
    aid2 = wb_account({"uid": "u2"}, alias="另一个属主的账号")
    db.update("accounts", aid2, {"owner_id": 22})
    route_http(monkeypatch, Replay({REFRESH: [(401, {"code": 401}, {"WWW-Authenticate": REVOKED_HEADER})]}))
    with db.owner_scope(None):                    # 调度线程里的巡视就是全局作用域：看得见所有属主的账号
        creds.refresh_account(aid)
        # 凭据前瞻（credential_watch.run）不经过 refresh_account，在全局作用域里直接落记录：同样要跟着账号属主
        creds.record_renew_attempt(aid, False, "no_session", "401", "x", detail={"auth_failure": "revoked"})
        creds.record_renew_attempt(aid2, False, "no_session", "401", "y", detail={"auth_failure": "revoked"})
    owners = {int(r["account_id"]): int(r["owner_id"]) for r in db.all(
        "SELECT account_id, owner_id FROM action_records WHERE account_id IN (?, ?) ORDER BY id", (aid, aid2))}
    assert owners == {aid: 11, aid2: 22}          # 每个账号一行（同日原地更新），归属各自的属主


def test_credential_panel_shows_the_real_revocation_reason(monkeypatch):
    """凭据面板（credential watch 只读检查）不再只说「已被标记为登录失效」：写清是服务端吊销、原文是什么。"""
    from app.services import credential_watch
    aid = wb_account()
    route_http(monkeypatch, Replay({STATUS: [(401, {"code": 401}, {"WWW-Authenticate": REVOKED_HEADER})]}))
    cs.run_checkin(aid)
    item = credential_watch.inspect_credentials(account_id=aid)["items"][0]
    assert item["state"] == "expired" and item["failure_kind"] == "revoked"
    assert "被服务端吊销" in item["reason"] and "Session has been revoked, please login again" in item["reason"]
    assert item["auth_failure"]["refresh_attempted"] is False
    # 换了新凭据（重新登录）之后，旧的失败原因不再显示
    row = db.one("SELECT * FROM accounts WHERE id = ?", (aid,))
    db.update("accounts", aid, {**creds.credential_fields(json.dumps({"accessToken": _jwt(int(NOW) + 86400),
                                                                        "refreshToken": "r9", "uid": "u1",
                                                                        "session_owner": "aiControl"}))})
    item = credential_watch.inspect_credentials(account_id=aid)["items"][0]
    assert item["auth_failure"] is None and "被服务端吊销" not in item["reason"]


# ------------------------------------------------------------------ 第 1 项：凭据来源可插拔

def test_readonly_sources_are_banned_from_refresh_at_the_type_level():
    """external / import 在类型层面就没有 refresh / write_back：不是靠 if 判断，是类上没有这个方法、调用即抛。"""
    from app.services import session_source as ss
    assert set(ss.KINDS) == {ss.LOCAL, ss.EXTERNAL, ss.IMPORT}
    for cls in (ss.ExternalSource, ss.ImportSource):
        assert issubclass(cls, ss.ReadOnlySource)
        assert not hasattr(cls, "refresh") and not hasattr(cls, "write_back")
        assert cls.can_refresh is False and cls.can_write_back is False
        with pytest.raises(ss.ReadOnlySourceError):
            cls().refresh(1)
        with pytest.raises(ss.ReadOnlySourceError):
            cls().write_back({}, {})
    assert hasattr(ss.LocalSource, "refresh") and hasattr(ss.LocalSource, "write_back")
    assert ss.LocalSource.can_refresh is True and ss.LocalSource.can_write_back is True


def test_source_kind_follows_existing_markers():
    """不改表结构：类型从凭据里已有的标记推断；显式写过的 session_source 优先。"""
    from app.services import session_source as ss
    assert ss.source_kind({"session_owner": "aiControl", "refreshToken": "r"}, "workbuddy") == "local"
    assert ss.source_kind({"session_owner": "external", "authFile": "C:/x/workbuddy-desktop.info"}, "workbuddy") == "external"
    assert ss.source_kind({"externalSession": {"tool": "wb2api"}}, "trae") == "external"
    # WorkBuddy 白名单只认 aiControl 自己登录的会话：粘贴进来的快照只读 → import
    assert ss.source_kind({"session_owner": "external", "accessToken": "a"}, "workbuddy") == "import"
    assert ss.source_kind({}, "workbuddy") == "import"
    # 其它平台粘贴来的凭据一直由 aiControl 续期（F16）：默认就是 local
    assert ss.source_kind({"session_owner": "external", "refresh_token": "r"}, "trae") == "local"
    assert ss.source_kind({"token": "t", "refresh_token": "r"}) == "local"
    assert ss.source_kind(None) == "local"
    assert ss.source_kind({"session_source": "import", "session_owner": "aiControl"}, "trae") == "import"
    assert ss.source_kind({"session_source": "bogus", "session_owner": "aiControl"}, "trae") == "local"


def test_source_is_stamped_when_a_credential_is_stored():
    """本项目登录拿到的一定是 local；带外部指针的是 external；其余留给平台策略在读取时判定。"""
    from app.services import session_source as ss

    def stored(fields):
        return json.loads(security.decrypt(fields["credential_ref"]))
    own = creds.credential_fields(json.dumps({"accessToken": "a", "refreshToken": "r"}), default_owner=creds.OWNER_AICONTROL)
    assert stored(own)["session_source"] == "local"
    pointer = creds.credential_fields(json.dumps({"accessToken": "a", "authFile": "C:/x.info"}), default_owner=creds.OWNER_EXTERNAL)
    assert stored(pointer)["session_source"] == "external"
    pasted = creds.credential_fields(json.dumps({"accessToken": "a", "refreshToken": "r"}), default_owner=creds.OWNER_EXTERNAL)
    assert "session_source" not in stored(pasted)                       # 不臆断：读取时按平台策略判
    merged = creds.credential_fields(json.dumps({"accessToken": "b", "session_source": "external"}))
    assert stored(merged)["session_source"] == "external"               # 续期合并：保持原值
    assert creds.credential_fields("") == {"credential_ref": ""}


def test_refresh_on_a_readonly_source_never_reaches_the_adapter(monkeypatch):
    """只读来源下 refresh 不出现在调用栈里：LocalSource.refresh 被调到就直接判失败。"""
    from app.services import session_source as ss

    def boom(self, account_id):
        raise AssertionError("只读来源的账号走到了 LocalSource.refresh")
    monkeypatch.setattr(ss.LocalSource, "refresh", boom)
    replay = route_http(monkeypatch, Replay({REFRESH: [(200, {"accessToken": "x", "refreshToken": "y"})]}))
    cases = [({"session_owner": "external", "authFile": "C:/x/workbuddy-desktop.info"}, "external", "refresh_managed_by_client"),
             ({"session_owner": "external", "externalSession": {"tool": "wb2api"}}, "external", "renewal_not_ours"),
             ({"session_owner": "external"}, "import", "renewal_not_ours"),
             ({"session_owner": ""}, "import", "renewal_not_ours"),
             ({"session_source": "import"}, "import", "renewal_not_ours")]
    for cred, kind, code in cases:
        aid = wb_account(cred)
        a = db.one("SELECT * FROM accounts WHERE id = ?", (aid,))
        assert ss.for_account(a).kind == kind and ss.for_account(a).can_refresh is False
        out = creds.refresh_account(aid)
        assert out["ok"] is False and out["code"] == code, (kind, out)
    assert REFRESH_PATH not in replay.seen


def test_local_source_still_refreshes_through_the_same_entry(monkeypatch):
    from app.services import session_source as ss
    aid = wb_account()
    replay = route_http(monkeypatch, Replay({REFRESH: [(200, {"accessToken": "new-access", "refreshToken": "new-refresh",
                                                               "expiresIn": 3600, "domain": "codebuddy.cn"})]}))
    a = db.one("SELECT * FROM accounts WHERE id = ?", (aid,))
    assert type(ss.for_account(a)) is ss.LocalSource
    assert creds.refresh_account(aid)["ok"] is True and REFRESH_PATH in replay.seen


def test_credential_watch_item_reports_the_source():
    """凭据面板的条目带上来源类型（kind + 中文标签）。"""
    from app.services import credential_watch
    local = wb_account()
    imported = wb_account({"session_owner": "external", "uid": "u2"}, alias="导入的快照")
    external = wb_account({"session_owner": "external", "authFile": "C:/x.info", "uid": "u3"}, alias="外部会话")
    items = {i["account_id"]: i for i in credential_watch.inspect_credentials()["items"]}
    assert (items[local]["session_source"], items[imported]["session_source"], items[external]["session_source"]) == ("local", "import", "external")
    assert items[local]["session_source_label"] == "本项目登录"
    assert items[imported]["session_source_label"] == "导入快照（只读）"
    assert items[external]["session_source_label"] == "外部会话（只读）"
    assert [items[i]["can_refresh"] for i in (local, imported, external)] == [True, False, False]
