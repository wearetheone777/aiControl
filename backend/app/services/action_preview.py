"""自动化动作的 dry-run 预览（只读）。

所有预览函数都只读：不发写请求、不写 action_records / qwen_task_records / xhx_task_records /
point_ledgers / audit_logs，也不改账号状态与凭据。统一返回：

  {dry_run, ok, action, action_name, platform, accounts:[...], summary:{...},
   expected_consumption, impact, risks, note, message}

真正的执行仍由各平台既有接口（runner.run_action / growth_center / qwen_tasks / xhx_tasks）负责，
默认行为不变（不传 dry_run 直接执行）；确认执行后由调用方写 automation.run 审计。
"""
from __future__ import annotations

from .. import config, db
from ..adapters.base import GROWTH_ITEMS, SETTLED_RESULTS, TERMINAL_RESULTS
from . import growth_policy, runner

NOTE = "dry-run 预览：只读检查，不会发起写请求，也不会写动作 / 任务记录或改动账号状态"
_RESULT_LABELS = {"ok": "已完成", "already": "已完成", "failed": "失败", "no_session": "登录失效",
                  "restricted": "账号受限", "cooldown": "稍后重试", "inactive": "未启用",
                  "unsupported": "不支持", "channel_blocked": "渠道拦截", "device_rejected": "设备号已用"}


def parse_dry_run(body: dict) -> bool:
    """解析可选的 dry_run 布尔字段；不传按 false（保持既有直接执行行为）。"""
    if not isinstance(body, dict) or "dry_run" not in body:
        return False
    value = body.get("dry_run")
    if not isinstance(value, bool):
        raise ValueError("dry_run 必须是布尔值")
    return value


def audit_run(request, detail: str) -> None:
    """确认执行（非 dry-run）写一条操作审计；预览不写。"""
    from . import auth
    auth.audit("automation.run", detail, user=getattr(request.state, "user", None), ip=auth.ip_of(request))


def preview_item(key: str = "", name: str = "", *, mode: str = "auto", will_run: bool = True,
                 expected_points: int = 0, expected_writes: int = 0, expected_consumption: str = "",
                 risk: str = "", message: str = "") -> dict:
    return {"key": str(key or ""), "name": str(name or key or ""), "mode": str(mode or "auto"),
            "will_run": bool(will_run), "expected_points": int(expected_points or 0),
            "expected_writes": int(expected_writes or 0), "expected_consumption": str(expected_consumption or ""),
            "risk": str(risk or ""), "message": str(message or "")}


def account_preview(a, *, supported: bool = True, will_run: bool | None = None, skip_reason: str = "",
                    items: list | None = None, warnings: list | None = None, highlights: list | None = None,
                    last_run=None, expected_points: int | None = None,
                    expected_writes: int | None = None, **extra) -> dict:
    """一个账号的预览块；账号可以是 sqlite Row 或带 id/alias/platform/status 的 dict。"""
    items = list(items or [])
    if a is None:
        aid, alias, platform, status = 0, "", "", ""
    else:
        aid = int(a["id"])
        alias = a["alias"] if "alias" in a.keys() and a["alias"] else f"#{aid}"
        platform = a["platform"] if "platform" in a.keys() else ""
        status = a["status"] if "status" in a.keys() else ""
    if will_run is None:
        will_run = any(it.get("will_run") for it in items)
    if expected_points is None:
        expected_points = sum(int(it.get("expected_points") or 0) for it in items if it.get("will_run"))
    if expected_writes is None:
        expected_writes = sum(int(it.get("expected_writes") or 0) for it in items if it.get("will_run"))
    out = {"account_id": aid, "alias": str(alias), "platform": str(platform or ""), "status": str(status or ""),
           "supported": bool(supported), "will_run": bool(will_run), "skip_reason": str(skip_reason or ""),
           "items": items, "expected_points": int(expected_points or 0),
           "expected_writes": int(expected_writes or 0),
           "warnings": [str(x) for x in (warnings or []) if x],
           "highlights": [h for h in (highlights or []) if isinstance(h, dict)],
           "last_run": last_run}
    out.update(extra)
    return out


