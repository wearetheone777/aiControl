"""备份还原演练（只读）：manifest 精确差异 / 临时库还原对账 / 不碰生产库 / 临时文件清理 / 接口不吐凭据。

纪律：只在 tests/.testdata 的临时库上跑（conftest 兜底），演练用的临时目录建在 pytest tmp_path 下，
不读写 backend/data 下的真实库与备份。
"""
import base64
import hashlib
import json
import os
import sqlite3
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from cryptography.fernet import Fernet
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import backup_drill, backup_service
from app.tools import backup_drill as backup_drill_cli

PW = "pw-drill-2026"
TOKEN_TEXT = "tok-drill-secret-42"          # 只用来断言「接口不吐凭据」，不会写进任何产物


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


def _seed():
    """一套小而全的数据：账号 / 签到（跨两天）/ 积分流水 / 到期 / 快照 / 采样 / 动作 / 任务 / 运行记录 / 轮换。"""
    a1 = db.insert("accounts", {"platform": "doubao", "alias": "豆包演练号", "status": "active",
                                "credential_ref": security.encrypt(json.dumps({"accessToken": TOKEN_TEXT})),
                                "created_at": db.now()})
    a2 = db.insert("accounts", {"platform": "qwenwork", "alias": "千问演练号", "status": "active",
                                "credential_ref": "", "created_at": db.now()})
    # 签到记录有唯一键 (account_id, checkin_date)：三条记录分在两个账号 / 两个日期上
    for account, day, result, code in ((a1, "2026-12-24", "ok", ""), (a1, "2026-12-25", "failed", "cooldown"),
                                       (a2, "2026-12-25", "ok", "")):
        db.insert("checkin_records", {"account_id": account, "checkin_date": day, "result": result,
                                      "gained_points": 10, "points_before": 0, "points_after": 10,
                                      "streak_days": 3, "attempts": 1, "code": code, "channel": "http",
                                      "detail_json": "{}", "started_at": db.now(), "finished_at": db.now()})
    db.insert("point_ledgers", {"account_id": a1, "ts": db.now(), "change": 10.5, "balance_after": 10.5,
                                "reason": "signin", "ref_id": "r-1", "note": "第一笔"})
    db.insert("point_ledgers", {"account_id": a1, "ts": db.now(), "change": -2.25, "balance_after": 8.25,
                                "reason": "expire", "ref_id": "r-2", "note": "第二笔"})
    db.insert("point_expiries", {"account_id": a1, "points": 10, "expire_at": "2027-01-31",
                                 "notified_flags": "{}", "status": "pending", "source": "reported",
                                 "ref_id": "e-1", "label": "签到积分"})
    db.insert("balance_snapshots", {"account_id": a1, "day": "2026-12-25", "balance": 8.25,
                                    "source": "checkin", "ts": db.now()})
    db.insert("balance_samples", {"account_id": a1, "ts": db.now(), "bucket": "2026-12-25T08:00",
                                  "balance": 8.25, "source": "checkin"})
    db.insert("action_records", {"account_id": a1, "checkin_date": "2026-12-25", "action": "growth",
                                 "target": "signin", "result": "ok", "gained_points": 3, "writes": 1,
                                 "attempts": 1, "code": "", "detail_json": "{}",
                                 "started_at": db.now(), "finished_at": db.now()})
    task_id = db.insert("tasks", {"name": "日签-演练", "cron": "0 8 * * *", "enabled": 1,
                                  "adapter_actions": json.dumps(["checkin"]), "options_json": "",
                                  "last_run": db.now(), "next_run": db.now(), "retry_step": 0,
                                  "created_at": db.now()})
    for status in ("ok", "failed"):
        db.insert("task_runs", {"task_id": task_id, "status": status, "kind": "scheduled", "step": 1,
                                "log": "done", "results_json": "[]", "started_at": db.now(),
                                "finished_at": db.now()})
    db.insert("qoder_rotations", {"run_date": "2026-12-25", "device_key": "default", "account_id": a2,
                                  "status": "done", "result": "ok", "code": "", "message": "ok",
                                  "attempts": 1, "created_at": db.now(), "updated_at": db.now()})
    db.execute("INSERT INTO custom_platforms (key, name, note, fields, template, created_at, updated_at) "
               "VALUES (?,?,?,?,?,?,?)",
               ("drillsite", "演练自建站", "", "[]", "{}", db.now(), db.now()))
    db.execute("INSERT INTO settings (owner_id, key, value, updated_at) VALUES (0, ?, ?, ?) "
               "ON CONFLICT(owner_id, key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
               ("expire_warn_days", json.dumps(9), db.now()))
    return a1, a2, task_id


