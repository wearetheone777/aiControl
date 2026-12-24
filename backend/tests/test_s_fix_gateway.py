"""批次 C：网关换号预算与跨池选号循环（F-36）。纯内存 monkeypatch，不联网、不碰真实账号。"""
import asyncio
import os
from types import SimpleNamespace

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

from starlette.requests import Request  # noqa: E402
from starlette.responses import JSONResponse  # noqa: E402

from app.gateway import config as gw  # noqa: E402
from app.gateway import server as gw_server  # noqa: E402


def _req():
    scope = {"type": "http", "headers": [(b"authorization", b"Bearer test")], "client": ("127.0.0.1", 1),
             "method": "POST", "path": "/gateway/v1/chat/completions"}

    async def receive():
        return {"type": "http.request", "body": b'{"model":"m","messages":[{"role":"user","content":"hi"}]}', "more_body": False}

    return Request(scope, receive)


def _run_dispatch(monkeypatch, *, pools_order, picks_by_pool, attempt_fn, max_switches=1, acquire_ok=True):
    monkeypatch.setattr(gw, "get", lambda k, d=None: max_switches if k == "gateway_max_switches" else (["p1", "p2"] if k == "gateway_pool_order" else None))
    monkeypatch.setattr(gw_server, "authorize", lambda r: None)
    monkeypatch.setattr(gw_server.keys, "allows_model", lambda *a: True)
    monkeypatch.setattr(gw_server.keys, "allows_pool", lambda *a: True)
    monkeypatch.setattr(gw_server, "pool_order", lambda req, key: list(pools_order))
    monkeypatch.setattr(gw_server.pool, "pool_ready", lambda name: (True, 0))
    monkeypatch.setattr(gw_server.upstreams, "available_pools", lambda: list(pools_order))
    monkeypatch.setattr(gw_server.upstreams, "get", lambda name: SimpleNamespace(name=name))
    seq = {p: list(v) for p, v in picks_by_pool.items()}
    picked_log = []

    def fake_pick(p, key, model, sk):
        q = seq.get(p) or []
        item = q.pop(0) if q else None
        picked_log.append((p, item["id"] if item else None))
        return item

    monkeypatch.setattr(gw_server.pool, "pick", fake_pick)
    monkeypatch.setattr(gw_server.pool, "acquire", lambda aid: acquire_ok)
    monkeypatch.setattr(gw_server.pool, "release", lambda aid: None, raising=False)
    monkeypatch.setattr(gw_server, "_attempt", attempt_fn)
    return asyncio.run(gw_server._dispatch_traced(_req(), "openai", "trace123")), picked_log


def test_f36_repeated_pick_does_not_abandon_remaining_pool_candidates(monkeypatch):
    # pool.pick 第一轮返回已试过的 101（如粘滞候选仍在），池内其实还有健康的 102 没被尝试，不应直接 break 放弃整池
    calls = []

    async def attempt(upstream, name, aid, req, protocol, key):
        calls.append(aid)
        return {"response": None, "message": f"fail {aid}", "status": 502}

    # p1 有 101、102，预算 max_switches=2：第二次 pick 又返回 101，循环应立即排除/重选或推进到 102，不能直接把 p1 当没号放弃
    monkeypatch.setattr(gw_server.pool, "release", lambda aid: None, raising=False)
    resp, log = _run_dispatch(
        monkeypatch, pools_order=["p1"],
        picks_by_pool={"p1": [{"id": 101}, {"id": 101}, {"id": 102}]},
        attempt_fn=attempt, max_switches=2)
    # 旧实现：tried=[101]，第二次 pick 到 101 -> break 整池 -> 只调了一次 101 就 503
    assert 102 in calls  # 预算 max_switches=2 尚未用完，不能因重复选中 101 就放弃池内其他账号


def test_f36_global_switch_budget_bounds_total_attempts_across_pools(monkeypatch):
    calls = []

    async def attempt(upstream, name, aid, req, protocol, key):
        calls.append((name, aid))
        return {"response": None, "message": "fail", "status": 502}

    # 全局预算 max_switches=1 -> attempts=2：跨两个池总共最多尝试 2 个账号（不因池数放大）
    resp, log = _run_dispatch(
        monkeypatch, pools_order=["p1", "p2"],
        picks_by_pool={"p1": [{"id": 101}, {"id": 102}, {"id": 103}],
                       "p2": [{"id": 201}, {"id": 202}]},
        attempt_fn=attempt, max_switches=1)
    assert len(calls) == 2

    # 首池无候选（不消耗预算）时，第二池仍然会被尝试
    calls.clear()
    resp2, log2 = _run_dispatch(
        monkeypatch, pools_order=["p1", "p2"],
        picks_by_pool={"p1": [], "p2": [{"id": 201}]},
        attempt_fn=attempt, max_switches=1)
    assert calls == [("p2", 201)]
