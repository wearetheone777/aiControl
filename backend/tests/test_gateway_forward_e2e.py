"""网关真实转发端到端：真 socket + 本地假上游（不联网、不用真实 Key）。

为什么要有这一条：既有 test_gateway*.py 用 httpx.MockTransport 在进程内喂 SSE 行，
证明了协议改写与错误处置，但没有一条用例证明「请求真的打到上游、上游的包真的回给客户端」。
这里两端都是真 HTTP：uvicorn 在后台线程监听 127.0.0.1:<系统分配端口>，上游是 stdlib
ThreadingHTTPServer 起的假服务。上游地址通过账号凭据的 `endpoint` 字段注入
（workbuddy 上游 `prepare()` 就是读它），所以不需要改任何生产代码就能把转发指向本机。

覆盖面：
  1. 非流式：上游收到请求、回包回给客户端、用量落库；网关 Key 不泄漏给上游；
  2. 流式：SSE 帧透传；
  3. 多用户：A 的 Key 只用 A 的账号，用量只记在 A 名下（两个 owner 交叉验证）；
  4. 无归属 Key：403 missing_owner，上游零请求、零用量；
  5. 越权：A 的 Key 碰不到 B 的账号（503 无可用账号，B 的上游零请求）；
  6. 上游 5xx：按错误表换号 / 冷却，最终 503，用量记 failed；同一账号不重发；
  7. 上游超时：非流式 504 code=timeout 且不冷却账号（F141 口径），流式下发错误事件。
"""
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

_HERE = Path(__file__).resolve().parent
# 与其它网关用例一致：自己的 .testdata（工作树里独立一份，不碰主目录数据）
os.environ["AICTRL_DATA_DIR"] = str(_HERE / ".testdata")
os.environ["AICTRL_SEED"] = "0"

import httpx
import pytest
import uvicorn

from app import config, db, security
from app.main import app
from app.db import init_db, reset_data
from app.gateway import config as gw
from app.gateway import keys as gkeys
from app.gateway import pool
from app.gateway import server as gw_server

MODEL = "wb-deepseek-v4"
REPLY = "上游真回包"


# ---------------------------------------------------------------- 假上游
class _Handler(BaseHTTPRequestHandler):
    """上游：把收到的请求记下来，再按 mode 回包。HTTP/1.0 + 连接关闭定界，SSE 才能一行行到客户端。"""

    protocol_version = "HTTP/1.0"

    def log_message(self, *args):          # 别把假上游的访问日志刷进 pytest 输出
        pass

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length)
        up = self.server.upstream
        up.requests.append({"path": self.path,
                            "headers": {str(k).lower(): v for k, v in self.headers.items()},
                            "body": raw})
        if up.mode == "500":
            body = json.dumps({"code": "500", "msg": "上游炸了"}).encode("utf-8")
            self.send_response(500)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        if up.mode == "stall":
            # 先给一段，再挂住不结束：网关的单请求墙钟超时应该在这里触发
            self._write("data: " + json.dumps({"id": "c-1", "choices": [
                {"index": 0, "delta": {"content": "开头"}, "finish_reason": None}]}, ensure_ascii=False) + "\n\n")
            time.sleep(up.stall)
            return
        for line in up.frames():
            if not self._write(line):
                return

    def _write(self, text: str) -> bool:
        try:
            self.wfile.write(text.encode("utf-8"))
            self.wfile.flush()
            return True
        except (BrokenPipeError, ConnectionResetError):
            return False


class FakeUpstream:
    def __init__(self, mode: str = "ok", stall: float = 8.0, content: str = REPLY):
        self.mode, self.stall, self.content = mode, stall, content
        self.requests: list[dict] = []
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.upstream = self
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    @property
    def calls(self) -> int:
        return len(self.requests)

    def frames(self) -> list[str]:
        first = {"id": "c-1", "choices": [{"index": 0, "delta": {"content": self.content},
                                           "finish_reason": None}]}
        last = {"id": "c-1", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 7}}
        return [f"data: {json.dumps(first, ensure_ascii=False)}\n\n",
                f"data: {json.dumps(last, ensure_ascii=False)}\n\n",
                "data: [DONE]\n\n"]

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


# 本机构造一个 httpx 客户端要 2–6 秒（每次重新解析整份 CA 包，见 server._verify_context 的注释），
# 每请求新建客户端会把「网关耗时」和「测试客户端自己的构造耗时」混在一起，所以整份用例复用一个。
_CLIENT: httpx.Client | None = None


def http_client() -> httpx.Client:
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = httpx.Client(timeout=60)
    return _CLIENT


