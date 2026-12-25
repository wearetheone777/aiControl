"""doctor「今日签到」：分子与分母必须是同一人群（同日期、同活跃账号集合、同有效结论口径）。

实证根因：
1. 旧分子 SQL 用 IN (SELECT id FROM accounts ...) 子查询；db_scope.rewrite 拒绝子查询抛 ValueError，
   被 except Exception 吞成 active=done=0，导致 multi 普通用户 owner_scope 下「今日签到」检查项直接消失。
2. 分子写死 result IN ('ok','already','inactive')，漏掉 unsupported 等今天已明确出结论的行，
   又未排除换凭据前的过期失败（cs.stale_failure），与「已有结论」文案不符。
"""
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db
from app.db import init_db, reset_data
from app.services import doctor


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "single")
    init_db()
    reset_data()
    yield
    reset_data()


def _account(status: str = "active", alias: str = "账号", owner_id: int = 7, issued_at: str = "2026-12-01T00:00:00") -> int:
    row = {"platform": "demo", "alias": alias, "status": status, "created_at": db.now(),
           "credential_ref": "", "owner_id": owner_id, "credential_issued_at": issued_at}
    if status == "deleted":
        row["deleted_at"] = db.now()
        row["deleted_prev_status"] = "active"
    cols = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    return int(db.execute(f"INSERT INTO accounts ({cols}) VALUES ({marks})", tuple(row.values())).lastrowid)


def _rec(aid: int, result: str, finished: str | None = None, day: str | None = None, owner_id: int = 7) -> int:
    return int(db.execute(
        "INSERT INTO checkin_records (account_id, checkin_date, result, gained_points, points_before, points_after, "
        "streak_days, detail_json, started_at, finished_at, attempts, code, channel, owner_id) "
        "VALUES (?, ?, ?, 0, 100, 100, 0, '{}', ?, ?, 1, '', 'http', ?)",
        (aid, day or config.today().isoformat(), result, finished or db.now(), finished or db.now(), owner_id)).lastrowid)


def _today_item() -> dict:
    report = doctor.run(include_host=False)
    return next(item for item in report["checks"] if item["key"] == "today")


def test_owner_scope_subquery_no_longer_kills_today_item(monkeypatch):
    """multi 普通用户在 owner_scope(7) 下跑 doctor，today 检查项不能因子查询报错而消失。"""
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    a1 = _account("active", "我的号", owner_id=7)
    _rec(a1, "ok", owner_id=7)
    a2 = _account("active", "别人的号", owner_id=9)
    _rec(a2, "ok", owner_id=9)
    # 昨天留给 owner 7 的分母外记录 / 别人名下的无主 0 号记录也不能混进来
    a3 = _account("active", "无主号", owner_id=0)
    _rec(a3, "ok", owner_id=0)

    with db.owner_scope(7, write_owner=7):
        report = doctor.run(include_host=False)
    items = [c for c in report["checks"] if c["key"] == "today"]

    assert len(items) == 1, "owner_scope 下 today 检查项丢失了"
    assert "1/1" in items[0]["message"], items[0]["message"]


def test_today_counts_same_active_population_and_all_real_conclusions():
    """1 个活跃号今天跑出 unsupported（无签到接口也是今天的明确结论）+ 1 个活跃号未跑；
    回收站与 expired 账号今天各有 ok 记录 → 分子只能是那 1 个活跃号，分母 2，得 1/2。"""
    a1 = _account("active", "千问办公")
    _rec(a1, "unsupported")
    _account("active", "未参与")
    _rec(_account("deleted", "回收站号"), "ok")
    _rec(_account("expired", "失效号"), "ok")
    # 活跃账号只有昨天的记录：在分母里，但不能算今天已有结论
    _rec(_account("active", "昨天签的号"), "ok", day="2000-01-01")

    item = _today_item()

    assert "1/3" in item["message"], item["message"]
    assert "2/3" not in item["message"] and "2/1" not in item["message"]
    assert item["level"] == "ok"


def test_today_excludes_stale_failure_before_credential_change():
    """换过凭据后，旧凭据留下的当天 failed 是过期失败（看板同样不认），不算今日有效结论。"""
    import datetime as dt
    today = config.today()
    old_fin = dt.datetime.combine(today, dt.time(8, 0)).isoformat()
    new_issued = dt.datetime.combine(today, dt.time(9, 0)).isoformat()
    ok_fin = dt.datetime.combine(today, dt.time(10, 0)).isoformat()

    a1 = _account("active", "正常号", issued_at=new_issued)
    _rec(a1, "ok", finished=ok_fin)
    a2 = _account("active", "换凭据号", issued_at=new_issued)
    _rec(a2, "failed", finished=old_fin)

    item = _today_item()

    assert "1/2" in item["message"], item["message"]


def test_today_check_item_survives_query_error_instead_of_vanishing(monkeypatch):
    """查询抛错时不能 except 吞掉后让 today 项凭空消失，要留下可诊断的 warn 项。"""
    _account("active", "账号")

    orig_all = db.all

    def boom_all(sql, params=()):
        if "FROM checkin_records" in sql:
            raise RuntimeError("模拟读取失败")
        return orig_all(sql, params)

    monkeypatch.setattr(db, "all", boom_all)

    item = _today_item()

    assert item["level"] == "warn"
    assert "模拟读取失败" in (item["message"] + item["hint"])


def test_done_never_exceeds_active_even_with_many_non_active_records():
    """性质护栏：大量回收站/失效账号有记录时，分子恒不超过分母。"""
    for i in range(3):
        _rec(_account("active", f"活跃{i}"), "ok")
    for i in range(8):
        _rec(_account("deleted", f"删{i}"), "ok")
        _rec(_account("expired", f"失效{i}"), "already")

    item = _today_item()

    assert "3/3" in item["message"] and "2/1" not in item["message"]
