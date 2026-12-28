"""今日签到结论的单一真源：健康摘要 / 总览统计卡 / 待办三处都从这里取数。

口径（一句话，「今天没签成」只有这一个意思）：
  在册且启用（accounts.status = 'active'）的账号里，今天没拿到 ok / already 结论的账号数
  （= 失败 + 等补跑 + 未开始 + 平台无签到活动）。其中「平台本来没有签到活动」
  （inactive / unsupported / no_entry）与「等自动补跑」（cooldown）单列、不算失败；
  「未开始」= 今天没有可用记录（含换过凭据后被剔除的旧失败）。
  回收站（status='deleted'）与在册但非启用（disabled / expired / restricted）各自一个桶、
  单独计数，都不进「今天没签成」。演示账号（凭据带 mock 标记）照样算——它们同样是「在册且
  启用」的账号，总览与待办一直以来也是这么算的，这里不另设一套剔除规则。

为什么要有这一个模块（2026-12-28 真实界面验收）：
  同一页三处「今天没签成」互相矛盾——健康摘要 1 次（走 checkin_quality，不含已删除账号）、
  总览统计卡 2 次（/api/dashboard 自己的 SQL，含已删除账号）、待办 5 个（另一套「未成功」
  集合，把 inactive / unsupported / no_session 一起算进去）。三处各写一遍 SQL 与分类，
  数字必然越走越远。现在三处只调这里的 day()，字段名与文案都出自同一份 payload。

只读：不发请求、不写库、不发通知。
"""
from __future__ import annotations

from .. import config, db
from . import checkin_service as cs
from . import result_state

SCOPE_ACTIVE = "active"        # 在册且启用
SCOPE_INACTIVE = "inactive"    # 在册但非启用：disabled / expired / restricted / 其它
SCOPE_DELETED = "deleted"      # 回收站
SCOPES = (SCOPE_ACTIVE, SCOPE_INACTIVE, SCOPE_DELETED)

STATE_SIGNED = "signed"
STATE_FAILED = "failed"
STATE_RETRYING = "retrying"
STATE_NO_ACTIVITY = "no_activity"
STATE_NOT_RUN = "not_run"

STATE_LABELS = {STATE_SIGNED: "已签", STATE_FAILED: "失败", STATE_RETRYING: "等补跑",
                STATE_NO_ACTIVITY: "平台无签到活动", STATE_NOT_RUN: "未开始"}
#: 结论分项的文字固定在这一处：待办、体检摘要、接口都从这里取，避免同一个数字三种叫法
BREAKDOWN_PARTS = ((STATE_FAILED, "失败"), (STATE_RETRYING, "等补跑"),
                   (STATE_NOT_RUN, "未开始"), (STATE_NO_ACTIVITY, "平台无签到活动"))

#: 一句话口径，接口 / 报告可直接展示
DEFINITION = ("今天没签成 = 在册且启用（status='active'）的账号里今天没拿到 ok/already 结论的账号数"
              "（失败 + 等补跑 + 未开始 + 平台无签到活动）；回收站与在册但非启用的账号单独计数、不计入")
SCOPE_LABEL = "在册且启用（status='active'）"

#: 别的结果码都算失败；这两个「还没结论」的单列
RETRYING_RESULTS = ("cooldown",)


def scope_of(status) -> str:
    """账号的 status → 桶。只有 active 进「今天没签成」，其余两桶都单独计数。"""
    text = str(status or "")
    if text == SCOPE_DELETED:
        return SCOPE_DELETED
    if text == SCOPE_ACTIVE:
        return SCOPE_ACTIVE
    return SCOPE_INACTIVE


def state_of(result) -> str:
    """结果码 → 五态之一（与签到看板 / 七态结果机同源，不另立一套）。"""
    text = str(result or "")
    if not text:
        return STATE_NOT_RUN
    if text in result_state.DONE_RESULTS:          # ok / already = 签上了
        return STATE_SIGNED
    if text in RETRYING_RESULTS:                   # cooldown = 等自动补跑，不是失败
        return STATE_RETRYING
    if text in result_state.NO_ACTIVITY_RESULTS:   # 平台本来没有签到活动，不进分母也不算失败
        return STATE_NO_ACTIVITY
    return STATE_FAILED


