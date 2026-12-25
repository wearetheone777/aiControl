"""条目 2：错过补跑（catch-up）边界——多天停机只补一次、宽限期内跨午夜补一次（回归，先红）。"""
import os
from datetime import datetime

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest

from app import db
from app.db import init_db, reset_data
from app.services import task_service as ts


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _task(name, cron, enabled=1, **extra):
    return db.insert("tasks", {"name": name, "cron": cron, "enabled": enabled,
                               "adapter_actions": "[]", "created_at": db.now(), **extra})


def test_catch_up_across_midnight_within_grace():
    """23:00 的任务，次日 00:30 才开机（错过 1.5 小时，远小于 20 小时宽限）：应补一次。
    修复前扫描从当天 00:00 开始，昨天的 23:00 永远看不到。"""
    tid = _task("夜间任务", "0 23 * * *", last_run="2026-12-24T23:00:00")
    assert ts.missed_tasks(datetime(2026, 12, 26, 0, 30)) == [tid]


def test_catch_up_still_skips_when_already_ran_after_the_fire_point():
    tid = _task("夜间任务", "0 23 * * *", last_run="2026-12-25T23:00:30")
    assert ts.missed_tasks(datetime(2026, 12, 26, 0, 30)) == []


def test_multi_day_downtime_only_runs_once_not_storm():
    """停机 3 天的每小时任务：恢复后只补一次，不会把 72 个点全补一遍。"""
    tid = _task("每小时", "0 * * * *", last_run="2026-12-22T09:00:00")
    due = ts.missed_tasks(datetime(2026, 12, 25, 10, 30))
    assert due == [tid]


def test_fire_point_beyond_grace_is_not_caught():
    """23:00 的任务，次日 20:00 才开机（已过 21 小时 > 20 小时宽限）：不补。"""
    tid = _task("夜间任务", "0 23 * * *", last_run="2026-12-24T23:00:00")
    assert ts.missed_tasks(datetime(2026, 12, 26, 20, 0)) == []


def test_disabled_task_is_never_caught_and_re_enable_only_catches_latest_point():
    tid = _task("停用任务", "0 8 * * *", enabled=0, last_run="2026-12-20T08:00:00")
    assert ts.missed_tasks(datetime(2026, 12, 25, 9, 0)) == []
    db.update("tasks", tid, {"enabled": 1})
    due = ts.missed_tasks(datetime(2026, 12, 25, 9, 0))
    assert due == [tid]          # 只补最近一次（今天 08:00），不会补停用那几天的点
