"""MiniMax Code 适配器测试：签名与接口形状来自 borncode-app/dsh-minimax-checkin（MIT），用 httpx.MockTransport 回放。"""
import json
import os
import time
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

from helpers import Fake  # noqa: E402

from app.adapters import local, minimax  # noqa: E402
from app.adapters.factory import get_adapter  # noqa: E402

STATUS_PATH = "/minimax-cloud/api/v1/signin/status"
CLAIM_PATH = "/minimax-cloud/api/v1/signin/claim"
TOKEN_PATH = "/oauth2/token"
STATUS = ("GET", STATUS_PATH)
CLAIM = ("POST", CLAIM_PATH)
TOKEN = ("POST", TOKEN_PATH)

CRED = {"accessToken": "mm-access-1", "refreshToken": "mm-refresh-1",
        "expiresAtMs": 4102444800000, "edition": "cn"}


def ok(data):
    return (200, {"base_resp": {"status_code": 0, "status_msg": ""}, "data": data})


def panel(days, **extra):
    return ok({"days": days, **extra})


UNCLAIMED = [
    {"day_no": 1, "points": 20, "bonus_points": 0, "status": 3, "is_today": False},
    {"day_no": 2, "points": 20, "bonus_points": 0, "status": 2, "is_today": True},
]
CLAIMED = [
    {"day_no": 1, "points": 20, "bonus_points": 0, "status": 3, "is_today": False},
    {"day_no": 2, "points": 20, "bonus_points": 0, "status": 3, "is_today": True},
]


def mm(fake, **cred):
    return get_adapter("minimax", credential=json.dumps({**CRED, **cred}), transport=fake)


def test_signature_matches_reference_vector(monkeypatch):
    monkeypatch.setattr(minimax, "_timezone_offset", lambda: "28800")
    monkeypatch.setattr(minimax, "_os_name", lambda: "Windows")
    monkeypatch.setattr(minimax, "SIGNATURE_SALT", "SALT")
    signed, headers = minimax.signed_request(STATUS_PATH, "GET", "", "tok", time_ms=1797400000000)
    assert signed == (STATUS_PATH + "?device_platform=web&biz_id=3&app_id=3001&version_code=22201"
                      "&unix=1797400000000&timezone_offset=28800&is_desktop=1&desktop_version=3.1.14"
                      "&sys_language=en&lang=en&device_id=0&os_name=Windows&browser_name=Chrome"
                      "&user_id=0&screen_width=1920&screen_height=1080&client=desktop")
    assert headers["x-signature"] == "d34745368f7f17edca4405e2d28b2d53"
    assert headers["yy"] == "9fae06b1424cca46fb0346e21e48e46b"
    # POST 时签名把请求体拼进去
    _signed, post_headers = minimax.signed_request(CLAIM_PATH, "POST", "{}", "tok", time_ms=1797400000000)
    assert post_headers["x-signature"] != headers["x-signature"]
    assert post_headers["authorization"] == "Bearer tok" and post_headers["x-timestamp"] == "1797400000"


def test_probe_reports_today_state_and_streak():
    fake = Fake({STATUS: [panel(UNCLAIMED)]})
    res = mm(fake).probe()
    assert (res.result, res.detail["today_checked_in"], res.detail["streak"]) == ("ok", False, 1)
    assert fake.requests[0][1] == "agent.minimax.cn" and fake.requests[0][2] == STATUS_PATH
    assert "client=desktop" in fake.requests[0][5] and fake.headers()["authorization"] == "Bearer mm-access-1"


def test_probe_reports_claimed_today():
    fake = Fake({STATUS: [panel(CLAIMED)]})
    res = mm(fake).probe()
    assert (res.result, res.detail["today_checked_in"], res.detail["streak"]) == ("ok", True, 2)


