"""P15 自动备份：保留策略（份数 / 天数 / 总体积）+ 清理前校验 + 可观测（通知 + 审计）。

全部用临时数据目录（.testdata-backup），不碰真实 data/；
backup 目录里手工放的文件、历史 *.db.bak-* 一律不得被清理。
"""
import json
import os
from datetime import datetime

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-backup")
os.environ["AICTRL_SEED"] = "0"

import pytest

from app import config, db
from app.db import init_db, reset_data
from app.services import backup_policy, backup_service
from app.services import settings as st


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(config, "SECRET_KEY_PATH", tmp_path / "data" / ".secret.key")
    from app import security as sec
    sec._fernet.cache_clear()
    init_db()
    reset_data()
    yield
    reset_data()
    sec._fernet.cache_clear()


def add_account(alias="甲"):
    return db.insert("accounts", {"platform": "doubao", "alias": alias, "status": "active"})


def folder():
    return backup_service.backups_dir()


def audit_rows(action_like="backup.auto%"):
    return db.all("SELECT action, detail FROM audit_logs WHERE action LIKE ? ORDER BY id", (action_like,))


# ① 正常生成：v2 信封 + manifest，preview 校验通过
def test_daily_backup_writes_v2_manifest_and_preview_passes():
    add_account()
    out = backup_policy.run("manual", "2026-12-17T03:30:00")
    assert out["ok"] is True, out
    assert out["filename"] == "auto-20261217-033000.json"
    path = folder() / out["filename"]
    assert path.is_file()
    envelope = json.loads(path.read_text(encoding="utf-8"))
    assert envelope["format"] == backup_service.FORMAT and envelope["version"] == 2
    assert envelope["mode"] == "local_key"
    assert envelope["manifest"]["algorithm"] == "sha256"
    assert set(backup_service.REQUIRED_V2_TABLES) <= set(envelope["manifest"]["sha256"])
    info = backup_service.preview(envelope, "")
    assert info["manifest_verified"] is True and info["version"] == 2
    assert info["accounts"] == 1 and info["history_included"] is True
    # 成功也要留审计
    rows = audit_rows()
    assert rows and all("backup.auto" in r["action"] for r in rows)
    assert "20261217-033000" in rows[-1]["detail"]


# ② 超期清理只删本工具产物，历史 .db.bak-* 与手工文件原封不动
def test_prune_removes_only_own_v2_and_never_touches_history_files():
    st.update({"auto_backup_days": 7, "auto_backup_keep": 30, "auto_backup_max_mb": 0})
    old = backup_service.write_auto_backup("2026-12-01T03:30:00")["filename"]
    new = backup_service.write_auto_backup("2026-12-17T03:30:00")["filename"]
    history = ["aicontrol.db.bak-20261101", "aicontrol.db.bak-20261102-093000",
               "aicontrol.db.bak-keepme.db", "manual-notes.json", "auto-not-ours.json"]
    for name in history:
        (folder() / name).write_text("not a backup", encoding="utf-8")
    result = backup_policy.prune("2026-12-17T03:30:00")
    assert result["removed"] == [old], result
    assert not (folder() / old).exists()
    assert (folder() / new).exists()
    for name in history:
        assert (folder() / name).exists(), f"不该删非本工具文件 {name}"


