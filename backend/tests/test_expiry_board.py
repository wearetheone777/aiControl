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
                           "end_at": f"{day(0)}T23:59:59", "seconds_left": 14 * 3600 + 59 * 60 + 59}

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
                              "days_left", "level", "estimated", "notified_flags", "status"}
