"""条目 1：单模式 → 多用户切换预检（只读诊断）的契约测试。

预检要回答四件事：切 multi 后现有账号归谁、owner_id = 0 的存量行会变成什么、
哪些表还有孤儿行、切换前必须先做哪几步。全部只读：不跑 migrate、不写状态文件、不写审计。
"""
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import json

import pytest

from app import cli, config, db
from app.db import init_db, reset_data
from app.services import auth
from app.services import multi_switch_preflight as preflight


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _account(owner: int = 0, alias: str = "无主账号") -> int:
    return db.insert("accounts", {"platform": "workbuddy", "alias": alias, "status": "active",
                                 "created_at": db.now(), "owner_id": owner})


def _expiry(account_id: int, owner: int = 0) -> int:
    return db.insert("point_expiries", {"account_id": account_id, "points": 10, "expire_at": "2026-12-31",
                                        "notified_flags": "{}", "status": "pending", "source": "reported",
                                        "ref_id": "", "label": "", "owner_id": owner})


def _ledger(account_id: int, owner: int = 0) -> int:
    return db.insert("point_ledgers", {"account_id": account_id, "ts": db.now(), "change": 5,
                                       "balance_after": 5, "reason": "signin", "ref_id": "", "note": "",
                                       "owner_id": owner})


def _notice(owner: int = 0) -> int:
    return db.insert("notifications", {"channel": "webhook", "level": "info", "title": "测试", "payload": "",
                                       "status": "sent", "error": "", "event": "test", "dedup_key": "",
                                       "sent_at": db.now(), "owner_id": owner})


def _user(username: str = "alice", role: str = "user") -> int:
    uid = db.insert("users", {"username": username, "password_hash": "x", "salt": "y", "role": role,
                              "owner_id": 0, "disabled": 0, "created_at": db.now()})
    db.conn().execute("UPDATE users SET owner_id = ? WHERE id = ?", (uid, uid))
    return uid


def _table_counts() -> dict:
    out = {}
    for table in db.TABLES:
        out[table] = int(db.conn().execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    return out


def test_report_predicts_first_admin_adoption():
    """users 为空：切 multi 后首次初始化会把全部 owner_id = 0 的行归给该管理员。"""
    first = _account()
    _account()
    _expiry(first)
    _ledger(first)
    _notice()

    report = preflight.report()
    census = db.owner_zero_census()

    assert report["auth_mode"] == "single"
    assert report["users"]["total"] == 0
    assert report["accounts"]["total"] == 2
    assert report["accounts"]["unowned"] == 2
    assert report["adoption"]["mode"] == "first_admin"
    assert report["adoption"]["rows"] == census["total"] >= 5
    assert report["adoption"]["tables"]["accounts"] == 2
    assert report["adoption"]["tables"]["point_ledgers"] == 1
    flat = " ".join(report["steps"])
    assert "备份" in flat and "管理员" in flat
    text = preflight.render(report)
    assert "切换预检" in text and "首个管理员" in text


def test_report_flags_blocked_when_users_already_exist():
    """users 非空、账号仍 0 号：initialize() 不会再跑，这批数据永久无主 → 必须是 blocked。"""
    _user("alice")
    _account(0)

    report = preflight.report()

    assert report["adoption"]["mode"] == "blocked"
    assert report["users"]["total"] == 1
    assert any("归属" in step for step in report["steps"])
    assert any("普通用户" in risk for risk in report["risks"])


def test_report_says_none_when_everything_has_owner():
    uid = _user("alice")
    account = _account(uid)
    _ledger(account, uid)
    _notice(uid)

    report = preflight.report()

    assert report["adoption"]["mode"] == "none"
    assert report["adoption"]["rows"] == 0
    assert report["accounts"]["unowned"] == 0


def test_report_is_read_only(monkeypatch):
    """只读证明：写入口全部被替换成「一调用就炸」，预检照样出报告，且数据一行没变。"""
    account = _account()
    _ledger(account)
    _notice()

    def boom(*_args, **_kwargs):
        raise AssertionError("切换预检不应该写库")

    # 先删掉启动时写下的迁移状态文件：预检不该把它重新写出来
    state_file = Path(config.DATA_DIR) / "migration-state.json"
    state_file.unlink(missing_ok=True)
    before = _table_counts()
    with monkeypatch.context() as patch:          # 用 context：出作用域就还原，别影响 fixture 收尾
        for name in ("tx", "execute", "insert", "update", "migrate", "init_db"):
            patch.setattr(db, name, boom)
        report = preflight.report()

    assert report["users"]["total"] == 0
    assert _table_counts() == before
    assert not state_file.exists()
    assert db.conn().execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0] == 0


