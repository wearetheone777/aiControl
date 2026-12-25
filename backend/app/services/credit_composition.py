"""积分构成（F127）：余额由哪些积分包组成 + 套餐类型分类。

事实来源：misakano7545/workbuddy2api-panel（MIT）的「积分构成」视图：逐包列出 PackageName / 剩余 / 总额 /
已用 / 到期，按包名判定套餐类型（免费版 / 体验版 / 活动号 / 标准版 / 未识别；判不出来不猜）。
本文件是独立 Python 实现，只取接口语义；WorkBuddy 的逐包接口在 adapters/workbuddy.py 的 package_detail。
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from .. import config, db
from . import channel_service, maintenance

CACHE_TTL = 60.0
_cache: dict = {}
PLAN_LABELS = {"free": "免费版", "trial": "体验版", "activity": "活动号", "standard": "标准版", "unknown": "未识别"}
_STRONG = (("free", ("free plan", "免费版", "free tier", "免费套餐")),
           ("trial", ("trial", "体验版", "试用", "体验套餐")),
           ("standard", ("标准版", "专业版", "团队版", "企业版", "standard", "pro plan", "premium", "plus", "订阅")))
_ACTIVITY_KEYS = ("拉新", "裂变", "权益包", "赠送", "活动", "邀请", "新人", "bonus pack", "promo", "reward")


def clear_cache() -> None:
    _cache.clear()


def classify_plan(names) -> tuple[str, str]:
    """由包名判定套餐类型，返回 (kind, 证据)。包名为空 → unknown，**不猜**。"""
    cleaned = [str(name or "").strip() for name in (names or []) if str(name or "").strip()]
    if not cleaned:
        return "unknown", ""
    low = [name.lower() for name in cleaned]
    for kind, keys in _STRONG:
        for text in low:
            for key in keys:
                if key.lower() in text:
                    return kind, key
    for text in low:
        if not any(key.lower() in text for key in _ACTIVITY_KEYS):
            return "unknown", ""
    return "activity", "全部为活动/赠送包"


def _fetch(row, adapter=None) -> dict:
    item = {"account_id": int(row["id"]), "alias": row["alias"] or f"#{row['id']}",
            "platform": row["platform"], "supported": True}
    try:
        if adapter is None:
            adapter = channel_service.http_adapter(row)
        fn = getattr(adapter, "package_detail", None)
        data = fn() if callable(fn) else None
    except Exception as e:                              # noqa: BLE001 - 单账号失败不影响其它账号
        item.update(ok=False, error=f"{type(e).__name__}: {e}")
        return item
    if not isinstance(data, dict):
        item.update(supported=False, error="这个平台没有逐包积分构成接口")
        return item
    if not data.get("ok"):
        item.update(ok=False, code=data.get("code", ""), error=data.get("error") or "读取积分构成失败")
        return item
    try:
        return _compose(item, data, row)
    except (TypeError, ValueError, KeyError) as e:
        item.update(ok=False, error=f"积分包数据异常：{type(e).__name__}")
        return item


def _compose(item: dict, data: dict, row) -> dict:
    packages = [p for p in (data.get("packages") or []) if isinstance(p, dict)]
    names = [p.get("name") for p in packages if p.get("name")]
    plan, evidence = classify_plan(names)
    groups: dict[str, dict] = {}
    for pkg in packages:
        remain = float(pkg.get("remain") or 0)
        if remain <= 0:
            continue
        label = str(pkg.get("name") or pkg.get("package_code") or "未命名包")
        group = groups.setdefault(label, {"name": label, "remain": 0.0, "count": 0, "next_expire": ""})
        group["remain"] += remain
        group["count"] += 1
        end = str(pkg.get("end_date") or "")
        if end and (not group["next_expire"] or end < group["next_expire"]):
            group["next_expire"] = end
    # 来源标签汇总（WorkBuddy 逐包接口的 grantReason：Buddy 加油站签到 / 成长计划奖励 …）
    source_groups: dict[str, float] = {}
    for pkg in packages:
        remain = float(pkg.get("remain") or 0)
        if remain <= 0:
            continue
        label = str(pkg.get("source") or pkg.get("name") or "未标注来源")
        source_groups[label] = source_groups.get(label, 0.0) + remain
    # 把带精确到期时刻与来源标签的逐包积分同步进 point_expiries，让积分到期页 / 积分中心口径一致
    try:
        from . import credit_service
        credit_service.sync_package_expiries(int(row["id"]), packages)
    except Exception:                                   # noqa: BLE001 - 同步失败不影响积分构成展示
        pass
    today = config.today()
    exp7 = exp30 = 0.0
    for pkg in packages:
        remain = float(pkg.get("remain") or 0)
        end = str(pkg.get("end_date") or "")
        if remain <= 0 or not end:
            continue
        try:
            days = (date.fromisoformat(end) - today).days
        except ValueError:
            continue
        if days < 0:
            continue
        if days <= 7:
            exp7 += remain
        if days <= 30:
            exp30 += remain
    item.update(ok=True, plan=plan, plan_label=PLAN_LABELS.get(plan, plan), plan_evidence=evidence,
                remain=round(float(data.get("remain") or 0), 2), size=round(float(data.get("size") or 0), 2),
                active_count=int(data.get("active_count") or 0),
                packages_total=int(data.get("packages_total") or len(packages)),
                packages=packages, groups=sorted(groups.values(), key=lambda g: -g["remain"]),
                sources=sorted(({"label": k, "remain": round(v, 2)} for k, v in source_groups.items()),
                               key=lambda s: -s["remain"]),
                expiring_7d=round(exp7, 2), expiring_30d=round(exp30, 2),
                fetched_at=data.get("fetched_at") or "")
    return item


def overview(platform: str = "", refresh: bool = False) -> dict:
    """全部账号的积分构成（只读；60 秒缓存；账号间最多 3 个并发查询，与参考实现同口径）。"""
    key = ("composition", platform or "")
    hit = _cache.get(key)
    if hit and not refresh and time.time() - hit["ts"] < CACHE_TTL:
        return hit["data"]
    rows = [row for row in db.all("SELECT * FROM accounts WHERE status != 'deleted' ORDER BY id")
            if row["status"] == "active" and not maintenance.is_demo_account(row)
            and (not platform or row["platform"] == platform)]
    pairs = []
    for row in rows:                                    # 只留实现了逐包接口的适配器（目前是 WorkBuddy）
        try:
            adapter = channel_service.http_adapter(row)
        except Exception:                               # noqa: BLE001 - 造不出适配器的账号直接跳过
            continue
        if callable(getattr(adapter, "package_detail", None)):
            pairs.append((row, adapter))
    with ThreadPoolExecutor(max_workers=3) as pool:
        items = list(pool.map(lambda pair: _fetch(pair[0], pair[1]), pairs))
    items.sort(key=lambda x: (-(x.get("remain") or 0), x["account_id"]))
    data = {"accounts": items, "platform": platform or "", "cache_seconds": int(CACHE_TTL),
            "note": "只读逐包查询；到期日以平台给的扣费截止 / 到期字段为准，缺失的标「未提供」，不倒推"}
    _cache[key] = {"ts": time.time(), "data": data}
    return data
