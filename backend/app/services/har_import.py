"""F08：从 HAR 文件归纳自定义平台的请求模板草稿。

HAR 是浏览器开发者工具「网络」面板「另存为 HAR」出来的 JSON：一次会话里每个请求的地址、请求头、请求体和
响应都在里面。手写一份模板（形状见 adapters/generic.py）得自己找三样东西——签到 / 查余额 / 查登录态是哪几个
接口、凭据怎么带、余额在响应的哪个字段——这些 HAR 里都有，所以这里替用户先猜一份草稿，面板里过目、改完再保存。

只猜、只读：这里不落库、不联网。HAR 里的凭据（Cookie、Authorization、查询串或请求体里的 token）一律不进
草稿：认出来的换成凭据字段的占位符 {字段名}；拿不准的请求头宁可不带，并在 notes 里说一声，让用户手工补。
猜错很正常（地址里带 sign 的未必是签到），所以草稿一定要人看过再保存。
"""
from __future__ import annotations

import json
import re
from urllib.parse import parse_qsl, quote, urlsplit, urlunsplit

from ..adapters.generic import POINT_FIELDS

MAX_ENTRIES = 3000            # 再多的请求只看前这么多条（HAR 动辄几十 MB）
MAX_RESPONSE = 256 * 1024     # 单个响应体只读这么多字符
MAX_BODY = 16 * 1024          # 请求体超过这个大小就不带进草稿
STATIC_EXT = (".js", ".mjs", ".css", ".map", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico", ".bmp",
              ".woff", ".woff2", ".ttf", ".eot", ".otf", ".html", ".htm")
SIGN_WORDS = ("sign_in", "signin", "sign-in", "checkin", "check_in", "check-in", "qiandao", "daily", "claim",
              "attendance", "clock_in", "clockin")
BALANCE_WORDS = ("balance", "quota", "credit", "point", "score", "wallet", "stat", "summary", "profile", "user",
                 "self", "me", "info", "account")
GAINED_WORDS = ("award", "gained", "gain", "reward", "added", "grant", "bonus", "receive", "checkin_points",
                "signin_points")
WRITE_METHODS = ("POST", "PUT", "PATCH")
# 请求头名字 → 它在模板里对应的凭据字段。认出来的值换成 {字段名}；别的请求头只带 SAFE_HEADERS 里那几样
AUTH_HEADERS = {"x-api-key": "api_key", "api-key": "api_key", "apikey": "api_key", "x-access-token": "access_token",
                "access-token": "access_token", "x-auth-token": "token", "x-token": "token",
                "private-token": "token", "cookie": "cookie"}
SECRET_NAME = re.compile(r"token|key|auth|sign|secret|session|sid|cookie|csrf|jwt|credential|password", re.I)
SAFE_HEADERS = ("accept", "accept-language", "content-type", "origin", "referer", "user-agent", "x-requested-with")
# 这些由 HTTP 客户端自己管，写进模板只会添乱
SKIP_HEADERS = ("host", "content-length", "connection", "accept-encoding", "cache-control", "pragma", "priority",
                "range", "te", "upgrade-insecure-requests", "if-none-match", "if-modified-since")
FIELD_LABELS = {"token": "访问令牌（Authorization）", "api_key": "API Key", "access_token": "access_token",
                "cookie": "Cookie（整串）"}
