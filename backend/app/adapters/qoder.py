"""Qoder 每日 Credits 适配器：国内版与国际版是同一套接口，只差域名和登录态来源。

链路来自 88lin/workbuddy-auto-signin 的 qoder_signin.py 与 wallechfox/qoder-checkin（均为 MIT）：
GET 活动列表 → 对可领取（CLAIMABLE）的活动逐个 POST 领取 → 汇总到账数额。
活动每天 10:00（UTC+8）刷新、领取后 30 天有效、不能补领，所以"还没到点"和"活动没下发"
都不算终态，到点再查；只有当天很晚了仍然没有活动才记为 inactive。

凭据 JSON：
  {"token": "<accessToken>", "edition": "cn" | "intl", "refresh_token": "可选",
   "machine_id": "可选，登录态目录里的 auth.machine-id",
   "machine_token" / "machine_code" / "machine_type": "可选，本机客户端生成的设备风控标识",
   "machine_os": "可选，如 x86_64_windows", "hostname": "可选", "version": "可选"}
设备标识只用本机客户端已有的值，不生成。国际版每台设备每天只能领一个账号。
token 也支持 Qoder PAT（pt- 开头）：适配器自动兑换短期 job token 用于签到 / 余额，不写回凭据。
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta, timezone

from . import refresh_guard
from .base import AdapterResult, write_result_unknown
from .credentials import CredentialError, expiry_detail, jwt_exp, pick, timestamp
from .http import HttpAdapter, NetworkError

BASE_URLS = {"cn": "https://openapi.qoder.com.cn", "intl": "https://openapi.qoder.sh"}
CAMPAIGNS_PATH = "/sash/api/v1/me/campaigns"
USAGE_PATH = "/sash/api/v2/me/usage"
PLAN_PATH = "/api/v2/user/plan"
REFRESH_PATH = "/api/v1/deviceToken/refresh"
PAT_PREFIX = "pt-"
PAT_EXCHANGE_PATH = "/api/v1/jobToken/exchange"
# PAT → job token 的兑换头（模拟官方 qodercli；普通 JSON POST，不做 COSY 签名）
EXCHANGE_HEADERS = {"Content-Type": "application/json", "Accept": "application/json",
                    "User-Agent": "qodercli/1.0.0", "Cosy-Version": "1.0.0", "Cosy-ClientType": "5"}
BASE_HEADERS = {"Accept": "application/json", "User-Agent": "Qoder/claim", "Cosy-ClientType": "10"}
# 风控头：缺 Cosy-ClientType 服务端会返回空的活动列表；机器标识由本机已安装的客户端提供
_RISK_HEADERS = (("machine_token", "Cosy-MachineToken"), ("machine_code", "Cosy-MachineCode"),
                 ("machine_type", "Cosy-MachineType"), ("machine_id", "Cosy-MachineId"),
                 ("machine_os", "Cosy-MachineOS"), ("hostname", "Cosy-MachineHostname"),
                 ("version", "Cosy-Version"))
ELIGIBILITY_HINT = "每日 100 Credits 适用于试用期及个人付费订阅用户（国内版另支持有效会员卡）"
TZ_CN = timezone(timedelta(hours=8))
WINDOW_OPEN = (10, 5)          # 活动 10:00 刷新，留 5 分钟给服务端下发
LAST_RETRY_HOUR = 23           # 到这个点还没有活动，当天就按 inactive 收尾
DAY = 24 * 3600
_SAFE_ID = re.compile(r"^[A-Za-z0-9._~-]+$")


def _number(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


def _amount(campaign) -> float:
    benefit = campaign.get("benefit") if isinstance(campaign, dict) else None
    return _number(benefit.get("amount")) if isinstance(benefit, dict) else 0.0


def campaign_rows(payload) -> tuple[list | None, str]:
    """校验活动列表形状：返回 (活动数组, 错误说明)。非数组不算「没有活动」。"""
    if not isinstance(payload, dict):
        return None, "响应不是 JSON 对象"
    if "campaigns" not in payload:
        return None, "响应缺少 campaigns 字段（可能是错误页或接口变更）"
    rows = payload.get("campaigns")
    if not isinstance(rows, list):
        return None, f"campaigns 字段不是数组（实际为 {type(rows).__name__}）"
    return [c for c in rows if isinstance(c, dict)], ""


def _day(value) -> str:
    """秒级时间戳 → YYYY-MM-DD（UTC+8，和活动的开窗时刻同一口径）；不是数 / 非正数返回空串。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return ""
    try:
        return datetime.fromtimestamp(value, TZ_CN).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return ""


