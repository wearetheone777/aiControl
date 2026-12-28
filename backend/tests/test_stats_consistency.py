"""两个统计口径的回归：①「今天没签成」只有一个定义（单一真源 checkin_tally），②签到耗时只算执行段。

背景（2026-12-28 真实界面验收）：
  ① 同一页三处「今天没签成」不一致——健康摘要 1、统计卡 2、待办 5。根因是三处各写一套 SQL 与
     分类：checkin_quality 不含已删除账号；/api/dashboard 的 SQL 含已删除账号；待办把
     inactive / unsupported / no_session 全算成「没签成」。
  ② 「平均耗时 42794.9 秒 / P95 76404.9 秒」——checkin_records.started_at → finished_at 是
     「当天第一次尝试开始 → 最后一次写入」，排队与重试等待全在里面。

本文件的用例锁住修复后的口径：
  ① 三处（/api/dashboard、/api/health/report、/api/dashboard/todos）对同一份 fixture 给同一组数；
  ② 回收站 / 在册但非启用的账号单独计数，字段名与文案都写明「不计入」；
  ③ 含长排队（11 小时 55 分）的样本不拉高平均耗时与 P95；
  ④ 没记录执行耗时（旧记录）→ avg / p95 返回 null，并说明「未记录执行耗时」。
"""
import json
import os
from datetime import datetime, timedelta

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata"))
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import checkin_tally

NOW = datetime(2026, 12, 28, 9, 0)
TODAY = NOW.date().isoformat()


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


def add(alias, *, platform="doubao", status="active", cred=None):
    ref = security.encrypt(json.dumps(cred, ensure_ascii=False)) if cred else ""
    return int(db.insert("accounts", {"platform": platform, "alias": alias, "status": status,
                                       "created_at": db.now(), "credential_ref": ref}))


def record(account_id, result, *, code="", detail=None, gained=0,
           started=None, finished=None):
    """一条今天的签到记录；起止时间默认造一对「排队 11 小时 55 分」的极端值。"""
    return db.insert("checkin_records", {
        "account_id": int(account_id), "checkin_date": TODAY, "result": result,
        "gained_points": gained, "points_before": 0, "points_after": 0, "streak_days": 0,
        "detail_json": json.dumps(detail or {}, ensure_ascii=False),
        "started_at": started or (TODAY + " 00:05:00"),
        "finished_at": finished or (TODAY + " 12:00:00"),
        "attempts": 1, "code": code, "channel": "http"})


def seed_mixed_day():
    """一天里把五种结论 + 三种账号状态摆齐：三处都读这一份 fixture。"""
    ids = {"ok": add("签成的"), "failed": add("真失败"), "no_session": add("登录失效"),
           "inactive": add("平台没活动"), "unsupported": add("平台不支持"),
           "cooldown": add("等补跑"), "not_run": add("没跑"),
           "disabled": add("停用的", status="disabled"),
           "expired": add("已失效的", status="expired"),
           "deleted": add("回收站的", status="deleted")}
    record(ids["ok"], "ok", gained=30)
    record(ids["failed"], "failed")
    record(ids["no_session"], "no_session")
    record(ids["inactive"], "inactive")
    record(ids["unsupported"], "unsupported")
    record(ids["cooldown"], "cooldown")
    record(ids["disabled"], "failed")
    record(ids["expired"], "no_session")
    record(ids["deleted"], "failed")
    return ids


def add_checkin_task():
    """一条今天已经跑过的签到任务（待办里的「还没有签到结论」只在任务跑过 / 到点时才报）。"""
    return db.insert("tasks", {"name": "每日签到", "cron": "0 8 * * *", "enabled": 1,
                                "adapter_actions": json.dumps([{"platform": "all", "action": "checkin"}]),
                                "created_at": db.now(), "last_run": db.now(),
                                "options_json": "{}"})


# ---------------------------------------------------------------- ① 单一真源

def test_tally_partitions_every_account_exactly_once(client):
    """单一真源自己的账：五类结论之和 = 账号数，分类之间不重不漏。"""
    seed_mixed_day()
    t = checkin_tally.day(TODAY)
    active = t["active"]

    assert t["scope"] == "active" and "在册且启用" in t["scope_label"]
    assert t["accounts"] == {"active": 7, "inactive": 2, "deleted": 1, "in_book": 9}
    assert (active["ok"], active["already"], active["signed"]) == (1, 0, 1)
    # 真失败 = failed + no_session；cooldown 与平台无签到活动都不算失败
    assert (active["failed"], active["retrying"], active["no_activity"]) == (2, 1, 2)
    assert active["not_run"] == 1 and active["accounts"] == 7
    assert active["concluded"] == 6
    assert active["concluded_not_signed"] == 5           # 2 + 1 + 2
    assert active["not_succeeded"] == 6                  # 5 + 1（未开始）
    assert active["signed"] + active["not_succeeded"] == active["accounts"]
    assert active["failed_by_result"] == {"failed": 1, "no_session": 1}
    assert [a["account_id"] for a in active["not_run_accounts"]] == [int(
        db.scalar("SELECT id FROM accounts WHERE alias = '没跑'"))]


