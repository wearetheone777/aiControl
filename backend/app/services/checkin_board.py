"""F132 每日签到状态面板：按日期把每个账号的签到结果摊开成一张清单。

口径（只读聚合，不改写任何记录）：
  · 成功 success      result=ok
  · 已签 already      result=already
  · 无活动 no_activity result in inactive / unsupported / no_entry（与 F13 七态「无可领」一致）
  · 未成功 failed     其余结果：failed / no_session / device_rejected / restricted / channel_blocked / cooldown 与未知结果
  · 未参与 not_run    当天没有签到记录（账号仍列出；停用 / 失效 / 回收站账号带 account_status 标注）

每条记录带 alias（用户起的别名）与 username（平台昵称 / 用户名，口径同账号详情与全局搜索；
取不到为空串，绝不拿别名冒充），同平台多个账号靠 username 区分。

概览数字由逐账号行现算，分类之和等于覆盖账号数；账本净增取 point_ledgers 当天 change 合计（与 /api/dashboard 同口径）。
失败原因原文取 detail_json.message（缺失时回落到 detail_json.failed 第一条），并原样带回 detail 供展开诊断；
通道列是空串时回落到 detail.channel（早期客户端通道写在 detail 里），仍为空由前端显示「未记录」。

余额口径：无签到接口（result=unsupported）或本次明确无成功写请求的行，签到后余额沿用签到前读数，
points_after_basis="unchanged"、delta=0，并附 points_change_kind="unchanged" / points_change_label="余额未变"；
正常前后差值行 points_change_kind="delta"（"积分变动"），余额取不到的行为 "unknown"（"余额未知"）。
"""
from __future__ import annotations

from datetime import date, timedelta

from .. import config, db, security
from ..adapters import registry
from ..adapters.factory import REAL_ADAPTERS, is_mock_credential
from . import account_identity, rerun_policy, result_state
from . import checkin_service as cs
from . import credit_service as credits

NO_ACTIVITY_RESULTS = ("inactive", "unsupported", "no_entry")
SUMMARY_STATES = ("success", "already", "failed", "no_activity", "not_run")
# 明确不可能发出签到写请求、且结果码不属于「写请求已发出但结果未知」的结果：余额不会因本次动作改变
NO_WRITE_RESULTS = ("unsupported", "inactive", "no_entry", "cooldown", "device_rejected",
                    "restricted", "channel_blocked")


def parse_day(value: str | None) -> date:
    """日期参数：缺省取今天，只接受 YYYY-MM-DD。"""
    if value is None or str(value).strip() == "":
        return config.today()
    text = str(value).strip()
    if len(text) != 10:
        raise ValueError("date 必须是 YYYY-MM-DD")
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValueError("date 必须是 YYYY-MM-DD") from None


def state_of(result: str | None) -> str:
    """适配器结果码 → 面板五态。无活动先判（no_entry 同时在 PROBLEM_RESULTS 与无活动集合里）。"""
    if not result:
        return "not_run"
    if result == "ok":
        return "success"
    if result == "already":
        return "already"
    if result in NO_ACTIVITY_RESULTS:
        return "no_activity"
    return "failed"


def _message_of(detail: dict) -> str:
    message = detail.get("message")
    if isinstance(message, str) and message.strip():
        return message
    failed = detail.get("failed")
    if isinstance(failed, list):
        for item in failed:
            if isinstance(item, str) and item.strip():
                return item
    return ""


def _failed_list(detail: dict) -> list[str]:
    raw = detail.get("failed")
    if not isinstance(raw, list):
        return []
    return [str(item) for item in raw if isinstance(item, str) and str(item).strip()]


def _username_of(account: dict) -> str:
    """平台昵称 / 用户名（与账号详情、全局搜索同一口径）：凭据解不开或演示凭据返回空串，不拿别名冒充。"""
    platform = account.get("platform") or ""
    try:
        text = security.decrypt(account.get("credential_ref") or "") if account.get("credential_ref") else ""
    except Exception:
        text = ""
    try:
        known = platform in REAL_ADAPTERS or platform in registry.custom_keys()
        if is_mock_credential(text, strict=known):
            return ""
        return account_identity.username_of(platform, text) or ""
    except Exception:
        return ""


def _recent_days(today: date) -> list[dict]:
    """最近 7 天（含今天）每天的签到记录数 / 成功数 / 得分，给日期切换条用。"""
    start = today - timedelta(days=6)
    rows = db.all(
        "SELECT checkin_date, COUNT(*) AS n, "
        "COALESCE(SUM(CASE WHEN result = 'ok' THEN 1 ELSE 0 END), 0) AS ok, "
        "COALESCE(SUM(gained_points), 0) AS gained "
        "FROM checkin_records WHERE checkin_date >= ? AND checkin_date <= ? "
        "GROUP BY checkin_date", (start.isoformat(), today.isoformat()))
    by_day = {row["checkin_date"]: row for row in rows}
    out = []
    for back in range(6, -1, -1):
        day = (today - timedelta(days=back)).isoformat()
        row = by_day.get(day)
        out.append({"date": day, "total": int(row["n"]) if row else 0,
                    "success": int(row["ok"]) if row else 0,
                    "gained_points": int(row["gained"]) if row else 0})
    return out


