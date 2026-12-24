"""F129 积分到期面板：概览口径（今天 / 24 小时 / 3 / 7 / 30 天 / 已过期未标记）与逐笔清单字段。

时间固定成 2026-12-13 09:00；到期日按「当天 23:59:59 结束」估算剩余秒数，界面同样如实写明。
演示账号（mock 凭据）与回收站账号不计，口径与积分中心 / 分平台汇总一致。
"""
import json
import os
from datetime import datetime, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


@pytest.fixture()
def clock(monkeypatch):
    now = {"t": datetime(2026, 12, 13, 9, 0)}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    monkeypatch.setattr(config, "today", lambda: now["t"].date())
    return now


def day(offset):
    """offset 为正是过去第几天，为负是将来第几天（与 test_credits_platform 同一口径）。"""
    return (config.today() - timedelta(days=offset)).isoformat()


def add(platform="trae", alias="甲", status="active", cred=None, **extra):
    fields = {"platform": platform, "alias": alias, "status": status, "created_at": db.now(),
              "credential_ref": security.encrypt(json.dumps(cred or {"token": f"t-{alias}"})), **extra}
    return db.insert("accounts", fields)


def expiry(account_id, points, offset, source="reported", flags="{}", status="pending"):
    return db.insert("point_expiries", {"account_id": account_id, "points": points, "expire_at": day(offset),
                                        "notified_flags": flags, "status": status, "source": source})


def test_board_buckets_levels_and_item_fields(client, clock):
    a = add("trae", "主号", channel="http", group_name="工作", tags=json.dumps(["vip"], ensure_ascii=False))
    b = add("workbuddy", "备用")
    expiry(a, 50, 1)                                     # 昨天到期：已过期未标记
    expiry(a, 30, 0, flags='{"critical": true}', status="notified")
    expiry(a, 20, -2, flags='{"warn": true}', status="notified")
    expiry(b, 80, -5)                                    # 4–7 天
    expiry(b, 120, -20, source="rule")                   # 8–30 天，规则估算
    expiry(b, 400, -40)                                  # 30 天以上

    out = client.get("/api/credits/expiry-board").json()
    assert (out["today"], out["total"]) == ("2026-12-13", {"count": 6, "points": 700, "accounts": 2})
    bk = out["buckets"]
    assert bk["overdue"] == {"count": 1, "points": 50, "accounts": 1}
    assert bk["today"] == {"count": 1, "points": 30, "accounts": 1}
    assert bk["within_24h"] == bk["today"]               # 09:00 时「未来 24 小时内」= 今天到期
    assert bk["within_3d"] == {"count": 2, "points": 50, "accounts": 1}
    assert bk["within_7d"] == {"count": 3, "points": 130, "accounts": 2}
    assert bk["within_30d"] == {"count": 4, "points": 250, "accounts": 2}
    assert bk["later"] == {"count": 1, "points": 400, "accounts": 1}
    assert [(lv["key"], lv["count"], lv["points"]) for lv in out["levels"]] == [
        ("overdue", 1, 50), ("today", 1, 30), ("d3", 1, 20), ("d7", 1, 80), ("d30", 1, 120), ("later", 1, 400)]
    assert out["next"] == {"id": out["next"]["id"], "account_id": a, "alias": "主号", "platform": "Trae CN",
                           "platform_key": "trae", "points": 30, "expire_at": day(0), "days_left": 0,
                           "end_at": f"{day(0)}T23:59:59", "seconds_left": 14 * 3600 + 59 * 60 + 59,
                           "precise": False, "label": ""}

    items = out["items"]
    assert [x["bucket"] for x in items] == ["overdue", "today", "d3", "d7", "d30", "later"]
    today = next(x for x in items if x["bucket"] == "today")
    assert (today["platform"], today["platform_key"]) == ("Trae CN", "trae")
    assert (today["channel"], today["group_name"], today["tags"]) == ("http", "工作", ["vip"])
    assert (today["estimated"], today["source"], today["notify_kind"], today["notified"]) == (False, "reported", "critical", True)
    assert (today["account_status"], today["status"]) == ("active", "notified")
    d3 = next(x for x in items if x["bucket"] == "d3")
    assert (d3["notify_kind"], d3["notified"]) == ("warn", True)
    est = next(x for x in items if x["bucket"] == "d30")
    assert (est["estimated"], est["source"], est["notified"]) == (True, "rule", False)
    assert next(x for x in items if x["bucket"] == "overdue")["seconds_left"] < 0


