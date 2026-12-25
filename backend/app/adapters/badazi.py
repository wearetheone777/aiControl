"""百度搭子（DuMate / 千帆桌面端）每日登录积分适配器。

链路来自 baidang201/agent-checkin-automation（MIT）与 Minatoxiaohu/agent-auto-signin（许可证未核实，
见仓库根目录的 THIRD-PARTY-NOTICES.md）：
GET 查询签到状态 → 未发才 POST 领取 → 领取没回成功时回查一次（服务端对已领取是幂等的）。
2026-12-23 起按官方客户端形状调用（见 _headers / _checkin）：活动读写必须带 `X-Dumate-Client-Type` +
`dumate-version` + 桌面 UA，否则领取回 410105「您当前版本无法参加此活动，请更新成最新版本」；
服务端按客户端类型区分网页端 / 客户端，两端各读一次状态、优先客户端那端领取（实测一次领满 500 并让两端都变已领）。
凭据 JSON 二选一：
  {"cookie": "...", "csrf": "..."}         手填：console.bce.baidu.com 的 Cookie 与 csrftoken
  {"local": true, "auth_dir": "可选"}      运行时读取本机桌面端的加密 Cookie 罐（%APPDATA%\\qianfan-desktop-app），
                                            auth_dir 只能指向这个目录本身（解析符号链接后仍须在其中）。只读，不改客户端文件；Cookie 在客户端刷新后自动跟上。
csrftoken 取自名为 bce-user-info 的 Cookie 值（去掉引号）。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .. import config
from .base import AdapterResult, write_result_unknown
from .credentials import CredentialError, pick
from .http import HttpAdapter, NetworkError
from . import local
from .local import LocalImportError, cookie_header, read_dumate_cookies

API_BASE = "https://console.bce.baidu.com"
INFO_PATH = "/api/dumate/points/loginBonusInfo"
CLAIM_PATH = "/api/dumate/points/loginBonus"
BALANCE_PATH = "/api/dumate/points/quota_overview?clientType=desktop&timezone=Asia%2FShanghai"
USAGE_PATH = "/api/dumate/points/records/usage"
CHARGE_PATH = "/api/dumate/points/records/charge"
LOTTERY_STATUS_PATH = "/api/dumate/activity/growth-plan/draw/status"
LOTTERY_DRAW_PATH = "/api/dumate/activity/growth-plan/draw"
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36")
REFERER = "https://console.bce.baidu.com/dumate/enterprise/console"
_RELOGIN_WORDS = ("过期", "重新登录")
_ALREADY_WORDS = ("已领取", "已签到", "已领", "already", "重复领取")
# 签到（points/loginBonus）按客户端形状校验：缺 X-Dumate-Client-Type / dumate-version / 桌面 UA
# 会回 410105「您当前版本无法参加此活动，请更新成最新版本」（wearetheone777/dumate2api issue #30
# 真机 A/B 定案；AICivilization/dsh-checkin-all 双端实现）。只加在活动读写上，其余只读接口保持原样。
DUMATE_VERSION = "1.0.100"
DESKTOP_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "qianfan-desktop-app/1.0.100 Chrome/150.0.7871.114 Electron/43.1.1 Safari/537.36")
WEB_VERSION = "1.0.0"                       # 网页端那一支带的版本号（dsh-checkin-all 实测可领网页端 200）
ACTIVITY_ENDS = ("web", "desktop")
END_LABELS = {"web": "网页端", "desktop": "客户端"}
END_DAILY_POINTS = {"web": 200, "desktop": 300}   # 双端各一份；只在服务端没回积分差值时兜底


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


def _tz():
    try:
        return ZoneInfo(config.TIMEZONE)
    except Exception:
        return timezone.utc


def _day(value) -> str:
    """秒级时间戳 → YYYY-MM-DD（按配置时区，与「今天」口径一致）；解析不了返回空串。"""
    number = _num(value)
    if number is None or number <= 0:
        return ""
    try:
        return datetime.fromtimestamp(number, _tz()).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return ""


def _iso_time(value) -> str:
    """秒级时间戳 → 本地时区 ISO 时间字符串（前端 fmtDT 直接解析）；解析不了返回空串。"""
    number = _num(value)
    if number is None or number <= 0:
        return ""
    try:
        return datetime.fromtimestamp(number, _tz()).replace(tzinfo=None).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return ""


def _all_packages(result: dict) -> list[dict]:
    """quota_overview 的订阅 + 增量积分包（全部，含已用完的）。"""
    out = []
    items = list(result.get("subscription") or []) + list(result.get("incremental") or [])
    for item in items:
        if not isinstance(item, dict):
            continue
        total, used = _num(item.get("totalPoints")), _num(item.get("usedPoints"))
        left = max(0.0, total - used) if total is not None and used is not None else None
        out.append({"total": None if total is None else round(total, 2),
                    "used": None if used is None else round(used, 2),
                    "left": None if left is None else round(left, 2),
                    "expire_at": _day(item.get("pointsExpireDate") or item.get("expireDate")),
                    "start_at": _day(item.get("startDate")),
                    "package_type": str(item.get("packageType") or ""),
                    "source": str(item.get("source") or ""),
                    "product": str(item.get("product") or ""),
                    "status": str(item.get("status") or "")})
    out.sort(key=lambda p: (p["expire_at"] or "9999-12-31", -(p["left"] or 0)))
    return out


def _packages(result: dict) -> list[dict]:
    """积分包里还有剩余的条目（订阅 + 增量）。只用于展示明细，不参与余额口径。"""
    return [p for p in _all_packages(result) if (p.get("left") or 0) > 0]


def _remaining_count(data: dict) -> int | None:
    """剩余抽奖次数。空串 / 非数值当作「平台没报」（None）——读成 0 会被当成已经抽完而提前停抽
    （dumate2api 的 strictCount 与社区 R9-15 同款误判）。"""
    raw = data.get("remaining_draws")
    if raw is None:
        raw = data.get("remainingDraws")
    value = _num(raw)
    return int(value) if value is not None else None


def _prize_item(raw) -> dict:
    """DuMate 抽奖奖品 / 中奖记录条目的统一形状。"""
    if not isinstance(raw, dict):
        return {}
    value = _num(raw.get("prize_value") if raw.get("prize_value") is not None else raw.get("value"))
    if value is not None:
        value = int(value) if value == int(value) else round(value, 2)
    prize_id = raw.get("prize_id") if raw.get("prize_id") is not None else raw.get("id")
    record_id = raw.get("draw_record_id") or raw.get("record_id") or ""
    return {"id": prize_id, "name": str(raw.get("prize_name") or raw.get("name") or "").strip(),
            "type": str(raw.get("prize_type") or raw.get("type") or "").strip().upper(),
            "value": value, "status": str(raw.get("status") or "").strip(),
            "draw_time": str(raw.get("draw_time") or "").strip(), "record_id": str(record_id),
            "icon": str(raw.get("icon") or "").strip()}


def _expiry_groups(packages: list[dict]) -> list[dict]:
    """把未用完的积分包按过期日合并（point_expiries 需要整数分）。"""
    groups: dict[str, float] = {}
    for p in packages:
        day, left = p.get("expire_at"), p.get("left") or 0
        if day and left > 0:
            groups[day] = groups.get(day, 0.0) + float(left)
    return [{"expire_at": day, "points": int(round(points))} for day, points in sorted(groups.items())
            if int(round(points)) > 0]


def resolve_cookie(cred: dict) -> tuple[str, str]:
    """从账号凭据里取出 (Cookie 头, csrftoken)。签到适配器与网关上游共用这一份解析。

    支持三种形状：本机桌面端（local，运行时读加密 Cookie 罐）、浏览器登录 / 手填的
    {"cookie", "csrf"}、以及 Electron Cookie 数组 {"cookies": [...]}。
    local 凭据带 profile_uid 时按账号档案读（客户端 auth.json 里保存的第二个账号），不带读当前登录账号。
    """
    if cred.get("local"):
        return read_dumate_cookies(pick(cred, "auth_dir") or None, confined=True,
                                   profile_uid=pick(cred, "profile_uid") or None)
    if isinstance(cred.get("cookies"), list):
        # 手填时也接受 Electron Cookie 数组（和客户端解密出来的形状一致）
        return cookie_header(cred["cookies"])
    return pick(cred, "cookie"), pick(cred, "csrf")


class DumateAdapter(HttpAdapter):
    platform_key = "badazi"
    platform_name = "百度搭子"
    capabilities = ("probe", "checkin", "balance", "lottery")

    def prepare(self) -> None:
        super().prepare()
        try:
            self.cookie, self.csrf = resolve_cookie(self.cred)
        except LocalImportError as e:
            raise CredentialError(str(e)) from None
        if not self.cookie:
            raise CredentialError("缺少 cookie，或本机没有可用的登录态")
        # 桌面端形状需要设备号 / 分发渠道：只从本机客户端数据目录读现成的文件，读不到就不带（服务端视为可选）
        self.device_id = str(pick(self.cred, "device_id", "deviceId") or "").strip()
        self.channel = str(pick(self.cred, "channel", "distributor") or "").strip()
        if not self.device_id and self.cred.get("local"):
            try:
                extras = local.read_dumate_extras(pick(self.cred, "auth_dir") or None, confined=True)
            except LocalImportError:
                extras = {}
            self.device_id = self.device_id or str(extras.get("device_id") or "")
            self.channel = self.channel or str(extras.get("channel") or "")

    def _headers(self, end: str | None = None) -> dict:
        """end 为 web / desktop 时带活动接口认的客户端形状头；None 时是只读接口沿用的浏览器形状。"""
        headers = {
            "Cookie": self.cookie, "Referer": REFERER,
            "Accept": "application/json, text/plain, */*" if end else "application/json",
            "X-Requested-With": "XMLHttpRequest",
            "Origin": API_BASE, "Content-Type": "application/json",
        }
        if self.csrf:
            headers["csrftoken"] = self.csrf
        if end == "web":
            headers.update({"User-Agent": DESKTOP_UA, "dumate-version": WEB_VERSION,
                            "X-Dumate-Client-Type": "web"})
        elif end == "desktop":
            headers.update({"User-Agent": DESKTOP_UA, "dumate-version": DUMATE_VERSION,
                            "X-Dumate-Client-Type": "desktop"})
            if self.device_id:
                headers["X-Dumate-Device-Id"] = self.device_id
            if self.channel:
                headers["X-Dumate-Channel"] = self.channel
        else:
            headers["User-Agent"] = BROWSER_UA
        return headers

    def _info(self, end: str = "web"):
        return self.send("GET", API_BASE + INFO_PATH, self._headers(end))

    @staticmethod
    def _session_invalid(reply) -> bool:
        return reply.status in (401, 403) or reply.dict.get("code") == "Unauthorized"

    @staticmethod
    def _result_of(reply) -> dict:
        value = reply.dict.get("result")
        return value if isinstance(value, dict) else {}

    @staticmethod
    def _succeeded(reply) -> bool:
        # 业务码零值口径与 Reply.business_ok 一致（认数字 0 / 字符串 "0" / "00"）；
        # success 显式为 false 或业务码缺省时不算成功（保持原判定，只放宽字符串码）
        if not reply.ok:
            return False
        success = reply.dict.get("success")
        if success is True:
            return True
        if success is not None:
            return False
        code = reply.business_code()
        if code is None or isinstance(code, bool):
            return False
        if isinstance(code, (int, float)):
            return code == 0
        return str(code).strip() in ("0", "00")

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

    def _load_infos(self):
        """双端各读一次签到状态：({end: result}, None) 或 (None, 错误结果)。

        服务端按 X-Dumate-Client-Type 区分网页端与客户端，两端每天各能领一次
        （loginBonusInfo 的 entranceText：「每日签到双端领 500 积分」，网页端 200 + 客户端 300）。
        """
        infos = {}
        for end in ACTIVITY_ENDS:
            reply = self._info(end)
            if self._session_invalid(reply):
                return None, AdapterResult(result="no_session", session_valid=False, code=str(reply.status),
                                           message="登录态已失效，请重新登录百度搭子桌面端")
            if not self._succeeded(reply):
                return None, AdapterResult(result="failed", code=str(reply.status),
                                           message=f"状态接口异常（HTTP {reply.status}：{self._relogin_hint(reply)}）")
            infos[end] = self._result_of(reply)
        return infos, None

    def _probe(self) -> AdapterResult:
        infos, error = self._load_infos()
        if error is not None:
            return error
        issued = {end: bool(infos[end].get("hasIssued")) for end in ACTIVITY_ENDS}
        pending = [end for end in ACTIVITY_ENDS if not issued[end]]
        sample = next((infos[end] for end in ACTIVITY_ENDS if infos[end]), {})
        if not pending:
            message = "登录态正常，今日已签到（双端都已领）"
        elif len(pending) == len(ACTIVITY_ENDS):
            message = "登录态正常，今日未签到"
        else:
            message = f"登录态正常，今日已领一端（{END_LABELS[pending[0]]}还没领）"
        return AdapterResult(result="ok", message=message,
                             detail={"today_checked_in": not pending,
                                     "issued_web": issued["web"], "issued_desktop": issued["desktop"],
                                     "login_bonus_total": _int(sample.get("totalPoints")),
                                     "sign_in_days": len(sample.get("signInDays") or [])})

    def _checkin(self) -> AdapterResult:
        infos, error = self._load_infos()
        if error is not None:
            return error
        pending = [end for end in ACTIVITY_ENDS if not infos[end].get("hasIssued")]
        if not pending:
            return self._with_balance(AdapterResult(result="already", message="今日已签到（双端都已领）"))
        if self.dry_run:
            return AdapterResult(result="dry_run", message="dry_run：今日未签到，未发起领取",
                                 detail={"pending_ends": pending})

        before_total = max((_num(infos[end].get("totalPoints")) or 0.0) for end in ACTIVITY_ENDS)
        claimed, failures = [], []
        after_infos = infos
        # 优先客户端那一端：2026-12-23 真机实测，带全套桌面形状头的一次领取直接 +500 并让两端都变成已领；
        # 客户端那端没领成才退回网页端，正常只发一次写请求。
        for end in sorted(pending, key=lambda item: ACTIVITY_ENDS.index(item), reverse=True):
            label = END_LABELS[end]
            claim = self.send("POST", API_BASE + CLAIM_PATH, self._headers(end), {})
            if self._session_invalid(claim):
                return AdapterResult(result="no_session", session_valid=False, code=str(claim.status),
                                     message="登录态已失效，请重新登录百度搭子桌面端")
            hint = self._relogin_hint(claim)
            if any(word in hint for word in _RELOGIN_WORDS):
                return AdapterResult(result="no_session", session_valid=False, code=str(claim.status),
                                     message=f"领取失败：{hint}")
            accepted = self._succeeded(claim)
            # 领取接口对已领过的账号是幂等的：一律回查双端 loginBonusInfo 的 hasIssued 为准
            again, again_error = self._load_infos()
            if again_error is not None:
                again = None
            else:
                after_infos = again
            all_issued = bool(again) and all(bool(again[e].get("hasIssued")) for e in ACTIVITY_ENDS)
            if all_issued:
                claimed.append(end)
                break
            if again and bool(again[end].get("hasIssued")):
                claimed.append(end)          # 这一端领到了，另一端留给下一轮
                continue
            failures.append(f"{label}：{'领取接口返回成功，但回查未确认到账' if accepted else hint}")

        if not claimed:
            if failures and all(any(word in item for word in _ALREADY_WORDS) for item in failures):
                return self._with_balance(AdapterResult(result="already", message="今日已签到"))
            return AdapterResult(result="failed", code="claim_failed", message="领取失败：" + "；".join(failures))

        detail = {"claimed_ends": claimed}
        after_total = max((_num(after_infos[e].get("totalPoints")) or 0.0) for e in ACTIVITY_ENDS)
        gained = int(round(max(0.0, after_total - before_total)))
        if gained > 0:
            detail["gained_source"] = "server"
        else:
            # 服务端没回总积分（或差值读不出来）：按平台标注的双端额度兜底
            gained = sum(END_DAILY_POINTS[end] for end in claimed)
            detail["gained_source"] = "documented_daily_points"
        detail["ends"] = {end: ("claimed" if end in claimed else
                                ("already" if after_infos[end].get("hasIssued") else "pending"))
                          for end in ACTIVITY_ENDS}
        if failures:
            detail["failures"] = failures
        message = f"签到成功 +{gained} 积分（{'、'.join(END_LABELS[e] for e in claimed)}）"
        if failures:
            message += f"；{'；'.join(failures)}"
        return self._with_balance(AdapterResult(result="ok", gained_points=gained, message=message, detail=detail))

    def _quota(self) -> tuple[dict | None, AdapterResult | None]:
        """读 quota_overview 并归一化：({total, used, left, packages}, None) 或 (None, 错误结果)。"""
        reply = self.send("GET", API_BASE + BALANCE_PATH, self._headers())
        if self._session_invalid(reply):
            return None, AdapterResult(result="no_session", session_valid=False, code=str(reply.status),
                                       message="登录态已失效，请重新登录百度搭子桌面端")
        if not self._succeeded(reply):
            return None, AdapterResult(result="failed", code=str(reply.status),
                                       message=f"积分接口异常（HTTP {reply.status}：{self._relogin_hint(reply)}）")
        result = self._result_of(reply)
        total, used = _num(result.get("totalPoints")), _num(result.get("usedPoints"))
        if total is None or used is None:
            return None, AdapterResult(result="no_entry", message="积分接口没有返回总量或已用量，按本地流水记账")
        packages = _all_packages(result)
        return {"total": total, "used": used, "left": max(0.0, total - used),
                "is_subscribed": bool(result.get("isSubscribed")), "packages": packages}, None

    def _balance(self) -> AdapterResult:
        """真实可用积分：quota_overview 的 totalPoints - usedPoints（只算搭子自己的积分包）。

        参考实现 dumate2api（MIT）的 src/dumate-web.js：顶层 totalPoints 会混入别的百度产品的包，
        usedPoints 是已用量；可用量必须按 total - used 算，缺失任一字段都不能回填 0（那会被读成余额耗尽）。
        incremental / subscription 里还有剩余（left > 0）的包放进 detail 的 packages，并按过期日合并成
        detail.expiries 交给积分中心做真实过期提醒。
        """
        quota, error = self._quota()
        if error is not None:
            return error
        left = quota["left"]
        points = int(left)                     # 向下取整：余额是小数时分位不虚报
        packages = [p for p in quota["packages"] if (p.get("left") or 0) > 0]
        detail = {"points": points, "points_exact": round(left, 2), "total_points": round(quota["total"], 2),
                  "used_points": round(quota["used"], 2), "is_subscribed": quota["is_subscribed"],
                  "packages": packages[:20], "package_count": len(packages),
                  "expiries": _expiry_groups(packages)}
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             message=f"余额查询成功：可用 {points} 积分"
                                     + (f"（{len(packages)} 个未用完的积分包）" if packages else ""),
                             detail=detail)

    def points_detail(self, days: int = 30, limit: int = 30) -> dict:
        """真实积分详情（只读）：余额与积分包 + 近 N 天消耗 / 发放流水（平台逐笔记录）。

        使用 quota_overview + records/usage + records/charge；startAt/endAt 是秒级时间戳。
        每个来源独立返回 ok/error：余额拿不到时整体失败，某个流水接口失败只影响该区块。
        """
        try:
            days = max(1, min(int(days or 30), 365))
        except (TypeError, ValueError):
            days = 30
        try:
            limit = max(1, min(int(limit or 30), 100))
        except (TypeError, ValueError):
            limit = 30
        try:
            self.prepare()
        except CredentialError as e:
            return {"ok": False, "supported": True, "error": f"凭据不可用：{e}"}
        try:
            quota, error = self._quota()
            if error is not None:
                return {"ok": False, "supported": True, "code": error.code, "error": error.message}
            now = int(datetime.now(timezone.utc).timestamp())
            start = now - days * 86400
            usage = self._records(USAGE_PATH, start, now, limit, "消耗")
            charge = self._records(CHARGE_PATH, start, now, limit, "发放")
            left = quota["left"]
            active = [p for p in quota["packages"] if (p.get("left") or 0) > 0]
            return {
                "ok": True, "supported": True, "days": days, "limit": limit,
                "fetched_at": config.now().isoformat(timespec="seconds"),
                "balance": {"points": int(left), "points_exact": round(left, 2),
                            "total": round(quota["total"], 2), "used": round(quota["used"], 2),
                            "is_subscribed": quota["is_subscribed"]},
                "packages": quota["packages"], "packages_supported": True,
                "active_package_count": len(active), "records_supported": True,
                "expiries": _expiry_groups(active),
                "usage": usage, "charge": charge,
            }
        except NetworkError as e:
            return {"ok": False, "supported": True, "code": "network", "error": f"网络不可达：{e}"}
        except Exception as e:
            return {"ok": False, "supported": True, "code": "error",
                    "error": f"读取积分详情失败：{type(e).__name__}: {e}"}

    def _records(self, path: str, start: int, end: int, limit: int, kind: str) -> dict:
        url = f"{API_BASE}{path}?startAt={start}&endAt={end}&page=1&limit={limit}"
        reply = self.send("GET", url, self._headers())
        if self._session_invalid(reply):
            return {"ok": False, "error": "登录态已失效，请重新登录百度搭子桌面端", "items": [],
                    "total_count": 0, "consumed_points": 0.0}
        if not self._succeeded(reply):
            return {"ok": False, "error": f"平台{kind}流水查询失败：{self._relogin_hint(reply)}",
                    "items": [], "total_count": 0, "consumed_points": 0.0}
        result = self._result_of(reply)
        raw = result.get("list") if isinstance(result.get("list"), list) else []
        items = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            change = _num(item.get("pointsChange"))
            if path == USAGE_PATH:
                ext = item.get("ext") if isinstance(item.get("ext"), dict) else {}
                items.append({
                    "ts": _iso_time(item.get("createdAt")),
                    "change": None if change is None else round(change, 2),
                    "reason": str(item.get("reason") or "").strip()[:120],
                    "operation": str(item.get("operationName") or "").strip()[:120],
                    "conversation": str(item.get("conversationName") or "").strip()[:80],
                    "skill_code": str(item.get("skillAPICode") or "").strip()[:80],
                    "skill_calls": _int(item.get("skillAPICallCnt")),
                    "product": str(ext.get("product") or ""),
                    "service_name": str(ext.get("serviceName") or ""),
                })
            else:
                items.append({
                    "ts": _iso_time(item.get("createdAt")),
                    "change": None if change is None else round(change, 2),
                    "package_type": str(item.get("packageType") or ""),
                    "source": str(item.get("source") or ""),
                    "change_type": str(item.get("changeType") or ""),
                    "expires_at": _day(item.get("expiredAt")),
                    "package_id": str(item.get("packageId") or ""),
                })
        consumed = _num(result.get("consumedPoints"))
        return {"ok": True, "error": "", "items": items,
                "total_count": _int(result.get("totalCount")),
                "consumed_points": round(consumed, 2) if (path == USAGE_PATH and consumed is not None) else None}

    def lottery_status(self) -> dict:
        """百度搭子平台真实抽奖状态（只读）：剩余次数、奖品池、我的中奖记录、最近中奖播报。"""
        try:
            self.prepare()
        except CredentialError as e:
            return {"ok": False, "supported": True, "code": "no_credential", "error": f"凭据不可用：{e}",
                    "remaining_draws": None, "prizes": [], "my_prizes": [], "winning_records": []}
        try:
            reply = self.send("GET", API_BASE + LOTTERY_STATUS_PATH, self._headers())
            if self._session_invalid(reply):
                return {"ok": False, "supported": True, "code": "no_session",
                        "error": "登录态已失效，请重新登录百度搭子桌面端",
                        "remaining_draws": None, "prizes": [], "my_prizes": [], "winning_records": []}
            if not self._succeeded(reply):
                return {"ok": False, "supported": True, "code": str(reply.status),
                        "error": f"抽奖状态查询失败：{self._relogin_hint(reply)}",
                        "remaining_draws": None, "prizes": [], "my_prizes": [], "winning_records": []}
            result = self._result_of(reply)
            remaining = _remaining_count(result)
            prizes = [_prize_item(item) for item in (result.get("prizes") or []) if isinstance(item, dict)]
            mine = [_prize_item(item) for item in (result.get("my_prizes") or []) if isinstance(item, dict)]
            winners = []
            for item in (result.get("winning_records") or [])[:30]:
                if not isinstance(item, dict):
                    continue
                entry = _prize_item(item)
                entry["user"] = str(item.get("user_display_name") or "").strip()[:40]
                winners.append(entry)
            return {"ok": True, "supported": True,
                    "remaining_draws": remaining,
                    "prizes": prizes, "my_prizes": mine[:100], "winning_records": winners,
                    "fetched_at": config.now().isoformat(timespec="seconds")}
        except NetworkError as e:
            return {"ok": False, "supported": True, "code": "network", "error": f"网络不可达：{e}",
                    "remaining_draws": None, "prizes": [], "my_prizes": [], "winning_records": []}
        except Exception as e:
            return {"ok": False, "supported": True, "code": "error",
                    "error": f"读取抽奖状态失败：{type(e).__name__}: {e}",
                    "remaining_draws": None, "prizes": [], "my_prizes": [], "winning_records": []}

    def lottery(self, lottery: dict | None = None) -> AdapterResult:
        """平台真实抽奖：先查剩余次数，有次数才 POST draw（每次请求生成新的 request_id 幂等键）。

        抽奖请求形状对齐两个社区实现（wearetheone777/dumate2api 的 src/dumate-web.js draw()、
        L0NE-6/DuMate-Daily 的 draw_once）：body 是 {} / request_id + source=pc，幂等键同时放
        请求头 X-Bce-Request-Id（服务端据此防重复扣次数）；每次必须是新的 uuid，复用会被当成重复请求。
        平台积分/会员类奖品抽到即到账，不需要额外领奖；实物奖在中奖记录里标 status、要联系方式，
        本工具不会自动提交任何地址，只在结果里提示去客户端手领。
        奖品如果是积分，返回前回读一次真实余额（points_after），本地流水/快照才能和平台一致。
        """
        status = self.lottery_status()
        if not status.get("ok"):
            code = str(status.get("code") or "")
            if code == "no_session":
                return AdapterResult(result="no_session", session_valid=False, code=code,
                                     message=status.get("error", "登录态已失效"))
            return AdapterResult(result="failed", code=code, message=status.get("error", "抽奖状态查询失败"))
        remaining = status.get("remaining_draws")
        if self.dry_run:
            return AdapterResult(result="dry_run", writes=0,
                                 message=f"dry_run：当前剩余 {remaining if remaining is not None else '?'} 次抽奖机会，未实际抽奖",
                                 detail={"remaining_draws": remaining})
        if remaining is not None and int(remaining) <= 0:
            return AdapterResult(result="already", code="no_draws", message="今日没有抽奖次数了",
                                 detail={"remaining_draws": 0})
        request_id = str(uuid.uuid4())
        headers = self._headers()
        headers["X-Bce-Request-Id"] = request_id
        try:
            reply = self.send("POST", API_BASE + LOTTERY_DRAW_PATH, headers,
                              {"x-bce-request-id": request_id, "request_id": request_id, "source": "pc"})
        except NetworkError as e:
            return write_result_unknown("百度搭子抽奖", writes=1,
                                        detail={"request_id": request_id, "network_error": str(e)[:120]})
        if self._session_invalid(reply):
            return AdapterResult(result="no_session", session_valid=False, code=str(reply.status),
                                 message="登录态已失效，请重新登录百度搭子桌面端")
        if not self._succeeded(reply):
            message = self._relogin_hint(reply)
            low = message.lower()
            if any(word in low or word in message for word in ("剩余次数不足", "抽奖次数", "已用完", "no chance", "chance", "次数不足")):
                return AdapterResult(result="already", code=str(reply.status), writes=1, message=f"没有抽奖次数了：{message}")
            if reply.status == 429:
                return AdapterResult(result="cooldown", code="429", retry_after=60, writes=1,
                                     message=f"抽奖被限流：{message}")
            if reply.status >= 500:
                return write_result_unknown("百度搭子抽奖", writes=1,
                                            detail={"request_id": request_id, "http_status": reply.status,
                                                    "platform_message": message[:120]},
                                            reason=f"HTTP {reply.status}")
            return AdapterResult(result="failed", code=str(reply.status), writes=1,
                                 message=f"抽奖失败（HTTP {reply.status}）：{message}")
        data = self._result_of(reply)
        candidates = [data]
        for key in ("prize", "prize_info", "record", "draw_record"):
            if isinstance(data.get(key), dict):
                candidates.append(data[key])
        prize = {}
        for source in candidates:
            item = _prize_item(source)
            if item.get("name"):
                prize = item
                if item.get("type") or item.get("value") is not None:
                    break
        name = prize.get("name") or "未知奖品"
        ptype = prize.get("type") or ""
        value = prize.get("value")
        points = int(value) if ptype == "POINTS" and value is not None else (
            int(value) if (value is not None and "积分" in name) else 0)
        remaining_after = _remaining_count(data)
        if remaining_after is None and remaining is not None:
            remaining_after = int(remaining) - 1
        points_after = 0
        if points > 0:
            try:
                bal = self._balance()
                if bal.result == "ok":
                    points_after = bal.points_after
            except Exception:
                points_after = 0
        detail = {"prize": name, "prize_type": ptype, "prize_value": value,
                  "draw_record_id": prize.get("record_id", ""), "status": prize.get("status", ""),
                  "remaining_draws": remaining_after, "platform_managed": True}
        if prize.get("status"):
            detail["prize_status"] = prize["status"]
        # 实物奖需要填联系方式才发货：本工具不代提交地址，只在结果里说清怎么办
        need_contact = bool(data.get("need_contact") or data.get("needContact")) or ptype == "PHYSICAL"
        if need_contact:
            detail["need_contact"] = True
        message = f"抽奖成功：{name}" + (f"（+{points} 积分）" if points > 0 else "")
        if remaining_after is not None:
            message += f"，剩余 {remaining_after} 次抽奖机会"
        if need_contact:
            message += "；实物奖需到百度搭子客户端填写联系方式领取（本工具不代提交）"
        return AdapterResult(result="ok", gained_points=points, points_after=points_after, writes=1,
                             message=message, detail=detail)

    def _with_balance(self, result: AdapterResult) -> AdapterResult:
        """签到成功后补真实余额与小数的精确值 / 积分包明细；余额取不到不影响签到结论。"""
        try:
            balance = self._balance()
        except NetworkError:
            return result
        if balance.result == "ok":
            result.points_after = balance.points_after
            for key in ("points", "points_exact", "total_points", "used_points", "is_subscribed",
                        "packages", "package_count", "expiries"):
                if key in balance.detail:
                    result.detail[key] = balance.detail[key]
        return result
