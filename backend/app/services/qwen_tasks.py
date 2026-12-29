"""千问办公（QwenWork）任务中心：每日任务自动完成 + 积分收支记录。

规则与接口（2026-12-23 在本机已登录账号 150qianwenwork 上抓包核对，国内版 qwenwork.cn）：
  - 任务中心入口：左下角头像 → 任务中心（面板 https://qwenwork.cn/app/notifications）；
  - 每天最多做 3 个任务，每个 +30 积分（官方帮助中心《任务中心》+ 规则接口 OFFICE_DAILY_PER_USER
    params.limit=3、progress.used 是今天已用次数）；每天 0 点（北京时间）刷新，做完自动发分；
  - 每个任务是 EXECUTION 类型：带着 task_id 发起一个会话（POST /api/chat-sessions），会话跑完平台就
    把任务标成 COMPLETED 并发分；
  - 模型档位 GET /api/chat-modes → qwork 列表：flash（标准）price_factor=0.1 且是默认档，是最便宜的
    一档（qwen3.8-flash / ling-3.1-flash / deepseek-flash 同为 0.1；pro=1、qwen4-max=1.6、
    qwen3.8-max-preview=1.8）。这里固定用最低价档位（可以在任务选项 mode 里改）；
  - 消耗积分按会话回合账单算：GET /user/billings/sessions/{sid}/turns/{turn}/details →
    transaction_amount（负数，2026-12-18 那次的 flash 会话只扣了 0.3879 积分）；
  - 余额：GET /user/v2/quota → remaining。

账号凭据：与网关共用同一枚 Bearer 令牌（从本机千问办公客户端 auth-v2.dat 导入 / 自动跟随）。
只做净赚任务：奖励积分 < 最低门槛（默认 >0）或不是 POINTS 奖励（抽奖券等）的任务默认跳过；
累计今天已做满 3 个就不再发会话。国际版目前没有核对过任务中心，返回 unsupported 不动手。
"""
from __future__ import annotations

import json
import os
import time
from datetime import timedelta

from .. import config, db, security
from ..adapters.base import UNSUPPORTED
from ..adapters.credentials import CredentialError
from . import channel_service, runlog
from . import checkin_service as cs

_sleep = time.sleep
POLL_SECONDS = 3.0          # 轮询会话事件间隔
RUN_TIMEOUT = 300.0         # 单个任务最长等待秒数
REWARD_WAIT = 45.0          # 会话结束后等平台标完成 / 发分的时间
REWARD_POLL = 5.0
RECONCILE_DAYS = 7          # 每次运行回扫最近 N 天的 failed / pending 记录做迟到对账
MAX_TASKS = 3
DEFAULT_MODE = "flash"
# 消耗闸（2026-12-26）：按本机实测 flash 档单任务消耗 0.39~1.88 积分，取 0.4 作为预估基线；
# 预计消耗 >= 奖励时判定不划算，默认不执行（可在任务选项里放宽）。每日消耗上限默认 5 积分 / 账号 / 天
# （3 个任务 × ~1.7 积分最坏情况也能兜住），可用任务选项 consume_cap 或环境变量 AICTRL_QWEN_CONSUME_CAP 覆盖，0 = 不限。
EXPECTED_CONSUME_PER_TASK = 0.4
DEFAULT_DAILY_CONSUME_CAP = 5.0
_UNPROFITABLE_RATIO = 1.0          # 预计消耗 >= 奖励 × 1.0 → 不划算，默认不执行
_WARN_RATIO = 0.5                  # 预计消耗 >= 奖励 × 0.5 → 预览里提示接近奖励
PROMPT_SUFFIX = "\n\n请直接完成任务并给出精简结果（300 字以内），不要向我提问、不要等待确认。"
_LEDGER_SQL = ("INSERT INTO point_ledgers (account_id, ts, change, balance_after, reason, ref_id, note) "
               "VALUES (?,?,?,?,?,?,?)")
# 幂等写入 action_records：同一天同一 (账号, 动作, 目标) 只留一行，重复写更新结果 / 耗时 / 时间戳。
# 冲突目标与 SET 里不能用占位符：db 层的 owner 重写会拒绝「VALUES 之后还有占位符的 INSERT」。
_ACTION_RECORD_UPSERT_SQL = (
    "INSERT INTO action_records (account_id, checkin_date, action, target, result, gained_points, writes, "
    "attempts, code, detail_json, started_at, finished_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
    "ON CONFLICT(account_id, checkin_date, action, target) DO UPDATE SET "
    "result = excluded.result, gained_points = excluded.gained_points, code = excluded.code, "
    "detail_json = excluded.detail_json, finished_at = excluded.finished_at")
# 归属：本常量只在 _write_ledger 里使用，那里已用 cs.account_write_scope 逐账号绑定作用域，
# 所以千问任务的流水不会落 owner_id=0（探针实测：调度线程调用同样归账号属主）。


# ------------------------------------------------------------------ 小工具
def _num(value):
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _data(reply) -> dict:
    body = reply.dict
    data = body.get("data")
    return data if isinstance(data, dict) else body


def _unit(base: dict, **fields) -> dict:
    unit = {"target": "", "target_name": "", "result": "failed", "gained_points": 0,
            "writes": 0, "attempts": 1, "code": "", "retry_after": 0, "checkin_after": "",
            "message": "", "skipped": False, "detail": {}}
    unit.update(base)
    unit.update(fields)
    return unit


def task_points(task: dict) -> int:
    """任务奖励的积分数量：优先 benefits 里的 POINTS，其次 completion_rewards.points。"""
    for benefit in task.get("benefits") or []:
        if isinstance(benefit, dict) and str(benefit.get("benefit_type") or "").upper() == "POINTS":
            value = _num(benefit.get("quantity"))
            if value is not None:
                return int(round(value))
    rewards = task.get("completion_rewards")
    if isinstance(rewards, dict) and _num(rewards.get("points")) is not None:
        return int(round(_num(rewards.get("points")) or 0))
    return 0


def _platform_ok(task: dict, platform: str = "web") -> bool:
    extra = task.get("extra") if isinstance(task.get("extra"), dict) else {}
    allowed = extra.get("allowed_platforms")
    if not allowed:
        return True
    return isinstance(allowed, list) and (not allowed or platform in allowed)


_MEDIA_WORDS = ("图片", "音乐", "视频", "海报", "封面", "PPT", "演示")
_AUTOMATION_WORDS = ("定时", "自动任务", "自动提醒", "群聊", "待办", "连接器", "监控")
_ARTIFACT_WORDS = ("网页", "表格", "PDF", "文档", "思维导图", "看板", "文件", "Excel", "Word")