def test_disabled_account_stays_but_demo_and_trashed_are_left_out(client, clock):
    real = add("trae", "停用号", status="disabled")
    add("trae", "演示号", cred={"points": 100, "signin_points": 10, "mock": True})
    add("workbuddy", "已删", status="deleted")
    expiry(real, 70, -1)
    out = client.get("/api/credits/expiry-board").json()
    assert out["total"] == {"count": 1, "points": 70, "accounts": 1}
    assert out["items"][0]["account_status"] == "disabled"


def test_board_is_empty_without_accounts(client, clock):
    out = client.get("/api/credits/expiry-board").json()
    assert (out["total"], out["next"], out["items"]) == ({"count": 0, "points": 0, "accounts": 0}, None, [])
    assert all(v == {"count": 0, "points": 0, "accounts": 0} for v in out["buckets"].values())
    assert [lv["count"] for lv in out["levels"]] == [0] * 6


def test_legacy_expiries_endpoint_keeps_its_shape(client, clock):
    a = add("trae", "主号")
    expiry(a, 30, 0)
    legacy = client.get("/api/credits/expiries").json()
    assert set(legacy[0]) == {"id", "account_id", "platform", "alias", "points", "expire_at",
                              "days_left", "level", "estimated", "notified_flags", "status",
                              "precise", "label"}


def test_precise_workbuddy_reward_expiries_hit_buckets_with_source_label(client, clock):
    """WorkBuddy「平台奖励积分」逐笔到期：精确到秒 + 来源标签，进 24 小时 / 3 天桶。"""
    wb = add("workbuddy", "Alonely...", channel="http")
    db.insert("point_expiries", {"account_id": wb, "points": 100, "expire_at": "2026-12-13 20:15:38",
                                  "notified_flags": "{}", "status": "pending", "source": "reported",
                                  "ref_id": "wbpkg:deal-1", "label": "Buddy 加油站签到"})
    db.insert("point_expiries", {"account_id": wb, "points": 10, "expire_at": "2026-12-14 21:00:02",
                                  "notified_flags": "{}", "status": "pending", "source": "reported",
                                  "ref_id": "wbpkg:deal-2", "label": "成长计划奖励"})
    db.insert("point_expiries", {"account_id": wb, "points": 7, "expire_at": "2026-12-14 08:00:00",
                                  "notified_flags": "{}", "status": "pending", "source": "reported",
                                  "ref_id": "wbpkg:deal-3", "label": "成长计划奖励"})
    out = client.get("/api/credits/expiry-board").json()
    items = {x["label"] + x["expire_at"]: x for x in out["items"]}
    first = items["Buddy 加油站签到2026-12-13 20:15:38"]
    assert (first["points"], first["precise"], first["days_left"], first["bucket"]) == (100, True, 0, "today")
    assert first["end_at"] == "2026-12-13T20:15:38" and first["seconds_left"] == 11 * 3600 + 15 * 60 + 38
    assert first["platform_key"] == "workbuddy" and first["alias"] == "Alonely..."
    assert first["notified"] is False and first["source"] == "reported"
    # 09:00 → 次日 08:00 也在 24 小时内；3 天内有 3 笔（含 12-14 21:00）
    assert out["buckets"]["within_24h"] == {"count": 2, "points": 107, "accounts": 1}
    assert out["buckets"]["within_3d"] == {"count": 3, "points": 117, "accounts": 1}
    assert out["next"]["label"] == "Buddy 加油站签到" and out["next"]["precise"] is True
    legacy = {x["expire_at"]: x for x in client.get("/api/credits/expiries").json()}
    row = legacy["2026-12-13 20:15:38"]
    assert (row["precise"], row["label"], row["days_left"]) == (True, "Buddy 加油站签到", 0)


