"""外部宿主完成登录：登录页不在后端手里，由宿主打开、盯着，再把登录态报回来。

桌面 / 浏览器模式下后端自己拉起系统浏览器，靠本机回调端口、设备授权轮询或调试协议拿登录态。
有的宿主没有"系统浏览器 + 调试协议"这一套，只有一个应用内页面（安卓壳的内置 WebView，见
android/…/LoginActivity.java）。这时后端只登记一次待完成的登录：
  1. login_service.start 照常准备流程，但不拉浏览器；describe() 给出宿主要用的东西：
     要打开的地址、要拦截的回跳地址、要顺带读 Cookie 的地址；
  2. 宿主每看到页面加载完（或隔几秒）就把「当前地址 + Cookie 快照」报回来（report）；
     地址跳到回跳地址时，这条链接按"粘贴回调链接"同一条路交给流程；
  3. 巡检线程替面板定时问一次流程进度（设备授权要轮询平台，不能等面板来问），有了结论就落库、
     通知宿主收尾，并把结论留到面板来读——面板的轮询和巡检谁先到都只落库一次。

凭据从头到尾只在本模块与 login_service 之间流转：回给宿主的只有 status / message。
"""
from __future__ import annotations

import threading
import time
from contextlib import nullcontext
from urllib.parse import urlsplit

from ..adapters.registry import platform_name
from .base import FAILED, OK, PENDING, LoginFlow
from .browser import BrowserCookieFlow

TICK = 2.0            # 巡检间隔（秒）：和面板轮询一个节奏
KEEP = 3600           # 结论保留多久等面板来读（弹窗早关了没人读的，到点由 login_service 清掉）
COOKIE_LIMIT = 300    # 一次快照最多收多少条；每条值最长 16K
VALUE_LIMIT = 16384


def normalize_cookies(items) -> list[dict]:
    """宿主报回的 Cookie 快照 → 和调试协议读到的同一种形状（name / value / domain / path）。

    宿主多半只能按地址问"发给这个地址的 Cookie 有哪些"（安卓 CookieManager 就是这样），所以每条带的是 url；
    这里换成域名。知道确切域名的宿主可以直接给 domain / path。形状不对的条目跳过，不让一条坏数据毁掉整次登录。
    """
    out = []
    for item in items if isinstance(items, list) else ():
        if not isinstance(item, dict) or len(out) >= COOKIE_LIMIT:
            continue
        name, value = item.get("name"), item.get("value")
        if not isinstance(name, str) or not name or not isinstance(value, str) or not value \
                or len(value) > VALUE_LIMIT:
            continue
        domain, path = item.get("domain"), item.get("path")
        if not isinstance(domain, str) or not domain:
            try:
                domain = urlsplit(str(item.get("url") or "")).hostname or ""
            except ValueError:           # 形状不对的地址（比如括号没配对的 IPv6）：这条不要
                continue
            path = path if isinstance(path, str) and path else "/"
        if not isinstance(path, str) or not path:
            path = "/"
        if domain:
            out.append({"name": name, "value": value, "domain": domain, "path": path})
    return out


class HostedCookieFlow(BrowserCookieFlow):
    """Cookie 类平台的登录窗口换到宿主里：Cookie 由宿主报回来，要访问某个地址（补控制台会话）时也请宿主代劳。
    不找系统浏览器，也不建浏览器配置目录——宿主那边的页面存储不归后端管。"""

    def __init__(self, url: str, want: dict[str, str], extract, settle_urls=(), settle_cookie=None, wait: int = 300):
        self.host_cookies = []          # 宿主最近一次报回的快照
        self.host_navigate = None       # (url) -> None：请宿主把页面带到这个地址
        super().__init__(url, "", want, extract, wait=wait, launch=lambda url: None,
                         cookies=lambda: self.host_cookies, settle_urls=settle_urls,
                         settle_cookie=settle_cookie, navigate=self._navigate)

    def start(self) -> None:
        self.hint = "在登录页完成登录，登录后会自动回到面板"

    def _navigate(self, url: str) -> None:
        if self.host_navigate is not None:
            self.host_navigate(url)


