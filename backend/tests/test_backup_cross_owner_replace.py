"""条目 1 回归：multi 下管理员 replace 还原不得跨 owner 清库（跨用户清库防护）。

复现的缺陷：
- `_clear()` 走 `db.execute("DELETE FROM ...")`，而 db_scope 只在 `_owner_var is not None` 时重写 SQL；
  管理员作用域是「读全部」（owner=None）+ write_owner=管理员，整条重写链不激活 →
  DELETE 没有 owner 条件 → 整表连带别的 owner 的行一起删。
- 同一段里的 `UPDATE lottery_records SET account_id = NULL` / `UPDATE gateway_usage SET key_id = NULL`
  也没有 owner 条件，把别人的引用一并置空。
- `_verify_restore()` 按全表计数核对，管理员作用域下数的是所有人的行。

本批口径（设计稿 §3 方案 a）：multi 下 replace 只清「还原者自己」的 owner 范围（还原出来的行也归还原者，两者一致），
别的 owner 的数据一行不动；single 模式 / 无作用域仍是整表清空（行为不变）。
summary.scope 把「清了谁的、保留了谁」写进还原记录，作为审计字段。
"""
import base64
import json
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest
from cryptography.fernet import Fernet

from app import config, db, security
from app.db import init_db, reset_data
from app.services import backup_service
from app.services import settings as st

ADMIN, ALICE, BOB, CAROL = 7, 11, 12, 13
PW = "pw-cross-owner"
SETTING_KEY = next(key for key in st.TEXT_KEYS if key not in ("daily_report_time", "auto_backup_time"))
CARRIED = ("accounts", "settings", "custom_platforms", "tasks", "checkin_records", "point_ledgers", "lottery_records")


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(config, "SECRET_KEY_PATH", tmp_path / "data" / ".secret.key")
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    security._fernet.cache_clear()
    init_db()
    reset_data()
    yield
    reset_data()
    security._fernet.cache_clear()


def _lottery_id() -> int:
    row = db.one("SELECT id FROM lotteries LIMIT 1")
    if row:
        return int(row["id"])
    return db.insert("lotteries", {"platform": "badazi", "name": "每日抽奖", "cost_points": 0,
                                   "enabled": 1, "prizes": "[]", "created_at": db.now()})


def _seed(owner: int) -> int:
    """在指定 owner 作用域里种一整套可备份数据，返回账号 id。"""
    with db.owner_scope(owner, write_owner=owner):
        account_id = db.insert("accounts", {"platform": "doubao", "alias": f"豆包-{owner}", "status": "active",
                                            "credential_ref": "", "created_at": db.now()})
        db.insert("custom_platforms", {"key": f"plat{owner}", "name": f"平台{owner}", "note": "",
                                       "fields": "[]", "template": "{}",
                                       "created_at": db.now(), "updated_at": db.now()})
        db.execute("INSERT INTO settings (owner_id, key, value, updated_at) VALUES (?, ?, ?, ?)",
                   (owner, SETTING_KEY, json.dumps(f"v{owner}"), db.now()))
        db.insert("tasks", {"name": f"任务{owner}", "cron": "0 8 * * *", "enabled": 1,
                            "adapter_actions": json.dumps(["checkin"]), "options_json": "",
                            "retry_step": 0, "created_at": db.now()})
        db.insert("checkin_records", {"account_id": account_id, "checkin_date": "2026-12-25", "result": "ok",
                                      "gained_points": 10, "points_before": 0, "points_after": 10,
                                      "streak_days": 1, "attempts": 1, "code": "", "channel": "http",
                                      "detail_json": "{}", "started_at": db.now(), "finished_at": db.now()})
        db.insert("point_ledgers", {"account_id": account_id, "ts": db.now(), "change": 10,
                                    "balance_after": 10, "reason": "checkin", "ref_id": "", "note": ""})
        db.insert("lottery_records", {"lottery_id": _lottery_id(), "account_id": account_id, "ts": db.now(),
                                      "cost_points": 0, "won_points": 5, "prize": "小奖"})
    return account_id