def _balance_api_snapshots(day: str) -> dict:
    """当天由余额接口读到的真值（source=balance_api）：账号 id → {balance, ts}。

    只认 balance_api 这一种来源。旧版本把「没取到」写成 0 并标 reported，那类 0 分不清真假，
    一律不用——宁可继续显示未知，也不拿 0 冒充平台余额。
    """
    rows = db.all("SELECT account_id, balance, ts FROM balance_snapshots WHERE day = ? AND source = ?",
                  (day, "balance_api"))
    return {int(row["account_id"]): {"balance": row["balance"], "ts": row["ts"]} for row in rows}


def _points_after_of(detail: dict, before, after, result: str, code: str = "") -> tuple[int | None, str]:
    """看板口径的签到后余额与 basis（在 cs.points_after_of 之上补齐「无写请求 → unchanged」）。

    规则：
      · result == "unsupported"（且未声明 writes > 0）：适配器没有签到接口或本通道只读，本次零写请求，
        一律按签到前读数显示 unchanged——不受老记录 basis='' 或新记录 points_after_known=False 干扰。
      · 其它明确无写请求的结果（inactive / cooldown / …，排除 code=write_result_unknown）：
        cs.points_after_of 判成未知时同样沿用签到前读数；若返回 basis=''（老记录 before=0 等边界）补成 unchanged。
      · ok / already 等正常路径完全沿用 cs.points_after_of 的判定，不改写真值或真未知。
    """
    after_value, basis = cs.points_after_of(detail, before, after, result)
    no_write = result == "unsupported" or (result in NO_WRITE_RESULTS and code != "write_result_unknown")
    try:
        writes = int((detail or {}).get("writes") or 0) if isinstance(detail, dict) else 0
    except (TypeError, ValueError):
        writes = 0
    has_writes = writes > 0
    if no_write and not has_writes and result != "already":
        # already 保留 cs.points_after_of 原逻辑（平台已签过、本次无新写请求，但老记录占位 0 仍按未知处理）
        return int(before or 0), "unchanged"
    return after_value, basis


def _change_meta(after_value: int | None, after_basis: str) -> tuple[str, str]:
    """给看板 / 调用方一个直接的展示口径：余额未变（unchanged）/ 积分变动（delta）/ 余额未知（unknown）。"""
    if after_value is None or after_basis == "unknown":
        return "unknown", "余额未知"
    if after_basis == "unchanged":
        return "unchanged", "余额未变"
    return "delta", "积分变动"


