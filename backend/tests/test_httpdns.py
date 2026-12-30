"""F43 补 HTTPDNS（DoH）：域名先用 DoH 解析成 IP 再按 IP 建连，Host 头与 SNI 仍是原域名。

全部是本地回放：DoH 端点用 httpx.MockTransport 模拟，不打真实网络、不碰用户数据目录。
"""
import json
import threading
import time

import httpx
import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.adapters.http import JsonClient
from app.db import init_db, reset_data
from app.gateway import config as gw
from app.gateway import pool
from app.gateway import server as gw_server
from app.main import app
from app.services import httpdns
from app.services import settings as st

EP = "https://223.5.5.5/resolve"
WB_CRED = {"accessToken": "at-1", "refreshToken": "rt-1", "uid": "u-10002000", "domain": "www.codebuddy.cn",
           "expiresAt": time.time() + 3600}


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(config, "SECRET_KEY_PATH", tmp_path / "data" / ".secret.key")
    security._fernet.cache_clear()
    monkeypatch.setattr(httpdns, "TRANSPORT", None)
    init_db()
    reset_data()
    httpdns.clear_cache()
    yield
    httpdns.clear_cache()
    reset_data()
    security._fernet.cache_clear()


def _doh_transport(answer_by_host=None):
    """本地假 DoH：按 name 查表回 A 记录；没登记的主机回 Status 0 空 Answer。"""
    table = answer_by_host or {}

    def handler(request: httpx.Request) -> httpx.Response:
        name = request.url.params.get("name", "")
        ips = table.get(name) or []
        return httpx.Response(200, json={"Status": 0, "Answer": [
            {"name": name, "type": 1, "TTL": 600, "data": ip} for ip in ips]})

    return httpx.MockTransport(handler)


# ---------------------------------------------------------------- 解析与缓存
def test_parse_answer_keeps_only_matching_family_and_takes_min_ttl():
    payload = {"Status": 0, "Answer": [
        {"name": "a.example", "type": 5, "TTL": 60, "data": "cname.example."},
        {"name": "a.example", "type": 1, "TTL": 120, "data": "203.0.113.9"},
        {"name": "a.example", "type": 1, "TTL": 45, "data": "203.0.113.10"},
        {"name": "a.example", "type": 1, "TTL": 60, "data": "203.0.113.9"},
        {"name": "a.example", "type": 1, "TTL": 60, "data": "2001:db8::1"},
        {"name": "a.example", "type": 1, "TTL": 60, "data": "not-an-ip"},
    ]}
    ips, ttl = httpdns.parse_answer(payload, "A")
    assert ips == ["203.0.113.9", "203.0.113.10"] and ttl == 45.0
    payload6 = {"Status": 0, "Answer": [{"type": 28, "TTL": 300, "data": "2001:db8::1"},
                                        {"type": 1, "TTL": 30, "data": "203.0.113.9"}]}
    assert httpdns.parse_answer(payload6, "AAAA") == (["2001:db8::1"], 300.0)
    assert httpdns.parse_answer({"Status": 3, "Answer": [{"type": 1, "TTL": 30, "data": "203.0.113.9"}]}, "A") == ([], 0.0)
    assert httpdns.parse_answer(None, "A") == ([], 0.0)
    assert httpdns.parse_answer({"Status": 0, "Answer": "bad"}, "A") == ([], 0.0)


def test_resolve_prefers_ipv4_and_falls_back_to_ipv6():
    calls = []

    def v4_v6(ep, host, rtype):
        calls.append(rtype)
        return {"A": (["203.0.113.9"], 600), "AAAA": (["2001:db8::1"], 600)}[rtype]

    assert httpdns.resolve("a.example", fam="auto", ep=EP, now=0, query_fn=v4_v6) == ["203.0.113.9"]
    assert calls == ["A"]              # 有 A 就不再问 AAAA
    calls.clear()

    def v6_only(ep, host, rtype):
        calls.append(rtype)
        return ([], 60) if rtype == "A" else (["2001:db8::1"], 60)

    assert httpdns.resolve("a6.example", fam="auto", ep=EP, now=0, query_fn=v6_only) == ["2001:db8::1"]
    assert calls == ["A", "AAAA"]
    calls.clear()
    assert httpdns.resolve("a6b.example", fam="v6", ep=EP, now=0, query_fn=v6_only) == ["2001:db8::1"]
    assert calls == ["AAAA"]           # v6 只问 AAAA
    assert httpdns.resolve("v4.example", fam="v4", ep=EP, now=0, query_fn=v4_v6) == ["203.0.113.9"]