def _seal(payload: dict, passphrase: str = PW) -> dict:
    """把改过的负载重新封成一份口令加密的备份信封（演练要面对的是「文件坏了」，不是「负载对象坏了」）。"""
    salt = os.urandom(16)
    token = Fernet(backup_service._derive(passphrase, salt, backup_service.ITERATIONS)).encrypt(
        backup_service._pack(payload))
    return {"format": backup_service.FORMAT, "version": 2, "created_at": db.now(),
            "kdf": {"name": "pbkdf2-sha256", "iterations": backup_service.ITERATIONS,
                    "salt": base64.b64encode(salt).decode()},
            "cipher": "fernet", "compression": backup_service.COMPRESSION, "token": token.decode(),
            "tables": list(backup_service.EXPORT_TABLES), "manifest": payload.get("manifest"),
            "summary": {"accounts": len(payload.get("accounts") or [])}}


def _write_backup(tmp_path: Path, envelope: dict, name: str = "drill-manual.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")
    return path


# ① manifest 缺失 / 行数不符时能精确指出表名与数量差
def test_manifest_mismatch_names_table_and_count_delta(tmp_path):
    _seed()
    payload = backup_service._decrypt(backup_service.export(PW, True), PW)
    assert len(payload["checkin_records"]) == 3 and len(payload["point_ledgers"]) == 2
    # 两张表同时被改：清单说 3 行 / 2 行，实际只剩 1 行 / 1 行
    payload["checkin_records"] = payload["checkin_records"][:1]
    payload["point_ledgers"] = payload["point_ledgers"][:1]
    path = _write_backup(tmp_path, _seal(payload))

    report = backup_drill.run_drill(path, PW, temp_root=tmp_path / "drills")
    assert report["manifest"]["ok"] is False and report["conclusion"] == "inconsistent"
    counts = {p["section"]: p for p in report["manifest"]["problems"] if p["kind"] == "count"}
    # 每张对不上的表都要单独列出来，不只报第一处
    assert counts["checkin_records"]["expected"] == 3
    assert counts["checkin_records"]["actual"] == 1
    assert counts["checkin_records"]["delta"] == -2
    assert counts["point_ledgers"]["expected"] == 2 and counts["point_ledgers"]["delta"] == -1
    assert "checkin_records 行数与清单不符" in counts["checkin_records"]["detail"]
    assert "少 2 行" in counts["checkin_records"]["detail"]
    sha_bad = {p["section"] for p in report["manifest"]["problems"] if p["kind"] == "sha256"}
    assert {"checkin_records", "point_ledgers"} <= sha_bad
    # 结论消息里直接点名表与差值，不用人再去翻详情
    assert "checkin_records" in report["message"] and "少 2 行" in report["message"]
    # 对账侧同样看得出缺口：清单声明 3 行，演练库只还原出 1 行（负载与库都少了的那部分只有清单能点出来）
    recon = {d["table"]: d for d in report["reconcile"]["differences"] if d["kind"] == "manifest_count"}
    assert recon["checkin_records"]["delta"] == -2 and recon["checkin_records"]["expected"] == 3
    assert recon["point_ledgers"]["delta"] == -1 and recon["point_ledgers"]["expected"] == 2
    assert "只还原出 1 行" in recon["checkin_records"]["detail"]
    assert report["isolation"]["temp_removed"] is True

    # manifest 整个缺失：直接点出「没有清单」，而不是只抛一句校验失败
    envelope = _seal(payload)
    envelope.pop("manifest", None)
    path2 = _write_backup(tmp_path, envelope, "drill-no-manifest.json")
    report2 = backup_drill.run_drill(path2, PW, temp_root=tmp_path / "drills")
    assert report2["manifest"]["ok"] is False
    kinds = {p["kind"] for p in report2["manifest"]["problems"]}
    assert "missing" in kinds
    assert any(p["section"] == "manifest" and "manifest 清单" in p["detail"]
               for p in report2["manifest"]["problems"])


