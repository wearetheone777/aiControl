"""凭据健康周报的每周定时存档（2026-12-29，先红后绿）。

为什么要有这批用例：周报本来只是「随时算一次」的只读聚合，答不出「上周到底什么结论」——
今天库里又坏了两张凭据，同一份「上周周报」就会被重算成另一个样子。定时存档要能被信，五件事必须锁死：

  ① 作业默认挂在**每周一 09:00**（cron 是 mon，不是别的日子；留空能单独关掉）；
  ② 存的是**上一个完整自然周**（周一到周日），不是「近 7 天」——跑当天（周一）的事件不许算进上周；
  ③ 上一周**没有任何事件**时也落一条存档（state=empty），面板读出来是「本周无相关事件」的正常态，不是空白；
  ④ 取数失败要写失败态并进未读告警（cred_alert_center 的 SYSTEM_KINDS，去重键含日期），同一天重跑不重复；
  ⑤ 历史周读的是**存档**，不是按当前库重算（改库后存档内容不变，实时预览才跟着变）。

反向验证（③ 的反面）：把「无事件不存档」改回来（state=empty 时不落库）→ ③ 必红。

数据目录 AICTRL_DATA_DIR=backend/tests/.testdata（本工作树独占），不读写用户真实 backend/data。
"""
import json
import os
from datetime import datetime

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app import config, db, security  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.main import app  # noqa: E402
from app.services import (cred_alert_center, credential_weekly, credential_weekly_job,  # noqa: E402
                          job_overview, task_service as ts)
from app.services import settings as st  # noqa: E402

#: 固定「现在」：2027-01-04 是**周一** 09:00，正是这个作业该跑的时刻。
NOW = datetime(2027, 1, 4, 9, 0, 0)
#: 要存档的那一周 = 上一个完整自然周：2026-12-28（周一）~ 2027-01-03（周日）
WEEK_START, WEEK_END = "2026-12-28", "2027-01-03"
#: 再往前一周（周报里的「上周」那一列）：2026-12-21 ~ 2026-12-27
PREV_START, PREV_END = "2026-12-21", "2026-12-27"


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(config, "SECRET_KEY_PATH", tmp_path / "data" / ".secret.key")
    monkeypatch.setattr(config, "now", lambda: NOW)
    security._fernet.cache_clear()
    init_db()
    reset_data()
    job_overview.reset()
    yield
    reset_data()
    job_overview.reset()
    security._fernet.cache_clear()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        reset_data()
        yield c


def add(alias, platform="loomy", status="expired"):
    """一个账号（状态 expired 只为让「需处理清单」有东西可看，周报的计数只看台账）。"""
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": status,
                                  "credential_ref": "", "created_at": db.now()})


def alert(account_id, kind, day, alias="", platform="loomy"):
    """往逐日台账里写一条事件行（周报只读这张表）。"""
    return db.insert("cred_alerts", {"account_id": account_id, "kind": kind, "event_date": str(day),
                                     "alias": alias, "platform": platform, "reason": "",
                                     "reason_code": "", "seen_at": db.now(), "updated_at": db.now()})


def archive_rows():
    return db.all("SELECT * FROM cred_weekly_runs ORDER BY id")


# ================================================ ① 作业注册：每周一 09:00，可单独关掉
def test_job_registered_monday_0900_and_can_be_disabled():
    sched = ts.Scheduler()
    sched.start()
    try:
        sched.reload()                                       # 生产由 main 启动时 reload
        ids = [job.id for job in sched.sched.get_jobs()]
        assert "cred_weekly" in ids, ids                     # 默认就排上了，不用手工开
        assert st.cred_weekly_time() == (9, 0)               # 默认 09:00
        job = next(job for job in sched.sched.get_jobs() if job.id == "cred_weekly")
        assert str(job.trigger) == "cron[day_of_week='mon', hour='9', minute='0']", str(job.trigger)
        nxt = job.next_run_time
        assert nxt.weekday() == 0 and (nxt.hour, nxt.minute) == (9, 0), nxt   # 落在周一 09:00
        assert credential_weekly_job.WEEKDAY == 0
        assert job_overview.SYSTEM_LABELS.get("cred_weekly"), "作业区要有人话名字，不是裸 id"
        assert credential_weekly_job.enabled() == (True, "")

        # 时间留空 = 用户单独关掉这个作业（其它作业照旧）
        st.update({"cred_weekly_time": ""})
        sched.reload()
        assert all(job.id != "cred_weekly" for job in sched.sched.get_jobs())
        assert any(job.id == "auto_backup" for job in sched.sched.get_jobs())
        assert credential_weekly_job.enabled() == (False, "周报存档时间留空（单独关闭）")
    finally:
        sched.shutdown()


