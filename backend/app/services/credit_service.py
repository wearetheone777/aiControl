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
import json
import threading
import time as time_module
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta

from .. import config, db
from ..adapters import registry

# 参与积分时效估算的流水类型：签到与做任务得来的积分；抽奖和校准不算（抽奖所得按平台规则，无法估）
_EARN_REASONS = ("signin", "checkin", "claim", "growth", "task")


def _today() -> str:
    return config.today().isoformat()


def _account_owner(account_id: int) -> int | None:
    """账号属主 owner_id（multi 模式）；single 模式不做归属隔离，返回 None（不切作用域）。

    None 专门表示「取不到归属」——账号行不存在、或 owner_id 读不出来。账号存在但 owner_id=0
    是老库里真正的全局账号，照样返回 0，不能被当前作用域覆盖。
    """
    if config.AUTH_MODE != "multi":
        return None
    row = db.one("SELECT owner_id FROM accounts WHERE id = ?", (int(account_id),))
    if row is None:
        return None
    try:
        return int(row["owner_id"] or 0)
    except (TypeError, ValueError):
        return None


@contextmanager
def _account_scope(account_id: int):
    """把子表写入切到「账号属主」作用域：管理员触发同步时也不会把别人的子表行写成管理员的。

    single 模式不切换，保持原行为；multi 下按 accounts.owner_id 绑定。取不到归属（账号行不存在）
    时沿用当前作用域——不能切成 None，否则写会从「用户本人」退回 owner_id=0。
    口径与 checkin_service.account_write_scope 一致。
    """
    if config.AUTH_MODE != "multi":
        yield
        return
    owner = _account_owner(account_id)
    if owner is None:
        with db.owner_scope(db.current_owner(), write_owner=db.current_write_owner()):
            yield
        return
    with db.owner_scope(owner, write_owner=owner):
        yield


# ---------------------------------------------------------------- 余额快照
def _upsert(c, account_id: int, day: str, value: int, source: str, now: str) -> None:
    row = c.execute("SELECT id FROM balance_snapshots WHERE account_id = ? AND day = ?", (account_id, day)).fetchone()
    if row:
        c.execute("UPDATE balance_snapshots SET balance = ?, source = ?, ts = ? WHERE id = ?",
                  (value, source, now, row["id"]))
    else:
        c.execute("INSERT INTO balance_snapshots (account_id, day, balance, source, ts) VALUES (?,?,?,?,?)",
                  (account_id, day, value, source, now))


SAMPLE_MINUTES = 30          # 一个采样桶的长度（与 workbuddy2api-panel 的 internal/balance 同一口径）
SAMPLE_KEEP_DAYS = 30        # 原始采样点保留天数；更早的看 balance_snapshots 的日粒度


def _sample_upsert(c, account_id: int, value: int, source: str, ts: str) -> None:
    """F128 余额采样：同一个账号同一个 30 分钟桶只留最后一个值（签到 / 领奖后余额会跳变，取最新水位）。"""
    try:
        now = config.now()
        bucket_dt = now.replace(minute=0 if now.minute < SAMPLE_MINUTES else SAMPLE_MINUTES, second=0, microsecond=0)
        bucket = bucket_dt.isoformat(timespec="seconds")
    except Exception:
        bucket = str(ts)[:16]
    row = c.execute("SELECT id FROM balance_samples WHERE account_id = ? AND bucket = ?", (account_id, bucket)).fetchone()
    if row:
        c.execute("UPDATE balance_samples SET balance = ?, source = ?, ts = ? WHERE id = ?",
                  (value, source, ts, row["id"]))
    else:
        c.execute("INSERT INTO balance_samples (account_id, ts, bucket, balance, source) VALUES (?,?,?,?,?)",
                  (account_id, ts, bucket, value, source))


def prune_samples(days: int = SAMPLE_KEEP_DAYS) -> int:
    """删掉超过保留期的原始采样点（日粒度余额在 balance_snapshots 里仍然保留）。"""
    cutoff = (config.now() - timedelta(days=max(1, int(days)))).isoformat(timespec="seconds")
    with db.tx() as c:
        cur = c.execute("DELETE FROM balance_samples WHERE ts < ?", (cutoff,))
    return max(cur.rowcount or 0, 0)


def snapshot(account_id: int, balance, source: str = "checkin", c=None) -> bool:
    """记当天余额（一天一条，重复取到就覆盖）。余额拿不到时返回 False，不记 0 冒充余额。

    同时往 balance_samples 记一笔 30 分钟桶的采样（F128，余额趋势的日内走势与采样估算读它）。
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
        with _account_scope(account_id):
            _upsert(c, account_id, day, value, source, now)
            _sample_upsert(c, account_id, value, source, now)
        return True
    with _account_scope(account_id):
        with db.tx() as own:
            _upsert(own, account_id, day, value, source, now)
            _sample_upsert(own, account_id, value, source, now)
    return True


def _safe_balance(value) -> int | None:
    """余额列转整数：被写坏的非数字 / None / bool 一律返回 None（按「未知余额」处理，不臆造 0）。

    余额快照正常由 snapshot() 以 int 写入；这里兜底老库 / 迁移 / 手工改库留下的脏值，
    避免一条坏记录让趋势 / 分平台 / 日报整页 500。
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def balance_of_snapshot(raw) -> int | None:
    """余额快照里的原始值 → int / None（与 latest_balance 同一判定；批量取数时按同一口径归一）。"""
    return _safe_balance(raw)


def latest_balance(account_id: int) -> int | None:
    """最近一次已知余额；从没取到过返回 None（区别于余额真的是 0）。"""
    row = db.one("SELECT balance FROM balance_snapshots WHERE account_id = ? ORDER BY day DESC, id DESC LIMIT 1",
                 (account_id,))
    return _safe_balance(row["balance"]) if row else None


def codearts_points_detail(account_id: int, days: int = 30, limit: int = 30) -> dict:
    """CodeArts 平台真实积分详情（只读回落）：经 balance() 读平台真实余额与当日到期明细。

    CodeArts 适配器没有 points_detail 重写，积分中心此前只显示本地流水。这里在 service 层
    组装 points / total / used / expiring / expire_at，让账号详情与积分中心显示平台真实值。
    余额拿不到时如实返回 ok=false，不拿本地流水冒充平台流水。
    """
    from . import channel_service
    try:
        days = max(1, min(int(days or 30), 365))
    except (TypeError, ValueError):
        days = 30
    try:
        limit = max(1, min(int(limit or 30), 100))
    except (TypeError, ValueError):
        limit = 30
    row = db.one("SELECT * FROM accounts WHERE id = ? AND status != 'deleted'", (account_id,))
    if row is None:
        return {"ok": False, "supported": True, "code": "no_account", "balance": None,
                "error": "账号不存在", "days": days, "limit": limit}
    adapter = channel_service.http_adapter(row)
    result = adapter.balance()
    fetched = config.now().isoformat(timespec="seconds")
    if result.result != "ok":
        return {"ok": False, "supported": True, "code": result.code or result.result,
                "balance": None, "error": result.message or "CodeArts 余额查询失败",
                "fetched_at": fetched, "days": days, "limit": limit}
    detail = result.detail or {}
    # 平台给了 0 是真 0；两处都没有就是未知（None + points_known=false），不拿 0 冒充分值（2026-12-28 全库审计 D2）。
    raw_points = result.points_after if result.points_after is not None else detail.get("points")
    points = None
    if raw_points is not None and not isinstance(raw_points, bool):
        try:
            points = int(raw_points)
        except (TypeError, ValueError):
            points = None
    balance = {"points": points, "points_known": points is not None,
               "total": int(detail.get("total") or 0),
               "used": int(detail.get("used") or 0),
               "expiring": int(detail.get("expiring") or 0),
               "expire_at": str(detail.get("expire_at") or "")}
    return {"ok": True, "supported": True, "days": days, "limit": limit, "fetched_at": fetched,
            "balance": balance, "balance_source": "codearts_stats", "message": result.message}


def _window(days: int) -> list[str]:
    today = config.today()
    return [(today - timedelta(days=back)).isoformat() for back in range(days - 1, -1, -1)]