def cost_rank(task: dict) -> int:
    """完成成本的粗排：0 纯文本（最省积分）→ 1 带 @[skill] 引用 → 2 要出文件/网页 → 3 图片音乐视频 / 定时自动化。
    用户要求用最便宜的模型档位、尽量少消耗积分，所以纯文本任务排在最前面。"""
    text = " ".join(str(task.get(k) or "") for k in ("name", "description", "prompt"))
    if any(w in text for w in _MEDIA_WORDS) or any(w in text for w in _AUTOMATION_WORDS):
        return 3
    if any(w in text for w in _ARTIFACT_WORDS):
        return 2
    if "@[" in str(task.get("prompt") or ""):
        return 1
    return 0


def selectable(task: dict, min_reward: int = 1, platform: str = "web") -> bool:
    if not isinstance(task, dict):
        return False
    if str(task.get("task_status") or "ENABLED").upper() != "ENABLED":
        return False
    if str(task.get("status") or "").upper() == "COMPLETED":
        return False
    if task.get("can_execute") is False:
        return False
    if str(task.get("task_type") or "EXECUTION").upper() != "EXECUTION":
        return False
    if not _platform_ok(task, platform):
        return False
    return task_points(task) >= max(1, int(min_reward or 1))


def select_tasks(tasks: list, limit: int, min_reward: int = 1, platform: str = "web") -> list:
    """挑今天要做的任务：先挑完成成本最低的（纯文本优先），同成本按优先级，最多 limit 个。"""
    pool = [t for t in tasks if selectable(t, min_reward, platform)]
    pool.sort(key=lambda t: (cost_rank(t), int(t.get("priority") or 999)))
    return pool[:max(0, int(limit))]


def build_prompt(task: dict) -> str:
    """任务自带的提示词 + 一句「直接完成别反问」：省掉一轮追问，少消耗积分。"""
    prompt = str(task.get("prompt") or task.get("description") or task.get("name") or "").strip()
    return (prompt or str(task.get("name") or "完成任务")) + PROMPT_SUFFIX


# ------------------------------------------------------------------ 落库
def save_record(account_id: int, run_date: str, task_id: str, **fields) -> int:
    """按（账号, 日期, 任务）写一条任务中心记录；已存在就地更新。"""
    # 管理员（owner=None）代操作 / 后台线程触发时，记录归属必须跟着账号属主，不能落管理员或 0
    with cs.account_write_scope(account_id):
        # 只对 message 做脱敏：session_id / turn_id / 任务名要留给面板显示与排查
        clean = {k: (runlog.redact(v) if isinstance(v, str) and k == "message" else v) for k, v in fields.items()}
        now = db.now()
        row = db.one("SELECT id FROM qwen_task_records WHERE account_id = ? AND run_date = ? AND task_id = ?",
                     (account_id, run_date, task_id))
        if row:
            clean["updated_at"] = now
            db.update("qwen_task_records", row["id"], clean)
            return int(row["id"])
        record = {"account_id": account_id, "run_date": run_date, "task_id": task_id,
                  "started_at": now, "created_at": now, "updated_at": now}
        record.update(clean)
        return int(db.insert("qwen_task_records", record))


def _write_ledger(account_id: int, run_date: str, task_id: str, net: float, balance_after=None,
                  *, note: str | None = None, ts: str | None = None) -> None:
    """按（账号, 日期, 任务）幂等写一条 task 流水：净额保留 4 位小数、可为负（失败 / 消耗 > 奖励）。

    同一 ref 已存在时用「最新净额」原地更新（对账把 pending/failed 补成 done 时净额会从 -consumed 变成 reward-consumed），
    不新增第二条，重复调用不叠加。balance_after 有平台读数用读数，否则沿用本地累计 + 净额。
    """
    if config.DRY_RUN:
        return
    ref = f"qwen_tasks:{account_id}:{run_date}:{task_id}"
    net = round(float(net or 0), 4)
    # 原生 INSERT 不受 db.insert 的 write_owner 保护：管理员 / 后台触发时会落到 owner_id=0，
    # 这里按账号属主绑定作用域，流水才出现在用户自己的面板里
    with cs.account_write_scope(account_id):
        existing = db.one("SELECT * FROM point_ledgers WHERE ref_id = ?", (ref,))
        local = cs.last_known_points(account_id)[1]
        if existing is None:
            delta = net
            after = round(balance_after, 4) if balance_after is not None else round(local + delta, 4)
            db.execute(_LEDGER_SQL, (account_id, ts or db.now(), delta, after, "task", ref,
                                     note or f"千问办公任务中心 任务 {task_id}"))
        elif round(float(existing["change"] or 0), 4) != net:
            # 对账补记：同一 ref 更新净额。若本行不是流水链最后一条，保持原 balance_after 不改链：
            # 拿「当前最新余额」重算历史行会写出与相邻行不连贯的假余额（2026-12-26 #46 补记踩到）。
            if balance_after is not None:
                after = round(balance_after, 4)
            else:
                tail = db.one("SELECT id FROM point_ledgers WHERE account_id = ? ORDER BY id DESC LIMIT 1",
                              (account_id,))
                if tail is not None and int(tail["id"]) != int(existing["id"]):
                    after = existing["balance_after"]
                else:
                    after = round(local - float(existing["change"] or 0) + net, 4)
            # ts 保持原始执行时刻：补记只改金额与口径，不能把历史流水的时间改写成补记时刻
            if note:
                db.execute("UPDATE point_ledgers SET change = ?, balance_after = ?, note = ? WHERE id = ?",
                           (net, after, note, existing["id"]))
            else:
                db.execute("UPDATE point_ledgers SET change = ?, balance_after = ? WHERE id = ?",
                           (net, after, existing["id"]))
        try:
            from . import credit_service as credits
            credits.apply_expiry_rules(account_id)
        except Exception:
            pass


def _write_ledger_safe(account_id: int, run_date: str, task_id: str, net: float, balance_after=None,
                       *, note: str | None = None, ts: str | None = None) -> bool:
    """写流水失败的容错包装：不让异常把 run_account 主流程炸掉而丢掉 task 记录，留给对账兜底。"""
    try:
        _write_ledger(account_id, run_date, task_id, net, balance_after, note=note, ts=ts)
        return True
    except Exception as e:                              # noqa: BLE001
        runlog.warn("task", f"千问任务 {task_id} 写积分流水异常，留待消耗对账兜底：{type(e).__name__}: {e}")
        return False


