"""备份范围扩展与还原完整性回归测试（2026-12-25，只在临时数据目录里跑）。

覆盖 4 个条目：
1) 备份负载携带 9 张历史表（签到 / 积分流水 / 到期 / 余额快照 / 余额采样 / 动作 / 任务 / 任务运行 / Qoder 轮换）；
2) replace 还原只清空 payload 实际携带的表，旧格式备份还原时本机历史表原样保留；
3) 负载结构校验在清表之前拒绝坏数据；还原后逐表核对行数，不一致写日志与汇总；
4) 体积与保留策略：zlib 压缩、安全快照独立命名不被自动清理删除、普通自动备份总大小上限。
"""
import base64
import json
import logging
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from cryptography.fernet import Fernet
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import backup_service

HISTORY = ("checkin_records", "point_ledgers", "point_expiries", "balance_snapshots",
           "balance_samples", "action_records", "tasks", "task_runs", "qoder_rotations")
PW = "pw-scope"


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(config, "SECRET_KEY_PATH", tmp_path / "data" / ".secret.key")
    security._fernet.cache_clear()
    init_db()
    reset_data()
    yield
    reset_data()
    security._fernet.cache_clear()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        reset_data()
        yield c


def _seed_history():
    """种一套完整历史数据：2 个账号 + 9 张历史表。"""
    a1 = db.insert("accounts", {"platform": "doubao", "alias": "豆包一号", "status": "active",
                                "credential_ref": security.encrypt(json.dumps({"accessToken": "t-1"})),
                                "created_at": db.now()})
    a2 = db.insert("accounts", {"platform": "qwenwork", "alias": "千问一号", "status": "active",
                                "credential_ref": "", "created_at": db.now()})
    db.insert("checkin_records", {"account_id": a1, "checkin_date": "2026-12-24", "result": "ok",
                                  "gained_points": 10, "points_before": 0, "points_after": 10,
                                  "streak_days": 5, "attempts": 1, "code": "", "channel": "http",
                                  "detail_json": json.dumps({"msg": "ok"}, ensure_ascii=False),
                                  "started_at": db.now(), "finished_at": db.now()})
    db.insert("point_ledgers", {"account_id": a1, "ts": db.now(), "change": 10, "balance_after": 10,
                                "reason": "signin", "ref_id": "r-1", "note": "签到"})
    db.insert("point_ledgers", {"account_id": a2, "ts": db.now(), "change": 5, "balance_after": 5,
                                "reason": "signin", "ref_id": "", "note": ""})
    db.insert("point_expiries", {"account_id": a1, "points": 10, "expire_at": "2027-01-31",
                                 "notified_flags": "{}", "status": "pending", "source": "reported",
                                 "ref_id": "", "label": "签到积分"})
    db.insert("balance_snapshots", {"account_id": a1, "day": "2026-12-24", "balance": 10,
                                    "source": "checkin", "ts": db.now()})
    db.insert("balance_samples", {"account_id": a1, "ts": db.now(), "bucket": "2026-12-24T10:00",
                                  "balance": 10, "source": "checkin"})
    db.insert("action_records", {"account_id": a1, "checkin_date": "2026-12-24", "action": "growth",
                                 "target": "", "result": "ok", "gained_points": 3, "writes": 1,
                                 "attempts": 1, "code": "", "detail_json": "{}",
                                 "started_at": db.now(), "finished_at": db.now()})
    task_id = db.insert("tasks", {"name": "日签", "cron": "0 8 * * *", "enabled": 1,
                                  "adapter_actions": json.dumps(["checkin"]), "options_json": "",
                                  "last_run": db.now(), "next_run": db.now(), "retry_step": 0,
                                  "created_at": db.now()})
    db.insert("task_runs", {"task_id": task_id, "status": "ok", "kind": "schedule", "step": 1,
                            "log": "done", "results_json": "[]", "started_at": db.now(),
                            "finished_at": db.now()})
    db.insert("qoder_rotations", {"run_date": "2026-12-24", "device_key": "default", "account_id": a2,
                                  "status": "done", "result": "ok", "code": "", "message": "",
                                  "attempts": 1, "created_at": db.now(), "updated_at": db.now()})
    return {"a1": a1, "a2": a2, "task_id": task_id}


def _counts() -> dict:
    return {t: int(db.scalar(f"SELECT COUNT(*) FROM {t}")) for t in HISTORY}


def _rows(table: str) -> list[dict]:
    return [dict(r) for r in db.all(f"SELECT * FROM {table} ORDER BY id")]


