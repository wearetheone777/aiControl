"""签到质量报表（F 待登记）：/api/checkins/quality 近 N 天各平台的成功率 / 失败分类 / 耗时 / 重试 / 与上期对比。

口径（与签到页、账号健康、七态结果机同源）：
  成功 = ok / already；无活动 = inactive / unsupported / no_entry（不进分母）；
  其余按失败计入分母，失败分类复用 checkin_history.failure_kind（临时 / 终态 / 需重登 / 未知）；
  分母 0 → 比率一律 null + no_data=true，绝不写 0%；耗时样本 0 → avg / p95 为 null。

耗时口径：只认 detail.exec_ms（签到落库时记的单次执行段），**不是** started_at → finished_at
（那两列是「当天第一次尝试开始 → 最后一次写入」，含排队与重试等待，验收曾因此报出 12 小时）。

本文件同时锁定两处「统计口径与 checkin_records 字段不一致」的修复（探针见文件末尾注释）：
  1) 批量签到（/api/checkins/run 与 /run-stream）把 inactive 也算「成功」；
  2) 总览（/api/dashboard）今日「失败」把 no_entry（平台没有这个动作）也算失败。
"""
import json
import os
from datetime import datetime, timedelta

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata-cq"))
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import checkin_quality

NOW = datetime(2026, 12, 28, 9, 0)
TODAY = NOW.date()
SECRET = "sk-test-do-not-leak-2f7c"


@pytest.fixture()
def clock(monkeypatch):
    now = {"t": NOW}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    monkeypatch.setattr(config, "today", lambda: now["t"].date())
    return now


@pytest.fixture()
def client(clock):
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def day(back=0):
    return (TODAY - timedelta(days=back)).isoformat()


def add(alias, platform="trae", status="active"):
    """建账号：凭据里放一枚埋雷串，用来核对报表不回传任何凭据内容。"""
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": status,
                                  "created_at": db.now(),
                                  "credential_ref": security.encrypt(json.dumps({"token": SECRET}))})


def record(account_id, result, *, back=0, gained=0, attempts=1, code="", detail=None,
           started=None, finished=None, minutes=1):
    """加一条签到记录；started / finished 不传就按 minutes 造一对可解析的起止时间。"""
    date = day(back)
    start = started if started is not None else date + "T08:00:00"
    end = finished if finished is not None else (date + "T08:00:00")[:11] + f"{8 + minutes:02d}:00:00"
    return db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": date, "result": result,
        "gained_points": gained, "points_before": 0, "points_after": 0, "streak_days": 0,
        "detail_json": json.dumps(detail or {}, ensure_ascii=False),
        "started_at": start, "finished_at": end, "attempts": attempts,
        "code": code, "channel": "http"})