def test_resolve_caches_answers_by_ttl_with_clamps():
    calls = []

    def q(ep, host, rtype):
        calls.append((host, rtype))
        return (["203.0.113.9"], 600)

    assert httpdns.resolve("a.example", fam="v4", ep=EP, now=1000, query_fn=q) == ["203.0.113.9"]
    assert httpdns.resolve("a.example", fam="v4", ep=EP, now=1599, query_fn=q) == ["203.0.113.9"]
    assert len(calls) == 1             # TTL 内直接用缓存
    assert httpdns.resolve("a.example", fam="v4", ep=EP, now=1600, query_fn=q) == ["203.0.113.9"]
    assert len(calls) == 2             # 到点重新解析
    # TTL 5 秒夹到下限 30 秒：29 秒后还在缓存里，31 秒后过期
    calls.clear()
    q2 = lambda ep, host, rtype: (["203.0.113.10"], 5)  # noqa: E731
    assert httpdns.resolve("short.example", fam="v4", ep=EP, now=0, query_fn=q2) == ["203.0.113.10"]
    assert httpdns.resolve("short.example", fam="v4", ep=EP, now=29, query_fn=q2) == ["203.0.113.10"]
    assert len(calls) == 0
    assert httpdns.resolve("short.example", fam="v4", ep=EP, now=31, query_fn=q2) == ["203.0.113.10"]
    # TTL 上限 1 小时
    big = lambda ep, host, rtype: (["203.0.113.11"], 10 ** 6)  # noqa: E731
    assert httpdns.resolve("big.example", fam="v4", ep=EP, now=0, query_fn=big) == ["203.0.113.11"]
    assert httpdns.resolve("big.example", fam="v4", ep=EP, now=3599, query_fn=lambda *a: (["203.0.113.99"], 600)) \
        == ["203.0.113.11"]
    assert httpdns.resolve("big.example", fam="v4", ep=EP, now=3600, query_fn=lambda *a: (["203.0.113.99"], 600)) \
        == ["203.0.113.99"]


def test_resolve_caches_failures_briefly_and_never_tries_second_type_after_doh_error():
    calls = []

    def broken(ep, host, rtype):
        calls.append(rtype)
        return None

    assert httpdns.resolve("x.example", fam="auto", ep=EP, now=100, query_fn=broken) == []
    assert calls == ["A"]              # DoH 本身不可用：不再问 AAAA，省一次超时
    assert httpdns.resolve("x.example", fam="auto", ep=EP, now=110, query_fn=broken) == []
    assert calls == ["A"]              # 失败结果缓存 30 秒
    httpdns.resolve("x.example", fam="auto", ep=EP, now=131, query_fn=broken)
    assert calls == ["A", "A"]


def test_multiple_doh_endpoints_race_and_take_the_fastest_answer():
    slow, fast = "https://slow.example/resolve", "https://fast.example/resolve"
    started = []
    both = threading.Event()
    lock = threading.Lock()

    def q(one, host, rtype):
        with lock:
            started.append(one)
            if len(started) == 2:
                both.set()
        both.wait(2.0)          # 两个线程都开始了才继续，证明是并发问的
        if one == slow:
            time.sleep(0.8)
            return (["203.0.113.2"], 600)
        return (["203.0.113.1"], 300)

    t0 = time.time()
    ips = httpdns.resolve("race.example", fam="v4", ep=f"{slow},{fast}", now=0, query_fn=q)
    elapsed = time.time() - t0
    assert ips == ["203.0.113.1"]
    assert set(started) == {slow, fast}
    assert elapsed < 0.6          # 没等慢端点：先返回的有效响应生效


def test_multiple_doh_endpoints_fall_back_when_one_is_down_and_cache_all_fail():
    down, ok = "https://down.example/resolve", "https://ok.example/resolve"
    seen = []

    def q(one, host, rtype):
        seen.append(one)
        return None if one == down else (["203.0.113.7"], 120)

    ep = f"{down},{ok}"
    assert httpdns.resolve("fb.example", fam="v4", ep=ep, now=0, query_fn=q) == ["203.0.113.7"]
    assert set(seen) == {down, ok}     # 一个端点挂了，另一个的答案照样用上
    # 所有端点都挂：返回空并缓存失败 30 秒，期间不再白问
    calls = []
    dead = lambda one, host, rtype: calls.append(one) or None  # noqa: E731
    assert httpdns.resolve("dead.example", fam="auto", ep=ep, now=100, query_fn=dead) == []
    assert set(calls) == {down, ok}
    assert httpdns.resolve("dead.example", fam="auto", ep=ep, now=110, query_fn=dead) == []
    assert len(calls) == 2


