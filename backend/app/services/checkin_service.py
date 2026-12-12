"""签到编排与积分记账。

原则：每日幂等（账号 + 日期唯一）、probe → checkin → balance、失败不盲目重试、全部留痕。
"""
from __future__ import annotations

import json
import time
from datetime import date, timedelta

from .. import config, db, security
from ..adapters import registry
from ..adapters.factory import get_adapter
from ..serialize import account as account_json
from . import settings as settings

_LEDGER_SQL = ("INSERT INTO point_ledgers (account_id, ts, change, balance_after, reason, ref_id, note) "
               "VALUES (?,?,?,?,?,?,?)")


def get_account(account_id: int):
    return db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))


def last_known_points(account_id: int) -> tuple[bool, int]:
    """(是否有流水, 最近一次已知余额)。流水只记活动增减，balance_after 才是平台上报的真实余额。"""
    row = db.one("SELECT balance_after FROM point_ledgers WHERE account_id = ? ORDER BY id DESC LIMIT 1",
                 (account_id,))
    return (row is not None, int(row["balance_after"]) if row else 0)


def _calc_streak(account_id: int) -> int:
    """从本地签到记录推算连续天数（适配器没有上报时的兜底）。"""
    days = {r[0] for r in db.all(
        "SELECT DISTINCT checkin_date FROM checkin_records WHERE account_id = ? AND result = 'ok'",
        (account_id,))}
    streak, d = 0, config.today()
    while d.isoformat() in days:
        streak += 1
        d -= timedelta(days=1)
    return streak


def run_checkin(account_id: int) -> dict:
    """对单个账号执行签到。幂等：同一天已有记录直接返回 already。"""
    a = get_account(account_id)
    base = {"account_id": account_id, "platform": a["platform"] if a else "",
            "alias": a["alias"] if a else ""}
    if not a:
        return {**base, "result": "failed", "gained_points": 0, "points_before": 0,
                "points_after": 0, "message": "账号不存在"}

    todays = config.today().isoformat()
    existing = db.one("SELECT points_before, points_after FROM checkin_records "
                      "WHERE account_id = ? AND checkin_date = ?", (account_id, todays))
    if existing:
        return {**base, "result": "already", "gained_points": 0,
                "points_before": existing["points_before"], "points_after": existing["points_after"],
                "message": "今日已签到（幂等跳过）"}

    adapter = get_adapter(a["platform"], credential=security.decrypt(a["credential_ref"]),
                          dry_run=config.DRY_RUN)
    started = db.now()

    # probe：登录态检查；失效则只记账并标记账号，不触发签到
    probe = adapter.probe()
    if probe.result == "no_session":
        db.insert("checkin_records", {
            "account_id": account_id, "checkin_date": todays, "result": "no_session",
            "detail_json": json.dumps({"succeeded": [], "failed": ["登录态失效"]}, ensure_ascii=False),
            "started_at": started, "finished_at": db.now()})
        db.update("accounts", account_id, {"status": "expired"})
        return {**base, "result": "no_session", "gained_points": 0, "points_before": 0,
                "points_after": 0, "message": probe.message}

    # 签到前积分：优先平台上报值，否则用本地最近已知余额
    bal = adapter.balance()
    reported = bal.detail.get("points")
    has_ledger, local_before = last_known_points(account_id)
    points_before = int(reported) if reported is not None else local_before

    res = adapter.checkin()
    points_after = res.points_after if res.points_after else points_before
    gained = max(0, points_after - points_before) if res.result == "ok" else 0
    streak = res.streak_days or _calc_streak(account_id)
    detail = (res.detail if res.result != "failed"
              else {"succeeded": [], "failed": [res.message or "签到失败"]})

    with db.tx() as c:
        rec_id = db.insert("checkin_records", {
            "account_id": account_id, "checkin_date": todays, "result": res.result,
            "gained_points": gained, "points_before": points_before, "points_after": points_after,
            "streak_days": streak, "detail_json": json.dumps(detail, ensure_ascii=False),
            "started_at": started, "finished_at": db.now()})
        if not config.DRY_RUN:
            now = db.now()
            # 余额校准：平台余额与本地记录不一致（例如在别处消费过），先补一条 adjust 流水，
            # 让流水的 balance_after 始终等于平台真实余额
            if has_ledger and reported is not None and points_before != local_before:
                c.execute(_LEDGER_SQL, (account_id, now, points_before - local_before, points_before,
                                        "adjust", f"adjust:{account_id}:{todays}:{rec_id}", "余额校准"))
            if gained > 0:
                ref = f"signin:{account_id}:{todays}"
                if not c.execute("SELECT 1 FROM point_ledgers WHERE ref_id = ?", (ref,)).fetchone():
                    c.execute(_LEDGER_SQL, (account_id, now, gained, points_after, "signin", ref,
                                            registry.platform_name(a["platform"])))
            elif has_ledger and points_after != points_before:
                c.execute(_LEDGER_SQL, (account_id, now, points_after - points_before, points_after,
                                        "adjust", f"adjust:{account_id}:{todays}:{rec_id}", "余额校准"))

        # 登记过期积分（同一账号 / 过期日 / 积分只登记一次）
        exp_at, exp_pts = bal.detail.get("expire_at"), int(bal.detail.get("expire_points", 0) or 0)
        if exp_at and exp_pts > 0:
            try:
                date.fromisoformat(exp_at)
            except (TypeError, ValueError):
                pass
            else:
                c.execute("INSERT OR IGNORE INTO point_expiries "
                          "(account_id, points, expire_at, notified_flags, status) VALUES (?,?,?,'{}','pending')",
                          (account_id, exp_pts, exp_at))
        c.execute("UPDATE accounts SET last_checkin_at = ? WHERE id = ?", (db.now(), account_id))

    return {**base, "result": res.result, "gained_points": gained, "points_before": points_before,
            "points_after": points_after, "message": res.message}


