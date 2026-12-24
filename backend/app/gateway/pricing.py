"""网关成本核算：模型价格目录与费用估算（P0-1）。

价格目录是随包分发的静态 JSON（pricing.json，离线可用），本地覆盖放在数据目录的
gateway_pricing.json（面板保存，优先于内置）。不联网拉价：需要新价或平台自定义价时
在面板覆盖，或直接改数据目录下那份文件。

口径（币种默认 USD，单位见 catalog 的 currency / unit_tokens，默认每百万 tokens）：
  cost = 未命中缓存的输入 × input
       + 缓存命中的输入 × cached（没写 cached 按 input 算）
       + 输出 × output
       + 推理 tokens × reasoning（预留参数；上游 usage 的 completion_tokens 通常已包含推理 tokens，
         所以成本估算不把 gateway_usage.reasoning_tokens 再加一遍，避免重复计费）
input_tokens 按上游 usage 原始上报（含缓存命中部分），所以这里先扣掉 cached 再算输入价。
查不到单价的模型不计费（cost 记 0，priced=False），调用方据此标注「未定价」。
"""
from __future__ import annotations

import fnmatch
import json
import math
from pathlib import Path

from .. import config

BUILTIN_PATH = Path(__file__).with_name("pricing.json")
OVERRIDE_FILE = "gateway_pricing.json"
PRICE_FIELDS = ("input", "output", "cached", "reasoning")
MAX_PRICE = 1_000_000.0
MAX_ENTRIES = 1000
_DEFAULT = {"currency": "USD", "unit_tokens": 1_000_000}


def _read(path: Path, default: dict) -> dict:
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return dict(default)
    return data if isinstance(data, dict) else dict(default)


def builtin() -> dict:
    data = _read(BUILTIN_PATH, {})
    prices = data.get("prices")
    if not isinstance(prices, dict):
        return dict(_DEFAULT, version="", note="", prices={})
    return {"version": str(data.get("version") or ""), "note": str(data.get("note") or ""),
            "currency": str(data.get("currency") or _DEFAULT["currency"]),
            "unit_tokens": _positive_int(data.get("unit_tokens"), _DEFAULT["unit_tokens"]),
            "prices": {str(k): v for k, v in prices.items() if isinstance(v, dict)}}


def override_path() -> Path:
    return Path(config.DATA_DIR) / OVERRIDE_FILE


def overrides() -> dict:
    """本地覆盖：只认 {模型: {input/output/cached/reasoning}}；文件坏了当没有，不影响用量统计。"""
    data = _read(override_path(), {})
    prices = data.get("prices") if isinstance(data.get("prices"), dict) else data
    out = {}
    for name, entry in (prices or {}).items():
        if not isinstance(entry, dict):
            continue
        try:
            out[str(name)] = _clean_entry(name, entry)
        except ValueError:
            continue
    return out


def _positive_int(value, default: int) -> int:
    try:
        num = int(value)
    except (TypeError, ValueError):
        return default
    return num if num > 0 else default


def _clean_entry(name, entry: dict) -> dict:
    label = str(name or "").strip()
    if not label or len(label) > 80:
        raise ValueError("模型名不能为空，且不超过 80 个字符")
    if not isinstance(entry, dict):
        raise ValueError(f"「{label}」的单价要是一个对象（input / output / cached / reasoning）")
    out = {}
    for field in PRICE_FIELDS:
        if field not in entry or entry[field] is None:
            continue
        value = entry[field]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"「{label}」的 {field} 单价要是一个数字")
        if not math.isfinite(float(value)) or value < 0 or value > MAX_PRICE:
            raise ValueError(f"「{label}」的 {field} 单价要在 0 到 {int(MAX_PRICE)} 之间")
        out[field] = float(value)
    if not out:
        raise ValueError(f"「{label}」至少要填 input / output / cached / reasoning 里的一个单价")
    return out


def catalog() -> dict:
    """内置 + 本地覆盖合并后的生效价格表。"""
    base = builtin()
    local = overrides()
    merged = {**base["prices"], **local}
    return {"currency": base["currency"], "unit_tokens": base["unit_tokens"],
            "version": base["version"], "note": base["note"], "prices": merged,
            "builtin_count": len(base["prices"]), "override_count": len(local),
            "override_models": sorted(local), "overrides": local}


def currency() -> str:
    return builtin()["currency"]


def save_overrides(body: dict) -> dict:
    """保存本地覆盖（整体替换数据目录下那份文件），返回刷新后的 catalog。"""
    if not isinstance(body, dict):
        raise ValueError("价格覆盖要是一个对象（模型名 → 单价）")
    prices = body.get("prices") if "prices" in body else body
    if not isinstance(prices, dict):
        raise ValueError("prices 要是一个对象（模型名 → {input, output, cached, reasoning}）")
    if len(prices) > MAX_ENTRIES:
        raise ValueError(f"覆盖条目太多了（最多 {MAX_ENTRIES} 条）")
    cleaned = {str(name).strip(): _clean_entry(name, entry) for name, entry in prices.items()}
    path = override_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"updated_at": config.now().isoformat(timespec="seconds"), "prices": cleaned}
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", "utf-8")
    tmp.replace(path)
    return catalog()


def lookup(model: str, table: dict | None = None):
    """按模型名找单价：先精确匹配（不分大小写），再去掉「池/」前缀匹配，最后按通配符模式匹配。

    返回 (命中的模型名, 单价条目)；找不到返回 (None, None)。
    """
    prices = catalog()["prices"] if table is None else table
    key = str(model or "").strip().lower()
    if not key:
        return None, None
    table_l = {str(k).strip().lower(): (str(k), v) for k, v in prices.items() if isinstance(v, dict)}
    if key in table_l:
        return table_l[key]
    tail = key.split("/", 1)[1] if "/" in key else ""
    if tail and tail in table_l:
        return table_l[tail]
    patterns = sorted((k for k in table_l if "*" in k or "?" in k), key=len, reverse=True)
    for pattern in patterns:
        if fnmatch.fnmatchcase(key, pattern) or (tail and fnmatch.fnmatchcase(tail, pattern)):
            return table_l[pattern]
    return None, None


def _tokens(value) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return max(0, int(value))


def cost(model: str, input_tokens=0, output_tokens=0, cached_tokens=0, reasoning_tokens=0,
         table: dict | None = None) -> dict:
    """算一次（或一组）tokens 的费用：{"cost": 金额, "priced": 是否有单价}。"""
    _name, entry = lookup(model, table)
    if entry is None:
        return {"cost": 0.0, "priced": False}
    inp, out = _tokens(input_tokens), _tokens(output_tokens)
    cached = min(_tokens(cached_tokens), inp)
    reasoning = _tokens(reasoning_tokens)
    p_in = float(entry.get("input") or 0)
    p_out = float(entry.get("output") or 0)
    p_cache = float(entry["cached"]) if entry.get("cached") is not None else p_in
    p_reason = float(entry["reasoning"]) if entry.get("reasoning") is not None else p_out
    unit = float(builtin()["unit_tokens"] or _DEFAULT["unit_tokens"])
    total = ((inp - cached) * p_in + cached * p_cache + out * p_out + reasoning * p_reason) / unit
    return {"cost": round(total, 6), "priced": True}
