"""F53 补 主动模型配额探测：假上游回放（成功 / 429 / 401 / 模型问题 / 空响应 / 网络错），不联网、不花真实额度。"""
import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
from starlette.testclient import TestClient

from app import db, security
from app.db import init_db, reset_data
from app.gateway import pool, quota_probe, usage
from app.gateway import server as gw_server


class Stream(httpx.AsyncByteStream):
    def __init__(self, *chunks):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


def frame(payload):
    return ("data: " + json.dumps(payload, ensure_ascii=False) + "\n\n").encode("utf-8")


OK_FRAMES = (frame({"choices": [{"delta": {"content": "hi"}}]}),
             frame({"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 3, "completion_tokens": 1}}),
             b"data: [DONE]\n\n")


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    pool._reset()
    yield
    reset_data()
    pool._reset()


def make_account(alias="WB", platform="workbuddy"):
    cred = {"accessToken": "at-1", "refreshToken": "rt-1", "uid": "u-1", "expiresAt": time.time() + 3600}
    return db.insert("accounts", {"platform": platform, "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(json.dumps(cred)),
                                  "created_at": db.now()})


def wire(monkeypatch, table, seen=None):
    """按请求体里的 model 回不同的假应答。seen 收集发出的请求体（看 max_tokens / stream / model）。"""
    async def handler(request):
        body = json.loads(request.content)
        if seen is not None:
            seen.append(body)
        kind = table.get(body["model"], ("ok",))
        if kind[0] == "ok":
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Stream(*OK_FRAMES))
        if kind[0] == "429":
            return httpx.Response(429, json={"code": "429", "msg": "too many requests"},
                                  headers={"retry-after": str(kind[1])})
        if kind[0] == "401":
            return httpx.Response(401, json={"code": "12153", "msg": "token expired"})
        if kind[0] == "model_problem":
            return httpx.Response(400, json={"code": "11102", "msg": "service info not found"})
        if kind[0] == "empty":
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Stream(b"data: [DONE]\n\n"))
        if kind[0] == "network":
            raise httpx.ConnectError("boom", request=request)
        raise AssertionError(kind)

    monkeypatch.setattr(gw_server, "make_client",
                        lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw))


def test_probe_sends_minimal_request_and_success_clears_model_cooldown(monkeypatch):
    aid = make_account()
    pool.on_upstream_error("workbuddy", aid, 429, retry_after=180, model="hy4")
    assert pool.model_ready(aid, "hy4")[0] is False
    seen = []
    wire(monkeypatch, {"hy4": ("ok",)}, seen)
    out = quota_probe.probe_models_sync(aid, ["hy4"])
    assert out["ok"] is True and out["checked"] == 1 and out["account_id"] == aid and out["pool"] == "workbuddy"
    assert out["results"][0] == {"model": "hy4", "result": "ok", "message": "可用", "http_status": 200}
    assert "1 个可用" in out["message"]
    assert pool.model_ready(aid, "hy4")[0] is True          # 成功只清这个模型
    # 发出去的是一次最小请求：1 个 token、一句 user 消息、模型名就是探的那个
    assert len(seen) == 1 and seen[0]["model"] == "hy4" and seen[0]["max_tokens"] == 1
    assert seen[0]["messages"][-1]["content"] == "hi"
    # 探测不计入网关用量与质量统计
    assert db.scalar("SELECT COUNT(*) FROM gateway_usage") == 0


def test_probe_429_cools_only_that_model_and_keeps_account_ready(monkeypatch):
    aid = make_account()
    wire(monkeypatch, {"m-a": ("429", 120), "m-b": ("ok",)})
    out = quota_probe.probe_models_sync(aid, ["m-a", "m-b"])
    res = {x["model"]: x for x in out["results"]}
    assert res["m-a"]["result"] == "limited" and res["m-a"]["http_status"] == 429
    assert res["m-a"]["retry_after"] == 120
    assert res["m-b"]["result"] == "ok"
    assert pool.account_ready(aid)[0] is True               # 账号本身没被冷却
    assert pool.model_ready(aid, "m-a")[0] is False and pool.model_ready(aid, "m-b")[0] is True
    assert "1 个可用" in out["message"] and "1 个被限流" in out["message"]
    state = pool.account_state(aid)
    assert state["models"]["m-a"]["reason"] == "429" and "until" not in state
    # 429 没给 Retry-After 时照旧按默认 60 秒钳
    wire(monkeypatch, {"m-c": ("429", 0)})
    out = quota_probe.probe_models_sync(aid, ["m-c"])
    assert out["results"][0]["retry_after"] == 60


