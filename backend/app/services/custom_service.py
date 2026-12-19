"""自定义平台（模板驱动）的增删改查，以及把它们接进平台注册表 / 适配器工厂。

面板里存的每一条就是一个请求模板（见 app/adapters/generic.py）。保存时先校验模板与地址：
只允许 https，主机名解析到回环 / 链路本地的直接拒——这条线是为了防止把"签到目标"写成
本机或内网网关以外的东西，内网自建服务（New API 之类）仍然允许。
"""
from __future__ import annotations

import json
import re

from .. import db
from ..adapters import registry
from ..adapters.generic import ALLOWED_STEPS, TemplateError, validate_template

KEY_RE = re.compile(r"^[a-z][a-z0-9_-]{1,23}$")
RESERVED = set(registry.PLATFORMS) | {"all", "custom", "mock", "base"}


def rows() -> list[dict]:
    """库里的自定义平台。表还没建（导入顺序 / 只读探测）时按"没有"处理，不让一次查询把启动打断。"""
    if not db.one("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'custom_platforms'"):
        return []
    return db.all("SELECT * FROM custom_platforms ORDER BY name COLLATE NOCASE")


def _entry(row) -> dict:
    template = db.loads(row["template"], {})
    steps = template.get("steps") or {}
    return {
        "name": row["name"], "verified": True, "tier": "X", "channel": "http",
        "note": row["note"] or "面板里配置的自定义平台", "fields": db.loads(row["fields"], []),
        "custom": True, "local_import": False,
        # 模板里也可以声明积分时效规则，过期估算就能覆盖自建平台
        "validity": template.get("validity") if isinstance(template.get("validity"), dict) else None,
        # 有哪个步骤就支持哪个动作；没配 checkin 的只读平台不会出现在签到动作的可选范围里
        "capabilities": [key for key in ALLOWED_STEPS if key in steps],
    }


def entries() -> dict:
    """给注册表用的元数据。custom=True 让面板能区分内置平台与自定义平台。"""
    return {row["key"]: _entry(row) for row in rows()}


def visible_entries() -> dict:
    """当前请求能看到的自定义平台元数据（平台目录、动作目录用）。

    注册表里的目录是进程级的（含所有 owner 的平台，调度器 / 适配器要用）；接口不能直接把它整个给出去——
    和 /api/platforms 的 summary() 同一口径：单用户模式看全部，多用户下只看自己名下的（管理员也是）。
    别人的名字、说明、字段都不该露出去。
    """
    return {row["key"]: _entry(row) for row in _visible_rows()}


def refresh() -> dict:
    """把库里的自定义平台灌进注册表；启动时和每次增删后调用。

    注册表是进程级的（调度器、适配器都要用），必须加载所有 owner 的平台；
    不能因为当前请求属于某个用户就只加载他的那一份。
    """
    with db.owner_scope(None):
        data = entries()
    registry.set_custom(data)
    return data


def is_custom(key: str) -> bool:
    return key in registry.custom_keys()


def _owner() -> int:
    owner = db.write_owner()
    return 0 if owner is None else int(owner)


def get(key: str) -> dict | None:
    owner = _owner()
    if owner == 0 and db.current_write_owner() is None:
        row = db.one("SELECT * FROM custom_platforms WHERE key = ?", (key,))
    else:
        row = db.one("SELECT * FROM custom_platforms WHERE key = ? AND owner_id = ?", (key, owner))
    if not row:
        return None
    return {"key": row["key"], "name": row["name"], "note": row["note"],
            "fields": db.loads(row["fields"], []), "template": db.loads(row["template"], {}),
            "created_at": db.iso(row["created_at"]), "updated_at": db.iso(row["updated_at"])}


def template_for(key: str) -> dict | None:
    row = db.one("SELECT template FROM custom_platforms WHERE key = ?", (key,))
    return db.loads(row["template"], {}) if row else None