def _sync_action_record(account_id: int, run_date: str, task_id: str, *, status: str, name: str = "",
                        reward: int = 0, consumed: float = 0.0, net: float | None = None,
                        model: str = "", session_id: str = "", message: str = "",
                        reconciled: bool = False) -> None:
    """把任务结果同步进 action_records（action='qwen_tasks', target=task_id），与任务记录 / 流水同口径且幂等。

    runner._qwen_tasks 用 force=True 重跑时不会先读旧 action_records，所以这里按 (账号, 日期, 动作, 目标)
    就地 upsert：done → result=ok、gained_points=reward；failed / pending → result=failed、gained_points=0；
    消耗与净额写进 detail（consumed_points / reward_points / net_points / reconciled）。
    """
    if config.DRY_RUN:
        return
    consumed = round(float(consumed or 0), 4)
    reward = int(reward or 0)
    if net is None:
        net = round((reward if status == "done" else 0) - consumed, 4)
    result = "ok" if status == "done" else ("inactive" if status == "skipped" else "failed")
    code = "" if status == "done" else ("not_confirmed" if status == "pending" else
                                        ("session_failed" if status == "failed" else ""))
    detail = {"name": name or task_id, "model": model, "message": runlog.redact(message),
              "reward_points": reward, "consumed_points": consumed, "net_points": round(net, 4),
              "task_id": task_id, "retry_after": 0}
    if session_id:
        detail["session_id"] = session_id
    if reconciled:
        detail["reconciled"] = True
    clean = json.dumps(runlog.redact_deep(detail), ensure_ascii=False)
    with cs.account_write_scope(account_id):
        # 幂等 upsert：同一天同一 (账号, 动作, 目标) 只留一行，重复同步只更新结果 / 耗时 / 时间戳。
        # runner 收尾也会写这一行（services/runner.py::_save），两边撞唯一键是 2026-12-29 那次
        # run-all 500 的根因，这里用 ON CONFLICT 收口。
        db.execute(_ACTION_RECORD_UPSERT_SQL,
                   (account_id, run_date, "qwen_tasks", task_id, result, reward if status == "done" else 0,
                    0, 1, code, clean, db.now(), db.now()))


def _consume_cap(opts: dict | None = None) -> float:
    """每日消耗上限（积分 / 账号 / 天）：任务选项 consume_cap > 环境变量 > 默认 5.0；0 = 不限。"""
    opts = opts or {}
    value = opts.get("consume_cap")
    if value is None:
        raw = (os.environ.get("AICTRL_QWEN_CONSUME_CAP") or "").strip()
        try:
            value = float(raw) if raw else DEFAULT_DAILY_CONSUME_CAP
        except ValueError:
            value = DEFAULT_DAILY_CONSUME_CAP
    try:
        cap = float(value)
    except (TypeError, ValueError):
        cap = DEFAULT_DAILY_CONSUME_CAP
    return max(0.0, round(cap, 4))


def _consumed_today(account_id: int, run_date: str) -> float:
    """账号当天已消耗的积分：优先按 qwen_task_records 的 consumed_points 汇总（与面板同口径），
    并补上流水里同一天 reason='task' 的负净额中超出记录消耗的部分（例如人工回填的消耗）。"""
    rec_consumed = db.scalar("SELECT COALESCE(SUM(consumed_points), 0) FROM qwen_task_records "
                             "WHERE account_id = ? AND run_date = ?", (account_id, run_date)) or 0
    led_spent = db.scalar("SELECT COALESCE(SUM(CASE WHEN change < 0 THEN -change ELSE 0 END), 0) "
                          "FROM point_ledgers WHERE account_id = ? AND substr(ts, 1, 10) = ? "
                          "AND reason = 'task'", (account_id, run_date)) or 0
    return round(max(float(rec_consumed or 0), float(led_spent or 0)), 4)


def _expected_consumption(reward: int, mode: str = DEFAULT_MODE) -> float:
    """预计单任务消耗：flash 档按基线 0.4 积分；更高价档位（pro / max 等）按价格系数放大。"""
    factor = 1.0
    if mode and str(mode).lower() not in ("flash", "standard", ""):
        factor = 3.0 if str(mode).lower() == "pro" else 5.0
    return round(EXPECTED_CONSUME_PER_TASK * factor, 4)


# ------------------------------------------------------------------ 平台读取
def _daily_progress(adapter) -> tuple[int, int | None, str]:
    """(每日上限, 今天已用次数, 规则 id)。拿不到规则时退回默认 3 / None。"""
    reply = adapter.task_center_rules()
    if not reply.ok:
        return MAX_TASKS, None, ""
    items = reply.dict.get("items")
    if not isinstance(items, list) or not items:
        return MAX_TASKS, None, ""
    rule = next((it for it in items if isinstance(it, dict) and it.get("rule_type") == "OFFICE_DAILY_PER_USER"),
                items[0] if isinstance(items[0], dict) else None)
    if not isinstance(rule, dict):
        return MAX_TASKS, None, ""
    limit, used = MAX_TASKS, None
    params = rule.get("params") if isinstance(rule.get("params"), dict) else {}
    progress = rule.get("progress") if isinstance(rule.get("progress"), dict) else {}
    if _num(params.get("limit")) is not None:
        limit = int(_num(params.get("limit")))
    if _num(progress.get("used")) is not None:
        used = int(_num(progress.get("used")))
    rule_id = str(rule.get("rule_id") or "")
    if rule_id:
        detail = adapter.task_center_rule(rule_id)
        if detail.ok:
            body = _data(detail)
            params = body.get("params") if isinstance(body.get("params"), dict) else params
            progress = body.get("progress") if isinstance(body.get("progress"), dict) else progress
            if _num(params.get("limit")) is not None:
                limit = int(_num(params.get("limit")))
            if _num(progress.get("used")) is not None:
                used = int(_num(progress.get("used")))
    return limit, used, rule_id


def pick_mode(adapter, requested: str | None = None) -> str:
    """最便宜的可用模型档位：按 price_factor 升序（同价优先默认档），默认 flash。"""
    if requested:
        return str(requested)
    try:
        reply = adapter.task_center_modes()
        if reply.ok:
            modes = reply.dict.get("qwork")
            if isinstance(modes, list) and modes:
                usable = [m for m in modes if isinstance(m, dict) and m.get("enable") is not False
                          and isinstance(m.get("key"), str)]
                if usable:
                    usable.sort(key=lambda m: (float(m.get("price_factor") if _num(m.get("price_factor")) is not None
                                                     else 99.0), 0 if m.get("is_default") else 1))
                    return usable[0]["key"]
    except Exception:
        pass
    return DEFAULT_MODE


def _quota(adapter):
    try:
        reply = adapter.task_center_quota()
        if reply.ok:
            return _num(_data(reply).get("remaining"))
    except Exception:
        pass
    return None


def _session_finished(adapter, session_id: str) -> tuple[bool, str, str]:
    """(是否跑完, turn_id, 说明)：事件流里出现 result / prompt_response 就算这一回合结束。"""
    turn_id = ""
    try:
        info = adapter.task_center_session(session_id)
        if info.ok:
            body = info.dict
            extra = body.get("extra_data") if isinstance(body.get("extra_data"), dict) else {}
            prompts = extra.get("prompts") if isinstance(extra.get("prompts"), list) else []
            for prompt in prompts:
                meta = prompt.get("meta") if isinstance(prompt, dict) and isinstance(prompt.get("meta"), dict) else {}
                if meta.get("turnId"):
                    turn_id = str(meta["turnId"])
            if not turn_id and body.get("first_turn_id"):
                turn_id = str(body["first_turn_id"])
    except Exception:
        pass
    try:
        events = adapter.task_center_events(session_id)
        if events.ok:
            items = events.dict.get("items")
            for item in items if isinstance(items, list) else []:
                if not isinstance(item, dict):
                    continue
                method = str(item.get("method") or item.get("sub_type") or "")
                if item.get("type") == "result" and method in ("prompt_response", ""):
                    return True, turn_id, ""
                if item.get("type") == "error":
                    return True, turn_id, str(method or "会话执行出错")
    except Exception:
        pass
    return False, turn_id, ""