# ② 正常备份演练通过并给「一致」结论（CLI 与接口用同一份报告）
def test_drill_passes_on_healthy_backup_and_cli_reports_it(tmp_path, capsys):
    a1, a2, task_id = _seed()
    name = backup_service.write_auto_backup()["filename"]          # 本机密钥的自动备份
    report = backup_drill.run_drill(name, restrict_to_backups=True, temp_root=tmp_path / "drills")

    assert report["conclusion"] == "ok", report["message"]
    assert report["manifest"]["ok"] is True and report["manifest"]["sections"] == 15
    assert report["reconcile"]["ok"] is True and report["reconcile"]["differences"] == []
    assert report["restore"]["ran"] is True
    assert report["file"]["encryption"] == "local_key"
    counts = report["reconcile"]["counts"]
    assert counts["accounts"] == 2 and counts["checkin_records"] == 3 and counts["point_ledgers"] == 2
    assert counts["task_runs"] == 2 and counts["qoder_rotations"] == 1
    # 对账口径：关键聚合与孤儿行都在报告里
    aggregates = report["reconcile"]["aggregates"]
    assert aggregates["accounts_by_platform"] == {"doubao": 1, "qwenwork": 1}
    assert aggregates["checkin_by_date"] == {"2026-12-24": 1, "2026-12-25": 2}
    assert aggregates["checkin_by_result"] == {"failed": 1, "ok": 2}
    assert aggregates["ledger_change_total"] == 8.25
    assert aggregates["tokens"] == 1                            # 只报可解凭据条数
    assert report["reconcile"]["orphans"] == {"checkin_records": 0, "point_ledgers": 0,
                                               "point_expiries": 0, "balance_snapshots": 0,
                                               "balance_samples": 0, "action_records": 0,
                                               "qoder_rotations": 0, "task_runs": 0}
    assert "演练通过" in report["message"]

    # CLI 也能触发，并把结论打到 stdout
    code = backup_drill_cli.main([name])
    out = capsys.readouterr().out
    assert code == backup_drill_cli.EXIT_OK and "备份演练" in out and "一致" in out


