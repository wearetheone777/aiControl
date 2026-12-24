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
import re
import subprocess
import sys

from . import ChannelError, cdp, procs

LAUNCH_TIMEOUT = 90.0     # 等调试端口起来
PAGE_TIMEOUT = 40.0       # 等出现可操作的页面
READY_TIMEOUT = 60.0      # 等页面渲染出要用的东西
POLL = 1.0

_now = cdp.time.monotonic
_sleep = cdp.time.sleep

# spec 来自可被数据目录覆盖的客户端配置：读出来先按白名单校验，非法直接拒绝（不拉起、不结束进程）
_PROCESS_NAME = re.compile(r"^[\w.-]{1,128}$", re.UNICODE)
_LAUNCH_ARG = re.compile(r"^-[A-Za-z0-9][A-Za-z0-9_\-./:=,@*%]{0,255}$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_MAX_LAUNCH_ARGS = 32
_MAX_PATH = 1024


def _checked_spec(spec) -> dict:
    if not isinstance(spec, dict):
        raise ChannelError("bad_spec", "客户端配置必须是对象")
    process = spec.get("process")
    if process is not None:
        if (not isinstance(process, list) or len(process) > 32
                or not all(isinstance(name, str) and _PROCESS_NAME.match(name) for name in process)):
            raise ChannelError("bad_spec", "客户端配置的 process 必须是进程名数组")
    exe = spec.get("exe")
    if exe is not None:
        if not isinstance(exe, dict):
            raise ChannelError("bad_spec", "客户端配置的 exe 必须是按系统分组的路径表")
        for key, paths in exe.items():
            if not isinstance(key, str) or not isinstance(paths, list) or len(paths) > 32:
                raise ChannelError("bad_spec", "客户端配置的 exe 路径表不合法")
            for path in paths:
                if (not isinstance(path, str) or not path or len(path) > _MAX_PATH
                        or any(ch in path for ch in ("\x00", "\r", "\n"))):
                    raise ChannelError("bad_spec", "客户端配置的 exe 路径不合法")
    args = spec.get("launch_args")
    if args is not None:
        if not isinstance(args, (list, tuple)) or len(args) > _MAX_LAUNCH_ARGS:
            raise ChannelError("bad_spec", "客户端配置的 launch_args 必须是字符串数组")
        for arg in args:
            if not isinstance(arg, str) or not _LAUNCH_ARG.match(arg):
                raise ChannelError("bad_spec", "客户端配置的 launch_args 含不允许的参数")
    env_name = spec.get("debug_env")
    if env_name not in (None, "") and (not isinstance(env_name, str) or not _ENV_NAME.match(env_name)):
        raise ChannelError("bad_spec", "客户端配置的 debug_env 不是合法的环境变量名")
    return spec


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
        self.proc: subprocess.Popen | None = None   # 这次拉起的进程：退出只按它的 PID（校验 exe）

    # -- 主流程 ---------------------------------------------------------------
    def open(self) -> cdp.Page:
        _checked_spec(self.spec)
        exe = _exe_of(self.spec)
        if cdp.version(self.port) is None:
            if exe is None:
                raise ChannelError("client_missing", f"没找到 {self.name} 客户端：请先安装并登录一次")
            names = self.spec.get("process") or []
            if procs.running(names):
                if not self.restart_running:
                    raise ChannelError("running_no_port",
                                       f"{self.name} 正在运行，但没有开调试端口。请先完全退出（托盘图标右键退出）再试")
                procs.quit_verified(names, exe)   # 用户开了自动重启：先退出 exe 校验过的客户端
            self.exe, self.launched = exe, True
            if not self._launch_until_ready(exe):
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
            self._terminate_proc(self.exe)
            self.launched = False

    def __enter__(self) -> cdp.Page:
        return self.open()

    def __exit__(self, *exc) -> None:
        self.close()

    # -- 内部 -----------------------------------------------------------------
    def _terminate_proc(self, exe: str) -> None:
        """只结束这次由我们拉起、且仍然活着的那个进程：按 PID + 校验 exe 路径，绝不按进程名全杀。"""
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if proc.poll() is not None:      # 已经自己退出：PID 可能被复用，不能再杀
                return
        except (OSError, ValueError):
            return
        pid = getattr(proc, "pid", None)
        if not isinstance(pid, int) or pid <= 0:
            return
        try:
            procs.quit_pid(pid, exe)
        except (OSError, ValueError):
            pass

    def _launch_until_ready(self, exe: str) -> bool:
        if self._launch_once(exe):
            return True
        # 单实例锁：我们这次拉起、还活着的进程可能占着锁，带调试端口的参数只被转交给它后自己退出。
        # 只按这个 PID（校验 exe）结束它再启动一次；别人开的实例不碰。
        if self.proc is not None and self.proc.poll() is None:
            self._terminate_proc(exe)
            return self._launch_once(exe)
        self.launched = False                # 进程自己退了，没有可退的东西
        return False

    def _launch_once(self, exe: str) -> bool:
        try:
            proc = launch(exe, self.port, self.spec.get("debug_env") or "", self.spec.get("launch_args") or ())
        except OSError as e:
            self.launched = False
            raise ChannelError("launch_failed", f"{self.name} 启动失败（{type(e).__name__}）") from None
        self.proc = proc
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