def test_register_expiry_syncs_by_date_and_falls_back_to_balance_points(client, clock):
    """CodeArts 式「只报最早到期日 + 余额」也能登记；列表形状按到期日整组替换，单条形状只报最近一笔不删别的日期。"""
    from app.services import checkin_service as cs
    a = add("codearts", "原子")
    with db.tx() as c:
        cs.register_expiry(c, a, {"points": 346, "expire_at": day(-4)})
    rows = db.all("SELECT ref_id, points, expire_at FROM point_expiries WHERE account_id = ?", (a,))
    assert [(r["ref_id"], r["points"], r["expire_at"]) for r in rows] == [(f"pkg:{day(-4)}", 346, day(-4))]
    # 旧版本留下的空 ref 单条：再报一次单条时被清掉，换成 pkg: 口径；上一个日期保留（平台只报最近一笔，不替它清别的）
    db.insert("point_expiries", {"account_id": a, "points": 10, "expire_at": day(0), "notified_flags": "{}",
                                 "status": "pending", "source": "reported", "ref_id": ""})
    with db.tx() as c:
        cs.register_expiry(c, a, {"points": 50, "expire_at": day(0)})
    rows = {(r["ref_id"], r["expire_at"]): r["points"] for r in db.all(
        "SELECT ref_id, points, expire_at FROM point_expiries WHERE account_id = ?", (a,))}
    assert rows == {(f"pkg:{day(-4)}", day(-4)): 346, (f"pkg:{day(0)}", day(0)): 50}
    # 不带任何到期信息的 detail（签到/领奖调用）不动已有条目
    with db.tx() as c:
        cs.register_expiry(c, a, {"points": 999})
    assert db.scalar("SELECT COUNT(*) FROM point_expiries WHERE account_id = ?", (a,)) == 2
    # 列表形状（平台报了全部到期日）：整组替换，旧日期删掉、新日期写入并带来源标签
    with db.tx() as c:
        cs.register_expiry(c, a, {"expiries": [{"expire_at": day(-9), "points": 20, "label": "每日赠送积分"}]})
    rows = db.all("SELECT ref_id, expire_at, label FROM point_expiries WHERE account_id = ?", (a,))
    assert [(r["ref_id"], r["expire_at"], r["label"]) for r in rows] == [(f"pkg:{day(-9)}", day(-9), "每日赠送积分")]

def test_register_expiry_leaves_workbuddy_package_rows_and_drops_rule_estimates(client, clock):
    """WorkBuddy 逐包条目（wbpkg:）不被平台余额同步碰；有平台上报后残留的规则估算条目被清掉，不混算。"""
    from app.services import checkin_service as cs
    from app.services import credit_service as credits
    a = add("workbuddy", "wb")
    db.insert("point_expiries", {"account_id": a, "points": 5, "expire_at": day(-1), "notified_flags": "{}",
                                 "status": "pending", "source": "reported", "ref_id": "wbpkg:Deal-1",
                                 "label": "成长计划奖励"})
    db.insert("point_expiries", {"account_id": a, "points": 7, "expire_at": day(-1), "notified_flags": "{}",
                                 "status": "pending", "source": "rule", "ref_id": f"rule:{a}:{day(-1)}"})
    with db.tx() as c:
        cs.register_expiry(c, a, {"expire_at": day(-2), "expire_points": 30})
    rows = {(r["ref_id"], r["points"]) for r in db.all("SELECT ref_id, points FROM point_expiries WHERE account_id = ?", (a,))}
    assert rows == {("wbpkg:Deal-1", 5), (f"pkg:{day(-2)}", 30), (f"rule:{a}:{day(-1)}", 7)}
    credits.apply_expiry_rules(a)
    assert db.scalar("SELECT COUNT(*) FROM point_expiries WHERE account_id = ? AND source = 'rule'", (a,)) == 0
    assert db.scalar("SELECT COUNT(*) FROM point_expiries WHERE account_id = ? AND ref_id LIKE 'wbpkg:%'", (a,)) == 1