def counted_accounts() -> list:
    """统计口径的账号行：回收站（软删除）与演示账号（mock 凭据）都不计入真实积分合计。

    积分中心、签到看板、总览的「全站合计」都从这里取账号，避免一处排除、另一处又算进去
    （2026-12-28 契约测试：by-platform 排除演示账号，趋势合计却把它算进来）。
    演示账号没有真实积分（MockAdapter 的余额是编出来的），回收站账号已不在用户的账号列表里，
    两者都不该出现在「我到底有多少积分 / 今天进出了多少」这类合计里。
    """
    from . import maintenance
    rows = db.all("SELECT id, platform, status, credential_ref FROM accounts "
                  "WHERE status != 'deleted' ORDER BY id")
    return [r for r in rows if not maintenance.is_demo_account(r)]


def counted_account_ids() -> list[int]:
    """counted_accounts() 的 id 版（趋势 / 按小时 / 分平台汇总共用同一份口径）。"""
    return [int(r["id"]) for r in counted_accounts()]


def ledger_points_for_day(day: str) -> int:
    """某天全站流水的净增（统计口径：回收站与演示账号不计）。

    签到看板的 summary.ledger_points 与总览的 today.ledger_points 都从这里取，
    与分平台汇总 / 余额趋势的「近 N 天进出」保持同一口径。
    """
    allowed = set(counted_account_ids())
    if not allowed:
        return 0
    rows = db.all("SELECT account_id, SUM(change) AS total FROM point_ledgers "
                  "WHERE substr(ts, 1, 10) = ? GROUP BY account_id", (day,))
    return int(sum(int(r["total"] or 0) for r in rows if int(r["account_id"]) in allowed))


def _daily_sums(account_id: int | None, account_ids: list[int] | None = None) -> dict[str, dict]:
    """按天汇总流水的进 / 出（出的取正数）。

    account_id 给单个账号；不传时按统计口径汇总——account_ids 是允许计入的账号集合
    （全站合计走 counted_account_ids()，回收站与演示账号的流水不计）。
    """
    where = ""
    if account_id is not None:
        where = " WHERE account_id = ?"
    rows = db.all(
        "SELECT account_id, substr(ts, 1, 10) AS day, "
        "       SUM(CASE WHEN change > 0 THEN change ELSE 0 END) AS gained, "
        "       SUM(CASE WHEN change < 0 THEN -change ELSE 0 END) AS spent "
        "FROM point_ledgers" + where + " GROUP BY account_id, day",
        (int(account_id),) if account_id is not None else ())
    allowed = None if account_ids is None else {int(i) for i in account_ids}
    out: dict[str, dict] = {}
    for r in rows:
        if allowed is not None and int(r["account_id"]) not in allowed:
            continue
        day = out.setdefault(r["day"], {"gained": 0, "spent": 0})
        day["gained"] += int(r["gained"] or 0)
        day["spent"] += int(r["spent"] or 0)
    return out


def trend(account_id: int | None = None, days: int = 30) -> dict:
    """余额趋势：每天一个点。余额取当天最后一次快照，当天没有就沿用之前最近的（不臆造变化）。

    合计口径（不传 account_id）：各账号分别沿用最近已知余额再相加，没快照的账号按 0 计；
    回收站（软删除）与演示账号（mock 凭据）不计入合计——与分平台汇总、签到看板同一条规则。
    传了 account_id 就是明确要看这一个账号，不再按统计口径过滤。
    """
    days = max(2, min(int(days) if days is not None else 30, 365))
    window = _window(days)
    if account_id:
        accounts = [account_id]
        sums = _daily_sums(account_id)
    else:
        accounts = counted_account_ids()
        sums = _daily_sums(None, accounts)
    # 窗口之前也读一段：窗口内前几天可能还没有快照，要能沿用更早的余额
    floor = (date.fromisoformat(window[0]) - timedelta(days=120)).isoformat()
    rows = db.all("SELECT account_id, day, balance FROM balance_snapshots WHERE day >= ? "
                  "AND (? IS NULL OR account_id = ?) ORDER BY account_id, day, id",
                  (floor, account_id, account_id))
    by_account: dict[int, dict[str, int]] = {}
    for r in rows:
        value = _safe_balance(r["balance"])
        if value is None:
            continue
        by_account.setdefault(int(r["account_id"]), {})[r["day"]] = value

    points, observed = [], 0
    for day in window:
        balance, hit, known_any = 0, False, False
        for acc in accounts:
            known = by_account.get(acc, {})
            value = _last_known(known, day)
            if value is None:
                continue
            balance += value
            known_any = True
            if day in known:
                hit = True
        sums_day = sums.get(day, {})
        # known：这天有没有「可沿用的余额」。false 表示一个快照都没有（余额其实是未知的，
        # balance 里的 0 只是占位）——面板按 known 断开折线，不再画成 0（2026-12-28 趋势批）。
        points.append({"date": day, "balance": balance, "gained": int(sums_day.get("gained", 0)),
                       "spent": int(sums_day.get("spent", 0)), "observed": hit, "known": known_any})
        observed += 1 if hit else 0

    first = next((p["balance"] for p in points if p["observed"]), None)
    last = next((p["balance"] for p in reversed(points) if p["observed"]), None)
    return {
        "account_id": account_id, "days": days, "points": points,
        "coverage": {"days": days, "observed": observed},
        "current": last, "change": None if last is None or first is None else last - first,
        "empty": observed == 0,
        # F128 按账号明细（当前 / 最低 / 最高 / 净变化 / 今日·本月进出 / 采样点数），
        # 口径参考 workbuddy2api-panel 的余额趋势：ledger 是记账进出的下界；采样估算按相邻采样差值累加
        "accounts": account_stats(accounts, window, by_account),
    }


def hourly(day: str | None = None, account_id: int | None = None) -> dict:
    """「一天以内」的签到积分按小时分桶（F133）：默认今天 0–23 时，每小时一个桶。

    与 trend 的按天口径（_daily_sums 按 substr(ts, 1, 10) 分组）互补：天粒度看不出一天里
    什么时候签到的，所以「一天以内」改按小时算——每个桶给获得 / 消耗 / 笔数，签到
    （reason = signin / checkin）单独再给一份签到得分与笔数；没有流水的时段补 0，
    24 个桶总是齐的（空数据也能画出坐标轴与 0）。
    account_id 为空是全站（与 _daily_sums 同口径），传了只看该账号。
    """
    base = config.today()
    if day:
        base = date.fromisoformat(str(day)[:10])
    date_str = base.isoformat()
    # ts 形如 2026-12-23T00:22:29（历史上也有用空格分隔的），小时位都是第 12–13 个字符
    rows = db.all(
        "SELECT account_id, substr(ts, 12, 2) AS hour, COUNT(*) AS n, "
        "       SUM(CASE WHEN change > 0 THEN change ELSE 0 END) AS gained, "
        "       SUM(CASE WHEN change < 0 THEN -change ELSE 0 END) AS spent, "
        "       SUM(CASE WHEN change > 0 AND reason IN ('signin', 'checkin') THEN change ELSE 0 END) AS signin_gained, "
        "       SUM(CASE WHEN reason IN ('signin', 'checkin') THEN 1 ELSE 0 END) AS signin_count "
        "FROM point_ledgers WHERE substr(ts, 1, 10) = ? AND (? IS NULL OR account_id = ?) "
        "GROUP BY account_id, hour", (date_str, account_id, account_id))
    # 全站口径：回收站与演示账号的流水不计（与 _daily_sums / 分平台汇总同一规则）
    allowed = None if account_id else set(counted_account_ids())
    by_hour: dict[str, dict] = {}
    for r in rows:
        if allowed is not None and int(r["account_id"]) not in allowed:
            continue
        bucket = by_hour.setdefault(str(r["hour"]), {"n": 0, "gained": 0, "spent": 0,
                                                     "signin_gained": 0, "signin_count": 0})
        for key in ("n", "gained", "spent", "signin_gained", "signin_count"):
            bucket[key] += int(r[key] or 0)
    hours = []
    for h in range(24):
        r = by_hour.get(f"{h:02d}")
        hours.append({
            "hour": h, "label": f"{h:02d}:00",
            "gained": int((r["gained"] if r else 0) or 0),
            "spent": int((r["spent"] if r else 0) or 0),
            "count": int((r["n"] if r else 0) or 0),
            "signin_gained": int((r["signin_gained"] if r else 0) or 0),
            "signin_count": int((r["signin_count"] if r else 0) or 0),
        })
    total = {key: sum(b[key] for b in hours)
             for key in ("gained", "spent", "count", "signin_gained", "signin_count")}
    total["active_hours"] = sum(1 for b in hours if b["count"])
    peak = max(hours, key=lambda b: (b["signin_gained"], b["gained"]))
    return {"date": date_str, "account_id": account_id, "granularity": "hour", "hours": hours,
            "total": total, "peak_hour": peak["hour"] if peak["signin_gained"] else None,
            "empty": total["count"] == 0}


