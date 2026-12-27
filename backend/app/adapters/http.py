"""真实适配器共用的 JSON-over-HTTP 客户端：统一超时、JSON 解析、信封取值、网络错误。

不做重试：失败不盲目重试是运行纪律，何时再试由 runner 按冷却时间决定。
transport 可注入（测试用 httpx.MockTransport），不注入就走真实网络。
"""
from __future__ import annotations

import json
import os
import ssl

import certifi
import httpx

from ..services import httpdns
from . import entries
from .base import AdapterResult, BaseAdapter
from .credentials import CredentialError, load, merge_update

DEFAULT_TIMEOUT = 20.0
_ENVELOPES = ("data", "result", "resp", "response")
_NO_BODY = object()
NETWORK_RETRY_AFTER = 300
_SSL_CONTEXT: ssl.SSLContext | None = None


class NetworkError(Exception):
    """请求没有送达（断网、超时、DNS 失败）。和"服务端返回了错误"分开处理。

    connect=True 表示连接没建起来（DNS 失败 / 连接被拒 / 连接超时），请求肯定没有送到对方，
    换入口重发是安全的；False 表示请求可能已经送达（读超时、连接中断），不能自动重发。
    """

    def __init__(self, message: str, connect: bool = False):
        super().__init__(message)
        self.connect = connect


def _ssl_context() -> ssl.SSLContext:
    """TLS 校验用的上下文：整个进程只建一次，所有请求共用。

    根证书来源与 httpx 的默认做法完全一致（SSL_CERT_FILE / SSL_CERT_DIR / certifi），校验强度不变。
    建一次要加载整份根证书，在 Windows 上实测 0.7 秒以上；每个适配器、每次登录都各建一次的话，
    点"浏览器登录"要先等两秒才弹浏览器。
    """
    global _SSL_CONTEXT
    if _SSL_CONTEXT is None:
        if os.environ.get("SSL_CERT_FILE"):
            _SSL_CONTEXT = ssl.create_default_context(cafile=os.environ["SSL_CERT_FILE"])
        elif os.environ.get("SSL_CERT_DIR"):
            _SSL_CONTEXT = ssl.create_default_context(capath=os.environ["SSL_CERT_DIR"])
        else:
            _SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
    return _SSL_CONTEXT


def dig(obj, key, default=None):
    """在可能被 data / result / resp / response 包裹的响应里找字段。"""
    if isinstance(obj, dict):
        if key in obj and obj[key] is not None:
            return obj[key]
        for env in _ENVELOPES:
            if env in obj and isinstance(obj[env], dict):
                found = dig(obj[env], key)
                if found is not None:
                    return found
    return default


class Reply:
    """一次 HTTP 响应：状态码 + 解析后的 JSON（解析不了时 body 为 None）+ 响应头（键统一小写）。"""

    def __init__(self, status: int, body, text: str = "", headers=None):
        self.status = status
        self.body = body
        self.text = text
        self.headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}

    def auth_error(self) -> dict:
        """平台拒绝鉴权时的原文（error / error_description，含 WWW-Authenticate 头里的）：见 adapters.authfail。

        WorkBuddy 的 401 把 `Session has been revoked, please login again` 放在 WWW-Authenticate 头里、
        响应体只有一个 401 码——以前只留了那个码，最有价值的一行证据就这样丢了。
        """
        from .authfail import auth_error_of
        return auth_error_of(self.status, self.body, self.text, self.headers)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def dict(self) -> dict:
        return self.body if isinstance(self.body, dict) else {}

    def business_code(self):
        """JSON 体里的业务码；没有就返回 None。不要用它兜底 HTTP 状态，两者含义不同。"""
        return self.dict.get("code")

    def business_ok(self) -> bool:
        """HTTP 2xx 且业务码为 0 或缺省（{code, msg, data} 信封的平台都适用）。

        业务码可能是数字 0、浮点 0.0 或字符串 "0" / "00"（部分第三方接口把码序列化成
        字符串）：统一按「零值」判定，字符串 "0" 不能被误判成失败。
        """
        code = self.business_code()
        if code is None:
            return self.ok
        if isinstance(code, bool):
            return False
        if isinstance(code, (int, float)):
            return self.ok and code == 0
        return self.ok and str(code).strip() in ("0", "00")

    def dig(self, key, default=None):
        return dig(self.body, key, default)

    def error(self, limit: int = 160) -> str:
        """排错用的一段话：业务 msg / message，否则响应片段。"""
        for key in ("msg", "message"):
            value = self.dict.get(key)
            if isinstance(value, dict):
                value = value.get("global")
            if isinstance(value, str) and value.strip():
                return value.strip()[:limit]
        return " ".join(self.text.split())[:limit] or f"HTTP {self.status}"


