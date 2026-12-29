"""条目 1/2/3（2026-12-26 批）：CLI 退出码可判 + 可选回填「同批互并」的计数口径。

· 退出码：backfill-legacy 的 failed → 3 / 有阻断行 → 1 / 无事可做或全处理完 → 0 / 缺库 → 2；
  --json 带 exit_code；--help 写清四个码；subprocess 证明真实进程退出码与返回值一致。
  assign-owner 与 backfill-legacy 同一套码（failed → 3，其余 skipped → 1）。
· 计数口径：同一批同天然键的第二条单列成 same_batch_dup（merged 的子集），
  dry-run 五项与 --apply 逐项相等、计数不漏行，真跑后不留在 0 号，审计字段一致。
· 预检：第五节的「转移 / 并入已有属主行 / 同批互并」与同一份库上真跑的数字一致。

设计：docs/superpowers/specs/2026-12-26-cli-exit-and-count-design.md
"""
import json
import os
import subprocess
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import cli, config, db

from conftest import subprocess_data_dir  # noqa: E402
from app.db import init_db, reset_data
from app.services import multi_switch_preflight as preflight

OWNER = 7
LEDGER_AUDIT = "legacy_ledger_backfill"
COUNT_KEYS = ("backfilled", "merged", "same_batch_dup", "merged_ids", "same_batch_dup_ids")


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
    return int(db.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(row.values())).lastrowid)


def _account(owner: int, alias: str = "甲账号") -> int:
    return _insert("accounts", {"platform": "demo", "alias": alias, "status": "active",
                                "created_at": db.now(), "credential_ref": "", "owner_id": owner})


def _user(username: str = "alice") -> int:
    return _insert("users", {"username": username, "salt": "s", "password_hash": "x", "role": "admin",
                             "owner_id": 0, "created_at": db.now()})


def _ledger(account_id: int, owner: int, *, ref: str, ts: str = "2026-12-20T09:00:00") -> int:
    return _insert("point_ledgers", {"account_id": account_id, "ts": ts, "change": 10,
                                     "balance_after": 100, "reason": "signin", "ref_id": ref,
                                     "note": "", "owner_id": owner})


def _owners_raw(table: str) -> dict:
    """绕过 owner 重写读全量（作用域内 db.all 看不到 0 号行）。"""
    rows = db.conn().execute(f"SELECT id, owner_id FROM {table} ORDER BY id").fetchall()
    return {int(r["id"]): int(r["owner_id"]) for r in rows}


def _audits(action: str) -> list:
    return db.all("SELECT * FROM audit_logs WHERE action = ? ORDER BY id", (action,))


# ── 条目 1：退出码 ────────────────────────────────────────────────────────────
def test_exit_code_taxonomy_is_stable():
    """四个码是脚本契约：改动等于破坏调用方，锁住数值。"""
    assert (cli.EXIT_OK, cli.EXIT_SKIPPED, cli.EXIT_MISSING_DB, cli.EXIT_FAILED) == (0, 1, 2, 3)


def test_help_documents_exit_codes(capsys):
    """--help 必须让脚本作者看得懂每个码（文案来自共享常量，防止与实现漂移）。"""
    for command in ("backfill-legacy", "assign-owner"):
        with pytest.raises(SystemExit) as exc:
            cli.main([command, "--help"])
        assert exc.value.code == 0
        out = capsys.readouterr().out
        assert "退出码" in out
    # 详细口径由同一个常量提供：三个非 0 码都要有解释
    for text in ("该处理却没处理", "库文件不存在", "整批失败"):
        assert text in cli.EXIT_CODES_HELP