def _wait_session(adapter, session_id: str, timeout: float = RUN_TIMEOUT) -> tuple[bool, str, str]:
    waited = 0.0
    while True:
        done, turn_id, error = _session_finished(adapter, session_id)
        if done:
            return (not error), turn_id, error
        if waited >= timeout:
            return False, turn_id, f"等待会话结束超时（{int(timeout)} 秒）"
        _sleep(POLL_SECONDS)
        waited += POLL_SECONDS


def _consumed(adapter, session_id: str, turn_id: str) -> float:
    if not session_id or not turn_id:
        return 0.0
    try:
        reply = adapter.task_center_billing(session_id, turn_id)
        if reply.ok:
            amount = _num(_data(reply).get("transaction_amount"))
            if amount is not None:
                return round(abs(amount), 4)
    except Exception:
        pass
    return 0.0


def _consumed_safe(adapter, session_id: str, turn_id: str):
    """严格回读会话账单：返回非负消耗；读不到 / 无 turn_id / 请求异常返回 None（区别于真实 0 消耗）。"""
    if adapter is None or not session_id:
        return None
    try:
        fn = getattr(adapter, "task_center_session_billing", None)
        if callable(fn) and hasattr(adapter, "task_center_billing"):
            # 对支持会话汇总接口的适配器，优先拿整会话 session_amount（含会话内非本回合的小额扣费）。
            # 若测试回放未预设该 URL（Fake assert 失败）则静默落到回合账单接口。
            try:
                reply = fn(str(session_id))
                if getattr(reply, "ok", False):
                    amount = _num(_data(reply).get("session_amount"))
                    if amount is not None:
                        return round(abs(amount), 4)
            except Exception:                           # noqa: BLE001
                pass
        if not turn_id:
            return None
        reply = adapter.task_center_billing(str(session_id), str(turn_id))
        if reply.ok:
            amount = _num(_data(reply).get("transaction_amount"))
            if amount is not None:
                return round(abs(amount), 4)
    except Exception:                                   # noqa: BLE001
        pass
    return None


def _reward_of(tasks: list, task_id: str) -> tuple[str, int]:
    """(平台上的任务状态, 实际到账积分)。"""
    task = next((t for t in tasks if isinstance(t, dict) and t.get("task_id") == task_id), None)
    if not isinstance(task, dict):
        return "", 0
    status = str(task.get("status") or "").upper()
    rewards = task.get("completion_rewards") if isinstance(task.get("completion_rewards"), dict) else {}
    points = _num(rewards.get("points"))
    return status, int(round(points)) if points is not None else task_points(task)


def _wait_task_done(adapter, task_id: str, timeout: float = REWARD_WAIT) -> tuple[str, int]:
    """会话结束后等平台把任务标成 COMPLETED 并发分；最多等 timeout 秒。"""
    waited = 0.0
    while True:
        reply = adapter.task_center_tasks()
        if reply.ok:
            status, points = _reward_of(reply.dict.get("tasks") or [], task_id)
            if status == "COMPLETED":
                return status, points
        if waited >= timeout:
            return "", 0
        _sleep(REWARD_POLL)
        waited += REWARD_POLL


# ------------------------------------------------------------------ 主流程
def _reconcile_consume_recent(account_id: int, tasks: list, days: int = RECONCILE_DAYS,
                              adapter=None, *, full: bool = False) -> list[dict]:
    """消耗侧对账：近 days 天 failed / pending 记录的平台最终消耗 vs 本地 point_ledgers 与消耗字段。

    两类缺口：
      1) 完全缺流水（如 56247b4 之前失败分支不写流水，或写流水抛异常）→ 按平台最终账单补一条 -consumed；
      2) full=True（手工 / 显式对账）：已有流水但金额与平台最终账单不一致（部分账单少读）→ 原地更新同一条。
    绝不把未完成记录改成 done、不补奖励；net_points 统一为 -consumed（未确认到账的奖励不计）。
    若同一记录对应的平台任务已 COMPLETED 且 session 对齐，则交给 _reconcile_recent 走 done 补奖励路径，这里跳过。
    """
    today = config.today().isoformat()
    try:
        days = max(1, int(days))
    except (TypeError, ValueError):
        days = RECONCILE_DAYS
    cutoff = (config.today() - timedelta(days=days - 1)).isoformat()
    rows = db.all("SELECT * FROM qwen_task_records WHERE account_id = ? AND run_date >= ? "
                  "AND run_date <= ? AND status IN ('failed', 'pending') ORDER BY run_date, id",
                  (account_id, cutoff, today))
    changed: list[dict] = []
    for row in rows:
        task_id, run_date = str(row["task_id"]), str(row["run_date"])
        session_id, turn_id = str(row["session_id"] or ""), str(row["turn_id"] or "")
        ref = f"qwen_tasks:{account_id}:{run_date}:{task_id}"
        led = db.one("SELECT * FROM point_ledgers WHERE ref_id = ?", (ref,))

        # 平台已 COMPLETED 且 session 对齐：交给 _reconcile_recent 处理（它会重读最终账单并补奖励）。
        task = next((t for t in (tasks or []) if isinstance(t, dict) and str(t.get("task_id") or "") == task_id), None)
        if isinstance(task, dict) and str(task.get("status") or "").upper() == "COMPLETED":
            psess, lsess = str(task.get("session_id") or ""), session_id
            if (psess and lsess and psess == lsess) or (run_date == today and not (psess and lsess)):
                continue

        final_consumed = _consumed_safe(adapter, session_id, turn_id) if session_id else None
        # 读不到平台账单时的保守策略：本地记录有明确消耗且缺流水时，可用本地 consumed 兜底补缺；
        # 但绝不拿「读不到」去覆盖或归零已有流水。
        if final_consumed is None:
            if led is not None or float(row["consumed_points"] or 0) <= 0:
                continue
            final_consumed = round(float(row["consumed_points"] or 0), 4)
        final_consumed = round(float(final_consumed), 4)
        net = round(-final_consumed, 4)
        kind = None
        if led is None:
            if final_consumed <= 0:
                continue
            kind = "consume_missing"
            note = f"千问办公任务中心 任务 {task_id}（失败/pending 消耗对账补记）"
            exec_ts = str(row["finished_at"] or row["started_at"] or "") or None
            if not _write_ledger_safe(account_id, run_date, task_id, net, note=note, ts=exec_ts):
                continue
        elif full and round(float(led["change"] or 0), 4) != net:
            kind = "consume_adjust"
            note = (f"千问办公任务中心 任务 {task_id}"
                    f"（消耗对账：平台最终账单 -{final_consumed:g}，原记 {float(led['change']):g}）")
            if not _write_ledger_safe(account_id, run_date, task_id, net, note=note):
                continue
        elif float(row["consumed_points"] or 0) != final_consumed or float(row["net_points"] or 0) != net:
            # 流水金额已对，但 qwen_task_records / action_records 字段不一致（如历史 pending 的 net 写成了奖励−消耗）
            if not full:
                continue
            kind = "consume_record_align"

        name = str(row["task_name"] or task_id)
        message = str(row["message"] or "")
        if kind == "consume_missing":
            message = f"{message}；已补记消耗流水".strip("；") if "已补记消耗流水" not in message else message
        save_record(account_id, run_date, task_id, consumed_points=final_consumed, net_points=net,
                    message=message)
        _sync_action_record(account_id, run_date, task_id, status=str(row["status"] or "failed"),
                            name=name, reward=0, consumed=final_consumed, net=net,
                            model=str(row["model"] or ""), session_id=session_id,
                            message=message, reconciled=True)
        if kind is not None:
            changed.append({"kind": kind, "run_date": run_date, "task_id": task_id, "task_name": name,
                            "consumed": final_consumed, "net": net,
                            "previous_consumed": round(float(led["change"]), 4) if led is not None else None})
    return changed