def envelope(action: str, action_name: str, accounts: list[dict], *, platform: str = "",
             expected_consumption: str = "", global_risks: list | None = None) -> dict:
    """把多个账号预览合成统一响应壳。"""
    accounts = [a for a in accounts if isinstance(a, dict)]
    total_items = sum(len(a.get("items") or []) for a in accounts)
    will_run_items = sum(1 for a in accounts for it in a.get("items") or [] if it.get("will_run"))
    runnable = sum(1 for a in accounts if a.get("will_run"))
    skipped = len(accounts) - runnable
    points = sum(int(a.get("expected_points") or 0) for a in accounts)
    writes = sum(int(a.get("expected_writes") or 0) for a in accounts)
    risks: list[str] = []
    for risk in global_risks or []:
        if risk and risk not in risks:
            risks.append(str(risk))
    for a in accounts:
        for it in a.get("items") or []:
            risk = it.get("risk")
            if risk and risk not in risks:
                risks.append(str(risk))
    if not expected_consumption:
        seen: list[str] = []
        for a in accounts:
            for it in a.get("items") or []:
                text = it.get("expected_consumption")
                if it.get("will_run") and text and text not in seen:
                    seen.append(str(text))
        expected_consumption = "；".join(seen) or "无额外积分消耗"
    if runnable:
        impact = f"将影响 {runnable} 个账号、{will_run_items} 项任务"
        if skipped:
            impact += f"（另 {skipped} 个账号跳过）"
    else:
        impact = "没有将执行的账号或任务"
    if writes:
        impact += f"；预计写请求 {writes} 次"
    if points:
        impact += f"；预计获得 {points} 积分"
    if will_run_items:
        message = (f"演练预览：{runnable} 个账号、{will_run_items} 项将执行；"
                   f"预计写请求 {writes} 次、获得 {points} 积分（未真正执行）")
    else:
        message = "演练预览：没有需要执行的项（未真正执行）"
    summary = {"accounts": len(accounts), "runnable": runnable, "skipped": skipped,
               "items": total_items, "will_run": will_run_items,
               "skipped_items": total_items - will_run_items,
               "expected_points": points, "expected_writes": writes}
    return {"dry_run": True, "ok": True, "action": action, "action_name": action_name,
            "platform": platform or "", "accounts": accounts, "summary": summary,
            "expected_consumption": expected_consumption, "impact": impact, "risks": risks,
            "note": NOTE, "message": message}


def _ids_text(account_ids) -> list[int]:
    if not account_ids:
        return []
    try:
        return [int(x) for x in account_ids]
    except (TypeError, ValueError):
        raise ValueError("account_ids 要是账号 ID 数组") from None


def _workbuddy_rows(account_ids=None) -> list:
    rows = db.all("SELECT * FROM accounts WHERE platform = 'workbuddy' AND status != 'deleted' ORDER BY id")
    if account_ids:
        wanted = set(_ids_text(account_ids))
        rows = [row for row in rows if int(row["id"]) in wanted]
    return rows


