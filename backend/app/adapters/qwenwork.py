"""千问办公（QwenWork）只读适配器：account-context 一次取账号资料 / 套餐 / 配额。

接口事实来源：techysy/CreditDaddy 的 src/qwenworkClient.js、src/constants.js、src/providers.js
（2026-12-20 读取；仓库当前 NOASSERTION、1.8 之前 MIT，只采用接口路径 / 请求头 / 字段名 / 判定规则这类事实，
代码为独立实现）：
  GET https://gateway.qwenwork.cn（国内）/ https://gateway.qwenwork.ai（国际）
      /api/v1/adapter/user/account-context?include=user,plan,quota,page,data_sharing
  响应 {code: "ok", data: {user: {id, name, email, is_biz}, plan: {name, …},
        quota: {total, used, remaining, exceeded}}}；也认 data 外层缺省（payload 直接就是 data）。
  个人版是积分余额制：quota.total / used 常为 null，remaining 是剩余积分（参考实现实测 899.99）；
  remaining 为 null 的团队账号按 total - used 兜底（别把 800 积分算成 0）。
鉴权：Authorization: Bearer <token>，另带官方客户端身份头 X-QwenWork-* / User-Agent qoderwork/2.1.0。
**无签到**：参考实现里 qwenwork 只有资料 / 套餐 / 配额，没有签到函数 → checkin() 如实 unsupported。
refresh_token 是单次轮换、官方客户端独占刷新，本适配器不续期：401 / 403 → no_session，请重新登录后更新 token。
2026-12-21 匿名实测：国内 gateway.qwenwork.cn 同路径带假 Bearer → HTTP 401
{"errorCode":"INVALID_TOKEN","errorMessage":"token is invalid"}；国际 gateway.qwenwork.ai 本机 TLS 握手失败（网络原因，未核对）。
"""
from __future__ import annotations

import math
import platform
import sys

from .base import UNSUPPORTED, AdapterResult
from .credentials import CredentialError, pick
from .http import HttpAdapter

BASES = {"cn": "https://gateway.qwenwork.cn", "intl": "https://gateway.qwenwork.ai"}
CONTEXT_PATH = "/api/v1/adapter/user/account-context?include=user,plan,quota,page,data_sharing"
CLIENT_VERSION = "2.1.0"
RELEASE_VERSION = "2.1.0-26111906"
BUILD = "26111906"
UA = "qoderwork/2.1.0"


def _num(value) -> float | None:
    """非负数字（两位小数）；显式 null / 空串 / 布尔 / 读不出来返回 None（别把 null 当 0）。"""
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, 2) if math.isfinite(number) and number >= 0 else None


def _platform_name() -> str:
    return sys.platform if sys.platform in ("win32", "darwin", "linux") else "linux"


