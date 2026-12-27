"""七道守卫的反向回归（2026-12-28 固化）。

为什么单独成文件：``test_session_source`` / ``test_session_writers`` / ``test_refresh_process_lock`` /
``test_credential_liveness`` / ``test_provider_align_watch`` / ``test_relogin_guide`` / ``test_panel_visibility``
已经覆盖了七条守卫的**主路径**（见各文件用例名）。这里只钉那些「把守卫悄悄拆掉、现有用例仍然全绿」的缝：
同一件事实的第二份实现、判定集合里的单个取值、以及「什么才算一次成功」这类口径。

三条用例各自对应一个真实缺口（2026-12-28 盘点结论）：
- A 三段式分类只认 OAuth 码（invalid_token / invalid_grant）而不靠文案里的 revoked 字样 —— 平台原文里
  根本没有 revoked 时也必须判终态、不进重试队列。
- B 活性探针里的「倒数第二次成功鉴权」口径：只有平台认可的鉴权（签到 ok / already、动作 ok）才算，
  失败的签到记录不能把疑似吊销洗白；同时 'already' 必须照样算成功（免得把口径收得过窄）。
- C 终态禁自动 refresh 的**第三道闸有第二份实现**（http_adapter 给积分详情等只读查询用）：
  两道闸都要关着，不能只关 build() 那一道。

破坏实验（手工验证过，见提交说明）：删掉 REVOKED_MARKERS 里的两个 OAuth 码 → A 红；把 last_auth_ok
放宽成「任意签到记录」→ B 红；删掉 http_adapter 里的 _terminal_revoked → C 红。恢复后全绿。

数据目录 AICTRL_DATA_DIR=tests/.testdata-guard（只作默认值，外部已设置时尊重外部值）；临时 HOME；
平台回包用 httpx.MockTransport 回放，不打真实接口；不读真实 ~/.workbuddy。
"""
import base64
import json
import os
from datetime import datetime, timedelta

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata-guard"))
os.environ.setdefault("AICTRL_SEED", "0")

import httpx
import pytest

from app import config, db, security
from app.adapters import factory
from app.db import init_db, reset_data
from app.services import channel_service, credential_probe, credential_watch
from app.services import credential_service as creds

NOW = datetime(2026, 12, 28, 7, 30)
DAY = timedelta(days=1)
REFRESH = ("POST", "/v2/plugin/auth/token/refresh")
REFRESH_PATH = REFRESH[1]
UID = "wb-user-guard1111"
UID2 = "wb-user-guard2222"


def _jwt(exp: datetime, **claims) -> str:
    def seg(part):
        return base64.urlsafe_b64encode(json.dumps(part).encode()).rstrip(b"=").decode()
    return f"{seg({'alg': 'none'})}.{seg({'exp': int(exp.timestamp()), **claims})}.sig"


def _no_local_files(*_args, **_kwargs):
    raise AssertionError("不该读本机客户端文件")


@pytest.fixture(autouse=True)
def world(tmp_path, monkeypatch):
    """每个用例一套临时数据目录 + 临时 HOME；不读真实的客户端文件与账号库。"""
    home = tmp_path / "home"
    home.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SECRET_KEY_PATH", data / ".secret.key")
    monkeypatch.setattr(config, "now", lambda: NOW)
    monkeypatch.setattr(config, "today", lambda: NOW.date())
    security._fernet.cache_clear()
    from app.adapters import local
    monkeypatch.setattr(local, "workbuddy_auth_files", lambda: [])
    monkeypatch.setattr(local, "read_workbuddy", _no_local_files)
    init_db()
    reset_data()
    yield
    reset_data()
    security._fernet.cache_clear()


def _account(alias="如约而至", uid=UID, sid="sess-a", issued=NOW - 5 * DAY) -> int:
    """本项目自己登录的 WorkBuddy 会话：令牌远未到期（2027 年才到期）。"""
    cred = {"accessToken": _jwt(NOW + 25 * DAY, sub=uid, sid=sid, jti=f"jti-a-{sid}"),
            "refreshToken": _jwt(NOW + 27 * DAY, sub=uid, sid=sid, jti=f"jti-r-{sid}"),
            "uid": uid, "domain": "www.codebuddy.cn",
            "expiresAt": int((NOW + 25 * DAY).timestamp() * 1000), "session_owner": "aiControl"}
    return db.insert("accounts", {"platform": "workbuddy", "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(json.dumps(cred)),
                                  "credential_issued_at": issued.isoformat(timespec="seconds"),
                                  "created_at": issued.isoformat(timespec="seconds")})


