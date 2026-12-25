"""豆包（www.doubao.com）每日签到与活动任务奖励适配器。

链路来自 best2207/doubao-checkin（MIT）：纯 HTTP，不启动浏览器，凭据是网页登录后的 Cookie。
  查额度流水 → 今天已有 daily_signin 记录就是已签 → 提交签到（只发一次 {"scene": ...}）→ 复核
活动详情（v3/detail）是"今天到底签没签"最权威的口径：签到接口被 710010702 拒绝时，
先按它复核，再判定失败。活动接口按电脑版客户端的信封校验，缺了查询参数会回 invalid param；
写操作 code=0 时 data.biz_error 里仍可能带业务失败，要一并看。

协议细节以社区实测为准（L0NE-6/DoubaoWork-Daily、hiclaw168-163/auto-signin-kit NOTE-04、
AIcivilization/dsh-checkin-all）：
  · 签到路径带结尾斜杠（/landing/checkin/），与活动页前端一致；
  · 不发送合成的 landing/report 点击事件，也不换载荷重试——活动页只发一次 {"scene": ...}，
    裸接口多打写请求会被网关判异常，反过来把整个会话拖成 710010702（连客户端手工点也失败）；
  · 带上按账号确定性派生的 web_id / tea_uuid：前端请求都带设备指纹，缺了会被归到限流一类。
凭据 JSON 二选一：
  {"cookie": "sessionid=...; sid_guard=..."}                  手填：www.doubao.com 的 Cookie 串
  {"cookies": [{"name": "sessionid", "value": "..."}]}        浏览器登录 / 导出得到的 Cookie 数组
至少要有一条会话类 Cookie（sessionid、sessionid_ss、sid_tt、sid_guard、sid_ucp_v1、uid_tt）。
"""
from __future__ import annotations

import hashlib
import uuid
import time
from datetime import datetime
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from .. import config
from .base import AdapterResult, write_result_unknown
from .credentials import CredentialError, timestamp
from .http import NETWORK_RETRY_AFTER, HttpAdapter, NetworkError, Reply
from .local import cookie_header, doubao_internal_username

SITE = "https://www.doubao.com"
COOKIE_HOST = "www.doubao.com"
CAMPAIGN_GROUP = "pc_incentive_task_mvp_v3"
SIGNIN_TASK = "daily_signin"
DETAIL_PATH = "/alice/ug/campaign/v3/detail/"
RECORDS_PATH = "/alice/ug/campaign/quota/records/"
CHECKIN_PATH = "/alice/ug/campaign/landing/checkin/"
CLAIM_PATH = "/alice/ug/campaign/item/reward/claim/"
# 当前登录账号的公开资料：profile_brief.nickname 是可读昵称，profile_brief.user_name 是内部登录名（user_xxx）
PROFILE_PATH = "/alice/profile/self_brief"
# 客户端版本号（UA 的 SamanthaDoubao 后缀与 pc_version 查询参数用同一个值）：公开实现 2026-12 的默认值
DEFAULT_CLIENT_VERSION = "2.33.5"
# 活动接口按电脑版客户端的信封校验，缺了这些查询参数会回 invalid param；
# web_tab_id 每个请求现生成，web_id / tea_uuid 由账号凭据确定性派生（见 device_ids）
CLIENT_PARAMS = {
    "version_code": "20800", "language": "zh", "device_platform": "web", "doubao_device_platform": "web",
    "aid": "497858", "real_aid": "497858", "pkg_type": "release_version", "pc_version": DEFAULT_CLIENT_VERSION,
    "doubao_pc_version": "5.76.11", "region": "CN", "sys_region": "CN", "samantha_web": "1",
    "web_platform": "desktop", "use-olympus-account": "1", "runtime_version": "5.76.11", "runtime": "web",
}
# 活动接口认这个 UA 里的电脑版客户端标识
CLIENT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
             f"Chrome/147.0.0.0 Safari/537.36 SamanthaDoubao/{DEFAULT_CLIENT_VERSION}")
REFERER = SITE + "/pc/agent-explore"
SESSION_COOKIES = ("sessionid", "sessionid_ss", "sid_tt", "sid_guard", "sid_ucp_v1", "uid_tt")
AUTH_CODES = (10001, 10002, 10003)     # 信封里的业务码：登录态失效
SIGNIN_CLOSED = 710010702              # 签到写接口被网关拒绝（签名 / 设备参数 / 会话受限），不是参数错误
# 前端活动页的签到请求只带 scene（biz_params 是 undefined，序列化时省略）；只发这一次
CHECKIN_PAYLOAD = {"scene": CAMPAIGN_GROUP}


