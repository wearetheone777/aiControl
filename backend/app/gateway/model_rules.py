"""账号级模型规则（F122）：哪些账号能用 / 不能用哪些模型。

来源：misakano7545/workbuddy2api-panel（MIT）的「模型规则」视图（internal/pool/modelrules.go 的语义），
按 aiControl 的结构重写为独立 Python 实现，没有复制它的 Go 源码：

- 一条规则 = 一批模型（支持 * 通配，可写成 池/模型 或裸模型名）+ deny / allow 模式 + 一批账号
- deny：规则里的模型对这些账号不可用；allow：这些账号只能用规则里的模型
- 多条 deny 取并集、多条 allow 取并集，**deny 优先**
- 积分线 min_credits（只对 deny）：只在账号余额低于 N 时生效；余额未知按 0 算，也就是照拦
- 规则不会自愈：挂在账号上，改规则内容时所有挂了它的账号一起变

规则只在网关选号（pool.candidates）里生效；子 Key 自己的模型白名单（keys.allows_model）走另一条检查，
两者叠加。全池候选都被规则挡住时，网关回 400 model_not_allowed（而不是 503 no_available_account —
规则不会自愈，503 会被客户端当成上游抖动反复重试）。
"""
from __future__ import annotations

import fnmatch
import json

from .. import db

MODES = ("deny", "allow")
_NAME_MAX = 60
_MIN_CREDITS_MAX = 10 ** 9


def _clean_models(value) -> list[str]:
    if isinstance(value, str):
        items = value.replace("，", ",").replace("\n", ",").replace(" ", ",").split(",")
    elif isinstance(value, list):
        items = [str(item) for item in value]
    else:
        raise ValueError("models 要是模型名数组，或逗号分隔的字符串")
    out: list[str] = []
    for raw in items:
        name = str(raw).strip().lower()
        if not name:
            continue
        if len(name) > 80:
            raise ValueError(f"模型名太长：{name[:20]}…")
        if name not in out:
            out.append(name)
    if not out:
        raise ValueError("至少写一个模型名（支持 * 通配，如 hy4 或 workbuddy/*）")
    return out


def _clean_accounts(value) -> list[int]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("accounts 要是账号 ID 数组")
    out: list[int] = []
    for item in value:
        if isinstance(item, bool):
            raise ValueError("accounts 里只能是账号 ID（整数）")
        try:
            account_id = int(item)
        except (TypeError, ValueError):
            raise ValueError("accounts 里只能是账号 ID（整数）") from None
        if account_id <= 0:
            raise ValueError("账号 ID 要大于 0")
        if account_id not in out:
            out.append(account_id)
    if out:
        marks = ",".join("?" * len(out))
        known = {int(row["id"]) for row in db.all(f"SELECT id FROM accounts WHERE id IN ({marks})", tuple(out))}
        missing = [item for item in out if item not in known]
        if missing:
            raise ValueError("账号不存在：" + ", ".join(str(item) for item in missing))
    return out


