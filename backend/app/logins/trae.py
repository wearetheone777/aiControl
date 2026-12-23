"""Trae 浏览器登录：官方授权页 + 本机回调端口，拿一条独立于桌面客户端的会话。

流程与参数来自 ChenLun-dev/Trae-Checkin（MIT）：
  1. 本机起一个只监听 127.0.0.1 的临时端口，授权链接里的 auth_callback_url 指向它
  2. 浏览器打开授权链接，用户登录后页面跳回 http://127.0.0.1:<端口>/authorize?refreshToken=…&userJwt=…&userInfo=…
  3. 回调里没有 accessToken 时，用 refreshToken 到 ExchangeToken 换一个
浏览器和 aiControl 不在同一台机器时回调到不了本机：把地址栏里那条链接粘回来也一样。
设备号要用装过 Trae 客户端的机器上注册过的真实号（OAuth 登录不会注册设备，随机号签到必被拒 9074）。
一个真机码一天只能签一个账号：同一个真机码已被别的账号占用时，由 login_service 用
trae.sibling_device_id 同源衍生一个并配独立设备密钥（做法参考 xiaoyinge/trae-signin-gui，仅借鉴设计）。
"""
from __future__ import annotations

import json
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlencode, urlparse

from ..adapters import local
from ..adapters.credentials import jwt_exp
from ..adapters.http import JsonClient, NetworkError
from ..adapters.trae import CLIENT_ID, TokenRejected, exchange_token
from .base import OK, LoginError, LoginFlow
from .installation import install_id

LOGIN_PAGE = "https://www.trae.cn/authorization"
LOGIN_APP_VERSION = "0.1.43"      # SOLO 这一支客户端的版本号，只出现在授权链接里
PLUGIN_VERSION = "2.3.62834"
CALLBACK_PATH = "/authorize"
DEVICE_ID = re.compile(r"^\d{12,20}$")
_DONE_PAGE = ("<!doctype html><meta charset='utf-8'><title>登录成功</title>"
              "<body style='font-family:system-ui;padding:48px;text-align:center'>"
              "<h2>Trae 登录成功</h2><p>可以回到 aiControl 了，这个页面可以关掉。</p></body>")


def build_login_url(machine_id: str, device_id: str, port: int) -> str:
    params = {
        "login_version": "1", "auth_from": "solo", "login_channel": "native_ide",
        "plugin_version": PLUGIN_VERSION, "auth_type": "local", "client_id": CLIENT_ID,
        "redirect": "0", "login_trace_id": secrets.token_hex(8),
        "auth_callback_url": f"http://127.0.0.1:{port}{CALLBACK_PATH}",
        "machine_id": machine_id, "device_id": device_id,
        "x_device_id": device_id, "x_machine_id": machine_id, "x_device_brand": "PC",
        "x_device_type": "PC", "x_os_version": "1.0", "x_app_version": LOGIN_APP_VERSION,
        "x_app_type": "stable",
    }
    return LOGIN_PAGE + "?" + urlencode(params)


def _json_param(raw: str) -> dict:
    """userInfo / userJwt 是被转义进查询串的 JSON；parse_qs 已经解过一层，个别情况下还会再套一层。"""
    for value in (raw, unquote(raw)):
        try:
            data = json.loads(value)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return {}


def parse_callback(url: str) -> dict:
    """从回调链接里取会话。refreshToken 可能单独给，也可能只藏在 userJwt 里。"""
    # 粘贴会带进 BOM、零宽字符、NBSP：只留可打印 ASCII
    clean = "".join(ch for ch in url if "\x20" <= ch <= "\x7e").strip()
    query = parse_qs(urlparse(clean).query)

    def one(key):
        return (query.get(key) or [""])[0]

    user_info, user_jwt = _json_param(one("userInfo")), _json_param(one("userJwt"))
    refresh = (one("refreshToken") or one("refresh_token") or one("data")
               or str(user_jwt.get("RefreshToken") or ""))
    return {"refreshToken": refresh, "accessToken": str(user_jwt.get("Token") or ""),
            "uid": str(user_info.get("UserID") or user_jwt.get("UserID") or ""),
            "nickname": str(user_info.get("ScreenName") or "")}


