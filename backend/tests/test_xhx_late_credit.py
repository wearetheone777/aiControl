"""商汤豌豆荚「点了客户端领取、但平台稍后才到账」的记录口径（2026-12-26 #41 缺陷）。

背景：HTTP 发放返回 granted=false 且今日仍可领取 → 改经官方桌面客户端点「领取积分」。
客户端确实发了 300，但平台把 daily_point_claim.status 反映过来比回读窗口慢，当次被判
claim_timeout；当天下一次重跑平台已经是 claimed，旧实现按 already 落库、gained=0，
还把 points_before 抬到到账之后的余额——记录显示「已签、+0」。

这一组用例锁的就是「迟到到账要体现到账量」与「补记幂等」。全部走本地回放，不联网。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from helpers import Fake

from app import config, db, security
from app.adapters.factory import get_adapter
from app.db import init_db, reset_data
from app.services import channel_service, checkin_service as cs, xhx_desktop

XHX_SET = ("GET", "/api/web/office/v3/setting_info")
XHX_GRANT = ("POST", "/api/web/desktop/v1/login/points/grant")
XHX_BAL = ("GET", "/api/web/points/v1/balance")
XHX_USER = ("GET", "/api/web/auth/v1/user_info")
XHX_BILLS = ("GET", "/api/web/points/v2/bills")
COOKIE = {"cookie": "raccoon_token=x"}
# 登录态探活与账单（到期条目）在签到主流程里必发，和本组用例的结论无关，统一给最小可用响应
COMMON = {XHX_USER: [(200, {"code": 0, "data": {"id": "u-41", "name": "商汤"}})],
          XHX_BILLS: [(200, {"code": 0, "data": {"items": []}})]}


def _setting(status="claimable", enabled=True, points=300):
    return (200, {"code": 0, "data": {"daily_point_claim": {"enabled": enabled, "status": status,
                                                              "points": points}}})


def _balance(points=11002):
    return (200, {"code": 0, "data": {"available_points": points, "daily_points": 300, "monthly_points": 0,
                                           "reward_points": points - 300, "topup_points": 0}})


def route_all(monkeypatch, fake):
    factory = lambda platform, credential, dry_run: get_adapter(platform, credential, dry_run, transport=fake)  # noqa: E731
    monkeypatch.setattr(channel_service, "get_adapter", factory)


def add(alias="xiaohuanxiong-号"):
    return db.insert("accounts", {
        "platform": "xiaohuanxiong", "alias": alias, "status": "active",
        "credential_ref": security.encrypt(json.dumps(COOKIE)), "created_at": db.now()})


def ledger():
    return [(r["change"], r["reason"], r["balance_after"]) for r in db.all("SELECT * FROM point_ledgers ORDER BY id")]


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    init_db()
    reset_data()
    # 测试不能真的去拉起商汤豌豆荚桌面客户端；需要客户端结果的用例自己覆盖 claim_daily_points
    monkeypatch.setattr(xhx_desktop, "available", lambda: False)
    yield
    reset_data()


# ------------------------------------------------------------------ 成因修复

def test_already_after_client_claim_timeout_records_the_gain(monkeypatch):
    """第一轮客户端点了领取但回读超时；第二轮平台已经是 claimed 且余额 +300 → 记录必须体现这 300。"""
    fake = Fake({**COMMON, XHX_SET: [_setting("claimable")],
                 XHX_GRANT: [(200, {"code": 0, "data": {"granted": False, "popup": None}})],
                 XHX_BAL: [_balance(11002)]})
    route_all(monkeypatch, fake)
    monkeypatch.setattr(xhx_desktop, "claim_daily_points", lambda adapter, info=None, **kw: {
        "ok": False, "code": "claim_timeout", "points": 0,
        "message": "已点客户端「领取积分」，90 秒内回读仍未到账"})
    aid = add()

    first = cs.run_checkin(aid)
    assert (first["result"], first["code"]) == ("failed", "claim_timeout")
    rec = db.one("SELECT * FROM checkin_records WHERE account_id = ? AND checkin_date = ?",
                 (aid, config.today().isoformat()))
    ledger_anchor = db.loads(rec["detail_json"], {})
    assert ledger_anchor["desktop_claim"]["baseline_points"] == 11002
    assert ledger_anchor["desktop_claim"]["confirmed"] is False

    # 平台稍后才把这次发放反映出来：状态 claimed、余额 11302（+300）
    route_all(monkeypatch, Fake({**COMMON, XHX_SET: [_setting("claimed")], XHX_BAL: [_balance(11302)]}))
    second = cs.run_checkin(aid)

    assert (second["result"], second["gained_points"], second["points_before"], second["points_after"],
            second["channel"]) == ("ok", 300, 11002, 11302, "cdp")
    rec = db.one("SELECT * FROM checkin_records WHERE account_id = ? AND checkin_date = ?",
                 (aid, config.today().isoformat()))
    assert (rec["result"], rec["gained_points"], rec["points_before"], rec["points_after"], rec["channel"]) == \
        ("ok", 300, 11002, 11302, "cdp")
    detail = db.loads(rec["detail_json"], {})
    assert detail["desktop_late_credit"]["baseline_points"] == 11002
    assert detail["desktop_late_credit"]["gained"] == 300
    assert detail["source"] == "platform_client"
    # 到账记成 signin（不是余额校准），流水链末端等于平台余额
    assert ledger() == [(300, "signin", 11302)]


def test_already_without_claim_attempt_keeps_zero_gain(monkeypatch):
    """今天本来就在别处领过了（我们从没点过领取）：仍然 already/gained 0，不能凭空算成签到得分。"""
    route_all(monkeypatch, Fake({**COMMON, XHX_SET: [_setting("claimed")], XHX_BAL: [_balance(11302)]}))
    aid = add()
    r = cs.run_checkin(aid)
    assert (r["result"], r["gained_points"]) == ("already", 0)
    rec = db.one("SELECT * FROM checkin_records WHERE account_id = ? AND checkin_date = ?",
                 (aid, config.today().isoformat()))
    assert (rec["result"], rec["gained_points"], rec["points_before"], rec["points_after"]) == \
        ("already", 0, 11302, 11302)
    assert "desktop_late_credit" not in (db.loads(rec["detail_json"], {}) or {})
    assert ledger() == []


def test_late_credit_settlement_is_idempotent(monkeypatch):
    """补记完再跑一次：结论与流水都不变，不会叠加第二个 300。"""
    route_all(monkeypatch, Fake({**COMMON, XHX_SET: [_setting("claimable")],
                                 XHX_GRANT: [(200, {"code": 0, "data": {"granted": False, "popup": None}})],
                                 XHX_BAL: [_balance(11002)]}))
    monkeypatch.setattr(xhx_desktop, "claim_daily_points", lambda adapter, info=None, **kw: {
        "ok": False, "code": "claim_timeout", "points": 0, "message": "回读未到账"})
    aid = add()
    cs.run_checkin(aid)
    route_all(monkeypatch, Fake({**COMMON, XHX_SET: [_setting("claimed")], XHX_BAL: [_balance(11302)]}))
    cs.run_checkin(aid)
    once = ledger()

    third = cs.run_checkin(aid)
    assert (third["result"], third["gained_points"]) == ("already", 0)
    rec = db.one("SELECT * FROM checkin_records WHERE account_id = ? AND checkin_date = ?",
                 (aid, config.today().isoformat()))
    assert (rec["result"], rec["gained_points"], rec["points_after"]) == ("ok", 300, 11302)
    assert ledger() == once == [(300, "signin", 11302)]


# ------------------------------------------------------------------ 历史补记
DAY_FMT = "%Y-%m-%dT%H:%M:%S"


def _seed_already(account_id: int, day: str, *, before: int, after: int, samples=(None, None),
                  detail: dict | None = None) -> int:
    """造一条「已签 +0」的历史记录（可选：当天余额采样 + 对应的 adjust 流水）。"""
    rec_id = db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": day, "result": "already", "gained_points": 0,
        "points_before": after, "points_after": after, "streak_days": 1, "attempts": 3, "code": "",
        "channel": "http", "started_at": f"{day}T00:35:09", "finished_at": f"{day}T01:09:37",
        "detail_json": json.dumps(detail or {"status": "claimed", "points": after,
                                            "message": "今日每日积分已到账（已领取）"}, ensure_ascii=False)})
    for ts, value in zip((f"{day}T00:35:10", f"{day}T01:09:37"), samples):
        if value is None:
            continue
        db.insert("balance_samples", {"account_id": account_id, "ts": ts, "bucket": ts[:14] + "00:00",
                                       "balance": value, "source": "reported"})
    if samples[0] is not None and samples[1] is not None and samples[1] != samples[0]:
        db.insert("point_ledgers", {"account_id": account_id, "ts": f"{day}T01:09:37",
                                     "change": samples[1] - samples[0], "balance_after": samples[1],
                                     "reason": "adjust", "ref_id": f"adjust:{account_id}:{day}:{rec_id}:3",
                                     "note": "余额校准"})
    return rec_id


def test_backfill_late_credit_is_idempotent(monkeypatch):
    """#41 式历史记录：补记成 ok/300/11002→11302，且跑两次结果完全一致。"""
    aid = add()
    day = config.today().isoformat()
    _seed_already(aid, day, before=11002, after=11302, samples=(11002, 11302))

    dry = cs.backfill_late_credit(aid, day, points=300, baseline=11002)
    assert dry["status"] == "planned"
    assert db.one("SELECT result FROM checkin_records WHERE account_id = ?", (aid,))["result"] == "already"

    first = cs.backfill_late_credit(aid, day, points=300, baseline=11002, apply=True)
    assert first["status"] == "applied"
    rec = db.one("SELECT * FROM checkin_records WHERE account_id = ? AND checkin_date = ?", (aid, day))
    assert (rec["result"], rec["gained_points"], rec["points_before"], rec["points_after"], rec["channel"]) == \
        ("ok", 300, 11002, 11302, "cdp")
    detail = db.loads(rec["detail_json"], {})
    assert detail["late_credit_backfill"]["points"] == 300
    assert detail["late_credit_backfill"]["evidence"]["baseline"] == 11002
    snapshot = tuple(rec)
    ledgers = ledger()
    assert ledgers == [(300, "signin", 11302)]

    second = cs.backfill_late_credit(aid, day, points=300, baseline=11002, apply=True)
    assert second["status"] == "already_backfilled"
    assert tuple(db.one("SELECT * FROM checkin_records WHERE account_id = ? AND checkin_date = ?", (aid, day))) == snapshot
    assert ledger() == ledgers


