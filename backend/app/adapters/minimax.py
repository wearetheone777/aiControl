"""MiniMax Code 每日签到适配器（签名 HTTP 接口，不需要浏览器）。

接口与签名来自公开实现 borncode-app/dsh-minimax-checkin（MIT）：
  GET  /minimax-cloud/api/v1/signin/status   今日面板（days 列表里今日 status=2 可领 / 3 已领）
  POST /minimax-cloud/api/v1/signin/claim    领取；claim_result=1 领到、2 今天已领过
登录态默认走 aiControl 自己的设备授权（logins/minimax.py：client mcode-public + PKCE，端点与行号见那边注释），
刷新走 OAuth2 的 refresh_token 端点（新令牌通过 credential_update 写回账号库），同一账号并发续期走进程内单飞。
旧的「从本机客户端导入登录态」通道已默认关闭（registry.local_import_opt_in + AICTRL_MINIMAX_LOCAL_IMPORT）：
MiniMax 的 refreshToken 是一次性的，客户端与 aiControl 各自续期会互相作废、把对方踢下线（2026-12-22 已真实发生）。

请求要带客户端同款签名头：
  x-timestamp  Unix 秒
  x-signature  md5(second + SIGNATURE_SALT + bodyText)   （GET 时 bodyText 为空串）
  yy           md5(encodeURIComponent(path?query) + "_" + bodyText + md5(String(timeMs)) + "ooui")
凭据 JSON：{"accessToken": "...", "refreshToken": "...", "expiresAtMs": 1797..., "edition": "cn"|"intl"}
"""
from __future__ import annotations

import hashlib
import sys
import time
import urllib.parse

from . import refresh_guard
from .base import AdapterResult, write_result_unknown
from .credentials import CredentialError, pick, timestamp
from .http import HttpAdapter, JsonClient, NetworkError, Reply

SIGNIN_PATH = "/minimax-cloud/api/v1/signin"
# 积分余额相关（2026-12-22 本机真实登录态实测）：会员摘要给总余额，明细接口给逐笔积分包（含到期时间）
SUMMARY_PATH = "/matrix/api/v1/commerce/get_membership_info"
CREDITS_PATH = "/minimax-cloud/api/v1/credit/details"
CREDIT_TYPES = {1: "购买", 2: "签到赠送"}
# 客户端与参考实现共用的静态签名常量
SIGNATURE_SALT = "I*7Cf%WZ#S&%1RlZJ&C2"
YY_SUFFIX = "ooui"
APP_VERSION = "3.1.14"
# 过期前多久先续期：MiniMax 的 accessToken 只有 12 小时（expires_in=43200），参考实现客户端默认提前 10 分钟。
# 余量设 30 分钟：既能赶在过期前换好，又不会每次探测/签到都轮换一次令牌（实测 12-17 新令牌只活到次日 08:13）。
REFRESH_MARGIN = 30 * 60
API_BASE = {"cn": "https://agent.minimax.cn", "intl": "https://agent.minimax.io"}
ACCOUNT_BASE = {"cn": "https://account.minimax.cn", "intl": "https://account.minimax.io"}
TOKEN_PATH = "/oauth2/token"
TOKEN_CLIENT_ID = "mcode-public"
TOKEN_SCOPE = "agent.default"
TOKEN_AUDIENCE = "agent-backend"
USER_AGENT = "MiniMaxCode"
#: 平台账号身份接口：授权之后问一句「这个账号到底是哪一个」（realUserID / 登录名 / 邮箱）。
#: GET，签名与签到接口同一套（yy / x-signature），origin 也相同。
#: 协议只与公开实现 @magpie-community/opencode-minimax-auth 的 identity() 核对过，不复制代码。
IDENTITY_PATH = "/v1/api/user/info"
#: 身份字段的候选名：上游换过写法，逐个试；都取不到就当没有身份（不编造）
IDENTITY_ID_KEYS = ("realUserID", "real_user_id")
IDENTITY_NAME_KEYS = ("subUserName", "sub_user_name", "userName", "user_name", "name")
IDENTITY_MAIL_KEYS = ("userEmail", "user_email", "email", "userMail", "user_mail")


