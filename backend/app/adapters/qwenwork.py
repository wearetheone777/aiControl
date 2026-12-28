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
续期口径（2026-12-29 与 magpie 对齐后改定）：**aiControl 绝不自己调 /api/v1/deviceToken/refresh**。
refresh 是一次性轮换，magpie 在 401 时会调它并落盘换出来的新令牌（"it rotates too, so the caller saves it"）；
两个消费者各刷一次，先刷的那份立刻被对方作废，等于互相踢下线。所以 401 / 403 时只做一件事——
**从外部只读来源重读 token**（千问办公客户端的 auth 文件 / magpie 的 plugin-auth.json），重读仍无效才判
no_session（面板据此把账号标 expired）并给出两条恢复路径。Cookie 模式没有可重读的令牌文件，照旧重新导入。
到期时间：account-context 的 quota 只有余额没有到期日，另发一次
  GET /api/v1/adapter/user/wallets（只认客户端 token；个人账号才有，is_biz 团队账号上游不提供）
取 data.active_wallets.wallets 里 valid_to 最早且 balance>0 的那笔当 expire_at / 到期积分，
monthly_credits / daily_credits / longterm_credits 映成三个分池（2026-12-29 实测：
remaining 689.6708 / 724.3085，wallets 最早 94.3085 @ 2027-01-20T21:26:24+08:00）。
active_wallets 默认分页（实测 total 22 / page_size 20）：能翻页就翻全，翻不到就如实写「只读到前 N/M 笔」，
绝不假装精确，也绝不把没读到的到期日当成「平台没报」去删库里的到期条目。
2026-12-21 匿名实测：国内 gateway.qwenwork.cn 同路径带假 Bearer → HTTP 401
{"errorCode":"INVALID_TOKEN","errorMessage":"token is invalid"}；国际 gateway.qwenwork.ai 本机 TLS 握手失败（网络原因，未核对）。
"""
from __future__ import annotations

import math
import platform
import sys
import time
from datetime import datetime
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
# 分池余额 + 每笔到期时间（只认客户端 token；个人账号才有，团队账号 is_biz 上游不给）
WALLETS_PATH = "/api/v1/adapter/user/wallets"
# 钱包三池：字段名 → (分池 key, 展示名)。平台给 null / 缺字段就是「未知」，不填 0
WALLET_POOLS = (("monthly_credits", "monthly", "月度积分"),
                ("daily_credits", "daily", "每日积分"),
                ("longterm_credits", "longterm", "长期积分"))
# 分池接口默认 page_size=20，实测 total 能到 22：最多翻这么多页，翻不完就如实说不完整
WALLETS_MAX_PAGES = 4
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


def day_of_iso(text) -> str:
    """valid_to（ISO 带时区，如 2027-01-20T21:26:24.835+08:00）→ 它自己那个时区下的日期。

    读不出来返回空串：宁可这一笔不算到期，也不能猜一个日期去登记到期提醒（猜错了会误报警）。
    """
    value = str(text or "").strip()
    if len(value) < 10:
        return ""
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        head = value[:10]
        try:
            datetime.fromisoformat(head)
        except ValueError:
            return ""
        return head


def wallet_pools_of(data) -> list[dict]:
    """monthly / daily / longterm 三池 → [{key, name, balance}]。

    平台给 null / 少字段就是**未知**（None），不填 0——0 是「确定没有」，两者不能混。
    """
    out = []
    for field, key, name in WALLET_POOLS:
        block = data.get(field) if isinstance(data, dict) else None
        out.append({"key": key, "name": name,
                    "balance": _num(block.get("total_balance")) if isinstance(block, dict) else None})
    return out


def wallet_rows_of(data) -> list[dict]:
    """data.active_wallets.wallets → [{balance, valid_to, expire_at}]；余额未知的也保留（只是不算到期分）。"""
    block = data.get("active_wallets") if isinstance(data, dict) else None
    rows = []
    for item in (block.get("wallets") if isinstance(block, dict) else None) or []:
        if not isinstance(item, dict):
            continue
        valid_to = str(item.get("valid_to") or "").strip()
        rows.append({"balance": _num(item.get("balance")), "valid_to": valid_to,
                     "expire_at": day_of_iso(valid_to)})
    return rows


def wallet_page_of(data) -> tuple[int | None, int]:
    """(total, page_size)：只认合法数字，读不出来就把 total 当不知道（别拿 0 冒充「没有更多」）。"""
    block = data.get("active_wallets") if isinstance(data, dict) else None
    if not isinstance(block, dict):
        return None, 20

    def positive(value):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            return None
        return int(value)

    return positive(block.get("total")), (positive(block.get("page_size")) or 20)


def wallet_expiries(rows: list[dict]) -> list[dict]:
    """有到期日、且 balance>0 的批次 → [{expire_at, points, label}]（按到期日升序，同日合并）。

    balance=0 的批次不进来：那笔已经没有分可过期了（实测里确实存在这种 0 余额批次）。
    """
    grouped: dict[str, float] = {}
    for row in rows:
        day, left = row.get("expire_at") or "", row.get("balance") or 0
        if not day or left <= 0:
            continue
        grouped[day] = grouped.get(day, 0.0) + left
    return [{"expire_at": day, "points": int(round(points)), "label": "积分批次到期"}
            for day, points in sorted(grouped.items()) if int(round(points)) > 0]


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

    def _external_token_sources(self):
        """401 时可以重读的外部只读令牌来源：(来源标识, 读取函数)。

        只有两处，都是**只读**：①官方客户端的 auth 文件（authFile 指针指向的那份）；
        ②magpie 的 plugin-auth.json 里的 qwenwork 条目。凭据带 magpie_key 就是用户明确指向那条；
        没带则按 uid / email 自动匹配唯一一条——匹配不上就跳过，绝不猜成别的账号。
        """
        from pathlib import Path
        from . import local
        sources = []
        if self.auth_file:
            def from_client_file():
                return local.read_qwenwork(Path(self.auth_file).parent, self.edition)

            sources.append(("client_auth_file", from_client_file))
        magpie_key = pick(self.cred, "magpie_key")
        uid, email = pick(self.cred, "uid"), pick(self.cred, "email")
        if magpie_key or uid or email:
            def from_magpie():
                return local.read_qwenwork_magpie(magpie_key or None, uid=uid, email=email)

            sources.append(("magpie", from_magpie))
        return sources

    def _sync_from_external(self) -> bool:
        """401 / 403 时只做一件事：从外部只读来源**重读** token（不刷新、不写回）。

        为什么不自己调 /api/v1/deviceToken/refresh（2026-12-29 与 magpie 对齐）：
        refresh 是一次性轮换——magpie 在 401 时就会调它，并落盘换出来的新令牌（其源码注释写着
        "it rotates too, so the caller saves it"）。aiControl 若也刷一次，先刷的那份立刻被对方作废，
        两个消费者互相踢下线；而千问的 deviceToken 同时是聊天与读积分的令牌，谁被踢谁就查不到余额。
        所以续期的拥有者永远是客户端 / magpie，aiControl 只跟着用它们已经续好的那份。
        """
        if getattr(self, "auth_mode", "token") != "token":
            return False
        own_uid, own_email = pick(self.cred, "uid"), pick(self.cred, "email").lower()
        for source, read in self._external_token_sources():
            try:
                fresh = read() or {}
            except Exception:
                continue
            token = str(fresh.get("token") or "").strip()
            if not token or any(ch in token for ch in ("\r", "\n")) or token == self.token:
                continue
            fresh_uid = str(fresh.get("uid") or "").strip()
            fresh_email = str(fresh.get("email") or "").strip().lower()
            if own_uid and fresh_uid and own_uid != fresh_uid:
                continue        # 外部那份是别的账号：宁可判失效，也不能把账号串了
            if not own_uid and own_email and fresh_email and own_email != fresh_email:
                continue
            self.token = token
            update = {"token": token}
            if self.auth_file:
                update["authFile"] = self.auth_file
            for key in ("refreshToken", "expiresAt", "uid", "username", "email", "planName", "tier",
                        "magpie_key"):
                if fresh.get(key) not in (None, ""):
                    update[key] = fresh[key]
            self.credential_update = update
            self.token_source = source
            return True
        return False

    def _context_checked(self):
        reply = self._context()
        if reply.status in (401, 403) and self._sync_from_external():
            reply = self._context()
        return reply

    def _lost(self, reply) -> AdapterResult:
        """登录态失效：说清「本工具不会自己 refresh」，并给两条能自救的路径。

        两条路径对应两个只读令牌来源：客户端 auth 文件、magpie plugin-auth.json。用户在别的机器上
        （客户端不在手边）时走 magpie 那条也能恢复，不必等那台电脑。
        """
        if getattr(self, "auth_mode", "token") == "cookie":
            message = ("千问办公网页登录态已失效（Cookie 过期或已登出），请在浏览器重新登录 qwenwork.cn 后再导入一次"
                       "（另一条路：本机装过千问办公客户端的话，等它续期后点「测试连接」从客户端令牌重读）")
        else:
            message = ("千问办公登录凭据已失效（token 由官方客户端 / magpie 续期；本工具绝不自己调 "
                       "deviceToken/refresh，免得两边各刷一次把对方踢下线）。两条恢复路径："
                       "①打开官方千问办公客户端并保持登录，等它续期后回面板点「测试连接」，重读客户端 auth 文件里的新令牌；"
                       "②在 magpie 里重新登录千问办公，再回面板点「测试连接」——本工具会从 magpie 的 "
                       "plugin-auth.json 只读重读新令牌（客户端不在这台机器时走这条）")
        return AdapterResult(result="no_session", session_valid=False, code=str(reply.status or 401),
                             message=message, detail={"auth_state": "expired"})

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
        # 分池 + 每笔到期（wallets）：读不到不影响余额结论，但绝不拿余额去编一个到期日
        wallets = self._wallets()
        self._wallet_state = wallets
        if wallets["ok"] and wallets["wallets"]:
            # 余额 = 各批次之和：积分包按批出（带各自 valid_to），不再拿套餐名冒充一个包
            packages = [{"total": row["balance"], "left": row["balance"], "used": None,
                         "expire_at": row["expire_at"], "start_at": "",
                         "package_type": "积分批次", "source": "千问办公积分（客户端分池）",
                         "product": plan_name, "unit": "积分",
                         "status": "active" if (row["balance"] or 0) > 0 else "exhausted"}
                        for row in sorted(wallets["wallets"],
                                          key=lambda r: (r["expire_at"] or "9999-12-31", -(r["balance"] or 0)))]
        else:
            packages = [{"total": info["total"] if has_total else balance, "left": balance,
                         "used": info["used"] if has_total else None,
                         "expire_at": "", "start_at": "", "package_type": plan_name,
                         "source": "千问办公积分", "product": plan_name, "unit": "积分",
                         "status": "active" if balance > 0 else "exhausted"}]
        detail = {"points": points, "points_exact": balance,
                  "total_points": info["total"] if has_total else None,
                  "used_points": info["used"] if has_total else None,
                  "exceeded": bool(info["quota"].get("exceeded")) or balance <= 0,
                  "is_subscribed": bool(user.get("is_biz")), "plan": plan_name, "packages": packages,
                  "wallet_pools": wallets["pools"], "wallets_total": wallets["total"],
                  "wallets_shown": wallets["shown"], "wallets_complete": wallets["complete"],
                  "expire_at": "",      # 没有可登记的到期日时显式留空（title 直说「到期时间未知」）
                  "balance_basis": "remaining",
                  "expiry_note": wallets["note"] if wallets["ok"] else f"{wallets['error']}：到期时间未知"}
        if wallets["ok"]:
            first = wallets["expiries"][0] if wallets["expiries"] else None
            if first:
                detail["expire_at"] = first["expire_at"]
                detail["expiring_points"] = first["points"]
            if wallets["complete"]:
                # 列表形状 = 平台报了全部到期日，checkin_service.register_expiry 按它整组同步
                detail["expiries"] = wallets["expiries"]
            elif first:
                # 只读到前 N 笔：单条形状，只动这一天。用列表会让没读到的到期日被当成
                # 「平台没报」删掉——那是凭据没翻完页在删用户的数据
                detail["expire_points"] = first["points"]
        message = f"余额查询成功：{balance:g} 积分" + (f"（{plan_name}）" if plan_name else "")
        if detail.get("expiring_points"):
            message += f"；{detail['expiring_points']} 积分最早于 {detail['expire_at']} 到期"
        elif not wallets["ok"]:
            message += "；分池接口没读到，到期时间未知"
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             message=message, detail=detail)

    def _wallets(self) -> dict:
        """分池余额 + 每笔到期（GET /api/v1/adapter/user/wallets，只认客户端 token）。

        实测形状（2026-12-29）：data.{monthly_credits,daily_credits,longterm_credits}.total_balance
        + data.active_wallets.{total,page_size,page_number,wallets:[{balance,valid_to}]}。
        active_wallets 默认分页（total 实测能到 22 / page_size 20）：能翻就翻全，翻不到就把
        complete=False 写进结果，让上层如实说「只读到前 N/M 笔」。
        失败不致命：这是余额之外的补充信息，读不到就说「到期时间未知」，不拿 0 或余额顶着。
        """
        state = {"ok": False, "error": "", "pools": [], "wallets": [], "expiries": [],
                 "total": None, "shown": 0, "complete": False, "pages": 0, "note": ""}
        if getattr(self, "auth_mode", "token") != "token":
            state["error"] = ("网页登录态（Cookie）拿不到客户端分池接口"
                              "（/api/v1/adapter/user/wallets 只认客户端 token）")
            return state
        url = self.base + WALLETS_PATH
        try:
            reply = self.send("GET", url, self._headers())
            if reply.status in (401, 403) and self._sync_from_external():
                reply = self.send("GET", url, self._headers())
        except Exception as e:
            # 断网 / 平台改结构 / 团队账号不给这个接口：这是余额之外的补充信息，
            # 读不到就如实说「到期时间未知」，不能把余额查询也一起判失败（也不能编个日期顶上）
            state["error"] = f"分池接口读取失败（{type(e).__name__}: {e}）"
            return state
        if not reply.ok:
            state["error"] = f"分池接口读取失败（HTTP {reply.status}：{reply.error()}）"
            return state
        data = unwrap_data(reply.body)
        rows = wallet_rows_of(data)
        total, page_size = wallet_page_of(data)
        seen = {(row["valid_to"], row["balance"]) for row in rows}
        pages = 1
        while (total is None or len(rows) < total) and pages < WALLETS_MAX_PAGES:
            pages += 1
            try:
                extra = self.send("GET", f"{url}?{urlencode({'page_size': page_size, 'page_number': pages})}",
                                  self._headers())
            except Exception:
                break           # 翻页这一步失败：保住第一页的结果，complete 已经是 False
            if not extra.ok or not isinstance(extra.body, dict):
                break
            page_data = unwrap_data(extra.body)
            fresh = [row for row in wallet_rows_of(page_data)
                     if (row["valid_to"], row["balance"]) not in seen]
            if not fresh:
                break           # 服务端忽略 page_number（原样返回第一页）：再翻也是空转
            rows.extend(fresh)
            seen.update((row["valid_to"], row["balance"]) for row in fresh)
            page_total, _ = wallet_page_of(page_data)
            if page_total is not None and (total is None or page_total > total):
                total = page_total
        expiries = wallet_expiries(rows)
        complete = len(rows) >= total if total is not None else len(rows) < page_size
        state.update(ok=True, pools=wallet_pools_of(data), wallets=rows, expiries=expiries,
                     total=total, shown=len(rows), complete=complete, pages=pages)
        if complete:
            state["note"] = ("分池与到期来自客户端 wallets 接口：取 active_wallets.valid_to 最早且 "
                             "balance>0 的那笔当到期时间")
        elif total is not None:
            state["note"] = (f"分池接口未翻完：只读到前 {len(rows)}/{total} 笔，最早到期日可能落在"
                             f"没读到的批次里（不假装精确）")
        else:
            state["note"] = (f"分池接口没给 total：读到 {len(rows)} 笔已到分页上限（page_size "
                             f"{page_size}），可能还有更多批次没读到（不假装精确）")
        return state

    def points_detail(self, days: int = 30, limit: int = 30) -> dict:
        """平台真实积分详情：形状直接走 BaseAdapter.points_detail（与百度搭子 / Loomy / Trae 同一套键）。

        能给真话的是积分包与到期：wallets 的每一笔批次一个包（带 valid_to 日期与来源），
        monthly / daily / longterm 三池单独一栏（pools）。千问没有账号级逐笔流水（账单只在会话维度），
        usage / charge 如实 unsupported，不拿本地流水冒充平台流水。未知一律 None / 空，不填 0。
        """
        out = super().points_detail(days=days, limit=limit)
        state = getattr(self, "_wallet_state", {}) or {}
        out["pools"] = [dict(pool) for pool in state.get("pools") or []]
        out["wallets"] = {"total": state.get("total"), "shown": state.get("shown") or 0,
                          "complete": bool(state.get("complete")), "pages": state.get("pages") or 0,
                          "source": WALLETS_PATH,
                          "note": state.get("note") or state.get("error") or "分池接口没读到，到期时间未知"}
        out["expiries_complete"] = bool(state.get("complete"))
        if state.get("ok") and not state.get("complete"):
            first = (state.get("expiries") or [None])[0]
            # 没翻完页：只报最早那一笔，并写清只看了前 N/M 笔；不能报整份清单
            out["expiries"] = ([{**first, "label": f"{first['label']}（只读到前 {state.get('shown')}"
                                                    f"/{state.get('total')} 笔）"}] if first else [])
        return out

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
        if reply.status in (401, 403) and self._sync_from_external():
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
