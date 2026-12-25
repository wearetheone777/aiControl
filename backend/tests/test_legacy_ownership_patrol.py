"""条目 1 回归：凭据巡视（credential_service.patrol）在 multi 下的写不改归属、不产生无主行。

复现证据（探针 tmp_probe_patrol_owner.py，已删除）：调度线程无 owner 作用域时，patrol 的写只有
  UPDATE accounts SET credential_ref / credential_issued_at / last_checkin_at
  UPDATE accounts SET status
  UPDATE accounts SET renew_fail_count / renew_retry_at
三条，owner_id 从不出现在 SET 里，全程没有 INSERT；前后 accounts.owner_id 一致，
owned 表 owner_id = 0 行数不变。失败达阈值的通知由 notifier 按账号 owner 派生（cb5e334）。
结论：不存在「与账号属主错配」的写，本批不改 credential_service，只用回归锁住这个事实。
"""
import json
import os
from datetime import timedelta
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db, security
from app.adapters.base import AdapterResult
from app.db import OWNED_TABLES, init_db, reset_data
from app.services import credential_service as cds

OWNER_A, OWNER_B = 11, 22
TABLES = ("accounts", "action_records", "notifications", "task_runs", "gateway_keys", "gateway_usage",
          "point_ledgers", "checkin_records", "point_expiries", "balance_snapshots")


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    reset_data()
    yield
    reset_data()


def _credential() -> str:
    payload = {"session_owner": "aiControl", "auth": {"accessToken": "a.b.c", "refreshToken": "r.e.f"}}
    return security.encrypt(json.dumps(payload))


def _add(owner: int, alias: str, fail_count: int = 0) -> int:
    issued = (config.now() - timedelta(days=20)).isoformat(timespec="seconds")
    account_id = db.insert("accounts", {"platform": "demo", "alias": alias, "status": "active",
                                        "credential_ref": _credential(), "created_at": db.now(),
                                        "credential_issued_at": issued, "channel": "",
                                        "renew_fail_count": fail_count})
    db.update("accounts", account_id, {"owner_id": owner})
    return account_id


class _Stub:
    """替掉真适配器：不发任何网络请求。"""

    platform_name = "demo"

    def __init__(self, ok: bool):
        self.ok = ok

    def refresh(self):
        if self.ok:
            return AdapterResult(result="ok", message="探针：续期成功",
                                 detail={"credential_update": {"auth": {"accessToken": "n", "refreshToken": "n"}}})
        return AdapterResult(result="no_session", session_valid=False, message="探针：登录态失效")


def _owners() -> dict[int, int]:
    return {int(r["id"]): int(r["owner_id"]) for r in db.all("SELECT id, owner_id FROM accounts ORDER BY id")}


def _orphan_counts() -> dict[str, int]:
    return {t: int(db.scalar(f"SELECT COUNT(*) FROM {t} WHERE owner_id = 0")) for t in TABLES}


def test_patrol_keeps_account_owner(monkeypatch):
    """续期成功 / 失败两条路径都会写 accounts 的状态与退避字段，但归属一个都不许动。"""
    a1 = _add(OWNER_A, "甲账号")
    a2 = _add(OWNER_B, "乙账号", fail_count=2)
    monkeypatch.setattr(cds, "_adapter", lambda a: _Stub(ok=int(a["id"]) == a1))
    before = _owners()
    assert before == {a1: OWNER_A, a2: OWNER_B}

    out = cds.patrol()

    assert out["checked"] == 2 and out["renewed"] == 1 and out["failed"] == 1
    assert _owners() == before                      # 归属未被改写
    row = db.one("SELECT status, renew_fail_count, credential_ref FROM accounts WHERE id = ?", (a2,))
    assert row["status"] == "expired"               # 状态写确实发生（不是空过）
    assert int(row["renew_fail_count"] or 0) == 3   # 2 → 3 退避计数
    success = db.one("SELECT status, renew_fail_count FROM accounts WHERE id = ?", (a1,))
    assert success["status"] == "active" and int(success["renew_fail_count"] or 0) == 0


def test_patrol_creates_no_orphan_rows(monkeypatch):
    """multi 无作用域下跑完整巡视，owned 表的 owner_id = 0 行数一条都不许涨。"""
    _add(OWNER_A, "甲账号")
    _add(OWNER_B, "乙账号", fail_count=2)
    monkeypatch.setattr(cds, "_adapter", lambda a: _Stub(ok=False))
    before = _orphan_counts()

    cds.patrol()

    assert _orphan_counts() == before
    assert sum(before.values()) == 0


def test_patrol_notification_follows_account_owner(monkeypatch):
    """连续第 3 次失败发的那条通知，归属必须是账号的 owner（不是 0、也不是触发者）。"""
    _add(OWNER_A, "甲账号", fail_count=2)
    _add(OWNER_B, "乙账号", fail_count=2)
    monkeypatch.setattr(cds, "_adapter", lambda a: _Stub(ok=False))

    cds.patrol()

    rows = db.all("SELECT owner_id, event FROM notifications ORDER BY id")
    assert [int(r["owner_id"]) for r in rows] == [OWNER_A, OWNER_B]
    assert {r["event"] for r in rows} == {"cred_patrol_failed"}


def test_patrol_under_user_scope_touches_only_that_owner(monkeypatch):
    """用户在作用域里触发巡视时，db 层按 owner 过滤：别人的账号一条都不许被续期。"""
    a1 = _add(OWNER_A, "甲账号")
    a2 = _add(OWNER_B, "乙账号", fail_count=2)
    monkeypatch.setattr(cds, "_adapter", lambda a: _Stub(ok=False))

    with db.owner_scope(OWNER_B):
        out = cds.patrol()

    assert out["checked"] == 1
    assert [item["id"] for item in out["items"]] == [a2]
    untouched = db.one("SELECT status, renew_fail_count FROM accounts WHERE id = ?", (a1,))
    assert untouched["status"] == "active" and int(untouched["renew_fail_count"] or 0) == 0
