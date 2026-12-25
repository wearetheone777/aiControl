"""条目 2：notifications / point_ledgers / checkin_records 的归属口径（新写入 + 存量结论）。

背景：这三张表仍在 `OWNED_TABLES` 里，但没有被 `_backfill_owner_rows` 回填（回填只覆盖四张表）。
本文件做两件事：

  1. **锁死新写入**：multi 下后台线程（没有任何 owner 作用域）跑签到 / 任务同步 / 发通知时，
     三张表的行必须落到「账号属主」，不能是 owner 0 也不是管理员；系统级广播按 users 扇出。
  2. **锁死存量口径**：这三张表的存量 0 号行**不在**自动回填范围（扩表必须写成显式、可开关的独立步骤），
     否则 `migrate()` 会静默把它们合并进某个用户，通知还会跨人串号。

写入点穷举（`INSERT INTO` 全仓只有这几处）：
  · notifications → notifier._insert（唯一写入点，调用方 _record / _emit_one 都在 db.tx() 内）
  · point_ledgers → checkin_service._LEDGER_SQL / qwen_tasks._LEDGER_SQL / runner._LEDGER_SQL
  · checkin_records → checkin_service._write_record（db.insert）/ _sync_claim_record_locked（原生 INSERT）
"""
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import json

import pytest
from helpers import Fake, demo

from app import config, db, security
from app.adapters.factory import get_adapter
from app.db import init_db, reset_data
from app.services import channel_service, notifier
from app.services import checkin_service as cs

USER = 2
OTHER = 3

STATUS = ("POST", "/trae/api/v2/ug/checkin_credits/status")
CLAIM = ("POST", "/trae/api/v2/ug/checkin_credits/claim")
ENTITLE = ("POST", "/trae/api/v2/pay/user_current_entitlement_list")
TRA = {"token": "t1", "device_id": "1234567890123456"}
UNCHECKED = {"code": 0, "checked_in": False, "credits": 200, "enable": True}
CHECKED = {"code": 0, "checked_in": True, "enable": True}


class FakeChannel(notifier.Channel):
    """恒成功的渠道：不联网，只记发了几条。"""
    key, name, icon = "webhook", "假渠道", "bell"

    def configured(self):
        return True

    def send(self, msg, transport=None):
        return "已发送"


def balance(points):
    return {"code": 0, "data": {"usage_summary": {"total_amount": points, "consumed_amount": 0}}}


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    monkeypatch.setattr(notifier.device, "notify", lambda *args, **kwargs: None)
    monkeypatch.setattr(notifier, "CHANNELS", (FakeChannel(),))
    init_db()
    reset_data()
    yield
    reset_data()


def _user(username: str) -> int:
    uid = db.insert("users", {"username": username, "password_hash": "x", "salt": "y", "role": "user",
                              "owner_id": 0, "disabled": 0, "created_at": db.now()})
    db.conn().execute("UPDATE users SET owner_id = ? WHERE id = ?", (uid, uid))
    return uid


def _account(owner: int = USER) -> int:
    with db.owner_scope(owner, write_owner=owner):
        return db.insert("accounts", {"platform": "trae", "alias": f"trae-{owner}", "status": "active",
                                      "credential_ref": security.encrypt(json.dumps(demo(TRA))),
                                      "created_at": db.now()})


def _owners(table: str, where: str = "1 = 1", params: tuple = ()) -> list[int]:
    """直接读连接（不经过作用域重写），看到的是库里的真实 owner_id。"""
    return [int(row["owner_id"]) for row in
            db.conn().execute(f"SELECT owner_id FROM {table} WHERE {where} ORDER BY id", params)]


def _trae_fake(monkeypatch):
    fake = Fake({STATUS: [(200, UNCHECKED), (200, UNCHECKED), (200, CHECKED)],
                 CLAIM: [(200, {"code": 0, "data": {"points": 200}})],
                 ENTITLE: [(200, balance(1000)), (200, balance(1000)), (200, balance(1200))]})
    monkeypatch.setattr(channel_service, "get_adapter",
                        lambda platform, credential, dry_run: get_adapter(platform, credential, dry_run, transport=fake))
    return fake


def test_background_checkin_writes_child_rows_to_account_owner(monkeypatch):
    """调度线程没有作用域：签到记录与积分流水都必须跟账号属主，不能落 0。"""
    _trae_fake(monkeypatch)
    account_id = _account(USER)

    out = cs.run_checkin(account_id)          # 没有 owner_scope：模拟后台线程

    assert out["result"] == "ok", out
    assert _owners("checkin_records", "account_id = ?", (account_id,)) == [USER]
    assert _owners("point_ledgers", "account_id = ?", (account_id,)) == [USER]


