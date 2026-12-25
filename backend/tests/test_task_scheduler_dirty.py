"""条目 4：脏任务数据容错——脏 retry_at / 脏 cron / 非法或过期 next_run 不得打断整轮调度或 busy loop（回归，先红）。

探针复现：tasks.retry_at 为整数 12345 时 scheduler.reload() 抛
AttributeError: 'int' object has no attribute 'replace'，整轮重载中断。
"""
import os
from datetime import datetime, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest

from app import config, db
from app.db import init_db, reset_data
from app.services import task_service as ts


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    try:
        ts.scheduler.shutdown()
    except Exception:
        pass
    reset_data()


def _task(name, cron="0 8 * * *", enabled=1, **extra):
    return db.insert("tasks", {"name": name, "cron": cron, "enabled": enabled,
                               "adapter_actions": "[]", "created_at": db.now(), **extra})


def test_dirty_integer_retry_at_does_not_break_reload():
    bad = _task("脏补跑", retry_at=12345)
    good = _task("健康任务", cron="0 8 * * *", retry_at="2026-12-25T08:05:00")
    ts.scheduler.start()
    ts.scheduler.reload()          # 修复前抛 AttributeError
    rows = {r["id"]: r for r in db.all("SELECT id, next_run, retry_at FROM tasks")}
    assert rows[bad]["next_run"] is not None and rows[bad]["retry_at"] is None
    assert rows[good]["next_run"] is not None
    ids = {j.id for j in ts.scheduler.sched.get_jobs()}
    assert f"task_{bad}" in ids and f"task_{good}" in ids


def test_dirty_cron_is_skipped_whole_reload_survives():
    bad = _task("坏表达式", cron="not a cron")
    good = _task("正常任务", cron="0 8 * * *")
    ts.scheduler.start()
    ts.scheduler.reload()
    rows = {r["id"]: r for r in db.all("SELECT id, next_run FROM tasks")}
    assert rows[bad]["next_run"] is None
    assert rows[good]["next_run"] is not None
    assert f"task_{bad}" not in {j.id for j in ts.scheduler.sched.get_jobs()}
    assert f"task_{good}" in {j.id for j in ts.scheduler.sched.get_jobs()}
    # 脏 cron 不会进入补跑清单
    assert bad not in ts.missed_tasks(datetime(2026, 12, 25, 9, 0))


def test_dirty_or_stale_next_run_is_recomputed_without_immediate_fire():
    old = _task("过期排期", cron="0 8 * * *", next_run="2000-01-01T00:00:00")
    junk = _task("非法排期", cron="0 8 * * *", next_run="not-a-date")
    empty = _task("空排期", cron="0 8 * * *", next_run=None)
    ts.scheduler.start()
    ts.scheduler.reload()
    now = config.now()
    for tid in (old, junk, empty):
        nxt = datetime.fromisoformat(db.one("SELECT next_run FROM tasks WHERE id = ?", (tid,))["next_run"])
        assert nxt > now, (tid, nxt)
        job = ts.scheduler.sched.get_job(f"task_{tid}")
        assert job is not None and ts.job_next_run(job).replace(tzinfo=None) > now


def test_dirty_last_run_still_allows_catch_up():
    tid = _task("脏 last_run", last_run="坏时间")
    assert tid in ts.missed_tasks(datetime(2026, 12, 25, 9, 0))
