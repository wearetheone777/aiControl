"""备份演练的每日定时作业（先红后绿）：注册 / 落库 / 告警三态 / 同日去重 / 异常隔离。

口径（与本目录既有演练测试一致）：
- 只在 pytest 的 tmp_path 上跑，AICTRL_DATA_DIR 指向本工作树的 backend/tests/.testdata，
  不读写 backend/data 下的真实库与备份；
- 演练主体（app.services.backup_drill）不改，这里只测「定时跑 + 结论落库 + 告警联动」这一层。
"""
import base64
import json
import os
import sqlite3
import time
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import backup_drill_job, backup_policy, backup_service, settings as st
from app.services import job_overview, task_service as ts


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(config, "SECRET_KEY_PATH", tmp_path / "data" / ".secret.key")
    security._fernet.cache_clear()
    init_db()
    reset_data()
    job_overview.reset()
    yield
    reset_data()
    job_overview.reset()
    security._fernet.cache_clear()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        reset_data()
        yield c


def _seed():
    """一条账号 + 一条签到：让对账表里有真实行数（空库也能演练，但对账看不出东西）。"""
    account = db.insert("accounts", {"platform": "doubao", "alias": "演练号", "status": "active",
                                     "credential_ref": "", "created_at": db.now()})
    db.insert("checkin_records", {"account_id": account, "checkin_date": "2026-12-29", "result": "ok",
                                  "gained_points": 10, "points_before": 0, "points_after": 10,
                                  "streak_days": 1, "attempts": 1, "code": "", "channel": "http",
                                  "detail_json": "{}", "started_at": db.now(), "finished_at": db.now()})
    return account


def _make_backup(stamp="2026-12-29T03:30:00"):
    return backup_service.write_auto_backup(stamp)["filename"]


def _tamper(name: str):
    """把备份里的一张表删掉一行，但**不**更新 manifest：载荷与清单对不上 → 演练判「不一致」。

    自动备份的负载在 envelope["token"] 里（本机密钥加密 + zlib 压缩），所以要解出来改完再封回去：
    清单保持原样，于是「清单说 N 行、实际 N-1 行」正是演练要抓的那种瑕疵。
    """
    path = Path(backup_service.backups_dir()) / name
    envelope = json.loads(path.read_text(encoding="utf-8"))
    payload = backup_service._auto_payload(envelope)
    payload["accounts"] = payload["accounts"][:-1]
    packed = base64.b64encode(backup_service._pack(payload)).decode("ascii")
    envelope["token"] = security.encrypt(packed)
    path.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")
    return name


def _sqlite_backup(name: str = "auto-20261230-033000.json"):
    """造一份**纯 sqlite** 备份（没有 JSON 信封 / manifest）：演练只能降级为完整性 + 行数对账。"""
    target = Path(backup_service.backups_dir()) / name
    with sqlite3.connect(str(config.DB_PATH)) as src:
        src.execute("VACUUM INTO ?", (str(target),))
    return name


def _drill_alerts():
    return db.all("SELECT * FROM cred_alerts WHERE kind LIKE 'backup_drill%' ORDER BY id")


# ① 作业注册且默认启用，cron 时间在自动备份之后
def test_job_registered_and_enabled_after_auto_backup():
    sched = ts.Scheduler()
    sched.start()
    try:
        sched.reload()                                     # 生产由 main 启动时 reload（main.py:75-76）
        ids = [job.id for job in sched.sched.get_jobs()]
        assert "backup_drill" in ids                       # 默认就排上了，不用手工开
        assert "auto_backup" in ids
        # 默认每天 03:45，自动备份默认 03:30（演练必须晚于备份，否则演练的是上一份）
        assert st.backup_drill_time() == (3, 45)
        assert st.auto_backup_time() == (3, 30)
        assert st.backup_drill_time() > st.auto_backup_time()
        job = next(job for job in sched.sched.get_jobs() if job.id == "backup_drill")
        assert str(job.trigger) == "cron[hour='3', minute='45']"
        # 作业区要有人话名字（不是裸 id）
        assert job_overview.SYSTEM_LABELS.get("backup_drill")
        # 可以单独禁用：时间留空 → 不排期（自动备份照旧排）
        st.update({"backup_drill_time": ""})
        sched.reload()                                     # 改设置走的就是这条路径（api/notify.py:73）
        assert all(job.id != "backup_drill" for job in sched.sched.get_jobs())
        assert any(job.id == "auto_backup" for job in sched.sched.get_jobs())  # 自动备份不受影响
        assert sched._restore_backup_drill() is None
        assert backup_drill_job.enabled() == (False, "备份演练时间留空（单独关闭）")
    finally:
        sched.shutdown()