# ---------------------------------------------------------------- 通用账号动作
def _generic_account_preview(a, action: str, opts: dict) -> dict:
    todays = config.today().isoformat()
    name = runner.ACTION_NAMES.get(action, action)
    caps = runner._supported_actions().get(a["platform"], ())

    def unsupported(reason: str) -> dict:
        return account_preview(a, supported=False, skip_reason=reason)

    if action in ("checkin", "reconcile"):
        row = db.one("SELECT result FROM checkin_records WHERE account_id = ? AND checkin_date = ?",
                     (a["id"], todays))
        if row and row["result"] in TERMINAL_RESULTS:
            return account_preview(a, skip_reason="今日已有终态签到记录（幂等跳过，不会重复发写请求）")
        item = preview_item(action, name, will_run=True, expected_writes=1,
                            expected_consumption="签到不消耗积分",
                            risk="会向平台提交签到 / 领取请求（平台先查后领，当天已签不会重复发）",
                            message="将先查平台状态，未签到才提交领取")
        return account_preview(a, items=[item])

    if action in ("claim", "community_checkin"):
        if runner._CAPABILITY.get(action, action) not in caps:
            return unsupported(f"这个平台没有「{name}」")
        row = db.one("SELECT * FROM action_records WHERE account_id = ? AND checkin_date = ? "
                     "AND action = ? AND target = ''", (a["id"], todays, action))
        if row and row["result"] in SETTLED_RESULTS:
            return account_preview(a, skip_reason="今日该动作已有终态记录（幂等跳过）")
        risk = ("会真实领取已完成任务的奖励，不接新任务" if action == "claim"
                else "社区打卡会同意规则 / 补签 / 领累计奖励 / 转盘抽奖（先查后领）")
        item = preview_item(action, name, will_run=True, expected_writes=1,
                            expected_consumption="不消耗积分",
                            risk=risk,
                            message="将按平台当前状态执行一次（当天已有终态不重复）")
        return account_preview(a, items=[item])

    if action == "balance_sync":
        if runner._CAPABILITY.get("balance_sync", "balance") not in caps:
            return unsupported("这个平台没有余额接口，按本地流水记账")
        item = preview_item(action, name, will_run=True, expected_writes=0,
                            message="只读回读余额并校准本地流水，不产生写请求")
        return account_preview(a, items=[item])

    if action == "lottery":
        wanted = opts.get("lottery_id")
        if wanted is not None:
            found = db.one("SELECT * FROM lotteries WHERE id = ?", (int(wanted),))
            lotteries = [found] if found else []
        else:
            lotteries = db.all("SELECT * FROM lotteries WHERE platform = ? AND enabled = 1 ORDER BY id",
                               (a["platform"],))
        if not lotteries:
            return account_preview(a, skip_reason="这个平台没有启用中的抽奖活动")
        items = []
        done = 0
        for lot in lotteries:
            target, lot_name = str(lot["id"]), f"{lot['name']}（#{lot['id']}）"
            row = db.one("SELECT * FROM action_records WHERE account_id = ? AND checkin_date = ? "
                         "AND action = 'lottery' AND target = ?", (a["id"], todays, target))
            if row and row["result"] in SETTLED_RESULTS:
                done += 1
                items.append(preview_item(target, lot_name, will_run=False,
                                          message=f"今日已抽过（{_RESULT_LABELS.get(row['result'], row['result'])}，幂等跳过）"))
                continue
            items.append(preview_item(target, lot_name, will_run=True, expected_writes=1,
                                      expected_consumption="抽奖可能消耗活动所需积分 / 抽奖次数",
                                      risk="抽奖会消耗账号积分或抽奖次数",
                                      message="抽奖一次（先查资格与剩余次数）"))
        return account_preview(a, items=items,
                               skip_reason="今天这些抽奖活动都已完成（幂等跳过）" if items and done == len(items) else "")

    return unsupported(f"不支持的动作：{action}")


def _growth_account_from_modes(a, modes: dict, *, kind: str = "tasks", scan: dict | None = None) -> dict:
    """按明确的子项模式（inspect / auto）给出一个 WorkBuddy 账号的成长 / 旅行预览。"""
    modes = {k: v for k, v in (modes or {}).items() if v != "off"}
    if not modes:
        return account_preview(a, skip_reason="这些成长中心子项都已关闭")
    todays = config.today().isoformat()
    cap = int(growth_policy.get()["daily_write_cap"])
    used = int(db.scalar("SELECT COALESCE(SUM(writes), 0) FROM action_records WHERE account_id = ? "
                         "AND checkin_date = ?", (a["id"], todays)) or 0)
    budget = max(0, cap - used)
    prev_rows = {row["target"]: row for row in db.all(
        "SELECT * FROM action_records WHERE account_id = ? AND checkin_date = ? AND action = 'growth'",
        (a["id"], todays))}
    items = []
    warnings: list[str] = []
    left = budget
    for target, mode in modes.items():
        meta = GROWTH_ITEMS.get(target, {})
        name = meta.get("name", target)
        prev = prev_rows.get(target)
        prev_note = ""
        if prev and prev.get("result"):
            detail = db.loads(prev["detail_json"], {}) or {}
            label = _RESULT_LABELS.get(prev["result"], prev["result"])
            msg = detail.get("message") or ""
            prev_note = f"今日已执行过（{label}{'：' + msg if msg else ''}），确认执行会重新检查平台状态"
        if mode == "inspect":
            items.append(preview_item(target, name, mode="inspect", will_run=True, expected_writes=0,
                                      message=prev_note or "只查不做：只读取平台状态，不发写请求"))
            continue
        ew = 0
        if left > 0:
            ew = 1
            left -= 1
        if ew == 0:
            risk = f"今日写请求额度已用完（上限 {cap}，已用 {used}），自动项会被跳过或受限"
            note = f"今日写请求额度已用完（上限 {cap}，已用 {used}）"
            if note not in warnings:
                warnings.append(note)
            message = prev_note or "额度已用完，预计不发写请求"
        elif kind == "travel":
            risk = ("旅行巡检会到站领奖 / 空闲派出，不伪造活跃上报" if target == "travel"
                    else "领养 Buddy 会发写请求（门槛未达标时如实失败）")
            message = prev_note or "预计 1 次写请求（上限）"
        else:
            risk = f"「{name}」会发真实写请求，受成长中心每日写请求上限约束（今日剩余 {budget} 次）"
            message = prev_note or "预计 1 次写请求（上限）"
        items.append(preview_item(target, name, mode="auto", will_run=ew > 0, expected_writes=ew,
                                  risk=risk, message=message))
    expected_points = 0
    highlights: list[dict] = []
    if kind == "tasks" and scan:
        if any(mode == "auto" for target, mode in modes.items()
               if target in ("tasks", "mp_tasks", "activities", "gifts")):
            for task in scan.get("tasks") or []:
                if task.get("claimable"):
                    pts = int(task.get("reward_credit") or 0)
                    expected_points += pts
                    highlights.append({"name": str(task.get("title") or task.get("code") or ""),
                                       "points": pts, "state": "claimable"})
                    if len(highlights) >= 12:
                        break
    elif kind == "travel" and scan:
        if modes.get("travel") == "auto" and scan.get("state") == "arrived":
            pts = int(scan.get("reward_credit") or 0)
            expected_points += pts
            highlights.append({"name": f"Buddy 旅行 · {scan.get('buddy_name') or 'Buddy'} 到站奖励",
                               "points": pts, "state": "arrived"})
    return account_preview(a, items=items, warnings=warnings, highlights=highlights,
                           expected_points=expected_points)


