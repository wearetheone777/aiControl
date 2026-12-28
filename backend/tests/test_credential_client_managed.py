"""凭据口径：客户端托管的 authFile 指针账号归 client_managed，只读同步、绝不代刷。"""
import json
import os
from datetime import datetime, timedelta

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata"))
os.environ["AICTRL_SEED"] = "0"

import pytest

from app import db, security
from app.adapters.base import AdapterResult
from app.db import init_db, reset_data
from app.services import channel_service, credential_service, credential_watch as cw

NOW = datetime(2026, 12, 26, 12, 0, 0)


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def add(alias="甲", platform="minimax", cred=None, status="active", issued_hours_ago=2):
    fields = {"platform": platform, "alias": alias, "status": status, "created_at": db.now()}
    if cred is not None:
        fields["credential_ref"] = security.encrypt(json.dumps(cred, ensure_ascii=False))
    if issued_hours_ago is not None:
        fields["credential_issued_at"] = (NOW - timedelta(hours=issued_hours_ago)).isoformat()
    return db.insert("accounts", fields)


def by_id(report):
    return {item["account_id"]: item for item in report["items"]}


# MiniMax Code 客户端 auth.json 的指针快照：库内令牌只是客户端文件的一份拷贝，续期归客户端
CLIENT_POINTER = {
    "accessToken": "mmoa_pointer_snapshot",
    "refreshToken": "mmrt_pointer_snapshot",
    "expiresAtMs": int((NOW + timedelta(hours=8)).timestamp() * 1000),
    "edition": "cn",
    "authFile": r"C:\Users\someone\.minimax\auth.json",
    "session_owner": "external",
}

PLAIN_LIBRARY = {
    "accessToken": "mmoa_own_library",
    "refreshToken": "mmrt_own_library",
    "expiresAtMs": int((NOW + timedelta(hours=8)).timestamp() * 1000),
    "edition": "cn",
}


def test_refresh_allowed_for_treats_authfile_pointer_as_client_owned():
    """归属守卫本身要认得 authFile：非 WorkBuddy 平台以前漏了这一条。"""
    aid = add("MiniMax 38", cred=CLIENT_POINTER)
    row = db.one("SELECT * FROM accounts WHERE id = ?", (aid,))
    assert channel_service.refresh_allowed_for(row) is False
    plain = add("MiniMax 48", cred=PLAIN_LIBRARY)
    assert channel_service.refresh_allowed_for(db.one("SELECT * FROM accounts WHERE id = ?", (plain,))) is True


def test_authfile_pointer_is_client_managed_with_sync_step():
    """读不到客户端文件时：能力归 client_managed，状态退化为「上次同步值 + 不确定」。"""
    aid = add("MiniMax 38", cred=CLIENT_POINTER)          # authFile 指向不存在的路径
    item = by_id(cw.inspect_credentials(now=NOW, threshold_hours=72))[aid]
    assert item["renew_capability"] == "client_managed"
    assert item["renew_owner"] == "client"
    assert item["renewable"] is False
    assert item["client_snapshot_used"] is False and item["client_snapshot_at"] is None
    assert item["action_label"] == item["next_step"]
    assert "只读同步" in item["action_label"]
    assert "用库内 refreshToken" not in item["action_label"]
    assert "不支持自动续期" not in item["reason"]
    assert "读不到客户端 auth 文件" in item["reason"] and "可能滞后" in item["reason"]
    # 库内快照还剩 8 小时：读不到文件时不能据此断言到期，只能当「上次同步值」
    assert item["state"] == "ok"
    assert item["next_action"] == "none"
    assert item["renew_block_reason"]


def test_nested_authfile_in_auth_layer_is_also_client_managed():
    cred = {"auth": {"accessToken": "mmoa_nested", "refreshToken": "mmrt_nested",
                     "authFile": r"C:\Users\someone\.minimax\auth.json"},
            "expiresAtMs": int((NOW + timedelta(hours=8)).timestamp() * 1000)}
    aid = add("MiniMax 嵌套", cred=cred)
    item = by_id(cw.inspect_credentials(now=NOW, threshold_hours=72))[aid]
    assert item["renew_capability"] == "client_managed" and item["renewable"] is False


def test_auto_renew_skips_client_managed_without_calling_refresh(monkeypatch):
    aid = add("MiniMax 38", cred=CLIENT_POINTER)
    calls = []

    def fake(account_id):
        calls.append(account_id)
        return {"ok": True, "result": "ok", "code": "0", "message": "替身：不该被调用"}

    monkeypatch.setattr(credential_service, "refresh_account", fake)
    report = cw.run(now=NOW, threshold_hours=72, auto_renew=True)
    assert report["mode"] == "auto_renew"
    assert calls == []
    assert by_id(report)[aid]["renew_attempt"] is None
    assert db.all("SELECT id FROM action_records WHERE account_id = ?", (aid,)) == []


