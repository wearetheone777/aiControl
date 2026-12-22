"""宿主能力矩阵：当前这台机器、这种运行形态下，哪些能力可用。接口是 GET /api/capabilities。

同一个后端跑在三种地方：桌面安装包（Tauri，desktop_main.py 拉起）、浏览器模式（python run.py）、
安卓 App（Chaquopy）。多数扩展能力依赖桌面客户端或系统接口，安卓上没有：
面板据这里的返回隐藏入口，通道选择（services/channel_service.py）跳过宿主不支持的动作，
不让用户点了才知道"这台设备做不了"。

两项通道相关的开关也存这里（settings 表，面板"桌面能力"卡片里改）：
  channel_fallback  HTTP 走不通时（登录失效 / 渠道拦截 / 没有凭据）改走本机客户端，默认关；
  channel_restart   客户端在运行但没开调试端口时自动重启它来接管，默认关 —— 重启会打断正在用的客户端。
"""
from __future__ import annotations

import json
import os
import secrets
import sys
import threading
import time

from .. import db
from ..adapters import local
from ..channels import browser, clients, gui, keys
from . import autostart

DESKTOP, BROWSER, ANDROID = "desktop", "browser", "android"
FLAGS = {
    "channel_fallback": {"name": "HTTP 走不通时改走本机客户端",
                         "hint": "登录失效、被渠道拦截（11-128）、账号没有填凭据这三种情况，改由本机已登录的客户端去签到。"
                                 "冷却和普通失败不会触发。客户端通道没有用过真实账号核对，建议先手动试一次。"},
    "channel_restart": {"name": "客户端没开调试端口时自动重启",
                        "hint": "接管要求客户端带着调试端口启动；它已经在运行时默认只提示、不动它。"
                                "打开后 aiControl 会先退出它再重新启动，签完保持运行 —— 会打断正在进行的对话。"},
}

# 能力键 → (名称, 说明)；值为 False 的几项是后面几期才做的，先列出来，面板显示"后续版本"
CAPABILITIES = {
    "http": ("HTTP 接口", "用账号库里加密保存的凭据直接调平台接口"),
    "local_import": ("读本机客户端登录态", "只读这台电脑上已登录客户端的登录文件，免手填凭据"),
    "cdp": ("接管客户端（CDP）", "带调试端口启动客户端，在它的界面里调它自己的签到接口；窗口最小化也能跑"),
    "rpc": ("客户端代发（wbipc）", "让运行中的 WorkBuddy 客户端用它自己的登录态发请求，aiControl 不接触凭据"),
    "gui": ("界面点击", "按窗口比例坐标或无障碍树里的文字点击，给没有调试端口的界面用；需要已解锁的桌面"),
    "process_keys": ("进程密钥", "解开 WorkBuddy 5.6.2+ 加密保存的登录态（内存扫描 / --inspect，逐次确认）"),
    "screenshots": ("截图留证", "每次经客户端通道的操作截一张图，保留 7 天"),
    "login_switch": ("登录态切换", "把本机客户端切到指定账号"),
    "gateway": ("OpenAI 兼容网关", "把账号池的额度以 OpenAI / Anthropic / Codex 兼容协议暴露给本机其他工具，"
                          "路径前缀 /gateway，默认关闭"),
    "browser_fallback": ("浏览器兜底", "站点只认浏览器会话、返回质询页或 HTML 时，用系统 Edge / Chrome 补上"),
    "login_webview": ("应用内登录页", "安卓 App 在应用内打开平台登录页，登录后自动读取登录态并回到面板；"
                                     "桌面端和浏览器模式改用系统浏览器登录"),
}
LATER = ()      # 后续期才做的能力：宿主再强也不可用（当前没有）

# ---- 危险操作的二次确认票据（step-up） ----
# 读客户端进程内存取密钥、界面点击这类操作除了请求体里的 confirm 布尔，还要带服务端签发的一次性票据：
# 绑定动作与当前登录用户、60 秒内有效、用一次即作废；进程内存储，重启即清空。
STEPUP_TTL = 60.0
STEPUP_ACTIONS = ("workbuddy_key", "gui_test")
_stepup_lock = threading.Lock()
_stepups: dict[str, tuple[str, str, float]] = {}


def issue_stepup(action: str, user_key: str = "", ttl: float | None = None) -> dict:
    """签发一张一次性确认票据：只能给指定动作用、短时有效。"""
    if action not in STEPUP_ACTIONS:
        raise KeyError(action)
    seconds = STEPUP_TTL if ttl is None else float(ttl)
    now = time.monotonic()
    nonce = secrets.token_urlsafe(24)
    with _stepup_lock:
        for key in [k for k, item in _stepups.items() if item[2] <= now]:
            _stepups.pop(key, None)
        if len(_stepups) >= 256:                   # 只留最近的一批，防止内存被刷爆
            for key in sorted(_stepups, key=lambda k: _stepups[k][2])[:len(_stepups) - 128]:
                _stepups.pop(key, None)
        _stepups[nonce] = (action, user_key, now + seconds)
    return {"nonce": nonce, "action": action, "expires_in": int(seconds)}


