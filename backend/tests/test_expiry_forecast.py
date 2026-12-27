"""积分到期预测与提前提醒（只读聚合 + 提前 X 天提醒）。

口径：
  · 预测只读 point_expiries（不改既有记录），窗口 = 今天 … 今天+N（含两端）；
  · 金额未知的占位行（points=0）与「整账号没有任何到期数据」都标 unknown，不当 0 算；
  · 提前提醒按 dedup_key = 事件|账号|到期日 去重：同账号同一到期日那一批只提醒一次，重复调用只去重。
时间固定成 2026-12-28 09:00；通知渠道用本地回放的 Webhook，不联网。
"""
import json
import os
from datetime import datetime, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from helpers import Fake
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import checkin_service as cs, notifier
from app.services import settings as st

TODAY = "2026-12-28"


@pytest.fixture()
def client(clock):
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


@pytest.fixture()
def clock(monkeypatch):
    now = {"t": datetime(2026, 12, 28, 9, 0)}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    monkeypatch.setattr(config, "today", lambda: now["t"].date())
    return now


@pytest.fixture()
def hook(monkeypatch):
    """配好一个自定义 Webhook 渠道（回放器），用来数「到底发了几条」。"""
    st.update({"webhook_url": "https://hooks.example.com/aic"})
    fake = Fake({("POST", "/aic"): [(200, {"ok": True})]})
    monkeypatch.setattr(notifier, "TRANSPORT", httpx.MockTransport(fake))
    return fake


def day_in(offset: int) -> str:
    return (datetime.fromisoformat(TODAY) + timedelta(days=offset)).date().isoformat()


def add(platform="trae", alias="甲", status="active"):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": status, "created_at": db.now(),
                                  "credential_ref": security.encrypt(json.dumps({"token": f"t-{alias}"}))})


def expiry(account_id, points, offset, source="reported", status="pending", ref_id="", label=""):
    return db.insert("point_expiries", {"account_id": account_id, "points": points, "expire_at": day_in(offset),
                                        "notified_flags": "{}", "status": status, "source": source,
                                        "ref_id": ref_id, "label": label})


def notes():
    return db.all("SELECT event, dedup_key, status FROM notifications ORDER BY id")


def snapshot():
    """point_expiries 的完整快照（比字段，不只看行数）。"""
    return [dict(row) for row in db.all("SELECT * FROM point_expiries ORDER BY id")]


# ---------------------------------------------------------------- ① 窗口内多账号多日期聚合
def test_forecast_aggregates_days_accounts_and_totals_add_up(client):
    a = add("trae", "主号")
    b = add("workbuddy", "备用")
    c = add("loomy", "三号")
    expiry(a, 100, 0, ref_id=f"pkg:{day_in(0)}", label="签到积分包")
    expiry(a, 50, 2, ref_id=f"pkg:{day_in(2)}")
    expiry(b, 30, 0)
    expiry(c, 200, 5, source="rule")

    out = client.get("/api/credits/expiry-forecast?days=7").json()
    assert (out["today"], out["window_days"], out["from"], out["to"]) == (TODAY, 7, TODAY, day_in(7))
    days = {d["date"]: d for d in out["days"]}
    assert sorted(days) == [day_in(0), day_in(2), day_in(5)]
    assert (days[day_in(0)]["points"], days[day_in(0)]["count"], days[day_in(0)]["accounts"]) == (130, 2, 2)
    assert (days[day_in(2)]["points"], days[day_in(2)]["days_left"]) == (50, 2)
    assert days[day_in(5)]["points"] == 200
    # 来源（哪条记录）跟着条目走：ref_id / label / 是否估算
    first = days[day_in(0)]["items"][0]
    assert (first["account_id"], first["alias"], first["platform"], first["platform_key"]) == (a, "主号", "Trae CN", "trae")
    assert (first["ref_id"], first["label"], first["estimated"], first["known"]) == (f"pkg:{day_in(0)}", "签到积分包", False, True)
    assert days[day_in(5)]["items"][0]["estimated"] is True
    # 总量可加：逐日合计 == 总合计；按账号汇总也能对上
    assert out["total"]["points"] == sum(d["points"] for d in out["days"]) == 380
    assert (out["total"]["count"], out["total"]["accounts"]) == (4, 3)
    by_account = {x["account_id"]: x for x in out["accounts"]}
    assert (by_account[a]["points"], by_account[a]["count"], by_account[a]["state"]) == (150, 2, "known")
    assert by_account[a]["dates"] == [day_in(0), day_in(2)]


# ---------------------------------------------------------------- ② 窗口外的不出现
def test_forecast_skips_outside_window(client):
    a = add("trae", "主号")
    b = add("loomy", "只有窗口外")
    expiry(a, 999, -1)          # 昨天到期：不算未来
    expiry(a, 40, 3)
    expiry(b, 888, 30)          # 窗口外（7 天）
    out = client.get("/api/credits/expiry-forecast?days=7").json()
    assert [d["date"] for d in out["days"]] == [day_in(3)]
    assert out["total"]["points"] == 40 and out["total"]["count"] == 1
    # 账号有到期数据但窗口内没有：state=none 且 0 分（这是真的 0，不是未知）
    by_account = {x["account_id"]: x for x in out["accounts"]}
    assert by_account[b]["state"] == "none" and by_account[b]["points"] == 0
    assert by_account[b]["count"] == 0 and by_account[a]["points"] == 40
    # 窗口放大到 30 天就能看到那条更远的；已过期的仍然不出现
    wide = client.get("/api/credits/expiry-forecast?days=30").json()
    assert [d["date"] for d in wide["days"]] == [day_in(3), day_in(30)]
    assert wide["total"]["points"] == 928