def test_manual_refresh_refuses_client_pointer_without_building_adapter(monkeypatch):
    aid = add("MiniMax 38", cred=CLIENT_POINTER)
    before = db.one("SELECT credential_ref FROM accounts WHERE id = ?", (aid,))["credential_ref"]

    def boom(*args, **kwargs):
        raise AssertionError("托管账号不能构造适配器去续期")

    monkeypatch.setattr(credential_service, "_adapter", boom)
    monkeypatch.setattr(channel_service, "get_adapter", boom)
    out = credential_service.refresh_account(aid)
    assert out["ok"] is False and out["code"] == "refresh_managed_by_client"
    assert "客户端" in out["message"]
    assert db.one("SELECT credential_ref FROM accounts WHERE id = ?", (aid,))["credential_ref"] == before


def _write_minimax_auth(path, expires_in_hours, mtime_hours_ago=0.5):
    import os
    path.write_text(json.dumps({"records": {"acct": {
        "accessToken": "mmoa_from_client_file", "refreshToken": "mmrt_from_client_file",
        "expiresAtMs": int((NOW + timedelta(hours=expires_in_hours)).timestamp() * 1000)}}},
        ensure_ascii=False), encoding="utf-8")
    stamp = (NOW - timedelta(hours=mtime_hours_ago)).timestamp()
    os.utime(path, (stamp, stamp))


def test_client_authfile_newer_than_db_snapshot_wins(tmp_path, monkeypatch):
    """① 客户端文件已续期、库内还是旧快照：状态与剩余时间以 auth.json 为准。

    这条走的是 MiniMax 的兜底通道（从本机客户端导入），默认关着；显式开启后才读客户端文件。
    """
    monkeypatch.setenv("AICTRL_MINIMAX_LOCAL_IMPORT", "1")
    auth_file = tmp_path / "auth.json"
    _write_minimax_auth(auth_file, expires_in_hours=11.5, mtime_hours_ago=0.5)
    stale = {**CLIENT_POINTER,
             "authFile": str(auth_file),
             "expiresAtMs": int((NOW - timedelta(hours=9)).timestamp() * 1000)}
    aid = add("MiniMax 38", cred=stale, issued_hours_ago=19)
    item = by_id(cw.inspect_credentials(now=NOW, threshold_hours=72))[aid]
    assert item["state"] == "ok"                       # 不再是「已过期 9 小时」
    assert item["reason_code"] == "client_managed_ok"
    assert item["expires_in_hours"] == pytest.approx(11.5, abs=0.1)
    assert item["access_expires_in_hours"] == pytest.approx(11.5, abs=0.1)
    assert item["expiry_source"].startswith("authfile_")
    assert item["client_snapshot_used"] is True and item["client_snapshot_at"]
    assert item["renew_capability"] == "client_managed" and item["renewable"] is False
    assert item["next_action"] == "none" and "只读同步" in item["action_label"]
    assert "客户端" in item["reason"]
    # 库内凭据写入时刻仍如实给出（它就是「上次同步时间」）
    assert item["credential_issued_at"].startswith("2026-12-25T17:00")


def test_client_authfile_unreadable_degrades_with_uncertainty(tmp_path):
    """② 文件不可读：不报错，降级到库内值并标注不确定，动作仍是同步客户端。"""
    missing = tmp_path / "no-such-auth.json"
    stale = {**CLIENT_POINTER, "authFile": str(missing),
             "expiresAtMs": int((NOW - timedelta(hours=9)).timestamp() * 1000)}
    aid = add("MiniMax 38", cred=stale, issued_hours_ago=19)
    item = by_id(cw.inspect_credentials(now=NOW, threshold_hours=72))[aid]
    assert item["state"] == "expiring_soon"            # 只提示待确认，不判「已失效」
    assert item["reason_code"] == "client_snapshot_stale"
    assert "读不到客户端 auth 文件" in item["reason"] and "陈年快照" in item["reason"]
    assert item["client_snapshot_used"] is False
    assert item["expires_in_hours"] == pytest.approx(-9.0, abs=0.1)
    assert item["next_action"] == "sync_from_client" and "只读同步" in item["action_label"]


def test_client_managed_without_authfile_keeps_generic_caliber():
    """只有 externalSession、没有本机 auth 文件的外部会话：不套用「读客户端文件」口径。"""
    aid = add("wb 外部", platform="workbuddy", cred={
        "accessToken": "a", "refreshToken": "r", "session_owner": "external",
        "externalSession": {"source": "wb2api"},
        "expiresAtMs": int((NOW + timedelta(hours=8)).timestamp() * 1000)})
    item = by_id(cw.inspect_credentials(now=NOW, threshold_hours=72))[aid]
    assert item["renew_capability"] == "client_managed" and item["renew_owner"] == "client"
    assert item["next_action"] == "none"
    assert "外部工具" in item["action_label"]
    assert "auth 文件" not in item["reason"]