FIELD_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,39}")
DATE_VALUE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def draft(har) -> dict:
    """从 HAR 里挑出签到 / 查余额 / 查登录态的请求，给出一份自定义平台的草稿。

    返回 {"key", "name", "note", "fields", "template", "notes"}：形状和面板的保存接口一致，notes 是猜测依据和
    要人核对的地方。HAR 里认不出任何接口时抛 ValueError。
    """
    entries = _entries(har)
    if not entries:
        raise ValueError("这份 HAR 里没有可用的接口请求：只看 https 的接口，静态资源和 HTML 页面不算")
    origin = max((e["origin"] for e in entries), key=lambda h: sum(1 for e in entries if e["origin"] == h))
    host = urlsplit(origin).hostname or ""
    same = [e for e in entries if e["origin"] == origin]
    notes: list[str] = []
    secrets = _collect_secrets(same)
    checkin = _pick(same, SIGN_WORDS, WRITE_METHODS) or _pick(same, SIGN_WORDS, ("GET",))
    balance = _pick_balance(same)
    probe = balance or next((e for e in same if e["method"] == "GET" and e["status"] == 200 and e["json"] is not None
                             and _has_auth(e)), None)
    if not (checkin or balance or probe):
        raise ValueError(f"这份 HAR 里没认出可用的接口（只认登录后返回 JSON 的请求；出现最多的主机是 {host}）")

    headers = _common_headers(checkin or balance or probe, secrets, notes)
    steps = {}
    if probe:
        steps["probe"] = _step(probe, secrets)
        points = _points_path(probe["json"])
        if points:
            steps["probe"]["points"] = points
    if checkin:
        steps["checkin"] = _step(checkin, secrets)
        conds = _success_conds(checkin["json"])
        if conds:
            steps["checkin"]["success"] = conds
        gained = _points_path(checkin["json"], GAINED_WORDS, exact=False)
        if gained:
            steps["checkin"]["gained"] = gained
    if balance:
        steps["balance"] = _step(balance, secrets)
        points = _points_path(balance["json"])
        if points:
            steps["balance"]["points"] = points
    if not checkin:
        notes.append("没找到像签到接口的请求（地址里带 sign_in / checkin / claim 之类的写入请求）：只生成了查询类的步骤，"
                     "要签到请手工补上 checkin")
    elif checkin["method"] == "GET":
        notes.append(f"签到接口猜的是 {checkin['method']} {checkin['path']}：地址里带 sign / checkin 但它是只读的 GET，"
                     f"可能只是查询签到的状态——请核对，真的签到接口如果是别的请求请手工改")
    if checkin and "success" not in steps["checkin"]:
        notes.append("签到接口的响应里没有 success / message / code 这类能判断成没成的字段：请手工补一条 success 条件")
    if "session" not in steps.get("checkin", {}):
        notes.append("HAR 里看不出来「登录失效」时长什么样：建议给 probe / checkin 补一条 session 条件，"
                     "比如 {\"path\": \"code\", \"eq\": 401}")
    if not secrets:
        notes.append("没在 HAR 里认出凭据：请手工加一个凭据字段，并在请求头里写成 \"名字\": \"{字段名}\"")
    for field in sorted({s["field"] for s in secrets}):
        values = {s["value"] for s in secrets if s["field"] == field}
        if len(values) > 1:
            notes.append(f"「{field}」在这份 HAR 里前后出现过 {len(values)} 个不同的值（可能中途刷新过）：草稿里统一写成 "
                         f"{{{field}}}，添加账号时填现在还有效的那一个")

    template = _scrub({"base_url": origin, "headers": headers, "steps": steps}, secrets)
    return {"key": _key_for(host), "name": host[:40], "note": "从 HAR 导入的草稿，保存前请核对",
            "fields": [_field(s["field"]) for s in secrets if s["first"]],
            "template": template, "notes": notes}


# ---------------------------------------------------------------- 读 HAR

def _entries(har) -> list[dict]:
    """HAR 里值得看的请求：https、不是静态资源、不是 HTML 页面。附带解析好的响应 JSON。"""
    log = har.get("log") if isinstance(har, dict) else None
    if not isinstance(log, dict) or not isinstance(log.get("entries"), list):
        raise ValueError("不像 HAR 文件：顶层要有 log.entries（浏览器开发者工具「网络」面板导出的那种）")
    out = []
    for raw in log["entries"][:MAX_ENTRIES]:
        if not isinstance(raw, dict):
            continue
        req, resp = raw.get("request") or {}, raw.get("response") or {}
        if not isinstance(req, dict) or not isinstance(resp, dict):
            continue
        url = str(req.get("url") or "")
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            continue
        origin = _origin(parts)
        if not origin:
            continue
        path = parts.path.lower()
        if path.endswith(STATIC_EXT):
            continue
        content = resp.get("content") or {}
        mime = str(content.get("mimeType") or "").lower()
        if mime.startswith(("text/html", "image/")):
            continue
        headers = [(str(h.get("name") or ""), str(h.get("value") or "")) for h in req.get("headers") or []
                   if isinstance(h, dict) and h.get("name")]
        post = req.get("postData") if isinstance(req.get("postData"), dict) else {}
        out.append({"method": str(req.get("method") or "GET").upper(), "host": parts.hostname.lower(),
                    "origin": origin,
                    "path": parts.path, "query": parts.query, "headers": headers, "post": post,
                    "status": resp.get("status"), "json": _json_of(content, mime)})
    return out


def _origin(parts) -> str:
    """https + 主机 + 显式端口；用户信息不要，非标准端口必须保留。"""
    try:
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return ""
    if not host:
        return ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{parts.scheme}://{host}" + (f":{port}" if port else "")


def _json_of(content, mime: str):
    text = content.get("text")
    if not isinstance(text, str) or not text or len(text) > MAX_RESPONSE:
        return None
    if "json" not in mime and not text.lstrip().startswith(("{", "[")):
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


# ---------------------------------------------------------------- 凭据：认出来，换成占位符