def _reconcile_recent(account_id: int, tasks: list, days: int = RECONCILE_DAYS, adapter=None) -> list[dict]:
    """平台上已经 COMPLETED、本地还挂着 failed / pending 的近期记录：原地补成 done 并返回改动清单。

    为什么不能只看当天：会话在 REWARD_WAIT（45 秒）内没等到 COMPLETED 时先写 pending + 负净额；
    若平台过一会儿才标完成，而当天后来没有再跑任务，第二天开始 _reconcile_today 只看新日期，
    这笔奖励就永久停在负值。这里回扫最近 days 天（含今天），下一次运行（哪怕跨日）也能补正。
    跨日记录必须 session_id 与平台一致：同一个 task_id 可能每天重跑，平台任务列表只保留最新一次
    session，不按 session 对齐会把更早的失败尝试误当成本次完成（重复发奖）。
    """
    today = config.today().isoformat()
    try:
        days = max(1, int(days))
    except (TypeError, ValueError):
        days = RECONCILE_DAYS
    cutoff = (config.today() - timedelta(days=days - 1)).isoformat()
    rows = db.all("SELECT * FROM qwen_task_records WHERE account_id = ? AND run_date >= ? "
                  "AND run_date <= ? AND status IN ('failed', 'pending') ORDER BY run_date, id",
                  (account_id, cutoff, today))
    changed: list[dict] = []
    for row in rows:
        task = next((t for t in tasks if isinstance(t, dict) and t.get("task_id") == row["task_id"]), None)
        if not isinstance(task, dict):
            continue
        if str(task.get("status") or "").upper() != "COMPLETED":
            continue
        platform_session = str(task.get("session_id") or "")
        local_session = str(row["session_id"] or "")
        if platform_session and local_session and platform_session != local_session:
            continue
        if row["run_date"] != today and (not platform_session or not local_session):
            continue          # 跨日无法用 session 对齐时不补，宁可留给人工核查也不重复计奖
        status, points = _reward_of([task], row["task_id"])
        reward = int(points or row["reward_points"] or 0)
        consumed = float(row["consumed_points"] or 0)
        # 超时当时读到的账单可能只是部分流水（任务还在跑）；平台已 COMPLETED 后要用最终账单重算消耗，
        # 否则补记的 net 会少扣真实消耗（2026-12-26 #46：本地 1.3819 / 0.8478，最终 6.8449 / 8.5546）。
        if adapter is not None and row["session_id"] and row["turn_id"]:
            final_consumed = _consumed(adapter, str(row["session_id"]), str(row["turn_id"]))
            if final_consumed > 0:
                consumed = final_consumed
        name = str(row["task_name"] or row["task_id"])
        net = round(reward - consumed, 4)
        save_record(account_id, row["run_date"], row["task_id"], status="done", reward_points=reward,
                    consumed_points=consumed, net_points=net,
                    finished_at=db.now(), message="平台已确认完成（迟到对账补齐）")
        _write_ledger(account_id, row["run_date"], row["task_id"], net, _quota_cache.get("last"))
        _sync_action_record(account_id, row["run_date"], row["task_id"], status="done", name=name,
                            reward=reward, consumed=consumed, net=net,
                            model=str(row["model"] or ""), session_id=str(row["session_id"] or ""),
                            message="平台已确认完成（迟到对账补齐）", reconciled=True)
        changed.append({"run_date": row["run_date"], "task_id": row["task_id"], "task_name": name,
                        "reward": reward, "consumed": consumed, "net": net})
    return changed


def reconcile_account(account_id: int, days: int | None = None) -> dict:
    """只读平台任务列表 + 对近期未完成记录做一次迟到对账；不发起任务、不消耗积分。

    供手工补记 / 巡检使用：拿平台 COMPLETED 清单按 session 对齐，把历史上被判失败或待确认的
    千问任务记录改正为 done，同一 ref 的流水原地更新（重复调用不叠加）。
    """
    a = cs.get_account(account_id)
    if not a:
        return {"account_id": account_id, "result": "failed", "reconciled": 0,
                "items": [], "message": "账号不存在"}
    if a["platform"] != "qwenwork":
        return {"account_id": account_id, "result": "unsupported", "reconciled": 0,
                "items": [], "message": "迟到对账只支持千问办公（qwenwork）账号"}
    adapter = channel_service.http_adapter(a, dry_run=True)
    try:
        adapter.prepare()
    except CredentialError as e:
        return {"account_id": account_id, "result": "failed", "reconciled": 0,
                "items": [], "message": f"凭据不可用：{e}"}
    reply = adapter.task_center_tasks()
    if reply.status in (401, 403):
        res = adapter._lost(reply)
        return {"account_id": account_id, "result": res.result, "reconciled": 0,
                "items": [], "message": res.message}
    if not reply.ok:
        return {"account_id": account_id, "result": "failed", "reconciled": 0, "items": [],
                "message": f"读取任务中心失败（HTTP {reply.status}：{reply.error()}）"}
    tasks = reply.dict.get("tasks") if isinstance(reply.dict.get("tasks"), list) else []
    eff_days = days or RECONCILE_DAYS
    reward_items = _reconcile_recent(account_id, tasks, eff_days, adapter=adapter)
    consume_items = _reconcile_consume_recent(account_id, tasks, eff_days, adapter=adapter, full=True)
    items = [*reward_items, *consume_items]
    return {"account_id": account_id, "result": "ok", "reconciled": len(items), "items": items}


_quota_cache: dict = {}


