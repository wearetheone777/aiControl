"""assign-owner 参数错单独返回退出码 4（0/1/2/3 语义不变）。

契约：
- 4 = 参数错 / 用法错：--owner 非整数或 <=0、缺必需参数、未知参数、--account 为空、
  账号引用不存在（no_account）或前缀歧义（ambiguous_account）、目标用户不存在（no_user）。
- 0 完成 / 1 业务性跳过（回收站未带 --include-deleted、owner 作用域）/ 2 缺库 / 3 整批失败 —— 不变。
- --help 的 epilog（EXIT_CODES_HELP）与 --json 输出（exit_code / exit_codes / exit_code_meaning）都标注 4。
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


def _account(owner: int = 0, alias: str = "账号", status: str = "active") -> int:
    row = {"platform": "demo", "alias": alias, "status": status, "created_at": db.now(),
           "credential_ref": "", "owner_id": owner}
    if status == "deleted":
        row["deleted_at"] = db.now()
        row["deleted_prev_status"] = "active"
    return _insert("accounts", row)


def _user(username: str = "alice") -> int:
    return _insert("users", {"username": username, "salt": "s", "password_hash": "x", "role": "admin",
                             "owner_id": 0, "created_at": db.now()})


# ── 红：参数错退出码 4 ────────────────────────────────────────────────────────
def test_owner_non_integer_returns_4_without_system_exit():
    aid = _account(0, "甲")
    code = cli.main(["assign-owner", "--account", str(aid), "--owner", "abc"])
    assert code == 4 == cli.EXIT_INVALID_ARG


def test_owner_non_integer_json_emits_json_with_exit_code_4(capsys):
    aid = _account(0, "甲")
    code = cli.main(["assign-owner", "--account", str(aid), "--owner", "abc", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 4
    assert payload["exit_code"] == 4
    assert payload["error_kind"] == "invalid_argument"
    assert "4" in payload["exit_codes"] and "参数" in payload["exit_codes"]["4"]


def test_missing_required_owner_returns_4(capsys):
    aid = _account(0, "甲")
    code = cli.main(["assign-owner", "--account", str(aid)])
    assert code == 4
    assert "参数" in capsys.readouterr().err + capsys.readouterr().out


def test_owner_zero_is_parameter_error_4(capsys):
    aid = _account(0, "甲")
    uid = _user()
    assert uid > 0
    code = cli.main(["assign-owner", "--account", str(aid), "--owner", "0"])
    assert code == 4


def test_account_ref_not_found_is_parameter_error_4(capsys):
    uid = _user()
    code = cli.main(["assign-owner", "--account", "查无此号", "--owner", str(uid)])
    assert code == 4


def test_ambiguous_account_prefix_is_parameter_error_4(capsys):
    _account(0, "工作号甲")
    _account(0, "工作号乙")
    uid = _user()
    code = cli.main(["assign-owner", "--account", "工作", "--owner", str(uid), "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 4
    assert payload["skipped"] == "ambiguous_account"
    assert payload["exit_code"] == 4


def test_nonexistent_owner_user_is_parameter_error_4(capsys):
    aid = _account(0, "甲")
    code = cli.main(["assign-owner", "--account", str(aid), "--owner", "424242", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 4
    assert payload["skipped"] == "no_user"          # skipped 语义字符串保持不变，只改命令级退出码


def test_empty_account_ref_is_parameter_error_4(capsys):
    uid = _user()
    code = cli.main(["assign-owner", "--account", "   ", "--owner", str(uid)])
    assert code == 4


# ── 护栏：0/1/2/3 语义不变 ───────────────────────────────────────────────────
def test_ok_still_zero(capsys):
    aid = _account(0, "甲")
    uid = _user()
    assert cli.main(["assign-owner", "--account", str(aid), "--owner", str(uid)]) == 0
    assert cli.main(["assign-owner", "--account", str(aid), "--owner", str(uid), "--apply"]) == 0
    capsys.readouterr()


def test_business_skip_deleted_account_still_one(capsys):
    aid = _account(0, "回收站号", status="deleted")
    uid = _user()
    code = cli.main(["assign-owner", "--account", str(aid), "--owner", str(uid)])
    out = capsys.readouterr().out
    assert code == 1 == cli.EXIT_SKIPPED
    assert "deleted_account" in out


def test_missing_db_still_two(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "nope.db"))
    code = cli.main(["assign-owner", "--account", "1", "--owner", "1"])
    assert code == 2 == cli.EXIT_MISSING_DB


def test_failed_rollback_still_three(monkeypatch, capsys):
    aid = _account(0, "甲")
    uid = _user()

    def boom(*_args, **_kwargs):
        item = db.assign_owner_result(True)
        item.update({"skipped": "failed", "error": "整批回滚"})
        return item

    monkeypatch.setattr(db, "assign_account_owner", boom)
    assert cli.main(["assign-owner", "--account", str(aid), "--owner", str(uid), "--apply"]) == 3


def test_multi_account_severity_4_beats_business_skip_and_failure(monkeypatch, capsys):
    deleted = _account(0, "回收站号", status="deleted")
    aid = _account(0, "甲")
    uid = _user()
    code = cli.main(["assign-owner", "--account", str(deleted), "--account", "查无此号",
                     "--owner", str(uid)])
    out = capsys.readouterr().out
    assert code == 4
    assert "码 4 的 1 个" in out and "码 1 的 1 个" in out


# ── 帮助 / --json 标注 ───────────────────────────────────────────────────────
def test_help_and_json_document_exit_code_4(capsys):
    uid = _user()
    aid = _account(0, "甲")
    with pytest.raises(SystemExit) as exc:
        cli.main(["assign-owner", "--help"])
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    assert "退出码" in help_text
    assert "4  参数" in cli.EXIT_CODES_HELP or "4 " in cli.EXIT_CODES_HELP
    assert "参数" in cli.EXIT_CODES_HELP
    assert "backfill-legacy" in cli.EXIT_CODES_HELP

    code = cli.main(["assign-owner", "--account", str(aid), "--owner", str(uid), "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0 and payload["exit_code"] == 0
    assert set(payload["exit_codes"]) == {"0", "1", "2", "3", "4"}
    assert payload["exit_code_meaning"]
    assert "参数" in payload["exit_codes"]["4"]


def test_exit_code_constants_keep_old_values():
    assert (cli.EXIT_OK, cli.EXIT_SKIPPED, cli.EXIT_MISSING_DB, cli.EXIT_FAILED, cli.EXIT_INVALID_ARG) == (0, 1, 2, 3, 4)


# ── 真进程 ───────────────────────────────────────────────────────────────────
def test_subprocess_non_integer_owner_returns_4(tmp_path):
    """子进程跑在自己那份库副本上（subprocess_data_dir）：共用同一个库时它退出会把
    -wal/-shm 删掉，父进程里后台线程缓存的连接还指着旧 wal-index，会把 WAL 写花。"""
    aid = _account(0, "甲")
    uid = _user()
    env = {**os.environ, "AICTRL_SEED": "0", "AICTRL_DATA_DIR": str(subprocess_data_dir(tmp_path)),
           "PYTHONPATH": str(_HERE.parent)}
    env.pop("AICTRL_ALLOW_DATA_RESET", None)
    proc = subprocess.run([sys.executable, "-m", "app.cli", "assign-owner",
                           "--account", str(aid), "--owner", "abc", "--json"],
                          cwd=str(_HERE.parent), env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)

    assert proc.returncode == 4, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["exit_code"] == 4
    assert uid > 0
