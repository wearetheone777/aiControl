"""讯飞 Loomy 适配器：积分汇总 + 每日签到（Loomy 2.0 Workspace）。

接口事实来源：techysy/CreditDaddy 的 src/loomyClient.js（2026-12-20 读取；仓库当前 NOASSERTION、
1.8 之前 MIT，只采用接口路径 / 请求头 / 字段名 / 判定规则这类事实，代码为独立实现）：
  GET  https://loomy.xunfei.cn/api/workspace/auth/points-summary
       请求头 token: <session token>、X-Loomy-Client: loomy-desktop/2.0.0
       响应 {success: true, data: {permanent, daily, dailyCheckIn: {status, amount, businessDate},
            dailyLimitPoints?, dailyConsumedPoints?}}
  POST https://loomy.xunfei.cn/api/workspace/points/daily-check-in  {"businessDate": "YYYY-MM-DD"}  +每日积分
  POST https://loomy.xunfei.cn/api/workspace/points/first-login     {}（积分档案初始化，幂等）

口径（照参考实现 normalizePointsBalance）：
  · permanent / daily 是「永久积分」与「每日赠送积分」；remaining = permanent + daily。
  · dailyLimit：显式 dailyLimitPoints / dailyLimit 优先；没有时——
      待签到（dailyCheckIn.status=available 且 daily=0）→ 0（不到推「已用 5000」）；
      已签 / daily>0 → max(daily, 签到金额，缺省 5000)；
      其它且有积分 → 5000；否则 0。
  · dailyUsed：待签到 → 0；有 dailyConsumedPoints → 它的值；否则 max(0, dailyLimit - daily)。
  · 每日积分按北京时间 0 点清零：有剩余时 expire_at 标今天（当天的每日积分到期即作废），永久积分不挂到期。

签到的服务端码（参考实现）：
  DAILY_CHECK_IN_DATE_CHANGED → 重新查汇总：已签 → already；仍可领 → 用新 businessDate 重提交一次。
  FREE_REWARD_VERIFICATION_REQUIRED → 要安全验证，请到 Loomy 客户端里手动领取。
  FREE_REWARD_REJECTED → 账号暂不满足领取条件（不标受限，按 failed 报）。
HTTP 401 或 code=UNAUTHENTICATED / 100002 → no_session（2026-12-21 匿名实测：假 token → HTTP 401
{"success":false,"code":"100002","error":"会话失效"}）；其它 success != true 或非 2xx → failed。
businessDate 取汇总里的（YYYY-MM-DD 形式），没有 / 不合格式用配置时区的今天。
凭据里可选 `workspace_base` / `points_base` 覆盖两个基地址（参考实现的 pointsBaseUrl 同款覆盖；冒烟 / 自建
环境的测试钩子，默认 https://loomy.xunfei.cn/api/workspace 与 https://loomyad.xunfei.cn）。
"""
from __future__ import annotations

import math
from datetime import date

from .. import config
from .base import WRITE_UNKNOWN_CODE, AdapterResult, write_result_unknown
from .credentials import CredentialError, pick
from .http import HttpAdapter, NetworkError, _NO_BODY

WORKSPACE = "https://loomy.xunfei.cn/api/workspace"
POINTS_BASE = "https://loomyad.xunfei.cn"
INVITES_PATH = "/api/v1/invitation-codes"
CLIENT = "loomy-desktop/2.0.0"
SUMMARY_PATH = "/auth/points-summary"
CHECKIN_PATH = "/points/daily-check-in"
FIRST_LOGIN_PATH = "/points/first-login"
DEFAULT_CHECKIN_AMOUNT = 5000.0
_INVITE_AUTH_CODES = ("100002", "020002")
_POINTS_OK_CODES = ("0", "000000")


def _num(value, default: float = 0.0) -> float:
    if isinstance(value, bool) or value is None or value == "":
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _pick(data: dict, *keys):
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return None


def _valid_day(text) -> bool:
    if not isinstance(text, str) or len(text) != 10:
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def invite_rows(payload) -> list[dict]:
    """邀请码列表：payload.data.list[]（生产 {inviteCode, usedCount, maxUses, status}；
    客户端 bundle {code, usedCount, limit} 两种都归一化，照参考实现）。"""
    data = payload.get("data") if isinstance(payload, dict) else None
    items = data.get("list") if isinstance(data, dict) and isinstance(data.get("list"), list) else []
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        code = str(item.get("inviteCode") or item.get("code") or "").strip()
        if not code:
            continue
        limit_raw = item.get("maxUses") if item.get("maxUses") is not None else item.get("limit")
        rows.append({"id": str(item.get("id") or code), "code": code,
                     "used": int(_num(item.get("usedCount"), 0)), "limit": int(_num(limit_raw, 0)),
                     "status": str(item.get("status") or "").strip()})
    return rows