def _tally() -> dict[str, dict[int, int]]:
    """按表按 owner 统计行数（管理员视角读全部）。"""
    with db.owner_scope(None):
        out = {}
        for table in CARRIED:
            out[table] = {int(r["owner_id"]): int(r["n"])
                          for r in db.all(f"SELECT owner_id, COUNT(*) AS n FROM {table} GROUP BY owner_id")}
        return out


def _fmt(tally: dict[str, dict[int, int]]) -> str:
    return "；".join(table + "=" + (", ".join(f"owner{owner}:{count}" for owner, count in sorted(counts.items())) or "空")
                    for table, counts in tally.items())


def _seal_plain(payload: dict, version: int) -> dict:
    salt = b"0123456789abcdef"
    token = Fernet(backup_service._derive(PW, salt, backup_service.ITERATIONS)).encrypt(
        json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    return {"format": backup_service.FORMAT, "version": version, "created_at": db.now(),
            "kdf": {"name": "pbkdf2-sha256", "iterations": backup_service.ITERATIONS,
                    "salt": base64.b64encode(salt).decode()},
            "cipher": "fernet", "token": token.decode(), "summary": {}}


def _legacy_envelope() -> dict:
    """v1 旧格式：只有账号 / 设置 / 自定义平台，不含历史表，行里也没有 owner_id 字段。"""
    payload = {"accounts": [{"id": 1, "platform": "doubao", "alias": "旧备份账号", "status": "active",
                             "credential": "", "unreadable": False, "has_credential": False,
                             "created_at": db.now(), "last_checkin_at": None, "proxy_label": None,
                             "proxy_source_id": None}],
               "proxies": [], "settings": {SETTING_KEY: "legacy"},
               "custom_platforms": [{"key": "legacyplat", "name": "旧格式平台", "note": "",
                                     "fields": [], "template": {}}],
               "includes_credentials": True, "gateway_keys": [], "gateway_settings": {},
               "counts": {"accounts": 1, "proxies": 0}}
    return _seal_plain(payload, version=1)


# ---------------------------------------------------------------- 主复现：跨 owner 清库
def test_admin_replace_restore_keeps_other_owners_data():
    """管理员 replace 还原自己的备份：别的 owner 的账号 / 设置 / 平台 / 任务 / 历史一行都不能掉。"""
    _seed(ADMIN)
    _seed(ALICE)
    _seed(BOB)
    with db.owner_scope(ADMIN, write_owner=ADMIN):
        envelope = backup_service.export(PW)
    before = _tally()
    with db.owner_scope(None, write_owner=ADMIN):
        out = backup_service.import_backup(envelope, PW, "replace")
    after = _tally()
    detail = f"\n清理前：{_fmt(before)}\n清理后：{_fmt(after)}"

    assert out["ok"] is True, out
    for table in CARRIED:
        assert after[table].get(ALICE, 0) == before[table].get(ALICE, 0), \
            f"{table} 里 alice 的行被管理员 replace 清掉了{detail}"
        assert after[table].get(BOB, 0) == before[table].get(BOB, 0), \
            f"{table} 里 bob 的行被管理员 replace 清掉了{detail}"
        # 管理员自己那份被备份覆盖：行数不变，仍归管理员
        assert after[table].get(ADMIN, 0) == before[table].get(ADMIN, 0), \
            f"{table} 管理员自己的行数对不上{detail}"
    assert out["verify"]["ok"] is True, out["verify"]


def test_admin_replace_keeps_other_owners_lottery_account_refs():
    """抽奖记录的 account_id 不能被管理员 replace 置空（那是别人的数据）。"""
    alice_account = _seed(ALICE)
    _seed(ADMIN)
    with db.owner_scope(ADMIN, write_owner=ADMIN):
        envelope = backup_service.export(PW)
    with db.owner_scope(None, write_owner=ADMIN):
        backup_service.import_backup(envelope, PW, "replace")

    with db.owner_scope(None):
        row = db.one("SELECT account_id, owner_id FROM lottery_records WHERE owner_id = ?", (ALICE,))
        assert row is not None, "alice 的抽奖记录被删了"
        assert row["account_id"] == alice_account, "alice 的抽奖记录被置空了指向"
        assert db.one("SELECT id FROM accounts WHERE id = ?", (alice_account,)) is not None


def test_replace_restore_reports_cleared_scope_in_summary():
    """还原记录里要写清清了哪个 owner、保留了几个 owner——不能静默清库。"""
    _seed(ADMIN)
    _seed(ALICE)
    _seed(BOB)
    with db.owner_scope(ADMIN, write_owner=ADMIN):
        envelope = backup_service.export(PW)
    with db.owner_scope(None, write_owner=ADMIN):
        out = backup_service.import_backup(envelope, PW, "replace")

    scope = out["scope"]
    assert scope["mode"] == "owner"
    assert scope["owner"] == ADMIN
    assert scope["cleared"]["accounts"] == 1, scope["cleared"]
    assert sorted(scope["preserved_owners"]) == [ALICE, BOB]


# ---------------------------------------------------------------- 行为不变的守卫
def test_normal_user_replace_clears_only_its_own_rows():
    """普通用户 replace：只清自己那份，别人的不动（原有行为，本批不许改坏）。"""
    _seed(ALICE)
    _seed(BOB)
    with db.owner_scope(ALICE, write_owner=ALICE):
        envelope = backup_service.export(PW)
    before = _tally()
    with db.owner_scope(ALICE, write_owner=ALICE):
        out = backup_service.import_backup(envelope, PW, "replace")
    after = _tally()

    assert out["ok"] is True
    assert after["accounts"].get(ALICE, 0) == 1
    assert after["accounts"].get(BOB, 0) == before["accounts"].get(BOB, 0), _fmt(after)
    assert out["scope"]["mode"] == "owner" and out["scope"]["owner"] == ALICE


def test_single_mode_replace_still_clears_whole_table(monkeypatch):
    """single 模式行为不变：replace 仍是整表清空（单用户库，owner 残留行也一并清掉）。"""
    monkeypatch.setattr(config, "AUTH_MODE", "single")
    db.execute("INSERT INTO accounts (owner_id, platform, alias, status, credential_ref, created_at) "
               "VALUES (?,?,?,?,?,?)", (0, "doubao", "单机号", "active", "", db.now()))
    db.execute("INSERT INTO accounts (owner_id, platform, alias, status, credential_ref, created_at) "
               "VALUES (?,?,?,?,?,?)", (5, "doubao", "残留 owner 号", "active", "", db.now()))
    out = backup_service.import_backup(_legacy_envelope(), PW, "replace")

    assert out["ok"] is True
    assert out["scope"]["mode"] == "all"
    with db.owner_scope(None):
        assert db.scalar("SELECT COUNT(*) FROM accounts WHERE owner_id = 5") == 0
        assert db.scalar("SELECT COUNT(*) FROM accounts") == 1


def test_legacy_backup_replace_in_admin_keeps_other_owners_accounts():
    """旧格式备份（无 owner 字段、无历史表）照常还原，且不碰别人的账号与历史。"""
    _seed(ALICE)
    _seed(BOB)
    before = _tally()
    with db.owner_scope(None, write_owner=ADMIN):
        out = backup_service.import_backup(_legacy_envelope(), PW, "replace")
    after = _tally()

    assert out["ok"] is True and out["legacy_format"] is True, out
    assert out["accounts"] == 1
    assert out["source_owners"] == []
    assert after["accounts"].get(ALICE, 0) == 1, _fmt(after)
    assert after["accounts"].get(BOB, 0) == 1, _fmt(after)
    assert after["accounts"].get(ADMIN, 0) == 1, _fmt(after)
    # 未携带的历史表原样保留
    assert after["checkin_records"] == before["checkin_records"], _fmt(after)
    assert after["point_ledgers"] == before["point_ledgers"], _fmt(after)
    # 携带的表也只清管理员自己那份：别人的设置 / 自定义平台不能被「整表清空」带走
    assert after["settings"].get(ALICE, 0) == 1, _fmt(after)
    assert after["settings"].get(BOB, 0) == 1, _fmt(after)
    assert after["custom_platforms"].get(ALICE, 0) == 1, _fmt(after)