def preview_account_action(account, action: str, opts: dict | None = None) -> dict:
    """单账号动作的统一预览（/api/accounts/{id}/actions/run 的 dry_run 路径）。"""
    opts = opts or {}
    name = runner.ACTION_NAMES.get(action, action)
    if action == "qwen_tasks":
        from . import qwen_tasks
        acct = qwen_tasks.preview(account["id"], opts)
        return envelope(action, name, [acct], platform=account["platform"],
                        expected_consumption="按会话账单回读实际消耗积分（flash 档通常 <1 积分 / 任务），从任务奖励中抵扣")
    if action == "xhx_tasks":
        from . import xhx_tasks
        acct = xhx_tasks.preview(account["id"], opts)
        return envelope(action, name, [acct], platform=account["platform"],
                        expected_consumption="每日积分不消耗积分；社区补签 / 转盘会使用账号当日次数，不产生积分消耗")
    if action == "growth":
        modes = opts.get("items")
        if not isinstance(modes, dict) or not modes:
            modes = {k: v for k, v in growth_policy.get()["items"].items() if v != "off"}
        scan = None
        global_risks = None
        try:
            from . import growth_center
            ov = growth_center.tasks_overview(refresh=False, days=7)
            scan = next((a for a in ov.get("accounts") or []
                         if int(a.get("account_id") or 0) == int(account["id"])), None)
        except Exception:
            global_risks = ["任务清单读取失败，预计积分按 0 计"]
        acct = _growth_account_from_modes(account, modes, kind="tasks", scan=scan)
        return envelope("growth", name, [acct], platform=account["platform"],
                        expected_consumption="不消耗积分；写请求受成长中心每日写请求上限约束（领奖 / 接单为平台合法操作）",
                        global_risks=global_risks)
    acct = _generic_account_preview(account, action, opts)
    return envelope(action, name, [acct], platform=account["platform"])


