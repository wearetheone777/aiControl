"""条目 1 复现：四张表里 owner_id = 0 行与属主行并存时的真实症状。

背景：签到千问归属收口批（f7666a9）与积分同步种子归属收口批（a9e45f5）只堵住「新写入」
不再产生无主行，存量 owner_id = 0 的行没迁移。本文件不改任何实现，只把存量并存的表现锁成证据：

  1. 用户视角（owner 作用域）读不到自己的 0 号那份：到期积分少算、余额趋势缺日 / 缺点、
     客户端绑定看不到；
  2. 后台 / 无作用域视角把 0 号那份与属主那份**都算进去**：同一账号同一到期口径出现两份，
     到期合计翻倍。

这里不调用 db.migrate()（构造完现场直接读），所以回填上线后本文件仍然成立：它描述的是
「迁移之前」的历史库状态。
"""
import os
from datetime import timedelta
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db
from app.db import OWNED_TABLES, init_db, reset_data
from app.services import checkin_service as cs
from app.services import credit_service as cds

OWNER = 7
FOUR = ("point_expiries", "balance_snapshots", "balance_samples", "account_profiles")


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    reset_data()
    yield
    reset_data()


def _insert(table: str, row: dict) -> int:
    cols = ", ".join(row)
    marks = ", ".join("?" * len(row))
    db.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(row.values()))
    return int(db.scalar(f"SELECT MAX(id) FROM {table}"))


def _account(owner: int, alias: str = "甲账号") -> int:
    account_id = db.insert("accounts", {"platform": "demo", "alias": alias, "status": "active",
                                       "created_at": db.now(), "credential_ref": ""})
    db.update("accounts", account_id, {"owner_id": owner})
    return account_id


def _day(offset: int) -> str:
    return (config.today() + timedelta(days=offset)).isoformat()


def _seed_coexisting(account_id: int) -> None:
    """同一账号：每张表各一条 owner_id = 0 的存量行 + 一条属主行（真实历史形态：日期 / 桶 / 客户端不同）。"""
    _insert("point_expiries", {"account_id": account_id, "points": 100, "expire_at": _day(1),
                               "notified_flags": "{}", "status": "pending", "source": "reported",
                               "ref_id": f"pkg:{_day(1)}", "label": "旧包", "owner_id": 0})
    _insert("point_expiries", {"account_id": account_id, "points": 60, "expire_at": _day(3),
                               "notified_flags": "{}", "status": "pending", "source": "reported",
                               "ref_id": f"pkg:{_day(3)}", "label": "新包", "owner_id": OWNER})
    _insert("balance_snapshots", {"account_id": account_id, "day": _day(-1), "balance": 500,
                                  "source": "checkin", "ts": f"{_day(-1)}T08:00:00", "owner_id": 0})
    _insert("balance_snapshots", {"account_id": account_id, "day": _day(0), "balance": 540,
                                  "source": "checkin", "ts": f"{_day(0)}T08:00:00", "owner_id": OWNER})
    _insert("balance_samples", {"account_id": account_id, "ts": f"{_day(0)}T10:00:00",
                                "bucket": f"{_day(0)}T10:00:00", "balance": 520, "source": "checkin",
                                "owner_id": 0})
    _insert("balance_samples", {"account_id": account_id, "ts": f"{_day(0)}T11:00:00",
                                "bucket": f"{_day(0)}T11:00:00", "balance": 540, "source": "checkin",
                                "owner_id": OWNER})
    _insert("account_profiles", {"account_id": account_id, "client_key": "wb", "uid": "u-wb",
                                 "snapshot_dir": "/snap/wb", "files": 3,
                                 "created_at": db.now(), "updated_at": db.now(), "owner_id": 0})
    _insert("account_profiles", {"account_id": account_id, "client_key": "xhx", "uid": "u-xhx",
                                 "snapshot_dir": "/snap/xhx", "files": 2,
                                 "created_at": db.now(), "updated_at": db.now(), "owner_id": OWNER})


def _owner_dist() -> dict[str, dict[int, int]]:
    out: dict[str, dict[int, int]] = {}
    for table in FOUR:
        rows = db.all(f"SELECT owner_id, COUNT(*) AS n FROM {table} GROUP BY owner_id ORDER BY owner_id")
        out[table] = {int(r["owner_id"]): int(r["n"]) for r in rows}
    return out


def test_four_tables_hold_both_orphan_and_owner_rows():
    """现场：四张表各有一条 owner_id = 0 与一条属主行（总量 8 行，分布 1/1）。"""
    account_id = _account(OWNER)
    _seed_coexisting(account_id)

    dist = _owner_dist()
    assert dist == {table: {0: 1, OWNER: 1} for table in FOUR}
    assert all(table in OWNED_TABLES for table in FOUR)


def test_user_scope_cannot_see_its_own_orphan_rows():
    """用户视角（owner 作用域）只剩属主那一条：到期 100 分、余额一天、采样一点、绑定一个都读不到。"""
    account_id = _account(OWNER)
    _seed_coexisting(account_id)

    with db.owner_scope(OWNER, write_owner=OWNER):
        expiries = cs.expiry_list()
        assert [(int(e["points"]), e["label"]) for e in expiries] == [(60, "新包")]
        assert sum(int(e["points"]) for e in expiries) == 60          # 真实到期 160 分，用户只看到 60

        snaps = db.all("SELECT day FROM balance_snapshots WHERE account_id = ?", (account_id,))
        assert [r["day"] for r in snaps] == [_day(0)]                 # 昨天那条余额看不见

        history = cds.balance_history(days=2, account_id=account_id)
        series = history["series"] if "series" in history else history.get("accounts", [])
        points = [p for item in series for p in item.get("points", [])]
        assert [p["bucket"] if isinstance(p, dict) else p[0] for p in points] == [f"{_day(0)}T11:00:00"]

        keys = [r["client_key"] for r in
                db.all("SELECT client_key FROM account_profiles WHERE account_id = ?", (account_id,))]
        assert keys == ["xhx"]                                        # wb 客户端绑定看不见


def test_global_view_counts_both_copies_so_expiring_is_doubled():
    """后台 / 无作用域口径把两份都算：同一账号同一到期口径出现两份，合计 160（真实值 160 但重复归属）。"""
    account_id = _account(OWNER)
    _seed_coexisting(account_id)

    assert db.current_owner() is None                                  # 后台 / 调度线程没有请求作用域
    expiries = cs.expiry_list()
    assert len(expiries) == 2
    assert sum(int(e["points"]) for e in expiries) == 160              # 0 号 100 + 属主 60
    assert len({int(e["id"]) for e in expiries}) == 2

    # 属主自己的 60 分被算了两次口径：用户面板 60、后台合计 160，差的 100 分只有后台看得见
    with db.owner_scope(OWNER, write_owner=OWNER):
        assert sum(int(e["points"]) for e in cs.expiry_list()) == 60
