"""华为云授权码登录：CodeArts 与 OfficeAce 共用的首授权链路（授权码 + PKCE + DPoP + 本机回环）。

一次登录等于：生成 PKCE 校验串与 DPoP 私钥 → 在 127.0.0.1 上挑一个 ≥10000 的空闲端口起回环监听 →
浏览器打开华为云授权页 → 用户在页面上同意 → 华为云把 code 跳回 http://127.0.0.1:<port>/oauth/callback →
带 code_verifier 与 DPoP 证明去 STS 换临时凭据 → 整套凭据（含续期要用的 refresh_token / verifier / 私钥）
交给 services/login_service 写进账号。

两家平台只差 provider 参数（授权页与 STS 认的是同一个 OAuth 客户端）；协议与参数来源见
adapters/huawei_oauth.py 顶部那段注释（附 magpie 参考实现的行号）。
"""
from __future__ import annotations

import errno
import html
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ..adapters import huawei_oauth as ho
from ..adapters.http import JsonClient
from .base import FAILED, OK, PENDING, LoginError, LoginFlow

# 两家平台走同一条实现：provider 只决定平台名与写进凭据里的 oauth_client。
PROVIDERS = {
    "codearts": {"label": "CodeArts", "client_id": ho.CODEARTS_CLIENT_ID},
    # OfficeAce 的旧凭据是 pdp5_for_agentarts 签发的，新授权的门户只认 codearts-agent；
    # 拿到的凭据里带 oauth_client，续期照它走（参见 huawei_oauth 顶部注释与 magpie :940-948）
    "officeace": {"label": "OfficeAce", "client_id": ho.CODEARTS_CLIENT_ID},
}

CALLBACK_PORT_TRIES = 20
_BUSY_ERRNOS = {errno.EADDRINUSE, errno.EACCES, 10048, 10049}   # POSIX / Windows(WSAEADDRINUSE, WSAEADDRNOTAVAIL)

# ---- 四种失败各自的文案（界面直接显示，必须能照着做）----
PORT_BUSY_MESSAGE = (f"本机 127.0.0.1 上 {ho.MIN_CALLBACK_PORT} 以上的端口连续 {CALLBACK_PORT_TRIES} 个都被占用，"
                     "接收不到华为云的授权回调；关掉占着这些端口的程序（或重启本机后在别的机器上重试）再重新发起授权")
DENIED_MESSAGE = "你在华为云授权页拒绝了这次授权（回调里带 error={error}），账号没有被改动；需要时重新发起，并在授权页点「同意」"
TIMEOUT_MESSAGE = ("等待华为云授权回调超时（{wait} 秒内浏览器没有回到 127.0.0.1:{port}/oauth/callback）："
                   "授权链接可能已过期，或授权页上没点「同意」；请重新发起授权")
STATE_MISMATCH_MESSAGE = ("回调里带的 state 与本次授权不一致（可能来自另一次授权或已过期的链接），已拒绝这次回调："
                          "没有拿它去换令牌，账号没有被改动；请重新发起授权，只提交本次生成的链接")
NO_CODE_MESSAGE = "回调里既没有授权码也没有错误说明：华为云授权页可能没走完；请重新发起授权"
EXCHANGE_FAILED_MESSAGE = ("华为云 STS 没有换出凭据（{reason}）；授权码只能用一次、5 分钟内有效，"
                           "常见原因是授权链接重复使用或已超时，请重新发起授权")
DONE_PAGE = "授权完成：凭据已交回 aiControl（这个窗口可以直接关掉）"


class PortBusy(LoginError):
    """10000 以上一个能用的空闲端口都挑不到。"""


class _CallbackServer(ThreadingHTTPServer):
    """只监听 127.0.0.1；allow_reuse_address=False 才让"端口被占"真的报错（Windows 上复用会让两个进程抢同一个端口）。"""

    allow_reuse_address = False
    daemon_threads = True


def _random_port() -> int:
    return secrets.randbelow(ho.MAX_CALLBACK_PORT - ho.MIN_CALLBACK_PORT + 1) + ho.MIN_CALLBACK_PORT