# ② 跑一次演练后结论落库，并能从接口读出
def test_drill_run_persists_conclusion_and_api_reads_it(client):
    _seed()
    name = _make_backup()
    out = backup_drill_job.run("manual")

    assert out["ok"] is True and out["state"] in ("ok", "degraded")
    assert out["file"] == name
    row = db.one("SELECT * FROM backup_drill_runs ORDER BY id DESC LIMIT 1")
    assert row is not None
    assert row["file_name"] == name
    assert row["conclusion"] == "ok" and row["state"] in ("ok", "degraded")
    assert row["run_date"] == config.now().date().isoformat()
    assert int(row["elapsed_ms"]) >= 0 and int(row["tables_total"]) > 0
    detail = json.loads(row["detail_json"] or "{}")
    assert detail["tables"], "逐表对账摘要要落库"                # 详情里能看逐表对账
    assert any(item["table"] == "accounts" for item in detail["tables"])

    body = client.get("/api/backup/drill/history").json()
    assert body["ok"] is True
    data = body["data"]
    assert data["latest"]["file_name"] == name and data["latest"]["state"] in ("ok", "degraded")
    assert data["items"] and data["items"][0]["id"] == int(row["id"])
    assert data["latest"]["detail"]["tables"]
    # 阈值可查：最近保留几次也在接口里给出来
    assert data["keep"] >= 1


# ③ 「不一致」产生未读告警，「降级通过」不产生
def test_inconsistent_alerts_but_degraded_does_not(client):
    _seed()
    # 先跑一份坏的：表行数与 manifest 对不上 → 不一致 → 未读告警
    bad = _tamper(_make_backup("2026-12-29T03:30:00"))
    out = backup_drill_job.run("scheduled")
    assert out["state"] == "inconsistent" and out["ok"] is False
    alerts = _drill_alerts()
    assert len(alerts) == 1
    assert alerts[0]["kind"] == "backup_drill_inconsistent"
    assert str(alerts[0]["event_date"]) == config.now().date().isoformat()   # 去重键含日期
    assert alerts[0]["read_at"] is None                                      # 未读
    assert bad in str(alerts[0]["reason"]) or "不一致" in str(alerts[0]["reason"])
    unread = client.get("/api/credential-alerts?no_sync=true").json()
    assert unread["unread"] == 1
    assert unread["items"][0]["kind"] == "backup_drill_inconsistent"
    assert unread["items"][0]["kind_label"] == "备份演练不一致"

    # 再跑一份「没 manifest 只能比行数」的：降级但通过 → 不算失败、不产生新告警
    db.execute("UPDATE cred_alerts SET read_at = ? WHERE kind LIKE 'backup_drill%'", (db.now(),))
    Path(backup_service.backups_dir(), bad).unlink()          # 坏的那份删掉，让「最新一份」是纯 sqlite 的
    degraded = _sqlite_backup()
    out2 = backup_drill_job.run("scheduled")
    assert out2["state"] == "degraded" and out2["ok"] is True
    assert out2["degraded"] is True and "sha256" in (out2["degrade_reason"] or "")
    assert out2["file"] == degraded
    assert db.all("SELECT * FROM cred_alerts WHERE kind LIKE 'backup_drill%' AND read_at IS NULL") == []
    assert backup_drill_job.run("manual")["ok"] is True       # 降级不是失败：ok 仍是 True


# ④ 同一日重复跑不重复告警（去重键含日期）
def test_same_day_repeat_does_not_duplicate_alert():
    _seed()
    _tamper(_make_backup("2026-12-29T03:30:00"))
    first = backup_drill_job.run("scheduled")
    second = backup_drill_job.run("scheduled")
    assert first["state"] == second["state"] == "inconsistent"
    alerts = _drill_alerts()
    assert len(alerts) == 1                                   # 同一天同一事件只算一条
    assert alerts[0]["read_at"] is None
    # 结论仍然每次都落库（去重的是告警，不是演练记录）
    assert len(db.all("SELECT id FROM backup_drill_runs")) == 2
    # 保留最近 N 次：超过上限的旧记录被清理，最新一条一直在
    backup_drill_job.run("scheduled", keep=1)
    rows = db.all("SELECT id FROM backup_drill_runs")
    assert len(rows) == 1


# ⑤ 演练异常不影响其它作业调度
def test_drill_failure_does_not_break_other_jobs(monkeypatch):
    _seed()
    _make_backup()

    def boom(*args, **kwargs):
        raise RuntimeError("演练子进程起不来")

    monkeypatch.setattr(backup_drill_job, "run_drill", boom)
    started = time.monotonic()
    out = ts.Scheduler._backup_drill_job()          # 走调度器入口（异常必须被吞）
    assert time.monotonic() - started < 60

    assert out is None or out.get("ok") is False
    row = db.one("SELECT * FROM backup_drill_runs ORDER BY id DESC LIMIT 1")
    assert row["state"] == "failed" and row["conclusion"] == "error"    # 失败也落库
    assert db.one("SELECT * FROM cred_alerts WHERE kind = 'backup_drill_failed'") is not None
    # 失败记进作业总览，但下一个作业照样能跑
    assert int(job_overview.ledger.get("backup_drill")["consecutive_failures"]) == 1
    ts.Scheduler._auto_backup_job()
    assert job_overview.ledger.get("auto_backup")["status"] == "success"
    assert job_overview.ledger.get("backup_drill")["status"] == "failed"


# ⑥ 只保留最近 N 次：默认 N 与清理口径
def test_history_keeps_recent_runs_only():
    _seed()
    _make_backup()
    for _ in range(3):
        backup_drill_job.run("manual", keep=2)
    assert len(db.all("SELECT id FROM backup_drill_runs")) == 2
    hist = backup_drill_job.history()
    assert len(hist["items"]) == 2 and hist["items"][0]["id"] > hist["items"][1]["id"]
