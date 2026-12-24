"""接管一个桌面客户端（Electron / Chromium 壳）：带调试端口拉起它，给出可以操作的页面。

流程（参照 zaoba 的 clientApp 适配器与 credit-board 的做法）：
  调试端口已经在监听 → 直接连；否则带 --remote-debugging-port=<端口> 拉起 → 等 /json/version →
  按 page_url_match 选页面 → 等页面就绪（ready_js）→ 交给调用方操作 → 用完按配置决定是否退出客户端。

两个容易踩的坑：
  · 单实例锁：客户端已经在运行时再启动一次，参数只会转交给旧进程、新进程自己退出，调试端口永远
    开不出来。所以发现"在运行但没有端口"时默认停下来如实说明；要自动重启得用户明确打开 restart_running。
  · 冷启动：刚连上调试端口时往往一个页面都还没有（VS Code 系客户端要 5~15 秒才出窗口），不能立刻判失败。

拉起时去掉 ELECTRON_RUN_AS_NODE / NODE_OPTIONS：前者和调试参数同时存在时 Electron 客户端会以 Node 模式启动后秒退。
"""
from __future__ import annotations

import os
import subprocess
import sys

from . import ChannelError, cdp, procs

LAUNCH_TIMEOUT = 90.0     # 等调试端口起来
PAGE_TIMEOUT = 40.0       # 等出现可操作的页面
READY_TIMEOUT = 60.0      # 等页面渲染出要用的东西
POLL = 1.0

_now = cdp.time.monotonic
_sleep = cdp.time.sleep


def launch(exe: str, port: int, env_name: str = "", extra_args=()) -> subprocess.Popen:
    command = [exe, *extra_args]
    env = {key: value for key, value in os.environ.items() if key not in ("ELECTRON_RUN_AS_NODE", "NODE_OPTIONS")}
    if env_name:
        env[env_name] = str(port)            # 个别客户端用专用环境变量开调试端口
    else:
        command.append(f"--remote-debugging-port={port}")
    options = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "env": env}
    if sys.platform == "win32":
        # CREATE_NEW_PROCESS_GROUP：关掉 aiControl 时不连带杀掉客户端
        options["creationflags"] = 0x00000200
    else:
        options["start_new_session"] = True
    return subprocess.Popen(command, **options)


class Takeover:
    """用完必须 close()：断开调试连接，并把这次由我们拉起的客户端退出掉（除非配置写明 quit_after=false）。"""

    def __init__(self, spec: dict, restart_running: bool = False):
        self.spec = spec
        self.restart_running = restart_running
        self.name = spec.get("name") or spec.get("key") or "客户端"
        self.port = int(spec.get("port") or cdp.free_port())
        self.page: cdp.Page | None = None
        self.launched = False            # 这次是不是我们拉起的：是的话用完要退出，恢复用户原来的状态
        self.exe = ""

    # -- 主流程 ---------------------------------------------------------------
    def open(self) -> cdp.Page:
        exe = _exe_of(self.spec)
        if cdp.version(self.port) is None:
            if exe is None:
                raise ChannelError("client_missing", f"没找到 {self.name} 客户端：请先安装并登录一次")
            names = self.spec.get("process") or []
            if procs.running(names):
                if not self.restart_running:
                    raise ChannelError("running_no_port",
                                       f"{self.name} 正在运行，但没有开调试端口。请先完全退出（托盘图标右键退出）再试")
                procs.quit(names, exe)      # 用户开了自动重启：先退出，签完保持运行，不打断使用
            self.exe, self.launched = exe, True
            if not self._launch_until_ready(exe, names):
                self.close()
                raise ChannelError("launch_failed",
                                   f"{self.name} 带调试端口启动后没有响应（{int(LAUNCH_TIMEOUT)} 秒超时）")
        else:
            self.launched = False
        target = self._wait_page()
        if target is None:
            self.close()
            raise ChannelError("no_page", f"连上了 {self.name} 的调试端口，但没有可操作的页面（窗口可能被关掉了）")
        page = cdp.Page(target["webSocketDebuggerUrl"])
        self.page = page
        ready = self.spec.get("ready_js")
        if ready and page.wait_for(ready, float(self.spec.get("ready_timeout") or READY_TIMEOUT)) is None:
            self.close()
            raise ChannelError("not_ready", f"{self.name} 的界面没有加载出来（等不到就绪条件），可能未登录或正在更新")
        # 窗口最小化时元素的视口坐标是负的，点不到：按配置把视口固定成正常尺寸再操作
        viewport = self.spec.get("viewport")
        if viewport and len(viewport) == 2:
            try:
                page.viewport(int(viewport[0]), int(viewport[1]))
            except cdp.CdpError:
                pass
        return page

    def connect_target(self, match: str = "", timeout: float = 10.0) -> cdp.Page | None:
        """连到调试端口上匹配的页面（切号后整页刷新 / 任务面板新开的子页面）。

        不接管、不退出客户端；调用方自己负责 close()。端口上暂时没有匹配的页面时按 timeout 等。
        """
        deadline = _now() + max(float(timeout), 0.0)
        while True:
            try:
                target = cdp.pick_page(cdp.targets(self.port), match)
            except Exception:
                target = None
            if target is not None:
                page = cdp.Page(target["webSocketDebuggerUrl"])
                viewport = self.spec.get("viewport")
                if viewport and len(viewport) == 2:
                    try:
                        page.viewport(int(viewport[0]), int(viewport[1]))
                    except cdp.CdpError:
                        pass
                return page
            if _now() >= deadline:
                return None
            _sleep(min(POLL, 0.5))

    def close(self) -> None:
        page, self.page = self.page, None
        if page is not None:
            try:
                page.close()
            except cdp.CdpError:
                pass
        if self.launched and self.spec.get("quit_after", True):
            procs.quit(self.spec.get("process") or [], self.exe)
            self.launched = False

    def __enter__(self) -> cdp.Page:
        return self.open()

    def __exit__(self, *exc) -> None:
        self.close()

    # -- 内部 -----------------------------------------------------------------
    def _launch_until_ready(self, exe: str, names: list[str]) -> bool:
        if self._launch_once(exe):
            return True
        # 单实例锁：上一个实例还没退干净时，新进程把参数转交给旧实例后自己退出，端口永远起不来。再启动一次基本都能成功
        if not procs.running(names):
            self.launched = False            # 进程自己退了，没有可退的东西
            return False
        procs.quit(names, exe)
        return self._launch_once(exe)

    def _launch_once(self, exe: str) -> bool:
        try:
            proc = launch(exe, self.port, self.spec.get("debug_env") or "", self.spec.get("launch_args") or ())
        except OSError as e:
            self.launched = False
            raise ChannelError("launch_failed", f"{self.name} 启动失败（{type(e).__name__}）") from None
        deadline = _now() + LAUNCH_TIMEOUT
        while _now() < deadline:
            if cdp.version(self.port) is not None:
                return True
            if proc.poll() is not None:
                return False                # 进程已经退出，不用再等
            _sleep(POLL)
        return False

    def _wait_page(self):
        match = self.spec.get("page_url_match") or ""
        deadline = _now() + float(self.spec.get("page_timeout") or PAGE_TIMEOUT)
        while True:
            target = cdp.pick_page(cdp.targets(self.port), match)
            if target is not None:
                return target
            if _now() >= deadline:
                return None
            _sleep(POLL)


def _exe_of(spec: dict) -> str | None:
    from . import clients
    return clients.exe_path(spec)