def _arch() -> str:
    machine = (platform.machine() or "").lower()
    return {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(machine, machine or "x64")


def unwrap_data(body) -> dict:
    """account-context 的 data：{code: "ok", data: {...}} 或直接 {user, plan, quota}。"""
    if not isinstance(body, dict):
        return {}
    data = body.get("data")
    return data if isinstance(data, dict) else body


def quota_of(data) -> dict:
    """从 account-context 的 data.quota 算余额：remaining 优先；为 null 时 total - used 兜底。"""
    quota = data.get("quota") if isinstance(data, dict) and isinstance(data.get("quota"), dict) else {}
    remaining, total, used = _num(quota.get("remaining")), _num(quota.get("total")), _num(quota.get("used"))
    if remaining is not None:
        balance = remaining
    elif total is not None and total > 0:
        balance = max(0.0, total - (used or 0.0))
    else:
        balance = None
    return {"quota": quota, "remaining": remaining, "total": total, "used": used, "balance": balance}


class QwenWorkAdapter(HttpAdapter):
    platform_key = "qwenwork"
    platform_name = "千问办公 QwenWork"
    capabilities = ("probe", "balance")

    def prepare(self) -> None:
        super().prepare()
        self.token = pick(self.cred, "token", "accessToken", "access_token")
        if not self.token or not str(self.token).strip():
            raise CredentialError("缺少 token（千问办公 account-context 的 Bearer 令牌）")
        self.token = str(self.token).strip()
        self.edition = (pick(self.cred, "edition") or "cn").lower()
        if self.edition not in BASES:
            raise CredentialError("edition 只能是 cn（国内版）或 intl（国际版）")
        self.base = BASES[self.edition]
        self.auth_file = pick(self.cred, "authFile")

    def _headers(self) -> dict:
        return {"Accept": "application/json", "User-Agent": UA,
                "X-QwenWork-Version": CLIENT_VERSION, "X-QwenWork-Release-Version": RELEASE_VERSION,
                "X-QwenWork-Build": BUILD, "X-QwenWork-Platform": _platform_name(),
                "X-QwenWork-Arch": _arch(), "X-QwenWork-Channel": "stable",
                "Authorization": f"Bearer {self.token}"}

    def _context(self):
        return self.send("GET", self.base + CONTEXT_PATH, self._headers())

    def _sync_from_client(self) -> bool:
        """官方客户端自己续期了：从它落盘的 auth-v2.dat 重读同一账号的 token（只读文件，不刷新网络）。"""
        if not self.auth_file:
            return False
        try:
            from pathlib import Path
            from . import local
            fresh = local.read_qwenwork(Path(self.auth_file).parent, self.edition)
        except Exception:
            return False
        token = str(fresh.get("token") or "").strip()
        if not token or token == self.token:
            return False
        self.token = token
        update = {"token": token, "authFile": self.auth_file}
        for key in ("refreshToken", "expiresAt", "uid", "username", "email", "planName", "tier"):
            if fresh.get(key) not in (None, ""):
                update[key] = fresh[key]
        self.credential_update = update
        return True

    def _context_checked(self):
        reply = self._context()
        if reply.status in (401, 403) and self._sync_from_client():
            reply = self._context()
        return reply

    @staticmethod
    def _lost(reply) -> AdapterResult:
        return AdapterResult(result="no_session", session_valid=False, code=str(reply.status or 401),
                             message="千问办公登录凭据已过期或无效（token 由官方客户端续期，本版本不自动续期），"
                                     "请重新登录后更新 token")

    def _probe(self) -> AdapterResult:
        reply = self._context_checked()
        if reply.status in (401, 403):
            return self._lost(reply)
        if not reply.ok:
            return AdapterResult(result="failed", code=str(reply.status),
                                 message=f"千问办公 account-context 查询失败（HTTP {reply.status}：{reply.error()}）")
        data = unwrap_data(reply.body)
        user = data.get("user") if isinstance(data, dict) else None
        if not isinstance(user, dict):
            return AdapterResult(result="failed", code=str(reply.status),
                                 message="千问办公 account-context 响应缺 user（上游结构可能变化）")
        name = str(user.get("name") or user.get("nickname") or user.get("username") or "").strip()
        email = str(user.get("email") or "").strip()
        uid = user.get("id") or user.get("user_id")
        detail = {"username": name or email}
        if uid is not None:
            detail["uid"] = str(uid)
        return AdapterResult(result="ok", message=f"登录态正常{('（' + (name or email) + '）') if (name or email) else ''}",
                             detail=detail)

    def _balance(self) -> AdapterResult:
        reply = self._context_checked()
        if reply.status in (401, 403):
            return self._lost(reply)
        if not reply.ok:
            return AdapterResult(result="failed", code=str(reply.status),
                                 message=f"千问办公 quota 查询失败（HTTP {reply.status}：{reply.error()}）")
        data = unwrap_data(reply.body)
        if not isinstance(data.get("quota"), dict):
            return AdapterResult(result="failed", code="no_quota", message="千问办公 account-context 响应缺 quota")
        info = quota_of(data)
        balance = info["balance"]
        if balance is None:
            return AdapterResult(result="failed", code="no_balance",
                                 message="千问办公 quota 里没有任何可用的余额数字（remaining / total / used）")
        points = int(round(balance))
        plan = data.get("plan") if isinstance(data.get("plan"), dict) else {}
        plan_name = str(plan.get("name") or "").strip()
        user = data.get("user") if isinstance(data.get("user"), dict) else {}
        has_total = (info["total"] or 0) > 0
        package = {"total": info["total"] if has_total else balance, "left": balance,
                   "used": info["used"] if has_total else None,
                   "expire_at": "", "start_at": "", "package_type": plan_name, "source": "千问办公积分",
                   "product": plan_name, "unit": "积分", "status": "active" if balance > 0 else "exhausted"}
        detail = {"points": points, "points_exact": balance,
                  "total_points": info["total"] if has_total else None,
                  "used_points": info["used"] if has_total else None,
                  "exceeded": bool(info["quota"].get("exceeded")) or balance <= 0,
                  "is_subscribed": bool(user.get("is_biz")), "plan": plan_name, "packages": [package]}
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             message=f"余额查询成功：{balance:g} 积分" + (f"（{plan_name}）" if plan_name else ""),
                             detail=detail)

    def checkin(self) -> AdapterResult:
        """千问办公的积分按套餐发放，没有每日签到接口：如实说，不发写请求。"""
        return AdapterResult(result=UNSUPPORTED, code="unsupported",
                             message="千问办公（QwenWork）的积分按套餐发放，没有每日签到接口")
