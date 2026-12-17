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
from .http import HttpAdapter
from .local import LocalImportError, cookie_header, read_dumate_cookies

API_BASE = "https://console.bce.baidu.com"
INFO_PATH = "/api/dumate/points/loginBonusInfo"
CLAIM_PATH = "/api/dumate/points/loginBonus"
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
            return AdapterResult(result="already", message="今日已签到")

        if self.dry_run:
            return AdapterResult(result="dry_run", message="dry_run：今日未签到，未发起领取")

        claim = self.send("POST", API_BASE + CLAIM_PATH, self._headers())
        if claim.status in (401, 403):
            return AdapterResult(result="no_session", session_valid=False, code=str(claim.status),
                                 message="登录态已失效，请重新登录百度搭子桌面端")
        if self._succeeded(claim):
            got = _int(claim.dict.get("result"))
            detail = {"gained_source": "server"} if got else {"gained_source": "documented_daily_points"}
            return AdapterResult(result="ok", gained_points=got or DAILY_POINTS,
                                 message=f"签到成功 +{got or DAILY_POINTS} 积分", detail=detail)

        # 领取没回成功：同一天重复领取是幂等的，回查一次，已发就按已签到处理
        again = self._info()
        if self._succeeded(again) and self._result_of(again).get("hasIssued"):
            return AdapterResult(result="already", code=str(claim.status), message="今日已签到")
        if any(word in self._relogin_hint(claim) for word in _RELOGIN_WORDS):
            return AdapterResult(result="no_session", session_valid=False, code=str(claim.status),
                                 message=f"领取失败：{self._relogin_hint(claim)}")
        return AdapterResult(result="failed", code=str(claim.status),
                             message=f"领取失败（HTTP {claim.status}）：{self._relogin_hint(claim)}")