def account_stats(accounts: list[int], window: list[str], by_account: dict[int, dict[str, int]]) -> list[dict]:
    """余额趋势的按账号明细（只读）：窗口内每账号一个条目。"""
    if not accounts:
        return []
    marks = ",".join("?" * len(accounts))
    meta = {int(r["id"]): r for r in db.all(
        f"SELECT id, alias, platform FROM accounts WHERE id IN ({marks})", tuple(accounts))}
    today = window[-1]
    month = today[:7]
    month_start = month + "-01"
    ledger_today = {int(r["account_id"]): r for r in db.all(
        f"SELECT account_id, COALESCE(SUM(CASE WHEN change > 0 THEN change ELSE 0 END), 0) AS gained, "
        f"COALESCE(SUM(CASE WHEN change < 0 THEN -change ELSE 0 END), 0) AS spent "
        f"FROM point_ledgers WHERE account_id IN ({marks}) AND substr(ts, 1, 10) = ? GROUP BY account_id",
        (*accounts, today))}
    ledger_month = {int(r["account_id"]): r for r in db.all(
        f"SELECT account_id, COALESCE(SUM(CASE WHEN change > 0 THEN change ELSE 0 END), 0) AS gained, "
        f"COALESCE(SUM(CASE WHEN change < 0 THEN -change ELSE 0 END), 0) AS spent "
        f"FROM point_ledgers WHERE account_id IN ({marks}) AND substr(ts, 1, 10) >= ? GROUP BY account_id",
        (*accounts, month_start))}
    samples: dict[int, list[tuple[str, int]]] = {}
    for r in db.all(
            f"SELECT account_id, bucket, balance FROM balance_samples WHERE account_id IN ({marks}) "
            f"AND bucket >= ? ORDER BY account_id, bucket", (*accounts, window[0] + "T00:00:00")):
        value = _safe_balance(r["balance"])
        if value is not None:
            samples.setdefault(int(r["account_id"]), []).append((str(r["bucket"]), value))

    out = []
    for acc in accounts:
        known = by_account.get(int(acc), {})
        values = [known[day] for day in window if day in known]
        current = _last_known(known, today)
        first = values[0] if values else None
        last = values[-1] if values else None
        row = meta.get(int(acc))
        lt, lm = ledger_today.get(int(acc)), ledger_month.get(int(acc))
        points = samples.get(int(acc), [])
        est_today = _sample_delta(points, today)
        est_month = _sample_delta(points, month, prefix=True)
        out.append({
            "account_id": int(acc), "alias": (row["alias"] if row else "") or f"#{acc}",
            "platform": (row["platform"] if row else ""), "current": current,
            "min": min(values) if values else None, "max": max(values) if values else None,
            "net_change": None if first is None or last is None else last - first,
            "observed": len(values), "samples": len(points),
            "today_gained": int(lt["gained"] or 0) if lt else 0, "today_spent": int(lt["spent"] or 0) if lt else 0,
            "month_gained": int(lm["gained"] or 0) if lm else 0, "month_spent": int(lm["spent"] or 0) if lm else 0,
            "est_today_gained": est_today[0], "est_today_spent": est_today[1],
            "est_month_gained": est_month[0], "est_month_spent": est_month[1],
        })
    return out


def _sample_delta(points: list[tuple[str, int]], day: str, prefix: bool = False) -> tuple[int, int]:
    """按相邻采样差值估算「到账 / 消耗」（下界估计）：只有余额上升才算到账、下降才算消耗。

    采样稀疏时同一窗口内的消耗与到账会被合并成净差，面板会标注是估算值。
    """
    picked = [(ts, bal) for ts, bal in points if ts[:7] == day[:7]] if prefix else [(ts, bal) for ts, bal in points if ts[:10] == day]
    gained = spent = 0
    for (_, prev), (_, cur) in zip(picked, picked[1:]):
        if cur > prev:
            gained += cur - prev
        elif cur < prev:
            spent += prev - cur
    return gained, spent


def balance_history(days: int = 1, account_id: int | None = None) -> dict:
    """F128 余额采样序列（30 分钟一个桶，最多取近 30 天）：给「余额趋势」画日内走势。

    account_id 为空时把每个账号最近一次采样相加（合计口径，与 trend 的合计一致）。
    """
    days = max(1, min(int(days or 1), 30))
    start = (config.today() - timedelta(days=days - 1)).isoformat()
    rows = db.all("SELECT account_id, bucket, balance, source FROM balance_samples WHERE bucket >= ? "
                  "AND (? IS NULL OR account_id = ?) ORDER BY bucket, account_id",
                  (start + "T00:00:00", account_id, account_id))
    # 合计口径与 trend 一致：回收站与演示账号的采样不计（明确指定 account_id 时不过滤）
    allowed = None if account_id else set(counted_account_ids())
    if allowed is not None:
        rows = [r for r in rows if int(r["account_id"]) in allowed]
    ids = sorted({int(r["account_id"]) for r in rows})
    meta = {int(r["id"]): r for r in db.all(
        "SELECT id, alias, platform FROM accounts WHERE id IN (" + ",".join("?" * len(ids)) + ")", tuple(ids))} if ids else {}
    per: dict[int, list[tuple[str, int]]] = {}
    for r in rows:
        value = _safe_balance(r["balance"])
        if value is not None:
            per.setdefault(int(r["account_id"]), []).append((str(r["bucket"]), value))
    series = [{"account_id": acc, "alias": (meta.get(acc)["alias"] if meta.get(acc) else "") or f"#{acc}",
               "platform": (meta.get(acc)["platform"] if meta.get(acc) else ""),
               "points": [{"bucket": b, "balance": v} for b, v in pts]} for acc, pts in per.items()]
    buckets = sorted({b for pts in per.values() for b, _ in pts})
    total = []
    last: dict[int, int] = {}
    for bucket in buckets:
        for acc, pts in per.items():
            for b, v in pts:
                if b == bucket:
                    last[acc] = v
        total.append({"bucket": bucket, "balance": sum(last.values()), "accounts": len(last)})
    return {"days": days, "account_id": account_id, "series": series, "total": total,
            "sampled": len(rows), "empty": not rows}


def _last_known(known: dict[str, int], day: str) -> int | None:
    """该日及之前最近一次快照的余额；整段都没有返回 None。"""
    value = None
    for key in sorted(known):
        if key > day:
            break
        value = known[key]
    return value


def _late_settlement_probe(account_id: int, day: str, diff: float | None) -> dict | None:
    """差额超阈时先确认它是不是「迟到但最终到账」——是就别报成账目错。

    2026-12-26 #41 的口径缺陷：平台把发放反映过来比签到回读窗口慢，当天记录落成「已签 +0」，
    平台余额却在当天涨了 300。旧判定只看 local_net vs platform_delta，直接报 diff_over_threshold，
    把「迟到到账、等回扫」误报成「账目不平」。这里用本地已有证据判断：
      · 当天记录是零收益，但 points_after - points_before > 0，且余额采样能同时看到基线与到账量
        → backfill_late_credit(apply=False) 会给出 planned，说明是可补记的迟到奖励；
      · 证据不足但形态清楚（零收益记录 + 平台余额上涨 + 本地没流水）→ 仍然按「迟到未回扫」，
        不按「账目错」；重算时才决定能不能补记。
    只读：judge-only（apply=False），不写任何表。
    """
    from . import checkin_service as cs
    rec = db.one("SELECT * FROM checkin_records WHERE account_id = ? AND checkin_date = ?",
                 (int(account_id), str(day)))
    if rec is None:
        return None                                   # 没有当天记录 = 真的缺流水，照报
    gained = int(rec["gained_points"] or 0)
    if gained > 0:
        return None                                   # 已记收益还对不上，不能用迟到解释
    delta = int(rec["points_after"] or 0) - int(rec["points_before"] or 0)
    if delta > 0:
        try:
            plan = cs.backfill_late_credit(int(account_id), str(day), points=delta,
                                           baseline=int(rec["points_before"] or 0), apply=False)
        except Exception:                     # noqa: BLE001 - 旁证失败不能让整张自检挂掉
            plan = {"status": "probe_failed"}
        status = str(plan.get("status") or "")
        if status == "planned":
            return {"kind": "late_reward_pending", "points": delta,
                    "baseline": int(rec["points_before"] or 0), "record_id": int(rec["id"]),
                    "evidence": "balance_samples 同时出现基线与到账量，可回扫补记"}
        if status == "already_backfilled":
            return {"kind": "late_credit_backfilled", "points": delta, "record_id": int(rec["id"]),
                    "evidence": "该记录已回扫过（late_credit_backfill）"}
    if str(rec["result"] or "") in ("failed", "already", "cooldown") and diff is not None and diff < 0:
        return {"kind": "late_reward_pending", "points": abs(int(round(diff))),
                "baseline": int(rec["points_before"] or 0), "record_id": int(rec["id"]),
                "evidence": "零收益记录（已签/失败）+ 平台余额上涨，本地无对应流水：迟到到账特征"}
    return None


