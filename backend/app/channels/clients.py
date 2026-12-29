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
        path = procs.expand_path_template(str(candidate))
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
            "note": spec.get("note") or "", "note_en": spec.get("note_en") or "",
            "flow": spec.get("flow") or "",
            "installed": exe is not None, "exe": exe or "", "version": procs.file_version(exe) if exe else "",
            "running": running(spec), "listening": listening(spec), "port": spec.get("port")}


FLOWS = ("js", "dom", "visit")


def _bad_steps(steps) -> bool:
    return not isinstance(steps, list) or any(
        not isinstance(step, dict) or not step.get("label")
        or not (step.get("click_selector") or step.get("click_text") or step.get("click_js"))
        for step in steps)


def problems(spec: dict) -> list[str]:
    """定位配置的静态自检：缺字段 / 形状不对列成问题清单（空列表 = 通过）。

    只查结构，不判断界面选择器在真实客户端里对不对（那需要装客户端，见 tools/verify_client_specs.py）。
    """
    if not isinstance(spec, dict):
        return ["配置不是对象"]
    out: list[str] = []
    for key in ("key", "name"):
        if not isinstance(spec.get(key), str) or not spec.get(key, "").strip():
            out.append(f"缺少 {key}")
    platforms = spec.get("platforms")
    if not isinstance(platforms, list) or not platforms or any(not (isinstance(p, str) and p.strip()) for p in platforms):
        out.append("platforms 要是非空字符串数组")
    channel = spec.get("channel")
    if channel not in CHANNELS:
        out.append(f"channel 只能是 {' / '.join(CHANNELS)}")
    if channel == "cdp":
        port = spec.get("port")
        if not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535):
            out.append("port 要是 1–65535 的整数")
        flow = spec.get("flow") or "js"
        if flow not in FLOWS:
            out.append(f"flow 只能是 {' / '.join(FLOWS)}")
        elif flow == "js":
            actions = spec.get("actions") if isinstance(spec.get("actions"), dict) else {}
            if any(not (isinstance((actions.get(name) or {}).get("js"), str) and actions[name]["js"].strip())
                   for name in ("status", "claim")):
                out.append("js 流要有 actions.status.js 与 actions.claim.js")
            mapping = spec.get("mapping")
            if not isinstance(mapping, dict) or not mapping.get("checked_in"):
                out.append("js 流要在 mapping 里给出 checked_in")
        elif flow == "dom":
            if not isinstance(spec.get("state_js"), str) or not spec["state_js"].strip():
                out.append("dom 流要有 state_js")
            keywords = spec.get("keywords")
            if not isinstance(keywords, dict) or not keywords.get("already") or not keywords.get("success"):
                out.append("dom 流要有 keywords.already / keywords.success")
            if spec.get("steps") is not None and _bad_steps(spec.get("steps")):
                out.append("steps 每步要有 label 与 click_selector / click_text / click_js 之一")
            if spec.get("balance_steps") is not None and _bad_steps(spec.get("balance_steps")):
                out.append("balance_steps 每步要有 label 与 click_selector / click_text / click_js 之一")
        elif flow == "visit":
            if not isinstance(spec.get("balance_js", ""), str):
                out.append("balance_js 要是字符串")
            if _bad_steps(spec.get("balance_steps") or []):
                out.append("balance_steps 每步要有 label 与 click_selector / click_text / click_js 之一")
            if spec.get("steps") is not None and _bad_steps(spec.get("steps")):
                out.append("steps 每步要有 label 与 click_selector / click_text / click_js 之一")
            if spec.get("read_only") not in (None, True, False):
                out.append("read_only 要是布尔")
    exe = spec.get("exe")
    if not isinstance(exe, dict) or any(not isinstance(exe.get(key) or [], list) for key in ("win", "mac", "linux")):
        out.append("exe 要是 {win / mac / linux: 路径数组}")
    elif not (exe.get("win") or []):
        out.append("exe.win 至少要有一个候选路径")
    process = spec.get("process")
    if not isinstance(process, list) or not process or any(not (isinstance(p, str) and p) for p in process):
        out.append("process 要是非空的进程名数组")
    if not isinstance(spec.get("note", ""), str):
        out.append("note 要是字符串")
    if not isinstance(spec.get("verified"), bool):
        out.append("verified 要是布尔")
    if spec.get("accounts") is not None:
        acc = spec.get("accounts")
        if not isinstance(acc, dict):
            out.append("accounts 要是对象")
        else:
            for key in ("button_js", "popover_js", "click_js"):
                if not (isinstance(acc.get(key), str) and acc[key].strip()):
                    out.append(f"accounts.{key} 要是非空字符串")
            if "__TARGET__" not in str(acc.get("click_js") or ""):
                out.append("accounts.click_js 里要用 __TARGET__ 占位目标账号名")
            if "name_from" in acc and (not isinstance(acc["name_from"], list) or not acc["name_from"]
                                        or any(not isinstance(x, str) or not x.strip() for x in acc["name_from"])):
                out.append("accounts.name_from 要是非空字符串数组")
    if spec.get("fallback") is not None:
        fb = spec.get("fallback")
        if not isinstance(fb, dict):
            out.append("fallback 要是对象")
        else:
            if not (isinstance(fb.get("url_match"), str) and fb["url_match"].strip()):
                out.append("fallback.url_match 要是非空字符串")
            if not (isinstance(fb.get("card_state_js"), str) and fb["card_state_js"].strip()):
                out.append("fallback.card_state_js 要是非空字符串")
            entry = fb.get("entry_text")
            if not isinstance(entry, list) or not entry or any(not isinstance(x, str) or not x.strip() for x in entry):
                out.append("fallback.entry_text 要是非空字符串数组")
    return out