@pytest.fixture(scope="module", autouse=True)
def _close_client():
    yield
    global _CLIENT
    if _CLIENT is not None:
        _CLIENT.close()
        _CLIENT = None


@pytest.fixture()
def upstream():
    made: list[FakeUpstream] = []

    def _make(**kwargs) -> FakeUpstream:
        up = FakeUpstream(**kwargs)
        made.append(up)
        return up

    yield _make
    for up in made:
        up.close()


# ---------------------------------------------------------------- 真服务
@pytest.fixture(scope="module")
def base_url():
    """本地面板服务 + 网关：uvicorn 真监听（端口 0 由系统分配），整个模块共用一份。

    刻意关掉 lifespan：这里要验的是「HTTP 请求 → 选号 → 上游 → 回包 → 落库」这条链路，
    lifespan 会顺带起调度器 / 种子数据，给同一进程里后面跑的任务类用例留下运行中的任务，
    让它们撞 409（任务正在运行）。数据库初始化由本模块自己保证。
    """
    init_db()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning",
                                           access_log=False, lifespan="off"))
    thread = threading.Thread(target=server.run, name="e2e-uvicorn", daemon=True)
    thread.start()
    port = None
    for _ in range(300):
        try:
            port = int(server.servers[0].sockets[0].getsockname()[1])
        except (AttributeError, IndexError):
            port = None
        if server.started and port:
            break
        time.sleep(0.05)
    assert server.started and port, "真服务没起来（端口未就绪）"
    # 面板与网关同端口：顺手证一下面板这一侧也真的在跑（不是只把网关挂上去了）
    probe = http_client().get(f"http://127.0.0.1:{port}/healthz", timeout=10)
    assert probe.status_code == 200, f"面板 /healthz 没响应：{probe.status_code}"
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    pool._reset()
    yield


# ---------------------------------------------------------------- 造数据
def enable(**over):
    gw.update({"gateway_enabled": True, **over})


def account(alias: str, endpoint: str, owner_id: int | None = None, token: str = "at-forward") -> int:
    """workbuddy 账号：endpoint 指向本机假上游，凭据是假 token（不是任何真实 Key）。"""
    cred = {"accessToken": token, "uid": "u-fake-1", "endpoint": endpoint,
            "expiresAt": time.time() + 3600}
    data = {"platform": "workbuddy", "alias": alias, "status": "active",
            "credential_ref": security.encrypt(json.dumps(cred)), "created_at": db.now()}
    if owner_id is not None:
        data["owner_id"] = owner_id
    return db.insert("accounts", data)


def gateway_key(label: str, owner_id: int | None = None) -> tuple[int, str]:
    key_id, token = gkeys.generate(label)
    if owner_id is not None:
        db.update("gateway_keys", key_id, {"owner_id": owner_id})
    return key_id, token


def call(base_url: str, token: str, *, stream: bool = False, timeout: float = 30.0):
    return http_client().post(f"{base_url}/gateway/v1/chat/completions",
                              headers={"Authorization": f"Bearer {token}"},
                              json={"model": MODEL, "messages": [{"role": "user", "content": "ping"}],
                                    "stream": stream}, timeout=timeout)


def usages() -> list[dict]:
    return [dict(r) for r in db.all("SELECT * FROM gateway_usage ORDER BY id")]


# ---------------------------------------------------------------- 1. 非流式真转发
def test_real_forward_roundtrip_records_usage(base_url, upstream):
    """一条非流式请求：上游真的收到、回包真的回给客户端、用量按 key/account 落库。"""
    up = upstream()
    enable()
    acc = account("转发号", up.base)
    key_id, token = gateway_key("转发 Key")

    r = call(base_url, token)

    assert r.status_code == 200, r.text
    assert r.json()["choices"][0]["message"]["content"] == REPLY
    assert r.headers.get("X-AIC-Trace")                      # 每个调用方请求一个 trace

    # 上游侧：真收到一个 POST，路径是 workbuddy 的 chat 路径
    assert up.calls == 1
    seen = up.requests[0]
    assert seen["path"] == "/v2/chat/completions"
    body = json.loads(seen["body"].decode("utf-8"))
    assert body["model"] == MODEL and body["stream"] is True     # 出站恒流式，非流式在网关侧聚合
    # 凭据方向：上游看到的是账号 accessToken，不是调用方的网关 Key
    assert seen["headers"]["authorization"] == "Bearer at-forward"
    assert token not in json.dumps(seen["headers"], ensure_ascii=False)

    # 用量侧：一条 ok，token 数取自上游 usage
    rows = usages()
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "ok" and row["pool"] == "workbuddy" and row["model"] == MODEL
    assert row["account_id"] == acc and row["key_id"] == key_id
    assert row["input_tokens"] == 11 and row["output_tokens"] == 7
    assert row["stream"] == 0


