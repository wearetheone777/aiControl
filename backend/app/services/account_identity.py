"""账号用户名提取：给面板展示「这是哪个账号」，只读凭据 / 本机客户端信息，绝不写回凭据。

各平台能拿到的用户名各不相同：
  WorkBuddy  accessToken 的 JWT 里有 preferred_username / email / nickname
  Trae       storage.json 的 account.username（新导入的凭据里已带 username；老凭据按 token 匹配本机）
  Qoder      auth.v1.dat 解出的 user.name / email（新导入带 username；老凭据按 token 匹配本机）
  百度搭子   auth.json 当前账号档案的 displayName（例如 usecanwe777）
  豆包工作   按 Cookie 里的 uid_tt 匹配客户端配置：显示名 display_name 优先（真实昵称），
             其次凭据里保存的昵称；内部登录名 user_xxx / 纯数字不展示
  MiniMax    %APPDATA%/MiniMax/minimax-agent-*-config.json 的 sharedUser.userName
取不到时返回空串，不拿别名冒充用户名。
"""
from __future__ import annotations

import json
import os
import urllib.parse
from pathlib import Path

from ..adapters import local
from ..adapters.credentials import jwt_claim, pick


def username_of(platform: str, credential_text: str) -> str:
    try:
        cred = json.loads(credential_text) if credential_text else {}
    except ValueError:
        cred = {}
    if not isinstance(cred, dict):
        cred = {}
    try:
        if platform == "workbuddy":
            return _workbuddy(cred)
        if platform == "trae":
            return _trae(cred)
        if platform == "qoder":
            return _qoder(cred)
        if platform == "badazi":
            return _badazi(cred)
        if platform == "doubao":
            return _doubao(cred)
        if platform == "minimax":
            return _minimax(cred)
    except Exception:
        pass
    for key in ("username", "user_name", "userName", "email", "preferred_username"):
        value = cred.get(key)
        if isinstance(value, str) and value.strip():
            return _displayable(value.strip())
    return ""


def _displayable(name: str) -> str:
    """内部标识（豆包 user_xxx、华为 iam::...）不是可读昵称：返回空串让面板回退到别名。"""
    text = str(name or "").strip()
    if text.lower().startswith("user_") or text.startswith("iam::"):
        return ""
    return text


def _workbuddy(cred: dict) -> str:
    token = pick(cred, "accessToken", "access_token", "token")
    # 昵称优先（JWT 的 nickname / 凭据里保存的昵称）；preferred_username 常是手机号 / 邮箱，可读性差
    for claim in ("nickname", "name", "preferred_username", "email"):
        value = jwt_claim(token, claim)
        if value:
            return _displayable(str(value))
    return _displayable(str(pick(cred, "nickname", "username", "email") or ""))


def _trae(cred: dict) -> str:
    if pick(cred, "username"):
        return pick(cred, "username")
    token = pick(cred, "token", "accessToken")
    if not token:
        return ""
    for path in local._trae_storage_files():
        try:
            other = local.read_trae(path)
        except Exception:
            continue
        if other.get("token") == token and other.get("username"):
            return str(other["username"])
    return ""


def _qoder(cred: dict) -> str:
    if pick(cred, "username"):
        return pick(cred, "username")
    token = pick(cred, "token", "accessToken")
    if not token:
        return ""
    for edition in ("cn", "intl"):
        for root in local._qoder_auth_dirs(edition):
            try:
                other = local.read_qoder(root, edition)
            except Exception:
                continue
            if other.get("token") == token and other.get("username"):
                return str(other["username"])
    return ""


def _badazi(cred: dict) -> str:
    if pick(cred, "username"):
        return pick(cred, "username")
    if cred.get("local"):
        try:
            # 带 profile_uid 的凭据要读那个档案的 displayName，不能拿当前登录账号的昵称冒充
            return local.read_dumate_auth(pick(cred, "auth_dir") or None, confined=True,
                                          profile_uid=pick(cred, "profile_uid") or None).get("display_name", "")
        except Exception:
            return ""
    # 浏览器登录拿到的 Cookie 里带了 `bce-login-display-name`（URL 编码的账号显示名）
    for part in str(pick(cred, "cookie") or "").split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name.strip() == "bce-login-display-name" and value.strip():
            return urllib.parse.unquote(value.strip()).strip()
    return pick(cred, "username")


def _cookie_uid(cookie: str) -> str:
    for part in str(cookie or "").split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name.strip() == "uid_tt":
            return value.strip()
    return ""


def _doubao(cred: dict) -> str:
    stored = str(pick(cred, "username") or "").strip()
    stored = local.doubao_internal_username(stored) and "" or stored
    # 本机客户端配置里的 display_name 是随客户端刷新的真实昵称：按 Cookie 的 uid_tt 匹配，优先于凭据里存的值
    uid = _cookie_uid(pick(cred, "cookie"))
    if uid and hasattr(local, "doubao_work_profiles"):
        for profile in local.doubao_work_profiles():
            try:
                current = local.read_doubao_work(profile)
            except Exception:
                continue
            if _cookie_uid(current.get("cookie", "")) == uid:
                name = str(current.get("username") or "").strip()
                if name and not local.doubao_internal_username(name):
                    return name
    return _displayable(stored)


def _minimax(cred: dict) -> str:
    if pick(cred, "username"):
        return pick(cred, "username")
    edition = pick(cred, "edition", "region").lower()
    base = Path(os.environ.get("APPDATA", "")) / "MiniMax"
    if not base.is_dir():
        return ""
    candidates = sorted(base.glob("minimax-agent-*-config.json"))
    if edition and edition != "cn":
        candidates.sort(key=lambda p: 0 if ("intl" in p.name or "global" in p.name) else 1)
    for path in candidates:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        shared = data.get("sharedUser") if isinstance(data, dict) else None
        if isinstance(shared, dict):
            name = pick(shared, "userName", "subUserName")
            if name:
                return name
    return ""