def device_ids(cookie: str) -> dict:
    """每个账号固定的一组设备标识（web_id / tea_uuid）：由账号自己的 Cookie 派生，同一账号每次一致。

    活动页前端的请求都带这两个参数；缺设备指纹的请求会被网关归到「限流」一类
    （dsh-checkin-all、L0NE-6/DoubaoWork-Daily 的公开实现都按账号派生固定值）。Cookie 换了
    就是换了一份会话，派生值跟着换——不会拿旧设备的指纹去配新会话。
    """
    digest = hashlib.sha256(f"doubao-dev:{cookie}".encode("utf-8")).digest()
    web_id = "76" + "".join(str(byte % 10) for byte in digest[:17])       # 19 位数字，与前端同形
    tea_uuid = "".join(str(byte % 10) for byte in digest[16:32])          # 16 位数字
    return {"web_id": web_id, "tea_uuid": tea_uuid}


class _ApiFailure(Exception):
    """读接口没成功：带着翻好的 AdapterResult 冒泡到入口。"""

    def __init__(self, result: AdapterResult):
        super().__init__(result.message)
        self.result = result


def cookie_header_of(cred: dict) -> str:
    """拼 Cookie 请求头：认 Cookie 头字符串、name/value 数组，数组里混着的 "a=b; c=d" 也认。
    带域名的 Cookie 只留能发给 www.doubao.com 的，免得把别的站的 Cookie 一并发出去。"""
    items = cred["cookies"] if isinstance(cred.get("cookies"), list) else []
    parts = []
    header, _ = cookie_header([item for item in items if isinstance(item, dict)], COOKIE_HOST, "")
    if header:
        parts.append(header)
    texts = [item for item in items if isinstance(item, str)]
    if isinstance(cred.get("cookie"), str):
        texts.append(cred["cookie"])
    for text in texts:
        body = text[7:] if text.strip().lower().startswith("cookie:") else text
        for chunk in body.split(";"):
            name, sep, value = chunk.strip().partition("=")
            if sep and name.strip() and value.strip():
                parts.append(f"{name.strip()}={value.strip()}")
    return "; ".join(parts)


def _number(value) -> int | None:
    """服务端的数字有时是字符串；布尔值不是数字。"""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _text(node: dict, *names) -> str:
    for name in names:
        value = node.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _walk(node, depth: int = 0):
    """深度优先遍历响应里的对象：接口字段层级不固定，按 campaign_code 找比按固定路径找稳。"""
    if depth > 8 or not isinstance(node, (dict, list)):
        return
    if isinstance(node, dict):
        yield node
    for value in (node.values() if isinstance(node, dict) else node):
        yield from _walk(value, depth + 1)


def _checkin_state(data: dict) -> dict:
    """活动详情里 daily_signin 任务的状态；活动里没有这个任务时是空字典。"""
    for node in _walk(data):
        if node.get("campaign_code") == SIGNIN_TASK:
            raw = node.get("daily_checkin")
            return raw if isinstance(raw, dict) else {}
    return {}


def _total(data: dict) -> int | None:
    progress = data.get("progress")
    return _number(progress.get("total_amount")) if isinstance(progress, dict) else None


_REMAINING_KEYS = ("remaining_amount", "remain_amount", "remaining", "remain", "consumable_amount",
                   "consumable", "available_amount", "available")


def _remaining(data: dict) -> int | None:
    """豆包活动详情里如果有「剩余」字段优先用它；只有 progress.total_amount 时那是累计发放口径。"""
    progress = data.get("progress")
    nodes = [progress, data] if isinstance(progress, dict) else [data]
    for node in nodes:
        for key in _REMAINING_KEYS:
            if key in node:
                value = _number(node.get(key))
                if value is not None and value >= 0:
                    return value
    return None


def _balance_points(data: dict) -> tuple[int | None, str]:
    remaining = _remaining(data)
    if remaining is not None:
        return remaining, "remaining"
    total = _total(data)
    return total, ("cumulative" if total is not None else "")


def _balance_detail(data: dict, points: int, basis: str) -> dict:
    detail = {"points": points, "balance_basis": basis, "cumulative_issued": _total(data)}
    if basis == "cumulative":
        detail["expiry_note"] = "累计口径，不入账"
    return detail