# ③ 演练过程不碰真实库：父进程一条写 SQL 都不许发，库文件与备份目录也不许变
def test_drill_never_writes_to_real_db(tmp_path, monkeypatch):
    _seed()
    name = backup_service.write_auto_backup()["filename"]
    real_db = Path(config.DB_PATH).resolve()
    before = (real_db.stat().st_size, real_db.stat().st_mtime_ns,
              hashlib.sha256(real_db.read_bytes()).hexdigest())
    backups_before = sorted(p.name for p in Path(backup_service.backups_dir()).iterdir())

    writes = []
    original = db._exec

    def spy(sql, params):
        text = str(sql).lstrip()
        if not text.upper().startswith(("SELECT", "PRAGMA", "WITH", "EXPLAIN")):
            writes.append(text.splitlines()[0][:80])
        return original(sql, params)

    monkeypatch.setattr(db, "_exec", spy)
    drills = tmp_path / "drills"
    drills.mkdir()
    report = backup_drill.run_drill(name, restrict_to_backups=True, temp_root=drills)

    assert report["conclusion"] == "ok", report["message"]
    assert writes == []                                    # 父进程：只读，没有任何写语句
    after = (real_db.stat().st_size, real_db.stat().st_mtime_ns,
             hashlib.sha256(real_db.read_bytes()).hexdigest())
    assert after == before                                 # 真实库文件一个字节都没动
    assert sorted(p.name for p in Path(backup_service.backups_dir()).iterdir()) == backups_before
    # 演练库落在自己建的临时目录里，且不在数据目录 / 真实备份目录下
    data_dir = Path(report["isolation"]["data_dir"]).resolve()
    assert data_dir.name.startswith(backup_drill.DRILL_PREFIX)
    assert data_dir.parent == drills.resolve()
    assert Path(config.DATA_DIR).resolve() not in data_dir.parents
    assert Path(backup_service.backups_dir()).resolve() not in data_dir.parents
    assert report["isolation"]["db"].endswith("aicontrol.db")


# ④ 接口不返回任何凭据字段（口令 / token / 密文都不出现）
def test_api_drill_returns_no_credential_fields(client):
    _seed()
    name = backup_service.write_auto_backup()["filename"]
    r = client.get(f"/api/backup/drill?file={name}")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and "演练" in body["message"]
    assert body["data"]["conclusion"] == "ok"
    assert body["data"]["markdown"]
    text = r.text
    for leak in (TOKEN_TEXT, "credential_ref", "passphrase", "accessToken"):
        assert leak not in text                                    # 凭据只报条数，不报内容
    assert body["data"]["reconcile"]["aggregates"]["tokens"] == 1
    # 接口只认 backups/ 下的文件名，不接路径
    assert client.get("/api/backup/drill?file=../aicontrol.db").status_code == 422
    assert client.get("/api/backup/drill?file=not-there.json").status_code == 422
    assert client.get("/api/backup/drill").status_code == 422


# ⑥ 纯 sqlite 备份（没有 JSON 信封 / manifest）：历史上 aicontrol.db.bak-* 就是这种形态
def _sqlite_backup(tmp_path, name: str = "legacy-backup.db") -> Path:
    """造一份**真的 sqlite 二进制备份**：用 VACUUM INTO 从当前测试库拷一份干净的库文件。"""
    import sqlite3

    dest = tmp_path / name
    with sqlite3.connect(str(config.DB_PATH)) as src:
        src.execute("VACUUM INTO ?", (str(dest),))
    return dest


def _counts(report: dict) -> dict:
    return report["reconcile"]["counts"]


def test_sqlite_backup_is_drilled_by_integrity_and_row_counts(tmp_path):
    _seed()
    path = _sqlite_backup(tmp_path)
    assert path.read_bytes()[:16].startswith(b"SQLite format 3")      # 真是二进制 sqlite，不是 JSON
    report = backup_drill.run_drill(path, temp_root=tmp_path / "drills")

    assert report["conclusion"] == "ok", report["message"]
    assert report["file"]["kind"] == "sqlite" and report["file"]["format"] == "sqlite"
    # 没有 manifest 就必须说清楚「只能做行数对账、无法校验 sha256」
    assert report["manifest"]["present"] is False and report["manifest"]["ok"] is None
    assert "manifest" in report["message"] and "无法校验 sha256" in report["message"]
    # 降级路径的基线：源库 integrity_check + 逐表行数
    integrity = report["reconcile"]["integrity"]
    assert integrity["source"] == "ok" and integrity["restored"] == "ok"
    counts = _counts(report)
    assert counts["accounts"] == 2 and counts["checkin_records"] == 3
    assert counts["point_ledgers"] == 2 and counts["tasks"] == 1
    assert report["reconcile"]["ok"] is True and report["reconcile"]["differences"] == []
    # 还原 = 拷进临时目录、用当前版本打开并迁移，跑完清理
    assert report["restore"]["mode"] == "sqlite-copy-migrate"
    assert report["isolation"]["temp_removed"] is True
    assert list((tmp_path / "drills").iterdir()) == []
    # CLI 也能跑这种形态
    assert backup_drill_cli.main([str(path)]) == backup_drill_cli.EXIT_OK


