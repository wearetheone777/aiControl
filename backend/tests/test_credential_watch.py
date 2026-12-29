"""凭据到期前瞻（credential_watch）：三态分类、有效期解析、续期能力、显式自动续期与通知。"""
import base64
import json
import os
from datetime import datetime, timedelta, timezone

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import channel_service

NOW = datetime(2026, 12, 26, 12, 0, 0)


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def jwt(payload: dict) -> str:
    seg = base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).decode("ascii").rstrip("=")
    return f"eyJhbGciOiJub25lIn0.{seg}.c2ln"


def add(alias="甲", platform="minimax", cred=None, status="active", issued_hours_ago=2, raw_cred=None):
    fields = {"platform": platform, "alias": alias, "status": status, "created_at": db.now()}
    if raw_cred is not None or cred is not None:
        raw = raw_cred if raw_cred is not None else json.dumps(cred, ensure_ascii=False)
        fields["credential_ref"] = security.encrypt(raw)
    if issued_hours_ago is not None:
        fields["credential_issued_at"] = (NOW - timedelta(hours=issued_hours_ago)).isoformat()
    return db.insert("accounts", fields)


def by_id(report):
    return {item["account_id"]: item for item in report["items"]}


def test_minimax_expires_at_ms_is_read_and_remaining_hours_computed():
    """MiniMax 的 expiresAtMs（毫秒）必须读到；还剩 9.4h、阈值 72h 时 access 将到期但 refresh 非 JWT 不可知。"""
    from app.services import credential_watch as cw
    aid = add("MiniMax 157", cred={"accessToken": "mmoa_xxx", "refreshToken": "mmrt_xxx",
                                   "expiresAtMs": int((NOW + timedelta(hours=9.4)).timestamp() * 1000)})
    monkey_now = NOW
    rep = cw.inspect_credentials(now=monkey_now, threshold_hours=72)
    item = by_id(rep)[aid]
    assert item["access_expires_at"] is not None
    assert item["access_expires_in_hours"] == pytest.approx(9.4, abs=0.05)
    assert item["refresh_expires_at"] is None and item["refresh_expiry_known"] is False


def test_three_states_expired_expiring_soon_and_ok_with_configurable_threshold():
    from app.services import credential_watch as cw
    # 无 refresh 的 token 已过期 -> expired
    exp_dead = add("已过期", platform="loomy", cred={"token": "opaque-token", "expiresAt": int((NOW - timedelta(hours=5)).timestamp())})
    # 无 refresh 的 token 还剩 5 小时 -> expiring_soon（阈值 12h）
    exp_soon = add("快到期", platform="loomy", cred={"token": "opaque-token", "expiresAt": int((NOW + timedelta(hours=5)).timestamp())})
    # 还剩 40 小时 -> 对 12h 阈值是 ok，对 48h 阈值是 expiring_soon
    later = add("稍后到期", platform="loomy", cred={"token": "opaque-token", "expiresAt": int((NOW + timedelta(hours=40)).timestamp())})
    # 纯 Cookie 不透明、status=active -> ok 且 expiry_known=False
    cookie_ok = add("Cookie 账号", platform="doubao", cred={"cookie": "sessionid=opaque-value"})
    # 库里 status=expired -> expired
    marked = add("库标失效", platform="qoder", cred={"token": "dt-abc", "refresh_token": "rt-abc"}, status="expired")

    rep = cw.inspect_credentials(now=NOW, threshold_hours=12)
    states = {aid: by_id(rep)[aid]["state"] for aid in (exp_dead, exp_soon, later, cookie_ok, marked)}
    assert states[exp_dead] == "expired"
    assert states[exp_soon] == "expiring_soon"
    assert states[later] == "ok"
    assert states[cookie_ok] == "ok" and by_id(rep)[cookie_ok]["expiry_known"] is False
    assert states[marked] == "expired"
    assert rep["summary"]["expired"] == 2 and rep["summary"]["expiring_soon"] == 1 and rep["summary"]["ok"] == 2

    rep48 = cw.inspect_credentials(now=NOW, threshold_hours=48)
    assert by_id(rep48)[later]["state"] == "expiring_soon"