def test_background_claim_sync_writes_child_rows_to_account_owner():
    """任务路径（xhx 等走 sync_claim_record）同样跟账号属主。"""
    account_id = _account(USER)

    out = cs.sync_claim_record({"id": account_id, "owner_id": USER, "platform": "trae", "alias": "trae"},
                              config.today().isoformat(), result="ok", gained=50,
                              points_before=100, points_after=150, streak_days=1)

    assert not out.get("dry_run")
    assert _owners("checkin_records", "account_id = ?", (account_id,)) == [USER]
    assert _owners("point_ledgers", "account_id = ?", (account_id,)) == [USER]


def test_notification_for_account_goes_to_account_owner_without_scope():
    account_id = _account(USER)

    result = notifier.emit("checkin_failed", notifier.message("签到没成功", ["原因"]),
                           account_id=account_id, dedup_key="", always=True)

    assert result["sent"] is True
    assert _owners("notifications") == [USER]
    assert _owners("notifications", "owner_id = 0") == []


def test_system_broadcast_fans_out_per_owner_and_never_owner_zero():
    first, second = _user("alice"), _user("bob")

    result = notifier.emit("daily_report", notifier.message("日报", ["行"], "info"),
                           dedup_key="", always=True)

    assert result["sent"] is True
    assert sorted(_owners("notifications")) == sorted([first, second])
    assert _owners("notifications", "owner_id = 0") == []


def test_user_request_scope_notification_stays_with_that_user():
    alice, bob = _user("alice"), _user("bob")

    with db.owner_scope(alice, write_owner=alice):
        notifier.emit("test", notifier.message("测试", ["行"], "info"), dedup_key="", always=True)

    assert _owners("notifications") == [alice]
    assert bob not in _owners("notifications")


def test_three_tables_have_no_unowned_rows_after_all_write_paths(monkeypatch):
    """聚合断言：三条主写路径跑完，三张表里不能出现 owner_id = 0 的新行。"""
    _trae_fake(monkeypatch)
    account_id = _account(USER)
    cs.run_checkin(account_id)
    cs.sync_claim_record({"id": account_id, "owner_id": USER, "platform": "trae", "alias": "trae"},
                         config.today().isoformat(), result="ok", gained=20,
                         points_before=300, points_after=320, streak_days=2)
    notifier.emit("checkin_failed", notifier.message("签到没成功", ["原因"]),
                  account_id=account_id, dedup_key="", always=True)

    for table in ("checkin_records", "point_ledgers", "notifications"):
        assert _owners(table, "owner_id = 0") == [], table
        assert set(_owners(table)) == {USER}, table


def test_legacy_zero_rows_in_three_tables_are_not_auto_backfilled():
    """存量 0 号行不随 migrate 回填：三张表不在 _BACKFILL_TABLES 里，扩表要独立开关步骤。

    这不是「忘了」，是设计：notifications 是每人一份的系统/账号消息（回填会跨人串号），
    point_ledgers 的 ref_id = '' 行没有可靠天然键（合并会真的丢一条流水）。
    """
    account_id = _account(USER)               # 账号自己有主
    db.insert("checkin_records", {"account_id": account_id, "checkin_date": "2026-12-24", "started_at": db.now(),
                                  "result": "ok", "gained_points": 5, "points_before": 0, "points_after": 5,
                                  "streak_days": 1, "detail_json": "{}", "attempts": 1,
                                  "finished_at": db.now(), "owner_id": 0})
    db.insert("point_ledgers", {"account_id": account_id, "ts": db.now(), "change": 5, "balance_after": 5,
                                "reason": "signin", "ref_id": "", "note": "", "owner_id": 0})
    db.insert("notifications", {"channel": "webhook", "level": "info", "title": "旧通知", "payload": "",
                                "status": "sent", "error": "", "event": "test", "dedup_key": "",
                                "sent_at": db.now(), "owner_id": 0})

    init_db()                                  # 迁移跑一次（含四张表的回填）

    assert set(db._BACKFILL_TABLES) == {"point_expiries", "balance_snapshots", "balance_samples",
                                        "account_profiles"}
    for table in ("checkin_records", "point_ledgers", "notifications"):
        assert table not in db._BACKFILL_TABLES, table
        assert _owners(table) == [0], table    # 原地保留，等显式的迁移步骤处理
