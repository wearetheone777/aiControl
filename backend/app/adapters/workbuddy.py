"""WorkBuddy / CodeBuddy 每日签到与成长中心适配器。

签到链路来自 Maquer/workbuddy-checkin 与 88lin/workbuddy-auto-signin（均为 MIT）：
查状态 → 未签才领取 → 回查确认 → 查余额；accessToken 过期前用 refreshToken 续期并回写账号库。
国内版有每日签到；国际版（domain 是 workbuddy.ai）没有签到活动，签到返回 inactive，余额仍可查。

成长中心（任务领奖、Buddy 旅行、补登卡、连登兑换、开盲盒）的接口与判定来自
88lin/workbuddy-auto-signin 的 run_growth（MIT）：先查再做、每次运行里不可逆的动作只做一次、
状态认不出来就不动。代码为独立实现。错误分类（11140 账号受限、11-128 渠道拦截、企业号 403）
取自 L0NE-6/WorkBuddy-Daily 的公开源码，只采用接口与错误码这类事实。
参考实现里用小程序请求头的那条"多端任务"通道、以及消耗能量的"开 Buddy 盲盒"没有做。

凭据 JSON 与客户端 auth 文件同构，扁平或嵌套（auth / account）都认：
  {"accessToken": "...", "refreshToken": "...", "expiresAt": 0, "domain": "...",
   "uid": "...", "enterpriseId": "...", "nickname": "..."}

文件末尾的 WorkBuddyRpcAdapter 是同一条签到链路的另一条通道：请求不自己发，交给运行中的
WorkBuddy 客户端经它的本机 RPC（wbipc）代发，用的是客户端当前登录的账号，不接触任何凭据。
"""
from __future__ import annotations

import base64
import json
import math
import re
import time
import uuid
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qsl, quote, urlsplit

from ..channels import keys
from . import entries, refresh_guard
from .authfail import REVOKED, TRANSIENT
from .base import GROWTH_ITEMS, UNSUPPORTED, AdapterResult, write_result_unknown
from .credentials import (CredentialError, expiry_detail, jwt_exp, jwt_uid, nested, pick,
                          session_owner_allows_refresh, session_owner_of, timestamp)
from .http import _NO_BODY, HttpAdapter, NetworkError, Reply, dig

CN_ENDPOINT = "https://copilot.tencent.com"
INTL_ENDPOINT = "https://www.workbuddy.ai"
STATUS_PATHS = ("/v2/billing/meter/checkin-activity-status", "/v2/billing/meter/checkin-status")
CLAIM_PATH = "/v2/billing/meter/daily-checkin"
RESOURCE_PATH = "/billing/meter/get-user-resource-summary"
REFRESH_PATH = "/v2/plugin/auth/token/refresh"
REFRESH_MARGIN = 5 * 24 * 3600     # 过期前 5 天就续期：服务端可能提前撤销旧 token
SESSION_DEAD_MARKERS = ("Offline user session not found", "12153")
CLIENT_UA = "CLI/2.63.2 CodeBuddy/2.63.2"
_IN_FLIGHT_MESSAGES = ("请求处理中", "请求处理中，请勿重复操作")
_ALREADY_MESSAGE = re.compile(
    r"^(?:您|你)?(?:今日|今天)?(?:已经|已)(?:签到(?:过)?|签过|打卡(?:过)?)(?:了)?(?:$|[。！!，,；;\s])")
# 平台把请求整体拒掉的两种业务码
RESTRICTED_CODE = 11140           # 账号受限（要同时带明确的受限文案；这个码也承载模型级限流）
CHANNEL_CODE = "11-128"           # 渠道指纹拦截：只接受官方客户端发出的请求
_RATE_WORDS = ("rate limit", "rate-limit", "too many requests", "usage limit", "请求过于频繁", "限流")
_RESTRICTED_WORDS = ("request illegal", "account restricted", "account is restricted",
                     "account has been restricted", "restricted account", "account illegal", "unusual activity",
                     "账号受限", "账号被限制", "账号存在异常行为", "账号异常", "账号非法", "账户受限",
                     "账户被限制", "账户异常", "已被限制使用")

# ---- 成长中心（88lin/workbuddy-auto-signin 的 run_growth）----
PACKAGES_PATH = "/v2/billing/meter/get-user-resource"   # F127 逐包积分构成（CN 实测可用）
PACKAGES_PATH_FALLBACK = "/billing/meter/get-user-resource"
GROWTH_BASE = "/v2/activity/growth"
LEVEL_TASKS_PATH = "/activity/growth/tasks"   # 等级任务在旧前缀下，没有 /v2；接口不存在的账号回 400 / 404
ACCEPT_BATCH = 20                              # 接单接口一批最多带 20 个任务码
# 多端任务的"小程序通道"：同一组接口，多带一个渠道头；账号没开这个通道时回 400/403/404（可选，跳过）
MINIPROGRAM_HEADERS = {"X-Client-Platform": "miniprogram"}
BANNER_PATH = "/v2/activity/workbuddy/banner"
PORTAL_TASKS_PATH = "/portal/activity/tasks"
DEFAULT_CAMPAIGN_CODES = ("campaign_reporter_2026",)
# 礼包与一次性补偿：(展示名, 查询状态的路径, 领取的路径)
GIFT_PATHS = (("新手礼包", "/billing/meter/check-gift-claimed", "/billing/meter/claim-gift"),
              ("补偿积分", "/billing/meter/compensation-status", "/billing/meter/claim-compensation"))
MAKEUP_MAX_PER_RUN = 1                         # 补登卡一轮最多用一张
# 平台时间戳是毫秒 epoch，面板按国内本地时间（+08:00）展示，不随部署机器时区漂移
_CN_TZ = timezone(timedelta(hours=8))
MAKEUP_ACTIVITY_START = date(2026, 6, 17)      # 补登活动的上线日，之前的日子不在可补范围内
# 连登兑换三档：(档位标识, /redeem/summary 的状态字段前缀, 展示名, 天数)。
# tier 传的是档位标识字符串；天数只在标识被判为不认识时用来再提交一次
REDEEM_TIERS = (("7d", "starter", "入门", 7), ("14d", "advanced", "进阶", 14), ("28d", "legendary", "巅峰", 28))
_REDEEM_REWARDS = {"7d": "+2 能量 +1 补登卡 +1 次抽奖", "14d": "+50 积分 +3 能量 +1 补登卡 +1 次抽奖",
                   "28d": "+150 积分 +5 能量 +1 补登卡 +1 次抽奖"}
_SAFE_CODE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")   # 任务码要拼进请求路径，只放行这类字符
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def config_now_text() -> str:
    from .. import config
    try:
        return config.now().isoformat(timespec="seconds")
    except Exception:
        return ""


def _task_code(task: dict) -> str:
    """任务码：国内版是 task_code，国际版用 code。"""
    return str(task.get("task_code") or task.get("code") or "")


