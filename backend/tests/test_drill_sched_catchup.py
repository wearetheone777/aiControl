"""每日 03:45 备份演练「启动补跑」链路（本批：drill-sched，先红后绿）。

背景（2026-12-29 台账核查）：
  run.log 里 03:30 自动备份、03:43 告警都正常，但 backup_drill_runs 当天只有 3 条 manual，
  03:45 那一条既无台账也无日志。根因是 196ef79 在 08:09 才落地、09:28 重启后才生效，
  且 CronTrigger 不补跑；但即使功能已上线，桌面端 03:45 没开机（或正卡在重启窗口）时
  同样会静默漏跑——自动备份有 backup_check 启动补跑，演练当时没有对应补跑链路。

本文件锁定补跑口径（03:45 时间点不变，只补「错过后启动补跑」）：
1) due(catch_up) 只在「今天 03:45 已过、且今天 / 昨天没有 scheduled 结论」时为真；
2) 补跑产出 trigger='catch_up' 的台账行，失败也留痕，同一天重复启动不重复补；
3) 调度器启动后挂一次性 drill_check 作业，走主实例选举，不进可见作业清单；
4) 多用户（29 个账号）下补跑仍按设备级配置注册，不受 owner 作用域过滤。
"""
import os
from datetime import datetime, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import backup_drill_job, backup_service, job_overview, settings as st
from app.services import task_service as ts


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(config, "SECRET_KEY_PATH", tmp_path / "data" / ".secret.key")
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
        job_overview.reset()
        yield c


def _clock(monkeypatch, stamp: datetime):
    monkeypatch.setattr(config, "now", lambda: stamp)
    return stamp


def _seed():
    account = db.insert("accounts", {"platform": "doubao", "alias": "补跑号", "status": "active",
                                     "credential_ref": "", "created_at": db.now()})
    db.insert("checkin_records", {"account_id": account, "checkin_date": "2026-12-29", "result": "ok",
                                  "gained_points": 10, "points_before": 0, "points_after": 10,
                                  "streak_days": 1, "attempts": 1, "code": "", "channel": "http",
                                  "detail_json": "{}", "started_at": db.now(), "finished_at": db.now()})


def _scheduled_rows():
    return db.all("SELECT * FROM backup_drill_runs WHERE trigger IN ('scheduled', 'catch_up') ORDER BY id")


def _backup(stamp="2026-12-29T03:30:00"):
    return backup_service.write_auto_backup(stamp)["filename"]


# ① 03:45 时间点不变；作业仍注册在 03:45，另有一次性 drill_check 启动补跑入口（内部作业）
def test_cron_time_unchanged_and_startup_check_registered(client):
    st.update({"backup_drill_time": "03:45"})
    jobs = {job.id: job for job in ts.scheduler.sched.get_jobs()}
    assert "backup_drill" in jobs, jobs
    assert str(jobs["backup_drill"].trigger) == "cron[hour='3', minute='45']"
    assert "drill_check" in jobs, jobs
    assert ts.is_internal_job("drill_check") is True
    assert "drill_check" not in {j["id"] for j in job_overview.overview()["jobs"]}
    # 关闭演练时补跑检查也不留
    st.update({"backup_drill_time": ""})
    with TestClient(app):
        ids = {job.id for job in ts.scheduler.sched.get_jobs()}
        assert "backup_drill" not in ids and "drill_check" not in ids
    assert backup_drill_job.enabled() == (False, "备份演练时间留空（单独关闭）")


