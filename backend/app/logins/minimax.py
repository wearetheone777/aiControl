"""MiniMax 设备授权登录：aiControl 自己的一套令牌，不读也不写 MiniMax Code 客户端的登录态。

为什么不再借客户端登录态：MiniMax 的 refreshToken 是一次性的。客户端与 aiControl 各自续期会互相作废、
把对方踢下线（2026-12-22 已真实发生）。设备授权拿到的是本程序自己的 access / refresh，续期只由本程序做，
并且按账号单飞（adapters/refresh_guard），不会与客户端共用同一枚一次性令牌。

端点、参数与响应变体对照 magpie 的 opencode-minimax-auth 插件（独立实现，只核对协议，不复制代码）：
  ~/.config/magpie/plugins/node_modules/@magpie-community/opencode-minimax-auth/index.mjs
  :20            client_id = "mcode-public"
  :21            scope     = "agent.default"
  :22            audience  = "agent-backend"
  :23            grant 类型 = urn:ietf:params:oauth:grant-type:device_code
  :26            设备码没给有效期时按 10 分钟算
  :44 / :56      授权域名：国内版 https://account.minimax.cn，国际版 https://account.minimax.io
  :384-391       POST {account}/oauth2/device/code + client_id / scope / audience / code_challenge / S256
  :396-407       响应：user_code、device_code（MiniMax 自己那套可能不给 device_code，改成轮询 user_code）、
                 expires_in 或 expired_in（毫秒时间戳）、interval、verification_uri / verification_uri_complete
  :434-440       POST {account}/oauth2/token，grant_type=device_code + device_code（或 user_code）+ client_id + code_verifier
  :447-466       轮询答案：authorization_pending / slow_down 继续等，access_denied / expired_token 结束
  :469-475       POST {account}/oauth2/token，grant_type=refresh_token + refresh_token + client_id + scope + audience
                 （这一条由适配器续期时发，参数保持同口径）

结构与本仓库 logins/qoder.py 的设备登录同一套：本地生成 PKCE（verifier + S256 challenge），打开授权页，
按 session_id 轮询 poll()。上游不给轮询间隔时自己保证两次请求不小于 min_interval 秒。
"""
from __future__ import annotations

import base64
import hashlib
import logging
import secrets
import threading
import time
from ..adapters.credentials import jwt_uid, pick
from ..adapters.http import JsonClient, NetworkError
from ..adapters.minimax import fetch_identity
from .base import FAILED, OK, PENDING, LoginError, LoginFlow

ACCOUNT_BASE = {"cn": "https://account.minimax.cn", "intl": "https://account.minimax.io"}
DEVICE_CODE_PATH = "/oauth2/device/code"
TOKEN_PATH = "/oauth2/token"
CLIENT_ID = "mcode-public"                     # index.mjs:20
SCOPE = "agent.default"                         # index.mjs:21
AUDIENCE = "agent-backend"                      # index.mjs:22
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"   # index.mjs:23
FORM_HEADERS = {"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"}
POLL_INTERVAL = 2                               # 两次轮询的最小间隔（秒）
MAX_TRANSIENT = 6                               # 限流 / 服务端异常 / 断网连续这么多次就放弃
DEFAULT_TTL = 600                               # index.mjs:26：设备码没给有效期时按 10 分钟
WAIT_SECONDS = 600
# 明确的拒绝 / 过期：不再等
FATAL_ERRORS = ("access_denied", "denied", "expired_token", "expired", "invalid_grant",
                "invalid_client", "unauthorized_client")
PENDING_ERRORS = ("authorization_pending", "slow_down")
log = logging.getLogger(__name__)


