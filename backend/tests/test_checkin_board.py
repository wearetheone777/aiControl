"""F132 每日签到状态面板：/api/checkins/daily 概览口径、逐账号字段与老接口兼容。

时间固定成 2026-12-13 09:00；分类口径：
  success=ok / already=already / no_activity=inactive,unsupported,no_entry /
  failed=其余（failed,no_session,device_rejected,restricted,channel_blocked,cooldown 与未知结果）/
  not_run=当天没有记录。
"""
import json
import os
from datetime import datetime, timedelta
from pathlib import Path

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


def day(offset=0):
    """offset 为正是过去第几天。"""
    return (config.today() - timedelta(days=offset)).isoformat()


def add(platform="trae", alias="甲", status="active", **extra):
    fields = {"platform": platform, "alias": alias, "status": status, "created_at": db.now(),
              "credential_ref": security.encrypt(json.dumps({"token": f"t-{alias}"})), **extra}
    return db.insert("accounts", fields)


def record(account_id, result, *, date=None, gained=0, before=0, after=0, streak=0, detail=None,
           attempts=1, code="", channel="", started="2026-12-13T08:00:00", finished="2026-12-13T08:01:00"):
    return db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": date or day(0), "result": result,
        "gained_points": gained, "points_before": before, "points_after": after,
        "streak_days": streak, "detail_json": json.dumps(detail or {}, ensure_ascii=False),
        "started_at": started, "finished_at": finished, "attempts": attempts,
        "code": code, "channel": channel,
    })


def ledger(account_id, change, date=None, balance=0, reason="signin"):
    db.insert("point_ledgers", {"account_id": account_id, "ts": f"{date or day(0)}T08:01:00",
                                "change": change, "balance_after": balance, "reason": reason})


def test_daily_board_buckets_summary_and_fields(client, clock):
    a = add("trae", "主号", group_name="工作", tags=json.dumps(["vip"], ensure_ascii=False))
    b = add("qoder", "Qoder 国内版")
    c = add("workbuddy", "备用号")
    d = add("qwenwork", "千问停用", status="disabled")
    e = add("officeace", "OfficeAce")
    f = add("minimax", "没跑签到")

    record(a, "ok", gained=50, before=100, after=150, streak=3, attempts=2, channel="http",
           detail={"message": "签到成功 +50 积分", "streak_source": "reported", "channel": "http"})
    record(b, "cooldown", before=1100, after=1100, attempts=5, code="not_delivered", channel="http",
           detail={"message": "活动列表里还没有可领取的 Credits（可能尚未下发），稍后再试",
                   "retry_after": 3600, "failed": []},
           finished="2026-12-13T08:50:00")
    record(c, "already", before=500, after=500, detail={"message": "今日已签到", "channel": "browser"},
           channel="")
    record(d, "inactive", before=10, after=10, detail={"message": "千问办公（QwenWork）的积分按套餐发放，没有每日签到接口"})
    record(e, "unsupported", before=330, after=330, attempts=2, channel="http",
           detail={"message": "OfficeAce 没有每日签到，只有订阅积分（只读）"})
    ledger(a, 50, balance=150)
    ledger(b, -10, balance=1090, reason="adjust")
    ledger(a, 999, date=day(1), balance=999)

    out = client.get("/api/checkins/daily").json()
    assert out["date"] == "2026-12-13" and out["today"] == "2026-12-13"
    assert out["generated_at"].startswith("2026-12-13T09:00:00")
    s = out["summary"]
    assert s == {
        "date": "2026-12-13", "today": "2026-12-13",
        "accounts_total": 6, "participated": 5,
        "success": 1, "already": 1, "failed": 1, "no_activity": 2, "not_run": 1,
        "gained_points": 50, "ledger_points": 40, "attempts": 11, "retrying": 1,
    }
    # 分类之和 = 覆盖账号数
    assert s["success"] + s["already"] + s["failed"] + s["no_activity"] + s["not_run"] == s["accounts_total"]

    items = {x["alias"]: x for x in out["items"]}
    assert [x["account_id"] for x in out["items"]] == [a, b, c, d, e, f]

    main = items["主号"]
    assert main["state"] == "success" and main["result"] == "ok" and main["has_record"] is True
    assert main["platform"] == "trae" and main["platform_name"] == "Trae CN"
    assert (main["group_name"], main["tags"], main["account_status"]) == ("工作", ["vip"], "active")
    assert (main["channel"], main["gained_points"], main["delta"]) == ("http", 50, 50)
    assert (main["points_before"], main["points_after"]) == (100, 150)
    assert (main["streak_days"], main["streak_source"], main["attempts"]) == (3, "reported", 2)
    assert main["message"] == "签到成功 +50 积分" and main["failed"] == []
    assert main["detail"]["channel"] == "http"

    qoder = items["Qoder 国内版"]
    assert qoder["state"] == "failed" and qoder["result"] == "cooldown" and qoder["code"] == "not_delivered"
    assert qoder["message"] == "活动列表里还没有可领取的 Credits（可能尚未下发），稍后再试"
    assert qoder["failed"] == [] and qoder["detail"]["retry_after"] == 3600
    assert (qoder["attempts"], qoder["gained_points"], qoder["delta"]) == (5, 0, 0)
    assert qoder["retry_seconds"] == 3000 and qoder["retry_at"] == "2026-12-13T09:50:00"
    assert qoder["state_kind"] == "limited"

    backup = items["备用号"]
    assert backup["state"] == "already" and backup["channel"] == "browser"   # 老记录回落到 detail.channel
    assert backup["message"] == "今日已签到" and backup["delta"] == 0

    disabled = items["千问停用"]
    assert disabled["state"] == "no_activity" and disabled["result"] == "inactive"
    assert disabled["account_status"] == "disabled" and disabled["channel"] == ""

    office = items["OfficeAce"]
    assert office["state"] == "no_activity" and office["result"] == "unsupported"

    not_run = items["没跑签到"]
    assert not_run["state"] == "not_run" and not_run["has_record"] is False
    assert not_run["record_id"] is None and not_run["points_before"] is None
    assert (not_run["attempts"], not_run["gained_points"], not_run["channel"]) == (0, 0, "")


