"""千问办公：从本机浏览器登录态导入账号（不需要浏览器扩展）。"""
from __future__ import annotations

from ..services import qwen_browser_import
from ..services.credential_service import IdentityMismatch
from ..web import ApiError, endpoint, optional_str


@endpoint("/api/qwenwork/browser-scan", admin=True)
def browser_scan(request, body: dict):
    """扫描本机 Chrome / Edge / Chromium / Brave / Firefox 里千问办公的登录态；只返回账号摘要，不含 Cookie。"""
    return qwen_browser_import.scan()


@endpoint("/api/qwenwork/browser-import", methods=("POST",), admin=True)
def browser_import(request, body: dict):
    """用指定浏览器配置里的千问办公登录态导入账号（已存在则更新凭据）。"""
    profile_id = optional_str(body, "profile_id") or ""
    if not profile_id:
        raise ApiError(422, "profile_id 必须提供（先调 /api/qwenwork/browser-scan）")
    edition = optional_str(body, "edition") or ""
    raw_id = body.get("account_id")
    account_id = None
    if raw_id not in (None, ""):
        if isinstance(raw_id, bool) or not (isinstance(raw_id, int) or isinstance(raw_id, str) and raw_id.strip().isdigit()):
            raise ApiError(422, "account_id 必须是整数")
        account_id = int(raw_id)
    try:
        return qwen_browser_import.import_candidate(profile_id, edition, account_id=account_id,
                                                    alias=optional_str(body, "alias") or "")
    except IdentityMismatch as e:
        # 浏览器里登录的不是这个账号：拒绝覆盖（防串号），什么都不写
        raise ApiError(409, str(e)) from None
    except ValueError as e:
        raise ApiError(422, str(e)) from None
