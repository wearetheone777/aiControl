"""近 N 天趋势（三条线，只读）：积分余额 / 签到成功率 / 到期积分。

为什么单独做：积分中心只有「当天卡片」与仅看余额的余额趋势，签到成功率只有窗口汇总（近 7 天一个数），
到期只有未来 N 天的预测；没有一处能回答「这 30 天里余额、成功率、到期分别怎么走」。本模块只读
balance_snapshots / checkin_records / point_expiries，不写一行数据、不发任何请求、不发通知。

口径（与积分中心、签到质量、到期面板同一份，不另立一套）：
  · **未知一律 value=null + known=false，绝不写 0**：没有数据的日期在图上是断开的空白，不是 0 线；
  · 余额：每天取各账号「该日及之前最近一次快照」相加（沿用 credit_service._last_known 的口径）。
    快照来源照原样用，脏值（非数字 / bool）按未知跳过（F149 同口径）。
    一天里**一个账号都没有可沿用的快照** → 该日 value=null（旧的 credit_service.trend 会把这种日子
    写 0，面板就画成「余额 0」——本批顺手修的就是它）；
    只有部分账号有快照时只加已知部分，并在 accounts_known / partial 里标出来，绝不把未知账号当 0 加；
  · 签到成功率：分母 = 可判定记录（成功 + 已签 + 未成功 + 等自动补跑），无活动不进分母——直接复用
    checkin_quality._Bucket，不另写一套计数；分母 0 → null；比率保留一位小数（面板统一一位）。
    回收站 / 演示账号不计、换过凭据后留下的当天失败与签到看板同口径剔除；
  · 到期积分：当天到期的积分合计；points<=0 的占位条目是「金额未知」，不按 0 计（只在 partial /
    unknown_count 里说明）；某个分组里一条到期记录都没有时整段按未知，不画 0 线；
  · 分组：不传 = 合计；account = 逐账号（余额 / 到期）；platform = 逐平台（成功率）。
"""
from __future__ import annotations

from datetime import date, timedelta

from .. import config, db
from ..adapters import registry
from . import checkin_quality as cq
from . import checkin_service as cs
from . import credit_service
from . import maintenance

DEFAULT_DAYS = 30
MIN_DAYS = 1
MAX_DAYS = 90
#: 面板上的三个窗口按钮；接口本身接受 1–90 天（超上限截断并在 notes 里说明）
UI_WINDOWS = (7, 14, 30)

METRIC_BALANCE = "balance"
METRIC_CHECKIN_RATE = "checkin_rate"
METRIC_EXPIRY = "expiry"
METRICS = (METRIC_BALANCE, METRIC_CHECKIN_RATE, METRIC_EXPIRY)

GROUP_TOTAL = ""
GROUP_ACCOUNT = "account"
GROUP_PLATFORM = "platform"
GROUPS = (GROUP_TOTAL, GROUP_ACCOUNT, GROUP_PLATFORM)

#: 单位与小数位与现有页面一致：比率一位小数（传百分数，如 96.2），积分整数
UNITS = {
    METRIC_BALANCE: {"kind": "points", "suffix": "", "decimals": 0},
    METRIC_CHECKIN_RATE: {"kind": "ratio", "suffix": "%", "decimals": 1},
    METRIC_EXPIRY: {"kind": "points", "suffix": "", "decimals": 0},
}

#: 窗口之前多读一段余额快照：窗口头几天可能还没有快照，要能沿用更早的余额
BALANCE_FLOOR_DAYS = 120
UNKNOWN_PLATFORM_NAME = cq.UNKNOWN_PLATFORM_NAME
TOTAL_LABEL = "全部账号"


def _span(days) -> tuple[int, int, bool]:
    """（实际窗口天数, 请求的天数, 是否被截断）。缺省 30；非法值抛 ValueError（接口层翻 422）。"""
    if days is None or str(days).strip() == "":
        return DEFAULT_DAYS, DEFAULT_DAYS, False
    try:
        value = int(days)
    except (TypeError, ValueError):
        raise ValueError("days 必须是整数") from None
    if value < MIN_DAYS:
        raise ValueError(f"days 至少 {MIN_DAYS} 天")
    if value > MAX_DAYS:
        return MAX_DAYS, value, True
    return value, value, False


def _window(span: int, last_day: date) -> list[str]:
    return [(last_day - timedelta(days=back)).isoformat() for back in range(span - 1, -1, -1)]


