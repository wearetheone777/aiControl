"""条目 2（2026-12-26 批）：doctor 给出可直接复制的下一步（命令 + 预期退出码 + 应看到的变化）。

锁住四件事：
1. 命令里的 id 是库里查到的真实账号 / 用户 id（不是 <id> 占位符）；
2. 预期退出码与 CLI 契约同一套码，并随库状态变化（有 no_owner → 1）；
3. 四张回填表那批指向 preflight-multi + 启动时 migrate()，不再误导人去跑 backfill-legacy；
4. 全程只读、只给 dry-run 形态：不写审计、不建库、任何 command 都不含 --apply。

设计：docs/superpowers/specs/2026-12-26-audit-fields-and-doctor-next-steps-design.md
"""
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import cli, config, db
from app.db import init_db, reset_data
from app.services import doctor

OWNER = 7


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _insert(table: str, row: dict) -> int:
    cols = ", ".join(row)
    marks = ", ".join("?" * len(row))
    return int(db.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(row.values())).lastrowid)


def _account(owner: int, alias: str = "账号") -> int:
    return _insert("accounts", {"platform": "demo", "alias": alias, "status": "active",
                                "created_at": db.now(), "credential_ref": "", "owner_id": owner})


def _user(username: str = "alice") -> int:
    return _insert("users", {"username": username, "salt": "s", "password_hash": "x", "role": "admin",
                             "owner_id": 0, "created_at": db.now()})


def _ledger(account_id: int, owner: int = 0, ref: str = "signin:1:2026-12-26") -> int:
    return _insert("point_ledgers", {"account_id": account_id, "ts": "2026-12-26T09:00:00", "change": 5,
                                     "balance_after": 5, "reason": "signin", "ref_id": ref, "note": "",
                                     "owner_id": owner})


def _expiry(account_id: int, owner: int = 0) -> int:
    return _insert("point_expiries", {"account_id": account_id, "points": 10, "expire_at": "2027-01-31",
                                      "notified_flags": "{}", "status": "pending", "source": "reported",
                                      "ref_id": "", "label": "", "owner_id": owner})


def _report() -> dict:
    return doctor.run(include_host=False)


def _steps() -> list:
    return _report()["next_steps"]


def _by_key(key: str) -> dict:
    for step in _steps():
        if step["key"] == key:
            return step
    raise AssertionError(f"没有 key={key} 的下一步；实际 {[step['key'] for step in _steps()]}")


def _all_text(step: dict) -> str:
    return " ".join(str(step.get(name) or "") for name in ("title", "command", "expect", "note"))


# ── 结构与空态 ──────────────────────────────────────────────────────────────
def test_report_exposes_next_steps_shape_even_when_nothing_to_do():
    report = _report()

    assert report["next_steps"] == [] and isinstance(report["next_steps"], list)
    assert "MULTI-SWITCH-RUNBOOK" in report["next_steps_note"] and "只读" in report["next_steps_note"]


def test_every_step_has_the_same_keys_and_a_known_exit_code():
    _user()
    _account(0, "无主号")
    _account(OWNER, "已归属")
    _expiry(_account(OWNER, "有到期"), 0)

    steps = _steps()

    assert steps
    for step in steps:
        assert set(step) == {"key", "title", "command", "expect_exit_code", "expect", "note"}
        assert step["expect_exit_code"] in (None, 0, 1, 2, 3)


# ── 真实 id + 预期退出码 ─────────────────────────────────────────────────────
def test_assign_step_uses_real_ids_from_the_database():
    _account(OWNER, "已归属")            # id 1，不属于候选
    uid = _user()                        # users id 1
    aid = _account(0, "无主号")          # accounts id 2
    _ledger(aid, 0, ref="signin:1:2026-12-26")

    step = _by_key("assign_owner")

    assert step["command"] == f"python -m app.cli assign-owner --account {aid} --owner {uid}"
    assert "<" not in step["command"] and ">" not in step["command"]
    assert step["expect_exit_code"] == 0
    assert "一行都不写" in step["expect"] or "dry-run" in step["expect"]
    assert "--apply" not in step["command"]


def test_assign_step_says_create_admin_when_no_usable_owner_exists():
    aid = _account(0, "无主号")
    _ledger(aid, 0, ref="signin:2:2026-12-26")

    step = _by_key("create_admin")

    assert step["command"] == "" and step["expect_exit_code"] is None
    assert "先建管理员" in step["title"]
    assert "assign-owner" in _all_text(step)          # 说明下一步会给出带真实 id 的命令
    assert "<id>" not in _all_text(step)


