"""签到同根因连续失败 → 自动升级为一条未读告警（每日巡检的最后一步）。

背景：签到失败过去只是一条记录。签到页能看、质量报表能算、根因报表能分类，但同一种根因在一个账号上
连着挂好几天，**没人会被惊动**——没有通知渠道时更是没人看得见。本模块补的就是「自动找人」这一环：
同根因连续 N 天（默认 3）就写一条未读告警到 cred_alert_center 的同一个台账上（面板首页就是出口）。

三条口径：

1. **根因只认一处**：每条失败的签到记录用 ``checkin_failure_reason.classify`` 归到八类根因之一，
   本模块不写第二套判据（判据改一处，报表与告警一起变）。``unknown`` **单独成段，不并入任何已知类**：
   timeout / unknown / unknown 连着三天只算「unknown 2 天」，不许凑成 3 天。
2. **连续 = 相邻自然日，且这段得是「现在还在发生」**：某账号某根因的 streak，从「这个账号最近一个
   有定论的那天」往回数相邻自然日；那一天不是这个根因（签上了 / 换了根因 / 那天没跑）就算断了，
   streak 归零——**恢复就自动停止升级**。锚点还必须在近 ``RECENT_DAYS`` 天内，
   太久以前的旧 streak 不再翻出来报（它已经不是「现在还在发生」的问题）。
   没定论的结论码（cooldown / partial / dry_run / inactive / no_entry）既不算续上、也不算打断，
   那一天当作不存在。
3. **一段 streak 只报一条**：去重仍然交给 ``cred_alert_center.record``，键还是它的
   ``(account_id, kind, event_date)``，其中 ``event_date = 这段 streak 的第一天``——那一天就是这段 streak
   在台账里的身份。于是：同一天跑两次是同一个键（不重复）；跨天还在同一段是同一个键（不刷屏，
   只把正文里的连续天数刷新成最新值）；中间好过一天后再连着挂，是新的第一天 → 新的一条。
   **日期不能从键里拿掉**：拿掉以后第二段 streak 永远发不出来（就是 cred_alert_center 历史上
   「去重键缺日期导致告警永不发」的同一个坑，见 tests/test_cred_alert_badge.py 的反向验证）。
4. **恢复不自动消警**：streak 断了就只是不再升级；已经发出去的未读告警**不自动标已读**，留给人点掉。
   正文在天数增长时会跟着刷新，但只刷新**还没被读过**的那条——人看过之后就不再动它
   （否则每天把人读过的东西重新变未读，就是刷屏）。

开关：设置 ``checkin_streak_days``（默认 3，``0`` = 关掉这一步；可 1–30），环境变量
``AICTRL_CHECKIN_STREAK_DAYS`` 是同一个默认值的入口。入口挂在每日巡检：
``Scheduler._daily_digest_job``（每日异常汇总之后）与 ``Scheduler._backup_drill_job``（备份演练之后）
各调一次，两侧都幂等，任意一个作业被关掉都还有另一个在跑。

轨迹：只读 checkin_records + accounts；写也只写 cred_alert_center 的台账（不写 notifications、
不改账号状态）。告警正文不含令牌 / Cookie：平台原文过 ``runlog.redact`` 并截断。
"""
from __future__ import annotations

from datetime import date, timedelta

from .. import config, db
from . import checkin_failure_reason as cfr
from . import cred_alert_center, result_state, runlog
from . import settings as st

#: 台账里的告警类型（与 cred_alert_center.SYSTEM_KINDS 同一套常量值）
KIND = "checkin_failure_streak"
#: 设置键：连续几天就升级（0 = 关掉这一步）
SETTING_KEY = "checkin_streak_days"
DEFAULT_DAYS = 3
MIN_DAYS = 1
#: 与根因报表同一窗口上限（再多也只是「很久以前的事」）
MAX_DAYS = cfr.MAX_DAYS
LOOKBACK_DAYS = cfr.MAX_DAYS
#: 锚点（这个账号最近一个有定论的那天）必须在近 N 天内，否则这段 streak 已不是「现在还在发生」
RECENT_DAYS = 2
#: 面板上点「看失败根因」跳去的动作
ACTION = "checkin-failure-streak"
ACTION_LABEL = "看失败根因"


# ──────────────────────────────────────────────────────────── 开关与阈值
def days_setting() -> int:
    """连续天数阈值：面板设置优先，没有就用 config 的默认值（环境变量 AICTRL_CHECKIN_STREAK_DAYS，默认 3）。"""
    try:
        return int(st.get(SETTING_KEY) or 0)
    except (TypeError, ValueError):
        return DEFAULT_DAYS