class Bucket:
    """一个桶里的结论计数；三个桶共用这一份实现，口径只有一处。"""

    __slots__ = ("accounts", "records", "ok", "already", "failed", "retrying", "no_activity",
                 "not_run", "stale", "gained", "by_result", "not_run_items")

    def __init__(self) -> None:
        self.accounts = 0
        self.records = 0
        self.ok = 0
        self.already = 0
        self.failed = 0
        self.retrying = 0
        self.no_activity = 0
        self.not_run = 0
        self.stale = 0
        self.gained = 0
        self.by_result: dict[str, int] = {}
        self.not_run_items: list[dict] = []

    def add_account(self, account) -> None:
        self.accounts += 1

    def add_not_run(self, account) -> None:
        account_id = int(account["id"])
        self.not_run += 1
        self.not_run_items.append({"account_id": account_id,
                                   "alias": str(account["alias"] or "") or f"#{account_id}",
                                   "platform": str(account["platform"] or "")})

    def add_record(self, row) -> None:
        self.records += 1
        self.gained += int(row["gained_points"] or 0)
        result = str(row["result"] or "")
        state = state_of(result)
        if state == STATE_SIGNED:
            if result == "already":
                self.already += 1
            else:
                self.ok += 1
            return
        if state == STATE_RETRYING:
            self.retrying += 1
            return
        if state == STATE_NO_ACTIVITY:
            self.no_activity += 1
            return
        self.failed += 1
        key = result or "unknown"
        self.by_result[key] = self.by_result.get(key, 0) + 1

    def add_stale(self) -> None:
        """换过凭据前的旧失败：不算今天结论，单独记一笔，好在文案里说清楚。"""
        self.stale += 1

    def payload(self) -> dict:
        signed = self.ok + self.already
        concluded = signed + self.failed + self.retrying + self.no_activity
        concluded_not_signed = self.failed + self.retrying + self.no_activity
        return {
            "accounts": self.accounts,
            "records": self.records,
            "ok": self.ok,
            "already": self.already,
            "signed": signed,
            "failed": self.failed,
            "retrying": self.retrying,
            "no_activity": self.no_activity,
            "not_run": self.not_run,
            "concluded": concluded,
            # 有结论但没签成（失败 / 等补跑 / 平台无签到活动）：待办「今天没签成」用这个数
            "concluded_not_signed": concluded_not_signed,
            # 全部没签成，含今天还没开始的
            "not_succeeded": concluded_not_signed + self.not_run,
            "stale_ignored": self.stale,
            "failed_by_result": dict(sorted(self.by_result.items())),
            "gained_points": self.gained,
            "not_run_accounts": list(self.not_run_items),
        }


def day(day=None) -> dict:
    """某一天的签到结论分桶（只读）。day 缺省为今天，格式 YYYY-MM-DD。"""
    today = config.today()
    target = str(day or today.isoformat())
    buckets = {scope: Bucket() for scope in SCOPES}

    records = db.all("SELECT account_id, result, gained_points, finished_at FROM checkin_records "
                     "WHERE checkin_date = ? ORDER BY account_id", (target,))
    by_account = {int(row["account_id"]): row for row in records}

    for account in db.all("SELECT id, alias, platform, status, credential_issued_at "
                          "FROM accounts ORDER BY id"):
        bucket = buckets[scope_of(account["status"])]
        bucket.add_account(account)
        row = by_account.pop(int(account["id"]), None)
        if row is None:
            bucket.add_not_run(account)
            continue
        # 换过凭据后留下的当天失败不算今天的结论：与签到看板 / 账号健康同一口径
        if target == today.isoformat() and cs.stale_failure(account, row):
            bucket.add_stale()
            bucket.add_not_run(account)
            continue
        bucket.add_record(row)

    active = buckets[SCOPE_ACTIVE]
    return {
        "date": target,
        "today": today.isoformat(),
        "definition": DEFINITION,
        "scope": SCOPE_ACTIVE,
        "scope_label": SCOPE_LABEL,
        "accounts": {
            "active": active.accounts,
            "inactive": buckets[SCOPE_INACTIVE].accounts,
            "deleted": buckets[SCOPE_DELETED].accounts,
            "in_book": active.accounts + buckets[SCOPE_INACTIVE].accounts,
        },
        "active": active.payload(),
        # 在册但非启用：单独计数，不进「今天没签成」（否则会和待办里的「登录失效 / 被平台限制」重复计一次）
        "inactive": buckets[SCOPE_INACTIVE].payload(),
        # 回收站：单独计数，不进「今天没签成」，文案里必须写明「不计入」
        "deleted": buckets[SCOPE_DELETED].payload(),
        "orphan_records": len(by_account),
    }


def breakdown(payload: dict, states=None) -> str:
    """「失败 2、等补跑 1、未开始 3」：只列非 0 的项；全 0 返回空串。"""
    names = dict(BREAKDOWN_PARTS)
    order = list(states or [state for state, _ in BREAKDOWN_PARTS])
    parts = [f"{names[state]} {int(payload.get(state) or 0)}"
             for state in order if int(payload.get(state) or 0)]
    return "、".join(parts)


def lean(payload: dict) -> dict:
    """去掉逐账号清单（大盘 / 托盘 30 秒轮询只要数字，不背几百条别名）。"""
    return {key: value for key, value in payload.items() if key != "not_run_accounts"}
