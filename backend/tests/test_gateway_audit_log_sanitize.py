"""网关与凭据链路审计 · 条目 3：网关日志的敏感信息与可诊断性。

完整本地回放（FakeClient 替身 httpx）+ runlog 落盘：验证
  · gateway_usage 行不含 Authorization / Cookie / 私密消息正文 / 凭据
  · runlog 内存缓冲与磁盘文件不含上述敏感串，且含一条网关请求摘要（trace / 协议 / 模型 / 状态 / 耗时 / 池）
  · 被拒的 400 请求也写摘要，便于定位
  · usage.logs 的日志项带 http_status 派生字段（错误码是纯数字时为该数字）
"""
import json
import os
import time

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest
from starlette.testclient import TestClient

from app import db, security
from app.db import init_db, reset_data
from app.gateway import config as gw
from app.gateway import keys, pool, usage
from app.gateway import server as gw_server
from app.main import app
from app.services import runlog


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    pool._reset()
    yield
    reset_data()
    pool._reset()


def _cred(token="at-secret-1234567890abcdef"):
    return json.dumps({"accessToken": token, "refreshToken": "rt-secret-9876543210abcdef", "uid": "u-10002000",
                       "domain": "www.codebuddy.cn", "expiresAt": time.time() + 3600})


def account(alias="探针号"):
    return db.insert("accounts", {"platform": "workbuddy", "alias": alias, "status": "active",
                                  "credential_ref": security.encrypt(_cred()), "created_at": db.now()})


def sse(chunk="好"):
    return ['data: ' + json.dumps({"choices": [{"delta": {"content": chunk}, "finish_reason": None}]}),
            'data: ' + json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
            "data: [DONE]"]


class FakeStream:
    def __init__(self, lines, status=200):
        self.lines, self.status_code, self.headers = lines, status, {}

    async def aiter_lines(self):
        for line in self.lines:
            yield line

    async def aread(self):
        return b'{"error":"boom"}'


class FakeClient:
    calls, responses = [], []

    def __init__(self, *a, **k):
        pass

    def stream(self, method, url, headers=None, json=None):
        self.request = {"url": url, "headers": headers or {}, "body": json}
        return self

    async def __aenter__(self):
        FakeClient.calls.append(self.request)
        return FakeClient.responses.pop(0) if len(FakeClient.responses) > 1 else FakeClient.responses[0]

    async def __aexit__(self, *x):
        return False

    async def aclose(self):
        return None


@pytest.fixture()
def gateway_on(monkeypatch):
    FakeClient.calls, FakeClient.responses = [], [FakeStream(sse("好"))]
    monkeypatch.setattr(gw_server.httpx, "AsyncClient", FakeClient)
    with TestClient(app) as c:
        reset_data()
        pool._reset()
        gw.update({"gateway_enabled": True})
        yield c


def body(text="我的私密内容是 TOP-SECRET-PRIVATE-TEXT", **over):
    return {"model": "wb-pro", "messages": [{"role": "user", "content": text}], **over}


# ---------------------------------------------------------------- 请求日志不含凭据 / 私密内容
def test_gateway_usage_row_never_holds_authorization_cookie_or_message_body(gateway_on):
    account()
    _kid, secret = keys.generate("审计 Key", "master")
    r = gateway_on.post("/gateway/v1/chat/completions",
                        headers={"Authorization": "Bearer " + secret, "Cookie": "sid=cookie-secret-xyz"},
                        json=body())
    assert r.status_code == 200
    row = db.one("SELECT * FROM gateway_usage ORDER BY id DESC LIMIT 1")
    dump = json.dumps(dict(row), ensure_ascii=False, default=str)
    assert secret not in dump
    assert "cookie-secret-xyz" not in dump
    assert "TOP-SECRET-PRIVATE-TEXT" not in dump
    assert "at-secret-1234567890abcdef" not in dump
    assert "rt-secret-9876543210abcdef" not in dump