# ---------------------------------------------------------------- 每日账目自检（只读）
def _daily_audit_threshold() -> float:
    """自检阈值（积分）：读 settings 表 daily_audit_threshold（全局 / 当前 owner 任意一份），缺省 1 分。

    默认 1 的依据：2026-12-26 实测整数口径账号当天差额在 0~1 之间（取整 / 平台小数余额舍入），
    >1 的差额都是真实口径问题（失败任务未记流水、adjust 重复、余额没回写）。0 = 任何差额都报。
    """
    rows = db.all("SELECT value FROM settings WHERE key = 'daily_audit_threshold' ORDER BY owner_id = 0 DESC, owner_id LIMIT 2")
    for row in rows:
        try:
            value = float(json.loads(row["value"]))
        except (TypeError, ValueError):
            continue
        if value >= 0:
            return value
    return 1.0


def daily_audit(day: str | None = None, account_id: int | None = None,
                threshold: float | None = None) -> dict:
    """每日账目自检（只读）：把「本地累计净额」和「平台余额变化」对一遍，差额超阈值明确报出来。

    - local_net：该账号当天 point_ledgers 的 change 合计（含 adjust；另单列 local_net_ex_adjust）；
    - platform_delta：当天 balance_snapshots 余额 - 之前最近一天快照余额（两边都有快照才算，否则 None）；
    - diff = local_net - platform_delta；|diff| > threshold → anomaly。
    - 例外（2026-12-28 修）：差额超阈但形态是「迟到但最终到账」（零收益签到记录 + 平台余额上涨，
      或余额采样能证明基线与到账量都在当天）→ 不算 anomaly，单列 late_pending / issue_kind，
      交给「异常清单 + 单条重算」（services/audit_items.py）去回扫补记。
    - 每行还带 issue_kind（late_reward_pending / diff_over_threshold / unknown_balance / None），
      重复入账与缺流水的细分在 audit_items 里做（那里还要看流水与幂等键）。
    - threshold 默认取设置项 daily_audit_threshold（整数，默认 1 积分；0 = 任何差额都报）。
      阈值依据：2026-12-26 实测整数口径账号（Trae / 豆包 / 百度搭子 / 小浣熊 / WorkBuddy）当天差额在 0~1 之间
      （取整 / 平台小数余额舍入），>1 的差额都是真实口径问题（失败任务未记流水、adjust 重复、余额没回写）。
    只读：不写任何表、不改快照。"""
    if day is None:
        day = _today()
    day = str(day)[:10]
    if threshold is None:
        threshold = _daily_audit_threshold()
    threshold = max(0.0, float(threshold))
    sql = "SELECT id, alias, platform FROM accounts WHERE status != 'deleted'"
    params: list = []
    if account_id is not None:
        sql += " AND id = ?"
        params.append(int(account_id))
    accounts = db.all(sql + " ORDER BY id", tuple(params))
    ledger_rows = db.all(
        "SELECT account_id, COALESCE(SUM(change), 0) AS net, "
        "       COALESCE(SUM(CASE WHEN reason = 'adjust' THEN change ELSE 0 END), 0) AS adjust, "
        "       COUNT(*) AS n "
        "FROM point_ledgers WHERE substr(ts, 1, 10) = ? AND (? IS NULL OR account_id = ?) "
        "GROUP BY account_id", (day, account_id, account_id))
    ledger = {int(r["account_id"]): r for r in ledger_rows}
    snaps = db.all(
        "SELECT account_id, day, balance, source, ts FROM balance_snapshots "
        "WHERE day <= ? AND (? IS NULL OR account_id = ?) ORDER BY account_id, day, id",
        (day, account_id, account_id))
    by_acc: dict[int, list] = {}
    for r in snaps:
        value = _safe_balance(r["balance"])
        if value is not None:
            by_acc.setdefault(int(r["account_id"]), []).append((str(r["day"]), value, str(r["source"] or "")))
    # 旧版本的 reported=0 是「没取到余额」的占位符，不是当日结束余额（2026-12-26 千问 #39/#46 取证）。
    # 当作基线会把次日真值放大成巨大负差额。这里只在「昨日该行是 reported=0」且当天有过正向采样时，
    # 回落到最后一个正向采样；真 0（当天采样全 0）没有正向值，仍保留 0。
    sample_rows = db.all(
        "SELECT account_id, substr(ts, 1, 10) AS day, balance FROM balance_samples "
        "WHERE substr(ts, 1, 10) <= ? AND (? IS NULL OR account_id = ?) ORDER BY account_id, ts, id",
        (day, account_id, account_id))
    last_positive_sample: dict[tuple[int, str], int] = {}
    for r in sample_rows:
        value = _safe_balance(r["balance"])
        if value is not None and value > 0:
            last_positive_sample[(int(r["account_id"]), str(r["day"]))] = value
    out_rows = []
    anomalies = 0
    late_pending_total = 0
    for a in accounts:
        aid = int(a["id"])
        series = by_acc.get(aid, [])
        today_hit = next((x for x in series if x[0] == day), None)
        prev_hit = None
        for d, bal, src in series:
            if d < day:
                prev_hit = (d, bal, src)
        if prev_hit is not None and prev_hit[1] == 0 and prev_hit[2] == "reported":
            fallback = last_positive_sample.get((aid, prev_hit[0]))
            if fallback is not None:
                prev_hit = (prev_hit[0], fallback, "balance_sample")
        led_row = ledger.get(aid)
        local_net = float(led_row["net"] if led_row is not None else 0 or 0)
        adjust_net = float(led_row["adjust"] if led_row is not None else 0 or 0)
        today_placeholder = False
        # 当天的 reported=0 也是老版本的「没取到余额」占位符（同一旧缺陷的对偶面，先前只修了昨日侧）：
        # 前一天有真值、当天流水又没有任何变动时，这个 0 既可能是没取到、也可能是真清零，分不清就当未知——
        # 不拿它算 platform_delta（否则 15,470 → 0 的假暴跌会被报成账目不平）。有流水变动（真消耗到 0）
        # 仍按真 0 判（2026-12-28 全库审计 D4）。
        if (today_hit is not None and today_hit[1] == 0 and today_hit[2] == "reported"
                and local_net == 0 and (prev_hit is None or prev_hit[1] > 0)):
            today_hit = None
            today_placeholder = True
        late = None
        late_pending = False
        if today_hit is None or prev_hit is None:
            platform_delta = None
            diff = None
            anomaly = False
            # 原因要写清：占位符（reported=0 分不清真假）/ 完全没有快照 / 只有今天没有昨天
            reasons = (["reported_zero_placeholder"] if today_placeholder
                       else ["no_snapshot"] if today_hit is None else ["no_prev_snapshot"])
        else:
            platform_delta = today_hit[1] - prev_hit[1]
            diff = round(local_net - platform_delta, 4)
            anomaly = abs(diff) > threshold
            reasons = []
            if anomaly:
                reasons.append("diff_over_threshold")
            if adjust_net:
                reasons.append("has_adjust")
            if anomaly and late is None:
                # 迟到但最终到账不是「账目不平」：单独归类，给重算去补记（见 _late_settlement_probe）
                late = _late_settlement_probe(aid, day, diff)
                if late is not None:
                    anomaly = False
                    reasons = [r for r in reasons if r != "diff_over_threshold"]
                    reasons.append(late["kind"])
                    late_pending = True
        if anomaly:
            anomalies += 1
        if late_pending:
            late_pending_total += 1
        out_rows.append({
            "account_id": aid, "alias": a["alias"] or f"#{aid}", "platform": a["platform"] or "",
            "today_balance": today_hit[1] if today_hit else None,
            "today_source": today_hit[2] if today_hit else "",
            "prev_day": prev_hit[0] if prev_hit else None,
            "prev_balance": prev_hit[1] if prev_hit else None,
            "prev_source": prev_hit[2] if prev_hit else "",
            "platform_delta": platform_delta,
            "local_net": round(local_net, 4),
            "local_net_ex_adjust": round(local_net - adjust_net, 4),
            "adjust_net": round(adjust_net, 4),
            "diff": diff,
            "anomaly": anomaly, "reasons": reasons,
            # 迟到但最终到账：不是异常，是「待回扫」，清单里单独一类（advice 见 audit_items.KINDS）
            "late_pending": late_pending, "late": late,
            "issue_kind": ("late_reward_pending" if late_pending else
                           "diff_over_threshold" if anomaly else
                           "unknown_balance" if diff is None else None),
        })
    return {"date": day, "threshold": threshold, "account_id": account_id,
            "summary": {"checked": len(out_rows), "anomalies": anomalies,
                        # 迟到但最终到账单列：要人点一次「回扫」，但不是账目不平
                        "late_pending": late_pending_total,
                        "with_delta": sum(1 for r in out_rows if r["diff"] is not None),
                        "ok": anomalies == 0 and late_pending_total == 0},
            "accounts": out_rows}


