"""F43 补 HTTPDNS（DoH）：上游域名先用 DNS over HTTPS 解析成 IP，再按 IP 建连，SNI 与 Host 仍是原域名。

为什么要有它：系统 DNS 被污染 / 被劫持 / 解析不出来时（入口熔断已经把「DNS 失败」归为入口级故障，
见 adapters/entries.py），换一个入口不一定有第二个域名可用；这里改用 HTTPS 上的 DNS 拿 A / AAAA 记录，
把 URL 的主机名换成解析出的 IP 去连接。TLS 的 server_hostname（SNI 与证书校验）用 httpx / httpcore 的
`sni_hostname` 扩展保留成原域名，Host 头也写回原域名——上游看到的仍是原来的站点。

规则（本轮定下的口径）：

  · 默认关闭，面板「设置 → DNS 解析（DoH）」里打开，属于整台设备的设置（services/settings.py 的
    GLOBAL_KEYS，多用户下只有管理员能改），因为网关线程与后台任务都要读它；
  · 地址族：auto = IPv4 优先，没有 A 记录再试 AAAA；v4 / v6 = 只用一种；
  · DoH 查询自己走 httpx 的普通请求（不吃账号绑定的出站代理），超时 3 秒；查询失败 / 超时 / 非 200 /
    Status 非 0 / 没有记录都返回空，调用方原样用系统 DNS 的 URL——DoH 永远不能让一个请求直接失败；
  · 结果按 DNS 记录的 TTL 缓存（夹在 30 秒到 1 小时之间），空结果 / 失败缓存 30 秒，免得 DoH 不通时
    每个请求都白等一次超时；
  · 只改写直连请求（没有绑定出站代理的账号）。HTTP(S) 代理的 CONNECT 隧道用的是 URL 里的主机名，
    httpcore 在隧道 / 转发代理模式下不认 sni_hostname 扩展，把 URL 换成 IP 会让 CONNECT 打到 IP 上、
    TLS 校验按 IP 找不到证书；SOCKS 虽然认这个扩展，为保持规则一致也一起跳过：绑了代理就交给代理解析；
  · 只改适配器 JsonClient（签到 / 余额 / 探测等）与网关上游 `_attempt` / 模型配额探测，通知、WebDAV
    同步、代理出口检测、官方抽奖这些通用服务不改；
  · 多 DoH 端点：httpdns_endpoint 可以用英文逗号分隔填多个地址，解析时并发向所有端点问同一个问题，
    最先返回有效记录（连上了、200 JSON、Status 0 且有对应记录）的生效，其余线程不再等；
    空答案 / Status 非 0 / 网络错误的端点不会抢先生效，也不会挡住还在问的健康端点；
    全部失败才当 DoH 不可用。只填一个地址时行为与以前完全一样；
  · 多 IP 轮询：同一域名解析出多个 A / AAAA 记录时，按请求在列表里轮流选（第一个请求仍是第一个 IP）；
    列表变了就从新列表的第一个重新开始。轮询状态只在进程内，clear_cache() 一并清掉。

默认 DoH 是阿里 DNS 的 JSON 接口 https://223.5.5.5/resolve（用 IP 访问，不依赖系统 DNS 解析 DoH 服务器；
2026-12-21 本机实测该地址返回 `{"Status":0,...,"Answer":[{"type":1,"TTL":...,"data":"..."}]}`）。
接口形状：GET <endpoint>?name=<host>&type=A|AAAA，带 Accept: application/dns-json，
返回 Status（0 = 成功）+ Answer[{type, TTL, data}]（1 = A，28 = AAAA，CNAME 等其它类型忽略）。
"""
from __future__ import annotations

import ipaddress
import queue
import threading
import time
import urllib.parse

import httpx

from . import settings as st

FAMILIES = {"auto": "IPv4 优先，没有 IPv4 再试 IPv6", "v4": "只用 IPv4", "v6": "只用 IPv6"}
DEFAULT_FAMILY = "auto"
DEFAULT_ENDPOINT = "https://223.5.5.5/resolve"
QUERY_TIMEOUT = 3.0
MIN_TTL = 30.0
MAX_TTL = 3600.0
DEFAULT_TTL = 60.0
FAIL_TTL = 30.0

# 测试 / 冒烟把 DoH 请求指到本地假端点的钩子；None 走真实网络
TRANSPORT: httpx.BaseTransport | None = None