def test_runlog_memory_and_disk_never_hold_gateway_secrets(gateway_on):
    account()
    _kid, secret = keys.generate("审计 Key 2", "master")
    r = gateway_on.post("/gateway/v1/chat/completions",
                        headers={"Authorization": "Bearer " + secret, "Cookie": "sid=cookie-secret-xyz"},
                        json=body())
    assert r.status_code == 200
    entries = runlog.read(q="gateway", limit=200)["lines"]
    blob = "\n".join(e["message"] for e in entries)
    for needle in (secret, "cookie-secret-xyz", "TOP-SECRET-PRIVATE-TEXT", "at-secret-1234567890abcdef"):
        assert needle not in blob, needle
    # 磁盘上的 run.log 同样不含（内存缓冲来自同一 formatter，双保险）
    text = runlog.log_file().read_text(encoding="utf-8") if runlog.log_file().is_file() else ""
    for needle in (secret, "cookie-secret-xyz", "TOP-SECRET-PRIVATE-TEXT"):
        assert needle not in text, needle


# ---------------------------------------------------------------- 可诊断性：摘要字段齐全
def test_gateway_writes_diagnostic_summary_with_trace_status_ms_pool(gateway_on):
    account()
    r = gateway_on.post("/gateway/v1/chat/completions", json=body())
    assert r.status_code == 200
    trace = r.headers.get("X-AIC-Trace")
    lines = [e["message"] for e in runlog.read(q="gateway", limit=200)["lines"] if e["source"] == "gateway"]
    assert lines, "网关请求未写任何运行日志摘要"
    summary = lines[-1]
    assert trace and trace in summary
    assert "200" in summary
    assert "wb-pro" in summary
    assert "workbuddy" in summary
    assert "ms=" in summary


def test_rejected_request_also_writes_summary_without_echoing_bad_input(gateway_on):
    """被 400 拒掉的请求同样留一条摘要（trace + 状态），但不回显请求体 / 凭据。"""
    _kid, secret = keys.generate("审计 Key 3", "master")
    r = gateway_on.post("/gateway/v1/chat/completions",
                        headers={"Authorization": "Bearer " + secret},
                        json=body(max_tokens=-5))
    assert r.status_code == 400
    trace = r.headers.get("X-AIC-Trace")
    lines = [e["message"] for e in runlog.read(q="gateway", limit=200)["lines"] if e["source"] == "gateway"]
    matched = [m for m in lines if trace and trace in m]
    assert matched, "400 被拒请求未写摘要"
    assert "400" in matched[-1]
    assert "sk-BADHEADER" not in matched[-1]
    assert "TOP-SECRET-PRIVATE-TEXT" not in matched[-1]


# ---------------------------------------------------------------- 日志项 http_status 派生字段
def test_log_item_exposes_http_status_derived_from_numeric_code():
    a = db.insert("accounts", {"platform": "workbuddy", "alias": "号", "status": "active",
                               "credential_ref": security.encrypt(_cred()), "created_at": db.now()})
    usage.record("workbuddy", "wb-pro", a, None, "openai", False, "failed", code="429", error="rate limited")
    usage.record("workbuddy", "wb-pro", a, None, "openai", False, "ok")
    items = usage.logs()["items"]
    assert items[0]["http_status"] == 0          # ok 行没有数字 code
    assert items[1]["http_status"] == 429        # 纯数字错误码直接拿来当 http_status


# ---------------------------------------------------------------- model 脱敏（usage 层）
def test_usage_redacts_model_that_looks_like_a_secret():
    usage.record("workbuddy", "sk-LEAKMODEL-abcdefghijklmnopqrstuvwxyz0123456789", None, None,
                 "openai", False, "failed", code="400", error="x")
    row = db.one("SELECT model FROM gateway_usage ORDER BY id DESC LIMIT 1")
    assert row["model"] == "***"