def consume_stepup(action: str, nonce: str, user_key: str = "", now: float | None = None) -> bool:
    """校验并作废票据：动作、发起人对得上且没过期才算数；取出即删除，只能成功用一次。"""
    stamp = time.monotonic() if now is None else float(now)
    with _stepup_lock:
        item = _stepups.pop(str(nonce or ""), None)
    if not item:
        return False
    act, who, expires = item
    return expires > stamp and act == action and who == user_key


def form() -> str:
    """运行形态：desktop / browser / android。"""
    if clients.on_android():
        return ANDROID
    return DESKTOP if os.environ.get("AICTRL_HOST") == DESKTOP else BROWSER


def capable(name: str) -> bool:
    """这项能力在当前宿主上能不能用。"""
    if name in LATER:
        return False
    android = form() == ANDROID
    windows = sys.platform == "win32"
    return {
        "http": True,
        "local_import": not android,
        "cdp": not android,
        "rpc": not android,
        "gui": windows and not android,
        "process_keys": windows and not android,
        "screenshots": not android,
        "login_switch": windows and not android,
        "gateway": not android,
        "browser_fallback": not android,
        "login_webview": android,       # 只有安卓壳带内置登录页（原生 LoginActivity）
    }.get(name, False)


def capabilities() -> dict[str, bool]:
    return {name: capable(name) for name in CAPABILITIES}


def flag(name: str) -> bool:
    if name not in FLAGS:
        raise KeyError(name)
    owner = db.write_owner()
    if owner is None:
        row = db.one("SELECT value FROM settings WHERE key = ?", (name,))
    else:
        row = db.one("SELECT value FROM settings WHERE key = ? AND owner_id = ?", (name, owner))
    return bool(json.loads(row["value"])) if row else False


def set_flag(name: str, value: bool) -> None:
    if name not in FLAGS:
        raise KeyError(name)
    owner = db.write_owner()
    if owner is None:
        owner = 0
    with db.tx() as c:
        c.execute("INSERT INTO settings (owner_id, key, value, updated_at) VALUES (?,?,?,?) "
                  "ON CONFLICT(owner_id, key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                  (owner, name, json.dumps(bool(value)), db.now()))


def flags() -> dict:
    return {name: flag(name) for name in FLAGS}


def client_list() -> list[dict]:
    """可接管的客户端在这台机器上的状态。"""
    out = []
    for spec in clients.all().values():
        item = clients.public(spec)
        item.update(supported=capable(spec.get("channel") or "cdp"), rpc=spec.get("rpc") or "")
        out.append(item)
    return sorted(out, key=lambda item: item["key"])


def key_state(installed_clients: list[dict] | None = None) -> dict:
    """WorkBuddy 密钥：缓存有没有、本机登录态是不是加密信封、对不对得上。不读密钥以外的任何内容。"""
    state = keys.cache_info()
    key_ids: set[str] = set()
    encrypted = plain = 0
    for path in local.workbuddy_auth_files():
        info = local.workbuddy_envelope_info(path)
        if info is None:
            continue
        if info["encrypted"]:
            encrypted += 1
            key_ids.add(info["key_id"])
        else:
            plain += 1
    wanted = sorted(key_ids)
    present = installed_clients if installed_clients is not None else client_list()
    state.update(
        supported=capable("process_keys"),
        login_states={"encrypted": encrypted, "plain": plain},
        envelope_key_ids=wanted,
        # 登录态是信封、而缓存里没有对应 keyId 的密钥时才需要取
        needed=bool(wanted) and not any(keys.available_secret(k)[0] for k in wanted),
        matches=bool(state["cached"]) and bool(wanted) and state["key_id"] in wanted,
        client_installed=any(item["key"] == "workbuddy" and item["installed"] for item in present),
        client_running=keys.client_running())
    return state


def browser_state() -> dict:
    """浏览器兜底通道：本机有没有 Edge / Chrome、profile 根目录、正在运行的会话数。"""
    supported = capable("browser_fallback")
    exe = browser.find_exe() if supported else None
    return {"supported": supported, "installed": exe is not None, "exe": exe or "",
            "profiles_dir": str(browser.profile_dir(0).parent),
            "sessions": len(browser.active_sessions())}


def snapshot() -> dict:
    """GET /api/capabilities 的返回。"""
    caps = capabilities()
    present = client_list()
    return {
        "host": {"form": form(), "os": sys.platform, "windows": sys.platform == "win32",
                 "android": form() == ANDROID, "interactive": gui.interactive()},
        "capabilities": caps,
        "labels": {name: {"name": title, "hint": hint, "later": name in LATER} for name, (title, hint) in CAPABILITIES.items()},
        "flags": flags(),
        "flag_info": FLAGS,
        "clients": present,
        "workbuddy_key": key_state(present),
        "rpc": rpc_state(),
        "browser": browser_state(),
        "autostart": autostart.status(),
    }


def rpc_state() -> dict:
    """客户端代发通道当前能不能用：客户端在运行并写出了通道描述文件。"""
    if not capable("rpc"):
        return {"supported": False, "available": False, "message": "这台设备不支持"}
    try:
        endpoint, _ticket = keys.load_endpoint()
    except keys.SourceError as e:
        return {"supported": True, "available": False, "message": e.message}
    return {"supported": True, "available": True, "endpoint": endpoint, "message": "客户端在运行，可以代发"}