def run_account(account_id: int, opts: dict | None = None) -> list[dict]:
    """对一个千问办公账号跑今天的任务中心任务。返回「账号 × 任务」粒度的结果列表。"""
    opts = opts or {}
    a = cs.get_account(account_id)
    base = {"account_id": account_id, "alias": a["alias"] if a else "",
            "platform": a["platform"] if a else "", "action": "qwen_tasks"}
    if not a:
        return [_unit(base, result="failed", code="no_account", message="账号不存在")]
    if a["platform"] != "qwenwork":
        return [_unit(base, result=UNSUPPORTED, code="unsupported",
                      message="千问办公任务中心只支持千问办公（qwenwork）账号")]
    adapter = channel_service.http_adapter(a, dry_run=config.DRY_RUN)
    try:
        adapter.prepare()
    except CredentialError as e:
        return [_unit(base, result="failed", code="no_credential", message=f"凭据不可用：{e}")]
    if getattr(adapter, "edition", "cn") != "cn":
        return [_unit(base, result=UNSUPPORTED, code="intl",
                      message="千问办公任务中心目前只支持国内版（qwenwork.cn）")]
    todays = config.today().isoformat()
    _quota_cache.clear()

    reply = adapter.task_center_tasks()
    if reply.status in (401, 403):
        res = adapter._lost(reply)
        return [_unit(base, result=res.result, code=res.code, message=res.message)]
    if not reply.ok:
        return [_unit(base, result="failed", code=str(reply.status),
                      message=f"读取任务中心失败（HTTP {reply.status}：{reply.error()}）")]
    tasks = reply.dict.get("tasks") if isinstance(reply.dict.get("tasks"), list) else []
    _reconcile_recent(account_id, tasks, adapter=adapter)
    _reconcile_consume_recent(account_id, tasks, adapter=adapter)

    limit, used, _rule = _daily_progress(adapter)
    remaining = None if used is None else max(0, limit - used)
    if config.DRY_RUN:
        count = min(int(opts.get("max_tasks") or MAX_TASKS), remaining if remaining is not None else limit)
        chosen = select_tasks(tasks, count, int(opts.get("min_reward") or 1))
        return [_unit(base, result="dry_run", message=f"演练：可选任务 {len(chosen)} 个（今日剩余 {remaining}）",
                      detail={"tasks": [t.get("name") for t in chosen]})]
    if remaining is not None and remaining <= 0:
        return [_unit(base, result="already", message=f"今日任务中心额度已用完（{used}/{limit}）")]
    allow = min(int(opts.get("max_tasks") or MAX_TASKS), remaining if remaining is not None else limit)
    chosen = select_tasks(tasks, allow, int(opts.get("min_reward") or 1))
    if not chosen:
        return [_unit(base, result="inactive", message="任务中心今天没有可做的积分任务")]

    mode = pick_mode(adapter, opts.get("mode"))
    cap = _consume_cap(opts)
    consumed_so_far = _consumed_today(account_id, todays)
    if cap > 0 and consumed_so_far >= cap:
        return [_unit(base, result="inactive", code="consume_cap",
                      message=f"今日任务消耗已达上限 {cap:g} 积分（已消耗 {consumed_so_far:g}），停止执行",
                      detail={"consume_cap": cap, "consumed_today": consumed_so_far})]
    units: list[dict] = []
    for task in chosen:
        task_id = str(task.get("task_id") or "")
        name = str(task.get("name") or task_id)
        desc = str(task.get("description") or "")
        reward = task_points(task)
        unit_base = {**base, "target": task_id, "target_name": name}
        expected_cost = _expected_consumption(reward, mode)
        if expected_cost >= reward * _UNPROFITABLE_RATIO:
            units.append(_unit(unit_base, result="inactive", code="not_worthwhile",
                               message=f"「{name}」预计消耗 {expected_cost:g} 积分 ≥ 奖励 {reward} 积分，不划算，默认不执行",
                               detail={"expected_consumption_points": expected_cost, "reward_points": reward}))
            continue
        if cap > 0 and consumed_so_far + expected_cost > cap:
            units.append(_unit(unit_base, result="inactive", code="consume_cap",
                               message=f"今日任务消耗上限 {cap:g} 积分：已消耗 {consumed_so_far:g}，"
                                       f"预计再消耗 {expected_cost:g} 会超限，停止执行",
                               detail={"consume_cap": cap, "consumed_today": consumed_so_far,
                                       "expected_consumption_points": expected_cost}))
            break
        existing = db.one("SELECT * FROM qwen_task_records WHERE account_id = ? AND run_date = ? AND task_id = ?",
                          (account_id, todays, task_id))
        if existing and existing["session_id"] and existing["status"] != "done":
            units.append(_unit(unit_base, result="failed", code="pending_confirm",
                               message="今天已为这个任务发起过会话，等待平台确认完成"))
            continue

        pending = adapter.task_center_pending(task_id)
        if pending.status in (401, 403):
            units.append(_unit(unit_base, result="no_session", code=str(pending.status),
                               message="登录凭据已失效，请重新登录千问办公客户端后再试"))
            break
        sold = pending.dict.get("sold_out") if pending.ok else None
        if pending.ok and sold is True:
            save_record(account_id, todays, task_id, task_name=name, task_desc=desc, status="skipped",
                        reward_points=reward, model=mode, finished_at=db.now(),
                        message="任务权益已领完，跳过")
            units.append(_unit(unit_base, result="inactive", code="out_of_stock", message=f"「{name}」权益已领完，跳过"))
            continue
        if not pending.ok or sold is not False:
            save_record(account_id, todays, task_id, task_name=name, task_desc=desc, status="failed",
                        reward_points=reward, model=mode, finished_at=db.now(),
                        message=f"查询任务库存失败（HTTP {pending.status}：{pending.error()}）")
            units.append(_unit(unit_base, result="failed", code="pending_check_failed",
                               message=f"「{name}」查询任务库存失败（HTTP {pending.status}）"))
            continue

        start = adapter.task_center_start(task_id, build_prompt(task), mode)
        if start.status in (401, 403):
            res = adapter._lost(start)
            units.append(_unit(unit_base, result=res.result, code=res.code, message=res.message))
            break
        if not start.ok:
            detail = start.dict.get("detail") if isinstance(start.dict.get("detail"), dict) else {}
            code = str(detail.get("marketing_task_code") or start.dict.get("code") or start.status)
            message = f"发起任务失败（HTTP {start.status}：{start.error()}）"
            save_record(account_id, todays, task_id, task_name=name, task_desc=desc, status="failed",
                        reward_points=reward, model=mode, finished_at=db.now(), message=message)
            units.append(_unit(unit_base, result="failed", code=code, message=f"「{name}」{message}"))
            continue
        started = start.dict
        session_id = str(started.get("id") or started.get("session_id") or "")
        turn_id = str(started.get("first_turn_id") or "")
        if not session_id:
            save_record(account_id, todays, task_id, task_name=name, task_desc=desc, status="failed",
                        reward_points=reward, model=mode, finished_at=db.now(),
                        message="发起任务后没有拿到会话 id")
            units.append(_unit(unit_base, result="failed", code="no_session_id", message="发起任务后没有拿到会话 id"))
            continue
        save_record(account_id, todays, task_id, task_name=name, task_desc=desc, status="running",
                    reward_points=reward, consumed_points=0, net_points=0, model=mode,
                    session_id=session_id, turn_id=turn_id, message="会话已发起，等待执行")

        ok, turn_id, error = _wait_session(adapter, session_id)
        consumed = _consumed(adapter, session_id, turn_id)
        if not ok:
            msg = error or "会话执行失败"
            net_fail = round(-consumed, 4)
            save_record(account_id, todays, task_id, status="failed", consumed_points=consumed,
                        net_points=net_fail, turn_id=turn_id, finished_at=db.now(), message=msg)
            _write_ledger_safe(account_id, todays, task_id, net_fail)
            _sync_action_record(account_id, todays, task_id, status="failed", name=name,
                                reward=reward, consumed=consumed, net=net_fail, model=mode,
                                session_id=session_id, message=msg)
            units.append(_unit(unit_base, result="failed", code="session_failed",
                               message=f"「{name}」{msg}",
                               detail={"model": mode, "consumed_points": consumed, "net_points": net_fail}))
            continue
        status, points = _wait_task_done(adapter, task_id)
        if status != "COMPLETED":
            msg = "会话已完成，平台暂未标记任务完成（可能稍后到账）"
            net_pending = round(-consumed, 4)
            save_record(account_id, todays, task_id, status="pending", consumed_points=consumed,
                        net_points=net_pending, turn_id=turn_id, finished_at=db.now(), message=msg)
            _write_ledger_safe(account_id, todays, task_id, net_pending)
            _sync_action_record(account_id, todays, task_id, status="pending", name=name,
                                reward=reward, consumed=consumed, net=net_pending, model=mode,
                                session_id=session_id, message=msg)
            units.append(_unit(unit_base, result="failed", code="not_confirmed",
                               message=f"「{name}」会话已完成，平台暂未确认任务完成",
                               detail={"model": mode, "consumed_points": consumed, "net_points": net_pending}))
            continue
        reward = int(points or reward)
        net = round(reward - consumed, 4)
        balance = _quota(adapter)
        if balance is not None:
            _quota_cache["last"] = balance
        done_msg = f"完成，+{reward} 积分，消耗 {consumed:g} 积分（模型 {mode}）"
        save_record(account_id, todays, task_id, status="done", reward_points=reward,
                    consumed_points=consumed, net_points=net, turn_id=turn_id, finished_at=db.now(),
                    message=done_msg)
        _write_ledger(account_id, todays, task_id, net, balance)
        _sync_action_record(account_id, todays, task_id, status="done", name=name, reward=reward,
                            consumed=consumed, net=net, model=mode, session_id=session_id,
                            message=done_msg)
        consumed_so_far = round(consumed_so_far + consumed, 4)
        units.append(_unit(unit_base, result="ok", gained_points=reward,
                           message=f"「{name}」完成：+{reward} 积分，消耗 {consumed:g} 积分（模型 {mode}）",
                           detail={"model": mode, "consumed_points": consumed, "reward_points": reward,
                                   "session_id": session_id, "task_id": task_id}))
    if not units:
        return [_unit(base, result="inactive", message="任务中心今天没有可做的积分任务")]
    return units