def expire_level(days_left: int) -> str:
    """面板分级：≤ EXPIRE_RED_DAYS 红，≤ EXPIRE_ORANGE_DAYS 橙，其余绿。"""
    if days_left <= config.EXPIRE_RED_DAYS:
        return "red"
    if days_left <= config.EXPIRE_ORANGE_DAYS:
        return "orange"
    return "green"


def expiry_list() -> list[dict]:
    """未标记过期的过期积分，附带账号信息、剩余天数与分级。"""
    today = config.today()
    rows = db.all(
        "SELECT e.id, e.account_id, e.points, e.expire_at, e.notified_flags, e.status, "
        "       a.alias, a.platform "
        "FROM point_expiries e JOIN accounts a ON a.id = e.account_id "
        "WHERE e.status != 'expired' ORDER BY e.expire_at")
    out = []
    for e in rows:
        days_left = (date.fromisoformat(e["expire_at"]) - today).days
        out.append({
            "id": e["id"], "account_id": e["account_id"], "alias": e["alias"],
            "platform": e["platform"], "platform_name": registry.platform_name(e["platform"]),
            "points": e["points"], "expire_at": e["expire_at"], "days_left": days_left,
            "level": expire_level(days_left), "notified_flags": db.loads(e["notified_flags"], {}),
            "status": e["status"]})
    return out


def check_expiries(do_notify: bool = True) -> dict:
    """过期预警：扫描即将过期积分，按阈值去重后发 QQ 邮箱 + 飞书。

    通知分级：≤ 紧急阈值（默认 3 天）紧急，≤ 预警阈值（默认 7 天）预警；同一笔只提醒一次。
    阈值可在面板改。安卓端再补一条系统通知。
    """
    from .device import notify as device_notify
    from .notifier import build_expire_card, build_expire_html, send_email, send_feishu
    warn_days, critical_days = settings.expire_days()
    critical, warn = [], []
    for e in expiry_list():
        if e["points"] <= 0:
            continue
        if e["days_left"] < 0:
            db.update("point_expiries", e["id"], {"status": "expired"})
            continue
        flags = dict(e["notified_flags"] or {})
        level = None
        if e["days_left"] <= critical_days and not flags.get("critical"):
            level = "critical"
        elif (e["days_left"] <= warn_days and not flags.get("warn")
              and not (flags.get("critical") or flags.get("warn"))):
            level = "warn"
        if not level:
            continue
        flags[level] = True
        db.update("point_expiries", e["id"],
                  {"notified_flags": json.dumps(flags), "status": "notified"})
        (critical if level == "critical" else warn).append({
            "alias": e["alias"], "platform": e["platform_name"], "points": e["points"],
            "expire_at": e["expire_at"], "days_left": e["days_left"],
            "account_id": e["account_id"], "expiry_id": e["id"]})

    results = {"critical": critical, "warn": warn, "email": None, "feishu": None}
    targets = critical or warn
    if targets and do_notify:
        title = f"积分过期预警：{len(targets)} 项即将过期"
        results["email"] = send_email(title, build_expire_html(targets))
        results["feishu"] = send_feishu(build_expire_card(targets, "critical" if critical else "warn"))
        device_notify(title, "；".join(
            f"{t['alias']} {t['points']} 积分 {t['days_left']} 天后过期" for t in targets[:3])
            + (f" 等 {len(targets)} 项" if len(targets) > 3 else ""))
    return results