def _accounts() -> dict[int, dict]:
    """参与统计的账号（不含回收站与演示账号，口径同签到质量 / 到期面板 / 积分中心）。"""
    rows = db.all("SELECT id, platform, alias, status, credential_ref, credential_issued_at "
                  "FROM accounts WHERE status != 'deleted' ORDER BY id")
    return {int(r["id"]): r for r in rows if not maintenance.is_demo_account(r)}


def _platform_label(key: str) -> str:
    return registry.platform_name(key) if key else UNKNOWN_PLATFORM_NAME


def _account_label(account) -> str:
    alias = str(account["alias"] or "").strip()
    return alias or f"#{int(account['id'])}"


def _groups(accounts: dict[int, dict], group_by: str) -> list[tuple[str, list[int], str]]:
    """（分组 key, 该组的账号 id 列表, 显示名）。合计 / 逐账号 / 逐平台三种，顺序稳定。"""
    ids = sorted(accounts)
    if group_by == GROUP_ACCOUNT:
        return [(str(aid), [aid], _account_label(accounts[aid])) for aid in ids]
    if group_by == GROUP_PLATFORM:
        by_platform: dict[str, list[int]] = {}
        for aid in ids:
            by_platform.setdefault(str(accounts[aid]["platform"] or ""), []).append(aid)
        return [(key, by_platform[key], _platform_label(key)) for key in sorted(by_platform)]
    return [(GROUP_TOTAL, ids, TOTAL_LABEL)]


def _keys_for(account, group_by: str) -> list[str]:
    if group_by == GROUP_ACCOUNT:
        return [str(int(account["id"]))]
    if group_by == GROUP_PLATFORM:
        return [str(account["platform"] or "")]
    return [GROUP_TOTAL]


def _stats(points: list[dict], metric: str) -> dict:
    """序列级汇总：已知 / 未知天数、最近一个已知值、区间首末差（任一端未知 → null）。"""
    known = [p for p in points if p["known"] and p["value"] is not None]
    current = known[-1]["value"] if known else None
    first = known[0]["value"] if known else None
    change = None
    if current is not None and first is not None:
        change = round(current - first, 1) if metric == METRIC_CHECKIN_RATE else current - first
    return {"known_days": len(known), "unknown_days": len(points) - len(known),
            "current": current, "first": first, "change": change, "no_data": not known}


# ---------------------------------------------------------------- 余额
def _balance_points(ids: list[int], by_account: dict[int, dict[str, int]], window: list[str]) -> list[dict]:
    """把「各账号的日快照」折算成这一组每天的值：能沿用的相加，一个都没有就 null（不写 0）。"""
    points = []
    for day in window:
        total, known_any, observed_any, unknown = 0, False, False, 0
        for aid in ids:
            known = by_account.get(aid) or {}
            value = credit_service._last_known(known, day)
            if value is None:
                unknown += 1
                continue
            total += value
            known_any = True
            if day in known:
                observed_any = True
        points.append({
            "date": day,
            "value": total if known_any else None,
            "known": known_any,
            # observed：当天真的有新快照（否则是沿用上一次）；前端用来区分实线 / 空心点
            "observed": observed_any,
            "accounts_known": len(ids) - unknown,
            "accounts_total": len(ids),
            # partial：这组里还有账号没有快照，合计只含已知部分（不当 0 加）
            "partial": bool(known_any and unknown),
        })
    return points


def _balance(window: list[str], group_by: str, accounts: dict[int, dict]):
    ids = sorted(accounts)
    floor = (date.fromisoformat(window[0]) - timedelta(days=BALANCE_FLOOR_DAYS)).isoformat()
    rows = db.all("SELECT account_id, day, balance FROM balance_snapshots "
                  "WHERE day >= ? AND day <= ? ORDER BY account_id, day, id", (floor, window[-1]))
    by_account: dict[int, dict[str, int]] = {}
    dirty = 0
    for row in rows:
        aid = int(row["account_id"])
        if aid not in accounts:
            continue
        value = credit_service._safe_balance(row["balance"])
        if value is None:
            dirty += 1
            continue                          # 脏值按未知跳过，不当作 0
        by_account.setdefault(aid, {})[str(row["day"])[:10]] = value

    series, notes = [], []
    for key, group_ids, label in _groups(accounts, group_by):
        points = _balance_points(group_ids, by_account, window)
        series.append({"key": key, "label": label, "platform": "", "points": points, **_stats(points, METRIC_BALANCE)})
    series.sort(key=lambda s: (-(s["current"] if s["current"] is not None else -1), s["label"]))
    if not ids:
        notes.append("还没有参与统计的账号（回收站与演示账号不计），余额整段未知，不画 0 线")
    if dirty:
        notes.append(f"{dirty} 条余额快照不是数字（脏值），按未知跳过，不当作 0 计")
    if any(p["partial"] for s in series for p in s["points"]):
        notes.append("部分日期里还有账号没有余额快照：合计只含已知账号，未计入的账号写成 accounts_total - "
                     "accounts_known，不当 0 相加")
    return series, notes, {"dirty_snapshots": dirty}