def local_import_enabled() -> bool:
    """旧的「从本机客户端导入」兜底通道是否被显式开启。默认关：MiniMax 现在用自己的设备授权令牌。

    开启后仍与客户端共用同一枚一次性 refreshToken（互踢风险由用户自己承担），并且只做只读同步、不代刷。
    """
    try:
        from . import local
        return local.minimax_local_import_enabled()
    except Exception:
        return False


# 每日面板里一天的状态
DAY_UPCOMING, DAY_CLAIMABLE, DAY_CLAIMED, DAY_DISABLED = 1, 2, 3, 4
# 领取结果
CLAIM_OK, CLAIM_ALREADY = 1, 2


def _md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def _os_name() -> str:
    if sys.platform == "win32":
        return "Windows"
    if sys.platform == "darwin":
        return "macOS"
    return "Linux"


def _timezone_offset() -> str:
    """本地时区偏移的秒数（UTC+8 → 28800），与客户端 `-60 * getTimezoneOffset()` 同口径。"""
    from datetime import datetime
    offset = datetime.now().astimezone().utcoffset()
    return str(int(offset.total_seconds())) if offset else "0"


def query_params(time_ms: int) -> dict[str, str]:
    """客户端每个请求都带的查询参数（顺序即发送顺序，签名按拼好的字符串算）。"""
    return {
        "device_platform": "web", "biz_id": "3", "app_id": "3001", "version_code": "22201",
        "unix": str(time_ms), "timezone_offset": _timezone_offset(), "is_desktop": "1",
        "desktop_version": APP_VERSION, "sys_language": "en", "lang": "en", "device_id": "0",
        "os_name": _os_name(), "browser_name": "Chrome", "user_id": "0",
        "screen_width": "1920", "screen_height": "1080", "client": "desktop",
    }


def signed_request(path: str, method: str, body_text: str, token: str,
                   time_ms: int | None = None, params: dict | None = None) -> tuple[str, dict[str, str]]:
    """拼出带签名的 URL（相对路径 + 查询串 + 可选额外参数）和请求头。"""
    time_ms = int(time.time() * 1000) if time_ms is None else time_ms
    query = urllib.parse.urlencode(query_params(time_ms))
    if params:
        query += "&" + urllib.parse.urlencode(params)
    signed = f"{path}?{query}"
    second = time_ms // 1000
    # JS 的 encodeURIComponent 不转义 A-Z a-z 0-9 - _ . ! ~ * ' ( )
    encoded = urllib.parse.quote(signed, safe="-_.!~*'()")
    headers = {
        "accept": "application/json",
        "content-type": "application/json",
        "authorization": f"Bearer {token}",
        "x-timestamp": str(second),
        "x-signature": _md5(f"{second}{SIGNATURE_SALT}{body_text}"),
        "yy": _md5(f"{encoded}_{body_text}{_md5(str(time_ms))}{YY_SUFFIX}"),
        "user-agent": USER_AGENT,
    }
    return signed, headers


def _identity_holder(body: dict) -> dict:
    """账号身份在响应里的位置：data.userInfo / data.user_info / userInfo / user_info / data。"""
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    for holder in (data.get("userInfo"), data.get("user_info"), body.get("userInfo"),
                   body.get("user_info"), data, body):
        if isinstance(holder, dict) and holder:
            return holder
    return {}


def parse_identity(body) -> dict:
    """从账号接口的响应里取出身份：{"uid", "label", "email"}。

    取不到就返回空 dict：宁可不落标识，也不编一个（平台没给的标识不能靠猜补齐）。
    """
    holder = _identity_holder(body if isinstance(body, dict) else {})
    ident = {"uid": pick(holder, *IDENTITY_ID_KEYS),
             "label": pick(holder, *IDENTITY_NAME_KEYS),
             "email": pick(holder, *IDENTITY_MAIL_KEYS)}
    return ident if any(ident.values()) else {}


def fetch_identity(access: str, edition: str = "cn", transport=None) -> dict:
    """问平台「这个账号是哪一个」：realUserID（uid）/ 登录名 / 邮箱。

    设备授权成功后用它把身份写进凭据（uid / username 都是既有字段），别名后面也靠它挂可辨识后缀。
    网络不通、接口结构变了、上游没给：都按「没有身份」处理（返回空 dict），绝不编造标识。
    """
    if not access:
        return {}
    base = API_BASE.get(edition if edition in API_BASE else "cn")
    signed, headers = signed_request(IDENTITY_PATH, "GET", "", access)
    try:
        reply = JsonClient(transport, timeout=20).request("GET", base + signed, headers)
    except NetworkError:
        return {}
    if not reply.ok or not isinstance(reply.dict, dict):
        return {}
    return parse_identity(reply.dict)


