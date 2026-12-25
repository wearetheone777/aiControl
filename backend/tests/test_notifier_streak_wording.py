"""口径配套：日报「最长连登」文案按 streak_source 区分。

streak_source=platform_checkin（平台累计打卡）应显示「累计打卡 N 天」；
本机连领回落（local / local_daily_points / 缺失）才显示「连续 N 天」。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

from app import config, db, security  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.services import notifier  # noqa: E402


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _account(alias, platform="workbuddy"):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": "active",
                                 "credential_ref": security.encrypt('{"mock": true}'),
                                 "created_at": db.now()})


def _checkin(aid, date_iso, streak, source="local"):
    detail = {"streak_source": source} if source else {}
    db.insert("checkin_records", {"account_id": aid, "checkin_date": date_iso, "result": "ok",
                                  "gained_points": 0, "points_before": 0, "points_after": 0,
                                  "streak_days": streak, "detail_json": json.dumps(detail),
                                  "started_at": db.now(), "finished_at": db.now()})


def test_report_platform_checkin_uses_cumulative_wording():
    a = _account("平台累计号")
    _checkin(a, config.today().isoformat(), 12, source="platform_checkin")
    text = notifier.plain(notifier.report_message())
    assert "累计打卡 12 天" in text
    assert "连续 12 天" not in text


def test_report_local_streak_uses_consecutive_wording():
    a = _account("本机连领号")
    _checkin(a, config.today().isoformat(), 7, source="local")
    text = notifier.plain(notifier.report_message())
    assert "最长连登：本机连领号 连续 7 天" in text
    assert "累计打卡" not in text


def test_report_local_daily_points_source_uses_consecutive_wording():
    a = _account("本机连领号2")
    _checkin(a, config.today().isoformat(), 5, source="local_daily_points")
    text = notifier.plain(notifier.report_message())
    assert "连续 5 天" in text
    assert "累计打卡" not in text


def test_report_missing_streak_source_falls_back_to_consecutive():
    a = _account("无来源号")
    _checkin(a, config.today().isoformat(), 3, source="")
    text = notifier.plain(notifier.report_message())
    assert "最长连登：无来源号 连续 3 天" in text
