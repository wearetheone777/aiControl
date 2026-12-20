"""mirasim 只读适配器：用户资料 + 个人额度（按笔到期）。

接口事实来源：techysy/CreditDaddy 的 src/mirasimClient.js（2026-12-20 读取；仓库当前 NOASSERTION、
1.8 之前 MIT，只采用接口路径 / 字段名 / 单位 / 判定规则这类事实，代码为独立实现）：
  GET https://auth.mirasim.ai/auth/me                        用户资料 {name, email, plan, plan_exp, id}
  GET https://relay.mirasim.ai/v1/credits/activity?limit=50  个人额度 activity.balance：
      remaining（单位「分」，÷100 是额度）、
      lots[{kind, credits, remaining, grantedAt(ms), expiresAt(ms), reward.campaign}]
  · 额度单位是「分」：接口值 ÷100 保留两位（参考实现 Math.round(v) / 100）。
  · 余额 = balance.remaining（服务端可能记成负数，显示口径钳到 0）；总额 / 已用按「还没用完的笔」口径
    （剩余 > 0 的笔的 credits 之和；没有这样的笔时用全部笔的 credits 之和）。
  · 按笔到期：lots.expiresAt 毫秒时间戳 → 配置时区的 YYYY-MM-DD，先用最早到期的；
    kind 名称：carry 原有余额 / token_pack Token 包 / code 兑换码 / ops 额度调整 / payout 展示项提回；
    reward.campaign=invite → 邀请奖励。
  · relay.mirasim.ai 对大陆直连限区域（429），参考实现要走出站代理 —— 这里原样走账号自己的出站代理。
没有签到接口（参考实现 mirasim 没有签到动作）→ checkin() 如实 unsupported。
refresh_token 是单次轮换、参考实现会抢刷；本适配器不自动续期：401 → no_session，请重新登录后更新 token。
2026-12-21 匿名实测：本机到 auth.mirasim.ai / relay.mirasim.ai 都 TLS 握手失败（curl 也超时）——端点存在性未核对。
"""
from __future__ import annotations

import math
from datetime import datetime
from zoneinfo import ZoneInfo

from .. import config
from .base import UNSUPPORTED, AdapterResult
from .credentials import CredentialError, pick
from .http import HttpAdapter

AUTH_ME = "https://auth.mirasim.ai/auth/me"
ACTIVITY = "https://relay.mirasim.ai/v1/credits/activity?limit=50"
KIND_LABELS = {"carry": "原有余额", "token_pack": "Token 包", "code": "兑换码",
               "ops": "额度调整", "payout": "展示项提回"}


def _to_credits(value) -> float | None:
    """接口单位「分」→ 额度：先四舍五入到整数分再 ÷100（两位小数）；读不出来返回 None。"""
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return round(round(number) / 100, 2)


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


def lot_label(lot: dict) -> str:
    reward = lot.get("reward") if isinstance(lot.get("reward"), dict) else {}
    if reward.get("campaign") == "invite":
        return "邀请奖励"
    return KIND_LABELS.get(str(lot.get("kind") or ""), "额度")


