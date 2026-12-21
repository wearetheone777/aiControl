"""百度搭子（DuMate）扫码登录：纯 HTTP 重实现百度 Passport（tangram）二维码流程，不开浏览器。

协议事实来自 techysy/CreditDaddy 的 src/dumateQr.js 与 src/dumateClient.js（许可证 NOASSERTION，
只取协议事实、不复制代码），独立实现：
  1. GET passport.baidu.com/v2/api/getqrcode?tpl=bceplat&gid=..&callback=.. → {sign, imgurl}
  2. GET 二维码 PNG → data URI（给面板显示）
  3. GET /channel/unicast?channel_id=<sign>... 长轮询：errno=1 等待；channel_v.status=1 已扫码；
     status=0 已确认；errno=50000 风控拦截
  4. GET /v3/login/main/qrbdusslogin?bduss=<v>&u=.. → 落 Passport Cookie（errInfo.no==0）
  5. 跟随回跳链进 console.bce.baidu.com → bce-sessionid；缺 bce-user-info 时调
     /api/dumate/app/token/get 补齐账户 ID
  6. 缺 bce-sessionid 时用 Passport Cookie 走 quickLogin 快捷登录链兜底

凭据只交给 login_service 落库；面板与日志只拿二维码 data URI、状态与账号名。
"""
from __future__ import annotations

import base64
import json
import re
import threading
import time
import urllib.parse
import uuid

import httpx

from ..adapters.local import cookie_header
from .base import FAILED, OK, PENDING, LoginError, LoginFlow

PASSPORT = "https://passport.baidu.com"
CONSOLE_ORIGIN = "https://console.bce.baidu.com"
CONSOLE_HOST = "console.bce.baidu.com"
CONSOLE_URL = CONSOLE_ORIGIN + "/dumate/channel"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
DUMATE_COOKIE_HOST = "console.bce.baidu.com"
DUMATE_CSRF_COOKIE = "bce-user-info"
PASSPORT_NAMES = {"BDUSS", "BDUSS_BFESS", "STOKEN", "PTOKEN", "UBI", "UBI_BFESS", "BAIDUID", "BAIDUID_BFESS", "PASSID"}
QUICK_COOKIES = (("bce-login-type", "PASSPORT"), ("bce-login-type-detail", "SHARED_PASSPORT"),
                 ("bce-fe-load-type", "self"), ("x-bce-login-redirect-url", CONSOLE_URL),
                 ("x-bce-login-redirect-url-console", CONSOLE_URL))

MSG_SCAN = "请用百度 App 扫码登录"
MSG_GEN = "正在生成登录二维码…"
MSG_SCANNED = "已扫码，请在手机上确认"
MSG_CONFIRMING = "已确认，正在建立登录态…"
MSG_QUICK = "正在用百度通行证建立控制台会话…"
MSG_EXPIRED = "二维码已过期，请重新发起"


def _bare(domain) -> str:
    return str(domain or "").lstrip(".").lower()


def _unjsonp(text: str):
    """JSONP / 纯 JSON；对象字面量（单引号键）解不了返回 None，由调用方正则兜底。"""
    raw = (text or "").strip()
    match = re.match(r"^[^(]*\(([\s\S]*)\)\s*;?\s*$", raw)
    candidate = match.group(1) if match else raw
    try:
        return json.loads(candidate)
    except ValueError:
        return None


def _jsonp_no(text: str):
    match = re.search(r'"no"\s*:\s*"?\s*(-?\d+)', text or "")
    return int(match.group(1)) if match else None


def _jsonp_u(text: str):
    match = re.search(r'"u"\s*:\s*"((?:[^"\\]|\\.)*)"', text or "")
    if not match:
        return None
    return match.group(1).replace("\\/", "/").replace("\\\\", "\\")


def _set_cookies(resp) -> list[str]:
    try:
        return list(resp.headers.get_list("set-cookie"))
    except AttributeError:
        value = resp.headers.get("set-cookie")
        return [value] if value else []


def _pair(raw: str) -> tuple[str, str]:
    first = str(raw).split(";")[0]
    idx = first.find("=")
    if idx <= 0:
        return "", ""
    return first[:idx].strip(), first[idx + 1:].strip()


def _b64url_json(obj: dict) -> str:
    data = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