def test_daily_board_username_differs_from_alias(client, clock):
    """昵称 / 用户名来自平台凭据（口径同账号详情）；取不到为空串，不拿别名冒充，演示凭据不显示假用户名。"""
    best = add("trae", "主号", credential_ref=security.encrypt(
        json.dumps({"token": "t-1", "username": "最好的权威157"}, ensure_ascii=False)))
    wb = add("workbuddy", "kwan10322@gmail.com", credential_ref=security.encrypt(
        json.dumps({"token": "opaque", "username": "kwan10322@gmail.com"})))
    no_name = add("trae", "备用号")
    qwen = add("qwenwork", "千问办公 150", credential_ref=security.encrypt(
        json.dumps({"username": "150qianwenwork"})))
    demo = add("trae", "演示号", credential_ref=security.encrypt(
        json.dumps({"mock": True, "username": "演示用户"})))
    record(best, "ok", gained=50, before=100, after=150)

    out = client.get("/api/checkins/daily").json()
    assert all("username" in x for x in out["items"])                    # 每条都带，缺值也是空串
    items = {x["account_id"]: x for x in out["items"]}
    assert items[best]["username"] == "最好的权威157" and items[best]["alias"] == "主号"
    assert items[best]["state"] == "success"                              # 昵称不影响其它字段
    assert items[wb]["username"] == "kwan10322@gmail.com"
    assert items[no_name]["username"] == "" and items[no_name]["alias"] == "备用号"
    assert items[qwen]["username"] == "150qianwenwork"
    assert items[demo]["username"] == ""                                  # 演示凭据不冒充真实昵称

    # 已删除但有记录的账号同样带字段（回落到空串）
    gone = add("trae", "已删有记录", status="deleted")
    record(gone, "ok", gained=10)
    out = client.get("/api/checkins/daily").json()
    deleted = next(x for x in out["items"] if x["account_id"] == gone)
    assert deleted["username"] == ""


def test_daily_board_date_param_and_recent_dates(client, clock):
    a = add("trae", "主号")
    b = add("workbuddy", "备用")
    record(a, "ok", date=day(0), gained=50, before=100, after=150)
    record(b, "ok", date=day(1), gained=20, before=200, after=220)
    record(b, "cooldown", date=day(2), attempts=3, code="not_delivered", detail={"message": "稍后再试"})

    out = client.get("/api/checkins/daily?date=" + day(1)).json()
    assert out["date"] == day(1)
    s = out["summary"]
    assert (s["accounts_total"], s["participated"], s["success"], s["not_run"]) == (2, 1, 1, 1)
    assert (out["date"], s["gained_points"], s["ledger_points"]) == (day(1), 20, 0)
    row_a = next(x for x in out["items"] if x["account_id"] == a)
    assert row_a["state"] == "not_run"
    row_b = next(x for x in out["items"] if x["account_id"] == b)
    assert row_b["state"] == "success" and row_b["gained_points"] == 20

    # 更早的日期（不在最近 7 天条里）也能查
    older = client.get("/api/checkins/daily?date=" + day(2)).json()
    assert older["summary"]["failed"] == 1
    assert next(x for x in older["items"] if x["account_id"] == b)["attempts"] == 3

    recent = out["recent_dates"]
    assert len(recent) == 7
    assert [x["date"] for x in recent] == [day(n) for n in range(6, -1, -1)]
    assert recent[-1] == {"date": day(0), "total": 1, "success": 1, "gained_points": 50}
    assert recent[-2] == {"date": day(1), "total": 1, "success": 1, "gained_points": 20}
    assert recent[-3] == {"date": day(2), "total": 1, "success": 0, "gained_points": 0}
    assert recent[0] == {"date": day(6), "total": 0, "success": 0, "gained_points": 0}

    for bad in ("2026/12/13", "2026-13-40", "20261213", "2026-12-1", "abc"):
        r = client.get("/api/checkins/daily?date=" + bad)
        assert r.status_code == 422
        assert "YYYY-MM-DD" in r.json()["detail"]


