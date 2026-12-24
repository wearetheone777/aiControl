"""桌面能力 API：宿主能力矩阵、通道开关、WorkBuddy 密钥、客户端代发自检、截图、界面点击校准。

和"读本机客户端"一样只在这台机器上起作用。两个会动到客户端的操作必须带明确的确认标记：
  POST /api/host/workbuddy-key   {"confirm": true, "channel": "auto|memory|inspect"}
      读客户端进程的内存，或临时带 --inspect 把客户端启动一次。返回里没有密钥本身。
  POST /api/host/gui/test        {"activate": true, …}
      把窗口置前并用真实鼠标点，会动用户当前的焦点；不带 activate 时只把鼠标消息投给那个窗口。
"""
from __future__ import annotations

import base64
import json
import time

from ..adapters import local
from ..adapters.workbuddy import STATUS_PATHS
from ..channels import evidence, keys
from ..services import auth, autostart, channel_service, host
from ..web import ApiError, endpoint

KEY_CHANNELS = ("auto", "memory", "inspect")
# 代发自检只回这几个结论字段，响应体其余部分不外传
_STATUS_FIELDS = ("today_checked_in", "streak_days", "total_credits", "daily_credit", "active", "end_time")
# 取密钥接口的出口白名单：keys.acquire 以后多返回 raw / secret / 中间态字段也不会静默外泄
_ACQUIRE_FIELDS = ("source", "code", "storage", "elapsed")


def _masked_key_id(key_id: str) -> str:
    return key_id[:12] + "…" if len(key_id) > 12 else (key_id[:1] + "…" if key_id else "")


def _user_key(request) -> str:
    """票据绑定的发起人：多用户模式下是管理员用户名，single 模式为空。（token 审计用）"""
    user = getattr(request.state, "user", None)
    return str(user.get("username") or "") if isinstance(user, dict) else ""


def _require_stepup(request, action: str, body: dict) -> None:
    """危险操作的二次确认：必须带服务端签发的一次性票据（短 TTL、只能给这个动作用、用一次即废）。"""
    nonce = str(body.get("stepup") or body.get("step_up") or "")
    if not host.consume_stepup(action, nonce, _user_key(request)):
        raise ApiError(403, "缺少或已失效的一次性确认票据：请先调用 /api/host/step-up 获取（60 秒内有效，只能用一次）")


@endpoint("/api/capabilities", methods=("GET", "PUT"), admin=True)
def capabilities(request, body: dict):
    """当前宿主支持哪些能力；PUT 保存两个通道开关。安卓端拿到的是全 False 的矩阵，面板据此隐藏入口。"""
    if request.method == "GET":
        return host.snapshot()
    changed = []
    for name in host.FLAGS:
        if name not in body:
            continue
        if not isinstance(body[name], bool):
            raise ApiError(422, f"{name} 必须是 true 或 false")
        host.set_flag(name, body[name])
        changed.append(name)
    if "autostart" in body:
        if not isinstance(body["autostart"], bool):
            raise ApiError(422, "autostart 必须是 true 或 false")
        try:
            autostart.set_enabled(body["autostart"])
        except autostart.AutostartError as e:
            raise ApiError(422, str(e)) from None
        changed.append("autostart")
    if not changed:
        raise ApiError(422, "没有要保存的开关")
    return host.snapshot()


@endpoint("/api/host/step-up", methods=("POST",), admin=True)
def step_up(request, body: dict):
    """危险操作（取 WorkBuddy 密钥 / 界面点击）的二次确认票据：服务端签发、60 秒内有效、只能用一次。"""
    action = str(body.get("action") or "")
    if action not in host.STEPUP_ACTIONS:
        raise ApiError(422, f"action 必须是：{' / '.join(host.STEPUP_ACTIONS)}")
    ticket = host.issue_stepup(action, _user_key(request))
    return {"ok": True, "message": "确认票据已签发：60 秒内有效，只能用于本次操作且只能用一次", "data": ticket}


