"""任务动作的统一入口：run_action(account_id, action, opts)。

落地融合计划（docs/PLAN-github-fusion.md §3.2）的状态机和五条运行纪律：
  1. 先查后领     写请求前先查状态，已签 / 已领的不再发写请求（各适配器内部保证）；
  2. 回读确认     成功以领取后的回查或回读的余额为准，不以 HTTP 200 为准；
  3. 失败不硬重试  一次运行里每个账号每个动作只提交一次；"已提交未确认"的下一轮先查状态，
                 平台说还没签成才再提交；何时再试由 task_service 的补跑阶梯按 retry_after 决定；
  4. 冷却按账号   冷却时间记在那一个账号的动作记录上，不影响同任务的其他账号；
  5. 凭据只进不出  落库的 detail 按白名单裁剪，请求头和响应体不进库、不进日志。

每日幂等：action_records 以（账号, 日期, 动作, 目标）唯一。当天已有终态结果的直接返回、不再发请求；
非终态（冷却、失败）在补跑里重试，并原地更新同一条记录。签到仍走 checkin_records。
成长中心的"只查不做"不落记录：它只是查询，没有需要幂等的写操作，也不该挡住同一天之后的自动执行。
"""
from __future__ import annotations

import json
from datetime import datetime, time, timedelta

from .. import config, db
from ..adapters import registry
from ..adapters.base import (GROWTH_ITEMS, OK_RESULTS, SETTLED_RESULTS, TERMINAL_RESULTS, UNSUPPORTED,
                             WRITE_UNKNOWN_CODE, AdapterResult)
from ..adapters.factory import REAL_ADAPTERS
from . import channel_service, runlog
from . import checkin_service as cs
from . import growth_policy
from .locks import account_lock

ACCOUNT_ACTIONS = ("checkin", "reconcile", "balance_sync", "claim", "community_checkin", "growth", "lottery",
                    "qwen_tasks", "xhx_tasks")
GLOBAL_ACTIONS = ("expire_check",)
ACTION_NAMES = {"checkin": "签到", "reconcile": "巡检补签", "balance_sync": "刷新余额", "claim": "领任务奖励",
                "community_checkin": "社区打卡", "growth": "成长中心", "lottery": "抽奖",
                "qwen_tasks": "千问任务中心", "xhx_tasks": "小浣熊每日任务", "expire_check": "过期检查",
                "expiry_sync": "积分到期同步"}
ACTION_HINTS = {
    "checkin": "每日签到；当天已经签成的账号不会再发领取请求",
    "reconcile": "对还没签成的账号再走一遍签到，适合放在晚上兜底（签到本身幂等）",
    "balance_sync": "只读：回读平台余额、校准本地流水，并登记即将过期的积分",
    "claim": "领取已完成任务的奖励，不接新任务",
    "community_checkin": "小浣熊社区 21 天打卡挑战：同意规则、读日历、补签、领累计奖励和转盘抽奖；"
                         "每日打卡本身要在桌面端发送今日案例首轮生成",
    "growth": "按「通知与平台」里的逐项开关执行成长中心；任务里可以再指定子项",
    "lottery": "给该账号所在平台已启用的抽奖活动各抽一次",
    "qwen_tasks": "千问办公任务中心：用最便宜的模型档位做今天的任务（每日上限 3 个，只做净赚任务）",
    "xhx_tasks": "小浣熊每日任务：每日积分、社区 21 天打卡自动部分（补签 / 累计奖励 / 转盘）、新人任务与邀请进度核对、积分余额",
    "expire_check": "扫描即将过期的积分并按阈值去重通知（对全部账号生效，不看账号范围）",
}
# 当天算"了结"的结果：成功的终态，加上平台根本没有这个动作
DONE_RESULTS = (*OK_RESULTS, UNSUPPORTED, "skipped")
# 落库 detail 的白名单：适配器往 detail 里放了别的东西（比如整段响应）也不会进库
_DETAIL_KEYS = ("points", "actionable", "notes", "failures", "earlier", "prize", "campaigns", "today_checked_in",
                "today_credits", "edition", "expires_at", "expires_in_days", "gained_source",
                # 小浣熊社区打卡（community_checkin）：每次抽奖结果与当日状态落库，面板/记录都能查
                "draws", "draw_count", "nut_balance", "total_checkin_days", "launch_url", "today_case",
                # 通道：这次动作经的是哪条通道、从哪条回退过来的、留证截图
                "channel", "fallback_from", "fallback_failed", "screenshot", "client_account", "snapshot", "toast",
                # 千问任务中心：模型档位 / 消耗积分 / 会话（任务中心明细在 qwen_task_records 表）
                "model", "consumed_points", "session_id", "task_id", "reward_points",
                # 小浣熊每日任务：每日积分额度 / 今日是否已社区打卡（明细在 xhx_task_records 表）
                "daily_points", "today_checked_in",
                # Qoder 套餐判断（免费套餐不适用每日签到：已跳过时落 detail 供看板/日志核对）
                "plan", "checkin_eligible")