def test_daily_board_deleted_account_and_message_fallback(client, clock):
    gone_with_record = add("trae", "已删有记录", status="deleted")
    add("trae", "已删无记录", status="deleted")
    real = add("badazi", "正常号")
    record(gone_with_record, "ok", gained=10, before=1, after=11, detail={"message": "签到成功 +10 积分"})
    record(real, "failed", detail={"failed": ["上游 500"], "channel": "rpc"}, channel="")
    real2 = add("weird", "未知结果")
    db.insert("checkin_records", {
        "account_id": real2, "checkin_date": day(0), "result": "mystery", "gained_points": 0,
        "points_before": 0, "points_after": 0, "streak_days": 0,
        "detail_json": "not-json", "started_at": "2026-12-13T08:00:00",
        "finished_at": "2026-12-13T08:00:01", "attempts": 1, "code": "", "channel": "",
    })

    out = client.get("/api/checkins/daily").json()
    assert out["summary"]["accounts_total"] == 3          # 已删无记录的账号不列出
    items = {x["alias"]: x for x in out["items"]}
    assert "已删无记录" not in items
    deleted = items["已删有记录"]
    assert deleted["state"] == "success" and deleted["account_status"] == "deleted"

    normal = items["正常号"]
    assert normal["state"] == "failed" and normal["message"] == "上游 500"
    assert normal["failed"] == ["上游 500"] and normal["channel"] == "rpc"

    unknown = items["未知结果"]
    assert unknown["state"] == "failed" and unknown["result"] == "mystery"
    assert unknown["message"] == "" and unknown["detail"] == {}


def test_legacy_checkins_endpoint_date_filter_keeps_shape(client, clock):
    a = add("trae", "主号")
    b = add("workbuddy", "备用")
    record(a, "ok", date=day(0), gained=50, before=100, after=150, channel="http")
    record(b, "already", date=day(1), before=200, after=200, detail={"channel": "browser"})

    all_rows = client.get("/api/checkins").json()
    assert len(all_rows) == 2
    assert set(all_rows[0]) == {
        "id", "account_id", "checkin_date", "result", "gained_points", "points_before",
        "points_after", "streak_days", "detail_json", "attempts", "code", "channel",
        "started_at", "finished_at",
    }

    today_rows = client.get("/api/checkins?date=" + day(0)).json()
    assert [(r["account_id"], r["checkin_date"]) for r in today_rows] == [(a, day(0))]
    assert today_rows[0]["channel"] == "http"

    yday_rows = client.get("/api/checkins?date=" + day(1)).json()
    assert [(r["account_id"], r["checkin_date"]) for r in yday_rows] == [(b, day(1))]
    assert yday_rows[0]["channel"] == "browser"           # serialize 从 detail 回落的兼容逻辑仍在

    assert client.get("/api/checkins?account_id=" + str(a)).json()[0]["account_id"] == a
    bad = client.get("/api/checkins?date=bad")
    assert bad.status_code == 422 and "YYYY-MM-DD" in bad.json()["detail"]


def test_frontend_page_wiring_static():
    root = Path(__file__).resolve().parents[2]
    dist = root / "frontend" / "dist"
    html = (dist / "index.html").read_text("utf-8")
    app_js = (dist / "js" / "app.js").read_text("utf-8")
    api_js = (dist / "js" / "api.js").read_text("utf-8")
    page = (dist / "js" / "pages" / "checkins.js").read_text("utf-8")
    css = (dist / "css" / "app.css").read_text("utf-8")

    assert 'data-page="checkins"' in html and "每日签到" in html
    assert "/js/pages/checkins.js" in html
    assert html.index("/js/pages/checkins.js") < html.index("/js/app.js")
    assert "checkins: [" in app_js and "pageCheckins" in app_js
    assert "/api/checkins/daily" in api_js and "checkinsDaily" in api_js
    assert "async function pageCheckins" in page and "data-ck-act" in page
    assert ".ck-row" in css and ".ck-alert" in css
    # F132 补：账号昵称 / 用户名（username）显示在行标题、未成功区，并参与搜索与排序
    assert "x.username" in page and "ckDisplay" in page and "用户名未获取" in page
    assert "别名" in page and ".ck-alias-alt" in css and ".ck-uname-missing" in css