def _candidates(ports, tries: int):
    """候选端口：给定列表照用（测试与指定端口），否则先让系统分配，再随机 ≥10000。"""
    if ports:
        yield from ports
        return
    yield 0
    for _ in range(max(tries - 1, 0)):
        yield _random_port()


def bind_callback(handler_factory, *, ports=None, tries: int = CALLBACK_PORT_TRIES):
    """在 127.0.0.1 上绑一个能收回调的端口，返回 (server, port, 撞上占用的次数)。

    撞上占用就换下一个候选；分到的端口 <10000 也换（华为云授权页只回 >=10000 的端口）。
    候选全用完抛 PortBusy（附 PORT_BUSY_MESSAGE，能照着做）。
    """
    busy = 0
    for port in _candidates(ports, tries):
        try:
            server = _CallbackServer(("127.0.0.1", port), handler_factory())
        except OSError as e:
            if e.errno in _BUSY_ERRNOS:      # 被占用：换下一个候选（文案里只留次数，OS 原文对用户没用）
                busy += 1
                continue
            raise LoginError(f"本机回环端口监听失败（{type(e).__name__}: {e}）") from None
        assigned = server.server_address[1]
        if assigned < ho.MIN_CALLBACK_PORT:
            # 系统分配的小端口：授权页不会回它，关掉重挑
            server.server_close()
            continue
        return server, assigned, busy
    raise PortBusy(PORT_BUSY_MESSAGE)


class _CallbackHandler(BaseHTTPRequestHandler):
    """只认一次 GET /oauth/callback：收到什么就交给 flow 处理，回答一句给浏览器看的话。"""

    protocol_version = "HTTP/1.1"
    flow: "HuaweiCloudLoginFlow"

    def log_message(self, *args):        # 不打访问日志：授权码在 URL 里，日志会把它留下
        pass

    def _reply(self, status: int, text: str) -> None:
        body = ("<!doctype html><meta charset='utf-8'><title>aiControl · 华为云授权</title>"
                f"<p style='font:16px/1.6 sans-serif;margin:32px'>{html.escape(text)}</p>").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        try:
            status, text = self.flow.handle(self.path)
        except Exception as e:                 # 永远不会把异常留给浏览器（它只等一句话）
            status, text = 500, f"处理授权回调时出错：{type(e).__name__}"
        self._reply(status, text)

    def do_POST(self):
        self._reply(405, "只接受 GET 回调")


def _handler_for(flow: "HuaweiCloudLoginFlow"):
    return type("HuaweiCallbackHandler", (_CallbackHandler,), {"flow": flow})