_LEDGER_SQL = ("INSERT INTO point_ledgers (account_id, ts, change, balance_after, reason, ref_id, note) "
               "VALUES (?,?,?,?,?,?,?)")
# 幂等写入 action_records：同一天同一 (账号, 动作, 目标) 只留一行。
# ON CONFLICT 命中时更新结果 / 耗时 / 时间戳，积分与写入次数取大值——同一次奖励不记两遍，
# 别的路径先写下的收益也不被抹掉。冲突目标里不能出现占位符：db 层的 owner 重写
# （db._write_owner_insert / db_scope._rewrite_insert）会拒绝「VALUES 之后还有占位符的 INSERT」。
_ACTION_RECORD_UPSERT_SQL = (
    "INSERT INTO action_records (account_id, checkin_date, action, target, result, gained_points, writes, "
    "attempts, code, detail_json, started_at, finished_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
    "ON CONFLICT(account_id, checkin_date, action, target) DO UPDATE SET "
    "result = excluded.result, code = excluded.code, detail_json = excluded.detail_json, "
    "finished_at = excluded.finished_at, "
    "gained_points = MAX(action_records.gained_points, excluded.gained_points), "
    "writes = MAX(action_records.writes, excluded.writes), "
    "attempts = MAX(action_records.attempts, excluded.attempts)")
_CAPABILITY = {"balance_sync": "balance", "reconcile": "checkin"}   # 动作名和适配器能力名不一致的在这里对应


def _unit(a, action: str, target: str = "", target_name: str = "", **fields) -> dict:
    unit = {"account_id": a["id"] if a else None, "alias": a["alias"] if a else "", "platform": a["platform"] if a else "",
            "action": action, "target": target,
            "target_name": target_name or GROWTH_ITEMS.get(target, {}).get("name", ACTION_NAMES.get(action, action)),
            "result": "failed", "gained_points": 0, "writes": 0, "attempts": 1, "code": "", "retry_after": 0,
            "checkin_after": "",
            "message": "", "skipped": False, "detail": {}}
    unit.update(fields)
    return unit


def _retry_seconds(res) -> int:
    """多久之后才值得再试：适配器给了就用它的；写请求额度用完的，等到第二天额度重置。"""
    if res.retry_after:
        return int(res.retry_after)
    if res.code == "write_cap":
        now = config.now()
        return int((datetime.combine(now.date() + timedelta(days=1), time.min) - now).total_seconds())
    return 0


def _unit_finish(unit: dict, res) -> dict:
    unit.update(result=res.result, gained_points=int(res.gained_points or 0), writes=int(res.writes or 0),
                code=str(res.code or ""), message=runlog.redact(res.message), retry_after=_retry_seconds(res),
                checkin_after=str(res.checkin_after or ""),
                detail={key: res.detail[key] for key in _DETAIL_KEYS if key in res.detail})
    return unit


