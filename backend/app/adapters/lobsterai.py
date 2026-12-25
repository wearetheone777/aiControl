"""有道 LobsterAI 每日签到适配器。

链路来自 L0NE-6/LobsterAI-AutoCheckin（MIT）：
  查投放位（slot）→ 查活动上下文（今天领没领）→ 提交 check_in → 再查一次上下文，claimedToday 确实变了才算成功
accessToken 是约 30 天有效的 JWT；距过期不足 7 天时用 refreshToken 续期，服务端会一并换发新的 refreshToken。
签到活动按客户端版本号投放：版本号先问官方更新接口（进程内缓存 6 小时），问不到用兜底版本。
参考实现里没有余额接口，所以这里也不查余额，额度按本地流水记账。
凭据 JSON：{"accessToken": "...", "refreshToken": "可省略", "clientVersion": "可省略"}
  accessToken / refreshToken 是 JWT，可从桌面端登录态导入（local.read_lobsterai）；
  clientVersion 用来强制指定客户端版本号（更新接口连不上、活动又查不到时用）。
"""
from __future__ import annotations

import hashlib
import re
import time
import uuid
from urllib.parse import quote

from . import refresh_guard
from .base import AdapterResult, write_result_unknown
from .credentials import CredentialError, expiry_detail, jwt_exp, nested, pick
from .http import NETWORK_RETRY_AFTER, HttpAdapter, NetworkError, Reply

HOST = "https://lobsterai-server.youdao.com"
UPDATE_API = "https://api-overmind.youdao.com/openapi/get/luna/hardware/lobsterai/prod/update"
DEFAULT_VERSION = "2026.9.4"
VERSION_TTL = 6 * 3600          # 版本号缓存：取到后 6 小时内不再问
VERSION_FAIL_TTL = 600          # 没取到：10 分钟后再试
PLACEMENT = "desktop_sidebar"
REFRESH_PATH = "/api/auth/refresh"
REFRESH_THRESHOLD = 7 * 86400   # accessToken 距过期不足 7 天时先续期
# 签到响应里发放积分数的字段名（上游改过多次，逐个试）
CREDIT_KEYS = ("creditsGranted", "rewardCredits", "credits", "grantedCredits", "creditAmount")
_VERSION = re.compile(r"^\d+(\.\d+)*$")
_version_cache = {"value": "", "at": 0.0, "trusted": False}


class _ApiFailure(Exception):
    """接口没成功：带着翻好的 AdapterResult 冒泡到入口。"""

    def __init__(self, result: AdapterResult):
        super().__init__(result.message)
        self.result = result


def _valid_version(value) -> bool:
    return isinstance(value, str) and bool(_VERSION.match(value.strip()))


def _int(value) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _code_ok(body: dict) -> bool:
    """信封业务码零值口径（与 Reply.business_ok / F160 一致）：缺 code 按 0；空串/null/false/非零失败。"""
    if "code" not in body:
        return True
    code = body.get("code")
    if code is None or isinstance(code, bool):
        return False
    if isinstance(code, (int, float)):
        return code == 0
    if isinstance(code, str):
        return code.strip() in ("0", "00")
    return False


def _credits(data: dict) -> float:
    """签到响应里发放了多少积分；可能嵌在 result 里，找不到按 0 算。"""
    for key in CREDIT_KEYS:
        value = data.get(key)
        if isinstance(value, bool):
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if number > 0:
            return number
    inner = data.get("result")
    return _credits(inner) if isinstance(inner, dict) else 0.0


class _Activity:
    """投放位 + 活动上下文里和签到有关的状态。"""

    __slots__ = ("available", "slot_state", "code", "revision", "actions", "claimed_today", "streak",
                 "claimed_days", "total_days")

    def __init__(self):
        self.available = False
        self.slot_state = ""
        self.code = ""
        self.revision = 0
        self.actions: tuple[str, ...] = ()
        self.claimed_today = False
        self.streak = self.claimed_days = self.total_days = 0