def _quota_packages(usage: dict) -> list[dict]:
    """F31 补：usage 里的 userQuota（套餐额度）/ addOnQuota（加量包）→ 统一积分包形状（和百度搭子同一套字段）。

    2026-12-20 真实返回：qoderUsage.userQuota {total, used, remaining, percentage, unit}，部分账号多一个
    addOnQuota（同形，另有 detailUrl）；单位 credits。全 0 的桶不算包。没有真正的到期日字段
    （expiresAt / refreshAt 是 9999 年那种"永久"值），expire_at 留空。
    """
    out = []
    for key, kind in (("userQuota", "user_quota"), ("addOnQuota", "addon_quota")):
        quota = usage.get(key) if isinstance(usage.get(key), dict) else None
        if not quota:
            continue
        total, used, left = (_number(quota.get("total")), _number(quota.get("used")),
                             _number(quota.get("remaining")))
        if total <= 0 and used <= 0 and left <= 0:
            continue
        out.append({"total": round(total, 2), "used": round(used, 2), "left": round(left, 2),
                    "expire_at": "", "start_at": "", "package_type": kind, "source": "",
                    "product": "", "unit": str(quota.get("unit") or "credits"),
                    "status": "active" if left > 0 else "exhausted"})
    return out


def plan_fields(payload) -> dict:
    """从 /api/v2/user/plan 响应里抽取套餐判断字段（落 detail 用，不含账号隐私）。"""
    if not isinstance(payload, dict):
        return {}
    out = {}
    for key, label in (("user_type", "user_type"), ("userType", "user_type"),
                       ("plan_tier_name", "plan_tier_name"), ("planTierName", "plan_tier_name"),
                       ("is_paid_plan", "is_paid_plan"), ("isPaidPlan", "is_paid_plan")):
        if label not in out and payload.get(key) is not None:
            out[label] = payload[key]
    return out


def plan_is_free(payload) -> bool | None:
    """Qoder 账号是否普通（免费）用户：True / 付费或试用 False / 判断不了 None。

    依据（2026-12-31 对国内版 Qoder 账号只读实测 GET /api/v2/user/plan，HTTP 200）：
      {"user_type": "personal_standard", "plan_tier_name": "Free", "is_paid_plan": false, ...}
    官方 2026-11-19 起每日 Credits 只给 Pro 试用与个人付费订阅用户，Free 套餐不再有领取资格。
    只对明确 Free / personal_standard 返回 True；响应缺字段时返回 None，交回原有活动流程判断，
    避免把付费或试用账号误跳过。
    """
    if not isinstance(payload, dict):
        return None
    paid = payload.get("is_paid_plan", payload.get("isPaidPlan"))
    tier = str(payload.get("plan_tier_name") or payload.get("planTierName") or "").strip().lower()
    user_type = str(payload.get("user_type") or payload.get("userType") or "").strip().lower()
    if paid is True:
        return False
    if tier == "free" or user_type == "personal_standard":
        return True
    if tier or user_type:
        return False
    return None


def _now_cn() -> datetime:
    return datetime.fromtimestamp(time.time(), TZ_CN)


def _seconds_until(hour: int, minute: int) -> int:
    """到今天（UTC+8）指定时刻还有多少秒；已过则返回 0。"""
    now = _now_cn()
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return max(int((target - now).total_seconds()), 0)


