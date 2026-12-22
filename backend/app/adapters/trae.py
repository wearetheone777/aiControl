"""Trae（国内版）每日签到适配器。

链路与判定来自 L0NE-6/Trae-AutoCheckin 与 ChenLun-dev/Trae-Checkin（均为 MIT）：
POST 查状态 → 未签才 POST 领取 → 用同一个设备号回查确认。领取接口对"今日已签"的账号
同样返回 code=0，所以只认回查结果。
设备号只用凭据里带来的、客户端在服务端注册过的那一个：不生成，也不拿给别的账号用
（一个设备号一天只能签一个账号，第二个账号会得到 9095）。

凭据 JSON：{"token": "<accessToken>", "device_id": "<设备号>", "refresh_token": "可选"}
续期只对"浏览器登录"拿到的 refreshToken 有效（SOLO 谱系的旧端点）；从桌面客户端导入的
token 属于另一支客户端，续期要带设备签名，这里做不了，过期后重新导入。
"""
from __future__ import annotations

import platform
from collections import namedtuple
from datetime import datetime
from zoneinfo import ZoneInfo

from .. import config
from . import entries
from .base import AdapterResult
from .credentials import CredentialError, expiry_detail, jwt_exp, jwt_uid, pick
from .http import HttpAdapter

HOST = "https://api.trae.cn"
STATUS_PATH = "/trae/api/v2/ug/checkin_credits/status"
CLAIM_PATH = "/trae/api/v2/ug/checkin_credits/claim"
ENTITLE_PATH = "/trae/api/v2/pay/user_current_entitlement_list"
OAUTH_HOST = "https://api.trae.com.cn"
EXCHANGE_PATH = "/cloudide/api/v3/trae/oauth/ExchangeToken"
CLIENT_ID = "en1oxy7wnw8j9n"      # SOLO 谱系的客户端号：浏览器登录拿到的 refreshToken 属于这一支
APP_VERSION = "1.107.1"
ALREADY_CODE = 9004        # 本账号今日已签
DEVICE_USED_CODE = 9095    # 本设备今日已为别的账号签过
RATE_LIMIT_CODE = 9074     # 参与人太多，服务端按时间窗口限流
AUTH_FAIL_CODES = (1001, 1002, 4014, 401, 403)   # 4014：令牌被服务端判成未认证（客户端轮换 / 过期）
RATE_HTTP_CODES = (429, 500, 502, 503, 504)
COOLDOWN_SECONDS = 55 * 60
_STATUS_RETRY_AFTER = 300
_Status = namedtuple("_Status", "checked_in credits enable code http")


class TokenRejected(Exception):
    """服务端拒绝了 refreshToken（已失效、被轮换掉，或不属于这一支客户端）。"""


def exchange_token(client, refresh_token: str, uid: str = "") -> dict:
    """用 refreshToken 换 accessToken。Trae 会同时轮换 refreshToken，返回的新 refresh 必须回写。"""
    reply = client.post(OAUTH_HOST + EXCHANGE_PATH,
                        {"Content-Type": "application/json", "Accept": "application/json",
                         "User-Agent": f"Trae/{APP_VERSION}"},
                        {"ClientID": CLIENT_ID, "RefreshToken": refresh_token,
                         "ClientSecret": "-", "UserID": uid or ""})
    # 令牌在大写的 Result 里（不在 dig 认识的那几个信封名里）；个别版本平铺在顶层
    result = reply.dict.get("Result") if isinstance(reply.dict.get("Result"), dict) else {}
    token = result.get("Token") or result.get("AccessToken") or reply.dig("Token") or reply.dig("AccessToken")
    if not (reply.ok and isinstance(token, str) and token):
        error = (reply.dict.get("ResponseMetadata") or {}).get("Error") or {}
        detail = f"code={error.get('Code', '')} {error.get('Message') or reply.error(100)}"
        raise TokenRejected(detail.strip())
    return {"token": token, "refresh_token": result.get("RefreshToken") or reply.dig("RefreshToken") or refresh_token}