class JsonClient:
    def __init__(self, transport=None, timeout: float = DEFAULT_TIMEOUT, proxy: str | None = None):
        # transport 既可以是 httpx 的 Transport，也可以是一个处理函数（测试里直接写回放逻辑）
        if transport is not None and not isinstance(transport, httpx.BaseTransport):
            transport = httpx.MockTransport(transport)
        self._transport = transport
        self._timeout = timeout
        self._proxy = proxy
        self._client = httpx.Client(transport=transport, timeout=timeout, verify=_ssl_context(), proxy=proxy)

    def set_proxy(self, proxy: str | None) -> None:
        """给当前适配器换出口：关掉旧连接池，用同一套 TLS / 超时设置重建客户端。"""
        proxy = proxy or None
        if proxy == self._proxy:
            return
        self._client.close()
        self._proxy = proxy
        self._client = httpx.Client(transport=self._transport, timeout=self._timeout,
                                    verify=_ssl_context(), proxy=proxy)

    def request(self, method: str, url: str, headers: dict | None = None, json_body=_NO_BODY,
                form: dict | None = None) -> Reply:
        """form 走 application/x-www-form-urlencoded；两者都缺省就不带请求体。"""
        if form is not None:
            kwargs = {"data": form}
        elif json_body is _NO_BODY:
            kwargs = {}
        else:
            kwargs = {"json": json_body}
        # F43 补 HTTPDNS：直连（没绑出站代理）时用 DoH 解析出的 IP 建连，Host / SNI 仍是原域名；
        # 关闭、有代理、解析不到时 rewrite 原样返回，这里什么都不变
        extensions = None
        if not self._proxy:
            url, headers, extensions = httpdns.rewrite(url, headers)
        try:
            if extensions:
                resp = self._client.request(method, url, headers=headers, extensions=extensions, **kwargs)
            else:
                resp = self._client.request(method, url, headers=headers, **kwargs)
        except httpx.HTTPError as e:
            raise NetworkError(f"{type(e).__name__}: {e}",
                               connect=isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout))) from None
        text = resp.text
        try:
            body = json.loads(text) if text else None
        except ValueError:
            body = None
        return Reply(resp.status_code, body, text, resp.headers)

    def get(self, url: str, headers: dict | None = None) -> Reply:
        return self.request("GET", url, headers)

    def post(self, url: str, headers: dict | None = None, json_body=_NO_BODY) -> Reply:
        return self.request("POST", url, headers, json_body)


