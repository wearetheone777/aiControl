"""F22 日报增强：近 7 天积分进出 / 最长连登 / 下次任务与等待补跑。"""
import os
from datetime import timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest

from app import config, db, security
from app.db import init_db, reset_data
from app.services import notifier


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _account(alias="号", platform="workbuddy", status="active"):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": status,
                                  "credential_ref": security.encrypt('{"mock": true}'), "created_at": db.now()})


def _ledger(aid, ts, change, reason="signin"):
    db.insert("point_ledgers", {"account_id": aid, "ts": ts, "change": change,
                                "balance_after": 100, "reason": reason})


def _checkin(aid, date_iso, streak=1, result="ok"):
    db.insert("checkin_records", {"account_id": aid, "checkin_date": date_iso, "result": result,
                                  "gained_points": 0, "points_before": 0, "points_after": 0,
                                  "streak_days": streak, "detail_json": "{}",
                                  "started_at": db.now(), "finished_at": db.now()})


def _task(name, enabled=1, next_run=None, retry_at=None):
    return db.insert("tasks", {"name": name, "cron": "0 8 * * *", "enabled": enabled,
                               "adapter_actions": "[]", "created_at": db.now(),
                               "next_run": next_run, "retry_at": retry_at})


def _plain():
    return notifier.plain(notifier.report_message())


def test_report_adds_7day_points_streak_and_next_task():
    a = _account("连登号")
    today = config.today()
    today_iso = today.isoformat()
    _ledger(a, today_iso + "T08:00:00", 10, "signin")
    _ledger(a, (today - timedelta(days=2)).isoformat() + "T09:00:00", 5, "growth")
    _ledger(a, (today - timedelta(days=3)).isoformat() + "T10:00:00", -3, "expire")
    _ledger(a, (today - timedelta(days=10)).isoformat() + "T10:00:00", 100, "signin")   # 窗口外不算
    _checkin(a, today_iso, streak=12)
    now = config.now()
    soon = (now + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S")
    later = (now + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
    _task("早间任务", next_run=soon)
    _task("更晚的任务", next_run=later)
    _task("停用任务", enabled=0, next_run=(now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S"))

    text = _plain()
    assert "近 7 天积分：获得 +15、消耗 -3，净 +12" in text
    assert "最长连登：连登号 连续 12 天" in text
    stamp = f"{soon[5:10]} {soon[11:16]}"
    assert f"下次任务：早间任务 · {stamp}" in text
    assert "停用任务" not in text and "更晚的任务" not in text


def test_report_skips_optional_lines_when_no_data():
    a = _account("新号")
    _checkin(a, config.today().isoformat(), streak=1)
    text = _plain()
    assert "近 7 天积分" not in text
    assert "最长连登" not in text              # 1 天不算连登
    assert "下次任务" not in text and "等待补跑" not in text
    assert "一切正常，没有需要处理的事项。" in text


def test_report_prefers_waiting_retry_over_later_next_run():
    now = config.now()
    soon = (now + timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%S")
    later = (now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S")
    _task("等补跑的任务", next_run=later, retry_at=soon)
    text = _plain()
    stamp = f"{soon[5:10]} {soon[11:16]}"
    assert f"等待补跑：等补跑的任务 · {stamp}" in text and "下次任务" not in text


def test_report_ignores_yesterday_streak_for_longest_streak_line():
    a = _account("昨天的号")
    yesterday = (config.today() - timedelta(days=1)).isoformat()
    _checkin(a, yesterday, streak=30)
    text = _plain()
    assert "最长连登" not in text


def test_report_message_is_owner_scoped_in_multi_mode(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    today = config.today().isoformat()

    def acct(alias, owner):
        return db.insert("accounts", {"platform": "workbuddy", "alias": alias, "status": "active",
                                      "credential_ref": security.encrypt('{"mock": true}'),
                                      "created_at": db.now(), "owner_id": owner})

    mine, theirs = acct("我的号", 1), acct("别人的号", 2)
    for aid, owner, pts, streak in ((mine, 1, 5, 7), (theirs, 2, 9, 30)):
        _ledger(aid, today + "T08:00:00", pts)
        db.execute("UPDATE point_ledgers SET owner_id = ? WHERE account_id = ?", (owner, aid))
        _checkin(aid, today, streak=streak)
        db.execute("UPDATE checkin_records SET owner_id = ? WHERE account_id = ?", (owner, aid))
    now = config.now()
    db.insert("tasks", {"name": "我的任务", "cron": "0 8 * * *", "enabled": 1, "adapter_actions": "[]",
                        "created_at": db.now(), "owner_id": 1,
                        "next_run": (now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S")})
    db.insert("tasks", {"name": "别人的任务", "cron": "0 8 * * *", "enabled": 1, "adapter_actions": "[]",
                        "created_at": db.now(), "owner_id": 2,
                        "next_run": (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")})
    with db.owner_scope(1):
        text = notifier.plain(notifier.report_message())
        assert "近 7 天积分：获得 +5、消耗 0，净 +5" in text
        assert "最长连登：我的号 连续 7 天" in text and "别人的号" not in text
        assert "下次任务：我的任务" in text and "别人的任务" not in text
    with db.owner_scope(2):
        text = notifier.plain(notifier.report_message())
        assert "近 7 天积分：获得 +9、消耗 0，净 +9" in text
        assert "最长连登：别人的号 连续 30 天" in text and "我的号" not in text
        assert "下次任务：别人的任务" in text and "我的任务" not in text
