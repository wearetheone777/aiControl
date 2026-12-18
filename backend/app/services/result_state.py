"""F13 七态结果机：把适配器那十几种结果码收敛成面板一眼能看懂的七种状态。

七态与来源（docs/FEATURE-BACKLOG.md F13）：
  ok           已签      ok / already
  todo         今日未签  今天还没有任何记录
  none         无可领    inactive（平台本期没有签到活动）、unsupported / no_entry（这个平台没有这个动作）
  limited      限流      cooldown 且不是"读不到明确结果"：retry_after 之内不重试，面板显示还剩几分钟
  unconfirmed  待确认    cooldown + code=unconfirmed（客户端点了按钮却读不到明确结果，到点会复核）
  failed       失败      failed / device_rejected / restricted / channel_blocked / dry_run 与未知结果
  no_session   令牌失效  no_session（要重新登录）

这里只做"结果码 → 展示态"的映射与倒计时换算，不改执行逻辑：重试策略仍在 adapters/base.py
的 retryable() 与 runner 的补跑阶梯里，两边共用同一批结果码。
"""
from __future__ import annotations

from datetime import datetime, timedelta

# 展示态 → 默认中文标签。前端 ui.js 的 TAG_CLASS / TAG_TEXT 用同一批 key 上色
STATES = {
    "ok": "已签",
    "todo": "今日未签",
    "none": "无可领",
    "limited": "限流",
    "unconfirmed": "待确认",
    "failed": "失败",
    "no_session": "令牌失效",
}

DONE_RESULTS = ("ok", "already")
NO_ACTIVITY_RESULTS = ("inactive", "unsupported", "no_entry")
SESSION_RESULTS = ("no_session",)


def state_of(result: str | None, code: str = "") -> str:
    """适配器结果码 → 七态 key。result 为空（今天还没跑）是 todo；不认识的结果码按失败算，不藏起来。"""
    if not result:
        return "todo"
    result = str(result)
    if result in DONE_RESULTS:
        return "ok"
    if result in NO_ACTIVITY_RESULTS:
        return "none"
    if result in SESSION_RESULTS:
        return "no_session"
    if result == "cooldown":
        return "unconfirmed" if str(code or "") == "unconfirmed" else "limited"
    return "failed"


def remaining_seconds(retry_after: int = 0, finished_at=None, now: datetime | None = None) -> int:
    """retry_after 是从跑完那一刻起算的秒数：换成"还剩多少秒"，已经过点的回 0。

    落库的 finished_at 是 ISO 字符串（兼容早期用空格分隔的记录），解析不了就按全额算。
    """
    seconds = int(retry_after or 0)
    if seconds <= 0:
        return 0
    if finished_at is None:
        return seconds
    try:
        done = datetime.fromisoformat(str(finished_at).replace(" ", "T"))
    except ValueError:
        return seconds
    current = now or _now()
    left = (done + timedelta(seconds=seconds) - current).total_seconds()
    return max(0, int(left))


def _now() -> datetime:
    """跟落库时间对齐的"现在"：从 config 取（同一个时区），测试里传 now 覆盖。"""
    from .. import config
    return config.now()


def label(state: str, seconds: int = 0) -> str:
    """带倒计时的状态文字：限流说还剩几分钟，待确认说几分钟后复核。"""
    text = STATES.get(state, state)
    if state == "limited":
        return f"限流 {max(1, -(-seconds // 60))} 分钟" if seconds > 0 else "限流（可再试）"
    if state == "unconfirmed" and seconds > 0:
        return f"待确认（{max(1, -(-seconds // 60))} 分钟后复核）"
    return text


def describe(result: str | None, code: str = "", retry_after: int = 0, finished_at=None,
             now: datetime | None = None) -> dict:
    """一条签到结果 → {state, text, retry_after, retry_at}；retry_at 是到点再试的绝对时间。"""
    state = state_of(result, code)
    current = now or _now()
    seconds = remaining_seconds(retry_after, finished_at, current)
    retry_at = (current + timedelta(seconds=seconds)).isoformat(timespec="seconds") if seconds > 0 else None
    return {"state": state, "text": label(state, seconds), "retry_after": seconds, "retry_at": retry_at}