def _int(value) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(round(value))
    if isinstance(value, str) and value.strip():
        try:
            return int(round(float(value.strip())))
        except ValueError:
            return 0
    return 0


def _base_code(reply: Reply) -> int | None:
    """业务码在 base_resp.status_code；没有这个结构返回 None。"""
    body = reply.dict if isinstance(reply.dict, dict) else {}
    base = body.get("base_resp")
    if isinstance(base, dict) and base.get("status_code") is not None:
        try:
            return int(base.get("status_code"))
        except (TypeError, ValueError):
            return None
    return None


def _base_message(reply: Reply) -> str:
    body = reply.dict if isinstance(reply.dict, dict) else {}
    base = body.get("base_resp") if isinstance(body.get("base_resp"), dict) else {}
    return str(base.get("status_msg") or "").strip()


def _data(reply: Reply) -> dict:
    body = reply.dict if isinstance(reply.dict, dict) else {}
    data = body.get("data")
    return data if isinstance(data, dict) else {}


def _day_from_ms(value) -> str:
    """毫秒时间戳 → 日期（按 UTC+8，和积分包的 expire_at_ms 口径一致）；空 / 0 / 9999 年占位返回空串。"""
    try:
        ms = float(value)
    except (TypeError, ValueError):
        return ""
    if ms <= 0:
        return ""
    from datetime import datetime, timedelta, timezone
    try:
        day = datetime.fromtimestamp(ms / 1000.0, timezone(timedelta(hours=8))).date()
    except (OverflowError, OSError, ValueError):
        return ""
    return "" if day.year >= 9000 else day.isoformat()


def _expiry_groups(packages: list[dict]) -> list[dict]:
    """把未用完的积分包按到期日合并（和百度搭子 / Trae / 会话额度站同一口径）。"""
    groups: dict[str, float] = {}
    for p in packages:
        day, left = p.get("expire_at"), p.get("left") or 0
        if day and left > 0:
            groups[day] = groups.get(day, 0.0) + float(left)
    return [{"expire_at": d, "points": int(round(v))} for d, v in sorted(groups.items()) if int(round(v)) > 0]


def normalize_panel(data: dict) -> dict:
    """把 signin/status 的 data 整理成面板：今天是否已领、有没有可领的、连登天数。"""
    days = [d for d in (data.get("days") or []) if isinstance(d, dict)]
    days.sort(key=lambda d: _int(d.get("day_no")))
    today = next((d for d in days if d.get("is_today")), None)
    today_status = _int(today.get("status")) if today else 0
    claimed_today = today_status == DAY_CLAIMED
    claimable_now = any(_int(d.get("status")) == DAY_CLAIMABLE for d in days)
    # 连登：从今天（已领时）或昨天（可领时）往前数连续「已领」的天数
    streak = 0
    today_index = days.index(today) if today is not None else -1
    if today_index >= 0:
        index = today_index if today_status == DAY_CLAIMED else (today_index - 1 if today_status == DAY_CLAIMABLE else -1)
        while index >= 0 and _int(days[index].get("status")) == DAY_CLAIMED:
            streak += 1
            index -= 1
    return {"today": today, "claimed_today": claimed_today, "claimable_now": claimable_now, "streak": streak,
            "today_points": _int(today.get("points")) + _int(today.get("bonus_points")) if today else 0}


