"""账号健康总览：一张表看清每个账号「还能不能用」。

以前要一个号一个号点开看（凭据面板看活性、签到历史看成功率、积分中心看余额、到期面板看到期），
没有一处能把同一账号的这几件事并排放。本模块只做聚合，判定全部复用已有口径：

  · 凭据状态 / 最后成功鉴权 / 距今天数 → services.credential_probe（吊销终态 / 疑似吊销 / 临时失败 / 未知）；
  · 近 N 天签到成功率 → checkin_records（ok / already 记成功；无活动不计分母；换过凭据后留下的当天失败
    与看板同口径地剔除，见 checkin_service.stale_failure）；
  · 最近余额与来源 → balance_snapshots 的最后一条；
  · 近 N 天到期额度 → services.expiry_forecast（一份实现，不在这里重算）。

未知口径（docs/UNKNOWN-ZERO-AUDIT.md）：拿不到就是 null / known=false，绝不用 0 冒充。

**旧版占位 0 的口径漏洞**（本批顺手修的一处）：旧版本没取到余额时把 0 写进 balance_snapshots 并标
source=reported。直接在总览里显示这条 0 就是拿未知冒充真值，所以这里不认它：
  · 同一天有余额接口读数（balance_samples 里的正值）→ 改用那个读数，并说明原委；
  · 有「花到 0」的流水佐证（change < 0 且 balance_after = 0）→ 认作真实余额 0；
  · 都没有 → points=None、source=placeholder_zero、note 写明为什么不当真。
只有 source=balance_api（余额接口直接读到）的 0 无条件认作真实余额。

安全：只回传结论与类型（来源只给 balance_api / reported / checkin / balance_sample / placeholder_zero
这类标签），**不回传令牌、Cookie、密钥、凭据路径或 credential_ref**。
"""
from __future__ import annotations

from datetime import timedelta

from .. import config, db
from ..adapters import registry
from . import checkin_service as cs
from . import credential_probe as probe
from . import expiry_forecast, maintenance

DEFAULT_DAYS = 7
MIN_DAYS = 1
MAX_DAYS = 90

SORT_SEVERITY = "severity"
SORT_LAST_AUTH = "last_auth"
SORT_NAME = "name"
SORT_PLATFORM = "platform"
SORTS = (SORT_SEVERITY, SORT_LAST_AUTH, SORT_NAME, SORT_PLATFORM)
DEFAULT_SORT = SORT_SEVERITY

#: 严重度：终态（已吊销）> 疑似被吊销 > 临时失败 > 其他（正常 / 未知）
SEVERITY = {probe.REVOKED: 0, probe.STALE: 1, probe.TRANSIENT: 2}
SEVERITY_OTHER = 3

STATE_LABELS = {
    probe.ALIVE: "正常",
    probe.STALE: "疑似被吊销",
    probe.REVOKED: "已吊销（终态）",
    probe.TRANSIENT: "临时失败",
    probe.UNKNOWN: "未知",
}

#: 余额来源只给类型名（面板自己映射文案），不带路径、不带凭据字段
SOURCE_LABELS = {
    "balance_api": "余额接口",
    "reported": "平台上报",
    "checkin": "签到读数",
    "balance_sample": "当天余额读数",
    "placeholder_zero": "旧版占位值",
    "unknown": "未知",
}
#: 这些来源的 0 无条件算真实余额（余额接口直接读到的 0 就是 0）
TRUSTED_ZERO_SOURCES = ("balance_api",)
SUCCESS_RESULTS = ("ok", "already")


def _window(value) -> int:
    """窗口天数：缺省 7，越界钳到 1..90（不报错，与到期预测同一个宽松口径）。"""
    if value is None or str(value).strip() == "":
        return DEFAULT_DAYS
    try:
        days = int(value)
    except (TypeError, ValueError):
        return DEFAULT_DAYS
    return min(max(days, MIN_DAYS), MAX_DAYS)