def test_checkin_claims_today_reward():
    fake = Fake({STATUS: [panel(UNCLAIMED)],
                 CLAIM: [ok({"claim_id": "c1", "claim_result": 1, "day_no": 2, "points": 20})]})
    res = mm(fake).checkin()
    assert (res.result, res.gained_points, res.writes, res.streak_days) == ("ok", 20, 1, 2)
    assert fake.paths() == [STATUS_PATH, CLAIM_PATH]
    assert fake.requests[1][4] == b"{}" and fake.requests[1][3]["x-signature"]


def test_checkin_already_claimed_from_claim_result():
    fake = Fake({STATUS: [panel(UNCLAIMED)],
                 CLAIM: [ok({"claim_id": "c1", "claim_result": 2, "points": 0})]})
    res = mm(fake).checkin()
    assert res.result == "already"


def test_checkin_already_skips_write_when_panel_says_claimed():
    fake = Fake({STATUS: [panel(CLAIMED)]})
    res = mm(fake).checkin()
    assert res.result == "already" and CLAIM[1] not in fake.paths()


def test_checkin_not_claimable_day_fails_without_write():
    fake = Fake({STATUS: [panel([{"day_no": 1, "points": 0, "status": 4, "is_today": True}])]})
    res = mm(fake).checkin()
    assert (res.result, res.code) == ("failed", "not_claimable") and CLAIM[1] not in fake.paths()


def test_dry_run_never_claims():
    fake = Fake({STATUS: [panel(UNCLAIMED)]})
    res = get_adapter("minimax", credential=json.dumps(CRED), transport=fake, dry_run=True).checkin()
    assert res.result == "dry_run" and CLAIM[1] not in fake.paths()


def test_401_refreshes_token_and_retries():
    refreshed = {"access_token": "mm-access-2", "refresh_token": "mm-refresh-2", "expires_in": 43200,
                 "token_type": "Bearer", "scope": "agent.default"}
    fake = Fake({STATUS: [(401, {"error": "unauthorized"}), panel(UNCLAIMED)],
                 TOKEN: [(200, refreshed)], CLAIM: [ok({"claim_result": 1, "points": 20})]})
    res = mm(fake).checkin()
    assert res.result == "ok" and res.gained_points == 20
    assert TOKEN[1] in fake.paths()
    update = res.detail["credential_update"]
    assert (update["accessToken"], update["refreshToken"]) == ("mm-access-2", "mm-refresh-2")
    assert fake.requests[1][1] == "account.minimax.cn"
    assert b"grant_type=refresh_token" in fake.requests[1][4]
    # 续期后的请求用新令牌
    assert fake.headers(2)["authorization"] == "Bearer mm-access-2"


def test_invalid_grant_marks_session_expired():
    """续期被拒：会话失效，并且恢复路径指向重新做设备授权（不再回退读客户端文件）。"""
    fake = Fake({STATUS: [(401, {"error": "unauthorized"})],
                 TOKEN: [(400, {"error": "invalid_grant", "error_description": "refresh token no longer usable"})]})
    res = mm(fake).probe()
    assert (res.result, res.session_valid, res.code) == ("no_session", False, "reauth_required")
    assert "设备授权" in res.message


def test_token_expiring_in_hours_is_not_refreshed_every_run():
    """MiniMax accessToken 只有 12 小时；余量 30 分钟，12 小时有效期的令牌探测时不该触发续期。"""
    fake = Fake({STATUS: [panel(UNCLAIMED)]})
    fresh = {"accessToken": "mm-access-1", "refreshToken": "mm-refresh-1",
             "expiresAtMs": int((time.time() + 12 * 3600) * 1000), "edition": "cn"}
    res = mm(fake, **fresh).probe()
    assert res.result == "ok" and TOKEN[1] not in fake.paths()


def test_token_expiring_within_margin_refreshes_before_call():
    fake = Fake({TOKEN: [(200, {"access_token": "mm-access-2", "refresh_token": "mm-refresh-2", "expires_in": 43200})],
                 STATUS: [panel(UNCLAIMED)]})
    soon = {"accessToken": "mm-access-1", "refreshToken": "mm-refresh-1",
            "expiresAtMs": int((time.time() + 10 * 60) * 1000), "edition": "cn"}
    res = mm(fake, **soon).probe()
    assert res.result == "ok" and fake.paths() == [TOKEN[1], STATUS_PATH]
    assert res.detail["credential_update"]["accessToken"] == "mm-access-2"


