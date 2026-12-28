"""F07「会话即额度」站点的只读余额适配器（凭据 = 网页登录 Cookie，没有签到，只读额度）。

接口事实来源：techysy/CreditDaddy（2026-12-22 经 GitHub API 读取 src/cookieSites.js、xiaomiMimoClient.js、
longcatClient.js、meooClient.js、riverClient.js；仓库 NOASSERTION，只采用接口路径 / 请求头 / 字段名 / 判定规则
这类事实，代码为独立实现）。匿名实测（假 Cookie，2026-12-22）的真实形态记在对应类注释里。

五个站点共用一个只读基类：capabilities = ("probe", "balance")，checkin() 如实 unsupported、不发写请求；
不自动续期（Cookie 会话失效 → no_session，提示重新登录后更新 Cookie）；平台报的到期日按日期分组写进
detail["expiries"]，由 checkin_service.register_expiry 进过期提醒（没有可靠到期日的站点不写）。

  mimo        小米 MiMo 控制台：userProfile 取 userId，balance 取充值 / 赠送余额（元）
  longcat     LongCat：token-packs/summary 取全部 ACTIVE 资源包（Token，带 expireTime → 到期提醒）
  meoo        Meoo 秒悟：entitlement/get 取积分余额与逐笔发放（每日首登 / 邀请 / 订阅，带到期日）
  tokenharbor Token Harbor：dashboard 页面 HTML 里读 Free allowance 已用百分比（余额按剩余百分比记）
  river       River AI：billing/account 取美元余额（WorkOS 会话 Cookie 直连；不做令牌兑换，见类注释）
  xiaohuanxiong 办公小浣熊：points/v1/balance 取积分余额与四桶构成；每日积分走客户端那条路
              （setting_info 判今日是否已到账 → 未到账才 POST desktop/v1/login/points/grant，幂等）
  lingxi      WPS 灵犀：tasks 判签到状态（claimed / available）+ credits/balance 灵点余额与资源包；
              available 才 POST tasks/daily_check_in/claim?date=YYYY-MM-DD（先查再领，幂等）
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote, unquote, urlencode
from zoneinfo import ZoneInfo

from .. import config
from .base import UNSUPPORTED, AdapterResult, write_result_unknown
from .credentials import CredentialError, pick
from .http import HttpAdapter, NetworkError

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/136.0.0.0 Safari/537.36")


def _num(value) -> float | None:
    """非负数字（保留两位小数）；布尔、空值、读不出来都返回 None（不要把 null 当 0）。"""
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, 2) if math.isfinite(number) and number >= 0 else None


def _expiry_groups(packages: list[dict]) -> list[dict]:
    """把未用完的包按到期日合并（point_expiries 要整数分）；和百度搭子 / Trae 同一口径。"""
    groups: dict[str, float] = {}
    for p in packages:
        day, left = p.get("expire_at"), p.get("left") or 0
        if day and left > 0:
            groups[day] = groups.get(day, 0.0) + float(left)
    return [{"expire_at": day, "points": int(round(points))} for day, points in sorted(groups.items())
            if int(round(points)) > 0]


def _day_of(value) -> str:
    """从 'YYYY-MM-DD...' / 'YYYY-MM-DD HH:MM:SS' 里取日期部分；9999 年那种占位值当没有。"""
    match = re.search(r"(\d{4})-(\d{2})-(\d{2})", str(value or ""))
    if not match or int(match.group(1)) >= 9000:
        return ""
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3))).isoformat()
    except ValueError:
        return ""


def _is_redirect(status: int) -> bool:
    return 300 <= status < 400


def _expire_ms(value) -> float | None:
    """批次到期时间 → 毫秒时间戳；认 ISO（Z / 偏移）与 'YYYY-MM-DD HH:MM:SS'（无时区按北京时间）。"""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text.replace(" ", "T"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
    return dt.timestamp() * 1000


def _ms_day(ms: float) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone(timedelta(hours=8))).date().isoformat()


class SessionQuotaAdapter(HttpAdapter):
    """只读会话额度适配器的公共骨架：凭据是 cookie 整串，只有 probe / balance。"""

    capabilities = ("probe", "balance")
    cookie_label = "登录会话 Cookie"
    checkin_message = "该平台只做只读额度监控，没有可调用的签到接口"
    login_hint = ""

    def prepare(self) -> None:
        super().prepare()
        cookie = pick(self.cred, "cookie", "Cookie", "session", "token")
        if not cookie or not str(cookie).strip():
            raise CredentialError(f"缺少 cookie（{self.cookie_label}）")
        self.cookie = str(cookie).strip()

    def _lost(self, message: str, code: str = "401") -> AdapterResult:
        hint = f"；{self.login_hint}" if self.login_hint else ""
        return AdapterResult(result="no_session", session_valid=False, code=code, message=f"{message}{hint}")

    def checkin(self) -> AdapterResult:
        """只读适配器：没有每日签到接口，如实说，不发写请求。"""
        return AdapterResult(result=UNSUPPORTED, code="unsupported", message=self.checkin_message)

    def _before(self) -> AdapterResult | None:
        """子类钩子：balance 前要先用别的接口拿点东西（如 MiMo 的 userId）时覆写。"""
        return None


# ---------------------------------------------------------------- 小米 MiMo

class MiMoAdapter(SessionQuotaAdapter):
    """小米 MiMo 控制台（platform.xiaomimimo.com）只读余额。

    事实（xiaomiMimoClient.js）：
      GET /api/v1/userProfile → { data: { userId, userName } }（宽容：data / result / 平铺，userId / user_id / id / uid）
      GET /api/v1/balance     → 可用余额字段：availableBalance / balance / totalBalance / cashBalance / amount（data / result / 平铺）
    匿名实测（2026-12-22，假 Cookie）：两个接口都回 HTTP 302 text/html（openresty 重定向到登录）→ 3xx 按会话失效处理。
    """

    platform_key = "mimo"
    platform_name = "小米 MiMo"
    cookie_label = "platform.xiaomimimo.com 的登录会话"
    login_hint = "请重新登录 platform.xiaomimimo.com 后更新 Cookie"
    checkin_message = "小米 MiMo 控制台是充值余额（按量扣费），没有每日签到接口"
    BASE = "https://platform.xiaomimimo.com"

    def _headers(self, referer: str | None = None) -> dict:
        return {"Cookie": self.cookie, "Referer": referer or (self.BASE + "/"),
                "Accept": "application/json, text/plain, */*", "User-Agent": UA}

    @staticmethod
    def _data(body) -> dict:
        if not isinstance(body, dict):
            return {}
        for env in ("data", "result"):
            if isinstance(body.get(env), dict):
                return body[env]
        return body

    @staticmethod
    def _auth_lost(reply) -> bool:
        return reply.status in (401, 403) or _is_redirect(reply.status)

    def _profile(self) -> AdapterResult:
        reply = self.send("GET", self.BASE + "/api/v1/userProfile", self._headers())
        if self._auth_lost(reply):
            lost = self._lost(f"小米 MiMo 会话已失效（HTTP {reply.status}）", str(reply.status))
            return lost
        if not reply.ok:
            return AdapterResult(result="failed", code=str(reply.status),
                                 message=f"小米 MiMo 接口失败（HTTP {reply.status}：{reply.error()}）")
        data = self._data(reply.body)
        uid = data.get("userId") or data.get("user_id") or data.get("id") or data.get("uid") or reply.dig("userId")
        if uid is None or not str(uid).strip():
            return AdapterResult(result="failed", code="no_uid",
                                 message="小米 MiMo 用户信息响应缺少 userId（上游结构可能变化）")
        name = str(data.get("userName") or data.get("user_name") or data.get("nickname") or data.get("name") or "").strip()
        return AdapterResult(result="ok", message=f"登录态正常{('（' + name + '）') if name else ''}",
                             detail={"uid": str(uid), "username": name})

    def _probe(self) -> AdapterResult:
        return self._profile()

    def _balance(self) -> AdapterResult:
        uid = ""
        profile = self._profile()
        if profile.result == "no_session":
            return profile
        if profile.result == "ok":
            uid = str(profile.detail.get("uid") or "")
        referer = f"{self.BASE}/console/balance" + (f"?userId={uid}" if uid else "")
        reply = self.send("GET", self.BASE + "/api/v1/balance", self._headers(referer))
        if self._auth_lost(reply):
            return self._lost(f"小米 MiMo 会话已失效（HTTP {reply.status}）", str(reply.status))
        if not reply.ok:
            return AdapterResult(result="failed", code=str(reply.status),
                                 message=f"小米 MiMo 余额查询失败（HTTP {reply.status}：{reply.error()}）")
        data = self._data(reply.body)
        body = reply.body if isinstance(reply.body, dict) else {}
        value = None
        for candidate in (data.get("availableBalance"), data.get("available_balance"), data.get("balance"),
                          data.get("totalBalance"), data.get("total_balance"), data.get("cashBalance"),
                          data.get("cash_balance"), data.get("amount"), body.get("balance")):
            value = _num(candidate)
            if value is not None:
                break
        if value is None:
            return AdapterResult(result="failed", code="no_credits",
                                 message="小米 MiMo 余额响应里没有可用余额字段（上游结构可能变化）")
        cash = _num(data.get("cashBalance") if data.get("cashBalance") is not None
                    else data.get("cash_balance", data.get("cash")))
        voucher = _num(next((data.get(k) for k in ("giftBalance", "gift_balance", "voucherBalance",
                                                    "voucher_balance", "voucher") if data.get(k) is not None), None))
        points = int(round(value))
        detail = {"points": points, "points_exact": value, "total_points": value, "used_points": None,
                  "unit": "元"}
        if cash is not None:
            detail["cash"] = cash
        if voucher is not None:
            detail["voucher"] = voucher
        message = f"余额查询成功：可用余额 {value:g} 元"
        if cash is not None or voucher is not None:
            parts = []
            if cash is not None:
                parts.append(f"充值 {cash:g}")
            if voucher is not None:
                parts.append(f"赠送 {voucher:g}")
            if parts:
                message += "（" + " / ".join(parts) + "）"
        return AdapterResult(result="ok", points_before=points, points_after=points, message=message, detail=detail)


# ---------------------------------------------------------------- LongCat

class LongCatAdapter(SessionQuotaAdapter):
    """LongCat（longcat.chat，美团）Token 资源包只读余额。

    事实（longcatClient.js）：
      POST /api/pay/quota/metering/token-packs/summary  body {}
        → { code: 0, data: { currentLot: {...}|null, otherLots: [...] } }
          每个 lot：remainingToken / totalToken / consumedToken / expireTime("YYYY-MM-DD HH:mm:ss", UTC+8)
          / consumeOrder / grantCategory / source / status（缺省 ACTIVE）
      GET /api/v1/user-current → { code: 0, data: { userId, email, name, loginStatus, ... } }
    匿名实测（2026-12-22，假 Cookie）：summary → HTTP 401 {"code":401,"msg":"用户未登录，请先登录"}；
    user-current → HTTP 200 {"code":0,"data":{...,"loginStatus":0,"userId":null,...}}（没登录时是 200 + 全空）。
    """

    platform_key = "longcat"
    platform_name = "LongCat"
    cookie_label = "longcat.chat 的登录会话"
    login_hint = "请重新登录 longcat.chat 后更新 Cookie"
    checkin_message = "LongCat 的 Token 资源包为购买 / 赠送发放，没有每日签到接口"
    BASE = "https://longcat.chat"
    _AUTH_CODES = ("401", "403")

    def _headers(self) -> dict:
        return {"Accept": "application/json, text/plain, */*", "Content-Type": "application/json",
                "Cookie": self.cookie, "Referer": self.BASE + "/platform/usage", "Origin": self.BASE,
                "x-requested-with": "XMLHttpRequest",
                "m-appkey": "fe_com.sankuai.friday.longcat.platform",
                "X-Client-Language": "zh", "User-Agent": UA}

    @staticmethod
    def _code_of(body) -> str:
        return str(body.get("code")) if isinstance(body, dict) and body.get("code") is not None else ""

    @staticmethod
    def _lc_day(value) -> str:
        """'YYYY-MM-DD HH:MM:SS'（按站点口径 UTC+8）→ 配置时区的 YYYY-MM-DD；解析不出给空串。"""
        match = re.match(r"^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})", str(value or ""))
        if not match:
            return _day_of(value)
        try:
            stamp = datetime(*map(int, match.groups()), tzinfo=timezone(timedelta(hours=8)))
            return stamp.astimezone(ZoneInfo(config.TIMEZONE)).date().isoformat()
        except (ValueError, OverflowError):
            return ""

    def _probe(self) -> AdapterResult:
        reply = self.send("GET", self.BASE + "/api/v1/user-current", self._headers())
        if reply.status in (401, 403):
            return self._lost(f"LongCat 会话已失效（HTTP {reply.status}）", str(reply.status))
        if not reply.ok:
            return AdapterResult(result="failed", code=str(reply.status),
                                 message=f"LongCat 身份接口失败（HTTP {reply.status}：{reply.error()}）")
        body = reply.dict
        code = self._code_of(body)
        if code in self._AUTH_CODES:
            return self._lost(f"LongCat 未登录（code {code}）", code)
        if code not in ("", "0"):
            return AdapterResult(result="failed", code=code, message=f"LongCat 身份接口返回错误（code {code}）")
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        uid = data.get("userId") or data.get("uid")
        email = data.get("email") or ""
        name = data.get("name") or ""
        login_status = data.get("loginStatus")
        if (not uid and not email and not name) or str(login_status) == "0":
            return self._lost("LongCat 未登录或会话已退出")
        label = name or email
        return AdapterResult(result="ok", message=f"登录态正常{('（' + str(label) + '）') if label else ''}",
                             detail={"uid": str(uid or ""), "email": str(email), "username": str(name)})

    def _balance(self) -> AdapterResult:
        reply = self.send("POST", self.BASE + "/api/pay/quota/metering/token-packs/summary", self._headers(), {})
        if reply.status in (401, 403):
            return self._lost(f"LongCat 会话已失效（HTTP {reply.status}）", str(reply.status))
        if not reply.ok:
            return AdapterResult(result="failed", code=str(reply.status),
                                 message=f"LongCat 资源包查询失败（HTTP {reply.status}：{reply.error()}）")
        body = reply.dict
        code = self._code_of(body)
        if code in self._AUTH_CODES:
            return self._lost(f"LongCat 未登录（code {code}）", code)
        if code not in ("", "0"):
            return AdapterResult(result="failed", code=code, message=f"LongCat 资源包接口返回错误（code {code}）")
        data = body.get("data")
        if not isinstance(data, dict):
            return AdapterResult(result="failed", code="no_data", message="LongCat 资源包响应里没有 data（上游结构可能变化）")
        lots: list[dict] = []
        if isinstance(data.get("currentLot"), dict):
            lots.append(data["currentLot"])
        if isinstance(data.get("otherLots"), list):
            lots.extend(x for x in data["otherLots"] if isinstance(x, dict))
        packages: list[dict] = []
        for item in lots:
            if str(item.get("status") or "ACTIVE").upper() != "ACTIVE":
                continue
            remaining, total = _num(item.get("remainingToken")), _num(item.get("totalToken"))
            if remaining is None or total is None:
                continue
            consumed = _num(item.get("consumedToken"))
            try:
                order = int(item.get("consumeOrder"))
            except (TypeError, ValueError):
                order = 99
            packages.append({
                "total": total, "left": remaining, "used": consumed if consumed is not None else 0.0,
                "expire_at": self._lc_day(item.get("expireTime")), "start_at": "",
                "package_type": str(item.get("grantCategory") or ""), "source": str(item.get("source") or ""),
                "product": "", "unit": "Token", "status": "active" if remaining > 0 else "exhausted",
                "_order": order})
        packages.sort(key=lambda p: (p["_order"], p["expire_at"] or "9999-12-31"))
        for p in packages:
            p.pop("_order", None)
        left_sum = sum(p["left"] for p in packages)
        total_sum = sum(p["total"] for p in packages)
        used_sum = sum(p["used"] for p in packages)
        points = int(round(left_sum))
        expiries = _expiry_groups(packages)
        detail = {"points": points, "points_exact": round(left_sum, 2), "total_points": round(total_sum, 2),
                  "used_points": round(used_sum, 2), "unit": "Token", "packages": packages,
                  "expiries": expiries}
        message = f"余额查询成功：Token 余额 {left_sum:g}" + (f"（{len(packages)} 个资源包）" if packages else "")
        return AdapterResult(result="ok", points_before=points, points_after=points, message=message, detail=detail)


# ---------------------------------------------------------------- Meoo 秒悟

class MeooAdapter(SessionQuotaAdapter):
    """Meoo 秒悟（meoo.com，阿里云）积分只读余额。

    事实（meooClient.js）：
      GET /api/v1/user/me          → { success: true, data: { user_id } }；未登录 data:null + redirectUrl
      GET /api/mc/entitlement/get  → { success: true, data: { userPointInfo: { account: { availableBalance },
                                     activeGrants: [{ sourceType, grantDetails: [{ remainingAmount, grantAmount,
                                     effectiveDate, expiresDate }] }] }, planCode, benefits: [{ typeCode, quota }] } }
      会话失效：HTTP 401/403 或 errCode / error.code / code ∈ NEED_LOGIN / LOGIN_INVALID / LOGIN_REQUIRED / NOT_LOGIN /
      UNAUTHORIZED，或 data.need_login=true。
    匿名实测（2026-12-22，假 Cookie）：user/me → HTTP 200 {"success":true,"data":null,"redirectUrl":…}；
    entitlement/get → HTTP 401 {"success":false,"errCode":"NEED_LOGIN",…}。
    **只读**：每日首登积分由 GET /api/mc/entitlement/init 触发（写接口），本适配器不调用、不代领。
    """

    platform_key = "meoo"
    platform_name = "Meoo 秒悟"
    cookie_label = "meoo.com 的登录会话"
    login_hint = "请重新登录 meoo.com 后更新 Cookie"
    checkin_message = "Meoo 的每日首登积分由网页登录触发（写接口），本适配器只读、不代领"
    BASE = "https://meoo.com"
    _AUTH_CODES = {"NEED_LOGIN", "LOGIN_INVALID", "LOGIN_REQUIRED", "NOT_LOGIN", "UNAUTHORIZED"}
    _SOURCE_LABEL = {"DAILY_LOGIN": "每日首登", "INVITE_REWARD": "邀请奖励", "SUBSCRIPTION": "订阅"}

    def _headers(self) -> dict:
        return {"Cookie": self.cookie, "Referer": self.BASE + "/", "Origin": self.BASE,
                "Accept": "application/json, text/plain, */*", "User-Agent": UA}

    def _get(self, path: str):
        """返回 (reply, data | None, 是否会话失效, 错误文案 | None)。"""
        reply = self.send("GET", self.BASE + path, self._headers())
        body = reply.body if isinstance(reply.body, dict) else None
        code = ""
        if body:
            err = body.get("error") if isinstance(body.get("error"), dict) else {}
            code = str(body.get("errCode") or err.get("code") or body.get("code") or "")
        data = body.get("data") if body and isinstance(body.get("data"), dict) else None
        need_login = bool(body and isinstance(body.get("data"), dict) and body["data"].get("need_login") is True)
        if reply.status in (401, 403) or code in self._AUTH_CODES or need_login:
            return reply, None, True, f"Meoo 会话已失效（{code or 'HTTP ' + str(reply.status)}）"
        if not reply.ok:
            return reply, None, False, f"Meoo 接口失败（HTTP {reply.status}：{reply.error()}）"
        if body is None:
            return reply, None, False, "Meoo 接口返回的不是 JSON 对象"
        if body.get("success") is False:
            message = str(body.get("errMsg") or body.get("message") or code or "success=false").strip()
            return reply, None, False, f"Meoo 接口返回错误（{message}）"
        if data is None:
            # 未登录时 user/me 是 200 + data:null + redirectUrl；没有 redirectUrl 的 data:null 按结构异常处理
            if body.get("redirectUrl"):
                return reply, None, True, "Meoo 未登录（接口要求跳转登录页）"
            return reply, {}, False, None
        return reply, data, False, None

    def _probe(self) -> AdapterResult:
        _, data, lost, error = self._get("/api/v1/user/me")
        if lost:
            return self._lost(error)
        if error:
            return AdapterResult(result="failed", code="failed", message=error)
        data = data or {}
        uid = data.get("user_id") or data.get("userId") or data.get("open_id")
        if uid is None or not str(uid).strip():
            return AdapterResult(result="failed", code="no_uid", message="Meoo 用户信息响应缺少 user_id")
        return AdapterResult(result="ok", message="登录态正常", detail={"uid": str(uid)})

    def _balance(self) -> AdapterResult:
        _, data, lost, error = self._get("/api/mc/entitlement/get")
        if lost:
            return self._lost(error)
        if error:
            return AdapterResult(result="failed", code="failed", message=error)
        data = data or {}
        upi = data.get("userPointInfo") if isinstance(data.get("userPointInfo"), dict) else {}
        account = upi.get("account") if isinstance(upi.get("account"), dict) else {}
        balance = _num(account.get("availableBalance"))
        if balance is None:
            return AdapterResult(result="failed", code="no_credits",
                                 message="Meoo 权益响应里没有 availableBalance（上游结构可能变化）")
        plan_code = str(data.get("planCode") or "").strip().lower()
        daily_quota = None
        if isinstance(data.get("benefits"), list):
            for benefit in data["benefits"]:
                if isinstance(benefit, dict) and benefit.get("typeCode") == "daily_login":
                    daily_quota = _num(benefit.get("quota"))
                    break
        packages: list[dict] = []
        for grant in upi.get("activeGrants") if isinstance(upi.get("activeGrants"), list) else []:
            if not isinstance(grant, dict):
                continue
            source = str(grant.get("sourceType") or grant.get("source") or "")
            details = grant.get("grantDetails") if isinstance(grant.get("grantDetails"), list) and grant["grantDetails"] else [grant]
            for item in details:
                if not isinstance(item, dict):
                    continue
                remaining = _num(next((item.get(k) for k in ("remainingAmount", "remaining", "availableAmount")
                                       if item.get(k) is not None), None))
                if remaining is None:
                    continue
                total = _num(next((item.get(k) for k in ("grantAmount", "amount", "totalAmount")
                                   if item.get(k) is not None), None))
                total = total if total is not None else remaining
                packages.append({
                    "total": total, "left": remaining, "used": round(max(total - remaining, 0.0), 2),
                    "expire_at": _day_of(item.get("expiresDate") or item.get("expireDate")),
                    "start_at": _day_of(item.get("effectiveDate")),
                    "package_type": self._SOURCE_LABEL.get(source.upper(), "积分包"), "source": source,
                    "product": "", "unit": "秒悟积分", "status": "active" if remaining > 0 else "exhausted"})
        points = int(round(balance))
        detail = {"points": points, "points_exact": balance, "used_points": 0, "unit": "秒悟积分",
                  "is_subscribed": False, "packages": packages, "expiries": _expiry_groups(packages)}
        if plan_code:
            detail["plan"] = f"Meoo {plan_code}"
        if daily_quota is not None:
            detail["daily_login_quota"] = daily_quota
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             message=f"余额查询成功：积分 {balance:g}", detail=detail)


# ---------------------------------------------------------------- Token Harbor

class TokenHarborAdapter(SessionQuotaAdapter):
    """Token Harbor（tokenharbor.ai）只读免费额度：从 dashboard 页面 HTML 里读已用百分比与重置倒计时。

    事实（cookieSites.js）：
      GET /dashboard 要带浏览器形请求头（裸 UA 会被边缘节点喂空壳页）；登录后页面有 "Free allowance"，
      或 Next.js SSR state 里有 userEmail。
      「已用百分比」：/Free allowance[\\s\\S]*?(\\d+)%\\s*(?:used|of total)/i，兜底 /Free allowance[\\s\\S]*?(\\d+)%/i；
      重置倒计时：/Resets?\\s+(?:in\\s+)?(?:(\\d+)\\s*[dD])?\\s*(?:(\\d+)\\s*[hH])?\\s*(?:(\\d+)\\s*[mM])?/i。
    匿名实测（2026-12-22，假 Cookie）：GET /dashboard → HTTP 307 {"redirect":"/login?next=%2Fdashboard",…}
    → 3xx 按会话失效处理。
    余额口径：points = 剩余百分比（100 − 已用），detail.unit="%"；重置时间只放 detail.reset_at，不写 point_expiries
    （重置不等于积分过期）。页面没带百分比（额度组件改成客户端渲染）时余额如实报失败，不编。
    """

    platform_key = "tokenharbor"
    platform_name = "Token Harbor"
    cookie_label = "tokenharbor.ai 的登录会话"
    login_hint = "请重新登录 tokenharbor.ai 后更新 Cookie"
    checkin_message = "Token Harbor 的免费额度按周期重置，没有每日签到接口"
    BASE = "https://tokenharbor.ai"
    _UA_MAC = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
               "Chrome/136.0.0.0 Safari/537.36")
    _EMAIL_RE = re.compile(r"userEmail[\"\\]*:[\"\\]*[^\"\\,]+@[^\"\\,]+|[\w.+-]+@[\w-]+\.[\w.]+")
    _USED_RE = re.compile(r"Free allowance[\s\S]*?(\d+)%\s*(?:used|of total)", re.I)
    _ANY_PCT_RE = re.compile(r"Free allowance[\s\S]*?(\d+)%", re.I)
    _RESET_RE = re.compile(r"Resets?\s+(?:in\s+)?(?:(\d+)\s*[dD])?\s*(?:(\d+)\s*[hH])?\s*(?:(\d+)\s*[mM])?", re.I)
    _LOGIN_RE = re.compile(r"sign\s?in|log\s?in", re.I)

    def _headers(self) -> dict:
        return {"Cookie": self.cookie, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.5", "Referer": self.BASE + "/",
                "Upgrade-Insecure-Requests": "1", "User-Agent": self._UA_MAC}

    def _page(self):
        reply = self.send("GET", self.BASE + "/dashboard", self._headers())
        if reply.status in (401, 403) or _is_redirect(reply.status):
            return reply, None, self._lost(f"Token Harbor 会话已失效（HTTP {reply.status}）", str(reply.status))
        if not reply.ok:
            return reply, None, AdapterResult(result="failed", code=str(reply.status),
                                              message=f"Token Harbor 页面请求失败（HTTP {reply.status}：{reply.error()}）")
        return reply, reply.text or "", None

    @classmethod
    def parse_used_percent(cls, html: str) -> int | None:
        if "Free allowance" not in (html or ""):
            return None
        match = cls._USED_RE.search(html) or cls._ANY_PCT_RE.search(html)
        if not match:
            return None
        try:
            return max(0, min(int(match.group(1)), 100))
        except ValueError:
            return None

    @classmethod
    def parse_reset_offset(cls, html: str) -> timedelta | None:
        match = cls._RESET_RE.search(html or "")
        if not match or not any(match.groups()):
            return None
        days, hours, minutes = (int(g) if g else 0 for g in match.groups())
        delta = timedelta(days=days, hours=hours, minutes=minutes)
        return delta if delta.total_seconds() > 0 else None

    def _probe(self) -> AdapterResult:
        _, html, error = self._page()
        if error:
            return error
        email_match = self._EMAIL_RE.search(html)
        if "Free allowance" in html or email_match:
            email = email_match.group(0)[-120:] if email_match else ""
            detail = {"email": email} if "@" in email else {}
            return AdapterResult(result="ok", message="登录态正常", detail=detail)
        if self._LOGIN_RE.search(html):
            return self._lost("Token Harbor 被重定向到登录页（会话已失效）")
        return AdapterResult(result="failed", code="no_marker",
                             message="Token Harbor 的 dashboard 页面里既没有 Free allowance 也没有 userEmail（页面可能改版）")

    def _balance(self) -> AdapterResult:
        _, html, error = self._page()
        if error:
            return error
        used = self.parse_used_percent(html)
        if used is None:
            if self._LOGIN_RE.search(html) and "Free allowance" not in html:
                return self._lost("Token Harbor 被重定向到登录页（会话已失效）")
            return AdapterResult(result="failed", code="no_quota",
                                 message="Token Harbor 页面里没找到 Free allowance 的百分比（可能改版，或额度组件改成了客户端渲染）")
        remaining = 100 - used
        detail = {"points": remaining, "points_exact": remaining, "used_percent": used,
                  "remaining_percent": remaining, "unit": "%"}
        delta = self.parse_reset_offset(html)
        if delta:
            detail["reset_at"] = (config.now() + delta).strftime("%Y-%m-%d %H:%M")
        return AdapterResult(result="ok", points_before=remaining, points_after=remaining,
                             message=f"余额查询成功：免费额度剩余 {remaining}%（已用 {used}%）", detail=detail)


# ---------------------------------------------------------------- River AI

class RiverAdapter(SessionQuotaAdapter):
    """River AI（console.river.ai）只读 Billing 余额。

    事实（riverClient.js）：
      GET /api/billing/account（带会话 Cookie，同源自动带；Referer /billing）→ { data: { balance_usd, ... } }
      （宽容：data / result / 平铺；balance_usd / balanceUsd / balance / available_balance_usd / availableBalance）
    匿名实测（2026-12-22，假 Cookie）：→ HTTP 401 {"error":"unauthorized","message":"authentication required"}。
    边界：参考实现还有一条「cookie 授予换 WorkOS access token 再重试」的刷新链（POST auth.console.river.ai
    /user_management/authenticate）。WorkOS 刷新是单次轮换——兑换成功后旧会话 cookie 立即作废，必须把新的
    Set-Cookie 原子落盘，否则会把用户还能用的会话弄坏。本适配器只做 cookie 直连，不兑换、不落盘新会话；
    直连 401 就按会话失效提示重新登录。
    """

    platform_key = "river"
    platform_name = "River AI"
    cookie_label = "console.river.ai 的登录会话（WorkOS 会话 cookie）"
    login_hint = "请在浏览器重新登录 console.river.ai 后更新 Cookie"
    checkin_message = "River AI 的额度是储值余额（$25 免费额度），没有每日签到接口"
    BASE = "https://console.river.ai"

    def _headers(self) -> dict:
        return {"Cookie": self.cookie, "Accept": "application/json, text/plain, */*",
                "Referer": self.BASE + "/billing", "User-Agent": UA}

    @staticmethod
    def parse_balance(body) -> float | None:
        if not isinstance(body, dict):
            return None
        data = {}
        for env in ("data", "result"):
            if isinstance(body.get(env), dict):
                data = body[env]
                break
        if not data and not any(env in body for env in ("data", "result")):
            data = body
        for key in ("balance_usd", "balanceUsd", "balance", "available_balance_usd", "availableBalance"):
            value = _num(data.get(key))
            if value is not None:
                return value
        return _num(body.get("balance_usd"))

    def _fetch(self):
        reply = self.send("GET", self.BASE + "/api/billing/account", self._headers())
        if reply.status in (401, 403):
            return None, self._lost(f"River AI 会话已失效（HTTP {reply.status}）", str(reply.status))
        if not reply.ok:
            return None, AdapterResult(result="failed", code=str(reply.status),
                                       message=f"River AI 余额查询失败（HTTP {reply.status}：{reply.error()}）")
        value = self.parse_balance(reply.body)
        if value is None:
            return None, AdapterResult(result="failed", code="no_credits",
                                       message="River AI 响应里没有 balance_usd（上游结构可能变化）")
        return value, None

    def _probe(self) -> AdapterResult:
        value, error = self._fetch()
        if error:
            return error
        points = int(round(value))
        return AdapterResult(result="ok", message=f"登录态正常，Billing 余额 ${value:g}",
                             detail={"points": points, "balance_usd": value})

    def _balance(self) -> AdapterResult:
        value, error = self._fetch()
        if error:
            return error
        points = int(round(value))
        detail = {"points": points, "points_exact": value, "total_points": value, "used_points": None,
                  "unit": "美元"}
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             message=f"余额查询成功：${value:g}", detail=detail)


# ---------------------------------------------------------------- 办公小浣熊（只读）

def _raccoon_token_of(cookie_or_token: str) -> str | None:
    """从 Cookie 串里取 raccoon_token（部分版本 / 旧页面叫 xhx_token）；整串本身就是三段式 JWT 时原样用。"""
    raw = str(cookie_or_token or "").strip()
    if not raw:
        return None
    match = re.search(r"(?:^|;\s*)(?:raccoon_token|xhx_token)=([^;]+)", raw)
    if match:
        return unquote(match.group(1).strip()).strip('"')
    if re.match(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$", raw):
        return raw
    return None


class XiaoHuanXiongAdapter(SessionQuotaAdapter):
    """办公小浣熊（office.xiaohuanxiong.com，API 在裸域 xiaohuanxiong.com）只读积分余额。

    事实（xiaohuanxiongClient.js）：
      API 只认 `Authorization: Bearer <raccoon_token>`（从 Cookie 的 raccoon_token 里取），
      另带 `X-Raccoon-Language: zh`；API 根是裸域 xiaohuanxiong.com（office 子域只负责页面，拼错会 307 跳登录）。
      GET /api/web/auth/v1/user_info → data.{id,name,email}
      GET /api/web/points/v1/balance → data.{available_points, daily_points, monthly_points, reward_points, topup_points,
                                          topup_frozen, enterprise_topup_points?}
      会话失效：HTTP 401/403，或 code 200001 / 200003（biz_code AUTH_*）。
    匿名实测（2026-12-22，假 Bearer）：两个接口都回 HTTP 401
      {"biz_code":"AUTH_AUTHORIZATION_VERIFY_FAILED","code":200003,"message":"authorization_verify_error"}。
    本机浏览器实测（2026-12-22，Chrome / Edge 的真实会话）：Cookie 里是 `raccoon_token`（JWT，payload owner_type=visitors）；
    只带访客会话调接口 → HTTP 404 {"biz_code":"PERMISSION_VISITOR_NO_PERMIT","code":200512,"message":"visitor_no_permit_error"}，
    按未登录处理；Cookie 名兼容旧名 `xhx_token`。
    每日积分走客户端那条路（2026-12-23，AIcivilization/dsh-checkin-all MIT）：GET office/v3/setting_info 的
    daily_point_claim 判今日状态 → 未到账才 POST desktop/v1/login/points/grant（空 body，幂等，granted 表示本次领到）。
    网页端每日签到是两步（points/v2/daily-claim/prepare → daily-claim），第二步强制阿里云滑块 captcha_param，
    不做也不绕过。
    """

    platform_key = "xiaohuanxiong"
    platform_name = "办公小浣熊"
    capabilities = ("probe", "checkin", "balance", "community_checkin")
    cookie_label = "office.xiaohuanxiong.com 的登录会话（含 raccoon_token）"
    login_hint = "请重新登录 office.xiaohuanxiong.com 后更新 Cookie"
    checkin_message = "办公小浣熊每日积分走登录发放（desktop/v1/login/points/grant），需要账号会话"
    BASE = "https://xiaohuanxiong.com"
    HOME = "https://office.xiaohuanxiong.com/home"
    SETTING_PATH = "/api/web/office/v3/setting_info"
    SETTING_ORG_PATH = "/api/web/org/user/office/v1/setting_info"
    GRANT_PATH = "/api/web/desktop/v1/login/points/grant"
    CLIENT_VERSION = "v1.3.3"          # 桌面客户端版本头（官方带 v 前缀）
    DAILY_POINTS_FALLBACK = 300        # 免费版每日额度；只在响应没带积分数时兜底
    _AUTH_CODES = ("200001", "200003")
    # 风控码（与小浣熊开源实现 magpie 插件 index.mjs 同一套口径：:1281-1295 的 200109、:1060-1067 的 200114）：
    #   200109 = HTTP 429「检测到异常调用或非官方客户端访问，账号已临时限制使用，限制将在几小时后自动解除，
    #            期间不支持提前恢复」—— 账号级临时封，不是限流；照着限流反复重试只会给已标记的账号再记一次异常调用；
    #   200114 = HTTP 403 平台直接拒绝为这个账号提供服务。
    # 两者都归 restricted（不当作会话失效去续期、当日不自动重试），平台原文原样留在 message 里。
    RISK_CODES = ("200109", "200114")
    RISK_HINTS = {
        "200109": "账号被平台风控临时限制（非官方客户端访问 / 异常调用），几小时后自动解除，期间不支持提前恢复",
        "200114": "平台拒绝为该账号提供服务（风控判定非官方客户端），平台侧解除前重试也不会变",
    }
    # 每日积分要人工去点的页面（网页端「领取积分」/「资源用量 › 积分明细」；滑块由平台页面自己出，不代答）
    CLAIM_URL = "https://www.xiaohuanxiong.com/work"
    CAPTCHA_CODE = "captcha_required"
    # 社区 21 天打卡挑战（2026-winter，2026-12-14 至 2027-01-10）
    COMMUNITY = "https://community.xiaohuanxiong.com"
    COMMUNITY_API = "/api/web/community/v1"
    WINTER_CODE = "2026-winter"
    WINTER_CASE_PATH = "/api/web/office/v3/activity_cases"
    COMMUNITY_MAX_WRITES = 20          # 单次运行默认写请求上限（同意 1 + 补签 2 + 奖励 4 + 转盘 10）
    # 积分任务状态（「赚取积分」页 /events/tasks 的数据源，2026-12-24 实机抓包核对）：
    # GET /api/web/points/v1/tasks → data.{new_user_task_states, invitee_task_states, invite}
    TASK_STATES_PATH = "/api/web/points/v1/tasks"
    # 活动页文案与奖励（tasks 页面 chunk page-001fedfd4e35e1ef.js 的 f 表：新人任务注册 / 桌面 / 移动各 3000、
    # 7 日活跃 1000、首次付费 2000）
    NEWCOMER_TASK_META = (
        ("register_pack", "新人注册礼包", 3000),
        ("desktop_login", "首次登录桌面端", 3000),
        ("mobile_login", "首次登录移动端", 3000),
    )
    INVITEE_TASK_META = (
        ("active_7d", "7 日活跃 3 天", 1000),
        ("first_payment", "30 日内首次付费", 2000),
    )

    def prepare(self) -> None:
        super().prepare()
        token = _raccoon_token_of(self.cookie)
        if not token:
            raise CredentialError("缺少 raccoon_token（office.xiaohuanxiong.com 登录会话的 Cookie 里那一段）")
        self.token = token
        self.auth_file = pick(self.cred, "authFile")
        identity = str(pick(self.cred, "office_identity") or "").strip()
        # 团队 / 企业号走 org 版 setting_info；personal 与空值都按个人号处理
        self.org_code = "" if identity.lower() in ("", "personal") else identity
        self.device_id = str(pick(self.cred, "device_id", "deviceId") or "").strip() or self._derived_device_id()

    def _derived_device_id(self) -> str:
        """每账号独立派生的客户端设备号（领取 / 心跳接口要求带一个稳定值）。

        用令牌 JWT 的 iss + sub（同一账号恒定）派生 UUID；读不出 JWT 时按令牌摘要稳定派生。
        不读取、不修改任何系统设备标识。"""
        seed = ""
        parts = str(self.token or "").split(".")
        if len(parts) == 3:
            try:
                raw = parts[1] + "=" * (-len(parts[1]) % 4)
                claims = json.loads(base64.urlsafe_b64decode(raw))
                if isinstance(claims, dict):
                    seed = f"{claims.get('iss', '')}:{claims.get('sub', '')}".strip(":")
            except Exception:
                seed = ""
        if not seed or seed == ":":
            seed = hashlib.sha256(str(self.token or "").encode("utf-8")).hexdigest()[:24]
        return str(uuid.uuid5(uuid.NAMESPACE_URL, "aicontrol:xiaohuanxiong:" + seed))

    def _headers(self) -> dict:
        return {"Accept": "application/json, text/plain, */*", "Authorization": f"Bearer {self.token}",
                "X-Raccoon-Language": "zh", "Referer": self.HOME, "User-Agent": UA}

    def _client_headers(self, platform: str) -> dict:
        """官方 web / 桌面客户端形状的请求头（X-Client-Platform / X-Client-Version / X-Client-Device-ID）。"""
        headers = self._headers()
        headers.update({"X-Client-Platform": platform, "X-Client-Version": self.CLIENT_VERSION,
                        "X-Client-Device-ID": self.device_id, "Origin": self.BASE,
                        "X-Raccoon-Language": "zh"})
        if self.org_code:
            headers["X-Org-Code"] = self.org_code
        return headers

    def _get(self, path: str, headers: dict | None = None):
        return self.send("GET", self.BASE + path, headers or self._headers())

    def _fails(self, error: str, code: str) -> AdapterResult:
        """读接口失败 → 结果。风控码单独归 restricted：既不是「会话失效」，也不是可重试的普通失败。"""
        text = str(code or "")
        if text in self.RISK_CODES:
            return AdapterResult(result="restricted", code=text, message=error)
        return AdapterResult(result="failed", code="failed", message=error)

    def _sync_from_client(self) -> bool:
        """桌面客户端自己续期了：从它落盘的 auth.json 重读同一账号的 Bearer（只读文件，不刷新网络）。"""
        if not self.auth_file:
            return False
        try:
            from pathlib import Path
            from . import local
            fresh = local.read_raccoon_desktop(Path(self.auth_file))
        except Exception:
            return False
        cookie = str(fresh.get("cookie") or "").strip()
        token = _raccoon_token_of(cookie)
        if not token or token == self.token:
            return False
        self.token = token
        self.cookie = cookie
        update = {"cookie": cookie, "authFile": self.auth_file}
        identity = pick(fresh, "office_identity")
        if identity:
            update["office_identity"] = identity
        self.credential_update = update
        return True

    def _fetch(self, path: str, headers_fn=None):
        """GET + 解包；会话失效时先试客户端落盘的新令牌，再判定失败。

        headers_fn 是可调用对象（每次重试都重新构造，令牌同步后才能带上新的 Authorization）。"""
        build = headers_fn or self._headers
        data, error, lost, code = self._unpack(self._get(path, build()))
        if lost and self._sync_from_client():
            data, error, lost, code = self._unpack(self._get(path, build()))
        return data, error, lost, code

    def _unpack(self, reply):
        """返回 (data | None, 错误文案 | None, 是否会话失效, 业务码)。"""
        body = reply.dict
        code = str(body.get("code") if body.get("code") is not None else "") if body else ""
        biz = str(body.get("biz_code") or "") if body else ""
        message = str(body.get("message") or body.get("msg") or "").strip() if body else ""
        # 风控码先判：403 带 200114 不能被当成「会话失效」拿去续期重试（200109 带的是 429）
        if code in self.RISK_CODES:
            hint = self.RISK_HINTS.get(code, "")
            return None, (f"办公小浣熊风控限制（{code}）：{hint}；"
                          f"平台原文：{message or biz or reply.status}"), False, code
        # 真实浏览器里没登录账号、只带访客会话（raccoon_token 的 owner_type=visitors）时：
        # HTTP 404 + code 200512 + biz_code PERMISSION_VISITOR_NO_PERMIT（2026-12-22 本机实测）→ 按未登录处理
        visitor = code == "200512" or biz.startswith("PERMISSION_VISITOR")
        if reply.status in (401, 403) or code in self._AUTH_CODES or biz.startswith("AUTH_") or visitor:
            hint = "（访客态，未登录账号）" if visitor else ""
            out_code = str(reply.status) if reply.status in (401, 403) else (code or str(reply.status))
            return None, f"办公小浣熊会话已失效{hint}（{code or biz or reply.status}：{message or 'authorization failed'}）", True, out_code
        if not reply.ok:
            return None, f"办公小浣熊接口失败（HTTP {reply.status}：{reply.error()}）", False, str(reply.status)
        if not body:
            return None, "办公小浣熊接口返回的不是 JSON 对象", False, ""
        if code not in ("", "0"):
            return None, f"办公小浣熊接口返回错误（{code}：{message or '未知错误'}）", False, code
        data = body.get("data")
        return (data if isinstance(data, dict) else {}), None, False, code

    def _probe(self) -> AdapterResult:
        data, error, lost, code = self._fetch("/api/web/auth/v1/user_info")
        if lost:
            return self._lost(error, code or "401")
        if error:
            return self._fails(error, code)
        uid = data.get("id") or data.get("user_id") or data.get("uid")
        if uid is None or not str(uid).strip():
            return AdapterResult(result="failed", code="no_uid", message="办公小浣熊用户信息响应缺少 id（上游结构可能变化）")
        name = str(data.get("name") or data.get("nickname") or data.get("email") or "").strip()
        return AdapterResult(result="ok", message=f"登录态正常{('（' + name + '）') if name else ''}",
                             detail={"uid": str(uid), "username": name})

    BILLS_PATH = "/api/web/points/v2/bills?type=income&paging.limit=100"
    BILLS_MAX_PAGES = 5

    def _income_bills(self) -> list[dict] | None:
        """积分发放批次（只读）：GET /api/web/points/v2/bills?type=income&paging.limit=100[&cursor=…]，最多 5 页。

        和小浣熊桌面端 / magpie raccoon 插件同一个接口（v1/bills 对 oauth 会话回 403）。
        读失败返回 None（不挂到期信息，不动已有条目）。
        """
        items: list[dict] = []
        cursor, seen = "", set()
        for _ in range(self.BILLS_MAX_PAGES):
            path = self.BILLS_PATH + (f"&cursor={cursor}" if cursor else "")
            try:
                data, error, lost, _code = self._fetch(path)
            except Exception:                            # noqa: BLE001 - 账单读不到就不挂到期，不影响余额
                return items or None
            if lost or error or not isinstance(data, dict) or not isinstance(data.get("items"), list):
                return items or None
            items.extend(x for x in data["items"] if isinstance(x, dict))
            nxt = data.get("next_cursor")
            if nxt is None and isinstance(data.get("paging"), dict):
                nxt = data["paging"].get("next_cursor")
            nxt = "" if nxt is None else str(nxt)
            if not nxt or not data["items"] or nxt in seen:
                break
            seen.add(nxt)
            cursor = nxt
        return items

    @staticmethod
    def _bill_expiries(bills: list[dict], balance: float, daily: float | None = None) -> list[dict]:
        """把余额摊到仍在有效期内的积分批次上，给出每个到期日还剩多少积分。

        口径同 magpie raccoon 插件的 heldByGrants：花费先耗掉最早到期的批次，余额落在到期最晚的批次上
        （每批最多压它的面值）。平台报了每日积分池（daily_points）时，每日批次只分这个池子的余额、
        奖励/加油包批次分其余的（每日 300 × 7 天共享当天还剩多少，少掉的是已经花掉的）。
        已过期 / 没有到期时间的批次跳过；余额超出所有批次的部分不挂日期，不猜。
        """
        now_ms = time.time() * 1000
        daily_grants: list[tuple[float, int]] = []
        other_grants: list[tuple[float, int]] = []
        for bill in bills:
            try:
                pts = int(float(bill.get("points") or 0))
            except (TypeError, ValueError):
                continue
            exp_ms = _expire_ms(bill.get("expire_at"))
            if pts <= 0 or exp_ms is None or exp_ms <= now_ms:
                continue
            if str(bill.get("biz_type") or "") == "daily_grant":
                daily_grants.append((exp_ms, pts))
            else:
                other_grants.append((exp_ms, pts))

        def held(grants: list[tuple[float, int]], amount: float) -> dict[float, int]:
            left, out = max(0, int(round(amount))), {}
            for exp_ms, pts in sorted(grants, key=lambda g: -g[0]):
                if left <= 0:
                    break
                take = min(pts, left)
                left -= take
                out[exp_ms] = out.get(exp_ms, 0) + take
            return out

        total: dict[float, int] = {}
        groups = ([(daily_grants, daily), (other_grants, max(0.0, balance - (daily or 0.0)))]
                  if daily is not None else [(daily_grants + other_grants, balance)])
        for grants, amount in groups:
            for exp_ms, pts in held(grants, amount).items():
                total[exp_ms] = total.get(exp_ms, 0) + pts
        return [{"expire_at": _ms_day(ms), "points": pts, "label": "积分批次到期"}
                for ms, pts in sorted(total.items()) if pts > 0]


    def _balance(self) -> AdapterResult:
        data, error, lost, code = self._fetch("/api/web/points/v1/balance")
        if lost:
            return self._lost(error, code or "401")
        if error:
            return self._fails(error, code)
        value = _num(data.get("available_points"))
        if value is None:
            return AdapterResult(result="failed", code="no_credits",
                                 message="办公小浣熊余额响应里没有 available_points（上游结构可能变化）")

        def bucket(key: str) -> float:
            number = _num(data.get(key))
            return number if number is not None else 0.0

        buckets = {"daily": bucket("daily_points"), "monthly": bucket("monthly_points"),
                   "reward": bucket("reward_points"), "topup": bucket("topup_points")}
        points = int(round(value))
        bills = self._income_bills()
        expiries = self._bill_expiries(bills, value, _num(data.get("daily_points"))) if bills else []
        detail = {"points": points, "points_exact": value, "total_points": value, "used_points": None,
                  "unit": "积分", "buckets": buckets, "expiries": expiries}
        for key in ("topup_frozen", "enterprise_topup_points"):
            number = _num(data.get(key))
            if number is not None:
                detail[key] = number
        message = (f"余额查询成功：积分 {value:g}（每日 {buckets['daily']:g} / 每月 {buckets['monthly']:g} / "
                   f"奖励 {buckets['reward']:g} / 加油包 {buckets['topup']:g}）")
        return AdapterResult(result="ok", points_before=points, points_after=points, message=message, detail=detail)

    def task_states(self) -> AdapterResult:
        """积分任务状态（只读）：GET /api/web/points/v1/tasks（公开入口，带 prepare / 凭据错误兜底）。"""
        return self._guard(self._task_states)

    def _task_states(self) -> AdapterResult:
        """积分任务状态（只读）：GET /api/web/points/v1/tasks。

        返回 data.new_user_task_states（register_pack / desktop_login / mobile_login）、
        data.invitee_task_states（active_7d / first_payment）与 data.invite（邀请统计）。
        这些任务都是「完成即自动发分」的一次性任务（注册 / 首次登录 / 活跃 / 付费 / 邀请），
        没有可代领的写接口，只做状态核对与面板展示；响应字段缺失按失败报，不猜。
        """
        data, error, lost, code = self._fetch(self.TASK_STATES_PATH)
        if lost:
            return self._lost(error, code or "401")
        if error:
            return self._fails(error, code)
        new_raw = data.get("new_user_task_states")
        inv_raw = data.get("invitee_task_states")
        invite = data.get("invite")
        if not isinstance(new_raw, list) or not isinstance(inv_raw, list) or not isinstance(invite, dict):
            return AdapterResult(result="failed", code="no_tasks",
                                 message="办公小浣熊积分任务响应里没有 new_user_task_states / invitee_task_states / invite（上游结构可能变化）")

        def normalize(raw_list, meta) -> list[dict]:
            """只列平台真的返回了的任务（#41 是邀请人，invitee_task_states 是空数组，不能凭空补两项）。"""
            by_key = {str(x.get("key") or ""): x for x in raw_list if isinstance(x, dict)}
            out = []
            for key, name, points in meta:
                row = by_key.get(key)
                if row is None:
                    continue
                status = str(row.get("status") or "unfinished").strip().lower()
                item = {"key": key, "name": name, "points": points, "status": status,
                        "completed": status == "completed"}
                for extra in ("active_days", "remaining_days", "deadline"):
                    if row.get(extra) is not None:
                        item[extra] = row[extra]
                out.append(item)
            for key, row in by_key.items():
                if any(x["key"] == key for x in out):
                    continue
                status = str(row.get("status") or "unfinished").strip().lower()
                out.append({"key": key, "name": key, "points": 0, "status": status,
                            "completed": status == "completed"})
            return out

        newcomer = normalize(new_raw, self.NEWCOMER_TASK_META)
        invitee = normalize(inv_raw, self.INVITEE_TASK_META)

        def number(key: str) -> float:
            value = _num(invite.get(key))
            return value if value is not None else 0.0

        info = {"registered_invitee_count": int(number("registered_invitee_count")),
                "granted_points": int(number("granted_points")),
                "remaining_reward_invitees": int(number("remaining_reward_invitees")),
                "register_reward_points": int(number("register_reward_points"))}
        done = sum(1 for x in newcomer + invitee if x["completed"])
        total = len(newcomer) + len(invitee)
        detail = {"newcomer": newcomer, "invitee": invitee, "invite": info,
                  "done_count": done, "total_count": total}
        return AdapterResult(result="ok", message=f"积分任务进度：已完成 {done}/{total}，已邀 {info['registered_invitee_count']} 人"
                                                   f"（累计邀请奖励 {info['granted_points']} 积分）",
                             detail=detail)

    # ---- 每日积分（客户端那条路）
    def checkin(self) -> AdapterResult:
        """每日积分：先读 setting_info 判今日是否已到账，未到账才 POST desktop/v1/login/points/grant。

        事实来源：AIcivilization/dsh-checkin-all（MIT）lib/providers/xiaohuanxiong.js：
          GET  /api/web/office/v3/setting_info → data.daily_point_claim {enabled, status, points}
          POST /api/web/desktop/v1/login/points/grant（空 body；X-Client-Platform: desktop-windows /
               X-Client-Version / X-Client-Device-ID）→ data.granted（true 本次领到 / false 今日已领，幂等）
        网页端那条 /api/web/points/v2/daily-claim 强制阿里云滑块 captcha_param（10router 对真账号实测），
        不做、也不绕过；能看到的是客户端登录发放这条路。
        """
        return self._guard(self._checkin)

    def _daily_state(self):
        """返回 (状态 dict, 错误结果 | None)：{enabled, claimed, status, points}。"""
        path = self.SETTING_ORG_PATH if self.org_code else self.SETTING_PATH
        data, error, lost, code = self._fetch(path, lambda: self._client_headers("web"))
        if lost:
            return None, self._lost(error, code or "401")
        if error:
            return None, self._fails(error, code)
        raw = data.get("daily_point_claim")
        if not isinstance(raw, dict):
            return None, AdapterResult(result="failed", code="no_daily_claim",
                                       message="办公小浣熊 setting_info 里没有 daily_point_claim（上游结构可能变化）")
        enabled = raw.get("enabled") is not False
        status = str(raw.get("status") or "").strip().lower()
        points = _num(raw.get("points")) or 0.0
        return {"enabled": enabled, "claimed": enabled and status == "claimed",
                "status": status, "points": points}, None

    def daily_state(self) -> dict | None:
        """只读：今日每日积分状态（enabled / claimed / status / points）；读不到返回 None。"""
        state, error = self._daily_state()
        return None if error is not None else state

    def _checkin(self) -> AdapterResult:
        state, error = self._daily_state()
        if error is not None:
            return error
        detail = {"status": state["status"], "points": state["points"]}
        if not state["enabled"]:
            return AdapterResult(result="inactive", code="daily_claim_disabled",
                                 message="该账号未开放每日积分领取（daily_point_claim.enabled=false）", detail=detail)
        if state["claimed"]:
            return self._with_balance(AdapterResult(result="already", message="今日每日积分已到账（已领取）", detail=detail))
        if self.dry_run:
            return AdapterResult(result="dry_run", message="dry_run：今日每日积分未到账，未发起领取", detail=detail)
        try:
            reply = self.send("POST", self.BASE + self.GRANT_PATH, self._client_headers("desktop-windows"), {})
        except NetworkError as e:
            return write_result_unknown("小浣熊每日积分发放", writes=1, detail={"network_error": str(e)[:120]})
        data, error, lost, code = self._unpack(reply)
        if lost:
            if self._sync_from_client():
                # 写请求收口：401/403 只同步桌面端新令牌，不重发发放（避免重复发放/重复计数）
                return AdapterResult(result="cooldown", code="auth_refreshed", retry_after=300, writes=1,
                                     message="小浣熊每日积分登录凭据已从桌面端同步续期，未自动重发发放请求（避免重复发放），稍后自动确认",
                                     detail={**detail, "step": "daily_grant"})
            return self._lost(error, code or "401")
        if reply.status >= 500:
            return write_result_unknown("小浣熊每日积分发放", writes=1, detail={"http_status": reply.status},
                                        reason=f"HTTP {reply.status}")
        if error:
            return self._fails(error, code)
        granted = data.get("granted") is True
        points = _num(data.get("points"))
        popup = data.get("popup") if isinstance(data.get("popup"), dict) else {}
        if points is None:
            points = _num(popup.get("points"))
        if points is None and granted:
            points = state["points"] or float(self.DAILY_POINTS_FALLBACK)
        quota = state["points"] or float(self.DAILY_POINTS_FALLBACK)
        detail.update(granted=granted, points=points or 0.0, daily_points=quota)
        if not granted:
            # granted=false 不等于已领：回读一次今日状态，只有 claimed 才是今天已经发过了（幂等）。
            # 2026-12-24 真实账号 #41：setting_info 仍是 claimable、余额没变，grant 回 granted=false —— 
            # 桌面端发放没到账，网页端领取要阿里云滑块，如实判 failed 让人工去网页端领，不能误报成已签。
            fresh, fresh_err = self._daily_state()
            if fresh is not None and fresh["claimed"]:
                detail["status"] = fresh["status"]
                return self._with_balance(AdapterResult(result="already", message="今日每日积分已领取（幂等）", detail=detail))
            detail["status"] = (fresh or {}).get("status", "claimable")
            # 滑块场景如实标「需人工（滑块）」而不是失败：阿里云滑块重试一万次也过不了，
            # 算成失败会让连续失败计数 / 补跑阶梯 / 失败告警围着它空转；也不能静默当成已领。
            # 走这条结果之前，checkin_service 仍会先经官方客户端点「领取积分」真实发放（不退化）。
            detail.update(captcha="aliyun_slider", claim_url=self.CLAIM_URL)
            return self._with_balance(AdapterResult(
                result="manual", code=self.CAPTCHA_CODE,
                message="需人工（滑块）：今日每日积分仍待领取（桌面端发放接口返回 granted=false 且今日状态仍是可领取），"
                        "网页端领取要过阿里云滑块，请在「资源用量 › 积分明细」点「每日积分领取」，"
                        f"完成验证后到账：{self.CLAIM_URL}",
                detail=detail))
        return self._with_balance(AdapterResult(result="ok", gained_points=int(round(points or 0)),
                                                message=f"签到成功（每日积分 +{(points or 0):g}）", detail=detail))


    # ---- 社区 21 天打卡挑战（community.xiaohuanxiong.com / 2026-winter）
    def community_checkin(self, max_writes: int | None = None) -> AdapterResult:
        """小浣熊社区「21 天打卡挑战」每日同步（活动 2026-winter）。

        接口事实（community-web 前端 chunk 05v.y3t3wmh38.js + 本机桌面端 app.asar，2026-12-23 读取）：
          GET  {COMMUNITY}/api/web/community/v1/winter/consent                          → data.accepted
          POST {COMMUNITY}/api/web/community/v1/winter/consent  {"accepted": true}      → data.accepted（首次参与前同意规则）
          GET  .../api/web/community/v1/activities/2026-winter/checkin/calendar         → data.cycles[].days[].status
          POST .../activities/2026-winter/checkin/makeup {"target_date": "YYYY-MM-DD"}  → 用补卡卡补签
          GET  .../api/web/community/v1/winter/checkin/rewards                          → 累计打卡奖励
          POST .../winter/checkin/rewards/{id}/claim
          GET  .../activities/2026-winter/me/assets  → draw_count / nut_balance / remaining_makeup_quota
          POST .../activities/2026-winter/lottery/draw {"request_id": uuid}             → 每周转盘
          活动案例（公开）：GET xiaohuanxiong.com/api/web/office/v3/activity_cases?activity_code=2026-winter
          鉴权 = Bearer <IAM 令牌>（社区页面 Cookie xhx_token / 桌面端 auth.json 的 access_token，同一个值）；
          匿名 401 {"biz_code":"authorization_empty"}，假令牌 500 "invalid token"（2026-12-23 实测）。
          每日有效打卡只由「桌面端用当日案例完成首轮生成」触发：桌面端在成功回合后调
            POST /api/web/office/v3/activity_cases/local_turns {"activity_code","session_id","turn_id"}
          服务端核验该回合再记账。本方法不调用 local_turns（那会伪造任务进度），只做能自动的部分：
          同意规则 → 读日历 → 当前周期内用剩余补卡额度补签 → 领已达标的累计奖励 → 用抽奖次数转盘 → 回读日历；
          今日未打卡时把桌面端唤起链接（office-raccoon://scenario?exampleId=…&source=checkin）写进 message。
        """
        return self._guard(lambda: self._community_checkin(max_writes))

    @staticmethod
    def _winter_today() -> str:
        """活动按北京时间切日（日历里的日期就是 Asia/Shanghai 的日期）。"""
        return datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()

    @staticmethod
    def _winter_now() -> str:
        """抽奖结果记录时间（北京时间 ISO 秒精度）。"""
        return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")

    def _community_headers(self) -> dict:
        return {"Accept": "application/json", "Authorization": f"Bearer {self.token}",
                "Referer": f"{self.COMMUNITY}/{self.WINTER_CODE}", "Origin": self.COMMUNITY, "User-Agent": UA}

    def _community_call(self, method: str, path: str, body=None):
        """调社区接口，返回 (data | None, 错误文案 | None, 是否会话失效, 业务码 / HTTP 码, HTTP 状态码)。"""
        url = self.COMMUNITY + self.COMMUNITY_API + path
        headers = self._community_headers()
        reply = self.send(method, url, headers) if body is None else self.send(method, url, headers, body)
        status = reply.status
        payload = reply.dict
        biz = str(payload.get("biz_code") or "").strip()
        message = str(payload.get("message") or payload.get("details") or "").strip()
        low = f"{message} {str(reply.text or '')[:200]}".lower()
        if (reply.status in (401, 403) or biz.startswith("AUTH_") or biz == "authorization_empty"
                or "invalid token" in low or "code(200003)" in low):
            out = str(reply.status) if reply.status in (401, 403) else (biz or str(reply.status))
            return None, f"小浣熊社区会话已失效（{biz or reply.status}：{message or 'authorization failed'}）", True, out, status
        if not reply.ok:
            return None, f"小浣熊社区接口失败（HTTP {reply.status}：{message or reply.error()}）", False, str(reply.status), status
        if not payload:
            return None, "小浣熊社区接口返回的不是 JSON 对象", False, "", status
        if biz not in ("", "success"):
            return None, f"小浣熊社区接口返回错误（{biz}：{message or '未知错误'}）", False, biz, status
        return payload.get("data"), None, False, biz, status

    def _community(self, method: str, path: str, body=None):
        """社区只读请求；会话失效时先试桌面端落盘的新令牌再重试一次。写请求走 _community_write。"""
        data, error, lost, code, _status = self._community_call(method, path, body)
        if lost and method.upper() in ("GET", "HEAD") and self._sync_from_client():
            data, error, lost, code, _status = self._community_call(method, path, body)
        return data, error, lost, code

    def _community_write(self, path: str, body=None):
        """社区写请求（POST）统一收口。

        返回 (data, error, lost, code, outcome, reason)：
          outcome="done"           拿到可判定的业务响应（含 4xx / 业务码错误，交给调用方按原语义处理）
          outcome="auth_refreshed" 401/403 且已从桌面端同步新令牌：不重发，调用方返回 cooldown/auth_refreshed
          outcome="lost"           401/403 且没有可同步的新令牌：调用方按会话失效返回 no_session
          outcome="unknown"        网络异常 / 超时 / HTTP 5xx：写结果未知，调用方停止后续步骤并返回 write_result_unknown
        """
        try:
            data, error, lost, code, status = self._community_call("POST", path, body)
        except NetworkError as e:
            return None, f"网络不可达：{e}", False, "network", "unknown", f"网络异常（{type(e).__name__}）"
        if lost:
            if self._sync_from_client():
                return data, error, lost, "auth_refreshed", "auth_refreshed", ""
            return data, error, lost, code, "lost", ""
        if status >= 500:
            return data, error, lost, code, "unknown", f"HTTP {status}"
        return data, error, lost, code, "done", ""

    def _winter_case(self, today: str) -> dict:
        """今日活动案例（公开接口，读不到返回空对象，不阻塞打卡同步）。"""
        query = urlencode({"activity_code": self.WINTER_CODE, "date": today})
        try:
            reply = self.send("GET", self.BASE + self.WINTER_CASE_PATH + "?" + query, self._headers())
        except Exception:
            return {}
        data = reply.dict.get("data")
        cases = data.get("cases") if isinstance(data, dict) and isinstance(data.get("cases"), list) else []
        return next((c for c in cases if isinstance(c, dict) and c.get("date") == today
                     and c.get("available") is True), {})

    def today_case(self) -> dict:
        """今日活动案例（公开接口；读不到返回空对象）。"""
        try:
            self.prepare()
        except CredentialError:
            return {}
        return self._winter_case(self._winter_today())

    def community_today(self) -> dict:
        """只读日历：今日是否已打卡 + 活动状态（不读资产、不写、不消耗抽奖/补签额度）。"""
        try:
            self.prepare()
        except CredentialError as e:
            return {"ok": False, "code": "no_credential", "error": f"凭据不可用：{e}"}
        return self._community_today()

    def _community_today(self) -> dict:
        calendar, error, lost, code = self._community(
            "GET", f"/activities/{self.WINTER_CODE}/checkin/calendar")
        if lost:
            return {"ok": False, "code": code or "401", "session_valid": False,
                    "error": error or "小浣熊社区会话已失效"}
        if error:
            return {"ok": False, "code": code or "", "error": error}
        if not isinstance(calendar, dict):
            return {"ok": False, "code": "", "error": "小浣熊社区打卡日历响应格式异常（上游结构可能变化）"}
        status = str(calendar.get("activity_status") or "").strip().lower()
        today = self._winter_today()
        days = [d for c in (calendar.get("cycles") or []) if isinstance(c, dict)
                for d in (c.get("days") or []) if isinstance(d, dict)]
        today_day = next((d for d in days if d.get("date") == today), None)
        checked = str((today_day or {}).get("status") or "").lower().startswith("checked")
        return {"ok": True, "today": today, "today_checked_in": checked, "activity_status": status,
                "total_checkin_days": sum(1 for d in days if str(d.get("status") or "").lower().startswith("checked"))}

    def _community_checkin(self, max_writes: int | None) -> AdapterResult:
        budget = self.COMMUNITY_MAX_WRITES if max_writes is None else max(0, int(max_writes))
        writes = 0
        would_write = False
        notes: list[str] = []
        detail: dict = {}

        def day_checked(day) -> bool:
            return str((day or {}).get("status") or "").lower().startswith("checked")

        def auth_refreshed(step: str) -> AdapterResult:
            return AdapterResult(result="cooldown", code="auth_refreshed", retry_after=300, writes=writes,
                                 message=f"小浣熊社区登录凭据已从桌面端同步续期，未自动重发{step}请求（避免重复操作），稍后自动重试",
                                 detail={**detail, "notes": notes, "step": step})

        def write_unknown(step: str, reason: str, extra: dict | None = None) -> AdapterResult:
            notes.append(f"{step}结果未知：{reason}")
            out_detail = {**detail, "notes": notes, "step": step, "writes": writes}
            if extra:
                out_detail.update(extra)
            result = write_result_unknown(f"小浣熊社区「{step}」", writes=writes, detail=out_detail, reason=reason)
            result.message += f"；已停止后续步骤（{step} 之后不再继续），请到社区页面确认后再重试"
            return result

        # 1) 活动规则：未同意先同意（首次参与前提；写请求）
        consent, error, lost, code = self._community("GET", "/winter/consent")
        if lost:
            return self._lost(error, code or "401")
        if error:
            return AdapterResult(result="failed", code=code or "failed", message=error)
        accepted = isinstance(consent, dict) and consent.get("accepted") is True
        if not accepted:
            if self.dry_run or budget <= 0:
                would_write = True
                notes.append("尚未同意活动规则（未发起 POST winter/consent）")
            else:
                data, error, lost, code, outcome, reason = self._community_write(
                    "/winter/consent", {"accepted": True})
                writes += 1
                if outcome == "auth_refreshed":
                    return auth_refreshed("同意规则")
                if outcome == "unknown":
                    return write_unknown("同意规则", reason)
                if outcome == "lost" or lost:
                    return self._lost(error, code or "401")
                if error:
                    return AdapterResult(result="failed", code=code or "failed", message=error, writes=writes)
                accepted = isinstance(data, dict) and data.get("accepted") is True
                if not accepted:
                    return AdapterResult(result="failed", code="consent_failed", writes=writes,
                                         message="活动规则同意未生效（winter/consent 未返回 accepted=true）")
                notes.append("已同意活动规则")

        # 2) 打卡日历：判今天状态与当前周期
        calendar, error, lost, code = self._community("GET", f"/activities/{self.WINTER_CODE}/checkin/calendar")
        if lost:
            return self._lost(error, code or "401")
        if error:
            return AdapterResult(result="failed", code=code or "failed", message=error, writes=writes)
        if not isinstance(calendar, dict):
            return AdapterResult(result="failed", code="no_calendar", writes=writes, detail={"notes": notes},
                                 message="小浣熊社区打卡日历响应格式异常（上游结构可能变化）")
        status = str(calendar.get("activity_status") or "").strip().lower()
        if status and status != "active":
            return AdapterResult(result="inactive", code="event_inactive", writes=writes, detail={"notes": notes},
                                 message=f"小浣熊社区 {self.WINTER_CODE} 活动不在进行中（activity_status={status}）")

        today = self._winter_today()
        cycles = [c for c in (calendar.get("cycles") or []) if isinstance(c, dict)]
        days = [d for c in cycles for d in (c.get("days") or []) if isinstance(d, dict)]
        dates = [str(d.get("date")) for d in days if d.get("date")]
        today_day = next((d for d in days if d.get("date") == today), None)
        if today_day is None:
            if dates and today > max(dates):
                return AdapterResult(result="inactive", code="event_ended", writes=writes, detail={"notes": notes},
                                     message=f"小浣熊社区 {self.WINTER_CODE} 打卡周期已结束（最后一天 {max(dates)}）")
            if dates and today < min(dates):
                return AdapterResult(result="inactive", code="event_upcoming", writes=writes, detail={"notes": notes},
                                     message=f"小浣熊社区 {self.WINTER_CODE} 打卡尚未开始（第一天 {min(dates)}）")
            return AdapterResult(result="failed", code="no_today", writes=writes, detail={"notes": notes},
                                 message="打卡日历里没有今天的日期（上游结构可能变化）")

        checked_today = day_checked(today_day)
        checked_days = sum(1 for d in days if day_checked(d))
        today_status = str(today_day.get("status") or "").lower()
        detail.update(today=today, today_checked_in=checked_today, total_checkin_days=checked_days)
        if not checked_today and today_status not in ("today", "missed"):
            return AdapterResult(result="failed", code="today_unavailable", writes=writes,
                                 detail={**detail, "notes": notes},
                                 message=f"今日（{today}）案例未开放或日历状态异常（status={today_status or '空'}）")

        # 3) 资产：补卡额度、抽奖次数
        assets, aerr, alost, acode = self._community("GET", f"/activities/{self.WINTER_CODE}/me/assets")
        if alost:
            return self._lost(aerr, acode or "401")
        assets = assets if isinstance(assets, dict) else {}
        if aerr:
            notes.append(f"资产状态读不到：{aerr}")
        try:
            draw_count = int(assets.get("draw_count") or 0)
        except (TypeError, ValueError):
            draw_count = 0
        nut_balance = assets.get("nut_balance")
        raw_quota = assets.get("remaining_makeup_quota")
        try:
            quota = int(raw_quota) if raw_quota is not None else None
        except (TypeError, ValueError):
            quota = None

        # 4) 补签：只补当前周期里 missed 的日期（有剩余补卡额度才发写请求）
        current = next((c for c in cycles
                        if str(c.get("cycle_start") or "") <= today <= str(c.get("cycle_end") or "")), None)
        if current:
            if quota is None:
                try:
                    quota = max(0, min(2, int(current.get("makeup_limit") or 0))
                                - int(current.get("makeup_used") or 0))
                except (TypeError, ValueError):
                    quota = 0
            missed = [str(d.get("date")) for d in (current.get("days") or [])
                      if isinstance(d, dict) and d.get("status") == "missed" and d.get("date")]
            for date in missed:
                if quota <= 0:
                    break
                if self.dry_run or writes >= budget:
                    would_write = True
                    notes.append(f"补签 {date} 未执行（{'dry_run' if self.dry_run else '写请求额度用完'}）")
                    continue
                data, error, lost, code, outcome, reason = self._community_write(
                    f"/activities/{self.WINTER_CODE}/checkin/makeup", {"target_date": date})
                writes += 1
                if outcome == "auth_refreshed":
                    return auth_refreshed(f"补签 {date}")
                if outcome == "unknown":
                    return write_unknown(f"补签 {date}", reason)
                if outcome == "lost" or lost:
                    return self._lost(error, code or "401")
                if error:
                    notes.append(f"补签 {date} 失败：{error}")
                    if str(code or "") in ("makeup_quota_empty", "makeup_cycle_limit"):
                        break
                    continue
                outcome = str((data or {}).get("result") or "").upper() if isinstance(data, dict) else ""
                if outcome in ("SUCCESS", "ALREADY_DONE"):
                    notes.append(f"补签 {date} 成功")
                    quota -= 1
                else:
                    notes.append(f"补签 {date} 未生效（result={outcome or '空'}）")

        # 5) 累计打卡奖励：只领 available 且未 claimed 的（回读确认，不盲打）
        rewards, rerr, rlost, rcode = self._community("GET", "/winter/checkin/rewards")
        if rlost:
            return self._lost(rerr, rcode or "401")
        if rerr:
            notes.append(f"累计奖励列表读不到：{rerr}")
        elif isinstance(rewards, list):
            for reward in rewards:
                if not isinstance(reward, dict):
                    continue
                if reward.get("available") is not True or reward.get("claimed") is True:
                    continue
                rid = reward.get("id")
                if rid is None:
                    continue
                name = str(reward.get("prize_name") or rid)
                if self.dry_run or writes >= budget:
                    would_write = True
                    notes.append(f"累计奖励「{name}」未领取（{'dry_run' if self.dry_run else '写请求额度用完'}）")
                    continue
                data, error, lost, code, outcome, reason = self._community_write(
                    f"/winter/checkin/rewards/{rid}/claim")
                writes += 1
                if outcome == "auth_refreshed":
                    return auth_refreshed(f"领取累计奖励「{name}」")
                if outcome == "unknown":
                    return write_unknown(f"领取累计奖励「{name}」", reason)
                if outcome == "lost" or lost:
                    return self._lost(error, code or "401")
                if error:
                    notes.append(f"领取累计奖励「{name}」失败：{error}")
                    continue
                notes.append(f"已领取累计奖励「{name}」")

        # 6) 每周转盘：用已有抽奖次数，每次运行最多抽 10 次；每次结果记进 detail["draws"]
        draws: list[dict] = []
        draw_error = ""
        remaining_draws = draw_count
        drew = False
        if draw_count > 0:
            if self.dry_run:
                would_write = True
                notes.append(f"待转盘抽奖 {draw_count} 次（dry_run 未抽）")
            else:
                for _ in range(min(draw_count, 10)):
                    if writes >= budget:
                        draw_error = f"写请求额度用完（剩余 {max(draw_count - len(draws), 0)} 次抽奖下次再抽）"
                        notes.append(draw_error)
                        break
                    drew = True
                    drawn, error, lost, code, outcome, reason = self._community_write(
                        f"/activities/{self.WINTER_CODE}/lottery/draw", {"request_id": str(uuid.uuid4())})
                    writes += 1
                    if outcome == "auth_refreshed":
                        return auth_refreshed("转盘抽奖")
                    if outcome == "unknown":
                        return write_unknown("转盘抽奖", reason,
                                             {"draws": draws, "draw_count": remaining_draws,
                                              "nut_balance": nut_balance})
                    if outcome == "lost" or lost:
                        return self._lost(error, code or "401")
                    if error:
                        draw_error = error
                        notes.append(f"转盘抽奖失败：{error}")
                        break
                    info = drawn if isinstance(drawn, dict) else {}
                    prize = str(info.get("prize_name") or info.get("prize") or info.get("name") or "").strip()
                    draws.append({"prize": prize or "已抽 1 次", "prize_type": str(info.get("prize_type") or ""),
                                  "sector": str(info.get("sector_code") or info.get("wheel_sector") or ""),
                                  "at": self._winter_now()})
                    if info.get("draw_count") is not None:
                        try:
                            remaining_draws = int(info.get("draw_count"))
                        except (TypeError, ValueError):
                            pass
                    if info.get("nut_balance") is not None:
                        nut_balance = info.get("nut_balance")
                    notes.append(f"转盘抽奖：{prize or '已抽 1 次'}")
        # 6b) 抽过奖就回读资产确认剩余次数 / 坚果余额（以平台回读为准）
        if drew:
            fa, faerr, falost, facode = self._community("GET", f"/activities/{self.WINTER_CODE}/me/assets")
            if falost:
                return self._lost(faerr, facode or "401")
            if not faerr and isinstance(fa, dict):
                try:
                    remaining_draws = int(fa.get("draw_count") or 0)
                except (TypeError, ValueError):
                    pass
                if fa.get("nut_balance") is not None:
                    nut_balance = fa.get("nut_balance")
        # 剩余抽奖次数还没抽完（单次上限 10 次 / 写请求额度用完）：不让当天停在终态，留 failed 等补跑继续
        if not draw_error and remaining_draws > 0 and not self.dry_run:
            draw_error = f"还剩 {remaining_draws} 次抽奖未抽（单次运行最多 10 次，稍后补跑继续）"
            notes.append(draw_error)

        # 7) 回读确认：以日历为准，不以 HTTP 200 为准
        final, ferr, flost, fcode = self._community("GET", f"/activities/{self.WINTER_CODE}/checkin/calendar")
        if flost:
            return self._lost(ferr, fcode or "401")
        if not ferr and isinstance(final, dict):
            fdays = [d for c in (final.get("cycles") or []) if isinstance(c, dict)
                     for d in (c.get("days") or []) if isinstance(d, dict)]
            checked_today = day_checked(next((d for d in fdays if d.get("date") == today), None))
            checked_days = sum(1 for d in fdays if day_checked(d))
        detail.update(today_checked_in=checked_today, total_checkin_days=checked_days, draws=draws,
                      draw_count=remaining_draws, nut_balance=nut_balance)

        if checked_today:
            if draw_error:
                message = (f"今日已打卡（累计 {checked_days} 天），但转盘抽奖未完成：{draw_error}"
                           f"（剩余抽奖 {remaining_draws} 次，稍后自动重试）")
                if notes:
                    message += "；" + "；".join(notes)
                return AdapterResult(result="failed", code="draw_failed", writes=writes,
                                     detail={**detail, "notes": notes, "actionable": True}, message=message)
            message = f"小浣熊社区 21 天打卡：今日已打卡（累计 {checked_days} 天"
            if remaining_draws > 0:
                message += f"，剩余抽奖 {remaining_draws} 次"
            message += "）"
            if notes:
                message += "；" + "；".join(notes)
            return AdapterResult(result="already", message=message, writes=writes,
                                 detail={**detail, "notes": notes})

        case = self._winter_case(today)
        case_name = str(case.get("name") or "").strip()
        example_id = str(case.get("example_id") or "").strip()
        link = (f"office-raccoon://scenario?exampleId={quote(example_id, safe='')}&source=checkin"
                if example_id else "")
        notes.append("每日打卡需在桌面端用今日案例完成首轮生成（aiControl 不伪造生成进度）")
        message = f"今日（{today}）社区打卡待完成（累计 {checked_days} 天）：需在小浣熊桌面端发送今日案例首轮生成"
        if case_name:
            message += f"「{case_name}」"
        if link:
            message += f"；桌面端唤起链接：{link}"
        if notes:
            message += "；" + "；".join(notes)
        detail.update(actionable=True, launch_url=link, today_case=case_name)
        if self.dry_run and would_write:
            return AdapterResult(result="dry_run", writes=writes, detail={**detail, "notes": notes},
                                 message="dry_run：" + message + "（未发起写请求）")
        return AdapterResult(result="failed", code="desktop_required", writes=writes, detail={**detail, "notes": notes},
                             message=message)


    def community_status(self) -> dict:
        """面板只读展示：今日 / 累计打卡、剩余抽奖次数、坚果余额、官方抽奖记录（最近 20 条）。

        只发 GET（calendar + me/assets + me/lottery-records），不消耗抽奖次数、不发写请求。
        """
        try:
            self.prepare()
        except CredentialError as e:
            return {"ok": False, "supported": True, "error": f"凭据不可用：{e}"}
        calendar, error, lost, code = self._community("GET", f"/activities/{self.WINTER_CODE}/checkin/calendar")
        if lost:
            return {"ok": False, "supported": True, "code": code or "401", "session_valid": False,
                    "error": error or "小浣熊社区会话已失效"}
        if error:
            return {"ok": False, "supported": True, "code": code or "", "error": error}
        if not isinstance(calendar, dict):
            return {"ok": False, "supported": True, "error": "小浣熊社区打卡日历响应格式异常（上游结构可能变化）"}
        status = str(calendar.get("activity_status") or "").strip().lower()
        today = self._winter_today()
        days = [d for c in (calendar.get("cycles") or []) if isinstance(c, dict)
                for d in (c.get("days") or []) if isinstance(d, dict)]
        today_day = next((d for d in days if d.get("date") == today), None)
        checked = str((today_day or {}).get("status") or "").lower().startswith("checked")
        checked_days = sum(1 for d in days if str(d.get("status") or "").lower().startswith("checked"))

        assets, aerr, alost, acode = self._community("GET", f"/activities/{self.WINTER_CODE}/me/assets")
        if alost:
            return {"ok": False, "supported": True, "code": acode or "401", "session_valid": False,
                    "error": aerr or "小浣熊社区会话已失效"}
        if aerr:
            return {"ok": False, "supported": True, "code": acode or "", "error": aerr}
        assets = assets if isinstance(assets, dict) else {}
        total_days = checked_days
        try:
            if assets.get("total_checkin_days") is not None:
                total_days = int(assets.get("total_checkin_days") or 0)
        except (TypeError, ValueError):
            pass
        try:
            draw_count = int(assets.get("draw_count") or 0)
        except (TypeError, ValueError):
            draw_count = None

        records, rerr, rlost, rcode = self._community("GET", f"/activities/{self.WINTER_CODE}/me/lottery-records")
        if rlost:
            return {"ok": False, "supported": True, "code": rcode or "401", "session_valid": False,
                    "error": rerr or "小浣熊社区会话已失效"}
        draws: list[dict] = []
        if not rerr and isinstance(records, dict):
            for item in records.get("items") or []:
                if isinstance(item, dict) and item.get("prize_name"):
                    draws.append({"prize": str(item.get("prize_name")), "at": str(item.get("created_at") or "")})
        return {"ok": True, "supported": True, "activity": self.WINTER_CODE,
                "activity_status": status, "today": today, "today_checked_in": checked,
                "total_checkin_days": total_days, "draw_count": draw_count,
                "nut_balance": assets.get("nut_balance"),
                "remaining_makeup_quota": assets.get("remaining_makeup_quota"),
                "draws": draws,
                "note": f"社区 21 天打卡挑战（{self.WINTER_CODE}）：今日与累计打卡、剩余抽奖次数实时读取；"
                        f"抽奖记录取官方「我的抽奖记录」最近 20 条；每日打卡需在桌面端用当日案例完成首轮生成"}


