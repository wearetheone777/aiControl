"""二、写者占用检测与降级只读（单写多读的「写」这一侧）。

同一账号还有另一个写者时（本库多 owner / 外部目录里存在不同 sid），本处降级为只读：
面板与接口标出「该账号有 N 个消费方，本处只读」，只读态下任何刷新尝试都被拒、不发任何请求。

每一项都先红后绿。独立数据目录（AICTRL_DATA_DIR=.testdata-session2）+ 临时 HOME，
不读真实 ~/.workbuddy；平台回包一律用 httpx.MockTransport 回放。
"""
import base64
import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-session2")

import httpx
import pytest
from starlette.testclient import TestClient

from app import config, db, security  # noqa: E402
from app.adapters import factory  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.main import app  # noqa: E402
from app.services import channel_service  # noqa: E402
from app.services import credential_service as creds  # noqa: E402
from app.services import credential_watch  # noqa: E402
from app.switcher import renew  # noqa: E402

UID = "b1439e8b-6940-426f-8c55-2a43dd0f9461"       # 真实长度的 uid（#67 的形状）
REFRESH = ("POST", "/v2/plugin/auth/token/refresh")
REFRESH_PATH = REFRESH[1]
NOW = time.time()


def _jwt(sid: str, jti: str, exp: int) -> str:
    def seg(part):
        return base64.urlsafe_b64encode(json.dumps(part).encode()).rstrip(b"=").decode()
    return f"{seg({'alg': 'none'})}.{seg({'sub': UID, 'sid': sid, 'jti': jti, 'exp': exp})}.sig"


def _session(sid: str, owner: str = "aiControl", **extra) -> dict:
    """一条登录会话（access / refresh 共享同一个 sid），扁平形状。"""
    base = {"accessToken": _jwt(sid, f"jti-a-{sid}", int(NOW) + 10 * 86400),
            "refreshToken": _jwt(sid, f"jti-r-{sid}", int(NOW) + 30 * 86400),
            "uid": UID, "domain": "www.workbuddy.cn", "expiresAt": int((NOW + 10 * 86400) * 1000),
            "session_owner": owner}
    base.update(extra)
    return base


def _add(cred, alias, **overrides):
    row = {"platform": "workbuddy", "alias": alias, "status": "active",
           "credential_ref": security.encrypt(json.dumps(cred)),
           "credential_issued_at": (config.now() - __import__("datetime").timedelta(days=20)).isoformat(timespec="seconds"),
           "created_at": db.now(), **overrides}
    return db.insert("accounts", row)


def _row(aid):
    return db.one("SELECT * FROM accounts WHERE id = ?", (aid,))


def _no_local_files(*_args, **_kwargs):
    raise AssertionError("不该读本机客户端文件")


