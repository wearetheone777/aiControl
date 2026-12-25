"""请求模板驱动的通用适配器：自建签到站、New API 中转站、任何只有 HTTP 接口的平台。

边界（docs/PLAN-github-fusion.md P6）：
  - 只允许 https；主机名解析到回环 / 链路本地地址的直接拒（保存模板时校验一次，发请求前再拦一次）。
    内网地址是允许的——自建 New API 网关常常就在局域网里。
    注意：这里是"检查时解析"，与真正发请求之间存在 DNS 重绑定的窗口；要绝对隔离请靠出站防火墙。
  - 模板里的 {字段} 从凭据 JSON 取值，另有 {today} / {date}（当天）、{ts}（当前时间）、{unix}（秒级时间戳）。
    整串只有一个占位符时保留原类型（数字 / 布尔 / 对象），否则做文本替换。
  - 判定用一小组条件：每条 {"path", "op", "value"}，同一组内全部满足才算命中。
    op 支持 eq / ne / in / gt / lt / exists / truthy / contains。
  - 一次调用只发一遍，失败不重试；何时再试由 runner 的补跑阶梯决定。

模板形状：
{
  "base_url": "https://newapi.example.com",
  "headers": {"Authorization": "Bearer {token}"},          # 所有步骤共用的请求头
  "steps": {
    "probe":   {"method": "GET", "path": "/api/user/", "points": "data.quota"},
    "checkin": {"method": "POST", "path": "/api/sign_in", "body": {"day": "{today}"},
                "success": [{"path": "message", "eq": "success"}],
                "already": [{"path": "message", "eq": "already sign in"}],
                "session": [{"path": "code", "eq": 401}],
                "gained": "data.quota"},
    "balance": {"method": "GET", "path": "/api/user/", "points": "data.quota"}
  }
}
步骤可以只给其中几个：没有 checkin 步骤就如实说"没有签到接口"；probe 缺省时用 balance 代替。
points / gained / streak / message 都是取值路径，可以不写：points 不写时按常见字段名（quota、balance、
points、credits、left_score、total_amount…）在响应里自动认余额，所以配完先用「测试」核对一下认出来的数对不对。
"""
from __future__ import annotations

import ipaddress
import re
import socket
from datetime import datetime
from urllib.parse import urlencode, urlsplit

from .. import config
from .base import AdapterResult, write_result_unknown
from .credentials import load
from .http import HttpAdapter, NetworkError, _NO_BODY, dig

ALLOWED_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
ALLOWED_STEPS = ("probe", "checkin", "balance")
OPS = ("eq", "ne", "in", "gt", "lt", "exists", "truthy", "contains")


def _status_codes(wanted) -> set[int]:
    """把模板里的 status 选择器归一成状态码集合：单个 int / 数字字符串或它们的数组都接受，
    解析不出的项跳过；一个有效值都没有时返回空集合（调用方回退为「HTTP 2xx 即成功」）。"""
    items = wanted if isinstance(wanted, (list, tuple, set)) else [wanted]
    out: set[int] = set()
    for item in items:
        try:
            out.add(int(item))
        except (TypeError, ValueError):
            continue
    return out


def _is_status_code(value) -> bool:
    if isinstance(value, bool):
        return False
    try:
        code = int(value)
    except (TypeError, ValueError):
        return False
    return 100 <= code <= 599
_PLACEHOLDER = re.compile(r"\{([a-zA-Z0-9_.]+)\}")
# 浏览器兜底的触发特征（§3.7 条件②）：Cloudflare / Turnstile 质询页
CHALLENGE_MARKERS = ("cdn-cgi/challenge-platform", "challenges.cloudflare.com", "turnstile")


def detect_browser_reason(reply) -> str:
    """HTTP 响应是否符合浏览器兜底的三类触发条件；不符合返回空串。

    ① 质询页特征 → "challenge"；② 返回 HTML（接口改版 / 需要前端渲染）→ "html_response"；
    ③ 登录失效由 _step 在 session 条件命中时标 "browser_session"（那种响应本身是 JSON）。
    """
    text = getattr(reply, "text", "") or ""
    lowered = text.lower()
    if any(marker in lowered for marker in CHALLENGE_MARKERS):
        return "challenge"
    if getattr(reply, "body", None) is None and text.lstrip().lower().startswith("<"):
        return "html_response"
    return ""


