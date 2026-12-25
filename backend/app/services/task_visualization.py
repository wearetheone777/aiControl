"""任务可视化统一数据源：WorkBuddy 成长任务 / 千问办公任务 / 小浣熊每日任务。

只读聚合，不做任何写操作：
- WorkBuddy：复用 growth_center.tasks_overview（实时只读扫描 + action_records 执行历史）与 travel_overview；
  平台任务清单本身不带逐任务完成时间，时间列填本次读取时刻（fetched_at）。
- 千问办公：复用 qwen_tasks.overview（qwen_task_records）按账号归并今日任务与近 N 天历史；
- 小浣熊：复用 xhx_tasks.overview（xhx_task_records）按账号归并今日任务与近 N 天历史。

每个平台统一成：
  {key, name, account_count, summary, history, accounts:[{id, alias, status, summary, tasks, history}], run}
任务统一成：{name, status, status_label, reward_label / points, time, message, ...}
"""
from __future__ import annotations

from datetime import timedelta

from .. import config
from . import growth_center, qwen_tasks, xhx_tasks

GROWTH_STATE_LABELS = {"claimable": "可领取", "to_accept": "待接单", "in_progress": "进行中",
                       "claimed": "已领取", "locked": "未解锁"}
QWEN_STATUS_LABELS = {"done": "已完成", "failed": "失败", "running": "执行中",
                      "pending": "待确认", "skipped": "已跳过"}
XHX_STATUS_LABELS = {"done": "已完成", "manual": "需人工", "failed": "失败",
                     "skipped": "已跳过", "pending": "未完成"}
PLATFORMS = ("workbuddy", "qwenwork", "xiaohuanxiong")
RUN_RESULT_LABELS = {"ok": "成功", "already": "已完成", "inactive": "未启用", "unsupported": "不支持",
                     "dry_run": "演练", "cooldown": "稍后重试", "failed": "失败", "no_session": "登录失效",
                     "restricted": "账号受限", "device_rejected": "设备号已用", "channel_blocked": "渠道拦截",
                     "no_entry": "未实装", "done": "已完成", "manual": "需人工", "skipped": "已跳过",
                     "pending": "待确认", "running": "执行中"}


def _last_run(item: dict | None) -> dict | None:
    """最近一次执行记录归一成 {name, status, status_label, time, message, points}（面板回写状态与失败原因）。"""
    if not isinstance(item, dict):
        return None
    status = str(item.get("status") or item.get("result") or "")
    if not status:
        return None
    return {"name": str(item.get("name") or item.get("target_name") or item.get("target") or ""),
            "status": status,
            "status_label": str(item.get("status_label") or RUN_RESULT_LABELS.get(status, status or "—")),
            "time": str(item.get("time") or item.get("finished_at") or item.get("started_at") or ""),
            "message": str(item.get("message") or ""),
            "points": int(item.get("points") or item.get("gained_points") or 0)}


def _latest_task(tasks: list[dict]) -> dict | None:
    best = None
    best_key = ("", "")
    for t in tasks:
        if not isinstance(t, dict):
            continue
        key = (str(t.get("date") or ""), str(t.get("time") or ""))
        if best is None or key >= best_key:
            best, best_key = t, key
    return best


def _clamp_days(days) -> int:
    try:
        days = int(days or 7)
    except (TypeError, ValueError):
        days = 7
    return max(1, min(90, days))


def _num(value, digits=4):
    try:
        n = float(value or 0)
    except (TypeError, ValueError):
        n = 0.0
    return round(n, digits)


# ---------------------------------------------------------------- WorkBuddy 成长任务
def _growth_task(t: dict, fetched_at: str) -> dict:
    state = str(t.get("state") or "")
    credit = int(t.get("reward_credit") or 0)
    energy = int(t.get("reward_energy") or 0)
    if credit:
        reward_label = f"+{credit} 积分"
    elif energy:
        reward_label = f"+{energy} 能量"
    elif t.get("reward_buddy"):
        reward_label = "Buddy"
    else:
        reward_label = "—"
    known = bool(t.get("progress_known"))
    progress = f"{int(t.get('current') or 0)}/{int(t.get('target') or 0)}" if known else ""
    return {"code": str(t.get("code") or ""), "name": str(t.get("title") or t.get("code") or ""),
            "state": state, "status": state,
            "status_label": GROWTH_STATE_LABELS.get(state, state or "—"),
            "reward_points": credit, "reward_energy": energy, "reward_label": reward_label,
            "points": credit, "progress": progress,
            "current": int(t.get("current") or 0), "target": int(t.get("target") or 0),
            "progress_known": known,
            "message": str(t.get("guidance") or t.get("description") or ""),
            "description": str(t.get("description") or ""),
            # 平台任务清单不带逐任务完成时间：能从本机成长中心执行记录回填的用记录时间，
            # 回填不到就如实给读取时刻并标 time_source=fetched（面板显示「本次读取」）
            "time": str(t.get("done_at") or fetched_at or ""),
            "time_source": "record" if t.get("done_at") else ("fetched" if fetched_at else ""),
            "source": str(t.get("source") or ""),
            "claimable": bool(t.get("claimable")), "to_accept": bool(t.get("to_accept")),
            "claimed": bool(t.get("claimed")), "locked": bool(t.get("locked"))}