_CACHE: dict[tuple[str, str, str], tuple[float, list[str]]] = {}
_CACHE_LOCK = threading.Lock()
_RR: dict[str, tuple[tuple[str, ...], int]] = {}
_RR_LOCK = threading.Lock()


def enabled() -> bool:
    return bool(st.get("httpdns_enabled"))


def current_family() -> str:
    value = str(st.get("httpdns_family") or "").strip().lower()
    return value if value in FAMILIES else DEFAULT_FAMILY


def current_endpoint() -> str:
    return str(st.get("httpdns_endpoint") or "").strip() or DEFAULT_ENDPOINT


def split_endpoints(raw) -> list[str]:
    """把 httpdns_endpoint 拆成端点列表：英文逗号分隔，去空格、去重；空值回落默认端点。"""
    text = str(raw or "").strip()
    if not text:
        return [DEFAULT_ENDPOINT]
    out: list[str] = []
    for part in text.split(","):
        one = part.strip()
        if one and one not in out:
            out.append(one)
    return out or [DEFAULT_ENDPOINT]


def current_endpoints() -> list[str]:
    return split_endpoints(current_endpoint())


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()
    with _RR_LOCK:
        _RR.clear()


def _pick_ip(host: str, ips) -> str:
    """按请求在解析出的 IP 列表里轮流选：第一次取第一个，列表变了从新列表第一个重新开始。"""
    pool = tuple(ips)
    key = str(host or "").strip().lower()
    with _RR_LOCK:
        state = _RR.get(key)
        if state is None or state[0] != pool:
            index = 0
            _RR[key] = (pool, 1 % len(pool))
        else:
            index = state[1] % len(pool)
            _RR[key] = (pool, (index + 1) % len(pool))
    return pool[index]


def parse_answer(payload, rtype: str) -> tuple[list[str], float]:
    """把 DoH JSON 响应里的 A / AAAA 记录挑出来：([ip, ...], 最小 TTL)。别的类型（CNAME 等）忽略。"""
    want = 1 if str(rtype).upper() == "A" else 28
    version = 4 if want == 1 else 6
    if not isinstance(payload, dict) or payload.get("Status", 0) not in (0, "0"):
        return [], 0.0
    ips: list[str] = []
    ttls: list[float] = []
    for answer in payload.get("Answer") or []:
        if not isinstance(answer, dict) or answer.get("type") != want:
            continue
        try:
            addr = ipaddress.ip_address(str(answer.get("data") or "").strip())
        except ValueError:
            continue
        if addr.version != version:
            continue
        text = str(addr)
        if text not in ips:
            ips.append(text)
        ttl = answer.get("TTL")
        if isinstance(ttl, (int, float)) and not isinstance(ttl, bool) and ttl > 0:
            ttls.append(float(ttl))
    return ips, (min(ttls) if ttls else 0.0)


def ask(endpoint: str, host: str, rtype: str, *, transport=None, timeout: float = QUERY_TIMEOUT):
    """发一次 DoH 查询。返回 ([ip, ...], TTL)；连不上 / 非 200 / 不是 JSON / Status 非 0 / 响应形状不对返回 None（和「查到了但没记录」分开）。"""
    sep = "&" if "?" in endpoint else "?"
    url = f"{endpoint}{sep}" + urllib.parse.urlencode({"name": host, "type": rtype})
    try:
        with httpx.Client(timeout=timeout, transport=transport or TRANSPORT) as client:
            resp = client.get(url, headers={"accept": "application/dns-json"})
    except (httpx.HTTPError, ValueError):
        return None
    if resp.status_code != 200:
        return None
    try:
        payload = resp.json()
    except ValueError:
        return None
    if not isinstance(payload, dict) or payload.get("Status", 0) not in (0, "0"):
        return None        # DNS 本身没答对（SERVFAIL / NXDOMAIN 等）：当这个端点失败，不让空结果胜出
    if payload.get("Answer") is not None and not isinstance(payload.get("Answer"), list):
        return None
    return parse_answer(payload, rtype)