def _opens_at(hour: int, minute: int) -> str:
    """今天（UTC+8）指定时刻的绝对时间，落进 checkin_after：补跑按它排，不再靠"跑完 + N 秒"推算。"""
    now = _now_cn()
    # 落库和调度都用不带时区的本地时间（和 config.now / 记录里的时间一致），比较时不会撞上 tz-aware
    return now.replace(hour=hour, minute=minute, second=0, microsecond=0, tzinfo=None).isoformat(timespec="seconds")


def select_campaigns(payload, now: float) -> dict:
    """把活动列表分成：发币活动 / 进行中的 / 可领取的 / 本窗口已领的。"""
    rows = payload.get("campaigns") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        rows = []
    benefit = [c for c in rows if isinstance(c, dict) and c.get("actionType") == "CLAIM_BENEFIT"]
    active = []
    for c in benefit:
        start, end = c.get("startAt"), c.get("endAt")
        if isinstance(start, (int, float)) and now < start:
            continue
        if isinstance(end, (int, float)) and now >= end:
            continue
        active.append(c)
    return {
        "benefit": benefit,
        "active": active,
        "todo": [c for c in active if c.get("claimStatus") == "CLAIMABLE"],
        "claimed": [c for c in active if c.get("claimStatus") == "CLAIMED"],
    }