def _claimable(data: dict) -> list[dict]:
    """可以领奖的任务：服务端发了 task_id（领奖只认它），且状态是 2 已完成 / 3 待领取。"""
    out, seen = [], set()
    for node in _walk(data):
        code = _text(node, "campaign_code", "campaign_item_code", "item_code")
        title = _text(node, "title", "name", "task_name")
        task_id = node.get("task_id")
        if not code or not title or code in seen or task_id in (None, ""):
            continue
        if _number(node.get("task_status", node.get("status"))) not in (2, 3):
            continue
        seen.add(code)
        rewards = node.get("reward_summaries")
        reward = _number(rewards[0].get("reward_amount")) if isinstance(rewards, list) and rewards and isinstance(rewards[0], dict) else None
        out.append({"code": code, "title": title, "task_id": str(task_id), "reward": reward or 0})
    return out


def _label(reply: Reply) -> str:
    return str(reply.status) if not reply.ok else str(_code(reply))


def _code(reply: Reply) -> int:
    """信封里的业务码：正常是 code，个别接口回 status_code；读不出来按 -1 算。

    布尔值（false 是 False 不是 0）与小数码不算业务码零值；字符串 "0"/"00"、0.0 仍认可。
    """
    raw = reply.dict.get("code", reply.dict.get("status_code", -1))
    if isinstance(raw, bool) or raw is None:
        return -1
    if isinstance(raw, float):
        if raw != raw or raw in (float("inf"), float("-inf")) or not raw.is_integer():
            return -1
        return int(raw)
    try:
        return int(raw)
    except (TypeError, ValueError, OverflowError):
        return -1


def _data(reply: Reply) -> dict:
    value = reply.dict.get("data")
    return value if isinstance(value, dict) else {}


def _message(reply: Reply) -> str:
    """msg 加上 biz_error 里的说明；都没有就退回响应片段。"""
    err = _data(reply).get("biz_error")
    parts = [str(reply.dict.get("msg") or "").strip()]
    if isinstance(err, dict):
        parts.append(str(err.get("message") or "").strip())
    return "；".join(part for part in parts if part) or reply.error()


def _ok(reply: Reply) -> bool:
    return reply.ok and _code(reply) == 0 and not _data(reply).get("biz_error")


def _auth_lost(reply: Reply) -> bool:
    return reply.status in (401, 403) or _code(reply) in AUTH_CODES


def _today(record: dict) -> bool:
    """流水记录的创建时间（毫秒时间戳）是不是配置时区下的今天；豆包的签到周期按北京时间算。"""
    stamp = timestamp(record.get("create_time_ms"))
    if not stamp:
        return False
    try:
        return datetime.fromtimestamp(stamp, ZoneInfo(config.TIMEZONE)).date() == config.today()
    except (OverflowError, OSError, ValueError):
        return False


def _iso_time(value) -> str:
    """毫秒时间戳 → 本地时区 ISO 时间字符串（和 config.now 一个口径）；解析不了返回空串。"""
    stamp = timestamp(value)
    if not stamp:
        return ""
    try:
        return datetime.fromtimestamp(stamp, ZoneInfo(config.TIMEZONE)).replace(tzinfo=None).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return ""


