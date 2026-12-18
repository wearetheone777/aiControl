"""浏览器登录：起一个登录流程，拿到凭据后写进账号（新建，或覆盖指定账号的凭据）。"""
from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.parse

from .. import config, db, security
from ..adapters import local, registry
from ..adapters.doubao import COOKIE_HOST as DOUBAO_COOKIE_HOST
from ..adapters.doubao import SESSION_COOKIES as DOUBAO_SESSION_COOKIES
from ..adapters.local import cookie_header
from ..logins import manager
from ..logins.base import OK, PENDING, LoginError
from ..logins.browser import BrowserCookieFlow
from ..logins.qoder import QoderLoginFlow
from ..logins.trae import TraeLoginFlow
from ..logins.workbuddy import WorkBuddyLoginFlow
from . import checkin_service as cs, credential_service as creds

DUMATE_CONSOLE_URL = "https://console.bce.baidu.com/"
# 直接打开 console 里的搭子页不是登录页；登录入口在 bce 通行证，登录后回跳到 console 域。
DUMATE_URL = "https://login.bce.baidu.com/?redirect=" + urllib.parse.quote(DUMATE_CONSOLE_URL, safe="")
# 调 /api/dumate/* 需要 console 域会话 Cookie（bce-long-term-sessionid）；它只在访问过 console 域后才存在。
DUMATE_WANT = {"bce-user-info": "baidu.com", "bce-long-term-sessionid": "baidu.com"}
DUMATE_SETTLE_URLS = (
    "https://console.bce.baidu.com/",
    "https://console.bce.baidu.com/ai/#/app/dumate/overview",
)
DOUBAO_URL = "https://www.doubao.com/"
_SAFE_NAME = re.compile(r"[^0-9A-Za-z._-]+")


def _dumate_credential(cookies: list) -> dict:
    cookie, csrf = cookie_header(cookies)
    return {"cookie": cookie, "csrf": csrf}


def _doubao_credential(cookies: list) -> dict:
    """只留会话类 Cookie：签到接口要的就是这几条，不把整罐 Cookie 都存进账号库。"""
    cookie, _ = cookie_header([c for c in cookies if c.get("name") in DOUBAO_SESSION_COOKIES], DOUBAO_COOKIE_HOST, "")
    return {"cookie": cookie}


def _profile_dir(platform: str, alias: str, account_id: int | None):
    """Cookie 类平台每个账号一个浏览器配置目录：下次还是这个账号时往往还登录着。
    别名里有文件名用不了的字符（中文、空格等）时目录名取它的哈希：否则所有中文别名都会落进同一个目录，
    后登录的账号一开窗口就是前一个账号的登录态。"""
    safe = alias.strip("._")[:40]
    if safe and not _SAFE_NAME.search(safe):
        name = safe
    elif alias:
        name = "alias-" + hashlib.sha1(alias.encode("utf-8")).hexdigest()[:12]
    else:
        name = f"account-{account_id}" if account_id else "default"
    return config.DATA_DIR / "browser-profiles" / platform / name


def build_flow(platform: str, options: dict | None = None, account_id: int | None = None, alias: str = ""):
    meta = (registry.get_platform(platform) or {}).get("login") or {}
    if not meta:
        raise LoginError(f"{registry.platform_name(platform)} 不支持浏览器登录")
    options = options or {}
    edition = str(options.get("edition") or "cn")
    if platform == "trae":
        flow = TraeLoginFlow(device_id=options.get("device_id", ""))
    elif platform == "badazi":
        flow = BrowserCookieFlow(DUMATE_URL, _profile_dir(platform, alias, account_id), DUMATE_WANT,
                                 _dumate_credential, settle_urls=DUMATE_SETTLE_URLS,
                                 settle_cookie=("BDUSS", "baidu.com"))
    elif platform == "doubao":
        # 等到 sessionid 出现就算登录完成：签到要的就是这条会话 Cookie（参考实现：最少需要一个 sessionid 类 Cookie）
        flow = BrowserCookieFlow(DOUBAO_URL, _profile_dir(platform, alias, account_id),
                                 {"sessionid": "doubao.com"}, _doubao_credential)
    elif platform == "qoder":
        # 设备号优先用本机客户端自己的；没有就用这份安装的固定标识
        flow = QoderLoginFlow(edition, machine_id=options.get("machine_id") or local.qoder_machine_id(edition))
    elif platform == "workbuddy":
        flow = WorkBuddyLoginFlow(edition)
    else:
        raise LoginError(f"{registry.platform_name(platform)} 的浏览器登录还没有接上")
    # 每个平台都把 platform 标到流程上：写新账号时靠它落库（BrowserCookieFlow 没有类级默认值，漏设会入库空平台）
    flow.platform = platform
    flow.account_id = account_id
    flow.alias = alias
    return flow


def start(platform: str, options: dict | None = None, account_id: int | None = None, alias: str = "") -> dict:
    flow = build_flow(platform, options, account_id, alias)
    try:
        flow.start()
    except LoginError:
        raise
    except Exception as e:
        flow.close()
        raise LoginError(f"登录流程启动失败：{type(e).__name__}: {e}") from None
    return {"session_id": manager.register(flow), "platform": platform, "kind": flow.kind,
            "url": flow.url, "message": flow.hint, "expires_in": max(int(flow.deadline - time.time()), 0)}


def status(session_id: str) -> dict:
    """问一次进度。拿到凭据的那一次会顺便写进账号，并带上一次测试连接的结果。"""
    flow = manager.get(session_id)
    if flow is None:
        raise LookupError(session_id)
    result = flow.poll()
    if result["status"] == PENDING:
        return result
    manager.drop(session_id)
    if result["status"] != OK:
        return result
    credential = security.encrypt(json.dumps(result.pop("credential"), ensure_ascii=False))
    name = flow.alias or result.get("label") or registry.platform_name(flow.platform)
    if flow.account_id:
        db.update("accounts", flow.account_id, {"credential_ref": credential, "status": "active"})
    else:
        flow.account_id = db.insert("accounts", {
            "platform": flow.platform, "alias": name, "status": "active",
            "credential_ref": credential, "created_at": db.now()})
    result["account"] = cs.account_overview(flow.account_id)
    try:
        result["probe"] = creds.probe_account(flow.account_id)
    except Exception as e:                      # 测试连接只是附带信息，失败不影响"已写入"
        result["probe"] = {"ok": False, "result": "failed", "message": f"{type(e).__name__}: {e}"}
    return result


def submit_callback(session_id: str, value: str) -> dict:
    flow = manager.get(session_id)
    if flow is None:
        raise LookupError(session_id)
    flow.submit(value)
    return status(session_id)


def cancel(session_id: str) -> dict:
    flow = manager.get(session_id)
    if flow is None:
        raise LookupError(session_id)
    manager.drop(session_id)
    flow.cancel()
    return {"ok": True, "message": "已取消"}