def test_intl_edition_uses_io_endpoints():
    fake = Fake({STATUS: [panel(UNCLAIMED)]})
    res = mm(fake, edition="intl").probe()
    assert res.result == "ok" and fake.requests[0][1] == "agent.minimax.io"


def test_stale_refresh_token_is_not_written_when_client_rotated(tmp_path):
    auth = tmp_path / "auth.json"
    state = tmp_path / "auth-state.json"
    auth.write_text(json.dumps({"schemaVersion": 1, "records": {"k": {
        "accessToken": "a1", "refreshToken": "client-refreshed", "expiresAtMs": 1, "generation": 3}}}),
        encoding="utf-8")
    state.write_text(json.dumps({"schemaVersion": 2, "generation": 3}), encoding="utf-8")
    assert local.save_minimax_auth(auth, "old-refresh", "a2", "r2", 123) is False
    assert json.loads(auth.read_text(encoding="utf-8"))["records"]["k"]["accessToken"] == "a1"


def test_refresh_writes_back_to_client_auth_store(tmp_path):
    auth = tmp_path / "auth.json"
    state = tmp_path / "auth-state.json"
    auth.write_text(json.dumps({"schemaVersion": 1, "records": {"k": {
        "accessToken": "a1", "refreshToken": "r1", "expiresAtMs": 1, "generation": 3,
        "loginEpoch": "e1"}}}), encoding="utf-8")
    state.write_text(json.dumps({"schemaVersion": 2, "generation": 3}), encoding="utf-8")
    assert local.save_minimax_auth(auth, "r1", "a2", "r2", 123) is True
    rec = json.loads(auth.read_text(encoding="utf-8"))["records"]["k"]
    assert (rec["accessToken"], rec["refreshToken"], rec["expiresAtMs"], rec["generation"]) == ("a2", "r2", 123, 4)
    assert json.loads(state.read_text(encoding="utf-8"))["generation"] == 4


def test_local_import_reads_minimax_auth_file(tmp_path):
    region = tmp_path / "auth" / "prod" / "cn" / "mcode-public"
    region.mkdir(parents=True)
    (region / "auth.json").write_text(json.dumps({"schemaVersion": 1, "records": {"k": {
        "accessToken": "a1", "refreshToken": "r1", "expiresAtMs": 4102444800000}}}), encoding="utf-8")
    cred = local.read_minimax(region / "auth.json")
    assert (cred["accessToken"], cred["refreshToken"], cred["edition"]) == ("a1", "r1", "cn")
    assert cred["authFile"] == str(region / "auth.json")


def _write_auth(tmp_path, access="client-access-2", refresh="client-refresh-2", expires_ms=None):
    region = tmp_path / "auth" / "prod" / "cn" / "mcode-public"
    region.mkdir(parents=True, exist_ok=True)
    auth = region / "auth.json"
    auth.write_text(json.dumps({"schemaVersion": 1, "records": {"k": {
        "accessToken": access, "refreshToken": refresh,
        "expiresAtMs": expires_ms or int((time.time() + 12 * 3600) * 1000)}}}), encoding="utf-8")
    return auth