def _item(account, rec, fallback: dict | None = None) -> dict:
    if not isinstance(account, dict):
        account = dict(account)
    tags = db.loads(account.get("tags") or "[]", [])
    base = {
        "account_id": account["id"],
        "alias": account.get("alias") or "",
        # 平台昵称 / 用户名：同平台多个账号靠它区分；取不到为空串，前端回落到别名
        "username": account.get("username") or "",
        "platform": account.get("platform") or "",
        "platform_name": registry.platform_name(account.get("platform") or ""),
        "account_status": account.get("status") or "active",
        "group_name": account.get("group_name") or "",
        "tags": tags if isinstance(tags, list) else [],
    }
    if rec is None:
        return {
            **base, "record_id": None, "has_record": False, "state": "not_run", "result": "",
            "code": "", "message": "", "failed": [], "detail": {}, "channel": "",
            "gained_points": 0, "points_before": None, "points_after": None, "delta": None,
            "points_known": False, "points_after_basis": "", "points_note": "",
            "points_change_kind": "", "points_change_label": "",
            "streak_days": 0, "streak_source": "", "attempts": 0,
            "started_at": None, "finished_at": None, "retry_after": 0, "retry_at": None,
            "retry_seconds": 0, "state_kind": "", "state_text": "", "checkin_after": None,
            # 当天没有记录：没有可重跑的目标（面板不画「重新跑」）
            "rerun": rerun_policy.decide_checkin(result="", has_record=False,
                                                 account_status=base["account_status"]),
        }
    detail = db.loads(rec["detail_json"], {})
    if not isinstance(detail, dict):
        detail = {}
    result = rec["result"] or ""
    keys = rec.keys()
    code = (rec["code"] if "code" in keys else "") or ""
    channel = (rec["channel"] if "channel" in keys else "") or detail.get("channel") or ""
    retry_after = int(detail.get("retry_after") or 0)
    checkin_after = detail.get("checkin_after")
    info = result_state.describe(result, code, retry_after, rec["finished_at"], checkin_after=checkin_after)
    before = int(rec["points_before"] or 0)
    after = int(rec["points_after"] or 0)
    # 「签到后余额」：平台没给时为 None，不当 0；delta 只在前后都已知时算
    after_value, after_basis = _points_after_of(detail, before, after, result, code)
    note = ""
    if after_value is None and result in ("ok", "already") and isinstance(fallback, dict):
        # 记录未知、但这天余额接口读到过真值（例如先点了「刷新余额」）：显示平台真值并注明读数时刻
        try:
            value = int(fallback.get("balance"))
        except (TypeError, ValueError):
            value = None
        if value is not None:
            after_value, after_basis = value, "balance_api"
            stamp = str(fallback.get("ts") or "")
            note = f"签到记录写入时没取到余额；此处是 {stamp[11:16] or '当天'} 平台实时余额接口的读数"
    if after_value is None:
        note = cs.points_after_note(detail)
    change_kind, change_label = _change_meta(after_value, after_basis)
    return {
        **base, "record_id": rec["id"], "has_record": True, "state": state_of(result),
        "result": result, "code": code,
        "message": _message_of(detail), "failed": _failed_list(detail),
        "detail": detail, "channel": channel,
        "gained_points": int(rec["gained_points"] or 0),
        "points_before": before, "points_after": after_value,
        "delta": (after_value - before) if after_value is not None else None,
        "points_known": after_value is not None, "points_after_basis": after_basis,
        "points_note": note,
        "points_change_kind": change_kind, "points_change_label": change_label,
        "streak_days": int(rec["streak_days"] or 0),
        "streak_source": cs.streak_source_of(detail),
        "attempts": int(rec["attempts"] or 1),
        "started_at": db.iso(rec["started_at"]), "finished_at": db.iso(rec["finished_at"]),
        "retry_after": retry_after, "retry_at": info.get("retry_at"),
        "retry_seconds": int(info.get("retry_after") or 0),
        "state_kind": info.get("kind", ""), "state_text": info.get("text", ""),
        "checkin_after": checkin_after,
        # 能不能手动重跑（终态失败 / 待完成条件 / 已成功 → allowed=false 且带原因）：
        # 与 /api/checkins/{id}/rerun 同一份判定，面板只认这一份，不在前端另写一套规则
        "rerun": rerun_policy.decide_checkin(result=result, code=code, detail=detail,
                                             account_status=base["account_status"],
                                             message=_message_of(detail)),
    }


def board(day: str | None = None) -> dict:
    """某一天的签到看板：概览 + 逐账号明细 + 最近 7 天日期条。"""
    today = config.today()
    target = parse_day(day)
    date_s = target.isoformat()

    recs = db.all("SELECT * FROM checkin_records WHERE checkin_date = ?", (date_s,))
    by_account = {rec["account_id"]: rec for rec in recs}
    # 当天余额接口读到的真值：一条查询预取，逐账号判断（不给每个账号各发一条 SQL）
    snapshots = _balance_api_snapshots(date_s)
    accounts = db.all(
        "SELECT id, platform, alias, credential_ref, status, channel, group_name, tags, credential_issued_at "
        "FROM accounts ORDER BY id")
    items = []
    for account in accounts:
        rec = by_account.pop(account["id"], None)
        if account["status"] == "deleted" and rec is None:
            continue
        row = dict(account)
        # 换过凭据后，换之前留下的当天失败记录不再算今日失败：按「未参与（今日未签）」显示（与账号概览同口径）
        if rec is not None and target == today and cs.stale_failure(row, rec):
            rec = None
        row["username"] = _username_of(row)
        items.append(_item(row, rec, snapshots.get(row["id"])))
    # 外键在正常情况下不会出现孤儿记录；真遇到了也列出来，不悄悄丢掉
    for account_id, rec in by_account.items():
        items.append(_item({"id": account_id, "platform": "", "alias": f"#{account_id}",
                            "status": "deleted", "channel": "", "group_name": "", "tags": "[]"}, rec))
    items.sort(key=lambda x: x["account_id"])

    counts = {key: sum(1 for item in items if item["state"] == key) for key in SUMMARY_STATES}
    participated = len(items) - counts["not_run"]
    gained_points = sum(item["gained_points"] for item in items if item["has_record"])
    attempts = sum(item["attempts"] for item in items if item["has_record"])
    # 账本净增与积分中心同一口径：回收站与演示账号的流水不计（by-platform / trend / 看板三处一致）
    ledger_points = credits.ledger_points_for_day(date_s)
    summary = {
        "date": date_s, "today": today.isoformat(),
        "accounts_total": len(items), "participated": participated,
        **counts,
        "gained_points": gained_points,
        "ledger_points": int(ledger_points),
        "attempts": attempts,
        "retrying": sum(1 for item in items if item["state"] == "failed" and item["retry_at"]),
    }
    return {
        "date": date_s, "today": today.isoformat(), "generated_at": db.now(),
        "summary": summary, "items": items, "recent_dates": _recent_days(today),
    }