def _workbuddy_block(days: int, refresh: bool) -> dict:
    data = growth_center.tasks_overview(refresh=refresh, days=days)
    travel = growth_center.travel_overview(refresh=refresh)
    travel_map = {int(x.get("account_id") or 0): x for x in travel.get("accounts") or []}
    accounts = []
    totals = {"accounts": 0, "active": 0, "tasks": 0, "claimable": 0, "to_accept": 0,
              "in_progress": 0, "claimed": 0, "locked": 0,
              "today_runs": 0, "today_done": 0, "today_failed": 0, "today_points": 0}
    hist_days: dict[str, dict] = {}
    for a in data.get("accounts") or []:
        aid = int(a.get("account_id") or 0)
        summary = a.get("summary") or {}
        fetched_at = str(a.get("fetched_at") or "")
        tasks_out = [_growth_task(t, fetched_at) for t in a.get("tasks") or []]
        runs = a.get("runs") or []
        history = a.get("history") or []
        latest = runs[0] if runs else next(
            (it for day in history for it in (day.get("items") or [])), None)
        accounts.append({"id": aid, "alias": a.get("alias") or f"#{aid}",
                         "status": a.get("status") or "", "ok": bool(a.get("ok")),
                         "error": a.get("error") or "", "skipped": bool(a.get("skipped")),
                         "intl": bool(a.get("intl")), "fetched_at": fetched_at,
                         "summary": summary, "tasks": tasks_out, "runs": runs,
                         "history": history, "travel": travel_map.get(aid) or {},
                         "last_run": _last_run(latest)})
        totals["accounts"] += 1
        if a.get("status") == "active":
            totals["active"] += 1
        for key in ("claimable", "to_accept", "in_progress", "claimed", "locked"):
            totals[key] += int(summary.get(key) or 0)
        totals["tasks"] += int(summary.get("total") or len(tasks_out))
        for item in runs:
            totals["today_runs"] += 1
            if item.get("result") in ("ok", "already"):
                totals["today_done"] += 1
            elif item.get("result") in growth_center.FAILED_RESULTS:
                totals["today_failed"] += 1
            totals["today_points"] += int(item.get("points") or 0)
        for h in history:
            slot = hist_days.setdefault(h["date"], {"date": h["date"], "done": 0, "failed": 0,
                                                   "points": 0, "total": 0})
            slot["done"] += int(h.get("done") or 0)
            slot["failed"] += int(h.get("failed") or 0)
            slot["points"] += int(h.get("points") or 0)
            slot["total"] += int(h.get("total") or len(h.get("items") or []))
    return {"key": "workbuddy", "name": "WorkBuddy 成长任务", "account_count": len(accounts),
            "summary": {**totals, "fetched_at": data.get("fetched_at") or ""},
            "history": [hist_days[d] for d in sorted(hist_days, reverse=True)],
            "accounts": accounts,
            "run": {"all": "/api/growth/tasks/run", "travel": "/api/growth/travel/run"},
            "note": data.get("note") or ""}


# ---------------------------------------------------------------- 千问办公任务
def _qwen_task(r: dict) -> dict:
    status = str(r.get("status") or "")
    reward = int(r.get("reward_points") or 0)
    return {"task_id": str(r.get("task_id") or ""),
            "name": str(r.get("name") or r.get("task_id") or ""),
            "description": str(r.get("description") or ""),
            "status": status, "status_label": QWEN_STATUS_LABELS.get(status, status or "—"),
            "reward_points": reward, "reward_label": f"+{reward} 积分" if reward else "—",
            "consumed_points": _num(r.get("consumed_points")), "net_points": _num(r.get("net_points")),
            "points": reward, "model": str(r.get("model") or ""),
            "message": str(r.get("message") or ""), "date": str(r.get("date") or ""),
            "time": str(r.get("finished_at") or r.get("started_at") or ""),
            "time_source": "record" if (r.get("finished_at") or r.get("started_at")) else ""}