def _collect_secrets(entries) -> list[dict]:
    """HAR 里出现的凭据值。每一项 {field, value}：模板里用 {field} 代替 value，凭据字段里多一项 field。

    同一个字段出现几个不同的值（令牌中途刷新过）时每个值都算凭据、都会被替换掉，字段只留一个。
    """
    found: list[dict] = []
    seen = set()

    def add(field, value):
        if not field or not value or len(value) < 6:
            return
        if (field, value) in seen:
            return
        seen.add((field, value))
        found.append({"field": field, "value": value, "first": not any(s["field"] == field for s in found)})

    for e in entries:
        for name, value in e["headers"]:
            low = name.lower()
            if low == "authorization":
                scheme, _, rest = value.partition(" ")
                if scheme.lower() == "bearer" and rest.strip():
                    add("token", rest.strip())
                elif value.strip():
                    add("token", value.strip())
            elif low == "cookie":
                for pair in value.split(";"):
                    _, _, v = pair.strip().partition("=")
                    if len(v) >= 8:
                        add("cookie", v)
                if value.strip():
                    add("cookie", value.strip())
            elif low in AUTH_HEADERS:
                add(AUTH_HEADERS[low], value.strip())
        for k, v in _params(e):
            if SECRET_NAME.search(k):
                add(_field_name(k), v)
    return found


def _params(entry) -> list[tuple[str, str]]:
    """查询串 + 请求体里的参数。"""
    out = [(k, v) for k, v in parse_qsl(entry["query"], keep_blank_values=True)]
    body = _body_of(entry)
    if isinstance(body, dict):
        out += [(str(k), "" if v is None else str(v)) for k, v in body.items()]
    return out


def _has_auth(entry) -> bool:
    names = {name.lower() for name, _ in entry["headers"]}
    return "authorization" in names or "cookie" in names or any(
        SECRET_NAME.search(k) for k, _ in parse_qsl(entry["query"], keep_blank_values=True))


def _common_headers(entry, secrets, notes) -> dict:
    out = {}
    for name, value in entry["headers"]:
        low = name.lower()
        if low.startswith("sec-") or low in SKIP_HEADERS:      # Sec-Fetch-* / Sec-CH-UA 这些由浏览器自己带
            continue
        if low == "referer":
            safe = _safe_referer(value)
            if safe:
                out[name] = safe
                if safe != value:
                    notes.append("请求头「Referer」的查询串、片段和账号信息已移除，只保留协议、主机、端口和路径")
            continue
        field = "token" if low == "authorization" else AUTH_HEADERS.get(low)
        if field:
            scheme, _, rest = value.partition(" ")
            out[name] = f"Bearer {{token}}" if (low == "authorization" and scheme.lower() == "bearer" and rest.strip()) \
                else "{" + field + "}"
            continue
        if low in SAFE_HEADERS or (not _looks_secret(name, value) and len(value) <= 200):
            masked = _mask(value, secrets)
            if masked:
                out[name] = masked
            continue
        notes.append(f"请求头「{name}」没带进模板：看着像凭据。接口要是需要它，手工写成 \"Name\": \"{{字段名}}\"，"
                     f"并在凭据字段里加上这一项")
    return out


def _safe_referer(value: str) -> str:
    """Referer 常带 ?token= / ?code=：草稿只留不含凭据的 scheme、host、port、path。"""
    try:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return ""
        origin = _origin(parts)
        return urlunsplit((parts.scheme, origin.split("://", 1)[1], parts.path, "", "")) if origin else ""
    except ValueError:
        return ""


def _looks_secret(name: str, value: str) -> bool:
    if SECRET_NAME.search(name):
        return True
    return len(value) >= 24 and " " not in value and not value.startswith(("http://", "https://"))