# ---------------------------------------------------------------- 成长任务 / 旅行（批量）
def preview_growth_tasks(account_ids=None, items=None) -> dict:
    """成长任务处理预览：按成长中心设置逐项给出将执行的子项、预计积分与写请求。"""
    from . import growth_center
    wanted = tuple(k for k in (items or growth_center.TASK_ITEMS) if k in growth_center.TASK_ITEMS)
    if not wanted:
        raise ValueError("items 只能是：" + " / ".join(growth_center.TASK_ITEMS))
    rows = _workbuddy_rows(account_ids)
    scan: dict = {}
    global_risks: list[str] = []
    try:
        ov = growth_center.tasks_overview(refresh=False, days=7)
        scan = {int(a.get("account_id") or 0): a for a in ov.get("accounts") or []}
    except Exception as e:                              # noqa: BLE001 - 预览降级，不因扫描失败报错
        global_risks.append(f"任务清单读取失败，预计积分按 0 计（{type(e).__name__}）")
    accounts = []
    for row in rows:
        if row["status"] != "active":
            accounts.append(account_preview(row, skip_reason="账号未启用（先启用或重新登录后再执行）"))
            continue
        try:
            modes = growth_policy.request_modes(list(wanted), "policy")
        except ValueError as e:
            accounts.append(account_preview(row, skip_reason=str(e)))
            continue
        if not modes:
            accounts.append(account_preview(row, skip_reason="这些成长中心子项在设置里都已关闭"))
            continue
        accounts.append(_growth_account_from_modes(row, modes, kind="tasks",
                                                   scan=scan.get(int(row["id"]))))
    return envelope("growth", "成长中心", accounts, platform="workbuddy",
                    expected_consumption="不消耗积分；写请求受成长中心每日写请求上限约束（领奖 / 接单为平台合法操作）",
                    global_risks=global_risks)


def preview_growth_travel(account_ids=None) -> dict:
    """旅行巡检预览：到站领奖 / 空闲派出 / 领养 Buddy（按成长中心设置）。"""
    from . import growth_center
    rows = _workbuddy_rows(account_ids)
    travel: dict = {}
    global_risks: list[str] = []
    try:
        ov = growth_center.travel_overview(refresh=False)
        travel = {int(a.get("account_id") or 0): a for a in ov.get("accounts") or []}
    except Exception as e:                              # noqa: BLE001
        global_risks.append(f"旅行状态读取失败，预计积分按 0 计（{type(e).__name__}）")
    accounts = []
    for row in rows:
        if row["status"] != "active":
            accounts.append(account_preview(row, skip_reason="账号未启用（先启用或重新登录后再执行）"))
            continue
        try:
            modes = growth_policy.request_modes(list(growth_center.TRAVEL_ITEMS), "policy")
        except ValueError as e:
            accounts.append(account_preview(row, skip_reason=str(e)))
            continue
        if not modes:
            accounts.append(account_preview(row, skip_reason="这些成长中心子项在设置里都已关闭"))
            continue
        accounts.append(_growth_account_from_modes(row, modes, kind="travel",
                                                   scan=travel.get(int(row["id"]))))
    return envelope("growth_travel", "旅行巡检", accounts, platform="workbuddy",
                    expected_consumption="不消耗积分；写请求受成长中心每日写请求上限约束（到站领奖 / 派出 / 领养）",
                    global_risks=global_risks)


# ---------------------------------------------------------------- 千问 / 小浣熊（批量）
def preview_qwen(opts: dict | None = None, account_ids=None) -> dict:
    from . import qwen_tasks
    if account_ids is None:
        targets = [int(r["id"]) for r in db.all(
            "SELECT id FROM accounts WHERE platform = 'qwenwork' AND deleted_at IS NULL ORDER BY id")]
    else:
        targets = [int(x) for x in account_ids]
    accounts = [qwen_tasks.preview(aid, opts or {}) for aid in targets]
    return envelope("qwen_tasks", runner.ACTION_NAMES["qwen_tasks"], accounts, platform="qwenwork",
                    expected_consumption="按会话账单回读实际消耗积分（flash 档通常 <1 积分 / 任务），从任务奖励中抵扣")


def preview_xhx(opts: dict | None = None, account_ids=None) -> dict:
    from . import xhx_tasks
    if account_ids is None:
        targets = [int(r["id"]) for r in db.all(
            "SELECT id FROM accounts WHERE platform = 'xiaohuanxiong' AND deleted_at IS NULL ORDER BY id")]
    else:
        targets = [int(x) for x in account_ids]
    accounts = [xhx_tasks.preview(aid, opts or {}) for aid in targets]
    return envelope("xhx_tasks", runner.ACTION_NAMES["xhx_tasks"], accounts, platform="xiaohuanxiong",
                    expected_consumption="每日积分不消耗积分；社区补签 / 转盘会使用账号当日次数，不产生积分消耗")