def test_sync_expiries_skips_unknown_balance_and_reports_per_account(client, clock, monkeypatch):
    """sync_expiries 逐账号报告结果：余额读不到的账号 ok=False、不删已有条目，其它账号照常同步。"""
    from app.adapters.base import AdapterResult
    from app.services import credit_service as credits
    ok_acc = add("codearts", "能读")
    bad_acc = add("trae", "读不到")
    expiry(bad_acc, 40, -3)

    class _Fake:
        platform = "codearts"

        def __init__(self, row):
            self.row = row

        def balance(self):
            if int(self.row["id"]) == bad_acc:
                return AdapterResult(result="failed", code="404", message="余额查询失败（HTTP 404）")
            return AdapterResult(result="ok", points_after=346, message="余额查询成功",
                                 detail={"points": 346, "expire_at": day(-4)})

    monkeypatch.setattr("app.services.channel_service.http_adapter", lambda row: _Fake(row))
    monkeypatch.setattr("app.services.maintenance.is_demo_account", lambda row: False)
    res = credits.sync_expiries([ok_acc, bad_acc])
    by = {x["account_id"]: x for x in res["accounts"]}
    assert by[ok_acc]["ok"] is True and by[ok_acc]["synced"] == 1
    assert by[bad_acc]["ok"] is False and "404" in by[bad_acc]["code"]
    assert [(r["points"], r["expire_at"]) for r in db.all(
        "SELECT points, expire_at FROM point_expiries WHERE account_id = ?", (ok_acc,))] == [(346, day(-4))]
    assert db.scalar("SELECT COUNT(*) FROM point_expiries WHERE account_id = ?", (bad_acc,)) == 1


def test_auto_expiry_sync_throttles_per_account_and_honors_round_budget(client, clock, monkeypatch):
    """自动到期同步：每账号 10 分钟节流、每轮逐包请求有预算；被节流/超预算的账号跳过且不发请求。"""
    from app.services import credit_service as credits
    credits.reset_expiry_sync_state()
    calls = []

    class _Fake:
        def __init__(self, row):
            self.row = row

        def package_detail(self):
            aid = int(self.row["id"])
            calls.append(aid)
            return {"ok": True, "remain": 20, "fetched_at": "2026-12-13 09:00:00",
                    "packages": [{"deal_name": f"D{aid}", "remain": 20, "end_time": "2026-12-13 20:00:00",
                                  "source": "Buddy 加油站签到", "status": "active"}]}

    wb1, wb2 = add("workbuddy", "wb1"), add("workbuddy", "wb2")
    monkeypatch.setattr("app.services.channel_service.http_adapter", lambda row: _Fake(row))
    monkeypatch.setattr("app.services.maintenance.is_demo_account", lambda row: False)
    monkeypatch.setattr(credits, "EXPIRY_SYNC_MAX_PACKAGE_REQUESTS", 1)

    first = credits.sync_expiries(auto=True)
    by = {x["account_id"]: x for x in first["accounts"]}
    assert calls == [wb1]
    assert by[wb1]["ok"] is True and not by[wb1].get("skipped")
    assert (by[wb2]["skipped"], by[wb2]["reason"]) == (True, "budget")

    second = credits.sync_expiries(auto=True)
    by2 = {x["account_id"]: x for x in second["accounts"]}
    assert calls == [wb1, wb2]                                  # 上一轮被预算挡下的账号这轮拿到预算
    assert (by2[wb1]["skipped"], by2[wb1]["reason"]) == (True, "throttled")

    third = credits.sync_expiries(auto=True)
    assert calls == [wb1, wb2] and all(x.get("skipped") for x in third["accounts"])

    base = credits._clock()
    monkeypatch.setattr(credits, "_clock", lambda: base + 601)
    credits.sync_expiries(auto=True)
    assert calls == [wb1, wb2, wb1]                             # 节流窗口过了才重新请求
    rows = db.all("SELECT points, expire_at, label, ref_id FROM point_expiries WHERE account_id = ?", (wb1,))
    assert [(r["points"], r["expire_at"], r["label"], r["ref_id"]) for r in rows] == [
        (20, "2026-12-13 20:00:00", "Buddy 加油站签到", f"wbpkg:D{wb1}")]