class MiniMaxAdapter(HttpAdapter):
    platform_key = "minimax"
    platform_name = "MiniMax"
    capabilities = ("probe", "checkin", "balance")

    def prepare(self) -> None:
        super().prepare()
        self.access = pick(self.cred, "accessToken", "access_token", "token")
        self.refresh_token = pick(self.cred, "refreshToken", "refresh_token")
        if not self.access:
            raise CredentialError("缺少 accessToken")
        edition = pick(self.cred, "edition", "region").lower()
        self.edition = "intl" if edition in ("intl", "en", "international") else "cn"
        self.expires_at = timestamp(self.cred.get("expiresAtMs") or self.cred.get("expiresAt"))
        self.endpoint = pick(self.cred, "apiBase", "endpoint") or API_BASE[self.edition]
        self.account_origin = pick(self.cred, "accountBase") or ACCOUNT_BASE[self.edition]
        self._session_dead = False
        self.auth_file = pick(self.cred, "authFile")
        # 旧导入通道默认关：关着的时候连客户端文件都不读（这里只是把开关状态记下来）。
        self.local_import = bool(self.auth_file) and local_import_enabled()
        if self.auth_file:
            # 客户端导入的凭据由客户端续期：即便兜底开关打开了也只读同步，绝不代刷
            # （共享的 refreshToken 是一次性的，两边都能续会互相作废：2026-12-22 后台代刷后客户端被清登录态）。
            self.allow_refresh = False
        self._refresh_key = refresh_guard.key_for(self.platform_key, getattr(self, "account_id", None),
                                                  self.credential)

    def _token_due(self) -> bool:
        return bool(self.expires_at) and time.time() + REFRESH_MARGIN > self.expires_at

    # ---- 签名请求
    def _call(self, method: str, path: str, body: dict | None = None, params: dict | None = None) -> Reply:
        body_text = "" if method == "GET" else "{}"
        signed, headers = signed_request(path, method, body_text, self.access, params=params)
        if method == "GET":
            return self.send("GET", self.endpoint + signed, headers)
        return self.send(method, self.endpoint + signed, headers, body if body is not None else {})

    def _signed(self, method: str, path: str, body: dict | None = None, params: dict | None = None) -> Reply:
        if method == "GET":
            return self._call(method, path, params=params)
        return self._call(method, path, body if body is not None else {}, params=params)

    def _refresh(self) -> bool:
        """用自己的 refreshToken 换新令牌（OAuth2，令牌会轮换）。失败区分会话失效与暂时性错误。

        同一账号并发 401 时走进程内单飞：只发一次续期请求，等待方复用同一结果。
        客户端导入的凭据（authFile）永不由这里续：那枚 refresh 与客户端共用，代刷就是互踢。
        """
        if pick(self.cred, "authFile"):
            return False
        if not self.allow_refresh or not self.refresh_token:
            return False
        outcome = refresh_guard.single_flight(self._refresh_key, self._refresh_remote, stale=self.refresh_token)
        return self._apply_refresh(outcome)

    def _refresh_remote(self) -> dict:
        form = {"grant_type": "refresh_token", "refresh_token": self.refresh_token,
                "client_id": TOKEN_CLIENT_ID, "scope": TOKEN_SCOPE, "audience": TOKEN_AUDIENCE}
        reply = self.send("POST", self.account_origin + TOKEN_PATH,
                          {"accept": "application/json", "content-type": "application/x-www-form-urlencoded"},
                          form=form)
        if reply.status in (400, 401, 403):
            code = str((reply.dict or {}).get("error") or "") if isinstance(reply.dict, dict) else ""
            return {"ok": False,
                    "session_dead": reply.status == 400 or code in ("invalid_grant", "invalid_token")}
        if not reply.ok or not isinstance(reply.dict, dict):
            return {"ok": False}
        access = str(reply.dict.get("access_token") or "").strip()
        refresh = str(reply.dict.get("refresh_token") or "").strip()
        if not access:
            return {"ok": False}
        expires_at = self.expires_at
        expires_in = _int(reply.dict.get("expires_in"))
        if expires_in > 0:
            expires_at = time.time() + expires_in
        return {"ok": True, "access": access, "refresh": refresh or self.refresh_token,
                "expires_at": expires_at}

    def _apply_refresh(self, outcome: dict) -> bool:
        if not outcome.get("ok"):
            if outcome.get("session_dead"):
                self._session_dead = True
            return False
        self.access = outcome["access"]
        self.refresh_token = outcome["refresh"]
        self.expires_at = outcome["expires_at"]
        expires_ms = int(self.expires_at * 1000) if self.expires_at else 0
        self.credential_update = {"accessToken": self.access, "refreshToken": self.refresh_token}
        if expires_ms:
            self.credential_update["expiresAtMs"] = expires_ms
        return True

    def _sync_from_client(self) -> bool:
        """旧导入通道（默认关）才会走这里：从 authFile 重读客户端已经续好的令牌（只读，不刷新、不轮换）。

        MiniMax Code 的 accessToken 只有 12 小时，客户端会持续续期并轮换 refreshToken，库里那份快照
        很快就会落后（401 invalid access token）。文件里带了和手头不一样的新令牌就采用它，
        并挂上 credential_update 让调用方写回账号库。开关关着时连文件都不打开。
        """
        if not self.local_import:
            return False
        auth_file = pick(self.cred, "authFile")
        if not auth_file:
            return False
        try:
            from pathlib import Path
            from . import local
            fresh = local.read_minimax(Path(auth_file))
        except Exception:
            return False
        access = str(fresh.get("accessToken") or "").strip()
        if not access or access == self.access:
            return False
        self.access = access
        refresh = str(fresh.get("refreshToken") or "").strip()
        if refresh:
            self.refresh_token = refresh
        expires = fresh.get("expiresAtMs") or fresh.get("expiresAt")
        if isinstance(expires, (int, float)) and not isinstance(expires, bool) and expires > 0:
            self.expires_at = float(expires) / 1000.0 if expires > 10 ** 11 else float(expires)
        update = {"accessToken": self.access, "refreshToken": self.refresh_token}
        expires_ms = int(self.expires_at * 1000) if self.expires_at else 0
        if expires_ms:
            update["expiresAtMs"] = expires_ms
        self.credential_update = update
        return True

    def _request_checked(self, method: str, path: str, body: dict | None = None,
                         params: dict | None = None, *, write: bool = False) -> tuple[Reply, AdapterResult | None]:
        """发一个签名请求；只读 GET/HEAD 401 续期后重试，写请求（POST）401 只续期不重发。

        write=True 表示会改变平台状态的写请求：5xx / 网络不确定时返回 write_result_unknown，
        不自动重试（平台侧可能已处理成功）。返回 (reply, 失败结果或 None)。
        """
        read_only = method.upper() in ("GET", "HEAD")
        try:
            reply = self._signed(method, path, body, params)
        except NetworkError as e:
            if write:
                return None, write_result_unknown("MiniMax 签到", writes=1,
                                                  detail={"network_error": str(e)[:120]})
            raise
        if read_only:
            if reply.status == 401 and self._recover_session():
                reply = self._signed(method, path, body, params)
        elif reply.status == 401:
            # 写请求已经发出：只续期并带回新凭据，不自动重发（避免重复领取）
            if self._recover_session():
                return reply, AdapterResult(
                    result="cooldown", code="auth_refreshed", retry_after=300,
                    message="签到请求被鉴权拒绝，已续期凭据但未自动重发写请求（避免重复领取），稍后自动复核")
        if reply.status == 401:
            return reply, self._reauth_required()
        if write and reply.status >= 500:
            return reply, write_result_unknown("MiniMax 签到", writes=1, detail={"http_status": reply.status},
                                               reason=f"HTTP {reply.status}")
        code = _base_code(reply)
        if code is not None and code != 0 and not _data(reply):
            message = _base_message(reply) or f"业务码 {code}"
            low = message.lower()
            if code in (1004, 1008, 1100) or "unauthorized" in low or "token" in low or "登录" in low:
                return reply, AdapterResult(result="no_session", session_valid=False, code=str(code),
                                            message=self._lost_message(f"MiniMax 登录态失效（{message}）"))
            return reply, AdapterResult(result="failed", code=str(code), message=f"MiniMax 接口拒绝：{message}")
        if reply.status >= 500 or reply.status == 429:
            return reply, AdapterResult(result="cooldown", code=str(reply.status), retry_after=300,
                                        message=f"MiniMax 服务端异常（HTTP {reply.status}），稍后自动重试")
        if not reply.ok and code is None:
            return reply, AdapterResult(result="failed", code=str(reply.status),
                                        message=f"MiniMax 接口失败（HTTP {reply.status}）")
        return reply, None

    def _recover_session(self) -> bool:
        """401 之后的恢复：先用自己那枚 refreshToken 续期；旧导入凭据只在兜底开关打开时做只读同步。

        绝不静默回退到「读客户端 auth.json」——那是互踢的根源。两条路都不通时由调用方给出
        「重新做设备授权」的恢复路径（_reauth_required）。
        """
        if pick(self.cred, "authFile"):
            return self._sync_from_client()          # 只读同步；开关关着时它直接返回 False
        if self.refresh_token and self._refresh():
            return True
        return False

    def _reauth_required(self) -> AdapterResult:
        """登录态没了：引导重新走设备授权，而不是去读客户端文件。"""
        return AdapterResult(result="no_session", session_valid=False, code="reauth_required",
                             message=self._lost_message("MiniMax 登录态失效"))

    def _lost_message(self, base: str) -> str:
        """丢了会话的文案：一律指向面板的「MiniMax 设备授权」，旧导入通道只作兜底说明。"""
        if pick(self.cred, "authFile"):
            return ("MiniMax 登录态已失效：旧的「从本机客户端导入」通道已默认停用"
                    "（与客户端共用一次性 refreshToken 会互踢），请重新做 MiniMax 设备授权")
        return f"{base}，请重新做 MiniMax 设备授权（aiControl 用自己的令牌，不读取客户端登录态）"

    def _status(self) -> tuple[dict | None, AdapterResult | None]:
        reply, failed = self._request_checked("GET", SIGNIN_PATH + "/status")
        if failed:
            return None, failed
        return normalize_panel(_data(reply)), None

    def _ensure_token(self) -> AdapterResult | None:
        """令牌快到（或已过）有效期：用自己的 refreshToken 续期；续期被拒就引导重新做设备授权。

        客户端导入的旧凭据不在这里续：那枚 refresh 与客户端共用，代刷就是互踢。
        """
        if not self._token_due():
            return None
        if self.auth_file and self._sync_from_client():
            return None
        if self._token_due() and not self.auth_file and self._refresh():
            return None
        if self._session_dead:
            return self._reauth_required()
        return None

    # ---- 四个动作
    def _probe(self) -> AdapterResult:
        failed = self._ensure_token()
        if failed:
            return failed
        panel, failed = self._status()
        if failed:
            return failed
        checked = panel["claimed_today"]
        return AdapterResult(result="ok", message=f"登录态正常，今日{'已' if checked else '未'}签到",
                             detail={"today_checked_in": checked, "streak": panel["streak"],
                                     "edition": self.edition, "today_points": panel["today_points"]})

    def _checkin(self) -> AdapterResult:
        failed = self._ensure_token()
        if failed:
            return failed
        panel, failed = self._status()
        if failed:
            return failed
        if panel["claimed_today"]:
            return AdapterResult(result="already", streak_days=panel["streak"], message="今日已签到")
        if not panel["claimable_now"]:
            return AdapterResult(result="failed", code="not_claimable", message="今天没有可领取的签到奖励")
        if self.dry_run:
            return AdapterResult(result="dry_run", message="dry_run：今日未签到，未发起领取")
        reply, failed = self._request_checked("POST", SIGNIN_PATH + "/claim", {}, write=True)
        if failed:
            return failed
        data = _data(reply)
        result_code = _int(data.get("claim_result"))
        if result_code == CLAIM_ALREADY:
            return AdapterResult(result="already", streak_days=panel["streak"] + 1, message="今日已签到")
        if result_code == CLAIM_OK:
            points = _int(data.get("points"))
            return AdapterResult(result="ok", gained_points=points, writes=1,
                                 streak_days=panel["streak"] + 1,
                                 message=f"签到成功 +{points} 积分" if points else "签到成功")
        # 没有 claim_result 的响应按服务端明确的业务码处理
        code = _base_code(reply)
        if code:
            return AdapterResult(result="failed", code=str(code), writes=1,
                                 message=f"签到失败：{_base_message(reply) or code}")
        return AdapterResult(result="failed", code="invalid_response", writes=1,
                             message="签到接口没有返回可确认的结果")

    def _balance(self) -> AdapterResult:
        """积分余额：会员摘要（总余额 + 购买 / 签到赠送拆分）+ 积分明细（逐包金额 / 到期日）。

        2026-12-22 本机真实登录态实测：
          POST /matrix/api/v1/commerce/get_membership_info {}
            → op_credit_summary.total_remaining_amount / purchased_remaining_amount / free_remaining_amount
          GET  /minimax-cloud/api/v1/credit/details?page_size=100
            → details[{credit_type(1 购买 / 2 签到赠送), granted_amount, remaining_amount, consumed_amount,
                       granted_at_ms, expire_at_ms}], total_count
        """
        failed = self._ensure_token()
        if failed:
            return failed
        summary_reply, failed = self._request_checked("POST", SUMMARY_PATH, {})
        if failed:
            return failed
        summary = summary_reply.dict if isinstance(summary_reply.body, dict) else {}
        credit = summary.get("op_credit_summary") if isinstance(summary.get("op_credit_summary"), dict) else {}

        def _num(value):
            if isinstance(value, bool) or value is None:
                return None
            try:
                number = float(str(value).strip())
            except (TypeError, ValueError):
                return None
            return number if number == number and number not in (float("inf"), float("-inf")) else None

        total = _num(credit.get("total_remaining_amount"))
        purchased = _num(credit.get("purchased_remaining_amount"))
        free = _num(credit.get("free_remaining_amount"))
        if total is None:
            total = _num(summary.get("opcredit_balance")) if summary.get("opcredit_balance") else None
        if total is None:
            total = _num(summary.get("total_remains_credit")) if summary.get("total_remains_credit") else None

        details_reply, details_failed = self._request_checked("GET", CREDITS_PATH, params={"page_size": 100})
        # 会员摘要已经给出真余额：积分明细只是附加信息（逐包金额 / 到期日）。明细接口偶发 5xx / 429 时
        # 不能把整次读余额判成失败——一个附加请求失败就让看板把真实余额显示成「未知」，代价太大。
        details_note = ""
        body: dict = {}
        if details_failed is not None:
            if total is None:                       # 摘要也没给：这次确实读不到余额，照实失败
                return details_failed
            details_note = " ".join(x for x in (str(details_failed.code or ""),
                                                str(details_failed.message or "")) if x)
            rows: list = []
        else:
            body = details_reply.dict if isinstance(details_reply.body, dict) else {}
            rows = body.get("details") if isinstance(body.get("details"), list) else []
        packages: list[dict] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            granted = _num(row.get("granted_amount")) or 0.0
            left = _num(row.get("remaining_amount")) or 0.0
            used = _num(row.get("consumed_amount")) or 0.0
            ctype = _int(row.get("credit_type"))
            packages.append({
                "total": round(granted, 3), "left": round(left, 3), "used": round(used, 3),
                "expire_at": _day_from_ms(row.get("expire_at_ms")), "start_at": _day_from_ms(row.get("granted_at_ms")),
                "package_type": CREDIT_TYPES.get(ctype, f"类型 {ctype}" if ctype else ""),
                "source": "MiniMax Code", "product": "", "unit": "积分",
                "status": "active" if left > 0 else "exhausted"})
        packages.sort(key=lambda p: (p["expire_at"] or "9999-12-31", p["start_at"] or ""))
        left_sum = sum(p["left"] for p in packages)
        granted_sum = sum(p["total"] for p in packages)
        used_sum = sum(p["used"] for p in packages)
        if total is None:
            if not packages and "details" not in body:
                return AdapterResult(result="failed", code="no_credits",
                                     message="MiniMax 积分响应里没有余额字段（上游结构可能变化）")
            total = left_sum
        points = int(round(total))
        exact = round(total, 3)
        expiries = _expiry_groups(packages)
        detail = {"points": points, "points_exact": exact, "total_points": round(granted_sum, 3),
                  "used_points": round(used_sum, 3), "unit": "积分", "packages": packages,
                  "expiries": expiries, "is_subscribed": bool(summary.get("has_token_plan")
                                                              or summary.get("subscription_type") not in (None, "none", ""))}
        if purchased is not None:
            detail["purchased_remaining"] = round(purchased, 3)
        if free is not None:
            detail["free_remaining"] = round(free, 3)
        message = f"余额查询成功：{exact:g} 积分"
        parts = []
        if purchased:
            parts.append(f"购买 {round(purchased, 3):g}")
        if free:
            parts.append(f"签到赠送 {round(free, 3):g}")
        if parts:
            message += "（" + " / ".join(parts) + "）"
        active = [p for p in packages if p["left"] > 0]
        if active:
            message += f"，{len(active)} 个未用完的积分包"
        if details_note:
            detail["details_error"] = details_note
            message += "（积分明细接口暂时不可用，只报总余额）"
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             message=message, detail=detail)

    def _refresh_manual(self) -> AdapterResult:
        if not self.refresh_token:
            return AdapterResult(result="failed", code="no_refresh_token", message="凭据里没有 refreshToken，无法续期")
        if self._refresh():
            return AdapterResult(result="ok", code="0", message="accessToken 已续期，新凭据已写回账号")
        if self._session_dead:
            return self._reauth_required()
        return AdapterResult(result="failed", message="续期失败：服务端暂时不可用，稍后再试")