def _from_record(a, row, skipped: bool = False) -> dict:
    detail = db.loads(row["detail_json"], {})
    return _unit(a, row["action"], row["target"], detail.get("name", ""), result=row["result"],
                 gained_points=row["gained_points"], writes=row["writes"], attempts=row["attempts"],
                 code=row["code"], retry_after=int(detail.get("retry_after") or 0),
                 checkin_after=str(detail.get("checkin_after") or ""),
                 message=detail.get("message", ""), skipped=skipped, detail=detail)


def _after(a, res) -> None:
    """动作结果的副作用：续期拿到的新凭据回写账号库；登录失效、账号受限如实标记并发告警。"""
    if res.detail.get("credential_update"):
        notes = cs.save_credential(a, res.detail["credential_update"])
        if notes:
            res.detail["snapshot"] = notes
    if res.result == "no_session" and not res.session_valid:
        cs.mark_status(a, "expired", res.message)
    elif res.result == "restricted":
        cs.mark_restricted(a["id"])


def _save(a, existing, todays: str, action: str, target: str, name: str, res, attempts: int, *, ledger: bool = True) -> None:
    """写入或原地更新当天那一条记录；有积分到账就记流水，带回读余额时按平台余额校准。"""
    detail = {key: res.detail[key] for key in _DETAIL_KEYS if res.detail.get(key) not in (None, [], "")}
    if existing:
        # 同一天多次运行：前几次的明细收进 earlier，别被最新一次盖掉
        old = db.loads(existing["detail_json"], {})
        earlier = [*(old.get("earlier") or []), *(old.get("notes") or [])]
        if earlier:
            detail["earlier"] = earlier[-12:]
    detail.update(message=runlog.redact(res.message), retry_after=_retry_seconds(res), name=name)
    if res.checkin_after:
        detail["checkin_after"] = res.checkin_after
    gained, writes = int(res.gained_points or 0), int(res.writes or 0)
    has_ledger, local = cs.last_known_points(a["id"])
    reported = res.points_after if res.points_after else None
    # 归属：动作记录 / 流水 / 到期条目都属于「账号属主」。调度线程、以及 owner=0 的老任务
    # 都没有可用作用域，直接写会落 owner_id=0（用户看不到，调度器却照跑）；这里按账号绑写作用域，
    # 口径同 checkin_service.account_write_scope（取不到归属时沿用当前作用域，不切 None）。
    with cs.account_write_scope(a), db.tx() as c:
        if ledger and not config.DRY_RUN:
            now = db.now()
            if gained > 0:
                ref = f"{action}:{a['id']}:{todays}:{target}:{attempts}"
                if not c.execute("SELECT 1 FROM point_ledgers WHERE ref_id = ?", (ref,)).fetchone():
                    c.execute(_LEDGER_SQL, (a["id"], now, gained, local + gained, action, ref,
                                            f"{registry.platform_name(a['platform'])} {name}"))
            if reported is not None and reported != local + gained:
                # 第一次拿到平台余额时只记基准（change 记 0），之后才记差值
                c.execute(_LEDGER_SQL, (a["id"], now, 0 if not has_ledger else reported - local - gained, reported,
                                        "adjust", f"adjust:{action}:{a['id']}:{todays}:{target}:{attempts}", "余额校准"))
            cs.register_expiry(c, a["id"], res.detail)
            if reported is not None:
                from . import credit_service as credits
                credits.snapshot(a["id"], reported, "reported", c=c)
        values = {"result": res.result,
                  "gained_points": (existing["gained_points"] if existing else 0) + gained,
                  "writes": (existing["writes"] if existing else 0) + writes,
                  "attempts": attempts, "code": str(res.code or ""),
                  # F95 补：notes / failures 这些明细也来自平台返回，整包脱敏后再落库
                  "detail_json": json.dumps(runlog.redact_deep(detail), ensure_ascii=False),
                  "finished_at": db.now()}
        # 幂等落库：同一天同一 (账号, 动作, 目标) 只留一行。
        # existing 是「本次运行开始前」的快照，可能已经过时——运行期间别的写入路径
        # （千问任务中心自己同步 action_records、迟到对账、凭据巡视）可能已经写过同一行。
        # 老缺陷就是这里无条件 INSERT，撞 UNIQUE(account_id, checkin_date, action, target)
        # → run-all 在账号收尾处 500，后面的账号一个都没轮到跑（2026-12-29 现场：#39 炸掉，#46 没跑）。
        # 现在先在事务里按唯一键查一次（事务持写锁，看到的就是最新状态）：
        #   查到 → 原地更新（结果 / 耗时 / 时间戳按本次，积分与写入次数取大值）；
        #   查不到 → 插入（带 ON CONFLICT 兜底，并发写入同样不会炸）。
        # 只处理同一行的重复写：其它异常照抛，不静默吞真实错误。
        row = c.execute("SELECT id, gained_points, writes, attempts, detail_json FROM action_records "
                        "WHERE account_id = ? AND checkin_date = ? AND action = ? AND target = ?",
                        (a["id"], todays, action, target)).fetchone()
        if row is not None:
            values["gained_points"] = max(int(values["gained_points"] or 0), int(row["gained_points"] or 0))
            values["writes"] = max(int(values["writes"] or 0), int(row["writes"] or 0))
            values["attempts"] = max(int(values["attempts"] or 0), int(row["attempts"] or 0))
            if existing is None:
                # 这一行是本次运行期间别处写的：把它的明细并进来（本次没有的键别丢）
                old = db.loads(row["detail_json"], {})
                merged = {**old, **detail}
                earlier = [*(old.get("earlier") or []), *(old.get("notes") or [])]
                if earlier:
                    merged["earlier"] = earlier[-12:]
                values["detail_json"] = json.dumps(runlog.redact_deep(merged), ensure_ascii=False)
            sets = ", ".join(f"{key} = ?" for key in values)
            c.execute(f"UPDATE action_records SET {sets} WHERE id = ?", (*values.values(), row["id"]))
        else:
            c.execute(_ACTION_RECORD_UPSERT_SQL,
                      (a["id"], todays, action, target, values["result"], values["gained_points"],
                       values["writes"], values["attempts"], values["code"], values["detail_json"],
                       db.now(), values["finished_at"]))
    if ledger and not config.DRY_RUN:
        # 有进账就多出一批会过期的积分：按平台规则补估算条目（只算这一个账号）
        from . import credit_service as credits
        with cs.account_write_scope(a):
            credits.apply_expiry_rules(a["id"])