def test_401_uses_newer_client_token_before_refreshing(tmp_path, monkeypatch):
    """兜底通道（显式开启）下：库里快照过期（401）时读 authFile 里更新的令牌重试，不轮换 refreshToken。

    默认关着——默认走自己的设备授权，连客户端文件都不读（见 test_minimax_device.py）。
    """
    monkeypatch.setenv("AICTRL_MINIMAX_LOCAL_IMPORT", "1")
    auth = _write_auth(tmp_path)
    fake = Fake({STATUS: [(401, {"error": "unauthorized"}), panel(UNCLAIMED)]})
    res = mm(fake, authFile=str(auth)).probe()
    assert res.result == "ok"
    assert fake.paths() == [STATUS_PATH, STATUS_PATH]        # 没有打 OAuth 续期端点
    assert fake.headers(1)["authorization"] == "Bearer client-access-2"
    update = res.detail["credential_update"]
    assert (update["accessToken"], update["refreshToken"]) == ("client-access-2", "client-refresh-2")
    assert update["expiresAtMs"] > int(time.time() * 1000)


def test_token_due_syncs_from_client_before_refreshing(tmp_path, monkeypatch):
    """兜底通道开启时，快到期的预检也一样：客户端那份更新就先用它，不去自己续期。"""
    monkeypatch.setenv("AICTRL_MINIMAX_LOCAL_IMPORT", "1")
    auth = _write_auth(tmp_path)
    fake = Fake({STATUS: [panel(UNCLAIMED)]})
    soon = {"accessToken": "mm-access-1", "refreshToken": "mm-refresh-1",
            "expiresAtMs": int((time.time() + 10 * 60) * 1000), "edition": "cn"}
    res = mm(fake, authFile=str(auth), **soon).probe()
    assert res.result == "ok" and fake.paths() == [STATUS_PATH]
    assert fake.headers(0)["authorization"] == "Bearer client-access-2"
    assert res.detail["credential_update"]["accessToken"] == "client-access-2"


def test_client_auth_file_never_refreshes_shared_token(tmp_path, monkeypatch):
    """客户端 authFile 与库内是同一枚过期令牌时：不打 OAuth 续期、不改客户端文件；手填凭据才走 refresh。"""
    monkeypatch.setenv("AICTRL_MINIMAX_LOCAL_IMPORT", "1")      # 兜底通道：这里验证的是「只同步不代刷」
    auth = _write_auth(tmp_path, access="mm-access-1", refresh="mm-refresh-1")
    fake = Fake({STATUS: [(401, {"error": "unauthorized"})],
                 TOKEN: [(200, {"access_token": "mm-access-X", "refresh_token": "mm-refresh-X", "expires_in": 43200})]})
    res = mm(fake, authFile=str(auth), expiresAtMs=int((time.time() - 60) * 1000)).probe()
    assert (res.result, res.session_valid) == ("no_session", False)
    assert TOKEN[1] not in fake.paths() and fake.paths() == [STATUS_PATH]
    # 文案指向重新做设备授权，并点名旧导入通道与客户端共用一次性 refresh 的互踢风险
    assert "设备授权" in res.message and "互踢" in res.message
    rec = json.loads(auth.read_text(encoding="utf-8"))["records"]["k"]
    assert (rec["accessToken"], rec["refreshToken"]) == ("mm-access-1", "mm-refresh-1")

    fake2 = Fake({STATUS: [(401, {"error": "unauthorized"})],
                  TOKEN: [(400, {"error": "invalid_grant"})]})
    res2 = mm(fake2).probe()
    assert res2.result == "no_session" and TOKEN[1] in fake2.paths()


SUMMARY = ("POST", "/matrix/api/v1/commerce/get_membership_info")
CREDITS = ("GET", "/minimax-cloud/api/v1/credit/details")


