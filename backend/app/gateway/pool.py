"""选号、并发、冷却与熔断、会话粘连。

规则（§3.10）：候选账号要已启用、未冷却、余额高于保留阈值；默认"最早过期优先"，可切"余额最多"或轮询；
单账号并发默认 1；一个请求最多换号 3 次；同一会话在几分钟内粘在同一账号；首字已经发给调用方后不再换号。

错误处置成一张表：401 标凭据失效并换号；429 按 Retry-After 冷却（缺省 60 秒）；5xx 连续 3 次熔断，
30 分钟起指数翻倍、封顶 6 小时；余额耗尽冷却到次日 04:00；403 / 11140 禁用账号并告警；
11128（渠道指纹拦截）停止本次请求、整个池冷却 10 分钟、告警——换号换模型都没用，也不去改写请求绕过它。

冷却与熔断状态存在 settings 表里（`gateway_state`），进程重启后还在：刚重启就重新撞一遍风控没有意义。

F42 补「关联冷却」：一个账号被平台判为受限时，同平台、同出口（同一个代理）的兄弟账号也避让一段。
分组口径与时长在 services/proxy_service.on_restricted，这里只管状态与选号。它是另一类不可选，和账号自己的
冷却分开记（`gateway_state["group"]`）：不是账号自己的问题，所以不进自动测活；测活通过只清自己，
手动解除冷却是整组一起解除。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import random
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta

from .. import config, db, security
from ..adapters.credentials import timestamp
from . import model_rules
from . import config as gw

STATE_KEY = "gateway_state"
BREAKER_TRIPS = 3              # 连续几次 5xx 后熔断
BREAKER_BASE = 30 * 60         # 熔断起步 30 分钟
BREAKER_MAX = 6 * 3600         # 封顶 6 小时
POOL_BLOCK_SECONDS = 10 * 60   # 11128 之后整池冷却
# 模型/参数类错误：账号是健康的，冷却它没有意义（参考实现把 4001 归为 ErrKind::None）
MODEL_PROBLEM_CODES = ("4001", "11102", "model_unregistered", "no_credential", "invalid_request")
DEFAULT_COOLDOWN = 60          # 429 没给 Retry-After 时
BALANCE_EXHAUSTED = "balance"  # 冷却到次日 04:00 的那一类

_lock = threading.RLock()
_state: dict | None = None
_inflight: dict[int, int] = {}          # account_id -> 正在跑的请求数（进程内）
# 新策略（weighted / p2c）用到的随机源：测试里换成固定种子就完全可复现
_rand = random.Random()
QUALITY_DAYS = 7                       # 选号画像看最近多少天的用量
QUALITY_MIN_CALLS = 3                   # 至少这么多次请求才采信成功率，冷启动按 1.0 算


# ---------------------------------------------------------------- 状态存取
def _load() -> dict:
    global _state
    if _state is not None:
        return _state
    with db.owner_scope(None):
        row = db.one("SELECT value FROM settings WHERE key = ? AND owner_id = 0", (STATE_KEY,))
    try:
        data = security.decrypt(row["value"]) if row and row["value"] else "{}"
        loaded = json.loads(data or "{}")
    except Exception:
        loaded = {}
    _state = loaded if isinstance(loaded, dict) else {}
    _state.setdefault("accounts", {})
    _state.setdefault("pools", {})
    _state.setdefault("sticky", {})
    _state.setdefault("group", {})          # F42 补：按出口分组的关联冷却，账号 id → {until, reason, by, proxy_id, platform}
    return _state


def _save() -> None:
    import json
    value = json.dumps(_load(), ensure_ascii=False)
    with db.tx() as c:
        c.execute("INSERT INTO settings (owner_id, key, value, updated_at) VALUES (0, ?, ?, ?) "
                  "ON CONFLICT(owner_id, key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                  (STATE_KEY, security.encrypt(value), db.now()))


def _reset() -> None:
    """测试用：丢掉进程内缓存。"""
    global _state
    with _lock:
        _state = None
        _inflight.clear()


def _now() -> float:
    return time.time()


# ---------------------------------------------------------------- F45 派生会话 id
_fallback_secret: bytes | None = None


def _server_secret() -> bytes:
    """HMAC 用的服务端密钥：就是本机的凭据加密密钥（data/.secret.key），换机器 / 重置数据目录后随之更换。

    读不到（极少数环境）时退回进程级随机密钥：派生出的 id 重启后会变，只是粘连表失效一次，无伤大雅。
    """
    global _fallback_secret
    try:
        return security.secret_key()                        # 首次运行时密钥文件是懒生成的，先确保它在（DPAPI 包装会在这里解开）
    except (OSError, security.SecretKeyError):
        if _fallback_secret is None:
            _fallback_secret = secrets.token_bytes(32)
        return _fallback_secret


def derive_session_id(key_id: int, hint: str) -> str:
    """客户端没带会话标识时，由（Key id, 线索, 本地日期）派生一个稳定的 UUID v7 当会话 id（F45）。

    布局是标准 v7：48 位 unix 毫秒 | 版本 7 | 12 位"随机" | 变体 10 | 62 位"随机"。"随机"位其实取自
    HMAC-SHA256(服务端密钥, "Key id:日期:线索") 的截断，所以同一个 Key + 同一个终端用户当天每次都得到
    完全相同的 id，粘连表才命中；换一个 Key 或换一个用户，id 就不同。

    为什么要带 Key id 和密钥：线索（user_id / 请求头 / 系统提示词）都是调用方写的，不签名的话，
    拿着别的 Key 的人故意用同样的线索就能把别人的会话钉到自己选的账号上。

    为什么要带本地日期：同一个人一直用下去，id 每天换一次，不会永久钉死在同一个账号上——
    哪个账号都会被用完 / 冷却，按天轮一下更均匀。时间戳位因此取当天零点的毫秒数（而不是此刻），
    否则同一分钟的两次请求 id 就不一样了，粘连无从谈起；按天零点也仍然是个合法、可排序的 v7。
    """
    today = config.now()
    stamp = today.replace(hour=0, minute=0, second=0, microsecond=0)
    digest = hmac.new(_server_secret(), f"{int(key_id or 0)}:{today:%Y-%m-%d}:{hint}".encode("utf-8"),
                      hashlib.sha256).digest()
    value = (((int(stamp.timestamp() * 1000) & ((1 << 48) - 1)) << 80) | (0x7 << 76)
             | ((int.from_bytes(digest[:2], "big") & 0x0FFF) << 64) | (0b10 << 62)
             | (int.from_bytes(digest[2:10], "big") & ((1 << 62) - 1)))
    return str(uuid.UUID(int=value))


# ---------------------------------------------------------------- 冷却与熔断
def account_state(account_id: int) -> dict:
    return dict(_load()["accounts"].get(str(account_id)) or {})


def pool_state(pool: str) -> dict:
    return dict(_load()["pools"].get(pool) or {})


def account_ready(account_id: int) -> tuple[bool, float]:
    """(现在能不能用, 还要等多久秒)。账号自己的冷却优先；自己没在冷却时，再看同出口的关联冷却。"""
    until = float(account_state(account_id).get("until") or 0)
    if until > _now():
        return False, until - _now()
    return group_ready(account_id)


def model_ready(account_id: int, model: str) -> tuple[bool, float]:
    """这个账号的这个模型现在能不能用。只查 429 的模型级冷却，不影响账号的其他模型。"""
    if not model:
        return True, 0.0
    entry = (account_state(account_id).get("models") or {}).get(model) or {}
    until = float(entry.get("until") or 0)
    if until > _now():
        return False, until - _now()
    return True, 0.0


def pool_ready(pool: str) -> tuple[bool, float]:
    until = float(pool_state(pool).get("until") or 0)
    if until > _now():
        return False, until - _now()
    return True, 0.0


# ---------------------------------------------------------------- F42 补 关联冷却（按出口分组）
# 兄弟账号被判受限时带上的那段避让。和账号自己的冷却分开记：它不是这个账号自己的问题，
# 所以不进自动测活（主动去撞一个刚出过事的出口没有意义），测活、手动解除对它的处理也各不相同。
GROUP_REASON = "关联冷却：同出口账号 #{by} 受限"


def group_state(account_id: int) -> dict:
    """账号的关联冷却条目（until / reason / by / proxy_id / platform）；没有或已到期都返回 {}。"""
    entry = _load()["group"].get(str(account_id)) or {}
    if float(entry.get("until") or 0) <= _now():
        return {}
    return dict(entry)


def group_ready(account_id: int) -> tuple[bool, float]:
    """(关联冷却中吗, 还要等多久秒)。"""
    until = float((_load()["group"].get(str(account_id)) or {}).get("until") or 0)
    if until > _now():
        return False, until - _now()
    return True, 0.0


def cool_group(member_ids, *, by: int, proxy_id, platform: str, seconds: float) -> dict:
    """给一组同出口账号挂上关联冷却。返回 {"covered": [...], "armed": [...]}，都是账号 id：
    covered 是这次之后因触发账号 by 而在避让的，armed 是其中这次新挂上的。

    同一个触发账号拉起的冷却没到期前，再判一次受限不延长倒计时：网关里一次受限会先后经过
    on_upstream_error 和 _mark 两处，两处都触发也不能把时间续上去。到期之后再收到它的受限判定算新的证据，
    重新起一段。别的账号触发的冷却已经在挂着时，以最新的为准（倒计时重新算，原因换成新的触发账号）。
    """
    with _lock:
        state = _load()
        group = state.setdefault("group", {})
        now = _now()
        pruned = _prune_groups(state, now)
        covered, armed = [], []
        for member_id in member_ids:
            current = group.get(str(int(member_id))) or {}
            covered.append(int(member_id))
            if float(current.get("until") or 0) > now and int(current.get("by") or 0) == int(by):
                continue
            group[str(int(member_id))] = {"until": now + seconds, "reason": GROUP_REASON.format(by=int(by)),
                                          "by": int(by), "proxy_id": int(proxy_id), "platform": platform}
            armed.append(int(member_id))
        if armed or pruned:
            _save()
        return {"covered": covered, "armed": armed}


def _prune_groups(state: dict, now: float | None = None) -> int:
    """清掉已到期的关联冷却条目（本来就不再生效，只是别一直占着状态）。返回清掉几条。调用方要持有 _lock。"""
    now = _now() if now is None else now
    group = state.setdefault("group", {})
    expired = [key for key, entry in group.items() if float(entry.get("until") or 0) <= now]
    for key in expired:
        group.pop(key, None)
    return len(expired)


def _group_key(entry: dict) -> tuple:
    return (str(entry.get("platform") or ""), int(entry.get("proxy_id") or 0))


def _release_group(state: dict, account_id: int) -> list[int]:
    """整组解除：这个账号带着的关联冷却，连同同一出口分组（同平台、同代理）里其它账号的一起清；
    它自己是触发账号时（名下挂着兄弟们的关联冷却）也一起清。返回被清掉的账号 id。调用方要持有 _lock。

    一条一条地删，不做整表清空：分组是按账号 owner 建立的，同一平台的两个用户各有各的代理 id，不会交叉，
    所以按（平台, 代理）找到的那一组一定和这个账号是同一个 owner。
    """
    group = state.setdefault("group", {})
    keys = set()
    own = group.get(str(account_id)) or {}
    if own:
        keys.add(_group_key(own))
    for entry in group.values():
        if int(entry.get("by") or 0) == account_id:
            keys.add(_group_key(entry))
    released = []
    for key in [key for key, entry in group.items() if _group_key(entry) in keys]:
        try:
            released.append(int(key))
        except (TypeError, ValueError):
            pass
        group.pop(key, None)
    return sorted(released)


def _related_cooldown(account_id: int, message: str = "") -> None:
    """账号被平台判为受限：同平台、同出口的兄弟账号进入关联冷却（F42 补）。分组与设置都在 proxy_service 那边；
    它自己不出错地返回，所以不影响这一次的处置决定。"""
    from ..services import proxy_service
    proxy_service.on_restricted(account_id, message)


def _next_failure(pool: str, account_id: int, kind: str, seconds: float) -> float:
    """记一次失败，返回实际生效的冷却秒数（熔断时比传进来的长）。"""
    state = _load()
    entry = state["accounts"].setdefault(str(account_id), {})
    entry["until"] = _now() + seconds
    entry["reason"] = kind
    if kind == "5xx":
        count = int(entry.get("errors") or 0) + 1
        entry["errors"] = count
        if count >= BREAKER_TRIPS:
            trips = int(entry.get("trips") or 0)
            backoff = min(BREAKER_BASE * (2 ** trips), BREAKER_MAX)
            entry["trips"] = trips + 1
            entry["until"] = _now() + backoff
            entry["reason"] = "breaker"
            entry["errors"] = 0
            pool_state = state["pools"].setdefault(pool, {})
            pool_state["trips"] = int(pool_state.get("trips") or 0) + 1
            seconds = backoff
    _save()
    return seconds


def _next_model_failure(account_id: int, model: str, kind: str, seconds: float) -> float:
    """只冷却一个账号的一个模型；同账号的其他模型仍可服务。"""
    state = _load()
    entry = state["accounts"].setdefault(str(account_id), {})
    models = entry.setdefault("models", {})
    models[model] = {"until": _now() + seconds, "reason": kind}
    _save()
    return seconds


def block_pool(pool: str, seconds: float, reason: str) -> None:
    state = _load()
    entry = state["pools"].setdefault(pool, {})
    entry["until"] = max(float(entry.get("until") or 0), _now() + seconds)
    entry["reason"] = reason
    _save()


def note_success(account_id: int, pool: str, model: str = "") -> None:
    """一次成功就把失败计数与熔断状态清掉：恢复是自动的，不需要人工解锁。"""
    state = _load()
    entry = state["accounts"].get(str(account_id))
    if entry is not None:
        if model:
            models = entry.get("models") or {}
            models.pop(model, None)
            if models:
                entry["models"] = models
            else:
                entry.pop("models", None)
            for key in ("until", "reason", "errors", "trips", "last_probe"):
                entry.pop(key, None)
            if not entry:
                state["accounts"].pop(str(account_id), None)
        else:
            state["accounts"].pop(str(account_id), None)
        state["pools"].get(pool, {}).pop("trips", None)
        _save()


def on_upstream_error(pool: str, account_id: int, status: int, code: str = "", retry_after: float = 0.0,
                      message: str = "", balance_exhausted: bool = False, model: str = "") -> dict:
    """按 §3.10 的表处置一次上游错误，返回给调用层的决定。

    返回 {"switch": 要不要换号, "disable": 标记账号受限, "expire": 标记登录失效,
    "alert": 告警种类, "cooldown": 实际生效秒数, "retryable": 值不值得再试}
    """
    with _lock:
        if code == "11128" or "request illegal" in message.lower() or "渠道限制" in message:
            block_pool(pool, POOL_BLOCK_SECONDS, "11128")
            return {"switch": False, "disable": False, "alert": "gateway_blocked",
                    "cooldown": POOL_BLOCK_SECONDS, "retryable": False}
        if status == 401 or code in ("12153", "TOKEN_EXPIRE"):
            applied = _next_failure(pool, account_id, "auth", DEFAULT_COOLDOWN)
            return {"switch": True, "disable": False, "expire": True, "alert": "no_session",
                    "cooldown": applied, "retryable": True}
        if balance_exhausted:
            applied = _next_failure(pool, account_id, BALANCE_EXHAUSTED, _until_morning())
            return {"switch": True, "disable": False, "alert": "", "cooldown": applied, "retryable": True}
        if status == 429:
            # Retry-After 钳在 [60 秒, 7 天]：上游给 0 或给一个离谱的值都不该照单全收
            seconds = float(retry_after or DEFAULT_COOLDOWN)
            seconds = min(max(seconds, 60.0), 7 * 86400)
            if model:
                applied = _next_model_failure(account_id, model, "429", seconds)
                return {"switch": True, "disable": False, "alert": "", "cooldown": applied,
                        "scope": "model", "model": model, "retryable": True}
            applied = _next_failure(pool, account_id, "429", seconds)
            return {"switch": True, "disable": False, "alert": "", "cooldown": applied,
                    "scope": "account", "retryable": True}
        if status == 403 or code == "11140":
            # 账号级限制：冷却到最长（等同禁用一天），并让上层把账号标成受限
            _next_failure(pool, account_id, "restricted", 24 * 3600)
            # 受限只处理这一个账号是不够的：同一个出口上的兄弟账号接着发请求，多半是下一个被盯上的
            _related_cooldown(account_id, message)
            return {"switch": True, "disable": True, "alert": "restricted", "cooldown": 24 * 3600,
                    "retryable": False}
        if code == "empty" or status == 599:
            applied = _next_failure(pool, account_id, "empty", DEFAULT_COOLDOWN)
            return {"switch": True, "disable": False, "alert": "gateway_empty", "cooldown": applied,
                    "retryable": True}
        if status >= 500:
            applied = _next_failure(pool, account_id, "5xx", DEFAULT_COOLDOWN)
            return {"switch": True, "disable": False, "alert": "", "cooldown": applied, "retryable": True}
        # 模型不存在 / 参数问题不是账号故障：即使上游用 HTTP 404 回模型未注册，也不能冷却健康账号或换号重撞
        if code in MODEL_PROBLEM_CODES or status == 404 and code == "404":
            return {"switch": False, "disable": False, "alert": "", "cooldown": 0, "retryable": False}
        if status == 404:
            applied = _next_failure(pool, account_id, "not_found", DEFAULT_COOLDOWN)
            return {"switch": True, "disable": False, "alert": "", "cooldown": applied, "retryable": True}
        if 400 <= status < 500:
            # 其余客户端类错误：账号冷却十分钟；模型/参数类问题换号也救不回来，不再重试
            applied = _next_failure(pool, account_id, "client", 600)
            return {"switch": True, "disable": False, "alert": "", "cooldown": applied,
                    "retryable": code not in ("4001", "model_unregistered", "no_credential")}
        return {"switch": False, "disable": False, "alert": "", "cooldown": 0, "retryable": False}


def _until_morning(hour: int = 4) -> float:
    """冷却到下一个 04:00：凌晨 0–4 点触发时是今天 04:00（不是明天），否则是明天 04:00。"""
    now = config.now()
    target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return max(60.0, (target - now).total_seconds())


# ---------------------------------------------------------------- 候选与选号
def _key_owner(key_row) -> int | None:
    if not key_row or config.AUTH_MODE != "multi":
        return None
    value = key_row.get("owner_id") if isinstance(key_row, dict) else key_row["owner_id"]
    return int(value) if value is not None else None


def candidates(pool: str, key_row: dict | None = None, model: str = "", ignore_rules: bool = False) -> list[dict]:
    """这个池现在能用的账号，按选号策略排好序。

    多用户模式下按网关 Key 的 owner 过滤：一个用户的 Key 只能用自己库里的账号，
    不会消耗别人的额度。
    """
    from ..services import checkin_service as cs

    if key_row:
        from . import keys as gw_keys
        if not gw_keys.allows_pool(key_row, pool):
            return []
    strategy = gw.get("gateway_strategy")
    keep = int(gw.get("gateway_keep_balance") or 0)
    cross = str(gw.get("gateway_cross_domain") or "merge")
    owner = _key_owner(key_row)
    if owner is None:
        rows = db.all("SELECT * FROM accounts WHERE platform = ? AND status = 'active' ORDER BY id", (pool,))
    else:
        rows = db.all("SELECT * FROM accounts WHERE platform = ? AND status = 'active' AND owner_id = ? ORDER BY id",
                      (pool, owner))
    out = []
    for a in rows:
        edition = edition_of(a)
        if cross == "off" and edition == "intl":
            continue                            # 不混池：国际账号根本不进这个池
        if not _allowed_by_key(key_row, a["id"]):
            continue
        ready, _wait = account_ready(a["id"])
        if not ready:
            continue
        ready, _wait = model_ready(a["id"], model)
        if not ready:
            continue
        if not cs.REAL_ADAPTERS.get(pool) or not _has_token(a):
            continue
        has_ledger, balance = cs.last_known_points(a["id"])
        # F122 账号级模型规则：deny 命中 / allow 规则没放行这个模型 → 该账号不进候选。
        # 规则不会自愈，和冷却不是一回事（调用方要分清 400 model_not_allowed 与 503）。
        if model and not ignore_rules and model_rules.blocked_rule(a["id"], pool, model, balance, has_ledger):
            continue
        if has_ledger and balance < keep:
            continue
        busy = _inflight.get(a["id"], 0) >= int(gw.get("gateway_account_concurrency") or 1)
        out.append({"id": a["id"], "alias": a["alias"], "platform": pool, "balance": balance,
                    "edition": edition, "expires_at": _expiry(a), "model": model, "busy": busy,
                    "inflight": _inflight.get(a["id"], 0)})
    if cross == "cn_first" and out and any(item["edition"] == "cn" for item in out):
        out = [item for item in out if item["edition"] == "cn"]      # 国内有可用的就用国内的
    if strategy == "balance":
        out.sort(key=lambda item: (-item["balance"], item["id"]))
    elif strategy == "round":
        offset = int(_load().get("round", {}).get(pool, 0)) % max(len(out), 1)
        out = out[offset:] + out[:offset]
    else:                                       # expire：先用水位接近的、没有到期时间的排最后
        out.sort(key=lambda item: (item["expires_at"] or float("inf"), -item["balance"], item["id"]))
    if strategy in ("weighted", "p2c") and out:
        _decorate_quality(out, pool, owner)
    return out


def rule_block(pool: str, key_row: dict | None, model: str) -> dict:
    """模型被账号级模型规则挡住时的说明；没有「全被规则挡住」返回 {}。

    只有「不看规则时有候选、看了规则一个不剩」才算规则挡的：池里本来就没候选（冷却 / 没凭据 /
    并发占满）不归因给规则，调用方仍按 503 处理。
    """
    if not model:
        return {}
    available = candidates(pool, key_row, model, ignore_rules=True)
    if not available:
        return {}
    if candidates(pool, key_row, model):
        return {}
    total = len(available)
    return {"pool": pool, "blocked": total, "total": total,
            "hint": f"model_rules: {total}/{total} account(s) blocked by model rules"}


def _decorate_quality(items: list[dict], pool: str, owner: int | None) -> None:
    """给候选附上近 N 天的质量画像；加权随机用 weight，P2C 比较 (ok_rate, -avg_ms)。"""
    from . import usage
    quality = usage.account_quality(days=QUALITY_DAYS, pool=pool, owner_id=owner)
    for item in items:
        stats = quality.get(int(item["id"])) or {}
        calls = int(stats.get("calls") or 0)
        rate = float(stats.get("ok_rate") or 0.0) if calls >= QUALITY_MIN_CALLS else 1.0
        item["ok_rate"] = round(rate, 4)
        item["avg_ms"] = int(stats.get("avg_ms") or 0)
        item["calls"] = calls
        # 余额 × 成功率：余额高、近期成功率高的账号被抽中的概率大；冷启动按成功率 1.0 算
        item["weight"] = max(1.0, float(item.get("balance") or 1)) * max(0.05, rate)


def _pick_weighted(options: list[dict]) -> dict:
    total = sum(float(item.get("weight") or 1.0) for item in options)
    roll = _rand.random() * total
    upto = 0.0
    for item in options:
        upto += float(item.get("weight") or 1.0)
        if roll <= upto:
            return item
    return options[-1]


def _pick_p2c(options: list[dict]) -> dict:
    """Power of two choices：抽两个比一比，成功率高的赢，相同看延迟低的。"""
    if len(options) == 1:
        return options[0]
    a, b = _rand.sample(options, 2)
    key = lambda item: (float(item.get("ok_rate") or 1.0), -int(item.get("avg_ms") or 0), -int(item["id"]))
    return a if key(a) >= key(b) else b


def _has_token(a) -> bool:
    """账号有没有可用的登录凭据：没有就别让它进候选（选上也只会立刻失败一次）。

    默认查 accessToken；Cookie 类上游（如百度搭子）通过 has_credentials 自己判断。
    """
    from .upstreams import base as upstreams
    upstream = upstreams.get(a["platform"])
    if upstream is not None and hasattr(upstream, "has_credentials"):
        try:
            return bool(upstream.has_credentials(a))
        except Exception:
            return False
    from .upstreams.base import load_common
    try:
        return bool(load_common(a).token)
    except Exception:
        return False


def edition_of(a) -> str:
    """账号属于平台的国内版还是国际版（凭据里 edition=intl，或域名是国际站）。

    读不出来（没有凭据 / 解析失败）按国内版算：老库里绝大多数是国内号，猜错也只是少用一个。
    """
    from .upstreams.base import load_common
    try:
        return "intl" if load_common(a).intl else "cn"
    except Exception:
        return "cn"


def _expiry(a) -> float:
    """账号凭据里 accessToken 的到期时间：'最早过期优先'按它排。"""
    try:
        cred = json.loads(security.decrypt(a["credential_ref"]) or "{}")
    except Exception:
        return 0.0
    if not isinstance(cred, dict):
        return 0.0
    auth = cred.get("auth") if isinstance(cred.get("auth"), dict) else cred
    value = auth.get("expiresAt") or auth.get("expires_at") or 0
    return timestamp(value) if value else 0.0


def _allowed_by_key(key_row, account_id: int) -> bool:
    if not key_row:
        return True
    from . import keys
    return keys.allows_account(key_row, account_id)


def pick(pool: str, key_row: dict | None = None, model: str = "", session_key: str = "") -> dict | None:
    """选一个账号；命中会话粘连时优先用粘住的那个（还可用才用）。"""
    with _lock:
        ready, _wait = pool_ready(pool)
        if not ready:
            return None
        sticky = _load()["sticky"].get(session_key) if session_key else None
        busy_sticky = False
        if sticky and _usable(sticky, pool, key_row, model):
            account_id = int(sticky["account_id"])
            if _inflight.get(account_id, 0) < int(gw.get("gateway_account_concurrency") or 1):
                return {"id": account_id, "alias": "", "platform": pool, "sticky": True}
            # 粘住的账号正忙：这次降级换一个，但不动原来的粘连记录（账号空出来后还回到它）。
            # 不这样的话上层会反复选中同一个占不到名额的账号，卡死在那里
            busy_sticky = True
        options = candidates(pool, key_row, model)
        if not options:
            return None
        # 全都在跑时不直接拒绝：取在途最少的一个降级顶上（参考实现的 busy_fallback）
        free = [item for item in options if not item.get("busy")]
        strategy = gw.get("gateway_strategy")
        if free and strategy == "weighted":
            chosen = _pick_weighted(free)
        elif free and strategy == "p2c":
            chosen = _pick_p2c(free)
        else:
            chosen = free[0] if free else min(options, key=lambda item: (item["inflight"], item["id"]))
        if session_key and not busy_sticky:
            _load()["sticky"][session_key] = {"account_id": chosen["id"], "pool": pool, "until": _now()
                                              + int(gw.get("gateway_sticky_minutes") or 0) * 60}
            _trim_sticky()
            _save()
        if strategy == "round":
            # 赋值右边先求值：得先 setdefault 再取，否则轮询计数第一次用（state 里还没有 round）就 KeyError
            rounds = _load().setdefault("round", {})
            rounds[pool] = int(rounds.get(pool, 0)) + 1
            _save()
        return chosen


def _usable(sticky, pool: str, key_row, model: str = "") -> bool:
    if sticky.get("pool") != pool or float(sticky.get("until") or 0) < _now():
        return False
    account_id = int(sticky.get("account_id") or 0)
    row = db.one("SELECT status, platform, owner_id FROM accounts WHERE id = ?", (account_id,))
    if not row or row["status"] != "active" or row["platform"] != pool:
        return False
    owner = _key_owner(key_row)
    if owner is not None and int(row["owner_id"]) != owner:
        return False
    ready, _wait = account_ready(account_id)
    if not ready:
        return False
    ready, _wait = model_ready(account_id, model)
    if not ready or not _allowed_by_key(key_row, account_id):
        return False
    if model:
        # F122：粘住的账号也要过账号级模型规则——否则规则刚挂上，旧会话还能继续用被禁的模型
        _known, balance = _last_points(account_id)
        if model_rules.blocked_rule(account_id, pool, model, balance, _known):
            return False
    return True


def _last_points(account_id: int) -> tuple[bool, int]:
    from ..services import checkin_service as cs
    return cs.last_known_points(account_id)


def _trim_sticky() -> None:
    sticky = _load()["sticky"]
    for key, value in list(sticky.items()):
        if float(value.get("until") or 0) < _now():
            sticky.pop(key, None)


# ---------------------------------------------------------------- F46 冷却自动测活
# 冷却中的账号定期做一次只读 probe：登录态恢复了就提前出冷却，不等冷却自然到期。
# 只测值得测的：账号被平台明确限制（restricted）或 401 判定登录失效的，probe 通过与否各有含义；
# 整池冷却（11128）不在这里处理——那是风控信号，主动撞它没有意义。
PROBE_MIN_REMAINING = 120.0     # 剩余不足 2 分钟的等它自然到期，测了也省不了多少
SWEEP_INTERVAL_SECONDS = 30 * 60


def probe_enabled() -> bool:
    """面板可调：gateway_probe_minutes，0 = 关闭自动测活。"""
    try:
        return int(gw.get("gateway_probe_minutes") or 0) > 0
    except Exception:
        return True


def probe_interval() -> float:
    try:
        return max(60.0, float(gw.get("gateway_probe_minutes") or (SWEEP_INTERVAL_SECONDS // 60)) * 60)
    except Exception:
        return float(SWEEP_INTERVAL_SECONDS)


def recovery_candidates(now: float | None = None) -> list[dict]:
    """现在值得测活的冷却账号：剩余时间够长、距上次测试超过间隔。不要求网关开着（只读、不打扰上游太密）。"""
    now = _now() if now is None else now
    interval = probe_interval()
    out = []
    for text, entry in list(_load()["accounts"].items()):
        until = float(entry.get("until") or 0)
        if until <= now + PROBE_MIN_REMAINING:
            continue
        if entry.get("reason") == BALANCE_EXHAUSTED and until > now + 3600:
            # 余额耗尽是等到早上的，测活只会白白消耗
            continue
        last = float(entry.get("last_probe") or 0)
        if now - last < interval:
            continue
        try:
            account_id = int(text)
        except (TypeError, ValueError):
            continue
        out.append({"account_id": account_id, "reason": str(entry.get("reason") or ""), "retry_after": until - now})
    return out


def mark_probe(account_id: int) -> None:
    """记一次测活时间（不论成败），按间隔节流；不延长冷却。"""
    with _lock:
        entry = _load()["accounts"].get(str(account_id))
        if entry is not None:
            entry["last_probe"] = _now()
            _save()


def recover_account(account_id: int) -> None:
    """测活通过：解除账号级冷却与熔断计数；模型级 429 没有实测，保留原倒计时。

    关联冷却只清它自己这一条：那是按出口避让，这个账号测活了不代表出口就没事了，兄弟账号的照旧。
    """
    with _lock:
        state = _load()
        changed = False
        entry = state["accounts"].get(str(account_id))
        if entry is not None:
            for key in ("until", "reason", "errors", "trips", "last_probe"):
                entry.pop(key, None)
            if not entry:
                state["accounts"].pop(str(account_id), None)
            for pool_entry in state["pools"].values():
                pool_entry.pop("trips", None)
            changed = True
        own = state["group"].get(str(account_id))
        if own is not None:
            state["group"].pop(str(account_id), None)
            changed = True
        if changed:
            _save()


def sweep_probe(transport=None) -> dict:
    """一轮测活：对冷却中的账号只读探测，登录态好了就提前出冷却并记一条通知。

    probe 走 HTTP 适配器（不经客户端通道，不消耗签到 / 对话额度）；transport 供测试注入假上游。
    返回 {"checked": n, "recovered": [id...], "expired": [id...], "waiting": n}。
    """
    from ..services import checkin_service as cs

    if not probe_enabled():
        return {"checked": 0, "recovered": [], "expired": [], "waiting": 0, "disabled": True}
    candidates = recovery_candidates()
    if not candidates:
        return {"checked": 0, "recovered": [], "expired": [], "waiting": 0}
    rows = {int(r["id"]): r for r in db.all(
        "SELECT * FROM accounts WHERE status != 'deleted' ORDER BY id")}
    recovered, expired, checked = [], [], 0
    for item in candidates:
        row = rows.get(item["account_id"])
        if row is None:
            with _lock:
                if _load()["accounts"].pop(str(item["account_id"]), None) is not None:
                    _save()
            continue
        checked += 1
        # 多用户：探测与通知都按账号 owner 的作用域执行，读各自的通知配置
        owner = int(row["owner_id"] or 0) if config.AUTH_MODE == "multi" else None
        try:
            with db.owner_scope(owner):
                result = _probe_one(row, transport)
                if result == "ok":
                    recover_account(row["id"])           # 解除冷却即清掉整条状态
                    recovered.append(int(row["id"]))
                    _notify_recovered(row)
                    continue
                mark_probe(row["id"])                    # 不论结论如何都记一次，按间隔节流
                if result == "no_session":
                    # 登录态确实没了：冷却继续挂着，但账号标成失效，恢复链路交给签到 / 续期那边
                    cs.mark_status(row, "expired", "网关测活：登录态已失效")
                    expired.append(int(row["id"]))
                elif result == "restricted":
                    cs.mark_restricted(row["id"])
        except Exception:
            mark_probe(row["id"])     # 探测本身出错不影响调度线程
    return {"checked": checked, "recovered": recovered, "expired": expired,
            "waiting": max(len(candidates) - checked, 0)}


def _probe_one(row, transport=None) -> str:
    from ..services import channel_service
    adapter = channel_service.http_adapter(row, dry_run=True, transport=transport)
    res = adapter.probe()
    return res.result if res.result in ("ok", "no_session", "restricted") else "other"


def _notify_recovered(row) -> None:
    """恢复是好消息：只在网关事件开关开着时记一条，同一账号当天一次。"""
    try:
        from ..services import notifier
        msg = notifier.message(f"网关账号已恢复：{row['alias']}",
                               ["冷却中的账号测活通过，已提前放回账号池。"], "info")
        notifier.emit("gateway_recovered", msg, account_id=row["id"])
    except Exception:
        pass


def acquire(account_id: int) -> bool:
    """占一个并发名额；满了返回 False（上层换下一个账号）。"""
    limit = int(gw.get("gateway_account_concurrency") or 1)
    with _lock:
        if _inflight.get(account_id, 0) >= limit:
            return False
        _inflight[account_id] = _inflight.get(account_id, 0) + 1
        return True


def release(account_id: int) -> None:
    with _lock:
        left = _inflight.get(account_id, 0) - 1
        if left > 0:
            _inflight[account_id] = left
        else:
            _inflight.pop(account_id, None)


# ---------------------------------------------------------------- F32 账号池健康面板
HEALTH_DAYS = 7                 # 健康面板看最近多少天的成功率 / 延迟


def health() -> dict:
    """F32 账号池健康：每个网关池账号一行——余额、冷却倒计时、在途并发、近 7 天质量、最近失败。

    只读聚合，给面板「账号池健康」卡片用；不返回任何凭据内容。多用户下 db 层按当前 owner
    作用域过滤（普通用户只看自己的账号），冷却状态来自全局 gateway_state，按账号 id 对应。

    F42 补：账号因为在同出口的兄弟账号被判受限而避让时，状态同样是 cooling，cooling.reason 是后端给好的
    原因（「关联冷却：同出口账号 #N 受限」），cooling.group_by 是触发账号 id；另有 group_cooldown 字段
    （by / proxy_id / retry_after）。账号自己的冷却和关联冷却同时挂着时，cooling 显示自己的，关联冷却只在
    group_cooldown 里给；汇总的 group_cooling 是带着关联冷却的账号数（含两者同时挂着的）。
    """
    from ..services import checkin_service as cs, proxy_service
    from . import usage

    pool_order = list(gw.get("gateway_pool_order") or [])
    limit = int(gw.get("gateway_account_concurrency") or 1)
    keep = int(gw.get("gateway_keep_balance") or 0)
    now = _now()
    rows = []
    if pool_order:
        marks = ",".join("?" * len(pool_order))
        rows = db.all(f"SELECT * FROM accounts WHERE platform IN ({marks}) AND status != 'deleted' ORDER BY id",
                      tuple(pool_order))
    quality = usage.account_quality(days=HEALTH_DAYS)
    # 每个账号最近一次失败：一条 SQL 取每账号最新失败 id，再取详情（避免逐账号查询）
    last_fail: dict[int, dict] = {}
    ids = [int(r["id"]) for r in rows]
    if ids:
        marks = ",".join("?" * len(ids))
        fails = db.all(f"SELECT account_id, MAX(id) AS mid FROM gateway_usage "
                       f"WHERE status != 'ok' AND account_id IN ({marks}) GROUP BY account_id", tuple(ids))
        mids = [int(f["mid"]) for f in fails if f["mid"] is not None]
        if mids:
            mmarks = ",".join("?" * len(mids))
            for f in db.all(f"SELECT id, account_id, ts, code, error, model FROM gateway_usage "
                            f"WHERE id IN ({mmarks})", tuple(mids)):
                last_fail[int(f["account_id"])] = {"ts": db.iso(f["ts"]), "code": f["code"] or "",
                                                   "error": (f["error"] or "")[:160], "model": f["model"] or ""}
    order = {name: index for index, name in enumerate(pool_order)}
    state = _load()
    state_accounts = state["accounts"]
    state_groups = state["group"]
    accounts = []
    for r in rows:
        aid = int(r["id"])
        account_status = str(r["status"] or "active")
        has_token = _has_token(r)
        has_ledger, balance = cs.last_known_points(aid)
        entry = state_accounts.get(str(aid)) or {}
        until = float(entry.get("until") or 0)
        cooling = until > now
        wait = max(0, int(until - now)) if cooling else 0
        last = float(entry.get("last_probe") or 0)
        next_probe = (max(0.0, last + probe_interval() - now)
                      if cooling and probe_enabled() and entry.get("reason") != BALANCE_EXHAUSTED else None)
        model_cooling = [
            {"model": name, "reason": value.get("reason", ""), "retry_after": max(0, int(float(value.get("until") or 0) - now))}
            for name, value in (entry.get("models") or {}).items()
            if float(value.get("until") or 0) > now
        ]
        model_cooling.sort(key=lambda item: item["model"])
        # 关联冷却：同出口的兄弟账号被判受限带上的。账号自己的冷却优先显示，关联冷却另给一个字段
        group = state_groups.get(str(aid)) or {}
        group_cooling = float(group.get("until") or 0) > now
        group_wait = max(0, int(float(group.get("until") or 0) - now))
        group_by, group_proxy = int(group.get("by") or 0), int(group.get("proxy_id") or 0)
        busy = int(_inflight.get(aid, 0))
        q = quality.get(aid) or {}
        calls = int(q.get("calls") or 0)
        low_balance = bool(has_ledger and balance < keep)
        if account_status == "expired":
            state_key = "expired"
        elif account_status == "restricted":
            state_key = "restricted"
        elif account_status != "active":
            state_key = "disabled"
        elif not has_token:
            state_key = "no_credential"
        elif cooling or group_cooling:
            state_key = "cooling"
        elif low_balance:
            state_key = "low_balance"
        elif busy >= limit:
            state_key = "busy"
        else:
            state_key = "ready"
        if cooling:
            cool = {"reason": entry.get("reason", ""), "retry_after": wait,
                    **({"next_probe": int(next_probe)} if next_probe is not None else {})}
        elif group_cooling:
            # 关联冷却不安排自动测活，所以没有 next_probe；触发账号与代理见 group_cooldown
            cool = {"reason": group.get("reason", ""), "retry_after": group_wait, "group_by": group_by}
        else:
            cool = None
        accounts.append({
            "id": aid, "alias": r["alias"] or f"#{aid}", "platform": r["platform"],
            # F05：国内版 / 国际版（面板上给个标记，合池策略是 cn_first / off 时一眼看出选了谁）
            "edition": edition_of(r),
            "status": state_key, "account_status": account_status,
            "balance": round(float(balance), 2) if has_ledger else None,
            "low_balance": low_balance, "keep_balance": keep,
            "inflight": busy, "concurrency": limit,
            "cooling": cool,
            "group_cooldown": ({"by": group_by, "proxy_id": group_proxy, "retry_after": group_wait}
                               if group_cooling else None),
            "model_cooling": model_cooling,
            "calls": calls, "ok": int(q.get("ok") or 0), "failed": int(q.get("failed") or 0),
            "ok_rate": round(float(q.get("ok_rate") or 0.0), 4) if calls else None,
            "avg_ms": int(q.get("avg_ms") or 0),
            "last_failure": last_fail.get(aid),
        })
    accounts.sort(key=lambda item: (order.get(item["platform"], 99), item["id"]))
    summary = {"total": len(accounts), "inflight": sum(item["inflight"] for item in accounts)}
    for key in ("ready", "cooling", "busy", "low_balance", "no_credential", "expired", "restricted", "disabled"):
        summary[key] = sum(1 for item in accounts if item["status"] == key)
    summary["model_cooling"] = sum(len(item["model_cooling"]) for item in accounts)
    summary["group_cooling"] = sum(1 for item in accounts if item["group_cooldown"])
    return {"accounts": accounts, "summary": summary, "keep_balance": keep,
            "concurrency": limit, "days": HEALTH_DAYS,
            "group_cooldown_minutes": proxy_service.cooldown_minutes()}


# ---------------------------------------------------------------- F53 账号级测活与一键复活
def _account_row_for_action(account_id: int):
    row = db.one("SELECT * FROM accounts WHERE id = ? AND status != 'deleted'", (int(account_id),))
    if row is None:
        raise LookupError(account_id)
    return row


def revive_account(account_id: int) -> dict:
    """手动解除一个账号的冷却 / 熔断计数（F53 一键复活）。不在冷却中时幂等返回。

    关联冷却（F42 补）是整组一起解除：它带着关联冷却时，同平台、同出口的兄弟账号一起放回；
    它自己是触发账号时，名下给兄弟们挂的关联冷却也一起解除——人已经判断这个出口可以用了。
    返回值里的 released 是这次一并解除关联冷却的账号 id。
    """
    row = _account_row_for_action(account_id)
    account_id = int(account_id)
    with _lock:
        state = _load()
        entry = state["accounts"].pop(str(account_id), None)
        _prune_groups(state)
        released = _release_group(state, account_id)
        if entry is not None or released:
            for pool_entry in state["pools"].values():
                pool_entry.pop("trips", None)
            _save()
    name = row["alias"]
    same_exit = f"同出口 {len(released)} 个账号"
    if released and account_id in released:
        message = (f"已解除「{name}」的冷却：{same_exit}的关联冷却一并解除，放回账号池" if entry is not None
                   else f"已解除「{name}」的关联冷却：{same_exit}一起放回账号池")
    elif released:
        message = (f"已解除「{name}」的冷却，{same_exit}的关联冷却一并解除" if entry is not None
                   else f"已解除「{name}」带出的关联冷却：{same_exit}一起放回账号池")
    else:
        message = (f"已解除「{name}」的冷却，放回账号池" if entry is not None
                   else f"「{name}」当前没有冷却")
    return {"ok": True, "changed": entry is not None or bool(released), "message": message,
            "released": released}


def probe_account(account_id: int, transport=None) -> dict:
    """对指定账号做一次只读测活（F53）：通过即解除冷却并通知；登录态失效 / 受限如实回报并标记。"""
    row = _account_row_for_action(account_id)
    try:
        result = _probe_one(row, transport)
    except Exception as e:
        return {"ok": False, "result": "error", "changed": False,
                "message": f"测活失败：{type(e).__name__}: {e}"}
    if result == "ok":
        was_cooling = not account_ready(int(account_id))[0]
        recover_account(int(account_id))
        if was_cooling:
            _notify_recovered(row)
        return {"ok": True, "result": "ok", "changed": was_cooling,
                "message": f"测活通过：「{row['alias']}」登录态正常" + ("，已解除冷却" if was_cooling else "")}
    mark_probe(int(account_id))
    from ..services import checkin_service as cs
    if result == "no_session":
        cs.mark_status(row, "expired", "网关测活：登录态已失效")
        return {"ok": True, "result": "no_session", "changed": True,
                "message": f"测活失败：「{row['alias']}」登录态已失效，账号已标记为失效"}
    if result == "restricted":
        cs.mark_restricted(int(account_id))
        return {"ok": True, "result": "restricted", "changed": True,
                "message": f"测活失败：「{row['alias']}」被平台限制，账号已标记为受限"}
    return {"ok": True, "result": "other", "changed": False,
            "message": f"测活完成：「{row['alias']}」未恢复（{result or '未知'}）"}


def status() -> dict:
    """面板要看的状态：每个池的可用账号数、正在冷却的账号（含关联冷却）、被冷却的池。"""
    from ..services import proxy_service

    with _lock:
        state = _load()
        pools = {}
        for pool in gw.get("gateway_pool_order"):
            ready, wait = pool_ready(pool)
            pools[pool] = {"ready": ready, "retry_after": int(wait), "reason": pool_state(pool).get("reason", ""),
                           "available": len(candidates(pool)), "total": int(db.scalar(
                               "SELECT COUNT(*) FROM accounts WHERE platform = ?", (pool,)) or 0)}
        cooling = []
        now = _now()
        for text, entry in state["accounts"].items():
            until = float(entry.get("until") or 0)
            if until > now:
                row = db.one("SELECT alias FROM accounts WHERE id = ? AND status != 'deleted'", (int(text),))
                if not row:
                    continue            # 多用户下别把其他 owner 的账号 id / 冷却原因显示出来
                last = float(entry.get("last_probe") or 0)
                # 下次自动测活还要等多久（没开测活就不给这个字段）
                next_probe = (max(0.0, last + probe_interval() - now) if probe_enabled()
                              and entry.get("reason") != BALANCE_EXHAUSTED else None)
                cooling.append({"account_id": int(text), "alias": row["alias"] or f"#{text}",
                                "reason": entry.get("reason", ""), "retry_after": int(until - now),
                                "probed": bool(last), **({"next_probe": int(next_probe)} if next_probe is not None else {})})
        # F42 补：关联冷却中的账号同样选不中，也列在「正在冷却」里，带 group_by（触发账号 id）；
        # 它们不安排测活，所以没有 next_probe。和账号自己的冷却重复的账号只列自己那一条，原因在健康面板里另给
        listed = {item["account_id"] for item in cooling}
        for text, entry in (state.get("group") or {}).items():
            until = float(entry.get("until") or 0)
            if until <= now:
                continue
            try:
                account_id = int(text)
            except (TypeError, ValueError):
                continue
            if account_id in listed:
                continue
            row = db.one("SELECT alias FROM accounts WHERE id = ? AND status != 'deleted'", (account_id,))
            if not row:
                continue            # 多用户下别把其他 owner 的账号 id / 冷却原因显示出来
            cooling.append({"account_id": account_id, "alias": row["alias"] or f"#{text}",
                            "reason": entry.get("reason", ""), "retry_after": int(until - now),
                            "probed": False, "group_by": int(entry.get("by") or 0)})
        return {"pools": pools, "cooling": cooling, "inflight": dict(_inflight),
                "strategy": gw.get("gateway_strategy"), "keep_balance": gw.get("gateway_keep_balance"),
                "probe_minutes": int(gw.get("gateway_probe_minutes") or 0),
                "group_cooldown_minutes": proxy_service.cooldown_minutes()}