# ---------------------------------------------------------------- 积分时效规则
def by_platform(days: int = 30) -> dict:
    """分平台汇总（F30）：每个平台的账号数、已知余额合计、近 N 天的积分进出、N 天内将过期的积分。

    口径与趋势一致：不带回收站里的账号；演示账号（mock 凭据）没有真实积分，也不算。
    余额取每个账号最近一天的快照，没有快照的账号单独计数，不按 0 冒充成「余额是零」。
    """
    from . import checkin_service as cs      # 过期清单在那边（见 _expiry_items 的说明）
    days = max(1, min(int(days) if days is not None else days, 365))
    since = (config.today() - timedelta(days=days - 1)).isoformat()
    accounts = counted_accounts()      # 回收站与演示账号都不计（与趋势 / 看板 / 总览同一份口径）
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
        value = _safe_balance(r["balance"])
        if value is not None:
            latest[int(r["account_id"])] = value
    for acc_id, a in by_id.items():
        if acc_id in latest:
            rows[a["platform"]]["balance"] += latest[acc_id]
        else:
            rows[a["platform"]]["unknown"] += 1
    for r in db.all(
            "SELECT account_id, COALESCE(SUM(CASE WHEN change > 0 THEN change ELSE 0 END), 0) AS gained, "
            "COALESCE(SUM(CASE WHEN change < 0 THEN -change ELSE 0 END), 0) AS spent "
            "FROM point_ledgers WHERE substr(ts, 1, 10) >= ? AND substr(ts, 1, 10) <= ? "
            "GROUP BY account_id", (since, config.today().isoformat())):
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


# ---------------------------------------------------------------- 积分到期面板（F129）
def _expiry_bucket(days_left: int) -> str:
    """到期日相对今天的天数差 → 紧急度分组（互斥，给分布图 / 标签用）。"""
    if days_left < 0:
        return "overdue"
    if days_left == 0:
        return "today"
    if days_left <= 3:
        return "d3"
    if days_left <= 7:
        return "d7"
    if days_left <= 30:
        return "d30"
    return "later"


def _notify_kind(flags) -> str:
    """提醒状态里最严重的一档：critical > warn > 空串（未提醒）。"""
    if not isinstance(flags, dict):
        return ""
    if flags.get("critical"):
        return "critical"
    if flags.get("warn"):
        return "warn"
    return ""


def _expire_end(text: str) -> tuple[datetime | None, bool]:
    """到期串 → (精确结束时刻, 是否带时分秒)。

    带时分秒（WorkBuddy 逐包「平台奖励积分」，本地 +08:00 墙钟）按精确时刻；
    只有日期（多数平台）按到期日当天 23:59:59 结束估算。
    """
    text = str(text or "").strip()
    if len(text) > 10:
        try:
            return datetime.fromisoformat(text.replace(" ", "T")[:19]), True
        except ValueError:
            return None, False
    try:
        day = date.fromisoformat(text[:10])
    except ValueError:
        return None, False
    return datetime.combine(day, time(23, 59, 59)), False


def expiry_items(include_demo: bool = False) -> list[dict]:
    """到期清单（逐笔），带面板要的平台通道、账号、紧急度、剩余时间与提醒状态。

    expire_at 有两种：带时分秒的（平台逐包上报的精确到期时刻，如 WorkBuddy 平台奖励积分）
    按精确时刻算倒计时；只有日期的剩余时间按到期日当天 23:59:59 结束估算。
    label 是来源标签（如「Buddy 加油站签到 / 成长计划奖励」），没有则为空串。
    默认口径与积分中心 / 分平台汇总一致：回收站与演示账号（mock 凭据）不计。
    """
    from . import checkin_service as cs      # 过期清单在那边（见 _expiry_items 的说明）
    from . import maintenance
    now = config.now()
    rows = {int(a["id"]): a for a in db.all(
        "SELECT id, platform, alias, status, channel, group_name, tags, credential_ref "
        "FROM accounts WHERE status != 'deleted'")}
    demo = {aid for aid, a in rows.items() if maintenance.is_demo_account(a)}
    out = []
    for e in cs.expiry_list():
        aid = int(e["account_id"])
        a = rows.get(aid)
        if a is None or (aid in demo and not include_demo):
            continue
        end, precise = _expire_end(e["expire_at"])
        if end is None:
            continue
        days_left = int(e["days_left"])
        flags = e.get("notified_flags") or {}
        out.append({
            "id": e["id"], "account_id": aid, "alias": e["alias"],
            # platform 沿用 /api/credits/expiries 的口径（平台显示名），platform_key 才是平台 key
            "platform": e["platform_name"], "platform_key": e["platform"], "platform_name": e["platform_name"],
            "points": int(e["points"]), "expire_at": e["expire_at"],
            "end_at": end.isoformat(timespec="seconds"),
            "seconds_left": int((end - now).total_seconds()),
            "days_left": days_left, "level": e["level"],
            "bucket": _expiry_bucket(days_left),
            "precise": precise, "label": e.get("label") or "",
            "source": "rule" if e["estimated"] else "reported",
            "estimated": bool(e["estimated"]),
            "notified_flags": flags, "notified": bool(flags), "notify_kind": _notify_kind(flags),
            "status": e["status"], "account_status": a["status"],
            "channel": a["channel"] or "", "group_name": a["group_name"] or "",
            "tags": db.loads(a["tags"], []) or [],
        })
    return out


def _bucket_stat(items: list[dict]) -> dict:
    return {"count": len(items), "points": sum(i["points"] for i in items),
            "accounts": len({i["account_id"] for i in items})}


def expiry_board() -> dict:
    """积分到期面板（F129）：概览口径 + 逐笔清单。

    口径（平台只报到期日，没有时分秒）：
      · 今天到期 = days_left == 0；24 小时内 = 到期日当天 23:59:59 落在未来 24 小时内；
      · N 天内 = 0 <= days_left <= N（含今天）；已过期未标记 = days_left < 0（status != 'expired'）；
      · 演示账号与回收站账号不计（与积分中心 / 分平台汇总同一口径）。
    """
    now = config.now()
    items = expiry_items()
    upcoming = [x for x in items if x["days_left"] >= 0]

    def within(days: int) -> list[dict]:
        return [x for x in upcoming if x["days_left"] <= days]

    buckets = {
        "overdue": _bucket_stat([x for x in items if x["days_left"] < 0]),
        "today": _bucket_stat([x for x in upcoming if x["days_left"] == 0]),
        "within_24h": _bucket_stat([x for x in upcoming if 0 <= x["seconds_left"] <= 86400]),
        "within_3d": _bucket_stat(within(3)),
        "within_7d": _bucket_stat(within(7)),
        "within_30d": _bucket_stat(within(30)),
        "later": _bucket_stat([x for x in upcoming if x["days_left"] > 30]),
    }
    levels = [{"key": key, **_bucket_stat([x for x in items if x["bucket"] == key])}
              for key in ("overdue", "today", "d3", "d7", "d30", "later")]
    ordered = sorted(upcoming, key=lambda x: (x["end_at"], -x["points"], x["account_id"]))
    nxt = ordered[0] if ordered else None
    if nxt:
        nxt = {k: nxt[k] for k in ("id", "account_id", "alias", "platform", "platform_key",
                                   "points", "expire_at", "days_left", "end_at", "seconds_left",
                                   "precise", "label")}
    return {
        "generated_at": now.isoformat(timespec="seconds"), "today": now.date().isoformat(),
        "total": _bucket_stat(items), "buckets": buckets, "levels": levels,
        "next": nxt, "items": items,
    }


