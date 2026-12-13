"""登录窗口：用系统里已装的 Chrome / Edge 开一个独立配置目录的窗口让用户登录，登录后通过调试协议读 Cookie。

只用于 Cookie 类平台（目前是百度搭子）。独立配置目录意味着：不带用户平时的登录，也不改它；
调试端口只监听 127.0.0.1，拿到 Cookie 就关浏览器。配置目录留在数据目录下，下次还是同一个账号时
往往还登录着，一开窗口就能读到。
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

from .base import FAILED, OK, PENDING, LoginError, LoginFlow
from .cdp import Cdp, CdpError

_WINDOW_FLAGS = ("--no-first-run", "--no-default-browser-check", "--new-window")


def browser_candidates() -> list[Path]:
    if sys.platform == "win32":
        roots = [os.environ.get(name) for name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
        return [Path(root, vendor, app, exe) for root in roots if root for vendor, app, exe in (
            ("Google", "Chrome", "Application/chrome.exe"), ("Microsoft", "Edge", "Application/msedge.exe"))]
    if sys.platform == "darwin":
        return [Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")]
    return [Path(p) for p in ("/usr/bin/google-chrome", "/usr/bin/google-chrome-stable", "/usr/bin/chromium",
                              "/usr/bin/chromium-browser", "/usr/bin/microsoft-edge")]


def find_browser() -> str | None:
    return next((str(p) for p in browser_candidates() if p.is_file()), None)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def launch_browser(exe: str, port: int, profile_dir: Path, url: str) -> subprocess.Popen:
    # 新版 Chrome / Edge 只允许非默认配置目录开调试端口，所以每个账号一个独立目录
    command = [exe, f"--remote-debugging-port={port}", f"--user-data-dir={profile_dir}", *_WINDOW_FLAGS, url]
    options = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        options["creationflags"] = 0x00000200      # CREATE_NEW_PROCESS_GROUP：关掉 aiControl 时不连带杀掉它
    return subprocess.Popen(command, **options)


def cookie_matches(cookies: list, name: str, suffix: str):
    """在 Cookie 列表里找指定名字、且域名为 suffix 或其子域的那一条。"""
    for item in cookies:
        domain = str(item.get("domain") or "").lstrip(".")
        if item.get("name") == name and item.get("value") and (domain == suffix or domain.endswith("." + suffix)):
            return item
    return None


class BrowserCookieFlow(LoginFlow):
    """开一个登录窗口，等指定的 Cookie 出现，再交给 extract 换成凭据。"""

    kind = "cookie"

    def __init__(self, url: str, profile_dir, want: dict[str, str], extract, wait: int = 300,
                 launch=None, cookies=None):
        super().__init__(wait)
        self.url = url
        self.profile_dir = Path(profile_dir)
        self.want = dict(want)
        self._extract = extract
        self._launch = launch        # 测试里换成空函数
        self._cookies = cookies      # 测试里直接给 Cookie 列表
        self._process = None
        self._cdp = None
        self._missing = list(self.want)

    def start(self) -> None:
        exe = find_browser()
        if self._launch is None and not exe:
            raise LoginError("没找到 Chrome 或 Edge：浏览器登录只在装了它们的电脑上可用，手机上请手填凭据")
        self.port = free_port()
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        if self._launch is not None:
            self._launch(self.url)
        else:
            self._process = launch_browser(exe, self.port, self.profile_dir, self.url)
        self.hint = "在弹出的浏览器窗口里完成登录，登录后会自动关闭"

    def _read_cookies(self) -> list[dict]:
        if self._cookies is not None:
            return self._cookies()
        if self._cdp is None:
            self._cdp = Cdp(self.port)
        return self._cdp.cookies()

    def poll(self) -> dict:
        if self._cancelled:
            return {"status": FAILED, "message": "已取消"}
        if time.time() > self.deadline:
            self.close()
            return {"status": FAILED, "message": f"等待登录超时（还缺 {', '.join(self._missing)}），请重新发起"}
        try:
            available = self._read_cookies()
        except CdpError:
            # 浏览器还没起来是正常的，起来了会自己关：关了还没拿到登录态才算失败
            if self._process is not None and self._process.poll() is not None:
                self.close()
                return {"status": FAILED, "message": "浏览器窗口已经关了，还没拿到登录态，请重新发起"}
            return {"status": PENDING, "message": self.hint}
        self._missing = [name for name, suffix in self.want.items() if not cookie_matches(available, name, suffix)]
        if self._missing:
            return {"status": PENDING, "message": f"还没登录或页面还在跳转；还缺 {', '.join(self._missing)}"}
        self.close()
        # 整份 Cookie 都交给 extract：拼完整的 Cookie 头需要其中的每一条
        return {"status": OK, "message": "登录成功", "credential": self._extract(available), "label": None}

    def close(self) -> None:
        if self._closed:
            return
        cdp, self._cdp = self._cdp, None
        if cdp is not None:
            try:
                cdp.call("Browser.close")       # 关掉这个独立配置目录的浏览器实例
            except CdpError:
                pass
            cdp.close()
        process, self._process = self._process, None
        if process is not None:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
        super().close()