# ------------------------------------------------------------------ dry-run 预览（只读）
def preview(account_id: int, opts: dict | None = None) -> dict:
    """千问办公任务中心的 dry-run 预览：只读读任务清单与每日规则，不写记录 / 流水 / 状态、不发写请求。"""
    from .action_preview import account_preview, preview_item
    opts = opts or {}
    a = cs.get_account(account_id)
    if not a:
        return account_preview({"id": int(account_id), "alias": f"#{account_id}",
                                "platform": "qwenwork", "status": "missing"},
                               supported=False, skip_reason="账号不存在")
    if a["platform"] != "qwenwork":
        return account_preview(a, supported=False, skip_reason="千问办公任务中心只支持千问办公（qwenwork）账号")
    support = _account_support(a)
    if not support["task_center_supported"]:
        return account_preview(a, supported=False, skip_reason=support["note"])
    warnings = []
    if a["status"] != "active":
        warnings.append("账号未启用（真实执行可能失败）")
    adapter = channel_service.http_adapter(a, dry_run=True)
    try:
        adapter.prepare()
    except CredentialError as e:
        return account_preview(a, supported=False, skip_reason=f"凭据不可用：{e}", warnings=warnings)
    except Exception as e:                              # noqa: BLE001
        return account_preview(a, supported=False, skip_reason=f"凭据 / 通道不可用：{type(e).__name__}: {e}",
                               warnings=warnings)
    try:
        reply = adapter.task_center_tasks()
        if reply.status in (401, 403):
            res = adapter._lost(reply)
            return account_preview(a, supported=False, skip_reason=res.message, warnings=warnings)
        if not reply.ok:
            return account_preview(a, supported=False,
                                   skip_reason=f"读取任务中心失败（HTTP {reply.status}：{reply.error()}）",
                                   warnings=warnings)
        tasks = reply.dict.get("tasks") if isinstance(reply.dict.get("tasks"), list) else []
        limit, used, _rule = _daily_progress(adapter)
        remaining = None if used is None else max(0, limit - used)
        if remaining is not None and remaining <= 0:
            return account_preview(a, skip_reason=f"今日任务中心额度已用完（{used}/{limit}）", warnings=warnings)
        allow = min(int(opts.get("max_tasks") or MAX_TASKS),
                    remaining if remaining is not None else limit)
        chosen = select_tasks(tasks, allow, int(opts.get("min_reward") or 1))
        if not chosen:
            return account_preview(a, skip_reason="任务中心今天没有可做的净赚积分任务", warnings=warnings)
        mode = pick_mode(adapter, opts.get("mode"))
        todays = config.today().isoformat()
        cap = _consume_cap(opts)
        consumed_today = _consumed_today(account_id, todays)
        existing = {row["task_id"]: row for row in db.all(
            "SELECT * FROM qwen_task_records WHERE account_id = ? AND run_date = ?", (account_id, todays))}
        items = []
        running_consumed = consumed_today
        for task in chosen:
            task_id = str(task.get("task_id") or "")
            name = str(task.get("name") or task_id)
            reward = task_points(task)
            expected_cost = _expected_consumption(reward, mode)
            row = existing.get(task_id)
            if row and row["status"] == "done":
                items.append(preview_item(task_id, name, will_run=False, message="今日该任务已完成（幂等跳过）"))
                continue
            if row and row["session_id"] and row["status"] != "done":
                items.append(preview_item(task_id, name, will_run=False,
                                          message="今天已为这个任务发起过会话，等待平台确认完成"))
                continue
            worthwhile = expected_cost < reward * _UNPROFITABLE_RATIO
            if not worthwhile:
                item = preview_item(
                    task_id, name, mode=mode, will_run=False, expected_points=0, expected_writes=0,
                    expected_consumption=f"预计消耗 {expected_cost:g} 积分",
                    risk="预计消耗接近或超过奖励，默认不执行",
                    message=f"预计消耗 {expected_cost:g} 积分 ≥ 奖励 {reward} 积分，不划算，默认不执行")
                item["worthwhile"] = False
                item["expected_consumption_points"] = expected_cost
                item["expected_net_points"] = round(reward - expected_cost, 4)
                items.append(item)
                continue
            if cap > 0 and running_consumed + expected_cost > cap:
                item = preview_item(
                    task_id, name, mode=mode, will_run=False, expected_points=0, expected_writes=0,
                    expected_consumption=f"预计消耗 {expected_cost:g} 积分",
                    risk=f"今日消耗将超过上限 {cap:g} 积分",
                    message=f"今日任务消耗上限 {cap:g} 积分：已消耗 {running_consumed:g}，"
                            f"预计再消耗 {expected_cost:g} 会超限，不执行")
                item["worthwhile"] = True
                item["expected_consumption_points"] = expected_cost
                item["expected_net_points"] = round(reward - expected_cost, 4)
                item["blocked_by"] = "consume_cap"
                items.append(item)
                continue
            running_consumed = round(running_consumed + expected_cost, 4)
            close = expected_cost >= reward * _WARN_RATIO
            item = preview_item(
                task_id, name, mode=mode, will_run=True, expected_points=reward, expected_writes=2,
                expected_consumption=f"预计消耗 {expected_cost:g} 积分（按会话账单回读，flash 档约 0.4 积分 / 任务）",
                risk="会用最便宜档位真实发起会话，产生少量积分消耗；完成并回读确认后发放任务奖励"
                     + ("；预计消耗已接近奖励的一半" if close else ""),
                message=f"预计 +{reward} 积分（预计消耗 {expected_cost:g}，净约 {reward - expected_cost:g}）：先查任务库存，再发起会话")
            item["worthwhile"] = True
            item["expected_consumption_points"] = expected_cost
            item["expected_net_points"] = round(reward - expected_cost, 4)
            item["close_to_reward"] = close
            items.append(item)
        if not any(it["will_run"] for it in items):
            if any(it.get("blocked_by") == "consume_cap" for it in items):
                skip = f"今日任务消耗将超过上限（上限 {cap:g}，已消耗 {consumed_today:g}）"
            elif any(it.get("worthwhile") is False for it in items):
                skip = "选中的任务预计消耗接近或超过奖励，默认不执行"
            else:
                skip = "今天选中的任务都已发起过会话或已完成，等待平台确认"
        else:
            skip = ""
        return account_preview(a, items=items, warnings=warnings, skip_reason=skip,
                               model=mode, remaining=remaining, daily_limit=limit,
                               consume_cap=cap, consumed_today=consumed_today)
    except Exception as e:                              # noqa: BLE001 - 预览失败如实说明，不抛 500
        return account_preview(a, supported=False, skip_reason=f"读取任务中心失败：{type(e).__name__}: {e}",
                               warnings=warnings)