class _Jar:
    """够用的 Cookie 罐：name / value / domain，按域拼 Cookie 头。"""

    def __init__(self):
        self.cookies: list[dict] = []

    def add(self, name: str, value: str, domain: str = ""):
        if not name or value is None:
            return
        self.cookies = [c for c in self.cookies
                        if not (c["name"] == name and _bare(c["domain"]) == _bare(domain))]
        self.cookies.append({"name": name, "value": str(value), "domain": domain or ""})

    def add_set_cookie(self, raws: list[str], host: str):
        for raw in raws:
            name, value = _pair(raw)
            if not name:
                continue
            match = re.search(r"domain=([^;]+)", str(raw), re.I)
            self.add(name, value, match.group(1).strip() if match else host)

    def header(self, host: str) -> str:
        host = _bare(host)
        parts = []
        for c in self.cookies:
            domain = _bare(c["domain"])
            if not domain or host == domain or host.endswith("." + domain):
                parts.append(f"{c['name']}={c['value']}")
        return "; ".join(parts)

    def has(self, name: str) -> bool:
        return any(c["name"] == name and c["value"] for c in self.cookies)

    def all(self) -> list[dict]:
        return [dict(c) for c in self.cookies]


class DumateQrFlow(LoginFlow):
    """百度搭子扫码登录流程：start() 同步取二维码，后台线程轮询扫码状态直到确认 / 过期 / 取消。"""

    platform = "badazi"
    kind = "qr"

    def __init__(self, transport=None, wait: float = 600.0, poll_interval: float = 0.8, qr_ttl: float = 600.0):
        super().__init__(wait=max(wait, 1.0))
        self.hint = MSG_SCAN
        self.qr = ""
        self.state = "starting"
        self._message = MSG_GEN
        self._client = httpx.Client(transport=transport, follow_redirects=False,
                                    timeout=httpx.Timeout(40.0, connect=10.0))
        self._poll_interval = max(float(poll_interval), 0.0)
        self._qr_ttl = float(qr_ttl)
        self._stranded = threading.Event()
        self._thread = None
        self._qr_deadline = 0.0
        self._username = ""

    # ---- LoginFlow ----
    def start(self) -> None:
        self.hint = MSG_SCAN
        jar = _Jar()
        self._jar = jar
        gid = str(uuid.uuid4()).upper()
        callback = f"tangram_guid_{int(time.time() * 1000)}"
        log_page = urllib.parse.quote(f"traceId:pc_loginv5_{int(time.time())},logPage:loginv5")
        now = int(time.time() * 1000)
        query = urllib.parse.urlencode({"lp": "pc", "qrloginfrom": "pc", "gid": gid, "callback": callback,
                                        "apiver": "v3", "tt": now, "tpl": "bceplat", "logPage": log_page,
                                        "_": now})
        try:
            reply = self._get(f"{PASSPORT}/v2/api/getqrcode?{query}", jar)
            first = _unjsonp(reply.text)
        except Exception as e:
            raise LoginError(f"获取登录二维码失败：{type(e).__name__}: {e}") from None
        if not isinstance(first, dict) or int(first.get("errno", -1) or 0) != 0 or not first.get("sign"):
            errno = first.get("errno") if isinstance(first, dict) else reply.status_code
            raise LoginError(f"获取登录二维码失败（errno={errno}）")
        sign = str(first["sign"])
        img_base = str(first.get("imgurl") or f"passport.baidu.com/v2/api/qrcode?sign={sign}")
        img_base = re.sub(r"^https?://", "", img_base)
        img_url = f"https://{img_base}{'&' if '?' in img_base else '?'}lp=pc&qrloginfrom=pc&logPage={log_page}"
        try:
            image = self._get(img_url, jar)
        except Exception as e:
            raise LoginError(f"获取二维码图片失败：{type(e).__name__}: {e}") from None
        content_type = str(image.headers.get("content-type") or "")
        if image.status_code != 200 or "image" not in content_type.lower():
            raise LoginError(f"获取二维码图片失败（HTTP {image.status_code}）")
        self.qr = "data:image/png;base64," + base64.b64encode(image.content).decode("ascii")
        self._qr_deadline = time.time() + self._qr_ttl
        self._set_state("waiting", MSG_SCAN)
        self._thread = threading.Thread(target=self._run, args=(sign, gid, callback, log_page, jar),
                                        name="dumate-qr", daemon=True)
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
        cookie, csrf = cookie_header(outcome.get("cookies") or [])
        return {"status": OK, "message": "扫码登录成功", "credential": {"cookie": cookie, "csrf": csrf},
                "label": outcome.get("account") or None}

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

    def _get(self, url: str, jar: _Jar | None = None, timeout: float = 20.0):
        headers = {"User-Agent": UA, "Accept": "*/*", "Referer": "https://login.bce.baidu.com/"}
        if jar is not None:
            headers["Cookie"] = jar.header(urllib.parse.urlsplit(url).hostname or "")
        reply = self._client.get(url, headers=headers, timeout=timeout)
        if jar is not None:
            jar.add_set_cookie(_set_cookies(reply), urllib.parse.urlsplit(url).hostname or "")
        return reply

    def _run(self, sign: str, gid: str, callback: str, log_page: str, jar: _Jar) -> None:
        try:
            confirmed = self._wait_confirm(sign, gid, callback, jar)
            if confirmed is None or self._stranded.is_set():
                return
            self._set_state("confirming", MSG_CONFIRMING)
            cookies, username = self._complete(confirmed, sign, callback, jar)
            if self._stranded.is_set():
                return
            self.deliver({"cookies": cookies, "account": username})
        except LoginError as e:
            self.deliver({"error": str(e)})
        except Exception as e:                                  # 线程里任何异常都要变成结论，不能让面板干等
            self.deliver({"error": f"扫码登录失败：{type(e).__name__}: {str(e)[:160]}"})

    def _wait_confirm(self, sign: str, gid: str, callback: str, jar: _Jar):
        errors = 0
        while not self._stranded.is_set():
            if time.time() > self._qr_deadline:
                raise LoginError(MSG_EXPIRED)
            now = int(time.time() * 1000)
            query = urllib.parse.urlencode({"channel_id": sign, "gid": gid, "tpl": "bceplat", "_sdkFrom": 1,
                                            "callback": callback, "apiver": "v3", "tt": now, "_": now})
            try:
                reply = self._get(f"{PASSPORT}/channel/unicast?{query}", jar, timeout=40.0)
                data = _unjsonp(reply.text)
                errors = 0
            except Exception as e:
                if self._stranded.is_set():
                    return None
                errors += 1
                if errors >= 5:
                    raise LoginError(f"查询扫码状态失败：{type(e).__name__}") from None
                time.sleep(min(max(self._poll_interval, 0.05), 2.0))
                continue
            if not isinstance(data, dict):
                data = {}
            if int(data.get("errno", 0) or 0) == 50000:
                raise LoginError("百度风控拦截了这次扫码登录，请稍后再试或改用本机客户端导入")
            channel = data.get("channel_v")
            if isinstance(channel, str):
                try:
                    channel = json.loads(channel)
                except ValueError:
                    channel = None
            if isinstance(channel, dict):
                status = int(channel.get("status", -1) or 0)
                if status == 0 and channel.get("v"):
                    return channel
                if status == 1 and self.state == "waiting":
                    self._set_state("scanned", MSG_SCANNED)
            if self._poll_interval:
                time.sleep(self._poll_interval)
        return None

    def _complete(self, channel: dict, sign: str, callback: str, jar: _Jar):
        now = int(time.time() * 1000)
        ticket = str(channel.get("v") or "")
        back = str(channel.get("u") or CONSOLE_URL)
        query = urllib.parse.urlencode({"v": now, "bduss": ticket, "u": back, "loginVersion": "v5",
                                        "qrcode": 1, "tpl": "bceplat", "maskId": "", "fileId": "", "lang": "",
                                        "apiver": "v3", "tt": now, "callback": callback, "_": now})
        reply = self._get(f"{PASSPORT}/v3/login/main/qrbdusslogin?{query}", jar)
        body = reply.text
        parsed = _unjsonp(body)
        no = None
        if isinstance(parsed, dict) and isinstance(parsed.get("errInfo"), dict):
            no = parsed["errInfo"].get("no")
        if no is None:
            no = _jsonp_no(body)
        if no is None or int(no) != 0:
            raise LoginError(f"登录确认失败（errInfo.no={no if no is not None else reply.status_code}）")
        ret = None
        if isinstance(parsed, dict) and isinstance(parsed.get("data"), dict):
            ret = parsed["data"].get("u")
        ret = ret or _jsonp_u(body) or channel.get("u")
        if ret:
            url = str(ret)
            for _ in range(10):
                hop = self._get(url, jar)
                location = hop.headers.get("location")
                if not location:
                    break
                url = urllib.parse.urljoin(url, location)
        if not jar.has("bce-sessionid"):
            passport = [c for c in jar.all() if c["name"] in PASSPORT_NAMES]
            if any(c["name"] in ("BDUSS", "BDUSS_BFESS") and c["value"] for c in passport):
                self._set_state("confirming", MSG_QUICK)
                cookies, username = self._quick_login(passport)
                for c in cookies:
                    jar.add(c["name"], c["value"], c.get("domain") or "")
                self._username = username
        if not jar.has("bce-sessionid"):
            raise LoginError("扫码登录成功但没有建立控制台会话（缺少 bce-sessionid），请改用本机客户端导入")
        cookies = jar.all()
        if not jar.has("bce-user-info"):
            cookies = self._heal_user_info(cookies)
        return cookies, self._username

    def _quick_login(self, passport: list[dict]):
        """缺 bce-sessionid 时的兜底：Passport Cookie → 快捷登录链 → 控制台会话。"""
        portrait_jar = _Jar()
        for c in passport:
            portrait_jar.add(c["name"], c["value"], c.get("domain") or ".baidu.com")
        profile = None
        try:
            reply = self._get("https://login.bce.baidu.com/passport-portrait", portrait_jar)
            data = json.loads(reply.text)
            if isinstance(data, dict) and data.get("success") and isinstance(data.get("result"), dict) \
                    and data["result"].get("username"):
                profile = data["result"]
        except Exception:
            profile = None
        if not profile:
            raise LoginError("百度通行证会话无效，请用百度 App 重新扫码")
        jar = _Jar()
        for c in passport:
            jar.add(c["name"], c["value"], c.get("domain") or ".baidu.com")
        for name, value in QUICK_COOKIES:
            jar.add(name, value, ".bce.baidu.com")
        context = _b64url_json({"portraitUrl": profile.get("portraitUrl") or "",
                                "username": profile.get("username") or ""})
        url = ("https://login.bce.baidu.com/postlogin/passport/wap?activate=true&passportShared=true&redirect="
               + urllib.parse.quote(CONSOLE_URL, safe="") + "&ocpcContext=" + urllib.parse.quote(context, safe=""))
        for _ in range(10):
            reply = self._get(url, jar)
            location = reply.headers.get("location")
            if not location:
                if url.startswith(CONSOLE_ORIGIN + "/") and reply.status_code == 200 and jar.has("bce-sessionid"):
                    cookies = jar.all()
                    if not jar.has("bce-user-info"):
                        cookies = self._heal_user_info(cookies)
                    return cookies, str(profile.get("username") or "")
                break
            url = urllib.parse.urljoin(url, location)
        if not jar.has("bce-sessionid"):
            raise LoginError("快捷登录没有建立控制台会话（缺少 bce-sessionid），请改用本机客户端导入")
        raise LoginError("快捷登录的回跳链没有到达控制台")

    def _heal_user_info(self, cookies: list[dict]) -> list[dict]:
        """控制台首页不一定下发 bce-user-info：调 dumate 应用 token 接口补账户 ID（csrf 来源）。"""
        if any(c["name"] == "bce-user-info" and c["value"] for c in cookies):
            return cookies
        header, _ = cookie_header(cookies)
        headers = {"Cookie": header, "Accept": "application/json", "Origin": CONSOLE_ORIGIN,
                   "Referer": CONSOLE_ORIGIN + "/dumate/channel", "User-Agent": UA}
        try:
            reply = self._client.get(f"{CONSOLE_ORIGIN}/api/dumate/app/token/get", headers=headers,
                                     timeout=20.0, follow_redirects=False)
        except Exception:
            return cookies
        if not (200 <= reply.status_code < 300):
            return cookies
        account_id = ""
        extras = []
        for raw in _set_cookies(reply):
            name, value = _pair(raw)
            if not name:
                continue
            if name == "bce-login-accountid":
                account_id = urllib.parse.unquote(value)
            extras.append({"name": name, "value": value, "domain": CONSOLE_HOST})
        if not account_id:
            return cookies
        kept = [c for c in cookies if not any(e["name"] == c["name"] for e in extras)]
        return kept + extras + [{"name": "bce-user-info", "value": account_id, "domain": CONSOLE_HOST}]