def _qwen_sum(rows: list[dict]) -> dict:
    """账号级汇总，与 qwen_tasks._sum 同口径：奖励只算 done，消耗按账单回读，净得 = 奖励 - 消耗。"""
    done = [r for r in rows if r.get("status") == "done"]
    reward = round(sum(int(r.get("reward_points") or 0) for r in done), 2)
    consumed = _num(sum(float(r.get("consumed_points") or 0) for r in rows))
    return {"tasks": len(rows),
            "done": len(done),
            "failed": sum(1 for r in rows if r.get("status") == "failed"),
            "running": sum(1 for r in rows if r.get("status") == "running"),
            "pending": sum(1 for r in rows if r.get("status") == "pending"),
            "skipped": sum(1 for r in rows if r.get("status") == "skipped"),
            "reward": reward, "consumed": consumed, "net": round(reward - consumed, 4)}


def _qwen_block(days: int) -> dict:
    ov = qwen_tasks.overview(days=days)
    today = str(ov.get("today") or config.today().isoformat())
    records = ov.get("records") or []
    history = [{"date": g["date"], "done": int(g.get("done") or 0),
                "failed": sum(1 for it in g.get("items") or [] if it.get("status") == "failed"),
                "points": int(round(g.get("reward") or 0)), "total": int(g.get("tasks") or 0),
                "reward": g.get("reward") or 0, "consumed": g.get("consumed") or 0,
                "net": g.get("net") or 0} for g in ov.get("groups") or []]
    accounts = []
    for acct in ov.get("accounts") or []:
        aid = int(acct.get("id") or 0)
        mine = [r for r in records if int(r.get("account_id") or 0) == aid]
        today_raw = [r for r in mine if r.get("date") == today]
        by_date: dict[str, list[dict]] = {}
        for r in mine:
            by_date.setdefault(str(r.get("date") or ""), []).append(_qwen_task(r))
        acc_hist = []
        for date in sorted(by_date, reverse=True):
            items = by_date[date]
            day_sum = _qwen_sum(items)
            acc_hist.append({"date": date, "items": items,
                             "done": day_sum["done"],
                             "failed": day_sum["failed"],
                             "total": day_sum["tasks"],
                             "points": int(round(day_sum["reward"])),
                             "reward": day_sum["reward"], "consumed": day_sum["consumed"],
                             "net": day_sum["net"]})
        all_qwen_tasks = [_qwen_task(r) for r in mine]
        accounts.append({"id": aid, "alias": acct.get("alias") or f"#{aid}",
                         "status": acct.get("status") or "",
                         "edition": acct.get("edition") or "cn",
                         "task_center_supported": acct.get("task_center_supported", True),
                         "note": acct.get("note") or "",
                         "summary": _qwen_sum(today_raw), "tasks": [_qwen_task(r) for r in today_raw],
                         "history": acc_hist,
                         "last_run": _last_run(_latest_task(all_qwen_tasks))})
    today_sum = (ov.get("summary") or {}).get("today") or {}
    failed_today = sum(1 for r in records if r.get("date") == today and r.get("status") == "failed")
    summary = {"accounts": len(accounts),
               "active": sum(1 for a in accounts if a.get("status") == "active"),
               "tasks": int(today_sum.get("tasks") or 0), "done": int(today_sum.get("done") or 0),
               "failed": failed_today,
               "running": sum(1 for r in records if r.get("date") == today and r.get("status") == "running"),
               "pending": sum(1 for r in records if r.get("date") == today and r.get("status") == "pending"),
               "skipped": sum(1 for r in records if r.get("date") == today and r.get("status") == "skipped"),
               "reward": today_sum.get("reward") or 0, "consumed": today_sum.get("consumed") or 0,
               "net": today_sum.get("net") or 0,
               "window": (ov.get("summary") or {}).get("window") or {}}
    return {"key": "qwenwork", "name": "千问办公任务", "account_count": len(accounts),
            "summary": summary, "history": history, "accounts": accounts,
            "run": {"one": "/api/qwenwork/task-center/run",
                    "all": "/api/qwenwork/task-center/run-all"}}


# ---------------------------------------------------------------- 小浣熊每日任务
def _xhx_task(t: dict) -> dict:
    detail = t.get("detail") or {}
    status = str(t.get("status") or "")
    points = int(t.get("points") or 0)
    show_reward = status == "done" and points > 0
    return {"key": str(t.get("key") or ""), "name": str(t.get("name") or t.get("key") or ""),
            "status": status,
            "status_label": str(t.get("status_label") or XHX_STATUS_LABELS.get(status, status or "—")),
            "points": points if status == "done" else 0,
            "reward_label": f"+{points} 积分" if show_reward else "—",
            "time": str(t.get("finished_at") or t.get("started_at") or ""),
            "time_source": "record" if (t.get("finished_at") or t.get("started_at")) else "",
            "message": str(t.get("message") or ""), "attempts": int(t.get("attempts") or 1),
            "launch_url": str(detail.get("launch_url") or ""),
            "draws": [str(d.get("prize")) for d in detail.get("draws") or []
                      if isinstance(d, dict) and d.get("prize")]}


