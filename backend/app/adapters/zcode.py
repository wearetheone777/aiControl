"""ZCode（智谱 CLI / Z.ai）只读额度适配器：BigModel Coding Plan 窗口额度 或 z.ai 余额。

接口事实来源：techysy/CreditDaddy 的 src/zcodeClient.js（2026-12-20 读取；仓库当前 NOASSERTION、
1.8 之前 MIT，只采用接口路径 / 请求头 / 字段名 / 判定规则这类事实，代码为独立实现）：
  GET https://open.bigmodel.cn/api/monitor/usage/quota/limit    Coding Plan 窗口额度
      data.limits[]：type=TOKENS_LIMIT（提示次数）/ TIME_LIMIT（使用时长），
      usage（总量）、currentValue（已用）、remaining（可选）、nextResetTime（毫秒）
  GET https://open.bigmodel.cn/api/biz/subscription/list        当前订阅
      data[]：status=VALID / productName / endTime|expireTime / inCurrentPeriod
  GET https://zcode.z.ai/api/v1/zcode-plan/billing/balance?app_version=<ver>   z.ai / Start Plan 余额
      data.plans[]（active 套餐）+ data.balances[]（show_name / unit_type / total_units / used_units /
      remaining_units|available_units / expire_at(秒，≥1e12 视为毫秒) / period_end / period）
  · businessOk：code 缺省 / 0 / 200 且 success !== false；HTTP 200 空 body **不算**成功（参考实现踩过）。
  · 两条链路都试：BigModel 窗口额度有内容就采信；有效但零额度项 / 失败 → 继续试 z.ai 余额；
    z.ai 有效答复（含确无套餐）即采信。全部 401 → no_session；「不存在coding plan / 没有资格」且没有
    其它错误 → 当免费号（ok、0 额度、无套餐）；其它错误 → failed。
  · 窗口额度的主额度：先「使用时长（分钟）」再「提示次数」，unit 标在 detail 里（不是积分单位）。
  · z.ai 余额：过期的 one_time 包丢弃（服务端不清理）；周期包的 expire_at / period_end 是重置点不过滤；
    balances 为空时从 active 套餐的 entitlements（unit_type=token、grant_units>0）派生，effective_at 在
    未来的标「待生效」（remaining=0）。
  · 有活动领取接口（billing/preview + claim，需 X-Aliyun-Captcha-Verify-Param 人机验证）——不接。
没有每日签到（参考实现：ZCode 不提供 checkin）→ checkin() 如实 unsupported。
鉴权用凭据里的 token（ZCode 的 coding-plan API key 或 zcodejwttoken），可选 device_mid 进 X-Device-Mid。
"""
from __future__ import annotations

import math
import platform
import re
import sys
import time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from .. import config
from .base import UNSUPPORTED, AdapterResult
from .credentials import CredentialError, pick
from .http import HttpAdapter, NetworkError

BIGMODEL_LIMIT = "https://open.bigmodel.cn/api/monitor/usage/quota/limit"
BIGMODEL_SUBS = "https://open.bigmodel.cn/api/biz/subscription/list"
ZAI_BALANCE = "https://zcode.z.ai/api/v1/zcode-plan/billing/balance"
APP_VERSION = "3.14.3"
_NO_PLAN = re.compile(r"no.*coding.*plan", re.I)


def _num(value) -> float | None:
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _epoch_ms(value) -> float | None:
    """秒 / 毫秒时间戳 → 毫秒（参考实现：< 1e12 当秒乘 1000，否则当毫秒）。"""
    number = _num(value)
    if number is None or number <= 0:
        return None
    return number * 1000 if number < 1e12 else number


def _date_of(value) -> str:
    """时间戳（秒 / 毫秒）或 ISO 字符串 → 配置时区的 YYYY-MM-DD；认不出返回空串。"""
    if isinstance(value, str):
        text = value.strip()
        if len(text) >= 10:
            try:
                datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                return ""
            return text[:10]
        value = text
    ms = _epoch_ms(value)
    if ms is None:
        return ""
    try:
        return datetime.fromtimestamp(ms / 1000, ZoneInfo(config.TIMEZONE)).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return ""


def _platform_tag() -> str:
    machine = (platform.machine() or "").lower()
    arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(machine, machine or "x64")
    plat = sys.platform if sys.platform in ("win32", "darwin", "linux") else "linux"
    return f"{plat}-{arch}"