def run_lottery(account_id: int, lottery) -> dict:
    """抽奖：扣积分 → adapter.lottery() → 记流水与中奖记录。"""
    a = get_account(account_id)
    adapter = get_adapter(a["platform"], credential=security.decrypt(a["credential_ref"]),
                          dry_run=config.DRY_RUN)
    before = last_known_points(account_id)[1]
    cost = int(lottery["cost_points"] or 0)
    if not config.DRY_RUN and before < cost:
        return {"ok": False, "message": "积分不足", "points_before": before}
    res = adapter.lottery({"prizes": db.loads(lottery["prizes"], []), "name": lottery["name"]})
    prize = res.detail.get("prize", res.message)
    gain = res.gained_points
    after = before - cost + gain
    if not config.DRY_RUN:
        with db.tx() as c:
            now = db.now()
            c.execute(_LEDGER_SQL, (account_id, now, after - before, after, "lottery",
                                    f"lottery:{lottery['id']}:{account_id}:{time.time_ns()}",
                                    f"{lottery['name']}->{prize}"))
            c.execute("INSERT INTO lottery_records (lottery_id, account_id, ts, cost_points, won_points, prize) "
                      "VALUES (?,?,?,?,?,?)",
                      (lottery["id"], account_id, now, cost, gain, prize))
    return {"ok": True, "prize": prize, "cost_points": cost, "won_points": gain,
            "points_before": before, "points_after": after, "message": res.message}


def account_overview(account_id: int) -> dict | None:
    """账号详情：基本信息 + 今日签到 + 积分 + 天数 + 成功/失败清单。"""
    a = get_account(account_id)
    if not a:
        return None
    todays = config.today()
    recs = db.all(
        "SELECT checkin_date, result, gained_points, points_before, points_after, streak_days, detail_json "
        "FROM checkin_records WHERE account_id = ? ORDER BY checkin_date DESC", (account_id,))
    today_rec = next((r for r in recs if r["checkin_date"] == todays.isoformat()), None)
    has_ledger, points_now = last_known_points(account_id)
    if not has_ledger:
        points_now = today_rec["points_after"] if today_rec else 0

    # 连续天数以适配器上报值为准（含接入前已有的连续记录）；仅当最近一次签到在 2 天内、
    # 连续未被中断时采用，否则回落到本地记录推算
    streak = _calc_streak(account_id)
    latest = recs[0] if recs else None
    if latest and latest["streak_days"] and (todays - date.fromisoformat(latest["checkin_date"])).days <= 1:
        streak = latest["streak_days"]

    meta = registry.get_platform(a["platform"]) or {}
    return {
        **account_json(a),
        "platform_name": registry.platform_name(a["platform"]),
        "verified": bool(meta.get("verified", False)),
        "has_credential": bool(a["credential_ref"]),
        "today_result": today_rec["result"] if today_rec else None,
        "today_gained": today_rec["gained_points"] if today_rec else 0,
        "points_before": today_rec["points_before"] if today_rec else None,
        "points_after": points_now,
        "total_days": len({r["checkin_date"] for r in recs if r["result"] == "ok"}),
        "streak_days": streak,
        "success_list": [{"date": r["checkin_date"], "gained": r["gained_points"]}
                         for r in recs if r["result"] == "ok"][:30],
        "fail_list": [{"date": r["checkin_date"], "result": r["result"],
                       "reason": (db.loads(r["detail_json"], {}) or {}).get("failed", [])}
                      for r in recs if r["result"] in ("failed", "no_session")][:30],
    }
