"""签到失败的退避重试策略：可重试失败按「次数上限 + 间隔递增」再试，终态失败一次都不重试。

三段式（与 adapters/authfail 的续期分级同一套思路）：

  temporary  网络 / 超时 / 5xx / 平台短暂异常 / 说不清的失败：这一下没通，还会好，按退避再试
  terminal   账号失效、需重登、参数错误、平台明确拒绝、配置问题：再试结果一样，一次都不重试
  unknown    写请求已发出但没拿到可确认结果（write_result_unknown）：平台侧可能已经成功，
             重发会重复提交，当天不自动重试——沿用适配器批的既有口径（base.NO_RETRY_CODES）

次数上限、间隔、上限范围都集中在这里：改了这一个文件，签到、任务补跑、手动执行三处同时生效。
两个配置项走 settings（面板「通知 / 签到」分组），没设置过就用下面的默认值。

为什么不把间隔默认成「1/5/15 分钟」：签到任务是一个进程里串行跑多个账号的，单个账号
阻塞 21 分钟会让整批账号拖到下一个定时点。这里默认 1、5 分钟两级，长间隔交给任务自己的
补跑阶梯（task_service.DEFAULT_STAGGER = 5 / 15 / 30 / 60 分钟）接力；要更长的退避，
把 checkin_retry_delays 改成「60,300,900」即可（上限 6 次、单条间隔上限 1 小时）。
"""
from __future__ import annotations

from ..adapters.base import retryable

#: 当天最多尝试几次（含第一次）；用尽就停手，最终状态取最后一次尝试
DEFAULT_ATTEMPTS = 3
#: 每次重试前等多少秒（递增）：第 1 次重试等 60 秒、第 2 次等 300 秒
DEFAULT_DELAYS = (60, 300)
MAX_ATTEMPTS_LIMIT = 6
MAX_DELAY_SECONDS = 3600
#: attempts_log 只留最近这么多条，防止当天补跑很多轮把 detail 撑大
MAX_LOG = 20

#: 不走「签到内重试」的平台：Qoder 国际版同设备每天只能领一个账号，失败即顺延到下一个，
#: 重试本账号不但没用，还会让结论从「失败」变成「轮换待命」（2026-12-28 用例暴露）。
INLINE_RETRY_EXEMPT_PLATFORMS = ("qoder",)

SETTING_ATTEMPTS = "checkin_retry_attempts"
SETTING_DELAYS = "checkin_retry_delays"
#: 同步 HTTP / 批量签到这类「用户正在等一次响应」的路径允许在请求里等多久（秒）。
#: 0 = 不在请求里等：可重试失败原样返回，由任务补跑接手（否则批量签到会被退避拖到前端超时）。
SETTING_INLINE_WAIT = "checkin_retry_inline_wait_seconds"
DEFAULT_INLINE_WAIT = 0
MAX_INLINE_WAIT = 600


def _clamp_attempts(value, default: int = DEFAULT_ATTEMPTS) -> int:
    if isinstance(value, bool):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, min(number, MAX_ATTEMPTS_LIMIT))


def parse_delays(raw) -> tuple[int, ...]:
    """「60,300」→ (60, 300)。写坏的值（非数字、负数、超上限）整体回落默认，不让一个坏设置把签到弄挂。"""
    if isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        items = str(raw or "").replace("，", ",").split(",")
    parsed = []
    for item in items:
        text = str(item).strip()
        if not text:
            continue
        try:
            value = int(float(text))
        except (TypeError, ValueError):
            return DEFAULT_DELAYS
        if value < 0 or value > MAX_DELAY_SECONDS:
            return DEFAULT_DELAYS
        parsed.append(value)
    return tuple(parsed) or DEFAULT_DELAYS


def policy() -> dict:
    """当前生效的退避策略：{max_attempts, delays}。读设置失败也回默认，签到不能被设置存储拖挂。"""
    from . import settings
    try:
        attempts = _clamp_attempts(settings.get(SETTING_ATTEMPTS))
        delays = parse_delays(settings.get(SETTING_DELAYS))
    except Exception:                       # noqa: BLE001 - 设置读不出来不是签到的错
        return {"max_attempts": DEFAULT_ATTEMPTS, "delays": DEFAULT_DELAYS}
    return {"max_attempts": attempts, "delays": delays}