def test_assign_step_lists_at_most_five_accounts_and_mentions_the_rest():
    uid = _user()
    for index in range(7):
        aid = _account(0, f"无主号{index}")
        _ledger(aid, 0, ref=f"signin:{index}:2026-12-26")

    step = _by_key("assign_owner")

    assert step["command"].count("--account") == 5
    assert f"--owner {uid}" in step["command"]
    assert "另有 2 个" in _all_text(step)


# ── 可选回填：dry-run 形态 + 预期退出码随库状态变化 ──────────────────────────
def test_optional_backfill_step_is_dry_run_and_expects_zero():
    account_id = _account(OWNER)
    _ledger(account_id, 0, ref="signin:1:2026-12-26", )
    _ledger(account_id, 0, ref="signin:1:2026-12-26")

    step = _by_key("backfill_optional")

    assert step["command"] == "python -m app.cli backfill-legacy"
    assert "--apply" not in step["command"]
    assert step["expect_exit_code"] == 0
    assert "可转移 1" in step["expect"] and "合并 1" in step["expect"]
    assert "无天然键" in step["expect"]


def test_optional_backfill_step_expects_one_when_rows_cannot_be_collected():
    owned = _account(OWNER, "已归属")
    unowned = _account(0, "无主号")
    _ledger(owned, 0, ref="signin:1:2026-12-26")
    _ledger(unowned, 0, ref="signin:2:2026-12-26")

    step = _by_key("backfill_optional")

    assert step["expect_exit_code"] == db.EXIT_SKIPPED == 1
    assert "1" in step["note"] or "1 表示" in step["note"] or "账号仍无主" in step["note"]


# ── 四张回填表：指向 preflight-multi，不再指向 backfill-legacy ─────────────────
def test_four_backfill_tables_point_to_preflight_not_backfill_legacy():
    account_id = _account(OWNER)
    _expiry(account_id, 0)

    step = _by_key("preflight")
    migration = next(item for item in _report()["checks"] if item["key"] == "migration")

    assert step["command"] == "python -m app.cli preflight-multi"
    assert step["expect_exit_code"] == 0
    assert "migrate()" in _all_text(step)
    assert "四张回填表由启动时 migrate() 收" in migration["message"]
    assert "backfill-legacy 看不到它们" in migration["message"]


def test_no_step_ever_suggests_apply():
    uid = _user()
    unowned = _account(0, "无主号")
    _ledger(unowned, 0, ref="signin:1:2026-12-26")
    owned = _account(OWNER, "已归属")
    _ledger(owned, 0, ref="signin:2:2026-12-26")
    _expiry(owned, 0)
    assert uid

    for step in _steps():
        assert "--apply" not in step["command"], step


# ── 只读保证 ────────────────────────────────────────────────────────────────
def test_generating_next_steps_writes_nothing():
    uid = _user()
    aid = _account(0, "无主号")
    _ledger(aid, 0, ref="signin:1:2026-12-26")
    _expiry(_account(OWNER, "有到期"), 0)
    assert uid

    data_dir = Path(config.DATA_DIR)
    before_audit = int(db.scalar("SELECT COUNT(*) FROM audit_logs") or 0)
    before_files = {path.name for path in data_dir.iterdir()}
    before_owner = int(db.scalar("SELECT owner_id FROM accounts WHERE id = ?", (aid,)) or 0)

    _report()

    after_files = {path.name for path in data_dir.iterdir()}
    new_files = {name for name in after_files - before_files if not name.endswith(("-wal", "-shm"))}
    assert new_files == set()
    assert int(db.scalar("SELECT COUNT(*) FROM audit_logs") or 0) == before_audit
    assert int(db.scalar("SELECT owner_id FROM accounts WHERE id = ?", (aid,)) or 0) == before_owner == 0
    assert config.AUTH_MODE in ("single", "multi")


# ── CLI 文本模式 ────────────────────────────────────────────────────────────
def test_cli_doctor_prints_copyable_next_steps(capsys):
    _user()
    aid = _account(0, "无主号")
    _ledger(aid, 0, ref="signin:1:2026-12-26")

    cli.main(["doctor"])
    out = capsys.readouterr().out

    assert "下一步" in out
    assert "$ python -m app.cli assign-owner" in out
    assert "预期退出码 0" in out
    assert "跑完应看到" in out
    # 可复制的那几行（$ 开头）绝不能带 --apply；说明文字里提到「确认后按 runbook 执行 --apply」是允许的
    commands = [line for line in out.splitlines() if line.strip().startswith("$ ")]
    assert commands and all("--apply" not in line for line in commands)