@pytest.fixture(autouse=True)
def world(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SECRET_KEY_PATH", data / ".secret.key")
    security._fernet.cache_clear()
    from app.adapters import local
    monkeypatch.setattr(local, "workbuddy_auth_files", lambda: [])
    monkeypatch.setattr(local, "read_workbuddy", _no_local_files)
    # 默认没有任何外部目录：每个用例自己决定要不要给
    monkeypatch.setattr(renew, "external_auth_dirs", lambda extra=None: [])
    init_db()
    reset_data()
    yield
    reset_data()
    security._fernet.cache_clear()


class Replay:
    """没登记的路径一律 500；记下每次请求的路径，用来断言「一个请求都没发」。"""

    def __init__(self, routes=None):
        self.routes = dict(routes or {})
        self.seen = []

    def __call__(self, request):
        self.seen.append(request.url.path)
        return httpx.Response(500, json={"code": 500, "msg": "未登记的回放路径"})


def route_http(monkeypatch, replay):
    def get_adapter(platform, credential=None, dry_run=False, **_):
        return factory.get_adapter(platform, credential=credential, transport=replay, dry_run=dry_run)
    monkeypatch.setattr(channel_service, "get_adapter", get_adapter)
    return replay


def external_file(folder, sid: str, uid: str = UID, name: str | None = None) -> None:
    """wb2api 的 auths/workbuddy-<uid>.json 形状。"""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (name or f"workbuddy-{uid}.json")
    path.write_text(json.dumps({"account": {"uid": uid}, "auth": {
        "accessToken": _jwt(sid, f"jti-x-{sid}", int(NOW) + 10 * 86400),
        "refreshToken": _jwt(sid, f"jti-xr-{sid}", int(NOW) + 30 * 86400),
        "domain": "www.workbuddy.cn"}}), encoding="utf-8")


# ------------------------------------------------------------------ 检测本身
def test_second_local_row_for_the_same_account_is_another_writer():
    """本库里有两条账号行是同一个平台账号（各自都会续期）：互为另一个写者。"""
    from app.services import session_writers
    mine = _add(_session("sess-a"), "甲")
    _add(_session("sess-b"), "乙")
    info = session_writers.detect(_row(mine))
    assert info["conflict"] is True
    assert info["consumers"] == 2
    assert [(h["kind"], h["writer"]) for h in info["holders"]] == [("db", True)]
    assert "本库" in info["reason"] and "乙" in info["reason"]


def test_single_account_has_no_conflict_and_can_still_refresh():
    from app.services import session_writers
    aid = _add(_session("sess-a"), "只有我")
    info = session_writers.detect(_row(aid))
    assert (info["conflict"], info["consumers"], info["holders"]) == (False, 1, [])
    assert channel_service.refresh_allowed_for(_row(aid)) is True


def test_read_only_rows_of_the_same_account_are_consumers_but_not_writers():
    """同一账号的另一行是只读来源（外部指针）：算消费方，但不是写者，不触发降级。"""
    from app.services import session_writers
    aid = _add(_session("sess-a"), "本库自己")
    _add(_session("sess-b", "external", authFile="C:/tmp/workbuddy-desktop.info"), "外部指针")
    info = session_writers.detect(_row(aid))
    assert info["conflict"] is False and info["consumers"] == 2
    assert channel_service.refresh_allowed_for(_row(aid)) is True


def test_another_row_under_a_different_owner_is_detected_across_owners(monkeypatch):
    """多用户：同一个平台账号被另一个属主也加了一行。跨 owner 也要认出来。"""
    from app.services import session_writers
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    reset_data()
    with db.owner_scope(11):
        aid = _add(_session("sess-a"), "我的")
    with db.owner_scope(22):
        _add(_session("sess-b"), "别人的")
    with db.owner_scope(11):                    # 在「我的」作用域里看：自己的行可见，别人的行靠跨 owner 扫描
        info = session_writers.detect(_row(aid))
    assert info["conflict"] is True and info["consumers"] == 2
    assert info["holders"][0]["kind"] == "db" and info["holders"][0]["owner_id"] == 22


def test_external_dir_with_a_different_sid_is_another_writer(tmp_path, monkeypatch):
    """wb2api 的 auths/ 里有同 uid 的另一条会话（sid 不同）：它是另一个写者。"""
    from app.services import session_writers
    aid = _add(_session("sess-a"), "本库")
    folder = tmp_path / "wb2api-auths"
    external_file(folder, "sess-ext")
    monkeypatch.setattr(renew, "external_auth_dirs", lambda extra=None: [folder])
    info = session_writers.detect(_row(aid))
    assert info["conflict"] is True and info["consumers"] == 2
    assert (info["holders"][0]["kind"], info["holders"][0]["same_session"]) == ("external_dir", False)
    assert f"workbuddy-{UID}.json" in info["reason"]


def test_external_dir_with_the_same_sid_is_a_shared_session(tmp_path, monkeypatch):
    """外部目录里是同一条会话（sid 相同）：两边共用一条一次性 refreshToken，同样是冲突。"""
    from app.services import session_writers
    aid = _add(_session("sess-a"), "本库")
    folder = tmp_path / "wb2api-auths"
    external_file(folder, "sess-a")
    monkeypatch.setattr(renew, "external_auth_dirs", lambda extra=None: [folder])
    info = session_writers.detect(_row(aid))
    assert info["conflict"] is True and info["holders"][0]["same_session"] is True


def test_external_file_for_another_account_is_not_a_holder(tmp_path, monkeypatch):
    from app.services import session_writers
    aid = _add(_session("sess-a"), "本库")
    folder = tmp_path / "wb2api-auths"
    external_file(folder, "sess-ext", uid="9ef49608-1111-426f-8c55-000000000001")
    monkeypatch.setattr(renew, "external_auth_dirs", lambda extra=None: [folder])
    info = session_writers.detect(_row(aid))
    assert (info["conflict"], info["consumers"]) == (False, 1)


def test_bound_client_snapshot_sharing_the_session_counts_as_a_consumer(monkeypatch):
    """账号库凭据与已绑定的客户端快照是同一份会话：客户端也是一个消费方。"""
    from app.services import session_writers
    from app.switcher import sync
    aid = _add(_session("sess-a"), "本库")
    monkeypatch.setattr(sync, "account_shares_client_session", lambda account: True)
    monkeypatch.setattr(sync, "account_is_client_managed", lambda account: False)
    info = session_writers.detect(_row(aid))
    assert info["consumers"] == 2 and info["conflict"] is True      # 客户端会续它自己那份
    assert info["holders"][0]["kind"] == "snapshot"


def test_writer_report_never_carries_credential_material():
    from app.services import session_writers
    session = _session("sess-a")
    mine = _add(session, "甲")
    _add(_session("sess-b"), "乙")
    report = json.dumps(session_writers.detect(_row(mine)), ensure_ascii=False)
    assert session["accessToken"] not in report and session["refreshToken"] not in report
    assert "jti-r-sess-b" not in report and "jti-a-sess-b" not in report   # 令牌里的 jti 也不外露


# ------------------------------------------------------------------ 降级只读：任何刷新都被拒
def test_refresh_on_a_contested_account_is_refused_before_any_request(monkeypatch):
    aid = _add(_session("sess-a"), "甲")
    _add(_session("sess-b"), "乙")
    replay = route_http(monkeypatch, Replay())

    out = creds.refresh_account(aid)

    assert out["ok"] is False and out["code"] == "read_only_conflict"
    assert "该账号有 2 个消费方，本处只读" in out["message"], out["message"]
    assert replay.seen == []                                    # 一个请求都没发
    row = _row(aid)
    assert row["status"] == "active" and not row["renew_retry_at"]   # 不是失败、不进重试队列


def test_adapters_built_for_a_contested_account_cannot_auto_refresh(monkeypatch):
    aid = _add(_session("sess-a"), "甲")
    other = _add(_session("sess-b"), "乙")
    route_http(monkeypatch, Replay())
    a = _row(aid)
    assert channel_service.build(a, dry_run=True).allow_refresh is False
    assert channel_service.http_adapter(a, dry_run=True).allow_refresh is False
    # 另一个写者不在了（账号行进了回收站）：没有冲突时照旧可以
    db.execute("UPDATE accounts SET status = 'deleted' WHERE id = ?", (other,))
    assert channel_service.build(_row(aid), dry_run=True).allow_refresh is True


def test_patrol_and_watch_never_pick_a_contested_account(monkeypatch):
    aid = _add(_session("sess-a"), "甲")
    _add(_session("sess-b"), "乙")
    calls = []
    monkeypatch.setattr(creds, "refresh_account", lambda account_id: calls.append(account_id))
    assert [c for c in creds.renew_candidates(0, window_days=0) if c["id"] == aid] == []
    out = creds.patrol(0)
    assert out["checked"] == 0 and calls == []
    item = credential_watch.inspect_credentials(account_id=aid)["items"][0]
    assert credential_watch._should_attempt(item) is False


# ------------------------------------------------------------------ 面板 / 接口：「该账号有 N 个消费方，本处只读」
def test_credential_panel_marks_the_account_read_only_with_consumer_count():
    aid = _add(_session("sess-a"), "甲")
    _add(_session("sess-b"), "乙")
    item = credential_watch.inspect_credentials(account_id=aid)["items"][0]
    assert item["read_only"] is True
    assert item["consumer_count"] == 2
    assert item["renew_capability"] == "read_only"
    assert "该账号有 2 个消费方，本处只读" in item["renew_block_reason"]
    assert item["renewable"] is False and item["renew_owner"] == "none"
    assert item["can_refresh"] is False
    assert item["holders"][0]["kind"] == "db"


def test_credential_panel_leaves_an_uncontested_account_alone():
    aid = _add(_session("sess-a"), "只有我")
    item = credential_watch.inspect_credentials(account_id=aid)["items"][0]
    assert item["read_only"] is False and item["consumer_count"] == 1
    assert item["renew_capability"] == "auto" and item["holders"] == []


def test_api_credential_expiry_exposes_read_only_fields():
    aid = _add(_session("sess-a"), "甲")
    _add(_session("sess-b"), "乙")
    with TestClient(app) as client:
        item = client.get(f"/api/accounts/credential-expiry?account_id={aid}").json()["items"][0]
    assert (item["read_only"], item["consumer_count"], item["renew_capability"]) == (True, 2, "read_only")
    assert "本处只读" in item["renew_block_reason"]
    assert "refreshToken" not in json.dumps(item) and "accessToken" not in json.dumps(item)