def test_cli_preflight_does_not_run_migration(monkeypatch, capsys):
    """CLI 子命令必须跳过 init_db()：那是会跑 migrate 的写入口。"""
    _account()

    def boom():
        raise AssertionError("preflight-multi 不应该跑迁移")

    monkeypatch.setattr(db, "migrate", boom)
    rc = cli.main(["preflight-multi"])
    out = capsys.readouterr().out

    assert rc == 0
    assert "切换预检" in out


def test_cli_preflight_json_output(monkeypatch, capsys):
    _account()
    rc = cli.main(["preflight-multi", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert payload["adoption"]["mode"] == "first_admin"
    assert payload["accounts"]["total"] == 1


def test_cli_preflight_missing_database(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "nope.db")
    rc = cli.main(["preflight-multi"])
    out = capsys.readouterr().out

    assert rc == 2
    assert "找不到数据库" in out
    assert not (tmp_path / "nope.db").exists()      # 不允许顺手建一个空库


# ── settings 的全局键不属于「首个管理员会收走」的行（本批修正）──────────────────
# initialize() 对 settings 明确跳过 gateway_* 与全局共享键：它们的正式归属就是 owner 0，
# 全库读取（网关、定时备份、云端同步、会话天数）都按 0 号读。以前的预检把这几行也算进
# 「首个管理员会一次性收走 N 行」，真库副本实测多报 1 行（1022 vs 实际 1021）；切完之后
# settings 里残留的全局键又让 mode 判成 blocked，risks 打出「严重：**0** 个账号自身 owner_id=0」。

def _settings(key: str, value: str = "1", owner: int = 0) -> None:
    db.execute("INSERT INTO settings (owner_id, key, value, updated_at) VALUES (?, ?, ?, ?)",
               (owner, key, value, db.now()))


def _rows_owned_by(uid: int) -> int:
    total = 0
    for table in db.OWNED_TABLES:
        columns = {row["name"] for row in db.conn().execute(f"PRAGMA table_info({table})")}
        if "owner_id" in columns:
            total += int(db.conn().execute(
                f"SELECT COUNT(*) FROM {table} WHERE owner_id = ?", (uid,)).fetchone()[0])
    return total


def test_adoption_rows_match_what_initialize_really_takes():
    """预检报的行数必须等于 initialize() 实际收走的行数——这是它存在的唯一意义。"""
    account = _account()
    _expiry(account)
    _ledger(account)
    _settings("gateway_state", "{}")          # 全局键：initialize 不动它
    _settings("checkin_window", "9")          # 普通键：跟着管理员走

    report = preflight.report()
    zero_before = db.owner_zero_census()["total"]

    assert report["adoption"]["global_settings"] == 1
    assert report["adoption"]["rows"] == zero_before - 1
    assert report["adoption"]["tables"]["settings"] == 1

    auth.initialize("root", "test-password-123")
    uid = int(auth.first_owner_id())

    assert _rows_owned_by(uid) == report["adoption"]["rows"]
    assert not any("严重" in risk for risk in report["risks"])


def test_only_global_settings_left_is_not_blocked():
    """切完后 settings 的全局键仍固定在 0 号——这是设计，不是「业务数据无主」。"""
    uid = _user("alice")
    account = _account(uid)
    _ledger(account, uid)
    _settings("session_days", "7")            # 全局键之一

    report = preflight.report()

    assert report["adoption"]["rows"] == 0
    assert report["adoption"]["global_settings"] == 1
    assert report["adoption"]["mode"] == "none"
    assert not any("严重" in risk for risk in report["risks"])
    assert "全局" in preflight.render(report)
