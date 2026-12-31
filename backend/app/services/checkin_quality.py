"""签到质量报表：近 N 天各平台到底稳不稳（成功率 / 失败分类 / 耗时 / 重试 / 与上期对比）。

为什么单独做：签到页（/api/checkins/daily）只看「某一天」、账号健康（/api/account-health）只看
「某个账号」，都没有一处能回答「这个平台最近一周稳不稳、比上周好了还是差了」。本模块只读
checkin_records + accounts，聚合出平台 / 账号两档，不发任何请求、不改一行数据、不发通知。

口径（与签到页、账号健康、七态结果机同源，不另立一套）：
  · 成功 = ok / already（result_state.DONE_RESULTS：「签上了」，含此前已签到）；
  · 无活动 = inactive / unsupported / no_entry：平台本来没有签到这件事，**不进分母**；
  · 其余结果按失败计入分母，分类复用 checkin_history.failure_kind（临时 / 终态 / 需重登 / 未知），
    四类之和恒等于 failed；结果码不在已知集合里的记录照旧算未成功（与 state_of 一致），
    另在 unknown_result 里单列，不悄悄吞掉；
  · 分母为 0 → 比率一律 null + no_data=true，绝不写 0%（没有样本时「0%」会被读成全军覆没）；
  · 等自动补跑（cooldown）单列在 retrying：不算失败（也没进 failure_kinds），但仍留在成功率分母里；
  · 耗时样本 = 记录里落库的 detail.exec_ms（签到那次执行的单调时钟耗时）；样本 0 → avg / p95 都是
    null（不当作 0 毫秒）+ note 写「未记录执行耗时」，缺了几条也写进 note。
    **不用 started_at → finished_at**：这两列是「当天第一次尝试开始」到「最后一次写入」，
    中间的退避等待与跨补跑排队全算在里面（2026-12-28 验收看到平均 42794.9 秒 / P95 76404.9 秒，
    就是把排队与重试等待当成了执行耗时），拿它算执行耗时是错的；
  · 重试占比 = attempts > 1 的记录 / 窗口内全部记录（含无活动，因为分母是「记录」不是「尝试」）；
  · 与上一周期对比 = 紧邻的同样 N 天；任一侧没有样本 → 差值 null（不是「持平 0」）；
  · 换过凭据后留下的当天失败与签到看板同口径地剔除（cs.stale_failure），否则重登当天会凭空扣分。

演示账号与回收站账号不计入（与到期面板 / 账号健康同一份名单）。
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta

from .. import config, db
from ..adapters import registry
from . import checkin_board
from . import checkin_history
from . import checkin_service as cs
from . import maintenance
from . import result_state

DEFAULT_DAYS = 7
MAX_DAYS = 30
MIN_DAYS = 1
GROUP_BY_PLATFORM = "platform"
GROUP_BY_ACCOUNT = "account"
GROUPS = (GROUP_BY_PLATFORM, GROUP_BY_ACCOUNT)

SUCCESS_RESULTS = result_state.DONE_RESULTS                 # ("ok", "already")
NO_ACTIVITY_RESULTS = result_state.NO_ACTIVITY_RESULTS      # inactive / unsupported / no_entry
FAILURE_KINDS = checkin_history.FAILURE_KINDS               # temporary / terminal / relogin / unknown
#: 应用自己写得出来的结果码。不在这个集合里的按「未成功 + 结果未知」处理（与七态 state_of 一致），
#: 但单独计数，免得报表里出现「failed 里混着不认识的东西」却查不出来。
KNOWN_RESULTS = frozenset((*result_state.DONE_RESULTS, *result_state.NO_ACTIVITY_RESULTS,
                           *result_state.SESSION_RESULTS,
                           "failed", "cooldown", "device_rejected", "restricted", "channel_blocked", "dry_run"))
#: 执行耗时的唯一来源（签到落库时写进 detail）：不是 started_at → finished_at
DURATION_SOURCE = "detail.exec_ms"
DURATION_NOTE_EMPTY = ("未记录执行耗时：窗口内没有 detail.exec_ms（旧记录只有 started_at / finished_at，"
                       "那个区间含排队与重试等待，不当作执行耗时），平均耗时与 P95 返回 null，不当作 0 毫秒")
#: 「等自动补跑」：不是失败，单列；仍进成功率分母（当场也没签成）
RETRYING_RESULTS = ("cooldown",)
UNKNOWN_PLATFORM_NAME = "未知平台"


def _span(days) -> tuple[int, int, bool]:
    """（实际窗口天数, 请求的天数, 是否被截断）。缺省 7；非法值抛 ValueError（接口层翻 422）。"""
    if days is None or str(days).strip() == "":
        return DEFAULT_DAYS, DEFAULT_DAYS, False
    try:
        value = int(days)
    except (TypeError, ValueError):
        raise ValueError("days 必须是整数") from None
    if value < MIN_DAYS:
        raise ValueError(f"days 至少 {MIN_DAYS} 天")
    if value > MAX_DAYS:
        return MAX_DAYS, value, True
    return value, value, False


def _exec_ms(detail) -> float | None:
    """一条记录的执行耗时（毫秒），只认 detail.exec_ms。

    没有、不是数字、负数（脏值）都返回 None：不拿 started_at → finished_at 顶替
    ——那个区间是「排队 + 重试等待 + 执行」，用它算执行耗时会量级失真。
    """
    if not isinstance(detail, dict):
        return None
    value = detail.get("exec_ms")
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if number < 0 else number


def _p95(values: list[float]) -> float:
    """最近秩法（nearest-rank）：第 ceil(0.95n) 小的那个值；样本只有 1 个时就是它自己。"""
    ordered = sorted(values)
    rank = max(1, min(len(ordered), math.ceil(0.95 * len(ordered))))       # 最近秩：ceil(0.95n)
    return round(ordered[rank - 1], 1)


def _ratio(part: int, whole: int) -> float | None:
    """比率：分母 0 一律 None（未知），绝不用 0 冒充。"""
    return round(part / whole, 4) if whole else None


class _Bucket:
    """一个窗口内的计数累计器（平台档 / 账号档 / 总计都用它，口径只有一份实现）。"""

    __slots__ = ("records", "attempts", "success", "already", "failed", "retrying", "no_activity",
                 "unknown_result", "kinds", "durations", "duration_missing", "retried", "max_attempts")

    def __init__(self) -> None:
        self.records = 0
        self.attempts = 0
        self.success = 0
        self.already = 0
        self.failed = 0
        self.retrying = 0
        self.no_activity = 0
        self.unknown_result = 0
        self.kinds = {kind: 0 for kind in FAILURE_KINDS}
        self.durations: list[float] = []
        self.duration_missing = 0
        self.retried = 0
        self.max_attempts = 0

    def add(self, row) -> None:
        result = str(row["result"] or "")
        detail = db.loads(row["detail_json"], {})
        if not isinstance(detail, dict):
            detail = {}
        self.records += 1
        try:
            attempts = max(1, int(row["attempts"] or 1))
        except (TypeError, ValueError):
            attempts = 1
        self.attempts += attempts
        self.max_attempts = max(self.max_attempts, attempts)
        if attempts > 1:
            self.retried += 1
        exec_ms = _exec_ms(detail)
        if exec_ms is None:
            self.duration_missing += 1
        else:
            self.durations.append(exec_ms)
        if result in SUCCESS_RESULTS:
            if result == "ok":
                self.success += 1
            else:
                self.already += 1
            return
        if result in NO_ACTIVITY_RESULTS:
            self.no_activity += 1
            return
        if result in RETRYING_RESULTS:          # 等自动补跑：不是失败，也不进 failure_kinds
            self.retrying += 1
            return
        self.failed += 1
        if result not in KNOWN_RESULTS:
            self.unknown_result += 1
        kind = checkin_history.failure_kind(result, str(row["code"] or ""), detail)
        self.kinds[kind if kind in self.kinds else "unknown"] += 1

    @property
    def attempt_records(self) -> int:
        """成功率的分母：能判定结论的那些记录（成功 + 失败 + 等补跑），无活动不在里面。

        等补跑留在分母里（当场确实没签成），只是不进 failed / failure_kinds：分母因此与本批
        修改前一致，成功率不会因此凭空变好看。
        """
        return self.success + self.already + self.failed + self.retrying

    def payload(self, previous: "_Bucket | None") -> dict:
        denominator = self.attempt_records
        rate = _ratio(self.success + self.already, denominator)
        previous_rate = previous.rate if previous is not None else None
        delta = (round(rate - previous_rate, 4)
                 if rate is not None and previous_rate is not None else None)
        samples = len(self.durations)
        if samples:
            average = round(sum(self.durations) / samples, 1)
            note = (f"{self.duration_missing} 条记录没有执行耗时（detail.exec_ms 未记录；旧记录只有"
                    f"开始 / 结束时刻，含排队与重试等待），未计入平均耗时与 P95"
                    if self.duration_missing else "")
            duration = {"avg_ms": average, "p95_ms": _p95(self.durations), "samples": samples,
                        "missing": self.duration_missing, "available": True,
                        "source": DURATION_SOURCE, "note": note}
        else:
            duration = {"avg_ms": None, "p95_ms": None, "samples": 0,
                        "missing": self.duration_missing, "available": False,
                        "source": DURATION_SOURCE, "note": DURATION_NOTE_EMPTY}
        return {
            "records": self.records,
            "attempts": self.attempts,
            "attempt_records": denominator,
            "success": self.success,
            "already": self.already,
            "signed": self.success + self.already,
            # 等自动补跑（cooldown）单列：不算失败，但仍在 attempt_records 分母里
            "retrying": self.retrying,
            "failed": self.failed,
            "failure_kinds": dict(self.kinds),
            "failure_total": sum(self.kinds.values()),
            "no_activity": self.no_activity,
            "unknown_result": self.unknown_result,
            "success_rate": rate,
            "no_data": denominator == 0,
            "duration": duration,
            "retried": {"records": self.retried, "ratio": _ratio(self.retried, self.records),
                        "no_data": self.records == 0, "max_attempts": self.max_attempts},
            "previous_success_rate": previous_rate,
            "previous": {"success_rate": previous_rate,
                         "attempt_records": previous.attempt_records if previous is not None else 0},
            "success_rate_delta": delta,
        }

    @property
    def rate(self) -> float | None:
        return _ratio(self.success + self.already, self.attempt_records)


def _account_map() -> dict:
    """参与统计的账号（不含回收站 / 演示账号，口径同到期面板与账号健康）。"""
    rows = db.all("SELECT id, platform, alias, status, credential_ref, credential_issued_at "
                  "FROM accounts WHERE status != 'deleted' ORDER BY id")
    return {int(row["id"]): row for row in rows if not maintenance.is_demo_account(row)}


def _rows(first: str, last: str) -> list:
    # 不再取 started_at：执行耗时只认 detail.exec_ms（见 _exec_ms）。
    # finished_at 还要留着——换过凭据前的旧失败靠它和 credential_issued_at 比先后（cs.stale_failure）。
    return db.all("SELECT account_id, checkin_date, result, code, attempts, finished_at, detail_json "
                  "FROM checkin_records WHERE checkin_date >= ? AND checkin_date <= ? "
                  "ORDER BY checkin_date, id", (first, last))


def report(days=None, platform=None, group_by=None, today=None) -> dict:
    """近 N 天签到质量报表（只读）。days 缺省 7、上限 30（超限截断并在 notes 里说明）。

    group_by=platform（默认）只回平台档；group_by=account 额外回逐账号一档（同一个计数实现）。
    platform 过滤只影响输出范围，不影响「上一周期」的算法。
    """
    span, requested, clamped = _span(days)
    group = str(group_by or GROUP_BY_PLATFORM).strip().lower() or GROUP_BY_PLATFORM
    if group not in GROUPS:
        raise ValueError(f"group_by 只支持 {' / '.join(GROUPS)}，收到的是 {group_by!r}")
    platform_key = str(platform or "").strip().lower()

    now = config.now()
    last_day = today or now.date()
    to_s = last_day.isoformat()
    from_s = (last_day - timedelta(days=span - 1)).isoformat()
    prev_to_s = (last_day - timedelta(days=span)).isoformat()
    prev_from_s = (last_day - timedelta(days=2 * span - 1)).isoformat()

    accounts = _account_map()
    rows = _rows(prev_from_s, to_s)

    current: dict = {}           # 平台 key → 当前窗口
    previous: dict = {}          # 平台 key → 上一窗口
    per_account: dict = {}       # 账号 id → 当前窗口
    prev_per_account: dict = {}  # 账号 id → 上一窗口（账号档要比它自己的上期，不是平台的上期）
    excluded = {"orphan_records": 0, "stale_today": 0, "platform_filter": 0}
    seen_platforms: set[str] = set()

    def bucket(store: dict, key) -> _Bucket:
        return store.setdefault(key, _Bucket())

    for row in rows:
        account_id = int(row["account_id"])
        account = accounts.get(account_id)
        if account is None:                       # 账号已删 / 回收站 / 演示账号：不进报表，只计数
            excluded["orphan_records"] += 1
            continue
        key = str(account["platform"] or "")
        day = str(row["checkin_date"])
        in_current = day >= from_s
        # 换过凭据后留下的当天失败不算结论：与签到看板 / 账号健康同口径
        if in_current and day == to_s and cs.stale_failure(account, row):
            excluded["stale_today"] += 1
            continue
        if platform_key and key != platform_key:
            excluded["platform_filter"] += 1
            continue
        seen_platforms.add(key)
        if in_current:
            bucket(current, key).add(row)
            bucket(per_account, account_id).add(row)
        else:
            bucket(previous, key).add(row)
            bucket(prev_per_account, account_id).add(row)

    total_now, total_prev = _Bucket(), _Bucket()
    for acc_id, account in accounts.items():
        if platform_key and str(account["platform"] or "") != platform_key:
            continue
        # 有账号就要出现（没记录 = no_data），否则「这个平台没在跑」会被误读成「这个平台不存在」
        current.setdefault(str(account["platform"] or ""), _Bucket())
        per_account.setdefault(acc_id, _Bucket())
    seen_platforms.update(str(a["platform"] or "") for a in accounts.values()
                          if not platform_key or str(a["platform"] or "") == platform_key)

    platforms = []
    for key in seen_platforms:
        now_bucket = current.get(key) or _Bucket()
        prev_bucket = previous.get(key)
        entry = {"platform": key,
                 "platform_name": registry.platform_name(key) if key else UNKNOWN_PLATFORM_NAME,
                 "accounts": sum(1 for a in accounts.values() if str(a["platform"] or "") == key),
                 **now_bucket.payload(prev_bucket)}
        platforms.append(entry)
    platforms.sort(key=lambda item: (-item["records"], item["platform"]))
    # 总计：把各平台的桶再累加一遍不划算，直接按平台档相加（同一个 _Bucket 实现，口径一致）
    for key in seen_platforms:
        _merge(total_now, current.get(key) or _Bucket())
        if previous.get(key) is not None:
            _merge(total_prev, previous[key])

    notes = []
    if clamped:
        notes.append(f"days 上限 {MAX_DAYS} 天，已按 {MAX_DAYS} 天计算（请求的是 {requested} 天）")
    if total_now.unknown_result:
        notes.append(f"{total_now.unknown_result} 条记录的结果码不在已知集合里，按未成功计入分母"
                     "（与签到页七态一致），并单独计数 unknown_result")
    if total_now.no_activity:
        notes.append(f"{total_now.no_activity} 条无活动记录（inactive / unsupported / no_entry / skipped）不进成功率分母")
    if total_now.retrying:
        notes.append(f"{total_now.retrying} 条等自动补跑（cooldown）单列在 retrying：不算失败，"
                     "仍在成功率分母里（当场没签成）")
    if excluded["stale_today"]:
        notes.append(f"{excluded['stale_today']} 条今天的失败发生在凭据更新之前，已剔除（与签到看板同口径）")
    if excluded["orphan_records"]:
        notes.append(f"{excluded['orphan_records']} 条记录属于已删除 / 演示账号，不计入报表")

    summary = total_now.payload(total_prev if total_prev.records else None)
    body = {
        "generated_at": now.isoformat(timespec="seconds"),
        "today": to_s,
        "days": span,
        "days_requested": requested,
        "days_clamped": clamped,
        "max_days": MAX_DAYS,
        "group_by": group,
        "platform_filter": platform_key,
        "window": {"days": span, "from": from_s, "to": to_s},
        "comparison": {"window": {"days": span, "from": prev_from_s, "to": prev_to_s},
                       "current_success_rate": summary["success_rate"],
                       "previous_success_rate": summary["previous_success_rate"],
                       "delta": summary["success_rate_delta"]},
        "summary": summary,
        "platforms": platforms,
        "no_data_platforms": [item["platform"] for item in platforms if item["no_data"]],
        "excluded": excluded,
        "notes": notes,
    }
    if group == GROUP_BY_ACCOUNT:
        rows_out = []
        for acc_id in sorted(per_account):
            account = accounts[acc_id]
            item = dict(account)
            item["username"] = checkin_board._username_of(item)
            mark = str(account["platform"] or "")
            rows_out.append({"account_id": acc_id,
                             "alias": str(account["alias"] or "") or f"#{acc_id}",
                             "username": item["username"],
                             "platform": mark,
                             "platform_name": registry.platform_name(mark) if mark else UNKNOWN_PLATFORM_NAME,
                             "account_status": str(account["status"] or ""),
                             **per_account[acc_id].payload(prev_per_account.get(acc_id))})
        body["accounts"] = rows_out
    return body


def _merge(into: _Bucket, other: _Bucket) -> None:
    """把平台档的计数并进总计（不重算行，避免同一份口径写两遍）。"""
    into.records += other.records
    into.attempts += other.attempts
    into.success += other.success
    into.already += other.already
    into.failed += other.failed
    into.retrying += other.retrying
    into.no_activity += other.no_activity
    into.unknown_result += other.unknown_result
    for kind in FAILURE_KINDS:
        into.kinds[kind] += other.kinds[kind]
    into.durations.extend(other.durations)
    into.duration_missing += other.duration_missing
    into.retried += other.retried
    into.max_attempts = max(into.max_attempts, other.max_attempts)