def _os_category() -> str:
    return "windows" if sys.platform == "win32" else "macos" if sys.platform == "darwin" else "linux"


def body_ok(body, status: int = 200) -> bool:
    """业务成功：2xx 且（code 缺省 / 零值 / 平台特有 200）且 success 不为假；空 body 不算成功。"""
    if not isinstance(body, dict) or not body or not (200 <= status < 300):
        return False
    code = body.get("code")
    if code is None:
        code_ok = True
    elif isinstance(code, bool):
        code_ok = False
    elif isinstance(code, (int, float)):
        code_ok = code == 0
    else:
        code_ok = str(code).strip() in ("0", "00", "200")
    if not code_ok:
        return False
    success = body.get("success")
    if success is False:
        return False
    if isinstance(success, str) and success.strip().lower() in ("false", "0", "no"):
        return False
    return True


def business_ok(reply) -> bool:
    return body_ok(reply.dict, reply.status)


def business_message(reply) -> str:
    body = reply.dict if isinstance(reply.dict, dict) else {}
    return str(body.get("msg") or body.get("message") or "").strip() or f"HTTP {reply.status}"


def is_no_plan(message: str) -> bool:
    text = str(message or "")
    return "不存在coding plan" in text or "没有资格" in text or bool(_NO_PLAN.search(text))


def normalize_quota_limit(body, sub_body=None) -> dict:
    """BigModel quota/limit（+ subscription/list）→ 统一结构。"""
    data = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else {}
    raw = data.get("limits") if isinstance(data.get("limits"), list) else []
    parts = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("type") or "")
        unit = "次" if kind == "TOKENS_LIMIT" else ("分钟" if kind == "TIME_LIMIT" else "")
        name = "提示次数" if kind == "TOKENS_LIMIT" else ("使用时长" if kind == "TIME_LIMIT" else (kind or "额度"))
        total = _num(item.get("usage"))
        used = _num(item.get("currentValue"))
        remaining = _num(item.get("remaining"))
        if remaining is None:
            remaining = max(0.0, (total or 0.0) - (used or 0.0))
        parts.append({"name": name, "unit": unit, "total": total if total is not None else 0.0,
                      "used": used if used is not None else 0.0, "remaining": remaining,
                      "expires_at": _date_of(item.get("nextResetTime"))})
    sub = None
    if isinstance(sub_body, dict) and body_ok(sub_body):
        rows = sub_body.get("data") if isinstance(sub_body.get("data"), list) else []
        rows = [row for row in rows if isinstance(row, dict)]
        sub = next((row for row in rows if row.get("status") == "VALID" and row.get("inCurrentPeriod") is not False),
                   rows[0] if rows else None)
    main = next((p for p in parts if p["unit"] == "分钟" and p["total"] > 0), None) \
        or next((p for p in parts if p["total"] > 0), None)
    return {"total": (main or {}).get("total", 0.0), "used": (main or {}).get("used", 0.0),
            "remaining": (main or {}).get("remaining", 0.0), "unit": (main or {}).get("unit", ""),
            "plan": str((sub or {}).get("productName") or data.get("level") or ""),
            "plan_expires_at": _date_of((sub or {}).get("endTime") or (sub or {}).get("expireTime")),
            "parts": parts}


