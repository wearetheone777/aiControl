"""WorkBuddy 微信扫码登录（纯 HTTP）：在面板里显示微信二维码，不打开浏览器。

协议事实来自 2026-12-24 对 WorkBuddy 国内站登录页与前端的匿名观察（只取接口事实、独立实现）：
  1. POST {base}/v2/plugin/auth/state?platform=WorkBuddy → {state, authUrl}（和浏览器登录同一个 state）
  2. GET  {base}/auth-v2/realms/copilot/signin/wechat/login?platform=web&redirect_uri=…&state=<state>
     → {session_state, qrcode_url}；qrcode_url 是 open.weixin.qq.com 的微信二维码页
  3. GET qrcode_url → 页面里的 /connect/qrcode/<uuid> → GET 该图，转成 data URI 给面板显示
  4. 长轮询 https://lp.open.weixin.qq.com/connect/l/qrconnect?uuid=<uuid>：
     window.wx_errcode = 408 等待 / 404 已扫码 / 405 已确认（带 wx_code）/ 403 已取消 / 402 已过期
  5. GET {base}/auth-v2/realms/copilot/signin/verify?session_state=&type=wechat&code= → ticket
  6. GET {base}/auth-v2/realms/copilot/signin/finalize?ticket=&response_type=token&session_state=
  7. POST {base}/console/login/enterprise?state=<state>（把这次登录绑回插件 state，尽力而为）
  8. GET {base}/v2/plugin/auth/token?state=<state> + /v2/plugin/login/account?state=<state>

已验证（匿名）：第 1–3 步与第 4 步的 408 响应、第 5 步对假 code 回 invalid_grant。
未验证：第 5–8 步的成功响应需要真实微信扫码；如果确认后插件 token 一直不是 0，会如实报
「微信已确认登录，但没拿到 WorkBuddy 登录态」而不是假装成功。
国际版（www.workbuddy.ai）服务端回 wechat oauth not configured for host，会提示改用浏览器登录。
"""
from __future__ import annotations

import base64
import json
import re
import threading
import time
import urllib.parse

import httpx

from ..adapters.credentials import jwt_exp, jwt_uid, pick
from .base import FAILED, OK, PENDING, LoginError, LoginFlow

SITES = {"cn": "www.codebuddy.cn", "intl": "www.workbuddy.ai"}
USER_AGENT = "CLI/2.108.1 CodeBuddy/2.108.1"
ANON = {"X-No-Authorization": "true", "X-No-User-Id": "true"}
PLUGIN_TOKEN_WAITING = 11217
ACCOUNT_WAITING = 12151
PLUGIN_POLL_ATTEMPTS = 12
ACCOUNT_ATTEMPTS = 8
QR_IMAGE = "https://open.weixin.qq.com/connect/qrcode/"
WX_POLL = "https://lp.open.weixin.qq.com/connect/l/qrconnect?uuid="
MSG_SCAN = "请用微信扫码登录"
MSG_SCANNED = "已扫码，请在手机上确认"
MSG_CONFIRMING = "已确认，正在建立 WorkBuddy 登录态…"

_HEAD_EXTRA = ("X-Requested-With", "X-Domain", "X-Product")


def _headers(host: str, **extra) -> dict:
    return {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": USER_AGENT,
            "X-Requested-With": "XMLHttpRequest", "X-Domain": host, "X-Product": "SaaS", **extra}


def _number(value) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _safe_json(reply) -> dict:
    try:
        data = reply.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _reason(reply) -> str:
    data = _safe_json(reply)
    return str(data.get("error_description") or data.get("message") or data.get("msg") or data.get("error") or "")