# ---------------------------------------------------------------- WPS 灵犀（签到 + 余额）

class LingxiAdapter(SessionQuotaAdapter):
    """WPS 灵犀（lingxi.kdocs.cn）每日签到与灵点余额。

    事实（lingxiClient.js）：
      GET  /api/public/v1/tasks
           data.tasks[] 里 task_key / taskKey == 'daily_check_in'：status = claimed / available，
           reward_amount、extra.check_in_days[]（claimed 的条数 = 连签天数，当天奖励取 days[连签天数].reward）
      POST /api/public/v1/tasks/daily_check_in/claim?date=YYYY-MM-DD → {"result":"ok","data":{"total_claimed_credits":…}}
           **注意**：total_claimed_credits 是本轮周期累计（连签第 3 天返回 300，实际当天 +100），
           当天奖励一律走任务状态里的当日奖励链，不读这个累计值。
      GET  /api/public/v1/credits/balance
           data.{total_balance, total_bonus, total_purchased, bonus_credits[], purchased_credits[]}：
           余额看 total_balance（兜底 total_bonus + total_purchased）；逐包 {balance, value, consumed, expire_time, sku_key}。
      凭据 = WPS 会话 Cookie（wps_sid / kso_sid / rtk 等）；身份看 Cookie 里的 uid（响应里没有身份字段）。
      匿名实测（2026-12-22，假 Cookie）：tasks 与 balance 都回 HTTP 401
      {"hint":"用户无权限","msg":…,"result":"UserUnauthorized","v7code":401020001}。
      幂等：先查任务状态，claimed 直接 already；只有 available（或状态缺省）才 POST claim——绝不盲打。
    """

    platform_key = "lingxi"
    platform_name = "WPS 灵犀"
    capabilities = ("probe", "checkin", "balance")
    cookie_label = "lingxi.kdocs.cn 的 WPS 会话（wps_sid / kso_sid / rtk 等）"
    login_hint = "请重新登录 lingxi.kdocs.cn 后更新 Cookie"
    BASE = "https://lingxi.kdocs.cn"
    TASK_KEY = "daily_check_in"

    def _headers(self) -> dict:
        return {"Cookie": self.cookie, "Referer": self.BASE + "/", "Origin": self.BASE,
                "Accept": "application/json, text/plain, */*", "User-Agent": UA}

    @staticmethod
    def uid_of(cookie: str) -> str:
        """Cookie 里的 uid（纯数字）；响应里没有身份字段，它是唯一可靠身份源。"""
        for segment in str(cookie or "").split(";"):
            if "=" not in segment:
                continue
            name, _, value = segment.partition("=")
            value = value.strip()
            if name.strip() == "uid" and re.fullmatch(r"\d{1,20}", value):
                return value
        return ""

    def _lost_reply(self, reply) -> AdapterResult | None:
        if reply.status in (401, 403):
            return self._lost(f"WPS 灵犀会话已失效（HTTP {reply.status}）", str(reply.status))
        return None

    def _tasks(self):
        """返回 (tasks 列表 | None, daily 任务 | None, 错误结果 | None)。"""
        reply = self.send("GET", self.BASE + "/api/public/v1/tasks", self._headers())
        lost = self._lost_reply(reply)
        if lost:
            return None, None, lost
        if not reply.ok:
            return None, None, AdapterResult(result="failed", code=str(reply.status),
                                             message=f"WPS 灵犀任务列表查询失败（HTTP {reply.status}：{reply.error()}）")
        body = reply.dict
        if not body:
            return None, None, AdapterResult(result="failed", code=str(reply.status),
                                             message="WPS 灵犀任务列表返回的不是 JSON 对象")
        tasks = (body.get("data") or {}).get("tasks") if isinstance(body.get("data"), dict) else None
        if not isinstance(tasks, list):
            return None, None, AdapterResult(result="failed", code="no_tasks",
                                             message="WPS 灵犀任务列表响应里没有 data.tasks（上游结构可能变化）")
        daily = next((x for x in tasks if isinstance(x, dict)
                      and (x.get("task_key") or x.get("taskKey")) == self.TASK_KEY), None)
        return tasks, daily, None

    @staticmethod
    def _task_info(daily: dict | None) -> dict:
        if not isinstance(daily, dict):
            return {"checked_in": False, "reward": 100.0, "streak_days": 0, "status": ""}
        checked_in = str(daily.get("status") or "") == "claimed"
        reward = _num(daily.get("reward_amount") if daily.get("reward_amount") is not None
                      else daily.get("rewardAmount"))
        extra = daily.get("extra") if isinstance(daily.get("extra"), dict) else {}
        days = extra.get("check_in_days") if isinstance(extra.get("check_in_days"), list) else extra.get("checkInDays")
        streak = 0
        day_reward = None
        if isinstance(days, list):
            streak = sum(1 for d in days if isinstance(d, dict)
                         and (d.get("claimed") is True or d.get("status") == "claimed"))
            if streak < len(days) and isinstance(days[streak], dict):
                day_reward = _num(days[streak].get("reward") if days[streak].get("reward") is not None
                                  else days[streak].get("rewardAmount"))
        return {"checked_in": checked_in, "reward": day_reward if day_reward is not None else (reward or 100.0),
                "streak_days": streak, "status": str(daily.get("status") or "").lower()}

    @staticmethod
    def _stamp_day(value) -> str:
        """expire_time 可能是毫秒时间戳，也可能是 ISO 字符串 → 配置时区的 YYYY-MM-DD。"""
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                return datetime.fromtimestamp(float(value) / 1000, ZoneInfo(config.TIMEZONE)).date().isoformat()
            except (OverflowError, OSError, ValueError):
                return ""
        return _day_of(value)

    def _probe(self) -> AdapterResult:
        tasks, daily, error = self._tasks()
        if error:
            return error
        info = self._task_info(daily)
        uid = self.uid_of(self.cookie)
        detail = {"uid": uid, "checked_in": info["checked_in"], "streak_days": info["streak_days"]}
        if daily is None:
            return AdapterResult(result="ok", message="登录态正常（任务列表里没有每日签到任务）", detail=detail)
        text = "今日已签到" if info["checked_in"] else "今日未签到"
        return AdapterResult(result="ok", message=f"登录态正常（{text}）", detail=detail)

    def _balance(self) -> AdapterResult:
        reply = self.send("GET", self.BASE + "/api/public/v1/credits/balance", self._headers())
        lost = self._lost_reply(reply)
        if lost:
            return lost
        if not reply.ok:
            return AdapterResult(result="failed", code=str(reply.status),
                                 message=f"WPS 灵犀余额查询失败（HTTP {reply.status}：{reply.error()}）")
        body = reply.dict
        if not body:
            return AdapterResult(result="failed", code=str(reply.status),
                                 message="WPS 灵犀余额返回的不是 JSON 对象")
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        balance = _num(data.get("total_balance"))
        if balance is None:
            bonus = _num(data.get("total_bonus"))
            if bonus is not None:
                balance = round(bonus + (_num(data.get("total_purchased")) or 0.0), 2)
        if balance is None:
            return AdapterResult(result="failed", code="no_credits",
                                 message="WPS 灵犀余额响应里没有 total_balance（上游结构可能变化）")
        packages: list[dict] = []
        for kind_key, label in (("bonus_credits", "活动赠送"), ("purchased_credits", "购买")):
            rows = data.get(kind_key) if isinstance(data.get(kind_key), list) else []
            for item in rows:
                if not isinstance(item, dict):
                    continue
                left = _num(item.get("balance"))
                total = _num(item.get("value"))
                if left is None and total is None:
                    continue
                left = left if left is not None else 0.0
                total = total if total is not None else left
                if total <= 0 and left <= 0:
                    continue
                sku = str(item.get("sku_key") or "")
                consumed = _num(item.get("consumed"))
                packages.append({
                    "total": total, "left": left, "used": consumed if consumed is not None else round(max(total - left, 0.0), 2),
                    "expire_at": self._stamp_day(item.get("expire_time")),
                    "start_at": self._stamp_day(item.get("effect_time")),
                    "package_type": ("活动赠送" if sku == "ai_credits_grant" else (label if not sku else sku)),
                    "source": sku, "product": sku, "unit": "灵点",
                    "status": "active" if left > 0 else "exhausted"})
        points = int(round(balance))
        detail = {"points": points, "points_exact": balance, "total_points": round(balance, 2), "used_points": None,
                  "unit": "灵点", "packages": packages, "expiries": _expiry_groups(packages)}
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             message=f"余额查询成功：灵点 {balance:g}" + (f"（{len(packages)} 个资源包）" if packages else ""),
                             detail=detail)

    def checkin(self) -> AdapterResult:
        """先查任务状态，claimed 直接已有结论；只有 available（或状态缺省）才 POST claim。"""
        return self._guard(self._checkin)

    def _checkin(self) -> AdapterResult:
        _, daily, error = self._tasks()
        if error:
            return error
        if daily is None:
            return AdapterResult(result="inactive", code="no_task",
                                 message="WPS 灵犀任务列表里没有每日签到任务（daily_check_in）")
        info = self._task_info(daily)
        detail = {"streak_days": info["streak_days"], "reward": info["reward"]}
        if info["checked_in"]:
            return self._with_balance(AdapterResult(result="already", message=f"今日已签到（+{info['reward']:g} 灵点）",
                                                    detail=detail))
        if info["status"] not in ("available", ""):
            return AdapterResult(result="inactive", code="not_available",
                                 message=f"WPS 灵犀每日签到当前不可领（status={info['status']}）", detail=detail)
        if self.dry_run:
            return AdapterResult(result="dry_run", message="dry_run：今日未签到（available），未发起领取", detail=detail)
        url = f"{self.BASE}/api/public/v1/tasks/{self.TASK_KEY}/claim?date={config.today().isoformat()}"
        try:
            reply = self.send("POST", url, self._headers())
        except NetworkError as e:
            return write_result_unknown("WPS 灵犀签到", writes=1, detail={"network_error": str(e)[:120]})
        lost = self._lost_reply(reply)
        if lost:
            return lost
        if reply.status >= 500:
            return write_result_unknown("WPS 灵犀签到", writes=1, detail={"http_status": reply.status},
                                        reason=f"HTTP {reply.status}")
        if not reply.ok:
            return AdapterResult(result="failed", code=str(reply.status),
                                 message=f"WPS 灵犀签到失败（HTTP {reply.status}：{reply.error()}）")
        body = reply.dict
        if not body:
            return AdapterResult(result="failed", code="non_json", message="WPS 灵犀签到响应不是 JSON 对象")
        result_text = str(body.get("result") or "")
        code = str(body.get("code") if body.get("code") is not None else "")
        if result_text == "ok" or (not result_text and code in ("", "0")):
            reward = info["reward"]
            points_after = int(round(reward))
            res = AdapterResult(result="ok", gained_points=points_after,
                                message=f"签到成功（+{reward:g} 灵点）", detail=detail)
            return self._with_balance(res)
        if result_text.lower() in ("already", "claimed", "already_claimed"):
            return self._with_balance(AdapterResult(result="already", message=f"今日已签到（+{info['reward']:g} 灵点）",
                                                    detail=detail))
        message = str(body.get("message") or body.get("error") or body.get("msg") or result_text or code).strip()
        return AdapterResult(result="failed", code=code or result_text or "rejected",
                             message=f"WPS 灵犀签到被拒：{message[:120]}")