def _num(value):
    """余额 / 读数转数字：非数字、None、bool 一律 None（按未知处理，不臆造 0）。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    return int(number) if number.is_integer() else number


def _account_rows() -> dict:
    """参与统计的账号（不含回收站与演示账号，口径同到期面板 / 积分中心）。"""
    rows = db.all("SELECT * FROM accounts WHERE status != 'deleted' ORDER BY id")
    return {int(row["id"]): row for row in rows if not maintenance.is_demo_account(row)}


def _checkin_stats(accounts: dict, first: str, last: str) -> dict:
    """每个账号在窗口内的签到结论计数：成功（ok / already）/ 失败 / 无活动 / 参与总数。

    无活动（inactive / unsupported / no_entry）不是失败，也不进分母——平台本来就没有签到这件事。
    当天那条失败如果发生在当前凭据写入之前（中途换过登录态），与看板同口径地剔除。
    """
    out: dict[int, dict] = {}
    rows = db.all(
        "SELECT r.account_id, r.checkin_date, r.result, r.finished_at, a.credential_issued_at "
        "FROM checkin_records r JOIN accounts a ON a.id = r.account_id "
        "WHERE r.checkin_date >= ? AND r.checkin_date <= ? ORDER BY r.account_id, r.checkin_date",
        (first, last))
    for row in rows:
        aid = int(row["account_id"])
        if str(row["checkin_date"]) == last:
            account = accounts.get(aid)
            if account is not None and cs.stale_failure(account, row):
                continue
        item = out.setdefault(aid, {"success": 0, "total": 0, "failed": 0, "no_activity": 0})
        result = str(row["result"] or "")
        if result in cs.NO_ACTIVITY_RESULTS:
            item["no_activity"] += 1
            continue
        item["total"] += 1
        if result in SUCCESS_RESULTS:
            item["success"] += 1
        else:
            item["failed"] += 1
    return out


def _balance_entry(row, positive: dict, spent_zero: set) -> dict:
    """一条余额快照 → 可展示的余额结论（含「旧版占位 0 不当真」的判定）。"""
    aid, day = int(row["account_id"]), str(row["day"] or "")
    source = str(row["source"] or "")
    value = _num(row["balance"])
    empty = {"points": None, "known": False, "source": "unknown",
             "source_label": SOURCE_LABELS["unknown"], "day": day or None, "note": ""}
    if value is None:
        return {**empty, "note": "余额列不是数字（库里是脏值），按未知处理，不填 0"}
    if value == 0 and source not in TRUSTED_ZERO_SOURCES:
        fallback = positive.get((aid, day))
        if fallback is not None:
            stamp = str(fallback[1] or "")[11:16] or "当天"
            return {"points": fallback[0], "known": True, "source": "balance_sample",
                    "source_label": SOURCE_LABELS["balance_sample"], "day": day or None,
                    "note": (f"库里的 {source or '未知来源'} 余额是 0（旧版没取到余额时的占位值），"
                             f"改用 {stamp} 的余额读数")}
        if (aid, day) not in spent_zero:
            return {**empty, "source": "placeholder_zero",
                    "source_label": SOURCE_LABELS["placeholder_zero"],
                    "note": (f"库里的 {source or '未知来源'} 余额是 0（旧版没取到余额时的占位值），"
                             "但没有「花到 0」的流水佐证：按未知处理，不当真实余额")}
    return {"points": value, "known": True, "source": source or "unknown",
            "source_label": SOURCE_LABELS.get(source, source or SOURCE_LABELS["unknown"]),
            "day": day or None, "note": ""}


def _balances(ids: list) -> dict:
    """每个账号最近一条余额快照 → 余额结论；再补偿「旧版占位 0」的两类佐证。"""
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    rows = db.all(f"SELECT account_id, day, balance, source, ts FROM balance_snapshots "
                  f"WHERE account_id IN ({marks}) ORDER BY account_id, day, id", tuple(ids))
    latest: dict[int, object] = {}
    for row in rows:
        latest[int(row["account_id"])] = row          # 逐账号留最后一条（day, id 升序）
    days = sorted({str(row["day"]) for row in rows})
    positive: dict[tuple, tuple] = {}
    spent_zero: set = set()
    if days:
        dmarks = ",".join("?" for _ in days)
        for row in db.all(f"SELECT account_id, substr(ts, 1, 10) AS day, balance, ts FROM balance_samples "
                          f"WHERE account_id IN ({marks}) AND substr(ts, 1, 10) IN ({dmarks}) ORDER BY ts",
                          (*ids, *days)):
            value = _num(row["balance"])
            if value is not None and value > 0:
                positive[(int(row["account_id"]), str(row["day"]))] = (value, str(row["ts"] or ""))
        for row in db.all(f"SELECT account_id, substr(ts, 1, 10) AS day FROM point_ledgers "
                          f"WHERE account_id IN ({marks}) AND change < 0 AND balance_after = 0 "
                          f"AND substr(ts, 1, 10) IN ({dmarks})", (*ids, *days)):
            spent_zero.add((int(row["account_id"]), str(row["day"])))
    return {aid: _balance_entry(row, positive, spent_zero) for aid, row in latest.items()}


def _expiring(win: int, today) -> dict:
    """未来 N 天到期额度（直接复用到期预测的按账号汇总，一份实现）。"""
    fc = expiry_forecast.forecast(win, today=today)
    return {int(item["account_id"]): item for item in fc["accounts"]}


def _days_text(days) -> str:
    """距最后一次成功鉴权多久（说清是「从来没有」还是「N 天」）。"""
    if days is None:
        return "从来没有成功鉴权过"
    number = int(days)
    return f"{number} 天无成功鉴权" if number >= 1 else "最近一天内还有成功鉴权"


def _attention(state: str, days, checkin: dict, win: int) -> tuple[bool, str]:
    """要不要人管，以及一句话原因（必须带天数或条数，空话「需人工」不算）。"""
    if state == probe.REVOKED:
        return True, f"凭据已被服务端吊销（终态，不会自动重试），{_days_text(days)}"
    if state == probe.STALE:
        return True, f"凭据疑似被吊销，{_days_text(days)}"
    if state == probe.TRANSIENT:
        failed = int(checkin.get("failed") or 0)
        return True, (f"最近一次鉴权失败是临时故障（可自动重试），"
                      f"近 {win} 天 {failed} 次签到失败")
    failed = int(checkin.get("failed") or 0)
    if failed:
        total = int(checkin.get("total") or 0)
        rate = checkin.get("success_rate")
        tail = "" if rate is None else f"（成功率 {round(rate * 100, 1)}%）"
        return True, f"近 {win} 天 {total} 次签到里 {failed} 次失败{tail}"
    return False, ""


def _sort_key(entry: dict, key: str) -> tuple:
    if key == SORT_NAME:
        return (str(entry["alias"]).casefold(), entry["account_id"])
    if key == SORT_PLATFORM:
        return (entry["platform"], str(entry["alias"]).casefold(), entry["account_id"])
    if key == SORT_LAST_AUTH:
        return (probe.parse_ts(entry["last_auth_ok_at"]), entry["account_id"])
    # 默认：严重度升序，同档按最后成功鉴权升序（从来没成功过的排最前），再按 id 稳定
    return (entry["severity"], probe.parse_ts(entry["last_auth_ok_at"]), entry["account_id"])


def overview(sort=None, days=None, now=None) -> dict:
    """账号健康总览（只读：不发请求、不改库、不发通知）。

    sort：severity（默认，终态 > 疑似吊销 > 临时失败 > 其他，再按最后成功鉴权升序）/ last_auth /
    name / platform；别的值抛 ValueError（接口层翻成 422）。
    """
    key = str(sort if sort is not None else DEFAULT_SORT).strip().lower() or DEFAULT_SORT
    if key not in SORTS:
        raise ValueError(f"sort 只支持 {' / '.join(SORTS)}，收到的是 {sort!r}")
    win = _window(days)
    now_dt = now or config.now()
    today = now_dt.date()
    last = today.isoformat()
    first = (today - timedelta(days=win - 1)).isoformat()

    accounts = _account_rows()
    ids = sorted(accounts)
    auth = probe.assess_many([accounts[aid] for aid in ids], now=now_dt) if ids else {}
    stats = _checkin_stats(accounts, first, last)
    balances = _balances(ids)
    expiring = _expiring(win, today)

    entries = []
    for aid in ids:
        account = accounts[aid]
        info = auth.get(aid) or {}
        state = str(info.get("state") or probe.UNKNOWN)
        days_since = info.get("days_since_auth_ok")
        mine = stats.get(aid) or {"success": 0, "total": 0, "failed": 0, "no_activity": 0}
        rate = round(mine["success"] / mine["total"], 4) if mine["total"] else None
        checkin = {"window_days": win, "from": first, "to": last,
                   "success": mine["success"], "total": mine["total"],
                   "failed": mine["failed"], "no_activity": mine["no_activity"],
                   "success_rate": rate}
        balance = balances.get(aid) or {
            "points": None, "known": False, "source": "unknown",
            "source_label": SOURCE_LABELS["unknown"], "day": None,
            "note": "还没有任何余额快照"}
        exp = expiring.get(aid) or {"points": None, "state": "unknown", "count": 0, "unknown_count": 0}
        needs, reason = _attention(state, days_since, checkin, win)
        entries.append({
            "account_id": aid,
            "alias": str(account["alias"] or "") or f"#{aid}",
            "username": str(account["username"] or "") if "username" in account.keys() else "",
            "platform": str(account["platform"] or ""),
            "platform_name": registry.platform_name(str(account["platform"] or "")),
            "account_status": str(account["status"] or ""),
            "credential_state": state,
            "credential_state_label": STATE_LABELS.get(state, state),
            "credential_reason": str(info.get("reason") or ""),
            "last_auth_ok_at": info.get("last_auth_ok_at"),
            "days_since_auth_ok": days_since,
            "days_since_auth_ok_anchor": info.get("days_since_auth_ok_anchor"),
            "checkin": checkin,
            "balance": balance,
            "expiring": {"window_days": win, "points": exp.get("points"),
                         "state": str(exp.get("state") or "unknown"),
                         "count": int(exp.get("count") or 0),
                         "unknown_count": int(exp.get("unknown_count") or 0)},
            "needs_attention": needs,
            "attention_reason": reason,
            "severity": SEVERITY.get(state, SEVERITY_OTHER),
        })
    entries.sort(key=lambda entry: _sort_key(entry, key))

    by_state = {state: 0 for state in probe.STATES}
    for entry in entries:
        by_state[entry["credential_state"]] = by_state.get(entry["credential_state"], 0) + 1
    return {
        "generated_at": now_dt.isoformat(timespec="seconds"),
        "today": last,
        "window_days": win,
        "from": first,
        "to": last,
        "sort": key,
        "sorts": list(SORTS),
        "counts": {
            "total": len(entries),
            "needs_attention": sum(1 for entry in entries if entry["needs_attention"]),
            "by_state": by_state,
            "unknown_balance": sum(1 for entry in entries if not entry["balance"]["known"]),
            "unknown_checkin_rate": sum(1 for entry in entries if entry["checkin"]["success_rate"] is None),
            "unknown_expiry": sum(1 for entry in entries if entry["expiring"]["state"] == "unknown"),
        },
        "accounts": entries,
    }