class HuaweiCloudLoginFlow(LoginFlow):
    """华为云授权码登录：start 起回环监听并把授权页地址交出去，poll 等回调换凭据。"""

    kind = "oauth"

    def __init__(self, provider: str = "codearts", transport=None, open_browser=None,
                 wait: int = 300, ports=None):
        super().__init__(wait)
        cfg = PROVIDERS.get(provider)
        if cfg is None:
            raise LoginError(f"华为云授权登录不支持 {provider}：只认 {' / '.join(PROVIDERS)}")
        self.provider = provider
        self.platform = provider
        self.label = cfg["label"]
        self.client_id = cfg["client_id"]
        self.http = JsonClient(transport, timeout=20)
        self.verifier, self.challenge = ho.generate_pkce_pair()
        self.dpop_jwk = ho.generate_dpop_key()
        self.state = secrets.token_urlsafe(24)
        self.wait = wait
        self.port = 0
        self.port_busy = 0
        self._ports = list(ports) if ports else None
        self._server = None
        self._thread = None
        self._open = open_browser

    @property
    def callback_url(self) -> str:
        return ho.callback_url(self.port)

    # ---- 起流程
    def start(self) -> None:
        handler = lambda: _handler_for(self)      # noqa: E731 - 每个连接一个 handler 实例
        server, port, busy = bind_callback(handler, ports=self._ports)
        self._server, self.port, self.port_busy = server, port, busy
        self._thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2},
                                        name=f"huawei-oauth-{self.provider}", daemon=True)
        self._thread.start()
        self.url = ho.build_authorize_url(client_id=self.client_id, port=self.port,
                                         code_challenge=self.challenge, state=self.state)
        self.hint = (f"在弹出的浏览器里登录华为云并点「同意」：授权码回到 {self.callback_url} 就自动完成，"
                     "一次拿到的整套凭据（含续期用的 refresh_token）直接写进账号")
        if self._open is not None:
            self._open(self.url)
        else:
            self.open_browser()

    # ---- 收回调
    def handle(self, raw_target: str) -> tuple[int, str]:
        """回环收到的一次回调 → (HTTP 状态, 给浏览器看的一句话)；结论交给 poll。"""
        info = ho.parse_callback(raw_target)
        if info["path"] != ho.CALLBACK_PATH:
            return 404, "Not found"
        if info["state"] != self.state:
            self.deliver(("state", info["state"]))
            return 400, STATE_MISMATCH_MESSAGE
        if info["error"]:
            said = info["error_description"] or info["error"]
            self.deliver(("denied", said))
            return 400, DENIED_MESSAGE.format(error=said)
        if not info["code"]:
            self.deliver(("nocode", ""))
            return 400, NO_CODE_MESSAGE
        self.deliver(("code", info["code"]))
        return 200, DONE_PAGE

    def submit(self, value: str) -> None:
        """浏览器不在本机时，用户把地址栏里的回调链接粘回面板：同样要过 state 校验。"""
        info = ho.parse_callback(value)
        if info["path"] and info["path"] != ho.CALLBACK_PATH:
            raise LoginError(f"粘贴的链接不是这次授权的回调地址（应包含 {ho.CALLBACK_PATH}）")
        if info["state"] != self.state:
            raise LoginError(STATE_MISMATCH_MESSAGE)
        if info["code"]:
            self.deliver(("code", info["code"]))
        elif info["error"]:
            self.deliver(("denied", info["error_description"] or info["error"]))
        else:
            raise LoginError(NO_CODE_MESSAGE)

    # ---- 轮询与收尾
    def poll(self) -> dict:
        if self._cancelled:
            return {"status": FAILED, "message": "已取消"}
        with self._lock:
            outcome = self._outcome
        if outcome is None:
            if time.time() > self.deadline:
                self.close()
                return {"status": FAILED,
                        "message": TIMEOUT_MESSAGE.format(wait=int(self.wait), port=self.port or ho.MIN_CALLBACK_PORT)}
            return {"status": PENDING, "message": self.hint}
        try:
            return self.finish(outcome)
        except LoginError as e:
            self.close()
            return {"status": FAILED, "message": str(e)}

    def finish(self, outcome) -> dict:
        """把回调换成整套凭据：state 已在上一步校验，这里只做换令牌与形状检查。"""
        kind, payload = outcome
        if kind == "state":
            raise LoginError(STATE_MISMATCH_MESSAGE)
        if kind == "denied":
            raise LoginError(DENIED_MESSAGE.format(error=payload or "access_denied"))
        if kind == "nocode":
            raise LoginError(NO_CODE_MESSAGE)
        try:
            token = ho.exchange_authorization_code(self.http, code=payload, code_verifier=self.verifier,
                                                   client_id=self.client_id, callback=self.callback_url,
                                                   dpop_private_key_jwk=self.dpop_jwk)
        except ho.RefreshError as e:
            raise LoginError(EXCHANGE_FAILED_MESSAGE.format(reason=e)) from None
        credential = ho.oauth_credential(token=token, code_verifier=self.verifier,
                                         dpop_private_key_jwk=self.dpop_jwk, client_id=self.client_id)
        if not credential.get("ak"):
            raise LoginError("华为云返回的成功响应里没有 access_key_id：接口结构可能变了，这次登录没有写入账号")
        return {"status": OK, "message": f"{self.label} 授权完成，凭据已写入账号",
                "credential": credential, "label": None}

    def close(self) -> None:
        self._closed = True
        server, self._server = self._server, None
        if server is None:
            return
        try:
            server.shutdown()
        except Exception:
            pass
        try:
            server.server_close()
        except Exception:
            pass