WB_PKG_REF_PREFIX = "wbpkg:"
# 自动到期同步的节流与单轮预算：手动同步（自动流程以外）不受这两条限制
EXPIRY_SYNC_INTERVAL = 600.0           # 同一个账号两次自动同步之间至少隔 10 分钟
EXPIRY_SYNC_MAX_PACKAGE_REQUESTS = 20  # 一轮自动同步最多发多少次 WorkBuddy 逐包请求
_expiry_sync_lock = threading.Lock()
_expiry_sync_last: dict[int, float] = {}
_clock = time_module.monotonic


def reset_expiry_sync_state() -> None:
    """清空自动同步节流状态（测试 / 诊断用）。"""
    with _expiry_sync_lock:
        _expiry_sync_last.clear()


def mark_expiry_synced(account_id: int, when: float | None = None) -> None:
    """记下这个账号刚同步过到期信息（非 WorkBuddy 的 balance_sync 已在读余额时登记过期日）。"""
    with _expiry_sync_lock:
        _expiry_sync_last[int(account_id)] = _clock() if when is None else float(when)


def _claim_expiry_sync_slot(account_id: int, when: float) -> bool:
    """自动同步前占一个节流位置：窗口内已同步过返回 False。"""
    with _expiry_sync_lock:
        aid = int(account_id)
        last = _expiry_sync_last.get(aid)
        if last is not None and when - last < EXPIRY_SYNC_INTERVAL:
            return False
        _expiry_sync_last[aid] = when
        return True


def record_expiry_sync_failure(account_id: int, item: dict) -> None:
    """单账号到期同步失败只记 action_records（脱敏），不向上抛、不影响签到 / 其它账号。"""
    if not account_id or item.get("ok") or item.get("skipped"):
        return
    result = str(item.get("result") or "failed")
    if result in ("unsupported", "inactive"):
        return
    from . import runlog
    code = str(item.get("code") or "")
    message = str(item.get("error") or item.get("message") or "积分到期同步失败")
    todays, now = config.today().isoformat(), db.now()
    detail = {"name": "积分到期同步", "message": runlog.redact(message), "retry_after": 0,
              "retryable": False}
    try:
        with _account_scope(account_id):
            existing = db.one("SELECT id, attempts FROM action_records WHERE account_id = ? AND checkin_date = ? "
                              "AND action = 'expiry_sync' AND target = ''", (account_id, todays))
            if existing:
                db.update("action_records", existing["id"], {
                    "result": result, "attempts": (existing["attempts"] or 1) + 1, "code": code,
                    "detail_json": json.dumps(runlog.redact_deep(detail), ensure_ascii=False),
                    "finished_at": now})
            else:
                db.insert("action_records", {
                    "account_id": int(account_id), "checkin_date": todays, "action": "expiry_sync", "target": "",
                    "result": result, "gained_points": 0, "writes": 0, "attempts": 1, "code": code,
                    "detail_json": json.dumps(runlog.redact_deep(detail), ensure_ascii=False),
                    "started_at": now, "finished_at": now})
    except Exception:                                   # noqa: BLE001 - 记失败日志本身不能再打断主流程
        pass


def _pkg_ref(pkg: dict) -> str:
    """逐包同步的幂等键：优先用包流水号 DealName，没有就用包号 + 发放时刻。"""
    deal = str(pkg.get("deal_name") or "").strip()
    if deal:
        return WB_PKG_REF_PREFIX + deal
    code = str(pkg.get("package_code") or pkg.get("name") or "pkg").strip()
    when = str(pkg.get("created_at") or pkg.get("end_time") or "").strip()
    return f"{WB_PKG_REF_PREFIX}{code}@{when}"


def sync_package_expiries(account_id: int, packages: list[dict]) -> dict:
    """把逐包积分（带精确到期时刻 + 来源标签）同步进 point_expiries（source='reported'）。

    只同步「还有剩余」且带精确 end_time（YYYY-MM-DD HH:MM:SS）的包：每个包一条
    （ref_id = wbpkg:<DealName>），同一账号下次同步原地更新剩余 / 到期 / 来源标签，
    不再出现（已用完 / 已过期）的包对应条目删掉。其它平台的 reported / rule 条目与 ref_id 前缀不受影响。
    """
    items = []
    for pkg in packages if isinstance(packages, list) else []:
        if not isinstance(pkg, dict):
            continue
        try:
            points = int(round(float(pkg.get("remain") or 0)))
        except (TypeError, ValueError):
            continue
        end_time = str(pkg.get("end_time") or "").strip()
        end, precise = _expire_end(end_time)
        if points <= 0 or pkg.get("status") == "exhausted" or not precise or end is None:
            continue
        label = str(pkg.get("source") or pkg.get("name") or "")[:120]
        items.append({"ref": _pkg_ref(pkg), "points": points, "expire_at": end_time, "label": label})
    seen, inserted, updated, removed = set(), 0, 0, 0
    with _account_scope(account_id):
        existing = {row["ref_id"]: row for row in db.all(
            "SELECT * FROM point_expiries WHERE account_id = ? AND ref_id LIKE ?",
            (account_id, WB_PKG_REF_PREFIX + "%"))}
        with db.tx() as c:
            for it in items:
                seen.add(it["ref"])
                row = existing.get(it["ref"])
                if row:
                    old_label = row["label"] if "label" in row.keys() else ""
                    if (int(row["points"]) != it["points"] or str(row["expire_at"]) != it["expire_at"]
                            or str(old_label or "") != it["label"]):
                        try:
                            c.execute("UPDATE point_expiries SET points = ?, expire_at = ?, label = ? WHERE id = ?",
                                      (it["points"], it["expire_at"], it["label"], row["id"]))
                            updated += 1
                        except Exception:               # 撞上 (account_id, expire_at, points) 唯一约束时跳过
                            pass
                else:
                    try:
                        c.execute("INSERT INTO point_expiries "
                                  "(account_id, points, expire_at, notified_flags, status, source, ref_id, label) "
                                  "VALUES (?,?,?,'{}','pending','reported',?,?)",
                                  (account_id, it["points"], it["expire_at"], it["ref"], it["label"]))
                        inserted += 1
                    except Exception:
                        pass
            for ref, row in existing.items():
                if ref not in seen:
                    c.execute("DELETE FROM point_expiries WHERE id = ?", (row["id"],))
                    removed += 1
    return {"account_id": int(account_id), "synced": len(items), "inserted": inserted,
            "updated": updated, "removed": removed}


_WB_NO_SESSION_CODES = ("401", "403", "no_session", "12153")


def _workbuddy_failure_item(item: dict, data: dict) -> None:
    """逐包接口失败归因：登录失效标 no_session 并提示重登；绝不代刷 refreshToken。"""
    code = str(data.get("code") or "")
    error = str(data.get("error") or "读取逐包积分失败")
    if code in _WB_NO_SESSION_CODES or any(m in error for m in ("401", "403", "Offline user session not found")):
        item.update(ok=False, result="no_session", code=code or "401",
                    error="WorkBuddy 登录态失效，请重新登录后更新凭据（不会自动续期 refreshToken）")
    else:
        item.update(ok=False, result="failed", code=code, error=error)