class TemplateError(ValueError):
    """模板本身不合法或指向了不允许的地址。"""


# ---------------------------------------------------------------- 地址安全
def _ip_blocked(ip) -> bool:
    return ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved


def host_allowed(host: str) -> bool:
    """主机名是否可以访问。回环、链路本地、组播、保留段都拒；解析不了的交给请求自己报错。"""
    if not host or host.lower() == "localhost":
        return False
    try:
        return not _ip_blocked(ipaddress.ip_address(host))
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return True
    return not any(_ip_blocked(ipaddress.ip_address(info[4][0])) for info in infos)


def check_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise TemplateError(f"自定义平台只允许 https：{url}")
    if not parts.hostname:
        raise TemplateError(f"地址里没有主机名：{url}")
    if not host_allowed(parts.hostname):
        raise TemplateError(f"地址指向本机或链路本地网络，自定义平台不允许：{parts.hostname}")
    return url


# ---------------------------------------------------------------- 模板校验
def _check_conditions(conds, where: str, problems: list[str]) -> None:
    if conds is None:
        return
    if not isinstance(conds, list) or not all(isinstance(c, dict) for c in conds):
        problems.append(f"{where} 必须是条件数组，每项是对象")
        return
    for cond in conds:
        if not isinstance(cond.get("path"), str) or not cond["path"]:
            problems.append(f"{where} 的每条条件都要有 path")
        if normalize_condition(cond) is None:
            ops = "、".join(OPS)
            problems.append(f"{where} 的条件看不懂，要写 {{\"path\": ..., \"eq\": ...}} 或 {{\"path\": ..., \"op\": ..., \"value\": ...}}（op 可用：{ops}）")
            continue
        op = normalize_condition(cond)["op"]
        if op in ("eq", "ne", "gt", "lt", "contains") and normalize_condition(cond).get("value") is None:
            problems.append(f"{where} 的 {op} 条件缺比较值")
        if op == "in" and not isinstance(normalize_condition(cond).get("value"), list):
            problems.append(f"{where} 的 in 条件 value 必须是数组")


def _check_step(name: str, step, problems: list[str]) -> None:
    if not isinstance(step, dict):
        problems.append(f"步骤 {name} 必须是对象")
        return
    method = str(step.get("method", "GET")).upper()
    if method not in ALLOWED_METHODS:
        problems.append(f"步骤 {name} 的方法不支持：{method}")
    if not isinstance(step.get("path"), str) or not step["path"]:
        problems.append(f"步骤 {name} 要有 path")
    for key in ("headers", "body", "query", "form"):
        if key in step and not isinstance(step[key], dict):
            problems.append(f"步骤 {name} 的 {key} 必须是对象")
    for key in ("success", "already", "session", "fail"):
        _check_conditions(step.get(key), f"{name}.{key}", problems)
    for key in ("points", "gained", "streak", "message"):
        if key in step and not isinstance(step[key], str):
            problems.append(f"步骤 {name} 的 {key} 要写成取值路径字符串")
    if "status" in step:
        status = step["status"]
        items = status if isinstance(status, (list, tuple, set)) else [status]
        if not items or not all(_is_status_code(x) for x in items):
            problems.append(f"步骤 {name} 的 status 要写成 HTTP 状态码（100–599）或它们的数组")


def validate_template(template) -> list[str]:
    """返回模板的问题清单；空列表表示可用。"""
    if not isinstance(template, dict):
        return ["模板必须是 JSON 对象"]
    problems = []
    base = template.get("base_url")
    if not isinstance(base, str) or not base.strip():
        problems.append("base_url 必填")
    else:
        try:
            check_url(base)
        except TemplateError as e:
            problems.append(str(e))
    if "headers" in template and not isinstance(template["headers"], dict):
        problems.append("headers 必须是对象")
    steps = template.get("steps")
    if not isinstance(steps, dict) or not steps:
        problems.append("steps 至少要有一个步骤（probe / checkin / balance）")
        return problems
    unknown = sorted(set(steps) - set(ALLOWED_STEPS))
    if unknown:
        problems.append(f"不认识的步骤：{'、'.join(unknown)}（可用：{'/'.join(ALLOWED_STEPS)}）")
    for name in ALLOWED_STEPS:
        if name in steps:
            _check_step(name, steps[name], problems)
    if "checkin" not in steps and "balance" not in steps and "probe" not in steps:
        problems.append("至少要有一个能用的步骤")
    return problems