# ---------------------------------------------------------------- 2. 流式透传
def test_real_forward_stream_passthrough(base_url, upstream):
    """流式请求：上游 SSE 帧真的边走边回给客户端，用量同样落库。"""
    up = upstream()
    enable()
    account("流式号", up.base)
    key_id, token = gateway_key("流式 Key")

    r = call(base_url, token, stream=True)

    assert r.status_code == 200, r.text
    assert REPLY in r.text and "[DONE]" in r.text
    assert up.calls == 1
    rows = usages()
    assert len(rows) == 1 and rows[0]["status"] == "ok" and rows[0]["stream"] == 1
    assert rows[0]["key_id"] == key_id and rows[0]["output_tokens"] == 7


# ---------------------------------------------------------------- 3. 多用户：用量归属
@pytest.mark.parametrize("which", ["a", "b"])
def test_usage_stays_with_key_owner_in_multi(base_url, upstream, monkeypatch, which):
    """两个 owner 交叉验证：A 的请求只打到 A 的账号、只记在 A 名下；B 同理。"""
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    up_a, up_b = upstream(), upstream()
    enable()
    acc_a = account("A 的号", up_a.base, owner_id=1)
    acc_b = account("B 的号", up_b.base, owner_id=2)
    key_a = gateway_key("A 的 Key", owner_id=1)
    key_b = gateway_key("B 的 Key", owner_id=2)

    token = key_a[1] if which == "a" else key_b[1]
    r = call(base_url, token)
    assert r.status_code == 200, r.text

    if which == "a":
        assert up_a.calls == 1 and up_b.calls == 0        # 只碰自己的账号
        rows = usages()
        assert len(rows) == 1
        assert rows[0]["owner_id"] == 1 and rows[0]["account_id"] == acc_a and rows[0]["key_id"] == key_a[0]
    else:
        assert up_b.calls == 1 and up_a.calls == 0
        rows = usages()
        assert len(rows) == 1
        assert rows[0]["owner_id"] == 2 and rows[0]["account_id"] == acc_b and rows[0]["key_id"] == key_b[0]


# ---------------------------------------------------------------- 4. 无归属 Key
@pytest.mark.parametrize("owner_id", [None, 0])
def test_key_without_owner_is_refused_before_upstream(base_url, upstream, monkeypatch, owner_id):
    """multi 下无归属 Key：403 missing_owner，上游零请求、零用量（不是「转发后再丢」）。"""
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    up = upstream()
    enable()
    account("别人的号", up.base, owner_id=1)
    _, token = gateway_key("无主 Key", owner_id=owner_id)    # None → 落表默认 owner_id = 0

    r = call(base_url, token)

    assert r.status_code == 403, r.text
    assert r.json()["error"]["code"] == "missing_owner"
    assert up.calls == 0
    assert usages() == []


# ---------------------------------------------------------------- 5. 越权：A 的 Key 用不到 B 的号
def test_key_cannot_use_another_owners_account(base_url, upstream, monkeypatch):
    """池里只有 B 的账号时，A 的 Key 必须拿不到（503 无可用账号），B 的上游零请求。"""
    monkeypatch.setattr(config, "AUTH_MODE", "multi")
    up_b = upstream()
    enable()
    account("B 的号", up_b.base, owner_id=2)
    _, token = gateway_key("A 的 Key", owner_id=1)

    r = call(base_url, token)

    assert r.status_code == 503, r.text
    assert r.json()["error"]["code"] == "no_available_account"
    assert up_b.calls == 0
    assert usages() == []


# ---------------------------------------------------------------- 6. 上游 5xx
def test_upstream_5xx_cools_account_and_records_failure(base_url, upstream):
    """上游 500：按错误表冷却该账号并不在原账号上重发，用量记 failed；池里没号了回 503。"""
    up = upstream(mode="500")
    enable()
    acc = account("炸号", up.base)
    key_id, token = gateway_key("炸号 Key")

    r = call(base_url, token)
    assert r.status_code == 503, r.text
    assert r.json()["error"]["code"] == "no_available_account"
    assert up.calls == 1                                    # 5xx 不重发同一账号
    rows = usages()
    assert len(rows) == 1
    assert rows[0]["status"] == "failed" and rows[0]["code"] == "500"
    assert "上游炸了" in rows[0]["error"] and rows[0]["key_id"] == key_id
    assert pool.account_ready(acc)[0] is False              # 账号进冷却

    # 冷却期间再打一次：不再碰上游（不会变成重试风暴）
    again = call(base_url, token)
    assert again.status_code == 503
    assert up.calls == 1 and len(usages()) == 1