def _expiry_groups(packages: list[dict]) -> list[dict]:
    """带到期日、还有剩余的积分包 → [{expire_at, points, label}]（point_expiries 要整数分）。"""
    groups: dict[str, dict] = {}
    for pkg in packages:
        day, left = str(pkg.get("expire_at") or ""), float(pkg.get("left") or 0)
        if not day or left <= 0:
            continue
        hit = groups.setdefault(day, {"points": 0.0, "label": str(pkg.get("package_type") or "")[:120]})
        hit["points"] += left
    return [{"expire_at": d, "points": int(round(v["points"])), "label": v["label"]}
            for d, v in sorted(groups.items()) if int(round(v["points"])) > 0]


def points_of(data) -> dict:
    """auth/points-summary 的 data → 积分口径：permanent / daily / daily_limit / daily_used / total / remaining
    / packages（统一积分包行）/ checkin。"""
    payload = data if isinstance(data, dict) else {}
    inner = payload.get("data")
    if isinstance(inner, dict) and not any(k in payload for k in ("permanent", "daily", "dailyCheckIn")):
        payload = inner
    permanent = _num(_pick(payload, "permanent", "balance", "permanentPoints", "currentBalance", "longTermPoints"))
    daily = _num(_pick(payload, "daily", "dailyBalance", "dailyPoints", "dailyGiftPoints"))
    ci_raw = payload.get("dailyCheckIn")
    ci = ci_raw if isinstance(ci_raw, dict) else None
    ci_amount = DEFAULT_CHECKIN_AMOUNT
    if ci is not None and ci.get("amount") is not None:
        ci_amount = _num(ci.get("amount"), DEFAULT_CHECKIN_AMOUNT)
    status = str(ci.get("status") or "") if ci else ""
    waiting = bool(ci and status == "available" and daily == 0)
    raw_limit = _pick(payload, "dailyLimitPoints", "dailyLimit", "daily_limit")
    if raw_limit is not None and raw_limit != "":
        daily_limit = _num(raw_limit)
    elif waiting:
        daily_limit = 0.0
    elif ci and (status == "claimed" or daily > 0):
        daily_limit = max(daily, ci_amount)
    else:
        daily_limit = DEFAULT_CHECKIN_AMOUNT if (permanent > 0 or daily > 0) else 0.0
    consumed_raw = payload.get("dailyConsumedPoints")
    if waiting:
        daily_used = 0.0
    elif consumed_raw is not None and consumed_raw != "":
        daily_used = _num(consumed_raw)
    else:
        daily_used = max(0.0, daily_limit - daily)
    packages = []
    if permanent > 0:
        packages.append({"total": permanent, "left": permanent, "used": 0.0, "expire_at": "", "start_at": "",
                         "package_type": "永久积分", "source": "Loomy 积分", "product": "",
                         "unit": "积分", "status": "active"})
    if not waiting and (daily > 0 or daily_limit > 0):
        # 每日赠送积分按北京时间 0 点清零（没花完的当天作废）：有剩余才挂到期日 = 今天；
        # 永久积分不挂（不参与到期提醒）。口径与 magpie loomy 插件一致。
        from .. import config as _config
        daily_expire = _config.today().isoformat() if daily > 0 else ""
        packages.append({"total": daily_limit, "left": daily, "used": daily_used, "expire_at": daily_expire,
                         "start_at": "", "package_type": "每日赠送积分", "source": "Loomy 积分", "product": "",
                         "unit": "积分", "status": "active" if daily > 0 else "exhausted"})
    checkin = {}
    if ci:
        checkin = {"done": status == "claimed", "status": status, "reward": ci_amount,
                   "business_date": str(ci.get("businessDate") or ""), "resets_at": ci.get("resetsAt") or ""}
    return {"permanent": permanent, "daily": daily, "daily_limit": daily_limit, "daily_used": daily_used,
            "total": permanent + daily_limit, "remaining": permanent + daily,
            "packages": packages, "checkin": checkin}