# ③ 达到体积上限：从最旧开始删，最新一份始终留着
def test_size_cap_deletes_oldest_first():
    names = [backup_service.write_auto_backup(stamp)["filename"]
             for stamp in ("2026-12-13T03:30:00", "2026-12-14T03:30:00", "2026-12-15T03:30:00")]
    total = sum((folder() / n).stat().st_size for n in names)
    result = backup_policy.prune("2026-12-17T03:30:00",
                                 {"keep": 30, "days": 3650, "max_bytes": total // 2})
    assert result["removed"] == names[:2], result
    assert (folder() / names[-1]).exists()
    assert result["bytes_after"] <= total // 2


# ④ manifest 对不上：不删 + 告警
def test_manifest_mismatch_is_kept_and_alerted():
    bad = backup_service.write_auto_backup("2026-12-01T03:30:00")["filename"]
    good = backup_service.write_auto_backup("2026-12-02T03:30:00")["filename"]
    newest = backup_service.write_auto_backup("2026-12-16T03:30:00")["filename"]
    path = folder() / bad
    envelope = json.loads(path.read_text(encoding="utf-8"))
    envelope["manifest"]["sha256"]["point_ledgers"] = "0" * 64      # 内容与清单对不上（被改过 / 写坏了）
    path.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")
    result = backup_policy.prune("2026-12-17T03:30:00", {"keep": 30, "days": 7, "max_bytes": 0})
    assert bad not in result["removed"] and path.exists()
    assert any(item["filename"] == bad for item in result["skipped"]), result
    assert any("校验" in alert or "manifest" in alert.lower() for alert in result["alerts"]), result["alerts"]
    assert good in result["removed"]        # 正常的那份照旧按超期删掉
    assert (folder() / newest).exists()     # 最新一份永远留着


# ⑤ 备份写到一半失败（磁盘满 / 权限不足）：告警 + 审计 + 不留半成品文件
def test_backup_write_failure_alerts_audits_and_leaves_no_partial_file(monkeypatch):
    add_account()

    def broken(fp, envelope):
        fp.write("{\"format\": \"aictrl-backup\", \"tru")   # 已经写了一半
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(backup_service, "_write_stream", broken)
    result = backup_policy.run("scheduled", "2026-12-17T03:30:00")
    assert result["ok"] is False
    assert "No space left on device" in result["error"]
    assert result["alerts"] and any("自动备份失败" in alert for alert in result["alerts"])
    assert result["delivered"] is False          # 没配渠道：要明说没送达
    assert "未送达" in result["problem"]
    leftovers = sorted(p.name for p in folder().iterdir()) if folder().is_dir() else []
    assert leftovers == [], f"失败后不该留半成品文件：{leftovers}"
    rows = audit_rows("backup.auto.failed%")
    assert rows and "No space left" in rows[-1]["detail"]


# ⑥ 通知通道不可用：结果里标未送达，并把真实原因带出来
def test_notification_channel_unavailable_is_reported_as_undelivered():
    add_account()
    assert backup_service.list_backups() == []
    result = backup_policy.run("scheduled", "2026-12-17T03:30:00")
    assert result["ok"] is True                 # 备份本身是成功的
    assert result["delivered"] is False
    assert "未送达" in result["problem"] or "没有配置通知渠道" in result["problem"]
    assert any("未送达" in alert for alert in result["alerts"])
    detail = json.loads(audit_rows()[-1]["detail"])
    assert detail["delivered"] is False and detail["filename"] == result["filename"]


# ⑦ 大库并发写：备份的所有表必须读自同一个快照（否则会拼出父子表对不上的撕裂备份）
def test_backup_reads_history_from_one_snapshot():
    import sqlite3
    account = add_account()
    db.insert("point_ledgers", {"account_id": account, "ts": db.now(), "change": 1,
                                "balance_after": 1, "reason": "signin", "ref_id": "r-1", "note": ""})
    with db.read_tx():
        before = int(db.scalar("SELECT COUNT(*) FROM point_ledgers") or 0)
        other = sqlite3.connect(str(config.DB_PATH), isolation_level=None)
        try:                                     # 另一条连接模拟正在签到的线程
            other.execute("INSERT INTO point_ledgers (owner_id, account_id, ts, change, balance_after, reason,"
                          " ref_id, note) VALUES (0, ?, ?, ?, ?, ?, ?, ?)",
                          (account, db.now(), 1.0, 1.0, "signin", "r-2", ""))
        finally:
            other.close()
        during = int(db.scalar("SELECT COUNT(*) FROM point_ledgers") or 0)
    assert during == before                      # 快照内看不到并发写入
    assert int(db.scalar("SELECT COUNT(*) FROM point_ledgers") or 0) == before + 1