def test_backfill_refuses_without_sample_evidence(monkeypatch):
    """没有当天余额采样能证明「11002 → 11302」就不准写：宁可留着，也不能凭猜改历史。"""
    aid = add()
    day = config.today().isoformat()
    _seed_already(aid, day, before=11302, after=11302)

    out = cs.backfill_late_credit(aid, day, points=300, baseline=11002, apply=True)
    assert out["status"] == "refused" and out["reason"] == "evidence_missing"
    rec = db.one("SELECT * FROM checkin_records WHERE account_id = ? AND checkin_date = ?", (aid, day))
    assert (rec["result"], rec["gained_points"], rec["points_before"]) == ("already", 0, 11302)
    assert ledger() == []


def test_backfill_only_touches_the_target_record(monkeypatch):
    """同一天别的账号也有一条 already：补记只动指定账号那一天，不许批量改写。"""
    target = add("目标")
    other = add("其它")
    day = config.today().isoformat()
    _seed_already(target, day, before=11002, after=11302, samples=(11002, 11302))
    _seed_already(other, day, before=15000, after=15000, samples=(15000, 15000))
    other_before = tuple(db.one("SELECT * FROM checkin_records WHERE account_id = ?", (other,)))

    assert cs.backfill_late_credit(target, day, points=300, baseline=11002, apply=True)["status"] == "applied"
    assert tuple(db.one("SELECT * FROM checkin_records WHERE account_id = ?", (other,))) == other_before
    assert all(r["account_id"] == target for r in db.all("SELECT account_id FROM point_ledgers"))
