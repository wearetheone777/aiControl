"""网关配置：开关、选号策略、保留阈值、池顺序、模型路由。都存在 settings 表里，面板可改。

网关与面板同端口、同监听地址，路径前缀 /gateway（§3.10）。默认关闭：
把账号额度以兼容协议开放出去是有风险的动作，要用户在面板上明确打开。
监听地址不是环回时强制要求至少有一个启用的 Key（见 server.require_keys）。
"""
from __future__ import annotations

import ipaddress
import json
import re

from .. import config, db

STRATEGIES = {"expire": "最早过期优先", "balance": "余额最多优先", "round": "轮询",
              "weighted": "加权随机（余额 × 成功率）", "p2c": "P2C（成功率 / 延迟二选一）"}
# F05 / F54 跨域合池：同一平台的国内版与国际版账号怎么进池
CROSS_DOMAIN = {"merge": "国内国际混在一个池", "cn_first": "先用国内，国内都不可用才用国际",
                "off": "不混池，只走国内"}
DEFAULT_POOL_ORDER = ["workbuddy", "trae", "qoder", "codearts", "badazi"]
KNOWN_POOLS = ("workbuddy", "trae", "qoder", "codearts", "badazi")
KEYS = ("gateway_enabled", "gateway_strategy", "gateway_keep_balance", "gateway_pool_order",
        "gateway_account_concurrency", "gateway_max_switches", "gateway_sticky_minutes",
        "gateway_keepalive_seconds", "gateway_model_routes", "gateway_timeout_seconds",
        "gateway_ip_allowlist", "gateway_ip_blacklist", "gateway_probe_minutes", "gateway_extra_headers",
        # F05 / F54：同一平台国内 / 国际双域的合池策略
        "gateway_cross_domain",
        # P1-5 推理 token 成本护栏（默认全关）
        "gateway_reasoning_effort_default", "gateway_reasoning_token_budget", "gateway_request_timeout_s")
DEFAULTS = {
    "gateway_enabled": False,
    "gateway_strategy": "expire",
    "gateway_keep_balance": 50,          # 低于这个余额的账号不参与网关
    "gateway_pool_order": DEFAULT_POOL_ORDER,
    "gateway_account_concurrency": 1,    # 单账号同时在跑几个请求
    "gateway_max_switches": 3,           # 一个请求最多换几个账号
    "gateway_sticky_minutes": 5,         # 同一会话粘在同一账号的时长
    "gateway_keepalive_seconds": 15,     # SSE 空闲多久发一次注释帧
    "gateway_model_routes": {},          # 模型名 → 池（覆盖默认顺序）
    "gateway_timeout_seconds": 180,      # 上游整体超时
    "gateway_ip_allowlist": [],          # 允许访问网关的来源 IP / CIDR，空表示不限
    # F124 入站 IP 黑名单（参考 wb2api-panel security.ip_blacklist）：单个 IP 或 CIDR，命中即 403 ip_blocked，
    # 不选号、不写请求日志（扫描流量不再刷面板）。黑名单优先于白名单。
    "gateway_ip_blacklist": [],
    # F46 冷却自动测活：每 N 分钟对冷却中的账号做一次只读探测，登录态恢复了就提前放回池子；0 = 关闭
    "gateway_probe_minutes": 30,
    # F51 对话隐私头：随每个上游请求带上的自定义头（头名 → 值），如 X-Private-Data；上游已设置的同名头不覆盖
    "gateway_extra_headers": {},
    # merge 国内国际混在一个池里（老行为）；cn_first 先用国内、国内都不可用才用国际；
    # off 不混池，只走国内（国际账号不进这个池）
    "gateway_cross_domain": "merge",
    # P1-5 推理 token 成本护栏（来自到期池实测：dumate max_tokens=80 实际 reasoning 16,822 tokens / 176s）：
    # 先观测后拦截、默认全关；只对明确支持的上游（目前 Qoder）注入默认档位，不改变默认对外响应行为
    "gateway_reasoning_effort_default": "",   # 调用方没带档位时注入的默认档位；空串 = 关闭（不注入）
    "gateway_reasoning_token_budget": 0,      # 单请求 reasoning 累计估算超过该值则中止并收尾 length；0 = 关闭
    "gateway_request_timeout_s": 0,           # 单请求墙钟总超时（秒）；0 = 关闭（沿用各上游 httpx 超时）
}

# RFC 7230 的 token：头名只允许这些字符
_HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")


# F40 补 能力字段：模型路由条目上可声明「这个公开模型名」的上下文窗口 / 最大输出 / 是否推理模型，
# /v1/models 据此带出。只作展示，不参与选号、不改写请求、不计费；数字支持 128k 这种千位写法。
_CAPS_CONTEXT = {"ctx", "context", "context_length"}
_CAPS_OUTPUT = {"out", "output", "max_output", "max_output_tokens", "max_tokens"}
_CAPS_REASONING = {"reasoning", "reason", "think", "thinking"}
_CAPS_LIMITS = {"context_length": 10_000_000, "max_output_tokens": 1_000_000}


