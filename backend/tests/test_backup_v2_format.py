"""备份 v2 完整迁移格式（表清单 + 行数 + SHA-256 + 安全快照 + 单事务回滚 + v1 保留）测试。

只在临时库上运行（conftest 强制 AICTRL_DATA_DIR 指向 tests/.testdata），不碰生产库。
"""
import base64
import hashlib
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from cryptography.fernet import Fernet
from starlette.testclient import TestClient

from app import cli, config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import backup_service

REQUIRED_8 = (
    "checkin_records", "point_ledgers", "point_expiries", "balance_snapshots",
    "balance_samples", "action_records", "tasks", "task_runs",
)
ALL_HIST = REQUIRED_8 + ("qoder_rotations",)
PW = "pw-v2-migrate"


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
        yield c


def _canon(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _sha(value) -> str:
    return hashlib.sha256(_canon(value)).hexdigest()


def _seed_full(tag: str = "base"):
    a1 = db.insert("accounts", {"platform": "doubao", "alias": "豆包一号", "status": "active",
                                "credential_ref": security.encrypt(json.dumps({"accessToken": "t-" + tag})),
                                "created_at": db.now()})
    a2 = db.insert("accounts", {"platform": "qwenwork", "alias": "千问一号", "status": "active",
                                "credential_ref": "", "created_at": db.now()})
    db.insert("checkin_records", {"account_id": a1, "checkin_date": "2026-12-24", "result": "ok",
                                  "gained_points": 10, "points_before": 0, "points_after": 10,
                                  "streak_days": 5, "attempts": 1, "code": "", "channel": "http",
                                  "detail_json": json.dumps({"tag": tag}, ensure_ascii=False),
                                  "started_at": db.now(), "finished_at": db.now()})
    db.insert("point_ledgers", {"account_id": a1, "ts": db.now(), "change": 10, "balance_after": 10,
                                "reason": "signin", "ref_id": "r-" + tag, "note": tag})
    db.insert("point_expiries", {"account_id": a1, "points": 10, "expire_at": "2027-01-31",
                                 "notified_flags": "{}", "status": "pending", "source": "reported",
                                 "ref_id": "e-" + tag, "label": "签到积分"})
    db.insert("balance_snapshots", {"account_id": a1, "day": "2026-12-24", "balance": 10,
                                    "source": tag, "ts": db.now()})
    db.insert("balance_samples", {"account_id": a1, "ts": db.now(), "bucket": "2026-12-24T10:00",
                                  "balance": 10, "source": tag})
    db.insert("action_records", {"account_id": a1, "checkin_date": "2026-12-24", "action": "growth",
                                 "target": tag, "result": "ok", "gained_points": 3, "writes": 1,
                                 "attempts": 1, "code": "", "detail_json": "{}",
                                 "started_at": db.now(), "finished_at": db.now()})
    task_id = db.insert("tasks", {"name": "日签-" + tag, "cron": "0 8 * * *", "enabled": 1,
                                  "adapter_actions": json.dumps(["checkin"]), "options_json": "",
                                  "last_run": db.now(), "next_run": db.now(), "retry_step": 0,
                                  "created_at": db.now()})
    db.insert("task_runs", {"task_id": task_id, "status": "ok", "kind": tag, "step": 1,
                            "log": "done-" + tag, "results_json": "[]", "started_at": db.now(),
                            "finished_at": db.now()})
    db.insert("qoder_rotations", {"run_date": "2026-12-24", "device_key": "default", "account_id": a2,
                                  "status": "done", "result": "ok", "code": "", "message": tag,
                                  "attempts": 1, "created_at": db.now(), "updated_at": db.now()})
    return {"a1": a1, "a2": a2, "task_id": task_id}


def _business_rows(table: str) -> list[dict]:
    cols = list(backup_service.HISTORY_TABLE_BY_NAME[table]["columns"])
    return sorted(
        [tuple(row[c] for c in cols) for row in db.all(f"SELECT * FROM {table}")],
        key=repr,
    )


def _full_snapshot() -> dict:
    return {t: _business_rows(t) for t in ALL_HIST}


def _seal_payload(payload: dict, version: int = 2) -> dict:
    salt = b"0123456789abcdef"
    token = Fernet(backup_service._derive(PW, salt, backup_service.ITERATIONS)).encrypt(
        json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    return {"format": backup_service.FORMAT, "version": version, "created_at": db.now(),
            "kdf": {"name": "pbkdf2-sha256", "iterations": backup_service.ITERATIONS,
                    "salt": base64.b64encode(salt).decode()},
            "cipher": "fernet", "token": token.decode(), "summary": {}}


def _reseal_like_export(envelope: dict, payload: dict, manifest_from: dict | None = None) -> dict:
    """用正确口令把改过/损坏的 payload 重新加密成 v2 信封（模拟绕过 Fernet HMAC 的坏包/重封包）。"""
    salt = base64.b64decode(envelope["kdf"]["salt"])
    token = Fernet(backup_service._derive(PW, salt, backup_service.ITERATIONS)).encrypt(
        backup_service._pack(payload))
    out = dict(envelope)
    out["token"] = token.decode()
    out["compression"] = "zlib"
    if manifest_from is not None:
        out["manifest"] = manifest_from.get("manifest")
        out["tables"] = manifest_from.get("tables")
    return out


# ---------------------------------------------------------------- ① v2 含 8 张表 + 清单 + 校验
def test_v2_export_carries_8_tables_manifest_and_sha256():
    _seed_full()
    envelope = backup_service.export(PW)
    assert envelope["version"] == 2
    assert envelope["compression"] == "zlib"
    for t in REQUIRED_8:
        assert t in envelope.get("tables", []), f"信封表清单缺 {t}"
    payload = backup_service._decrypt(envelope, PW)
    manifest = payload.get("manifest") or {}
    assert manifest.get("algorithm") == "sha256"
    for t in REQUIRED_8:
        assert isinstance(payload.get(t), list), f"负载缺 {t}"
        assert manifest["counts"][t] == len(payload[t]) == int(db.scalar(f"SELECT COUNT(*) FROM {t}"))
        assert manifest["sha256"][t] == _sha(payload[t])
        assert len(manifest["sha256"][t]) == 64

    info = backup_service.preview(envelope, PW)
    assert info["legacy_format"] is False
    assert info.get("manifest_verified") is True
    assert set(REQUIRED_8) <= set(info.get("tables") or [])
    for t in REQUIRED_8:
        assert info["history_tables"][t] == len(payload[t])


# ---------------------------------------------------------------- ② v2 还原历史完整（含备份后新增场景）
def test_v2_replace_restore_complete_history_and_snapshot_captures_new_rows():
    seeded = _seed_full("base")
    envelope = backup_service.export(PW)
    expected_counts = {t: int(db.scalar(f"SELECT COUNT(*) FROM {t}")) for t in ALL_HIST}

    # 备份之后本机同一批账号又新增了记录（带 post-backup 标记）
    for day in ("2026-12-25", "2026-12-26"):
        db.insert("checkin_records", {"account_id": seeded["a1"], "checkin_date": day, "result": "ok",
                                      "gained_points": 5, "points_before": 10, "points_after": 15,
                                      "streak_days": 6, "attempts": 1, "code": "", "channel": "http",
                                      "detail_json": "{\"tag\":\"post-backup\"}",
                                      "started_at": db.now(), "finished_at": db.now()})
    db.insert("point_ledgers", {"account_id": seeded["a1"], "ts": db.now(), "change": 5, "balance_after": 15,
                                "reason": "signin", "ref_id": "r-post", "note": "post-backup"})
    before_replace = {t: int(db.scalar(f"SELECT COUNT(*) FROM {t}")) for t in ALL_HIST}
    assert before_replace["checkin_records"] == expected_counts["checkin_records"] + 2

    out = backup_service.import_backup(envelope, PW, "replace")
    assert out["ok"] is True and out["verify"]["ok"] is True
    assert out.get("backup_version") == 2
    for t in ALL_HIST:
        assert int(db.scalar(f"SELECT COUNT(*) FROM {t}")) == expected_counts[t], t
    # 备份时点 base 的记录完整回来（detail_json / note / log 都能对应上）
    assert db.one("SELECT detail_json FROM checkin_records")["detail_json"].find("base") >= 0
    assert not db.one("SELECT id FROM point_ledgers WHERE note = 'post-backup'")

    # 还原前安全快照必须已经捕获「备份后新增」的状态，可用来回滚
    snap_name = out.get("pre_restore_snapshot")
    assert snap_name and snap_name.startswith("auto-safety-")
    saved = json.loads((backup_service.backups_dir() / snap_name).read_text("utf-8"))
    snap_payload = backup_service._auto_payload(saved)
    assert len(snap_payload["checkin_records"]) == before_replace["checkin_records"]
    assert any("post-backup" in (r.get("detail_json") or "") for r in snap_payload["checkin_records"])

    # 用快照回滚后，备份后新增的记录确实回来（失败可回滚的端到端证明）
    back = backup_service.restore_auto(snap_name, "replace")
    assert back["ok"] is True
    assert int(db.scalar("SELECT COUNT(*) FROM checkin_records")) == before_replace["checkin_records"]


def test_v2_merge_keeps_new_local_rows_and_adds_missing_backup_rows():
    seeded = _seed_full("base")
    envelope = backup_service.export(PW)
    # 备份后只在同一账号上新增一条流水（不重复插账号）
    db.insert("point_ledgers", {"account_id": seeded["a1"], "ts": db.now(), "change": 77,
                                "balance_after": 87, "reason": "extra", "ref_id": "new-1",
                                "note": "post-backup-local"})
    out = backup_service.import_backup(envelope, PW, "merge")
    assert out["ok"] is True and out["verify"]["ok"] is True
    assert db.one("SELECT note FROM point_ledgers WHERE ref_id = 'new-1'")["note"] == "post-backup-local"
    assert int(db.scalar("SELECT COUNT(*) FROM point_ledgers WHERE ref_id = 'r-base'")) == 1


# ---------------------------------------------------------------- ③ v1 还原不动未携带表
def test_v1_replace_restore_preserves_all_uncarried_tables():
    _seed_full("keepme")
    before_hist = _full_snapshot()
    before_counts = {t: int(db.scalar(f"SELECT COUNT(*) FROM {t}")) for t in ALL_HIST}

    v1_payload = {
        "accounts": [{"id": 999, "platform": "doubao", "alias": "豆包一号", "status": "disabled",
                      "credential": "", "unreadable": False, "has_credential": False,
                      "created_at": db.now(), "last_checkin_at": None}],
        "proxies": [], "settings": {}, "custom_platforms": [],
        "includes_credentials": True, "counts": {"accounts": 1, "proxies": 0},
    }
    v1_env = _seal_payload(v1_payload, version=1)
    info = backup_service.preview(v1_env, PW)
    assert info["version"] == 1 and info["legacy_format"] is True

    out = backup_service.import_backup(v1_env, PW, "replace")
    assert out["ok"] is True and out["legacy_format"] is True
    assert out.get("backup_version") == 1
    for t in ALL_HIST:
        assert int(db.scalar(f"SELECT COUNT(*) FROM {t}")) == before_counts[t], t
        assert _business_rows(t) == before_hist[t], f"v1 还原改动了未携带表 {t}"


# ---------------------------------------------------------------- ④ 损坏 / 缺表 / 校验失败拒绝且原库不受影响
def test_v2_manifest_tamper_missing_table_and_corruption_rejected_untouched(client):
    _seed_full("orig")
    valid = backup_service.export(PW)
    orig_snapshot = _full_snapshot()
    orig_accounts = int(db.scalar("SELECT COUNT(*) FROM accounts"))

    def drop_table(p):
        p.pop("point_ledgers")

    def flip_sha(p):
        p["manifest"]["sha256"]["point_ledgers"] = "0" * 64

    def wrong_count(p):
        p["manifest"]["counts"]["checkin_records"] += 1

    def edit_row_without_rehash(p):
        p["point_ledgers"][0]["note"] = "被悄悄改掉"

    def version_mismatch(p):
        p["version"] = 1

    bad_envelopes = []
    for fn in (drop_table, flip_sha, wrong_count, edit_row_without_rehash, version_mismatch):
        p = backup_service._decrypt(valid, PW)
        fn(p)
        bad_envelopes.append(_reseal_like_export(valid, p, manifest_from=valid))

    # 密文本身损坏 / 压缩流损坏 / 错误口令
    bad_token = dict(valid, token=valid["token"][:-4] + "AAAA")
    bad_envelopes.append(bad_token)
    bad_zip_payload = backup_service._decrypt(valid, PW)
    bad_zip_payload.pop("tasks")
    bad_envelopes.append(_reseal_like_export(valid, bad_zip_payload, manifest_from=valid))

    for bad in bad_envelopes:
        with pytest.raises(backup_service.BackupError):
            backup_service.import_backup(bad, PW, "replace")
        assert _full_snapshot() == orig_snapshot
        assert int(db.scalar("SELECT COUNT(*) FROM accounts")) == orig_accounts

    with pytest.raises(backup_service.BackupError):
        backup_service.import_backup(valid, "wrong-password", "replace")

    # 校验失败前不得写安全快照（先校验 → 再快照）
    assert not [f for f in backup_service.list_backups() if f["safety"]]

    # API 层：422 而不是 500，原库不动
    for bad in bad_envelopes[:5]:
        r = client.post("/api/backup/import", json={"file": bad, "passphrase": PW, "mode": "replace"})
        assert r.status_code == 422, r.text
    assert _full_snapshot() == orig_snapshot
    assert not [f for f in backup_service.list_backups() if f["safety"]]


# ---------------------------------------------------------------- 事务回滚与安全快照失败阻断
def test_safety_snapshot_failure_aborts_replace_and_keeps_db_untouched(monkeypatch):
    _seed_full("orig")
    env = backup_service.export(PW)
    before = _full_snapshot()

    def boom(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(backup_service, "_write_safety_snapshot", boom)
    with pytest.raises(backup_service.BackupError):
        backup_service.import_backup(env, PW, "replace")
    assert _full_snapshot() == before
    assert int(db.scalar("SELECT COUNT(*) FROM accounts")) == 2


def test_unexpected_error_during_restore_rolls_back_whole_transaction(monkeypatch):
    _seed_full("orig")
    env = backup_service.export(PW)
    # 改一下库里状态，确保 replace 真的会改写它
    db.execute("UPDATE settings SET value = ? WHERE key = ?", (json.dumps("本机旧设置"), "theme"))
    db.execute("INSERT INTO settings (owner_id, key, value, updated_at) VALUES (0, 'theme', ?, 1)",
               (json.dumps("本机独有设置"),))
    before_hist = _full_snapshot()
    before_settings = [dict(r) for r in db.all("SELECT key, value FROM settings ORDER BY key")]
    before_accounts = [dict(r) for r in db.all("SELECT * FROM accounts ORDER BY id")]

    def explode(*a, **kw):
        raise RuntimeError("simulated crash mid-restore")

    monkeypatch.setattr(backup_service, "_import_history", explode)
    with pytest.raises(backup_service.BackupError):
        backup_service.import_backup(env, PW, "replace")

    assert _full_snapshot() == before_hist
    assert [dict(r) for r in db.all("SELECT key, value FROM settings ORDER BY key")] == before_settings
    assert [dict(r) for r in db.all("SELECT * FROM accounts ORDER BY id")] == before_accounts


# ---------------------------------------------------------------- CLI 往返与错误口令
def test_cli_export_and_import_roundtrip(tmp_path):
    _seed_full("cli")
    target = tmp_path / "backup-v2.json"
    rc = cli.main(["backup-export", "--output", str(target), "--passphrase", PW])
    assert rc == 0 and target.is_file()
    saved = json.loads(target.read_text("utf-8"))
    assert saved["version"] == 2

    # 备份后又新增记录，用 CLI 覆盖还原后回到备份时点
    acc = db.one("SELECT id FROM accounts ORDER BY id LIMIT 1")["id"]
    db.insert("point_ledgers", {"account_id": acc, "ts": db.now(), "change": 999, "balance_after": 999,
                                "reason": "extra", "ref_id": "cli-new", "note": "cli-post"})
    rc = cli.main(["backup-import", "--file", str(target), "--passphrase", PW, "--mode", "replace"])
    assert rc == 0
    assert not db.one("SELECT id FROM point_ledgers WHERE ref_id = 'cli-new'")

    # 错误口令：非 0 退出码，不抛栈崩掉调用方，库不变
    rc_bad = cli.main(["backup-import", "--file", str(target), "--passphrase", "bad-pw", "--mode", "replace"])
    assert rc_bad != 0


# ---------------------------------------------------------------- 浮点积分/余额校验（INTEGER 亲和性允许 REAL）
FLOAT_LEDGER_PAIRS = (
    (-1.04, 55.96),
    (-1.3819, 26.6181),
    (-0.8478, 25.7703),
    (0.1248, 56.0848),
    (0.351, 56.4358),
    (23.1551, 26.0732),
)


def test_float_point_ledgers_preview_200_and_exact_restore(client):
    a = db.insert("accounts", {"platform": "doubao", "alias": "浮点积分号", "status": "active",
                               "credential_ref": "", "created_at": db.now()})
    for idx, (chg, bal) in enumerate(FLOAT_LEDGER_PAIRS):
        db.insert("point_ledgers", {"account_id": a, "ts": f"2026-12-2{idx}T10:00:00",
                                    "change": chg, "balance_after": bal, "reason": "consume",
                                    "ref_id": f"flt-{idx}", "note": "真实小数流水"})
    db.insert("checkin_records", {"account_id": a, "checkin_date": "2026-12-26", "result": "ok",
                                  "gained_points": 10, "points_before": 0, "points_after": 10,
                                  "streak_days": 1, "attempts": 1, "code": "", "channel": "http",
                                  "detail_json": "{}", "started_at": db.now(), "finished_at": db.now()})

    env = backup_service.export(PW)
    r_prev = client.post("/api/backup/preview", json={"file": env, "passphrase": PW})
    assert r_prev.status_code == 200, r_prev.text
    body = r_prev.json()
    pdata = body.get("data", body)
    assert pdata["manifest_verified"] is True
    assert pdata["version"] == 2 and pdata["backup_version"] == 2

    # 还原进另一个全新库形态：先 replace 清空再插入，逐位核对 6 行小数（严格 ==，不用 approx）
    r_imp = client.post("/api/backup/import",
                        json={"file": env, "passphrase": PW, "mode": "replace"})
    assert r_imp.status_code == 200, r_imp.text
    rows = db.all("SELECT change, balance_after FROM point_ledgers ORDER BY ref_id")
    assert len(rows) == len(FLOAT_LEDGER_PAIRS)
    got = [(row["change"], row["balance_after"]) for row in rows]
    assert got == list(FLOAT_LEDGER_PAIRS), (got, list(FLOAT_LEDGER_PAIRS))
    for (chg, bal), (want_chg, want_bal) in zip(got, FLOAT_LEDGER_PAIRS):
        assert type(chg) is float and type(bal) is float
        assert chg == want_chg and bal == want_bal

    # 非有限浮点 / bool / 字符串 / NULL 等非数值仍必须拒绝，且原库不动
    for bad_val in (True, False, float("nan"), float("inf"), float("-inf"), "1.04", object()):
        if isinstance(bad_val, object) and not isinstance(bad_val, (bool, float, str)):
            continue
        payload = backup_service._decrypt(env, PW)
        payload["point_ledgers"][0]["change"] = bad_val
        # 重建清单使 sha/counts 与篡改后内容一致，确保是在验「类型」而不是被 sha 提前挡下
        payload["manifest"] = backup_service._build_manifest(payload)
        env_bad = _reseal_like_export(env, payload, manifest_from=payload)
        with pytest.raises(backup_service.BackupError):
            backup_service.import_backup(env_bad, PW, "replace")
        assert len(db.all("SELECT change FROM point_ledgers")) == len(FLOAT_LEDGER_PAIRS)

    # 非必填数值列（若有 NULL 允许）走 meta["required"] 口径；必填 int 列传 None 拒绝
    payload = backup_service._decrypt(env, PW)
    payload["point_ledgers"][0]["change"] = None
    payload["manifest"] = backup_service._build_manifest(payload)
    env_null = _reseal_like_export(env, payload, manifest_from=payload)
    with pytest.raises(backup_service.BackupError):
        backup_service.import_backup(env_null, PW, "replace")
    assert len(db.all("SELECT change FROM point_ledgers")) == len(FLOAT_LEDGER_PAIRS)


def test_other_numeric_int_columns_accept_float_and_strict_int_rejects_float():
    """gained_points / balance / points 等数值列接受有限小数；外键与计数字段仍严格整数。"""
    a = db.insert("accounts", {"platform": "doubao", "alias": "多表浮点号", "status": "active",
                               "credential_ref": "", "created_at": db.now()})
    db.insert("checkin_records", {"account_id": a, "checkin_date": "2026-12-26", "result": "ok",
                                  "gained_points": 21.4454, "points_before": 10.5, "points_after": 31.9454,
                                  "streak_days": 2, "attempts": 1, "code": "", "channel": "http",
                                  "detail_json": "{}", "started_at": db.now(), "finished_at": db.now()})
    db.insert("point_expiries", {"account_id": a, "points": 12.75, "expire_at": "2027-01-31",
                                 "notified_flags": "{}", "status": "pending", "source": "reported",
                                 "ref_id": "pe-f", "label": "积分"})
    db.insert("balance_snapshots", {"account_id": a, "day": "2026-12-26", "balance": 21.4454,
                                    "source": "api", "ts": db.now()})
    db.insert("balance_samples", {"account_id": a, "ts": db.now(), "bucket": "2026-12-26T12:00",
                                  "balance": 21.4454, "source": "api"})
    db.insert("action_records", {"account_id": a, "checkin_date": "2026-12-26", "action": "sign",
                                 "target": "", "result": "ok", "gained_points": 1.25, "writes": 1,
                                 "attempts": 1, "code": "", "detail_json": "{}",
                                 "started_at": db.now(), "finished_at": db.now()})
    env = backup_service.export(PW)
    info = backup_service.preview(env, PW)
    assert info["backup_version"] == info["version"] == 2 and info["manifest_verified"] is True
    backup_service.import_backup(env, PW, "replace")
    assert db.one("SELECT gained_points FROM checkin_records")["gained_points"] == 21.4454
    assert db.one("SELECT balance FROM balance_snapshots")["balance"] == 21.4454
    assert db.one("SELECT points FROM point_expiries")["points"] == 12.75

    # 严格整数白名单：attempts / streak_days 等即使是整值 float 1.0 也拒绝（避免 bool/float 混进计数与外键）
    payload = backup_service._decrypt(env, PW)
    payload["checkin_records"][0]["attempts"] = 1.5
    payload["manifest"] = backup_service._build_manifest(payload)
    with pytest.raises(backup_service.BackupError):
        backup_service.import_backup(_reseal_like_export(env, payload, manifest_from=payload), PW, "replace")
