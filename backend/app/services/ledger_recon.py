"""签到记录与积分流水的每日对账（防账目漂移）。

背景（2026-12-29 真实核对）：台账里逐项对过——`checkin_records.gained_points` 当日合计 3100 =
`point_ledgers` 当日 `reason='signin'` 合计 3100；千问任务中心净得 177.8012 也与 `task` 流水一致。
这种一致性当时**没有任何东西守着**：一旦哪批改动引入「记了签到但没记流水」或反之，账目就会静默漂移
（此前已发生过「假 0 快照」「取整丢小数」两次同类事故）。本模块把它变成每天都会跑、有结论、有出口
的检查，并且**只读**：不改业务写入口径，不发请求，唯一写入是把差异落进未读告警台账。

## 对账口径（先写清再实现）

对账日 D，逐账号比两个数：

    A（签到侧）= SUM(checkin_records.gained_points)   WHERE checkin_date = D
    B（流水侧）= SUM(point_ledgers.change)            WHERE reason = 'signin' AND substr(ts,1,10) = D
    差异 = A − B

分母只有「签到」这一件事的两份记账。流水侧**只认 `reason='signin'`**，这是口径不是疏忽：

  · `adjust`（余额校准）不进签到对账。它是「平台余额与本地记录不一致」的补差（在别处消费过、
    旧版本记错余额），说的是余额校准，不是签到得了多少分；把它算进来，一次校准就会把当天签到
    对账打成假差异，反过来也能用一条校准把真漏记掩盖掉。
  · `claim` / `growth` / `task` / `lottery` 同样不进：领奖、成长中心、千问任务、抽奖各有各的核对
    方式（例如千问任务中心净得对 `task` 流水），混进来只会把两个口径搅成一个。

## 允许的合理差异（显式建模，不是「差不多就算了」）

1. **平台未返回积分 → `unknown`，不当 0**。签到成功但平台没在响应里返回余额 / 积分时，记录里
   `gained_points` 写的是占位 0，真正的「未知」在 `detail_json` 的 `points_after_known = false`
   （见 checkin_service 的写法）。这种记录不能当「签到得了 0 分」去看，否则每一台取不到余额的
   账号每天都会被判成差异。同理 `gained_points IS NULL`（老库 / 异常数据，schema 是 NOT NULL，
   正常写不进来）一律按未知处理，绝不被 SUM 吃掉当 0。→ 该账号当天 `state='unknown'`，
   **不判定、不告警**，也不进求和。
2. **到账延迟 → `late`，降级为提示**。当天签到、次日才入流水是真实存在的情况（补跑 late_credit
   回填、平台延迟上报），反方向（昨天的流水今天才落库）也一样。两个方向的判据都要求**差额恰好
   等于相邻 `lag_days` 天里那侧缺的金额**，才降级；`lag_days` 默认 1（一天内），设置
   `ledger_recon_lag_days` 可改（0 = 不宽限，所有差异都报），上限 7。提示**不进**未读告警。
3. **余额校准 `adjust` 不计入**：见上，SQL 只取 `reason='signin'`。

## 出口

- **未读告警**：真差异写 `cred_alert_center` 的同一个台账，kind = `ledger_recon_diff`，
  去重键仍是 `(account_id, kind, event_date)`，`event_date` = 对账日 → **每日每账号一条**：
  同一天跑两次是同一个键（不重复），第二天还有差异是新的一天、新的一条。当天该账号恢复一致时
  由本模块 `archive()` 把那条未读收掉（结论转好就不该继续挂着，也与人点过没点过无关）。
- **日报**：`daily_rollup.checkin_points` 的昨日签到与积分块后面追加一句「对账：…」。
  **无差异时不占位**（用户 2026-12-30 明确要求）：一致且没有延迟就不写那一行，只有出问题才写。
- **命令行**：`python -m app.cli recon [--date D] [--json] [--no-alert] [--lag-days N]`
  （与 doctor 同风格：文本 / `--json`，退出码 0 = 一致、1 = 有差异）。

只读：不发请求、不写业务表；唯一写入是未读告警台账（`notify=False` 时连它也不写）。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from .. import config, db
from . import cred_alert_center, result_state, runlog
from . import settings as st

#: 告警台账里的类型（与 cred_alert_center.SYSTEM_KINDS 同一套常量值）
KIND = "ledger_recon_diff"
#: 设置键：到账延迟宽限天数（0 = 不宽限）
SETTING_KEY = "ledger_recon_lag_days"
DEFAULT_LAG_DAYS = 1
MAX_LAG_DAYS = 7
#: 流水侧只认这一个 reason（口径见模块头）
SIGNIN_REASON = "signin"
#: 面板上点主按钮跳去的动作（账号详情：能看到当天签到记录与积分流水）
ACTION = "detail"
ACTION_LABEL = "查看详情"

STATE_OK = "ok"
STATE_LATE = "late"
STATE_UNKNOWN = "unknown"
STATE_DIFF = "diff"
#: 逐账号状态的人话（与 doctor / 告警同一口径：调用方只读这一张表）
STATE_LABELS = {
    STATE_OK: "一致",
    STATE_LATE: "到账延迟（已降级为提示）",
    STATE_UNKNOWN: "积分未知（不参与对账）",
    STATE_DIFF: "差异",
}

#: 一句话口径（CLI / 接口 / 面板直接展示）
DEFINITION = ("同一账号同一天：SUM(checkin_records.gained_points) 应等于 "
              "SUM(point_ledgers.change WHERE reason='signin')；"
              "adjust（余额校准）与 claim/growth/task/lottery 都不参与签到对账；"
              "平台未返回积分记「未知」不按 0；到账延迟在宽限天数内降级为提示")


def _as_day(value) -> date:
    """对账日：缺省 = 昨天（T+1 结算，等当天流水都落完再对）。"""
    if value is None:
        return config.today() - timedelta(days=1)
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"对账日「{value}」不是 YYYY-MM-DD") from None


def _clamp_lag(value) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return DEFAULT_LAG_DAYS
    return max(0, min(number, MAX_LAG_DAYS))


def lag_days_setting() -> int:
    """延迟宽限天数：面板设置优先，没有就用默认 1 天（不往设置里写默认值）。"""
    try:
        raw = st.get(SETTING_KEY)
    except Exception:                                   # noqa: BLE001 - 设置读不出来不能把对账拖挂
        return DEFAULT_LAG_DAYS
    if raw is None or str(raw).strip() == "":
        return DEFAULT_LAG_DAYS
    return _clamp_lag(raw)


# ──────────────────────────────────────────────────────────── 取数（只读）
def _records(day_str: str) -> list:
    """对账日的签到记录（一天一账号一行，UNIQUE(account_id, checkin_date)）。"""
    return db.all("SELECT account_id, result, gained_points, detail_json FROM checkin_records "
                  "WHERE checkin_date = ? ORDER BY account_id, id", (day_str,))


def _signin_totals(day_str: str) -> list:
    """对账日的签到流水合计（**只认 reason='signin'**：adjust / claim / task / lottery 不进）。"""
    return db.all("SELECT account_id, SUM(change) AS total, COUNT(*) AS entries FROM point_ledgers "
                  "WHERE reason = ? AND substr(ts, 1, 10) = ? GROUP BY account_id",
                  (SIGNIN_REASON, day_str))


def _ledger_sum(account_id: int, first: date, last: date) -> int:
    """某账号 [first, last] 区间内的签到流水合计（延迟判定用）。"""
    if last < first:
        return 0
    row = db.one("SELECT SUM(change) AS total FROM point_ledgers WHERE account_id = ? AND reason = ? "
                 "AND substr(ts, 1, 10) >= ? AND substr(ts, 1, 10) <= ?",
                 (int(account_id), SIGNIN_REASON, first.isoformat(), last.isoformat()))
    return int((row["total"] if row and row["total"] is not None else 0) or 0)


def _record_sum(account_id: int, first: date, last: date) -> int:
    """某账号 [first, last] 区间内的签到得分合计（延迟判定用；NULL 不计）。"""
    if last < first:
        return 0
    row = db.one("SELECT SUM(gained_points) AS total FROM checkin_records WHERE account_id = ? "
                 "AND checkin_date >= ? AND checkin_date <= ?",
                 (int(account_id), first.isoformat(), last.isoformat()))
    return int((row["total"] if row and row["total"] is not None else 0) or 0)


def _points_unknown(detail_json) -> bool:
    """这条记录的「积分」是不是未知（平台没返回）。判据只有一处：detail 的 points_after_known。

    签到成功但平台没给余额 / 积分时，服务写的是 `points_after_known = False` +
    `points_unknown_reason`（见 checkin_service.run_checkin 的落库形状），gained_points 是占位 0。
    """
    detail = db.loads(detail_json, {}) if isinstance(detail_json, str) else detail_json
    if not isinstance(detail, dict):
        return False
    return detail.get("points_after_known") is False


def _account_meta() -> dict:
    return {int(row["id"]): (str(row["alias"] or ""), str(row["platform"] or ""))
            for row in db.all("SELECT id, alias, platform FROM accounts")}


# ──────────────────────────────────────────────────────────── 延迟判定
def _late_credit(account_id: int, day: date, diff: int, lag_days: int):
    """差额能不能被相邻 lag_days 天的到账解释掉；能就返回那段说明，不能返回 None。

    两个方向都要看，否则延迟会被算两遍：
      · `next_day`：今天签到、明天才入流水 → 差额（A − B > 0）恰好等于 D+1 … D+lag 的 signin 合计；
      · `prev_day`：昨天的流水今天才落库 → 今天的差额（A − B < 0）恰好等于 D−lag … D−1 那侧
        「记录多于流水」的缺口（否则同一笔延迟会在昨天报「提示」、今天报「差异」，等于白降级）。
    """
    if lag_days <= 0 or diff == 0:
        return None
    if diff > 0:
        ahead = _ledger_sum(account_id, day + timedelta(days=1), day + timedelta(days=lag_days))
        if ahead == diff:
            return {"kind": "next_day", "days": lag_days, "amount": ahead}
        return None
    window = lag_days
    before = _record_sum(account_id, day - timedelta(days=window), day - timedelta(days=1)) \
        - _ledger_sum(account_id, day - timedelta(days=window), day - timedelta(days=1))
    if before > 0 and before == -diff:
        return {"kind": "prev_day", "days": window, "amount": before}
    return None


# ──────────────────────────────────────────────────────────── 对账
_EMPTY_SLOT = {"records": 0, "signed": 0, "known_sum": 0, "unknown": 0, "null_points": 0}


def reconcile(day=None, *, lag_days=None) -> dict:
    """逐账号对账（只读）：返回逐账号差异 + 汇总差异 + 延迟 / 未知分类。

    返回的每个账号项：account_id / alias / platform / records / signed / record_sum /
    ledger_entries / ledger_sum / diff / state / late（延迟时才有）/ unknown_records / null_records。
    """
    target = _as_day(day)
    day_str = target.isoformat()
    lag = lag_days_setting() if lag_days is None else _clamp_lag(lag_days)
    meta = _account_meta()

    records: dict = {}
    for row in _records(day_str):
        account_id = int(row["account_id"])
        slot = records.setdefault(account_id, dict(_EMPTY_SLOT))
        slot["records"] += 1
        if str(row["result"] or "") in result_state.DONE_RESULTS:
            slot["signed"] += 1
        gained = row["gained_points"]
        if gained is None:
            slot["null_points"] += 1          # NULL = 未知，绝不当 0 求和
            continue
        if _points_unknown(row["detail_json"]):
            slot["unknown"] += 1              # 平台没返回积分：这条不进求和
            continue
        slot["known_sum"] += int(gained)

    ledgers = {int(row["account_id"]): {"total": int(row["total"] or 0),
                                        "entries": int(row["entries"] or 0)}
               for row in _signin_totals(day_str)}

    accounts = []
    for account_id in sorted(set(records) | set(ledgers)):
        slot = records.get(account_id) or dict(_EMPTY_SLOT)
        ledger_side = ledgers.get(account_id) or {"total": 0, "entries": 0}
        record_sum, ledger_sum = slot["known_sum"], ledger_side["total"]
        diff = record_sum - ledger_sum
        late = None
        if slot["unknown"] or slot["null_points"]:
            # 有一条积分未知：这天的签到侧不是「得了 0 分」，整天的差额不可判定
            state = STATE_UNKNOWN
        elif diff == 0:
            state = STATE_OK
        else:
            late = _late_credit(account_id, target, diff, lag)
            state = STATE_LATE if late else STATE_DIFF
        alias, platform = meta.get(account_id, ("", ""))
        accounts.append({
            "account_id": account_id,
            "alias": alias or f"#{account_id}",
            "platform": platform,
            "records": slot["records"],
            "signed": slot["signed"],
            "record_sum": record_sum,
            "ledger_entries": ledger_side["entries"],
            "ledger_sum": ledger_sum,
            "diff": diff,
            "state": state,
            "state_label": STATE_LABELS[state],
            "late": late,
            "unknown_records": slot["unknown"],
            "null_records": slot["null_points"],
        })

    differences = [item for item in accounts if item["state"] == STATE_DIFF]
    late_rows = [item for item in accounts if item["state"] == STATE_LATE]
    unknown_rows = [item for item in accounts if item["state"] == STATE_UNKNOWN]
    record_total = sum(item["record_sum"] for item in accounts)
    ledger_total = sum(item["ledger_sum"] for item in accounts)
    return {
        "ok": True,
        "day": day_str,
        "lag_days": lag,
        "definition": DEFINITION,
        "consistent": not differences,
        "accounts": accounts,
        "differences": differences,
        "late": late_rows,
        "unknown": unknown_rows,
        "totals": {
            "accounts": len(accounts),
            "record_sum": record_total,
            "ledger_sum": ledger_total,
            "diff": record_total - ledger_total,
            "differences": len(differences),
            "late": len(late_rows),
            "unknown_accounts": len(unknown_rows),
        },
        "generated_at": config.now().isoformat(timespec="seconds"),
    }


# ──────────────────────────────────────────────────────────── 文案
def conclusion(report: dict) -> str:
    """一句话结论：「一致」或「N 个账号有差异」（日报 / CLI / 告警都用这一句）。"""
    count = len((report or {}).get("differences") or [])
    return "一致" if count == 0 else f"{count} 个账号有差异"


def line(report: dict) -> str:
    """带前缀的那一行：「对账：一致」。延迟 / 未知按需附在后面（有才写，不占位）。

    一致但有延迟时写「对账：一致（另 N 个账号到账延迟，已降级为提示）」——降级为提示不等于藏起来。
    """
    data = report or {}
    text = "对账：" + conclusion(data)
    late = len(data.get("late") or [])
    unknown = len(data.get("unknown") or [])
    tails = []
    if late:
        tails.append(f"另 {late} 个账号到账延迟，已降级为提示")
    if unknown:
        tails.append(f"另 {unknown} 个账号积分未知，未参与对账")
    if tails:
        text += "（" + "；".join(tails) + "）"
    return text


def _text(item: dict) -> str:
    """告警正文：两侧金额 + 差多少 + 记录条数（不含任何凭据；过 redact 并截断）。"""
    diff = int(item.get("diff") or 0)
    text = (f"签到与积分流水对不上：签到记了 {int(item.get('record_sum') or 0)} 分，"
            f"当日 signin 流水 {int(item.get('ledger_sum') or 0)} 分（差 {diff:+d}）；"
            f"签到记录 {int(item.get('records') or 0)} 条（签成 {int(item.get('signed') or 0)}）；"
            f"余额校准 adjust 不计入")
    return runlog.redact(text)[:500]


def _already_read(account_id: int, day_str: str) -> bool:
    """当天那条对账告警是不是已经被用户点掉了。

    人看过就不该再被变回未读（与签到连续失败告警同一口径）：否则同一天每跑一次对账
    （日报预览、CLI、21:00 与 03:45 两个作业）就把它重新标成未读一次，等于刷屏。
    """
    row = db.one("SELECT read_at FROM cred_alerts WHERE account_id = ? AND kind = ? AND event_date = ? "
                 "ORDER BY id LIMIT 1", (int(account_id), KIND, str(day_str)))
    return row is not None and row["read_at"] is not None


# ──────────────────────────────────────────────────────────── 入口
def run(day=None, *, lag_days=None, notify: bool = True) -> dict:
    """跑一次对账：真差异写进未读告警（每日每账号一条），恢复一致的归档当天那条。

    ``notify=False`` 只算不写（日报 / CLI 的 --no-alert 用）。**不抛异常**：一条写不进去不影响其余。
    """
    report = reconcile(day, lag_days=lag_days)
    if not notify:
        report["alerts"] = {"created": 0, "refreshed": 0, "archived": 0, "failed": 0, "skipped_read": 0}
        return report
    created = refreshed = archived = failed = skipped = 0
    for item in report["differences"]:
        try:
            if _already_read(item["account_id"], report["day"]):
                skipped += 1                    # 人点掉了：当天不再重开（点掉不等于永久静音，第二天是新键）
                continue
            out = cred_alert_center.record(KIND, alias=item["alias"], platform=item["platform"],
                                           reason=_text(item), action=ACTION, action_label=ACTION_LABEL,
                                           account_id=item["account_id"], event_date=report["day"])
        except Exception as exc:                    # noqa: BLE001 - 一条写不进去不能拖掉其余账号
            failed += 1
            runlog.warn("checkin", f"签到积分对账告警写入失败（账号 {item['account_id']}）："
                                    f"{type(exc).__name__}: {exc}")
            continue
        if out.get("created"):
            created += 1
        else:
            refreshed += 1
    # 结论转好的一天（一致 / 只剩延迟）：当天那条未读收掉，不靠人去点
    for item in report["accounts"]:
        if item["state"] not in (STATE_OK, STATE_LATE):
            continue
        try:
            archived += cred_alert_center.archive(KIND, account_id=item["account_id"],
                                                  event_date=report["day"])
        except Exception as exc:                    # noqa: BLE001
            failed += 1
            runlog.warn("checkin", f"签到积分对账告警归档失败（账号 {item['account_id']}）："
                                    f"{type(exc).__name__}: {exc}")
    report["alerts"] = {"created": created, "refreshed": refreshed, "archived": archived,
                        "failed": failed, "skipped_read": skipped}
    if created:
        runlog.warn("checkin", f"签到积分对账：{report['day']} 有 {len(report['differences'])} 个账号对不上，"
                                f"已进未读告警（新增 {created} 条）")
    return report


def scheduled_run(trigger: str = "scheduled") -> dict:
    """调度器每日作业入口（异常不外抛，避免打断调度线程）。"""
    try:
        report = run()
    except Exception as exc:                        # noqa: BLE001 - 巡检查不出结论也要留在日志里
        runlog.exception("checkin", f"签到积分对账整体失败：{type(exc).__name__}: {exc}")
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "trigger": str(trigger),
                "day": "", "consistent": True, "differences": [], "alerts": {"created": 0}}
    report["trigger"] = str(trigger)
    return report


def summary_for(day=None, *, lag_days=None):
    """只读取一份对账结论给日报用；算不出来返回 None（不拿「一致」冒充没查过）。"""
    try:
        return reconcile(day, lag_days=lag_days)
    except Exception as exc:                        # noqa: BLE001
        runlog.warn("notify", f"签到积分对账算不出来（{type(exc).__name__}: {exc}）")
        return None