def test_probe_401_marks_account_expired_and_reports_expired(monkeypatch):
    aid = make_account()
    wire(monkeypatch, {"m-a": ("401",)})
    out = quota_probe.probe_models_sync(aid, ["m-a"])
    assert out["results"][0]["result"] == "expired"
    assert db.one("SELECT status FROM accounts WHERE id = ?", (aid,))["status"] == "expired"
    assert pool.account_ready(aid)[0] is False


def test_probe_model_problem_and_empty_and_network_are_classified(monkeypatch):
    aid = make_account()
    wire(monkeypatch, {"m-a": ("model_problem",)})
    out = quota_probe.probe_models_sync(aid, ["m-a"])
    assert out["results"][0]["result"] == "error"
    assert "service info not found" in out["results"][0]["message"]
    assert pool.account_state(aid) == {}                    # 模型名 / 参数问题不算账号故障

    wire(monkeypatch, {"m-a": ("empty",)})
    out = quota_probe.probe_models_sync(aid, ["m-a"])
    assert out["results"][0]["result"] == "error" and "空内容" in out["results"][0]["message"]
    assert pool.account_ready(aid)[0] is False              # 空响应照正常转发的政策冷却账号

    pool.note_success(aid, "workbuddy")                     # 清掉上一步的账号冷却，再测网络错
    wire(monkeypatch, {"m-a": ("network",)})
    out = quota_probe.probe_models_sync(aid, ["m-a"])
    assert out["results"][0]["result"] == "error" and "连不上上游" in out["results"][0]["message"]
    assert pool.account_state(aid) == {}                    # 连不上不改冷却状态


def test_probe_non_pool_platform_is_rejected(monkeypatch):
    aid = make_account(alias="豆包", platform="doubao")
    with pytest.raises(ValueError, match="不在网关池里"):
        quota_probe.probe_models_sync(aid, ["m"])


def test_default_models_uses_cooling_routes_and_recent_usage(monkeypatch):
    aid = make_account()
    pool.on_upstream_error("workbuddy", aid, 429, retry_after=180, model="cool-model")
    usage.record("workbuddy", "used-model", aid, None, "openai", False, "ok")
    usage.record("workbuddy", "used-model", aid, None, "openai", False, "ok")
    usage.record("trae", "other-pool-model", None, None, "openai", False, "ok")
    # 路由：{"alias": {"pool": "workbuddy", "model": "routed-model"}}
    from app.gateway import config as gw
    gw.update({"gateway_model_routes": {"alias-1": {"pool": "workbuddy", "model": "routed-model"}}})
    models = quota_probe.default_models(aid, "workbuddy")
    assert models == ["cool-model", "routed-model", "used-model"]

    seen = []
    wire(monkeypatch, {m: ("ok",) for m in models}, seen)
    out = quota_probe.probe_models_sync(aid)                # 不传 models → 用默认名单
    assert [r["model"] for r in out["results"]] == ["cool-model", "routed-model", "used-model"]
    assert [b["model"] for b in seen] == ["cool-model", "routed-model", "used-model"]


def test_probe_api_validates_input_and_runs_through_threadpool(monkeypatch):
    from app.main import app
    aid = make_account()
    wire(monkeypatch, {"m-a": ("ok",)})
    with TestClient(app) as c:
        r = c.post(f"/api/gateway/pool-health/{aid}/probe-models", json={"models": ["m-a"]})
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["results"][0]["result"] == "ok" and out["checked"] == 1
        assert c.post(f"/api/gateway/pool-health/{aid}/probe-models", json={"models": "m-a"}).status_code == 422
        assert c.post(f"/api/gateway/pool-health/{aid}/probe-models", json={"models": [1]}).status_code == 422
        assert c.post("/api/gateway/pool-health/9999/probe-models", json={"models": ["m"]}).status_code == 404
        other = make_account(alias="豆包", platform="doubao")
        assert c.post(f"/api/gateway/pool-health/{other}/probe-models", json={"models": ["m"]}).status_code == 422


def test_probe_api_without_models_reports_nothing_to_probe(monkeypatch):
    from app.main import app
    aid = make_account()
    with TestClient(app) as c:
        r = c.post(f"/api/gateway/pool-health/{aid}/probe-models")
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["checked"] == 0 and out["results"] == [] and "没有可探测的模型" in out["message"]
        assert "models" in out["message"]