def _field_name(name: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", name)
    if not FIELD_KEY.match(name):
        name = "token"
    return name


def _mask(text: str, secrets) -> str:
    for s in sorted(secrets, key=lambda s: -len(s["value"])):
        if s["value"] and s["value"] in text:
            text = text.replace(s["value"], "{" + s["field"] + "}")
    return text


def _scrub(obj, secrets):
    """最后一道：草稿里任何地方只要还带着凭据的值，一律换成占位符。"""
    if isinstance(obj, dict):
        return {k: _scrub(v, secrets) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub(v, secrets) for v in obj]
    if isinstance(obj, str):
        return _mask(obj, secrets)
    return obj


# ---------------------------------------------------------------- 挑请求、拼步骤

def _pick(entries, words, methods) -> dict | None:
    return next((e for e in entries if e["method"] in methods and e["status"] and e["status"] < 400
                 and any(w in e["path"].lower() for w in words)), None)


def _pick_balance(entries) -> dict | None:
    ok = [e for e in entries if e["method"] == "GET" and e["status"] == 200 and e["json"] is not None
          and _points_path(e["json"])]
    return next((e for e in ok if any(w in e["path"].lower() for w in BALANCE_WORDS)), ok[0] if ok else None)


def _step(entry, secrets) -> dict:
    query = _mask_query(entry["query"], secrets)
    step = {"method": entry["method"], "path": entry["path"] + (("?" + query) if query else "")}
    body = _body_of(entry)
    if isinstance(body, dict) and body:
        masked = _freeze(_scrub(body, secrets))
        if _size(masked) <= MAX_BODY:
            step["body"] = masked
    return step


def _freeze(obj):
    """请求体里「当天」的东西换成内置占位符：日期字符串 → {date}，10 位的时间戳 → {unix}。
    照抄 HAR 里的值的话，第二天再签到发出去的还是录制那天的日期。"""
    if isinstance(obj, dict):
        return {k: _freeze(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_freeze(v) for v in obj]
    if isinstance(obj, str) and DATE_VALUE.match(obj):
        return "{date}"
    if isinstance(obj, int) and not isinstance(obj, bool) and 10 ** 9 <= obj < 10 ** 10:
        return "{unix}"
    return obj


def _mask_query(query: str, secrets) -> str:
    """查询串里每个参数的值换成占位符后的样子。花括号不能转义：模板靠 {字段名} 认占位符。"""
    pairs = []
    for k, v in parse_qsl(query, keep_blank_values=True):
        if k.startswith("utm_") or k == "_" or (k.startswith("_") and v.isdigit()):   # 统计参数、防缓存的随机数
            continue
        pairs.append(f"{quote(k, safe='')}={quote(_mask(v, secrets), safe='{}')}")
    return "&".join(pairs)


def _body_of(entry):
    post = entry["post"]
    text = post.get("text")
    mime = str(post.get("mimeType") or "").lower()
    if isinstance(text, str) and text and len(text) <= MAX_BODY:
        if "json" in mime or text.lstrip().startswith(("{", "[")):
            try:
                body = json.loads(text)
            except ValueError:
                body = None
            if isinstance(body, dict):
                return body
    params = post.get("params")
    if isinstance(params, list) and params:
        return {str(p.get("name")): str(p.get("value") or "") for p in params if isinstance(p, dict) and p.get("name")}
    return None


def _size(obj) -> int:
    try:
        return len(json.dumps(obj, ensure_ascii=False))
    except (TypeError, ValueError):
        return MAX_BODY + 1


# ---------------------------------------------------------------- 响应里找字段

def _points_path(body, words=POINT_FIELDS, exact=True) -> str | None:
    """响应 JSON 里第一个叫这些名字、值是数字的字段，返回它的取值路径（a.b.c，只往下找四层）。

    exact=False 时名字里带着这些词就算（找「到账多少」用：quota_awarded / gained_points 这类拼法太多）。"""
    queue = [(body, "")]
    for _ in range(400):
        if not queue:
            break
        node, path = queue.pop(0)
        if not isinstance(node, dict) or path.count(".") >= 4:
            continue
        for key, value in node.items():
            here = f"{path}.{key}" if path else str(key)
            name = str(key).lower()
            hit = name in words if exact else any(w in name for w in words)
            if hit and isinstance(value, (int, float)) and not isinstance(value, bool):
                return here
            queue.append((value, here))
    return None


def _success_conds(body):
    """签到接口成功时的响应长什么样：按 success / code / message 给一组条件；看不出来就不给。"""
    if not isinstance(body, dict):
        return None
    if isinstance(body.get("success"), bool):
        return [{"path": "success", "truthy": body["success"]}]
    if isinstance(body.get("code"), int) and not isinstance(body["code"], bool):
        return [{"path": "code", "eq": body["code"]}]
    for key in ("message", "msg"):
        value = body.get(key)
        if isinstance(value, str) and 0 < len(value) <= 60:
            return [{"path": key, "eq": value}]
    return None


def _key_for(host: str) -> str:
    """平台标识取主机名的第一段（newapi.example.com → newapi）；不像标识或是内置平台的名字就用 custom_site。"""
    from . import custom_service
    label = re.sub(r"[^a-z0-9]+", "-", host.split(".")[0].lower()).strip("-")
    if len(label) < 2 or len(label) > 24 or not label[0].isalpha():
        return "custom_site"
    if label in custom_service.RESERVED:
        return label[:19] + "_site"
    return label


def _field(key: str) -> dict:
    return {"key": key, "label": FIELD_LABELS.get(key, key)[:40], "secret": True, "required": True, "placeholder": ""}
