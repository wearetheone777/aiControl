"""浏览器兜底通道 API（P10）：首次登录、登录状态、关闭会话。

  POST /api/browser/login   {"account_id": 1, "wait_seconds": 90}
       打开一个可见的 Edge / Chrome 窗口停在站点首页，用户在窗口里登录；
       同时每 2 秒用模板里的只读步骤在页面里探一次登录态，登录成功就关闭窗口并返回。
       没等到（或需要人点验证）就保留窗口，让用户登录完再点一次。
  POST /api/browser/close   {"account_id": 1}   关掉这个账号的浏览器会话（只关自己拉起的）
  GET  /api/browser/status?account_id=1        会话是否在运行、profile 有没有建过

只有"有请求模板的自定义平台"能走浏览器通道（New API 中转站就是按自定义平台接的）。
"""
from __future__ import annotations

import time

from ..adapters.browser import BrowserSiteAdapter
from ..adapters.factory import custom_template
from ..adapters.registry import platform_name
from ..channels import browser
from ..services import host
from ..web import ApiError, endpoint

MAX_WAIT = 300


def _account(account_id: int):
    from ..services import checkin_service as cs
    # 回收站里的账号不可操作（软删除视为不存在）
    row = cs.get_account(account_id)
    if row is None:
        raise ApiError(404, "账号不存在")
    return row


@endpoint("/api/browser/status", admin=True)
def status(request, body: dict):
    try:
        account_id = int(request.query_params.get("account_id") or 0)
    except ValueError:
        raise ApiError(422, "account_id 必须是整数") from None
    session = browser.session(account_id) if account_id else None
    return {"account_id": account_id, "running": session is not None,
            "visible": bool(session.visible) if session else False,
            "port": session.port if session else 0,
            "profile_exists": browser.profile_exists(account_id) if account_id else False,
            "supported": host.capable("browser_fallback"), "installed": browser.installed()}


@endpoint("/api/browser/close", methods=("POST",), admin=True)
def close(request, body: dict):
    try:
        account_id = int(body.get("account_id"))
    except (TypeError, ValueError):
        raise ApiError(422, "account_id 必须是整数") from None
    closed = browser.close_session(account_id)
    return {"ok": True, "message": "浏览器窗口已关闭" if closed else "这个账号没有开着的浏览器会话"}


@endpoint("/api/browser/login", methods=("POST",), admin=True)
def login(request, body: dict):
    """打开可见窗口并等用户登录。wait_seconds=0 时只开窗口，不等。"""
    if not host.capable("browser_fallback"):
        raise ApiError(422, "这台设备不支持浏览器通道：桌面安装包或浏览器模式才可用")
    if not browser.installed():
        raise ApiError(422, "这台机器上没有 Edge / Chrome，装一个再试")
    try:
        account_id = int(body.get("account_id"))
    except (TypeError, ValueError):
        raise ApiError(422, "account_id 必须是整数") from None
    try:
        wait = float(body.get("wait_seconds", 90))
    except (TypeError, ValueError):
        raise ApiError(422, "wait_seconds 必须是数字") from None
    wait = max(0.0, min(wait, MAX_WAIT))
    account = _account(account_id)
    template = custom_template(account["platform"])
    if template is None:
        raise ApiError(422, f"{platform_name(account['platform'])} 没有请求模板，浏览器通道只支持自定义平台")
    base_url = str(template.get("base_url") or "")
    login_url = str(template.get("login_url") or base_url or "")
    if not base_url:
        raise ApiError(422, "模板里没有 base_url")

    name = platform_name(account["platform"])
    try:
        session = browser.open_session(account_id, url=login_url, visible=True)
    except browser.BrowserError as e:
        raise ApiError(422, e.message) from None
    if wait <= 0:
        return {"ok": False, "logged_in": False, "message": f"已打开 {name} 的登录窗口，登录完再点一次检查"}

    adapter = BrowserSiteAdapter(template=template, platform_key=account["platform"], platform_name=name,
                                 account_id=account_id, page=session.page)
    deadline = time.monotonic() + wait
    last = ""
    while True:
        # 质询页先等它自己走完；需要人点时把窗口留着，让用户点
        state = browser.wait_challenge(session.page, timeout=min(30.0, max(5.0, deadline - time.monotonic())))
        if state == "human":
            return {"ok": False, "logged_in": False,
                    "message": f"{name} 弹出了需要人点的验证：窗口已经打开，请在里面完成验证和登录后再点一次"}
        result = adapter.probe()
        if result.result in ("ok", "already"):
            browser.close_session(account_id)
            return {"ok": True, "logged_in": True,
                    "message": f"{name} 登录成功：登录态已保存在这个账号的浏览器 profile 里，之后自动跑用 headless"}
        last = result.message or result.code or ""
        if result.result == "failed" and result.code in ("browser_fetch_failed", "browser_not_installed"):
            raise ApiError(422, result.message)
        if time.monotonic() >= deadline:
            break
        time.sleep(2.0)
    return {"ok": False, "logged_in": False,
            "message": f"{wait:.0f} 秒内还没检测到登录（{last or '未登录'}）。窗口留在那里，登录好再点一次"}
