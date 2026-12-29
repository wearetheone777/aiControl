"""备份演练的作业状态口径 + 脱敏放行口径（本批：drill-status，先红后绿）。

三条口径：
1) **作业区 backup_drill 的「上次」= 最近一次演练**，不论手动（POST /api/backup/drill）还是定时
   （Scheduler._backup_drill_job）。手动跑过就不再是「从未运行」，也不会再出现「作业区说没跑过、
   同一页下面又说上次一致」这种自相矛盾的场面（2026-12-29 真机验收拓出）。
2) **作业区与详情页取同一条记录**（backup_drill_runs 最新一行）：同一个时间、同一份耗时、同一句结论词。
3) **脱敏放行备份文件名**：auto-20261229-033000-tampered-1row.json 这类带时间戳、长到 32 字符以上的
   文件名会被 redact 的「大长串」规则整段抹成 ***.json，人就看不出演练的是哪一份备份了。文件名不是
   凭据，所以放行；但令牌 / Cookie / 密钥类（JWT、Bearer、32 位以上十六进制、key=value）仍然必须脱敏，
   放行名单窄到「像本工具的备份名 + 备份扩展名」，赌不出一个令牌。

纪律：只在 tests/.testdata 上跑（conftest 兜底），备份文件与演练临时目录都在 pytest tmp_path 下，
不读写 backend/data 下的真实库与备份。
"""
import os
import sqlite3
from datetime import datetime
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import backup_service, job_overview, runlog
from app.services import task_service as ts

#: 夹具里用的备份名：净长 33 字符、带时间戳，正是被「大长串」规则误伤的那种
TAMPERED = "auto-20261229-033000-tampered-1row.json"
#: 真机验收里被抹成 ***.json 的另一种名（aicontrol-online-… 也是 32 字符）
ONLINE = "aicontrol-online-20261228-041516.json"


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
        job_overview.reset()
        yield c


def _seed():
    """一条账号 + 一条签到：备份与对账表里有真实行数（空库也能演练，但对账看不出东西）。"""
    account = db.insert("accounts", {"platform": "doubao", "alias": "演练状态号", "status": "active",
                                     "credential_ref": "", "created_at": db.now()})
    db.insert("checkin_records", {"account_id": account, "checkin_date": "2026-12-29", "result": "ok",
                                  "gained_points": 10, "points_before": 0, "points_after": 10,
                                  "streak_days": 1, "attempts": 1, "code": "", "channel": "http",
                                  "detail_json": "{}", "started_at": db.now(), "finished_at": db.now()})
    return account


def _auto_backup() -> str:
    return backup_service.write_auto_backup("2026-12-29T03:30:00")["filename"]


def _sqlite_backup(name: str) -> str:
    """造一份纯 sqlite 备份（没有 manifest）：演练只能降级为完整性 + 行数对账。"""
    target = Path(backup_service.backups_dir()) / name
    target.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(config.DB_PATH)) as src:
        src.execute("VACUUM INTO ?", (str(target),))
    return name


def _drill_job(client) -> dict:
    body = client.get("/api/jobs/overview").json()
    jobs = {job["id"]: job for job in body["jobs"]}
    assert "backup_drill" in jobs, body
    return jobs["backup_drill"]


def _drill_latest(client) -> dict:
    body = client.get("/api/backup/drill/history?limit=5").json()
    assert body["ok"] is True, body
    return body["data"]["latest"] or {}


def _wall(text) -> datetime:
    """两个接口的时间格式不同（作业区是带时区的 ISO，台账是库里的 naive 串），比「墙上时间」而不是字面。"""
    assert text, text
    # 作业区的时间按秒出（iso(timespec="seconds")），台账存到微秒：比到秒即可
    return datetime.fromisoformat(str(text).replace(" ", "T")).replace(tzinfo=None, microsecond=0)


# ① 手动跑一次演练后，作业区不再「从未运行」，且能说出时间与结论
def test_manual_drill_makes_job_not_never_run(client):
    _seed()
    name = _auto_backup()
    before = _drill_job(client)
    assert before["never_run"] is True and before["last_run"] is None, before

    r = client.post("/api/backup/drill", json={"file": name})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["conclusion"] == "ok"

    after = _drill_job(client)
    assert after["never_run"] is False, after
    last = after["last_run"]
    assert last and last["started_at"] and last["finished_at"], after
    assert last["status"] == "success", after
    assert last["status_text"] == "一致", after
    assert last["duration_ms"] is not None and last["duration_ms"] >= 0, after
    assert after["consecutive_failures"] == 0, after


# ② 定时与手动两种来源都能正确回写（夹具各模拟一次）
def test_scheduled_and_manual_both_write_back(client):
    _seed()
    name = _auto_backup()

    out = ts.Scheduler._backup_drill_job()          # 定时入口（走 @job_overview.track）
    assert out.get("ok") is True, out
    job, latest = _drill_job(client), _drill_latest(client)
    assert latest["trigger"] == "scheduled", latest
    assert job["never_run"] is False, job
    assert _wall(job["last_run"]["started_at"]) == _wall(latest["started_at"]), (job, latest)

    r = client.post("/api/backup/drill", json={"file": name})   # 手动入口（不经 @track）
    assert r.status_code == 200, r.text
    job, latest = _drill_job(client), _drill_latest(client)
    assert latest["trigger"] == "manual", latest
    assert job["never_run"] is False, job
    assert _wall(job["last_run"]["started_at"]) == _wall(latest["started_at"]), (job, latest)


