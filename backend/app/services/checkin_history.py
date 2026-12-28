"""账号签到历史（最近 N 天）：把某个账号逐日的签到结论摊成一条时间线。

口径与 /api/checkins/daily 同源——逐日直接复用 `checkin_board._item` 生成同一份日结论，
所以同一账号同一天在账号详情与签到页不会出现两种结论（五态只有一处实现，见 F132）。
本模块只补看板不关心的三样东西：

  · 未执行日：当天没有记录也占一行（state=not_run），绝不补一条「0 分」的假记录；
  · 失败分类：临时失败 / 终态失败 / 需重新登录 / 未知（取自 base.retryable 与 authfail 三段式）；
  · 是否重试过：attempts > 1。

未知口径（2026-12-26 #38 / #48 的同一套）：签到后余额取不到就是 None（points_known=False）；
ok / already 且余额未知、到账数也是 0 时，「获得积分」同样判未知（老版本把没取到写成 0）。
失败日与无活动日没有这个歧义——那天确实没得分，如实给 0，界面上按状态显示为「—」。
"""
from __future__ import annotations

from datetime import timedelta

from .. import config, db
from ..adapters import base
from .checkin_board import NO_ACTIVITY_RESULTS, SUMMARY_STATES
from .checkin_board import _item as board_item          # 与看板共用同一份日结论构造，口径不漂移
from .checkin_board import _message_of as board_message_of
from . import checkin_service as cs

DEFAULT_DAYS = 14              # 接口默认窗口
MAX_DAYS = 90                  # 上限：再长就该用 CSV 导出，不是这个列表要解决的
COLLAPSED_DAYS = 7             # 面板默认折叠显示最近 7 天，其余展开看
MESSAGE_LIMIT = 200            # 平台原文摘要的截断长度（列表里只放摘要，完整原文在记录详情）
ATTEMPTS_LOG_LIMIT = 6         # 逐次尝试只摊最近的几次（detail.attempts_log 最多留 20 条）

FAILURE_TEMPORARY = "temporary"
FAILURE_TERMINAL = "terminal"
FAILURE_RELOGIN = "relogin"
FAILURE_UNKNOWN = "unknown"
FAILURE_KINDS = (FAILURE_TEMPORARY, FAILURE_TERMINAL, FAILURE_RELOGIN, FAILURE_UNKNOWN)

# 凭据没了 / 客户端里登录的不是这个账号：重试多少次都一样，只能本人重新登录或重新导入
RELOGIN_CODES = ("no_credential", "client_account_mismatch", "client_account_missing")
# 续期 / 鉴权失败里「重试只会更糟」的两类（authfail 三段式），一并算「需重新登录」
RELOGIN_AUTH = ("revoked", "expired")


def _clip(text, limit: int = MESSAGE_LIMIT) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def failure_kind(result: str | None, code: str = "", detail: dict | None = None) -> str | None:
    """一条记录属于哪类失败；不是失败（成功 / 已领取 / 无活动 / 未执行）返回 None。

    判定顺序（越具体的越先判，别把「需重新登录」说成「临时失败」）：
      1. no_session，或凭据 / 客户端账号类结果码，或 authfail 判成 revoked / expired → relogin；
      2. base.retryable（冷却 / 限流 / 未知失败 / 非终态码失败）→ temporary；
      3. 终态结果码（设备被占 / 账号受限 / 渠道拦截）与 NO_RETRY_CODES → terminal；
      4. 剩下说不清的 → unknown（不猜成可重试，也不猜成终态）。
    """
    result = str(result or "")
    code = str(code or "")
    detail = detail if isinstance(detail, dict) else {}
    if not result or result in ("ok", "already") or result in NO_ACTIVITY_RESULTS:
        return None
    if result == "no_session" or code in RELOGIN_CODES:
        return FAILURE_RELOGIN
    if str(detail.get("auth_failure") or "") in RELOGIN_AUTH:
        return FAILURE_RELOGIN
    if base.retryable(result, code):
        return FAILURE_TEMPORARY
    if code in base.NO_RETRY_CODES or result in base.TERMINAL_RESULTS:
        return FAILURE_TERMINAL
    return FAILURE_UNKNOWN


def _gained(day_item: dict, state: str) -> tuple[int | None, bool]:
    """（获得积分, 是否已知）。未知一律 None——绝不拿 0 冒充「没取到」。"""
    if state == "not_run":
        return None, False
    value = int(day_item.get("gained_points") or 0)
    if state in ("success", "already") and not day_item.get("points_known") and value == 0:
        return None, False
    return value, True