def _credential(info: dict, device_id: str, material: dict | None = None) -> dict:
    """写进账号的凭据；回调里带着的昵称 / uid 一并存下，面板才认得出是哪个账号（不回退成别名）。

    material 是这台"设备"的密钥材料（device_private_key / device_public_key / machine_id）：
    设备号是本机客户端真机码时沿用客户端的，衍生的独立设备号由 login_service 生成一套随账号保存。
    """
    cred = {"token": info["accessToken"], "refresh_token": info["refreshToken"],
            "device_id": device_id, "edition": "cn",
            "expires_at": jwt_exp(info["accessToken"])}
    for key in ("device_private_key", "device_public_key", "machine_id"):
        if (material or {}).get(key):
            cred[key] = material[key]
    if info["nickname"]:
        cred["username"] = info["nickname"]
    if info["uid"]:
        cred["uid"] = info["uid"]
    return cred


class _CallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if not self.path.startswith(CALLBACK_PATH):
            self.send_response(404)
            self.end_headers()
            return
        self.server.flow.deliver(self.path)
        body = _DONE_PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class TraeLoginFlow(LoginFlow):
    platform, kind = "trae", "oauth"

    def __init__(self, device_id: str, transport=None, open_browser=None, wait: int = 300,
                 device_material: dict | None = None):
        super().__init__(wait)
        self.device_id = (device_id or "").strip()
        self.device_material = dict(device_material or {})   # 随账号保存的设备密钥材料（可为空）
        self.http = JsonClient(transport)
        self._open = open_browser        # 测试里换成空函数；None 表示真的打开系统浏览器
        self._server = None
        self.callback_url = ""           # 授权页登录后跳回的地址；外部宿主（安卓登录页）靠它认出回跳

    def start(self) -> None:
        if not DEVICE_ID.match(self.device_id):
            raise LoginError("设备号格式不对：应是 12～20 位数字，取自装过 Trae 客户端的机器")
        try:
            self._server = ThreadingHTTPServer(("127.0.0.1", 0), _CallbackHandler)
        except OSError as e:
            raise LoginError(f"本机回调端口起不来：{e}") from None
        self._server.flow = self
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()
        port = self._server.server_address[1]
        self.callback_url = f"http://127.0.0.1:{port}{CALLBACK_PATH}"
        # machine_id 只出现在登录链接里，代表"这份安装"；用的是数据目录里的固定标识，不每次登录换新号
        self.url = build_login_url(install_id().replace("-", ""), self.device_id, port)
        self.hint = "在浏览器里登录 Trae；登录完成后页面会自动跳回本机"
        if self._open is not None:
            self._open(self.url)
        else:
            super().open_browser()

    def submit(self, value: str) -> None:
        if not value.strip().lower().startswith(("http://", "https://")) and CALLBACK_PATH not in value:
            raise LoginError("请粘贴浏览器地址栏里的完整回调链接（以 http://127.0.0.1 开头）")
        self.deliver(value.strip())

    def finish(self, outcome) -> dict:
        info = parse_callback(outcome)
        if not info["refreshToken"]:
            raise LoginError("回调里没有 refreshToken，请重新登录一次")
        if not info["accessToken"]:
            try:
                tokens = self._exchange(info["refreshToken"], info["uid"])
            except TokenRejected as e:
                raise LoginError(f"Trae 拒绝了这次登录的 refreshToken（{e}）") from None
            info["accessToken"], info["refreshToken"] = tokens["token"], tokens["refresh_token"]
        self.close()
        return {"status": OK, "message": "登录成功",
                "label": info["nickname"] or info["uid"] or None,
                "credential": _credential(info, self.device_id, self.device_material)}

    def _exchange(self, refresh_token: str, uid: str) -> dict:
        try:
            # 设备号对应的设备私钥在本机 Trae 客户端里时，续期走新版 v3 设备证明；没有就退回旧端点
            device = local.trae_device_keys(self.device_id) or None
            return exchange_token(self.http, refresh_token, uid, device=device)
        except NetworkError as e:
            raise LoginError(f"登录已成功，但换取 accessToken 时网络不通（{e}）；请稍后点「测试」重试") from None

    def close(self) -> None:
        if self._closed:
            return
        server, self._server = self._server, None
        if server is not None:
            server.shutdown()        # 只能从 serve_forever 线程之外调用；这里在接口线程里
            server.server_close()
        super().close()