def test_expired_token_with_recent_no_session_is_detected_even_if_expiry_field_missing():
    from app.services import credential_watch as cw
    aid = add("Qoder 国际版", platform="qoder", cred={"token": "dt-6abc", "refresh_token": "rt-opaque"}, status="active", issued_hours_ago=96)
    db.insert("checkin_records", {"account_id": aid, "checkin_date": "2026-12-26", "result": "no_session",
                                  "code": "401", "gained_points": 0, "points_before": 0, "points_after": 0,
                                  "streak_days": 0, "attempts": 1,
                                  "started_at": (NOW - timedelta(hours=3)).isoformat(),
                                  "finished_at": (NOW - timedelta(hours=3)).isoformat()})
    item = by_id(cw.inspect_credentials(now=NOW))[aid]
    assert item["state"] == "expired"
    assert item["last_no_session_at"] is not None and item["last_no_session_code"] == "401"


def test_renew_capability_matrix(monkeypatch):
    from app.services import credential_watch as cw
    monkeypatch.setattr(channel_service, "refresh_allowed_for", lambda a: True)
    # refresh_allowed_for 由平台/凭据本身决定时也要尊重（workbuddy 白名单单独看真实函数）
    mm = add("mm", platform="minimax", cred={"accessToken": "a", "refreshToken": "r"})
    wb_ext = add("wb ext", platform="workbuddy", cred={"accessToken": "a", "refreshToken": "r"})
    wb_own = add("wb own", platform="workbuddy", cred={"accessToken": "a", "refreshToken": "r", "session_owner": "aiControl"})
    qoder_pat = add("pat", platform="qoder", cred={"token": "pt-123", "refresh_token": "r"})
    oa_local = add("oa local", platform="officeace", cred={"cookie": "oc_sid=xyz"})
    oa_cloud = add("oa cloud", platform="officeace", cred={"ak": "a", "sk": "s", "security_token": "st", "refresh_token": "r"})
    ca_aksk = add("ca aksk", platform="codearts", cred={"ak": "a", "sk": "s"})
    ca_oauth = add("ca oauth", platform="codearts", cred={"security_token": "st", "refresh_token": "r", "expires_at": (NOW - timedelta(hours=4)).isoformat()})
    qw = add("qw", platform="qwenwork", cred={"token": jwt({"exp": int((NOW + timedelta(hours=50)).timestamp())}), "edition": "intl"})
    db_ck = add("cookie", platform="doubao", cred={"cookie": "sessionid=x"})

    monkeypatch.setattr(channel_service, "refresh_allowed_for",
                        lambda a: not (a["platform"] == "workbuddy" and a["id"] == wb_ext))
    rep = cw.inspect_credentials(now=NOW)
    items = by_id(rep)
    assert items[mm]["renewable"] is True and items[mm]["next_action"] in ("none", "renew")
    assert items[wb_ext]["renewable"] is False
    assert items[wb_own]["renewable"] is True
    assert items[qoder_pat]["renewable"] is False
    assert items[oa_local]["renewable"] is False and items[oa_local]["renew_capability"] == "unsupported"
    assert items[oa_cloud]["renewable"] is True
    assert items[ca_aksk]["renewable"] is False and items[ca_aksk]["expiry_known"] is False
    # CodeArts 临时凭据已过 access 但 refresh 还在：不算登录失效，归 expiring_soon 且 next_action=renew
    assert items[ca_oauth]["state"] == "expiring_soon" and items[ca_oauth]["next_action"] == "renew"
    assert items[qw]["renew_capability"] == "local_sync" and items[qw]["renewable"] is False
    assert items[db_ck]["renewable"] is False and items[db_ck]["renew_capability"] == "unsupported"


def test_expired_renewable_when_access_expired_but_refresh_valid_is_expiring_soon_not_dead(monkeypatch):
    from app.services import credential_watch as cw
    monkeypatch.setattr(channel_service, "refresh_allowed_for", lambda a: True)
    rt = jwt({"exp": int((NOW + timedelta(days=20)).timestamp())})
    aid = add("Trae", platform="trae", cred={"token": jwt({"exp": int((NOW - timedelta(hours=2)).timestamp())}), "refresh_token": rt})
    item = by_id(cw.inspect_credentials(now=NOW, threshold_hours=72))[aid]
    assert item["state"] == "expiring_soon"
    assert item["renewable"] is True and item["next_action"] == "renew"
    # refresh 也快到期（剩 24h < 72h 阈值）：同样 expiring_soon，next_action=renew
    aid2 = add("Trae refresh 快到期", platform="trae", cred={
        "token": jwt({"exp": int((NOW + timedelta(days=5)).timestamp())}),
        "refresh_token": jwt({"exp": int((NOW + timedelta(hours=24)).timestamp())})})
    item2 = by_id(cw.inspect_credentials(now=NOW, threshold_hours=72))[aid2]
    assert item2["state"] == "expiring_soon" and item2["next_action"] == "renew"
    # refresh 已过期 -> expired，下一步只能人工重登
    aid3 = add("refresh 已死", platform="trae", cred={
        "token": "a", "refresh_token": jwt({"exp": int((NOW - timedelta(hours=1)).timestamp())})})
    item3 = by_id(cw.inspect_credentials(now=NOW, threshold_hours=72))[aid3]
    assert item3["state"] == "expired" and item3["next_action"] == "relogin" and item3["renewable"] is True