# ---------------------------------------------------------------- 签到成功率
def _checkin_rate(window: list[str], group_by: str, accounts: dict[int, dict], today: str):
    rows = db.all("SELECT account_id, checkin_date, result, code, attempts, finished_at, detail_json "
                  "FROM checkin_records WHERE checkin_date >= ? AND checkin_date <= ? "
                  "ORDER BY checkin_date, id", (window[0], window[-1]))
    buckets: dict[str, dict[str, cq._Bucket]] = {}
    excluded = {"orphan_records": 0, "stale_today": 0}
    for row in rows:
        aid = int(row["account_id"])
        account = accounts.get(aid)
        if account is None:
            excluded["orphan_records"] += 1
            continue
        day = str(row["checkin_date"])
        # 换过凭据后留下的当天失败不算结论：与签到看板 / 账号健康 / 签到质量同口径
        if day == today and cs.stale_failure(account, row):
            excluded["stale_today"] += 1
            continue
        for key in _keys_for(account, group_by):
            buckets.setdefault(key, {}).setdefault(day, cq._Bucket()).add(row)

    series = []
    for key, _ids, label in _groups(accounts, group_by):
        points = []
        for day in window:
            bucket = (buckets.get(key) or {}).get(day)
            denom = bucket.attempt_records if bucket is not None else 0
            signed = (bucket.success + bucket.already) if bucket is not None else 0
            points.append({
                "date": day,
                # 分母 0（当天没有可判定的签到）→ null，不写 0%
                "value": round(signed / denom * 100, 1) if denom else None,
                "known": denom > 0,
                "observed": denom > 0,
                "samples": denom,
                "signed": signed,
                "failed": bucket.failed if bucket is not None else 0,
                "retrying": bucket.retrying if bucket is not None else 0,
                "no_activity": bucket.no_activity if bucket is not None else 0,
                "partial": False,
            })
        series.append({"key": key, "label": label, "platform": key if group_by == GROUP_PLATFORM else "",
                       "points": points, **_stats(points, METRIC_CHECKIN_RATE)})
    series.sort(key=lambda s: (-(s["current"] if s["current"] is not None else -1), s["label"]))

    notes = ["成功率 =（成功 + 已签）÷ 可判定记录；无活动（inactive / unsupported / no_entry）不进分母，"
             "等自动补跑（cooldown）仍在分母里，分母为 0 的日期写「未知」而不是 0%"]
    if excluded["stale_today"]:
        notes.append(f"{excluded['stale_today']} 条今天的失败发生在凭据更新之前，已剔除（与签到看板同口径）")
    if excluded["orphan_records"]:
        notes.append(f"{excluded['orphan_records']} 条记录属于已删除 / 演示账号，不计入")
    return series, notes, dict(excluded)


# ---------------------------------------------------------------- 到期积分
def _expiry_has_data(accounts: dict[int, dict]) -> dict[int, int]:
    """每个账号有没有任何到期记录（不限窗口）：一条都没有 = 未知，不能当「0 分到期」。"""
    rows = db.all("SELECT account_id, COUNT(*) AS n FROM point_expiries GROUP BY account_id")
    return {int(r["account_id"]): int(r["n"] or 0) for r in rows if int(r["account_id"]) in accounts}


