"""可接管的桌面客户端登记：每个客户端一份定位配置，app/channels/specs/<key>.json。

配置里只有"事实"——可执行文件在哪、进程叫什么、调试端口、选哪一页、页面就绪的判据、
每个动作在页面里调什么。客户端升级后界面和内部接口会变（风险表里的"客户端版本漂移"），
所以这些不写死在代码里：改完配置下次就生效，不用重新打包。

用户可以覆盖内置配置：在数据目录的 channel-clients/ 下放同名 JSON，顶层的同名键以它为准
（没装某客户端的机器、或客户端改版后，在这里修）。文件写坏了不生效，照旧用内置的那份。

加载时机：第一次用到时读盘并缓存；测试和"面板里改了覆盖文件"后用 reload() 清缓存。
"""
from __future__ import annotations

import json
import os
import socket
import sys
from pathlib import Path

from .. import config
from . import procs

BUILT_IN = Path(__file__).with_name("specs")
OVERRIDE_DIR = "channel-clients"
CHANNELS = ("cdp", "gui")

_specs: dict[str, dict] | None = None


def os_key() -> str | None:
    """配置里 exe 字段的键：win / mac / linux；安卓上没有可接管的客户端。"""
    if on_android():
        return None
    return "mac" if sys.platform == "darwin" else "linux" if sys.platform.startswith("linux") else "win"


def on_android() -> bool:
    # bootstrap 在导入后端前设置 AICTRL_HOST；没设时按安卓系统的环境变量认
    return os.environ.get("AICTRL_HOST") == "android" or bool(os.environ.get("ANDROID_ROOT"))


def _read(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("key"), str) or not isinstance(data.get("name"), str):
        return None
    if not isinstance(data.get("platforms"), list) or data.get("channel") not in CHANNELS:
        return None
    return data


def reload() -> dict[str, dict]:
    """重新读一遍内置配置和数据目录里的覆盖文件，返回 {key: 配置}。"""
    global _specs
    specs: dict[str, dict] = {}
    for path in sorted(BUILT_IN.glob("*.json")):
        spec = _read(path)
        if spec:
            specs[spec["key"]] = spec
    for path in sorted((config.DATA_DIR / OVERRIDE_DIR).glob("*.json")):
        override = _read(path)
        if override:
            specs[override["key"]] = {**specs.get(override["key"], {}), **override}
    _specs = specs
    return specs


def all() -> dict[str, dict]:
    return reload() if _specs is None else _specs


def get(key: str) -> dict | None:
    return all().get(key)


def for_platform(platform: str) -> list[dict]:
    """能操作这个平台的客户端配置，按 key 排序，结果稳定。"""
    specs = all()
    return [specs[key] for key in sorted(specs) if platform in (specs[key].get("platforms") or [])]


def exe_path(spec: dict) -> str | None:
    """这台机器上客户端的可执行文件；没装返回 None。配置里先写的优先。"""
    candidates = ((spec.get("exe") or {}).get(os_key() or "") or [])
    for candidate in candidates:
        path = procs.expand(str(candidate))
        if os.path.isfile(path):
            return path
    return None


def running(spec: dict) -> bool:
    return bool(procs.running(spec.get("process") or []))


def listening(spec: dict) -> bool:
    """调试端口是不是在监听。

    先做一次很短的 TCP 探测再走 CDP：调试端口没开时，Windows 上回环 HTTP 连接要等约 2 秒才失败，
    而 /api/capabilities 每次渲染设置页都会调一遍，白等 4 秒。
    """
    from . import cdp
    port = int(spec.get("port") or 0)
    if not port:
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.25)
        try:
            if sock.connect_ex(("127.0.0.1", port)) != 0:
                return False
        except OSError:
            return False
    return cdp.version(port) is not None


def public(spec: dict) -> dict:
    """给面板看的客户端状态。"""
    exe = exe_path(spec)
    return {"key": spec["key"], "name": spec["name"], "platforms": spec.get("platforms") or [],
            "channel": spec.get("channel"), "verified": bool(spec.get("verified")),
            "note": spec.get("note") or "", "flow": spec.get("flow") or "",
            "installed": exe is not None, "exe": exe or "", "version": procs.file_version(exe) if exe else "",
            "running": running(spec), "listening": listening(spec), "port": spec.get("port")}