class _FakeRenew:
    """替身 refresh_account：只统计调用次数与返回预设结果，不动真实凭据（或模拟成功写回）。"""
    def __init__(self, ok=True, result="ok", message="已续期", secret="{{SECRET_5f5kh6hp}}"):
        self.calls = []
        self.ok = ok
        self.result = result
        self.message = message + " " + secret

    def __call__(self, account_id):
        self.calls.append(account_id)
        if self.ok:
            row = db.one("SELECT credential_ref FROM accounts WHERE id = ?", (account_id,))
            cred = json.loads(security.decrypt(row["credential_ref"]))
            cred["accessToken"] = "new-access-token-value-123456"
            cred["expiresAtMs"] = int((config.now() + timedelta(hours=12)).timestamp() * 1000)
            db.update("accounts", account_id, {
                "credential_ref": security.encrypt(json.dumps(cred)),
                "credential_issued_at": config.now().isoformat(timespec="microseconds"),
            })
        return {"ok": self.ok, "result": self.result,
                "message": self.message if not self.ok else "accessToken 已续期", "code": "" if self.ok else "invalid_grant", "data": {}}


def test_default_run_is_strictly_readonly(monkeypatch):
    from app.services import credential_watch as cw
    from app.services import credential_service
    calls = []
    monkeypatch.setattr(credential_service, "refresh_account", lambda aid: calls.append(aid))
    aid = add("快到期可续", platform="trae", cred={
        "token": jwt({"exp": int((NOW + timedelta(hours=2)).timestamp())}),
        "refresh_token": jwt({"exp": int((NOW + timedelta(days=10)).timestamp())})})
    monkeypatch.setattr(channel_service, "refresh_allowed_for", lambda a: True)

    out = cw.run(threshold_hours=24, now=NOW)
    assert calls == []
    assert out["mode"] == "readonly" and out["auto_renew"] is False
    assert db.one("SELECT COUNT(*) c FROM action_records")["c"] == 0
    assert db.one("SELECT COUNT(*) c FROM notifications")["c"] == 0
    assert db.one("SELECT COUNT(*) c FROM audit_logs")["c"] == 0


def test_explicit_auto_renew_renews_once_clears_backoff_and_leaves_trace(monkeypatch, client):
    from app.services import credential_watch as cw
    from app.services import credential_service, notifier
    aid = add("MiniMax 48", platform="minimax", cred={
        "accessToken": "mmoa_old", "refreshToken": "mmrt_keep", "expiresAtMs": int((NOW - timedelta(hours=1)).timestamp() * 1000)})
    db.update("accounts", aid, {"renew_fail_count": 2, "renew_retry_at": None})
    monkeypatch.setattr(channel_service, "refresh_allowed_for", lambda a: True)
    monkeypatch.setattr(config, "now", lambda: NOW)
    fake = _FakeRenew(ok=True)
    monkeypatch.setattr(credential_service, "refresh_account", fake)

    out = cw.run(threshold_hours=24, auto_renew=True, now=NOW)
    assert fake.calls == [aid]                     # 每个账号只尝试一次
    assert out["mode"] == "auto_renew" and out["auto_renew"] is True
    assert out["summary"]["renew_attempted"] == 1 and out["summary"]["renewed"] == 1 and out["summary"]["renew_failed"] == 0
    item = by_id(out)[aid]
    assert item["renew_attempt"]["attempted"] is True and item["renew_attempt"]["ok"] is True
    # 新口径：MiniMax 续期后 access 只剩 12h ≤ 阈值 24h，归 expiring_soon 且下一步仍为 renew（不再误报 ok）
    assert item["state"] == "expiring_soon" and item["next_action"] == "renew"
    row = db.one("SELECT renew_fail_count, renew_retry_at FROM accounts WHERE id = ?", (aid,))
    assert int(row["renew_fail_count"]) == 0 and row["renew_retry_at"] is None
    recs = db.all("SELECT * FROM action_records WHERE account_id = ? AND action = 'credential_renew'", (aid,))
    assert len(recs) == 1 and recs[0]["result"] == "ok"
    # 留痕里不能带 refreshToken 明文
    assert "mmrt_keep" not in (recs[0]["detail_json"] or "")


