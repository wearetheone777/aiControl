"""办公小浣熊（商汤 Raccoon）浏览器 OAuth 回环登录。

对照 magpie 插件 @magpie-community/opencode-raccoon-auth/index.mjs（本机路径
`C:/Users/zhou/.config/magpie/plugins/node_modules/@magpie-community/opencode-raccoon-auth/index.mjs`）
逐条核对参数与回调形状，行号如下（代码为独立实现，不复制）：
  · 登录形状 :4-5     授权页 /code/authorize → 回跳 office-raccoon://auth/callback?code=…&state=…
  · 授权参数 :2158-2166  login_source=desktop、appname=办公小浣熊客户端、state
  · 回环约束 :2237-2240  授权页只接受 64 位 hex 的 state 与 127.0.0.1 的 /auth/callback
  · 先占端口 :2288-2292  先 listen(0) 拿到端口，再把 redirect=http://127.0.0.1:<port>/auth/callback 拼进 URL
  · 回调校验 :2263-2276  Host 必须就是本机监听地址、路径 /auth/callback、state 只许一个且等于本次、code 只许一个
  · 换 token  :2194-2204  POST {authBase}/login_with_authorization_code {"authorization_code": code}
                          → data.access_token / data.refresh_token；业务码 200035 = 授权码已失效（:2199-2201）
  · authBase  :30        {mainOrigin}/api/web/auth/v1，mainOrigin = https://xiaohuanxiong.com
  · 粘贴回调 :2307-2312  桌面端 scheme office-raccoon://auth/callback?code=…&state=…
  · state 比对 :2213-2216 回调里的 state 与本次不一致时明确拒绝，不复用别的链接

**这条流程只负责把登录凭据拿回来**：access_token 就是 API 要的那个 Bearer（Cookie 里的 raccoon_token），
直接写进账号的 cookie 字段（raccoon_token=<jwt>），适配器照旧从 Cookie 里取它。
**每日积分 / 签到不在这里**：仍走适配器那条 desktop/v1/login/points/grant + 官方客户端点「领取积分」的
真实发放路径（见 adapters/session_quota.py 的 XiaoHuanXiongAdapter._checkin）。
"""
from __future__ import annotations

import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from ..adapters.credentials import pick
from ..adapters.http import JsonClient, NetworkError
from .base import FAILED, OK, LoginError, LoginFlow

MAIN_ORIGIN = "https://xiaohuanxiong.com"
AUTHORIZE_PATH = "/code/authorize"                      # magpie :2159
TOKEN_PATH = "/api/web/auth/v1/" + "login_with_authorization_code"   # magpie :30 + :2195
CALLBACK_PATH = "/auth/callback"                        # magpie :2264
CALLBACK_SCHEME = "office-raccoon://auth/callback"      # magpie :4、:2309
APP_NAME = "办公小浣熊客户端"                            # magpie :2162
#: 今日每日积分要人工去点的地方（网页端「领取积分」；滑块由平台页面自己出，不代答）
CLAIM_PAGE = "https://www.xiaohuanxiong.com/work"
LOST_CODE = "200035"                                    # magpie :2199 授权码已失效
STATE_BYTES = 32                                        # 64 位 hex，magpie :2238-2240
MAX_CODE = 4096                                         # magpie :2273


def new_state() -> str:
    """授权页只认 64 位 hex 的 state（magpie :2238-2240），别用 uuid4。"""
    return secrets.token_hex(STATE_BYTES)


def build_authorize_url(state: str, redirect: str = "") -> str:
    """授权页地址。带 redirect 时同时声明 desktop_callback=loopback（magpie :2288-2292）。"""
    params = {"login_source": "desktop", "appname": APP_NAME, "state": state}   # magpie :2160-2164
    if redirect:
        params["desktop_callback"] = "loopback"
        params["redirect"] = redirect
    return f"{MAIN_ORIGIN}{AUTHORIZE_PATH}?{urlencode(params)}"


def _only_one(query: dict, key: str) -> str:
    """同名参数出现多次一律不要（magpie :2268、:2273 都按"只许一个"校验）。"""
    values = query.get(key) or []
    return str(values[0]).strip() if len(values) == 1 else ""