def test_three_places_report_the_same_numbers(client):
    """①：总览统计卡 / 体检的「今天」一行 / 待办的「今天没签成」是同一组数字。"""
    seed_mixed_day()
    add_checkin_task()
    tally = checkin_tally.day(TODAY)["active"]

    dash = client.get("/api/dashboard").json()["today"]
    section = client.get("/api/health/report").json()["report"]["sections"]["checkin"]
    today_stats = section["stats"]["today"]
    todos = {item["key"]: item for item in client.get("/api/dashboard/todos").json()["items"]}

    for key in ("accounts", "signed", "failed", "retrying", "no_activity", "not_run",
                "concluded_not_signed", "not_succeeded"):
        assert dash[key] == tally[key] == today_stats[key], key

    # 待办「今天没签成」用的就是 concluded_not_signed，文案里分项逐项对得上
    assert todos["checkin_failed"]["count"] == tally["concluded_not_signed"] == 5
    assert "未成功 5（失败 2、等补跑 1、平台无签到活动 2）" in todos["checkin_failed"]["detail"]
    assert todos["checkin_failed"]["title"] == "5 个账号今天没签成"
    # 「未开始」是另一个待办项：不同集合，不重复计同一个账号
    assert todos["not_run"]["count"] == tally["not_run"] == 1
    # 体检的「今天」一行文字也带同样的数字
    assert f"没签成 {tally['concluded_not_signed']}" in section["conclusion"]
    assert f"已签 {tally['signed']}" in section["conclusion"]


def test_quality_window_agrees_on_the_same_fixture(client):
    """同一份 fixture 上，窗口口径（在册，含停用 / 失效）与今天口径只差那两个桶。"""
    seed_mixed_day()
    tally = checkin_tally.day(TODAY)
    summary = client.get("/api/checkins/quality", params={"days": 1}).json()["summary"]

    # 窗口把在册（非回收站）的账号都算上：今天口径 + 在册但非启用
    assert summary["signed"] == tally["active"]["signed"] + tally["inactive"]["signed"]
    assert summary["failed"] == tally["active"]["failed"] + tally["inactive"]["failed"]
    # cooldown 单列在 retrying：不算失败，但仍留在分母里
    assert summary["retrying"] == tally["active"]["retrying"] + tally["inactive"]["retrying"]
    assert summary["no_activity"] == tally["active"]["no_activity"] + tally["inactive"]["no_activity"]
    assert summary["records"] == (summary["success"] + summary["already"] + summary["failed"]
                                   + summary["retrying"] + summary["no_activity"])
    # 回收站那条记录只在 excluded 里出现
    assert summary["records"] == tally["accounts"]["in_book"] - tally["active"]["not_run"] \
        - tally["inactive"]["not_run"]


# ---------------------------------------------------------------- ② 回收站 / 非启用单列

def test_deleted_and_disabled_accounts_are_named_and_excluded(client):
    """②：回收站与在册但非启用的账号单独计数，字段名和文案都写明「不计入」。"""
    seed_mixed_day()
    add_checkin_task()
    dash = client.get("/api/dashboard").json()["today"]

    # 回收站那条失败不进「今日失败」，另有一个明确字段承接
    assert dash["failed"] == 2
    assert (dash["deleted"]["accounts"], dash["deleted"]["failed"]) == (1, 1)
    assert (dash["inactive"]["accounts"], dash["inactive"]["failed"]) == (2, 2)
    assert dash["inactive"]["not_succeeded"] == 2
    # 大盘不给逐账号清单（30 秒刷一次，不背别名）
    assert "not_run_accounts" not in dash["deleted"]

    detail = {i["key"]: i for i in client.get("/api/dashboard/todos").json()["items"]}[
        "checkin_failed"]["detail"]
    assert "回收站 1 个账号今天有记录，单独计数、不计入" in detail

    section = client.get("/api/health/report").json()["report"]["sections"]["checkin"]
    assert section["stats"]["today"]["deleted_records"] == 1
    assert section["stats"]["today"]["inactive_accounts"] == 2
    assert "回收站 1 个账号今天有记录不计入" in section["conclusion"]


# ---------------------------------------------------------------- ③ 耗时只算执行段