def test_failed_renew_backs_off_and_does_not_retry_storm(monkeypatch, client):
    from app.services import credential_watch as cw
    from app.services import credential_service, notifier
    aid = add("续期失败号", platform="minimax", cred={
        "accessToken": "mmoa_old", "refreshToken": "mmrt_secret_abc", "expiresAtMs": int((NOW + timedelta(hours=-1)).timestamp() * 1000)})
    monkeypatch.setattr(channel_service, "refresh_allowed_for", lambda a: True)
    now_box = {"t": NOW}
    monkeypatch.setattr(config, "now", lambda: now_box["t"])
    fake = _FakeRenew(ok=False, result="failed", message="服务端 503 拒绝 refreshToken=mmrt_secret_abc")
    monkeypatch.setattr(credential_service, "refresh_account", fake)

    # 连续 3 次失败（每次推进到退避点）
    expected_hours = [1, 2, 4]
    for idx, hrs in enumerate(expected_hours, start=1):
        out = cw.run(threshold_hours=24, auto_renew=True, now=now_box["t"])
        assert fake.calls.count(aid) == idx          # 每次最多调一次
        row = db.one("SELECT renew_fail_count, renew_retry_at FROM accounts WHERE id = ?", (aid,))
        assert int(row["renew_fail_count"]) == idx
        retry_dt = datetime.fromisoformat(row["renew_retry_at"])
        assert (retry_dt - now_box["t"]).total_seconds() == hrs * 3600
        # 立即再跑一次：退避窗口内必须跳过、不再发请求（不重试风暴）
        again = cw.run(threshold_hours=24, auto_renew=True, now=now_box["t"])
        assert fake.calls.count(aid) == idx
        assert again["summary"]["renew_deferred"] >= 1
        assert by_id(again)[aid]["renew_attempt"]["skipped"] == "backoff"
        # 通知文本也不能泄露 refreshToken
        for n in db.all("SELECT payload FROM notifications"):
            assert "mmrt_secret_abc" not in n["payload"]
        now_box["t"] = now_box["t"] + timedelta(hours=hrs)

    # 累计多次失败调用总次数 == 轮数（无内部重试），且至少有 action_records 与 runlog/审计留痕
    assert len(fake.calls) == 3
    recs = db.all("SELECT * FROM action_records WHERE account_id = ? AND action = 'credential_renew'", (aid,))
    assert recs and all("mmrt_secret_abc" not in (r["detail_json"] or "") for r in recs)


def test_refresh_token_definitely_expired_is_not_auto_retried(monkeypatch):
    from app.services import credential_watch as cw
    from app.services import credential_service
    aid = add("refresh 死了", platform="trae", cred={
        "token": "t", "refresh_token": jwt({"exp": int((NOW - timedelta(hours=2)).timestamp())})})
    monkeypatch.setattr(channel_service, "refresh_allowed_for", lambda a: True)
    fake = _FakeRenew(ok=True)
    monkeypatch.setattr(credential_service, "refresh_account", fake)
    out = cw.run(threshold_hours=24, auto_renew=True, now=NOW)
    assert fake.calls == []                          # refresh JWT 已明确过期：直接判需重登，不白发续期请求
    assert by_id(out)[aid]["next_action"] == "relogin"


