"""F13 七态结果机：把适配器那十几种结果码收敛成面板一眼能看懂的七种状态。

七态与来源（docs/FEATURE-BACKLOG.md F13）：
  ok           已签      ok / already
  todo         今日未签  今天还没有任何记录
  none         无可领    inactive（平台本期没有签到活动）、unsupported / no_entry（这个平台没有这个动作）
  limited      限流      cooldown 且不是"读不到明确结果"：retry_after 之内不重试，面板显示还剩几分钟
  unconfirmed  待确认    cooldown + code=unconfirmed（客户端点了按钮却读不到明确结果，到点会复核）
  failed       失败      failed / device_rejected / restricted / channel_blocked / dry_run 与未知结果
  no_session   令牌失效  no_session（要重新登录）

manual（需平台业务条件：真实付费 / 被邀请人行为）归到 none（无可领）——它既不是失败，也没有可自动领取的项；
具体原因在 message 与运行日志的失败分层里（2026-12-28 补，七态本身不变）。

七态管的是「一条签到结果在账号页上怎么显示」；一次任务运行 / 一个作业这一轮**算不算失败**用的是下面的
三态（outcome_of）——面板的「上次结果」「连续失败 N 次」与通知的「每日异常汇总」都只认它。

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
NO_ACTIVITY_RESULTS = ("inactive", "unsupported", "no_entry", "skipped")
SESSION_RESULTS = ("no_session",)
# "还没到平台开窗时间"的结果码：同属限流态，但文案要跟"被平台限流"分开
WINDOW_CODES = ("window_closed", "not_open")


# ------------------------------------------------------------------ 三态口径（任务运行 / 作业结论）
# 2026-12-28：作业区出现「部分成功」而「连续失败 0 次」并排显示，用户判不出它到底算不算失败。根因是
# task_runs.status 的 partial 同时收了两类完全不同的东西——「剩下的是自动化做不到 / 要人等」与「真有失败、
# 只是补跑还没跑完」。这里把口径固定成三态，运行层只按它落 status：
#
#   succeeded  全部目标完成：ok / already，以及平台本来就没有这个活动（inactive / unsupported / no_entry）。
#   partial    部分完成，剩下的不是「自动化没干成」：
#                · 需平台业务条件（manual：30 日内首次付费、被邀请人行为这类）；
#                · 需人工（no_session，以及凭据 / 客户端账号 / 续期被吊销这些「本人重登才能解开」的码）；
#                · 没有可领的（无活动，见上）；
#                · 还没到能做的时机（被限流 / 平台未开窗，补跑阶梯还排着队）。
#              前两类都不可重试 → 不计入连续失败、不排补跑阶梯、不发失败告警。
#   failed     真失败：可重试的瞬时失败（限流 / 网络 / 5xx / 结果未知）与终态错误（设备被占 / 账号受限 /
#              渠道拦截 / 未分类）。**连续失败计数、补跑阶梯、失败告警都只认 failed**；其中可重试的那些在
#              阶梯还排得上时不影响整轮结论（整轮仍是 partial），阶梯用完 / 过了截止时间仍没成，
#              整轮才落成 failed（见 task_service._run 的收尾判定）。
OUTCOME_SUCCEEDED = "succeeded"
OUTCOME_PARTIAL = "partial"
OUTCOME_FAILED = "failed"
OUTCOMES = (OUTCOME_SUCCEEDED, OUTCOME_PARTIAL, OUTCOME_FAILED)

# 需人工：重试一万次也一样，只有本人能解开（重新登录 / 换掉客户端里登录的账号 / 更新凭据）
HUMAN_RESULTS = ("no_session",)
HUMAN_CODES = ("no_credential", "client_account_mismatch", "client_account_missing",
               "client_account_menu", "client_switch_failed", "revoked", "expired",
               # 平台要过滑块 / 图形验证才能领：只有本人能过，重试不会变
               "captcha_required")


def outcome_of(result: str | None, code: str = "") -> str:
    """一条执行结果 → 三态（口径见上面的注释块，与 state_of 的七态互不影响）。

    result 为空表示「还没有结果」：不算失败（返回 succeeded），调用方自己看目标数——空结果被当失败会把
    「今天还没跑」混进连续失败里。

    注意别和另一个同名东西混起来：抽奖明细里有个历史结果码也叫 "partial"（部分抽到，见
    checkin_service._lottery_summary），它只写在签到记录的 detail 里、不会成为执行结果，落到这里按
    「不认识的结果码」算 failed——任务层的 partial 只由 outcome_of 这一套判定。
    """
    text = str(result or "")
    if not text or text in DONE_RESULTS or text in NO_ACTIVITY_RESULTS:
        return OUTCOME_SUCCEEDED
    if text == "manual" or text in HUMAN_RESULTS or str(code or "") in HUMAN_CODES:
        return OUTCOME_PARTIAL
    return OUTCOME_FAILED


def is_failure(result: str | None, code: str = "") -> bool:
    """这条结果是不是「真失败」（连续失败计数、补跑阶梯、失败告警只认它）。"""
    return outcome_of(result, code) == OUTCOME_FAILED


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
    if result == "manual":              # 需平台业务条件：不是失败，也没有可领的项（原因看 message）
        return "none"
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


def label(state: str, seconds: int = 0, code: str = "", *, done_text: str = "已签") -> str:
    """带倒计时的状态文字：限流说还剩几分钟，待确认说几分钟后复核，未开窗说几分钟后补跑。

    done_text 是 ok 态的文字：账号页说「已签」；任务进度里签到以外的动作（刷新余额、领奖励…）成了也是这一态，
    换成「已完成」更贴切——状态还是同一个，只是叫法不同。
    """
    if str(code or "") == "rotation":
        return "轮换待命（明天再领）" if seconds > 0 else "轮换待命（可再试）"
    if str(code or "") == "free_plan":
        return "已跳过"
    text = done_text if state == "ok" else STATES.get(state, state)
    if state == "limited":
        if str(code or "") in WINDOW_CODES:          # 平台活动还没到开放时间，和"被限流"分开说
            return f"未开窗 {span(seconds)}" if seconds > 0 else "未开窗（可再试）"
        return f"限流 {span(seconds)}" if seconds > 0 else "限流（可再试）"
    if state == "unconfirmed" and seconds > 0:
        return f"待确认（{span(seconds)}后复核）"
    return text


def span(seconds: int) -> str:
    """剩余时间的写法：分钟往上进一位；过了一小时写「N 小时 M 分钟」，整点只写小时。"""
    minutes = max(1, -(-int(seconds) // 60))
    if minutes < 60:
        return f"{minutes} 分钟"
    hours, rest = divmod(minutes, 60)
    return f"{hours} 小时" if not rest else f"{hours} 小时 {rest} 分钟"


def kind_of(state: str, code: str = "") -> str:
    """给面板的细分口径：未开窗和限流同属七态里的「限流」，但文案与倒计时要分开。"""
    if state == "limited" and str(code or "") == "rotation":
        return "rotation"
    return "window" if state == "limited" and str(code or "") in WINDOW_CODES else state


def describe(result: str | None, code: str = "", retry_after: int = 0, finished_at=None,
             now: datetime | None = None, checkin_after=None, *, done_text: str = "已签") -> dict:
    """一条签到结果 → {state, text, retry_after, retry_at}；retry_at 是到点再试的绝对时间。

    checkin_after 是适配器 / 守卫给的"开窗时刻"（绝对时间），有它就以它为准——比"跑完 + N 秒"
    更准，进程重启后也还指得对。done_text 只管 ok 态叫什么（见 label）。
    """
    state = state_of(result, code)
    current = now or _now()
    seconds = remaining_seconds(retry_after, finished_at, current)
    retry_at = (current + timedelta(seconds=seconds)).isoformat(timespec="seconds") if seconds > 0 else None
    try:
        opens = datetime.fromisoformat(str(checkin_after).replace(" ", "T")) if checkin_after else None
    except ValueError:
        opens = None
    if opens is not None:
        seconds = max(0, int((opens - current).total_seconds()))
        retry_at = opens.isoformat(timespec="seconds") if seconds > 0 else None
    return {"state": state, "kind": kind_of(state, code), "text": label(state, seconds, code, done_text=done_text),
            "retry_after": seconds, "retry_at": retry_at}