@endpoint("/api/host/workbuddy-key", methods=("POST", "DELETE"), admin=True)
def workbuddy_key(request, body: dict):
    """取 WorkBuddy 客户端内嵌的密钥并加密缓存（POST），或清掉缓存（DELETE）。"""
    if request.method == "DELETE":
        keys.cache_clear()
        return {"ok": True, "message": "已清除缓存的密钥；加密的登录态要先重新获取密钥才能导入",
                "data": host.key_state()}
    if not host.capable("process_keys"):
        raise ApiError(422, "这台设备不支持进程密钥：只有 Windows 桌面端能读 WorkBuddy 的加密登录态")
    if body.get("confirm") is not True:
        raise ApiError(422, "获取密钥要读客户端进程的内存，或临时带调试口启动一次客户端：请确认后再提交")
    channel = body.get("channel") or "auto"
    if channel not in KEY_CHANNELS:
        raise ApiError(422, f"channel 必须是：{' / '.join(KEY_CHANNELS)}")
    key_id = str(body.get("key_id") or "")
    if not key_id:
        # 没指定就用本机登录态信封里的 keyId：没有加密登录态时无从校验，不让取
        key_id = next((info["key_id"] for path in local.workbuddy_auth_files()
                       for info in [local.workbuddy_envelope_info(path)] if info and info["key_id"]), "")
    if not key_id:
        raise ApiError(422, "本机没有 WorkBuddy 的加密登录态：请先在客户端里登录一次（要有信封里的 keyId 才能校验密钥）")
    _require_stepup(request, "workbuddy_key", body)
    result = keys.acquire(key_id, channel)
    ok = bool(result.get("ok"))
    auth.audit("host.workbuddy_key",
               f"获取 WorkBuddy 密钥：channel={channel} key_id={key_id[:12]} → "
               + ("成功" if ok else f"失败（{result.get('code') or ''}）"),
               user=getattr(request.state, "user", None), ip=auth.ip_of(request))
    safe = {name: result[name] for name in _ACQUIRE_FIELDS
            if name in result and isinstance(result[name], (str, int, float, bool))}
    message = str(result.get("message") or "")
    data = {
        "ok": ok,
        "message": message,
        "channel": str(result.get("channel") or channel),
        "key_id_masked": _masked_key_id(str(result.get("key_id") or key_id)),
        **safe,
        "state": host.key_state(),
    }
    return {"ok": ok, "message": message, "data": data}


@endpoint("/api/host/rpc-test", methods=("POST",), admin=True)
def rpc_test(request, body: dict):
    """客户端代发自检：握一次手，再让客户端查一次签到状态（只读，不签到）。"""
    if not host.capable("rpc"):
        raise ApiError(422, "这台设备不支持客户端代发")
    started = time.monotonic()
    try:
        endpoint, ticket = keys.load_endpoint()
        with keys.WbipcClient(endpoint, ticket, timeout=15) as client:
            client.handshake()
            name = client.get_pipe()
            reply = client.http("POST", STATUS_PATHS[0], body={})
    except (keys.SourceError, keys.WbipcError, OSError, ValueError) as e:
        return {"ok": False, "message": getattr(e, "message", str(e)), "data": {"code": getattr(e, "code", "")}}
    data: dict = {}
    try:
        payload = json.loads(base64.b64decode(reply.get("body_b64") or b"").decode("utf-8", "replace"))
        data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else {}
    except ValueError:
        data = {}
    status = int(reply.get("status") or 0)
    summary = {key: data[key] for key in _STATUS_FIELDS if key in data}
    ok = 200 <= status < 300 and "today_checked_in" in summary
    return {"ok": ok, "message": ("代发成功：客户端已握手，签到状态可读" if ok else f"客户端回了 HTTP {status}，状态里没有「是否已签」"),
            "data": {"channel": name, "status": status, **summary, "elapsed": round(time.monotonic() - started, 2)}}



@endpoint("/api/screenshots", admin=True)
def screenshot(request, body: dict):
    """一张留证截图（JSON 里带 data URL：图片标签带不上访问令牌，所以不直接回图片）。"""
    relative = request.query_params.get("path") or ""
    path = evidence.resolve(relative)
    if path is None:
        raise ApiError(404, "截图不存在，或已经过了保留期（7 天）")
    return {"path": relative, "image_url": "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")}


@endpoint("/api/host/gui/windows", admin=True)
def gui_windows(request, body: dict):
    """界面点击校准用：按标题（包含）列顶层窗口。"""
    return channel_service.gui_windows(request.query_params.get("title") or "")


@endpoint("/api/host/gui/test", methods=("POST",), admin=True)
def gui_test(request, body: dict):
    """在指定窗口上按比例坐标点一下并截图。"""
    try:
        hwnd, x, y = int(body.get("hwnd")), float(body.get("x")), float(body.get("y"))
        activate = body.get("activate") is True
    except (TypeError, ValueError):
        raise ApiError(422, "hwnd 要是整数，x / y 要是 0 到 1 之间的数") from None
    if not 0 <= x <= 1 or not 0 <= y <= 1:
        raise ApiError(422, "x / y 要是 0 到 1 之间的比例")
    if not host.capable("gui"):
        raise ApiError(422, "这台设备不支持界面点击")
    if not channel_service.gui_window_owned(hwnd):
        raise ApiError(422, "这个窗口不属于已登记的桌面客户端：界面点击只允许作用在客户端自己的窗口上")
    _require_stepup(request, "gui_test", body)
    try:
        data = channel_service.gui_test(hwnd, x, y, activate)
    except ValueError as e:
        auth.audit("host.gui_test", f"界面点击校准 hwnd={hwnd} activate={activate}：失败（{e}）",
                   user=getattr(request.state, "user", None), ip=auth.ip_of(request))
        raise ApiError(422, str(e))
    auth.audit("host.gui_test", f"界面点击校准 hwnd={hwnd}（{x:.2f}, {y:.2f}）activate={activate}：成功",
               user=getattr(request.state, "user", None), ip=auth.ip_of(request))
    return {"ok": True, "message": f"已在 ({x:.2f}, {y:.2f}) 处点击", "data": data}