def _clean(body: dict, current: dict | None = None) -> dict:
    body = body or {}
    base = dict(current or {})

    def pick(key, default):
        return body[key] if key in body else base.get(key, default)

    name = str(pick("name", "") or "").strip()
    if not name:
        raise ValueError("规则要有个名字")
    if len(name) > _NAME_MAX:
        raise ValueError(f"规则名最多 {_NAME_MAX} 个字")
    mode = str(pick("mode", "deny") or "deny").strip().lower()
    if mode not in MODES:
        raise ValueError("mode 只能是 deny 或 allow")
    models = _clean_models(pick("models", []))
    accounts = _clean_accounts(pick("accounts", []))
    min_credits = pick("min_credits", 0)
    if isinstance(min_credits, bool) or not isinstance(min_credits, (int, float)) or int(min_credits) != min_credits:
        raise ValueError("min_credits 要是不小于 0 的整数（0 表示不看余额）")
    min_credits = int(min_credits)
    if min_credits < 0 or min_credits > _MIN_CREDITS_MAX:
        raise ValueError(f"min_credits 要在 0 到 {_MIN_CREDITS_MAX} 之间")
    if mode == "allow" and min_credits > 0:
        raise ValueError("白名单配积分线会被拒绝：那会变成「低分号只能用这几个」，请用黑名单圈出贵模型")
    enabled = pick("enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError("enabled 要是 true / false")
    note = str(pick("note", "") or "").strip()[:200]
    return {"name": name, "mode": mode, "models": models, "accounts": accounts,
            "min_credits": min_credits, "enabled": 1 if enabled else 0, "note": note}


def _row(row) -> dict:
    item = dict(row)
    item["models"] = db.loads(item.get("models"), [])
    item["accounts"] = db.loads(item.get("accounts"), [])
    item["min_credits"] = int(item.get("min_credits") or 0)
    item["enabled"] = bool(item.get("enabled"))
    return item


def _require_write_scope() -> None:
    """写规则前过归属守卫：multi 模式下缺用户归属（None / 0）直接 403，不落成 owner_id=0 的行。

    single 模式无隔离，守卫直接放行（require_owner_scope 的口径）。读路径不加强制守卫：
    网关转发在无作用域的事件循环里调用 blocked_rule，要能读到全部规则。
    """
    from ..services import auth
    auth.require_owner_scope(db.write_owner())


def list_rules() -> list[dict]:
    return [_row(row) for row in db.all("SELECT * FROM gateway_model_rules ORDER BY id")]


def get(rule_id: int) -> dict:
    row = db.one("SELECT * FROM gateway_model_rules WHERE id = ?", (int(rule_id),))
    if not row:
        raise LookupError("规则不存在")
    return _row(row)


def create(body: dict) -> dict:
    _require_write_scope()
    data = _clean(body)
    now = db.now()
    rule_id = db.insert("gateway_model_rules", {
        "name": data["name"], "mode": data["mode"], "models": json.dumps(data["models"]),
        "accounts": json.dumps(data["accounts"]), "min_credits": data["min_credits"],
        "enabled": data["enabled"], "note": data["note"], "created_at": now, "updated_at": now})
    return get(rule_id)


def update(rule_id: int, body: dict) -> dict:
    _require_write_scope()
    current = get(rule_id)
    data = _clean(body, current)
    db.update("gateway_model_rules", int(rule_id), {
        "name": data["name"], "mode": data["mode"], "models": json.dumps(data["models"]),
        "accounts": json.dumps(data["accounts"]), "min_credits": data["min_credits"],
        "enabled": data["enabled"], "note": data["note"], "updated_at": db.now()})
    return get(rule_id)


def remove(rule_id: int) -> None:
    _require_write_scope()
    get(rule_id)
    db.execute("DELETE FROM gateway_model_rules WHERE id = ?", (int(rule_id),))


def apply(rule_id: int, account_ids, action: str = "attach") -> dict:
    """把规则挂到一批账号上 / 摘下来；attach 幂等（已在上面不重复加）。"""
    _require_write_scope()
    rule = get(rule_id)
    ids = _clean_accounts(account_ids if isinstance(account_ids, list) else [])
    action = str(action or "attach").strip().lower()
    if action not in ("attach", "detach"):
        raise ValueError("action 只能是 attach 或 detach")
    current = [int(item) for item in rule["accounts"]]
    if action == "attach":
        merged = current + [item for item in ids if item not in current]
    else:
        merged = [item for item in current if item not in ids]
    db.update("gateway_model_rules", int(rule_id), {"accounts": json.dumps(merged), "updated_at": db.now()})
    return get(rule_id)


def _matches(patterns, pool: str, model: str) -> bool:
    """模型名匹配：支持 * 通配；裸模型名、池/模型 写法都认（与 keys.allows_model 同口径）。"""
    name = str(model or "").strip().lower()
    if not name:
        return False
    variants = {name}
    if "/" in name:
        variants.add(name.split("/", 1)[1])
    if pool:
        variants.add(f"{str(pool).strip().lower()}/{name}")
    for pattern in patterns or []:
        low = str(pattern or "").strip().lower()
        if not low:
            continue
        if low in ("*", "all"):
            return True
        if any(fnmatch.fnmatchcase(candidate, low) for candidate in variants):
            return True
    return False


def _rules_for(account_id: int) -> list[dict]:
    out = []
    for row in db.all("SELECT * FROM gateway_model_rules WHERE enabled = 1"):
        item = _row(row)
        if int(account_id) in [int(a) for a in item["accounts"]]:
            out.append(item)
    return out


def blocked_rule(account_id: int, pool: str, model: str, balance: int | None = 0,
                 known: bool = False) -> dict | None:
    """这个账号用这个模型是否被规则挡住；挡住返回命中的规则摘要，否则 None。

    balance / known 来自 last_known_points：余额未知（known=False）按 0 算 —— 与 wb2api-panel 口径一致，
    新号还没跑过余额刷新时带积分线的黑名单照拦。
    """
    rules = _rules_for(account_id)
    if not rules:
        return None
    for rule in rules:
        if rule["mode"] != "deny":
            continue
        if not _matches(rule["models"], pool, model):
            continue
        line = int(rule["min_credits"] or 0)
        if line > 0:
            money = int(balance or 0) if known else 0
            if money >= line:
                continue                       # 余额回到线以上：这条黑名单自动不生效
        return {"rule_id": rule["id"], "name": rule["name"], "mode": "deny"}
    allow_rules = [rule for rule in rules if rule["mode"] == "allow"]
    if allow_rules:
        if not any(_matches(rule["models"], pool, model) for rule in allow_rules):
            first = allow_rules[0]
            return {"rule_id": first["id"], "name": first["name"], "mode": "allow"}
    return None