def _num(value):
    """数值或数字字符串转 float；其余返回 None。国际版的 TotalCredits / credit 是字符串（"364.1200001"）。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _int(value) -> int:
    num = _num(value)
    return int(round(num)) if num is not None and math.isfinite(num) else 0


def _number(value) -> bool:
    num = _num(value)
    return num is not None and math.isfinite(num)


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _packages(body) -> list[dict]:
    """F31 补：resource-summary 的 data.Packages → 统一积分包形状（和百度搭子同一套渲染字段）。

    2026-12-20 真实返回：每个包有 PackageCode / CycleTotalCapacity / CycleRemainCapacity /
    CycleUsedCapacity / CycleFrozenCapacity / CapacityUnit / TotalCount，**没有到期日**（expire_at 留空，
    前端显示「—」），也没有类型名（package_type 留空）；包号放 product，单位放 unit（额外字段）。
    数值是浮点信用点，保留两位小数。
    """
    out = []
    for item in (body or []) if isinstance(body, list) else []:
        if not isinstance(item, dict):
            continue
        total, left, used = (_num(item.get("CycleTotalCapacity")), _num(item.get("CycleRemainCapacity")),
                             _num(item.get("CycleUsedCapacity")))
        frozen = _num(item.get("CycleFrozenCapacity"))
        if total is None and left is None and used is None:
            continue
        left = None if left is None else round(left, 2)
        out.append({
            "total": None if total is None else round(total, 2),
            "left": left,
            "used": None if used is None else round(used, 2),
            "frozen": None if frozen is None else round(frozen, 2),
            "expire_at": "", "start_at": "", "package_type": "", "source": "",
            "product": _text(item.get("PackageCode")),
            "unit": _text(item.get("CapacityUnit")),
            "status": "active" if (left or 0) > 0 else "exhausted",
        })
    out.sort(key=lambda p: -(p["left"] or 0))
    return out


# F31：resource-summary 的 data.CreditGroups 按 Kind 聚合，前端只展示三条腿：
#   今日 ← benefit（平台奖励积分：签到 / 任务 / 活动，逐笔到期）
#   长期 ← plan_base（套餐基础积分，按月周期重置）
#   赠送包 ← plan_bonus（套餐赠送积分）+ addon（购买 / 加量包）
# Kind 是服务端分组口径，与 data.Packages 没有逐条对应关系，不能拿来当逐包类型。
CREDIT_LEGS = (
    ("today", "今日", ("benefit",)),
    ("longterm", "长期", ("plan_base",)),
    ("gift", "赠送包", ("plan_bonus", "addon")),
)


def _credit_legs(groups) -> list[dict]:
    """resource-summary 的 data.CreditGroups → 今日 / 长期 / 赠送包三腿汇总。

    只认平台返回的 Kind；该腿一个分组都没有时数值留 None（未知，不填 0）。
    没有可识别的分组时返回 []，让老响应 / 无分组账号保持原样（只有逐包表格）。
    """
    if not isinstance(groups, list):
        return []
    buckets: dict[str, dict[str, float]] = {}
    for item in groups:
        if not isinstance(item, dict):
            continue
        kind = _text(item.get("Kind") or item.get("kind")).lower()
        total, left, used = (_num(item.get("CycleTotalCapacity")), _num(item.get("CycleRemainCapacity")),
                             _num(item.get("CycleUsedCapacity")))
        if total is None and left is None and used is None:
            continue
        for key, _name, kinds in CREDIT_LEGS:
            if kind in kinds:
                bucket = buckets.setdefault(key, {})
                for field, value in (("total", total), ("left", left), ("used", used)):
                    if value is not None and math.isfinite(value):
                        bucket[field] = bucket.get(field, 0.0) + value
                break
    if not buckets:
        return []
    out = []
    for key, name, kinds in CREDIT_LEGS:
        bucket = buckets.get(key) or {}
        out.append({"key": key, "name": name, "kinds": list(kinds),
                    **{field: (round(bucket[field], 2) if field in bucket else None)
                       for field in ("total", "left", "used")}})
    return out


def refusal_kind(reply) -> str:
    """"channel"（渠道指纹被拦）/ "restricted"（账号受限）/ ""。

    11140 这个码也承载模型级限流，所以必须同时带明确的受限文案才算账号受限；
    只读结构化的错误字段，不扫描整段响应正文。
    """
    message = " ".join(_text(dig(reply.body, key)) for key in ("msg", "message", "displayMsg", "displayTips")).lower()
    code = reply.business_code()
    if code == CHANNEL_CODE or any(m in message for m in ("unapproved channel", "illegal api invocation", "渠道限制")):
        return "channel"
    if code in (RESTRICTED_CODE, str(RESTRICTED_CODE)) and message:
        if any(m in message for m in _RATE_WORDS):
            return ""
        return "restricted" if any(m in message for m in _RESTRICTED_WORDS) else ""
    return ""


def refused(kind: str) -> AdapterResult:
    """渠道拦截和账号受限都是当天的终态：再试也不会过，反复触发还可能加重风控。"""
    if kind == "channel":
        return AdapterResult(result="channel_blocked", code=CHANNEL_CODE,
                             message="平台拦截了本次请求（11-128：只接受官方客户端发出的请求）；当天不再重试")
    return AdapterResult(result="restricted", code=str(RESTRICTED_CODE),
                         message="账号受限（11140）：请在 WorkBuddy 客户端里确认账号状态")


def enterprise_denied(reply) -> bool:
    """企业版账号没有个人成长体系：成长接口一律 403，签到接口回 400 code 10001「企业账号不支持该操作」。"""
    if reply.status == 403:
        return ("growth system" in reply.text or "personal user" in reply.text
                or ("成长" in reply.text and "个人" in reply.text))
    return (reply.status == 400 and reply.business_code() == 10001
            and ("企业" in reply.text or "enterprise" in reply.text.lower()))


def _client_token() -> str:
    """兑换、抽奖接口要求的防重放 token：服务端只拿它做幂等去重，缺了会直接 400。"""
    return f"u-{uuid.uuid4()}"


def makeup_candidates(streak_body, heat_body) -> list[str]:
    """从活跃日历里找出可以补登的日子：当月、今天之前、活动上线之后、活跃分为 0，且还没补过。最近的在前。

    /streak 的 makeup_dates 是已经补过的日子，不能当待办清单；真正的断点来自 /heatmap 里 score == 0 的日期。
    今天用 heatmap.today 里的服务端日期，免得本机时区把月初算错。日历缺项不当作 0 分，
    结构对不上就抛 ValueError——补登卡有限，不能靠猜去消耗。
    """
    def parse(value, what: str) -> date:
        if not isinstance(value, str) or not _DATE.match(value):
            raise ValueError(f"{what}格式无效")
        return date.fromisoformat(value)

    today = dig(heat_body, "today")
    if not isinstance(today, dict):
        raise ValueError("活跃日历缺少服务端日期")
    today = parse(today.get("date"), "服务端日期")
    launch = parse(dig(streak_body, "launch_date"), "活动上线日")
    streak = dig(streak_body, "streak")
    if not isinstance(streak, dict):
        raise ValueError("连登状态格式无效")
    made_up = streak.get("makeup_dates", [])
    if not isinstance(made_up, list):
        raise ValueError("已补登记录格式无效")
    made_up = {parse(value, "已补登日期") for value in made_up}
    cells = dig(heat_body, "cells")
    if not isinstance(cells, list):
        raise ValueError("活跃日历缺少日期列表")
    scores: dict[date, float] = {}
    for cell in cells:
        if not isinstance(cell, dict):
            raise ValueError("活跃日历记录格式无效")
        day, score = parse(cell.get("date"), "日历日期"), _num(cell.get("score"))
        if score is None or not math.isfinite(score) or score < 0:
            raise ValueError("活跃日历分数无效")
        if day in scores and scores[day] != score:
            raise ValueError("活跃日历同一日期的记录冲突")
        scores[day] = score
    start = max(today.replace(day=1), launch, MAKEUP_ACTIVITY_START)
    return sorted((day.isoformat() for day, score in scores.items()
                   if start <= day < today and score == 0 and day not in made_up), reverse=True)


def _auth_detail(reply, *, refresh_attempted: bool, revoked: bool = False) -> dict:
    """平台拒绝鉴权的证据（随签到记录 / 续期记录落库）：原文 + 分类 + 这次有没有发过续期请求。

    revoked=True 表示不看原文也按吊销记（12153 / Offline user session not found 这类服务端明确下线）。
    """
    info = reply.auth_error() if reply is not None else {}
    kind = REVOKED if (revoked or info.get("auth_failure") == REVOKED) else ""
    return {**info, "auth_failure": kind, "refresh_attempted": bool(refresh_attempted)}


def _auth_message(head: str, detail: dict) -> str:
    """「结论：平台原文」。原文只认 error / error_description 两段，没有就只给结论。"""
    parts = [str(detail.get(key) or "") for key in ("platform_error", "platform_error_description")]
    parts = [part for part in parts if part]
    return f"{head}：{' / '.join(parts)}" if parts else head


def _auth_refused(reply, code: str) -> AdapterResult:
    """动作路径（签到 / 查状态 / 测试连接 / 成长中心）被平台拒绝鉴权。

    这些路径从不发续期请求（独立会话硬约束，见 _status 的说明），所以文案只写「未尝试续期」——
    以前写「登录态失效且续期失败」是误报：一句续期请求都没发出去。平台原文说是吊销就写吊销；
    没说的不替平台下结论。原文随 detail 落进签到记录。
    """
    detail = _auth_detail(reply, refresh_attempted=False)
    head = "登录态被服务端吊销（未尝试续期）" if detail["auth_failure"] == REVOKED else "登录态失效（未尝试续期）"
    return AdapterResult(result="no_session", session_valid=False, code=code,
                         message=_auth_message(head, detail), detail=detail)


class _Stop(Exception):
    """内部控制流：登录失效、渠道拦截、账号受限、被服务端拒绝。当前子项记下 result，后面的子项不再执行。"""

    def __init__(self, result: AdapterResult):
        super().__init__(result.message)
        self.result = result


class WorkBuddyAdapter(HttpAdapter):
    platform_key = "workbuddy"
    platform_name = "WorkBuddy"
    capabilities = ("probe", "checkin", "balance", "claim", "growth")

    def prepare(self) -> None:
        super().prepare()
        # 嵌套对象里的同名字段优先，扁平字段作补充
        auth = {**self.cred, **nested(self.cred, "auth")}
        account = {**self.cred, **nested(self.cred, "account")}
        self.access = pick(auth, "accessToken", "access_token", "token")
        self.refresh_token = pick(auth, "refreshToken", "refresh_token")
        self.domain = pick(auth, "domain").lower()
        self.uid = pick(account, "uid", "userId")
        self.enterprise_id = pick(account, "enterpriseId")
        self.nickname = pick(account, "nickname", "name")
        if not self.access:
            raise CredentialError("缺少 accessToken")
        expires = auth.get("expiresAt")
        if isinstance(expires, (int, float)) and not isinstance(expires, bool) and expires > 0:
            # 本地导入的凭据里 expiresAt 是毫秒时间戳（客户端原样写进去的），
            # 不换算的话 expires_in_days 会变成两千万天，到期提醒永远不会触发
            self.expires_at = timestamp(expires)
        else:
            self.expires_at = jwt_exp(self.access)   # 凭据没写 expiresAt 时，从 JWT 的 exp 里读
        intl_domain = self.domain == "workbuddy.ai" or self.domain.endswith(".workbuddy.ai")
        self.intl = intl_domain or pick(self.cred, "edition") == "intl"
        edition = "intl" if self.intl else "cn"
        builtin = entries.entries_for("workbuddy", edition)
        self.entry_platform = "workbuddy"
        self.entry_edition = edition
        # 凭据里显式指定的入口优先（第一顺位），平台登记的主 / 备入口跟在后面
        self.endpoint = (pick(self.cred, "endpoint") or builtin[0]).rstrip("/")
        self.entry_bases = tuple(dict.fromkeys([self.endpoint, *builtin]))
        self._session_dead = False
        self._refresh_failure: dict = {}     # 最近一次续期失败的平台原文与分类（见 _refresh_remote）
        self._auth_file = pick(auth, "authFile")
        # 独立会话硬约束（防互踢）：白名单——只有 aiControl 自己创建的会话（session_owner=aiControl
        # 且无 externalSession / authFile）才允许刷新；外部导入 / 收编 / 客户端 auth 文件 / 老凭据
        # 一律只读复用，刷新只走 credential_service.refresh_account 唯一入口。
        self.session_owner = session_owner_of(self.cred)
        self._owner_allows_refresh = session_owner_allows_refresh(self.cred)
        if not self._owner_allows_refresh:
            self.allow_refresh = False
        self._refresh_key = refresh_guard.key_for(self.platform_key, getattr(self, "account_id", None),
                                                  self.credential)

    def _headers(self) -> dict:
        headers = {"Authorization": f"Bearer {self.access}", "Accept": "application/json",
                   "Content-Type": "application/json", "User-Agent": CLIENT_UA}
        if self.uid:
            headers["X-User-Id"] = self.uid
        if self.enterprise_id:
            headers["X-Enterprise-Id"] = self.enterprise_id
            headers["X-Tenant-Id"] = self.enterprise_id
        if self.domain:
            headers["X-Domain"] = self.domain
        return headers

    def _refresh(self) -> bool:
        """用 refreshToken 换新 accessToken。会话被服务端下线（12153）时记下，不再重试。

        客户端正在登录这个账号时不做续期：两边同时轮换会互相作废（§3.9）。
        同一账号并发 401 时走进程内单飞：只发一次续期请求，等待方复用同一结果。
        """
        if not self.allow_refresh or not self.refresh_token:
            return False
        outcome = refresh_guard.single_flight(self._refresh_key, self._refresh_remote, stale=self.refresh_token)
        return self._apply_refresh(outcome)

    def _refresh_remote(self) -> dict:
        headers = {"X-Refresh-Token": self.refresh_token, "X-Auth-Refresh-Source": "workbuddy",
                   "Accept": "application/json", "Content-Type": "application/json", "User-Agent": CLIENT_UA}
        if self.enterprise_id:
            headers["X-Enterprise-Id"] = self.enterprise_id
        reply = self.send("POST", self.endpoint + REFRESH_PATH, headers, {})
        failure = reply.auth_error()
        if reply.status in (401, 403) or any(m in reply.text for m in SESSION_DEAD_MARKERS):
            return {"ok": False, "session_dead": True, "failure": {**failure, "auth_failure": REVOKED}}
        access = pick(reply.dict, "accessToken", "access_token", "token")
        if not (reply.ok and access):
            # 服务端没给新令牌：原文带吊销字样（invalid_grant / revoked…）才是被拒绝，再试只会更糟；
            # 5xx / 429 / 空回包是临时失败，稍后可以再试。两种都带着原文交给上层分类，不在这里混成一句「被拒绝」。
            kind = REVOKED if failure["auth_failure"] == REVOKED else TRANSIENT
            return {"ok": False, "failure": {**failure, "auth_failure": kind}}
        refresh = pick(reply.dict, "refreshToken", "refresh_token") or self.refresh_token
        domain = pick(reply.dict, "domain").lower() or self.domain
        expires_at = self.expires_at
        expires_in = _int(reply.dict.get("expiresIn"))
        if expires_in > 0:
            expires_at = time.time() + expires_in
        uid = self.uid or jwt_uid(access)
        update = {"accessToken": access, "refreshToken": refresh,
                  "domain": domain, "expiresAt": expires_at}
        if uid:
            update["uid"] = uid
        return {"ok": True, "access": access, "refresh": refresh, "domain": domain,
                "expires_at": expires_at, "uid": uid, "credential_update": update}

    def _apply_refresh(self, outcome: dict) -> bool:
        if not outcome.get("ok"):
            if outcome.get("session_dead"):
                self._session_dead = True
            self._refresh_failure = dict(outcome.get("failure") or {})
            return False
        self._refresh_failure = {}
        self.access = outcome["access"]
        self.refresh_token = outcome["refresh"]
        self.domain = outcome["domain"]
        self.expires_at = outcome["expires_at"]
        if outcome.get("uid"):
            self.uid = outcome["uid"]
        self.credential_update = dict(outcome["credential_update"])
        return True

    def _sync_from_client(self) -> bool:
        """借用本机 WorkBuddy 客户端当前账号的 accessToken（只读文件，不刷新、不轮换、不回写账号库）。

        独立会话原则：客户端持有并续期它自己那条会话；aiControl 只借用它的 access token 完成一次
        读/签到请求，不接管 refreshToken、不写 credential_update——否则账号库与客户端快照会共用
        同一条一次性 refreshToken，两边各续一次就会互相作废。
        """
        if not self.uid or not self._auth_file:
            return False
        if session_owner_allows_refresh(self.cred):
            return False          # aiControl 自己的会话只用自己的 refreshToken，不借客户端那条
        outcome = refresh_guard.single_flight(self._refresh_key + ":sync", self._sync_from_client_remote)
        if not outcome.get("ok"):
            return False
        self.access = outcome["access"]
        self.domain = outcome["domain"] or self.domain
        self.expires_at = outcome["expires_at"]
        return True

    def _sync_from_client_remote(self) -> dict:
        want_edition = "intl" if self.intl else "cn"
        best = None
        try:
            from pathlib import Path
            from . import local
            paths = [Path(self._auth_file)]
            try:
                for path in local.workbuddy_auth_files():
                    if path not in paths:
                        paths.append(path)
            except Exception:
                pass
            for path in paths:
                try:
                    fresh = local.read_workbuddy(path)
                except Exception:
                    continue
                if str(fresh.get("uid") or "") != self.uid:
                    continue
                if (fresh.get("edition") or "") != want_edition:
                    continue
                access = str(fresh.get("accessToken") or "").strip()
                expires = timestamp(fresh.get("expiresAt")) if fresh.get("expiresAt") else 0.0
                if not access or access == self.access:
                    continue
                if expires <= (self.expires_at or 0) + 30:
                    continue
                if best is None or expires > best[0]:
                    best = (expires, access, fresh, path)
        except Exception:
            return {"ok": False}
        if best is None:
            return {"ok": False}
        expires, access, fresh, path = best
        # 独立会话原则：只借用客户端当前的 accessToken 完成这一次请求，不拿它的 refreshToken、
        # 也不写 credential_update（否则账号库与客户端快照共用同一条一次性 refreshToken，
        # 两边各续一次就会互相吊销）。账号库自己的 refreshToken 保持原样。
        return {"ok": True, "access": access,
                "domain": str(fresh.get("domain") or "").lower() or self.domain,
                "expires_at": expires}

    def _token_due(self) -> bool:
        return bool(self.expires_at) and time.time() + REFRESH_MARGIN > self.expires_at

    def _status_once(self):
        """主端点不通再试备用端点。返回 (状态 dict | None, "auth" | "dead" | "channel" | "restricted" | "other" | None, reply)。"""
        last = None
        for path in STATUS_PATHS:
            reply = self.send("POST", self.endpoint + path, self._headers(), {})
            last = reply
            # 会话已被服务端下线、渠道拦截、账号受限：续期都救不回来，先于 401 判断，免得白发一次续期请求
            kind = "dead" if any(m in reply.text for m in SESSION_DEAD_MARKERS) else refusal_kind(reply)
            if kind:
                self._session_dead = kind == "dead"
                return None, kind, reply
            if reply.business_ok():
                status = self._normalize(reply.body)
                if status["today_checked_in"] is not None:
                    return status, None, reply
            if reply.status in (401, 403):
                return None, "auth", reply
        return None, "other", last

    @staticmethod
    def _normalize(body) -> dict:
        """字段可能放在 data 里也可能放在根上，snake_case 与 camelCase 都认。"""
        data = body.get("data") if isinstance(body.get("data"), dict) else {}

        def first(*keys):
            for source in (data, body):
                for key in keys:
                    if key in source and source[key] is not None:
                        return source[key]
            return None

        def flag(*keys):
            value = first(*keys)
            return None if value is None else bool(value)

        def text(*keys):
            value = first(*keys)
            return value.strip() if isinstance(value, str) else ""

        return {
            "active": flag("active", "Active"),
            "today_checked_in": flag("today_checked_in", "todayCheckedIn"),
            "streak_days": _int(first("streak_days", "streakDays")),
            "daily_credit": _int(first("daily_credit", "dailyCredit")),
            "today_credit": _int(first("today_credit", "todayCredit")),
            "total_credits": _int(first("total_credits", "totalCredits")),
            "activity_name": text("activity_name", "activityName"),
        }

    def _status(self):
        """查状态（只读）：鉴权失败只借客户端同账号的 accessToken 重试一次，绝不在动作里顺手续期。

        独立会话白名单（2026-12-25）：refresh 只走 credential_service.refresh_account 唯一入口，
        _status / _balance / _guard 不碰 refreshToken。
        """
        status, error, reply = self._status_once()
        if error == "auth" and self._sync_from_client():
            status, error, reply = self._status_once()
        return status, error, reply

    def _status_error(self, error: str | None, reply) -> AdapterResult | None:
        if error is None:
            return None
        if error == "dead":
            return AdapterResult(result="no_session", session_valid=False, code="12153",
                                 message=_auth_message("会话已失效（12153），需要重新登录 WorkBuddy 后更新凭据",
                                                       reply.auth_error() if reply else {}),
                                 detail=_auth_detail(reply, refresh_attempted=False, revoked=True))
        if error in ("channel", "restricted"):
            return refused(error)
        if error == "auth":
            return _auth_refused(reply, str(reply.status if reply else 401))
        return AdapterResult(result="cooldown", code=str(reply.status if reply else 0), retry_after=300,
                             message=f"签到状态查询失败（{reply.error() if reply else '无响应'}），稍后自动重试")

    def _probe(self) -> AdapterResult:
        if self._token_due():
            self._sync_from_client()
        status, error, reply = self._status()
        failed = self._status_error(error, reply)
        if failed:
            return failed
        checked = status["today_checked_in"]
        return AdapterResult(result="ok", message=f"登录态正常，今日{'已' if checked else '未'}签到",
                             detail={**expiry_detail(self.expires_at), "edition": "intl" if self.intl else "cn",
                                     "today_checked_in": checked, "today_credits": status["today_credit"]})

    def _checkin(self) -> AdapterResult:
        # 国际版（www.workbuddy.ai）同一组接口也有每日签到活动（2026-12-17 实测 active=true、daily_credit=25）；
        # 活动是否开启以状态接口的 active 为准，不再按版本一刀切。
        if self._token_due():
            self._sync_from_client()
        status, error, reply = self._status()
        failed = self._status_error(error, reply)
        if failed:
            return failed
        if status["today_checked_in"]:
            return self._with_balance(AdapterResult(result="already", streak_days=status["streak_days"],
                                                     message="今日已签到"))
        if status["active"] is False:
            return AdapterResult(result="inactive", message="签到活动未开启")
        if self.dry_run:
            return AdapterResult(result="dry_run", message="dry_run：今日未签到，未发起领取")

        try:
            reply = self.send("POST", self.endpoint + CLAIM_PATH, self._headers(), {})
            blocked = refusal_kind(reply)
            if not blocked and reply.status in (401, 403) and self._sync_from_client():
                # 写请求收口：401/403 只同步客户端新令牌，不重发领取（避免平台已处理后重复领取）
                return AdapterResult(result="cooldown", code="auth_refreshed", retry_after=300, writes=1,
                                     message="WorkBuddy 登录凭据已从客户端同步续期，但未自动重发签到领取（避免重复领取），稍后自动确认")
        except NetworkError as e:
            return write_result_unknown("WorkBuddy 签到领取", writes=1, detail={"network_error": str(e)[:120]})
        if blocked:
            # 渠道拦截、账号受限都早于"登录失效"判断：它们续期也救不回来，也不该把账号标成过期
            return refused(blocked)
        if reply.status in (401, 403) or any(m in reply.text for m in SESSION_DEAD_MARKERS):
            return AdapterResult(result="no_session", session_valid=False, code=str(reply.business_code() or reply.status),
                                 message="登录态失效，请重新登录 WorkBuddy 后更新凭据",
                                 detail=_auth_detail(reply, refresh_attempted=False))
        if enterprise_denied(reply):
            return AdapterResult(result="inactive", code="10001", message="企业版账号不支持每日签到")
        if reply.status == 429:
            message = str(reply.dict.get("msg") or "").strip()
            in_flight = message in _IN_FLIGHT_MESSAGES
            return AdapterResult(result="cooldown", code=str(reply.business_code() or reply.status), retry_after=60,
                                 message="领取正在处理中，稍后回查确认" if in_flight else "请求过于频繁（429），稍后自动重试")
        if reply.status >= 500:
            return write_result_unknown("WorkBuddy 签到领取", writes=1, detail={"http_status": reply.status},
                                        reason=f"HTTP {reply.status}")
        if not reply.business_ok():
            message = str(reply.dig("msg") or reply.dict.get("message") or "").strip()
            if _ALREADY_MESSAGE.match(message):
                return self._with_balance(AdapterResult(result="already", code=str(reply.business_code()),
                                                         message="今日已签到"))
            return AdapterResult(result="failed", code=str(reply.business_code()),
                                 message=f"领取失败：code={reply.business_code()} {reply.error(120)}")

        # 领取接口回了成功，以回查到的状态为准（和参考实现一致，避免把处理中记成已签）
        status, error, reply = self._status()
        if error or not status["today_checked_in"]:
            return AdapterResult(result="cooldown", code="unconfirmed", retry_after=120, writes=1,
                                 message="领取已提交，回查尚未确认到账，稍后自动确认")
        gained = status["today_credit"] or status["daily_credit"]
        # writes=1：领取是一个写请求，客户端代发和 CDP 通道也按同一个口径报
        return self._with_balance(AdapterResult(result="ok", gained_points=gained, streak_days=status["streak_days"],
                                                 writes=1, message="签到成功（已回查确认）"))

    def _balance(self) -> AdapterResult:
        reply = self.send("POST", self.endpoint + RESOURCE_PATH, self._headers(), {})
        raw = reply.dig("TotalCredits") if reply.business_ok() else None
        num = _num(raw)
        if num is None or not math.isfinite(num) or num < 0:
            return AdapterResult(result="failed", code=str(reply.business_code() or reply.status),
                                 message=f"余额查询失败（{reply.error(100)}）")
        points = int(round(num))
        packages = _packages(reply.dig("Packages")) if reply.business_ok() else []
        legs = _credit_legs(reply.dig("CreditGroups")) if reply.business_ok() else []
        detail = {"points": points, "is_subscribed": bool(reply.dig("IsPaidUser"))}
        if packages:
            detail.update(packages=packages,
                          total_points=round(sum(p["total"] or 0 for p in packages), 2),
                          used_points=round(sum(p["used"] or 0 for p in packages), 2))
        if legs:
            detail["credit_legs"] = legs
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             message="余额查询成功", detail=detail)

    def _refresh_manual(self) -> AdapterResult:
        if not self.allow_refresh or not session_owner_allows_refresh(self.cred):
            return AdapterResult(result="no_entry", code="renewal_not_ours",
                                 message="这份登录会话不归 aiControl 续期（外部导入 / 客户端会话只读不刷新），已跳过")
        if not self.refresh_token:
            return AdapterResult(result="failed", code="no_refresh_token", message="凭据里没有 refreshToken，无法续期")
        try:
            refreshed = self._refresh()
        except NetworkError as e:
            # 请求根本没送到：是临时失败、稍后可以再试，不能记成「服务端拒绝了 refreshToken」
            return AdapterResult(result="cooldown", code="network", retry_after=300,
                                 message="续期请求没有发出去（网络错误），稍后自动重试",
                                 detail={"auth_failure": TRANSIENT, "refresh_attempted": False,
                                         "network_error": str(e)[:120]})
        if refreshed:
            return AdapterResult(result="ok", code="0", message="accessToken 已续期，新凭据已写回账号")
        failure = dict(self._refresh_failure or {})
        if self._session_dead:
            return AdapterResult(result="no_session", session_valid=False, code="12153",
                                 message=_auth_message("会话已失效（12153），需要重新登录 WorkBuddy 后更新凭据", failure),
                                 detail={**failure, "auth_failure": REVOKED, "refresh_attempted": True})
        if failure.get("auth_failure") == REVOKED:
            # 服务端明确拒绝了这条会话：终态，不进重试队列（再试只会把整条会话族作废）
            message = _auth_message("续期被服务端拒绝", failure)
            message = ("续期被服务端拒绝；请重新登录 WorkBuddy 后更新凭据" if message == "续期被服务端拒绝"
                       else message + "；请重新登录 WorkBuddy 后更新凭据")
            return AdapterResult(result="no_session", session_valid=False,
                                 code=str(failure.get("platform_error") or failure.get("http_status") or "revoked"),
                                 message=message,
                                 detail={**failure, "auth_failure": REVOKED, "refresh_attempted": True})
        if failure.get("auth_failure") == TRANSIENT:
            return AdapterResult(result="cooldown", code="renew_transient", retry_after=300,
                                 message="续期暂时没成功（服务端临时错误），稍后自动重试",
                                 detail={**failure, "auth_failure": TRANSIENT, "refresh_attempted": True})
        return AdapterResult(result="failed", message="续期失败：服务端拒绝了 refreshToken，请重新登录后更新凭据",
                             detail={**failure, "refresh_attempted": True})

    # ------------------------------------------------------------------ 成长中心
    def claim(self, max_writes: int | None = None) -> AdapterResult:
        """只领任务奖励：不接新任务、不碰旅行和其余子项（给"领任务奖励"这个单独的动作用）。"""
        return self.growth({"tasks": "auto"}, max_writes, claim_only=True)["tasks"]

    def growth(self, items: dict[str, str], max_writes: int | None = None, claim_only: bool = False) -> dict[str, AdapterResult]:
        """逐项执行成长中心，每项一个结果。

        items 是 {子项: off | inspect | auto}：inspect 只发查询，auto 才发写请求；max_writes 限这次调用最多发多少个
        写请求（None 不限）。一项中途遇到登录失效 / 渠道拦截 / 账号受限 / 被服务端拒绝时，后面的子项记同一个结果、不再执行。
        dry_run 下全部按 inspect 跑。
        """
        wanted = [key for key in GROWTH_ITEMS if items.get(key, "off") != "off"]
        if not wanted:
            return {}
        try:
            self.prepare()
        except CredentialError as e:
            return {key: AdapterResult(result="failed", code="no_credential", message=f"凭据不可用：{e}")
                    for key in wanted}
        # 国际版（www.workbuddy.ai）与国内版共用 /v2/activity/growth/* 接口：任务列表字段是 code/status
        # （没有 task_code/accept_status），没有 Buddy 旅行（travel/status 返回空对象），礼包与补偿接口 404；
        # 其余子项按同一套逻辑跑，字段差异在解析处兼容。
        modes = {key: "inspect" if self.dry_run else items[key] for key in wanted}
        self._writes_left = 10 ** 9 if max_writes is None else max(0, int(max_writes))
        self.writes = 0
        out: dict[str, AdapterResult] = {}
        steps = {
            "tasks": lambda mode: self._task_rewards(mode, accept=not claim_only),
            "mp_tasks": lambda mode: self._mp_tasks(mode, accept=not claim_only),
            "activities": self._activities,
            "gifts": self._gifts,
            "travel": self._travel,
            "buddy_adopt": self._buddy_adopt,
            "buddy_box": self._buddy_box,
            "makeup_card": self._makeup,
            "streak_exchange": self._redeem,
            "blind_box": self._blind_box,
        }
        try:
            if self._token_due():
                self._sync_from_client()
            for key in wanted:
                out[key] = steps[key](modes[key])
            self._refresh_balance(out)
        except _Stop as stop:
            # 按 key 补齐未完成的子项，不能依赖 len(out) 切片（子项若先写部分结果或乱序写入会错位）
            done_keys = set(out)
            for key in wanted:
                if key not in done_keys:
                    out[key] = replace(stop.result)
        except NetworkError as e:
            done_keys = set(out)
            for key in wanted:
                if key not in done_keys:
                    out[key] = AdapterResult(result="cooldown", code="network", retry_after=300,
                                             message=f"网络不可达，稍后自动重试（{e}）")
        for res in out.values():
            res.attempts = max(self._requests, 1)
            if self.credential_update:
                res.detail.setdefault("credential_update", dict(self.credential_update))
            if self.dry_run and res.detail.get("actionable"):
                res.result = "dry_run"
                res.message = "dry_run：" + res.message.replace("（只查不做）", "，未发起写请求")
        return out

    def _refresh_balance(self, out: dict[str, AdapterResult]) -> None:
        """有积分到账时回读一次余额，挂到最后一个有到账的子项上；读不到不影响已经拿到的结论。"""
        gained = [res for res in out.values() if res.gained_points > 0]
        if not gained:
            return
        try:
            balance = self._balance()
        except NetworkError:
            return
        if balance.result == "ok":
            gained[-1].points_after = balance.points_after
            gained[-1].detail["points"] = balance.points_after

    # ---- 成长中心的请求骨架 ----
    def _g_call(self, method: str, path: str, body: dict | None = None, benign: tuple[int, ...] = (),
                extra_headers: dict | None = None, write: bool = False):
        """成长中心的一次请求。

        只读请求 401 且同步到客户端新令牌时重试；写请求（write=True）401 只同步不重发，返回
        cooldown/auth_refreshed 并终止本轮。写请求网络异常按结果未知处理（不自动重试）。
        之后仍然 401 / 403、渠道拦截、账号受限、会话被下线，都抛 _Stop 终止本轮；benign 里的状态码是
        调用方预料之中的，交给它判断。extra_headers 给小程序通道这类只多一个请求头的场景。
        """
        url = self.endpoint + path
        for _attempt in range(3):
            headers = self._headers()      # 续期后 accessToken 变了，每次都要重新拼请求头
            if extra_headers:
                headers.update(extra_headers)
            try:
                reply = self.send(method, url, headers, body) if body is not None else self.send(method, url, headers)
            except NetworkError as e:
                if write:
                    raise _Stop(write_result_unknown("WorkBuddy 成长中心写请求", writes=max(self._item_writes, 1),
                                                     detail={"network_error": str(e)[:120]})) from None
                raise
            if reply.status != 401:
                break
            if self._sync_from_client():
                if write:
                    raise _Stop(AdapterResult(result="cooldown", code="auth_refreshed", retry_after=300,
                                              writes=max(self._item_writes, 1),
                                              message="WorkBuddy 登录凭据已从客户端同步续期，未自动重发成长中心写请求（避免重复领取），稍后重试"))
                continue
            break
        if reply.status not in benign:
            self._g_check(reply)
        return reply

    def _g_check(self, reply) -> None:
        kind = "dead" if any(m in reply.text for m in SESSION_DEAD_MARKERS) else refusal_kind(reply)
        if kind:
            self._session_dead = kind == "dead"
            raise _Stop(self._status_error(kind, reply))
        if reply.status == 403 and enterprise_denied(reply):
            raise _Stop(AdapterResult(result="inactive", code="enterprise",
                                      message="企业版账号没有个人成长中心，成长中心不执行"))
        if reply.status in (401, 403):
            # 403 只说明这次操作被拒（权限或活动条件），不能据此判断登录过期；两种都终止本轮，等下一轮再试
            if reply.status == 401:
                raise _Stop(_auth_refused(reply, "401"))
            raise _Stop(AdapterResult(result="failed", code="403",
                                      message=f"服务端拒绝了本次操作（HTTP 403）：{reply.error(120)}"))

    def _g_write(self, path: str, body: dict, benign: tuple[int, ...] = (), extra_headers: dict | None = None):
        """发一个会改变平台状态的请求。今日写请求额度已用完时返回 None，不发请求。"""
        if self._writes_left <= 0:
            return None
        self._writes_left -= 1
        self.writes += 1
        self._item_writes += 1
        return self._g_call("POST", path, body, benign, extra_headers, write=True)

    @staticmethod
    def _failed(reply, label: str, write: bool = False) -> AdapterResult:
        """一个接口没成功：限流和服务端异常稍后重试，其余按失败（同一轮里不再重试这个写操作）。

        write=True 的写请求遇 5xx 时保留既有 cooldown 结果（测试锁定），但打上结果未知标记并提示确认；
        429 是平台明确限流，不算结果未知。
        """
        code = str(reply.business_code() or reply.status)
        if reply.status == 429 or reply.status >= 500:
            result = AdapterResult(result="cooldown", code=code, retry_after=60 if reply.status == 429 else 300,
                                   message=f"{label}失败（HTTP {reply.status}），稍后自动重试")
            if write and reply.status >= 500:
                result.detail.update(write_result="unknown", confirm_required=True)
                result.message += "；结果未知，请到平台确认"
            return result
        return AdapterResult(result="failed", code=code, message=f"{label}失败：{reply.error(120)}")

    def _capped(self) -> AdapterResult:
        return AdapterResult(result="cooldown", code="write_cap",
                             message="成长中心今日的写请求已达上限，其余操作明天继续")

    # ---- 子项内的记账 ----
    def _begin(self) -> None:
        self._gain, self._notes, self._failures = 0, [], []
        self._item_writes, self._done = 0, False

    def _note(self, text: str) -> None:
        self._notes.append(text)

    def _inspect(self, summary: str) -> AdapterResult:
        """有事情可做，但这一项是只查不做。"""
        return self._outcome(AdapterResult(result="already", message=f"{summary}（只查不做）", detail={"actionable": True}))

    def _outcome(self, result: AdapterResult) -> AdapterResult:
        """把这一项累计的到账积分、写请求数和明细挂到结果上，明细拼进 message。"""
        result.gained_points, result.writes = self._gain, self._item_writes
        result.detail.update(notes=list(self._notes), failures=list(self._failures))
        notes, more = self._notes[:6], max(0, len(self._notes) - 6)
        parts = ["；".join(notes) + (f" 等 {len(self._notes)} 项" if more else "")]
        if self._failures:
            parts.append(f"{len(self._failures)} 项没成功：" + "；".join(self._failures[:3]))
        tail = "；".join(p for p in parts if p)
        if tail:
            result.message += "：" + tail
        return result

    # ---- 任务领奖 ----
    @staticmethod
    def _status_of(task: dict) -> str:
        # 国际版任务列表用 status=available（只列出可做的任务，没有接单接口）；国内版用 accept_status
        return str(task.get("accept_status") or task.get("status") or "").lower()

    @classmethod
    def _claimable(cls, task: dict) -> bool:
        """已完成且未领。以 accept_status 为准；状态字段延迟翻转时看进度是否达标。"""
        status = cls._status_of(task)
        if task.get("locked") or task.get("claimed") or status in ("claimed", "locked"):
            return False
        progress = task.get("progress") if isinstance(task.get("progress"), dict) else {}
        target, current = _int(progress.get("target")), _int(progress.get("current"))
        return status == "completed" or (target > 0 and current >= target)

    def _take_reward(self, path: str, fallback_credit, title: str,
                     extra_headers: dict | None = None) -> AdapterResult | None:
        """领一份任务奖励。返回 None 表示领到了或本来就已领过；被限流 / 服务端异常 / 写请求额度用完时返回对应结果。"""
        reply = self._g_write(path, {}, extra_headers=extra_headers)
        if reply is None:
            return self._capped()
        if reply.status == 429 or reply.status >= 500:
            return self._failed(reply, f"领任务奖「{title}」", write=True)
        if not reply.business_ok() or not isinstance(reply.body, dict):
            self._failures.append(f"「{title}」{reply.error(100)}")
            return None
        self._done = True
        if reply.dig("already_claimed"):
            self._note(f"「{title}」已领过")
            return None
        credit = reply.dig("credit")
        got = _int(credit) if _number(credit) else _int(fallback_credit)
        self._gain += got
        self._note(f"「{title}」+{got} 积分")
        return None

    def _task_rewards(self, mode: str, accept: bool = True) -> AdapterResult:
        self._begin()
        # 国际版没有可用的接单接口（实测 tasks/accept 对列表里的 code 回 task not found），只领已完成任务的奖励
        accept = accept and not self.intl
        reply = self._g_call("GET", GROWTH_BASE + "/tasks")
        if not reply.business_ok():
            return self._failed(reply, "查任务列表")
        tasks = [t for t in (dig(reply.body, "tasks") or [])
                 if isinstance(t, dict) and _SAFE_CODE.match(_task_code(t))]
        titles = {_task_code(t): _text(t.get("title")) or _task_code(t) for t in tasks}
        rewards = [t for t in tasks if self._claimable(t)]
        fresh = [_task_code(t) for t in tasks if not t.get("locked") and self._status_of(t) == "not_accepted"]
        if mode != "auto":
            summary = f"可领任务奖 {len(rewards)} 项" if rewards else "没有可领的任务奖励"
            if accept and fresh:
                summary += f"，{len(fresh)} 项任务待接单"
            return self._inspect(summary) if rewards or (accept and fresh) else self._outcome(
                AdapterResult(result="already", message="没有可领的任务奖励"))

        # 先领奖（纯收益），再接单：写请求额度不够时至少把到手的奖励领掉
        for task in rewards:
            code, title = _task_code(task), titles[_task_code(task)]
            stopped = self._take_reward(f"{GROWTH_BASE}/tasks/{code}/claim", task.get("reward_credit"), title)
            if stopped:
                return self._outcome(stopped)
        # 等级任务：旧前缀下的另一份任务表，同样只补领已完成未领的
        levels = self._g_call("GET", LEVEL_TASKS_PATH, None, benign=(400, 404))
        if levels.business_ok() and isinstance(dig(levels.body, "tasks"), list):
            for task in dig(levels.body, "tasks"):
                if not isinstance(task, dict) or not self._claimable(task):
                    continue
                code = str(task.get("code") or task.get("task_code") or "")
                if not _SAFE_CODE.match(code):
                    continue
                stopped = self._take_reward(f"{LEVEL_TASKS_PATH}/{code}/claim",
                                            task.get("reward_credit"), _text(task.get("title")) or code)
                if stopped:
                    return self._outcome(stopped)
        if accept:
            for i in range(0, len(fresh), ACCEPT_BATCH):
                batch = fresh[i:i + ACCEPT_BATCH]
                reply = self._g_write(GROWTH_BASE + "/tasks/accept", {"task_codes": batch})
                if stopped := self._accept_result(reply, batch, titles):
                    return self._outcome(stopped)
        if self._failures and not self._notes:
            return self._outcome(AdapterResult(result="failed", code="claim_failed", message="任务领奖没有成功的项"))
        if not self._notes:
            return self._outcome(AdapterResult(result="already", message="没有可领的任务奖励"))
        return self._outcome(AdapterResult(result="ok", code="0", message="任务领奖完成"))

    def _accept_result(self, reply, batch: list[str], titles: dict) -> AdapterResult | None:
        """处理一次接单的响应；写请求额度用完时返回 write_cap。"""
        if reply is None:
            return self._capped()
        if reply.status == 429 or reply.status >= 500:
            return self._failed(reply, "接任务单", write=True)
        results = dig(reply.body, "results") if reply.business_ok() else None
        if not isinstance(results, list):
            results = [{"task_code": code, "status": "ok" if reply.business_ok() else "error"} for code in batch]
        accepted = [r.get("task_code") for r in results if isinstance(r, dict) and r.get("status") != "error"]
        if accepted:
            self._done = True
            self._note("接下任务 " + "、".join(f"「{titles.get(code, code)}」" for code in accepted))
        for row in results:
            if isinstance(row, dict) and row.get("status") == "error":
                self._failures.append(f"接任务「{titles.get(row.get('task_code'), row.get('task_code'))}」"
                                      f"{_text(row.get('message'))}")
        return None

    # ---- 小程序通道任务（多端任务） ----
    def _mp_tasks(self, mode: str, accept: bool = True) -> AdapterResult:
        """同一组任务接口多带 `X-Client-Platform: miniprogram`：部分任务只在这个渠道下发。
        账号没开这个通道时回 400/403/404，算本项不适用（inactive），不影响其余子项。"""
        self._begin()
        accept = accept and not self.intl
        reply = self._g_call("GET", GROWTH_BASE + "/tasks", None, benign=(400, 403, 404),
                             extra_headers=MINIPROGRAM_HEADERS)
        if reply.status in (400, 403, 404):
            return self._outcome(AdapterResult(result="inactive", code="mp_unavailable",
                                                message="小程序通道不可用（这个账号没有开放多端任务）"))
        if not reply.business_ok():
            return self._failed(reply, "查小程序任务列表")
        tasks = [t for t in (dig(reply.body, "tasks") or [])
                 if isinstance(t, dict) and _SAFE_CODE.match(_task_code(t))]
        titles = {_task_code(t): _text(t.get("title")) or _task_code(t) for t in tasks}
        rewards = [t for t in tasks if self._claimable(t)]
        fresh = [_task_code(t) for t in tasks if not t.get("locked") and self._status_of(t) == "not_accepted"]
        if mode != "auto":
            summary = f"小程序任务可领 {len(rewards)} 项" if rewards else "没有可领的小程序任务奖励"
            if accept and fresh:
                summary += f"，{len(fresh)} 项待接单"
            return self._inspect(summary) if rewards or (accept and fresh) else self._outcome(
                AdapterResult(result="already", message="没有可领的小程序任务奖励"))
        for task in rewards:
            code, title = _task_code(task), titles[_task_code(task)]
            stopped = self._take_reward(f"{GROWTH_BASE}/tasks/{code}/claim", task.get("reward_credit"), title,
                                        extra_headers=MINIPROGRAM_HEADERS)
            if stopped:
                return self._outcome(stopped)
        if accept:
            for i in range(0, len(fresh), ACCEPT_BATCH):
                batch = fresh[i:i + ACCEPT_BATCH]
                reply = self._g_write(GROWTH_BASE + "/tasks/accept", {"task_codes": batch},
                                      extra_headers=MINIPROGRAM_HEADERS)
                if stopped := self._accept_result(reply, batch, titles):
                    return self._outcome(stopped)
        if self._failures and not self._notes:
            return self._outcome(AdapterResult(result="failed", code="claim_failed", message="小程序任务领奖没有成功的项"))
        if not self._notes:
            return self._outcome(AdapterResult(result="already", message="没有可领的小程序任务奖励"))
        return self._outcome(AdapterResult(result="ok", code="0", message="小程序任务领奖完成"))

    # ---- 活动页任务（portal/activity） ----
    def _campaign_codes(self) -> list[str]:
        """这次要查的活动码：横幅里的 activity_id / 链接里的 activity_code + 默认活动码，去重保序。"""
        codes: list[str] = []

        def add(value):
            text = str(value or "").strip()
            if _SAFE_CODE.match(text) and text not in codes:
                codes.append(text)

        banner = self._g_call("GET", BANNER_PATH, None, benign=(400, 403, 404))
        if banner.business_ok() and isinstance(banner.body, dict):
            data = banner.body.get("data") if isinstance(banner.body.get("data"), dict) else {}
            add(data.get("activity_id"))
            action = data.get("action") if isinstance(data.get("action"), dict) else {}
            for key in ("url", "fallback_url"):
                link = action.get(key)
                if isinstance(link, str) and "activity_code=" in link:
                    query = parse_qsl(urlsplit(link).query)
                    for name, value in query:
                        if name == "activity_code":
                            add(value)
        for code in DEFAULT_CAMPAIGN_CODES:
            add(code)
        return codes

    def _activities(self, mode: str) -> AdapterResult:
        """活动页任务：只领已经完成且没入账的奖励，不伪造浏览/对话进度。走小程序渠道头。"""
        self._begin()
        codes = self._campaign_codes()
        if not codes:
            return self._outcome(AdapterResult(result="already", message="没有发现进行中的活动"))
        ready: list[dict] = []
        pending = 0
        for code in codes:
            quoted = quote(code, safe="")
            reply = self._g_call("GET", f"{PORTAL_TASKS_PATH}?activity_code={quoted}", None,
                                 benign=(400, 403, 404), extra_headers=MINIPROGRAM_HEADERS)
            if reply.status in (400, 403, 404) or not reply.business_ok():
                continue
            data = reply.body.get("data") if isinstance(reply.body, dict) and isinstance(reply.body.get("data"), dict) \
                else (reply.body if isinstance(reply.body, dict) else {})
            progress = {p.get("task_code"): p for p in (data.get("progress") or [])
                        if isinstance(p, dict) and p.get("task_code")}
            for task in (data.get("tasks") or []):
                if not isinstance(task, dict) or not task.get("enabled", 1):
                    continue
                tcode = str(task.get("task_code") or "")
                if not _SAFE_CODE.match(tcode):
                    continue
                row = progress.get(tcode) or {}
                if row.get("claimed_at"):
                    continue
                target = _int(task.get("target_count"))
                current = _int(row.get("progress"))
                if row.get("completed_at") or (target > 0 and current >= target):
                    ready.append({"campaign": code, "task_code": tcode,
                                  "title": _text(task.get("title")) or tcode,
                                  "reward": _int(task.get("reward_credit"))})
                else:
                    pending += 1
        if not ready:
            message = "没有已完成可领的活动奖励" + (f"（还有 {pending} 项未完成）" if pending else "")
            return self._outcome(AdapterResult(result="already", message=message))
        if mode != "auto":
            return self._inspect(f"可领活动奖励 {len(ready)} 项")
        for item in ready:
            code, tcode = quote(item["campaign"], safe=""), quote(item["task_code"], safe="")
            path = f"{PORTAL_TASKS_PATH}/{tcode}/claim?activity_code={code}"
            reply = self._g_write(path, {}, benign=(400, 403, 404), extra_headers=MINIPROGRAM_HEADERS)
            if reply is None:
                return self._outcome(self._capped())
            if reply.status == 429 or reply.status >= 500:
                return self._outcome(self._failed(reply, f"领活动奖励「{item['title']}」", write=True))
            if not reply.ok or not reply.business_ok():
                self._failures.append(f"「{item['title']}」{reply.error(100)}")
                continue
            self._done = True
            got = reply.dig("credit")
            gained = _int(got) if _number(got) else item["reward"]
            self._gain += gained
            self._note(f"领活动「{item['title']}」+{gained} 积分" if gained else f"领活动「{item['title']}」")
        if self._failures and not self._notes:
            return self._outcome(AdapterResult(result="failed", code="activity_failed", message="活动奖励没有领成功的项"))
        return self._outcome(AdapterResult(result="ok" if self._done else "already",
                                            message="活动奖励已领取" if self._done else "没有可领的活动奖励"))

    # ---- 礼包与一次性补偿 ----
    def _gifts(self, mode: str) -> AdapterResult:
        """新手礼包 / 补偿积分：先查状态（active 且未领），有可领的才发领取写请求。接口不存在时静默跳过。"""
        self._begin()
        available: list[tuple[str, str, int]] = []
        for label, status_path, claim_path in GIFT_PATHS:
            reply = self._g_call("POST", status_path, {}, benign=(400, 403, 404))
            if reply.status in (400, 403, 404) or not reply.business_ok():
                continue
            if reply.dig("active") is True and reply.dig("claimed") in (False, 0):
                credit = _int(reply.dig("credit_num"))
                if credit > 0:
                    available.append((label, claim_path, credit))
        if not available:
            return self._outcome(AdapterResult(result="already", message="没有可领的礼包或补偿"))
        if mode != "auto":
            return self._inspect("可领 " + "、".join(f"「{label}」" for label, _path, _credit in available))
        for label, claim_path, credit in available:
            reply = self._g_write(claim_path, {}, benign=(400, 403, 404))
            if reply is None:
                return self._outcome(self._capped())
            if reply.status == 429 or reply.status >= 500:
                return self._outcome(self._failed(reply, f"领{label}", write=True))
            if reply.status in (400, 403, 404) or not reply.ok:
                self._failures.append(f"「{label}」{reply.error(100)}")
                continue
            self._done = True
            got = reply.dig("credit")
            gained = _int(got) if _number(got) else credit
            self._gain += gained
            self._note(f"领{label} +{gained} 积分")
        if self._failures and not self._notes:
            return self._outcome(AdapterResult(result="failed", code="gift_failed", message="礼包没有领成功的项"))
        return self._outcome(AdapterResult(result="ok" if self._done else "already",
                                            message="礼包领取完成" if self._done else "没有可领的礼包或补偿"))

    # ---- 领养 Buddy ----
    def _first_buddy_state(self) -> tuple[bool | None, dict]:
        """只读预检：任务列表里的 first_buddy（首只 Buddy）是否已完成。

        参考实现（misakano7545/workbuddy2api-panel）给 travelAdopt 补的前置是行为上报 /v2/report；
        aiControl 不伪造任务进度（AGENTS.md 红线），所以这里只「先查再做」：任务列表明确说首只 Buddy
        还没完成时，后面的 agreement / first 两个写请求注定 400，直接不发。读不到列表（400/403/404、
        429、5xx、业务失败）、形状不认识、或者列表里根本没有这一项时返回 (None, {})，按老路直接尝试，不猜。
        """
        reply = self._g_call("GET", GROWTH_BASE + "/tasks", None, benign=(400, 403, 404))
        if reply.status in (400, 403, 404) or reply.status == 429 or reply.status >= 500 \
                or not reply.business_ok():
            return None, {}
        tasks = [t for t in (dig(reply.body, "tasks") or []) if isinstance(t, dict)]
        task = next((t for t in tasks if _task_code(t) == "first_buddy"), None)
        if task is None:
            return None, {}
        status = self._status_of(task)
        detail = {"task": "first_buddy", "status": status or "unknown"}
        progress = task.get("progress") if isinstance(task.get("progress"), dict) else {}
        current, target = _int(progress.get("current")), _int(progress.get("target"))
        if current or target:
            detail.update(current=current, target=target)
        if task.get("locked"):
            return False, detail
        # claimed 也算完成（奖励领过说明任务早做完了），只看 _claimable 会把已领误判成没完成
        if status == "claimed" or self._claimable(task):
            return True, detail
        return False, detail

    def _buddy_adopt(self, mode: str) -> AdapterResult:
        """还没有 Buddy 时同意协议并领养第一只（buddy/info → 首只 Buddy 任务预检 → agreement → first）。

        门槛：需要服务端认可 first_buddy 任务完成（参考实现靠对话活跃上报解锁，这里**不伪造上报**）；
        任务列表明确说首只 Buddy 还没完成时，记 already/threshold、不发领养写请求；预检判断不了时照旧
        发 agreement / first，上游回 HTTP 400「first_buddy task not completed yet」也同样记 already/threshold。
        """
        self._begin()
        info = self._g_call("GET", GROWTH_BASE + "/buddy/info")
        if not info.business_ok():
            return self._failed(info, "查 Buddy 档案")
        buddy = info.dig("buddy")
        if buddy not in (None, {}, []):
            name = buddy.get("name") if isinstance(buddy, dict) else str(buddy)
            return self._outcome(AdapterResult(result="already",
                                               message=f"已经有 Buddy 了（{name or '已领养'}）"))
        ready, threshold = self._first_buddy_state()
        if ready is False:
            return self._outcome(AdapterResult(
                result="already", code="threshold",
                message="领养门槛未达标（首只 Buddy 任务还没完成：先在官方客户端完成一次真实对话，"
                        "让服务端计分后才会开放），本轮跳过，不发起领养写请求",
                detail={"threshold": threshold, "source": "task_list"}))
        if mode != "auto":
            res = self._inspect("还没有 Buddy，可以同意协议并领养第一只")
            if ready:
                res.detail.update({"threshold": threshold, "source": "task_list"})
            return res
        agree = self._g_write(GROWTH_BASE + "/buddy/agreement", {"agree": True})
        if agree is None:
            return self._outcome(self._capped())
        if agree.status == 429 or agree.status >= 500:
            return self._outcome(self._failed(agree, "同意 Buddy 协议", write=True))
        first = self._g_write(GROWTH_BASE + "/buddy/first", {})
        if first is None:
            return self._outcome(self._capped())
        if first.status == 429 or first.status >= 500:
            return self._outcome(self._failed(first, "领养 Buddy", write=True))
        message = _text(first.dig("msg") or first.dig("message"))
        low = message.lower()
        if first.status == 400 and ("first_buddy" in low or "task not completed" in low):
            return self._outcome(AdapterResult(
                result="already", code="threshold",
                message="领养门槛未达标（需完成一次真实对话后才会开放），本轮跳过",
                detail={"threshold": {"task": "first_buddy", "status": str(first.business_code() or first.status)},
                        "source": "server"}))
        if not first.business_ok():
            return self._outcome(AdapterResult(
                result="failed", code=str(first.business_code() or first.status),
                message=f"领养 Buddy 失败：{message or first.error(100)}"))
        self._done = True
        credit = _num(first.dig("credit"))
        energy = _num(first.dig("energy"))
        if credit:
            self._gain += _int(credit)
        bits = [f"+{_int(credit)} 积分" if credit else "", f"+{_int(energy)} 能量" if energy else ""]
        self._note("领养 Buddy 成功" + (("（" + " ".join(b for b in bits if b) + "）") if any(bits) else ""))
        return self._outcome(AdapterResult(result="ok", message="领养 Buddy 完成"))

    # ---- Buddy 盲盒（能量开 Buddy） ----
    def _buddy_box(self, mode: str) -> AdapterResult:
        """用能量开 Buddy 盲盒：/buddy/quota 说够开就调 /buddy/open；一轮最多开一次（不可逆）。"""
        self._begin()
        quota = self._g_call("GET", GROWTH_BASE + "/buddy/quota")
        if not quota.business_ok():
            return self._failed(quota, "查 Buddy 能量")
        affordable = _int(quota.dig("affordable"))
        if affordable <= 0:
            return self._outcome(AdapterResult(result="already", message="能量还不够开 Buddy 盲盒"))
        max_open = _int(quota.dig("max_open_count")) or 1
        count = max(1, min(affordable, max_open, 1))       # 不可逆：一轮只开一个
        if mode != "auto":
            return self._inspect(f"能量够开 {min(affordable, max_open)} 个 Buddy 盲盒")
        opened = self._g_write(GROWTH_BASE + "/buddy/open", {"count": count, "client_token": _client_token()},
                               benign=(400,))
        if opened is None:
            return self._outcome(self._capped())
        if opened.status == 400 and self._no_chance(opened):
            return self._outcome(AdapterResult(result="already", message="能量已不够开 Buddy 盲盒"))
        self._g_check(opened)
        if opened.status == 429 or opened.status >= 500:
            return self._outcome(self._failed(opened, "开 Buddy 盲盒", write=True))
        if not opened.ok:
            return self._outcome(AdapterResult(
                result="failed", code=str(opened.business_code() or opened.status),
                message=f"开 Buddy 盲盒失败：{_text(opened.dig('msg')) or opened.error(100)}"))
        name = opened.dig("buddy") or opened.dig("name") or opened.dig("buddies")
        if isinstance(name, list):
            name = "、".join(str(x) for x in name if isinstance(x, str)) or "新 Buddy"
        if not isinstance(name, str) or not name.strip():
            name = "新 Buddy"
        self._done = True
        self._note(f"开 Buddy 盲盒获得：{name}")
        return self._outcome(AdapterResult(result="ok", message="开 Buddy 盲盒完成"))

    # ---- Buddy 旅行 ----
    @staticmethod
    def _travel_eta(reply) -> str:
        location = reply.dig("location")
        name = location.get("name") if isinstance(location, dict) else None
        text = f"Buddy 旅行中（{name if isinstance(name, str) and name else '?'})"
        arrive, now = reply.dig("arrive_at"), reply.dig("server_now")
        try:
            left = float(arrive) - float(now)
        except (TypeError, ValueError, OverflowError):
            return text
        if not math.isfinite(left):
            return text
        if left <= 0:
            return text + "，已到达待领取"
        minutes = int(round(left / 60))
        return text + (f"，约 {max(1, minutes)} 分钟后回" if minutes < 60 else f"，约 {left / 3600:.1f} 小时后回")

    def _travel(self, mode: str) -> AdapterResult:
        self._begin()
        reply = self._g_call("GET", GROWTH_BASE + "/buddy/travel/status")
        state = reply.dig("state")
        if not reply.business_ok():
            return self._failed(reply, "查旅行状态")
        if self.intl and state is None:
            return self._outcome(AdapterResult(result="inactive", code="no_travel",
                                                message="WorkBuddy 国际版没有 Buddy 旅行"))
        if state not in ("idle", "traveling", "arrived"):
            # 状态认不出来就不动 Buddy：派出会覆盖旅行记录
            return AdapterResult(result="failed", code="travel_state",
                                 message=f"旅行状态无法识别（{state!r}），本轮不派 Buddy")

        if state == "traveling":
            return self._outcome(AdapterResult(result="already", message=self._travel_eta(reply)))
        if state == "arrived":
            if mode != "auto":
                return self._inspect("Buddy 已带回礼物，可以领取")
            claim = self._g_write(GROWTH_BASE + "/buddy/travel/claim", {"record_id": reply.dig("record_id")})
            if claim is None:
                return self._outcome(self._capped())
            reward = claim.dig("reward_credit")
            if claim.business_ok() and _number(reward):
                self._done = True
                self._gain += _int(reward)
                self._note(f"领旅行礼物 +{_int(reward)} 积分")
                state = "idle"      # 确认领到之后才允许派出
            elif claim.status == 429 or claim.status >= 500:
                return self._outcome(self._failed(claim, "领旅行礼物", write=True))
            else:
                # 没领到就不派 Buddy，免得覆盖还没领的礼物
                return self._outcome(AdapterResult(
                    result="failed", code=str(claim.business_code() or claim.status),
                    message=f"领旅行礼物失败：{claim.error(100)}"))

        if state == "idle" and bool(reply.dig("daily_limit_reached")):
            self._note("今日旅行名额已用完")
        elif state == "idle":
            if mode != "auto":
                return self._inspect("Buddy 空闲，可以派出")
            config = self._g_call("GET", GROWTH_BASE + "/buddy/travel/config")
            if not config.business_ok():
                return self._outcome(self._failed(config, "查旅行配置"))
            locations = dig(config.body, "locations")
            first = locations[0] if isinstance(locations, list) and locations and isinstance(locations[0], dict) else None
            if not first or first.get("id") is None:
                return self._outcome(AdapterResult(result="failed", code="no_location",
                                                    message="旅行配置里没有可去的地点，本轮不派 Buddy"))
            depart = self._g_write(GROWTH_BASE + "/buddy/travel/depart", {"location_id": first["id"]}, benign=(403,))
            if depart is None:
                return self._outcome(self._capped())
            message = _text(depart.dig("msg"))
            if depart.status == 403 and message.lower() == "no active buddy":
                return self._outcome(AdapterResult(result="inactive", code="no_buddy",
                                                    message="还没有领养 Buddy：在 WorkBuddy 里领养一次之后才会自动派出"))
            self._g_check(depart)
            if depart.status == 429 or depart.status >= 500:
                return self._outcome(self._failed(depart, "派 Buddy", write=True))
            if not depart.business_ok():
                return self._outcome(AdapterResult(
                    result="failed", code=str(depart.business_code() or depart.status),
                    message=f"派 Buddy 失败：{depart.error(100)}"))
            location = depart.dig("location")
            name = location.get("name") if isinstance(location, dict) else None
            hours = depart.dig("duration_hours") or (location.get("duration_hours") if isinstance(location, dict) else None)
            self._done = True
            self._note(f"派 Buddy 去{name if isinstance(name, str) and name else '?'}"
                       + (f"（{hours} 小时后回）" if hours is not None else ""))
        return self._outcome(AdapterResult(result="ok" if self._done else "already",
                                            message="Buddy 旅行已处理" if self._done else "旅行无需处理"))

    # ---- 补登卡 ----
    def _makeup(self, mode: str) -> AdapterResult:
        self._begin()
        streak = self._g_call("GET", GROWTH_BASE + "/streak")
        if not streak.business_ok():
            return self._failed(streak, "查连登状态")
        cards_obj = dig(streak.body, "makeup_cards")   # 余额兼容 {"balance": 2} 与 2 两种形状
        cards = _int(cards_obj.get("balance")) if isinstance(cards_obj, dict) else _int(cards_obj)
        if cards <= 0:
            streak_days = dig(streak.body, "streak")
            days = _int(streak_days.get("days")) if isinstance(streak_days, dict) else 0
            return self._outcome(AdapterResult(result="already", message=f"没有补登卡（已连登 {days} 天）"))
        heat = self._g_call("GET", GROWTH_BASE + "/heatmap")
        if not heat.business_ok():
            return self._failed(heat, "查补登日历")
        try:
            dates = makeup_candidates(streak.body, heat.body)
        except ValueError as e:
            return self._outcome(AdapterResult(result="failed", code="makeup_data",
                                                message=f"补登数据异常，本轮不补登：{e}"))
        if not dates:
            return self._outcome(AdapterResult(result="already",
                                                message=f"本月没有需要补登的日子（补登卡 {cards} 张）"))
        if mode != "auto":
            return self._inspect(f"可补登 {len(dates)} 天（最近的是 {dates[0]}）")
        # 每轮最多用一张；最近的断点优先，好尽早恢复当前连登
        target = dates[0]
        used = self._g_write(GROWTH_BASE + "/makeup-cards/use", {"target_date": target}, benign=(400,))
        if used is None:
            return self._outcome(self._capped())
        message = _text(used.dig("msg"))
        if used.status == 400 and message.lower() == "date is not broken, no makeup needed":
            # 查询之后被客户端或另一轮补上了，属正常竞争
            return self._outcome(AdapterResult(result="already", message=f"{target} 已活跃或已补登，无需再补"))
        self._g_check(used)
        if not used.business_ok():
            return self._outcome(AdapterResult(
                result="failed", code=str(used.business_code() or used.status),
                message=f"补登 {target} 失败：{message or used.error(100)}"))
        left_obj = dig(used.body, "makeup_cards")
        left = cards - MAKEUP_MAX_PER_RUN
        if isinstance(left_obj, dict) and _number(left_obj.get("balance")):
            left = _int(left_obj["balance"])
        elif _number(left_obj):
            left = _int(left_obj)
        self._done = True
        self._note(f"补登 {target}（剩 {left} 张卡）" + (f"，另有 {len(dates) - 1} 天可补" if len(dates) > 1 else ""))
        return self._outcome(AdapterResult(result="ok", message="补登完成"))

    # ---- 连登兑换 ----
    @staticmethod
    def _reward_desc(body, tier: str) -> str:
        """兑换到的奖励：优先用服务端实发的 *_granted 字段，读不到才回落到官方文案。"""
        bits = []
        for key, unit in (("credit_granted", "积分"), ("energy_granted", "能量"),
                          ("cards_granted", "补登卡"), ("chances_granted", "次抽奖")):
            amount = _int(dig(body, key))
            if amount:
                bits.append(f"+{amount} {unit}")
        return "（" + " ".join(bits) + "）" if bits else f"（{_REDEEM_REWARDS.get(tier, '奖励已到账')}）"

    def _redeem(self, mode: str) -> AdapterResult:
        self._begin()
        reply = self._g_call("GET", GROWTH_BASE + "/redeem/summary")
        if not reply.business_ok():
            return self._failed(reply, "查连登兑换")
        labels = {"claimed": "已兑换", "locked": "未解锁"}
        open_tiers = []
        for tier, key, label, days in REDEEM_TIERS:
            status = reply.dig(f"{key}_status")
            status = str(status).lower() if status is not None else ""
            if not status:
                continue        # 字段缺失同样跳过：接口改版时不该对三档无脑提交
            if status in labels:
                self._note(f"「{label}」{labels[status]}")
            else:
                open_tiers.append((tier, label, days))
        if not open_tiers:
            return self._outcome(AdapterResult(result="already", message="没有可兑换的连登档位"))
        if mode != "auto":
            return self._inspect("可兑换 " + "、".join(f"「{label}」" for _tier, label, _days in open_tiers))
        for tier, label, days in open_tiers:
            body = {"tier": tier, "client_token": _client_token()}
            reply = self._g_write(GROWTH_BASE + "/redeem", body, benign=(400, 403))
            if reply is None:
                return self._outcome(self._capped())
            message = _text(reply.dig("msg"))
            low = message.lower()
            if reply.status == 400 and "tier" in low and any(w in low for w in ("unknown", "unsupported", "invalid")):
                # 档位标识被判为不认识：这是参数校验阶段的拒绝，服务端没有兑换任何东西，换成天数再提交一次
                reply = self._g_write(GROWTH_BASE + "/redeem", {"tier": days, "client_token": _client_token()}, benign=(400, 403))
                if reply is None:
                    return self._outcome(self._capped())
                message = _text(reply.dig("msg"))
            # 403「连登天数不足」是常态，要先于"被服务端拒绝"判断，否则未解锁的档位会终止整轮
            if reply.status == 403 and "不足" in message:
                self._note(f"「{label}」未解锁（连登天数不足）")
                continue
            self._g_check(reply)
            if reply.status == 429 or reply.status >= 500:
                return self._outcome(self._failed(reply, f"连登兑换「{label}」", write=True))
            if not reply.ok:
                self._failures.append(f"「{label}」{message or reply.error(100)}")
                continue
            self._done = True
            self._gain += _int(reply.dig("credit_granted"))
            self._note(f"连登兑换「{label}」{self._reward_desc(reply.body, tier)}")
        if self._done:
            return self._outcome(AdapterResult(result="ok", message="连登兑换完成"))
        if self._failures:
            return self._outcome(AdapterResult(result="failed", code="redeem_failed", message="连登兑换没有成功的档位"))
        return self._outcome(AdapterResult(result="already", message="连登档位都未解锁"))

    # ---- 开盲盒 ----
    @staticmethod
    def _no_chance(reply) -> bool:
        """抽奖失败只是因为没有次数：这是常态，不是故障。"""
        message = _text(reply.dig("msg")).lower()
        if reply.status != 400 or not message:
            return False
        if "insufficient" in message or "not enough" in message:
            return "chance" in message or "balance" in message
        return "no chance" in message

    def _blind_box(self, mode: str) -> AdapterResult:
        self._begin()
        reply = self._g_call("GET", GROWTH_BASE + "/lottery/chances")
        if not reply.business_ok():
            return self._failed(reply, "查抽奖机会")
        chances = _int(reply.dig("balance"))
        if chances <= 0:
            return self._outcome(AdapterResult(result="already", message="没有抽奖机会"))
        if mode != "auto":
            return self._inspect(f"有 {chances} 次抽奖机会")
        # 一轮只开一次：这条写路径不可逆，剩下的机会留给下一次
        draw = self._g_write(GROWTH_BASE + "/lottery/draw", {"client_token": _client_token()}, benign=(400,))
        if draw is None:
            return self._outcome(self._capped())
        if self._no_chance(draw):
            return self._outcome(AdapterResult(result="already", message="抽奖机会已用完"))
        self._g_check(draw)
        if draw.status == 429 or draw.status >= 500:
            return self._outcome(self._failed(draw, "开盲盒", write=True))
        if not draw.ok:
            return self._outcome(AdapterResult(
                result="failed", code=str(draw.business_code() or draw.status),
                message=f"开盲盒失败：{_text(draw.dig('msg')) or draw.error(100)}"))
        prize = draw.dig("prize_name") or draw.dig("prize") or "未知"
        prize = prize if isinstance(prize, str) else str(prize)
        if draw.dig("need_address") or draw.dig("require_address"):
            prize += "（实物奖，请到成长中心填写收件信息）"
        self._done = True
        self._note(f"开盲盒获得：{prize}" + (f"，还剩 {chances - 1} 次机会下次再开" if chances > 1 else ""))
        return self._outcome(AdapterResult(result="ok", message="开盲盒完成"))


    # ------------------------------------------------------------------ F127 积分构成（只读）
    @staticmethod
    def _credit_unit(unit) -> bool:
        return str(unit or "").strip().lower() in ("credit", "credits", "point", "points", "积分", "分")

    @staticmethod
    def _ms_text(value) -> tuple[str, str]:
        """epoch 毫秒 → (本地墙钟 'YYYY-MM-DD HH:MM:SS', ISO 日期 'YYYY-MM-DD')；0 / 非数值回空串。"""
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            return "", ""
        try:
            dt = datetime.fromtimestamp(float(value) / 1000.0, tz=_CN_TZ)
        except (OverflowError, OSError, ValueError):
            return "", ""
        return dt.strftime("%Y-%m-%d %H:%M:%S"), dt.strftime("%Y-%m-%d")

    @staticmethod
    def _attrs(item: dict) -> dict:
        """逐包接口里 AccountAttributes 的 [{Key, Value, Type}] → 字典（只取可读的标量值）。"""
        out = {}
        for a in item.get("AccountAttributes") or []:
            if isinstance(a, dict) and a.get("Key"):
                value = a.get("Value")
                out[str(a["Key"])] = value.strip() if isinstance(value, str) else value
        return out

    def package_detail(self) -> dict:
        """F127 逐包积分构成（只读）：POST /v2/billing/meter/get-user-resource。

        相对 resource-summary 多了可读包名（PackageName）、到期（DeductionEndTime 优先，其次 ExpiredTime /
        CycleEndTime）与发放时刻（CreateTime）。真实账号 #33（2026-12-23）返回 48 个包、单位 credits；
        国际版账号可能被网关 401 HTML 拒绝，这时 ok=False 由调用方降级，不编字段。
        """
        try:
            self.prepare()
        except CredentialError as e:
            return {"ok": False, "code": "no_credential", "error": f"凭据不可用：{e}",
                    "packages": [], "remain": 0, "size": 0, "active_count": 0}
        now = datetime.now()
        fmt = "%Y-%m-%d %H:%M:%S"
        body = {"PageNumber": 1, "PageSize": 100, "ProductCode": "p_tcaca", "Status": [0, 3],
                "PackageEndTimeRangeBegin": now.strftime(fmt),
                "PackageEndTimeRangeEnd": (now + timedelta(days=365 * 101)).strftime(fmt)}
        reply = None
        for path in (PACKAGES_PATH, PACKAGES_PATH_FALLBACK):
            reply = self.send("POST", self.endpoint + path, self._headers(), body)
            if reply.status == 401:
                continue
            break
        if reply is None or not reply.business_ok():
            code = str(reply.business_code() or reply.status) if reply is not None else "network"
            return {"ok": False, "code": code, "packages": [], "remain": 0, "size": 0, "active_count": 0,
                    "error": (reply.error(120) if reply is not None else "没有响应")}
        data = reply.dict.get("data") if isinstance(reply.dict.get("data"), dict) else reply.dict
        inner = data.get("Response") if isinstance(data.get("Response"), dict) else {}
        rows = ((inner.get("Data") or {}).get("Accounts") if isinstance(inner.get("Data"), dict) else None) or []
        packages, sum_remain, sum_size = [], 0.0, 0.0
        for item in rows if isinstance(rows, list) else []:
            if not isinstance(item, dict) or not self._credit_unit(item.get("CapacityUnit")):
                continue
            name = _text(item.get("PackageName"))
            code = _text(item.get("PackageCode"))
            cycle = _num(item.get("CycleCapacitySize")) or 0.0
            if cycle > 0:
                remain = _num(item.get("CycleCapacityRemain")) or 0.0
                size = cycle
                used = max(0.0, size - remain)
                cyc_used = _num(item.get("CycleCapacityUsed")) or 0.0
                if cyc_used > used:
                    used = cyc_used
                    remain = max(0.0, size - used)
            else:
                remain = _num(item.get("CapacityRemain")) or 0.0
                used = _num(item.get("CapacityUsed")) or 0.0
                size = _num(item.get("CapacitySize")) or 0.0
                if used == 0 and size > remain:
                    used = size - remain
            remain, used, size = round(max(0.0, remain), 2), round(max(0.0, used), 2), round(max(0.0, size), 2)
            end_time, end_day, estimated = "", "", False
            ms_end = item.get("DeductionEndTime")
            if isinstance(ms_end, (int, float)) and not isinstance(ms_end, bool) and ms_end > 0:
                end_time, end_day = self._ms_text(ms_end)
            else:
                raw = _text(item.get("ExpiredTime")) or _text(item.get("CycleEndTime"))
                if raw:
                    end_time, end_day = raw, raw[:10]
                    estimated = not _text(item.get("ExpiredTime"))
            created_at, _ = self._ms_text(item.get("CreateTime"))
            attrs = self._attrs(item)
            grant_reason = _text(attrs.get("grantReason"))
            grant_source = _text(attrs.get("grantSource"))
            sum_remain += remain
            sum_size += size
            packages.append({"name": name, "package_code": code, "remain": remain, "used": used, "size": size,
                             "unit": _text(item.get("CapacityUnit")), "cycle": bool(cycle > 0),
                             "end_time": end_time, "end_date": end_day, "expires_at": int(ms_end) if isinstance(ms_end, (int, float)) and not isinstance(ms_end, bool) and ms_end > 0 else 0,
                             "end_estimated": estimated, "created_at": created_at,
                             "sub_product": _text(item.get("SubProductName")),
                             # 来源标签（客户端「平台奖励积分」里「Buddy 加油站签到 / 成长计划奖励」那一行）
                             "source": grant_reason or grant_source, "grant_source": grant_source,
                             "deal_name": _text(item.get("DealName")),
                             "status": "active" if remain > 0 else "exhausted"})
        packages.sort(key=lambda p: (p["remain"] <= 0, -p["size"], -p["remain"]))
        active = [p for p in packages if p["remain"] > 0]
        return {"ok": True, "packages": packages, "packages_total": len(packages),
                "active_count": len(active), "remain": round(sum_remain, 2), "size": round(sum_size, 2),
                "is_subscribed": bool(reply.dig("IsPaidUser")),
                "fetched_at": config_now_text()}

    # ------------------------------------------------------------------ F125 成长任务清单（只读）
    def _task_item(self, task: dict, code: str, source: str) -> dict:
        status = self._status_of(task)
        progress = task.get("progress") if isinstance(task.get("progress"), dict) else {}
        target = _int(progress.get("target", task.get("target")))
        current = _int(progress.get("current", task.get("current")))
        known = bool(progress) or (task.get("target") is not None and task.get("current") is not None)
        locked = bool(task.get("locked"))
        claimed = bool(task.get("claimed")) or status == "claimed"
        claimable = self._claimable(task)
        to_accept = (not locked) and (not claimed) and (not claimable) and status == "not_accepted"
        if claimed:
            state, guidance = "claimed", ""
        elif locked:
            state, guidance = "locked", "上游还没解锁（按任务顺序逐环开放）"
        elif claimable:
            state, guidance = "claimable", "已完成，可在「成长任务」一键领奖"
        elif to_accept:
            state, guidance = "to_accept", "未接单，可在「成长任务」一键接下"
        else:
            state, guidance = "in_progress", "需要在客户端 / 网页真实完成任务条件（aiControl 不伪造进度）"
        return {"code": code, "title": _text(task.get("title")) or code,
                "description": _text(task.get("description")) or _text(task.get("task_desc")),
                "status": status, "state": state, "guidance": guidance,
                "claimed": claimed, "claimable": claimable, "to_accept": to_accept, "locked": locked,
                "current": current, "target": target, "progress_known": known,
                "reward_credit": _int(task.get("reward_credit")), "reward_energy": _int(task.get("reward_energy")),
                "reward_buddy": bool(task.get("reward_buddy")), "task_type": _text(task.get("task_type")),
                "tag": _text(task.get("tag")), "source": source}

    def growth_tasks(self) -> dict:
        """F125 只读任务清单：默认口径 + 小程序口径（去重）+ 等级任务。

        只读，不接单不领奖；需要写操作时走既有「成长中心」子项（tasks / mp_tasks）。
        口径参考 workbuddy2api-panel 的 taskscenter（ListTasks / ListTasksMP 合并按 task_code 去重）。
        """
        try:
            self.prepare()
        except CredentialError as e:
            return {"ok": False, "code": "no_credential", "error": f"凭据不可用：{e}", "tasks": [], "errors": []}
        tasks: list[dict] = []
        seen: set[str] = set()
        errors: list[str] = []

        def absorb(items, source: str) -> None:
            for item in items if isinstance(items, list) else []:
                if not isinstance(item, dict):
                    continue
                code = _task_code(item)
                if not code or not _SAFE_CODE.match(code) or code in seen:
                    continue
                seen.add(code)
                tasks.append(self._task_item(item, code, source))

        try:
            reply = self._g_call("GET", GROWTH_BASE + "/tasks")
            if reply.business_ok():
                absorb(dig(reply.body, "tasks"), "default")
            else:
                errors.append("默认任务列表：" + reply.error(80))
            mp = self._g_call("GET", GROWTH_BASE + "/tasks", None, benign=(400, 403, 404),
                              extra_headers=MINIPROGRAM_HEADERS)
            if mp.status not in (400, 403, 404) and mp.business_ok():
                absorb(dig(mp.body, "tasks"), "mp")
            levels = self._g_call("GET", LEVEL_TASKS_PATH, None, benign=(400, 404))
            if levels.business_ok():
                absorb(dig(levels.body, "tasks"), "level")
        except _Stop as stop:
            return {"ok": False, "code": stop.result.code, "error": stop.result.message, "tasks": [], "errors": errors}
        summary = {"total": len(tasks), "claimable": sum(1 for x in tasks if x["claimable"]),
                   "to_accept": sum(1 for x in tasks if x["to_accept"]),
                   "in_progress": sum(1 for x in tasks if x["state"] == "in_progress"),
                   "claimed": sum(1 for x in tasks if x["state"] == "claimed"),
                   "locked": sum(1 for x in tasks if x["state"] == "locked")}
        return {"ok": True, "tasks": tasks, "summary": summary, "errors": errors,
                "intl": bool(self.intl), "fetched_at": config_now_text()}

    # ------------------------------------------------------------------ F126 旅行巡检状态（只读）
    def travel_info(self) -> dict:
        """F126 猫猫旅行只读状态：Buddy 档案 + 旅行状态（用于「旅行巡检」面板展示）。"""
        try:
            self.prepare()
        except CredentialError as e:
            return {"ok": False, "code": "no_credential", "error": f"凭据不可用：{e}"}
        try:
            info = self._g_call("GET", GROWTH_BASE + "/buddy/info")
            if not info.business_ok():
                return {"ok": False, "code": str(info.business_code() or info.status), "error": info.error(120)}
            buddy = info.dig("buddy")
            has_buddy = buddy not in (None, {}, [])
            name = (buddy.get("name") if isinstance(buddy, dict) else "") or ""
            out = {"ok": True, "supported": True, "has_buddy": has_buddy, "buddy_name": _text(name),
                   "state": "", "state_text": "", "daily_limit_reached": False, "record_id": 0,
                   "reward_credit": 0, "eta": "", "intl": bool(self.intl)}
            if self.intl:
                out.update(supported=False, state_text="国际版没有 Buddy 旅行")
                return out
            if not has_buddy:
                out.update(state="no_buddy", state_text="还没有领养 Buddy（成长中心「领养 Buddy」子项先查不做）")
                return out
            status = self._g_call("GET", GROWTH_BASE + "/buddy/travel/status")
            if not status.business_ok():
                out.update(ok=False, code=str(status.business_code() or status.status), error=status.error(120))
                return out
            state = str(status.dig("state") or "")
            text = {"idle": "空闲，可派出", "traveling": "旅行中", "arrived": "已到达，可领奖"}.get(state, "状态未知")
            out.update(state=state, state_text=text,
                       daily_limit_reached=bool(status.dig("daily_limit_reached")),
                       record_id=_int(status.dig("record_id")), reward_credit=_int(status.dig("reward_credit")),
                       eta=self._travel_eta(status) if state == "traveling" else "")
            return out
        except _Stop as stop:
            return {"ok": False, "code": stop.result.code, "error": stop.result.message}


class _RpcFailure(Exception):
    """代发通道自己出了问题（客户端没运行、握手失败），和平台的业务错误分开。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


