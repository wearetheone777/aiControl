"""余额快照、余额趋势、待办清单与平台积分时效规则（融合计划 P4）。

余额快照：每个账号每天一条，当天再取到余额就更新那一条。趋势图只读这张表——
流水记的是增减，平台单方面改余额（在别处消费、活动清零）只有快照能看出来。

积分时效规则：平台不报 expire_at 时，按 registry 里登记的规则估算一个过期日，
让"该在什么时候把积分用掉"仍有提示。估算条目 source='rule'，面板和通知里都标注
是估算；平台一旦上报了真实过期日，这个账号的估算条目就清掉，以平台的为准。

待办清单：把"要人看一眼"的事收在一处（登录失效、账号受限、今天没跑成、在等补跑、
积分将过期、登录凭证将过期、没配通知渠道），总览卡片和日报都用它。
"""
from __future__ import annotations

import calendar
from datetime import date, timedelta

from .. import config, db
from ..adapters import registry

# 参与积分时效估算的流水类型：签到与做任务得来的积分；抽奖和校准不算（抽奖所得按平台规则，无法估）
_EARN_REASONS = ("signin", "checkin", "claim", "growth", "task")


def _today() -> str:
    return config.today().isoformat()


# ---------------------------------------------------------------- 余额快照
def _upsert(c, account_id: int, day: str, value: int, source: str, now: str) -> None:
    row = c.execute("SELECT id FROM balance_snapshots WHERE account_id = ? AND day = ?", (account_id, day)).fetchone()
    if row:
        c.execute("UPDATE balance_snapshots SET balance = ?, source = ?, ts = ? WHERE id = ?",
                  (value, source, now, row["id"]))
    else:
        c.execute("INSERT INTO balance_snapshots (account_id, day, balance, source, ts) VALUES (?,?,?,?,?)",
                  (account_id, day, value, source, now))


def snapshot(account_id: int, balance, source: str = "checkin", c=None) -> bool:
    """记当天余额（一天一条，重复取到就覆盖）。余额拿不到时返回 False，不记 0 冒充余额。

    c 传已有连接时在其中一条语句里写，调用方负责提交（签到 / 动作落库的事务里用）。
    """
    if balance is None or isinstance(balance, bool):
        return False
    try:
        value = int(balance)
    except (TypeError, ValueError):
        return False
    day, now = _today(), db.now()
    if c is not None:
        _upsert(c, account_id, day, value, source, now)
        return True
    with db.tx() as own:
        _upsert(own, account_id, day, value, source, now)
    return True


def latest_balance(account_id: int) -> int | None:
    """最近一次已知余额；从没取到过返回 None（区别于余额真的是 0）。"""
    row = db.one("SELECT balance FROM balance_snapshots WHERE account_id = ? ORDER BY day DESC, id DESC LIMIT 1",
                 (account_id,))
    return int(row["balance"]) if row else None


def _window(days: int) -> list[str]:
    today = config.today()
    return [(today - timedelta(days=back)).isoformat() for back in range(days - 1, -1, -1)]


def _daily_sums(account_id: int | None) -> dict[str, dict]:
    """按天汇总流水的进 / 出（出的取正数）。"""
    rows = db.all(
        "SELECT substr(ts, 1, 10) AS day, "
        "       SUM(CASE WHEN change > 0 THEN change ELSE 0 END) AS gained, "
        "       SUM(CASE WHEN change < 0 THEN -change ELSE 0 END) AS spent "
        "FROM point_ledgers WHERE (? IS NULL OR account_id = ?) GROUP BY day", (account_id, account_id))
    return {r["day"]: {"gained": int(r["gained"] or 0), "spent": int(r["spent"] or 0)} for r in rows}


