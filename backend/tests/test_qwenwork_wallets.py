"""千问办公（QwenWork）分池 / 到期 / 积分包：wallets 接口 + points_detail + 续期口径。

接口形状来自本机实测（2026-12-29 只读核对，见 docs 里的采集记录）：
  GET /api/v1/adapter/user/wallets  →  data.{monthly_credits,daily_credits,longterm_credits}.total_balance
                                     + data.active_wallets.{total,page_size,page_number,wallets:[{balance,valid_to}]}
全部回放，不打真实接口。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

from helpers import Fake  # noqa: E402

from app.adapters import local  # noqa: E402
from app.adapters.factory import get_adapter  # noqa: E402

CTX = ("GET", "/api/v1/adapter/user/account-context")
WALLETS = ("GET", "/api/v1/adapter/user/wallets")
CRED = {"token": "qw-old-token", "edition": "cn"}


def ctx(quota=None, user=None, plan=None):
    data = {"user": user if user is not None else {"id": "u-9", "name": "张三",
                                                   "email": "z@example.com", "is_biz": False},
            "plan": plan if plan is not None else {"name": "个人免费版"},
            "quota": quota if quota is not None else {"total": None, "used": None,
                                                      "remaining": 689.6708, "exceeded": False}}
    return {"code": "ok", "data": data}


def wl(balance, valid_to):
    return {"balance": balance, "valid_to": valid_to}


def wallets(rows, total=None, page_size=20, page_number=1, monthly=689.6708, daily=0, longterm=0):
    return {"code": "ok", "data": {
        "monthly_credits": {"total_balance": monthly},
        "daily_credits": {"total_balance": daily},
        "longterm_credits": {"total_balance": longterm},
        "expiring_soon": {"count": 0, "total_balance": 0, "wallets": []},
        "active_wallets": {"total": len(rows) if total is None else total,
                           "page_size": page_size, "page_number": page_number,
                           "wallets": rows}}}


def qw(fake, **cred):
    return get_adapter("qwenwork", credential=json.dumps({**CRED, **cred}), transport=fake)


# ---------------------------------------------------------------- ① 到期时间取「最早到期且有余额」那笔
def test_balance_expiry_uses_earliest_lapsing_wallet_with_balance():
    rows = [wl(30, "2027-01-22T01:14:37.603+08:00"),
            wl(94.3085, "2027-01-20T21:26:24.835+08:00"),
            wl(9.6708, "2027-01-19T01:32:40.685+08:00"),
            wl(0, "2026-12-01T00:00:00+08:00")]      # 余额 0 的批次不算到期分
    fake = Fake({CTX: [(200, ctx())], WALLETS: [(200, wallets(rows))]})
    res = qw(fake).balance()
    assert res.result == "ok" and res.points_after == 690
    detail = res.detail
    assert detail["expire_at"] == "2027-01-19"          # 最早有余额那笔，不是第一笔
    assert detail["expiring_points"] == 10               # 9.6708 → 10
    assert "无到期字段" not in detail["expiry_note"]
    assert "valid_to" in detail["expiry_note"] or "分池" in detail["expiry_note"]
    assert [(e["expire_at"], e["points"]) for e in detail["expiries"]] == [
        ("2027-01-19", 10), ("2027-01-20", 94), ("2027-01-22", 30)]
    assert detail["wallets_complete"] is True and detail["wallets_total"] == 4
    pkg = next(p for p in detail["packages"] if p["expire_at"] == "2027-01-19")
    assert pkg["left"] == 9.67 and pkg["status"] == "active" and pkg["package_type"]


def test_balance_maps_three_wallet_pools():
    rows = [wl(100, "2027-02-01T00:00:00+08:00")]
    fake = Fake({CTX: [(200, ctx())],
                 WALLETS: [(200, wallets(rows, monthly=100, daily=0, longterm=42.5))]})
    detail = qw(fake).balance().detail
    pools = {p["key"]: p["balance"] for p in detail["wallet_pools"]}
    assert pools == {"monthly": 100.0, "daily": 0.0, "longterm": 42.5}
    assert {p["key"]: p["name"] for p in detail["wallet_pools"]}["longterm"] == "长期积分"
    # 0 是平台明确给的数（保留），缺字段才是未知（None，不填 0）
    fake = Fake({CTX: [(200, ctx())], WALLETS: [(200, {"code": "ok", "data": {
        "monthly_credits": {"total_balance": 5}, "active_wallets": {"wallets": [wl(5, "2027-03-01T00:00:00+08:00")]}}})]})
    pools = {p["key"]: p["balance"] for p in qw(fake).balance().detail["wallet_pools"]}
    assert pools == {"monthly": 5.0, "daily": None, "longterm": None}


# ---------------------------------------------------------------- ② 超过一页：翻页取全 / 翻不到就如实说不完整
def test_wallets_paginate_past_first_page():
    page1 = [wl(10, f"2027-02-{day:02d}T00:00:00+08:00") for day in range(1, 21)]
    page2 = [wl(7, "2027-01-15T00:00:00+08:00"), wl(3, "2027-01-16T00:00:00+08:00")]
    fake = Fake({CTX: [(200, ctx())],
                 WALLETS: [(200, wallets(page1, total=22, page_number=1)),
                           (200, wallets(page2, total=22, page_number=2))]})
    detail = qw(fake).balance().detail
    assert any(fake.query(index).get("page_number") == "2" for index in range(len(fake.requests)))
    assert detail["wallets_complete"] is True and detail["wallets_shown"] == 22
    assert detail["expire_at"] == "2027-01-15"        # 真正最早的那笔在第 2 页
    assert detail["expiring_points"] == 7


def test_wallets_incomplete_is_declared_not_pretended():
    page1 = [wl(10, f"2027-02-{day:02d}T00:00:00+08:00") for day in range(1, 21)]
    fake = Fake({CTX: [(200, ctx())],
                 WALLETS: [(200, wallets(page1, total=22, page_number=1))]})   # 服务端忽略 page_number
    detail = qw(fake).balance().detail
    assert detail["wallets_complete"] is False
    assert detail["wallets_shown"] == 20 and detail["wallets_total"] == 22
    assert "只读到前 20/22" in detail["expiry_note"]
    assert detail["expire_at"] == "2027-02-01"
    # 不完整时不能报 expiries 列表：列表形状=整组同步，会删掉没读到的那些到期日
    assert not isinstance(detail.get("expiries"), list) or detail["expiries"] == []
    assert detail["expire_points"] == 10        # 单条形状只动这一天，不替平台清别的日期


def test_wallets_failure_keeps_balance_and_says_expiry_unknown():
    fake = Fake({CTX: [(200, ctx())], WALLETS: [(500, "boom")]})
    res = qw(fake).balance()
    assert res.result == "ok" and res.points_after == 690
    assert res.detail["expire_at"] == "" and "expiries" not in res.detail
    assert "到期时间未知" in res.detail["expiry_note"]


def test_cookie_mode_does_not_call_gateway_wallets():
    # 只预设网页端 account-context：要是真去调网关 wallets，Fake 会直接抛「未预设的请求」判红
    fake = Fake({("GET", "/user/v2/account-context"): [(200, ctx())]})
    adapter = get_adapter("qwenwork", credential=json.dumps({"cookie": "sid=q1", "edition": "cn"}),
                          transport=fake)
    detail = adapter.balance().detail
    assert "分池" in detail["expiry_note"] and detail["expire_at"] == ""
    assert len(fake.requests) == 1


# ---------------------------------------------------------------- ③ points_detail 形状与既有平台一致
def test_points_detail_shape_matches_existing_platforms():
    rows = [wl(30, "2027-01-22T01:14:37.603+08:00"),
            wl(9.6708, "2027-01-19T01:32:40.685+08:00")]
    fake = Fake({CTX: [(200, ctx())], WALLETS: [(200, wallets(rows, monthly=39.6708, longterm=0))]})
    out = qw(fake).points_detail(days=7, limit=5)
    for key in ("ok", "supported", "days", "limit", "fetched_at", "balance", "packages",
                "packages_supported", "active_package_count", "expiries", "records_supported",
                "usage", "charge", "balance_basis", "expiry_note"):
        assert key in out, key
    assert out["ok"] is True and out["days"] == 7 and out["limit"] == 5
    assert out["balance"]["points"] == 690 and out["balance"]["points_exact"] == 689.67
    # 平台没给 total / used：未知就是 None，不填 0
    assert out["balance"]["total"] is None and out["balance"]["used"] is None
    assert out["packages_supported"] is True and out["active_package_count"] == 2
    pkg = out["packages"][0]
    for key in ("total", "left", "used", "expire_at", "start_at", "package_type", "source",
                "product", "unit", "status"):
        assert key in pkg, key
    assert pkg["expire_at"] and pkg["source"] and pkg["unit"]
    assert out["expiries"][0] == {"expire_at": "2027-01-19", "points": 10, "label": "积分批次到期"}
    # 平台没有账号级逐笔流水：如实 unsupported，不拿本地流水冒充
    assert out["records_supported"] is False
    assert out["usage"]["items"] == [] and out["usage"]["total_count"] == 0
    assert out["usage"]["consumed_points"] is None
    pools = {p["key"]: p["balance"] for p in out["pools"]}
    assert pools["monthly"] == 39.67 and pools["longterm"] == 0.0


def test_points_detail_without_wallets_keeps_unknown_not_zero():
    fake = Fake({CTX: [(200, ctx())], WALLETS: [(500, "boom")]})
    out = qw(fake).points_detail()
    # 读不到分池：只剩「套餐级」兜底包（余额是真的，到期日未知），到期清单为空而不是编一个日期
    assert out["ok"] is True and len(out["packages"]) == 1
    assert out["packages"][0]["expire_at"] == "" and out["expiries"] == []
    assert out["wallets"]["complete"] is False and out["expiries_complete"] is False
    assert out["balance"]["points"] == 690        # 余额仍是真的
    assert "到期时间未知" in out["expiry_note"]
    assert out["pools"] == []


# ---------------------------------------------------------------- ④ 401 绝不自己 refresh
def test_401_never_requests_device_token_refresh():
    fake = Fake({CTX: [(401, {"errorCode": "INVALID_TOKEN", "errorMessage": "token is invalid"})]})
    res = qw(fake).probe()
    assert (res.result, res.session_valid) == ("no_session", False)
    paths = " ".join(fake.paths()).lower()
    assert "devicetoken" not in paths and "refresh" not in paths
    assert fake.paths() == [CTX[1]]        # 重读不到新令牌就不重发，一次请求
    assert len(fake.requests) == 1


def test_401_with_dead_external_token_marks_expired_with_two_recovery_paths(monkeypatch):
    def nothing(*a, **k):
        return {}
    monkeypatch.setattr(local, "read_qwenwork", nothing)
    monkeypatch.setattr(local, "read_qwenwork_magpie", nothing)
    fake = Fake({CTX: [(401, {"errorCode": "INVALID_TOKEN"})]})
    res = qw(fake, authFile="C:/none/QwenWorkCN/auth.json")
    res = res.probe()
    assert res.result == "no_session" and res.session_valid is False and res.code == "401"
    assert res.detail["auth_state"] == "expired"
    assert "①" in res.message and "②" in res.message
    assert "magpie" in res.message.lower()
    assert "refresh" in res.message.lower()        # 说清本工具不自己 refresh
    paths = " ".join(fake.paths()).lower()
    assert "devicetoken" not in paths and "refresh" not in paths


def test_resync_reads_magpie_entry_and_retries_once(monkeypatch):
    monkeypatch.setattr(local, "read_qwenwork", lambda *a, **k: {})
    monkeypatch.setattr(local, "read_qwenwork_magpie", lambda key=None, **k: {
        "token": "qw-magpie-new", "uid": "u-9", "email": "z@example.com",
        "magpie_key": "qwenwork", "source": "magpie:qwenwork"})
    fake = Fake({CTX: [(401, {"errorCode": "INVALID_TOKEN"}), (200, ctx())]})
    res = qw(fake, authFile="C:/none/QwenWorkCN/auth.json", magpie_key="qwenwork").probe()
    assert res.result == "ok"
    assert fake.paths() == [CTX[1], CTX[1]]
    assert fake.headers(1)["authorization"] == "Bearer qw-magpie-new"
    upd = res.detail["credential_update"]
    assert upd["token"] == "qw-magpie-new" and upd["magpie_key"] == "qwenwork"


def test_resync_ignores_magpie_entry_of_another_account(monkeypatch):
    """magpie 里那条是别的账号：绝不能把账号串了。"""
    monkeypatch.setattr(local, "read_qwenwork_magpie", lambda key=None, **k: {
        "token": "qw-other-account", "uid": "u-OTHER", "magpie_key": "qwenwork#2cfaba"})
    fake = Fake({CTX: [(401, {"errorCode": "INVALID_TOKEN"})]})
    res = qw(fake, uid="u-9").probe()
    assert res.result == "no_session" and len(fake.requests) == 1
    assert "credential_update" not in res.detail