def test_race_ignores_fast_empty_or_error_endpoint_and_takes_slow_healthy_answer(monkeypatch):
    empty_ep, error_ep, slow_ep = ("https://empty.example/resolve", "https://bad.example/resolve",
                                   "https://slow.example/resolve")
    hit = []

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        hit.append(host)
        if host == "empty.example":
            return httpx.Response(200, json={"Status": 0, "Answer": []})          # 200 + Status 0 但没记录
        if host == "bad.example":
            return httpx.Response(200, json={"Status": 2, "Answer": []})          # Status 非 0
        time.sleep(0.3)
        return httpx.Response(200, json={"Status": 0, "Answer": [
            {"type": 1, "TTL": 600, "data": "203.0.113.5"}]})

    monkeypatch.setattr(httpdns, "TRANSPORT", httpx.MockTransport(handler))
    # 快速空端点 / 快速错误端点都不能抢先胜出，也不能把慢一点但健康的端点挡掉
    assert httpdns.resolve("good.example", fam="v4", ep=f"{empty_ep},{error_ep},{slow_ep}", now=0) \
        == ["203.0.113.5"]
    assert set(hit) == {"empty.example", "bad.example", "slow.example"}
    # 单端点：Status 非 0 按失败（ask 返回 None）；空答案是「查到了但没记录」，两者分开
    assert httpdns.ask(error_ep, "good.example", "A") is None
    assert httpdns.ask(empty_ep, "good.example", "A") == ([], 0.0)


def test_race_all_empty_answers_cache_failure_briefly():
    calls = []

    def q(one, host, rtype):
        calls.append((one, rtype))
        return ([], 0.0)

    ep = "https://a.example/resolve,https://b.example/resolve"
    assert httpdns.resolve("no-rec.example", fam="auto", ep=ep, now=100, query_fn=q) == []
    assert sorted(r for _, r in calls) == ["A", "A", "AAAA", "AAAA"]   # 没 A 记录：auto 继续问 AAAA
    assert len(calls) == 4
    assert httpdns.resolve("no-rec.example", fam="auto", ep=ep, now=120, query_fn=q) == []
    assert len(calls) == 4                               # 空结果照旧按失败缓存 30 秒
    assert httpdns.resolve("no-rec.example", fam="auto", ep=ep, now=131, query_fn=q) == []
    assert len(calls) == 8


def test_ask_reads_the_json_api_and_maps_failures_to_none(monkeypatch):
    seen = []

    def handler(request):
        seen.append((str(request.url), request.headers.get("accept")))
        return httpx.Response(200, json={"Status": 0, "Answer": [{"type": 1, "TTL": 90, "data": "203.0.113.9"}]})

    monkeypatch.setattr(httpdns, "TRANSPORT", httpx.MockTransport(handler))
    assert httpdns.ask(EP, "api.example", "A") == (["203.0.113.9"], 90.0)
    assert seen == [(EP + "?name=api.example&type=A", "application/dns-json")]
    for response in (httpx.Response(500, text="oops"), httpx.Response(200, text="not json")):
        monkeypatch.setattr(httpdns, "TRANSPORT", httpx.MockTransport(lambda r, resp=response: resp))
        assert httpdns.ask(EP, "api.example", "A") is None


# ---------------------------------------------------------------- URL 改写
def test_rewrite_is_noop_when_disabled_or_proxied_or_not_a_domain():
    calls = []

    def q(ep, host, rtype):
        calls.append(host)
        return (["203.0.113.9"], 600)

    assert httpdns.rewrite("https://a.example/x", {"X": "1"}, query_fn=q) == ("https://a.example/x", {"X": "1"}, {})
    assert calls == [] and httpdns.enabled() is False
    st.update({"httpdns_enabled": True, "httpdns_endpoint": EP})
    assert httpdns.rewrite("https://a.example/x", use_proxy=True, query_fn=q)[0] == "https://a.example/x"
    assert httpdns.rewrite("https://203.0.113.7/x", query_fn=q)[0] == "https://203.0.113.7/x"
    assert httpdns.rewrite("http://localhost:8000/x", query_fn=q)[0] == "http://localhost:8000/x"
    assert calls == []
    # 解析不到（DoH 空结果）也原样返回
    assert httpdns.rewrite("https://a.example/x", query_fn=lambda *a: ([], 0)) == ("https://a.example/x", {}, {})