def enabled() -> tuple[bool, str]:
    """这一步开没开、没开的原因（只看配置）。"""
    days = days_setting()
    if days <= 0:
        return False, f"签到同根因连续失败告警已关闭（{SETTING_KEY}=0）"
    if days < MIN_DAYS or days > MAX_DAYS:
        return False, f"连续天数阈值「{days}」不在 {MIN_DAYS}–{MAX_DAYS} 之间，这一步没有跑"
    return True, ""


# ──────────────────────────────────────────────────────────── 取数与聚合
def _is_decisive(result) -> bool:
    """这一天有没有定论：失败（含需人工 / 受限）或真签上了。cooldown / partial / dry_run / 平台无活动都算没定论。"""
    text = str(result or "")
    return cfr.is_failure(text) or text in result_state.DONE_RESULTS


def _snapshot(today: date) -> tuple[dict, dict]:
    """窗口内的记录 → ({(账号, 根因): {日期: 样本}}, {账号: 最近一个有定论的那天})。

    根因只认 ``checkin_failure_reason.classify``（八类判据唯一真源）；样本里的平台原文过
    ``runlog.redact`` 并按根因报表同一口径截断，账号别名不进正文（台账里已有 alias 列）。
    """
    first = (today - timedelta(days=LOOKBACK_DAYS - 1)).isoformat()
    rows = db.all(
        "SELECT r.account_id, r.checkin_date, r.result, r.code, r.detail_json, r.finished_at, r.started_at, "
        "COALESCE(a.alias, '') AS alias, COALESCE(a.platform, '') AS platform "
        "FROM checkin_records r LEFT JOIN accounts a ON a.id = r.account_id "
        "WHERE r.checkin_date >= ? AND r.checkin_date <= ? ORDER BY r.checkin_date DESC, r.id DESC",
        (first, today.isoformat()))
    samples: dict = {}
    latest: dict = {}
    for row in rows:
        account_id = int(row["account_id"])
        day = str(row["checkin_date"] or "")
        result = str(row["result"] or "")
        if not day or not _is_decisive(result):
            continue
        if day > latest.get(account_id, ""):
            latest[account_id] = day
        if not cfr.is_failure(result):
            continue
        detail = db.loads(row["detail_json"], {})
        detail = detail if isinstance(detail, dict) else {}
        # 平台原文的位置与根因报表一致：detail.message 优先，回落到平台原始 error 字段
        message = (detail.get("message") or detail.get("platform_error_description")
                   or detail.get("platform_error") or "")
        verdict = cfr.classify(result, row["code"], message, detail)
        bucket = samples.setdefault((account_id, verdict["reason"]), {})
        if day in bucket:                       # 一天一条（UNIQUE(account_id, checkin_date)），留最新那条
            continue
        bucket[day] = {
            "alias": str(row["alias"] or ""),
            "platform": str(row["platform"] or ""),
            "checkin_date": day,
            "result": result,
            "code": str(row["code"] or ""),
            "message": cfr._clip(cfr._redact(message)),
            "evidence": verdict["evidence"],
            "at": str(row["finished_at"] or row["started_at"] or ""),
        }
    return samples, latest


def _order(reason: str) -> int:
    return cfr.REASONS.index(reason) if reason in cfr.REASONS else len(cfr.REASONS)


def streaks(today: date | None = None, threshold: int | None = None) -> list[dict]:
    """当前还在发生的 streak（连续天数 ≥ 阈值），按「该先去处理」的顺序排。只读。"""
    today = today or config.today()
    threshold = days_setting() if threshold is None else int(threshold)
    if threshold <= 0:
        return []
    samples, latest = _snapshot(today)
    floor = (today - timedelta(days=RECENT_DAYS)).isoformat()
    out = []
    for (account_id, reason), days in samples.items():
        anchor = max(days)
        # 这个账号最近一个有定论的那天不是这个根因 → 这段 streak 已经被打断（成功 / 换根因）
        if anchor != latest.get(account_id):
            continue
        if anchor < floor:                      # 太久没定论：这段 streak 不是「现在还在发生」
            continue
        count = 0
        cursor = date.fromisoformat(anchor)
        while cursor.isoformat() in days and count < MAX_DAYS:
            count += 1
            cursor -= timedelta(days=1)
        if count < threshold:
            continue
        out.append({
            "account_id": account_id,
            "reason": reason,
            "reason_label": cfr.REASON_LABELS[reason],
            "days": count,
            "start_day": (date.fromisoformat(anchor) - timedelta(days=count - 1)).isoformat(),
            "last_day": anchor,
            "alias": days[anchor]["alias"],
            "platform": days[anchor]["platform"],
            "sample": days[anchor],
        })
    out.sort(key=lambda item: (-item["days"], _order(item["reason"]), item["account_id"]))
    return out


