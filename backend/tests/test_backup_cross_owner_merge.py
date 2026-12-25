"""条目 2 回归：备份 merge 去重按「还原者 owner」判断，不再按全库 key 判断。

缺陷形状：merge 的「本机已有」判据全部读管理员可见的全部行——
`known = {(platform, alias): id}`、`existing_settings`、自定义平台 key 查重、`proxy_ids` 标签映射、
`_import_history` 的行签名 `seen`。管理员作用域读的是所有人的数据，于是别人的同名 key 被当成
「本机已有」→ 计 skipped → 还原结果缺项；代理标签还会把新账号的外键指到别人的代理行。

本批口径：merge 去重一律按 `owner_id = 还原者`（`_owner_rows`）；single / 无作用域取全表，行为不变。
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

ADMIN, ALICE = 7, 11
PW = "pw-cross-merge"
SETTING_KEY = next(key for key in st.TEXT_KEYS if key not in ("daily_report_time", "auto_backup_time"))
PROXY_LABEL = "共用代理"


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


def _seed(owner: int, *, with_proxy: bool = False) -> int:
    """种一套可备份数据；with_proxy=True 时给账号挂一条同名代理，用于验证外键不被串到别的 owner。"""
    with db.owner_scope(owner, write_owner=owner):
        proxy_id = None
        if with_proxy:
            proxy_id = db.insert("proxies", {"label": PROXY_LABEL,
                                             "url_ref": security.encrypt(f"http://127.0.0.1:{1080 + owner}"),
                                             "enabled": 1, "created_at": db.now()})
        account_id = db.insert("accounts", {"platform": "doubao", "alias": "共用别名", "status": "active",
                                            "credential_ref": "", "created_at": db.now(), "proxy_id": proxy_id})
        db.insert("custom_platforms", {"key": "共用平台", "name": "共用平台", "note": "",
                                       "fields": "[]", "template": "{}",
                                       "created_at": db.now(), "updated_at": db.now()})
        db.execute("INSERT INTO settings (owner_id, key, value, updated_at) VALUES (?, ?, ?, ?)",
                   (owner, SETTING_KEY, json.dumps(f"v{owner}"), db.now()))
        db.insert("checkin_records", {"account_id": account_id, "checkin_date": "2026-12-25", "result": "ok",
                                      "gained_points": 10, "points_before": 0, "points_after": 10,
                                      "streak_days": 1, "attempts": 1, "code": "", "channel": "http",
                                      "detail_json": "{}", "started_at": db.now(), "finished_at": db.now()})
        db.insert("point_ledgers", {"account_id": account_id, "ts": db.now(), "change": 10,
                                    "balance_after": 10, "reason": "checkin", "ref_id": "", "note": ""})
    return account_id


def _export_as(owner: int) -> dict:
    with db.owner_scope(owner, write_owner=owner):
        return backup_service.export(PW)


def _rows(sql: str, params: tuple = ()) -> list:
    with db.owner_scope(None):
        return db.all(sql, params)


def _owners_of(table: str) -> list[int]:
    return sorted(int(r["owner_id"]) for r in _rows(f"SELECT owner_id FROM {table}"))


# ---------------------------------------------------------------- 账号
def test_admin_merge_restores_account_shadowed_by_other_owner():
    """alice 已有一模一样的 (平台, 别名)：管理员 merge alice 的备份仍要落成自己那份。"""
    _seed(ALICE)
    envelope = _export_as(ALICE)
    with db.owner_scope(None, write_owner=ADMIN):
        out = backup_service.import_backup(envelope, PW, "merge")

    assert out["ok"] is True, out
    assert out["accounts"] == 1, out
    assert out["accounts_skipped"] == 0, "别人的同名账号被当成『本机已有』跳过了"
    assert _owners_of("accounts") == [ADMIN, ALICE]
    mine = _rows("SELECT id, alias FROM accounts WHERE owner_id = ?", (ADMIN,))
    assert [r["alias"] for r in mine] == ["共用别名"]


# ---------------------------------------------------------------- 设置 / 自定义平台
def test_admin_merge_restores_settings_and_platform_shadowed_by_other_owner():
    _seed(ALICE)
    envelope = _export_as(ALICE)
    with db.owner_scope(None, write_owner=ADMIN):
        out = backup_service.import_backup(envelope, PW, "merge")

    assert out["ok"] is True, out
    assert out["settings"] == 1 and out["settings_skipped"] == 0, "别人已有的设置项把自己的还原挡掉了"
    assert out["custom_platforms"] == 1 and out["custom_platforms_skipped"] == 0, "别人的同名自定义平台挡住了还原"
    assert _owners_of("settings") == [ADMIN, ALICE]
    assert _owners_of("custom_platforms") == [ADMIN, ALICE]
    with db.owner_scope(None):
        mine = db.one("SELECT value FROM settings WHERE owner_id = ? AND key = ?", (ADMIN, SETTING_KEY))
    assert json.loads(mine["value"]) == f"v{ALICE}"


# ---------------------------------------------------------------- 代理：不能串到别人的行
def test_admin_merge_does_not_link_account_to_other_owners_proxy():
    _seed(ALICE, with_proxy=True)
    envelope = _export_as(ALICE)
    with db.owner_scope(None, write_owner=ADMIN):
        out = backup_service.import_backup(envelope, PW, "merge")

    assert out["ok"] is True, out
    assert out["proxies"] == 1 and out["proxies_skipped"] == 0, "别人的同名代理把这次代理还原挡掉了"
    mine = _rows("SELECT id, label FROM proxies WHERE owner_id = ?", (ADMIN,))
    assert [r["label"] for r in mine] == [PROXY_LABEL]
    account = _rows("SELECT proxy_id FROM accounts WHERE owner_id = ?", (ADMIN,))[0]
    assert account["proxy_id"] == mine[0]["id"], "新账号的代理外键指到了别人的代理行"


# ---------------------------------------------------------------- 历史表
def test_admin_merge_keeps_history_of_both_owners():
    _seed(ALICE)
    envelope = _export_as(ALICE)
    with db.owner_scope(None, write_owner=ADMIN):
        out = backup_service.import_backup(envelope, PW, "merge")

    assert out["ok"] is True, out
    for table in ("checkin_records", "point_ledgers"):
        assert out["history"][table] == 1, f"{table} 的历史行被别人的同名行去重掉了：{out['history']}"
        assert _owners_of(table) == [ADMIN, ALICE], table


# ---------------------------------------------------------------- single 模式不变
def test_single_mode_merge_dedupe_unchanged(monkeypatch):
    """single 模式仍是「全表即本机」：同一份备份导入两次，第二次全部跳过。"""
    monkeypatch.setattr(config, "AUTH_MODE", "single")
    db.insert("accounts", {"platform": "doubao", "alias": "单机号", "status": "active",
                           "credential_ref": "", "created_at": db.now()})
    envelope = backup_service.export(PW)
    first = backup_service.import_backup(envelope, PW, "merge")
    second = backup_service.import_backup(envelope, PW, "merge")

    assert first["ok"] is True and second["ok"] is True
    assert second["accounts"] == 0 and second["accounts_skipped"] == 1
    assert second["scope"]["mode"] == "all"
    with db.owner_scope(None):
        assert db.scalar("SELECT COUNT(*) FROM accounts") == 1