def test_rewrite_swaps_host_and_keeps_host_header_and_sni():
    st.update({"httpdns_enabled": True, "httpdns_endpoint": EP})
    one = lambda *a: (["203.0.113.9"], 600)  # noqa: E731
    url, headers, ext = httpdns.rewrite("https://copilot.tencent.com/sash/api?x=1", {"Authorization": "Bearer t"},
                                        fam="v4", ep=EP, now=0, query_fn=one)
    assert url == "https://203.0.113.9/sash/api?x=1"
    assert headers == {"Authorization": "Bearer t", "Host": "copilot.tencent.com"}
    assert ext == {"sni_hostname": "copilot.tencent.com"}
    # 非默认端口：URL 和 Host 头都带端口
    url, headers, _ext = httpdns.rewrite("https://copilot.tencent.com:8443/x", fam="v4", ep=EP, now=0, query_fn=one)
    assert url == "https://203.0.113.9:8443/x" and headers["Host"] == "copilot.tencent.com:8443"
    # 显式写 443 的 URL：URL 上不保留默认端口，Host 头也不带（和 httpx 自己生成的一致）
    url, headers, _ext = httpdns.rewrite("https://copilot.tencent.com:443/x", fam="v4", ep=EP, now=0, query_fn=one)
    assert url == "https://203.0.113.9/x" and headers["Host"] == "copilot.tencent.com"
    # IPv6：URL 里加方括号，Host 头与 SNI 仍是原域名
    six = lambda *a: (["2001:db8::1"], 600)  # noqa: E731
    url, headers, ext = httpdns.rewrite("https://v6.example/x", fam="v6", ep=EP, now=0, query_fn=six)
    assert url == "https://[2001:db8::1]/x" and headers["Host"] == "v6.example"
    assert ext == {"sni_hostname": "v6.example"}
    # 自己带了 Host 头就保留；http 不带 sni_hostname
    url, headers, ext = httpdns.rewrite("http://plain.example/x", {"host": "custom.example"},
                                        fam="v4", ep=EP, now=0, query_fn=one)
    assert url == "http://203.0.113.9/x" and headers == {"host": "custom.example"} and ext == {}


def test_rewrite_rotates_through_multiple_resolved_ips_and_restarts_on_change():
    st.update({"httpdns_enabled": True, "httpdns_endpoint": EP})
    httpdns.clear_cache()
    multi = lambda *a: (["203.0.113.9", "203.0.113.10"], 600)  # noqa: E731
    urls = [httpdns.rewrite("https://lb.example/x", fam="v4", ep=EP, now=0, query_fn=multi)[0] for _ in range(4)]
    assert urls == ["https://203.0.113.9/x", "https://203.0.113.10/x"] * 2
    assert httpdns.rewrite("https://lb.example/x", fam="v4", ep=EP, now=0, query_fn=multi)[1]["Host"] == "lb.example"
    # 另一个主机有自己的轮询位置
    assert httpdns.rewrite("https://other.example/x", fam="v4", ep=EP, now=0, query_fn=multi)[0] == "https://203.0.113.9/x"
    # 解析结果变了：从新列表第一个重新开始
    changed = lambda *a: (["203.0.113.20", "203.0.113.21"], 600)  # noqa: E731
    httpdns.clear_cache()
    assert httpdns.rewrite("https://lb.example/x", fam="v4", ep=EP, now=0, query_fn=changed)[0] == "https://203.0.113.20/x"
    assert httpdns.rewrite("https://lb.example/x", fam="v4", ep=EP, now=0, query_fn=changed)[0] == "https://203.0.113.21/x"