# ---------------------------------------------------------------- 取值与渲染
def normalize_condition(cond: dict) -> dict | None:
    """两种写法都收：简写 {"path": "code", "eq": 0} 与完整写法 {"path": "code", "op": "eq", "value": 0}。"""
    if not isinstance(cond, dict):
        return None
    path = cond.get("path", "")
    if "op" in cond:
        op = cond["op"]
        if op not in OPS:
            return None
        return {"path": path, "op": op, "value": cond.get("value")}
    for op in OPS:
        if op in cond:
            return {"path": path, "op": op, "value": cond[op]}
    return {"path": path, "op": "truthy", "value": None} if "value" not in cond else None


def lookup(body, path: str):
    """按点号路径取值；某一段取不到时按 data / result / resp / response 信封再找一次。"""
    if not path:
        return body
    node = body
    for part in path.split("."):
        if isinstance(node, dict):
            if part in node:
                node = node[part]
                continue
            found = dig(node, part)
            if found is not None:
                node = found
                continue
        return None
    return node


def _matches(cond: dict, body) -> bool:
    cond = normalize_condition(cond) or {}
    value = lookup(body, cond.get("path", ""))
    op = cond.get("op", "eq")
    want = cond.get("value")
    if op == "exists":
        return value is not None
    if op == "truthy":
        return bool(value)
    if value is None:
        return False
    if op == "eq":
        return value == want or str(value) == str(want)
    if op == "ne":
        return not (value == want or str(value) == str(want))
    if op == "in":
        return value in (want or []) or str(value) in [str(w) for w in (want or [])]
    if op == "contains":
        return str(want) in (value if isinstance(value, str) else str(value))
    try:
        if op == "gt":
            return float(value) > float(want)
        if op == "lt":
            return float(value) < float(want)
    except (TypeError, ValueError):
        return False
    return False


def _all(conds, body) -> bool:
    return bool(conds) and all(_matches(c, body) for c in conds)


def hint(step: dict, reply) -> str:
    """平台给的一句人话：先按 message 路径取，再认常见的 msg / message 字段；没有就返回空串。
    失败信息另走 reply.error()（那种时候把响应片段贴出来是有用的）。"""
    value = lookup(reply.body, step["message"]) if step.get("message") else None
    if isinstance(value, str) and value.strip():
        return value.strip()
    for key in ("msg", "message", "error", "detail"):
        value = reply.dict.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def render(value, ctx: dict):
    """把模板里的 {占位符} 换成凭据 / 内置值。整串只有一个占位符时保留原类型。"""
    if isinstance(value, str):
        only = _PLACEHOLDER.fullmatch(value.strip())
        if only and only.group(1) in ctx:
            return ctx[only.group(1)]
        return _PLACEHOLDER.sub(lambda m: "" if m.group(1) not in ctx else str(ctx[m.group(1)]), value)
    if isinstance(value, dict):
        return {k: render(v, ctx) for k, v in value.items()}
    if isinstance(value, list):
        return [render(v, ctx) for v in value]
    return value


def _number(value) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


# 步骤里没配 points 路径时，按这些常见字段名在响应里找余额（本仓库接过的平台用过的名字都在这里）。
# 匹配时不分大小写、忽略下划线：TotalCredits / total_credits / totalcredits 都认
POINT_FIELDS = ("quota", "balance", "points", "credits", "left_score", "total_amount", "total_credits",
                "remain", "remaining")
_NORM = re.compile(r"[^a-z0-9]")


MAX_NODES = 2000  # auto_points 单次遍历的键数上限：防止超宽响应把 CPU 拖垮