# ──────────────────────────────────────────────────────────── 正文与写入
def _text(item: dict) -> str:
    """告警正文：根因 + 连续天数 + 最近一条代表样本（平台原文已脱敏、已截断）。

    账号别名不进正文：台账的 alias 列已经有它了，正文里再写一遍既重复、也会被贴进群里时多带一份身份信息。
    """
    sample = item["sample"]
    quote = sample["message"] or "（平台没给原文）"
    code = sample["code"] or "（无 code）"
    text = (f"签到连续 {item['days']} 天同一根因失败：{item['reason_label']}（{item['reason']}）；"
            f"{sample['platform'] or '未知平台'}；最近一次 {sample['checkin_date']} {code}「{quote}」；"
            f"判据 {sample['evidence']}；自 {item['start_day']} 起")
    if item["reason"] == cfr.REASON_UNKNOWN:
        text += "；未识别根因不与已知类合并计数，这些失败还没匹配任何判据，需要补判据"
    return text


def _existing(account_id: int, start_day: str):
    """这段 streak 在台账里有没有行（键与 cred_alert_center 一致：账号 + 类型 + 事件日期）。"""
    return db.one("SELECT id, read_at FROM cred_alerts WHERE account_id = ? AND kind = ? AND event_date = ? "
                  "ORDER BY id LIMIT 1", (int(account_id), KIND, str(start_day)))


def _write(item: dict) -> dict:
    """一段 streak → 一条系统告警：没有就新建；有且还没读过就刷新正文；人读过了就不再动它。"""
    row = _existing(item["account_id"], item["start_day"])
    if row is not None and row["read_at"] is not None:
        return {"skipped_read": 1}
    out = cred_alert_center.record(KIND, alias=item["alias"], platform=item["platform"],
                                   reason=_text(item), action=ACTION, action_label=ACTION_LABEL,
                                   account_id=item["account_id"], event_date=item["start_day"])
    return {"created": 1} if out.get("created") else {"refreshed": 1}


# ──────────────────────────────────────────────────────────── 入口
def run(*, trigger: str = "scheduled") -> dict:
    """跑一次巡检：算 streak → 超阈值的写未读告警（幂等）。**不抛异常**。"""
    ok, why = enabled()
    threshold = days_setting()
    if not ok:
        return {"ok": True, "enabled": False, "reason": why, "threshold": threshold,
                "alerted": 0, "refreshed": 0, "skipped_read": 0, "failed": 0,
                "streaks": [], "trigger": str(trigger)}
    today = config.today()
    items = streaks(today, threshold)
    created = refreshed = skipped = failed = 0
    for item in items:
        try:
            outcome = _write(item)
        except Exception as e:                    # 一条写不进去不能拖掉其余几段
            failed += 1
            runlog.warn("checkin", f"签到连续失败告警写入失败（账号 {item['account_id']} / {item['reason']}）："
                                    f"{type(e).__name__}: {e}")
            continue
        created += outcome.get("created", 0)
        refreshed += outcome.get("refreshed", 0)
        skipped += outcome.get("skipped_read", 0)
    if created:
        runlog.warn("checkin", f"签到同根因连续失败升级：新增 {created} 条未读告警"
                                f"（阈值 {threshold} 天，命中 {len(items)} 段 streak）")
    elif refreshed:
        runlog.info("checkin", f"签到同根因连续失败：刷新 {refreshed} 段 streak 的告警正文（阈值 {threshold} 天）")
    return {"ok": True, "enabled": True, "threshold": threshold, "today": today.isoformat(),
            "alerted": created, "refreshed": refreshed, "skipped_read": skipped, "failed": failed,
            "streaks": [{key: item[key] for key in ("account_id", "reason", "reason_label", "days",
                                                    "start_day", "last_day", "platform")} for item in items],
            "trigger": str(trigger)}


def scheduled_run() -> dict:
    """调度器每日作业的入口（异常不外抛，避免打断调度线程）。"""
    try:
        return run(trigger="scheduled")
    except Exception as e:                        # 兜底：run 自己已处理单条失败
        runlog.exception("checkin", f"签到同根因连续失败巡检整体失败：{type(e).__name__}: {e}")
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "alerted": 0, "streaks": []}
