"""条目 2 回归：管理员代操作签到（multi，owner=None + write_owner=管理员）时子表行归属。

缺陷形状：管理员的 owner 作用域是 `None`（读全部），db 层的 owner 重写不激活——
`db.insert` 用 write_owner（管理员自己）写行、`tx()` 里的原生 SQL 直接落到 owner_id=0。
于是管理员替用户跑一次签到，checkin_records 记在管理员名下、point_ledgers 记在 0 号，
用户自己的面板（按 owner 过滤）永远看不到这笔记录与流水。

口径（沿用「作用域高风险入口收口批」8a91e16）：写出的子表行归属跟随「账号属主」，
即逐账号 `db.owner_scope(account_owner, write_owner=account_owner)`。
"""
import json
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest
from helpers import Fake, demo

from app import config, db, security
from app.adapters.factory import get_adapter
from app.db import init_db, reset_data
from app.services import channel_service
from app.services import checkin_service as cs

ADMIN = 1
USER = 2

STATUS = ("POST", "/trae/api/v2/ug/checkin_credits/status")
CLAIM = ("POST", "/trae/api/v2/ug/checkin_credits/claim")
ENTITLE = ("POST", "/trae/api/v2/pay/user_current_entitlement_list")
TRA = {"token": "t1", "device_id": "1234567890123456"}
UNCHECKED = {"code": 0, "checked_in": False, "credits": 200, "enable": True}
CHECKED = {"code": 0, "checked_in": True, "enable": True}


def balance(points):
    return {"code": 0, "data": {"usage_summary": {"total_amount": points, "consumed_amount": 0}}}


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    reset_data()
    yield
    reset_data()


def _account(platform="trae", owner=USER, cred=None):
    with db.owner_scope(owner, write_owner=owner):
        return db.insert("accounts", {
            "platform": platform, "alias": f"{platform}-{owner}", "status": "active",
            "credential_ref": security.encrypt(json.dumps(demo(cred or TRA))), "created_at": db.now()})


def _owners(table, where="1 = 1", params=()):
    with db.owner_scope(None):
        return [int(r["owner_id"]) for r in db.all(f"SELECT owner_id FROM {table} WHERE {where} ORDER BY id", params)]


def _admin_scope():
    """管理员请求的作用域：读全部（owner=None）、写入名义上归管理员自己。"""
    return db.owner_scope(None, write_owner=ADMIN)


def test_admin_triggered_checkin_writes_child_rows_to_account_owner(monkeypatch):
    """管理员替用户跑签到：签到记录 / 积分流水必须跟着账号属主，不能是管理员或 0。"""
    fake = Fake({STATUS: [(200, UNCHECKED), (200, UNCHECKED), (200, CHECKED)],
                 CLAIM: [(200, {"code": 0, "data": {"points": 200}})],
                 ENTITLE: [(200, balance(1000)), (200, balance(1000)), (200, balance(1200))]})
    monkeypatch.setattr(channel_service, "get_adapter",
                        lambda platform, credential, dry_run: get_adapter(platform, credential, dry_run, transport=fake))
    account_id = _account("trae", owner=USER)

    with _admin_scope():
        out = cs.run_checkin(account_id)

    assert out["result"] == "ok", out
    assert out["gained_points"] == 200
    assert _owners("checkin_records") == [USER]
    assert _owners("point_ledgers") == [USER]
    # 账号本身仍归用户（没有被管理员作用域改写）
    assert _owners("accounts", "id = ?", (account_id,)) == [USER]


def test_admin_triggered_claim_sync_writes_to_account_owner():
    """任务路径同步签到结果（xhx 等走 sync_claim_record）：记录与 signin 流水同样跟账号属主。"""
    account_id = _account("qwenwork", owner=USER, cred={"token": "t"})
    with _admin_scope():
        a = cs.get_account(account_id)
        out = cs.sync_claim_record(a, "2026-12-25", result="ok", gained=50, points_before=100,
                                   points_after=150, channel="http")

    assert out["record_id"]
    assert _owners("checkin_records", "id = ?", (out["record_id"],)) == [USER]
    assert _owners("point_ledgers") == [USER]


def test_single_mode_checkin_ownership_is_unchanged(monkeypatch):
    """single 模式没有任何隔离：行为必须与改动前完全一致（owner_id 仍是 0）。"""
    monkeypatch.setattr(config, "AUTH_MODE", "single")
    account_id = _account("qwenwork", owner=0, cred={"token": "t"})
    out = cs.sync_claim_record(cs.get_account(account_id), "2026-12-25", result="ok", gained=30,
                               points_before=10, points_after=40)
    assert out["record_id"]
    assert _owners("checkin_records") == [0]
    assert _owners("point_ledgers") == [0]