def test_notify_sends_expiring_and_expired_via_existing_notifier(monkeypatch):
    from app.services import credential_watch as cw
    from app.services import notifier
    sent = []

    def fake_emit(event, msg, *, account_id=None, dedup_key=None, always=False):
        sent.append({"event": event, "msg": msg, "account_id": account_id, "dedup_key": dedup_key})
        return {"status": "sent", "sent": True, "channels": {"feishu": {"ok": True}}, "owners": [None]}

    monkeypatch.setattr(notifier, "emit", fake_emit)
    monkeypatch.setattr(channel_service, "refresh_allowed_for", lambda a: True)
    add("过期了", platform="loomy", cred={"token": "tok_plain_987", "expiresAt": int((NOW - timedelta(hours=2)).timestamp())})
    add("快到期", platform="loomy", cred={"token": "tok_plain_123", "expiresAt": int((NOW + timedelta(hours=3)).timestamp())})
    add("正常号", platform="loomy", cred={"token": "tok_plain_555", "expiresAt": int((NOW + timedelta(hours=200)).timestamp())})

    # 默认 notify=False 不发
    out0 = cw.run(threshold_hours=24, now=NOW)
    assert sent == []

    out = cw.run(threshold_hours=24, notify=True, now=NOW)
    assert len(sent) == 2
    assert all(s["event"] == "cred_expiring" for s in sent)
    joined = json.dumps([s["msg"] for s in sent], ensure_ascii=False)
    assert "tok_plain_987" not in joined and "tok_plain_123" not in joined   # 不带明文 token
    assert "重登" in joined or "重新登录" in joined or "续期" in joined
    assert out["notify_result"] is not None and out["notify_result"]["attempted"] == 2
    assert "notification_preview" in out and out["notification_preview"]["title"]


def test_api_get_post_and_validation(client, monkeypatch):
    monkeypatch.setattr(channel_service, "refresh_allowed_for", lambda a: True)
    aid = add("API 快到期", platform="loomy", cred={"token": "t", "expiresAt": int((NOW + timedelta(hours=4)).timestamp())})

    r = client.get("/api/accounts/credential-expiry")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["mode"] == "readonly"
    ids = [i["account_id"] for i in data["items"]]
    assert aid in ids
    for item in data["items"]:
        assert item["state"] in ("expired", "expiring_soon", "ok")
        assert item["next_action"] in ("renew", "relogin", "sync_client", "none")

    # 查询参数阈值与单账号过滤
    r2 = client.get("/api/accounts/credential-expiry", params={"threshold_hours": 2, "account_id": aid})
    assert r2.status_code == 200 and r2.json()["summary"]["total"] == 1
    assert client.get("/api/accounts/credential-expiry", params={"threshold_hours": 0}).status_code == 422
    assert client.get("/api/accounts/credential-expiry", params={"threshold_hours": 99999}).status_code == 422

    # POST 默认只读；字符串 "true" 必须 422 防误开
    r3 = client.post("/api/accounts/credential-expiry", json={})
    assert r3.status_code == 200 and r3.json()["auto_renew"] is False
    assert client.post("/api/accounts/credential-expiry", json={"auto_renew": "true"}).status_code == 422
    assert client.post("/api/accounts/credential-expiry", json={"notify": 1}).status_code == 422

    # 既有 /api/accounts/{account_id} 不被新路由抢占或影响
    r4 = client.get(f"/api/accounts/{aid}")
    assert r4.status_code == 200
    assert client.get("/api/accounts/not-an-int").status_code in (404, 422)


def test_post_auto_renew_via_api_records_trace_and_never_echoes_secrets(client, monkeypatch):
    from app.services import credential_service
    access_plain = "eyJ0b2tlbiIsInN1YiI6ImFiY2QifQ.access-secret-body"
    refresh_plain = "refresh-secret-body-xyz-999"
    aid = add("MiniMax 显式续", platform="minimax", cred={
        "accessToken": access_plain, "refreshToken": refresh_plain,
        "expiresAtMs": int((config.now() - timedelta(hours=1)).timestamp() * 1000)})
    monkeypatch.setattr(channel_service, "refresh_allowed_for", lambda a: True)

    class _OkAdapter:
        platform_name = "MiniMax"
        def refresh(self):
            from app.adapters.base import AdapterResult
            return AdapterResult(result="ok", code="0", message="accessToken 已续期，新凭据已写回账号",
                                 detail={"credential_update": {"accessToken": "new-acc-1", "refreshToken": refresh_plain,
                                                               "expiresAtMs": int((config.now() + timedelta(hours=12)).timestamp() * 1000)}})
    monkeypatch.setattr(channel_service, "get_adapter", lambda *a, **k: _OkAdapter())

    # GET 纯只读且响应不含令牌明文
    before_issued = db.one("SELECT credential_issued_at FROM accounts WHERE id = ?", (aid,))["credential_issued_at"]
    r_get = client.get("/api/accounts/credential-expiry")
    assert r_get.status_code == 200
    assert access_plain not in r_get.text and refresh_plain not in r_get.text
    assert db.one("SELECT credential_issued_at FROM accounts WHERE id = ?", (aid,))["credential_issued_at"] == before_issued

    r_post = client.post("/api/accounts/credential-expiry", json={"auto_renew": True, "threshold_hours": 24})
    assert r_post.status_code == 200, r_post.text
    body = r_post.json()
    assert body["mode"] == "auto_renew"
    assert access_plain not in r_post.text and refresh_plain not in r_post.text
    row = db.one("SELECT credential_issued_at, status FROM accounts WHERE id = ?", (aid,))
    assert row["credential_issued_at"] != before_issued
    recs = db.all("SELECT detail_json FROM action_records WHERE account_id = ? AND action = 'credential_renew'", (aid,))
    assert recs and all(refresh_plain not in (r["detail_json"] or "") for r in recs)


