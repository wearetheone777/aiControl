"""浏览器登录 API：发起、轮询进度、粘贴回调链接、取消；以及外部宿主完成登录的两个入口。

流程：POST /api/login/start → 浏览器登录 → GET /api/login/status 轮询；
状态变成 ok 的那一次，凭据已经写进账号（新建，或覆盖 account_id 指定的账号），响应里带账号信息和测试连接结果。

安卓壳（应用内登录页）：start 的响应里 host=webview，壳打开登录页，
页面状态经 POST /api/login/complete 交回（壳内走 bootstrap.login_report），POST /api/login/open 让壳重开登录页。
"""
from __future__ import annotations

from ..logins.host import COOKIE_LIMIT, VALUE_LIMIT
from ..services import login_service
from ..web import ApiError, endpoint, optional_str, require_str

_COOKIE_NAME_LIMIT = 256
_COOKIE_DOMAIN_LIMIT = 253
_COOKIE_PATH_LIMIT = 1024
_COOKIE_URL_LIMIT = 2048


def _lookup(fn, *args):
    try:
        return fn(*args)
    except login_service.SessionNotFound:
        raise ApiError(404, "登录会话不存在或已经结束，请重新发起") from None


def _validated_cookies(body: dict) -> list:
    """宿主报回的 Cookie 快照逐项校验 name/value/domain/path/url 的类型与长度。

    沿用既有口径：形状不对的条目跳过，不让一条坏数据毁掉整次登录；条数上限与 logins.host 一致。
    """
    raw = body.get("cookies")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ApiError(422, "cookies 必须是数组")
    cleaned = []
    for item in raw:
        if len(cleaned) >= COOKIE_LIMIT:
            break
        if not isinstance(item, dict):
            continue
        name, value = item.get("name"), item.get("value")
        if not isinstance(name, str) or not name or len(name) > _COOKIE_NAME_LIMIT:
            continue
        if not isinstance(value, str) or len(value) > VALUE_LIMIT:
            continue
        entry = {"name": name, "value": value}
        bad = False
        for field, limit in (("domain", _COOKIE_DOMAIN_LIMIT), ("path", _COOKIE_PATH_LIMIT),
                             ("url", _COOKIE_URL_LIMIT)):
            if field in item and item[field] is not None:
                if not isinstance(item[field], str) or len(item[field]) > limit:
                    bad = True
                    break
                entry[field] = item[field]
        if not bad:
            cleaned.append(entry)
    return cleaned


def _target(body: dict) -> int | None:
    """要覆盖凭据的账号 id；没传表示按身份字段判重或新建账号。表单和脚本传整数、数字字符串都认。"""
    raw = body.get("account_id")
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool) or not (isinstance(raw, int) or isinstance(raw, str) and raw.strip().isdigit()):
        raise ApiError(422, "account_id 必须是整数")
    return int(raw)


def _create_new(body: dict) -> bool:
    """显式要求新建账号（即便同 uid 已存在也允许并存）；必须为布尔值。"""
    raw = body.get("create_new", False)
    if not isinstance(raw, bool):
        raise ApiError(422, "create_new 必须是布尔值")
    return raw


@endpoint("/api/login/start", methods=("POST",), admin=True)
def start(request, body: dict):
    platform = require_str(body, "platform")
    options = body.get("options")
    if options is None:
        options = {}
    if not isinstance(options, dict):
        raise ApiError(422, "options 必须是对象")
    try:
        return login_service.start(platform, options, _target(body),
                                   optional_str(body, "alias") or "", create_new=_create_new(body))
    except login_service.LoginError as e:
        raise ApiError(422, str(e))


@endpoint("/api/login/status", admin=True)
def status(request, body: dict):
    return _lookup(login_service.status, require_str(request.query_params, "session_id"))


@endpoint("/api/login/callback", methods=("POST",), admin=True)
def callback(request, body: dict):
    session_id = require_str(body, "session_id")
    try:
        return _lookup(login_service.submit_callback, session_id, require_str(body, "url"))
    except login_service.LoginError as e:
        raise ApiError(422, str(e))


@endpoint("/api/login/cancel", methods=("POST",), admin=True)
def cancel(request, body: dict):
    return _lookup(login_service.cancel, require_str(body, "session_id"))


@endpoint("/api/login/complete", methods=("POST",), admin=True)
def complete(request, body: dict):
    """外部宿主完成登录（F100，安卓壳的应用内登录页）：交回登录页当前的地址和 Cookie 快照。

    地址落在回跳地址上时按"回调链接"处理；Cookie 快照交给 Cookie 类平台（百度搭子、豆包）的流程，
    由它判断登录态齐不齐、换成凭据写进账号。响应只有进度（status / message），凭据不出后端。
    安卓壳在进程内直接走 bootstrap.login_report，和这里是同一个入口。
    """
    cookies = _validated_cookies(body)
    try:
        return _lookup(login_service.host_complete, require_str(body, "session_id"), optional_str(body, "url"), cookies)
    except login_service.LoginError as e:
        raise ApiError(422, str(e)) from None


@endpoint("/api/login/open", methods=("POST",), admin=True)
def open_page(request, body: dict):
    """让宿主再打开一次应用内登录页（登录页被关掉了、或当初没能打开时）。"""
    try:
        return _lookup(login_service.reopen, require_str(body, "session_id"))
    except login_service.LoginError as e:
        raise ApiError(422, str(e)) from None
