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
鉴权两种凭据（2026-12-23 补第二种）：
  {"token": "…"}                    客户端 / 网关的 Bearer 令牌（auth-v2.dat 导入）：调用 gateway.qwenwork.*；
  {"cookie": "…", "edition": "cn"}  浏览器网页登录态（Chrome 扩展一键导入）：只带 Cookie 头调用
                                    qwenwork.cn 网页端接口（/user/v2/account-context、任务中心、会话），
                                    网关 account-context 与网页端同结构（2026-12-23 实测：user / plan / quota 一致）。
token 模式另带官方客户端身份头 X-QwenWork-* / User-Agent qoderwork/2.1.0；Cookie 模式用浏览器 UA + Origin / Referer。
**无签到**：参考实现里 qwenwork 只有资料 / 套餐 / 配额，没有签到函数 → checkin() 如实 unsupported。
refresh_token 是单次轮换、官方客户端独占刷新，本适配器不续期：401 / 403 → no_session，请重新登录后更新 token
（Cookie 模式则是重新在浏览器登录 qwenwork.cn 后再导入一次）。
2026-12-21 匿名实测：国内 gateway.qwenwork.cn 同路径带假 Bearer → HTTP 401
{"errorCode":"INVALID_TOKEN","errorMessage":"token is invalid"}；国际 gateway.qwenwork.ai 本机 TLS 握手失败（网络原因，未核对）。
"""
from __future__ import annotations

import math
import platform
import sys
import time
from urllib.parse import urlencode

from .base import UNSUPPORTED, AdapterResult
from .credentials import CredentialError, pick
from .http import HttpAdapter

BASES = {"cn": "https://gateway.qwenwork.cn", "intl": "https://gateway.qwenwork.ai"}
# 网页端（任务中心 / 会话 / 积分账单）与网关同一个 Bearer 令牌也能用（2026-12-23 实测国内版）
WEB_BASES = {"cn": "https://qwenwork.cn", "intl": "https://qwenwork.ai"}
TASK_CENTER = "/api/marketing/v1/campaigns/task-center"
# 网页端新建会话默认 agent（app-bootstrap 里的常量；会话列表里的 agent_id 也是它）
AGENT_ID = "7270e986-63e5-3c79-aeca-ffbd92bdef83"
DEFAULT_MODE = "flash"
CONTEXT_PATH = "/api/v1/adapter/user/account-context?include=user,plan,quota,page,data_sharing"
# 网页端账号上下文：与网关 account-context 同结构（user / plan / quota），区别是只认 Cookie 会话
CONTEXT_WEB_PATH = "/user/v2/account-context"
CONTEXT_WEB_QUERY = {"include": "user,plan,quota", "allow_partial": "true"}
WEB_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/140.0.0.0 Safari/537.36")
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
    capabilities = ("probe", "balance", "task_center")

    def prepare(self) -> None:
        super().prepare()
        token = pick(self.cred, "token", "accessToken", "access_token")
        cookie = pick(self.cred, "cookie", "Cookie")
        self.token = str(token).strip() if token else ""
        if any(ch in self.token for ch in ("\r", "\n")):
            raise CredentialError("token 含非法换行字符（CR/LF 不能出现在请求头里）")
        self.cookie = str(cookie).strip() if cookie else ""
        if not self.token and not self.cookie:
            raise CredentialError("缺少登录凭据：千问办公客户端导入的 token，或浏览器导入的 Cookie")
        # 两种通道：有 token 先走官方客户端通道（gateway.qwenwork.*）；只有 Cookie 时走网页端（qwenwork.cn）
        self.auth_mode = "token" if self.token else "cookie"
        self.edition = (pick(self.cred, "edition") or "cn").lower()
        if self.edition not in BASES:
            raise CredentialError("edition 只能是 cn（国内版）或 intl（国际版）")
        self.base = BASES[self.edition]
        self.web_base = WEB_BASES[self.edition]
        self.auth_file = pick(self.cred, "authFile")

    def _headers(self) -> dict:
        if self.auth_mode == "cookie":
            # 浏览器登录态：只带 Cookie（HttpOnly 会话由扩展从 Chrome 读出），请求头对齐 qwenwork.cn 网页端
            return {"Accept": "application/json", "User-Agent": WEB_UA, "Cookie": self.cookie,
                    "Origin": self.web_base, "Referer": self.web_base + "/app/"}
        return {"Accept": "application/json", "User-Agent": UA,
                "X-QwenWork-Version": CLIENT_VERSION, "X-QwenWork-Release-Version": RELEASE_VERSION,
                "X-QwenWork-Build": BUILD, "X-QwenWork-Platform": _platform_name(),
                "X-QwenWork-Arch": _arch(), "X-QwenWork-Channel": "stable",
                "Authorization": f"Bearer {self.token}"}

    def _context(self):
        if self.auth_mode == "cookie":
            return self.send("GET", self._web_url(CONTEXT_WEB_PATH, CONTEXT_WEB_QUERY), self._headers())
        return self.send("GET", self.base + CONTEXT_PATH, self._headers())

    def _sync_from_client(self) -> bool:
        """官方客户端自己续期了：从它落盘的 auth-v2.dat 重读同一账号的 token（只读文件，不刷新网络）。"""
        if getattr(self, "auth_mode", "token") != "token" or not self.auth_file:
            return False
        try:
            from pathlib import Path
            from . import local
            fresh = local.read_qwenwork(Path(self.auth_file).parent, self.edition)
        except Exception:
            return False
        token = str(fresh.get("token") or "").strip()
        if not token or any(ch in token for ch in ("\r", "\n")) or token == self.token:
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

    def _lost(self, reply) -> AdapterResult:
        if getattr(self, "auth_mode", "token") == "cookie":
            message = "千问办公网页登录态已失效（Cookie 过期或已登出），请在浏览器重新登录 qwenwork.cn 后再导入一次"
        else:
            message = ("千问办公登录凭据已过期或无效（token 由官方客户端续期，本版本不自动续期），"
                       "请重新登录后更新 token")
        return AdapterResult(result="no_session", session_valid=False, code=str(reply.status or 401),
                             message=message)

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
                  "is_subscribed": bool(user.get("is_biz")), "plan": plan_name, "packages": [package],
                  "balance_basis": "remaining", "expiry_note": "无到期字段"}
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             message=f"余额查询成功：{balance:g} 积分" + (f"（{plan_name}）" if plan_name else ""),
                             detail=detail)

    # ---------------------------------------------------------------- 任务中心（网页端接口，Bearer 令牌同网关）
    # 证据（2026-12-23 抓包 /api 与 g.alicdn.com/qwenwork-growth/marketing-pages/0.0.10/assets/index.js）：
    #   GET  /api/marketing/v1/campaigns/task-center/tasks?include=task-center-presentation&defer_repeat_rewards=true&include_reward_claims=true
    #   GET  /api/marketing/v1/campaigns/task-center/task-rules            → OFFICE_DAILY_PER_USER，params.limit = 3
    #   GET  /api/marketing/v1/campaigns/task-center/task-rules/{rule_id}  → {params: {limit}, progress: {used}}
    #   POST /api/marketing/v1/campaigns/task-center/tasks/{id}/pending   （X-Marketing-CSRF: 1，返回 {sold_out}）
    #   POST /api/chat-sessions   {agent_id, task_id, initial_prompt:{text}, mode, extra_data:{user_language}}
    #   GET  /api/chat-sessions/{id} / …/events / GET /user/billings/sessions/{sid}/turns/{turn}/details
    #   积分余额：GET /user/v2/quota → {remaining}
    def _web_headers(self, json_body: bool = False, csrf: bool = False) -> dict:
        headers = self._headers()
        if json_body:
            headers["Content-Type"] = "application/json"
        if csrf:
            headers["X-Marketing-CSRF"] = "1"
        return headers

    def _web_url(self, path: str, params: dict | None = None) -> str:
        url = self.web_base + path
        pairs = [(k, v) for k, v in (params or {}).items() if v is not None]
        return url + ("?" + urlencode(pairs) if pairs else "")

    def _web_call(self, method: str, path: str, params: dict | None = None, json_body=None,
                  csrf: bool = False):
        """网页端接口：只读 GET/HEAD 在 401/403 同步客户端新 token 后重试；写请求只同步不重发。

        写请求返回原始 401/403 Reply（调用方 services/qwen_tasks.py 仍按 401 判登录失效并中止本轮），
        同时在对象上附 result="cooldown" / code="auth_refreshed" / retry_after 与 credential_update，
        与其它适配器写请求 401 只续期不重发的口径一致。
        """
        url = self._web_url(path, params)
        read_only = method.upper() in ("GET", "HEAD")
        def once():
            headers = self._web_headers(json_body is not None, csrf)
            if json_body is None:
                return self.send(method, url, headers)
            return self.send(method, url, headers, json_body)
        reply = once()
        if reply.status in (401, 403) and self._sync_from_client():
            if read_only:
                reply = once()
            else:
                reply.result = "cooldown"
                reply.code = "auth_refreshed"
                reply.retry_after = 300
                reply.message = "千问办公登录凭据已从客户端同步续期，未自动重发写请求（避免重复提交）"
                reply.credential_update = dict(self.credential_update)
        return reply

    def task_center_tasks(self):
        return self._web_call("GET", TASK_CENTER + "/tasks",
                              {"include": "task-center-presentation", "defer_repeat_rewards": "true",
                               "include_reward_claims": "true"})

    def task_center_rules(self):
        return self._web_call("GET", TASK_CENTER + "/task-rules")

    def task_center_rule(self, rule_id: str):
        return self._web_call("GET", f"{TASK_CENTER}/task-rules/{rule_id}")

    def task_center_pending(self, task_id: str):
        return self._web_call("POST", f"{TASK_CENTER}/tasks/{task_id}/pending", json_body={}, csrf=True)

    def task_center_modes(self):
        return self._web_call("GET", "/api/chat-modes")

    def task_center_start(self, task_id: str, prompt: str, mode: str = DEFAULT_MODE):
        return self._web_call("POST", "/api/chat-sessions", json_body={
            "agent_id": AGENT_ID, "task_id": task_id, "initial_prompt": {"text": prompt},
            "mode": mode or DEFAULT_MODE, "extra_data": {"user_language": "zh-CN"}})

    def task_center_session(self, session_id: str):
        return self._web_call("GET", f"/api/chat-sessions/{session_id}")

    def task_center_events(self, session_id: str, limit: int = 200, *, max_pages: int = 25,
                           max_events: int = 5000, deadline_seconds: float = 8.0):
        """读取会话事件并按 total 合并后续分页，返回合并后的 Reply（items 包含所有已读页）。

        平台事件流里 session/update 增量事件占绝大多数，长任务 result/prompt_response 常落在第 200 条之后
        （实测 total=247 时完成信号在第 246 条）。只读第 1 页会把已完成会话误判成超时失败。
        为避免一次轮询被大事件流拖慢或陷入死循环，受 max_pages / max_events / deadline_seconds 三重上限约束，
        空页、后续页 HTTP 非 2xx 也立即停止；判定口径仍由 _session_finished 原样执行，不放宽为成功。
        """
        try:
            page_size = max(1, min(200, int(limit)))
        except (TypeError, ValueError):
            page_size = 200
        max_pages = max(1, int(max_pages))
        max_items = max(page_size, int(max_events))
        deadline = max(0.0, float(deadline_seconds))
        path = f"/api/chat-sessions/{session_id}/events"
        started = time.monotonic()

        reply = self._web_call("GET", path, {"offset": 0, "limit": page_size})
        if not reply.ok or not isinstance(reply.body, dict):
            return reply
        body = dict(reply.dict)
        items = list(body.get("items") or [])
        if not items:
            return reply
        total_num = _num(body.get("total"))
        offset = len(items)
        pages = 1
        while pages < max_pages and offset < max_items:
            if total_num is not None and offset >= total_num:
                break
            if total_num is None and offset < page_size:
                break
            if time.monotonic() - started >= deadline:
                break
            extra = self._web_call("GET", path, {"offset": offset, "limit": page_size})
            if not extra.ok or not isinstance(extra.body, dict):
                break
            page_items = list(extra.dict.get("items") or [])
            if not page_items:
                break
            items.extend(page_items)
            offset += len(page_items)      # 按实际返回条数推进：服务端忽略 offset 重复返回时也不会死循环
            pages += 1
            extra_total = _num(extra.dict.get("total"))
            if extra_total is not None and (total_num is None or extra_total > total_num):
                total_num = extra_total
        body["items"] = items[:max_items]
        if total_num is not None:
            body["total"] = int(total_num)
        reply.body = body
        return reply

    def task_center_billing(self, session_id: str, turn_id: str):
        return self._web_call("GET", f"/user/billings/sessions/{session_id}/turns/{turn_id}/details")

    def task_center_session_billing(self, session_id: str):
        """整个会话的最终账单汇总（GET /user/billings/sessions/{sid} → session_amount + 各回合明细）。"""
        return self._web_call("GET", f"/user/billings/sessions/{session_id}")

    def task_center_quota(self):
        return self._web_call("GET", "/user/v2/quota")

    def checkin(self) -> AdapterResult:
        """千问办公的积分按套餐发放，没有每日签到接口：如实说，不发写请求。"""
        return AdapterResult(result=UNSUPPORTED, code="unsupported",
                             message="千问办公（QwenWork）的积分按套餐发放，没有每日签到接口")