def test_credential_status_and_expiry_risk_ignore_client_snapshot():
    """账号详情页的 renewable / 凭证风险提醒也不能按库内快照报「可自动续期 / 快过期」。"""
    aid = add("MiniMax 38", cred=CLIENT_POINTER)
    row = db.one("SELECT * FROM accounts WHERE id = ?", (aid,))
    assert credential_service.credential_status(row)["renewable"] is False
    assert credential_service.expiry_risk(row) is None
    plain = add("MiniMax 48", cred=PLAIN_LIBRARY)
    plain_row = db.one("SELECT * FROM accounts WHERE id = ?", (plain,))
    assert credential_service.credential_status(plain_row)["renewable"] is True


def test_plain_library_credential_stays_auto_and_renewable(monkeypatch):
    """普通可续期账号（如 #48）口径与文案不变。"""
    aid = add("MiniMax 48", cred=PLAIN_LIBRARY)
    item = by_id(cw.inspect_credentials(now=NOW, threshold_hours=72))[aid]
    assert item["renew_capability"] == "auto" and item["renew_owner"] == "aiControl"
    assert item["renewable"] is True
    assert item["state"] == "expiring_soon" and item["reason_code"] == "access_expiring_soon_renewable"
    assert item["client_snapshot_used"] is False
    assert item["next_action"] == "renew"
    assert "用库内 refreshToken" in item["action_label"]

    calls = []

    def fake(account_id):
        calls.append(account_id)
        db.update("accounts", account_id, {"credential_issued_at": db.now()})
        return {"ok": True, "result": "ok", "code": "0", "message": "替身续期成功"}

    monkeypatch.setattr(credential_service, "refresh_account", fake)
    report = cw.run(now=NOW, threshold_hours=72, auto_renew=True)
    assert calls == [aid]
    assert by_id(report)[aid]["renew_attempt"]["attempted"] is True


def test_manual_refresh_for_plain_account_still_reaches_adapter(monkeypatch):
    """人工续期路径对普通账号不变：照旧走到适配器 refresh。"""
    aid = add("MiniMax 48", cred=PLAIN_LIBRARY)
    called = []

    class _Adapter:
        def refresh(self):
            called.append(aid)
            return AdapterResult(result="ok", message="accessToken 已续期")

    monkeypatch.setattr(credential_service, "_adapter", lambda a: _Adapter())
    out = credential_service.refresh_account(aid)
    assert called == [aid] and out["ok"] is True


# ------------------------------------------------------------------ R2 回归：过期快照要说明「客户端自何时起未再续期」
def test_qwenwork_client_snapshot_expired_says_when_client_stopped_renewing(tmp_path):
    """#39 千问办公的判定口径：库内是官方客户端 auth-v2.dat 的快照，令牌已过期、客户端文件自那之前没再更新。

    缺陷形状（2026-12-29 定位）：这种账号的文案只说「打开客户端续期」——用户不在那台电脑边时等于无解；
    也没有任何地方说清客户端到底从什么时候起就没再续期。判定要用 auth 文件 mtime 与凭据到期时间对比，
    并把两条走得通的路都写出来：①打开官方客户端保持登录后续期同步；②从已登录的浏览器重新导入。
    """
    auth_file = tmp_path / "auth-v2.dat"
    auth_file.write_bytes(b"v10" + b"\x00" * 48)          # 加密容器本身读不出令牌，这里只想验 mtime 口径
    stopped_at = NOW - timedelta(hours=30)                 # 客户端最后一次写 auth 文件
    expires_at = NOW - timedelta(hours=20)                 # 库内快照上的令牌到期时刻
    stamp = stopped_at.timestamp()
    os.utime(auth_file, (stamp, stamp))
    aid = add("千问 150", platform="qwenwork", issued_hours_ago=40, cred={
        "token": "qwen-client-token-snapshot", "edition": "cn",
        "expiresAt": int(expires_at.timestamp()), "authFile": str(auth_file)})

    item = by_id(cw.inspect_credentials(now=NOW, threshold_hours=72))[aid]

    assert item["renew_capability"] == "local_sync" and item["renew_owner"] == "client"
    assert item["state"] == "expired"                      # 令牌确实过期了，不能报正常
    assert item["client_snapshot_at"].startswith("2026-12-25T06:00")   # 客户端文件最后修改时刻如实给出
    reason = item["reason"]
    # ① 说清「客户端自 X 起未再续期」（拿 mtime 与到期时间对比，而不是只说「已过期」）
    assert "客户端自" in reason and "未再续期" in reason and "2026-12-25T06:00" in reason
    assert "2026-12-25T16:00" in reason                    # 凭据到期时刻也在文案里，两个时间能对上
    # ② 两条恢复路径都在：打开客户端续期 / 从浏览器重新导入
    assert "打开官方千问办公客户端" in reason and "保持登录" in reason
    assert "浏览器" in reason and "从浏览器导入登录态" in reason
    # 动作名同样不能只剩「打开客户端」一条路
    assert "打开官方千问办公客户端" in item["action_label"]
    assert "浏览器" in item["action_label"] and "重新导入" in item["action_label"]