def inline_wait_budget() -> int | None:
    """同步请求路径的等待预算（秒）；None 表示不限制（任务 / 命令行这种后台执行才用不限）。

    默认 0：用户点「批量签到」时不要被退避挂住——那一次能成算成，失败就按可重试状态
    返回，任务补跑（5 / 15 / 30 / 60 分钟阶梯）会接力。改成 60 之类，就会在请求里等一次重试。
    """
    from . import settings
    try:
        value = settings.get(SETTING_INLINE_WAIT)
    except Exception:                       # noqa: BLE001
        return DEFAULT_INLINE_WAIT
    if isinstance(value, bool):
        return DEFAULT_INLINE_WAIT
    try:
        return max(0, min(int(value), MAX_INLINE_WAIT))
    except (TypeError, ValueError):
        return DEFAULT_INLINE_WAIT


def should_retry(result, code: str = "", attempts: int = 1, policy_: dict | None = None) -> bool:
    """这一次结果还要不要再试：终态 / 不可重试码 / 当日次数用尽，都返回 False。

    attempts 是「当天第几次尝试」（checkin_records.attempts 的口径），不是本次流程的重试数：
    早上失败、中午补跑的情况也一起受同一个上限约束，不会因为跨补跑把次数翻倍。
    """
    policy_ = policy_ or policy()
    try:
        done = int(attempts or 1)
    except (TypeError, ValueError):
        done = 1
    if done >= int(policy_["max_attempts"]):
        return False
    return retryable(str(result or ""), str(code or ""))


def delay_before(attempt_no: int, policy_: dict | None = None) -> int:
    """即将进行的第 attempt_no 次尝试（2 = 第一次重试）之前等多少秒。"""
    policy_ = policy_ or policy()
    delays = tuple(policy_["delays"]) or DEFAULT_DELAYS
    index = max(0, int(attempt_no) - 2)
    return int(delays[min(index, len(delays) - 1)])


def run_with_backoff(first: dict, again, *, sleep=None, policy_: dict | None = None,
                     wait_budget: int | None = None) -> dict:
    """把一次签到的结果按退避策略重试，直到成功 / 终态 / 当日次数用尽。

    first 是第一次尝试的结果（含 attempts、result、code）；again() 再执行一次完整的签到流程。
    sleep 传 None 表示不等待（测试用），真实调用传 checkin_service._sleep。
    返回值在最终那次结果上加两个字段：
      retry_count     本次流程内重试了几次（0 表示第一次就成了 / 不该重试）
      retry_exhausted 当日次数已用尽、结果仍然可重试（面板 / 日志据此说「已到重试上限」）
      retry_deferred  等待预算不够、没在本次流程里等（可重试失败原样返回，交给任务补跑接力）

    wait_budget 是这次调用最多能在等待上花多少秒（None = 不限，按 delays 完整退避）。
    """
    policy_ = policy_ or policy()
    out = first or {}
    retries = 0
    waited = 0
    deferred = False
    while True:
        attempts = int(out.get("attempts") or 1)
        if not should_retry(out.get("result"), out.get("code") or "", attempts, policy_):
            break
        wait = delay_before(attempts + 1, policy_)
        if wait_budget is not None and waited + wait > int(wait_budget):
            deferred = True
            break
        if sleep is not None and wait > 0:
            sleep(wait)
        waited += max(0, wait)
        retries += 1
        nxt = again()
        if not nxt:                      # 账号中途被删了之类：保留上一次结果，别再空转
            break
        if int(nxt.get("attempts") or 1) <= attempts:
            # 幂等短路了（当天已是终态、再次调用直接返回已有结论，没有真的再试一次）：
            # 再循环下去只会空转，停手并把这次返回的结论当最终结果。
            out = nxt
            break
        out = nxt
    out = {**out, "retry_count": retries}
    # 用尽上限：最后一次结果本身还是可重试的那一类，只是次数到顶了（不是终态失败）
    if retries and retryable(str(out.get("result") or ""), str(out.get("code") or "")):
        out["retry_exhausted"] = True
    if deferred:
        out["retry_deferred"] = True
    return out