class WorkBuddyQrFlow(LoginFlow):
    platform, kind = "workbuddy", "qr"

    def __init__(self, edition: str = "cn", transport=None, wait: float = 600.0, poll_interval: float = 1.5,
                 qr_ttl: float = 300.0, host: str | None = None):
        super().__init__(wait=max(float(wait), 1.0))
        if edition not in SITES:
            raise LoginError("WorkBuddy 版本只能是 cn（国内版）或 intl（国际版）")
        self.edition = edition
        self.host = str(host or SITES[edition]).strip().lower()
        self.base = f"https://{self.host}"
        self.hint = MSG_SCAN
        self.qr = ""
        self.state = "starting"
        self._message = "正在生成登录二维码…"
        self._client = httpx.Client(transport=transport, follow_redirects=True,
                                    timeout=httpx.Timeout(40.0, connect=10.0))
        self._poll_interval = max(float(poll_interval), 0.0)
        self._qr_ttl = float(qr_ttl)
        self._stranded = threading.Event()
        self._thread = None
        self._qr_deadline = 0.0
        self._plugin_state = ""
        self._session_state = ""
        self._uuid = ""

    # ---- LoginFlow ----
    def start(self) -> None:
        self.hint = MSG_SCAN
        try:
            reply = self._client.post(f"{self.base}/v2/plugin/auth/state?platform=WorkBuddy",
                                      headers=_headers(self.host, **ANON), content=b"{}")
        except Exception as e:
            raise LoginError(f"连不上 WorkBuddy 登录服务：{type(e).__name__}: {str(e)[:120]}") from None
        data = _safe_json(reply).get("data") if isinstance(_safe_json(reply).get("data"), dict) else {}
        if not (reply.status_code == 200 and data.get("state")):
            raise LoginError(f"WorkBuddy 登录初始化失败：{_reason(reply) or f'HTTP {reply.status_code}'}")
        self._plugin_state = str(data["state"])
        redirect = f"{self.base}/login/signin-callback?platform=WorkBuddy"
        query = urllib.parse.urlencode({"platform": "web", "redirect_uri": redirect, "state": self._plugin_state})
        try:
            reply = self._client.get(f"{self.base}/auth-v2/realms/copilot/signin/wechat/login?{query}",
                                     headers={"Accept": "application/json", "User-Agent": USER_AGENT,
                                              "Referer": f"{self.base}/login/?platform=WorkBuddy&state={self._plugin_state}"})
        except Exception as e:
            raise LoginError(f"申请微信扫码登录失败：{type(e).__name__}: {str(e)[:120]}") from None
        body = _safe_json(reply)
        reason = _reason(reply)
        if reply.status_code != 200 or not body.get("session_state") or not body.get("qrcode_url"):
            if "wechat oauth not configured" in reason.lower():
                raise LoginError("WorkBuddy 国际版没有配置微信扫码登录，请改用浏览器登录")
            raise LoginError(f"申请微信扫码登录失败：{reason or f'HTTP {reply.status_code}'}")
        self._session_state = str(body["session_state"])
        qrcode_url = str(body["qrcode_url"])
        try:
            page = self._client.get(qrcode_url, headers={"User-Agent": _browser_ua(), "Referer": self.base + "/"})
        except Exception as e:
            raise LoginError(f"获取微信二维码失败：{type(e).__name__}: {str(e)[:120]}") from None
        uuid = _uuid_of(page.text)
        if not uuid:
            raise LoginError(f"微信二维码页面里没有找到 uuid（HTTP {page.status_code}），请改用浏览器登录")
        self._uuid = uuid
        try:
            image = self._client.get(QR_IMAGE + uuid, headers={"User-Agent": _browser_ua(),
                                                               "Referer": qrcode_url})
        except Exception as e:
            raise LoginError(f"获取二维码图片失败：{type(e).__name__}: {str(e)[:120]}") from None
        content_type = str(image.headers.get("content-type") or "")
        if image.status_code != 200 or "image" not in content_type.lower():
            raise LoginError(f"获取二维码图片失败（HTTP {image.status_code}）")
        self.qr = f"data:{content_type.split(';')[0].strip() or 'image/jpeg'};base64," + \
            base64.b64encode(image.content).decode("ascii")
        self._qr_deadline = time.time() + self._qr_ttl
        self._set_state("waiting", MSG_SCAN)
        self._thread = threading.Thread(target=self._run, name="workbuddy-qr", daemon=True)
        self._thread.start()

    def poll(self) -> dict:
        with self._lock:
            outcome = self._outcome
        if self._cancelled:
            return {"status": FAILED, "message": "已取消"}
        if outcome is not None:
            if outcome.get("error"):
                self.close()
                return {"status": FAILED, "message": str(outcome["error"])}
            try:
                return self.finish(outcome)
            except LoginError as e:
                self.close()
                return {"status": FAILED, "message": str(e)}
        if time.time() > self.deadline:
            self.close()
            return {"status": FAILED, "message": "等待登录超时，请重新发起"}
        return {"status": PENDING, "message": self._message, "qr": self.qr, "qr_status": self.state}

    def finish(self, outcome) -> dict:
        if outcome.get("error"):
            raise LoginError(str(outcome["error"]))
        credential = outcome.get("credential") or {}
        if not credential.get("accessToken"):
            raise LoginError("微信已确认登录，但没拿到 WorkBuddy 登录态")
        return {"status": OK, "message": "扫码登录成功", "credential": credential,
                "label": outcome.get("label") or None}

    def close(self) -> None:
        self._stranded.set()
        super().close()
        try:
            self._client.close()
        except Exception:
            pass

    # ---- 内部 ----
    def _set_state(self, state: str, message: str) -> None:
        self.state = state
        self._message = message

    def _run(self) -> None:
        try:
            code = self._wait_confirm()
            if code is None or self._stranded.is_set():
                return
            self._set_state("confirming", MSG_CONFIRMING)
            credential, label = self._complete(code)
            if self._stranded.is_set():
                return
            self.deliver({"credential": credential, "label": label})
        except LoginError as e:
            self.deliver({"error": str(e)})
        except Exception as e:                              # 线程里的异常都要变成结论
            self.deliver({"error": f"扫码登录失败：{type(e).__name__}: {str(e)[:160]}"})

    def _wait_confirm(self):
        last = ""
        errors = 0
        while not self._stranded.is_set():
            if time.time() > self._qr_deadline:
                raise LoginError("二维码已过期，请重新发起")
            url = f"{WX_POLL}{self._uuid}" + (f"&last={last}" if last else "")
            try:
                reply = self._client.get(url, headers={"User-Agent": _browser_ua(), "Referer": "https://open.weixin.qq.com/"})
                text = reply.text
                errors = 0
            except Exception as e:
                if self._stranded.is_set():
                    return None
                errors += 1
                if errors >= 5:
                    raise LoginError(f"查询扫码状态失败：{type(e).__name__}") from None
                time.sleep(min(max(self._poll_interval, 0.05), 2.0))
                continue
            code = _wx_code(text)
            errcode = _wx_errcode(text)
            if errcode == 405 and code:
                return code
            if errcode == 403:
                raise LoginError("已在手机上取消登录")
            if errcode == 402:
                raise LoginError("二维码已过期，请重新发起")
            if errcode == 404 and self.state == "waiting":
                self._set_state("scanned", MSG_SCANNED)
            if errcode in (404, 405):
                last = "404" if errcode == 404 else ""
            if self._poll_interval:
                time.sleep(min(max(self._poll_interval, 0.01), 2.0))
        return None

    def _complete(self, wx_code: str):
        query = urllib.parse.urlencode({"session_state": self._session_state, "type": "wechat", "code": wx_code})
        reply = self._client.get(f"{self.base}/auth-v2/realms/copilot/signin/verify?{query}",
                                 headers={"Accept": "application/json", "User-Agent": USER_AGENT})
        body = _safe_json(reply)
        reason = _reason(reply)
        if reply.status_code >= 400 or body.get("error"):
            raise LoginError(f"领取微信登录结果失败：{reason or f'HTTP {reply.status_code}'}")
        status_value = str(body.get("status") or "")
        if status_value == "account_select_required":
            raise LoginError("这个微信绑定了多个 WorkBuddy 账号，请改用浏览器登录选择账号")
        if status_value == "oneid_required":
            raise LoginError("这次登录需要企业账号认证，请改用浏览器登录")
        if status_value == "register_required":
            raise LoginError("这个微信还没有注册 WorkBuddy，请先在浏览器完成注册")
        if status_value != "ready_to_login" or not body.get("ticket"):
            raise LoginError(f"微信登录没有通过：{body.get('reason') or status_value or '未知状态'}")
        ticket = str(body["ticket"])
        query = urllib.parse.urlencode({"ticket": ticket, "response_type": "token",
                                        "session_state": self._session_state})
        reply = self._client.get(f"{self.base}/auth-v2/realms/copilot/signin/finalize?{query}",
                                 headers={"Accept": "application/json", "User-Agent": USER_AGENT})
        body = _safe_json(reply)
        if reply.status_code >= 400 or not body.get("access_token"):
            raise LoginError(f"建立 WorkBuddy 会话失败：{_reason(reply) or f'HTTP {reply.status_code}'}")
        # 把浏览器会话绑回插件 state（前端登录页在 finalize 后调用；失败不拦着后面按 state 取令牌）
        try:
            self._client.post(f"{self.base}/console/login/enterprise?state={self._plugin_state}",
                              headers={"Accept": "application/json", "X-Domain": self.host, "User-Agent": USER_AGENT})
        except Exception:
            pass
        token = self._plugin_token()
        account = self._plugin_account(token)
        access = pick(token, "accessToken")
        expires_in = _number(token.get("expiresIn"))
        expires_at = time.time() + expires_in if expires_in > 0 else jwt_exp(access)
        uid = pick(account, "uid", "userId") or jwt_uid(access)
        credential = {
            "accessToken": access, "refreshToken": pick(token, "refreshToken", "refresh_token"),
            "domain": pick(token, "domain").lower() or self.host, "uid": uid,
            "enterpriseId": pick(account, "enterpriseId"), "nickname": pick(account, "nickname", "name"),
            "edition": self.edition,
        }
        if expires_at:
            credential["expiresAt"] = int(expires_at)
        label = credential["nickname"] or (f"WorkBuddy {uid}" if uid else None)
        return credential, label

    def _plugin_token(self) -> dict:
        """按插件 state 取令牌：和浏览器登录同一个接口；一直 11217 就如实失败，不假装成功。"""
        headers = _headers(self.host, **ANON, **{"X-No-Enterprise-Id": "true", "X-No-Department-Info": "true"})
        for attempt in range(PLUGIN_POLL_ATTEMPTS):
            if self._stranded.is_set():
                raise LoginError("已取消")
            try:
                reply = self._client.get(f"{self.base}/v2/plugin/auth/token?state={urllib.parse.quote(self._plugin_state, safe='')}",
                                         headers=headers)
                body = _safe_json(reply)
                data = body.get("data") if isinstance(body.get("data"), dict) else {}
                if reply.status_code == 200 and body.get("code") == 0 and pick(data, "accessToken"):
                    return data
                if reply.status_code not in (200, 429, 500, 502, 503, 504) and body.get("code") not in (PLUGIN_TOKEN_WAITING, None):
                    break
            except Exception:
                pass
            if attempt + 1 < PLUGIN_POLL_ATTEMPTS:
                time.sleep(min(max(self._poll_interval, 0.01), 1.5))
        raise LoginError("微信已确认登录，但没拿到 WorkBuddy 登录态（插件授权可能没有绑定成功），请改用浏览器登录")

    def _plugin_account(self, token: dict) -> dict:
        headers = _headers(self.host, Authorization=f"Bearer {pick(token, 'accessToken')}",
                           **{"X-No-User-Id": "true", "X-No-Enterprise-Id": "true", "X-No-Department-Info": "true"})
        for attempt in range(ACCOUNT_ATTEMPTS):
            try:
                reply = self._client.get(f"{self.base}/v2/plugin/login/account?state={urllib.parse.quote(self._plugin_state, safe='')}",
                                         headers=headers)
                body = _safe_json(reply)
                data = body.get("data")
                if reply.status_code == 200 and body.get("code") == 0 and isinstance(data, dict):
                    return data
                if body.get("code") not in (ACCOUNT_WAITING, None) and reply.status_code not in (429, 500, 502, 503, 504):
                    break
            except Exception:
                pass
            if attempt + 1 < ACCOUNT_ATTEMPTS:
                time.sleep(min(max(self._poll_interval, 0.01), 1.0))
        return {}


def _browser_ua() -> str:
    return ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/130.0.0.0 Safari/537.36")


def _uuid_of(html: str) -> str:
    text = html or ""
    for pattern in (r"/connect/qrcode/([0-9A-Za-z_-]+)", r"uuid\s*=\s*['\"]([0-9A-Za-z_-]+)['\"]",
                    r"uuid=([0-9A-Za-z_-]+)"):
        match = re.search(pattern, text)
        if match:
            return match.group(1)
    return ""


def _wx_errcode(text: str):
    match = re.search(r"wx_errcode\s*=\s*(-?\d+)", text or "")
    return int(match.group(1)) if match else None


def _wx_code(text: str) -> str:
    match = re.search(r"wx_code\s*=\s*['\"]([^'\"]*)['\"]", text or "")
    return match.group(1) if match else ""