def sync_workbuddy_expiries(account_id: int | None = None) -> dict:
    """拉取 WorkBuddy 逐包积分接口，把「平台奖励积分」的精确到期时刻 + 来源标签写进 point_expiries。

    只读上游（不领取、不消耗）；单个账号失败不影响其它账号；演示账号跳过。
    只读当前访问令牌：失效直接标 no_session 提示重登，不调续期接口、不轮换 refreshToken。
    account_id 给了就只同步那个账号。
    """
    from . import channel_service, maintenance
    rows = db.all("SELECT * FROM accounts WHERE platform = 'workbuddy' AND status = 'active' ORDER BY id")
    if account_id:
        rows = [row for row in rows if int(row["id"]) == int(account_id)]
    out = []
    for row in rows:
        if maintenance.is_demo_account(row):
            continue
        item = {"account_id": int(row["id"]), "alias": row["alias"] or f"#{row['id']}",
                "platform": "workbuddy"}
        try:
            adapter = channel_service.http_adapter(row)
            fn = getattr(adapter, "package_detail", None)
            data = fn() if callable(fn) else None
        except Exception as e:                          # noqa: BLE001 - 单账号失败不影响其它账号
            item.update(ok=False, result="failed", error=f"{type(e).__name__}: {e}")
            out.append(item)
            continue
        if not isinstance(data, dict) or not data.get("ok"):
            _workbuddy_failure_item(item, data if isinstance(data, dict) else {})
            out.append(item)
            continue
        res = sync_package_expiries(int(row["id"]), data.get("packages") or [])
        try:
            remain = float(data.get("remain")) if data.get("remain") is not None else None
        except (TypeError, ValueError):
            remain = None
        item.update(ok=True, result="ok", **res, fetched_at=data.get("fetched_at") or "", balance=remain)
        out.append(item)
    return {"ok": True, "accounts": out, "synced": sum(int(x.get("synced") or 0) for x in out),
            "ok_accounts": sum(1 for x in out if x.get("ok"))}


def sync_expiries(account_ids: list[int] | None = None, *, auto: bool = False,
                  max_packages: int | None = None, only_workbuddy: bool = False,
                  record_failures: bool | None = None) -> dict:
    """把各平台当前的「即将过期积分」重新同步进 point_expiries（只读平台，不改登录态）。

    WorkBuddy 走逐包接口（精确到秒 + 来源标签）；其它平台用 balance() 带回的 expiries / expire_at；
    平台这次没给到期信息的账号保持原样，不猜。顺手刷新当天余额快照（分平台汇总与到期页同一时刻一致），
    并清掉「平台已上报」之后残留的规则估算条目，避免估算与实测混算。
    auto=True 是定时链路的自动模式：每账号 10 分钟节流、每轮最多 max_packages 次逐包请求，
    单账号失败只记 action_records；manual 端点默认 auto=False，保持手动「重新扫描」即时全量。
    """
    from concurrent.futures import ThreadPoolExecutor
    from . import channel_service, maintenance
    from . import checkin_service as cs
    rows = db.all("SELECT * FROM accounts WHERE status = 'active' ORDER BY id")
    if account_ids:
        wanted = {int(x) for x in account_ids}
        rows = [row for row in rows if int(row["id"]) in wanted]
    if only_workbuddy:
        rows = [row for row in rows if row["platform"] == "workbuddy"]
    if record_failures is None:
        record_failures = auto
    owner, write_owner = db.current_owner(), db.write_owner()

    skipped_items: list[dict] = []
    run_rows = []
    if auto:
        budget = EXPIRY_SYNC_MAX_PACKAGE_REQUESTS if max_packages is None else max(0, int(max_packages))
        now = _clock()
        for row in rows:
            if maintenance.is_demo_account(row):
                continue
            aid = int(row["id"])
            base = {"account_id": aid, "alias": row["alias"] or f"#{aid}", "platform": row["platform"]}
            if not _claim_expiry_sync_slot(aid, now):
                skipped_items.append({**base, "ok": True, "skipped": True, "reason": "throttled", "synced": 0})
                continue
            if row["platform"] == "workbuddy":
                if budget <= 0:
                    with _expiry_sync_lock:
                        _expiry_sync_last.pop(aid, None)   # 没真正请求：撤销节流占位，留给下一轮
                    skipped_items.append({**base, "ok": True, "skipped": True, "reason": "budget", "synced": 0})
                    continue
                budget -= 1
            run_rows.append(row)
    else:
        run_rows = [row for row in rows if not maintenance.is_demo_account(row)]

    def one(row):
        if config.AUTH_MODE == "multi":
            # 管理员触发时 owner 可能是 None（读全部）：子表行归属必须跟着「账号属主」走
            account_owner = int(row["owner_id"] or 0)
            scope = db.owner_scope(account_owner, write_owner=account_owner)
        else:
            scope = db.owner_scope(owner, write_owner=write_owner)
        with scope:
            aid = int(row["id"])
            item = {"account_id": aid, "alias": row["alias"] or f"#{aid}", "platform": row["platform"]}
            balance = None
            if row["platform"] == "workbuddy":
                res = sync_workbuddy_expiries(aid)
                inner = (res.get("accounts") or [{}])[0]
                for key in ("ok", "result", "synced", "inserted", "updated", "removed", "error", "code"):
                    if inner.get(key) is not None:
                        item[key] = inner.get(key)
                balance = inner.get("balance")
                if "result" not in item and item.get("ok"):
                    item["result"] = "ok"
            else:
                try:
                    adapter = channel_service.http_adapter(row)
                    result = adapter.balance()
                except Exception as e:                  # noqa: BLE001 - 单账号失败不影响其它账号
                    item.update(ok=False, result="failed", error=f"{type(e).__name__}: {e}")
                    return item
                if result.result != "ok":
                    item.update(ok=False, result=result.result, code=result.code or result.result,
                                error=result.message or "读取余额失败")
                    return item
                detail = result.detail or {}
                balance = result.points_after if result.points_after is not None else detail.get("points")
                raw = detail.get("expiries")
                count = len(raw) if isinstance(raw, list) else (1 if detail.get("expire_at") else 0)
                with db.tx() as c:
                    cs.register_expiry(c, aid, detail)
                item.update(ok=True, result="ok", synced=count)
            if balance is not None:
                snapshot(aid, balance, "reported")
            apply_expiry_rules(aid)
            return item

    with ThreadPoolExecutor(max_workers=3) as pool:
        out = [x for x in pool.map(one, run_rows) if x]
    out = sorted([*out, *skipped_items], key=lambda x: x["account_id"])
    if record_failures:
        for item in out:
            if not item.get("ok") and not item.get("skipped"):
                record_expiry_sync_failure(int(item["account_id"]), item)
    return {"ok": True, "accounts": out, "total": len(out),
            "synced": sum(int(x.get("synced") or 0) for x in out if x.get("ok") and not x.get("skipped")),
            "ok_accounts": sum(1 for x in out if x.get("ok") and not x.get("skipped")),
            "skipped": sum(1 for x in out if x.get("skipped"))}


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
            with _account_scope(a["id"]):
                for row in db.all("SELECT id, expire_at, points FROM point_expiries WHERE account_id = ? "
                                  "AND source = 'rule'", (a["id"],)):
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
            # 无作用域线程（调度 / 待办 / 日报前置）也会直接调到这里：写入必须按账号属主归属，
            # 否则估算条目落 owner_id=0，用户按自己的 owner 过滤时看不见（实测 1 行）。
            with _account_scope(a["id"]):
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


def _todo_text(code: str, *, zh: dict | None = None, en: dict | None = None, **params) -> tuple[str, str]:
    """一条待办文案的 (中文, 英文) 两份成品。

    · 句子只写在 services/report_text.MESSAGES 的 todo.* 词条里，这里只说 code 与参数
      （2026-12-29 en-residue-2：之前是前端拿中文整句去套正则，出现「Total 14264 分，最早 …」
      这类半翻；成品正文不该再被正则二次加工）；
    · zh / en 可以各给一份参数覆盖：名单这类两种语言写法不同的参数（顿号 / 逗号、末尾「等」）；
    · 中文渲染逐字等于改动前的 f-string（tests/test_en_residue_two.py 有基线守卫）。

    report_text 延迟导入：它导入时会拉 checkin_tally，模块级导入会和 checkin_service 绕成环。
    """
    from . import report_text as rt

    def one(lang: str) -> str:
        merged = dict(params)
        merged.update((zh if lang == "zh" else en) or {})
        return rt.render(rt.msg(code, **merged), lang)

    return one("zh"), one("en")


def _todo_names(parts: list[tuple[str, str]], more: bool) -> tuple[str, str]:
    """「甲、乙、丙」+ 可选尾巴（中文「等」/ 英文 " and more"）：名字本身是数据，只换连接符与尾巴。"""
    from . import report_text as rt

    tail = rt.render(rt.msg("todo.names.more"), "zh") if more else ""
    tail_en = rt.render(rt.msg("todo.names.more"), "en") if more else ""
    return "、".join(item[0] for item in parts) + tail, ", ".join(item[1] for item in parts) + tail_en