# ② 03:45 没开机 / 重启错过：09:28 启动补跑，产出 catch_up 结论，重复启动不重复补
def test_startup_catch_up_after_missed_0345(monkeypatch, client):
    _clock(monkeypatch, datetime(2026, 12, 29, 3, 30))
    _seed()
    name = _backup()
    # 03:45 服务不在，没留下任何 scheduled 记录（手动演练不算定时）
    _clock(monkeypatch, datetime(2026, 12, 29, 9, 42, 39))
    assert client.post("/api/backup/drill", json={"file": name}).status_code == 200
    assert _scheduled_rows() == []

    _clock(monkeypatch, datetime(2026, 12, 29, 9, 43, 0))
    decision, reason = backup_drill_job.due()
    assert decision is True, reason
    out = backup_drill_job.catch_up()
    assert out["ran"] is True and out["ok"] is True, out
    assert out["trigger"] == "catch_up"
    rows = _scheduled_rows()
    assert len(rows) == 1 and rows[0]["trigger"] == "catch_up"
    assert rows[0]["file_name"] == name
    assert rows[0]["run_date"] == "2026-12-29"

    # 同一天再启动（或改设置触发 reload）不重复补
    assert backup_drill_job.due() == (False, backup_drill_job.due()[1])
    again = backup_drill_job.catch_up()
    assert again["ran"] is False
    assert len(_scheduled_rows()) == 1


# ③ 03:45 已按时跑过 → 启动后不补；03:45 之前开机也不抢跑
def test_no_catch_up_when_on_time_or_before_time(monkeypatch):
    _clock(monkeypatch, datetime(2026, 12, 29, 3, 30))
    _seed()
    _backup()
    assert backup_drill_job.due() == (False, backup_drill_job.due()[1])
    assert backup_drill_job.catch_up()["ran"] is False

    # 03:45 定时跑过
    _clock(monkeypatch, datetime(2026, 12, 29, 3, 45))
    out = backup_drill_job.scheduled_run()
    assert out["ok"] is True, out
    _clock(monkeypatch, datetime(2026, 12, 29, 9, 28))
    assert backup_drill_job.due() == (False, backup_drill_job.due()[1])
    assert backup_drill_job.catch_up()["ran"] is False
    assert len(_scheduled_rows()) == 1


# ④ 补跑失败也要留台账（宁可 degraded / failed 也要有痕迹），且同一天不反复补
def test_catch_up_failure_leaves_ledger(monkeypatch):
    _clock(monkeypatch, datetime(2026, 12, 29, 3, 30))
    _seed()
    _backup()
    _clock(monkeypatch, datetime(2026, 12, 29, 9, 28))

    def boom(*args, **kwargs):
        raise RuntimeError("演练子进程起不来")

    monkeypatch.setattr(backup_drill_job, "run_drill", boom)
    out = backup_drill_job.catch_up()
    assert out["ran"] is True and out["ok"] is False, out
    rows = _scheduled_rows()
    assert len(rows) == 1 and rows[0]["state"] == "failed" and rows[0]["conclusion"] == "error"
    assert backup_drill_job.catch_up()["ran"] is False


# ⑤ dispatch through the scheduler one-shot job + leader election
def test_scheduler_drill_check_job_respects_leader(monkeypatch):
    _clock(monkeypatch, datetime(2026, 12, 29, 3, 30))
    _seed()
    _backup()
    _clock(monkeypatch, datetime(2026, 12, 29, 9, 28))
    called = []
    monkeypatch.setattr(backup_drill_job, "catch_up", lambda: called.append(1) or {"ran": True})
    leader = ts.Scheduler()
    follower = ts.Scheduler()
    try:
        assert leader._try_become_leader() is True
        assert follower._try_become_leader() is False
        leader._drill_check_job()
        follower._drill_check_job()
        assert called == [1]                       # 只有主实例补了一次
    finally:
        leader._release_leader_lock()
        follower._release_leader_lock()


# ⑥ 多用户（29 个账号）下作业按设备级配置注册，补跑不受 owner 作用域过滤
def test_multi_user_device_scope_does_not_skip_drill(monkeypatch, client):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    _clock(monkeypatch, datetime(2026, 12, 29, 3, 30))
    _seed()
    _backup()
    _clock(monkeypatch, datetime(2026, 12, 29, 9, 28))
    with db.owner_scope(7, write_owner=7):
        jobs = {j["id"] for j in job_overview.overview()["jobs"]}
        assert "backup_drill" in jobs
        out = backup_drill_job.catch_up()
    assert out["ran"] is True and out["ok"] is True, out
    assert len(_scheduled_rows()) == 1
