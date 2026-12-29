"""小浣熊（商汤小浣熊 / 办公小浣熊）每日任务：执行、记录与面板数据源。

每日能自动做的：
  - 每日积分：先走 HTTP（GET office/v3/setting_info 的 daily_point_claim 判状态 → 未到账才 POST
    desktop/v1/login/points/grant）；grant 没到账（granted=false 且仍可领取）时，改经官方桌面客户端
    首页点「领取积分」——网页端那层阿里云滑块由客户端自己完成验证（aiControl 不算验证码），
    回读 setting_info 确认 claimed 才算 done。
  - 社区 21 天打卡挑战（community.xiaohuanxiong.com / 2026-winter）：同意规则 / 补签 / 累计奖励 / 每周转盘，
    走适配器 community_checkin（先查后领、dry_run 不写）；每日打卡由 xhx_desktop 接管官方桌面客户端，
    点「去打卡」→「发送」用今日案例真实发首轮生成（客户端自己上报回合），平台日历回读到已打卡才算 done。
    直接调 local_turns 伪造回合不做；客户端不在时如实记「需人工」。
  - 新人任务 / 邀请好友 / 积分余额：只读核对（GET points/v1/tasks、points/v1/balance），不产生写请求。

落库：xhx_task_records（账号 × 日期 × 任务 唯一），每次尝试更新同一行并把上一次结果收进 detail.earlier；
面板 GET /api/xiaohuanxiong/task-center 直接读这张表，历史上限由 days 控制。
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from urllib.parse import quote

from .. import config, db
from ..adapters.base import MANUAL, AdapterResult
from . import channel_service, runlog, xhx_desktop
from . import checkin_service as cs
from .locks import account_lock

PLATFORM = "xiaohuanxiong"
DAILY_TASKS = (
    {"key": "daily_points", "name": "每日积分", "kind": "auto",
     "hint": "每日 300 积分：先走登录发放接口；没到账则经官方桌面客户端点「领取积分」（客户端自己完成滑块验证）"},
    {"key": "community_checkin", "name": "社区打卡（自动）", "kind": "auto",
     "hint": "21 天打卡挑战：同意规则、补签、领累计奖励、每周转盘抽奖（先查后领）"},
    {"key": "community_daily", "name": "社区今日打卡", "kind": "auto",
     "hint": "接管官方桌面客户端点「去打卡」→「发送」，用今日案例真实发首轮生成，平台计入打卡"},
    {"key": "newcomer_tasks", "name": "新人任务", "kind": "info",
     "hint": "注册礼包 / 首次登录桌面端与移动端 / 7 日活跃 / 首次付费：完成即发分，只读核对"},
    {"key": "invite_friends", "name": "邀请好友", "kind": "info",
     "hint": "邀请统计（只读）：每邀请 1 位新用户 3000 积分，被邀请人完成后续任务再得 1500"},
    {"key": "points_balance", "name": "积分余额", "kind": "info",
     "hint": "当前积分余额与四桶构成（只读）"},
)
TASK_KEYS = tuple(task["key"] for task in DAILY_TASKS)
TASK_BY_KEY = {task["key"]: task for task in DAILY_TASKS}
STATUS_LABELS = {"done": "已完成", "manual": "需人工", "failed": "失败", "skipped": "已跳过", "pending": "未完成"}
DEFAULT_DAILY_POINTS = 300


# ------------------------------------------------------------------ 记录

def _save_record(account_id: int, run_date: str, task_key: str, status: str, *, points: int = 0,
                 message: str = "", detail: dict | None = None) -> None:
    """按（账号, 日期, 任务）写一条记录；已存在就地更新并把上一次结果收进 earlier。"""
    name = TASK_BY_KEY.get(task_key, {}).get("name", task_key)
    clean = runlog.redact(message or "")
    raw = dict(detail or {})
    launch = raw.get("launch_url") or ""
    detail = runlog.redact_deep(raw)
    if launch:
        # 桌面端唤起链接的 exampleId 是公开活动案例 ID（activity_cases 公开接口里就有），不是凭据；
        # 脱敏会把它当 k=v 抹成 ***，面板上就点不了了，这里原样保留（message 里不再嵌链接）
        detail["launch_url"] = str(launch)
    now = db.now()
    existing = db.one("SELECT * FROM xhx_task_records WHERE account_id = ? AND run_date = ? AND task_key = ?",
                      (account_id, run_date, task_key))
    if existing:
        old = db.loads(existing["detail_json"], {}) or {}
        earlier = list(old.get("earlier") or [])
        if existing["message"] or existing["status"]:
            earlier.append({"at": existing["finished_at"] or existing["updated_at"],
                            "status": existing["status"], "message": existing["message"]})
        detail["earlier"] = earlier[-10:]
        db.update("xhx_task_records", existing["id"], {
            "task_name": name, "status": status, "points": int(points or 0), "message": clean,
            "attempts": int(existing["attempts"] or 0) + 1,
            "detail_json": json.dumps(detail, ensure_ascii=False),
            "finished_at": now, "updated_at": now})
        return
    db.insert("xhx_task_records", {"account_id": account_id, "run_date": run_date, "task_key": task_key,
                                    "task_name": name, "status": status, "points": int(points or 0),
                                    "message": clean, "attempts": 1,
                                    "detail_json": json.dumps(detail, ensure_ascii=False),
                                    "started_at": now, "finished_at": now, "updated_at": now})


def _item(task_key: str, result: str, message: str, *, points: int = 0, code: str = "",
          detail: dict | None = None, retry_after: int = 0) -> dict:
    return {"target": task_key, "target_name": TASK_BY_KEY.get(task_key, {}).get("name", task_key),
            "result": result, "gained_points": int(points or 0), "message": message, "code": code,
            "retry_after": int(retry_after or 0), "detail": dict(detail or {})}


def _after(a, res) -> None:
    """和 runner 一致：续期的新凭据回写账号库；登录失效 / 受限如实标记。"""
    if res.detail.get("credential_update"):
        notes = cs.save_credential(a, res.detail["credential_update"])
        if notes:
            res.detail["snapshot"] = notes
    if res.result == "no_session" and not res.session_valid:
        cs.mark_status(a, "expired", res.message)
    elif res.result == "restricted":
        cs.mark_restricted(a["id"])


def _save_desktop_credential(a, info: dict | None) -> None:
    """接管客户端时它把令牌续期了：把新令牌写回账号库（和 _after 的凭据回写同一条路）。"""
    update = (info or {}).get("credential_update")
    if update:
        cs.save_credential(a, update)


def select_keys(tasks) -> list[str]:
    """要跑哪几项：不选就是全部；非法任务名直接 ValueError（接口 422）。"""
    if tasks in (None, "", []):
        return list(TASK_KEYS)
    if isinstance(tasks, str):
        tasks = [tasks]
    if not isinstance(tasks, (list, tuple)):
        raise ValueError("tasks 必须是任务 key 的数组")
    unknown = [str(x) for x in tasks if x not in TASK_BY_KEY]
    if unknown:
        raise ValueError(f"不认识的小浣熊任务：{'、'.join(sorted(unknown))}")
    picked = list(dict.fromkeys(tasks))
    return picked


def _daily_points_view(res) -> tuple[str, int, str, str]:
    """适配器 checkin 结果 → (status, 今日积分, message, code)。"""
    detail = res.detail or {}
    quota = detail.get("daily_points") or DEFAULT_DAILY_POINTS
    try:
        quota = int(round(float(quota)))
    except (TypeError, ValueError):
        quota = DEFAULT_DAILY_POINTS
    if res.result == "ok":
        gained = int(res.gained_points or quota)
        return "done", gained, res.message, res.code
    if res.result == "already":
        return "done", quota, res.message, res.code
    if res.result in ("inactive", "unsupported"):
        return "skipped", 0, res.message, res.code
    if res.result == "dry_run":
        return "skipped", 0, res.message, res.code
    if str(res.code or "") in ("manual_claim", "captcha_required"):
        # 滑块待领取（captcha_required）同样是「需人工」，下面客户端领取那一步照旧会先跑
        return "manual", 0, res.message, res.code
    return "failed", 0, res.message, res.code


def _balance_points(result) -> int | None:
    """balance() 结果 → 平台真实余额（整数）；失败或没带余额返回 None。"""
    if result is None or getattr(result, "result", "") != "ok":
        return None
    value = (getattr(result, "detail", None) or {}).get("points")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(round(value))
    if getattr(result, "points_after", 0):
        return int(result.points_after)
    return None


def _checkin_points(result) -> int | None:
    """checkin() 结果里回读到的平台余额（_with_balance 写入 points_after）。"""
    if result is None:
        return None
    try:
        value = int(result.points_after)
    except (TypeError, ValueError):
        value = 0
    return value if value > 0 else None


# ------------------------------------------------------------------ 执行
def run_account(account_id: int, opts: dict | None = None, *, force: bool = False) -> list[dict]:
    """对一个小浣熊账号跑每日任务，写 xhx_task_records，返回 runner 形态的 item 列表。"""
    opts = opts or {}
    wanted = select_keys(opts.get("tasks"))
    a = cs.get_account(account_id)
    if not a:
        return [_item("daily_points", "failed", "账号不存在", code="no_account")]
    if a["platform"] != PLATFORM:
        return [_item("daily_points", "unsupported", "小浣熊每日任务只支持办公小浣熊（xiaohuanxiong）账号", code="unsupported")]
    today = config.today().isoformat()
    items: list[dict] = []
    with account_lock(account_id):
        adapter = channel_service.build(a, dry_run=config.DRY_RUN)

        # 每天每账号的客户端动作最多一次会话：先做只读 / HTTP 判定，再决定要不要拉起客户端
        desktop = None
        daily_pending = None
        need_desktop_claim = False
        today_info: dict = {}
        daily_case: dict = {}
        daily_attempt = None
        need_desktop_checkin = False
        daily_sync: dict | None = None

        # 1) 每日积分：先只读判今日状态，再把「要不要点客户端」推迟到和今日打卡合并成一次会话
        daily_ctx: dict | None = None
        if "daily_points" in wanted:
            started = db.now()
            before_bal = adapter.balance() if not config.DRY_RUN else None
            points_before = _balance_points(before_bal)
            before_detail = (dict(before_bal.detail or {})
                             if before_bal is not None and before_bal.result == "ok" else {})
            daily_ctx = {"started": started, "points_before": points_before, "before_detail": before_detail}
            state = {} if config.DRY_RUN else (adapter.daily_state() or {})
            daily_res = None
            if config.DRY_RUN or state.get("claimed") or not xhx_desktop.available():
                # 已到账 / 演练 / 没装客户端：交给统一入口（内部仍会按需请客户端、并收口风控码）
                daily_res = cs.xhx_daily_points_checkin(adapter, points_before, state=state)
            else:
                # 装了官方客户端且今日未到账：直接真点「领取积分」（滑块由客户端自己完成），
                # 不再先发那条带着「官方客户端」头、却不是客户端发的 HTTP 发放——它不发积分，
                # 只会让平台按「非官方客户端访问」把账号标记出来（200109 原文）。
                need_desktop_claim = True
            if daily_res is not None:
                _after(a, daily_res)
                status, points, message, code = _daily_points_view(daily_res)
                daily_pending = {"res": daily_res, "status": status, "points": points, "message": message,
                                 "code": code, **daily_ctx}

        # 2a) 社区今日打卡预检查（只读）：今日未打卡且活动进行中 → 需要客户端点「去打卡」
        if "community_daily" in wanted:
            today_info = adapter.community_today()
            if (today_info.get("ok") and not today_info.get("today_checked_in")
                    and str(today_info.get("activity_status") or "active").lower() == "active"):
                daily_case = adapter.today_case()
                need_desktop_checkin = True

        # 2b) 桌面客户端：退出正在运行的客户端 → 切到本账号 → 一个会话内领取积分 / 去打卡 → 退出并还原
        if need_desktop_claim and need_desktop_checkin and xhx_desktop.available():
            info: dict = {}
            desktop, daily_attempt = xhx_desktop.claim_and_checkin_in_one_session(adapter, daily_case, info=info)
            _save_desktop_credential(a, info)
        else:
            if need_desktop_claim:
                info = {}
                desktop = xhx_desktop.claim_daily_points(adapter, info=info)
                _save_desktop_credential(a, info)
            if need_desktop_checkin:
                info = {}
                daily_attempt = xhx_desktop.community_daily_checkin(adapter, daily_case, info=info)
                _save_desktop_credential(a, info)

        # 2c) 客户端领取的结论并回签到判定（与今日打卡共用同一次会话时也走这里）
        if need_desktop_claim and daily_ctx is not None:
            daily_res = cs.xhx_claim_outcome(adapter, desktop or {}, daily_ctx["points_before"])
            _after(a, daily_res)
            status, points, message, code = _daily_points_view(daily_res)
            daily_pending = {"res": daily_res, "status": status, "points": points, "message": message,
                             "code": code, **daily_ctx}

        if daily_pending is not None:
            res = daily_pending["res"]
            status = daily_pending["status"]
            points = daily_pending["points"]
            message = daily_pending["message"]
            code = daily_pending["code"]
            points_before = daily_pending.get("points_before")
            before_detail = daily_pending.get("before_detail") or {}
            claimed_by = ""
            retry_after = int(res.retry_after or 0)
            channel = "http"
            source = source_label = ""
            desk_detail = (res.detail or {}).get("desktop")
            desktop = desk_detail if isinstance(desk_detail, dict) else None
            risk_code = str((res.detail or {}).get("risk_code") or "")
            if desktop is not None:
                channel = "cdp"                     # 这次结论来自官方客户端，通道照实写
                if desktop.get("ok"):
                    status = "done"
                    points = int(desktop.get("points") or points or DEFAULT_DAILY_POINTS)
                    message = str(res.message or desktop.get("message") or message)
                    code = ""
                    if desktop.get("code") == "desktop_claimed":
                        claimed_by, source, source_label = "client", "platform_client", "平台客户端领取"
                    else:
                        claimed_by, source, source_label = "already", "platform_client", "平台客户端回读已到账"
                else:
                    source, source_label = "client_failed", "客户端领取失败"
                    desk_code = str(desktop.get("code") or "")
                    if risk_code:
                        # 风控码已由 checkin_service 收口：200109 记可补跑的失败 + 按平台说的退避，
                        # 200114 记终态。这里只把 code 换成平台那个码（别显示成客户端自己的错误码）。
                        code = risk_code
                    elif desk_code in xhx_desktop.TRANSIENT_CODES:
                        # 客户端瞬时失败（点击超时 / 起不来 / 页面没就绪）：记 failed 才会被补跑阶梯重试，
                        # manual 在补跑阶梯里是不重试的终态，等于把活丢回给人。
                        status = "failed"
                        code = desk_code
                        retry_after = retry_after or xhx_desktop.RETRY_SECONDS
                    else:
                        # 不是瞬时问题（没装客户端这类配置问题）：仍是 manual + 原码（滑块待领取），
                        # 但下一步写进 detail.next_action —— 别让人只看到「需人工」三个字
                        # （2026-12-29：detail.next_action=install_client + 具体路径 / update_client 等）
                        status = "manual"
            elif res.result == "ok":
                claimed_by, channel, source, source_label = "http", "http", "http_grant", "HTTP 每日积分发放"
            elif res.result == "already":
                claimed_by, channel, source, source_label = "already", "http", "platform_already", "平台已到账"
            elif not claimed_by and status != "skipped":
                source, source_label = "http_failed", "HTTP 领取失败"
            # points 是面板显示的「今日每日积分额度」（已到账即 300）；真正本次新到账的积分只算 ok 那一次，
            # 否则 runner 的积分流水会在 already 的重跑里重复记 +300（已踩过）
            retry_after = int(retry_after or 0)
            gained = int(res.gained_points or 0) if res.result == "ok" else 0
            if desktop and desktop.get("ok") and desktop.get("code") == "desktop_claimed":
                gained = int(desktop.get("points") or 0)
            detail = {"granted": (res.detail or {}).get("granted"),
                      "daily_points": (res.detail or {}).get("daily_points"),
                      "status": (res.detail or {}).get("status"),
                      "gain": gained}
            if desktop is not None:
                detail["desktop"] = {"ok": bool(desktop.get("ok")), "code": desktop.get("code"),
                                     "points": int(desktop.get("points") or 0),
                                     "message": desktop.get("message") or ""}
            if risk_code:
                # 平台风控码 + 下一步动作结构化落库：面板 / 日报按 code 取词，不靠中文硬编码
                detail["risk_code"] = risk_code
            if (res.detail or {}).get("next_action"):
                detail["next_action"] = str((res.detail or {}).get("next_action") or "")
                detail["next_action_hint"] = str((res.detail or {}).get("next_action_hint") or "")
            if retry_after:
                detail["retry_after"] = retry_after
            after_detail = before_detail
            points_after = None
            if status == "done" and not config.DRY_RUN:
                after_bal = None
                if claimed_by in ("http", "client"):
                    try:
                        after_bal = adapter.balance()
                    except Exception:                # noqa: BLE001 - 回读余额失败不影响已确认的到账结论
                        after_bal = None
                    if after_bal is not None and after_bal.result == "ok":
                        after_detail = dict(after_bal.detail or {})
                    points_after = _balance_points(after_bal)
                if points_after is None:
                    points_after = _checkin_points(res)
                if points_after is None:
                    points_after = points_before
            elif status != "skipped":
                points_after = _checkin_points(res)
                if points_after is None:
                    points_after = points_before
            finished = db.now()
            _save_record(account_id, today, "daily_points", status, points=points, message=message, detail=detail)
            # 需人工（滑块待领取）记 manual：不是失败，也不算已领。以前这里一律落 failed，
            # 「只剩人去过滑块」就被算进连续失败与失败告警（2026-12-29 口径）。
            result = ("ok" if status == "done" else
                      ("inactive" if status == "skipped" else (MANUAL if status == "manual" else "failed")))
            if res.result == "restricted":
                # 200114 这类平台明确拒绝：必须是终态，别让补跑阶梯当成瞬时失败反复空打
                result = "restricted"
            items.append(_item("daily_points", result, message, points=gained, code=code,
                               retry_after=retry_after,
                               detail={"status": status, "daily_points": points,
                                       **({"retry_after": retry_after} if retry_after else {}),
                                       **({"risk_code": risk_code,
                                           "next_action": detail.get("next_action") or "",
                                           "next_action_hint": detail.get("next_action_hint") or ""}
                                          if risk_code else {})}))
            if status != "skipped":
                if status == "done" and claimed_by in ("http", "client") and gained > 0:
                    record_result = "ok"
                elif status == "done":
                    record_result = "already"
                else:
                    record_result = "failed"
                daily_sync = {
                    "result": record_result, "gained": gained if record_result == "ok" else 0,
                    "points_before": points_before, "points_after": points_after,
                    "message": message, "code": "" if record_result in ("ok", "already") else code,
                    "channel": channel, "started": daily_pending.get("started"), "finished": finished,
                    "source": source, "source_label": source_label,
                    "detail": {**detail, "source": source, "source_label": source_label},
                    "expiry_detail": after_detail,
                }

        # 2c) 社区 21 天打卡 / 今日打卡（HTTP 自动部分与落库）
        community_unit = None
        if "community_checkin" in wanted or "community_daily" in wanted:
            if "community_checkin" in wanted:
                from . import runner
                units = runner.run_action(account_id, "community_checkin", force=True if force else None)
                community_unit = units[0] if units else None
            else:
                status_info = adapter.community_status()
                community_unit = {"result": "ok" if status_info.get("ok") else "failed", "code": "",
                                  "message": status_info.get("error") or "", "detail": status_info}

            unit = community_unit or {}
            detail = dict(unit.get("detail") or {})
            ccode = str(unit.get("code") or "")
            cresult = str(unit.get("result") or "failed")
            checked_today = bool(detail.get("today_checked_in")) or bool(today_info.get("today_checked_in"))
            total_days = detail.get("total_checkin_days")
            launch_url = detail.get("launch_url") or ""
            today_case = detail.get("today_case") or ""
            if not launch_url and daily_case.get("example_id"):
                launch_url = (f"office-raccoon://scenario?exampleId="
                              f"{quote(str(daily_case['example_id']), safe='')}&source=checkin")
            if not today_case:
                today_case = str(daily_case.get("name") or "")
            draws = detail.get("draws") or []
            draw_count = detail.get("draw_count")
            nut_balance = detail.get("nut_balance")
            notes = detail.get("notes") or []
            if cresult in ("ok", "already"):
                auto_status = "done"
            elif cresult == "failed" and ccode == "desktop_required":
                # 今日打卡还没完成：不能标「已完成」（与 community_daily 一致记需人工）
                auto_status = "manual"
            elif cresult in ("inactive", "unsupported", "dry_run"):
                auto_status = "skipped"
            else:
                auto_status = "failed"
            if "community_checkin" in wanted:
                parts = []
                if auto_status == "done":
                    if total_days is not None:
                        parts.append(f"累计打卡 {total_days} 天")
                    if isinstance(draw_count, (int, float)):
                        parts.append(f"剩余抽奖 {int(draw_count)} 次")
                    if nut_balance is not None:
                        parts.append(f"坚果 {nut_balance}")
                    if draws:
                        parts.append("抽中：" + "、".join(str(d.get("prize") or "") for d in draws if isinstance(d, dict)))
                    message = ("社区自动部分已同步（" + "，".join(parts) + "）") if parts else (unit.get("message") or "社区自动部分已同步")
                else:
                    message = unit.get("message") or "社区打卡失败"
                if notes and auto_status != "done":
                    message += "；" + "；".join(str(n) for n in notes)
                _save_record(account_id, today, "community_checkin", auto_status,
                             message=message, detail={"today_checked_in": checked_today,
                                                      "total_checkin_days": total_days, "draws": draws,
                                                      "draw_count": draw_count, "nut_balance": nut_balance})
                result = "ok" if auto_status == "done" else ("inactive" if auto_status == "skipped" else "failed")
                items.append(_item("community_checkin", result, message, code=ccode,
                                   detail={"today_checked_in": checked_today,
                                           "total_checkin_days": total_days, "draws": draws,
                                           "draw_count": draw_count, "nut_balance": nut_balance}))
            if "community_daily" in wanted:
                if cresult in ("inactive", "unsupported", "dry_run"):
                    daily_status, daily_msg, daily_code = "skipped", unit.get("message") or "社区活动未进行", ccode
                elif checked_today:
                    daily_status = "done"
                    daily_msg = f"今日社区打卡已完成（累计 {total_days if total_days is not None else '-'} 天）"
                    daily_code = ""
                else:
                    daily_status = "manual"
                    daily_code = "desktop_required"
                    daily_msg = "今日打卡需在小浣熊桌面端发送今日案例首轮生成"
                    if today_case:
                        daily_msg += f"「{today_case}」"
                    if daily_attempt and not daily_attempt.get("ok"):
                        daily_msg += (f"；自动经桌面客户端："
                                      f"{daily_attempt.get('message') or daily_attempt.get('code')}")
                    if launch_url:
                        daily_msg += "；用面板上的「用桌面端打开今日案例」唤起桌面端"
                daily_detail = {"today_checked_in": checked_today, "total_checkin_days": total_days,
                                "launch_url": launch_url, "today_case": today_case}
                if daily_attempt is not None:
                    daily_detail["desktop"] = {"ok": bool(daily_attempt.get("ok")),
                                               "code": daily_attempt.get("code") or "",
                                               "message": daily_attempt.get("message") or ""}
                _save_record(account_id, today, "community_daily", daily_status, message=daily_msg,
                             detail=daily_detail)
                result = "ok" if daily_status == "done" else ("inactive" if daily_status == "skipped" else "failed")
                items.append(_item("community_daily", result, daily_msg, code=daily_code,
                                   detail={"today_checked_in": checked_today, "launch_url": launch_url,
                                           "today_case": today_case, "total_checkin_days": total_days}))

        # 3) 新人任务 / 邀请：只读核对
        if "newcomer_tasks" in wanted or "invite_friends" in wanted:
            tres = adapter.task_states()
            _after(a, tres)
            tdetail = dict(tres.detail or {})
            if tres.result != "ok":
                if "newcomer_tasks" in wanted:
                    _save_record(account_id, today, "newcomer_tasks", "failed", message=tres.message)
                    items.append(_item("newcomer_tasks", "failed", tres.message, code=tres.code))
                if "invite_friends" in wanted:
                    _save_record(account_id, today, "invite_friends", "failed", message=tres.message)
                    items.append(_item("invite_friends", "failed", tres.message, code=tres.code))
            else:
                newcomer = tdetail.get("newcomer") or []
                invitee = tdetail.get("invitee") or []
                invite = tdetail.get("invite") or {}
                if "newcomer_tasks" in wanted:
                    items_all = newcomer + invitee
                    done = sum(1 for x in items_all if x.get("completed"))
                    total = len(items_all)
                    pending_names = [x.get("name") for x in items_all if not x.get("completed")]
                    if done >= total and total:
                        status, msg = "done", f"新人任务已全部完成（{done}/{total}）"
                    else:
                        status = "manual" if done < total else "done"
                        msg = f"新人任务已完成 {done}/{total}" + ("；未完成：" + "、".join(pending_names) if pending_names else "")
                    _save_record(account_id, today, "newcomer_tasks", status, message=msg,
                                 detail={"newcomer": newcomer, "invitee": invitee, "done": done, "total": total})
                    # 未完成的项（30 日内首次付费 / 被邀请人后续行为）要等平台侧业务条件，自动化再做一百次
                    # 也还是 4/5：记 manual 而不是 failed——补跑阶梯不重试，任务结论不算失败，平台原文照带
                    result = "ok" if status == "done" else MANUAL
                    items.append(_item("newcomer_tasks", result, msg, code="" if result == "ok" else "unfinished",
                                       detail={"newcomer": newcomer, "invitee": invitee, "done": done, "total": total}))
                if "invite_friends" in wanted:
                    count = int(invite.get("registered_invitee_count") or 0)
                    granted = int(invite.get("granted_points") or 0)
                    if count > 0:
                        status, msg = "done", f"已邀请 {count} 人，累计邀请奖励 {granted} 积分"
                    else:
                        status, msg = "pending", "还没有邀请记录（每邀请 1 位新用户 3000 积分）"
                    code = "" if status == "done" else "no_invitee"
                    _save_record(account_id, today, "invite_friends", status, message=msg, detail=invite)
                    result = "ok" if status == "done" else "inactive"
                    items.append(_item("invite_friends", result, msg, code=code, detail=invite))

        # 4) 积分余额（只读）
        if "points_balance" in wanted:
            bal = adapter.balance()
            _after(a, bal)
            if bal.result == "ok":
                pts = bal.detail.get("points")
                _save_record(account_id, today, "points_balance", "done",
                             message=bal.message,
                             detail={"points": pts, "points_exact": bal.detail.get("points_exact"),
                                     "buckets": bal.detail.get("buckets")})
                items.append(_item("points_balance", "ok", bal.message,
                                   detail={"points": pts, "buckets": bal.detail.get("buckets")}))
            else:
                _save_record(account_id, today, "points_balance", "failed", message=bal.message)
                items.append(_item("points_balance", "failed", bal.message, code=bal.code))
        # 所有任务落库后再同步签到记录/积分账本：此时平台累计打卡天数已可从社区记录读到
        if daily_sync is not None and not config.DRY_RUN:
            _sync_daily_checkin(account_id, a, today, daily_sync)
    return items


def _sync_daily_checkin(account_id: int, a, today: str, info: dict) -> None:
    """把每日积分的真实结果同步进 checkin_records / 积分账本（和签到路径同一套落库口径）。"""
    platform_days = _platform_checkin_days(account_id)
    detail = dict(info.get("detail") or {})
    if platform_days is None:
        existing = db.one("SELECT result FROM checkin_records WHERE account_id = ? AND checkin_date = ?",
                          (account_id, today))
        streak = cs._calc_streak(account_id)
        if info.get("result") in ("ok", "already") and not (
                existing is not None and existing["result"] in ("ok", "already")):
            streak += 1
        streak_source = "local"
    else:
        streak = int(platform_days)
        streak_source = "platform_checkin"
        detail["total_checkin_days"] = platform_days
    detail["streak_source"] = streak_source
    cs.sync_claim_record(
        a, today, result=info.get("result") or "failed", gained=int(info.get("gained") or 0),
        points_before=info.get("points_before"), points_after=info.get("points_after"),
        streak_days=streak, detail=detail, message=info.get("message") or "",
        code=info.get("code") or "", channel=info.get("channel") or "",
        started_at=info.get("started"), finished_at=info.get("finished"),
        expiry_detail=info.get("expiry_detail"))


def run_rotation(account_ids: list[int] | None = None, opts: dict | None = None, *, force: bool = False) -> list[dict]:
    """按账号轮换跑小浣熊每日任务：逐个账号「退出客户端 → 切到该账号 → 领取积分 / 社区打卡 → 退出客户端」。

    单账号出错只记在该账号的结果里，继续后面的账号；不传 account_ids 时按 id 顺序跑全部启用中的小浣熊账号。
    定时任务 08:25 的「小浣熊每日任务」由 task_service 按账号顺序逐个调 run_account，同一条轮换路径。
    返回带 account_id / alias 的 runner 形态 item 列表。
    """
    opts = opts or {}
    if account_ids is None:
        account_ids = [r["id"] for r in db.all(
            "SELECT id FROM accounts WHERE platform = ? AND deleted_at IS NULL AND status = 'active' ORDER BY id",
            (PLATFORM,))]
    out: list[dict] = []
    for raw in account_ids:
        try:
            aid = int(raw)
        except (TypeError, ValueError):
            out.append({"account_id": None, "alias": "",
                        **_item("daily_points", "failed", "账号 id 不合法", code="bad_account")})
            continue
        account = cs.get_account(aid)
        alias = account["alias"] if account else ""
        try:
            items = run_account(aid, opts, force=force)
        except Exception as e:                           # noqa: BLE001 - 单个账号异常不影响后续账号轮换
            runlog.warn("task", f"小浣熊账号 #{aid} 轮换执行出错：{type(e).__name__}: {e}")
            items = [_item("daily_points", "failed", f"执行出错：{type(e).__name__}: {e}", code="exception")]
        for item in items:
            row = dict(item)
            row["account_id"] = aid
            row["alias"] = alias
            out.append(row)
    return out


# ------------------------------------------------------------------ dry-run 预览（只读）
def preview(account_id: int, opts: dict | None = None) -> dict:
    """小浣熊每日任务的 dry-run 预览：按任务定义 + 今日本地记录给出将执行项、预计积分 / 写请求与风险。"""
    from .action_preview import account_preview, preview_item
    opts = opts or {}
    wanted = select_keys(opts.get("tasks"))
    a = cs.get_account(account_id)
    if not a:
        return account_preview({"id": int(account_id), "alias": f"#{account_id}",
                                "platform": PLATFORM, "status": "missing"},
                               supported=False, skip_reason="账号不存在")
    if a["platform"] != PLATFORM:
        return account_preview(a, supported=False, skip_reason="小浣熊每日任务只支持办公小浣熊（xiaohuanxiong）账号")
    today = config.today().isoformat()
    rows = {row["task_key"]: row for row in db.all(
        "SELECT * FROM xhx_task_records WHERE account_id = ? AND run_date = ?", (account_id, today))}
    warnings = []
    if a["status"] != "active":
        warnings.append("账号未启用（真实执行可能失败）")
    items = []
    for key in wanted:
        meta = TASK_BY_KEY.get(key, {})
        name = meta.get("name", key)
        row = rows.get(key)
        if key == "daily_points":
            if row and row["status"] == "done":
                items.append(preview_item(key, name, mode="auto", will_run=False,
                                          message="今日已记录完成（运行时仍会先查平台状态，已领取不会重复写请求）"))
            else:
                items.append(preview_item(
                    key, name, mode="auto", will_run=True, expected_points=DEFAULT_DAILY_POINTS,
                    expected_writes=1, expected_consumption="不消耗积分",
                    risk="若登录发放接口没到账，会接管官方桌面客户端点「领取积分」（客户端自己完成滑块验证）",
                    message=f"预计 +{DEFAULT_DAILY_POINTS} 积分：先查领取状态，未到账才发写请求"))
        elif key == "community_checkin":
            if row and row["status"] == "done":
                items.append(preview_item(key, name, mode="auto", will_run=False,
                                          message="今日社区打卡自动部分已完成"))
            else:
                items.append(preview_item(
                    key, name, mode="auto", will_run=True, expected_writes=3,
                    expected_consumption="不额外消耗积分；会使用当日补签 / 转盘次数",
                    risk="同意规则 / 补签 / 领累计奖励 / 转盘抽奖会发写请求，使用当日次数（先查后领）",
                    message="按平台状态决定是否同意规则、补签、领奖或转盘（最多 3 次写请求）"))
        elif key == "community_daily":
            if row and row["status"] == "done":
                items.append(preview_item(key, name, mode="auto", will_run=False, message="今日社区打卡已完成"))
            else:
                items.append(preview_item(
                    key, name, mode="auto", will_run=True, expected_writes=0,
                    risk="会接管官方桌面客户端点「去打卡」→「发送」，真实发送今日案例首轮生成（会短暂控制客户端）",
                    message="经官方桌面客户端发送今日案例首轮生成（客户端不在时记需人工）"))
        elif key in ("newcomer_tasks", "invite_friends", "points_balance"):
            items.append(preview_item(key, name, mode="info", will_run=True, expected_writes=0,
                                      message="只读核对，不产生写请求"))
        else:
            items.append(preview_item(key, name, mode="info", will_run=False, message="未知任务"))
    skip = "" if any(it["will_run"] for it in items) else "今天选中的任务都已完成或已处理（幂等跳过）"
    return account_preview(a, items=items, warnings=warnings, skip_reason=skip)


# ------------------------------------------------------------------ 面板数据
def _task_view(row) -> dict:
    detail = db.loads(row["detail_json"], {}) or {}
    return {"key": row["task_key"], "name": row["task_name"] or TASK_BY_KEY.get(row["task_key"], {}).get("name", ""),
            "status": row["status"], "status_label": STATUS_LABELS.get(row["status"], row["status"]),
            "points": int(row["points"] or 0), "message": row["message"] or "",
            "attempts": int(row["attempts"] or 1),
            "started_at": row["started_at"], "finished_at": row["finished_at"], "updated_at": row["updated_at"],
            "detail": detail}


def _daily_points_streak(records: list[dict], today: str) -> int:
    """本机连续完成每日积分的天数（辅助字段）：从今天（或最近一天）往前数 status=done 的连续天数。"""
    by_day = {r["run_date"]: r for r in records if r["task_key"] == "daily_points"}
    if not by_day:
        return 0
    today = str(today)
    current = today if (today in by_day and by_day[today]["status"] == "done") else None
    if current is None:
        earlier = sorted(d for d in by_day if d < today and by_day[d]["status"] == "done")
        if not earlier:
            return 0
        current = max(earlier)
    count = 0
    while True:
        row = by_day.get(current)
        if not row or row["status"] != "done":
            break
        count += 1
        current = (date.fromisoformat(current) - timedelta(days=1)).isoformat()
    return count


def _streak(records: list[dict], today: str) -> int:
    """兼容旧调用：本地每日积分连续天数。面板的 streak_days 口径见 _platform_checkin_days。"""
    return _daily_points_streak(records, today)


def _platform_checkin_days(account_id: int) -> int | None:
    """平台侧真实累计打卡天数：取该账号最近一条社区记录 detail.total_checkin_days（日历/资产真值）。

    不看 days 窗口、不看本地每日积分连续天数：面板上 #41 应显示平台累计 7 天，而不是本机记录 2 天。
    没同步过社区记录（或旧记录没带该字段）返回 None，由调用方退回本地每日积分连续天数。
    """
    rows = db.all(
        "SELECT detail_json FROM xhx_task_records WHERE account_id = ? "
        "AND task_key IN ('community_checkin', 'community_daily') "
        "ORDER BY run_date DESC, updated_at DESC, id DESC LIMIT 30", (account_id,))
    for row in rows:
        detail = db.loads(row["detail_json"], {})
        if not isinstance(detail, dict):
            continue
        value = detail.get("total_checkin_days")
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)) and value >= 0:
            return int(value)
        if isinstance(value, str) and value.strip().isdigit():
            return int(value.strip())
    return None


def overview(account_id: int | None = None, days: int = 7) -> dict:
    """面板数据：今日各账号每项任务状态 / 积分、汇总、最近 N 天历史。"""
    try:
        days = int(days or 7)
    except (TypeError, ValueError):
        days = 7
    days = max(1, min(days, 90))
    today_date = config.today()
    today = today_date.isoformat()
    start = (today_date - timedelta(days=days - 1)).isoformat()

    accounts = db.all("SELECT id, alias, status FROM accounts WHERE platform = ? AND deleted_at IS NULL ORDER BY id", (PLATFORM,))
    if account_id is not None:
        accounts = [a for a in accounts if a["id"] == account_id]
    ids = [a["id"] for a in accounts]
    rows = []
    if ids:
        marks = ",".join("?" for _ in ids)
        rows = db.all(f"SELECT * FROM xhx_task_records WHERE account_id IN ({marks}) AND run_date >= ? AND run_date <= ? "
                      f"ORDER BY run_date DESC, account_id, id", (*ids, start, today))
    by_account = {a["id"]: a for a in accounts}
    groups: dict[str, dict] = {}
    all_records_by_account: dict[int, list[dict]] = {aid: [] for aid in ids}
    for row in rows:
        all_records_by_account.setdefault(row["account_id"], []).append(dict(row))
    for row in rows:
        acct = by_account.get(row["account_id"])
        if not acct:
            continue
        group = groups.setdefault(row["run_date"], {"date": row["run_date"], "accounts": {}})
        slot = group["accounts"].setdefault(row["account_id"], {"account_id": row["account_id"],
                                                                   "alias": acct["alias"], "account_status": acct["status"],
                                                                   "tasks": [], "points": 0})
        task = _task_view(row)
        slot["tasks"].append(task)
        slot["points"] += task["points"]
    task_order = {key: i for i, key in enumerate(TASK_KEYS)}
    day_groups = []
    for date in sorted(groups, reverse=True):
        group = groups[date]
        slots = []
        for slot in sorted(group["accounts"].values(), key=lambda s: s["account_id"]):
            slot["tasks"].sort(key=lambda t: task_order.get(t["key"], 99))
            slot["total"] = len(slot["tasks"])
            slot["done"] = sum(1 for t in slot["tasks"] if t["status"] == "done")
            slot["manual"] = sum(1 for t in slot["tasks"] if t["status"] == "manual")
            slot["failed"] = sum(1 for t in slot["tasks"] if t["status"] == "failed")
            slots.append(slot)
        day_groups.append({"date": date, "accounts": slots,
                           "points": sum(s["points"] for s in slots),
                           "done": sum(s["done"] for s in slots),
                           "manual": sum(s["manual"] for s in slots),
                           "failed": sum(s["failed"] for s in slots),
                           "total": sum(s["total"] for s in slots)})

    today_group = next((g for g in day_groups if g["date"] == today), None)
    today_slots = {s["account_id"]: s for s in (today_group or {}).get("accounts", [])}
    account_cards = []
    for acct in accounts:
        aid = acct["id"]
        slot = today_slots.get(aid) or {"tasks": [], "points": 0, "done": 0, "manual": 0, "failed": 0, "total": 0}
        bal_task = next((t for t in slot["tasks"] if t["key"] == "points_balance"), None)
        balance = (bal_task or {}).get("detail", {}).get("points")
        last = db.one("SELECT MAX(updated_at) AS last_run FROM xhx_task_records WHERE account_id = ?", (aid,))
        records = all_records_by_account.get(aid, [])
        daily_streak = _daily_points_streak(records, today)
        checkin_days = _platform_checkin_days(aid)
        account_cards.append({
            "id": aid, "alias": acct["alias"], "status": acct["status"],
            "today_points": slot["points"], "balance": balance,
            "done": slot["done"], "manual": slot["manual"], "failed": slot["failed"], "total": slot["total"],
            # streak_days 沿用字段名给面板：口径是平台侧累计打卡天数，没同步过社区记录才退回本地每日积分连续天数
            "streak_days": checkin_days if checkin_days is not None else daily_streak,
            "streak_source": "platform_checkin" if checkin_days is not None else "local_daily_points",
            "checkin_days": checkin_days,
            "daily_points_streak": daily_streak,
            "last_run": (last["last_run"] if last else None),
        })

    window_points = sum(g["points"] for g in day_groups)
    window_done = sum(g["done"] for g in day_groups)
    window_failed = sum(g["failed"] for g in day_groups)
    summary = {
        "today": {"date": today, "accounts": len(accounts),
                  "tasks": sum(s["total"] for s in today_slots.values()),
                  "done": sum(s["done"] for s in today_slots.values()),
                  "manual": sum(s["manual"] for s in today_slots.values()),
                  "failed": sum(s["failed"] for s in today_slots.values()),
                  "points": sum(s["points"] for s in today_slots.values()),
                  "balance": sum(c["balance"] for c in account_cards if isinstance(c["balance"], (int, float))) if account_cards else 0},
        "window": {"days": days, "points": window_points, "done": window_done, "failed": window_failed,
                   "accounts": len(accounts)},
    }
    return {"ok": True, "days": days, "date": today, "accounts": account_cards, "summary": summary,
            "groups": day_groups, "definitions": [dict(t) for t in DAILY_TASKS]}
