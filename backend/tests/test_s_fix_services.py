"""批次 B：账本与小浣熊任务终态回归（F-21 / F-24 / F-27 / F-30）。全部本地回放。"""
import json
import os
from datetime import date

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

from helpers import Fake  # noqa: E402
from app import config, db, security  # noqa: E402
from app.adapters import generic  # noqa: E402
from app.adapters.factory import get_adapter  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
  # noqa: E402
from app.services import channel_service, checkin_service as cs, task_visualization, xhx_desktop, xhx_tasks  # noqa: E402


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    init_db()
    reset_data()
    monkeypatch.setattr(xhx_desktop, "available", lambda: False)
    yield
    reset_data()


# ---- F-21: generic.py points_after 与 auto_points 宽度 ----

def test_f21_generic_checkin_missing_balance_does_not_write_zero():
    tpl = {"base_url": "https://example.test",
           "steps": {"checkin": {"method": "POST", "path": "/sign"}}}
    fake = Fake({("POST", "/sign"): [(200, {"ok": True, "msg": "fine"})]})
    from app.adapters.generic import GenericAdapter
    ad = GenericAdapter(credential="{}", template=tpl, transport=fake)
    ad.prepare()
    res = ad._step("checkin")
    assert res.result == "ok"
    assert "points" not in res.detail and res.points_after is None  # 未知余额不伪造成 0


def test_f21_auto_points_node_budget():
    # 构造 3000 个顶层无关键，最后一个才是 quota：超出预算则不无限扫
    body = {f"k{i}": {"v": i} for i in range(3000)}
    body["zz_quota_at_end"] = {"quota": 999}
    val = generic.auto_points(body)
    assert val is None  # 遍历预算耗尽就停，不扫完整个巨型响应


# ---- F-24: run_checkin 幂等早退字段对齐 ----

def test_f24_idempotent_skip_returns_streak_fields(monkeypatch):
    from app.adapters.base import AdapterResult
    cred = json.dumps({"mock": True, "points": 100, "signin_points": 20, "streak_days": 5})
    aid = db.insert("accounts", {"platform": "mock", "alias": "M", "status": "active",
                                 "credential_ref": security.encrypt(cred), "created_at": db.now()})
    first = cs.run_checkin(aid)
    second = cs.run_checkin(aid)
    assert second["result"] == "already"
    assert "streak_days" in second and "streak_source" in second and "code" in second
    assert second["streak_days"] == first["streak_days"]
    assert second["streak_source"] == first["streak_source"]


# ---- F-27 / F-30: 小浣熊 community_daily / community_checkin ----

def _add_xhx():
    return db.insert("accounts", {"platform": "xiaohuanxiong", "alias": "X", "status": "active",
                                  "credential_ref": security.encrypt(json.dumps({"cookie": "raccoon_token=x"})),
                                  "created_at": db.now()})


def test_f27_community_daily_single_task_uses_checked_today(monkeypatch):
    aid = _add_xhx()

    class _Ad:
        def community_today(self):
            return {"ok": True, "today_checked_in": True, "activity_status": "active"}

        def community_status(self):
            # community_status 偶发回读缺 today_checked_in 字段
            return {"ok": True, "activity_status": "active", "total_checkin_days": 5}

    monkeypatch.setattr(channel_service, "build", lambda a, dry_run=False: _Ad())
    monkeypatch.setattr("app.services.runner.run_action",
                        lambda *a, **k: [{"result": "failed", "code": "desktop_required", "detail": {}}])
    items = xhx_tasks.run_account(aid, {"tasks": ["community_daily"]}, force=True)
    assert items[0]["detail"]["today_checked_in"] is True
    assert items[0]["result"] == "ok"


def test_f30_community_desktop_required_is_manual_not_done(monkeypatch):
    aid = _add_xhx()

    class _Ad:
        def community_today(self):
            return {"ok": True, "today_checked_in": False, "activity_status": "active"}

        def today_case(self):
            return {"name": "案例", "example_id": "e1"}

        def community_status(self):
            return {"ok": True, "today_checked_in": False, "activity_status": "active", "total_checkin_days": 5}

    monkeypatch.setattr(channel_service, "build", lambda a, dry_run=False: _Ad())
    monkeypatch.setattr("app.services.runner.run_action",
                        lambda *a, **k: [{"result": "failed", "code": "desktop_required",
                                          "message": "需桌面端发送首轮生成", "detail": {"today_checked_in": False}}])
    xhx_tasks.run_account(aid, {"tasks": ["community_checkin"]}, force=True)
    row = db.one("SELECT * FROM xhx_task_records WHERE account_id = ? AND task_key = 'community_checkin'", (aid,))
    assert row["status"] == "manual" and row["points"] == 0

    view = task_visualization._xhx_task({**xhx_tasks._task_view(row), "detail": {}})
    assert view["status"] == "manual" and view["reward_label"] == "—"