def _fallback_identity(access: str) -> dict:
    """身份接口拿不到时的回退来源：只读 JWT 里的用户标识（不猜登录名、不编造假标识）。"""
    uid = jwt_uid(access)
    return {"uid": str(uid)} if uid else {}


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def make_pair() -> tuple[str, str]:
    """PKCE：verifier 是 43 字符随机串，challenge 是它的 SHA-256（与 logins/qoder.py 同一套构造）。"""
    verifier = _b64url(secrets.token_bytes(32))
    return verifier, _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def _pos(value) -> int | None:
    """正整数响应字段；其它形状当没给。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value) if value > 0 else None


def _error(body) -> str:
    return str((body or {}).get("error") or "").strip().lower() if isinstance(body, dict) else ""


def _status_word(body) -> str:
    return str((body or {}).get("status") or "").strip().lower() if isinstance(body, dict) else ""


class MiniMaxDeviceFlow(LoginFlow):
    platform, kind = "minimax", "device"

    def __init__(self, edition: str = "cn", transport=None, open_browser=None, wait: int = WAIT_SECONDS):
        super().__init__(wait)
        if edition not in ACCOUNT_BASE:
            raise LoginError("MiniMax 版本只能是 cn（国内版）或 intl（国际版）")
        self.edition = edition
        self.base = ACCOUNT_BASE[edition]
        self.transport = transport              # 授权后问身份时用同一个传输层（测试里是回放器）
        self.http = JsonClient(transport, timeout=20)
        self.verifier, self.challenge = make_pair()
        self.user_code = ""
        self.poll_fields: dict = {}
        self.min_interval = POLL_INTERVAL      # 测试里可置 0，不等真实间隔
        self.wait = 0.0                        # 上游声明的间隔（start 里按响应填），实际取 max(wait, min_interval)
        self._open = open_browser
        self._poll_lock = threading.Lock()
        self._last_poll = 0.0
        self._transient = 0
        self._result: dict | None = None        # 已经得出的结论，之后再问都回它

    # ---- 第一步：申请设备码
    def start(self) -> None:
        reply = self._post(DEVICE_CODE_PATH, {
            "client_id": CLIENT_ID, "scope": SCOPE, "audience": AUDIENCE,           # index.mjs:384-391
            "code_challenge": self.challenge, "code_challenge_method": "S256"})
        body = reply.dict if reply.ok and isinstance(reply.dict, dict) else {}
        if not body:
            message = _error(reply.dict) or reply.error(80) or f"HTTP {reply.status}"
            raise LoginError(f"MiniMax 设备授权申请失败（{message}）")
        self.user_code = pick(body, "user_code", "userCode")
        device_code = pick(body, "device_code", "deviceCode")
        uri = pick(body, "verification_uri_complete", "verification_uri", "verification_url")
        expired_in = _pos(body.get("expired_in"))
        # MiniMax 自己那套：不给 device_code、只给 user_code + expired_in（毫秒），改为按 user_code 轮询
        by_user = not device_code and bool(self.user_code) and expired_in is not None
        if not self.user_code or not uri or not (device_code or by_user):
            raise LoginError("MiniMax 设备授权响应缺字段（user_code / 验证地址），接口结构可能变了")
        self.url = uri
        self.poll_fields = {"user_code": self.user_code} if by_user else {"device_code": device_code}
        # 有效期：expires_in（秒）优先；只有 expired_in 时按毫秒时间戳 / 秒数分别换算
        expires_in = _pos(body.get("expires_in"))
        if not expires_in and expired_in:
            expires_in = (expired_in if expired_in < 10 ** 12 else max(int((expired_in - time.time() * 1000) / 1000), 1))
        ttl = expires_in or DEFAULT_TTL
        self.deadline = time.time() + ttl
        interval = _pos(body.get("interval"))
        if interval:
            # by_user 那套的 interval 是毫秒，标准那套是秒；明显大于 100 的当毫秒
            raw = float(interval)
            self.wait = max(raw / 1000.0 if (by_user and raw > 100) else raw, self.min_interval)
        self.hint = f"在浏览器里完成 MiniMax 授权：确认设备码 {self.user_code}{'' if self.edition == 'cn' else '（国际版）'}"
        self._last_poll = time.time()          # 第一次轮询也要等满间隔，给用户留出打开页面的时间
        if self._open is not None:
            self._open(self.url)
        else:
            self.open_browser()

    # ---- 第二步：按间隔轮询
    def poll(self) -> dict:
        if self._cancelled:
            return {"status": FAILED, "message": "已取消"}
        if self._result is not None:
            return self._result
        if time.time() > self.deadline:
            self._result = {"status": FAILED, "message": "等待授权超时，请重新发起 MiniMax 设备授权"}
            return self._result
        if not self._poll_lock.acquire(blocking=False):
            return {"status": PENDING, "message": self.hint}      # 上一次请求还没回来
        try:
            if time.time() - self._last_poll < max(self.wait, self.min_interval):
                return {"status": PENDING, "message": self.hint}
            self._last_poll = time.time()
            result = self._ask()
        finally:
            self._poll_lock.release()
        if result["status"] != PENDING:
            self._result = result
        return result

    def _ask(self) -> dict:
        reply = self._post(TOKEN_PATH, {
            "grant_type": DEVICE_GRANT, **self.poll_fields,          # index.mjs:434-440
            "client_id": CLIENT_ID, "code_verifier": self.verifier})
        body = reply.dict if isinstance(reply.dict, dict) else {}
        error = _error(body)
        word = _status_word(body)
        if reply.status < 0:                       # NetworkError 已经翻成 -1
            return self._later(f"暂时连不上 MiniMax 授权服务（{reply.error(80)}）")
        if error in FATAL_ERRORS or word in FATAL_ERRORS:
            self._transient = 0
            return {"status": FAILED, "message": "MiniMax 拒绝了这次授权（设备码作废或被拒绝），请重新发起"}
        if error in PENDING_ERRORS or word in PENDING_ERRORS:
            self._transient = 0
            if "slow_down" in (error, word):
                self.wait = max(self.wait + 5.0, self.min_interval)
            return {"status": PENDING, "message": self.hint}
        if reply.ok and pick(body, "access_token", "accessToken"):
            self._transient = 0
            return self._finish(body)
        if reply.status in (408, 429) or reply.status >= 500 or (reply.ok and not error and not body):
            return self._later(f"MiniMax 授权服务暂时不可用（HTTP {reply.status}）")
        if reply.ok:
            return self._later("MiniMax 授权响应里没有令牌，稍后重试")
        return {"status": FAILED,
                "message": f"MiniMax 设备授权失败（HTTP {reply.status} {error or reply.error(80)}）".rstrip()}

    def _later(self, message: str) -> dict:
        """限流、服务端异常、断网：先当作暂时不通；连续太多次才放弃。"""
        self._transient += 1
        if self._transient >= MAX_TRANSIENT:
            return {"status": FAILED, "message": f"{message}；连续 {self._transient} 次不通，请稍后重新发起"}
        return {"status": PENDING, "message": f"{message}，稍后自动重试"}

    def _post(self, path: str, fields: dict):
        """表单 POST；网络不通统一翻成一个 status=-1 的 Reply，调用方按暂时性错误处理。"""
        try:
            return self.http.request("POST", self.base + path, FORM_HEADERS, form=fields)
        except NetworkError as e:
            from ..adapters.http import Reply
            return Reply(-1, {"error": f"network: {e}"}, str(e))

    def _finish(self, body: dict) -> dict:
        access = pick(body, "access_token", "accessToken")
        refresh = pick(body, "refresh_token", "refreshToken")
        expires_in = _pos(body.get("expires_in"))
        credential = {"accessToken": access, "refreshToken": refresh, "edition": self.edition}
        if expires_in:
            credential["expiresAtMs"] = int((time.time() + expires_in) * 1000)
        uid = jwt_uid(access) if access else ""
        if uid:
            credential["uid"] = str(uid)
        # 授权成功后把「这个账号是哪一个」也落进凭据：uid（realUserID）与 username（登录名）
        # 都是既有字段，落进去以后判重认得出账号、别名也能挂上可辨识后缀。
        # 平台没给身份就什么都不落——不编造标识（没有标识时面板改用别的可靠特征区分账号）。
        identity = self._identity(access)
        if identity is None:
            identity = {}
        if identity.get("uid"):
            credential["uid"] = identity["uid"]
        if identity.get("label"):
            credential["username"] = identity["label"]
        result = {"status": OK, "message": "登录成功（aiControl 自己的设备授权令牌）",
                  "label": None, "credential": credential}
        if identity is None:
            result["identity_unknown"] = True
        elif not identity.get("uid") and not identity.get("label"):
            # 接口通了但上游没给身份字段：同样让调用方知道身份待确认
            result["identity_unknown"] = True
        return result

    def _identity(self, access: str) -> dict | None:
        """问平台账号接口要身份（realUserID / 登录名）；失败记 warning 并回退到 jwt_uid。

        只记异常类型与消息，绝不记 accessToken / refreshToken 等凭据明文。
        回退也拿不到时明确返回 None（身份未知），不静默返回空 dict 让调用方误以为「平台确认无身份」。
        """
        if not access:
            return None
        try:
            return fetch_identity(access, self.edition, transport=self.transport)
        except Exception as e:
            log.warning("MiniMax 身份接口失败，回退到 JWT 身份来源：%s: %s", type(e).__name__, e)
            fallback = _fallback_identity(access)
            if fallback:
                return fallback
            log.warning("MiniMax 身份待确认：身份接口与回退来源都拿不到账号标识")
            return None