def test_renewable_access_within_threshold_is_expiring_soon_and_next_action_renew(monkeypatch):
    """可续期账号（如 MiniMax #48）access 剩 8h、阈值 72h → 必须判 expiring_soon，且下一步仍是 renew。"""
    from app.services import credential_watch as cw
    monkeypatch.setattr(channel_service, "refresh_allowed_for", lambda a: True)
    aid = add("MiniMax 48", platform="minimax", cred={
        "accessToken": "mmoa_xxx", "refreshToken": "mmrt_xxx",
        "expiresAtMs": int((NOW + timedelta(hours=8)).timestamp() * 1000)})
    item = by_id(cw.inspect_credentials(now=NOW, threshold_hours=72))[aid]
    assert item["state"] == "expiring_soon"
    assert item["reason_code"] == "access_expiring_soon_renewable"
    assert item["next_action"] == "renew"
    assert item["renewable"] is True and item["renew_capability"] == "auto"
    assert item["access_expiring_soon"] is True
    assert item["access_expires_in_hours"] == pytest.approx(8.0, abs=0.05)
    assert item["effective_expires_at"] == item["access_expires_at"]
    assert "自动续期" in item["reason"]


def test_renewable_access_beyond_threshold_stays_ok(monkeypatch):
    """可续期账号 access 剩 100h、阈值 72h → 仍为 ok，避免把充足有效期误报成即将到期。"""
    from app.services import credential_watch as cw
    monkeypatch.setattr(channel_service, "refresh_allowed_for", lambda a: True)
    aid = add("MiniMax 充足", platform="minimax", cred={
        "accessToken": "mmoa_xxx", "refreshToken": "mmrt_xxx",
        "expiresAtMs": int((NOW + timedelta(hours=100)).timestamp() * 1000)})
    item = by_id(cw.inspect_credentials(now=NOW, threshold_hours=72))[aid]
    assert item["state"] == "ok"
    assert item["reason_code"] == "renewable_ok"
    assert item["next_action"] == "none"
    assert item["access_expiring_soon"] is False


def test_non_renewable_access_expiring_soon_still_relogin():
    """不可续期账号 access 将到期 → 仍是 expiring_soon + relogin（新口径不得回归这一类）。"""
    from app.services import credential_watch as cw
    aid = add("Loomy 快到期", platform="loomy", cred={
        "token": "opaque-token", "expiresAt": int((NOW + timedelta(hours=5)).timestamp())})
    item = by_id(cw.inspect_credentials(now=NOW, threshold_hours=72))[aid]
    assert item["state"] == "expiring_soon"
    assert item["reason_code"] == "access_expiring_soon"
    assert item["next_action"] == "relogin"
    assert item["renewable"] is False
    assert item["access_expiring_soon"] is True