def normalize_balance(body, now: float | None = None) -> dict:
    """z.ai billing/balance → 统一结构（过期 one_time 包过滤；balances 空时从 active 套餐派生）。"""
    now = time.time() if now is None else now
    data = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else {}
    plans = [p for p in (data.get("plans") if isinstance(data.get("plans"), list) else [])
             if isinstance(p, dict) and str(p.get("status") or "").lower() == "active"]
    packages = []
    for item in data.get("balances") if isinstance(data.get("balances"), list) else []:
        if not isinstance(item, dict):
            continue
        expire_ms = _epoch_ms(item.get("expire_at"))
        period = str(item.get("period") or "one_time").lower()
        if expire_ms is not None and expire_ms / 1000 <= now and period == "one_time":
            continue
        total, used = _num(item.get("total_units")), _num(item.get("used_units"))
        remaining = _num(item.get("remaining_units"))
        if remaining is None:
            remaining = _num(item.get("available_units"))
        if remaining is None:
            remaining = max(0.0, (total or 0.0) - (used or 0.0))
        shown = _epoch_ms(item.get("expire_at")) or _epoch_ms(item.get("period_end"))
        unit = "Token" if item.get("unit_type") == "token" else str(item.get("unit_type") or "")
        packages.append({"name": str(item.get("show_name") or item.get("name") or item.get("entitlement_id")
                                    or item.get("plan_id") or "额度"),
                         "unit": unit, "total": total or 0.0, "used": used or 0.0, "remaining": remaining,
                         "expires_at": _date_of(shown) if shown else "", "recurring": period != "one_time",
                         "pending": False})
    if not packages:
        for plan in plans:
            entitlements = plan.get("entitlements") if isinstance(plan.get("entitlements"), list) else []
            ends_ms = _epoch_ms(plan.get("ends_at"))
            for ent in entitlements:
                if not isinstance(ent, dict):
                    continue
                grant = _num(ent.get("grant_units"))
                if ent.get("unit_type") != "token" or grant is None or grant <= 0:
                    continue
                period = str(ent.get("period") or "one_time").lower()
                if ends_ms is not None and ends_ms / 1000 <= now and period == "one_time":
                    continue
                starts_ms = _epoch_ms(ent.get("effective_at")) or _epoch_ms(plan.get("starts_at"))
                pending = bool(starts_ms and starts_ms / 1000 > now)
                packages.append({"name": str(ent.get("show_name") or ent.get("entitlement_id") or "活动额度"),
                                 "unit": "Token", "total": grant, "used": 0.0,
                                 "remaining": 0.0 if pending else grant,
                                 "expires_at": _date_of(ends_ms) if ends_ms else "",
                                 "recurring": period != "one_time", "pending": pending})
    total = sum(p["total"] for p in packages)
    used = sum(p["used"] for p in packages)
    remaining = sum(p["remaining"] for p in packages)
    plan = plans[0] if plans else {}
    return {"total": round(total, 2), "used": round(used, 2), "remaining": round(remaining, 2),
            "unit": (packages[0]["unit"] if packages else "Token"),
            "plan": str(plan.get("name") or plan.get("plan_id") or ""),
            "plan_expires_at": _date_of(plan.get("ends_at")) if plan else "", "parts": packages}


