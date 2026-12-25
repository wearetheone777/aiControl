"""口径配套：task_visualization._xhx_block() 透传 streak_source / daily_points_streak。

xhx_tasks.overview() 已逐账号返回 streak_source / checkin_days / daily_points_streak，
但 task_visualization._xhx_block() 的 summary 只透传了 streak_days，导致面板
task-visual.js 无法区分「平台累计打卡」与「本机连领回落」。本测试锁定透传口径。
"""
import json
import os
from datetime import timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

from app import config, db, security  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.services import task_visualization  # noqa: E402


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _add_xhx(alias):
    return db.insert("accounts", {"platform": "xiaohuanxiong", "alias": alias, "status": "active",
                                 "credential_ref": security.encrypt(json.dumps({"cookie": "x"})),
                                 "created_at": db.now()})


def _daily_points(aid, day, status="done"):
    db.insert("xhx_task_records", {"account_id": aid, "run_date": day, "task_key": "daily_points",
                                   "task_name": "每日积分", "status": status, "points": 300,
                                   "message": "", "attempts": 1, "detail_json": "{}",
                                   "started_at": db.now(), "finished_at": db.now(), "updated_at": db.now()})


def _community(aid, day, total_days):
    db.insert("xhx_task_records", {"account_id": aid, "run_date": day, "task_key": "community_checkin",
                                   "task_name": "社区打卡", "status": "done", "points": 0,
                                   "message": "", "attempts": 1,
                                   "detail_json": json.dumps({"total_checkin_days": total_days}),
                                   "started_at": db.now(), "finished_at": db.now(), "updated_at": db.now()})


def test_xhx_block_summary_carries_streak_source_and_daily_points_streak():
    today = config.today()
    # A：有平台累计打卡记录（total_checkin_days=7）+ 本机连续 2 天每日积分
    a = _add_xhx("平台累计号")
    _community(a, today.isoformat(), 7)
    _daily_points(a, today.isoformat())
    _daily_points(a, (today - timedelta(days=1)).isoformat())
    # B：无社区记录，仅本机连续 3 天每日积分
    b = _add_xhx("本机连领号")
    for off in (0, 1, 2):
        _daily_points(b, (today - timedelta(days=off)).isoformat())

    view = task_visualization.overview(platform="xiaohuanxiong")
    block = next(p for p in view["platforms"] if p["key"] == "xiaohuanxiong")
    by_alias = {acct["alias"]: acct for acct in block["accounts"]}

    sa = by_alias["平台累计号"]["summary"]
    assert sa["streak_days"] == 7
    assert sa["streak_source"] == "platform_checkin"
    assert sa["daily_points_streak"] == 2

    sb = by_alias["本机连领号"]["summary"]
    assert sb["streak_days"] == 3
    assert sb["streak_source"] == "local_daily_points"
    assert sb["daily_points_streak"] == 3


def test_xhx_block_summary_defaults_when_no_streak_data():
    today = config.today()
    a = _add_xhx("空号")
    _daily_points(a, today.isoformat(), status="failed")  # 今日未完成，无连领

    view = task_visualization.overview(platform="xiaohuanxiong")
    block = next(p for p in view["platforms"] if p["key"] == "xiaohuanxiong")
    s = block["accounts"][0]["summary"]
    assert s["streak_days"] == 0
    assert s["streak_source"] == "local_daily_points"
    assert s["daily_points_streak"] == 0