# ---------------------------------------------------------------- 7. 上游超时
def test_upstream_timeout_non_stream_returns_504_without_cooldown(base_url, upstream):
    """非流式超时：504 code=timeout、用量记 failed/timeout、账号不进冷却（F141 口径）。"""
    up = upstream(mode="stall", stall=8.0)
    enable(gateway_request_timeout_s=2)
    acc = account("慢号", up.base)
    _, token = gateway_key("慢号 Key")

    started = time.monotonic()
    r = call(base_url, token, timeout=30)
    cost = time.monotonic() - started

    assert r.status_code == 504, r.text
    assert r.json()["error"]["code"] == "timeout"
    # 网关自己的墙钟：服务端记录的耗时应该停在 2 秒附近，而不是等上游 8 秒读完
    rows = usages()
    assert len(rows) == 1 and rows[0]["status"] == "failed" and rows[0]["code"] == "timeout"
    assert rows[0]["ms"] < 4000, f"网关墙钟应在 2 秒收尾，实际落库 {rows[0]['ms']}ms"
    assert cost < 6, f"调用方应该在 2 秒左右拿到 504，实际 {cost:.1f} 秒"
    assert pool.account_ready(acc)[0] is True               # 超时不是账号的错，不冷却


def test_upstream_timeout_stream_emits_error_event(base_url, upstream):
    """流式超时：下发明确的错误事件并收尾，用量记 failed/timeout，不留半截流。"""
    up = upstream(mode="stall", stall=8.0)
    enable(gateway_request_timeout_s=2)
    account("慢流号", up.base)
    _, token = gateway_key("慢流 Key")

    r = call(base_url, token, stream=True)

    assert r.status_code == 200                               # 首字已发（200 已定），错误走事件
    assert "超时" in r.text
    assert "[DONE]" not in r.text.split("超时")[-1]           # 出错后不再追加正常收尾帧
    rows = usages()
    assert len(rows) == 1 and rows[0]["code"] == "timeout" and rows[0]["stream"] == 1


# ---------------------------------------------------------------- 8. 构造开销回归
# 根因记录：httpx 每构造一个客户端都会新建 SSLContext 并从 certifi 解析整份 CA 包，本机实测
# 每次 1.8–5.3 秒（`httpx.Client()` 5.5 秒、裸 socket 0.00 秒可对照）。网关原先是**每个上游尝试**
# 新建一个客户端，等于每个请求先白等几秒才把请求发出去——端到端实测：本机上游毫秒级回包，
# 网关侧仍要 5.3 秒才发出。make_client 现在复用进程内一份 CA 上下文。
def test_verify_context_is_built_once(monkeypatch):
    built = []
    monkeypatch.setattr(gw_server.httpx, "create_ssl_context", lambda *a, **k: built.append(1) or object())
    monkeypatch.setattr(gw_server, "_verify_ctx", None)
    monkeypatch.setattr(gw_server, "_verify_ctx_ready", False)

    first = gw_server._verify_context()
    second = gw_server._verify_context()

    assert first is second and len(built) == 1


def test_make_client_passes_cached_verify_and_respects_override(monkeypatch):
    """默认带上缓存的那份上下文；调用方显式指定 verify 时按它的（不能被悄悄覆盖）。"""
    ctx = object()
    monkeypatch.setattr(gw_server, "_verify_ctx", ctx)
    monkeypatch.setattr(gw_server, "_verify_ctx_ready", True)
    seen: list[dict] = []
    monkeypatch.setattr(gw_server.httpx, "AsyncClient", lambda **kw: seen.append(kw) or "client")

    assert gw_server.make_client(timeout=1) == "client"
    assert seen[0]["verify"] is ctx
    gw_server.make_client(timeout=1, verify=False)
    assert seen[1]["verify"] is False


def test_forwarding_has_no_multi_second_client_setup(base_url, upstream):
    """回归守卫：一次成功转发的服务端耗时不能是「几秒」（客户端构造被重建时会变回这个量级）。"""
    up = upstream()
    enable()
    account("计时号", up.base)
    _, token = gateway_key("计时 Key")

    assert call(base_url, token).status_code == 200

    rows = usages()
    assert len(rows) == 1
    assert rows[0]["ms"] < 3000, f"上游毫秒级回包，网关侧却用了 {rows[0]['ms']}ms"