def trend(account_id: int | None = None, days: int = 30) -> dict:
    """余额趋势：每天一个点。余额取当天最后一次快照，当天没有就沿用之前最近的（不臆造变化）。

    合计口径（不传 account_id）：各账号分别沿用最近已知余额再相加，没快照的账号按 0 计。
    """
    days = max(2, min(int(days) if days is not None else 30, 365))
    window = _window(days)
    sums = _daily_sums(account_id)
    if account_id:
        accounts = [account_id]
    else:
        # 回收站（软删除）账号不计入合计趋势
        accounts = [r["id"] for r in db.all("SELECT id FROM accounts WHERE status != 'deleted' ORDER BY id")]
    # 窗口之前也读一段：窗口内前几天可能还没有快照，要能沿用更早的余额
    floor = (date.fromisoformat(window[0]) - timedelta(days=120)).isoformat()
    rows = db.all("SELECT account_id, day, balance FROM balance_snapshots WHERE day >= ? "
                  "AND (? IS NULL OR account_id = ?) ORDER BY account_id, day, id",
                  (floor, account_id, account_id))
    by_account: dict[int, dict[str, int]] = {}
    for r in rows:
        by_account.setdefault(int(r["account_id"]), {})[r["day"]] = int(r["balance"])

    points, observed = [], 0
    for day in window:
        balance, hit = 0, False
        for acc in accounts:
            known = by_account.get(acc, {})
            value = _last_known(known, day)
            if value is None:
                continue
            balance += value
            if day in known:
                hit = True
        sums_day = sums.get(day, {})
        points.append({"date": day, "balance": balance, "gained": int(sums_day.get("gained", 0)),
                       "spent": int(sums_day.get("spent", 0)), "observed": hit})
        observed += 1 if hit else 0

    first = next((p["balance"] for p in points if p["observed"]), None)
    last = next((p["balance"] for p in reversed(points) if p["observed"]), None)
    return {
        "account_id": account_id, "days": days, "points": points,
        "coverage": {"days": days, "observed": observed},
        "current": last, "change": None if last is None or first is None else last - first,
        "empty": observed == 0,
    }


def _last_known(known: dict[str, int], day: str) -> int | None:
    """该日及之前最近一次快照的余额；整段都没有返回 None。"""
    value = None
    for key in sorted(known):
        if key > day:
            break
        value = known[key]
    return value


# ---------------------------------------------------------------- 积分时效规则
def by_platform(days: int = 30) -> dict:
    """分平台汇总（F30）：每个平台的账号数、已知余额合计、近 N 天的积分进出、N 天内将过期的积分。

    口径与趋势一致：不带回收站里的账号；演示账号（mock 凭据）没有真实积分，也不算。
    余额取每个账号最近一天的快照，没有快照的账号单独计数，不按 0 冒充成「余额是零」。
    """
    from . import checkin_service as cs      # 过期清单在那边（见 _expiry_items 的说明）
    from . import maintenance
    days = max(1, min(int(days) if days is not None else days, 365))
    since = (config.today() - timedelta(days=days - 1)).isoformat()
    accounts = [r for r in db.all("SELECT id, platform, status, credential_ref FROM accounts "
                                  "WHERE status != 'deleted' ORDER BY id")
                if not maintenance.is_demo_account(r)]
    by_id = {int(a["id"]): a for a in accounts}
    rows: dict[str, dict] = {}
    for a in accounts:
        row = rows.setdefault(a["platform"], {
            "key": a["platform"], "name": registry.platform_name(a["platform"]), "accounts": 0, "active": 0,
            "balance": 0, "unknown": 0, "gained": 0, "spent": 0, "expiring": 0, "expiring_7d": 0, "next_expire": None})
        row["accounts"] += 1
        row["active"] += 1 if a["status"] == "active" else 0
    # 每个账号取最近一天的快照：一次取全，按 (account_id, day) 排序后留每个账号的最后一条。
    # 不能写成 balance_snapshots 自连接——多用户模式下普通用户的请求会被 owner 作用域改写，
    # 而改写不允许同一张受管辖的表出现两次（曾让 /api/credits/by-platform 对普通用户直接 500）。
    latest = {}
    for r in db.all("SELECT account_id, day, balance FROM balance_snapshots ORDER BY account_id, day"):
        latest[int(r["account_id"])] = int(r["balance"])
    for acc_id, a in by_id.items():
        if acc_id in latest:
            rows[a["platform"]]["balance"] += latest[acc_id]
        else:
            rows[a["platform"]]["unknown"] += 1
    for r in db.all(
            "SELECT account_id, COALESCE(SUM(CASE WHEN change > 0 THEN change ELSE 0 END), 0) AS gained, "
            "COALESCE(SUM(CASE WHEN change < 0 THEN -change ELSE 0 END), 0) AS spent "
            "FROM point_ledgers WHERE substr(ts, 1, 10) >= ? GROUP BY account_id", (since,)):
        a = by_id.get(int(r["account_id"]))
        if a is not None:
            rows[a["platform"]]["gained"] += int(r["gained"] or 0)
            rows[a["platform"]]["spent"] += int(r["spent"] or 0)
    for e in cs.expiry_list():
        a = by_id.get(int(e["account_id"]))
        if a is None or e["days_left"] > days:
            continue
        row = rows[a["platform"]]        # 已经过期但还没标记的（days_left < 0）也算进 N 天内
        row["expiring"] += int(e["points"])
        row["expiring_7d"] += int(e["points"]) if e["days_left"] <= 7 else 0
        if row["next_expire"] is None or e["expire_at"] < row["next_expire"]:
            row["next_expire"] = e["expire_at"]
    listing = sorted(rows.values(), key=lambda r: (-r["balance"], r["name"]))
    total = {key: sum(row[key] for row in listing)
             for key in ("accounts", "active", "balance", "unknown", "gained", "spent", "expiring", "expiring_7d")}
    return {"days": days, "platforms": listing, "total": total}