def test_backfill_exit_zero_when_nothing_to_do(capsys):
    """没有 0 号行 = 无事可做，退出码 0（不能因为「什么都没做」就报错）。"""
    _account(OWNER)
    rc = cli.main(["backfill-legacy", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == cli.EXIT_OK
    assert payload["exit_code"] == cli.EXIT_OK
    assert payload["steps"]["point_ledgers"]["candidates"] == 0


def test_backfill_exit_zero_when_all_rows_handled_despite_no_ref(capsys):
    """全部可处理行都处理了 + 无天然键行照常在 → 0：skipped_no_ref 是设计内正常态，不算阻断。"""
    account_id = _account(OWNER)
    _ledger(account_id, 0, ref="signin:1:2026-12-20")
    _ledger(account_id, 0, ref="", ts="2026-12-20T10:00:00")

    rc = cli.main(["backfill-legacy", "--step", "point_ledgers"])
    out = capsys.readouterr().out

    assert rc == cli.EXIT_OK
    assert "无天然键跳过 1" in out
    assert "结论：" in out and "退出码 0" in out


def test_backfill_exit_one_when_rows_have_no_owner(capsys):
    """账号自己还没定归属：该处理却没处理 → 1（脚本据此知道「没做完」）。"""
    account_id = _account(0, "无主账号")
    _ledger(account_id, 0, ref="signin:2:2026-12-20")

    rc = cli.main(["backfill-legacy", "--step", "point_ledgers", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == cli.EXIT_SKIPPED == 1
    assert payload["exit_code"] == 1
    assert payload["steps"]["point_ledgers"]["no_owner"] == 1


def test_backfill_exit_one_when_account_deleted(capsys):
    """账号已删：行永远认领不到人，同样算「该处理却没处理」→ 1。"""
    account_id = _account(OWNER)
    _ledger(account_id, 0, ref="signin:3:2026-12-20")
    conn = db.conn()
    conn.execute("PRAGMA foreign_keys = OFF")
    gone = _ledger(999_999, 0, ref="signin:gone:2026-12-20")
    conn.execute("PRAGMA foreign_keys = ON")

    rc = cli.main(["backfill-legacy", "--step", "point_ledgers", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == cli.EXIT_SKIPPED
    assert payload["steps"]["point_ledgers"]["no_account_ids"] == [gone]


def test_backfill_exit_three_when_step_failed(monkeypatch, capsys):
    """整批失败（异常回滚）必须与「没东西可做」区分开：3 而不是 0/1。"""
    def boom(table, apply=False):
        out = db._optional_backfill_result(table, apply)
        out.update({"skipped": "failed", "error": "UNIQUE constraint failed"})
        return out

    monkeypatch.setattr(db, "run_optional_backfill", boom)

    rc = cli.main(["backfill-legacy", "--step", "point_ledgers"])
    out = capsys.readouterr().out

    assert rc == cli.EXIT_FAILED == 3
    assert "整批失败" in out and "UNIQUE constraint failed" in out


def test_assign_owner_exit_codes_aligned_with_backfill(monkeypatch, capsys):
    """assign-owner 与 backfill-legacy 用同一套码：failed → 3，其余 skipped → 1，正常 → 0。"""
    owner_id = _user()
    first = _account(OWNER, "工作号甲")
    _account(OWNER, "工作号乙")

    assert cli.main(["assign-owner", "--account", str(first), "--owner", str(owner_id)]) == cli.EXIT_OK
    capsys.readouterr()

    assert cli.main(["assign-owner", "--account", "工作", "--owner", str(owner_id), "--json"]) == cli.EXIT_INVALID_ARG
    capsys.readouterr()

    def boom(*_args, **_kwargs):
        item = db.assign_owner_result(True)
        item.update({"skipped": "failed", "error": "整批回滚"})
        return item

    monkeypatch.setattr(db, "assign_account_owner", boom)
    assert cli.main(["assign-owner", "--account", str(first), "--owner", str(owner_id), "--apply"]) == cli.EXIT_FAILED


def test_process_exit_code_is_visible_to_scripts(tmp_path):
    """真的起一个进程：sys.exit(main()) 拿到的码就是脚本能判的码。

    子进程跑在自己那份库副本上（subprocess_data_dir）：共用同一个库时它退出会把 -wal/-shm
    删掉，父进程里后台线程缓存的连接还指着旧 wal-index，会把 WAL 写花。
    """
    account_id = _account(0, "无主账号")
    _ledger(account_id, 0, ref="signin:4:2026-12-20")
    env = {**os.environ, "AICTRL_AUTH": "multi", "AICTRL_SEED": "0",
           "AICTRL_DATA_DIR": str(subprocess_data_dir(tmp_path)),
           "PYTHONPATH": str(_HERE.parent)}
    env.pop("AICTRL_ALLOW_DATA_RESET", None)

    proc = subprocess.run([sys.executable, "-m", "app.cli", "backfill-legacy", "--step", "point_ledgers"],
                          cwd=str(_HERE.parent), env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)

    assert proc.returncode == cli.EXIT_SKIPPED
    assert "退出码 1" in proc.stdout


# ── 条目 2：同批互并的计数口径 ────────────────────────────────────────────────
def test_same_batch_dup_is_split_from_owner_merge():
    """同批同天然键的第二条：单列 same_batch_dup，且 dry-run 与 apply 逐项相等、真跑后不留在 0 号。"""
    account_id = _account(OWNER)
    first = _ledger(account_id, 0, ref="signin:1:2026-12-20", ts="2026-12-20T08:00:00")
    second = _ledger(account_id, 0, ref="signin:1:2026-12-20", ts="2026-12-20T09:00:00")

    dry = db.run_optional_backfill("point_ledgers")

    assert (dry["backfilled"], dry["merged"], dry["same_batch_dup"]) == (1, 1, 1)
    assert dry["merged_ids"] == [second]                  # merged 仍是总数（向后兼容）
    assert dry["same_batch_dup_ids"] == [second]          # 子集 = 「并进本批刚转走的那条」
    assert dry["candidates"] == (dry["backfilled"] + dry["merged"] + dry["skipped_no_ref"]
                                 + dry["no_account"] + dry["no_owner"])

    applied = db.run_optional_backfill("point_ledgers", apply=True)
    assert {k: applied[k] for k in COUNT_KEYS} == {k: dry[k] for k in COUNT_KEYS}

    owners = _owners_raw("point_ledgers")
    assert owners == {first: OWNER}                       # 第二条已并进第一条并删除，不留 0 号
    # 审计 detail 是纯加法（2026-12-26 批）：旧键 merged_ids 仍是「被合并掉的 0 号行 id」，
    # 新键把「同批互并」单列出来，并记下本步自己的退出码（本文件上一批曾锁「审计字段不动」，
    # 那条断言随本批的加法契约更新；旧键仍逐项锁在这里）。
    detail = json.loads(_audits(LEDGER_AUDIT)[0]["detail"])
    assert detail["merged_ids"] == [second]
    assert detail["same_batch_dup"] == 1 and detail["same_batch_dup_ids"] == [second]
    assert detail["exit_code"] == 0


def test_same_batch_dup_excludes_merge_into_existing_owner_row():
    """并进「已有属主行」不算同批互并：两种合并的处置完全不同，报表必须能分开。"""
    account_id = _account(OWNER)
    keep = _ledger(account_id, OWNER, ref="signin:1:2026-12-20", ts="2026-12-20T10:00:00")
    orphan = _ledger(account_id, 0, ref="signin:1:2026-12-20", ts="2026-12-20T08:00:00")

    dry = db.run_optional_backfill("point_ledgers")

    assert (dry["backfilled"], dry["merged"], dry["same_batch_dup"]) == (0, 1, 0)
    assert dry["merged_ids"] == [orphan] and dry["same_batch_dup_ids"] == []

    applied = db.run_optional_backfill("point_ledgers", apply=True)
    assert {k: applied[k] for k in COUNT_KEYS} == {k: dry[k] for k in COUNT_KEYS}
    assert _owners_raw("point_ledgers") == {keep: OWNER}


def test_three_rows_same_key_keep_counts_and_outcome_in_sync():
    """三条同键 0 号行：1 转移 + 2 同批互并，计数与真跑结果都不能漏行。"""
    account_id = _account(OWNER)
    first = _ledger(account_id, 0, ref="signin:1:2026-12-20", ts="2026-12-20T07:00:00")
    second = _ledger(account_id, 0, ref="signin:1:2026-12-20", ts="2026-12-20T08:00:00")
    third = _ledger(account_id, 0, ref="signin:1:2026-12-20", ts="2026-12-20T09:00:00")

    dry = db.run_optional_backfill("point_ledgers")
    applied = db.run_optional_backfill("point_ledgers", apply=True)

    assert (dry["backfilled"], dry["merged"], dry["same_batch_dup"]) == (1, 2, 2)
    assert dry["same_batch_dup_ids"] == [second, third]
    assert {k: applied[k] for k in COUNT_KEYS} == {k: dry[k] for k in COUNT_KEYS}
    owners = _owners_raw("point_ledgers")
    assert owners == {first: OWNER}
    row = db.conn().execute("SELECT ts FROM point_ledgers WHERE id = ?", (first,)).fetchone()
    assert str(row["ts"]) == "2026-12-20T07:00:00"        # 合并取更早的发生时间


def test_result_shape_keeps_count_fields_when_skipped(monkeypatch, tmp_path):
    """跳过态（缺库）也要有这两个键且为 0：调用方不必按情形分支。"""
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "nope.db")

    result = db.run_optional_backfill("point_ledgers")

    assert result["skipped"] == "missing_db"
    assert result["same_batch_dup"] == 0 and result["same_batch_dup_ids"] == []
    assert not (tmp_path / "nope.db").exists()


# ── 条目 3：预检的「转移 / 合并」口径 ──────────────────────────────────────
def test_preflight_optional_counts_match_real_run():
    """预检说「转移 1 / 同批互并 1」，同一份库上真跑就应当是 backfilled 1 / merged 1。"""
    account_id = _account(OWNER)
    _ledger(account_id, 0, ref="signin:1:2026-12-20", ts="2026-12-20T08:00:00")
    _ledger(account_id, 0, ref="signin:1:2026-12-20", ts="2026-12-20T09:00:00")

    report = preflight.report()
    info = report["optional_backfill"]["tables"]["point_ledgers"]
    assert (info["owner_zero"], info["backfillable"], info["conflicts"]) == (2, 2, 0)
    assert info["same_batch_dup"] == 1
    moved = info["backfillable"] - info["conflicts"] - info["same_batch_dup"]
    assert moved == 1
    assert report["optional_backfill"]["same_batch_dup"] == 1

    dry = db.run_optional_backfill("point_ledgers")
    assert (moved, info["conflicts"] + info["same_batch_dup"]) == (dry["backfilled"], dry["merged"])

    applied = db.run_optional_backfill("point_ledgers", apply=True)
    assert (applied["backfilled"], applied["merged"], applied["same_batch_dup"]) == (1, 1, 1)
    assert len(_owners_raw("point_ledgers")) == 1

    text = preflight.render(report)
    assert "同批互并 1" in text and "转移 1" in text


def test_preflight_optional_conflicts_stay_conflicts():
    """并进「已有属主行」在预检里仍算 conflicts，不能被误算成同批互并。"""
    account_id = _account(OWNER)
    _ledger(account_id, OWNER, ref="signin:1:2026-12-20", ts="2026-12-20T10:00:00")
    _ledger(account_id, 0, ref="signin:1:2026-12-20", ts="2026-12-20T08:00:00")

    info = preflight.report()["optional_backfill"]["tables"]["point_ledgers"]

    assert (info["backfillable"], info["conflicts"], info["same_batch_dup"]) == (1, 1, 0)
    dry = db.run_optional_backfill("point_ledgers")
    assert (dry["backfilled"], dry["merged"], dry["same_batch_dup"]) == (0, 1, 0)