def test_get_credential_expiry_never_writes_credential_renew(client, monkeypatch):
    """GET 只读：可续期账号 access 临期被改判 expiring_soon 后，GET 仍不得续期或写 credential_renew。"""
    from app.services import credential_service
    calls = []
    monkeypatch.setattr(channel_service, "refresh_allowed_for", lambda a: True)
    monkeypatch.setattr(credential_service, "refresh_account", lambda aid: calls.append(aid) or {"ok": True})
    aid = add("MiniMax GET 只读", platform="minimax", cred={
        "accessToken": "mmoa_xxx", "refreshToken": "mmrt_xxx",
        "expiresAtMs": int((config.now() + timedelta(hours=8)).timestamp() * 1000)})
    before_issued = db.one("SELECT credential_issued_at FROM accounts WHERE id = ?", (aid,))["credential_issued_at"]
    before_ref = db.one("SELECT credential_ref FROM accounts WHERE id = ?", (aid,))["credential_ref"]

    r = client.get("/api/accounts/credential-expiry", params={"threshold_hours": 72})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "readonly" and body["auto_renew"] is False
    item = by_id(body)[aid]
    assert item["state"] == "expiring_soon" and item["next_action"] == "renew"
    assert calls == []
    assert db.one("SELECT COUNT(*) c FROM action_records WHERE action = 'credential_renew'")["c"] == 0
    assert db.one("SELECT COUNT(*) c FROM audit_logs")["c"] == 0
    row = db.one("SELECT credential_issued_at, credential_ref FROM accounts WHERE id = ?", (aid,))
    assert row["credential_issued_at"] == before_issued and row["credential_ref"] == before_ref


def test_renewable_access_trigger_sets_effective_expires_at_to_access_even_when_refresh_known(monkeypatch):
    """可续期且 refresh 可读（Trae）时，access 临期触发 expiring_soon 的 effective_expires_at 应指向 access。"""
    from app.services import credential_watch as cw
    monkeypatch.setattr(channel_service, "refresh_allowed_for", lambda a: True)
    aid = add("Trae access 临期", platform="trae", cred={
        "token": jwt({"exp": int((NOW + timedelta(hours=10)).timestamp())}),
        "refresh_token": jwt({"exp": int((NOW + timedelta(days=20)).timestamp())})})
    item = by_id(cw.inspect_credentials(now=NOW, threshold_hours=72))[aid]
    assert item["state"] == "expiring_soon"
    assert item["reason_code"] == "access_expiring_soon_renewable"
    assert item["next_action"] == "renew"
    assert item["refresh_expiry_known"] is True
    assert item["effective_expires_at"] == item["access_expires_at"]
    assert item["expires_in_hours"] == pytest.approx(10.0, abs=0.05)

# ---------------------------------------------------------------- 外部会话账号的迁移建议（Bunny 任务）
# 背景：session_source=external 的凭据是客户端 auth.json 的只读快照，客户端一切号就作废（2026-12-27 21:59 #38
# 真实事故：客户端切到 157 号后，150 号的签到与到期同步全挂）。所以巡检不能只报「临期 / 失效 / 续期失败」——
# 那三类是「已经坏了」，这批账号是「随时会坏、且只能靠迁移根治」。
#
# 验收口径（本批）：① external 产出一条**独立**原因（code 不与临期 / 失效 / 续期失败混用），local 一条都不产；
# ② 同账号同 code 当日只一条（第二次巡检被去重，第二天才再发）；③ 迁移成 local 后这条原因自动消失；
# ④ 日报 / 周报的凭据块各写出「数量 + 迁移入口」，英文侧零 CJK（见 test_daily_rollup / test_credential_weekly）；
# ⑤ 反向验证：把 code 混回「临期」（EXTERNAL_REASON_CODE = "expiring_soon"）→ ① 必红。
#: 外部会话凭据的形状：带客户端 auth 文件指针（session_source 推断为 external，只读）
EXTERNAL_CRED = {"accessToken": "t-ext", "authFile": "C:/client/auth.json"}
#: 本项目自己的会话（迁移成功后账号里存的就是这个形状）
LOCAL_CRED = {"accessToken": "t-loc", "session_owner": "aiControl", "session_source": "local",
              "expiresAt": int((NOW + timedelta(hours=200)).timestamp())}


