"""成长中心的逐项开关和每日写请求上限，保存在 settings 表。

面板里改一次，任务和手动执行都按这里的口径。任务是"只能更保守"的一层：全局设置里是
"只查不做"的子项（盲盒、连登兑换、补登卡），任务里不能设成自动，要自动只能回到这里改——
这样一次误点任务选项不会把不可逆的动作打开。
"""
from __future__ import annotations

import json

from .. import db
from ..adapters.base import DEFAULT_WRITE_CAP, GROWTH_ITEMS, GROWTH_MODES, MAX_WRITE_CAP

POLICY_KEY = "growth_policy"
_LEVEL = {"off": 0, "inspect": 1, "auto": 2}
_LABEL = {"off": "关闭", "inspect": "只查不做", "auto": "自动执行"}
_REQUEST_MODES = ("policy", "inspect", "auto")


def _saved_row():
    owner = db.write_owner()
    if owner is None:
        return db.one("SELECT value FROM settings WHERE key = ?", (POLICY_KEY,))
    return db.one("SELECT value FROM settings WHERE key = ? AND owner_id = ?", (POLICY_KEY, owner))


def get() -> dict:
    """当前口径：{子项: 模式} 加每日写请求上限。没保存过或存坏的值回落到默认。"""
    row = _saved_row()
    saved = db.loads(row["value"], {}) if row else {}
    saved = saved if isinstance(saved, dict) else {}
    wanted = saved.get("items") if isinstance(saved.get("items"), dict) else {}
    items = {key: wanted[key] if wanted.get(key) in GROWTH_MODES else meta["default"]
             for key, meta in GROWTH_ITEMS.items()}
    cap = saved.get("daily_write_cap")
    if isinstance(cap, bool) or not isinstance(cap, int) or not 1 <= cap <= MAX_WRITE_CAP:
        cap = DEFAULT_WRITE_CAP
    return {"items": items, "daily_write_cap": cap}


def modes(overrides: dict | None = None) -> dict[str, str]:
    """任务里点名的子项和它们的模式；不能超过全局设置的口径。"""
    if overrides is None:
        overrides = {}
    if not isinstance(overrides, dict):
        raise ValueError("成长中心子项必须是对象")
    policy = get()["items"]
    out = {}
    for key, mode in overrides.items():
        if key not in GROWTH_ITEMS:
            raise ValueError(f"未知的成长中心子项：{key}")
        if mode not in GROWTH_MODES:
            raise ValueError("成长中心子项的模式只能是：关闭 / 只查不做 / 自动执行")
        if _LEVEL[mode] > _LEVEL[policy[key]]:
            raise ValueError(f"「{GROWTH_ITEMS[key]['name']}」在成长中心设置里是「{_LABEL[policy[key]]}」，"
                             f"任务里不能设为「{_LABEL[mode]}」")
        out[key] = mode
    return out


def request_modes(items, mode: str = "policy") -> dict[str, str]:
    """手动执行时的子项模式：inspect 一律只查；auto 要求全局设置里本来就是自动，否则拒绝。"""
    if not isinstance(items, list) or not items:
        raise ValueError("请指定要执行的成长中心子项")
    unknown = [key for key in items if key not in GROWTH_ITEMS]
    if unknown:
        raise ValueError(f"未知的成长中心子项：{'、'.join(map(str, unknown))}")
    if mode not in _REQUEST_MODES:
        raise ValueError("执行方式只能是：按设置 / 只查 / 执行")
    policy = get()["items"]
    if mode == "inspect":
        return {key: "inspect" for key in items}
    denied = [GROWTH_ITEMS[key]["name"] for key in items if policy[key] != "auto"]
    if mode == "auto" and denied:
        raise ValueError(f"「{'」「'.join(denied)}」是只查不做（或已关闭），没有执行。"
                         "要自动执行，先到「通知与平台」的成长中心设置里改")
    return {key: policy[key] for key in items if policy[key] != "off"}


def update(patch: dict) -> dict:
    """保存面板提交的设置：{"items": {子项: 模式}, "daily_write_cap": 整数}，只处理出现的键。"""
    if not isinstance(patch, dict):
        raise ValueError("成长中心设置必须是对象")
    unknown = set(patch) - {"items", "daily_write_cap"}
    if unknown:
        raise ValueError(f"未知的设置项：{'、'.join(sorted(unknown))}")
    current = get()
    items = dict(current["items"])
    if "items" in patch:
        wanted = patch["items"]
        if not isinstance(wanted, dict):
            raise ValueError("成长中心子项必须是对象")
        for key, mode in wanted.items():
            if key not in GROWTH_ITEMS:
                raise ValueError(f"未知的成长中心子项：{key}")
            if mode not in GROWTH_MODES:
                raise ValueError("成长中心子项的模式只能是：关闭 / 只查不做 / 自动执行")
            items[key] = mode
    cap = current["daily_write_cap"]
    if "daily_write_cap" in patch:
        cap = patch["daily_write_cap"]
        if isinstance(cap, bool) or not isinstance(cap, int) or not 1 <= cap <= MAX_WRITE_CAP:
            raise ValueError(f"每日写请求上限要是 1–{MAX_WRITE_CAP} 的整数")
    owner = db.write_owner()
    if owner is None:
        owner = 0
    with db.tx() as c:
        c.execute("INSERT INTO settings (owner_id, key, value, updated_at) VALUES (?, ?, ?, ?) "
                  "ON CONFLICT(owner_id, key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                  (owner, POLICY_KEY, json.dumps({"items": items, "daily_write_cap": cap}), db.now()))
    return public()


def public() -> dict:
    """给面板的形状：子项目录带上当前模式和默认模式。"""
    policy = get()
    return {
        "items": [{"key": key, "name": meta["name"], "mode": policy["items"][key], "default": meta["default"],
                   "irreversible": meta["irreversible"], "hint": meta["hint"]}
                  for key, meta in GROWTH_ITEMS.items()],
        "daily_write_cap": policy["daily_write_cap"], "max_write_cap": MAX_WRITE_CAP,
    }