def _attempts_log(detail: dict) -> list[dict]:
    """逐次尝试（detail.attempts_log）：看得清「第 1 次 503，第 2 次成了」。

    只放时间 / 结果 / 结果码 / 原因摘要，够面板摊开；message 在签到时就已脱敏（checkin_service 落库前过 runlog）。
    没有这条记录（老记录 / 只跑过一次）就是空数组——界面据此不显示「重试」。
    """
    raw = detail.get("attempts_log") if isinstance(detail, dict) else None
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for entry in raw[-ATTEMPTS_LOG_LIMIT:]:
        if not isinstance(entry, dict):
            continue
        try:
            n = int(entry.get("n") or 0)
        except (TypeError, ValueError):
            n = 0
        out.append({
            "n": n,
            "at": str(entry.get("at") or ""),
            "result": str(entry.get("result") or ""),
            "code": str(entry.get("code") or ""),
            "message": _clip(entry.get("message") or "", 120),
        })
    return out


def _day(day: str, day_item: dict, has_record: bool) -> dict:
    detail = day_item.get("detail") if isinstance(day_item.get("detail"), dict) else {}
    state = str(day_item.get("state") or "not_run")
    result = str(day_item.get("result") or "")
    code = str(day_item.get("code") or "")
    gained, gained_known = _gained(day_item, state)
    kind = failure_kind(result, code, detail)
    # 平台原文摘要：先取 message（适配器 / 守卫给的结论），再回落到平台原文里的 error / error_description
    message = (board_message_of(detail) or str(detail.get("platform_error_description") or "")
               or str(detail.get("platform_error") or ""))
    attempts = int(day_item.get("attempts") or 0)
    return {
        "date": day,
        "state": state,
        "state_text": str(day_item.get("state_text") or ""),
        "result": result,
        "code": code,
        "channel": str(day_item.get("channel") or ""),
        "gained_points": gained,
        "gained_known": gained_known,
        "points_before": day_item.get("points_before"),
        "points_after": day_item.get("points_after"),
        "points_known": bool(day_item.get("points_known")),
        "points_change_kind": str(day_item.get("points_change_kind") or ""),
        "points_note": str(day_item.get("points_note") or ""),
        "failure": None if kind is None else {"kind": kind, "retryable": kind == FAILURE_TEMPORARY},
        "message": _clip(message),
        "platform_error": _clip(detail.get("platform_error") or "", 64),
        "platform_error_description": _clip(detail.get("platform_error_description") or ""),
        "attempts": attempts,
        "retried": attempts > 1,
        # 逐次尝试（第几次 / 什么时候 / 结果码 / 原因）：只在真的重试过时才有内容，界面据此折叠展开
        "attempts_log": _attempts_log(detail) if attempts > 1 else [],
        "has_record": bool(has_record),
        "record_id": day_item.get("record_id"),
        "started_at": day_item.get("started_at"),
        "finished_at": day_item.get("finished_at"),
    }


def history(account_id: int, days: int = DEFAULT_DAYS) -> dict | None:
    """某账号最近 N 天（含今天，倒序）的签到历史；账号不存在返回 None。"""
    account = db.one(
        "SELECT id, platform, alias, credential_ref, status, channel, group_name, tags, credential_issued_at "
        "FROM accounts WHERE id = ?", (account_id,))
    if account is None:
        return None
    try:
        span = int(days)
    except (TypeError, ValueError):
        span = DEFAULT_DAYS
    span = max(1, min(MAX_DAYS, span))
    today = config.today()
    first = today - timedelta(days=span - 1)
    rows = db.all(
        "SELECT * FROM checkin_records WHERE account_id = ? AND checkin_date >= ? AND checkin_date <= ?",
        (account_id, first.isoformat(), today.isoformat()))
    by_day = {row["checkin_date"]: row for row in rows}
    row = dict(account)
    items = []
    for back in range(span):
        day = (today - timedelta(days=back)).isoformat()
        rec = by_day.get(day)
        # 换过凭据后留下的当天失败不再算今日失败：与看板 / 账号概览同口径
        if rec is not None and day == today.isoformat() and cs.stale_failure(row, rec):
            rec = None
        items.append(_day(day, board_item(row, rec), rec is not None))
    counts = {key: sum(1 for item in items if item["state"] == key) for key in SUMMARY_STATES}
    summary = {
        "days": span,
        **counts,
        "participated": sum(1 for item in items if item["has_record"]),
        "gained_points": sum(int(item["gained_points"] or 0) for item in items if item["gained_known"]),
        "gained_unknown_days": sum(1 for item in items
                                   if not item["gained_known"] and item["state"] in ("success", "already")),
        "retried_days": sum(1 for item in items if item["retried"]),
        "failed_kinds": {kind: sum(1 for item in items if item["failure"] and item["failure"]["kind"] == kind)
                         for kind in FAILURE_KINDS},
    }
    return {
        "account_id": int(row["id"]),
        "alias": str(row.get("alias") or ""),
        "platform": str(row.get("platform") or ""),
        "today": today.isoformat(),
        "from": first.isoformat(),
        "to": today.isoformat(),
        "days": span,
        "collapsed_days": min(COLLAPSED_DAYS, span),
        "items": items,
        "summary": summary,
    }
