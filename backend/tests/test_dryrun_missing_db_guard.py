"""条目 1：dry-run / 只读诊断函数在库文件不存在时不得顺手建库。

为什么：`db.conn()` 是懒创建的 `sqlite3.connect(config.DB_PATH)`——**文件不存在时 SQLite 直接建库**，
随后的 `PRAGMA journal_mode = WAL` 还会带出 `-wal` / `-shm`。于是「只报数、不改库」的 dry-run 函数
只要先走到 `conn()`，就在磁盘上留下一个空 `aicontrol.db`：既违背 dry-run 口径，也会让下一次真跑
对着空库报「没有待归属的行」，把「库不在这里」误当「已经没有脏数据」。

`assign_account_owner` 早就有这个守卫（`skipped = "missing_db"`），同族函数漏了。本文件逐个锁住：

  · run_optional_backfill      → skipped = "missing_db"（dry-run 与 --apply 都要判）
  · assign_account_owner       → skipped = "missing_db"（口径基准，回归保险）
  · legacy_backfill_pending    → None
  · legacy_backfill_collectable→ None（透传）
  · owner_zero_census          → None
  · optional_backfill_pending  → None
  · find_accounts              → []

断言不只是「返回什么」，还要求调用前后**目录内容（文件名 + 字节数）完全一致**——单看一个文件名会漏掉
`-wal` / `-shm` / `migration-state.json` 这类附产物。

设计：docs/superpowers/specs/2026-12-25-dryrun-guard-and-multiuser-runbook-design.md
"""
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db


# ── 工具：连接摘挂与目录快照 ─────────────────────────────────────────────────
# 为什么是「摘下 / 还原」而不是直接关掉：conn() 把连接缓存在线程局部里，pytest 的 autouse 夹具在用例
# 收尾时还会碰库（清节流状态、清幂等缓存）。若只是关掉并置 None，收尾阶段会按**仍被 monkeypatch 到
# 临时路径**的 config.DB_PATH 重新建一条连接，把临时库留在缓存里——后面的用例就会对着那个临时库写，
# 而预检这类自开只读连接的函数读的是真实路径，两边看到的不是同一个库（实测表现为预检报 0 行）。

def _detach_conn():
    """把当前线程缓存的连接摘下来（不关闭），返回原对象。"""
    cached = getattr(db._local, "conn", None)
    db._local.conn = None
    return cached


def _restore_conn(saved) -> None:
    """收尾：关掉在临时路径上新建的连接，再把原连接放回缓存。"""
    current = getattr(db._local, "conn", None)
    if current is not None and current is not saved:
        try:
            current.close()
        finally:
            db._local.conn = None
    db._local.conn = saved


def _snapshot(path: Path) -> dict[str, int]:
    """目录内容快照：文件名 → 字节数（目录不存在算空）。"""
    if not path.exists():
        return {}
    return {item.name: item.stat().st_size for item in path.iterdir() if item.is_file()}


@pytest.fixture()
def missing_db(tmp_path, monkeypatch):
    """把 config.DB_PATH 指到一个**根本不存在**的文件，返回该临时目录。

    刻意不调 init_db() / reset_data()：本文件的全部用例都必须在「库文件不存在」的前提下跑，
    否则 conftest 与各文件的建库夹具会把问题掩盖掉。
    """
    target = tmp_path / "aicontrol.db"
    saved = _detach_conn()
    monkeypatch.setattr(config, "DB_PATH", target)
    assert not target.exists()
    try:
        yield tmp_path
    finally:
        _restore_conn(saved)


@pytest.fixture()
def live_db(tmp_path, monkeypatch):
    """反过来：一个真的能用的临时库（验证守卫没把正常库打成 missing_db）。"""
    target = tmp_path / "aicontrol.db"
    saved = _detach_conn()
    monkeypatch.setattr(config, "DB_PATH", target)
    db.init_db()
    try:
        yield tmp_path
    finally:
        _restore_conn(saved)


def _assert_no_side_effect(directory: Path, before: dict[str, int], target_name: str = "aicontrol.db") -> None:
    assert not (directory / target_name).exists(), "库文件不存在时不允许被建出来"
    assert _snapshot(directory) == before, "目录里不允许出现任何新文件（含 -wal / -shm / 状态文件）"


# ── run_optional_backfill：本条目要修的主入口 ────────────────────────────────

def test_run_optional_backfill_dry_run_does_not_create_db(missing_db):
    before = _snapshot(missing_db)

    out = db.run_optional_backfill("point_ledgers", apply=False)

    _assert_no_side_effect(missing_db, before)
    assert out["skipped"] == "missing_db"
    assert out["apply"] is False
    assert out["changed"] is False
    assert out["candidates"] == 0
    assert out["backfilled"] == 0 and out["merged"] == 0


def test_run_optional_backfill_apply_does_not_create_db(missing_db):
    """--apply 也要判：没有库就谈不上「写」，不能先建一个空库再报 missing_table。"""
    before = _snapshot(missing_db)

    out = db.run_optional_backfill("checkin_records", apply=True)

    _assert_no_side_effect(missing_db, before)
    assert out["skipped"] == "missing_db"
    assert out["changed"] is False


def test_run_optional_backfill_never_opens_a_connection(missing_db, monkeypatch):
    """结构断言：缺库分支必须判在打开连接之前，不只是「碰巧没建文件」。"""
    def boom():
        raise AssertionError("库文件不存在时不应该打开连接")

    monkeypatch.setattr(db, "conn", boom)
    out = db.run_optional_backfill("point_ledgers", apply=False)

    assert out["skipped"] == "missing_db"


# ── 只读普查 / 统计函数：缺库 ≠ 库里有 0 行 ───────────────────────────────────

@pytest.mark.parametrize("name", [
    "legacy_backfill_pending",
    "legacy_backfill_collectable",
    "owner_zero_census",
    "optional_backfill_pending",
])
def test_census_helpers_return_none_without_db(missing_db, name):
    before = _snapshot(missing_db)

    result = getattr(db, name)()

    _assert_no_side_effect(missing_db, before)
    assert result is None, f"{name}() 读不到库应返回 None（既有的「读不到」语义）"


def test_find_accounts_returns_empty_without_db(missing_db):
    before = _snapshot(missing_db)

    assert db.find_accounts("任意别名") == []

    _assert_no_side_effect(missing_db, before)


# ── 口径基准：assign_account_owner 原本就有守卫，不能被同族改动带坏 ─────────────

def test_assign_account_owner_still_reports_missing_db(missing_db):
    before = _snapshot(missing_db)

    out = db.assign_account_owner(1, 2, apply=False)

    _assert_no_side_effect(missing_db, before)
    assert out["skipped"] == "missing_db"


# ── 守卫不能把正常库打成 missing_db：库在时 dry-run 照常报数、一行不写 ──────────

def test_dry_run_still_reports_without_writing_when_db_exists(live_db):
    account = db.insert("accounts", {"platform": "demo", "alias": "甲", "status": "active",
                                    "created_at": db.now(), "owner_id": 0})
    db.insert("point_ledgers", {"account_id": account, "ts": db.now(), "change": 5,
                                "balance_after": 5, "reason": "signin", "ref_id": "r1",
                                "note": "", "owner_id": 0})
    before_rows = int(db.conn().execute("SELECT COUNT(*) FROM point_ledgers").fetchone()[0])

    out = db.run_optional_backfill("point_ledgers", apply=False)

    assert out["skipped"] == ""
    assert out["candidates"] == 1 and out["no_owner"] == 1
    assert int(db.conn().execute("SELECT COUNT(*) FROM point_ledgers").fetchone()[0]) == before_rows
