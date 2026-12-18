#!/usr/bin/env python3
"""多用户服务端冒烟：对一个已经跑起来的 aiControl multi 实例走一遍关键流程。

用法（容器起来之后，在宿主机或 WSL 里都行）：
    python tools/verify_docker.py --base-url http://127.0.0.1:8123
    python tools/verify_docker.py --base-url http://127.0.0.1:8123 --admin-user admin --admin-password ...

检查项：健康检查、初始化/登录、用户隔离（账号互不可见）、管理员接口权限、
开放注册、修改密码使旧会话失效、审计日志可读。只用标准库，不依赖 requests。

脚本会创建 p12_* 测试用户和账号；在一次性验证环境里跑，跑完可以在面板里删掉。
"""
from __future__ import annotations

import argparse
import json
import secrets
import sys
import urllib.error
import urllib.request
from urllib.parse import urljoin

BASE = ""
RESULTS: list[tuple[bool, str]] = []


def call(method: str, path: str, body=None, token: str = "", expect: int | tuple[int, ...] = 200):
    """发一个 JSON 请求；状态码不在 expect 里时抛 AssertionError。"""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(urljoin(BASE + "/", path.lstrip("/")), data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
            status = resp.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        status = e.code
    try:
        payload = json.loads(raw) if raw else None
    except ValueError:
        payload = raw
    wanted = expect if isinstance(expect, tuple) else (expect,)
    if status not in wanted:
        raise AssertionError(f"{method} {path} -> HTTP {status}（期望 {wanted}）：{str(payload)[:300]}")
    return payload


def check(name: str, fn) -> None:
    try:
        fn()
    except Exception as e:                      # noqa: BLE001 —— 冒烟脚本要把每一步失败都报出来
        RESULTS.append((False, f"{name}：{type(e).__name__}: {e}"))
        print(f"[FAIL] {name}：{type(e).__name__}: {e}")
    else:
        RESULTS.append((True, name))
        print(f"[ OK ] {name}")


def main() -> int:
    global BASE
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8123")
    parser.add_argument("--setup-token", default="")
    parser.add_argument("--admin-user", default="")
    parser.add_argument("--admin-password", default="")
    args = parser.parse_args()
    BASE = args.base_url.rstrip("/")

    suffix = secrets.token_hex(3)
    state: dict[str, object] = {}
    admin_user = args.admin_user or f"p12admin{suffix}"
    admin_password = args.admin_password or secrets.token_urlsafe(12)
    user_password = secrets.token_urlsafe(12)
    new_password = secrets.token_urlsafe(12)
    user_name = f"p12user{suffix}"
    reg_name = f"p12reg{suffix}"

    def health():
        assert call("GET", "/api/health")["ok"] is True

    def auth_config():
        cfg = call("GET", "/api/auth/config")
        assert cfg["auth"] == "multi", "实例不是 multi 模式"
        state["initialized"] = bool(cfg["initialized"])

    def admin_session():
        if state["initialized"]:
            if not args.admin_password:
                raise AssertionError("管理员已存在，请传 --admin-user / --admin-password")
            login = call("POST", "/api/auth/login",
                         {"username": args.admin_user, "password": args.admin_password})
        else:
            body = {"username": admin_user, "password": admin_password}
            if args.setup_token:
                body["setup_token"] = args.setup_token
            login = call("POST", "/api/auth/init", body)
            print(f"       已初始化管理员：{admin_user} / {admin_password}"
                  "（仅本次验证用，请记下或稍后删除）")
        state["admin_token"] = login["token"]
        me = call("GET", "/api/auth/me", token=login["token"])
        assert me["role"] == "admin" and me["username"] == admin_user

    def create_user():
        user = call("POST", "/api/admin/users",
                    {"username": user_name, "password": user_password, "role": "user"},
                    token=state["admin_token"])
        assert user["username"] == user_name
        login = call("POST", "/api/auth/login", {"username": user_name, "password": user_password})
        state["user_token"] = login["token"]

    def user_cannot_admin():
        call("GET", "/api/admin/users", token=state["user_token"], expect=403)

    def isolation():
        admin_account = call("POST", "/api/accounts",
                             {"platform": "codearts", "alias": f"p12-admin-{suffix}"},
                             token=state["admin_token"])
        user_account = call("POST", "/api/accounts",
                            {"platform": "codearts", "alias": f"p12-user-{suffix}"},
                            token=state["user_token"])
        admin_list = call("GET", "/api/accounts", token=state["admin_token"])
        user_list = call("GET", "/api/accounts", token=state["user_token"])
        admin_ids = {a["id"] for a in admin_list}
        user_ids = {a["id"] for a in user_list}
        assert admin_account["id"] in admin_ids and user_account["id"] in admin_ids
        assert user_account["id"] in user_ids and admin_account["id"] not in user_ids, "普通用户看到了管理员的账号"
        state["user_account"] = user_account["id"]

    def registration():
        cfg = call("PUT", "/api/admin/settings", {"registration_enabled": True},
                   token=state["admin_token"])
        assert cfg["registration_enabled"] is True
        call("POST", "/api/auth/register",
             {"username": reg_name, "password": user_password})
        login = call("POST", "/api/auth/login", {"username": reg_name, "password": user_password})
        state["reg_token"] = login["token"]

    def password_change():
        old_token = state["reg_token"]
        out = call("PUT", "/api/auth/password",
                   {"current_password": user_password, "new_password": new_password},
                   token=old_token)
        state["reg_token"] = out["token"]
        call("GET", "/api/auth/me", token=out["token"])
        call("GET", "/api/auth/me", token=old_token, expect=401)
        call("POST", "/api/auth/login", {"username": reg_name, "password": user_password}, expect=403)
        call("POST", "/api/auth/login", {"username": reg_name, "password": new_password})

    def admin_sees_user_account():
        rows = call("GET", "/api/accounts", token=state["admin_token"])
        assert any(a["id"] == state["user_account"] for a in rows)

    def audit():
        rows = call("GET", "/api/admin/audit", token=state["admin_token"])
        assert isinstance(rows, (list, dict))

    check("健康检查", health)
    check("多用户配置", auth_config)
    check("初始化/登录管理员", admin_session)
    check("创建普通用户", create_user)
    check("普通用户不能访问管理员接口", user_cannot_admin)
    check("账号数据隔离", isolation)
    check("开放注册并注册登录", registration)
    check("修改密码：新会话可用、旧会话与旧密码失效", password_change)
    check("管理员能看到普通用户的账号", admin_sees_user_account)
    check("审计日志可读", audit)

    failed = [msg for ok, msg in RESULTS if not ok]
    print(f"\n{len(RESULTS)} 项：{len(RESULTS) - len(failed)} 通过 / {len(failed)} 失败")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