def _store(a, existing, todays: str, action: str, target: str, name: str, res, *, ledger: bool = True) -> dict:
    """跑完一个每日幂等的动作：落记录并返回结果。当天已有记录时是第 attempts 次尝试。"""
    attempts = (existing["attempts"] or 1) + 1 if existing else 1
    _after(a, res)
    _save(a, existing, todays, action, target, name, res, attempts, ledger=ledger)
    return _unit_finish(_unit(a, action, target, name), res)


# ------------------------------------------------------------------ 对外入口
def run_action(account_id: int, action: str, opts: dict | None = None, *, only_pending: bool = False,
               force: bool = False) -> list[dict]:
    """对一个账号执行一个账号级动作，返回"账号 × 动作目标"粒度的结果列表（成长中心一个子项一条）。

    only_pending  补跑用：当天已经了结的直接返回，刷新余额成功过的也不再查；
    force         面板上手动执行用：不理会当天已有的结论再跑一遍（适配器内部仍然先查状态）。
    """
    if action not in ACCOUNT_ACTIONS:
        raise ValueError(f"不是账号级动作：{action}")
    opts = opts or {}
    a = cs.get_account(account_id)
    if not a:
        return [_unit(None, action, result="failed", code="no_account", message="账号不存在")]
    with account_lock(account_id):
        if action in ("checkin", "reconcile"):
            return [_checkin(a, action)]
        todays = config.today().isoformat()
        rows = {row["target"]: row for row in db.all(
            "SELECT * FROM action_records WHERE account_id = ? AND checkin_date = ? AND action = ?",
            (a["id"], todays, action))}
        if action == "balance_sync":
            return [_balance_sync(a, rows.get(""), todays, only_pending, opts)]
        if action == "lottery":
            return _lottery(a, opts, rows, todays, force)
        if action == "qwen_tasks":
            return _qwen_tasks(a, opts, rows, todays, force)
        if action == "xhx_tasks":
            return _xhx_tasks(a, opts, rows, todays, force)
        adapter = channel_service.build(a, dry_run=config.DRY_RUN)
        if not _capable(adapter, action):
            return [_unit(a, action, result=UNSUPPORTED, code="unsupported",
                          message=f"{adapter.platform_name} 没有「{ACTION_NAMES[action]}」，已跳过")]
        used = db.scalar("SELECT COALESCE(SUM(writes), 0) FROM action_records WHERE account_id = ? AND checkin_date = ?",
                         (a["id"], todays)) or 0
        budget = max(0, growth_policy.get()["daily_write_cap"] - int(used))
        if action == "claim":
            row = rows.get("")
            if row and row["result"] in SETTLED_RESULTS and not force:
                return [_from_record(a, row, skipped=True)]
            return [_store(a, row, todays, "claim", "", ACTION_NAMES["claim"], adapter.claim(budget))]
        if action == "community_checkin":
            row = rows.get("")
            if row and row["result"] in SETTLED_RESULTS and not force:
                return [_from_record(a, row, skipped=True)]
            # 社区打卡的奖励是抽奖次数 / 坚果 / 券，不进办公账户积分流水（ledger=False）
            return [_store(a, row, todays, "community_checkin", "", ACTION_NAMES["community_checkin"],
                           adapter.community_checkin(budget), ledger=False)]
        return _growth(a, adapter, opts, rows, todays, budget, force)