# ③ 备份文件名完整显示，不被 *** 遮
@pytest.mark.parametrize("name", [TAMPERED, ONLINE])
def test_backup_filename_survives_redaction(name):
    text = "演练通过（" + name + " 是纯 sqlite 备份，没有 manifest）：源库 integrity_check=ok"
    out = runlog.redact(text)
    assert name in out, out
    assert "***" not in out, out


def test_drill_detail_message_keeps_filename(client):
    """台账里那句话（详情弹窗正文）也要留着文件名 —— 落库前那一层 redact 同样放行。"""
    _seed()
    name = _sqlite_backup(TAMPERED)
    r = client.get("/api/backup/drill?file=" + name)
    assert r.status_code == 200, r.text
    latest = _drill_latest(client)
    assert latest.get("file_name") == name, latest
    assert name in str(latest.get("message") or ""), latest
    assert "***.json" not in str(latest.get("message") or ""), latest


def test_legacy_redacted_message_restores_filename(client):
    """本批之前落的老台账，正文里是 ***.json：读出来时用同一行的 file_name 补回去，库里的原文不动。"""
    _seed()
    _auto_backup()
    db.insert("backup_drill_runs", {
        "trigger": "manual", "run_date": "2026-12-28", "started_at": "2026-12-28 04:15:16",
        "finished_at": "2026-12-28 04:15:18", "elapsed_ms": 1200, "file_name": ONLINE,
        "file_size": 1024, "file_kind": "sqlite", "encryption": "",
        "conclusion": "ok", "state": "degraded", "degraded": 1, "degrade_reason": "",
        "message": "演练通过（***.json 是纯 sqlite 备份，没有 manifest）：源库 integrity_check=ok",
        "tables_total": 15, "tables_ok": 15, "differences": 0, "detail_json": "{}"})
    latest = _drill_latest(client)
    assert latest["file_name"] == ONLINE, latest
    assert latest["message"].count(ONLINE) == 1, latest
    assert "***" not in latest["message"], latest
    # 只改展示层：库里的原始文本仍是当时落下的那一句
    row = db.one("SELECT message FROM backup_drill_runs ORDER BY id DESC LIMIT 1")
    assert "***.json" in row["message"], row


# ④ 凭证类长串仍然必须脱敏（放行文件名不能把这条红线放开）
def test_credentials_still_redacted():
    """假令牌全部在本用例里拼出来（不是任何真实凭据），只验证 redact 的判定。"""
    jwt = "eyJhbGciOiJub25lIn0.eyJzdWIiOiJkZXN0In0.sig"   # 假 JWT：alg=none / sub=dest
    hex_token = "9c1f" * 16                        # 64 位十六进制，像 sha256 / 长令牌
    cookie = "7d2e1f4a5b6c8d9e0f1a2b3c4d5e6f70"    # 32 位十六进制会话值
    b64 = "Tm90QVJlYWxUb2tlbkp1c3RBRmFrZVN0cmluZzQ0NDQ0"   # 44 字符、带数字的假 base64
    cases = [
        ("access_token=" + hex_token, hex_token),
        ("api_key=" + hex_token, hex_token),
        ("Authorization: Bearer " + jwt, jwt),
        ("Cookie: " + cookie, cookie),
        ('{"' + "password" + '": "' + hex_token + '"}', hex_token),
        ("refresh_token=" + hex_token, hex_token),
        ("值 " + b64 + " 结束", b64),
    ]
    for text, secret in cases:
        out = runlog.redact(text)
        assert secret not in out, f"漏了：{text} → {out}"
        assert "***" in out, f"没脱敏：{text} → {out}"
    # PEM 私钥整段抹掉
    pem = "-----BEGIN " + "PRIVATE KEY-----" + "ZmFrZWtleWJvZHk=" + "-----END " + "PRIVATE KEY-----"
    out = runlog.redact(pem)
    assert "ZmFrZWtleWJvZHk=" not in out and "***" in out, out


def test_long_filename_is_not_a_loophole():
    """放行名单要窄：令牌形状的文件名（40 位十六进制 + .json）仍然被抹掉，不能靠改扩展名混过去。"""
    smuggled = "9f8e7d6c5b4a39281706f5e4d3c2b1a09f8e7d6c.json"
    out = runlog.redact("备份 " + smuggled + " 打不开")
    assert smuggled not in out, out
    assert "***" in out, out
    # 普通（不是备份名形状的）长串也照旧抹
    loose = "Tm90QVJlYWxUb2tlbkp1c3RBRmFrZUxvbmdTdHJpbmc0MjQy"
    assert loose not in runlog.redact("值 " + loose + " 结束")


# ⑤ 作业区与详情页同一字段同一含义
def test_job_area_and_detail_agree(client):
    _seed()
    name = _auto_backup()
    r = client.post("/api/backup/drill", json={"file": name})
    assert r.status_code == 200, r.text

    job, latest = _drill_job(client), _drill_latest(client)
    last = job["last_run"] or {}
    assert _wall(last.get("started_at")) == _wall(latest.get("started_at")), (job, latest)
    assert _wall(last.get("finished_at")) == _wall(latest.get("finished_at")), (job, latest)
    assert int(last.get("duration_ms") or 0) == int(latest.get("elapsed_ms") or 0), (job, latest)
    # 结论词同一份字典（作业区 status_text / 详情 state_label），不各说一套
    assert last.get("status_text") == latest.get("state_label") == "一致", (job, latest)
    assert latest.get("ok") is True and last.get("status") == "success", (job, latest)
    # 连续失败与告警同口径：一致不算失败
    assert job["consecutive_failures"] == 0 and job["needs_attention"] is False, job