class HostedLogin:
    """登记在 manager 里、顶替 LoginFlow 的那一层（poll / submit / cancel / close 与 LoginFlow 同形）。

    settle(flow, result) 把结论写进账号并回最终的响应（login_service._write_account）；
    notify(session, status, message) 告诉宿主可以收尾了；navigate(session, url) 请宿主把页面带到某个地址。
    scope() 回一个上下文管理器，poll() 整段在它里面跑：巡检线程和宿主的报回线程都没有请求上下文，
    落库要按发起登录的那个用户的 owner 作用域来（login_service 在发起时记下），不然 multi 模式下账号会落到 owner_id=0。
    tick <= 0 时不起巡检线程，由调用方自己调 poll()（测试用）。
    """

    def __init__(self, flow: LoginFlow, settle, notify=None, navigate=None, tick: float = TICK, scope=None):
        self.flow = flow
        self.session_id = ""            # manager.register 之后由 login_service 填
        self._settle = settle
        self._notify = notify or (lambda session, status, message: None)
        self._tick = tick
        self._scope = scope
        self._lock = threading.Lock()
        self._result = None             # 结论（已经落库）；有了之后 poll() 一直回它
        self.done_at = 0.0
        self._stop = threading.Event()
        self._thread = None
        if navigate is not None and isinstance(flow, HostedCookieFlow):
            flow.host_navigate = lambda url: navigate(self, url)

    # 下面几项原样转给里面的流程：login_service 和面板只认流程的这几个字段
    @property
    def platform(self):
        return self.flow.platform

    @property
    def kind(self):
        return self.flow.kind

    @property
    def alias(self):
        return self.flow.alias

    @property
    def account_id(self):
        return self.flow.account_id

    @account_id.setter
    def account_id(self, value):
        self.flow.account_id = value

    @property
    def url(self):
        return self.flow.url

    @property
    def hint(self):
        return self.flow.hint

    @property
    def deadline(self):
        return self.flow.deadline

    @property
    def settled(self) -> bool:
        return self._result is not None

    @property
    def callback(self) -> str:
        """oauth 类流程：页面跳到以它开头的地址就算登录完成（链接里带着会话）。其余流程为空串。"""
        return getattr(self.flow, "callback_url", "") or ""

    @property
    def cookie_urls(self) -> list[str]:
        """cookie 类流程：宿主每回报 Cookie 时顺带要问的地址。CookieManager 这类接口只能按地址问，
        所以把入口页、要补访问的页、以及目标域本身都列上；页面当前所在的地址由宿主自己带上。"""
        if self.flow.kind != "cookie":
            return []
        flow = self.flow
        urls = []
        for candidate in (flow.url, *getattr(flow, "settle_urls", ()),
                          *(f"https://{suffix}/" for suffix in flow.want.values())):
            if candidate.startswith(("http://", "https://")) and candidate not in urls:
                urls.append(candidate)
        return urls

    def describe(self) -> dict:
        """交给宿主的开场信息。没有凭据：只有地址、要盯的回跳、要读 Cookie 的地址和时限。"""
        flow = self.flow
        return {"session_id": self.session_id, "platform": flow.platform, "kind": flow.kind, "url": flow.url,
                "callback": self.callback, "cookie_urls": self.cookie_urls,
                "expires_in": max(int(flow.deadline - time.time()), 0),
                "title": f"登录 {platform_name(flow.platform)}", "message": flow.hint}

    def report(self, url: str = "", cookies=None) -> dict:
        """宿主报回一次页面状态。只回进度，不回凭据：已经有结论的（多半是取消之后壳慢半拍才报）不再收登录态，
        拿到的也只是那条结论的进度——账号信息和测试连接的结果是给面板的整份响应，不往宿主带。"""
        if not self.settled:
            if cookies is not None and isinstance(self.flow, HostedCookieFlow):
                self.flow.host_cookies = list(cookies)
            callback = self.callback
            if callback and url.startswith(callback):
                self.flow.submit(url)   # 和"粘贴回调链接"走同一条路
        result = self.poll()
        return {"status": result["status"], "message": result.get("message", "")}

    def poll(self) -> dict:
        """问一次进度；有了结论就地落库（只落一次）并通知宿主。之后一直回同一个结论。"""
        result, push = None, None
        with self._lock, self._bound():
            result = self._result
            if result is None:
                result = self.flow.poll()
                if result["status"] != PENDING:
                    if result["status"] == OK:
                        result = self._settle(self.flow, result)    # 失败的结论不写库
                    self._result, self.done_at, push = result, time.time(), result
                    self._forget_cookies()
        if push is not None:
            self._stop.set()
            self._notify(self, push["status"], push.get("message", ""))
        return result

    def submit(self, value: str) -> None:
        self.flow.submit(value)

    def cancel(self) -> None:
        """取消。已经有结论的（登录恰好成功了）不动结论——账号已经建了，不能报成"已取消"。"""
        push = None
        with self._lock:
            if self._result is None:
                self.flow.cancel()
                self._result = {"status": FAILED, "message": "已取消"}
                self.done_at = time.time()
                push = self._result
                self._forget_cookies()
        self._stop.set()
        if push is not None:
            self._notify(self, "cancelled", push["message"])

    def _bound(self):
        """把 poll() 这一段放回发起人的 owner 作用域里。没有给 scope（测试直接构造）就什么都不做。"""
        return self._scope() if self._scope is not None else nullcontext()

    def _forget_cookies(self) -> None:
        """有了结论就用不着 Cookie 快照了：不让登录态在内存里留到结论被读走。"""
        if isinstance(self.flow, HostedCookieFlow):
            self.flow.host_cookies = []

    def expired(self) -> bool:
        return self._result is not None and time.time() - self.done_at > KEEP

    def watch(self) -> None:
        if self._tick > 0 and self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="login-host-watch", daemon=True)
            self._thread.start()

    def _loop(self) -> None:
        logged = False
        while not self._stop.wait(self._tick):
            try:
                if self.poll()["status"] != PENDING:
                    return
            except Exception:
                # 落库时出了岔子（库被占住之类）：线程不能死，下一拍再试；面板和壳来问时看到的也是同一个异常。
                # 第一次失败记进运行日志（带异常栈，写盘前脱敏），不然这里只是在悄悄地重试
                if not logged:
                    logged = True
                    from ..services import runlog
                    runlog.exception("login", "应用内登录页的巡检线程问进度时出错，下一拍重试")

    def close(self) -> None:
        self._stop.set()
        self.flow.close()