def _capable(adapter, action: str) -> bool:
    return _CAPABILITY.get(action, action) in adapter.capabilities


def _checkin(a, action: str) -> dict:
    """签到和巡检补签都走 run_checkin：它本来就是幂等的（当天有终态就不再发请求）。"""
    todays = config.today().isoformat()
    before = db.one("SELECT result FROM checkin_records WHERE account_id = ? AND checkin_date = ?", (a["id"], todays))
    unit = {**cs.run_checkin(a["id"]), "action": action, "target": "", "target_name": ACTION_NAMES[action],
            "writes": 0, "skipped": bool(before and before["result"] in TERMINAL_RESULTS), "detail": {}}
    return unit


def _balance_sync(a, row, todays: str, only_pending: bool, opts: dict | None = None) -> dict:
    """只读回读余额：平台余额和本地记录不一致（在别处消费过）就补一条校准流水，并登记即将过期的积分。

    余额同步成功后再做一次到期同步：WorkBuddy 额外拉逐包接口（带自动同步节流），其它平台在
    _save 里已登记平台上报的到期日，这里只记节流时间；opts.expiry=false（保活巡游模板）跳过逐包。
    """
    if only_pending and row and row["result"] == "ok":
        return _from_record(a, row, skipped=True)
    adapter = channel_service.build(a, dry_run=config.DRY_RUN)
    if not _capable(adapter, "balance_sync"):
        return _unit(a, "balance_sync", result=UNSUPPORTED, code="unsupported",
                     message=f"{adapter.platform_name} 没有余额接口，按本地流水记账")
    res = adapter.balance()
    unit = _store(a, row, todays, "balance_sync", "", ACTION_NAMES["balance_sync"], res)
    _heal_unknown_points_after(a, res)
    _expiry_sync_after_balance(a, unit, opts)
    return unit