# ---------------------------------------------------------------- 适配器 JsonClient
def test_json_client_connects_to_doh_ip_with_original_host_and_sni(monkeypatch):
    st.update({"httpdns_enabled": True, "httpdns_endpoint": EP})
    monkeypatch.setattr(httpdns, "TRANSPORT", _doh_transport({"api.example": ["203.0.113.9"]}))
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(host=request.url.host, scheme=request.url.scheme, path=request.url.path,
                    headers={k.lower(): v for k, v in request.headers.items()},
                    sni=request.extensions.get("sni_hostname"))
        return httpx.Response(200, json={"ok": True, "data": {"id": 7}})

    client = JsonClient(transport=handler)
    reply = client.request("GET", "https://api.example/v1/me", {"Authorization": "Bearer t"})
    assert reply.status == 200 and reply.dict["data"]["id"] == 7
    assert seen["host"] == "203.0.113.9" and seen["scheme"] == "https" and seen["path"] == "/v1/me"
    assert seen["headers"]["host"] == "api.example" and seen["headers"]["authorization"] == "Bearer t"
    assert seen["sni"] == "api.example"


def test_json_client_falls_back_to_system_dns_when_doh_is_unreachable(monkeypatch):
    st.update({"httpdns_enabled": True, "httpdns_endpoint": EP})

    def refuse(request):
        raise httpx.ConnectError("doh unreachable", request=request)

    monkeypatch.setattr(httpdns, "TRANSPORT", httpx.MockTransport(refuse))
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(host=request.url.host, sni=request.extensions.get("sni_hostname"))
        return httpx.Response(200, json={"ok": True})

    reply = JsonClient(transport=handler).request("GET", "https://api.example/v1/me")
    assert reply.status == 200
    assert seen == {"host": "api.example", "sni": None}


def test_json_client_with_proxy_skips_doh(monkeypatch):
    st.update({"httpdns_enabled": True, "httpdns_endpoint": EP})
    # 真代理会真的去连代理服务器；这里只验「有代理就不改写」，所以给 JsonClient 一个假 transport 并只设 _proxy
    monkeypatch.setattr(httpdns, "TRANSPORT", _doh_transport({"api.example": ["203.0.113.9"]}))
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(host=request.url.host, sni=request.extensions.get("sni_hostname"))
        return httpx.Response(200, json={"ok": True})

    client = JsonClient(transport=handler)
    client._proxy = "http://127.0.0.1:8888"
    reply = client.request("GET", "https://api.example/v1/me")
    assert reply.status == 200
    assert seen == {"host": "api.example", "sni": None}     # 没改写：交给代理解析


# ---------------------------------------------------------------- 网关上游
class _SSE(httpx.AsyncByteStream):
    def __init__(self, *chunks):
        self.chunks = list(chunks)

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


def _gateway_handler(seen, fail_hosts=()):
    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append({"host": request.url.host, "host_header": request.headers.get("host"),
                     "sni": request.extensions.get("sni_hostname"), "path": request.url.path})
        if request.url.host in fail_hosts:
            raise httpx.ConnectError("refused", request=request)
        frame = "data: " + json.dumps({"choices": [{"delta": {"content": "答"}, "finish_reason": "stop"}],
                                       "usage": {"prompt_tokens": 1, "completion_tokens": 1}}) + "\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              stream=_SSE(frame.encode(), b"data: [DONE]\n\n"))

    return handler


def _gateway_account(proxy_id=None):
    data = {"platform": "workbuddy", "alias": "号", "status": "active",
            "credential_ref": security.encrypt(json.dumps(WB_CRED)), "channel": "", "created_at": db.now()}
    if proxy_id is not None:
        data["proxy_id"] = proxy_id
    return db.insert("accounts", data)


CHAT_BODY = {"model": "workbuddy/hy4", "messages": [{"role": "user", "content": "你好"}]}


def test_gateway_upstream_uses_doh_for_direct_account(monkeypatch):
    st.update({"httpdns_enabled": True, "httpdns_endpoint": EP})
    monkeypatch.setattr(httpdns, "TRANSPORT", _doh_transport({
        "copilot.tencent.com": ["203.0.113.9"], "www.codebuddy.cn": ["203.0.113.10"]}))
    _gateway_account()
    seen = []
    monkeypatch.setattr(gw_server, "make_client",
                        lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(_gateway_handler(seen)), **kw))
    pool._reset()
    gw.update({"gateway_enabled": True})
    with TestClient(app) as client:
        out = client.post("/gateway/v1/chat/completions", json=CHAT_BODY)
    assert out.status_code == 200, out.text
    assert "答" in out.text
    assert len(seen) == 1
    assert seen[0]["host"] == "203.0.113.9"                     # 连的是 DoH 解析出的 IP
    assert seen[0]["host_header"] == "copilot.tencent.com"      # Host 头还是原域名
    assert seen[0]["sni"] == "copilot.tencent.com"              # SNI / 证书校验还是原域名