def test_balance_reads_summary_and_credit_packages():
    """真实接口形状（2026-12-22 本机实测）：会员摘要给总余额/购买/签到赠送，明细按包给剩余与到期日。"""
    fake = Fake({
        SUMMARY: [(200, {"base_resp": {"status_code": 0, "status_msg": "success"},
                          "has_token_plan": False, "subscription_type": "none",
                          "op_credit_summary": {"total_remaining_amount": "8622.582",
                                                "purchased_remaining_amount": "0",
                                                "free_remaining_amount": "8622.582"}})],
        CREDITS: [(200, {"total_count": 3, "base_resp": {"status_code": 0}, "details": [
            {"credit_type": 2, "granted_amount": "1000.00", "remaining_amount": "1000.00",
             "consumed_amount": "0.00", "granted_at_ms": 1797812713321, "expire_at_ms": 1800374400000},
            {"credit_type": 2, "granted_amount": "400.00", "remaining_amount": "300.00",
             "consumed_amount": "100.00", "granted_at_ms": 1797697679797, "expire_at_ms": 1800288000000},
            {"credit_type": 2, "granted_amount": "400.00", "remaining_amount": "0.00",
             "consumed_amount": "400.00", "granted_at_ms": 1795971620363, "expire_at_ms": 1798560000000},
        ]})],
    })
    adapter = mm(fake)
    res = adapter.balance()
    assert (res.result, res.points_after) == ("ok", 8623)
    assert res.detail["points_exact"] == 8622.582 and res.detail["unit"] == "积分"
    assert (res.detail["purchased_remaining"], res.detail["free_remaining"]) == (0.0, 8622.582)
    assert "8622.58" in res.message and "2 个未用完的积分包" in res.message
    pkgs = res.detail["packages"]
    assert len(pkgs) == 3 and sum(1 for p in pkgs if p["left"] > 0) == 2
    by_day = {p["expire_at"]: p for p in pkgs}
    assert by_day["2027-01-19"]["package_type"] == "签到赠送" and by_day["2027-01-19"]["left"] == 300.0
    assert by_day["2027-01-20"]["status"] == "active" and by_day["2027-01-20"]["left"] == 1000.0
    assert any(p["status"] == "exhausted" and p["left"] == 0 for p in pkgs)
    assert res.detail["expiries"] == [{"expire_at": "2027-01-19", "points": 300},
                                      {"expire_at": "2027-01-20", "points": 1000}]
    # 明细请求带 page_size=100，并且和普通请求一样带签名头
    assert fake.requests[0][:3] == ("POST", "agent.minimax.cn", SUMMARY[1])
    assert fake.requests[1][:3] == ("GET", "agent.minimax.cn", CREDITS[1])
    assert fake.query(1)["page_size"] == "100" and fake.headers(1)["yy"] and fake.headers(1)["authorization"] == "Bearer mm-access-1"

    detail = adapter.points_detail(days=30, limit=10)
    assert detail["ok"] is True and detail["packages_supported"] is True and detail["active_package_count"] == 2
    assert detail["balance"]["points_exact"] == 8622.582


def test_balance_falls_back_to_package_sum_when_summary_lacks_amounts():
    fake = Fake({
        SUMMARY: [(200, {"base_resp": {"status_code": 0, "status_msg": "ok"}})],
        CREDITS: [(200, {"total_count": 2, "base_resp": {"status_code": 0}, "details": [
            {"credit_type": 1, "granted_amount": "50.00", "remaining_amount": "30.50",
             "consumed_amount": "19.50", "granted_at_ms": 1797697679797, "expire_at_ms": 1800288000000},
            {"credit_type": 2, "granted_amount": "20.00", "remaining_amount": "19.90",
             "consumed_amount": "0.10", "granted_at_ms": 1797697679797, "expire_at_ms": 0},
        ]})],
    })
    res = mm(fake).balance()
    assert res.result == "ok" and res.points_after == 50
    assert res.detail["points_exact"] == 50.4
    types = {p["package_type"]: p for p in res.detail["packages"]}
    assert types["购买"]["left"] == 30.5 and types["签到赠送"]["expire_at"] == ""
    # 没有到期日的包不进过期提醒，只留 购买 那笔
    assert res.detail["expiries"] == [{"expire_at": "2027-01-19", "points": 30}]


def test_balance_session_expired_returns_no_session():
    fake = Fake({
        SUMMARY: [(401, {"error": "unauthorized"})],
        TOKEN: [(400, {"error": "invalid_grant"})],
    })
    res = mm(fake).balance()
    assert (res.result, res.session_valid, res.code) == ("no_session", False, "reauth_required")