def _heal_unknown_points_after(a, res) -> None:
    """刷新余额读到真值后，把当天那条「签到后余额未知」的签到记录补记成平台真值。

    2026-12-26 取证：#38 / #48 显示「未知」不是余额接口坏（直连 HTTP 200，摘要里 6240.561 / 15869.831），
    而是 00:32 那批老版本记录没取过余额、又写成占位 0；签到记录是终态、当天不会再重跑，
    所以除了这条读余额的路，没有别的地方能把它改正。补记只填空缺、不覆盖已知值，
    失败只记日志——刷新余额本身的结论不受影响。
    """
    if res.result != "ok":
        return
    points = res.points_after if res.points_after is not None else (res.detail or {}).get("points")
    try:
        cs.backfill_points_after(a["id"], points, "balance_api")
    except Exception as e:                              # noqa: BLE001 - 补记是附加动作，失败不影响余额结论
        runlog.exception("task", f"补记签到后余额失败：{type(e).__name__}: {e}")


def _expiry_sync_after_balance(a, unit: dict, opts: dict | None = None) -> None:
    """balance_sync 末尾的到期同步：失败只记 action_records，绝不让余额 / 签到主流程变成失败。"""
    if isinstance(opts, dict) and opts.get("expiry") is False:
        return
    if unit.get("skipped") or unit.get("result") not in OK_RESULTS:
        return
    from . import credit_service as credits
    try:
        if a["platform"] == "workbuddy":
            credits.sync_expiries([a["id"]], auto=True, only_workbuddy=True, record_failures=True)
        else:
            credits.mark_expiry_synced(a["id"])
    except Exception as e:                              # noqa: BLE001 - 失败隔离
        credits.record_expiry_sync_failure(a["id"], {
            "ok": False, "result": "failed", "code": "exception", "error": f"{type(e).__name__}: {e}"})
        runlog.exception("task", "积分到期同步出错；不影响余额刷新与签到")


def _lottery(a, opts: dict, rows: dict, todays: str, force: bool) -> list[dict]:
    """定时抽奖：给该账号所在平台每个启用中的抽奖活动各抽一次（每天每个活动一次）。

    lotteries 是全平台共享配置（已移出 OWNED_TABLES），按平台查启用中的活动对所有用户一致。
    """
    wanted = opts.get("lottery_id")
    if wanted is not None:
        found = db.one("SELECT * FROM lotteries WHERE id = ?", (int(wanted),))
        lotteries = [found] if found else []
    else:
        lotteries = db.all("SELECT * FROM lotteries WHERE platform = ? AND enabled = 1 ORDER BY id", (a["platform"],))
    if not lotteries:
        return [_unit(a, "lottery", result="inactive", message="这个平台没有启用中的抽奖活动")]
    units = []
    for lot in lotteries:
        target, name = str(lot["id"]), f"{lot['name']}（#{lot['id']}）"
        row = rows.get(target)
        if row and row["result"] in SETTLED_RESULTS and not force:
            units.append(_from_record(a, row, skipped=True))
            continue
        if row and not force and row["result"] == "failed" and str(row["code"] or "") == WRITE_UNKNOWN_CODE:
            # 抽奖写请求发出去了但没拿到可确认结果（超时 / 5xx）：可能已经抽掉了，免费次数不能
            # 耗在重试上。沿用 NO_RETRY_CODES 的口径——当天不再自动重发，记录原样保留。
            units.append(_from_record(a, row, skipped=True))
            continue
        r = cs.run_lottery(a["id"], lot)
        if r.get("ok"):
            res = AdapterResult(result="ok", gained_points=int(r["won_points"] or 0) - int(r["cost_points"] or 0),
                                message=r["message"], detail={"prize": r["prize"]})
        elif r.get("result") == "no_entry":
            res = AdapterResult(result=UNSUPPORTED, code="no_entry", message=r["message"])
        elif r.get("result") in ("already", "inactive", "dry_run", "cooldown", "no_session", "restricted",
                                 "channel_blocked"):
            res = AdapterResult(result=r["result"], code=str(r.get("code") or ""), message=r.get("message", ""))
        elif r.get("message") == "积分不足":
            res = AdapterResult(result="inactive", code="no_points", message="积分不足，没有抽奖")
        else:
            res = AdapterResult(result="failed", message=r.get("message", ""))
        # 抽奖的积分流水由 run_lottery 自己记，这里只记动作记录
        units.append(_store(a, row, todays, "lottery", target, name, res, ledger=False))
    return units