class LobsterAiAdapter(HttpAdapter):
    platform_key = "youdao"
    platform_name = "有道 LobsterAI"
    capabilities = ("probe", "checkin")

    def prepare(self) -> None:
        super().prepare()
        auth = nested(self.cred, "auth")
        self.token = pick(auth, "accessToken", "access_token", "token")
        self.refresh_token = pick(auth, "refreshToken", "refresh_token")
        if not self.token:
            raise CredentialError("缺少 accessToken")
        self.expires_at = jwt_exp(self.token)
        # 同一个实例会被 probe / balance / checkin 各 prepare 一次：这次运行里续期过、或被拒过，就不再重复
        self._refreshed = getattr(self, "_refreshed", False)
        self._refresh_rejected = getattr(self, "_refresh_rejected", False)
        self._refresh_key = refresh_guard.key_for(self.platform_key, getattr(self, "account_id", None),
                                                  self.credential)
        self.version, self.version_trusted = self._version()
        # accessToken 距过期不足 7 天（或读不出过期时间）时先续期，免得签到发到一半登录态过期
        if self.refresh_token and self.expires_at - time.time() < REFRESH_THRESHOLD:
            self._refresh()

    # ---- 版本号与请求 -------------------------------------------------------
    def _version(self) -> tuple[str, bool]:
        """(客户端版本号, 是否可信)。可信 = 凭据里指定的，或从官方更新接口拿到的。"""
        forced = pick(self.cred, "clientVersion", "client_version")
        if _valid_version(forced):
            return forced, True
        now, cache = time.time(), _version_cache
        if cache["value"] and now - cache["at"] < (VERSION_TTL if cache["trusted"] else VERSION_FAIL_TTL):
            return cache["value"], cache["trusted"]
        value = ""
        try:
            reply = self.send("GET", UPDATE_API, {"Accept": "application/json"})
            data = reply.dict.get("data") if reply.ok else None
            raw = data.get("value") if isinstance(data, dict) else None
            value = str(raw.get("version") or "").strip() if isinstance(raw, dict) else ""
        except NetworkError:
            # 版本号只是辅助信息：更新接口不通不算签到失败，用兜底版本继续
            value = ""
        if _valid_version(value):
            cache.update(value=value, at=now, trusted=True)
            return value, True
        cache.update(value=cache["value"] or DEFAULT_VERSION, at=now, trusted=False)
        return cache["value"], False

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
                "Accept": "application/json", "User-Agent": f"LobsterAI/{self.version}"}

    def _request(self, method: str, path: str, body: dict | None) -> Reply:
        if body is None:
            return self.send(method, HOST + path, self._headers())
        return self.send(method, HOST + path, self._headers(), json_body=body)

    def _call(self, what: str, method: str, path: str, body: dict | None = None) -> dict:
        """统一出口：只读请求鉴权失败可续期重试；写请求已发出不重发；写请求网络不确定返回结果未知。"""
        read_only = method.upper() in ("GET", "HEAD")
        try:
            reply = self._request(method, path, body)
        except NetworkError as e:
            if read_only:
                raise
            raise _ApiFailure(write_result_unknown(what, writes=1, detail={"network_error": str(e)[:120]}))
        if reply.status in (401, 403):
            refreshed = self._refresh()
            if refreshed and method.upper() in ("GET", "HEAD"):
                reply = self._request(method, path, body)
            elif refreshed:
                # 写请求已经发出：只续期并带回新凭据，不自动重发（避免重复提交）
                raise _ApiFailure(AdapterResult(
                    result="cooldown", code="auth_refreshed", retry_after=NETWORK_RETRY_AFTER,
                    message=f"{what}请求被鉴权拒绝，已续期凭据但未自动重发写请求（避免重复提交），稍后由补跑复核"))
        if reply.status in (401, 403):
            raise _ApiFailure(self._no_session(reply.status, what))
        if reply.status == 429:
            raise _ApiFailure(AdapterResult(
                result="cooldown", code=str(reply.status), retry_after=NETWORK_RETRY_AFTER,
                message=f"{what}被限流（HTTP {reply.status}），稍后自动重试"))
        if reply.status >= 500:
            if read_only:
                raise _ApiFailure(AdapterResult(
                    result="cooldown", code=str(reply.status), retry_after=NETWORK_RETRY_AFTER,
                    message=f"{what}服务端异常（HTTP {reply.status}），稍后自动重试"))
            raise _ApiFailure(write_result_unknown(what, writes=1, detail={"http_status": reply.status},
                                                   reason=f"HTTP {reply.status}"))
        if not reply.ok:
            raise _ApiFailure(AdapterResult(result="failed", code=str(reply.status),
                                            message=f"{what}失败（HTTP {reply.status}：{reply.error()}）"))
        if not isinstance(reply.body, dict) or not reply.body:
            raise _ApiFailure(AdapterResult(
                result="failed", code="bad_response",
                message=f"{what}响应不是有效的 JSON 对象（HTTP {reply.status}），可能是登录页或错误页"))
        if not _code_ok(reply.body):
            raw = reply.body.get("code")
            code = "bad_code" if raw is None or raw == "" or isinstance(raw, bool) else str(raw)
            raise _ApiFailure(AdapterResult(result="failed", code=code,
                                            message=f"{what}失败（code={raw}：{reply.error()}）"))
        data = reply.body.get("data")
        return data if isinstance(data, dict) else {}

    def _slot(self) -> dict:
        return self._call("查活动投放位", "GET",
                          f"/api/client-activities/slot?placement={PLACEMENT}&clientVersion={self.version}"
                          "&containerApiVersion=2&platform=win32")

    def _context(self, code: str, revision: int) -> tuple[int, dict, tuple[str, ...]]:
        """(配置版本, state, 可执行的动作)。上下文带回的配置版本更新，以它为准。"""
        data = self._call("查活动上下文", "GET",
                          f"/api/client-activities/{quote(code, safe='')}/context?configRevision={revision}")
        state = data.get("state") if isinstance(data.get("state"), dict) else {}
        actions = data.get("actions") if isinstance(data.get("actions"), list) else []
        return _int(data.get("configRevision")) or revision, state, tuple(str(a).strip().lower() for a in actions)

    def _activity(self) -> _Activity:
        """投放位 → 活动上下文。投放位不可用（活动没投放到这个账号 / 这个版本）时 available 为 False。"""
        act = _Activity()
        slot = self._slot()
        activity = slot.get("activity")
        act.slot_state = str(slot.get("slotState") or "")
        act.code = str(activity.get("activityCode") or "") if isinstance(activity, dict) else ""
        if act.slot_state != "available" or not act.code:
            return act
        act.available = True
        act.revision, state, act.actions = self._context(act.code, _int(activity.get("configRevision")))
        act.claimed_today = bool(state.get("claimedToday"))
        act.streak = _int(state.get("streakDays") or state.get("streak"))
        act.claimed_days = _int(state.get("claimedDays"))
        act.total_days = _int(state.get("totalDays"))
        return act

    # ---- 续期 ---------------------------------------------------------------
    def _refresh(self) -> bool:
        """用 refreshToken 换新的 accessToken 和 refreshToken；新凭据通过 credential_update 带回 runner。

        客户端正在登录这个账号时不做续期，避免与客户端抢轮换令牌；同一账号并发走进程内单飞。
        """
        if not self.allow_refresh or not self.refresh_token or self._refresh_rejected:
            return False
        # 只合并同一时刻的在途刷新（不启用 stale 复用：刷新失败后旧 refreshToken 仍须按服务端结果报错）
        outcome = refresh_guard.single_flight(self._refresh_key, self._refresh_remote)
        if not outcome.get("ok"):
            if outcome.get("rejected"):
                self._refresh_rejected = True
            return False
        self.token = outcome["accessToken"]
        self.refresh_token = outcome["refreshToken"]
        self.expires_at = outcome["expiresAt"]
        self._refreshed = True
        self.credential_update = {"accessToken": self.token, "refreshToken": self.refresh_token}
        return True

    def _refresh_remote(self) -> dict:
        """真正请求刷新端点；单飞保证同一账号只有一个线程执行这里。"""
        now_ms = str(int(time.time() * 1000))
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": f"LobsterAI/{self.version}"}
        reply = self.send("POST", HOST + REFRESH_PATH, headers, {
            "refreshToken": self.refresh_token, "firstKeyfrom": now_ms, "latestKeyfrom": now_ms,
            "version": "0.1.0", "uuid": str(uuid.uuid4())})
        body = reply.body if isinstance(reply.body, dict) and reply.body else None
        if reply.ok and body is not None and _code_ok(body):
            data = body.get("data") if isinstance(body.get("data"), dict) else {}
            token = str(data.get("accessToken") or "")
            if token:
                # 服务端没回新的 refreshToken 时沿用旧的
                return {"ok": True, "accessToken": token,
                        "refreshToken": str(data.get("refreshToken") or self.refresh_token),
                        "expiresAt": jwt_exp(token)}
            # 合法 JSON 成功信封却没给 token：按服务端明确拒绝处理
            return {"ok": False, "rejected": True}
        if reply.ok and body is not None:
            # 合法 JSON 但业务码非 0 / 缺 token：refreshToken 已失效，再试也不会成功
            return {"ok": False, "rejected": True}
        # 非 JSON 的 200 错误页属于畸形响应，不永久标记 refreshToken 被拒绝
        return {"ok": False, "rejected": False}

    def _refresh_manual(self) -> AdapterResult:
        if self._refreshed:
            return AdapterResult(result="ok", code="0", message="accessToken 已续期，新凭据已写回账号")
        if not self.refresh_token:
            return AdapterResult(result="failed", code="no_refresh_token",
                                 message="凭据里没有 refreshToken，无法续期；请重新导入 LobsterAI 桌面端的登录态")
        if self._refresh():
            return AdapterResult(result="ok", code="0", message="accessToken 已续期，新凭据已写回账号")
        if self._refresh_rejected:
            return AdapterResult(result="no_session", session_valid=False, code="refresh_rejected",
                                 message="服务端拒绝了 refreshToken，请重新登录 LobsterAI 后再导入登录态")
        return AdapterResult(result="failed", message="续期失败：服务端异常或网络不通，稍后可再试")

    def _no_session(self, code, what: str) -> AdapterResult:
        hint = "；自动续期被拒绝，请重新登录" if self._refresh_rejected else ""
        return AdapterResult(result="no_session", session_valid=False, code=str(code or ""),
                             message=f"登录态失效（{what}返回 HTTP {code}）{hint}，"
                                     "请重新登录 LobsterAI 后更新凭据")

    # ---- 动作 ---------------------------------------------------------------
    def _unavailable(self, act: _Activity) -> AdapterResult:
        """投放位里没有签到活动。版本号可信时这就是平台的真实状态；不可信时说不准，按失败留着以后重试。"""
        note = f"上游未投放签到活动（slotState={act.slot_state or '空'}，clientVersion={self.version}）"
        if not self.version_trusted:
            return AdapterResult(result="failed", code="client_version_unverified",
                                 message=note + "；客户端版本号没能从官方更新接口取到，说不准是活动没投放还是版本不对，"
                                                "稍后自动重试。也可以在凭据里填 clientVersion 指定版本号")
        return AdapterResult(result="inactive", message=note)

    def _probe(self) -> AdapterResult:
        try:
            act = self._activity()
        except _ApiFailure as e:
            return e.result
        if not act.available:
            return self._unavailable(act)
        # 续期被拒但 accessToken 还没到期：现在还能用，不过到期后就会断，提前说清楚
        note = "；自动续期被拒绝，请重新登录 LobsterAI 后更新凭据" if self._refresh_rejected else ""
        return AdapterResult(result="ok", streak_days=act.streak,
                             message=f"登录态正常，今日{'已' if act.claimed_today else '未'}签到{note}",
                             detail={**expiry_detail(self.expires_at), "today_checked_in": act.claimed_today,
                                     "refresh_rejected": self._refresh_rejected})

    def _checkin(self) -> AdapterResult:
        try:
            act = self._activity()
        except _ApiFailure as e:
            return e.result
        if not act.available:
            return self._unavailable(act)
        if act.claimed_today:
            return AdapterResult(result="already", streak_days=act.streak,
                                 message="今天已签到" + (f"（连登 {act.streak} 天）" if act.streak else ""))
        if "check_in" not in act.actions:
            return AdapterResult(result="inactive", message="今天的活动里没有签到动作，无需签到")
        if self.dry_run:
            return AdapterResult(result="dry_run", message="dry_run：今日未签到，未发起签到")

        path = f"/api/client-activities/{quote(act.code, safe='')}/actions/check_in"
        day = time.strftime("%Y-%m-%d")
        who = hashlib.sha256(self.credential.encode("utf-8")).hexdigest()[:16]
        idem = str(uuid.uuid5(uuid.NAMESPACE_URL, f"aicontrol:lobsterai:{who}:{day}:{act.code}"))
        try:
            data = self._call("签到", "POST", path, {"configRevision": act.revision,
                                                     "idempotencyKey": idem, "payload": {}})
        except _ApiFailure as e:
            # 写请求已发出：失败结果也要带回（之前这里没接住会抛到适配器外），并如实记一次写请求
            if not e.result.writes:
                e.result.writes = 1
            return e.result
        granted = _credits(data)
        # 复核：再查一次上下文，只有 claimedToday / claimedDays 确实变了才算签到成功
        confirmed, unverified, streak = granted > 0, False, act.streak
        try:
            _, state, _ = self._context(act.code, act.revision)
            confirmed = bool(state.get("claimedToday")) or _int(state.get("claimedDays")) > act.claimed_days
            streak = _int(state.get("streakDays") or state.get("streak")) or streak
            if _int(state.get("claimedDays")) > 0:
                act.claimed_days = _int(state.get("claimedDays"))
        except _ApiFailure:
            unverified = True
        if not confirmed:
            if unverified:
                return AdapterResult(result="cooldown", code="unconfirmed", writes=1, retry_after=NETWORK_RETRY_AFTER,
                                     message="签到请求已受理，但没能回读活动状态确认到账，稍后自动复核")
            # 回读成功但 claimedToday / claimedDays 都没变：平台未确认发放，不能当作「已签」终态跳过补跑
            return AdapterResult(result="cooldown", code="unconfirmed", writes=1, retry_after=120,
                                 message="签到请求已提交但未确认发放，稍后自动复核")

        got = int(round(granted))
        message = f"签到成功 +{got} 分" if got else "签到成功"
        if streak:
            message += f"（连登 {streak} 天）"
        remaining = act.total_days - act.claimed_days if act.total_days > 0 else 0
        if remaining > 0:
            message += f"，本期还剩 {remaining} 天"
        return AdapterResult(result="ok", gained_points=got, streak_days=streak, writes=1, message=message)
