"""浏览器登录：起一个登录流程，拿到凭据后写进账号（新建，或覆盖指定账号的凭据）。"""
from __future__ import annotations

import json
import re
import time

from .. import config, db, security
from ..adapters import local, registry
from ..adapters.local import cookie_header
from ..logins import manager
from ..logins.base import OK, PENDING, LoginError
from ..logins.browser import BrowserCookieFlow
from ..logins.qoder import QoderLoginFlow
from ..logins.trae import TraeLoginFlow
from ..logins.workbuddy import WorkBuddyLoginFlow
from . import checkin_service as cs, credential_service as creds

DUMATE_URL = "https://console.bce.baidu.com/dumate/enterprise/console"
_SAFE_NAME = re.compile(r"[^0-9A-Za-z._-]+")


def _dumate_credential(cookies: list) -> dict:
    cookie, csrf = cookie_header(cookies)
    return {"cookie": cookie, "csrf": csrf}


def build_flow(platform: str, options: dict | None = None, account_id: int | None = None, alias: str = ""):
    meta = (registry.get_platform(platform) or {}).get("login") or {}
    if not meta:
        raise LoginError(f"{registry.platform_name(platform)} 不支持浏览器登录")
    options = options or {}
    edition = str(options.get("edition") or "cn")
    if platform == "trae":
        flow = TraeLoginFlow(device_id=options.get("device_id", ""))
    elif platform == "badazi":
        # 每个账号一个浏览器配置目录：下次还是这个账号时往往还登录着
        name = _SAFE_NAME.sub("_", alias).strip("._")[:40] or (f"account-{account_id}" if account_id else "default")
        flow = BrowserCookieFlow(DUMATE_URL, config.DATA_DIR / "browser-profiles" / platform / name,
                                 {"bce-user-info": "baidu.com"}, _dumate_credential)
    elif platform == "qoder":
        # 设备号优先用本机客户端自己的；没有就用这份安装的固定标识
        flow = QoderLoginFlow(edition, machine_id=options.get("machine_id") or local.qoder_machine_id(edition))
    elif platform == "workbuddy":
        flow = WorkBuddyLoginFlow(edition)
    else:
        raise LoginError(f"{registry.platform_name(platform)} 的浏览器登录还没有接上")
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