def _row(aid):
    return db.one("SELECT * FROM accounts WHERE id = ?", (int(aid),))


def _item(aid):
    return credential_watch.inspect_credentials(account_id=int(aid), now=NOW)["items"][0]


def _checkin(aid, result, at: datetime) -> None:
    db.insert("checkin_records", {"account_id": int(aid), "checkin_date": at.date().isoformat(),
                                  "result": result, "gained_points": 0,
                                  "started_at": at.isoformat(timespec="seconds"),
                                  "finished_at": at.isoformat(timespec="seconds"), "detail_json": "{}"})


class Replay:
    """按 (方法, 路径) 回放；记下每次请求的路径，用来断言「只发了一次」。"""

    def __init__(self, routes=None):
        self.routes = dict(routes or {})
        self.seen = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request.url.path)
        steps = self.routes.get((request.method, request.url.path))
        if not steps:
            return httpx.Response(500, json={"code": 500, "msg": "未登记的回放路径"})
        status, body = steps[0][0], steps[0][1]
        headers = steps[0][2] if len(steps[0]) > 2 else {}
        return httpx.Response(status, json=body, headers=headers)


def _route(monkeypatch, routes) -> Replay:
    replay = Replay(routes)

    def get_adapter(platform, credential=None, dry_run=False, **_):
        return factory.get_adapter(platform, credential=credential, transport=replay, dry_run=dry_run)

    monkeypatch.setattr(channel_service, "get_adapter", get_adapter)
    return replay


# ------------------------------------------------------------------ A. 三段式分类只认码也能判终态
#: 平台只给 OAuth 码，说明文字里一个 revoked 都没有（WorkBuddy 的 401 有 WWW-Authenticate，有的网关放响应体）
OAUTH_ONLY_ERRORS = [
    ("invalid_token", 401,
     {"error": "invalid_token", "error_description": "the token is no longer valid"},
     {"WWW-Authenticate": 'Bearer realm="copilot", error="invalid_token", '
                          'error_description="the token is no longer valid"'}),
    ("invalid_grant", 401,
     {"error": "invalid_grant", "error_description": "refresh token grant is no longer valid"}, {}),
]


@pytest.mark.parametrize(("code", "status", "body", "headers"), OAUTH_ONLY_ERRORS,
                         ids=[case[0] for case in OAUTH_ONLY_ERRORS])
def test_oauth_error_codes_alone_are_terminal_and_never_enter_the_retry_queue(monkeypatch, code, status, body, headers):
    """#33 / #67 的形状：平台拒绝续期，原文里只有 invalid_token / invalid_grant，没有 revoked 字样。
    只看文案的人会把它当成临时失败、排进退避队列再试一次——而被拒绝的会话越试越糟。
    这条用例钉的是「码本身就是终态证据」，与文案无关。"""
    aid = _account()
    replay = _route(monkeypatch, {REFRESH: [(status, body, headers)]})

    out = creds.refresh_account(aid)

    assert out["ok"] is False
    evidence = creds.auth_failure_evidence(_row(aid))
    assert evidence is not None, (code, out)                 # 原证要落库，面板才有真话
    assert evidence["kind"] == "revoked", (code, evidence)
    assert "revoked" not in evidence["reason"].lower(), evidence["reason"]   # 原文里确实没有 revoked
    assert creds.classify_failure(out, account_id=aid) == "revoked"
    row = _row(aid)
    assert (row["status"], int(row["renew_fail_count"] or 0), row["renew_retry_at"]) == ("expired", 0, None)
    item = _item(aid)
    assert item["terminal"] is True and item["retryable"] is False
    assert credential_watch._should_attempt(item) is False   # 巡视不挑它
    assert replay.seen == [REFRESH_PATH]                     # 试过一次就停，没有第二次


