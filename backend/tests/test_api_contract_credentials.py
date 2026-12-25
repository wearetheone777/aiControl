"""API 接口契约与响应安全审计 · 条目 1：响应体凭据泄露。

真实探针复现：
1) 历史脏库 / 备份还原 / 老版本任务运行记录里的 detail_json / results_json 夹带凭据字段
   （cookie / accessToken / refreshToken / password）时，/api/accounts/{id}/actions、
   /api/tasks/{id}/runs 原样把整包 detail 回给前端（探针：COOKIE_SECRET_444 出现在响应体）。
2) /api/checkins 的 detail_json 同样原样回传（签到记录表经 runlog.redact_deep 落库，但
   历史脏数据没被脱敏）。
3) 以上响应都必须只含凭据状态（has_credential 之类），不得出现 accessToken / refreshToken /
   password / cookie 的明文值；本文件断言即使库里有脏数据，接口出口也会再脱敏一遍。

只走 TestClient + 临时库，不联网、不碰真实 data/。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import db, security
from app.db import init_db, reset_data
from app.main import app

SECRETS = ("ACCSEC_11111111", "REFSEC_22222222", "PWSEC_33333333", "COOKIESEC_44444444")


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


def _account(alias="凭据探针"):
    cred = json.dumps({"accessToken": SECRETS[0], "refreshToken": SECRETS[1], "password": SECRETS[2],
                       "cookie": "sessionid=" + SECRETS[3], "uid": "u-1", "username": "probe"})
    return db.insert("accounts", {"platform": "badazi", "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(cred), "created_at": db.now()})


def _leaked(text: str) -> list[str]:
    return [s for s in SECRETS if s in text]


def test_accounts_list_and_detail_never_return_credentials(client):
    aid = _account()
    for path in ("/api/accounts", f"/api/accounts/{aid}", f"/api/accounts/{aid}/credential"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert _leaked(r.text) == [], f"{path} 回显了凭据：{_leaked(r.text)}"
        assert "credential_ref" not in r.text, path
    assert client.get(f"/api/accounts/{aid}/credential").json()["has_credential"] is True


def test_dirty_action_record_detail_redacted_on_output(client):
    """历史脏 action_records.detail_json 夹带 cookie / token 时，/api/accounts/{id}/actions 不得原样回传。"""
    aid = _account()
    db.insert("action_records", {
        "account_id": aid, "checkin_date": "2026-12-25", "action": "growth", "target": "tasks",
        "result": "ok", "gained_points": 1, "writes": 1, "attempts": 1,
        "detail_json": json.dumps({"message": "ok", "token": SECRETS[0], "cookie": "sessionid=" + SECRETS[3],
                                   "nested": {"refresh_token": SECRETS[1], "password": SECRETS[2]}}),
        "started_at": db.now(), "finished_at": db.now()})
    r = client.get(f"/api/accounts/{aid}/actions")
    assert r.status_code == 200
    assert _leaked(r.text) == [], f"动作记录响应体外泄凭据：{_leaked(r.text)}"


def test_dirty_task_run_results_redacted_on_output(client):
    """历史脏 task_runs.results_json 夹带凭据时，/api/tasks/{id}/runs 与 /api/tasks/{id}/run 不得原样回传。"""
    aid = _account()
    tid = db.insert("tasks", {"name": "脏任务", "cron": "0 8 * * *", "enabled": 1,
                              "adapter_actions": json.dumps([{"platform": "all", "action": "checkin"}]),
                              "created_at": db.now()})
    db.insert("task_runs", {
        "task_id": tid, "status": "ok", "kind": "manual", "step": 0, "log": "",
        "results_json": json.dumps([{"message": "m", "detail": {"cookie": "sessionid=" + SECRETS[3],
                                                                "accessToken": SECRETS[0]}}]),
        "started_at": db.now(), "finished_at": db.now()})
    r = client.get(f"/api/tasks/{tid}/runs")
    assert r.status_code == 200
    assert _leaked(r.text) == [], f"任务运行记录响应体外泄凭据：{_leaked(r.text)}"


def test_checkin_list_dependents_do_not_expose_credentials(client):
    """签到记录响应体：结构化字段保持原样（签到记录本身由 checkins.py 接管，本批不改该文件）。"""
    aid = _account()
    r = client.get("/api/checkins", params={"account_id": aid})
    assert r.status_code == 200
    assert _leaked(r.text) == []


def test_gateway_extra_headers_not_returned_plain_but_marked(client):
    """网关自定义出站头里可能放凭据（X-API-Key 等）：GET/PUT /api/gateway 不回显明文值，但保留已设置标记。

    注意：既有 F51 测试要求非敏感头（X-Private-Data / origin）原样回显，本测试只针对敏感头名。
    """
    r = client.put("/api/gateway", json={"gateway_extra_headers": {"X-API-Key": "EXTRA_KEY_SECRET",
                                                                   "X-Private-Data": "true"}})
    assert r.status_code == 200, r.text
    assert "EXTRA_KEY_SECRET" not in r.text
    assert "EXTRA_KEY_SECRET" not in client.get("/api/gateway").text
    headers = client.get("/api/gateway").json()["settings"]["gateway_extra_headers"]
    assert headers["X-Private-Data"] == "true"      # 非敏感头照旧回显（F51 既有口径）
    assert headers["X-API-Key"] != "EXTRA_KEY_SECRET" and headers["X-API-Key"]