# ---------------------------------------------------------------- ③ 缺数据标 unknown，不猜 0
def test_forecast_marks_unknown_instead_of_zero(client):
    a = add("trae", "有占位行")
    b = add("workbuddy", "毫无数据")
    expiry(a, 0, 1)             # 占位 0 分 = 金额未知
    out = client.get("/api/credits/expiry-forecast?days=7").json()
    item = out["days"][0]["items"][0]
    assert item["points"] is None and item["known"] is False
    assert (out["days"][0]["points"], out["days"][0]["unknown_count"], out["days"][0]["partial"]) == (0, 1, True)
    by_account = {x["account_id"]: x for x in out["accounts"]}
    assert by_account[a]["state"] == "partial" and by_account[a]["unknown_count"] == 1
    # 一条到期数据都没有的账号：state=unknown、points 是 null，合计里不出现 0
    assert by_account[b]["state"] == "unknown" and by_account[b]["points"] is None
    assert [x["account_id"] for x in out["unknown"]] == [b]
    assert (out["total"]["points"], out["total"]["unknown_count"], out["total"]["unknown_accounts"]) == (0, 1, 1)
    # 完全不猜 0：未知账号不进「有到期」的账号数
    assert out["total"]["accounts"] == 1


# ---------------------------------------------------------------- ④ 重复调用不重复告警
def test_remind_is_idempotent_across_calls(client, hook):
    a = add("trae", "主号")
    b = add("workbuddy", "备用")
    expiry(a, 120, 0)
    expiry(b, 60, 2)
    first = client.post("/api/credits/expiry-remind").json()
    assert (first["lead_days"], first["sent"], first["deduped"]) == (2, 2, 0)
    assert first["delivered_all"] is True and first["undelivered"] == []
    keys = {g["dedup_key"] for g in first["due"]}
    assert keys == {f"expire_forecast|{a}|{day_in(0)}", f"expire_forecast|{b}|{day_in(2)}"}
    sent_rows = len(notes())
    assert sent_rows == 2

    second = client.post("/api/credits/expiry-remind").json()
    assert (second["sent"], second["deduped"]) == (0, 2)
    assert {g["status"] for g in second["due"]} == {"deduped"}
    assert len(notes()) == sent_rows          # 同账号同一到期日只提醒一次，第二次只去重


# ---------------------------------------------------------------- ⑤ 同账号不同日期分别提醒
def test_remind_separates_same_account_different_dates(client, hook):
    a = add("trae", "主号")
    expiry(a, 70, 0)
    expiry(a, 30, 2)
    out = client.post("/api/credits/expiry-remind").json()
    assert out["sent"] == 2
    assert [g["expire_at"] for g in out["due"]] == [day_in(0), day_in(2)]
    assert len({g["dedup_key"] for g in out["due"]}) == 2
    assert [r["dedup_key"] for r in notes()] == [f"expire_forecast|{a}|{day_in(0)}", f"expire_forecast|{a}|{day_in(2)}"]
    # 再跑一次：两批都已提醒过，一条都不再发
    again = client.post("/api/credits/expiry-remind").json()
    assert (again["sent"], again["deduped"]) == (0, 2)


# ---------------------------------------------------------------- ⑥ 预测不改 point_expiries
def test_forecast_and_remind_do_not_touch_point_expiries(client, hook):
    a = add("trae", "主号")
    expiry(a, 90, 1, ref_id="pkg:" + day_in(1), label="包")
    expiry(a, 0, 2, ref_id="rule:%d:%s" % (a, day_in(2)), source="rule")
    before = snapshot()
    client.get("/api/credits/expiry-forecast?days=7")
    client.get("/api/credits/expiry-forecast?days=30")
    client.post("/api/credits/expiry-remind")
    client.post("/api/credits/expiry-remind")
    assert snapshot() == before


# ---------------------------------------------------------------- 顺手修的写入契约
def test_known_zero_expire_amount_is_not_replaced_by_balance(client):
    """平台报了 expire_points=0：这是「知道这天没分过期」，不能拿余额去顶成一个大数字。"""
    a = add("trae", "主号")
    with db.tx() as c:
        cs.register_expiry(c, a, {"expire_at": day_in(5), "expire_points": 0, "points": 500})
    assert snapshot() == []

    # 只报到期日、没报分数（CodeArts 形状）：整笔余额那天到期，这个既有口径保持不动
    with db.tx() as c:
        cs.register_expiry(c, a, {"expire_at": day_in(5), "points": 500})
    rows = snapshot()
    assert [(r["points"], r["ref_id"], r["source"]) for r in rows] == [(500, f"pkg:{day_in(5)}", "reported")]

    # 余额也未知：不写 0 分占位行
    b = add("loomy", "二号")
    with db.tx() as c:
        cs.register_expiry(c, b, {"expire_at": day_in(6), "points": None})
    assert len(snapshot()) == 1


def test_forecast_reports_undelivered_when_no_channel(client):
    """没配渠道时不能装作发过了：status=skipped、undelivered 里明说。"""
    a = add("trae", "主号")
    expiry(a, 10, 0)
    out = client.post("/api/credits/expiry-remind").json()
    assert (out["sent"], out["delivered_all"]) == (0, False)
    assert out["due"][0]["status"] == "skipped"
    assert out["undelivered"][0]["message"] == "没有配置通知渠道"