def _qwen_tasks(a, opts: dict, rows: dict, todays: str, force: bool) -> list[dict]:
    """千问办公任务中心：每个任务一条结果，积分流水和任务明细由 qwen_tasks 服务自己落库（ledger=False）。"""
    if a["platform"] != "qwenwork":
        return [_unit(a, "qwen_tasks", result=UNSUPPORTED, code="unsupported",
                      message="千问办公任务中心只支持千问办公（qwenwork）账号")]
    from . import qwen_tasks
    units = []
    for item in qwen_tasks.run_account(a["id"], opts):
        target = item.get("target") or ""
        row = rows.get(target) if target else None
        if row and row["result"] in SETTLED_RESULTS and not force:
            units.append(_from_record(a, row, skipped=True))
            continue
        res = AdapterResult(result=item.get("result", "failed"), gained_points=int(item.get("gained_points") or 0),
                            message=item.get("message", ""), code=str(item.get("code") or ""),
                            detail=dict(item.get("detail") or {}))
        if res.result == "no_session":
            res.session_valid = False
        units.append(_store(a, row, todays, "qwen_tasks", target, item.get("target_name") or ACTION_NAMES["qwen_tasks"],
                            res, ledger=False))
    return units


def _growth(a, adapter, opts: dict, rows: dict, todays: str, budget: int, force: bool) -> list[dict]:
    named = growth_policy.modes(opts.get("items"))     # 任务点名的子项；不点名就按全局设置里没关的全部
    plan = {key: mode for key, mode in named.items() if mode != "off"} if named else \
        {key: mode for key, mode in growth_policy.get()["items"].items() if mode != "off"}
    units: dict[str, dict] = {}
    live = []
    for key, mode in plan.items():
        row = rows.get(key)
        if mode != "inspect" and row and row["result"] in SETTLED_RESULTS and not force:
            units[key] = _from_record(a, row, skipped=True)
        else:
            live.append((key, row))
    if live:
        results = adapter.growth({key: plan[key] for key, _ in live}, budget)
        for key, row in live:
            name = GROWTH_ITEMS[key]["name"]
            res = results.get(key) or AdapterResult(result="failed", code="no_result",
                                                    message=f"适配器没有返回「{name}」的结果")
            if plan[key] == "inspect":
                _after(a, res)
                units[key] = _unit_finish(_unit(a, "growth", key, name), res)
            else:
                units[key] = _store(a, row, todays, "growth", key, name, res)
    return [units[key] for key in plan]


def _xhx_tasks(a, opts: dict, rows: dict, todays: str, force: bool) -> list[dict]:
    """小浣熊每日任务：每项任务一条结果，明细由 xhx_tasks 服务落到 xhx_task_records。

    签到记录与积分流水也由 xhx_tasks 服务自己同步（ledger=False），避免 runner 再记一笔 xhx_tasks 流水。
    """
    if a["platform"] != "xiaohuanxiong":
        return [_unit(a, "xhx_tasks", result=UNSUPPORTED, code="unsupported",
                      message="小浣熊每日任务只支持办公小浣熊（xiaohuanxiong）账号")]
    from . import xhx_tasks
    units = []
    for item in xhx_tasks.run_account(a["id"], opts, force=force):
        target = item.get("target") or ""
        row = rows.get(target) if target else None
        if row and row["result"] in SETTLED_RESULTS and not force:
            units.append(_from_record(a, row, skipped=True))
            continue
        # retry_after 透传：客户端动作的瞬时失败要能被补跑阶梯排到下一个时间点
        res = AdapterResult(result=item.get("result", "failed"), gained_points=int(item.get("gained_points") or 0),
                            message=item.get("message", ""), code=str(item.get("code") or ""),
                            retry_after=int(item.get("retry_after") or 0),
                            detail=dict(item.get("detail") or {}))
        if res.result == "no_session":
            res.session_valid = False
        units.append(_store(a, row, todays, "xhx_tasks", target,
                            item.get("target_name") or ACTION_NAMES["xhx_tasks"], res, ledger=False))
    return units


