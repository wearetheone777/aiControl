"""妙手（美团 CatPaw）桌面网关只读适配器：用户信息 + 可用 Credits / 套餐。

接口事实来源：techysy/CreditDaddy 的 src/catpawClient.js 与 README「妙手（美团 CatPaw）」一节
（2026-12-20 读取；仓库当前 NOASSERTION、1.8 之前 MIT，只采用接口路径 / 请求头 / 字段名 / 判定规则这类事实，
代码为独立实现）：
  GET https://catx.nocode.cn/api/gateway/auth/current-user  用户信息 {userId, name, mobile, avatarUrl}
  GET https://catx.nocode.cn/api/gateway/credit/balance     可用额度 data.availableCredits + 套餐 data.userPlan
      （planName / pro / expireTime / nextRefreshTime / status / autoRenew，时间为毫秒时间戳）
鉴权：X-Auth-Token: <token>（妙手桌面客户端网关同款）。响应信封 {code: 0, message, data}，code != 0 视为业务错误。
凭据由妙手客户端登录轮转，没有对外续期接口：401 / code 401 / 「未登录 / 登录失效」→ no_session，
请到妙手客户端重新登录后更新 token。
**无签到**：Credits 按套餐发放（参考实现：无每日签到活动）→ checkin() 如实 unsupported。
nextRefreshTime 在参考实现里当下次刷新 / 该额度的到期时间（normalizeCatpawBalance 的 expiresAt）：
这里只放进积分包行的 expire_at 给人看，不写 point_expiries——「刷新」不等于「清零」，没把握不挂过期提醒。
"""
from __future__ import annotations

import math
from datetime import datetime
from zoneinfo import ZoneInfo

from .. import config
from .base import UNSUPPORTED, AdapterResult
from .credentials import CredentialError, pick
from .http import HttpAdapter

GATEWAY = "https://catx.nocode.cn/api/gateway"
PROFILE_PATH = "/auth/current-user"
BALANCE_PATH = "/credit/balance"
_AUTH_WORDS = ("未登录", "登录失效", "登录凭据已过期")
# 2026-12-21 匿名实测：不带 / 带假 token 调两个网关接口 → HTTP 401 {"code":4011,"message":"Authentication failed"}
_AUTH_CODES = ("401", "4011")
_AUTH_EN = ("authentication failed",)


def _num(value) -> float | None:
    """非负数字（保留两位小数）；布尔、空值、读不出来都返回 None（Number(null) === 0 的坑不要踩）。"""
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, 2) if math.isfinite(number) and number >= 0 else None


def _ms_date(value) -> str:
    """毫秒时间戳 → 配置时区的 YYYY-MM-DD；空 / 0 / 读不出来返回空串。"""
    try:
        ms = float(value)
    except (TypeError, ValueError):
        return ""
    if not math.isfinite(ms) or ms <= 0:
        return ""
    try:
        return datetime.fromtimestamp(ms / 1000, ZoneInfo(config.TIMEZONE)).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return ""


def plan_of(data) -> dict:
    """data.userPlan → {name, pro, expires, refresh}（字段缺省按参考实现：pro ? 专业版 : 体验版）。"""
    user_plan = data.get("userPlan") if isinstance(data, dict) and isinstance(data.get("userPlan"), dict) else {}
    pro = user_plan.get("pro") is True
    name = str(user_plan.get("planName") or ("专业版" if pro else "体验版")).strip()
    return {"name": name, "pro": pro, "expires": _ms_date(user_plan.get("expireTime")),
            "refresh": _ms_date(user_plan.get("nextRefreshTime"))}


class CatPawAdapter(HttpAdapter):
    platform_key = "catpaw"
    platform_name = "妙手 CatPaw"
    capabilities = ("probe", "balance")

    def prepare(self) -> None:
        super().prepare()
        self.token = pick(self.cred, "token", "access_token", "accessToken", "ssoToken")
        if not self.token or not str(self.token).strip():
            raise CredentialError("缺少 token（妙手桌面客户端的访问令牌）")
        self.token = str(self.token).strip()

    def _headers(self) -> dict:
        return {"X-Auth-Token": self.token, "Accept": "application/json"}

    def _get(self, path: str):
        return self.send("GET", GATEWAY + path, self._headers())

    @staticmethod
    def _unpack(reply):
        """拆 {code, message, data} 信封。返回 (data | None, 错误文案 | None, 是否登录失效)。"""
        if reply.status == 401:
            return None, "妙手登录凭据已过期（HTTP 401）", True
        if not reply.ok:
            return None, f"妙手接口失败（HTTP {reply.status}：{reply.error()}）", False
        body = reply.dict
        if not body:
            return None, "妙手接口返回的不是 JSON 对象", False
        code = body.get("code")
        message = str(body.get("message") or body.get("errorCode") or "").strip()
        if str(code) != "0":
            lowered = message.lower()
            lost = (str(code) in _AUTH_CODES or any(word in message for word in _AUTH_WORDS)
                    or any(word in lowered for word in _AUTH_EN))
            return None, f"妙手接口返回错误（{code}：{message or '未知错误'}）", lost
        data = body.get("data")
        return data if isinstance(data, dict) else {}, None, False

    @staticmethod
    def _lost(error: str) -> AdapterResult:
        return AdapterResult(result="no_session", session_valid=False, code="401",
                             message=f"{error}；请在妙手客户端重新登录后更新 token")

    def _probe(self) -> AdapterResult:
        reply = self._get(PROFILE_PATH)
        data, error, lost = self._unpack(reply)
        if lost:
            return self._lost(error)
        if error:
            return AdapterResult(result="failed", code=str(reply.status), message=error)
        uid = data.get("userId") if isinstance(data, dict) else None
        if uid is None or not str(uid).strip():
            return AdapterResult(result="failed", code=str(reply.status),
                                 message="妙手用户信息响应缺少 userId（上游结构可能变化）")
        name = str(data.get("name") or "").strip()
        return AdapterResult(result="ok", message=f"登录态正常{('（' + name + '）') if name else ''}",
                             detail={"uid": str(uid), "username": name})

    def _balance(self) -> AdapterResult:
        reply = self._get(BALANCE_PATH)
        data, error, lost = self._unpack(reply)
        if lost:
            return self._lost(error)
        if error:
            return AdapterResult(result="failed", code=str(reply.status), message=error)
        value = _num(data.get("availableCredits")) if isinstance(data, dict) else None
        if value is None:
            return AdapterResult(result="failed", code="no_credits",
                                 message="妙手额度响应里没有 availableCredits（上游结构可能变化）")
        plan = plan_of(data)
        points = int(round(value))
        package = {"total": value, "left": value, "used": None, "expire_at": plan["refresh"], "start_at": "",
                   "package_type": plan["name"], "source": "妙手套餐额度", "product": plan["name"],
                   "unit": "Credits", "status": "active" if value > 0 else "exhausted"}
        detail = {"points": points, "points_exact": value, "total_points": value, "used_points": None,
                  "plan": plan["name"], "is_subscribed": plan["pro"], "packages": [package]}
        if plan["expires"]:
            detail["plan_expire_at"] = plan["expires"]
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             message=f"余额查询成功：可用 {value:g} Credits（{plan['name']}）", detail=detail)

    def checkin(self) -> AdapterResult:
        """妙手没有每日签到（Credits 按套餐发放）：如实说，不发写请求。"""
        return AdapterResult(result=UNSUPPORTED, code="unsupported",
                             message="妙手（CatPaw）的 Credits 按套餐发放，没有每日签到接口")