class RaccoonLoginFlow(LoginFlow):
    platform, kind = "xiaohuanxiong", "oauth"

    def __init__(self, transport=None, open_browser=None, wait: int = 300, host: str = "127.0.0.1"):
        super().__init__(wait)
        self.http = JsonClient(transport, timeout=30)
        self.state = new_state()
        self.callback_url = CALLBACK_SCHEME      # 宿主 / 面板据此识别「页面跳到这个 scheme 就算登录完成」
        self._open = open_browser
        self._host = host
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port = 0
        self._received = False                   # 回调只收一次（magpie :2268 的 409）

    # ---- 起流程 ----------------------------------------------------------
    def start(self) -> None:
        self._listen()
        redirect = f"http://{self._host}:{self.port}{CALLBACK_PATH}"
        self.url = build_authorize_url(self.state, redirect)
        self.hint = ("在浏览器里登录商汤小浣熊并确认授权：页面会自动跳回本机完成登录；"
                     "浏览器没自动跳回时，把地址栏里的 office-raccoon://auth/callback?code=… 链接粘回面板")
        if self._open is not None:
            self._open(self.url)
        else:
            self.open_browser()

    def _listen(self) -> None:
        """回环监听：端口交给系统分配（magpie :2288-2290 同样是 listen(0) 再拼 redirect）。

        只挂在 127.0.0.1 上，不发往任何外部地址；处理一条回调就够用。
        """
        flow = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):        # 不把回调里的 code 写进任何日志
                return

            def _reply(self, status: int, text: str) -> None:
                body = text.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Security-Policy", "default-src 'none'")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):                    # noqa: N802 - BaseHTTPRequestHandler 的约定名
                parts = urlsplit(self.path)
                if parts.path != CALLBACK_PATH:
                    return self._reply(404, "Not found")
                if flow._host_header_bad(self.headers.get("Host") or ""):
                    return self._reply(400, "回调地址不是本次登录开启的本机地址，请回到原授权页重试。")
                query = parse_qs(parts.query, keep_blank_values=True)
                state = _only_one(query, "state")
                if not state or state != flow.state:
                    # magpie :2265：回调不属于本次登录——不猜、不换，明确让人回原页面重试
                    flow.deliver({"status": FAILED, "message": "回调的 state 与本次登录不一致（可能是别的登录链接或旧链接），"
                                                                "请回到本次打开的授权页重新授权"})
                    return self._reply(400, "回调不属于本次登录，请回到原授权页重试。")
                if flow._received:
                    return self._reply(409, "本次回调已经处理，可以关闭此页。")
                if _only_one(query, "error") or _only_one(query, "error_description"):
                    flow.deliver({"status": FAILED, "message": "商汤小浣熊拒绝了这个账号的授权，请重新发起登录"})
                    return self._reply(400, "登录未获授权，请回到面板重新登录。")
                code = _only_one(query, "code")
                if not code or len(code) > MAX_CODE:
                    return self._reply(400, "回调里没有有效的授权码，请回到原授权页重试。")
                flow._received = True
                outcome = flow._exchange(code)
                if outcome["status"] == "ok":
                    flow.deliver(outcome)
                    return self._reply(200, "商汤小浣熊登录成功，可以关闭此页并回到面板。")
                flow.deliver(outcome)
                return self._reply(502, "登录没有完成，请回到面板查看原因并重新登录。")

        server = ThreadingHTTPServer((self._host, 0), Handler)
        server.daemon_threads = True
        self._server = server
        self.port = int(server.server_address[1])
        self._thread = threading.Thread(target=server.serve_forever, name="raccoon-oauth-callback", daemon=True)
        self._thread.start()

    def _host_header_bad(self, host: str) -> bool:
        """Host 不是本机这次监听的地址就算坏请求（magpie :2264 的 DNS rebinding 防护）。"""
        return host.strip().lower() not in (f"{self._host}:{self.port}", f"localhost:{self.port}")

    # ---- 换 token --------------------------------------------------------
    def _exchange(self, code: str) -> dict:
        """拿授权码换 access_token / refresh_token（magpie :2194-2208）。"""
        try:
            reply = self.http.post(
                MAIN_ORIGIN + TOKEN_PATH,
                {"Accept": "application/json", "Content-Type": "application/json"},
                {"authorization_code": code})
        except NetworkError as e:
            return {"status": FAILED, "message": f"换取登录凭据时连不上商汤小浣熊（{e}），请重新登录"}
        body = reply.dict
        code_in_body = str(body.get("code") if body.get("code") is not None else "").strip()
        if code_in_body == LOST_CODE:
            return {"status": FAILED, "message": "授权码已失效（200035），请重新发起登录"}
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        access = _strip_bearer(pick(data, "access_token", "accessToken"))
        refresh = _strip_bearer(pick(data, "refresh_token", "refreshToken"))
        if not reply.ok or not access:
            said = str(body.get("message") or body.get("msg") or "").strip()
            detail = f"{code_in_body}：{said}" if code_in_body or said else reply.error(120)
            return {"status": FAILED, "message": f"换取登录凭据失败（HTTP {reply.status} {detail}）".rstrip()}
        return {"status": OK, "access": access, "refresh": refresh}

    def finish(self, outcome) -> dict:
        """凭据形状：access_token 就是 API 的 Bearer（= Cookie 里的 raccoon_token）。"""
        if outcome.get("status") != OK:
            return {"status": FAILED, "message": outcome.get("message") or "登录失败，请重新发起"}
        access = str(outcome.get("access") or "")
        refresh = str(outcome.get("refresh") or "")
        if not access:
            return {"status": FAILED, "message": "平台没有返回 access_token：登录没有完成，请重新发起"}
        uid, name = self._whoami(access)
        credential = {"cookie": f"raccoon_token={access}", "accessToken": access, "source": "oauth_loopback"}
        if refresh:
            credential["refreshToken"] = refresh
        if uid:
            # 身份字段：重登同账号时按它认出来，不静默新建第二个账号
            credential["uid"] = uid
        return {"status": OK, "message": "登录成功", "label": name or uid or None, "credential": credential}

    def _whoami(self, access: str) -> tuple[str, str]:
        """用刚拿到的令牌读一次 user_info，取 uid / 昵称；拿不到不影响登录。"""
        try:
            reply = self.http.get(MAIN_ORIGIN + "/api/web/auth/v1/user_info",
                                  {"Accept": "application/json", "Authorization": f"Bearer {access}",
                                   "X-Raccoon-Language": "zh"})
        except NetworkError:
            return "", ""
        data = reply.dict.get("data") if isinstance(reply.dict.get("data"), dict) else {}
        if not reply.ok or not data:
            return "", ""
        uid = str(pick(data, "id", "user_id", "uid") or "").strip()
        name = str(data.get("name") or data.get("nickname") or data.get("email") or "").strip()
        return uid, name

    # ---- 粘贴回调链接（浏览器不在同一台机器时）------------------------------
    def submit(self, value: str) -> None:
        """接受 office-raccoon://auth/callback?code=…&state=… 或裸 JWT（magpie :2307-2312）。"""
        text = str(value or "").strip()
        if not text:
            raise LoginError("请粘贴回调链接（office-raccoon://auth/callback?code=…）或 access_token")
        if text.startswith("{"):
            try:
                payload = json.loads(text)
            except ValueError:
                raise LoginError("粘贴的内容像 JSON 但解析不了，请贴回调链接或 access_token") from None
            access = _strip_bearer(pick(payload, "access_token", "accessToken"))
            if not access:
                raise LoginError("粘贴的 JSON 里没有 access_token")
            self.deliver({"status": OK, "access": access,
                          "refresh": _strip_bearer(pick(payload, "refresh_token", "refreshToken"))})
            return
        if "://" not in text and text.count(".") == 2:
            self.deliver({"status": OK, "access": _strip_bearer(text), "refresh": ""})
            return
        query = parse_qs(urlsplit(text).query, keep_blank_values=True)
        code = _only_one(query, "code")
        state = _only_one(query, "state")
        if not code:
            raise LoginError("回调链接里没有授权码 code，请用本次打开页面产生的那个链接")
        if not state or state != self.state:
            raise LoginError("回调链接的 state 与本次登录不一致：请用本次打开页面产生的回调链接，"
                             "旧链接或别的会话的链接都换不到凭据")
        self.deliver(self._exchange(code))

    def poll(self) -> dict:
        """超时文案说清「要重新发起」，别只回一句失败（等待 5 分钟）。"""
        result = super().poll()
        if result["status"] == FAILED and "超时" in str(result.get("message") or ""):
            result = {"status": FAILED,
                      "message": "等待授权超时（登录链接 5 分钟内有效，且回调只认本次的 state），请重新发起登录"}
        return result

    def deliver(self, outcome) -> None:
        super().deliver(outcome)
        self.close()          # 有了结论就关端口：回环服务不再留着

    def close(self) -> None:
        self._closed = True
        server, self._server = self._server, None
        if server is not None:
            threading.Thread(target=server.shutdown, name="raccoon-oauth-stop", daemon=True).start()
            threading.Thread(target=server.server_close, name="raccoon-oauth-close", daemon=True).start()


def _strip_bearer(value) -> str:
    text = str(value or "").strip()
    if text.lower().startswith("bearer "):
        text = text[7:].strip()
    return text