def _expiry(window: list[str], group_by: str, accounts: dict[int, dict]):
    has_by_account = _expiry_has_data(accounts)
    rows = db.all("SELECT account_id, points, expire_at FROM point_expiries "
                  "WHERE expire_at >= ? AND expire_at <= ? ORDER BY expire_at, id", (window[0], window[-1]))
    cells: dict[str, dict[str, dict]] = {}
    for row in rows:
        aid = int(row["account_id"])
        account = accounts.get(aid)
        if account is None:
            continue                          # 回收站 / 演示账号：与到期面板一致，不计
        day = str(row["expire_at"])[:10]
        points_value = int(row["points"] or 0)
        for key in _keys_for(account, group_by):
            cell = cells.setdefault(key, {}).setdefault(day, {"points": 0, "unknown": 0, "count": 0})
            cell["count"] += 1
            if points_value > 0:
                cell["points"] += points_value
            else:
                cell["unknown"] += 1          # 占位 0 分 = 金额未知，不按 0 计

    series, unknown_groups = [], 0
    for key, group_ids, label in _groups(accounts, group_by):
        if not any(has_by_account.get(aid) for aid in group_ids):
            unknown_groups += 1
            points = [{"date": day, "value": None, "known": False, "observed": False, "count": 0,
                       "unknown_count": 0, "partial": False} for day in window]
        else:
            points = []
            for day in window:
                cell = (cells.get(key) or {}).get(day)
                points.append({
                    "date": day,
                    "value": cell["points"] if cell else 0,
                    "known": True,
                    "observed": True,
                    "count": cell["count"] if cell else 0,
                    "unknown_count": cell["unknown"] if cell else 0,
                    "partial": bool(cell and cell["unknown"]),
                })
        series.append({"key": key, "label": label,
                       "platform": key if group_by == GROUP_PLATFORM else "",
                       "points": points, **_stats(points, METRIC_EXPIRY)})
    series.sort(key=lambda s: (-(s["current"] if s["current"] is not None else -1), s["label"]))

    notes = ["到期积分按到期日聚合：当天没有到期条目就是 0 分（真的没有）；一条到期记录都没有的账号写「未知」，"
             "不画成 0 线"]
    if unknown_groups:
        notes.append(f"{unknown_groups} 个分组里没有任何到期记录（平台没报过期日、也没按规则估算），整段按未知")
    if any(p["partial"] for s in series for p in s["points"]):
        notes.append("有到期条目的积分是占位 0（金额未知）：不按 0 计，只算已知部分，并在 unknown_count 里说明")
    return series, notes, {"groups_without_expiry_data": unknown_groups}


# ---------------------------------------------------------------- 组装
def report(days=None, metric=None, group_by=None, today=None) -> dict:
    """近 N 天趋势（只读）。days 缺省 30、上限 90（超限截断并在 notes 里说明）。"""
    span, requested, clamped = _span(days)
    metric_key = str(metric or METRIC_BALANCE).strip().lower()
    if metric_key not in METRICS:
        raise ValueError(f"metric 只支持 {' / '.join(METRICS)}，收到的是 {metric!r}")
    group = str(group_by or "").strip().lower()
    if group not in GROUPS:
        allowed = " / ".join(g for g in GROUPS if g) or "不传"
        raise ValueError(f"group_by 只支持 不传 / {allowed}，收到的是 {group_by!r}")

    last_day = today or config.today()
    window = _window(span, last_day)
    accounts = _accounts()

    if metric_key == METRIC_BALANCE:
        series, notes, excluded = _balance(window, group, accounts)
    elif metric_key == METRIC_CHECKIN_RATE:
        series, notes, excluded = _checkin_rate(window, group, accounts, window[-1])
    else:
        series, notes, excluded = _expiry(window, group, accounts)

    union_known = [any(s["points"][i]["known"] for s in series) for i in range(span)] if series else []
    coverage = {"days": span, "known_days": sum(1 for x in union_known if x),
                "unknown_days": sum(1 for x in union_known if not x)}
    if clamped:
        notes.append(f"days 上限 {MAX_DAYS} 天，已按 {MAX_DAYS} 天计算（请求的是 {requested} 天）")
    if coverage["unknown_days"]:
        notes.append(f"{coverage['unknown_days']} 天没有任何数据（value=null、known=false）：图上断开，不画成 0")

    return {
        "generated_at": config.now().isoformat(timespec="seconds"),
        "today": last_day.isoformat(),
        "days": span,
        "days_requested": requested,
        "days_clamped": clamped,
        "max_days": MAX_DAYS,
        "windows": list(UI_WINDOWS),
        "metric": metric_key,
        "group_by": group,
        "window": {"from": window[0], "to": window[-1], "days": span},
        "unit": dict(UNITS[metric_key]),
        "coverage": coverage,
        "series": series,
        "empty": coverage["known_days"] == 0,
        "excluded": excluded,
        "notes": notes,
    }