def quality(client, **params):
    resp = client.get("/api/checkins/quality", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def platforms_of(body):
    return {p["platform"]: p for p in body["platforms"]}


# ---------------------------------------------------------------- ① 多平台聚合

def test_report_aggregates_platforms_and_success_rate(client):
    a1, a2 = add("甲1"), add("甲2")
    b1 = add("乙1", platform="workbuddy")
    record(a1, "ok", back=0, gained=50)
    record(a1, "ok", back=2, gained=20)
    record(a2, "failed", back=1, code="")
    record(b1, "already", back=0)
    record(b1, "ok", back=1, gained=10)

    body = quality(client, days=7)
    assert body["window"] == {"days": 7, "from": day(6), "to": day(0)}
    assert body["days"] == 7 and body["days_clamped"] is False and body["group_by"] == "platform"

    plats = platforms_of(body)
    trae, wb = plats["trae"], plats["workbuddy"]
    assert (trae["platform_name"], trae["accounts"]) == ("Trae CN", 2)
    assert (trae["records"], trae["attempt_records"], trae["success"], trae["already"], trae["failed"]) == (3, 3, 2, 0, 1)
    assert trae["success_rate"] == 0.6667 and trae["no_data"] is False
    assert (wb["records"], wb["success"], wb["already"], wb["signed"], wb["failed"]) == (2, 1, 1, 2, 0)
    assert wb["success_rate"] == 1.0

    s = body["summary"]
    assert (s["records"], s["attempt_records"], s["success"], s["already"], s["signed"], s["failed"]) == (5, 5, 3, 1, 4, 1)
    assert s["success_rate"] == 0.8
    # 分类之和 = 记录数（无活动 / 未知都不许凭空出现）
    assert s["records"] == s["success"] + s["already"] + s["failed"] + s["no_activity"]
    # 平台记录数合计 = 总记录数
    assert sum(p["records"] for p in body["platforms"]) == s["records"]
    # 平台按记录数从多到少
    assert [p["platform"] for p in body["platforms"]] == ["trae", "workbuddy"]


def test_report_platform_filter_and_account_grouping(client):
    a1 = add("甲1")
    a2 = add("甲2", platform="workbuddy")
    record(a1, "ok", back=0, gained=5)
    record(a2, "ok", back=0, gained=7)

    only = quality(client, platform="workbuddy")
    assert [p["platform"] for p in only["platforms"]] == ["workbuddy"]
    assert only["summary"]["records"] == 1 and only["summary"]["success"] == 1

    grouped = quality(client, group_by="account")
    assert grouped["group_by"] == "account"
    rows = {row["account_id"]: row for row in grouped["accounts"]}
    assert rows[a1]["alias"] == "甲1" and rows[a1]["platform"] == "trae"
    assert rows[a1]["records"] == 1 and rows[a1]["success_rate"] == 1.0
    assert rows[a2]["platform_name"] == "WorkBuddy"
    assert grouped["summary"]["records"] == 2


# ---------------------------------------------------------------- ② 失败分类自洽

def test_failure_kinds_are_self_consistent(client):
    a = add("甲")
    record(a, "failed", back=0, code="")                    # 临时失败（可重试）
    record(a, "device_rejected", back=1)                    # 终态（设备被占）
    record(a, "no_session", back=2)                         # 需重新登录
    record(a, "not_a_real_result", back=3)                  # 结果码不认识 → 未知失败
    record(a, "inactive", back=4)                           # 无活动：不进分母

    s = quality(client)["summary"]
    assert (s["records"], s["attempt_records"], s["no_activity"]) == (5, 4, 1)
    assert s["failed"] == 4 and s["success"] == 0 and s["success_rate"] == 0.0
    kinds = s["failure_kinds"]
    assert kinds == {"temporary": 1, "terminal": 1, "relogin": 1, "unknown": 1}
    assert s["failure_total"] == sum(kinds.values()) == s["failed"]
    # 结果码不认识的记录照旧算未成功，但单独计数，不混进「已知失败」
    assert s["unknown_result"] == 1


# ---------------------------------------------------------------- ③ 样本为 0 → null

def test_zero_sample_returns_null_not_zero_percent(client):
    add("空的", platform="qoder")                 # 有账号、窗口内 0 条记录
    good = add("有记录的")
    record(good, "ok", back=0, gained=3)

    body = quality(client)
    empty = platforms_of(body)["qoder"]
    assert empty["records"] == 0 and empty["attempt_records"] == 0
    assert empty["no_data"] is True
    assert empty["success_rate"] is None                    # 不是 0.0、不是 0%
    assert empty["duration"] == {"avg_ms": None, "p95_ms": None, "samples": 0, "missing": 0,
                                "available": False, "source": "detail.exec_ms",
                                "note": empty["duration"]["note"]}
    assert empty["duration"]["note"] and "null" in empty["duration"]["note"]
    assert empty["retried"]["ratio"] is None and empty["retried"]["no_data"] is True
    assert empty["previous_success_rate"] is None and empty["success_rate_delta"] is None
    assert body["no_data_platforms"] == ["qoder"]

    # 全程没有任何记录：summary 也不能写 0%
    nothing = quality(client, platform="qoder")
    assert nothing["summary"]["success_rate"] is None and nothing["summary"]["no_data"] is True
    assert nothing["summary"]["records"] == 0


# ---------------------------------------------------------------- ④ 重试占比

def test_retry_ratio_counts_records_with_more_than_one_attempt(client):
    a = add("甲")
    record(a, "ok", back=0, attempts=1)
    record(a, "ok", back=1, attempts=3)
    record(a, "failed", back=2, attempts=2)
    record(a, "ok", back=3, attempts=1)

    p = platforms_of(quality(client))["trae"]
    assert p["retried"]["records"] == 2 and p["retried"]["ratio"] == 0.5
    assert p["retried"]["max_attempts"] == 3 and p["retried"]["no_data"] is False
    # 重试占比的分母是窗口内全部记录（含无活动），不是只有成功的那批
    record(a, "inactive", back=4)
    p2 = platforms_of(quality(client))["trae"]
    assert p2["retried"]["records"] == 2 and p2["retried"]["ratio"] == 0.4


# ---------------------------------------------------------------- ⑤ 与上一周期对比

def test_previous_period_comparison_and_missing_baseline(client):
    a = add("甲")
    record(a, "ok", back=0)                    # 本期 2/2
    record(a, "ok", back=1)
    record(a, "ok", back=7)                    # 上期 1/2
    record(a, "failed", back=8, code="")
    b = add("乙", platform="workbuddy")        # 只有本期数据
    record(b, "failed", back=0, code="")

    body = quality(client, days=7)
    plats = platforms_of(body)
    assert plats["trae"]["success_rate"] == 1.0
    assert plats["trae"]["previous_success_rate"] == 0.5
    assert plats["trae"]["success_rate_delta"] == 0.5
    assert plats["trae"]["previous"]["attempt_records"] == 2
    # 上一周期没有数据 → 差值 null（不是「持平 0」）
    assert plats["workbuddy"]["previous_success_rate"] is None
    assert plats["workbuddy"]["success_rate_delta"] is None
    assert body["comparison"] == {"window": {"days": 7, "from": day(13), "to": day(7)},
                                  "current_success_rate": body["summary"]["success_rate"],
                                  "previous_success_rate": body["summary"]["previous_success_rate"],
                                  "delta": body["summary"]["success_rate_delta"]}
    assert body["summary"]["success_rate"] == 0.6667          # 2/3
    assert body["summary"]["previous_success_rate"] == 0.5    # 1/2
    assert body["summary"]["success_rate_delta"] == 0.1667


# ---------------------------------------------------------------- ⑥ days 边界

def test_days_is_clamped_and_bad_values_rejected(client):
    add("甲")
    clamped = quality(client, days=99)
    assert clamped["days"] == checkin_quality.MAX_DAYS == 30
    assert clamped["days_requested"] == 99 and clamped["days_clamped"] is True
    assert clamped["window"]["from"] == (TODAY - timedelta(days=29)).isoformat()
    assert any("30" in note for note in clamped["notes"])     # 截断要明确告知，不静默

    assert quality(client, days=1)["window"] == {"days": 1, "from": day(0), "to": day(0)}
    for bad in (0, -3):
        resp = client.get("/api/checkins/quality", params={"days": bad})
        assert resp.status_code == 422 and "days" in resp.json()["detail"]
    assert client.get("/api/checkins/quality", params={"days": "abc"}).status_code == 422
    assert client.get("/api/checkins/quality", params={"group_by": "week"}).status_code == 422


# ---------------------------------------------------------------- ⑦ 耗时 / 未知值

def test_duration_uses_exec_ms_not_queue_time(client):
    """耗时只认 detail.exec_ms（单次执行段）：含长排队的样本不拉高；没记录执行耗时 → null。

    2026-12-28 真实界面验收看到「平均耗时 42794.9 秒 / P95 76404.9 秒」：旧口径算的是
    started_at → finished_at，那是「当天第一次尝试开始 → 最后一次写入」，排队与重试等待
    全在里面。本用例锁住新口径（执行段）——改回含排队，第一组断言就会变成 14400000ms 而变红。
    """
    a = add("甲")
    # 起止区间 4 小时（排队 3 小时 55 分），实际执行 2 秒 / 4 秒
    record(a, "ok", back=0, started=day(0) + "T00:05:00", finished=day(0) + "T04:00:00",
           detail={"exec_ms": 2000})
    record(a, "ok", back=1, started=day(1) + "T00:05:00", finished=day(1) + "T04:00:00",
           detail={"exec_ms": 4000})
    record(a, "ok", back=2, detail={})                       # 旧记录：没有执行耗时
    record(a, "ok", back=3, detail={"exec_ms": -5})         # 脏值（负耗时）不算样本

    p = platforms_of(quality(client))["trae"]
    dur = p["duration"]
    assert dur["samples"] == 2 and dur["missing"] == 2 and dur["available"] is True
    assert dur["avg_ms"] == 3000.0 and dur["p95_ms"] == 4000.0     # 远小于 4 小时 = 14400000ms
    assert dur["source"] == "detail.exec_ms" and "exec_ms" in dur["note"]

    # 全都没有执行耗时：返回 null，不拿含排队的起止区间顶替
    db.execute("DELETE FROM checkin_records")
    record(a, "ok", back=0, started=day(0) + "T00:05:00", finished=day(0) + "T04:00:00")
    only_missing = platforms_of(quality(client))["trae"]["duration"]
    assert only_missing["samples"] == 0 and only_missing["avg_ms"] is None
    assert only_missing["p95_ms"] is None and only_missing["available"] is False
    assert "未记录执行耗时" in only_missing["note"]


def test_report_never_leaks_credentials(client):
    a = add("甲")
    record(a, "ok", back=0, detail={"message": "签到成功", "token": SECRET})
    assert SECRET not in json.dumps(quality(client, group_by="account"), ensure_ascii=False)


# ---------------------------------------------------------------- 顺手修的两处口径

def test_batch_checkin_counts_no_activity_separately(client, monkeypatch):
    """修复前：批量签到把 inactive（平台没有签到活动）也算进「成功 N/M」。"""
    from app.services import checkin_service as cs

    active = add("有正常活动的")
    no_act = add("平台没有活动的", platform="qwenwork")

    def fake(account_id, **kw):
        result = "ok" if account_id == active else "inactive"
        return {"account_id": account_id, "alias": "", "platform": "",
                "result": result, "gained_points": 10 if result == "ok" else 0, "message": "ok"}

    monkeypatch.setattr(cs, "run_checkin", fake)
    body = client.post("/api/checkins/run").json()
    assert body["data"] and body["success"] == 1 and body["no_activity"] == 1
    assert body["already"] == 0 and body["failed"] == 0
    assert "成功1/2" in body["message"] and "无活动" in body["message"]
    assert [x["result"] for x in body["data"]] == ["ok", "inactive"]   # inactive 不算「签上了」

    # 流式同一个口径：done 事件的 ok 只数真签上的，无活动单列
    r = client.post("/api/checkins/run-stream", json={"ids": [active, no_act]})
    events = [json.loads(line[5:]) for line in r.text.split("\n\n") if line.startswith("data:")]
    done = events[-1]
    assert done == {"type": "done", "total": 2, "ok": 1}
    results = {e["id"]: e for e in events if e["type"] == "result"}
    assert results[active]["ok"] is True and results[no_act]["ok"] is False


def test_batch_checkin_counts_free_plan_skipped_separately(client, monkeypatch):
    """Qoder 免费套餐 skipped：批量结果单列「跳过 N」，不算成功、不算无活动、不算失败。"""
    from app.services import checkin_service as cs

    free = add("免费套餐", platform="qoder")
    normal = add("正常账号")

    def fake(account_id, **kw):
        skipped = account_id == free
        return {"account_id": account_id, "alias": "", "platform": "", "gained_points": 0,
                "result": "skipped" if skipped else "ok", "code": "free_plan" if skipped else "",
                "message": "已跳过" if skipped else "ok"}

    monkeypatch.setattr(cs, "run_checkin", fake)
    body = client.post("/api/checkins/run").json()
    assert (body["success"], body["skipped"], body["no_activity"], body["failed"]) == (1, 1, 0, 0)
    assert body["message"] == "签到完成：成功1/2（跳过 1）"

    r = client.post("/api/checkins/run-stream", json={"ids": [free, normal]})
    events = [json.loads(line[5:]) for line in r.text.split("\n\n") if line.startswith("data:")]
    assert events[-1] == {"type": "done", "total": 2, "ok": 1}
    results = {e["id"]: e for e in events if e["type"] == "result"}
    assert results[free]["result"] == "skipped" and results[free]["ok"] is False
    assert (results[free]["state"], results[free]["state_text"]) == ("none", "已跳过")


def test_dashboard_today_failed_ignores_no_entry(client):
    """修复前：/api/dashboard 今日「失败」把 no_entry（平台没有这个动作）算成失败，与签到页「无活动」矛盾。"""
    a1, a2, a3 = add("真失败"), add("没这个动作"), add("没活动")
    record(a1, "failed", back=0, code="")
    record(a2, "no_entry", back=0, detail={"message": "这个平台没有签到接口"})
    record(a3, "inactive", back=0)

    dash = client.get("/api/dashboard").json()["today"]
    board = client.get("/api/checkins/daily").json()["summary"]
    assert dash["failed"] == 1 and board["failed"] == 1
    assert dash["failed"] == board["failed"]
    assert (dash["success"], dash["already"]) == (board["success"], board["already"])

# ---------------------------------------------------------------- 探针（修复前实证，留档用）
# 修复前 /api/dashboard 在「1 条 no_entry + 1 条 failed」时返回 failed=2，而签到页 summary.failed=1、
# no_activity=1；批量签到在 inactive 账号上报「成功1/1」。两处都已在上面的用例里锁住。