# ------------------------------------------------------------------ 目录与校验
# 不由适配器决定能不能做的动作：抽奖看的是该平台有没有启用中的活动，过期检查对全部账号生效
UNGATED_ACTIONS = ("lottery", "qwen_tasks", "xhx_tasks", *GLOBAL_ACTIONS)


def _supported_actions() -> dict[str, tuple]:
    """每个平台支持哪些动作：内置适配器看类属性，自定义平台看模板里配了哪些步骤。

    自定义平台只算当前请求看得到的（普通用户只算自己的）：进程级目录里有所有 owner 的平台，
    动作目录不能把别人的平台名列给普通用户。
    """
    from . import custom_service
    out = {platform: tuple(cls.capabilities) for platform, cls in REAL_ADAPTERS.items()}
    for platform, meta in custom_service.visible_entries().items():
        out[platform] = tuple(meta.get("capabilities") or ())
    return out


def catalog() -> dict:
    """动作目录和成长中心设置：面板的任务编辑器、成长中心设置据此渲染。

    platforms  接入了这个动作的已实装平台；None 表示不看适配器（见 UNGATED_ACTIONS），哪个平台都能选。
    """
    supported = _supported_actions()
    actions = [{"key": key, "name": ACTION_NAMES[key], "hint": ACTION_HINTS[key],
                "scope": "global" if key in GLOBAL_ACTIONS else "account",
                "platforms": None if key in UNGATED_ACTIONS else
                sorted(platform for platform, caps in supported.items()
                       if _CAPABILITY.get(key, key) in caps)}
               for key in (*ACCOUNT_ACTIONS, *GLOBAL_ACTIONS)]
    return {"actions": actions, "growth": growth_policy.public()}


def check_action_options(action: str, opts) -> None:
    """校验任务里一个动作带的选项；不合法时抛 ValueError。"""
    if opts is None:
        return
    if not isinstance(opts, dict):
        raise ValueError("动作的 options 必须是对象")
    allowed = {"growth": {"items"}, "lottery": {"lottery_id"}, "balance_sync": {"expiry"},
               "qwen_tasks": {"max_tasks", "min_reward", "mode", "consume_cap"},
               "xhx_tasks": {"tasks"}}.get(action, set())
    unknown = set(opts) - allowed
    if unknown:
        raise ValueError(f"「{ACTION_NAMES.get(action, action)}」不认识这些选项：{'、'.join(sorted(unknown))}")
    if action == "balance_sync" and "expiry" in opts and not isinstance(opts["expiry"], bool):
        raise ValueError("balance_sync 的 expiry 选项要是 true 或 false")
    if action == "growth" and opts:
        growth_policy.modes(opts.get("items"))
    if action == "lottery" and "lottery_id" in opts:
        value = opts["lottery_id"]
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError("lottery_id 必须是正整数")
    if action == "xhx_tasks" and "tasks" in opts:
        from . import xhx_tasks
        try:
            xhx_tasks.select_keys(opts.get("tasks"))
        except ValueError as e:
            raise ValueError(str(e)) from None
    if action == "qwen_tasks":
        if "max_tasks" in opts:
            value = opts["max_tasks"]
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 10:
                raise ValueError("max_tasks 要是 1–10 的整数")
        if "min_reward" in opts:
            value = opts["min_reward"]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError("min_reward 要是不小于 0 的整数")
        if "mode" in opts and (not isinstance(opts["mode"], str) or not opts["mode"].strip()):
            raise ValueError("mode 要是非空的模型档位名（如 flash）")
        if "consume_cap" in opts:
            value = opts["consume_cap"]
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or value != value or value in (float("inf"), float("-inf")) or value < 0):
                raise ValueError("consume_cap 必须是不小于 0 的数字（0 = 不限；单位：积分 / 账号 / 天）")