def rule_for(platform: str) -> dict | None:
    meta = registry.get_platform(platform) or {}
    rule = meta.get("validity")
    return rule if isinstance(rule, dict) else None


def _expire_day(gained: date, rule: dict) -> date | None:
    """一笔积分按规则会在哪天过期。"""
    kind = rule.get("kind")
    if kind == "daily":                                   # 当日窗口：当天不用完就清零
        return gained
    if kind == "rolling":                                 # 滚动 N 天
        return gained + timedelta(days=int(rule.get("days", 30)))
    if kind == "month_end":                               # 月底清零
        return date(gained.year, gained.month, calendar.monthrange(gained.year, gained.month)[1])
    return None


def apply_expiry_rules(account_id: int | None = None) -> dict:
    """给不报过期日的平台按规则补估算的过期条目；平台上报过就清掉估算条目。

    每个（账号, 过期日）一条，积分是那天所有规则内进账之和，重算时原地更新，不会叠加。
    account_id 只算一个账号（签到、刷新余额后顺带跑）；不传是全量扫（过期检查、日报前）。
    """
    today = config.today()
    sql = "SELECT id, platform, alias FROM accounts WHERE status != 'deleted'" + \
          (" AND id = ?" if account_id else "") + " ORDER BY id"
    estimated, removed = [], []
    for a in db.all(sql, (account_id,) if account_id else ()):
        rule = rule_for(a["platform"])
        reported = db.scalar("SELECT COUNT(*) FROM point_expiries WHERE account_id = ? AND source = 'reported'",
                             (a["id"],)) or 0
        if not rule or reported:
            # 没有规则，或平台自己报了过期日：估算条目一律不留，避免和真实数据混着算
            for row in db.all("SELECT id, expire_at, points FROM point_expiries WHERE account_id = ? AND source = 'rule'",
                              (a["id"],)):
                db.execute("DELETE FROM point_expiries WHERE id = ?", (row["id"],))
                removed.append({"account_id": a["id"], "expire_at": row["expire_at"], "points": row["points"]})
            continue
        groups: dict[str, int] = {}
        for r in db.all("SELECT ts, change FROM point_ledgers WHERE account_id = ? AND change > 0 AND reason IN "
                        "(" + ",".join("?" * len(_EARN_REASONS)) + ")", (a["id"], *_EARN_REASONS)):
            day = (r["ts"] or "")[:10]
            try:
                gained = date.fromisoformat(day)
            except ValueError:
                continue
            exp = _expire_day(gained, rule)
            if exp:
                groups[exp.isoformat()] = groups.get(exp.isoformat(), 0) + int(r["change"])
        for exp_day, points in sorted(groups.items()):
            ref = f"rule:{a['id']}:{exp_day}"
            row = db.one("SELECT * FROM point_expiries WHERE ref_id = ?", (ref,))
            if row:
                if row["points"] != points:
                    db.update("point_expiries", row["id"], {"points": points})
            else:
                db.insert("point_expiries", {"account_id": a["id"], "points": points, "expire_at": exp_day,
                                             "notified_flags": "{}", "status": "pending",
                                             "source": "rule", "ref_id": ref})
            if exp_day >= today.isoformat():
                estimated.append({"account_id": a["id"], "alias": a["alias"], "expire_at": exp_day, "points": points,
                                  "kind": rule.get("kind"), "note": rule.get("note", "")})
    return {"estimated": estimated, "removed": removed,
            "platforms": {key: meta["validity"] for key, meta in registry.all_platforms().items()
                          if isinstance(meta.get("validity"), dict)}}