def test_garbage_file_gets_actionable_message(tmp_path):
    _seed()
    path = tmp_path / "not-a-backup.bin"
    path.write_bytes(b"PK\x03\x04 this is a zip, not a backup\n" * 3)
    with pytest.raises(backup_service.BackupError) as exc:
        backup_drill.run_drill(path, temp_root=tmp_path / "drills")
    message = str(exc.value)
    assert "UnicodeDecodeError" not in message                     # 不许把裸解码异常甩给用户
    assert "sqlite" in message.lower() and "备份信封" in message   # 说清它既不是信封也不是库
    assert "not-a-backup.bin" in message                          # 指出是哪个文件
    assert not (tmp_path / "drills").exists() or list((tmp_path / "drills").iterdir()) == []


def test_sqlite_that_is_not_an_aictrl_db_is_refused(tmp_path):
    import sqlite3

    path = tmp_path / "something-else.db"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE hello (a INTEGER)")
    conn.commit()
    conn.close()
    with pytest.raises(backup_service.BackupError) as exc:
        backup_drill.run_drill(path, temp_root=tmp_path / "drills")
    assert "accounts" in str(exc.value)                            # 缺 accounts 表 → 不是 aiControl 的库
    assert not (tmp_path / "drills").exists() or list((tmp_path / "drills").iterdir()) == []

# ⑤ 临时文件在结束时被清理（成功 / 失败两条路径都不留）
def test_drill_temp_dir_removed_even_when_child_fails(tmp_path, monkeypatch):
    _seed()
    name = backup_service.write_auto_backup()["filename"]
    drills = tmp_path / "drills"
    drills.mkdir()
    report = backup_drill.run_drill(name, restrict_to_backups=True, temp_root=drills)
    assert report["isolation"]["temp_created"] is True
    assert report["isolation"]["temp_removed"] is True
    assert list(drills.iterdir()) == []                        # 自己建的那个目录已经不在了

    # 子进程失败也要清：用 mock 让它直接报错
    monkeypatch.setattr(backup_drill, "_run_child", lambda *a, **k: {"ok": False, "error": "演练子进程起不来：模拟失败"})
    failed = backup_drill.run_drill(name, restrict_to_backups=True, temp_root=drills)
    assert failed["conclusion"] == "error" and "模拟失败" in failed["message"]
    assert failed["isolation"]["temp_removed"] is True
    assert list(drills.iterdir()) == []

    # 连解密都过不去（口令错）时，也不许留下任何目录
    envelope = backup_service.export(PW, True)
    path = _write_backup(tmp_path, envelope, "drill-passphrase.json")
    with pytest.raises(backup_service.BackupError):
        backup_drill.run_drill(path, "wrong-passphrase", temp_root=drills)
    assert list(drills.iterdir()) == []


# ⑦ 接口也要吃得下纯 sqlite 备份（只认 backups/ 下的文件名）
def test_api_drill_accepts_sqlite_backup(client):
    _seed()
    name = "aicontrol-bak-drill.db"
    folder = Path(backup_service.backups_dir())
    folder.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(config.DB_PATH)) as src:
        src.execute("VACUUM INTO ?", (str(folder / name),))
    r = client.get(f"/api/backup/drill?file={name}")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["data"]["conclusion"] == "ok"
    assert body["data"]["file"]["kind"] == "sqlite"
    assert "无法校验 sha256" in body["message"]          # 降级口径必须在结论里写清楚
    assert body["data"]["reconcile"]["counts"]["accounts"] == 2
    assert TOKEN_TEXT not in r.text
