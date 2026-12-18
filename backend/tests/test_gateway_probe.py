"""F46 网关冷却账号自动测活：冷却中的账号定期只读探测，恢复了提前放回池子。"""
import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest

from app import db, security
from app.db import init_db, reset_data
from app.gateway import config as gw
from app.gateway import pool


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    pool._reset()
    yield
    reset_data()
    pool._reset()


def account(alias="号", no_session=False, points=500):
    cred = {"mock": True, "points": points}
    if no_session:
        cred["no_session"] = True
    return db.insert("accounts", {"platform": "workbuddy", "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(json.dumps(cred)),
                                  "created_at": db.now()})


def cool(account_id, seconds=3600, reason="429"):
    pool._load()["accounts"][str(account_id)] = {"until": pool._now() + seconds, "reason": reason}
    pool._save()


def test_candidates_only_long_enough_cooldowns():
    a = account("短冷却")
    b = account("长冷却")
    cool(a, seconds=60)          # 剩余不足 2 分钟：等自然到期
    cool(b, seconds=3600)
    items = pool.recovery_candidates()
    assert [x["account_id"] for x in items] == [b]
    # 刚测过的按间隔节流，不重复测
    pool.mark_probe(b)
    assert pool.recovery_candidates() == []


def test_balance_cooldown_skipped_and_probe_disabled():
    a = account("余额耗尽")
    cool(a, seconds=7200, reason=pool.BALANCE_EXHAUSTED)
    assert pool.recovery_candidates() == []
    cool2 = account("限流")
    cool(cool2, seconds=3600)
    gw.update({"gateway_probe_minutes": 0})
    assert pool.probe_enabled() is False
    assert pool.sweep_probe() == {"checked": 0, "recovered": [], "expired": [], "waiting": 0, "disabled": True}
    gw.update({"gateway_probe_minutes": 30})
    r = pool.sweep_probe()
    assert r["checked"] == 1 and r["recovered"] == [cool2]
    assert pool.account_ready(cool2)[0] is True    # 提前解除冷却


def test_sweep_recovers_reusable_account():
    a, b = account("恢复了"), account("还是坏的", no_session=True)
    cool(a)
    cool(b)
    r = pool.sweep_probe()
    assert sorted(r["recovered"]) == [a]
    assert sorted(r["expired"]) == [b]
    assert pool.account_ready(a)[0] is True                     # 放回池子
    ready, wait = pool.account_ready(b)
    assert ready is False and wait > 3000                       # 冷却仍然挂着，但只做了节流标记
    assert pool.account_state(b).get("last_probe")
    assert db.one("SELECT status FROM accounts WHERE id = ?", (b,))["status"] == "expired"


def test_breaker_trips_cleared_on_recovery():
    a = account("熔断")
    for _ in range(3):
        pool.on_upstream_error("workbuddy", a, 500)
    state = pool.account_state(a)
    assert state["reason"] == "breaker" and state["trips"] == 1
    r = pool.sweep_probe()
    assert r["recovered"] == [a]
    assert pool.account_state(a) == {}
    # 池的熔断计数也一起清掉
    assert pool.pool_state("workbuddy").get("trips") is None


def test_vanished_account_state_pruned():
    a = account("将被物理删除")
    cool(a)
    db.execute("DELETE FROM accounts WHERE id = ?", (a,))
    r = pool.sweep_probe()
    assert r["checked"] == 0 and r["recovered"] == []
    assert pool.account_state(a) == {}


def test_probe_result_records_notify_line():
    a = account("恢复的号")
    cool(a)
    pool.sweep_probe()
    rows = db.all("SELECT * FROM notifications WHERE event = 'gateway_recovered'")
    assert len(rows) == 1 and "恢复的号" in rows[0]["title"]
    # 同一天再次恢复不会重发通知（emit 按 事件+账号+当天 去重）
    cool(a, seconds=3600)
    r = pool.sweep_probe()
    assert r["recovered"] == [a]
    assert len(db.all("SELECT * FROM notifications WHERE event = 'gateway_recovered'")) == 1


def test_deleted_account_state_pruned_by_sweep():
    """回收站账号（软删除）不该被探测，但网关状态要顺带清掉，别占着内存。"""
    a = account("回收站号")
    cool(a)
    db.update("accounts", a, {"status": "deleted", "deleted_at": db.now()})
    r = pool.sweep_probe()
    assert r["checked"] == 0
    assert pool.account_state(a) == {}


def test_status_reports_next_probe(monkeypatch):
    a = account("冷却可见")
    cool(a, seconds=3600)
    original = gw.get

    def patched(key, _orig=original):
        return 10 if key == "gateway_probe_minutes" else _orig(key)

    monkeypatch.setattr(gw, "get", patched)
    snap = pool.status()
    entry = next(c for c in snap["cooling"] if c["account_id"] == a)
    assert entry["probed"] is False and entry["next_probe"] <= 600   # 没测过 → 下一轮就要测
    pool.mark_probe(a)
    entry = next(c for c in pool.status()["cooling"] if c["account_id"] == a)
    assert entry["probed"] is True and entry["next_probe"] >= 500    # 刚测过 → 等满间隔
    # 余额耗尽的不测活，不给 next_probe
    b = account("等早上")
    cool(b, seconds=7200, reason=pool.BALANCE_EXHAUSTED)
    entry = next(c for c in pool.status()["cooling"] if c["account_id"] == b)
    assert "next_probe" not in entry


def test_probe_job_shortcircuits_and_runs():
    from app.services import task_service as ts
    gw.update({"gateway_enabled": False})
    ts.Scheduler._gateway_probe_job()          # 网关没开：直接返回，不探测
    gw.update({"gateway_enabled": True})
    a = account("调度恢复")
    cool(a)
    ts.Scheduler._gateway_probe_job()          # 开着：跑一轮，恢复账号
    assert pool.account_ready(a)[0] is True


def test_sweep_survives_probe_exception(monkeypatch):
    a = account("探测会炸")
    cool(a)

    def boom(row, transport=None):
        raise RuntimeError("network down")

    monkeypatch.setattr(pool, "_probe_one", boom)
    r = pool.sweep_probe()
    assert r["checked"] == 1 and r["recovered"] == []
    assert pool.account_ready(a)[0] is False          # 探测出错不解除冷却
    assert pool.account_state(a).get("last_probe")    # 但记节流，下一轮再试
