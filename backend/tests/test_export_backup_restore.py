"""备份/还原数据保全回归测试（只在临时库 .testdata 上跑，不碰生产库）。

复现并锁定：
- replace 还原会清空备份不携带的签到/流水历史（数据丢失结论性复现）；
- 备份负载不含 tasks / checkin_records / point_ledgers（任务定义与业务历史不随备份搬运）；
- 最小修复：replace 还原前写一份自动备份快照作为回退点，summary 带快照文件名；
- 还原后备份携带的表行数与 payload 一致。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest

from app import db, security
from app.db import init_db, reset_data
from app.services import backup_service


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def _seed_full():
    acc = db.insert("accounts", {"platform": "doubao", "alias": "豆包一号", "status": "active",
                                 "credential_ref": security.encrypt(json.dumps({"accessToken": "t-1"})),
                                 "created_at": db.now()})
    db.insert("checkin_records", {"account_id": acc, "checkin_date": "2026-12-24", "result": "ok",
                                  "gained_points": 10, "points_before": 0, "points_after": 10,
                                  "streak_days": 5, "attempts": 1, "code": ""})
    db.insert("point_ledgers", {"account_id": acc, "ts": db.now(), "change": 10, "balance_after": 10,
                                "reason": "signin", "note": ""})
    db.insert("tasks", {"name": "日签", "cron": "0 8 * * *", "enabled": 1, "adapter_actions": "[]",
                        "options_json": "", "created_at": db.now()})
    db.execute("INSERT INTO custom_platforms (key, name, note, fields, template, created_at, updated_at) "
               "VALUES (?,?,?,?,?,?,?)", ("mysite", "自建站", "", "[]", "{}", db.now(), db.now()))
    return acc


def test_backup_payload_includes_tasks_and_history():
    """2026-12-25 范围扩展：备份负载携带 tasks 与签到 / 积分流水历史（v2 格式）。"""
    _seed_full()
    envelope = backup_service.export("pw", include_credentials=True)
    payload = backup_service._decrypt(envelope, "pw")
    assert envelope["version"] == 2 and envelope["compression"] == "zlib"
    assert payload["tasks"] and payload["checkin_records"] and payload["point_ledgers"]
    assert payload["counts"]["tasks"] == len(payload["tasks"])
    assert payload["counts"]["checkin_records"] == len(payload["checkin_records"])
    assert payload["counts"]["point_ledgers"] == len(payload["point_ledgers"])


def test_replace_restore_keeps_carried_history():
    """范围扩展后：replace 清空只发生在携带表上，备份携带的历史表按备份原样恢复。"""
    _seed_full()
    envelope = backup_service.export("pw", include_credentials=True)
    before_checkin = db.scalar("SELECT COUNT(*) FROM checkin_records")
    before_ledger = db.scalar("SELECT COUNT(*) FROM point_ledgers")
    assert before_checkin > 0 and before_ledger > 0
    out = backup_service.import_backup(envelope, "pw", "replace")
    assert db.scalar("SELECT COUNT(*) FROM checkin_records") == before_checkin
    assert db.scalar("SELECT COUNT(*) FROM point_ledgers") == before_ledger
    assert out["verify"]["ok"] is True
    # 备份携带的账号被还原
    assert db.scalar("SELECT COUNT(*) FROM accounts") == out["accounts"]


def test_replace_restore_writes_pre_restore_safety_snapshot():
    _seed_full()
    envelope = backup_service.export("pw", include_credentials=True)
    # 不 reset：模拟在现有库上做 replace 还原，快照应捕获还原前的数据作为回退点
    out = backup_service.import_backup(envelope, "pw", "replace")
    assert out["ok"] is True
    assert out.get("pre_restore_snapshot"), "replace 还原前应写一份自动备份快照"
    name = out["pre_restore_snapshot"]
    assert name.startswith("auto-") and name.endswith(".json")
    names = [b["filename"] for b in backup_service.list_backups()]
    assert name in names
    # 快照可解出还原前的账号（回退点有效，不是空壳）
    envelope_snap = json.loads((backup_service.backups_dir() / name).read_text("utf-8"))
    payload_snap = backup_service._auto_payload(envelope_snap)
    assert payload_snap["counts"]["accounts"] >= 1


def test_replace_restore_carried_tables_match_payload():
    _seed_full()
    envelope = backup_service.export("pw", include_credentials=True)
    payload = backup_service._decrypt(envelope, "pw")
    out = backup_service.import_backup(envelope, "pw", "replace")
    # ④ 还原后备份携带的表行数与 payload 一致
    assert db.scalar("SELECT COUNT(*) FROM accounts") == len(payload["accounts"])
    assert db.scalar("SELECT COUNT(*) FROM custom_platforms") == len(payload["custom_platforms"])
    assert out["accounts"] == len(payload["accounts"])


def test_merge_restore_does_not_write_safety_snapshot():
    _seed_full()
    envelope = backup_service.export("pw", include_credentials=True)
    out = backup_service.import_backup(envelope, "pw", "merge")
    # merge 非破坏性，不写还原前快照
    assert not out.get("pre_restore_snapshot")