class HttpAdapter(BaseAdapter):
    """HTTP 适配器的公共骨架：解析凭据、统计请求数、把两类异常翻成统一结果。"""

    channel = "http"
    verified = True
    # F43 入口主备：登记了入口的适配器（workbuddy / trae）在 prepare 里填这三项；
    # 没登记的适配器行为不变（send 直接发原地址）。
    entry_platform = ""
    entry_edition = "cn"
    entry_bases: tuple[str, ...] = ()

    def __init__(self, credential: str | None = None, dry_run: bool = False, transport=None):
        super().__init__(credential, dry_run)
        self.http = JsonClient(transport)
        self.cred: dict = {}
        self.credential_update: dict = {}    # 续期后要回写账号库的新凭据字段
        self._requests = 0

    def prepare(self) -> None:
        """把凭据 JSON 整理成实例属性；缺关键字段时抛 CredentialError。"""
        self.cred = load(self.credential)
        if self.credential_update:
            # 同一个实例会被 probe / balance / checkin 各 prepare 一次：这次运行里已经续期过，后面就接着用新令牌。
            # 不合并的话每次 prepare 都退回旧令牌，再拿已经轮换过的旧 refreshToken 去续第二次
            self.cred = merge_update(self.cred, self.credential_update)

    def send(self, method: str, url: str, headers: dict | None = None, json_body=_NO_BODY,
             form: dict | None = None) -> Reply:
        plan = self._entry_plan(url)
        if plan is None:
            self._requests += 1
            return self.http.request(method, url, headers, json_body, form)
        bases, suffix = plan
        last_reply: Reply | None = None
        last_error: NetworkError | None = None
        for base in entries.candidates(self.entry_platform, self.entry_edition, bases):
            self._requests += 1
            try:
                reply = self.http.request(method, base + suffix, headers, json_body, form)
            except NetworkError as e:
                entries.note_failure(self.entry_platform, self.entry_edition, base, str(e))
                if e.connect:
                    last_error = e
                    continue
                raise       # 请求可能已经送达：不换入口重发，交给上层按网络故障冷却
            if reply.status in entries.DOWN_STATUSES:
                entries.note_failure(self.entry_platform, self.entry_edition, base, f"HTTP {reply.status}")
                if method.upper() in ("GET", "HEAD"):
                    last_reply = reply
                    continue
                return reply    # 写请求不换入口重发；这个入口已记故障，下一次请求会避开它
            entries.note_success(self.entry_platform, self.entry_edition, base)
            return reply
        if last_reply is not None:
            return last_reply
        raise last_error or NetworkError("没有可用的入口", connect=True)

    def _entry_plan(self, url: str):
        """url 落在本适配器登记的某个入口上时返回 (全部登记入口, 路径后缀)，否则 None。"""
        bases = tuple(str(b).rstrip("/") for b in (self.entry_bases or ()) if str(b).strip())
        if not bases:
            return None
        for base in bases:
            if url == base or url.startswith(base + "/"):
                return bases, url[len(base):]
        return None

    def _guard(self, action):
        """统一出口：凭据问题 / 网络问题翻成结果；续期产生的新凭据挂到 detail 带回 runner。"""
        try:
            self.prepare()
            result = action()
        except CredentialError as e:
            return AdapterResult(result="failed", code="no_credential", message=f"凭据不可用：{e}")
        except NetworkError as e:
            result = AdapterResult(result="cooldown", code="network", retry_after=NETWORK_RETRY_AFTER,
                                   message=f"网络不可达，稍后自动重试（{e}）",
                                   attempts=max(self._requests, 1))
            # 续期已经成功、后面的请求才断网：新凭据照样要带回去。续期令牌多为一次性轮换，
            # 不回写的话库里留着的是已经作废的旧令牌，账号会直接失效
            if self.credential_update:
                result.detail["credential_update"] = dict(self.credential_update)
            return result
        result.attempts = max(self._requests, 1)
        if self.credential_update:
            result.detail.setdefault("credential_update", dict(self.credential_update))
        return result

    def probe(self) -> AdapterResult:
        return self._guard(self._probe)

    def checkin(self) -> AdapterResult:
        return self._guard(self._checkin)

    def balance(self) -> AdapterResult:
        return self._guard(self._balance)

    def claim(self, max_writes: int | None = None) -> AdapterResult:
        return self._guard(lambda: self._claim(max_writes if max_writes is not None else 10 ** 9))

    def refresh(self) -> AdapterResult:
        """手动续期入口；适配器没有续期能力时如实说明。

        客户端正在登录的账号不在这里续期：两边同时轮换 refreshToken 会互相作废（§3.9）。
        """
        if not self.allow_refresh:
            return AdapterResult(result="no_entry", code="refresh_managed_by_client",
                                 message="该账号当前由客户端管理，请在对应客户端里完成续期或重新登录；"
                                         "aiControl 不与客户端抢轮换令牌")
        return self._guard(self._refresh_manual)

    # 子类实现
    def _probe(self) -> AdapterResult:
        raise NotImplementedError

    def _checkin(self) -> AdapterResult:
        raise NotImplementedError

    def _claim(self, max_writes: int) -> AdapterResult:
        raise NotImplementedError

    def _balance(self) -> AdapterResult:
        return AdapterResult(result="no_entry", message=f"{self.platform_name} 没有余额接口，按本地流水记账")

    def _with_balance(self, result: AdapterResult) -> AdapterResult:
        """成功 / 已签后补一次余额；拿不到（包括断网）不影响已经确认的签到结论。"""
        try:
            balance = self._balance()
        except NetworkError:
            return result
        if balance.result == "ok":
            result.points_after = balance.points_after
            result.detail["points"] = balance.points_after
        return result

    def _refresh_manual(self) -> AdapterResult:
        return AdapterResult(result="no_entry", message=f"{self.platform_name} 不支持自动续期，请在客户端重新登录后更新凭据")