class ZCodeAdapter(HttpAdapter):
    platform_key = "zcode"
    platform_name = "ZCode 智谱 CLI"
    capabilities = ("probe", "balance")

    def prepare(self) -> None:
        super().prepare()
        self.token = pick(self.cred, "token", "accessToken", "access_token", "apiKey")
        if not self.token or not str(self.token).strip():
            raise CredentialError("缺少 token（ZCode 的 coding-plan API key 或 zcodejwttoken）")
        self.token = str(self.token).strip()
        self.device_mid = str(pick(self.cred, "device_mid", "deviceMid", "deviceId") or "").strip()

    def _bigmodel_headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}", "User-Agent": f"ZCode/{APP_VERSION}",
                "x-request-id": str(uuid.uuid4())}

    def _zai_headers(self) -> dict:
        headers = {"User-Agent": f"ZCode/{APP_VERSION}", "HTTP-Referer": "https://zcode.z.ai",
                   "X-Title": "Z Code@electron", "X-ZCode-App-Version": APP_VERSION,
                   "X-Platform": _platform_tag(), "X-Release-Channel": "stable",
                   "X-Client-Language": "zh-CN", "X-Client-Timezone": "Asia/Shanghai",
                   "X-Os-Category": _os_category(), "Authorization": f"Bearer {self.token}",
                   "x-request-id": str(uuid.uuid4())}
        if self.device_mid:
            headers["X-Device-Mid"] = self.device_mid
        return headers

    @staticmethod
    def _from_windows(norm: dict) -> AdapterResult:
        points = int(round(norm["remaining"]))
        packages = [{"total": p["total"], "left": p["remaining"], "used": p["used"], "expire_at": p["expires_at"],
                     "start_at": "", "package_type": p["name"], "source": "ZCode 窗口额度", "product": "",
                     "unit": p["unit"], "status": "active" if p["remaining"] > 0 else "exhausted"}
                    for p in norm["parts"]]
        detail = {"points": points, "points_exact": norm["remaining"], "total_points": norm["total"],
                  "used_points": norm["used"], "unit": norm["unit"], "plan": norm["plan"],
                  "is_subscribed": bool(norm["plan"]), "packages": packages, "source": "bigmodel"}
        if norm["plan_expires_at"]:
            detail["plan_expire_at"] = norm["plan_expires_at"]
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             message=f"余额查询成功：{norm['remaining']:g} {norm['unit'] or ''}".strip()
                                     + (f"（{norm['plan']}）" if norm["plan"] else ""), detail=detail)

    @staticmethod
    def _from_billing(norm: dict) -> AdapterResult:
        points = int(round(norm["remaining"]))
        packages = [{"total": p["total"], "left": p["remaining"], "used": p["used"], "expire_at": p["expires_at"],
                     "start_at": "", "package_type": p["name"], "source": "ZCode 余额", "product": "",
                     "unit": p["unit"], "status": "active" if p["remaining"] > 0 else "exhausted"}
                    for p in norm["parts"]]
        detail = {"points": points, "points_exact": norm["remaining"], "total_points": norm["total"],
                  "used_points": norm["used"], "unit": norm["unit"], "plan": norm["plan"],
                  "is_subscribed": bool(norm["plan"]), "packages": packages, "source": "zcode.z.ai"}
        if norm["plan_expires_at"]:
            detail["plan_expire_at"] = norm["plan_expires_at"]
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             message=f"余额查询成功：{norm['remaining']:g} {norm['unit'] or ''}".strip()
                                     + (f"（{norm['plan']}）" if norm["plan"] else ""), detail=detail)

    @staticmethod
    def _empty_result(message: str) -> AdapterResult:
        return AdapterResult(result="ok", points_before=0, points_after=0, message=message,
                             detail={"points": 0, "points_exact": 0.0, "total_points": 0.0, "used_points": 0.0,
                                     "unit": "", "plan": "", "is_subscribed": False, "packages": [], "source": ""})

    def _balance(self) -> AdapterResult:
        auth_failed = False
        saw_no_plan = False
        last_error = ""
        reply = self.send("GET", BIGMODEL_LIMIT, self._bigmodel_headers())
        if business_ok(reply):
            sub_body = None
            try:
                sub_reply = self.send("GET", BIGMODEL_SUBS, self._bigmodel_headers())
                sub_body = sub_reply.dict if isinstance(sub_reply.dict, dict) and sub_reply.dict else None
            except NetworkError:
                sub_body = None
            norm = normalize_quota_limit(reply.dict, sub_body)
            if norm["parts"]:
                return self._from_windows(norm)
        else:
            message = business_message(reply)
            if reply.status == 401 or str(reply.dict.get("code")) == "401":
                auth_failed = True
            elif is_no_plan(message):
                saw_no_plan = True
            else:
                last_error = message
        reply = self.send("GET", f"{ZAI_BALANCE}?app_version={APP_VERSION}", self._zai_headers())
        if business_ok(reply):
            norm = normalize_balance(reply.dict)
            if norm["parts"]:
                return self._from_billing(norm)
            return self._empty_result("没有查到有效的额度套餐（可能是免费账号）")
        if reply.status == 401 or str(reply.dict.get("code")) == "401":
            auth_failed = True
        else:
            last_error = business_message(reply) or last_error
        if auth_failed:
            return AdapterResult(result="no_session", session_valid=False, code="401",
                                 message="ZCode 登录凭据已过期或无效（BigModel / z.ai 都未通过鉴权），"
                                         "请在 ZCode 客户端重新登录后更新 token")
        if last_error:
            return AdapterResult(result="failed", code="", message=f"ZCode 额度查询失败：{last_error}")
        if saw_no_plan:
            return self._empty_result("没有 Coding Plan，也没有查到 z.ai 余额（可能是免费账号）")
        return self._empty_result("没有查到有效的额度套餐")

    def _probe(self) -> AdapterResult:
        res = self._balance()
        if res.result == "ok":
            return AdapterResult(result="ok", points_after=res.points_after,
                                 message="登录态正常；" + res.message, detail=res.detail)
        return res

    def checkin(self) -> AdapterResult:
        """ZCode 没有每日签到；活动领取（preview + claim，需人机验证）不在本适配器里做。"""
        return AdapterResult(result=UNSUPPORTED, code="unsupported",
                             message="ZCode 没有每日签到；活动领取需要人机验证，未接入")