# ------------------------------------------------------------------ B. 「一次成功鉴权」的口径
def test_a_failed_checkin_does_not_reset_the_liveness_clock():
    """令牌 2027 年才到期、凭据 8 天前写入；6 天前成功签过一次，昨天那次签到失败了。
    失败的签到说明平台**没认**这枚令牌，不能让「疑似已被吊销」的判定被洗白。"""
    aid = _account(issued=NOW - 8 * DAY)
    _checkin(aid, "ok", NOW - 6 * DAY)
    _checkin(aid, "failed", NOW - DAY)

    item = _item(aid)

    assert item["reason_code"] == "liveness_stale"
    assert item["days_since_auth_ok"] == 6
    assert "6 天没有一次成功鉴权" in item["reason"]
    # 台账（probe）与面板走同一套口径，不能各算各的
    assert credential_probe.assess(_row(aid), now=NOW)["days_since_auth_ok"] == 6
    assert credential_probe.last_auth_ok_at(aid).startswith((NOW - 6 * DAY).strftime("%Y-%m-%dT"))


def test_an_already_checked_in_record_still_counts_as_a_successful_auth():
    """「今天已经签过」也是平台认了这枚令牌：口径不能为了防上面那条而收窄成「只认 ok」。"""
    aid = _account("今天已签")
    _checkin(aid, "already", NOW - DAY)

    item = _item(aid)

    assert item["reason_code"] != "liveness_stale"
    assert item["days_since_auth_ok"] == 1


# ------------------------------------------------------------------ C. 终态禁 refresh 的两道闸
def test_terminal_revoked_shuts_the_adapter_gate_on_both_construction_paths():
    """已被吊销（终态）的账号，适配器内部也不能拿旧 refreshToken 自动换新。

    造适配器有两条路：build()（签到 / 测试连接用）与 http_adapter()（积分详情等只读查询用），
    闸门逻辑各写了一份。只关其中一道，另一条路上适配器仍会自己续——所以两条都得断言。
    """
    aid = _account()
    creds.record_renew_attempt(aid, False, "failed", "auth_revoked", "Session has been revoked, please login again",
                               detail={"auth_failure": "revoked"}, now_dt=NOW)
    row = _row(aid)
    assert creds.terminal_revoked(row) is True

    assert channel_service.build(row, dry_run=True).allow_refresh is False
    assert channel_service.http_adapter(row, dry_run=True).allow_refresh is False

    # 对照：同一条 inert 账号没有终态证据时两道闸都开着，免得把上面两条改成「永远 False」也算通过
    fresh = _account("没被吊销", uid=UID2, sid="sess-b")
    plain = _row(fresh)
    assert creds.terminal_revoked(plain) is False
    assert channel_service.build(plain, dry_run=True).allow_refresh is True
    assert channel_service.http_adapter(plain, dry_run=True).allow_refresh is True


# ------------------------------------------------------------------ D. 没送达 ≠ 被吊销
def test_a_refresh_that_never_reached_the_platform_is_transient_not_terminal(monkeypatch):
    """续期请求压根没发出去（连接被重置 / 超时）：令牌没毛病，只是这一下没通。

    判成终态就等于「一次网络抖动把账号判死」——之后不再自动续期、只能人工重登。三段式分类里
    transient 这一支必须真的把网络错误挡在终态之外，而不是靠文案里有没有可疑词。
    """
    aid = _account()

    def boom(request):
        raise httpx.ConnectError("connection reset by peer", request=request)

    def get_adapter(platform, credential=None, dry_run=False, **_):
        return factory.get_adapter(platform, credential=credential,
                                   transport=httpx.MockTransport(boom), dry_run=dry_run)

    monkeypatch.setattr(channel_service, "get_adapter", get_adapter)

    out = creds.refresh_account(aid)

    assert out["ok"] is False and out["code"] == "network", out
    assert creds.classify_failure(out, account_id=aid) == "transient"
    assert creds.terminal_revoked(_row(aid)) is False
    evidence = creds.auth_failure_evidence(_row(aid))
    assert evidence is None or evidence["kind"] == "transient", evidence
    assert _row(aid)["status"] == "active"                    # 没被判死
    item = _item(aid)
    assert item["terminal"] is False and item["retryable"] is True