def auto_points(body) -> int | None:
    """没配 points 路径时的兜底：在响应里按常见字段名找余额，只认数字，认不出来返回 None。
    先看字段名有多像余额（POINT_FIELDS 的顺序），一样接近时取靠外层的；不进数组——流水、奖品列表里的 points 不是余额。"""
    order = {_NORM.sub("", name): rank for rank, name in enumerate(POINT_FIELDS)}
    best = None
    budget = [MAX_NODES]

    def walk(node, depth: int) -> None:
        nonlocal best
        if not isinstance(node, dict) or depth > 6 or budget[0] <= 0:
            return
        for key, value in node.items():
            if budget[0] <= 0:
                break
            budget[0] -= 1
            rank = order.get(_NORM.sub("", str(key).lower()))
            number = _number(value) if rank is not None else None
            if number is not None and (best is None or (rank, depth) < best[:2]):
                best = (rank, depth, number)
            walk(value, depth + 1)

    walk(body, 0)
    return best[2] if best else None


# ---------------------------------------------------------------- 适配器
class GenericAdapter(HttpAdapter):
    """按模板发请求、按条件判结果的通用适配器。"""

    channel = "http"
    verified = True

    def __init__(self, credential: str | None = None, dry_run: bool = False, transport=None,
                 template: dict | None = None, platform_key: str = "custom", platform_name: str = "自定义平台"):
        super().__init__(credential, dry_run, transport)
        self.platform_key = platform_key
        self.platform_name = platform_name
        self.template = template or {}
        self.steps = self.template.get("steps") or {}
        self.capabilities = tuple(key for key in ALLOWED_STEPS if key in self.steps) or ("probe",)

    def prepare(self) -> None:
        cred = load(self.credential)
        today = config.today().isoformat()
        now = datetime.now()
        self.ctx = {**cred, "today": today, "date": today,
                    "ts": now.strftime("%Y-%m-%dT%H:%M:%S"), "unix": int(now.timestamp())}

    # ---- 内部：跑一个步骤
    def _step(self, name: str) -> AdapterResult:
        step = self.steps.get(name)
        if not step:
            return AdapterResult(result="no_entry", code="no_entry",
                                 message=f"{self.platform_name} 没有配置{'签到' if name == 'checkin' else '余额' if name == 'balance' else '登录态检查'}接口")
        method = str(step.get("method", "GET")).upper()
        is_write = name == "checkin" and method not in ("GET", "HEAD")
        try:
            url = check_url(self.template.get("base_url", "").rstrip("/") + str(render(step["path"], self.ctx)))
        except TemplateError as e:
            # 请求期才暴露的地址问题（模板保存后被 DNS 重绑定到本机等）：翻成失败结果，
            # 不能让 TemplateError 冒泡成 500（_guard 只兜 CredentialError / NetworkError）
            return AdapterResult(result="failed", code="template_url",
                                 message=f"模板地址在请求期被拦：{e}")
        headers = {**render(self.template.get("headers") or {}, self.ctx), **render(step.get("headers") or {}, self.ctx)}
        query = render(step.get("query") or {}, self.ctx)
        if query:
            url += ("&" if "?" in url else "?") + urlencode({k: "" if v is None else v for k, v in query.items()})
        body = render(step["body"], self.ctx) if isinstance(step.get("body"), dict) else _NO_BODY
        form = render(step["form"], self.ctx) if isinstance(step.get("form"), dict) else None
        try:
            reply = self.send(method, url, headers, body, form)
        except NetworkError as e:
            if is_write:
                # 自定义平台幂等性未知：网络超时/中断不自动重试，明确告知结果未知
                return write_result_unknown(f"{self.platform_name} 签到", writes=1,
                                            detail={"network_error": str(e)[:120]})
            raise

        # 浏览器兜底的两种"响应形状"：质询页 / HTML。先判它们，避免把登录页当成
        # "没有等到的成功标志"，也让 runner 知道改走浏览器还有戏
        browser_reason = detect_browser_reason(reply)
        if browser_reason:
            label = "人机验证页" if browser_reason == "challenge" else "HTML 页面（接口没有返回 JSON）"
            return AdapterResult(result="failed", code=browser_reason, needs_browser=True,
                                 message=f"平台返回了{label}；改走浏览器通道可能可以完成",
                                 detail={"status": reply.status, "needs_browser": browser_reason})

        wanted = step.get("status")
        if wanted is None:
            status_ok = reply.ok
        else:
            codes = _status_codes(wanted)
            status_ok = reply.status in codes if codes else reply.ok
        # 余额：模板写了路径就按路径取；没写就按常见字段名在响应里找
        points = (_number(lookup(reply.body, step["points"])) if step.get("points") else auto_points(reply.body))
        gained = _number(lookup(reply.body, step["gained"])) if step.get("gained") else None
        streak = _number(lookup(reply.body, step["streak"])) if step.get("streak") else None
        note = lookup(reply.body, step["message"]) if step.get("message") else None
        detail = {"status": reply.status}
        if points is not None:
            detail["points"] = points
        if streak is not None:
            detail["streak_days"] = streak
        text = note if isinstance(note, str) and note.strip() else reply.error()

        if _all(step.get("session"), reply.body):
            return AdapterResult(result="no_session", session_valid=False, code=str(reply.status),
                                 message=f"登录态失效：{text}", detail=detail, needs_browser=True)
        if name == "checkin" and _all(step.get("already"), reply.body):
            # 平台自己说了"今天已签"，就别再叠一句"今天已经签过了"
            return AdapterResult(result="already", points_after=points,
                                 message=hint(step, reply) or "今天已经签过了", detail=detail)
        if status_ok and _all(step.get("fail"), reply.body):
            return AdapterResult(result="failed", code=str(reply.status), message=f"平台说没成功：{text}",
                                 detail=detail)
        if not status_ok:
            if is_write and reply.status >= 500:
                # 既有测试锁定 ("failed", "500")：保留结果码，同时打上结果未知标记并提示到平台确认
                detail.update(write_result="unknown", confirm_required=True)
                return AdapterResult(result="failed", code=str(reply.status),
                                     message=f"HTTP {reply.status}：{text}；结果未知，请到平台确认后再决定是否重试",
                                     detail=detail, writes=1)
            return AdapterResult(result="failed", code=str(reply.status), message=f"HTTP {reply.status}：{text}",
                                 detail=detail)
        if step.get("success") is not None and not _all(step["success"], reply.body):
            return AdapterResult(result="failed", code=str(reply.status),
                                 message=f"响应里没有等到的成功标志：{text}", detail=detail)
        if name == "checkin":
            return AdapterResult(result="ok", points_after=points, gained_points=gained or 0,
                                 streak_days=streak or 0, message=f"签到成功：{text}", detail=detail,
                                 writes=0 if method == "GET" else 1)
        # 只读步骤成功时给一句人话，别把整段响应贴到面板上（失败才需要看原文）
        fallback = "登录态检查通过" if name == "probe" else "余额查询成功"
        return AdapterResult(result="ok", points_after=points or 0,
                             message=hint(step, reply) or fallback, detail=detail)

    # ---- 对外三个动作
    def _probe(self) -> AdapterResult:
        if "probe" in self.steps:
            return self._step("probe")
        if "balance" in self.steps:
            result = self._step("balance")
            if result.result == "ok":
                result.message = f"登录态正常，余额 {result.points_after}"
                result.detail["points"] = result.points_after
            return result
        return AdapterResult(result="no_entry", code="no_entry",
                             message=f"{self.platform_name} 没有只读的探测接口，请直接配 probe 或 balance 步骤")

    def _checkin(self) -> AdapterResult:
        if "checkin" not in self.steps:
            return AdapterResult(result="no_entry", code="no_entry", message=f"{self.platform_name} 没有签到接口")
        if self.dry_run:
            return AdapterResult(result="dry_run", message="dry_run：自定义平台只查不做，未发起领取")
        result = self._step("checkin")
        return self._with_balance(result) if result.result in ("ok", "already") else result

    def _balance(self) -> AdapterResult:
        if "balance" not in self.steps:
            return AdapterResult(result="no_entry", message=f"{self.platform_name} 没有余额接口，按本地流水记账")
        result = self._step("balance")
        if result.result != "ok":
            return result
        if "points" not in result.detail:
            # 既没配路径、也没在响应里认出余额：别把 0 当余额写进账本，宁可如实说查不到
            return AdapterResult(result="no_entry", code="no_points_path",
                                 message=f"{self.platform_name} 的 balance 步骤没配 points 取值路径，响应里也没认出余额字段",
                                 detail=result.detail)
        result.points_before = result.points_after = result.detail["points"]
        return result