def clean_route_caps(value) -> dict:
    """把面板传来的能力串解析成归一化字段：{context_length?, max_output_tokens?, reasoning?}。

    接受字符串（空白分隔，如「ctx=128k reasoning out=8k」）或已经归一化的 dict。无法识别的项抛
    ValueError（接口回 422）。只放声明过的字段，没声明的键根本不出现。
    """
    if value is None:
        return {}
    if isinstance(value, dict):
        # 已经归一化的 dict（备份导入、API 直接传）：只认三个能力键，其它键（pool / model）不是能力，跳过
        tokens = []
        if value.get("context_length") is not None:
            tokens.append(f"ctx={value['context_length']}")
        if value.get("max_output_tokens") is not None:
            tokens.append(f"out={value['max_output_tokens']}")
        if value.get("reasoning"):
            tokens.append("reasoning")
    elif isinstance(value, str):
        tokens = value.replace("，", " ").replace(",", " ").split()
    else:
        raise ValueError("能力要写成「ctx=128k reasoning out=8k」这样的串")
    out: dict = {}
    for token in tokens:
        if not token:
            continue
        name, sep, raw = token.partition("=")
        name = name.strip().lower()
        if not sep:
            if name in _CAPS_REASONING:
                out["reasoning"] = True
                continue
            raise ValueError(f"能力「{token}」不认识，可用：ctx=… / out=… / reasoning")
        num = raw.strip().lower().replace("_", "").replace(",", "")
        factor = 1
        if num.endswith("k"):
            factor, num = 1000, num[:-1]
        try:
            amount = int(num) * factor
        except ValueError:
            raise ValueError(f"能力「{token}」的数不是整数") from None
        if amount <= 0:
            raise ValueError(f"能力「{token}」要大于 0")
        if name in _CAPS_CONTEXT:
            key = "context_length"
        elif name in _CAPS_OUTPUT:
            key = "max_output_tokens"
        else:
            raise ValueError(f"能力「{token}」不认识，可用：ctx / context、out / max_output、reasoning")
        if amount > _CAPS_LIMITS[key]:
            raise ValueError(f"能力「{token}」超出上限 {_CAPS_LIMITS[key]}")
        out[key] = amount
    return out


def clean_extra_headers(value) -> dict:
    """校验并归一化自定义出站头：必须是 {头名: 值} 的对象（也接受 JSON 字符串），头名是 RFC 7230 token，
    值必须是字符串且不能有换行（防止把一条头拆成两条、伪造请求头）。"""
    if isinstance(value, str):
        value = json.loads(value.strip() or "{}")               # 不是合法 JSON 时抛 ValueError → 422
    if not isinstance(value, dict):
        raise ValueError("gateway_extra_headers 要是一个 JSON 对象（头名 → 值）")
    headers = {}
    for raw_name, item in value.items():
        name = str(raw_name).strip()
        if not _HEADER_NAME.match(name):
            raise ValueError(f"请求头名不合法：{name}")
        if name.lower() in {item.lower() for item in headers}:
            raise ValueError(f"请求头 {name} 重复了（头名不分大小写）")
        if not isinstance(item, str):
            raise ValueError(f"请求头 {name} 的值要是字符串")
        if "\r" in item or "\n" in item:
            raise ValueError(f"请求头 {name} 的值里不能有换行")
        headers[name] = item.strip()
    return headers


RANGES = {"gateway_keep_balance": (0, 10 ** 9), "gateway_account_concurrency": (1, 32),
          "gateway_max_switches": (0, 10), "gateway_sticky_minutes": (0, 240),
          "gateway_keepalive_seconds": (1, 120), "gateway_timeout_seconds": (10, 1800),
          "gateway_probe_minutes": (0, 1440),
          "gateway_reasoning_token_budget": (0, 1_000_000), "gateway_request_timeout_s": (0, 3600)}
REASONING_EFFORT_CHOICES = ("", "none", "low", "medium", "high")


def get(key: str):
    # 网关设置是全局的（owner_id=0），不按当前用户隔离；读取时显式绕开请求作用域
    with db.owner_scope(None):
        row = db.one("SELECT value FROM settings WHERE key = ? AND owner_id = 0", (key,))
    if row is None:
        return DEFAULTS[key]() if callable(DEFAULTS[key]) else DEFAULTS[key]
    value = json.loads(row["value"])
    if key == "gateway_enabled":
        return bool(value)
    if key == "gateway_pool_order":
        # 老库保存的池顺序可能没有后来新增的池（如百度搭子）：自动追加在末尾，避免新池永远不被选中
        saved = [str(p).strip().lower() for p in value if str(p).strip()] if isinstance(value, list) else []
        return saved + [p for p in DEFAULT_POOL_ORDER if p not in saved]
    return value