def quota_of(activity) -> dict:
    """activity → {remaining, total, used, lots(统一积分包行), expiries(按到期日合并、取整)}。"""
    balance = activity.get("balance") if isinstance(activity, dict) and isinstance(activity.get("balance"), dict) else {}
    raw_lots = balance.get("lots") if isinstance(balance.get("lots"), list) else []
    lots: list[dict] = []
    for lot in raw_lots:
        if not isinstance(lot, dict):
            continue
        total, left = _to_credits(lot.get("credits")), _to_credits(lot.get("remaining"))
        if total is None and left is None:
            continue
        total = total or 0.0
        left = max(0.0, left if left is not None else 0.0)
        lots.append({"total": total, "left": left, "used": max(0.0, round(total - left, 2)),
                     "expire_at": _ms_date(lot.get("expiresAt")), "start_at": _ms_date(lot.get("grantedAt")),
                     "package_type": lot_label(lot), "source": "mirasim 额度",
                     "product": str(lot.get("kind") or ""), "unit": "额度",
                     "status": "active" if left > 0 else "exhausted"})
    lots.sort(key=lambda p: (p["expire_at"] or "9999", p["start_at"] or "9999"))
    alive = [p for p in lots if p["left"] > 0]
    alive_total = round(sum(p["total"] for p in alive), 2)
    lots_total = round(sum(p["total"] for p in lots), 2)
    total = alive_total if alive_total > 0 else lots_total
    remaining = _to_credits(balance.get("remaining"))
    if remaining is None and lots:
        remaining = round(sum(p["left"] for p in lots), 2)
    if remaining is not None:
        remaining = max(0.0, remaining)
    expiries: dict[str, float] = {}
    for p in alive:
        if p["expire_at"]:
            expiries[p["expire_at"]] = round(expiries.get(p["expire_at"], 0.0) + p["left"], 2)
    return {"remaining": remaining, "total": total,
            "used": None if remaining is None else max(0.0, round(total - remaining, 2)),
            "lots": lots,
            "expiries": [{"expire_at": day, "points": int(round(points))}
                         for day, points in sorted(expiries.items()) if points > 0]}


class MirasimAdapter(HttpAdapter):
    platform_key = "mirasim"
    platform_name = "mirasim"
    capabilities = ("probe", "balance")

    def prepare(self) -> None:
        super().prepare()
        self.token = pick(self.cred, "token", "accessToken", "access_token")
        if not self.token or not str(self.token).strip():
            raise CredentialError("缺少 token（mirasim 登录凭据）")
        self.token = str(self.token).strip()

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}

    @staticmethod
    def _lost() -> AdapterResult:
        return AdapterResult(result="no_session", session_valid=False, code="401",
                             message="mirasim 登录凭据已过期（本版本不自动续期），"
                                     "请在 mirasim 客户端重新登录后更新 token")

    def _probe(self) -> AdapterResult:
        reply = self.send("GET", AUTH_ME, self._headers())
        if reply.status == 401:
            return self._lost()
        if not reply.ok:
            return AdapterResult(result="failed", code=str(reply.status),
                                 message=f"mirasim 用户信息查询失败（HTTP {reply.status}：{reply.error()}）")
        data = reply.dict
        if not data:
            return AdapterResult(result="failed", code=str(reply.status), message="mirasim 用户信息响应为空")
        name = str(data.get("name") or data.get("email") or "").strip()
        detail = {"username": name}
        if data.get("id") is not None:
            detail["uid"] = str(data.get("id"))
        if data.get("plan"):
            detail["plan"] = str(data.get("plan"))
        return AdapterResult(result="ok", message=f"登录态正常{('（' + name + '）') if name else ''}", detail=detail)

    def _balance(self) -> AdapterResult:
        reply = self.send("GET", ACTIVITY, self._headers())
        if reply.status == 401:
            return self._lost()
        if reply.status == 429:
            return AdapterResult(result="cooldown", code="429", retry_after=300,
                                 message="mirasim 额度接口限流（HTTP 429）：relay.mirasim.ai 对大陆直连限区域，"
                                         "给这个账号绑定出站代理后再试")
        if not reply.ok:
            return AdapterResult(result="failed", code=str(reply.status),
                                 message=f"mirasim 额度查询失败（HTTP {reply.status}：{reply.error()}）")
        info = quota_of(reply.dict)
        if info["remaining"] is None:
            return AdapterResult(result="failed", code="no_balance",
                                 message="mirasim 额度响应里没有 balance.remaining（上游结构可能变化）")
        points = int(round(info["remaining"]))
        detail = {"points": points, "points_exact": info["remaining"], "total_points": info["total"],
                  "used_points": info["used"], "packages": info["lots"], "expiries": info["expiries"]}
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             message=f"余额查询成功：{info['remaining']:g} 额度", detail=detail)

    def checkin(self) -> AdapterResult:
        """mirasim 没有每日签到接口（只读额度）：如实说，不发写请求。"""
        return AdapterResult(result=UNSUPPORTED, code="unsupported",
                             message="mirasim 没有每日签到接口（只读额度）")
