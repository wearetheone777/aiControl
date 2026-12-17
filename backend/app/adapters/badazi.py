"""百度搭子（DuMate / 千帆桌面端）每日登录积分适配器。

链路来自 baidang201/agent-checkin-automation（MIT）与 Minatoxiaohu/agent-auto-signin（许可证未核实，
见仓库根目录的 THIRD-PARTY-NOTICES.md）：
GET 查询签到状态 → 未发才 POST 领取 → 领取没回成功时回查一次（服务端对已领取是幂等的）。
凭据 JSON 二选一：
  {"cookie": "...", "csrf": "..."}         手填：console.bce.baidu.com 的 Cookie 与 csrftoken
  {"local": true, "auth_dir": "可选"}      运行时读取本机桌面端的加密 Cookie 罐（%APPDATA%\\qianfan-desktop-app），
                                            默认目录可被 auth_dir 覆盖。只读，不改客户端文件；Cookie 在客户端刷新后自动跟上。
csrftoken 取自名为 bce-user-info 的 Cookie 值（去掉引号）。
"""
from __future__ import annotations

from .base import AdapterResult
from .credentials import CredentialError, pick
from .http import HttpAdapter, NetworkError
from .local import LocalImportError, cookie_header, read_dumate_cookies

API_BASE = "https://console.bce.baidu.com"
INFO_PATH = "/api/dumate/points/loginBonusInfo"
CLAIM_PATH = "/api/dumate/points/loginBonus"
BALANCE_PATH = "/api/dumate/points/quota_overview?clientType=desktop&timezone=Asia%2FShanghai"
DAILY_POINTS = 500              # 参考实现 README 标注的每日额度；领取接口偶尔只回 true 不带数额时用它
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36")
REFERER = "https://console.bce.baidu.com/dumate/enterprise/console"
_RELOGIN_WORDS = ("过期", "重新登录")


def _int(value) -> int:
    """服务端的 result 有时直接回布尔 true，不能当成 1 积分。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(round(value))


def _num(value) -> float | None:
    """接口里的积分数可能是数字字符串；缺失 / 非数值返回 None（不能回填 0，那会被当成余额耗尽）。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _day(value) -> str:
    """秒级时间戳 → YYYY-MM-DD；解析不了返回空串。"""
    number = _num(value)
    if number is None or number <= 0:
        return ""
    try:
        from datetime import datetime
        return datetime.fromtimestamp(number).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return ""


def _packages(result: dict) -> list[dict]:
    """积分包里还有剩余的条目（订阅 + 增量）。只用于展示明细，不参与余额口径。"""
    out = []
    items = list(result.get("incremental") or []) + list(result.get("subscription") or [])
    for item in items:
        if not isinstance(item, dict):
            continue
        total, used = _num(item.get("totalPoints")), _num(item.get("usedPoints"))
        if total is None or used is None:
            continue
        left = max(0.0, total - used)
        if left <= 0:
            continue
        out.append({"total": round(total, 2), "used": round(used, 2), "left": round(left, 2),
                    "expire_at": _day(item.get("pointsExpireDate") or item.get("expireDate")),
                    "package_type": str(item.get("packageType") or ""),
                    "product": str(item.get("product") or ""), "status": str(item.get("status") or "")})
    out.sort(key=lambda p: (p["expire_at"] or "9999-12-31", -p["left"]))
    return out


def resolve_cookie(cred: dict) -> tuple[str, str]:
    """从账号凭据里取出 (Cookie 头, csrftoken)。签到适配器与网关上游共用这一份解析。

    支持三种形状：本机桌面端（local，运行时读加密 Cookie 罐）、浏览器登录 / 手填的
    {"cookie", "csrf"}、以及 Electron Cookie 数组 {"cookies": [...]}。
    """
    if cred.get("local"):
        return read_dumate_cookies(pick(cred, "auth_dir") or None)
    if isinstance(cred.get("cookies"), list):
        # 手填时也接受 Electron Cookie 数组（和客户端解密出来的形状一致）
        return cookie_header(cred["cookies"])
    return pick(cred, "cookie"), pick(cred, "csrf")