def _ask_race(ask_fn, endpoints: list[str], host: str, rtype: str):
    """向所有 DoH 端点并发问同一个问题：最先返回带有效记录的端点生效。

    空答案（([], 0.0)）或错误（None）都不能抢先生效，也不会把还在问的健康端点挡掉：先记下第一个
    有效的空答案，继续等其它端点；有端点给出记录就立刻用它，全部都没记录时返回空答案，全部失败返回 None。
    """
    if len(endpoints) == 1:
        return ask_fn(endpoints[0], host, rtype)
    results: queue.Queue = queue.Queue()

    def run(one: str) -> None:
        try:
            got = ask_fn(one, host, rtype)
        except Exception:      # noqa: BLE001 —— 单个端点出错当它没答上来，等其它端点
            got = None
        results.put(got)

    for one in endpoints:
        threading.Thread(target=run, args=(one,), daemon=True).start()
    empty = None
    for _ in endpoints:
        got = results.get()
        if got is None:
            continue
        try:
            found = got[0]
        except (TypeError, IndexError, KeyError):
            continue
        if found:
            return got
        if empty is None:
            empty = got
    return empty


def resolve(host: str, *, fam: str | None = None, ep: str | None = None, now: float | None = None,
            query_fn=None) -> list[str]:
    """按地址族把主机名解析成 IP 列表（带 TTL 缓存）。解析不出来 / DoH 不可用返回空列表。"""
    ep = ep or current_endpoint()
    fam = fam or current_family()
    if fam not in FAMILIES:
        fam = DEFAULT_FAMILY
    name = str(host or "").strip().lower().rstrip(".")
    if not name:
        return []
    endpoints = split_endpoints(ep)
    now = time.time() if now is None else now
    key = (",".join(endpoints), name, fam)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached is not None and cached[0] > now:
            return list(cached[1])
    ask_fn = query_fn or ask
    types = {"auto": ("A", "AAAA"), "v4": ("A",), "v6": ("AAAA",)}[fam]
    ips: list[str] = []
    ttl = 0.0
    for rtype in types:
        got = _ask_race(ask_fn, endpoints, name, rtype)
        if got is None:
            break          # DoH 本身不可用：不再试下一种记录，直接按空结果缓存一小会儿
        found, one_ttl = got
        if found:
            ips, ttl = list(found), float(one_ttl or 0.0)
            break
    life = max(MIN_TTL, min(MAX_TTL, ttl or DEFAULT_TTL)) if ips else FAIL_TTL
    with _CACHE_LOCK:
        _CACHE[key] = (now + life, ips)
    return list(ips)


def _skip_host(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    name = host.lower()
    return name == "localhost" or name.endswith(".localhost")


def rewrite(url: str, headers=None, *, use_proxy: bool = False, fam: str | None = None,
            ep: str | None = None, now: float | None = None, query_fn=None):
    """把 URL 的主机名换成 DoH 解析出的 IP，并给出要带的 Host 头与 extras 扩展。

    返回 (url, headers, extensions)。关闭 / 有代理 / 本来就是 IP / localhost / 解析不到 / 出任何错时
    原样返回，绝不因为 DoH 让一个请求失败。
    """
    out_headers = dict(headers or {})
    try:
        if use_proxy or not enabled():
            return url, out_headers, {}
        parts = urllib.parse.urlsplit(str(url))
        scheme = parts.scheme.lower()
        if scheme not in ("http", "https") or not parts.hostname:
            return url, out_headers, {}
        host = parts.hostname
        if _skip_host(host):
            return url, out_headers, {}
        try:
            port = parts.port
        except ValueError:
            return url, out_headers, {}
        ips = resolve(host, fam=fam, ep=ep, now=now, query_fn=query_fn)
        if not ips:
            return url, out_headers, {}
        ip = _pick_ip(host, ips)
        default_port = 443 if scheme == "https" else 80
        shown_port = port if port not in (None, default_port) else None
        # 原域名 + 非默认端口：和 httpx 自己生成的 Host 头一致
        host_value = host if shown_port is None else f"{host}:{shown_port}"
        target = f"[{ip}]" if ":" in ip else ip
        userinfo = ""
        if parts.username is not None:
            userinfo = parts.username + (f":{parts.password}" if parts.password is not None else "") + "@"
        netloc = f"{userinfo}{target}" + (f":{shown_port}" if shown_port is not None else "")
        new_url = urllib.parse.urlunsplit((scheme, netloc, parts.path, parts.query, parts.fragment))
        if not any(str(k).lower() == "host" for k in out_headers):
            out_headers["Host"] = host_value
        extensions = {"sni_hostname": host} if scheme == "https" else {}
        return new_url, out_headers, extensions
    except Exception:      # noqa: BLE001 —— DoH 是增强项，任何意外都退回系统 DNS 的原 URL
        return url, out_headers, {}