def _todo_plural(n: int, one: str, other: str) -> str:
    """英文名词单复数（中文模板不引用这个参数）。"""
    from . import report_text as rt
    return rt.plural(n, one, other)


def todos() -> dict:
    """需要人看一眼的事，按严重程度排。count 只数要处理的（critical / warn），提示类不计。"""
    from . import credential_service as creds
    from . import notifier, settings as st
    today = _today()
    now = db.now()
    items = []

    def add(key, level, title, detail, count, page="dashboard", action=""):
        # title / detail 传 (中文, 英文) 两份：页面按界面语言挑一份，别的语言不会漏出中文
        items.append({"key": key, "level": level,
                      "title": title[0], "title_en": title[1],
                      "detail": detail[0], "detail_en": detail[1], "count": count,
                      "page": page, "action": action})

    dead = db.all("SELECT id, alias, platform, status FROM accounts WHERE status = 'expired' ORDER BY id")
    if dead:
        names = _todo_names([(a["alias"], a["alias"]) for a in dead[:3]], len(dead) > 3)
        add("no_session", "critical",
            _todo_text("todo.no_session.title", n=len(dead),
                       account_plural=_todo_plural(len(dead), "account", "accounts")),
            _todo_text("todo.no_session.detail", zh={"names": names[0]}, en={"names": names[1]}),
            len(dead), "accounts")
    limited = db.all("SELECT id, alias, platform FROM accounts WHERE status = 'restricted' ORDER BY id")
    if limited:
        names = _todo_names([(a["alias"], a["alias"]) for a in limited[:3]], len(limited) > 3)
        add("restricted", "critical",
            _todo_text("todo.restricted.title", n=len(limited),
                       account_plural=_todo_plural(len(limited), "account", "accounts")),
            _todo_text("todo.restricted.detail", zh={"names": names[0]}, en={"names": names[1]}),
            len(limited), "accounts")

    # 今天已经跑过（或到点该跑）的签到任务里，没有结论的账号
    checkin_tasks = [t for t in db.all("SELECT * FROM tasks WHERE enabled = 1 ORDER BY id")
                     if {"checkin", "reconcile"} & _task_actions(t)]
    active_accounts = db.scalar("SELECT COUNT(*) FROM accounts WHERE status = 'active'") or 0
    if active_accounts and not checkin_tasks:
        add("no_checkin_task", "warn", _todo_text("todo.no_checkin_task.title"),
            _todo_text("todo.no_checkin_task.detail", n=active_accounts,
                       account_plural=_todo_plural(active_accounts, "account", "accounts")),
            active_accounts, "tasks")
    ran = any((t["last_run"] or "")[:10] == today for t in checkin_tasks)
    due = any((t["next_run"] or "") <= now for t in checkin_tasks if t["next_run"])
    # 今日结论只从 checkin_tally 取（单一真源）：健康摘要 / 统计卡 / 待办三处是同一个数。
    # 「今天没签成」= 在册且启用（status='active'）里已出结论但没签成的账号数；今天还没开始的
    # 另有 not_run 一条——两个数是不同集合，同一个账号不会重复计；回收站与停用 / 失效 / 受限
    # 的账号单独计数，不进这个数（它们各有自己的待办项，否则一个账号会被报两次）。
    from . import checkin_tally
    tally = checkin_tally.day(today)
    active, deleted = tally["active"], tally["deleted"]
    if checkin_tasks and (ran or due):
        rows = active["not_run_accounts"]
        if rows:
            names = _todo_names([(r["alias"], r["alias"]) for r in rows[:3]], len(rows) > 3)
            add("not_run", "warn",
                _todo_text("todo.not_run.title", n=len(rows),
                           account_plural=_todo_plural(len(rows), "account", "accounts")),
                _todo_text("todo.not_run.detail", zh={"names": names[0]}, en={"names": names[1]}),
                len(rows), "dashboard", "checkin")

    failed = int(active["concluded_not_signed"])
    if failed:
        states = ("failed", "retrying", "no_activity")
        parts = checkin_tally.breakdown(active, states)
        # 英文分项走同一份 checkin.part.* 词条（中文那一侧仍由 breakdown 给，逐字不变）
        from . import report_text as rt
        parts_en = rt.render(rt.mlist([rt.msg(f"checkin.part.{state}", n=int(active.get(state) or 0))
                                       for state in states if int(active.get(state) or 0)]), "en")
        head = (_todo_text("todo.checkin_failed.detail", n=failed, zh={"parts": parts}, en={"parts": parts_en})
                if parts else _todo_text("todo.checkin_failed.detail_plain", n=failed))
        detail = [head[0], head[1]]
        records = int(deleted["records"])
        if records:
            extra = _todo_text("todo.checkin_failed.deleted", n=records,
                               account_plural=_todo_plural(records, "account", "accounts"))
            detail = [detail[0] + extra[0], detail[1] + extra[1]]
        tail = _todo_text("todo.checkin_failed.tail")
        add("checkin_failed", "warn",
            _todo_text("todo.checkin_failed.title", n=failed,
                       account_plural=_todo_plural(failed, "account", "accounts")),
            (detail[0] + tail[0], detail[1] + tail[1]), failed, "dashboard", "checkin")

    waiting = db.all("SELECT id, name, retry_at FROM tasks WHERE enabled = 1 AND retry_at IS NOT NULL ORDER BY retry_at")
    if waiting:
        from . import daily_report_text as dtext          # 任务名进英文正文的口径与日报同一份
        add("retry_pending", "info",
            _todo_text("todo.retry_pending.title", n=len(waiting),
                       task_plural=_todo_plural(len(waiting), "task", "tasks")),
            _todo_text("todo.retry_pending.detail", at=db.iso(waiting[0]["retry_at"]),
                       zh={"name": waiting[0]["name"]}, en={"name": dtext.task_en(waiting[0]["name"])}),
            len(waiting), "tasks")

    warn_days, _ = st.expire_days()
    expiring = [e for e in _expiry_items() if e["days_left"] <= warn_days and e["points"] > 0]
    if expiring:
        add("expire", "warn",
            _todo_text("todo.expire.title", n=len(expiring), days=warn_days,
                       entry_plural=_todo_plural(len(expiring), "entry", "entries")),
            _todo_text("todo.expire.detail", points=sum(e["points"] for e in expiring),
                       date=expiring[0]["expire_at"]),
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
        names = _todo_names([_todo_text("todo.cred_expiring.item", alias=r["alias"], days=r["days_left"])
                             for r in risky[:3]], len(risky) > 3)
        why_code = ("todo.cred_expiring.why.all_refresh" if refresh == len(risky)
                    else "todo.cred_expiring.why.no_refresh" if not refresh
                    else "todo.cred_expiring.why.mixed")
        add("cred_expiring", "warn",
            _todo_text("todo.cred_expiring.title", n=len(risky),
                       account_plural=_todo_plural(len(risky), "account", "accounts")),
            _todo_text("todo.cred_expiring.detail", zh={"names": names[0], "why": _todo_text(why_code)[0]},
                       en={"names": names[1], "why": _todo_text(why_code)[1]}),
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
        names = _todo_names([
            _todo_text("todo.proxy_expiring.item_expired", label=p["label"]) if p["days_left"] < 0
            else _todo_text("todo.proxy_expiring.item", label=p["label"], days=p["days_left"])
            for p in proxy_risky[:3]], len(proxy_risky) > 3)
        add("proxy_expiring", "warn",
            _todo_text("todo.proxy_expiring.title", n=len(proxy_risky),
                       proxy_plural=_todo_plural(len(proxy_risky), "proxy", "proxies")),
            _todo_text("todo.proxy_expiring.detail", zh={"names": names[0]}, en={"names": names[1]}),
            len(proxy_risky), "settings")

    if not any(channel.configured() for channel in notifier.CHANNELS):
        add("no_channel", "info", _todo_text("todo.no_channel.title"),
            _todo_text("todo.no_channel.detail"), 0, "settings")

    order = {"critical": 0, "warn": 1, "info": 2}
    items.sort(key=lambda x: (order.get(x["level"], 3), -x["count"]))
    return {"count": sum(1 for i in items if i["level"] != "info"),
            "issues": sum(i["count"] for i in items if i["level"] != "info"),
            "items": items}


def _expiry_items() -> list[dict]:
    """过期清单（按剩余天数排）。放在这里避免 credit_service ← checkin_service 的循环导入。"""
    from . import checkin_service as cs
    return cs.expiry_list()