class LoomyAdapter(HttpAdapter):
    platform_key = "loomy"
    platform_name = "讯飞 Loomy"
    capabilities = ("probe", "checkin", "balance")

    def prepare(self) -> None:
        super().prepare()
        self.token = pick(self.cred, "token", "apiKey", "session", "accessToken")
        if not self.token or not str(self.token).strip():
            raise CredentialError("缺少 token（Loomy 客户端会话 token）")
        self.token = str(self.token).strip()
        self.workspace = str(pick(self.cred, "workspace_base", "workspaceBase") or WORKSPACE).rstrip("/")
        self.points_base = str(pick(self.cred, "points_base", "pointsBase") or POINTS_BASE).rstrip("/")

    def _headers(self, has_body: bool = False) -> dict:
        headers = {"token": self.token, "Accept": "application/json", "X-Loomy-Client": CLIENT}
        if has_body:
            headers.update({"Content-Type": "application/json", "Origin": "https://loomy.xunfei.cn"})
        return headers

    def _call(self, path: str, method: str = "GET", body=None):
        """调 Workspace 接口 → (data | None, 错误结果 | None, server_code)。"""
        has_body = body is not None
        read_only = method.upper() in ("GET", "HEAD")
        try:
            reply = self.send(method, self.workspace + path, self._headers(has_body),
                              body if has_body else _NO_BODY)
        except NetworkError as e:
            if read_only:
                raise
            return None, write_result_unknown("Loomy 签到", writes=1,
                                              detail={"network_error": str(e)[:120]}), WRITE_UNKNOWN_CODE
        if not read_only and reply.status >= 500:
            return None, write_result_unknown("Loomy 签到", writes=1, detail={"http_status": reply.status},
                                              reason=f"HTTP {reply.status}"), WRITE_UNKNOWN_CODE
        payload = reply.dict
        code = str(payload.get("code") or "")
        if reply.status == 401 or code in ("UNAUTHENTICATED", "100002"):
            return None, AdapterResult(result="no_session", session_valid=False, code=code or "401",
                                       message="Loomy 会话已失效，请在 Loomy 客户端重新登录后更新 token"), code
        # 成功判定与 _invites_call 同口径：success:true，或 success 缺省且 code 缺省 / code in _POINTS_OK_CODES
        # （success 显式为 false 时一律失败，不能被空 code 覆盖）
        ok_code = not code or code in _POINTS_OK_CODES
        success_flag = payload.get("success")
        # code 路径只在拿到真实 JSON 对象时生效：非 JSON（payload 为空）一律失败
        ok = success_flag is True or (success_flag is None and ok_code and bool(payload))
        if not reply.ok or not ok:
            message = str(payload.get("error") or payload.get("desc") or payload.get("message")
                          or reply.error(160) or f"HTTP {reply.status}")
            return None, AdapterResult(result="failed", code=code or str(reply.status),
                                       message=f"Loomy 接口失败：{message}"), code
        data = payload.get("data")
        return (data if isinstance(data, dict) else {}), None, code

    @staticmethod
    def _empty_summary(data) -> bool:
        return not data or ("permanent" not in data and "daily" not in data and "dailyCheckIn" not in data)

    def _summary(self):
        """读积分汇总；第一次是空的（新账号）时调一次 first-login 初始化再读。返回 (info | None, 错误结果 | None)。"""
        data, error, _code = self._call(SUMMARY_PATH)
        if error:
            return None, error
        if self._empty_summary(data):
            self._call(FIRST_LOGIN_PATH, "POST", {})       # 幂等，失败不挡第二次读取
            data, error, _code = self._call(SUMMARY_PATH)
            if error:
                return None, error
        return points_of(data), None

    def _probe(self) -> AdapterResult:
        info, error = self._summary()
        if error:
            return error
        points = int(round(info["remaining"]))
        return AdapterResult(result="ok", points_after=points,
                             message=f"登录态正常，积分 {info['remaining']:g}",
                             detail={"points": points, "points_exact": info["remaining"]})

    def _balance(self) -> AdapterResult:
        info, error = self._summary()
        if error:
            return error
        points = int(round(info["remaining"]))
        detail = {"points": points, "points_exact": info["remaining"], "total_points": info["total"],
                  "used_points": info["daily_used"], "packages": info["packages"], "checkin": info["checkin"],
                  "expiries": _expiry_groups(info["packages"])}
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             message=f"余额查询成功：积分 {info['remaining']:g}", detail=detail)

    def _submit(self, business_date: str):
        return self._call(CHECKIN_PATH, "POST", {"businessDate": business_date})

    def _checkin(self) -> AdapterResult:
        info, error = self._summary()
        if error:
            return error
        ci = info["checkin"]
        status = ci.get("status") or ""
        if status == "claimed":
            return self._with_balance(AdapterResult(result="already", message="今日已签到"))
        if status != "available":
            return AdapterResult(result="inactive",
                                 message="今日签到活动未开启" if status == "inactive" else
                                         f"当前签到状态不可领取（{status or '未返回每日签到状态'}）")
        if self.dry_run:
            return AdapterResult(result="dry_run", message="dry_run：今日未签到，未发起领取")
        business_date = ci.get("business_date") or ""
        if not _valid_day(business_date):
            business_date = config.today().isoformat()
        data, error, code = self._submit(business_date)
        if error and code == "DAILY_CHECK_IN_DATE_CHANGED":
            fresh, fresh_error = self._summary()
            if fresh_error:
                return fresh_error
            fresh_ci = fresh["checkin"]
            if fresh_ci.get("status") == "claimed":
                return self._with_balance(AdapterResult(result="already", message="今日已签到"))
            if fresh_ci.get("status") != "available" or not _valid_day(fresh_ci.get("business_date") or ""):
                return AdapterResult(result="failed", code=code, message="签到日期已变化，刷新后状态仍不可领")
            data, error, code = self._submit(fresh_ci["business_date"])
        if error:
            if code == "FREE_REWARD_VERIFICATION_REQUIRED":
                return AdapterResult(result="failed", code=code,
                                     message="今日签到需要安全验证，请在 Loomy 客户端内手动领取")
            if code == "FREE_REWARD_REJECTED":
                return AdapterResult(result="failed", code=code, message="今日签到被拒：当前账号暂不满足领取条件")
            return error
        after = data.get("dailyCheckIn") if isinstance(data, dict) else None
        if not isinstance(after, dict) or after.get("status") != "claimed":
            return AdapterResult(result="failed", code="unconfirmed", writes=1,
                                 message="签到结果暂未确认，请刷新积分")
        amount = after.get("amount")
        gained = _num(amount, ci.get("reward") or DEFAULT_CHECKIN_AMOUNT) if amount is not None else \
            (ci.get("reward") or DEFAULT_CHECKIN_AMOUNT)
        gained = int(round(gained))
        return self._with_balance(AdapterResult(result="ok", gained_points=gained, writes=1,
                                                message=f"签到成功 +{gained} 积分"))

    def _invites_call(self):
        """GET points 基地址的 /api/v1/invitation-codes → (payload | None, 错误结果 | None)。"""
        reply = self.send("GET", self.points_base + INVITES_PATH, {"token": self.token})
        payload = reply.dict
        code = str(payload.get("code") or "")
        if reply.status == 401 or code in _INVITE_AUTH_CODES:
            return None, AdapterResult(result="no_session", session_valid=False, code=code or "401",
                                       message="Loomy 会话已失效，请在 Loomy 客户端重新登录后更新 token")
        if not reply.ok or (code and code not in _POINTS_OK_CODES):
            message = str(payload.get("desc") or payload.get("message") or payload.get("error")
                          or reply.error(120))
            return None, AdapterResult(result="failed", code=code or str(reply.status),
                                       message=f"Loomy 邀请码查询失败：{message}")
        return payload, None

    def invites(self) -> dict:
        """F19：我的邀请码（只读展示）——GET https://loomyad.xunfei.cn/api/v1/invitation-codes（头 token）。

        响应 data.list[]（生产字段 inviteCode / usedCount / maxUses / status，客户端 bundle 字段
        code / usedCount / limit 两种都归一）；code 100002 / 020002 → 会话失效；列表为空时先
        POST first-login 初始化积分档案再查一次（新号，照参考实现）。只读展示，不做任何邀请 / 绑定写操作。
        """
        try:
            self.prepare()
        except CredentialError as e:
            return {"ok": False, "supported": True, "error": f"凭据不可用：{e}"}
        payload, error = self._invites_call()
        if error:
            return {"ok": False, "supported": True, "code": error.code, "error": error.message}
        rows = invite_rows(payload)
        if not rows:
            self._call(FIRST_LOGIN_PATH, "POST", {})
            payload, error = self._invites_call()
            if error:
                return {"ok": False, "supported": True, "code": error.code, "error": error.message}
            rows = invite_rows(payload)
        return {"ok": True, "supported": True, "invites": rows,
                "note": "邀请码只读展示；邀请与绑定请到 Loomy 客户端里自己操作"}
