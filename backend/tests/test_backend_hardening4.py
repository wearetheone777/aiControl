"""后端健壮性加固批次四（2026-12-25）：任务状态机 / 批量签到部分失败 / 脏日期读路径 / 错误体凭据脱敏。

四个独立条目（每个先探针复现，再锁回归）：
1) F150 run_task 遇到非预期异常时把 task_runs 收尾成 failed（不再永久 running）；
2) F151 POST /api/checkins/run 单个账号异常不再拖垮整批（逐账号隔离，返回 failed 项）；
3) F152 account_overview 遇到脏 checkin_date 不再 500（回落本地连续天数）；
4) F153 只读平台接口失败时的错误体经 runlog.redact，不再回显 access_token / Bearer 等凭据。
全部使用临时数据目录，不碰真实 data/。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import config, db
from app.db import init_db, reset_data
from app.main import app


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


def _acct(platform="trae", alias="号", status="active", cred=""):
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": status,
                                  "credential_ref": cred, "created_at": db.now()})


# ---------------------------------------------------------------- F152：脏日期读路径
def test_account_overview_survives_malformed_checkin_date():
    aid = _acct(alias="脏日期号")
    with db.tx() as c:
        c.execute("INSERT INTO checkin_records (account_id,checkin_date,result,gained_points,points_before,"
                  "points_after,streak_days,attempts,code,started_at,finished_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (aid, "2026-13-40", "ok", 10, 0, 10, 5, 1, "", "2026-12-25 08:00:00", "2026-12-25 08:00:00"))
    with TestClient(app) as client:
        r = client.get("/api/accounts")
        assert r.status_code == 200, r.text
        assert any(a["id"] == aid for a in r.json())
        d = client.get(f"/api/accounts/{aid}")
        assert d.status_code == 200, d.text
        # 脏日期无法据以采用上报连签，回落本地连续天数（无有效记录=0）
        assert d.json()["streak_days"] == 0


# ---------------------------------------------------------------- F151：批量签到逐账号隔离
def test_batch_checkin_isolates_single_account_failure(monkeypatch):
    from app.services import checkin_service as cs
    ids = [_acct(alias=f"b{i}") for i in range(3)]
    monkeypatch.setattr(cs, "jitter", lambda *a, **k: None)

    def fake(aid, **kw):
        if aid == ids[1]:
            raise RuntimeError("adapter init boom")
        return {"account_id": aid, "alias": "", "platform": "trae", "result": "ok", "gained_points": 1}
    monkeypatch.setattr(cs, "run_checkin", fake)
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.post("/api/checkins/run", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["data"]) == 3
    failed = [x for x in body["data"] if x.get("result") == "failed"]
    assert len(failed) == 1


# ---------------------------------------------------------------- F150：任务异常收尾
def test_task_run_finalizes_as_failed_not_stuck_running(monkeypatch):
    from app.services import task_service as ts
    from app.services import checkin_service as cs
    tid = db.insert("tasks", {"name": "探针任务", "cron": "0 8 * * *",
                              "adapter_actions": json.dumps([{"action": "expire_check", "platform": "all"}]),
                              "options_json": "{}", "enabled": 1, "created_at": db.now(), "owner_id": 0})
    monkeypatch.setattr(cs, "check_expiries", lambda **k: (_ for _ in ()).throw(RuntimeError("expire boom")))
    with pytest.raises(RuntimeError):
        ts.run_task(tid)
    row = db.one("SELECT status, finished_at FROM task_runs WHERE task_id = ? ORDER BY id DESC LIMIT 1", (tid,))
    assert row is not None
    assert row["status"] == "failed", row["status"]
    assert row["finished_at"] is not None


# ---------------------------------------------------------------- F153：错误体脱敏
def test_read_endpoint_error_body_redacts_credentials(monkeypatch):
    from app.services import channel_service
    aid = _acct(alias="泄漏号")
    secret = "abcdEFGH1234567890abcdefXYZ"

    class Bad:
        channel = "http"
        def campaigns(self):
            raise RuntimeError(f"GET https://api.example/x?access_token={secret} failed")
        def community_status(self):
            raise RuntimeError(f"Authorization: Bearer {secret}")

    monkeypatch.setattr(channel_service, "http_adapter", lambda row: Bad())
    with TestClient(app) as client:
        r = client.get(f"/api/accounts/{aid}/campaigns")
        assert r.status_code == 502, r.text
        assert secret not in r.text, r.text
        assert "***" in r.text
        c = client.get(f"/api/accounts/{aid}/community")
        assert c.status_code == 502, c.text
        assert secret not in c.text, c.text