def _seal_plain(payload: dict, version: int = None) -> dict:
    """把改过的负载按无压缩明文重新封成信封（模拟被改过 / 旧格式备份）。"""
    salt = b"0123456789abcdef"
    token = Fernet(backup_service._derive(PW, salt, backup_service.ITERATIONS)).encrypt(
        json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    return {"format": backup_service.FORMAT,
            "version": backup_service.VERSION if version is None else version,
            "created_at": db.now(),
            "kdf": {"name": "pbkdf2-sha256", "iterations": backup_service.ITERATIONS,
                    "salt": base64.b64encode(salt).decode()},
            "cipher": "fernet", "token": token.decode(), "summary": {}}


def _legacy_envelope(accounts: list[dict]) -> dict:
    payload = {"accounts": accounts, "proxies": [], "settings": {}, "custom_platforms": [],
               "includes_credentials": True, "gateway_keys": [], "gateway_settings": {},
               "counts": {"accounts": len(accounts), "proxies": 0}}
    return _seal_plain(payload, version=1)


# ---------------------------------------------------------------- 条目 1：负载扩展
def test_export_payload_carries_history_tables():
    _seed_history()
    envelope = backup_service.export(PW)
    assert envelope["version"] == backup_service.VERSION == 2
    assert envelope["compression"] == "zlib"
    payload = backup_service._decrypt(envelope, PW)
    assert payload.get("history_included") is True
    for table in HISTORY:
        assert table in payload, f"备份负载缺少历史表 {table}"
        assert len(payload[table]) == int(db.scalar(f"SELECT COUNT(*) FROM {table}"))
    assert payload["counts"]["point_ledgers"] == 2
    assert payload["counts"]["tasks"] == 1
    assert payload["tasks"][0]["name"] == "日签"
    assert payload["checkin_records"][0]["channel"] == "http"


def test_replace_restore_into_empty_db_restores_history_with_remapped_ids():
    seeded = _seed_history()
    envelope = backup_service.export(PW)
    payload = backup_service._decrypt(envelope, PW)
    expected = {t: len(payload[t]) for t in HISTORY}
    reset_data()
    db.insert("accounts", {"platform": "trae", "alias": "占位号", "status": "active",
                           "credential_ref": "", "created_at": db.now()})   # 让还原后的账号 id 发生偏移
    out = backup_service.import_backup(envelope, PW, "replace")
    assert out["ok"] is True and out["verify"]["ok"] is True, out
    assert _counts() == expected
    restored_a1 = db.one("SELECT id FROM accounts WHERE alias = '豆包一号'")["id"]
    restored_task = db.one("SELECT id FROM tasks WHERE name = '日签'")["id"]
    assert restored_a1 != seeded["a1"]          # 跨库后 id 重新分配
    assert db.one("SELECT account_id FROM checkin_records")["account_id"] == restored_a1
    assert sorted(int(r["account_id"]) for r in db.all("SELECT account_id FROM point_ledgers")) == \
        sorted([restored_a1, db.one("SELECT id FROM accounts WHERE alias = '千问一号'")["id"]])
    assert db.one("SELECT task_id FROM task_runs")["task_id"] == restored_task
    assert db.one("SELECT name FROM tasks WHERE id = ?", (restored_task,))["name"] == "日签"
    rot = db.one("SELECT account_id FROM qoder_rotations")
    assert rot["account_id"] == db.one("SELECT id FROM accounts WHERE alias = '千问一号'")["id"]
    assert out["history"]["checkin_records"] == 1 and out["history"]["point_ledgers"] == 2
    assert out["history_skipped"] == 0


def test_include_credentials_false_still_carries_history_without_credentials():
    _seed_history()
    envelope = backup_service.export(PW, include_credentials=False)
    payload = backup_service._decrypt(envelope, PW)
    assert payload["includes_credentials"] is False
    assert payload["accounts"][0]["credential"] == ""
    for table in HISTORY:
        assert len(payload[table]) == int(db.scalar(f"SELECT COUNT(*) FROM {table}"))
    # 校验明文凭据不出现在任何解密后的敏感字段里（不对 Fernet 随机 base64 密文做子串匹配，
    # 随机密文有约 1% 概率天然包含 "t-1" 造成假阳性失败）
    cred_values = [a.get("credential") or "" for a in payload["accounts"]]
    assert all("t-1" not in v for v in cred_values)
    assert not any(isinstance(v, str) and "t-1" in v for v in (payload.get("settings") or {}).values())


def test_replace_restore_overwrites_local_history_with_backup_rows():
    _seed_history()
    envelope = backup_service.export(PW)
    payload = backup_service._decrypt(envelope, PW)
    a1 = db.one("SELECT id FROM accounts WHERE alias = '豆包一号'")["id"]
    db.insert("point_ledgers", {"account_id": a1, "ts": db.now(), "change": 999, "balance_after": 999,
                                "reason": "extra", "ref_id": "", "note": "导入前多的"})
    out = backup_service.import_backup(envelope, PW, "replace")
    assert out["verify"]["ok"] is True
    assert db.scalar("SELECT COUNT(*) FROM point_ledgers") == len(payload["point_ledgers"])
    assert not db.one("SELECT id FROM point_ledgers WHERE change = 999")


def test_merge_restore_does_not_duplicate_history():
    _seed_history()
    envelope = backup_service.export(PW)
    expected = _counts()
    reset_data()
    first = backup_service.import_backup(envelope, PW, "merge")
    assert first["ok"] is True and first["history"]["point_ledgers"] == 2
    assert _counts() == expected
    second = backup_service.import_backup(envelope, PW, "merge")
    assert second["ok"] is True and second["verify"]["ok"] is True
    assert _counts() == expected
    assert second["history_skipped"] >= sum(expected.values())


# ---------------------------------------------------------------- 条目 2：旧格式兼容 + 只清携带表
def test_old_format_backup_is_recognized_and_preserves_history():
    _seed_history()
    before = {t: _rows(t) for t in HISTORY}
    a1 = db.one("SELECT id FROM accounts WHERE alias = '豆包一号'")["id"]
    legacy = _legacy_envelope([{
        "id": 1, "platform": "doubao", "alias": "豆包一号", "status": "disabled",
        "credential": "", "unreadable": False, "has_credential": False,
        "created_at": db.now(), "last_checkin_at": None, "proxy_label": "", "proxy_source_id": None,
    }])
    info = backup_service.preview(legacy, PW)
    assert info["legacy_format"] is True and info["history_note"]
    assert "旧格式" in info["history_note"]
    out = backup_service.import_backup(legacy, PW, "replace")
    assert out["ok"] is True
    assert out["legacy_format"] is True
    assert "旧格式" in out["message"] and "历史" in out["message"]
    assert _rows("checkin_records") == before["checkin_records"]
    fixed = {t: [{k: v for k, v in r.items()} for r in before[t]] for t in HISTORY}
    after = {t: _rows(t) for t in HISTORY}
    # 历史表一行不少、一行不多，字段值原样保留（owner_id 可能因 owner 写法相同）
    for table in HISTORY:
        assert len(after[table]) == len(fixed[table]), table
        assert [{k: v for k, v in r.items() if k != "owner_id"} for r in after[table]] == \
            [{k: v for k, v in r.items() if k != "owner_id"} for r in fixed[table]], table
    # 被历史引用的账号保留原 id，但字段按备份更新（replace 语义）
    row = db.one("SELECT * FROM accounts WHERE alias = '豆包一号'")
    assert row["id"] == a1 and row["status"] == "disabled"
    assert out["verify"]["ok"] is True
    assert out["history_skipped"] == 0


def test_replace_clear_only_touches_tables_carried_by_payload():
    """旧格式 payload 只带 accounts；其余未携带的表（含通知 / 任务 / 历史）一行都不能被清。"""
    _seed_history()
    db.insert("notifications", {"channel": "smtp", "level": "info", "title": "t", "payload": "{}"})
    before_tasks = _rows("tasks")
    before_ledgers = _rows("point_ledgers")
    before_notify = _rows("notifications")
    legacy = _legacy_envelope([{
        "id": 1, "platform": "doubao", "alias": "新号", "status": "active",
        "credential": "", "unreadable": False, "has_credential": False,
        "created_at": db.now(), "last_checkin_at": None, "proxy_label": "", "proxy_source_id": None,
    }])
    out = backup_service.import_backup(legacy, PW, "replace")
    assert out["ok"] is True and out["accounts"] == 1
    assert _rows("tasks") == before_tasks
    assert _rows("point_ledgers") == before_ledgers
    assert _rows("notifications") == before_notify
    assert db.one("SELECT id FROM accounts WHERE alias = '豆包一号'")["id"] is not None


# ---------------------------------------------------------------- 条目 3：校验 + 核对
def test_malformed_history_payload_rejected_before_clearing():
    _seed_history()
    valid = backup_service._decrypt(backup_service.export(PW), PW)
    acc_before = db.scalar("SELECT COUNT(*) FROM accounts")
    hist_before = _counts()

    def tamper(mutate):
        payload = json.loads(json.dumps(valid, ensure_ascii=False))
        mutate(payload)
        return _seal_plain(payload)

    cases = [
        lambda p: p.pop("checkin_records"),                                   # 缺表
        lambda p: p.__setitem__("point_ledgers", {"x": 1}),                   # 类型错（非数组）
        lambda p: p.__setitem__("checkin_records", [{"account_id": 1}]),      # 缺必填字段
        lambda p: p.__setitem__("checkin_records", [{"account_id": "x", "checkin_date": "2026-12-25",
                                                     "result": "ok"}]),       # 字段类型错
        lambda p: p.__setitem__("task_runs", [{"task_id": "1", "status": "ok"}]),
        lambda p: p.__setitem__("proxies", {"not": "a-list"}),
    ]
    for mutate in cases:
        envelope = tamper(mutate)
        with pytest.raises(backup_service.BackupError):
            backup_service.import_backup(envelope, PW, "replace")
        assert db.scalar("SELECT COUNT(*) FROM accounts") == acc_before
        assert _counts() == hist_before
        assert not any(b["filename"].startswith("auto-safety-") for b in backup_service.list_backups())


def test_malformed_history_payload_returns_422_and_keeps_db(client):
    _seed_history()
    payload = backup_service._decrypt(backup_service.export(PW), PW)
    payload["checkin_records"] = [{"account_id": "bad", "checkin_date": "2026-12-24", "result": "ok"}]
    acc_before = db.scalar("SELECT COUNT(*) FROM accounts")
    r = client.post("/api/backup/import",
                    json={"file": _seal_plain(payload), "passphrase": PW, "mode": "replace"})
    assert r.status_code == 422, r.text
    assert db.scalar("SELECT COUNT(*) FROM accounts") == acc_before


def test_verify_reports_row_count_mismatch(caplog):
    _seed_history()
    payload = backup_service._decrypt(backup_service.export(PW), PW)
    payload["task_runs"].append({"id": 888, "task_id": 999999, "status": "ok", "kind": "schedule"})
    reset_data()
    with caplog.at_level(logging.WARNING, logger="app.services.backup_service"):
        out = backup_service.import_backup(_seal_plain(payload), PW, "replace")
    assert out["ok"] is True
    assert out["verify"]["ok"] is False
    assert out["verify"]["tables"]["task_runs"]["expected"] == 2
    assert out["verify"]["tables"]["task_runs"]["actual"] == 1
    assert [m["table"] for m in out["verify_mismatches"]] == ["task_runs"]
    assert "核对不一致" in out["message"]
    assert any("不一致" in rec.getMessage() or "task_runs" in rec.getMessage() for rec in caplog.records)


# ---------------------------------------------------------------- 压缩与体积
def test_export_compresses_large_history_payload():
    a1 = db.insert("accounts", {"platform": "doubao", "alias": "流水号", "status": "active",
                                "credential_ref": "", "created_at": db.now()})
    for i in range(400):
        db.insert("point_ledgers", {"account_id": a1, "ts": db.now(), "change": 1, "balance_after": i + 1,
                                    "reason": "signin", "ref_id": "", "note": "批量流水"})
    envelope = backup_service.export(PW)
    assert envelope["compression"] == "zlib"
    payload = backup_service._decrypt(envelope, PW)
    raw_len = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    assert len(envelope["token"]) < raw_len * 0.6, (len(envelope["token"]), raw_len)
    assert len(payload["point_ledgers"]) == 400
    assert backup_service._decrypt(envelope, PW) == payload
    # 旧信封（无 compression 字段）仍可解；未知压缩名拒绝
    plain = _seal_plain({"accounts": [], "settings": {}}, version=1)
    assert backup_service._decrypt(plain, PW)["accounts"] == []
    bad = dict(envelope)
    bad["compression"] = "lzma"
    with pytest.raises(backup_service.BackupError):
        backup_service._decrypt(bad, PW)


# ---------------------------------------------------------------- 条目 4：保留策略与安全快照
def test_safety_snapshot_survives_auto_backup_pruning():
    _seed_history()
    envelope = backup_service.export(PW)
    out = backup_service.import_backup(envelope, PW, "replace")
    snap = out["pre_restore_snapshot"]
    assert snap and snap.startswith("auto-safety-") and snap.endswith(".json")
    for i in range(5):
        backup_service.auto_backup(f"2026-12-25T00:0{i + 1}:00")
    backup_service.prune_backups(1)
    files = backup_service.list_backups()
    names = [f["filename"] for f in files]
    assert snap in names, "安全快照不能被自动备份清理删掉"
    safety = next(f for f in files if f["filename"] == snap)
    assert safety["safety"] is True and safety["created_at"]
    ordinary = [f for f in files if not f["safety"]]
    assert len(ordinary) <= 1
    # 安全快照本身可以当回退点还原
    rollback = backup_service.restore_auto(snap, "merge")
    assert rollback["ok"] is True


def test_safety_snapshot_name_and_compression():
    _seed_history()
    envelope = backup_service.export(PW)
    out = backup_service.import_backup(envelope, PW, "replace")
    snap = out["pre_restore_snapshot"]
    saved = json.loads((backup_service.backups_dir() / snap).read_text(encoding="utf-8"))
    assert saved["mode"] == "local_key" and saved["compression"] == "zlib"
    payload = backup_service._auto_payload(saved)
    assert payload["counts"]["accounts"] == 2
    assert "checkin_records" in payload


def test_prune_backups_enforces_total_size_cap(monkeypatch):
    _seed_history()
    envelope = backup_service.export(PW)
    out = backup_service.import_backup(envelope, PW, "replace")
    snap = out["pre_restore_snapshot"]
    made = [backup_service.auto_backup(f"2026-12-25T01:0{i}:00")["filename"] for i in range(4)]
    folder = backup_service.backups_dir()
    sizes = {n: (folder / n).stat().st_size for n in made}
    newest_kept = made[-1]
    cap = sizes[newest_kept] + 16          # 只够放最新一份普通自动备份
    monkeypatch.setattr(backup_service, "AUTO_TOTAL_BYTES_MAX", cap)
    removed = backup_service.prune_backups(10)
    remaining = [n for n in made if (folder / n).exists()]
    assert remaining == [newest_kept], removed
    assert (folder / snap).exists(), "总大小清理也不能删安全快照"
    assert sum(sizes[n] for n in remaining) <= cap
    assert len(removed) >= 1


def test_auto_backup_respects_size_cap_after_settings_prune(monkeypatch):
    _seed_history()
    first = backup_service.auto_backup("2026-12-25T02:00:00")
    size = first["size"]
    cap = (size * 3) // 2
    monkeypatch.setattr(backup_service, "AUTO_TOTAL_BYTES_MAX", cap)
    backup_service.auto_backup("2026-12-25T02:01:00")
    backup_service.auto_backup("2026-12-25T02:02:00")
    folder = backup_service.backups_dir()
    files = sorted(p for p in folder.glob("auto-*.json") if not p.name.startswith("auto-safety-"))
    assert len(files) == 1 and sum(p.stat().st_size for p in files) <= cap


def test_replace_restore_preserves_uncarried_tables_referencing_accounts():
    """未纳入备份、但外键引用账号的表（qwen_task_records / xhx_task_records）在 replace 时不能被删，
    也不能因为删账号触发 FOREIGN KEY 失败：被引用的账号就地保留并更新，未携带表行原样保留。"""
    seeded = _seed_history()
    db.insert("qwen_task_records", {"account_id": seeded["a1"], "run_date": "2026-12-24", "task_id": "t1",
                                    "task_name": "任务", "status": "done", "reward_points": 1})
    db.insert("xhx_task_records", {"account_id": seeded["a1"], "run_date": "2026-12-24", "task_key": "k1",
                                   "task_name": "社区", "status": "done", "points": 2})
    db.insert("account_profiles", {"account_id": seeded["a1"], "client_key": "wb", "uid": "u1"})
    before_qwen = _rows("qwen_task_records")
    before_xhx = _rows("xhx_task_records")
    before_prof = _rows("account_profiles")
    envelope = backup_service.export(PW)
    out = backup_service.import_backup(envelope, PW, "replace")
    assert out["ok"] is True and out["verify"]["ok"] is True
    assert _rows("qwen_task_records") == before_qwen
    assert _rows("xhx_task_records") == before_xhx
    assert _rows("account_profiles") == before_prof
    assert db.one("SELECT id FROM accounts WHERE alias = '豆包一号'")["id"] == seeded["a1"]
    assert db.scalar("SELECT COUNT(*) FROM accounts") == 2


def test_unknown_backup_version_rejected():
    envelope = _seal_plain({"accounts": [], "settings": {}}, version=1)
    envelope["version"] = 3
    for call in (lambda: backup_service._decrypt(envelope, PW),
                 lambda: backup_service.import_backup(envelope, PW, "merge")):
        with pytest.raises(backup_service.BackupError):
            call()
    envelope["version"] = "abc"
    with pytest.raises(backup_service.BackupError):
        backup_service._decrypt(envelope, PW)
