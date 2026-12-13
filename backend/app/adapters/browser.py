"""浏览器通道适配器：把自定义平台模板的步骤放到真实浏览器页面里执行（P10）。

为什么复用请求模板而不是另写站点适配器：模板已经把"调哪个地址、怎么判成功 / 已签 /
登录失效"写清楚了；HTTP 通道失败的原因往往只是没有 Cookie 会话。同一个模板放进页面
上下文里 fetch，就带着 profile 里的登录态，结论口径完全一致（判条件、取值路径都复用）。

对应 §3.7 的三种触发条件（由 HTTP 适配器在响应里识别，见 generic.detect_browser_reason）：
  browser_session  站点只认浏览器会话（HTTP 401 / 登录页），浏览器 profile 里可能有
  challenge        Cloudflare / Turnstile 质询页
  html_response    接口返回 HTML（接口改版或需要前端渲染），但网页本身可用

本模块只负责"模板在浏览器里跑"；浏览器进程与页面由 channels/browser.py 管。
"""
from __future__ import annotations

import json

from ..channels import browser as browser_channel
from .base import AdapterResult
from .generic import GenericAdapter, detect_browser_reason  # noqa: F401  触发判定与 HTTP 通道共用
from .http import NetworkError, Reply, _NO_BODY

# 浏览器通道的"用不了"结果码：ChainedAdapter 据此保留 HTTP 的原始结论
UNAVAILABLE_CODES = ("browser_not_installed", "browser_launch_failed", "browser_fetch_failed",
                     "browser_closed", "browser_login_required")


class BrowserSiteAdapter(GenericAdapter):
    """模板驱动的浏览器适配器。page 可以不传（自己开会话），也可以注入（首次登录时复用可见窗口）。"""

    channel = "browser"
    verified = True

    def __init__(self, credential: str | None = None, dry_run: bool = False, template: dict | None = None,
                 platform_key: str = "custom", platform_name: str = "自定义平台",
                 account_id: int | None = None, page=None, visible: bool = False, opener=None,
                 owned_page: bool | None = None):
        super().__init__(credential, dry_run, transport=None, template=template,
                         platform_key=platform_key, platform_name=platform_name)
        self.account_id = account_id
        self._page = page
        self._visible = visible
        self._opener = opener or browser_channel.open_session
        # 页面/会话是自己开的才负责关闭；注入的（首次登录流程里打开的可见窗口）由它自己管
        self._owned = (page is None) if owned_page is None else owned_page

    # ---- 生命周期
    def prepare(self) -> None:
        # 浏览器通道的登录态在 profile 里，不依赖账号库里的 HTTP 凭据；
        # 模板里的 {字段} 占位符在浏览器通道里没有意义（登录态不来自凭据），
        # 但 {today}/{date}/{ts}/{unix} 这些内置占位符照常渲染
        from datetime import datetime
        from .. import config
        today = config.today().isoformat()
        now = datetime.now()
        self.ctx = {"today": today, "date": today,
                    "ts": now.strftime("%Y-%m-%dT%H:%M:%S"), "unix": int(now.timestamp())}

    def _ensure_page(self):
        if self._page is not None:
            return self._page
        if self.account_id is None:
            raise browser_channel.BrowserError("浏览器通道没有绑定账号，无法确定用哪个 profile",
                                               "browser_launch_failed")
        session = self._opener(self.account_id, visible=self._visible)
        self._page = session.page
        return self._page

    def _release(self) -> None:
        # 注入的页面（首次登录流程打开的可见窗口）由它自己管，这里不清；
        # 自己开会话的适配器跑完动作关会话并释放页面，避免留 headless 进程
        if self._owned and self.account_id is not None:
            browser_channel.close_session(self.account_id)
            self._page = None

    def _run(self, action):
        try:
            return action()
        except browser_channel.BrowserError as e:
            return AdapterResult(result="failed", code=e.code, message=e.message, attempts=1)
        finally:
            # probe / balance 结束就放掉；checkin 成功后 _with_balance 还在同一次调用里，
            # 所以放在公共出口才能覆盖三个动作。ChainedAdapter 切换通道后会复用同一实例，
            # 但一次 run_checkin 里 probe → balance → checkin 是三次独立调用，每次都会重开
            # 一个 headless 浏览器（冷启动 2–5 秒），换来的好处是不留后台进程。
            self._release()

    # ---- 请求：在页面里 fetch
    def send(self, method: str, url: str, headers: dict | None = None, json_body=_NO_BODY,
             form: dict | None = None) -> Reply:
        page = self._ensure_page()
        self._requests += 1
        data = browser_channel.fetch(page, method, url, headers,
                                     None if json_body is _NO_BODY else json_body, form)
        if data.get("error"):
            raise NetworkError(f"页面内请求失败：{data.get('text', '')[:160]}")
        text = str(data.get("text") or "")
        status = int(data.get("status") or 0)
        try:
            body = json.loads(text) if text else None
        except ValueError:
            body = None
        return Reply(status, body, text)

    # ---- 三个动作：包一层结果释放
    def probe(self) -> AdapterResult:
        result = self._run(super().probe)
        if result.result == "no_session":
            # 浏览器里也没有登录态：这是"需要先登录"，不是普通失败
            result.code = "browser_login_required"
            result.message = (f"浏览器里也没有登录 {self.platform_name}："
                              f"请点「浏览器登录」在打开的窗口里登录一次")
        return result

    def checkin(self) -> AdapterResult:
        return self._run(super().checkin)

    def balance(self) -> AdapterResult:
        return self._run(super().balance)