def test_auto_expiry_sync_isolates_failures_and_records_action(client, clock, monkeypatch):
    """单账号失败只落 action_records，不抛异常、不影响其它账号；401 归 no_session 并提示重登。"""
    from app.services import credit_service as credits
    credits.reset_expiry_sync_state()
    good, bad = add("workbuddy", "正常"), add("workbuddy", "失效")

    class _Fake:
        def __init__(self, row):
            self.row = row

        def package_detail(self):
            if int(self.row["id"]) == bad:
                return {"ok": False, "code": "401", "error": "HTTP 401"}
            return {"ok": True, "remain": 30, "fetched_at": "2026-12-13 09:00:00",
                    "packages": [{"deal_name": "D-ok", "remain": 30, "end_time": "2026-12-13 21:00:00",
                                  "source": "成长计划奖励", "status": "active"}]}

    monkeypatch.setattr("app.services.channel_service.http_adapter", lambda row: _Fake(row))
    monkeypatch.setattr("app.services.maintenance.is_demo_account", lambda row: False)
    res = credits.sync_expiries(auto=True)
    by = {x["account_id"]: x for x in res["accounts"]}
    assert by[good]["ok"] is True
    assert (by[bad]["ok"], by[bad]["result"], by[bad]["code"]) == (False, "no_session", "401")
    assert "重新登录" in by[bad]["error"]
    assert db.scalar("SELECT COUNT(*) FROM point_expiries WHERE account_id = ?", (good,)) == 1
    assert db.scalar("SELECT COUNT(*) FROM point_expiries WHERE account_id = ?", (bad,)) == 0
    row = db.one("SELECT action, result, code, detail_json FROM action_records WHERE account_id = ?", (bad,))
    assert (row["action"], row["result"], row["code"]) == ("expiry_sync", "no_session", "401")
    assert "重新登录" in db.loads(row["detail_json"], {}).get("message", "")


def test_workbuddy_package_sync_401_is_no_session_without_refreshing(client, clock, monkeypatch):
    """WorkBuddy 逐包接口 401：标 no_session、提示重登，绝不请求 refreshToken，也不改账号凭据。"""
    from app.adapters.factory import get_adapter
    from app.services import credit_service as credits
    from app.services import channel_service
    from helpers import Fake
    credits.reset_expiry_sync_state()
    cred = {"accessToken": "a1", "refreshToken": "keep-refresh", "uid": "sync-user-0001", "domain": "codebuddy.cn"}
    acc = db.insert("accounts", {"platform": "workbuddy", "alias": "WB", "status": "active",
                                 "credential_ref": security.encrypt(json.dumps(cred)), "created_at": db.now()})
    fake = Fake({("POST", "/v2/billing/meter/get-user-resource"): [(401, "denied")],
                 ("POST", "/billing/meter/get-user-resource"): [(401, "denied")],
                 ("POST", "/v2/plugin/auth/token/refresh"): [(200, {"accessToken": "new", "refreshToken": "new-r"})]})
    monkeypatch.setattr(channel_service, "http_adapter",
                        lambda row, dry_run=False, transport=None: get_adapter(
                            "workbuddy", security.decrypt(row["credential_ref"]), dry_run, transport=fake))
    res = credits.sync_expiries([acc], auto=True)
    item = {x["account_id"]: x for x in res["accounts"]}[acc]
    assert (item["ok"], item["result"], item["code"]) == (False, "no_session", "401")
    assert "/v2/plugin/auth/token/refresh" not in fake.paths()
    stored = json.loads(security.decrypt(db.scalar("SELECT credential_ref FROM accounts WHERE id = ?", (acc,))))
    assert stored == cred