class WorkBuddyRpcAdapter(WorkBuddyAdapter):
    """经运行中的 WorkBuddy 客户端代发请求（wbipc 通道，见 channels/keys.py 的协议说明）。

    请求路径、判定都和 HTTP 通道一样，只是 send() 把请求交给客户端去发：鉴权头由客户端用自己的
    登录态附加，这里不带也不存任何凭据，所以用哪个账号由客户端里登录的是谁决定。
    事实来源：gaoren7716-lab/gaoren-workbuddy-checkin（MIT）。没有对着真实客户端联调过。

    只保留签到三件事（登录态检查、签到、余额）：成长中心那套接口没有经代发验证过，不走这条通道。
    """

    channel = "rpc"
    capabilities = ("probe", "checkin", "balance")

    def __init__(self, rpc=None, dry_run: bool = False):
        super().__init__(credential=None, dry_run=dry_run)
        self.rpc = rpc if rpc is not None else keys.WbipcClient(*keys.load_endpoint())

    def prepare(self) -> None:
        # 这条通道没有凭据：把基类要用的属性置空，免得 prepare() 报"缺少 accessToken"
        self.cred = {}
        self.access = self.refresh_token = self.domain = self.uid = self.enterprise_id = self.nickname = ""
        self.expires_at = 0.0
        self.intl = False
        self.endpoint = CN_ENDPOINT                      # 只用到路径部分，域名由客户端决定
        self._session_dead = False
        self._auth_file = ""

    def _headers(self) -> dict:
        # 代发只允许 content-type / accept 这两个头，其余的客户端不收
        return {"Accept": "application/json", "Content-Type": "application/json"}

    def _token_due(self) -> bool:
        return False

    def _refresh(self) -> bool:
        return False

    def _status_error(self, error: str | None, reply) -> AdapterResult | None:
        if error in ("dead", "auth"):
            return AdapterResult(result="no_session", session_valid=False,
                                 code="12153" if error == "dead" else str(reply.status if reply else 401),
                                 message="WorkBuddy 客户端里的登录已失效，请在客户端里重新登录",
                                 detail=_auth_detail(reply, refresh_attempted=False, revoked=error == "dead"))
        return super()._status_error(error, reply)

    def _guard(self, action):
        try:
            return super()._guard(action)
        except _RpcFailure as e:
            return AdapterResult(result="failed", code=e.code, message=e.message, attempts=max(self._requests, 1))

    def send(self, method: str, url: str, headers: dict | None = None, json_body=_NO_BODY,
             form: dict | None = None) -> Reply:
        self._requests += 1
        parts = urlsplit(url)
        try:
            reply = self.rpc.http(method, parts.path, body=None if json_body is _NO_BODY else json_body,
                                  query=dict(parse_qsl(parts.query)))
        except keys.SourceError as e:
            raise _RpcFailure("rpc_unavailable", e.message) from None
        except keys.WbipcError as e:
            raise _RpcFailure("rpc_error", f"客户端代发失败（{e.code}）：{e.message}") from None
        except (OSError, ValueError) as e:
            raise _RpcFailure("rpc_error", f"客户端代发失败（{type(e).__name__}）") from None
        try:
            raw = base64.b64decode(reply.get("body_b64") or "")
        except (ValueError, TypeError):
            raw = b""
        text = raw.decode("utf-8", "replace")
        try:
            body = json.loads(text) if text else None
        except ValueError:
            body = None
        return Reply(int(reply.get("status") or 0), body, text)