def test_duration_ignores_long_queue_time(client):
    """③：排队 11 小时 55 分的样本不拉高平均耗时与 P95（旧口径会得到 42900000ms）。"""
    a = add("长排队的")
    record(a, "ok", detail={"exec_ms": 1200})
    b = add("另一个")
    record(b, "ok", detail={"exec_ms": 3500})

    dur = client.get("/api/checkins/quality", params={"days": 1}).json()["summary"]["duration"]
    assert dur["samples"] == 2 and dur["available"] is True
    assert dur["avg_ms"] == 2350.0 and dur["p95_ms"] == 3500.0
    assert dur["source"] == "detail.exec_ms"
    # 起止区间是 (12:00 - 00:05) = 715 分钟 = 42900000ms：旧口径会直接把它当单次耗时，
    # 平均值比现在大三个数量级；只算执行段时它一个毫秒都不进来。
    queue_span_ms = ((12 * 60) - 5) * 60 * 1000
    assert queue_span_ms > dur["avg_ms"] * 1000


def test_retry_wait_is_not_execution_time(client, clock, monkeypatch):
    """③（端到端）：第一次失败、退避 60 秒后重试成功——起止区间含等待，exec_ms 不含。"""
    from app.services import checkin_service as cs

    waited = {"seconds": 0}

    def slow_sleep(seconds):
        # 退避真的「过去」60 秒（时钟跟着走），但那是等待，不是执行
        waited["seconds"] += int(seconds)
        clock["t"] = clock["t"] + timedelta(seconds=int(seconds))

    monkeypatch.setattr(cs, "_sleep", slow_sleep)
    # mock 凭据 + fail：第一次返回 failed（无 code，属可重试的临时失败）→ 退避后再试
    aid = add("要重试的", platform="doubao", cred={"points": 10, "mock": True, "fail": True})
    cs.run_checkin(aid)

    row = db.one("SELECT * FROM checkin_records WHERE account_id = ?", (aid,))
    detail = json.loads(row["detail_json"])
    span = (datetime.fromisoformat(str(row["finished_at"]).replace(" ", "T"))
            - datetime.fromisoformat(str(row["started_at"]).replace(" ", "T"))).total_seconds()
    assert waited["seconds"] > 0                      # 真的等过（起止区间里含等待）
    assert span >= waited["seconds"]                  # started_at → finished_at 把等待算进去了
    assert isinstance(detail.get("exec_ms"), int) and detail["exec_ms"] < 10000
    assert detail["exec_ms"] < span * 1000            # 执行耗时远小于含等待的区间
    assert detail["attempts_log"][-1]["ms"] == detail["exec_ms"]

    # 演示账号（mock 凭据）不进质量报表（与账号健康同一份名单），所以这一段只看记录本身；
    # 报表侧的样本口径由 test_duration_ignores_long_queue_time / _returns_null 锁住
    dur = client.get("/api/checkins/quality", params={"days": 1}).json()["summary"]["duration"]
    assert dur["samples"] == 0 and dur["missing"] == 0


def test_checkin_record_carries_exec_ms(client):
    """落库时就写执行耗时：质量报表的样本只认这一个字段。"""
    from app.services import checkin_service as cs

    aid = add("正常的", platform="doubao", cred={"points": 100, "mock": True})
    cs.run_checkin(aid)
    row = db.one("SELECT * FROM checkin_records WHERE account_id = ?", (aid,))
    detail = json.loads(row["detail_json"])
    assert isinstance(detail.get("exec_ms"), int) and detail["exec_ms"] >= 0
    assert detail["attempts_log"][-1]["ms"] == detail["exec_ms"]


# ---------------------------------------------------------------- ④ 没记录 → null

def test_duration_returns_null_when_not_recorded(client):
    """④：旧记录只有 started_at / finished_at → avg / p95 为 null，并写明「未记录执行耗时」。"""
    a = add("旧记录的")
    record(a, "ok")                                   # 有起止时间（含 11 小时 55 分排队），没有 exec_ms

    dur = client.get("/api/checkins/quality", params={"days": 1}).json()["summary"]["duration"]
    assert dur["samples"] == 0 and dur["missing"] == 1
    assert dur["avg_ms"] is None and dur["p95_ms"] is None and dur["available"] is False
    assert "未记录执行耗时" in dur["note"]
    assert dur["source"] == "detail.exec_ms"

    section = client.get("/api/health/report").json()["report"]["sections"]["checkin"]
    assert section["stats"]["avg_ms"] is None and section["stats"]["p95_ms"] is None
    assert section["stats"]["duration_samples"] == 0 and section["stats"]["duration_missing"] == 1
    assert section["stats"]["duration_source"] == "detail.exec_ms"