def _xhx_block(days: int) -> dict:
    ov = xhx_tasks.overview(days=days)
    today = str(ov.get("date") or config.today().isoformat())
    account_meta = {int(a["id"]): a for a in ov.get("accounts") or []}
    today_tasks: dict[int, list[dict]] = {}
    account_hist: dict[int, list[dict]] = {}
    for g in ov.get("groups") or []:
        for slot in g.get("accounts") or []:
            aid = int(slot.get("account_id") or 0)
            items = [_xhx_task(t) for t in slot.get("tasks") or []]
            account_hist.setdefault(aid, []).append({
                "date": g["date"], "items": items, "done": int(slot.get("done") or 0),
                "manual": int(slot.get("manual") or 0), "failed": int(slot.get("failed") or 0),
                "total": int(slot.get("total") or 0), "points": int(slot.get("points") or 0)})
            if g["date"] == today:
                today_tasks[aid] = items
    accounts = []
    for aid, a in account_meta.items():
        hist = sorted(account_hist.get(aid, []), key=lambda x: x["date"], reverse=True)
        all_xhx_tasks = list(today_tasks.get(aid, []))
        for day in hist:
            all_xhx_tasks.extend(t for t in day.get("items") or [] if isinstance(t, dict))
        for t in all_xhx_tasks:
            t.setdefault("date", today)
        accounts.append({"id": aid, "alias": a.get("alias") or f"#{aid}",
                         "status": a.get("status") or "",
                         "summary": {"today_points": a.get("today_points") or 0,
                                     "balance": a.get("balance"), "done": a.get("done") or 0,
                                     "manual": a.get("manual") or 0, "failed": a.get("failed") or 0,
                                     "total": a.get("total") or 0,
                                     "streak_days": a.get("streak_days") or 0,
                                     "streak_source": a.get("streak_source") or "",
                                     "daily_points_streak": a.get("daily_points_streak") or 0,
                                     "last_run": a.get("last_run") or ""},
                         "tasks": today_tasks.get(aid, []), "history": hist,
                         "last_run": _last_run(_latest_task(all_xhx_tasks))})
    today_sum = (ov.get("summary") or {}).get("today") or {}
    history = [{"date": g["date"], "done": int(g.get("done") or 0),
                "manual": int(g.get("manual") or 0), "failed": int(g.get("failed") or 0),
                "points": int(g.get("points") or 0), "total": int(g.get("total") or 0)}
               for g in ov.get("groups") or []]
    summary = {"accounts": len(accounts),
               "active": sum(1 for a in accounts if a.get("status") == "active"),
               "tasks": int(today_sum.get("tasks") or 0), "done": int(today_sum.get("done") or 0),
               "manual": int(today_sum.get("manual") or 0), "failed": int(today_sum.get("failed") or 0),
               "points": int(today_sum.get("points") or 0),
               "balance": today_sum.get("balance") or 0,
               "window": (ov.get("summary") or {}).get("window") or {}}
    return {"key": "xiaohuanxiong", "name": "小浣熊每日任务", "account_count": len(accounts),
            "summary": summary, "history": history, "accounts": accounts,
            "run": {"one": "/api/xiaohuanxiong/task-center/run",
                    "all": "/api/xiaohuanxiong/task-center/run"}}


_BUILDERS = {"workbuddy": _workbuddy_block, "qwenwork": _qwen_block, "xiaohuanxiong": _xhx_block}


def overview(days: int = 7, refresh: bool = False, platform: str | None = None) -> dict:
    """三个平台的任务可视化总览；platform 指定时只算那一个平台。"""
    days = _clamp_days(days)
    today = config.today()
    if platform and platform in _BUILDERS:
        keys = [platform]
    elif platform:
        keys = []
    else:
        keys = list(PLATFORMS)
    platforms = []
    for key in keys:
        if key == "workbuddy":
            platforms.append(_workbuddy_block(days, refresh))
        elif key == "qwenwork":
            platforms.append(_qwen_block(days))
        else:
            platforms.append(_xhx_block(days))
    return {"ok": True, "date": today.isoformat(), "days": days,
            "since": (today - timedelta(days=days - 1)).isoformat(), "platforms": platforms}
