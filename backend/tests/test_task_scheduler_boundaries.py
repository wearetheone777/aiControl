"""条目 1：next_run 边界查证（固化结论）——手动触发不推后 next_run、跨天跨月、时区一致。"""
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


def _task(name="t", cron="0 8 * * *"):
    return db.insert("tasks", {"name": name, "cron": cron, "enabled": 1,
                               "adapter_actions": "[]", "created_at": db.now()})


def test_manual_run_does_not_push_back_next_run():
    tid = _task()
    ts.scheduler.start()
    ts.scheduler.reload()
    before_task = db.one("SELECT next_run FROM tasks WHERE id = ?", (tid,))["next_run"]
    before_job = ts.job_next_run(ts.scheduler.sched.get_job(f"task_{tid}"))
    ts.run_task(tid)
    after_task = db.one("SELECT next_run FROM tasks WHERE id = ?", (tid,))["next_run"]
    after_job = ts.job_next_run(ts.scheduler.sched.get_job(f"task_{tid}"))
    assert after_task == before_task
    assert after_job == before_job
    assert datetime.fromisoformat(after_task) == after_job.replace(tzinfo=None)


def test_cron_boundaries_cross_day_month_and_min_interval():
    assert ts.validate_cron("0 8 * * *").get_next_fire_time(
        None, datetime(2026, 12, 31, 23, 0, tzinfo=config_tz())).replace(tzinfo=None) == datetime(2027, 1, 1, 8, 0)
    assert ts.validate_cron("0 0 1 * *").get_next_fire_time(
        None, datetime(2026, 12, 31, 23, 0, tzinfo=config_tz())).replace(tzinfo=None) == datetime(2027, 1, 1, 0, 0)
    assert ts.validate_cron("59 23 * * *").get_next_fire_time(
        None, datetime(2026, 12, 31, 23, 58, tzinfo=config_tz())).replace(tzinfo=None) == datetime(2026, 12, 31, 23, 59)
    # 最小间隔：每分钟触发，下一分钟就是下一次
    assert ts.validate_cron("* * * * *").get_next_fire_time(
        None, datetime(2026, 12, 25, 10, 0, 30, tzinfo=config_tz())).replace(tzinfo=None) == datetime(2026, 12, 25, 10, 1)


def test_scheduler_timezone_matches_config_timezone():
    trigger = ts.validate_cron("0 8 * * *")
    assert str(trigger.timezone) == config.TIMEZONE
    job = ts.scheduler.sched.add_job(lambda: None, trigger, id="tz_probe")
    try:
        assert str(job.trigger.timezone) == config.TIMEZONE
    finally:
        ts.scheduler.sched.remove_job("tz_probe")


def test_interval_vs_cron_min_gap_is_one_minute():
    """任务只支持 cron 表达式；最小触发间隔为 1 分钟（* * * * *），不带秒级触发。"""
    assert ts.validate_cron("* * * * *").get_next_fire_time(
        None, datetime(2026, 12, 25, 10, 0, 30, tzinfo=config_tz())).replace(tzinfo=None) == datetime(2026, 12, 25, 10, 1)
    with pytest.raises(ValueError):
        ts.validate_cron("")                    # 空表达式被拒绝


def test_non_string_cron_is_rejected_cleanly():
    """脏值（整数 / None / 列表）校验时抛 ValueError，让接口回 422 而不是 500。"""
    for bad in (123, None, ["0 8 * * *"], {"x": 1}):
        with pytest.raises(ValueError):
            ts.validate_cron(bad)


def config_tz():
    from zoneinfo import ZoneInfo
    return ZoneInfo(config.TIMEZONE)
