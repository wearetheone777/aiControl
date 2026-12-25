"""API 接口契约与响应安全审计 · 条目 2：错误响应体一致性。

真实探针复现（都在隔离工作树内、TestClient 直连）：
1) 未捕获异常（如 /api/tasks/runs.csv?days=999999）→ 500 text/plain "Internal Server Error"，
   非 JSON，前端 apiFetch 拿不到 detail。
2) 参数类型不对导致未捕获异常 → 裸 500 纯文本：
   - POST /api/notify/test {"channel": ["x"]}（unhashable 集合成员）
   - POST /api/login/start {"platform": "badazi", "options": ["x"]}
   - PUT /api/gateway {"gateway_pool_order": 5} / {"gateway_strategy": []}
3) /api/tasks/{id}/run 在校验之后任务被删（LookupError）未捕获 → 裸 500。
4) 未找到路由 / 方法不允许 → Starlette 默认 text/plain（不是 JSON detail）。
5) /api/tasks/runs.csv?days=999999、/api/checkins.csv?days=999999 → 未捕获 OverflowError（500）。

修复目标（只改 api 层 / web.endpoint）：
- 所有 /api 路径的未处理异常返回 JSON {"detail": ...} + 500，日志照旧记录；
- /api 404 / 405 也回 JSON {"detail": ...}；
- 上述参数类型错误统一回 422（json {"detail": ...}）；
- 非法 days/limit/hours 回 422 或钳制，不出现 500。

全部使用临时库，不碰真实 data/。
"""
import json
import os

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import db, web
from app.db import init_db, reset_data
from app.main import app, build_app


@pytest.fixture()
def client():
    init_db()
    with TestClient(app, raise_server_exceptions=False) as c:
        reset_data()
        yield c


def _json(resp):
    assert resp.headers.get("content-type", "").startswith("application/json"), \
        f"{resp.status_code} 非 JSON：{resp.headers.get('content-type')} {resp.text[:120]!r}"
    return resp.json()


def test_unhandled_exception_returns_json_500_and_logs():
    """未捕获异常统一回 JSON {"detail": ...} 500（不再是 text/plain 裸 500），运行日志照旧记录脱敏后的栈。"""
    boom = "/api/__api_contract_boom"

    @web.endpoint(boom, methods=("GET",))
    def _boom(request, body: dict):
        raise RuntimeError("contract boom token=LEAKCHECK_123")

    try:
        init_db()
        with TestClient(build_app(), raise_server_exceptions=False) as c:
            reset_data()
            r = c.get(boom)
            assert r.status_code == 500
            body = _json(r)
            assert "detail" in body and isinstance(body["detail"], str) and body["detail"]
            assert "LEAKCHECK_123" not in r.text and "Traceback" not in r.text
            lines = c.get("/api/runlog", params={"q": "__api_contract_boom"}).json()["lines"]
            assert lines and "RuntimeError" in lines[0]["message"]
    finally:
        web._ROUTES[:] = [route for route in web._ROUTES if route.path != boom]


def test_unknown_api_route_and_method_return_json_detail(client):
    for method, path in (("GET", "/api/definitely-not-a-route"), ("POST", "/api/actions")):
        r = client.request(method, path, json={})
        assert r.status_code in (404, 405), (method, path, r.status_code)
        _json(r)


def test_notify_test_channel_rejects_non_string_channel(client):
    for bad in (["x"], {"a": 1}, 5):
        r = client.post("/api/notify/test", json={"channel": bad})
        assert r.status_code == 422, (bad, r.status_code, r.text)
        _json(r)


def test_login_start_rejects_non_object_options(client):
    r = client.post("/api/login/start", json={"platform": "badazi", "options": ["x"]})
    assert r.status_code == 422, r.text
    _json(r)


def test_gateway_put_rejects_wrong_typed_settings(client):
    for body in ({"gateway_pool_order": 5}, {"gateway_strategy": []},
                 {"gateway_cross_domain": {"a": 1}}):
        r = client.put("/api/gateway", json=body)
        assert r.status_code == 422, (body, r.status_code, r.text)
        _json(r)


def test_run_task_after_delete_is_json_404(client, monkeypatch):
    from app.api import tasks as tasks_api
    from app.services import task_service as ts

    tid = db.insert("tasks", {"name": "将被删", "cron": "0 8 * * *", "enabled": 1,
                              "adapter_actions": "[]", "created_at": db.now()})

    def gone(task_id: int, **kwargs):
        raise LookupError(f"task gone: {task_id}")

    monkeypatch.setattr(tasks_api, "run_task", gone)
    r = client.post(f"/api/tasks/{tid}/run")
    assert r.status_code == 404, r.text
    body = _json(r)
    assert "detail" in body


def test_csv_days_out_of_range_rejected_not_500(client):
    for path in ("/api/tasks/runs.csv", "/api/checkins.csv", "/api/credits/ledger.csv"):
        r = client.get(path, params={"days": 999999})
        assert r.status_code == 422, (path, r.status_code, r.text[:120])
        _json(r)
        ok = client.get(path, params={"days": 7})
        assert ok.status_code == 200


def test_runlog_hours_out_of_range_rejected(client):
    for bad in ("-1", "999999", "abc", "1.5"):
        r = client.get("/api/runlog", params={"hours": bad})
        assert r.status_code == 422, (bad, r.status_code, r.text[:120])
        _json(r)
    assert client.get("/api/runlog", params={"hours": 24}).status_code == 200