# ---------------------------------------------------------------- 待办清单
def _task_actions(task) -> set:
    """任务勾了的动作名。库里的标准形状是 [{"platform": ..., "action": ...}]，字符串也照收。"""
    out = set()
    for item in db.loads(task["adapter_actions"], []) or []:
        action = item.get("action") if isinstance(item, dict) else item
        if action:
            out.add(str(action))
    return out


def todos() -> dict:
    """需要人看一眼的事，按严重程度排。count 只数要处理的（critical / warn），提示类不计。"""
    from . import credential_service as creds
    from . import notifier, settings as st
    today = _today()
    now = db.now()
    items = []

    def add(key, level, title, detail, count, page="dashboard", action=""):
        items.append({"key": key, "level": level, "title": title, "detail": detail, "count": count,
                      "page": page, "action": action})

    dead = db.all("SELECT id, alias, platform, status FROM accounts WHERE status = 'expired' ORDER BY id")
    if dead:
        add("no_session", "critical", f"{len(dead)} 个账号登录失效",
            "、".join(a["alias"] for a in dead[:3]) + ("等" if len(dead) > 3 else "") + "：重新登录后才会继续签到",
            len(dead), "accounts")
    limited = db.all("SELECT id, alias, platform FROM accounts WHERE status = 'restricted' ORDER BY id")
    if limited:
        add("restricted", "critical", f"{len(limited)} 个账号被平台限制",
            "、".join(a["alias"] for a in limited[:3]) + ("等" if len(limited) > 3 else "") + "：任务已跳过它们，请先到平台上确认",
            len(limited), "accounts")

    # 今天已经跑过（或到点该跑）的签到任务里，没有结论的账号
    checkin_tasks = [t for t in db.all("SELECT * FROM tasks WHERE enabled = 1 ORDER BY id")
                     if {"checkin", "reconcile"} & _task_actions(t)]
    active_accounts = db.scalar("SELECT COUNT(*) FROM accounts WHERE status = 'active'") or 0
    if active_accounts and not checkin_tasks:
        add("no_checkin_task", "warn", "没有启用的签到任务",
            f"{active_accounts} 个启用账号不会被自动签到；到「任务」页新建或启用一个签到任务",
            active_accounts, "tasks")
    ran = any((t["last_run"] or "")[:10] == today for t in checkin_tasks)
    due = any((t["next_run"] or "") <= now for t in checkin_tasks if t["next_run"])
    if checkin_tasks and (ran or due):
        rows = db.all(
            "SELECT a.id, a.alias FROM accounts a LEFT JOIN checkin_records r "
            "  ON r.account_id = a.id AND r.checkin_date = ? "
            "WHERE a.status = 'active' AND r.account_id IS NULL ORDER BY a.id", (today,))
        if rows:
            add("not_run", "warn", f"{len(rows)} 个账号今天还没有签到结论",
                "、".join(r["alias"] for r in rows[:3]) + ("等" if len(rows) > 3 else "") + "：可以手动跑一次签到",
                len(rows), "dashboard", "checkin")

    bad = db.all(
        "SELECT r.result, COUNT(*) AS n FROM checkin_records r WHERE r.checkin_date = ? "
        "AND r.result NOT IN ('ok', 'already', 'no_entry', 'cooldown') GROUP BY r.result", (today,))
    failed = sum(int(r["n"]) for r in bad)
    if failed:
        kinds = "、".join(f"{r['result']} {r['n']}" for r in bad)
        add("checkin_failed", "warn", f"{failed} 个账号今天没签成",
            f"结果分布：{kinds}；已停自动补跑的会另外告警", failed, "dashboard", "checkin")

    waiting = db.all("SELECT id, name, retry_at FROM tasks WHERE enabled = 1 AND retry_at IS NOT NULL ORDER BY retry_at")
    if waiting:
        add("retry_pending", "info", f"{len(waiting)} 个任务在等补跑",
            f"最近一次 {db.iso(waiting[0]['retry_at'])}；{waiting[0]['name']}", len(waiting), "tasks")

    warn_days, _ = st.expire_days()
    expiring = [e for e in _expiry_items() if e["days_left"] <= warn_days and e["points"] > 0]
    if expiring:
        add("expire", "warn", f"{len(expiring)} 笔积分 {warn_days} 天内过期",
            f"合计 {sum(e['points'] for e in expiring)} 分，最早 {expiring[0]['expire_at']}",
            len(expiring), "credits")

    limit = st.cred_warn_days()
    risky = []
    for a in db.all("SELECT * FROM accounts WHERE status = 'active' ORDER BY id"):
        risk = creds.expiry_risk_detail(a)
        days = risk["days_left"] if risk else None
        if days is None or days > limit:
            continue
        risky.append({"account_id": a["id"], "alias": a["alias"], "days_left": days, "kind": risk["kind"]})
    if risky:
        refresh = sum(1 for r in risky if r["kind"] == "refresh")
        add("cred_expiring", "warn", f"{len(risky)} 个账号的登录凭证快过期",
            "、".join(f"{r['alias']}（{r['days_left']} 天）" for r in risky[:3])
            + ("等" if len(risky) > 3 else "")
            + ("：续期令牌也要到期，之后自动续期会失败" if refresh == len(risky)
               else "：这类凭据不能自动续期，过期后要重新登录" if not refresh
               else "：有的不能自动续期，有的续期令牌也要到期"),
            len(risky), "accounts")

    proxy_risky = []
    for row in db.all("SELECT id, label, expires_at FROM proxies WHERE enabled = 1 AND expires_at IS NOT NULL ORDER BY id"):
        try:
            left = (date.fromisoformat(str(row["expires_at"])) - date.fromisoformat(str(today))).days
        except ValueError:
            continue
        if left <= 7:
            proxy_risky.append({"label": row["label"], "days_left": left})
    if proxy_risky:
        add("proxy_expiring", "warn", f"{len(proxy_risky)} 个出站代理 7 天内到期或已过期",
            "、".join(f"{p['label']}（{'已过期' if p['days_left'] < 0 else str(p['days_left']) + ' 天'}）"
                     for p in proxy_risky[:3]) + ("等" if len(proxy_risky) > 3 else "")
            + "：到期后绑定账号会自动回退直连", len(proxy_risky), "settings")

    if not any(channel.configured() for channel in notifier.CHANNELS):
        add("no_channel", "info", "还没配置通知渠道", "告警和日报现在只留在面板里，发不出去", 0, "settings")

    order = {"critical": 0, "warn": 1, "info": 2}
    items.sort(key=lambda x: (order.get(x["level"], 3), -x["count"]))
    return {"count": sum(1 for i in items if i["level"] != "info"),
            "issues": sum(i["count"] for i in items if i["level"] != "info"),
            "items": items}


def _expiry_items() -> list[dict]:
    """过期清单（按剩余天数排）。放在这里避免 credit_service ← checkin_service 的循环导入。"""
    from . import checkin_service as cs
    return cs.expiry_list()