# ================================================ ② 存的是上一个完整自然周，不是近 7 天
def test_archives_previous_complete_natural_week_not_last_7_days():
    monday_in = add("周一事件")
    alert(monday_in, "expired", WEEK_START, "周一事件")            # 周界第一天：属于上一周
    thursday_in = add("周四事件")
    alert(thursday_in, "no_session", "2026-12-31", "周四事件")      # 周内
    prev_week = add("再上周")
    alert(prev_week, "expired", PREV_START, "再上周")              # 再往前一周：只进「上周」那一列
    run_day = add("跑当天")
    alert(run_day, "expired", "2027-01-04", "跑当天")              # 跑当天：不属于上一周

    out = credential_weekly_job.run("manual", now=NOW)
    assert out["state"] == "ok" and out["ok"] is True
    assert (out["week_start"], out["week_end"]) == (WEEK_START, WEEK_END)

    row = archive_rows()[-1]
    assert (row["week_start"], row["week_end"]) == (WEEK_START, WEEK_END)
    report = json.loads(row["report_json"])
    assert (report["week"]["start"], report["week"]["end"]) == (WEEK_START, WEEK_END)
    assert report["week"]["open"] is False                       # 完整周，不是「周一到今天」
    dead = report["compare"]["dead"]
    assert dead["this"] == 2, dead                               # 周一 + 周四
    assert dead["last"] == 1, dead                               # 再上周一条
    ids = [item["account_id"] for item in dead["accounts"]]
    assert monday_in in ids and thursday_in in ids
    assert run_day not in ids, "跑当天(周一)的事件不能算进上一周——那就成「近 7 天」了"
    assert prev_week not in ids
    # Markdown 里的周区间也是完整自然周
    assert "12-28 至 01-03" in row["markdown"], row["markdown"][:120]


# ================================================ ③ 无事件周也存档，面板读得到（正常态）
def test_empty_week_is_archived_and_readable_on_panel(client):
    out = credential_weekly_job.run("scheduled", now=NOW)
    assert out["state"] == "empty" and out["no_events"] is True
    assert "本周无相关事件" in out["message"], out["message"]

    rows = archive_rows()
    assert len(rows) == 1, "上一周没有事件也必须留一条存档，不能跳过"
    assert rows[0]["state"] == "empty" and int(rows[0]["no_events"]) == 1
    assert rows[0]["markdown"].strip(), "存档里要有正文，面板才不是空白"

    body = client.get("/api/credentials/weekly", params={"archived": WEEK_START}).json()
    assert body["source"] == "archive" and body["state"] == "empty"
    assert body["no_events"] is True and body["blocks"]["no_events"] is True
    assert "本周无相关事件" in body["markdown"]
    assert "周一至今天" not in body["markdown"], "存档的是一整个自然周，不该写「到今天」"
    assert body["headline"].strip(), "正常态也要有一句话结论，不是空串"
    assert body["state_label"], body["state_label"]
    # 历史周清单里能看见这一条
    hist = client.get("/api/credentials/weekly/history").json()
    assert hist["items"] and hist["items"][0]["week_start"] == WEEK_START
    assert hist["items"][0]["state"] == "empty"