def test_external_session_gets_its_own_reason_and_local_gets_none():
    """① external 账号产出一条独立、可解释的原因 + 下一步；local 账号一条都不产。"""
    from app.services import credential_watch as cw

    ext = add("外部会话", platform="workbuddy", cred=EXTERNAL_CRED)
    loc = add("本项目", platform="workbuddy", cred=LOCAL_CRED)
    report = cw.inspect_credentials(now=NOW)
    items = by_id(report)

    adv = items[ext]["external_advisory"]
    assert adv is not None, items[ext]
    assert adv["code"] == cw.EXTERNAL_REASON_CODE == "external_session_expiring"
    # 与现有原因分得开：不是临期 / 失效 / 续期失败 / 无会话里的任何一类，也不是这个账号自己的状态码
    assert adv["code"] not in ("expiring_soon", "expired", "renew_failed", "no_session")
    assert adv["code"] != items[ext]["reason_code"]
    # 可解释：说清「客户端只读快照、切号即失效」；下一步指向面板的迁移入口
    assert "只读" in adv["reason_text"] and "客户端" in adv["reason_text"]
    assert "迁移到本项目登录" in adv["next_step_text"]
    assert adv["migrate_available"] is True
    assert adv["params"]["alias"] == "外部会话"
    assert adv["dedup_key"] == f"cred_external_session|{ext}|2026-12-26"

    assert items[loc]["external_advisory"] is None
    assert report["summary"]["external_session"] == 1
    # 日报 / 周报取的是同一份清单，不另算一套
    listed = cw.external_sessions(report=report)
    assert listed["count"] == 1 and listed["accounts"][0]["account_id"] == ext
    assert listed["code"] == cw.EXTERNAL_REASON_CODE


def test_external_session_advice_is_one_per_account_per_day(monkeypatch):
    """② 当日重复巡检只一条：同账号同 code 当日一条，第二天才会再发。"""
    from app.services import credential_watch as cw

    monkeypatch.setattr(channel_service, "refresh_allowed_for", lambda a: True)
    aid = add("外部会话", platform="workbuddy", cred=EXTERNAL_CRED)

    first = cw.run(notify=True, now=NOW)
    second = cw.run(notify=True, now=NOW + timedelta(hours=3))          # 同一天再巡检一轮
    assert first["notify_result"]["external_session"]["attempted"] == 1
    assert second["notify_result"]["external_session"]["attempted"] == 1
    assert second["notify_result"]["external_session"]["deduped"] == 1  # 第二次被认领，不再发

    rows = db.all("SELECT dedup_key FROM notifications WHERE event = ?", (cw.EXTERNAL_ALERT_EVENT,))
    assert len(rows) == 1, rows
    assert rows[0]["dedup_key"] == f"cred_external_session|{aid}|2026-12-26"

    # 第二天：同账号同 code 才会再发一条（按日去重，不是永久静默）
    cw.run(notify=True, now=NOW + timedelta(days=1))
    rows = db.all("SELECT dedup_key FROM notifications WHERE event = ?", (cw.EXTERNAL_ALERT_EVENT,))
    assert len(rows) == 2, rows
    assert {row["dedup_key"] for row in rows} == {f"cred_external_session|{aid}|2026-12-26",
                                                  f"cred_external_session|{aid}|2026-12-27"}


def test_external_reason_disappears_after_migration_to_local(monkeypatch):
    """③ 迁移成功（session_source 变 local）后这条原因自动消失，也不再发迁移建议。"""
    from app.services import credential_watch as cw

    monkeypatch.setattr(channel_service, "refresh_allowed_for", lambda a: True)
    aid = add("外部会话", platform="workbuddy", cred=EXTERNAL_CRED)
    assert by_id(cw.inspect_credentials(now=NOW))[aid]["external_advisory"]["code"] == cw.EXTERNAL_REASON_CODE

    # 迁移成功：库里换成「本项目自己的会话」（去掉客户端 authFile 指针、标明 session_owner=aiControl）
    db.update("accounts", aid,
              {"credential_ref": security.encrypt(json.dumps(LOCAL_CRED, ensure_ascii=False))})
    report = cw.inspect_credentials(now=NOW)
    assert by_id(report)[aid]["external_advisory"] is None
    assert report["summary"]["external_session"] == 0
    assert cw.external_sessions(report=report)["count"] == 0

    out = cw.run(notify=True, now=NOW)
    assert out["notify_result"]["external_session"]["attempted"] == 0


def test_external_session_advice_exists_even_when_account_is_healthy():
    """这不是「坏了才报」：账号此刻状态正常（state=ok 且能正常签到）也照样给迁移建议。"""
    from app.services import credential_watch as cw

    monkeypatch_aid = add("休眠外部号", platform="workbuddy",
                          cred={**EXTERNAL_CRED, "expiresAtMs": int((NOW + timedelta(days=30)).timestamp() * 1000)})
    item = by_id(cw.inspect_credentials(now=NOW))[monkeypatch_aid]
    assert item["external_advisory"] is not None
    assert item["external_advisory"]["code"] == cw.EXTERNAL_REASON_CODE

