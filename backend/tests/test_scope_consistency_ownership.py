"""条目 2：归属表集合与 db.OWNED_TABLES 一致性回归。

- 每张受管辖表都必须真的有 owner_id 列；
- auth.py 的转移 / 孤儿 / 回填集合必须与 db.OWNED_TABLES 一致；
- auth.initialize() 的老数据回填要覆盖全部 22 张归属表（此前漏了 5 张）；
- settings 里整台设备 / 网关共享的全局键必须留在 owner_id=0，不能划给首位管理员，
  用户级设置才回填给管理员。
"""
import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ.setdefault("AICTRL_DATA_DIR", str(_HERE / ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app import config, db
from app.db import init_db, reset_data
from app.services import auth


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    init_db()
    reset_data()
    yield
    reset_data()


def test_every_owned_table_has_owner_id_column():
    with db.owner_scope(None):
        for table in sorted(db.OWNED_TABLES):
            cols = {r["name"] for r in db.conn().execute(f"PRAGMA table_info({table})")}
            assert "owner_id" in cols, table


def test_auth_ownership_sets_match_owned_tables():
    assert set(auth._TRANSFER_TABLES) | {"settings", "custom_platforms"} == set(db.OWNED_TABLES)
    assert set(auth._ORPHAN_TABLES) == set(db.OWNED_TABLES)
    assert set(auth._OWNED_TABLES) == set(db.OWNED_TABLES)


def _seed_legacy_owner0():
    with db.owner_scope(None):
        c = db.conn()
        c.execute("INSERT INTO accounts (platform, alias, status, credential_ref, created_at, owner_id) "
                  "VALUES ('doubao', 'legacy', 'active', '{}', '2026-01-01', 0)")
        aid = c.execute("SELECT id FROM accounts").fetchone()["id"]
        c.execute("INSERT INTO proxies (label, url_ref, enabled, owner_id) VALUES ('p', 'ref', 1, 0)")
        c.execute("INSERT INTO gateway_model_rules (name, mode, models, accounts, owner_id) "
                  "VALUES ('r', 'deny', '[]', '[]', 0)")
        c.execute("INSERT INTO qwen_task_records (account_id, run_date, task_id, owner_id) "
                  "VALUES (?, '2026-01-01', 't1', 0)", (aid,))
        c.execute("INSERT INTO xhx_task_records (account_id, run_date, task_key, owner_id) "
                  "VALUES (?, '2026-01-01', 'k1', 0)", (aid,))
        c.execute("INSERT INTO qoder_rotations (run_date, device_key, account_id, owner_id) "
                  "VALUES ('2026-01-01', 'default', ?, 0)", (aid,))
        c.execute("INSERT INTO custom_platforms (owner_id, key, name, note, fields, template, created_at, updated_at) "
                  "VALUES (0, 'myplat', 'My', '', '[]', '{}', '2026-01-01', '2026-01-01')")
        for key, value in (("smtp_host", '"smtp.example.com"'), ("gateway_enabled", "true"),
                           ("auto_backup_time", '"03:00"'), ("sync_url", '"https://dav.example.com/"'),
                           ("inbound_secret", '"secret"'), ("gateway_state", '"{}"')):
            c.execute("INSERT INTO settings (owner_id, key, value, updated_at) VALUES (0, ?, ?, '2026-01-01')",
                      (key, value))


def test_initialize_backfills_all_owned_tables_and_keeps_global_settings():
    _seed_legacy_owner0()
    result = auth.initialize("admin", "Admin@123")
    uid = int(result["user"]["id"])
    with db.owner_scope(None):
        for table in ("accounts", "proxies", "gateway_model_rules", "qwen_task_records",
                      "xhx_task_records", "qoder_rotations", "custom_platforms"):
            rows = db.conn().execute(f"SELECT owner_id, COUNT(*) AS n FROM {table} GROUP BY owner_id").fetchall()
            assert [(int(r["owner_id"]), int(r["n"])) for r in rows] == [(uid, 1)], table
        rows = {r["key"]: int(r["owner_id"]) for r in db.conn().execute(
            "SELECT key, owner_id FROM settings").fetchall()}
        assert rows["smtp_host"] == uid
        for key in ("gateway_enabled", "auto_backup_time", "sync_url", "inbound_secret", "gateway_state"):
            assert rows[key] == 0, key
