"""Qoder 浏览器登录：官方设备授权流程（与 qodercli 的设备登录是同一条链路）。国内版、国际版只差域名。

请求格式按开源实现 techysy/CreditDaddy 的 authDevice.js 核对（代码为独立实现）：
  1. 本地生成一对 PKCE 校验串（verifier / S256 challenge）和一个 nonce，这一步不联网
  2. 浏览器打开 qoder.com/device/selectAccounts?challenge=…&machine_id=…&nonce=…，选账号授权
  3. 带 nonce + verifier 轮询 /api/v1/deviceToken/poll：HTTP 202 / 404 = 还在等；2xx 且带 token = 拿到
拿到的令牌以 dt- 开头，参考实现注明约 30 天有效、这条流程拿到的 refreshToken 续期会被拒，过期后重新登录。
上游不给轮询间隔，这里自己保证两次请求相隔不少于 2 秒。
登录链接里的 machine_id 用本机 Qoder 客户端的 auth.machine-id；没装客户端时用这份安装的固定标识。
"""
from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import time
import uuid
from urllib.parse import urlencode

from ..adapters.credentials import pick, timestamp
from ..adapters.http import JsonClient, NetworkError
from .base import FAILED, OK, PENDING, LoginError, LoginFlow
from .installation import install_id

SITES = {
    "cn": {"page": "https://qoder.cn/device/selectAccounts", "api": "https://openapi.qoder.com.cn"},
    "intl": {"page": "https://qoder.com/device/selectAccounts", "api": "https://openapi.qoder.sh"},
}
POLL_PATH = "/api/v1/deviceToken/poll"
USERINFO_PATH = "/api/v1/userinfo"
# 与官方命令行（Go 程序）的设备登录一致的请求头
HEADERS = {"Accept": "application/json", "User-Agent": "Go-http-client/2.0"}
POLL_INTERVAL = 2          # 两次上游请求的最小间隔（秒）
MAX_TRANSIENT = 6          # 限流 / 服务端异常 / 断网连续这么多次就放弃，之前的都当作暂时不通
DENIED = (401, 403, 410)   # 明确的拒绝或授权已过期：不重试


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def make_pair() -> tuple[str, str]:
    """PKCE：verifier 是 43 字符的随机串，challenge 是它的 SHA-256（对字符串本身求哈希）。"""
    verifier = _b64url(secrets.token_bytes(32))
    return verifier, _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def build_login_url(edition: str, challenge: str, machine_id: str, nonce: str) -> str:
    return SITES[edition]["page"] + "?" + urlencode(
        {"challenge": challenge, "challenge_method": "S256", "machine_id": machine_id, "nonce": nonce})


def _seconds(value) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


class QoderLoginFlow(LoginFlow):
    platform, kind = "qoder", "device"

    def __init__(self, edition: str = "cn", machine_id: str = "", transport=None, open_browser=None, wait: int = 300):
        super().__init__(wait)
        if edition not in SITES:
            raise LoginError("Qoder 版本只能是 cn（国内版）或 intl（国际版）")
        self.edition = edition
        self.site = SITES[edition]
        self.http = JsonClient(transport, timeout=15)
        # 传进来的 machine_id 来自本机客户端；没传就用这份安装的固定标识，不每次登录换新号
        self.known_machine = bool(machine_id)
        self.machine_id = machine_id or install_id()
        self.verifier, self.challenge = make_pair()
        self.nonce = str(uuid.uuid4())
        self._open = open_browser
        self._poll_lock = threading.Lock()
        self._last_poll = 0.0
        self._transient = 0
        self._result: dict | None = None     # 已经得出的结论（成功 / 失败），之后再问都回它

    def start(self) -> None:
        self.url = build_login_url(self.edition, self.challenge, self.machine_id, self.nonce)
        self.hint = f"在浏览器里登录 Qoder{'' if self.edition == 'cn' else ' 国际版'}，选择账号授权后自动完成"
        self._last_poll = time.time()          # 第一次轮询也要等满间隔，给用户留出打开页面的时间
        if self._open is not None:
            self._open(self.url)
        else:
            self.open_browser()

    def poll(self) -> dict:
        if self._cancelled:
            return {"status": FAILED, "message": "已取消"}
        if self._result is not None:
            return self._result
        if time.time() > self.deadline:
            self._result = {"status": FAILED, "message": "等待授权超时（授权链接 5 分钟内有效），请重新发起"}
            return self._result
        if not self._poll_lock.acquire(blocking=False):
            return {"status": PENDING, "message": self.hint}      # 上一次请求还没回来
        try:
            if time.time() - self._last_poll < POLL_INTERVAL:
                return {"status": PENDING, "message": self.hint}
            self._last_poll = time.time()
            result = self._ask()
        finally:
            self._poll_lock.release()
        if result["status"] != PENDING:
            self._result = result
        return result

    def _ask(self) -> dict:
        query = urlencode({"nonce": self.nonce, "verifier": self.verifier, "challenge_method": "S256"})
        try:
            reply = self.http.get(self.site["api"] + POLL_PATH + "?" + query, HEADERS)
        except NetworkError as e:
            return self._later(f"暂时连不上 Qoder（{e}）")
        if reply.status in (202, 404):
            self._transient = 0
            return {"status": PENDING, "message": self.hint}
        if reply.status in DENIED:
            return {"status": FAILED, "message": f"Qoder 拒绝了这次授权（HTTP {reply.status} {reply.error(80)}）".rstrip()}
        if not reply.ok:
            return self._later(f"Qoder 轮询失败（HTTP {reply.status} {reply.error(80)}）")
        if not isinstance(reply.body, dict) or not reply.body.get("token"):
            return {"status": FAILED, "message": "Qoder 返回了成功状态但没有 token：接口结构可能变了，请重新发起"}
        self._transient = 0
        return self._finish(reply.body)

    def _later(self, message: str) -> dict:
        """限流、服务端异常、断网：先当作暂时不通；连续太多次才放弃。"""
        self._transient += 1
        if self._transient >= MAX_TRANSIENT:
            return {"status": FAILED, "message": f"{message}；连续 {self._transient} 次不通，请稍后重新发起"}
        return {"status": PENDING, "message": f"{message}，稍后自动重试"}

    def _profile(self, token: str) -> dict:
        """昵称和邮箱只用来给账号起名；拿不到不影响登录。"""
        try:
            reply = self.http.get(self.site["api"] + USERINFO_PATH,
                                  {**HEADERS, "Authorization": f"Bearer {token}"})
        except NetworkError:
            return {}
        return reply.dict if reply.ok else {}

    def _finish(self, body: dict) -> dict:
        token = str(body.get("token") or "")
        profile = self._profile(token)
        credential = {"token": token, "edition": self.edition,
                      "refresh_token": pick(body, "refresh_token", "refreshToken"),
                      "uid": pick(body, "user_id", "uid")}
        expires = timestamp(body.get("expires_at"))
        if not expires and _seconds(body.get("expires_in")) > 0:
            expires = time.time() + _seconds(body.get("expires_in"))
        if expires:
            credential["expires_at"] = int(expires)
        if self.known_machine:
            # 只在用的是本机客户端的设备号时带上：签到请求里会原样发给 Qoder
            credential["machine_id"] = self.machine_id
        label = pick(profile, "name", "username") or pick(profile, "email") or credential["uid"] or None
        return {"status": OK, "message": "登录成功", "label": label, "credential": credential}