class DumateAdapter(HttpAdapter):
    platform_key = "badazi"
    platform_name = "百度搭子"
    capabilities = ("probe", "checkin", "balance")

    def prepare(self) -> None:
        super().prepare()
        try:
            self.cookie, self.csrf = resolve_cookie(self.cred)
        except LocalImportError as e:
            raise CredentialError(str(e)) from None
        if not self.cookie:
            raise CredentialError("缺少 cookie，或本机没有可用的登录态")

    def _headers(self) -> dict:
        headers = {
            "Cookie": self.cookie, "User-Agent": BROWSER_UA, "Referer": REFERER,
            "Accept": "application/json", "X-Requested-With": "XMLHttpRequest",
            "Origin": API_BASE, "Content-Type": "application/json",
        }
        if self.csrf:
            headers["csrftoken"] = self.csrf
        return headers

    def _info(self):
        return self.send("GET", API_BASE + INFO_PATH, self._headers())

    @staticmethod
    def _session_invalid(reply) -> bool:
        return reply.status in (401, 403) or reply.dict.get("code") == "Unauthorized"

    @staticmethod
    def _result_of(reply) -> dict:
        value = reply.dict.get("result")
        return value if isinstance(value, dict) else {}

    @staticmethod
    def _succeeded(reply) -> bool:
        return reply.ok and (reply.dict.get("success") is True or reply.dict.get("code") == 0)

    @staticmethod
    def _relogin_hint(reply) -> str:
        """message 可能是字符串，也可能是 {global: "..."}；提示过期 / 重新登录时带一句怎么办。"""
        message = reply.dict.get("message")
        if isinstance(message, dict):
            message = message.get("global")
        message = message.strip() if isinstance(message, str) else ""
        if any(word in message for word in _RELOGIN_WORDS):
            return f"{message}（打开百度搭子桌面端重新登录一次即可恢复）"
        return message or reply.error(120)

    def _probe(self) -> AdapterResult:
        reply = self._info()
        if self._session_invalid(reply):
            return AdapterResult(result="no_session", session_valid=False, code=str(reply.status),
                                 message="登录态已失效，请重新登录百度搭子桌面端")
        if not self._succeeded(reply):
            return AdapterResult(result="failed", code=str(reply.status),
                                 message=f"状态接口异常（HTTP {reply.status}：{self._relogin_hint(reply)}）")
        result = self._result_of(reply)
        issued = bool(result.get("hasIssued"))
        return AdapterResult(result="ok", message=f"登录态正常，今日{'已' if issued else '未'}签到",
                             detail={"today_checked_in": issued, "login_bonus_total": _int(result.get("totalPoints")),
                                     "sign_in_days": len(result.get("signInDays") or [])})

    def _checkin(self) -> AdapterResult:
        reply = self._info()
        if self._session_invalid(reply):
            return AdapterResult(result="no_session", session_valid=False, code=str(reply.status),
                                 message="登录态已失效，请重新登录百度搭子桌面端")
        if not self._succeeded(reply):
            return AdapterResult(result="failed", code=str(reply.status),
                                 message=f"状态接口异常（HTTP {reply.status}：{self._relogin_hint(reply)}）")
        if self._result_of(reply).get("hasIssued"):
            return self._with_balance(AdapterResult(result="already", message="今日已签到"))

        if self.dry_run:
            return AdapterResult(result="dry_run", message="dry_run：今日未签到，未发起领取")

        claim = self.send("POST", API_BASE + CLAIM_PATH, self._headers())
        if claim.status in (401, 403):
            return AdapterResult(result="no_session", session_valid=False, code=str(claim.status),
                                 message="登录态已失效，请重新登录百度搭子桌面端")
        if self._succeeded(claim):
            got = _int(claim.dict.get("result"))
            detail = {"gained_source": "server"} if got else {"gained_source": "documented_daily_points"}
            return self._with_balance(AdapterResult(result="ok", gained_points=got or DAILY_POINTS,
                                                    message=f"签到成功 +{got or DAILY_POINTS} 积分", detail=detail))

        # 领取没回成功：同一天重复领取是幂等的，回查一次，已发就按已签到处理
        again = self._info()
        if self._succeeded(again) and self._result_of(again).get("hasIssued"):
            return self._with_balance(AdapterResult(result="already", code=str(claim.status), message="今日已签到"))
        if any(word in self._relogin_hint(claim) for word in _RELOGIN_WORDS):
            return AdapterResult(result="no_session", session_valid=False, code=str(claim.status),
                                 message=f"领取失败：{self._relogin_hint(claim)}")
        return AdapterResult(result="failed", code=str(claim.status),
                             message=f"领取失败（HTTP {claim.status}）：{self._relogin_hint(claim)}")

    def _balance(self) -> AdapterResult:
        """真实可用积分：quota_overview 的 totalPoints - usedPoints（只算搭子自己的积分包）。

        参考实现 dumate2api（MIT）的 src/dumate-web.js：顶层 totalPoints 会混入别的百度产品的包，
        usedPoints 是已用量；可用量必须按 total - used 算，缺失任一字段都不能回填 0（那会被读成余额耗尽）。
        incremental / subscription 里还有剩余（left > 0）的包放进 detail 的 packages，供面板/接口查看明细。
        """
        reply = self.send("GET", API_BASE + BALANCE_PATH, self._headers())
        if self._session_invalid(reply):
            return AdapterResult(result="no_session", session_valid=False, code=str(reply.status),
                                 message="登录态已失效，请重新登录百度搭子桌面端")
        if not self._succeeded(reply):
            return AdapterResult(result="failed", code=str(reply.status),
                                 message=f"积分接口异常（HTTP {reply.status}：{self._relogin_hint(reply)}）")
        result = self._result_of(reply)
        total, used = _num(result.get("totalPoints")), _num(result.get("usedPoints"))
        if total is None or used is None:
            return AdapterResult(result="no_entry", message="积分接口没有返回总量或已用量，按本地流水记账")
        left = max(0.0, total - used)
        points = int(left)                     # 向下取整：余额是小数时分位不虚报
        packages = _packages(result)
        detail = {"points": points, "points_exact": round(left, 2), "total_points": round(total, 2),
                  "used_points": round(used, 2), "is_subscribed": bool(result.get("isSubscribed")),
                  "packages": packages[:20], "package_count": len(packages)}
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             message=f"余额查询成功：可用 {points} 积分"
                                     + (f"（{len(packages)} 个未用完的积分包）" if packages else ""),
                             detail=detail)

    def _with_balance(self, result: AdapterResult) -> AdapterResult:
        """签到成功后补真实余额与小数的精确值 / 积分包明细；余额取不到不影响签到结论。"""
        try:
            balance = self._balance()
        except NetworkError:
            return result
        if balance.result == "ok":
            result.points_after = balance.points_after
            for key in ("points", "points_exact", "total_points", "used_points", "is_subscribed",
                        "packages", "package_count"):
                if key in balance.detail:
                    result.detail[key] = balance.detail[key]
        return result
