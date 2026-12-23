"""WorkBuddy 浏览器登录：与桌面端同一条 state 轮询链路。国内版、国际版只差站点域名。

请求格式按开源实现 techysy/CreditDaddy 的 workbuddyAuth.js 核对（代码为独立实现）：
  1. POST /v2/plugin/auth/state?platform=WorkBuddy 拿到 state 和登录页地址 authUrl
  2. 浏览器打开 authUrl 登录
  3. GET /v2/plugin/auth/token?state=…：业务码 11217 = 用户还没登完；code=0 带 accessToken = 拿到
  4. GET /v2/plugin/login/account?state=…（Bearer）：补齐 uid / 昵称 / 企业 id；业务码 12151 = 还没就绪，
     最多等 8 次，之后只用 token 入库（照样能签到、查余额）
国内版站点 www.codebuddy.cn，国际版 www.workbuddy.ai。两次上游请求相隔不少于 3 秒。
"""
from __future__ import annotations

import threading
import time
from urllib.parse import quote

from ..adapters.credentials import jwt_exp, jwt_uid, pick
from ..adapters.http import JsonClient, NetworkError
from .base import FAILED, OK, PENDING, LoginError, LoginFlow

SITES = {"cn": "www.codebuddy.cn", "intl": "www.workbuddy.ai"}
STATE_PATH = "/v2/plugin/auth/state"
TOKEN_PATH = "/v2/plugin/auth/token"
ACCOUNT_PATH = "/v2/plugin/login/account"
WAITING_TOKEN, WAITING_ACCOUNT = 11217, 12151
POLL_INTERVAL = 3
ACCOUNT_ATTEMPTS = 8
USER_AGENT = "CLI/2.108.1 CodeBuddy/2.108.1"
_ANON = {"X-No-Authorization": "true", "X-No-User-Id": "true"}


def _headers(host: str, **extra) -> dict:
    return {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": USER_AGENT,
            "X-Requested-With": "XMLHttpRequest", "X-Domain": host, "X-Product": "SaaS", **extra}


def _number(value) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _data_of(reply) -> dict:
    data = reply.dict.get("data")
    return data if isinstance(data, dict) else {}


class WorkBuddyLoginFlow(LoginFlow):
    platform, kind = "workbuddy", "device"

    def __init__(self, edition: str = "cn", transport=None, open_browser=None, wait: int = 600,
                 host: str | None = None):
        super().__init__(wait)
        if edition not in SITES:
            raise LoginError("WorkBuddy 版本只能是 cn（国内版）或 intl（国际版）")
        self.edition = edition
        self.host = str(host or SITES[edition]).strip().lower()      # 国内版以账号快照里记录的域名为准（www.workbuddy.cn / www.codebuddy.cn）
        self.base = f"https://{self.host}"
        self.http = JsonClient(transport, timeout=15)
        self.state = ""
        self.token: dict | None = None
        self.account_attempts = 0
        self._open = open_browser
        self._poll_lock = threading.Lock()
        self._last_call = 0.0
        self._result: dict | None = None     # 已经得出的结论（成功 / 失败），之后再问都回它

    def start(self) -> None:
        try:
            reply = self.http.post(f"{self.base}{STATE_PATH}?platform=WorkBuddy", _headers(self.host, **_ANON), {})
        except NetworkError as e:
            raise LoginError(f"连不上 WorkBuddy 登录服务（{e}）") from None
        data = _data_of(reply)
        if not (reply.ok and reply.business_code() == 0 and data.get("state") and data.get("authUrl")):
            raise LoginError(f"WorkBuddy 登录初始化失败：{reply.error(100) or f'HTTP {reply.status}'}")
        self.state = str(data["state"])
        self.url = str(data["authUrl"])
        self.hint = f"在浏览器里登录 WorkBuddy{'' if self.edition == 'cn' else ' 国际版'}，登录完成后会自动继续"
        self._last_call = time.time()          # 刚发过一次请求：下一次轮询要隔满间隔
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
            self._result = {"status": FAILED, "message": "等待登录超时（10 分钟），请重新发起"}
            return self._result
        if not self._poll_lock.acquire(blocking=False):
            return {"status": PENDING, "message": self.hint}      # 上一次请求还没回来
        try:
            if time.time() - self._last_call < POLL_INTERVAL:
                return {"status": PENDING, "message": self.hint}
            self._last_call = time.time()
            result = self._fetch_token() if self.token is None else self._fetch_account()
        except NetworkError as e:
            return {"status": PENDING, "message": f"暂时连不上 WorkBuddy（{e}），稍后自动重试"}
        finally:
            self._poll_lock.release()
        if result["status"] != PENDING:
            self._result = result
        return result

    def _fetch_token(self) -> dict:
        headers = _headers(self.host, **_ANON, **{"X-No-Enterprise-Id": "true", "X-No-Department-Info": "true"})
        reply = self.http.get(f"{self.base}{TOKEN_PATH}?state={quote(self.state, safe='')}", headers)
        code = reply.business_code()
        if code == WAITING_TOKEN or reply.status == 429 or reply.status >= 500:
            return {"status": PENDING, "message": self.hint}
        data = _data_of(reply)
        token = pick(data, "accessToken")
        if not (reply.ok and code == 0 and token):
            return {"status": FAILED, "message": f"WorkBuddy 授权没有成功：{reply.error(100) or f'HTTP {reply.status}'}"}
        self.token = data
        # 不紧接着再发一次请求：账号信息留到下一次轮询（间隔已满 3 秒）
        return {"status": PENDING, "message": "已拿到登录态，正在读取账号信息"}

    def _fetch_account(self) -> dict:
        """账号信息是锦上添花：等不到就只用 token 入库。"""
        self.account_attempts += 1
        headers = _headers(self.host, Authorization=f"Bearer {self.token.get('accessToken')}",
                           **{"X-No-User-Id": "true", "X-No-Enterprise-Id": "true", "X-No-Department-Info": "true"})
        try:
            reply = self.http.get(f"{self.base}{ACCOUNT_PATH}?state={quote(self.state, safe='')}", headers)
        except NetworkError as e:
            if self.account_attempts < ACCOUNT_ATTEMPTS:
                return {"status": PENDING, "message": f"暂时连不上 WorkBuddy（{e}），稍后继续读取账号信息"}
            return self._finish({})
        code = reply.business_code()
        data = reply.dict.get("data")
        if reply.ok and code == 0 and isinstance(data, dict):
            return self._finish(data)
        if (code == WAITING_ACCOUNT or reply.status in (401, 403) or reply.status >= 500) \
                and self.account_attempts < ACCOUNT_ATTEMPTS:
            return {"status": PENDING, "message": "已拿到登录态，账号信息还没就绪，稍等"}
        return self._finish({})

    def _finish(self, account: dict) -> dict:
        token = self.token or {}
        access = pick(token, "accessToken")
        expires_in = _number(token.get("expiresIn"))
        expires_at = time.time() + expires_in if expires_in > 0 else jwt_exp(access)
        uid = pick(account, "uid", "userId") or jwt_uid(access)
        credential = {
            "accessToken": access, "refreshToken": pick(token, "refreshToken", "refresh_token"),
            "domain": pick(token, "domain").lower() or self.host, "uid": uid,
            "enterpriseId": pick(account, "enterpriseId"), "nickname": pick(account, "nickname", "name"),
            "edition": self.edition,
        }
        if expires_at:
            credential["expiresAt"] = int(expires_at)
        label = credential["nickname"] or (f"WorkBuddy {uid}" if uid else None)
        return {"status": OK, "message": "登录成功", "label": label, "credential": credential}