# ================================================ ④ 失败写失败态 + 未读告警，同日不重复
def test_failure_writes_failed_state_and_single_unread_alert(monkeypatch, client):
    original = credential_weekly.collect

    def boom(now=None):
        raise RuntimeError("cred_alerts 读不出来")

    monkeypatch.setattr(credential_weekly, "collect", boom)
    first = credential_weekly_job.run("scheduled", now=NOW)
    second = credential_weekly_job.run("scheduled", now=NOW)          # 同一天重跑
    assert first["state"] == "failed" and first["ok"] is False
    assert second["state"] == "failed"

    rows = archive_rows()
    assert len(rows) == 1, "同一周重跑是覆盖，不是堆两条"
    assert rows[0]["state"] == "failed" and rows[0]["conclusion"] == "error"
    assert "周报生成失败" in rows[0]["message"]

    alerts = db.all("SELECT * FROM cred_alerts WHERE kind = ?", (credential_weekly_job.ALERT_FAILED,))
    assert len(alerts) == 1, "同一天同一类只算一条未读（去重键含日期）"
    assert alerts[0]["read_at"] is None and alerts[0]["event_date"] == "2027-01-04"
    assert credential_weekly_job.ALERT_FAILED in cred_alert_center.SYSTEM_KINDS
    summary = cred_alert_center.summary(now=NOW, sync=False)
    assert summary["kinds"].get(credential_weekly_job.ALERT_FAILED) == 1

    # 结论转好 → 那条未读被归档（不让角标一直挂着）
    monkeypatch.setattr(credential_weekly, "collect", original)
    third = credential_weekly_job.run("scheduled", now=NOW)
    assert third["state"] in ("ok", "empty")
    assert third["alert"].get("archived") == 1
    assert cred_alert_center.summary(now=NOW, sync=False)["kinds"].get(
        credential_weekly_job.ALERT_FAILED, 0) == 0


# ================================================ ⑤ 历史周读存档，不重算
def test_history_week_reads_archive_not_recompute(client):
    first_account = add("甲")
    alert(first_account, "expired", "2026-12-30", "甲")
    credential_weekly_job.run("scheduled", now=NOW)

    before = client.get("/api/credentials/weekly", params={"archived": WEEK_START}).json()
    assert before["source"] == "archive"
    assert before["blocks"]["compare"]["dead"]["this"] == 1

    # 改库：清掉台账，换成同一周的另外三批事件。若历史周是「现算」的，结论必然跟着变。
    db.execute("DELETE FROM cred_alerts")
    for alias, day in (("乙", "2026-12-29"), ("丙", "2026-12-30"), ("丁", "2026-12-31")):
        account = add(alias)
        alert(account, "expired", day, alias)

    again = client.get("/api/credentials/weekly", params={"archived": WEEK_START}).json()
    assert again["markdown"] == before["markdown"], "历史周应读存档：改库不该改写已存档的周报"
    assert again["blocks"]["compare"]["dead"]["this"] == 1
    assert again["generated_at"] == before["generated_at"]

    # 对照组：实时预览（上周视图）确实跟着库里变了 —— 证明上面那份是存档，不是同一条路重算
    live = client.get("/api/credentials/weekly",
                      params={"week": "this", "at": "2027-01-03T23:59:59"}).json()
    assert live["source"] == "live"
    assert live["blocks"]["compare"]["dead"]["this"] == 3
    assert live["markdown"] != again["markdown"]


# ================================================ 附带：保留最近 N 周（默认 12）
def test_archives_keep_only_recent_weeks():
    assert credential_weekly_job.KEEP_DEFAULT == 12
    # 连续三周各跑一次（每次存的都是它自己那一周的前一个完整自然周）
    runs = (datetime(2026, 12, 21, 9, 0, 0),      # → 12-14 ~ 12-20
            datetime(2026, 12, 28, 9, 0, 0),      # → 12-21 ~ 12-27
            NOW)                                  # → 12-28 ~ 01-03
    for now in runs:
        credential_weekly_job.run("manual", now=now, keep=2)
    rows = archive_rows()
    assert len(rows) == 2, [row["week_start"] for row in rows]
    assert sorted(row["week_start"] for row in rows) == ["2026-12-21", WEEK_START]   # 最近两周还在
