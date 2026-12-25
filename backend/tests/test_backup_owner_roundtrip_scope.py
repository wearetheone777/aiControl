"""条目 2 回归：备份还原的归属口径统一 + 兼容读取旧格式备份（无 owner 字段）。

缺陷形状（本批修）：同一次还原、同一份备份，三张表的归属规则各不相同——
accounts 走 db.insert（write_owner）、settings 在参数里显式写 db.write_owner()、
custom_platforms 用原生 INSERT 且**没有 owner_id 列**（落表默认值 0）。multi 管理员还原时
账号/设置归管理员、自定义平台落 0（谁都读不到），看起来「还原成功」，实际一半数据是孤儿行。

本批口径（设计稿 §3 方案 2）：
- 还原的行统一归属「执行还原的人」：multi 下 = 当前 write_owner；single / 无作用域 = 0；
- 备份里新增可选字段 owner_id（导出时的源 owner），**只记录不改写归属**，用于 summary 里说清「这份备份原属谁」；
- 旧格式备份（v1 / 早期 v2，没有 owner_id 字段）照常还原，不报错、不校验该字段。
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

ADMIN = 7
ALICE = 11
PW = "pw-owner"
SETTING_KEY = next(key for key in st.TEXT_KEYS if key not in ("daily_report_time", "auto_backup_time"))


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


def _seed(owner: int) -> int:
    """在指定 owner 作用域里种一整套可备份数据：账号 / 自定义平台 / 设置 / 任务 / 签到记录。"""
    with db.owner_scope(owner, write_owner=owner):
        account_id = db.insert("accounts", {"platform": "doubao", "alias": f"豆包-{owner}", "status": "active",
                                            "credential_ref": "", "created_at": db.now()})
        db.insert("custom_platforms", {"key": f"plat{owner}", "name": f"平台{owner}", "note": "",
                                       "fields": "[]", "template": "{}",
                                       "created_at": db.now(), "updated_at": db.now()})
        db.execute("INSERT INTO settings (owner_id, key, value, updated_at) VALUES (?, ?, ?, ?)",
                   (owner, SETTING_KEY, json.dumps("v"), db.now()))
        task_id = db.insert("tasks", {"name": f"任务{owner}", "cron": "0 8 * * *", "enabled": 1,
                                      "adapter_actions": json.dumps(["checkin"]), "options_json": "",
                                      "retry_step": 0, "created_at": db.now()})
        db.insert("checkin_records", {"account_id": account_id, "checkin_date": "2026-12-25", "result": "ok",
                                      "gained_points": 10, "points_before": 0, "points_after": 10,
                                      "streak_days": 1, "attempts": 1, "code": "", "channel": "http",
                                      "detail_json": "{}", "started_at": db.now(), "finished_at": db.now()})
    return task_id


def _owners(table: str) -> list[int]:
    with db.owner_scope(None):
        return [int(r["owner_id"]) for r in db.all(f"SELECT owner_id FROM {table} ORDER BY rowid")]


def _seal_plain(payload: dict, version: int) -> dict:
    """把负载封成无压缩的信封（模拟旧格式 / 手改备份）。"""
    salt = b"0123456789abcdef"
    token = Fernet(backup_service._derive(PW, salt, backup_service.ITERATIONS)).encrypt(
        json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    return {"format": backup_service.FORMAT, "version": version, "created_at": db.now(),
            "kdf": {"name": "pbkdf2-sha256", "iterations": backup_service.ITERATIONS,
                    "salt": base64.b64encode(salt).decode()},
            "cipher": "fernet", "token": token.decode(), "summary": {}}


def _legacy_envelope() -> dict:
    """v1 旧格式：只有账号 / 设置 / 自定义平台，没有历史表，行里也没有 owner_id 字段。"""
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


# ---------------------------------------------------------------- 主回归：口径统一
def test_replace_restore_attributes_platforms_like_accounts_and_settings():
    """管理员 replace 还原：自定义平台必须和账号 / 设置 / 历史表一样归还原者，不能落 0。"""
    _seed(ALICE)
    with db.owner_scope(None, write_owner=ADMIN):
        envelope = backup_service.export(PW)          # 管理员导出：读全部
    reset_data()
    with db.owner_scope(None, write_owner=ADMIN):
        out = backup_service.import_backup(envelope, PW, "replace")

    assert out["ok"] is True and out["verify"]["ok"] is True, out
    assert _owners("accounts") == [ADMIN]
    assert _owners("settings") == [ADMIN]
    assert _owners("custom_platforms") == [ADMIN], "自定义平台归属与其他表不一致（落 0 就是孤儿行）"
    assert _owners("tasks") == [ADMIN]
    assert _owners("checkin_records") == [ADMIN]


def test_merge_restore_attributes_platforms_like_accounts():
    """merge 还原同一口径：新建的自定义平台也归还原者。"""
    _seed(ALICE)
    with db.owner_scope(None, write_owner=ADMIN):
        envelope = backup_service.export(PW)
    reset_data()
    with db.owner_scope(None, write_owner=ADMIN):
        out = backup_service.import_backup(envelope, PW, "merge")
    assert out["ok"] is True
    assert _owners("custom_platforms") == [ADMIN]
    assert _owners("accounts") == [ADMIN]


# ---------------------------------------------------------------- 源 owner：记录但不改写
def test_export_records_source_owner_on_rows():
    """导出时把源 owner 记进每条行（历史表原本完全不留原 owner），settings 仍是 key→value 结构。"""
    _seed(ALICE)
    with db.owner_scope(ALICE, write_owner=ALICE):
        envelope = backup_service.export(PW)
    payload = backup_service._decrypt(envelope, PW)

    assert payload["accounts"][0]["owner_id"] == ALICE
    assert payload["custom_platforms"][0]["owner_id"] == ALICE
    for row in payload["checkin_records"]:
        assert row["owner_id"] == ALICE
    for row in payload["tasks"]:
        assert row["owner_id"] == ALICE
    assert isinstance(payload["settings"], dict), "settings 是 key→value 映射，不塞 owner 字段"


def test_restore_uses_restorer_owner_and_reports_source_owner():
    """alice 的备份被管理员还原：行归还原者（不写进 alice 名下），summary 里说清备份原属谁。"""
    _seed(ALICE)
    with db.owner_scope(ALICE, write_owner=ALICE):
        envelope = backup_service.export(PW)
    reset_data()
    with db.owner_scope(None, write_owner=ADMIN):
        out = backup_service.import_backup(envelope, PW, "replace")

    assert out["ok"] is True
    assert _owners("accounts") == [ADMIN]                 # 顺手确认：没有写进 alice 名下
    assert out["source_owners"] == [ALICE]
    assert str(ALICE) in (out.get("owner_note") or "")
    assert str(ADMIN) in (out.get("owner_note") or "")


def test_restore_with_same_owner_has_no_note():
    """备份原属 owner 与还原者一致（同机还原）：不给多余的提示。"""
    _seed(ADMIN)
    with db.owner_scope(ADMIN, write_owner=ADMIN):
        envelope = backup_service.export(PW)
    reset_data()
    with db.owner_scope(ADMIN, write_owner=ADMIN):
        out = backup_service.import_backup(envelope, PW, "replace")
    assert out["source_owners"] == [ADMIN]
    assert not out.get("owner_note")


# ---------------------------------------------------------------- 旧格式兼容
def test_legacy_backup_without_owner_fields_restores_in_admin_scope():
    """旧格式备份（无 owner_id 字段、无历史表）照常还原：不报错，行按还原者归属，历史表不动。"""
    envelope = _legacy_envelope()
    with db.owner_scope(None, write_owner=ADMIN):
        out = backup_service.import_backup(envelope, PW, "replace")

    assert out["ok"] is True and out["legacy_format"] is True
    assert out["accounts"] == 1
    assert out["source_owners"] == []                     # 旧备份没有任何 owner 信息
    assert not out.get("owner_note")
    assert _owners("accounts") == [ADMIN]
    assert _owners("custom_platforms") == [ADMIN]
    assert _owners("settings") == [ADMIN]


def test_legacy_backup_restores_in_single_mode_as_owner_zero(monkeypatch):
    """single 模式（无作用域）仍按 0 还原：兼容旧行为，一个字段都没改。"""
    monkeypatch.setattr(config, "AUTH_MODE", "single")
    out = backup_service.import_backup(_legacy_envelope(), PW, "replace")
    assert out["ok"] is True
    with db.owner_scope(None):
        for table in ("accounts", "custom_platforms", "settings"):
            assert int(db.scalar(f"SELECT COUNT(*) FROM {table} WHERE owner_id = 0") or 0) == 1, table


def test_new_format_backup_still_passes_validation_with_owner_field():
    """新增的 owner_id 字段不能触发历史表校验（校验只看 schema 列）。"""
    _seed(ALICE)
    with db.owner_scope(ALICE, write_owner=ALICE):
        envelope = backup_service.export(PW)
    payload = backup_service._decrypt(envelope, PW)
    backup_service._check_payload_shape(payload)          # 不抛即通过
    info = backup_service.preview(envelope, PW)
    assert info["accounts"] == 1 and info["history_included"] is True