def snapshot() -> dict:
    return {key: get(key) for key in KEYS}


def update(body: dict) -> dict:
    """面板保存设置：只认白名单键，值做类型与范围校验。"""
    changes: dict = {}
    for key, value in (body or {}).items():
        if key not in KEYS:
            raise ValueError(f"不认识网关设置：{key}")
        if key == "gateway_enabled":
            # 只认真正的布尔值：字符串 "false" / "0"、数字、空串都报 422，不能静默当成「开」——
            # 网关一开就是对外（非环回监听时）暴露账号池，bool("false") 是 True 会把关着的网关打开
            if not isinstance(value, bool):
                raise ValueError("gateway_enabled 必须是布尔值（true / false）")
            changes[key] = value
        elif key == "gateway_strategy":
            if value not in STRATEGIES:
                raise ValueError("gateway_strategy 只能是：" + " / ".join(STRATEGIES))
            changes[key] = value
        elif key == "gateway_pool_order":
            pools = [str(p).strip().lower() for p in (value or []) if str(p).strip()]
            if not pools:
                raise ValueError("gateway_pool_order 不能为空")
            changes[key] = pools
        elif key == "gateway_model_routes":
            if not isinstance(value, dict):
                raise ValueError("gateway_model_routes 要是一个对象（模型名 → 池，或模型名 → {pool, model}）")
            routes = {}
            for model, target in value.items():
                name = str(model).strip()
                if not name or target is None:
                    continue
                if isinstance(target, dict):
                    pool = str(target.get("pool") or "").strip().lower()
                    upstream = str(target.get("model") or "").strip()
                    # 能力可以走 "caps" 声明串，也可以已经在条目上平铺（备份导入、API 直接传归一化形状）
                    caps = clean_route_caps(target["caps"] if "caps" in target else target)
                    caps = {k: v for k, v in caps.items() if k in ("context_length", "max_output_tokens", "reasoning")}
                    if not pool and not upstream and not caps:
                        continue
                    if pool and pool not in KNOWN_POOLS:
                        raise ValueError(f"模型路由「{name}」的池不认识：{pool}")
                    routes[name] = ({"pool": pool} if pool else {}) | ({"model": upstream} if upstream else {}) | caps
                else:
                    pool = str(target).strip().lower()
                    if not pool:
                        continue
                    if pool not in KNOWN_POOLS:
                        raise ValueError(f"模型路由「{name}」的池不认识：{pool}")
                    routes[name] = pool
            changes[key] = routes
        elif key == "gateway_extra_headers":
            changes[key] = clean_extra_headers(value)
        elif key == "gateway_cross_domain":
            if value not in CROSS_DOMAIN:
                raise ValueError("gateway_cross_domain 只能是：" + " / ".join(CROSS_DOMAIN))
            changes[key] = value
        elif key == "gateway_reasoning_effort_default":
            if not isinstance(value, str):
                raise ValueError("gateway_reasoning_effort_default 要是字符串（空 / none / low / medium / high）")
            effort = value.strip().lower()
            if effort not in REASONING_EFFORT_CHOICES:
                raise ValueError("gateway_reasoning_effort_default 只能是：空（关闭）/ none / low / medium / high")
            changes[key] = effort
        elif key in ("gateway_reasoning_token_budget", "gateway_request_timeout_s"):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
                raise ValueError(f"{key} 要是一个整数")
            low, high = RANGES[key]
            if not low <= int(value) <= high:
                raise ValueError(f"{key} 要在 {low} 到 {high} 之间")
            changes[key] = int(value)
        elif key in ("gateway_ip_allowlist", "gateway_ip_blacklist"):
            label = "白名单" if key == "gateway_ip_allowlist" else "黑名单"
            if not isinstance(value, list):
                if key == "gateway_ip_allowlist":
                    raise ValueError("gateway_ip_allowlist 要是 IP / CIDR 字符串数组")
                raise ValueError("gateway_ip_blacklist 要是 IP / CIDR 字符串数组")
            networks = []
            for item in value:
                text = str(item).strip()
                if not text:
                    continue
                try:
                    if "/" in text:
                        network = str(ipaddress.ip_network(text, strict=False))
                    else:
                        network = str(ipaddress.ip_address(text))
                except ValueError:
                    raise ValueError(f"IP {label}项不合法：{text}") from None
                if network not in networks:
                    networks.append(network)
            changes[key] = networks
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{key} 要是一个整数")
            low, high = RANGES[key]
            if not low <= int(value) <= high:
                raise ValueError(f"{key} 要在 {low} 到 {high} 之间")
            changes[key] = int(value)
    if not changes:
        raise ValueError("没有要保存的设置")
    now = db.now()
    with db.tx() as c:
        for key, value in changes.items():
            c.execute("INSERT INTO settings (owner_id, key, value, updated_at) VALUES (0, ?, ?, ?) "
                      "ON CONFLICT(owner_id, key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                      (key, json.dumps(value, ensure_ascii=False), now))
    return snapshot()


def backup_rows() -> dict:
    """F55 备份用：库里实际存了值的网关设置（含模型路由表），没存过的取默认值、不进备份。

    这些都是 owner_id=0 的全局明文 JSON，没有一项加密落库，原样导出即可。唯一加密的是池状态 gateway_state
    （冷却 / 熔断 / 粘连），那是按账号 id 记的运行态、不是配置，换机器后本来就该从头来，不迁移。
    读写都在 owner_scope(None) 里：调用方可能处在某个用户的作用域内。
    """
    with db.owner_scope(None):
        rows = db.all("SELECT key, value FROM settings WHERE owner_id = 0 AND key IN ("
                      + ",".join("?" * len(KEYS)) + ")", KEYS)
    out = {}
    for row in rows:
        try:
            out[row["key"]] = json.loads(row["value"])
        except ValueError:
            continue
    return out


def stored_keys() -> set:
    """F55 备份还原用：本机存过值的网关设置键（同样读全局 owner_id=0）。"""
    with db.owner_scope(None):
        return {r["key"] for r in db.all("SELECT key FROM settings WHERE owner_id = 0 AND key IN ("
                                         + ",".join("?" * len(KEYS)) + ")", KEYS)}


def enabled() -> bool:
    return bool(get("gateway_enabled"))


def listen_is_loopback() -> bool:
    """面板监听地址是不是只在本机。桌面壳与安卓都用 127.0.0.1；改成 0.0.0.0 就要 Key。"""
    return str(getattr(config, "LISTEN_HOST", "127.0.0.1") or "127.0.0.1").strip() in ("127.0.0.1", "localhost", "::1")


def _ip_in(client_ip: str, networks) -> bool:
    try:
        addr = ipaddress.ip_address(str(client_ip or "").split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    for item in networks or []:
        try:
            network = ipaddress.ip_network(str(item), strict=False)
        except ValueError:
            continue
        if addr.version == network.version and addr in network:
            return True
    return False


def ip_blocked(client_ip: str) -> bool:
    """来源 IP 是否命中入站黑名单（F124）。命中即 403 ip_blocked：不选号、不写请求日志。"""
    return _ip_in(client_ip, get("gateway_ip_blacklist") or [])


def ip_allowed(client_ip: str) -> bool:
    """来源 IP 是否能访问网关：黑名单优先，白名单为空放行其余所有来源。"""
    if ip_blocked(client_ip):
        return False
    allowed = get("gateway_ip_allowlist") or []
    if not allowed:
        return True
    return _ip_in(client_ip, allowed)


def extra_headers() -> dict:
    """F51：要随上游请求带上的自定义头。库里存的是校验过的对象，读出来形状不对就当空（不让一条坏设置打断转发）。"""
    value = get("gateway_extra_headers")
    return dict(value) if isinstance(value, dict) else {}


def public() -> dict:
    return {"settings": snapshot(), "strategies": STRATEGIES, "cross_domain": CROSS_DOMAIN,
            "defaults": DEFAULTS, "ranges": RANGES,
            "pools": DEFAULT_POOL_ORDER, "loopback": listen_is_loopback()}


def route_caps(model: str) -> dict:
    """公开模型名声明的能力字段（F40 补，供 /v1/models 带出）；没声明就是空 dict。"""
    target = (get("gateway_model_routes") or {}).get(str(model or "").strip())
    if not isinstance(target, dict):
        return {}
    return {key: target[key] for key in ("context_length", "max_output_tokens", "reasoning") if key in target}


def route_for(model: str) -> dict:
    """模型路由：把公开模型名解析成 {"pool": 池或空, "model": 上游真实模型名或空}。

    支持两种写法：字符串（只指定池）和对象 {"pool": ..., "model": ...}（同时改写上游模型名）。
    精确匹配优先；再尝试去掉 "公开模型/" 前缀后的模型名。
    """
    routes = get("gateway_model_routes") or {}
    name = str(model or "").strip()
    target = routes.get(name)
    if target is None and "/" in name:
        target = routes.get(name.split("/", 1)[1])
    if isinstance(target, str):
        return {"pool": target.strip().lower(), "model": ""}
    if isinstance(target, dict):
        return {"pool": str(target.get("pool") or "").strip().lower(),
                "model": str(target.get("model") or "").strip()}
    return {"pool": "", "model": ""}