class QoderAdapter(HttpAdapter):
    platform_key = "qoder"
    platform_name = "Qoder"
    capabilities = ("probe", "checkin", "balance")

    def prepare(self) -> None:
        super().prepare()
        self.edition = pick(self.cred, "edition").lower() or "cn"
        if self.edition not in BASE_URLS:
            raise CredentialError("edition 只能是 cn 或 intl")
        self.token = pick(self.cred, "token", "accessToken", "access_token")
        self.refresh_token = pick(self.cred, "refresh_token", "refreshToken")
        if not self.token and not self.refresh_token:
            raise CredentialError("缺少 token（accessToken）")
        self.base = pick(self.cred, "base_url") or BASE_URLS[self.edition]
        # 浏览器登录拿到的是 dt- 开头的设备令牌（不是 JWT）：过期时间看凭据里记下的 expires_at
        self.expires_at = jwt_exp(self.token) or timestamp(self.cred.get("expires_at") or self.cred.get("expiresAt"))
        self.platform_name = "Qoder" if self.edition == "cn" else "Qoder 国际版"
        # F02 补：pt- 开头是 Qoder PAT，不能直接当 Bearer 用，先兑换成短期 job token（不写回凭据）
        self.pat = self.token.startswith(PAT_PREFIX)
        self.auth_token = self.token
        self.job_token = ""
        self.job_expires_at = 0.0
        self._plan_payload = None
        self._plan_loaded = False
        self._refresh_key = refresh_guard.key_for(self.platform_key, getattr(self, "account_id", None),
                                                  self.credential)

    def _exchange_pat(self) -> AdapterResult | None:
        """PAT 兑换 job token；成功返回 None，失败返回对应的结果（401 / 403 = PAT 无效，429 / 5xx = 冷却）。"""
        if not self.pat:
            return None
        if self.job_token and (not self.job_expires_at or self.job_expires_at > time.time() + 30):
            return None
        reply = self.send("POST", self.base + PAT_EXCHANGE_PATH, dict(EXCHANGE_HEADERS),
                          {"personal_token": self.token})
        token = pick(reply.dict, "token", "accessToken")
        if reply.ok and token:
            new_pat = pick(reply.dict, "personal_token", "personalToken")
            if new_pat and str(new_pat).strip():
                self.token = str(new_pat).strip()
                self.pat = self.token.startswith(PAT_PREFIX)
            self.job_token = token
            self.job_expires_at = jwt_exp(token) or timestamp(reply.dict.get("expires_at"))
            self.auth_token = token
            self.expires_at = self.job_expires_at or self.expires_at
            return None
        if reply.status in (401, 403):
            return AdapterResult(result="no_session", session_valid=False, code=str(reply.status),
                                 message=f"PAT 无效或已过期（HTTP {reply.status}），请重新生成 Qoder PAT 后更新凭据")
        if reply.status == 429 or reply.status >= 500:
            return AdapterResult(result="cooldown", code=str(reply.status), retry_after=60 if reply.status == 429 else 300,
                                 message=f"PAT 兑换暂时失败（HTTP {reply.status}），稍后自动重试")
        if reply.ok:
            return AdapterResult(result="failed", code="pat_exchange",
                                 message="PAT 兑换没有返回 job token（响应非 JSON 或缺 token）")
        return AdapterResult(result="failed", code="pat_exchange",
                             message=f"PAT 兑换失败：HTTP {reply.status} {reply.error(100)}")

    def _ensure_token(self) -> AdapterResult | None:
        """accessToken 已知过期或缺失时先续期；续不了就在发业务请求前短路。"""
        if self.pat:
            return None
        if not self.token:
            if self.refresh_token and self.allow_refresh and self._refresh():
                return None
            return AdapterResult(result="no_session", session_valid=False, code="no_credential",
                                 message="Qoder 凭据缺少 accessToken，且无法用 refresh_token 续期；请重新登录后更新凭据")
        if self.expires_at and self.expires_at <= time.time():
            if self.refresh_token and self.allow_refresh and self._refresh():
                return None
            return AdapterResult(result="no_session", session_valid=False, code="expired",
                                 message=f"Qoder accessToken 已过期（expires_at={int(self.expires_at)}），未发送请求；"
                                         "请打开对应版本的 Qoder 桌面端重新登录后更新凭据")
        return None

    def _headers(self) -> dict:
        headers = {**BASE_HEADERS, "Authorization": f"Bearer {self.auth_token}"}
        for key, name in _RISK_HEADERS:
            value = pick(self.cred, key)
            if value:
                headers[name] = value
        return headers

    def _refresh(self) -> bool:
        """用 refresh_token 换新令牌（令牌会轮换）；同一账号并发 401 走进程内单飞。"""
        if self.pat or not self.allow_refresh or not self.refresh_token:
            return False
        outcome = refresh_guard.single_flight(self._refresh_key, self._refresh_remote, stale=self.refresh_token)
        if not outcome.get("ok"):
            return False
        self.token = outcome["token"]
        self.auth_token = outcome["token"]
        self.refresh_token = outcome["refresh_token"]
        self.expires_at = jwt_exp(self.token)
        self.credential_update = {"token": self.token, "refresh_token": self.refresh_token}
        return True

    def _refresh_remote(self) -> dict:
        reply = self.send("POST", self.base + REFRESH_PATH, dict(BASE_HEADERS),
                          {"refresh_token": self.refresh_token})
        token = pick(reply.dict, "token", "accessToken", "access_token")
        if not (reply.ok and token):
            return {"ok": False}
        return {"ok": True, "token": token,
                "refresh_token": pick(reply.dict, "refreshToken", "refresh_token") or self.refresh_token}

    def _campaigns(self):
        return self.send("GET", self.base + CAMPAIGNS_PATH, self._headers())

    def _auth_error(self, reply) -> AdapterResult:
        if reply.status == 403:
            # 会话有效但被拒绝：多半是账号不符合活动资格
            return AdapterResult(result="inactive", code="403",
                                 message=f"服务端拒绝查询活动（HTTP 403）：{ELIGIBILITY_HINT}")
        return AdapterResult(result="no_session", session_valid=False, code=str(reply.status),
                             message=f"登录态失效（HTTP {reply.status}），请打开对应版本的 Qoder 桌面端重新登录后更新凭据")

    def _rate_limited(self, reply) -> AdapterResult:
        return AdapterResult(result="cooldown", code=str(reply.status), retry_after=60 if reply.status == 429 else 300,
                             message=f"服务端限流或异常（HTTP {reply.status}），稍后自动重试")

    def _fetch(self, allow_refresh: bool = True):
        """取活动列表，返回 (reply, failure)。

        PAT 先兑换 job token（失败直接返回 failure）；job token 过期被 401 时重兑换一次；
        普通 token 401 且有 refreshToken 时续期一次再取。
        """
        failure = self._exchange_pat()
        if failure is not None:
            return None, failure
        failure = self._ensure_token()
        if failure is not None:
            return None, failure
        reply = self._campaigns()
        if reply.status == 401:
            if self.pat:
                self.job_token = ""
                failure = self._exchange_pat()
                if failure is not None:
                    return None, failure
                reply = self._campaigns()
            elif allow_refresh and self.refresh_token and self._refresh():
                reply = self._campaigns()
        return reply, None

    def _load_plan(self):
        """读账号套餐（只读 GET /api/v2/user/plan），返回 (payload | None, failure | None)。

        必须在任何签到请求（活动列表 / 领取）之前调用：免费用户据此直接跳过。
        同一实例内复用结果，probe → balance → checkin 不会重复请求套餐接口。
        """
        if self._plan_loaded:
            return self._plan_payload, None
        failure = self._exchange_pat()
        if failure is not None:
            return None, failure
        failure = self._ensure_token()
        if failure is not None:
            return None, failure
        reply = self.send("GET", self.base + PLAN_PATH, self._headers())
        if reply.status == 401:
            if self.pat:
                self.job_token = ""
                failure = self._exchange_pat()
                if failure is not None:
                    return None, failure
                reply = self.send("GET", self.base + PLAN_PATH, self._headers())
            elif self.refresh_token and self.allow_refresh and self._refresh():
                reply = self.send("GET", self.base + PLAN_PATH, self._headers())
        if reply.status == 401:
            return None, self._auth_error(reply)
        if reply.status == 403:
            return None, AdapterResult(result="no_session", session_valid=False, code="403",
                                       message="Qoder 套餐接口拒绝访问（HTTP 403），请重新登录后更新凭据")
        if reply.status == 429 or reply.status >= 500:
            return None, self._rate_limited(reply)
        if reply.ok and isinstance(reply.body, dict):
            self._plan_payload = reply.body
            self._plan_loaded = True
            return self._plan_payload, None
        # 接口结构变化 / 4xx：判断不了套餐时不拦截，交回原有活动流程（宁可查活动也不误跳过付费账号）
        self._plan_loaded = True
        return None, None

    def _skip_free_plan(self, plan: dict) -> AdapterResult:
        """普通（免费）用户不触发签到：零写请求、非失败、不进补跑/重试队列。"""
        fields = plan_fields(plan)
        tier = str(fields.get("plan_tier_name") or "").strip()
        label = f"（{tier}）" if tier else ""
        return AdapterResult(result="skipped", code="free_plan",
                             message=f"Qoder 免费套餐{label}不适用每日签到，已跳过（未发起签到请求）",
                             detail={"plan": fields, "skipped": True})

    def _probe(self) -> AdapterResult:
        plan, failure = self._load_plan()
        if failure is not None:
            return failure
        if plan is not None and plan_is_free(plan):
            return AdapterResult(result="ok",
                                 message=f"登录态正常（{self.platform_name}，免费套餐，不参与每日签到）",
                                 detail={**expiry_detail(self.expires_at), "edition": self.edition,
                                         "plan": plan_fields(plan), "checkin_eligible": False})
        reply, failure = self._fetch()
        if failure is not None:
            return failure
        if reply.status in (401, 403):
            return self._auth_error(reply)
        if reply.ok and not isinstance(reply.body, dict):
            return AdapterResult(result="failed", code="bad_response",
                                 message=f"活动列表响应不是 JSON 对象（HTTP {reply.status}：{reply.error(100)}），"
                                         "可能是登录页/风控页，未当作正常数据")
        if not reply.ok:
            return AdapterResult(result="cooldown", code=str(reply.status), retry_after=300,
                                 message=f"活动列表查询失败（HTTP {reply.status} {reply.error(100)}），稍后自动重试")
        rows, shape_error = campaign_rows(reply.body)
        if shape_error:
            return AdapterResult(result="failed", code="bad_shape",
                                 message=f"活动列表响应格式异常：{shape_error}；未当作无活动处理")
        return AdapterResult(result="ok", message=f"登录态正常（{self.platform_name}）",
                             detail={**expiry_detail(self.expires_at), "edition": self.edition,
                                     "campaigns": len(rows)})

    def _nothing_to_claim(self, picked: dict) -> AdapterResult:
        """没有可领取的活动：区分"没到点 / 还没下发 / 今天确实没有"。"""
        hour = _now_cn().hour
        wait = _seconds_until(*WINDOW_OPEN)
        if wait:
            return AdapterResult(result="cooldown", code="not_open", retry_after=wait,
                                 checkin_after=_opens_at(*WINDOW_OPEN),
                                 message="每日 Credits 活动 10:00（UTC+8）刷新，到点再领")
        if hour < LAST_RETRY_HOUR:
            if picked["benefit"]:
                states = "、".join(f"{c.get('campaignKey') or c.get('campaignId')}={c.get('claimStatus')}"
                                  for c in picked["benefit"][:5])
                return AdapterResult(result="cooldown", code="pending", retry_after=1800,
                                     message=f"活动存在但当前不可领取（{states}），稍后再试")
            return AdapterResult(result="cooldown", code="not_delivered", retry_after=3600,
                                 message="活动列表里还没有可领取的 Credits（可能尚未下发），稍后再试")
        return AdapterResult(result="inactive", code="no_campaign",
                             message=f"今日没有可领取的 Credits 活动（未开放、已结束或账号不符合资格）。{ELIGIBILITY_HINT}")

    def _claim_all(self, todo: list) -> AdapterResult:
        total, keys, failures = 0.0, [], []
        for campaign in todo:
            campaign_id = str(campaign.get("campaignId") or "")
            key = str(campaign.get("campaignKey") or campaign_id or "?")
            if not _SAFE_ID.match(campaign_id):
                failures.append(f"{key}: 活动 ID 格式异常")
                continue
            claim_url = f"{self.base}{CAMPAIGNS_PATH}/{campaign_id}/claim"
            base_detail = {"campaigns": list(keys), "failures": list(failures), "campaign": key}
            try:
                reply = self.send("POST", claim_url, self._headers())
            except NetworkError as e:
                return write_result_unknown("Qoder 领取", writes=1,
                                            detail={**base_detail, "network_error": str(e)[:120]})
            if reply.status == 401:
                # 写请求已经发出：只续期 / 重兑换，不重发 claim（避免重复领取）
                if self.pat:
                    self.job_token = ""
                    failure = self._exchange_pat()
                    if failure is None:
                        self.credential_update = {**self.credential_update, "token": self.token,
                                                  "jobToken": self.job_token}
                        if self.job_expires_at:
                            self.credential_update["jobExpiresAt"] = int(self.job_expires_at)
                        return AdapterResult(
                            result="cooldown", code="auth_refreshed", retry_after=300,
                            message="领取请求被鉴权拒绝，已重新兑换 PAT job token，但未自动重发领取请求（避免重复领取），稍后自动复核",
                            detail=base_detail)
                    return failure
                if self.refresh_token and self.allow_refresh and self._refresh():
                    return AdapterResult(
                        result="cooldown", code="auth_refreshed", retry_after=300,
                        message="领取请求被鉴权拒绝，已续期凭据但未自动重发领取请求（避免重复领取），稍后自动复核",
                        detail=base_detail)
                return self._auth_error(reply)
            if reply.status == 403:
                return self._auth_error(reply)
            if reply.status == 429:
                failures.append(f"{key}: HTTP {reply.status}")
                continue
            if reply.status >= 500:
                return write_result_unknown("Qoder 领取", writes=1,
                                            detail={**base_detail, "http_status": reply.status},
                                            reason=f"HTTP {reply.status}")
            if reply.ok and not isinstance(reply.body, dict):
                failures.append(f"{key}: 响应不是 JSON 对象（可能是错误页）")
                continue
            data = reply.dict.get("data") if isinstance(reply.dict.get("data"), dict) else reply.dict
            if reply.ok and isinstance(data, dict) and data.get("status") == "CLAIMED":
                total += _amount(data) or _amount(campaign)
                keys.append(key)
            else:
                failures.append(f"{key}: {reply.error(100)}")
        gained = int(round(total))
        detail = {"campaigns": keys, "failures": failures}
        if failures and not keys:
            return AdapterResult(result="failed", code="claim_failed",
                                 message="领取失败：" + "；".join(failures), detail=detail)
        message = f"签到成功 +{gained} Credits" if gained else "签到成功"
        if keys:
            message += f"（{'、'.join(keys)}）"
        if failures:
            message += f"；另有 {len(failures)} 个活动领取失败"
        return AdapterResult(result="ok", gained_points=gained, message=message, detail=detail)

    def _checkin(self) -> AdapterResult:
        plan, failure = self._load_plan()
        if failure is not None:
            return failure
        if plan is not None and plan_is_free(plan):
            return self._skip_free_plan(plan)
        reply, failure = self._fetch()
        if failure is not None:
            return failure
        if reply.status in (401, 403):
            return self._auth_error(reply)
        if reply.status == 429 or reply.status >= 500:
            return self._rate_limited(reply)
        if reply.ok and not isinstance(reply.body, dict):
            return AdapterResult(result="failed", code="bad_response",
                                 message=f"活动列表响应不是 JSON 对象（HTTP {reply.status}：{reply.error(120)}），"
                                         "可能是登录页/风控页，未发起领取")
        if not reply.ok:
            return AdapterResult(result="failed", code=str(reply.status),
                                 message=f"查询活动失败：HTTP {reply.status} {reply.error(120)}")
        rows, shape_error = campaign_rows(reply.body)
        if shape_error:
            return AdapterResult(result="failed", code="bad_shape",
                                 message=f"活动列表响应格式异常：{shape_error}，未发起领取")
        picked = select_campaigns({"campaigns": rows}, time.time())
        if picked["todo"]:
            if self.dry_run:
                amount = int(round(sum(_amount(c) for c in picked["todo"])))
                return AdapterResult(result="dry_run", message=f"dry_run：可领取 {amount} Credits，未发起领取")
            claimed = self._claim_all(picked["todo"])
            if claimed.code == "auth_refreshed":
                return claimed          # 写请求已发出：已续期 / 重兑换，不再补余额
            return self._with_balance(claimed)
        if picked["claimed"]:
            return self._with_balance(AdapterResult(result="already", message="今日已领取 Credits"))
        return self._nothing_to_claim(picked)

    def _balance(self) -> AdapterResult:
        """F31 补：Qoder 的余额 / 额度来自 GET /sash/api/v2/me/usage 的 qoderUsage。

        余额 = userQuota.remaining + addOnQuota.remaining（套餐额度 + 加量包）；两个桶都作积分包
        放进 detail（全 0 的桶不算）。真实返回样例见 tests/test_adapters.py 的 QD_USAGE_*。
        """
        failure = self._exchange_pat()
        if failure is not None:
            return failure
        failure = self._ensure_token()
        if failure is not None:
            return failure
        reply = self.send("GET", self.base + USAGE_PATH, self._headers())
        if reply.status == 401 and self.pat:
            self.job_token = ""
            failure = self._exchange_pat()
            if failure is not None:
                return failure
            reply = self.send("GET", self.base + USAGE_PATH, self._headers())
        if reply.status in (401, 403):
            return self._auth_error(reply)
        if reply.status == 429 or reply.status >= 500:
            return self._rate_limited(reply)
        usage = reply.dig("qoderUsage") if reply.ok else None
        if not isinstance(usage, dict):
            return AdapterResult(result="failed", code=str(reply.status),
                                 message=f"余额查询失败（HTTP {reply.status} {reply.error(100)}）")
        packages = _quota_packages(usage)
        user = usage.get("userQuota") if isinstance(usage.get("userQuota"), dict) else {}
        addon = usage.get("addOnQuota") if isinstance(usage.get("addOnQuota"), dict) else {}
        points = int(round(_number(user.get("remaining")) + _number(addon.get("remaining"))))
        detail = {"points": points}
        if packages:
            detail.update(packages=packages,
                          total_points=round(sum(p["total"] or 0 for p in packages), 2),
                          used_points=round(sum(p["used"] or 0 for p in packages), 2))
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             message="余额查询成功", detail=detail)

    def campaigns(self) -> dict:
        """F06：活动档期（给面板账号详情看）——这次拿到的所有活动（含非 CLAIM_BENEFIT 的）的开始 / 结束 / 状态。

        只读：就是 checkin 用的那份活动列表（同一个 `/me/campaigns` 接口），不额外发写请求。
        today 是服务端按 UTC+8 算的「今天」（与起止日期 / active 同一口径），面板的档期月历拿它定当月与今日格。
        """
        try:
            self.prepare()
        except CredentialError as e:
            return {"ok": False, "supported": True, "error": f"凭据不可用：{e}"}
        reply, failure = self._fetch()
        if failure is not None:
            return {"ok": False, "supported": True, "error": failure.message}
        if reply.status in (401, 403):
            return {"ok": False, "supported": True, "error": self._auth_error(reply).message}
        if reply.ok and not isinstance(reply.body, dict):
            return {"ok": False, "supported": True,
                    "error": f"活动列表响应不是 JSON 对象（HTTP {reply.status}：{reply.error(100)}），"
                             "可能是登录页/风控页"}
        if not reply.ok:
            return {"ok": False, "supported": True,
                    "error": f"活动列表查询失败（HTTP {reply.status} {reply.error(100)}）"}
        rows_in, shape_error = campaign_rows(reply.body)
        if shape_error:
            return {"ok": False, "supported": True, "error": f"活动列表响应格式异常：{shape_error}"}
        now = time.time()
        rows = []
        for c in rows_in:
            if not isinstance(c, dict):
                continue
            start, end = c.get("startAt"), c.get("endAt")
            active = not ((isinstance(start, (int, float)) and now < start)
                          or (isinstance(end, (int, float)) and now >= end))
            rows.append({"key": str(c.get("campaignKey") or c.get("campaignId") or ""),
                         "action": str(c.get("actionType") or ""),
                         "status": str(c.get("claimStatus") or ""),
                         "start_at": _day(start), "end_at": _day(end),
                         "amount": int(round(_amount(c))), "active": active})
        rows.sort(key=lambda r: (r["start_at"] or "", r["end_at"] or ""))
        note = "每日 Credits 活动 10:00（UTC+8）刷新"
        if self.edition == "intl":
            note += "；国际版每台设备每天限领一个账号"
        return {"ok": True, "supported": True, "edition": self.edition, "today": _day(now),
                "campaigns": rows, "note": note}

    def _refresh_manual(self) -> AdapterResult:
        if self.pat:
            return AdapterResult(result="failed", code="pat_no_refresh",
                                 message="PAT 凭据不支持续期：job token 会自动兑换，PAT 失效时请重新生成并更新凭据")
        if not self.refresh_token:
            return AdapterResult(result="failed", code="no_refresh_token", message="凭据里没有 refresh_token，无法续期")
        if self._refresh():
            return AdapterResult(result="ok", code="0", message="token 已续期，新凭据已写回账号")
        return AdapterResult(result="no_session", session_valid=False,
                             message="续期失败：服务端拒绝了 refresh_token，请打开 Qoder 桌面端重新登录后更新凭据")