def _validate_fields(fields) -> list[dict]:
    if not isinstance(fields, list) or not fields:
        raise ValueError("至少要有一个凭据字段（比如 token 或 cookie）")
    out = []
    for item in fields:
        if not isinstance(item, dict) or not str(item.get("key", "")).strip():
            raise ValueError("凭据字段要有 key")
        key = str(item["key"]).strip()
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,39}", key):
            raise ValueError(f"凭据字段名不合法：{key}")
        out.append({"key": key, "label": str(item.get("label") or key)[:40],
                    "secret": bool(item.get("secret")), "required": bool(item.get("required", True)),
                    "placeholder": str(item.get("placeholder") or "")[:120]})
    if len({item["key"] for item in out}) != len(out):
        raise ValueError("凭据字段名重复")
    return out


def _validate_key(key: str, current: str | None) -> str:
    key = str(key or "").strip().lower()
    if not KEY_RE.fullmatch(key):
        raise ValueError("平台标识只能用字母开头的小写字母、数字、下划线或短横线（2–24 位）")
    if key in RESERVED and key != current:
        raise ValueError(f"「{key}」是内置平台或保留名，换一个")
    return key


def save(payload: dict) -> dict:
    """新建或更新一个自定义平台。模板不合法时抛 ValueError，不落库。"""
    owner = _owner()
    existing = db.one("SELECT * FROM custom_platforms WHERE key = ? AND owner_id = ?",
                      (str(payload.get("key") or "").strip().lower(), owner))
    key = _validate_key(payload.get("key"), existing["key"] if existing else None)
    name = str(payload.get("name") or "").strip()
    if not name or len(name) > 40:
        raise ValueError("平台名称不能为空，且不超过 40 字")
    fields = _validate_fields(payload.get("fields"))
    template = payload.get("template")
    problems = validate_template(template)
    if problems:
        raise ValueError("；".join(problems))
    now = db.now()
    data = {"name": name, "note": str(payload.get("note") or "").strip()[:200],
            "fields": json.dumps(fields, ensure_ascii=False),
            "template": json.dumps(template, ensure_ascii=False), "updated_at": now}
    if existing:
        sets = ", ".join(f"{column} = ?" for column in data)
        db.execute(f"UPDATE custom_platforms SET {sets} WHERE key = ? AND owner_id = ?",
                   (*data.values(), key, owner))
    else:
        db.insert("custom_platforms", {"owner_id": owner, "key": key, "created_at": now, **data})
    refresh()
    return get(key)


def delete(key: str) -> dict:
    """删除自定义平台。还有账号在用就不删，免得账号变成"平台不存在"的孤儿。"""
    owner = _owner()
    if not db.one("SELECT key FROM custom_platforms WHERE key = ? AND owner_id = ?", (key, owner)):
        raise LookupError(key)
    # 回收站里的账号不算"在用"：到期自动彻底删除，恢复时平台若已不在会在恢复结果里提示
    used = db.all("SELECT alias FROM accounts WHERE platform = ? AND status != 'deleted' ORDER BY id", (key,))
    if used:
        raise ValueError("还有账号在用：" + "、".join(r["alias"] for r in used[:5])
                         + ("等" if len(used) > 5 else "") + "。请先删掉这些账号。")
    db.execute("DELETE FROM custom_platforms WHERE key = ? AND owner_id = ?", (key, owner))
    refresh()
    return {"key": key}


def public(key: str) -> dict:
    """给面板 / 添加账号表单用的条目（不含模板细节之外的东西）。"""
    entry = get(key) or {}
    steps = (entry.get("template") or {}).get("steps") or {}
    return {**entry, "steps": sorted(steps), "accounts": db.scalar(
        "SELECT COUNT(*) FROM accounts WHERE platform = ? AND status != 'deleted'", (key,))}


def _visible_rows() -> list:
    """面板里当前用户能管理的自定义平台：管理员看自己的，普通用户看自己的，single 看全部。"""
    owner = _owner()
    if owner == 0 and db.current_write_owner() is None:
        return rows()
    return db.all("SELECT * FROM custom_platforms WHERE owner_id = ? ORDER BY name COLLATE NOCASE", (owner,))


def summary() -> list[dict]:
    return [public(row["key"]) for row in _visible_rows()]


__all__ = ["TemplateError", "delete", "entries", "get", "is_custom", "public", "refresh",
           "rows", "save", "summary", "template_for", "validate_template", "visible_entries"]