class DoubaoAdapter(HttpAdapter):
    platform_key = "doubao"
    platform_name = "豆包"
    capabilities = ("probe", "checkin", "balance", "claim")

    def prepare(self) -> None:
        super().prepare()
        self.cookie = cookie_header_of(self.cred)
        if not self.cookie:
            raise CredentialError("缺少 cookie，请填 www.doubao.com 登录后的 Cookie 串")
        names = {part.partition("=")[0].strip() for part in self.cookie.split(";") if "=" in part}
        if not names & set(SESSION_COOKIES):
            raise CredentialError("Cookie 里没有 sessionid 类登录 Cookie（sessionid / sessionid_ss / sid_tt / sid_guard），"
                                  "请填 www.doubao.com 登录后的 Cookie")

    def _headers(self) -> dict:
        return {"Content-Type": "application/json", "Accept": "application/json, text/plain, */*",
                "Accept-Language": "zh-CN", "Origin": SITE, "User-Agent": CLIENT_UA, "Referer": REFERER,
                "Agw-Js-Conv": "str", "Cookie": self.cookie}

    def _post(self, path: str, payload: dict) -> Reply:
        params = {**CLIENT_PARAMS, **device_ids(self.cookie), "web_tab_id": str(uuid.uuid4())}
        return self.send("POST", f"{SITE}{path}?{urlencode(params)}", self._headers(), json_body=payload)

    def _read(self, what: str, path: str, payload: dict) -> dict:
        """读接口的统一出口：登录失效和其它失败都带着翻好的结果冒泡。"""
        reply = self._post(path, payload)
        if _auth_lost(reply):
            raise _ApiFailure(AdapterResult(
                result="no_session", session_valid=False, code=_label(reply),
                message=f"登录态已失效（{what}返回 {_label(reply)}），请重新登录豆包网页版后更新 Cookie"))
        if not _ok(reply):
            raise _ApiFailure(AdapterResult(
                result="failed", code=_label(reply),
                message=f"{what}失败（HTTP {reply.status}：{_message(reply)}）"))
        return _data(reply)

    def _detail(self) -> dict:
        return self._read("活动详情", DETAIL_PATH, {"campaign_group_code": CAMPAIGN_GROUP})

    def profile_brief(self) -> dict:
        """当前登录账号的公开资料（只读）：nickname 是可读昵称，user_name 是内部登录名。"""
        return self._read("账号资料", PROFILE_PATH, {})

    def nickname(self) -> str:
        """从账号资料接口取真实昵称；登录失效 / 接口失败抛 _ApiFailure，由调用方决定是否忽略。"""
        self.prepare()             # 直接调用（不经 _guard）时也要先整理凭据与 Cookie
        brief = self.profile_brief().get("profile_brief")
        return _text(brief, "nickname") if isinstance(brief, dict) else ""

    def _records(self) -> list[dict]:
        records = self._read("额度流水", RECORDS_PATH, {"page_size": 100}).get("records")
        return [record for record in records if isinstance(record, dict)] if isinstance(records, list) else []

    @staticmethod
    def _today_record(records: list[dict]) -> dict | None:
        """额度流水里今天的 daily_signin 记录就是已签的铁证。"""
        return next((record for record in records
                     if str(record.get("task_code")) == SIGNIN_TASK and _today(record)), None)

    def _probe(self) -> AdapterResult:
        try:
            data = self._detail()
        except _ApiFailure as e:
            return e.result
        state = _checkin_state(data)
        done = bool(state.get("checked_in_today"))
        points, _basis = _balance_points(data)
        self._remember_nickname()
        return AdapterResult(result="ok", points_after=points or 0, streak_days=_number(state.get("continuous_days")) or 0,
                             message=f"登录态正常，今日{'已' if done else '未'}签到",
                             detail={"today_checked_in": done, "points": points,
                                     "last_checkin_date": _text(state, "last_checkin_date")})

    def _remember_nickname(self) -> None:
        """凭据里存的是内部登录名（user_xxx）时，顺手从账号资料接口取可读昵称，经 credential_update 写回。

        只补旧凭据（导入时没拿到昵称）：正常凭据已有昵称，不再多发一次请求。取不到不影响探活结果。
        """
        if not doubao_internal_username(str(self.cred.get("username") or "")):
            return
        try:
            name = self.nickname()
        except Exception:
            return
        if name and not doubao_internal_username(name):
            self.credential_update = {**self.credential_update, "username": name}

    def _checkin(self) -> AdapterResult:
        try:
            records = self._records()
        except _ApiFailure as e:
            return e.result
        if (record := self._today_record(records)) is not None:
            return self._with_balance(AdapterResult(result="already", message="额度流水里已有今天的每日签到记录",
                                                     gained_points=_number(record.get("amount")) or 0))
        if self.dry_run:
            return AdapterResult(result="dry_run", message="dry_run：今日未签到，未发起签到")

        # 只发这一次写请求：不发合成的 landing/report 点击事件，也不再换载荷重试（见模块说明）
        reply = self._post(CHECKIN_PATH, CHECKIN_PAYLOAD)
        if _auth_lost(reply):
            return AdapterResult(result="no_session", session_valid=False, code=_label(reply), writes=1,
                                 message=f"登录态已失效（签到返回 {_label(reply)}），请重新登录豆包网页版后更新 Cookie")
        if _ok(reply):
            return self._from_ok(reply)
        if _code(reply) != SIGNIN_CLOSED:
            return AdapterResult(result="failed", code=_label(reply), writes=1,
                                 message=f"签到被拒（{_label(reply)}：{_message(reply)}）")

        # 710010702：先复核，详情说已签、或流水出现记录，就不能算失败
        try:
            if _checkin_state(self._detail()).get("checked_in_today"):
                return self._with_balance(AdapterResult(result="already", code=str(SIGNIN_CLOSED), writes=1,
                                                         message="活动详情显示今天已签到"))
            if self._today_record(self._records()) is not None:
                return self._with_balance(AdapterResult(result="already", code=str(SIGNIN_CLOSED), writes=1,
                                                         message="复核时额度流水已出现今天的签到记录"))
        except _ApiFailure:
            pass
        return AdapterResult(result="failed", code=str(SIGNIN_CLOSED), writes=1, needs_browser=True,
                             message="平台拒绝签到（710010702）：登录态与读接口正常，但签到写接口被网关拦下——"
                                     "裸 HTTP 缺活动页前端 SDK 的签名与设备参数（a_bogus / msToken 等），"
                                     "反复裸写还可能让整个会话被平台限流（社区排查：此后连客户端里手工点也提示失败）。"
                                     "已改走「浏览器点击」或「客户端接管」通道在官方活动页点原生按钮；"
                                     "若两者也被拒，请在豆包客户端里重新登录（换一份新会话）后再试")

    def _from_ok(self, reply: Reply) -> AdapterResult:
        data = _data(reply)
        gained = _number(data.get("reward_amount")) or 0
        # checked_in 是前端的判据；idempotent 表示今天已经签过、这次是重复请求
        if data.get("checked_in") or data.get("checked_in_today"):
            return self._with_balance(AdapterResult(result="ok", gained_points=gained, writes=1,
                                                     message=f"签到成功 +{gained} 积分" if gained else "签到成功"))
        if data.get("idempotent"):
            return self._with_balance(AdapterResult(result="already", gained_points=gained, writes=1,
                                                     message="今日已签到（重复请求）"))
        # 接口回了 code 0 但没带确认标志：以额度流水为准
        try:
            record = self._today_record(self._records())
        except _ApiFailure as e:
            # 写请求可能已经生效，复核又没做成：按冷却处理，下一次先查流水，查到了就记成已签
            return AdapterResult(result="cooldown", code=e.result.code or "unconfirmed", writes=1,
                                 retry_after=NETWORK_RETRY_AFTER,
                                 message=f"签到接口返回成功，但没能复核额度流水（{e.result.message}），稍后自动复核")
        if record is None:
            return AdapterResult(result="failed", code=str(_code(reply)), writes=1,
                                 message="签到接口返回成功，但额度流水里没有今天的签到记录")
        return self._with_balance(AdapterResult(result="ok", gained_points=_number(record.get("amount")) or gained, writes=1,
                                                 message="签到成功（额度流水已出现今日签到）"))

    def _balance(self) -> AdapterResult:
        try:
            data = self._detail()
        except _ApiFailure as e:
            return e.result
        points, basis = _balance_points(data)
        if points is None:
            return AdapterResult(result="no_entry", message="活动详情里没有额度总量，按本地流水记账")
        return AdapterResult(result="ok", points_before=points, points_after=points,
                             streak_days=_number(_checkin_state(data).get("continuous_days")) or 0,
                             message="余额查询成功", detail=_balance_detail(data, points, basis))

    def _with_balance(self, result: AdapterResult) -> AdapterResult:
        """豆包的连续签到天数和额度在同一个接口里：补余额时一并带回平台上报的连续天数。"""
        try:
            balance = self._balance()
        except NetworkError:
            return result
        if balance.result == "ok":
            result.points_after = balance.points_after
            result.detail["points"] = balance.points_after
            if balance.streak_days and not result.streak_days:
                result.streak_days = balance.streak_days
        return result

    def points_detail(self, days: int = 30, limit: int = 30) -> dict:
        """F111：豆包真实积分详情（只读）——活动详情里的额度总量 + 额度流水里的逐笔发放记录。

        `quota/records` 只有发放（每日签到 / 任务奖励，amount 是正数；一次最多取前 100 条），没有逐笔消耗接口；
        packages / expiries 也拿不到，按「暂未提供」如实标注，不拿本地账本冒充。
        """
        def clamp(value, low, high, default):
            try:
                return max(low, min(int(value or default), high))
            except (TypeError, ValueError):
                return default
        days, limit = clamp(days, 1, 365, 30), clamp(limit, 1, 100, 30)
        try:
            self.prepare()
        except CredentialError as e:
            return {"ok": False, "supported": True, "error": f"凭据不可用：{e}"}
        name = self.platform_name or "豆包"
        usage = {"ok": False, "error": f"{name} 暂未通过公开接口提供逐笔消耗流水",
                 "items": [], "total_count": 0, "consumed_points": None}
        try:
            data = self._detail()
        except _ApiFailure as e:
            return {"ok": False, "supported": True, "code": e.result.code, "error": e.result.message}
        points, basis = _balance_points(data)
        if points is None:
            return {"ok": False, "supported": True, "code": "no_balance", "error": f"{name} 活动详情里没有额度总量"}
        cutoff = time.time() - days * 86400
        try:
            records = self._records()
            error = None
        except _ApiFailure as e:
            records, error = [], e.result.message
        items = []
        for record in records:
            stamp = timestamp(record.get("create_time_ms"))
            if not stamp or stamp < cutoff:
                continue
            amount = _number(record.get("amount"))
            items.append({"ts": _iso_time(record.get("create_time_ms")),
                          "change": None if amount is None else round(float(amount), 2),
                          "package_type": "", "source": _text(record, "task_name") or _text(record, "task_code"),
                          "change_type": _text(record, "task_code"), "expires_at": "",
                          "package_id": str(record.get("record_id") or "")})
        items.sort(key=lambda it: it["ts"], reverse=True)
        charge = ({"ok": True, "error": "", "items": items[:limit], "total_count": len(items)}
                  if error is None else {"ok": False, "error": error, "items": [], "total_count": 0})
        detail = _balance_detail(data, points, basis)
        return {"ok": True, "supported": True, "days": days, "limit": limit,
                "fetched_at": config.now().isoformat(timespec="seconds"),
                "balance": {"points": int(points), "points_exact": points, "total": None, "used": None,
                            "is_subscribed": False, "balance_basis": basis,
                            "cumulative_issued": detail.get("cumulative_issued")},
                "balance_basis": basis, "cumulative_issued": detail.get("cumulative_issued"),
                "expiry_note": detail.get("expiry_note", ""),
                "packages": [], "packages_supported": False, "active_package_count": 0, "expiries": [],
                "records_supported": True, "usage": usage, "charge": charge}

    def _claim(self, max_writes: int) -> AdapterResult:
        try:
            data = self._detail()
        except _ApiFailure as e:
            return e.result
        tasks = _claimable(data)
        if not tasks:
            return AdapterResult(result="already", message="没有可领的任务奖励")
        notes, failures, gained, writes = [], [], 0, 0
        for task in tasks:
            if writes >= max_writes:
                failures.append(f"已达本次写请求上限（{max_writes}），其余任务奖励没领")
                break
            task_id = task["task_id"]
            try:
                reply = self._post(CLAIM_PATH, {"task_id": task_id})
            except NetworkError as e:
                # 领奖是多步写流程：这一步结果未知就停手，不拿后面的任务接着写（口径 S3 + S4）
                return write_result_unknown("豆包任务领奖", writes=writes + 1,
                                            detail={"task_id": task_id, "claimed": list(notes),
                                                    "network_error": str(e)[:120]})
            writes += 1
            if _auth_lost(reply):
                return AdapterResult(result="no_session", session_valid=False, code=_label(reply), writes=writes,
                                     message=f"登录态已失效（领奖返回 {_label(reply)}），请重新登录豆包网页版后更新 Cookie")
            if reply.status >= 500:
                # 服务端 5xx：平台可能已经领了，只是响应丢了。结果未知，停止后续领取，当天不自动重发
                return write_result_unknown("豆包任务领奖", writes=writes,
                                            detail={"task_id": task_id, "claimed": list(notes),
                                                    "http_status": reply.status},
                                            reason=f"HTTP {reply.status}")
            if _ok(reply):
                gained += task["reward"]
                notes.append(f"「{task['title']}」+{task['reward']} 积分" if task["reward"] else f"「{task['title']}」已领取")
            else:
                failures.append(f"「{task['title']}」{_message(reply)}")
        if failures and not notes:
            return AdapterResult(result="failed", code="claim_failed", writes=writes,
                                 message="任务领奖没有成功的项：" + "；".join(failures))
        return AdapterResult(result="ok", code="0", gained_points=gained, writes=writes,
                             message=f"任务领奖完成，领取 {len(notes)} 项" + (f"，{len(failures)} 项没领成" if failures else ""),
                             detail={"notes": notes, "failures": failures})