def _int(value) -> int:
    """平台把布尔也当整数回传（True 会被记成 1 分），这里一律排除。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(round(value))


def _reward(payload: dict) -> int:
    """本次签到的积分数：credits 优先，否则 extra_credits；两者不相加。"""
    credits = _int(payload.get("credits"))
    return credits or _int(payload.get("extra_credits"))


def _day(value) -> str:
    """秒级时间戳 → YYYY-MM-DD（按配置时区，和「今天」一个口径）；0 或解析不了返回空串。"""
    num = _int(value)
    if num <= 0:
        return ""
    try:
        return datetime.fromtimestamp(num, ZoneInfo(config.TIMEZONE)).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return ""


def _packages(reply) -> list[dict]:
    """F31 补：user_entitlement_pack_list → 统一积分包形状（和百度搭子同一套渲染字段）。

    2026-12-20 真实返回每个包：entitlement_base_info.quota.credits_limit（额度）、usage.credits_amount（已用）、
    expire_time（到期秒级时间戳）、entitlement_base_info.start_time、group_name / display_desc（例：每日签到 / 签到奖励）、
    group_type、status、is_hide。没有 credits_limit 的权益（「免费」这类功能权益）不是积分包，跳过（和 _balance_points 同口径）。
    """
    packs = reply.dig("user_entitlement_pack_list")
    if not isinstance(packs, list):
        return []
    out = []
    for pack in packs:
        if not isinstance(pack, dict):
            continue
        info = pack.get("entitlement_base_info") if isinstance(pack.get("entitlement_base_info"), dict) else {}
        quota = info.get("quota") if isinstance(info.get("quota"), dict) else {}
        limit = _int(quota.get("credits_limit"))
        if limit <= 0:
            continue
        usage = pack.get("usage") if isinstance(pack.get("usage"), dict) else {}
        used = usage.get("credits_amount")
        used = float(used) if isinstance(used, (int, float)) and not isinstance(used, bool) else 0.0
        left = max(limit - used, 0.0)
        out.append({
            "total": float(limit), "used": round(used, 2), "left": round(left, 2),
            "expire_at": _day(pack.get("expire_time") or info.get("end_time")),
            "start_at": _day(info.get("start_time")),
            "package_type": str(pack.get("group_name") or pack.get("display_desc") or ""),
            "product": str(pack.get("display_desc") or ""),
            "source": "",
            "status": "active" if left > 0 else "exhausted",
        })
    out.sort(key=lambda p: (p["expire_at"] or "9999-12-31", -(p["left"] or 0)))
    return out


def _expiry_groups(packages: list[dict]) -> list[dict]:
    """把未用完的积分包按到期日合并（point_expiries 需要整数分）；和百度搭子同一口径。"""
    groups: dict[str, float] = {}
    for p in packages:
        day, left = p.get("expire_at"), p.get("left") or 0
        if day and left > 0:
            groups[day] = groups.get(day, 0.0) + float(left)
    return [{"expire_at": day, "points": int(round(points))} for day, points in sorted(groups.items())
            if int(round(points)) > 0]


def _balance_points(reply) -> int | None:
    """可用余额 = usage_summary.total_amount − consumed_amount；没有 usage_summary 时按积分包求和。"""
    root = reply.dig("usage_summary")
    if isinstance(root, dict):
        total, used = _int(root.get("total_amount")), _int(root.get("consumed_amount"))
        if total > 0:
            return max(total - used, 0)
    packs = reply.dig("user_entitlement_pack_list")
    if isinstance(packs, list):
        total, found = 0, False
        for pack in packs:
            if not isinstance(pack, dict):
                continue
            info = pack.get("entitlement_base_info") or {}
            quota = info.get("quota") if isinstance(info, dict) else None
            limit = _int(quota.get("credits_limit")) if isinstance(quota, dict) else 0
            used = _int((pack.get("usage") or {}).get("credits_amount")) if isinstance(pack.get("usage"), dict) else 0
            if limit > 0:
                found = True
                total += max(limit - used, 0)
        if found:
            return total
    return None


class TraeAdapter(HttpAdapter):
    platform_key = "trae"
    platform_name = "Trae CN"
    capabilities = ("probe", "checkin", "balance")

    def prepare(self) -> None:
        super().prepare()
        self.token = pick(self.cred, "token", "accessToken", "access_token")
        self.device_id = pick(self.cred, "device_id", "deviceId", "realDeviceId")
        self.refresh_token = pick(self.cred, "refresh_token", "refreshToken")
        self.uid = pick(self.cred, "uid", "userId") or jwt_uid(self.token)
        if not self.token:
            raise CredentialError("缺少 token（accessToken）")
        self.expires_at = jwt_exp(self.token)
        # 国际版没有签到活动，接口也不同；这里只如实返回，不发请求
        self.intl = pick(self.cred, "edition").lower() == "intl"
        edition = "intl" if self.intl else "cn"
        builtin = entries.entries_for("trae", edition)
        self.entry_platform = "trae"
        self.entry_edition = edition
        self.host = (pick(self.cred, "host") or (builtin[0] if builtin else HOST)).rstrip("/")
        self.entry_bases = tuple(dict.fromkeys([self.host, *builtin]))
        self._refresh_rejected = False

    def _headers(self) -> dict:
        # 与桌面端 _applyUgDeviceHeaders 对齐：缺设备头会被服务端拒成 9074
        headers = {
            "Authorization": f"Cloud-IDE-JWT {self.token}", "X-User-Region": "CN",
            "User-Agent": f"Trae/{APP_VERSION}", "Content-Type": "application/json",
            "x-app-version": APP_VERSION,
            "x-device-type": platform.system() or "Windows",
            "x-os-version": platform.version() or "10.0.19045",
        }
        if self.device_id:
            headers["x-device-id"] = self.device_id
        return headers

    def _status(self) -> _Status:
        """请求体固定为空 JSON；查询不通时 checked_in 为 None。"""
        reply = self.send("POST", self.host + STATUS_PATH, self._headers(), {})
        try:
            code = int(reply.dict.get("code", -1))
        except (TypeError, ValueError):
            code = -1
        if not reply.ok:
            return _Status(None, 0, None, code, reply.status)
        return _Status(bool(reply.dict.get("checked_in", False)), _reward(reply.dict),
                       reply.dict.get("enable"), code, reply.status)

    def _refresh(self) -> bool:
        """鉴权失败时用 refreshToken 续期一次；新凭据通过 credential_update 带回 runner。

        客户端正在登录这个账号时不做续期：Trae 的 refreshToken 是轮换链，两边同时续期会互相作废。
        """
        if not self.allow_refresh or not self.refresh_token or self._refresh_rejected:
            return False
        try:
            self._requests += 1
            tokens = exchange_token(self.http, self.refresh_token, self.uid)
        except TokenRejected:
            self._refresh_rejected = True
            return False
        self.token, self.refresh_token = tokens["token"], tokens["refresh_token"]
        self.expires_at = jwt_exp(self.token)
        self.credential_update = {"token": self.token, "refresh_token": self.refresh_token}
        return True

    def _sync_from_client(self) -> bool:
        """本机 Trae 客户端当前登录的就是这个账号时，用它更新过的令牌同步一次（只读文件，不联网）。

        客户端会自己轮换 accessToken / refreshToken，库里留的旧令牌会被服务端判成未认证（code 4014）。
        uid（JWT data.id）不一致的客户端登录态不碰：不同账号不能互相顶替。
        """
        if self.intl or not self.uid:
            return False
        from . import local
        for path in local.trae_storage_files():
            try:
                fresh = local.read_trae(path)
            except local.LocalImportError:
                continue
            if fresh.get("edition") != "cn":
                continue
            token = str(fresh.get("token") or "").strip()
            if not token or token == self.token or jwt_uid(token) != self.uid:
                continue
            new_did = str(fresh.get("device_id") or "").strip()
            self.token = token
            self.refresh_token = fresh.get("refresh_token") or self.refresh_token
            if new_did:
                self.device_id = new_did
            self.expires_at = jwt_exp(token)
            update = {"token": self.token, "refresh_token": self.refresh_token}
            if new_did:
                update["device_id"] = new_did
            self.credential_update = update
            return True
        return False

    def _live_status(self) -> _Status:
        status = self._status()
        if self._auth_failed(status):
            # 先用本机客户端当前的令牌同步（不消耗轮换链），不行再用 refreshToken 续期
            if self._sync_from_client() or self._refresh():
                status = self._status()
        return status

    @staticmethod
    def _auth_failed(status: _Status) -> bool:
        return status.code in AUTH_FAIL_CODES or status.http in (401, 403)

    def _no_session(self, code="") -> AdapterResult:
        hint = "；自动续期被拒绝，请重新登录" if self._refresh_rejected else ""
        return AdapterResult(result="no_session", session_valid=False, code=str(code or ""),
                             message=f"登录态失效或 token 无效{hint}，请在 Trae 客户端重新登录后更新凭据，或用浏览器登录")

    def _probe(self) -> AdapterResult:
        if self.intl:
            return AdapterResult(result="failed", code="intl", message="Trae 国际版没有签到活动，登录与余额接口尚未实装")
        status = self._live_status()
        if self._auth_failed(status):
            return self._no_session(status.code or status.http)
        detail = {**expiry_detail(self.expires_at)}
        if status.checked_in is None:
            return AdapterResult(result="failed", code=str(status.code or status.http),
                                 message=f"状态查询未成功（HTTP {status.http}），稍后自动重试",
                                 retry_after=_STATUS_RETRY_AFTER)
        detail.update(today_checked_in=status.checked_in, today_credits=status.credits,
                      checkin_enabled=status.enable)
        return AdapterResult(result="ok", message=f"登录态正常，今日{'已' if status.checked_in else '未'}签到", detail=detail)

    def _checkin(self) -> AdapterResult:
        if self.intl:
            return AdapterResult(result="inactive", code="intl", message="Trae 国际版没有每日签到活动")
        before = self._live_status()
        if self._auth_failed(before):
            return self._no_session(before.code or before.http)
        # 状态查询本身不通（HTTP 异常 / 非 JSON）：先不发领取，等下一轮
        if before.checked_in is None:
            return AdapterResult(result="cooldown", code=str(before.code or before.http),
                                 retry_after=_STATUS_RETRY_AFTER,
                                 message=f"状态查询未成功（HTTP {before.http}），本轮不发起领取，稍后自动重试")
        if before.checked_in:
            return self._with_balance(AdapterResult(result="already", message="今日已签到", detail={"today_credits": before.credits}))
        # 业务码不是 0 时 enable 不可信（此前把 4014 未认证误判成「未开放签到」）：如实报失败
        if before.code not in (0, None):
            return AdapterResult(result="failed", code=str(before.code),
                                 message=f"状态接口返回 code={before.code}，本轮不发起领取，稍后自动重试")
        # 服务端明确 enable=false 且鉴权正常：这个账号没有开放签到，再请求只是白烧限流额度
        if before.enable is False:
            return AdapterResult(result="inactive", message="该账号未开放签到（enable=false）")

        if self.dry_run:
            return AdapterResult(result="dry_run", message="dry_run：今日未签到，未发起领取")

        reply = self.send("POST", self.host + CLAIM_PATH, self._headers(), {})
        if (reply.status in (401, 403) or reply.dict.get("code") in AUTH_FAIL_CODES) and self._refresh():
            reply = self.send("POST", self.host + CLAIM_PATH, self._headers(), {})
        try:
            code = int(reply.dict.get("code", -1))
        except (TypeError, ValueError):
            code = -1
        if code == 0:
            # claim 的 code=0 可能是假成功：当日已签过的账号对任何设备号都回 0。
            # 真领到以同一个设备号回查 checked_in 是否翻转为准。
            after = self._status()
            if after.checked_in is True:
                gained = _int(reply.dig("points")) or before.credits
                result = AdapterResult(result="ok", gained_points=gained, code="0",
                                       message="签到成功（已回查确认）", detail={"today_credits": gained})
                return self._with_balance(result)
            return AdapterResult(result="cooldown", code="0", retry_after=COOLDOWN_SECONDS,
                                 message="领取接口返回成功，但回查未确认到账，稍后自动重试")
        if code == ALREADY_CODE:
            return self._with_balance(AdapterResult(result="already", code=str(code), message="今日已签到"))
        if code == DEVICE_USED_CODE:
            return AdapterResult(result="device_rejected", code=str(code),
                                 message="该设备号今天已为另一个账号签到；每个设备号每天只能签一个账号")
        if code == RATE_LIMIT_CODE or reply.status in RATE_HTTP_CODES:
            return AdapterResult(result="cooldown", code=str(code), retry_after=COOLDOWN_SECONDS,
                                 message="参与用户太多（9074），本轮未签成，稍后自动重试")
        if code in AUTH_FAIL_CODES or reply.status in (401, 403):
            return self._no_session(code if code in AUTH_FAIL_CODES else reply.status)
        return AdapterResult(result="failed", code=str(code), message=f"签到失败：code={code} {reply.error(120)}")

    def _balance(self) -> AdapterResult:
        reply = self.send("POST", self.host + ENTITLE_PATH, self._headers(), {"require_usage": True})
        points = _balance_points(reply) if reply.ok else None
        if points is None:
            return AdapterResult(result="failed", code=str(reply.status),
                                 message=f"余额查询失败（HTTP {reply.status}）")
        detail = {"points": points}
        summary = reply.dig("usage_summary")
        if isinstance(summary, dict):
            total, used = _int(summary.get("total_amount")), _int(summary.get("consumed_amount"))
            if total > 0:
                detail.update(total_points=total, used_points=used)
        packages = _packages(reply)
        if packages:
            detail["packages"] = packages
        detail["expiries"] = _expiry_groups(packages)
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             message="余额查询成功", detail=detail)

    def _refresh_manual(self) -> AdapterResult:
        if not self.refresh_token:
            return AdapterResult(result="failed", code="no_refresh_token",
                                 message="凭据里没有 refresh_token，无法续期；请用浏览器登录或从本机客户端重新导入")
        if self._refresh():
            return AdapterResult(result="ok", code="0", message="accessToken 已续期，新凭据已写回账号")
        if self._refresh_rejected:
            return AdapterResult(result="no_session", session_valid=False, code="refresh_rejected",
                                 message="服务端拒绝了 refreshToken，请用浏览器登录重新获取")
        return AdapterResult(result="failed", message="续期失败：服务端异常或网络不通，稍后可再试")
