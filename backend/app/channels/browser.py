"""系统浏览器兜底通道（P10）：带调试端口的 Edge / Chrome，每账号一个 profile 目录。

为什么不引入 Playwright / 浏览器内核（§3.7）：系统已装的 Edge 或 Chrome 就够用，
带 `--remote-debugging-port` 启动后复用 P7 的 CDP 客户端操作页面；不下载 500 MB 的内核。

关键约定：

- **每账号一个 `--user-data-dir`**（`data/browser/<账号 id>/`）。首次登录弹可见窗口，
  用户自己完成登录，登录态落在该 profile 里；之后默认 headless。
- **登录态就是 profile 目录本身**。aiControl 不保存、不读取浏览器的 Cookie；
  "是否已登录"由适配器在页面里调一次只读接口判断（见 adapters/browser.py）。
- **只关自己拉起来的进程**：会话登记表里记着 Popen，关闭时按进程树结束；
  用户在别处开着的浏览器不受影响。
- **空闲自动关闭**：适配器可能被 runner 用一次就丢下，会话 5 分钟没有新请求就自己关掉，
  不让 headless 浏览器一直占内存。

质询页（Cloudflare / Turnstile）在这里只做识别与等待上限；"要不要人点"由流程层决定。
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

from .. import config
from . import cdp

IDLE_SECONDS = 300.0          # 会话空闲这么久就自动关闭
CHALLENGE_MARKERS = ("cdn-cgi/challenge-platform", "challenges.cloudflare.com", "turnstile")
PROFILE_DIR = "browser"

_sessions: dict[int, "Browser"] = {}
_lock = threading.Lock()


class BrowserError(Exception):
    """浏览器起不来 / 连不上 / 页面拿不到。"""
    def __init__(self, message: str, code: str = "browser_error"):
        super().__init__(message)
        self.message = message
        self.code = code


# ---------------------------------------------------------------- 浏览器定位

def exe_candidates() -> list[str]:
    """这台系统上可能装着的 Chromium 系浏览器（Edge 优先：Windows 自带）。"""
    import os
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA") or ""
        program = os.environ.get("ProgramFiles") or r"C:\Program Files"
        program86 = os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)"
        return [str(Path(program86) / "Microsoft/Edge/Application/msedge.exe"),
                str(Path(program) / "Microsoft/Edge/Application/msedge.exe"),
                str(Path(local) / "Microsoft/Edge/Application/msedge.exe") if local else "",
                str(Path(program) / "Google/Chrome/Application/chrome.exe"),
                str(Path(program86) / "Google/Chrome/Application/chrome.exe"),
                str(Path(local) / "Google/Chrome/Application/chrome.exe") if local else ""]
    if sys.platform == "darwin":
        return ["/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
    return ["/usr/bin/microsoft-edge", "/usr/bin/microsoft-edge-stable",
            "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable", "/usr/bin/chromium"]


def find_exe() -> str | None:
    for candidate in exe_candidates():
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def installed() -> bool:
    return find_exe() is not None


def profile_dir(account_id: int) -> Path:
    return config.DATA_DIR / PROFILE_DIR / str(int(account_id))


def profile_exists(account_id: int) -> bool:
    folder = profile_dir(account_id)
    return folder.is_dir() and any(folder.iterdir())


# ---------------------------------------------------------------- 启动与关闭

class Browser:
    """一次浏览器会话：一个 profile、一个调试端口、一个页面。

    spawn 可注入（测试里换成假进程），exe / port 也可注入。
    """

    def __init__(self, account_id: int, visible: bool = False, exe: str | None = None,
                 spawn=None, port: int | None = None, timeout: float = 30.0):
        self.account_id = int(account_id)
        self.visible = visible
        self.exe = exe or find_exe() or ""
        self._spawn = spawn
        self.port = int(port or cdp.free_port())
        self.timeout = timeout
        self.process = None
        self.page: cdp.Page | None = None
        self._idle_timer: threading.Timer | None = None
        self._closed = False

    # ---- 生命周期
    def open(self, url: str = "about:blank") -> cdp.Page:
        if not self.exe:
            raise BrowserError("这台机器上没有 Edge / Chrome，浏览器兜底通道不可用", "browser_not_installed")
        folder = profile_dir(self.account_id)
        folder.mkdir(parents=True, exist_ok=True)
        args = [self.exe,
                f"--remote-debugging-port={self.port}",
                f"--user-data-dir={folder}",
                "--no-first-run", "--no-default-browser-check", "--disable-sync",
                "--disable-background-networking", "--disable-extensions",
                "--disable-component-update", "--disable-features=Translate"]
        if not self.visible:
            args.append("--headless=new")
        args.append(url or "about:blank")
        try:
            self.process = (self._spawn or _spawn)(args)
        except OSError as e:
            raise BrowserError(f"启动浏览器失败：{e}", "browser_launch_failed") from None
        page = self._wait_page()
        self.page = page
        self._arm()
        return page

    def _wait_page(self) -> cdp.Page:
        deadline = time.monotonic() + self.timeout
        last = ""
        while time.monotonic() < deadline:
            if self.process is not None and getattr(self.process, "returncode", None) is not None:
                raise BrowserError(f"浏览器启动后退出了（返回码 {self.process.returncode}）", "browser_launch_failed")
            target = cdp.pick_page(cdp.targets(self.port))
            if target:
                page = cdp.Page(target["webSocketDebuggerUrl"])
                try:
                    page.connect()
                    return page
                except cdp.CdpError as e:
                    last = e.args[0] if e.args else str(e)
            time.sleep(0.5)
        raise BrowserError(f"浏览器调试端口 {self.port} 在 {self.timeout:.0f} 秒内没有就绪{('（' + last + '）') if last else ''}",
                           "browser_launch_failed")

    def close(self) -> None:
        with _lock:
            self._closed = True
            self._cancel_timer()
        if self.page is not None:
            try:
                self.page.close()
            except Exception:
                pass
            self.page = None
        process = self.process
        self.process = None
        if process is None:
            return
        if getattr(process, "returncode", None) is not None:
            return
        try:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)],
                               capture_output=True, timeout=15, **hidden_options())
            else:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
        except (OSError, subprocess.SubprocessError):
            pass

    # ---- 空闲计时
    def touch(self) -> None:
        with _lock:
            if self._closed:
                return
            self._cancel_timer()
            self._arm()

    def _arm(self) -> None:
        self._idle_timer = threading.Timer(IDLE_SECONDS, self.close)
        self._idle_timer.daemon = True
        self._idle_timer.start()

    def _cancel_timer(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    # ---- 页面操作
    def goto(self, url: str) -> cdp.Page:
        page = self.page or self.open(url)
        page.navigate(url)
        return page

    def fetch(self, method: str, url: str, headers: dict | None = None, json_body=None, form: dict | None = None) -> dict:
        """在页面上下文里发一个 fetch：同源请求自动带 Cookie，等价于用户在这个站点里操作。"""
        page = self.page
        if page is None or self._closed:
            raise BrowserError("浏览器会话已经关闭", "browser_closed")
        self.touch()
        data = fetch(page, method, url, headers, json_body, form)
        return data


def _spawn(args: list[str]) -> subprocess.Popen:
    return subprocess.Popen(args, **hidden_options())


def hidden_options() -> dict:
    """拉起浏览器时不弹控制台（Windows）；浏览器窗口本身由 visible 决定。"""
    return {"creationflags": 0x08000000} if sys.platform == "win32" else {}


# ---------------------------------------------------------------- 会话登记

def open_session(account_id: int, url: str = "about:blank", visible: bool = False,
                 timeout: float = 30.0, spawn=None, exe: str | None = None, port: int | None = None) -> Browser:
    """拿到这个账号的浏览器会话：已在运行就复用，否则新开一个。"""
    with _lock:
        existing = _sessions.get(int(account_id))
    if existing is not None and existing.page is not None and not existing._closed:
        if url and url != "about:blank":
            existing.goto(url)
        existing.touch()
        return existing
    browser = Browser(account_id, visible=visible, exe=exe, spawn=spawn, port=port, timeout=timeout)
    browser.open(url)
    with _lock:
        _sessions[int(account_id)] = browser
    return browser


def session(account_id: int) -> Browser | None:
    with _lock:
        browser = _sessions.get(int(account_id))
    return browser if browser is not None and not browser._closed else None


def close_session(account_id: int) -> bool:
    with _lock:
        browser = _sessions.pop(int(account_id), None)
    if browser is None:
        return False
    browser.close()
    return True


def close_all() -> None:
    with _lock:
        browsers = list(_sessions.values())
        _sessions.clear()
    for browser in browsers:
        browser.close()


def active_sessions() -> dict[int, "Browser"]:
    """当前登记着的浏览器会话（账号 id → Browser），给面板与能力矩阵看。"""
    with _lock:
        return {account_id: item for account_id, item in _sessions.items() if not item._closed}


# ---------------------------------------------------------------- 页面内请求

_FETCH_JS = """(async () => {
  const init = {method: %s, headers: %s, credentials: 'include', redirect: 'follow'};
  %s
  try {
    const r = await fetch(%s, init);
    return {status: r.status, text: await r.text(), type: (r.headers.get('content-type') || '')};
  } catch (e) {
    return {status: 0, text: String((e && e.message) || e), type: '', error: true};
  }
})()"""


def fetch(page, method: str, url: str, headers: dict | None = None, json_body=None, form: dict | None = None) -> dict:
    """在页面里 fetch 一个地址，返回 {status, text, type}；网络层失败时 error=True、status=0。

    页面里的 fetch 受同源策略约束，但这里请求的就是同一个站点（模板的 base_url），
    所以与用户在页面里点按钮等价；跨站地址会被浏览器拦下，正好也是我们不想支持的用法。
    """
    init_headers = dict(headers or {})
    body_js = ""
    if form is not None:
        init_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        body_js = ("const _p = new URLSearchParams(%s); init.body = _p.toString();"
                   % json.dumps({str(k): "" if v is None else str(v) for k, v in form.items()}, ensure_ascii=False))
    elif json_body is not None:
        init_headers.setdefault("Content-Type", "application/json")
        body_js = "init.body = %s;" % json.dumps(json.dumps(json_body, ensure_ascii=False), ensure_ascii=False)
    expression = _FETCH_JS % (json.dumps(method.upper()),
                              json.dumps(init_headers, ensure_ascii=False),
                              body_js,
                              json.dumps(url, ensure_ascii=False))
    try:
        value = page.eval(expression, timeout=30)
    except cdp.CdpError as e:
        raise BrowserError(f"页面内请求失败：{e}", "browser_fetch_failed") from None
    if not isinstance(value, dict):
        raise BrowserError("页面内请求没有返回结果", "browser_fetch_failed")
    if value.get("error"):
        raise BrowserError(f"页面内请求失败：{str(value.get('text') or '')[:160]}", "browser_fetch_failed")
    return value


# ---------------------------------------------------------------- 质询页

def looks_like_challenge(text: str) -> bool:
    """响应/页面里有没有 Cloudflare / Turnstile 的质询特征（§3.7 条件②）。"""
    lowered = (text or "").lower()
    return any(marker in lowered for marker in CHALLENGE_MARKERS)


def wait_challenge(page, timeout: float = 60.0, interval: float = 2.0) -> str:
    """等质询页自己走完。返回 "passed" / "human" / "timeout"。

    "human"：页面上出现了需要人点的控件（勾选框 / 按钮），自动等待不会有用 —— 由流程层
    切回可见窗口并通知用户；"timeout"：到上限还没过，同样交给流程层处理，不无限重试。
    """
    deadline = time.monotonic() + timeout
    while True:
        try:
            state = page.eval("""(() => {
              const t = (document.body && document.body.innerText) || '';
              const html = document.documentElement ? document.documentElement.innerHTML : '';
              const challenge = /cdn-cgi\\/challenge-platform|challenges\\.cloudflare\\.com|turnstile/i.test(html) ||
                                /just a moment|verify you are human|请稍候|人机验证/i.test(t);
              const interactive = !!document.querySelector('input[type=checkbox], #challenge-stage button, .cf-turnstile');
              return {challenge, interactive, title: document.title || ''};
            })()""")
        except cdp.CdpError:
            state = None
        if isinstance(state, dict) and not state.get("challenge"):
            return "passed"
        if isinstance(state, dict) and state.get("interactive"):
            return "human"
        if time.monotonic() >= deadline:
            return "timeout"
        time.sleep(interval)