# ------------------------------------------------------------------ 读接口（前端可视化）
def _row_out(row, alias="") -> dict:
    return {"id": row["id"], "account_id": row["account_id"], "account_alias": alias,
            "date": row["run_date"], "task_id": row["task_id"], "name": row["task_name"],
            "description": row["task_desc"], "status": row["status"],
            "reward_points": int(row["reward_points"] or 0),
            "consumed_points": round(float(row["consumed_points"] or 0), 4),
            "net_points": round(float(row["net_points"] or 0), 4),
            "model": row["model"], "session_id": row["session_id"], "turn_id": row["turn_id"],
            "message": row["message"], "started_at": row["started_at"], "finished_at": row["finished_at"]}


def _sum(rows: list) -> dict:
    """汇总口径（三平台统一）：获得积分只算 done 的任务（失败 / 待确认 / 跳过的奖励只是名义值，没到账）；
    消耗积分按平台账单回读的值都算；净得 = 已到账奖励 - 全部消耗。"""
    done = [r for r in rows if r["status"] == "done"]
    reward = round(sum(r["reward_points"] for r in done), 2)
    consumed = round(sum(r["consumed_points"] for r in rows), 4)
    return {"tasks": len(rows), "done": len(done), "reward": reward,
            "consumed": consumed, "net": round(reward - consumed, 4)}


def _account_support(row) -> dict:
    """该账号能不能用任务中心：只核对过国内版（qwenwork.cn）。国际版返回 unsupported，面板要标明原因。"""
    edition = "cn"
    try:
        ref = row["credential_ref"] if "credential_ref" in row.keys() else ""
        cred = json.loads(security.decrypt(ref) or "{}") if ref else {}
        if isinstance(cred, dict) and str(cred.get("edition") or "cn").lower() == "intl":
            edition = "intl"
    except Exception:
        pass
    supported = edition == "cn"
    return {"edition": edition, "task_center_supported": supported,
            "note": "" if supported else "千问办公国际版暂不支持任务中心（只支持国内版 qwenwork.cn）"}


def overview(account_id: int | None = None, days: int = 7, today: str | None = None) -> dict:
    """近 N 天（含今天）任务完成情况：按天分组 + 总计。"""
    from datetime import date
    days = max(1, min(90, int(days or 7)))
    today = today or config.today().isoformat()
    since = (date.fromisoformat(today) - timedelta(days=days - 1)).isoformat()
    sql = ("SELECT r.*, a.alias AS account_alias FROM qwen_task_records r "
           "LEFT JOIN accounts a ON a.id = r.account_id WHERE r.run_date >= ?")
    params: list = [since]
    if account_id is not None:
        sql += " AND r.account_id = ?"
        params.append(int(account_id))
    sql += " ORDER BY r.run_date DESC, r.id DESC"
    rows = db.all(sql, tuple(params))
    out_rows = [_row_out(row, row["account_alias"] or "") for row in rows]
    groups: dict[str, list] = {}
    for item in out_rows:
        groups.setdefault(item["date"], []).append(item)
    day_list = []
    for date in sorted(groups, reverse=True):
        items = groups[date]
        day_list.append({"date": date, "items": items, **_sum(items)})
    today_rows = groups.get(today, [])
    accounts = [{"id": row["id"], "alias": row["alias"], "status": row["status"], **_account_support(row)}
                for row in db.all("SELECT id, alias, status, credential_ref FROM accounts "
                                  "WHERE platform = 'qwenwork' AND status != 'deleted' ORDER BY id")]
    cap = _consume_cap()
    consumed_today = 0.0
    if account_id is not None:
        consumed_today = _consumed_today(int(account_id), today)
    else:
        consumed_today = round(sum(_consumed_today(int(row["id"]), today) for row in accounts), 4)
    return {"today": today, "days": days, "since": since,
            "accounts": accounts, "summary": {"today": _sum(today_rows), "window": _sum(out_rows)},
            "groups": day_list, "records": out_rows,
            "consume_gate": {"consume_cap": cap, "consumed_today": consumed_today,
                             "remaining": None if cap <= 0 else round(max(0.0, cap - consumed_today), 4)}}