def test_gateway_upstream_with_proxy_keeps_domain(monkeypatch):
    from app.services import proxy_service

    st.update({"httpdns_enabled": True, "httpdns_endpoint": EP})
    monkeypatch.setattr(httpdns, "TRANSPORT", _doh_transport({"copilot.tencent.com": ["203.0.113.9"]}))
    proxy_id = proxy_service.create({"label": "出口", "url": "http://127.0.0.1:8888"})["id"]
    _gateway_account(proxy_id=proxy_id)
    options = []

    def make_client(**kw):
        options.append(kw.get("proxy"))
        # 不走真代理：只验 URL 没被改写成 IP，proxy 参数照样传给了客户端
        return httpx.AsyncClient(transport=httpx.MockTransport(_gateway_handler([])),
                                 **{k: v for k, v in kw.items() if k != "proxy"})

    urls = []
    orig = httpx.AsyncClient.stream

    def spy_stream(self, method, url, **kw):
        urls.append(str(url))
        return orig(self, method, url, **kw)

    monkeypatch.setattr(gw_server, "make_client", make_client)
    monkeypatch.setattr(httpx.AsyncClient, "stream", spy_stream)
    pool._reset()
    gw.update({"gateway_enabled": True})
    with TestClient(app) as client:
        out = client.post("/gateway/v1/chat/completions", json=CHAT_BODY)
    assert out.status_code == 200, out.text
    assert options and options[0] and "127.0.0.1:8888" in options[0]
    assert urls and urls[0].startswith("https://copilot.tencent.com/")   # 有代理不改写成 IP


# ---------------------------------------------------------------- 设置项
def test_httpdns_settings_defaults_validation_and_device_scope(monkeypatch):
    cfg = st.public()
    assert cfg["httpdns_enabled"] is False
    assert cfg["httpdns_endpoint"] == httpdns.DEFAULT_ENDPOINT == EP
    assert cfg["httpdns_family"] == "auto"
    assert {"httpdns_enabled", "httpdns_endpoint", "httpdns_family"} <= st.GLOBAL_KEYS
    for bad in ("true", "0", 1, None):
        with pytest.raises(ValueError):
            st.update({"httpdns_enabled": bad})
    for bad in ("http://223.5.5.5/resolve", "https://"):
        with pytest.raises(ValueError):
            st.update({"httpdns_endpoint": bad})
    with pytest.raises(ValueError):
        st.update({"httpdns_family": "v5"})
    saved = st.update({"httpdns_enabled": True, "httpdns_endpoint": "https://dns.example/resolve",
                       "httpdns_family": "v6"})
    assert saved["httpdns_enabled"] is True and saved["httpdns_family"] == "v6"
    assert saved["httpdns_endpoint"] == "https://dns.example/resolve"
    assert httpdns.enabled() is True and httpdns.current_family() == "v6"
    assert httpdns.current_endpoint() == "https://dns.example/resolve"
    # 多用户下普通用户（有 owner 作用域）改不到整台设备的设置，他自己的通知设置照常保存
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    with db.owner_scope(5, write_owner=5):
        st.update({"httpdns_enabled": False, "httpdns_family": "v4", "daily_report_time": "08:00"})
        assert st.get("daily_report_time") == "08:00"
    with db.owner_scope(None):
        assert st.get("httpdns_enabled") is True and st.get("httpdns_family") == "v6"


def test_httpdns_settings_accept_comma_separated_endpoints_and_reject_partial():
    raw = "https://223.5.5.5/resolve,https://223.6.6.6/resolve"
    saved = st.update({"httpdns_endpoint": raw})
    assert saved["httpdns_endpoint"] == raw
    assert httpdns.current_endpoints() == ["https://223.5.5.5/resolve", "https://223.6.6.6/resolve"]
    assert httpdns.split_endpoints(" https://a.example/r , https://b.example/r , https://a.example/r ") \
        == ["https://a.example/r", "https://b.example/r"]
    for bad in ("https://223.5.5.5/resolve,http://223.6.6.6/resolve", "https://223.5.5.5/resolve,",
                ",https://223.5.5.5/resolve", "https://223.5.5.5/resolve,https://", "https://a.example/r,https://b.example/r c"):
        with pytest.raises(ValueError):
            st.update({"httpdns_endpoint": bad})
