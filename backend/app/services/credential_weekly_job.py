"""凭据健康周报的定时存档作业：每周一生成**上一个完整自然周**的周报 → 落库存档 → 失败进未读告警。

为什么单独一个模块：周报本身（app.services.credential_weekly.collect / render / headline）是「随时能算一次」
的只读聚合，CLI 与 /api/credentials/weekly 都直接调它，口径不能动；这里只做定时化那一层——
**存哪一周、几点跑、结论存哪、什么时候告警、留几周**。取数与判定一行都不重写。

四条口径：

1. **存的是上一个完整自然周**（周一到周日），不是「近 7 天」。周报的口径本身就是自然周
   （credential_weekly.week_bounds），要存档的那一周等于「以上周日 23:59:59 为现在」算出来的那份
   ——与 `python -m app.tools.weekly_credential --at <上周日>23:59:59` 完全同输入同输出。
   默认每周一 09:00 跑（上一天就是周日，一周刚过完），由设置 cred_weekly_time 控制，留空 = 单独关闭。
2. **结论落库到 cred_weekly_runs**：状态（ok / empty / failed）、一句话结论、中英两份 Markdown、
   整份结构化报告都在里面，只保留最近 N 周（KEEP_DEFAULT = 12）。
   不复用 backup_drill_runs（那是备份演练结论，按备份文件名记，混进去会让「最近一次演练结论」导成错的），
   也不复用 task_runs（周报是设备级常驻作业，没有任务行，塞进去等于造一个假任务）。
3. **无事件周也要存档**：上一个完整自然周一个凭据事件都没有时，仍写一条 state=empty 的记录
   （结论句「本周无相关事件」），面板照常显示为**正常态**而不是空白——「这一周什么都没发生」本身就是结论。
4. **失败写失败态 + 进未读告警**：取数异常（collect / render 抛错）算 failed，落一条 state=failed 的行，
   并经 cred_alert_center 的 SYSTEM_KINDS 机制写一条未读告警（去重键含日期，同一天重跑只刷新不重复）；
   之后某次生成成功时把这条告警归档（结论转好）。
"""
from __future__ import annotations

import json
import time
from datetime import datetime, time as dtime

from .. import config, db
from . import cred_alert_center, credential_weekly, credential_weekly_view, runlog
from . import settings as st

#: 存档保留最近多少周（一周一行、每行几十 KB 的报告文本，12 周足够看出一个季度的走势）
KEEP_DEFAULT = 12
#: 告警类型：与 cred_alert_center.SYSTEM_KINDS 同一套常量值
ALERT_FAILED = "cred_weekly_failed"
#: 存档作业固定在一周里的哪一天：周一（0 = Monday，与 date.weekday() 同一口径）
WEEKDAY = 0
WEEKDAY_LABEL = "周一"
#: 三态的人话（failed 不是「没有结论」，是「这次没算出来」）
STATE_LABELS = {"ok": "已存档", "empty": "本周无相关事件", "failed": "生成失败"}
#: message 长度上限：台账是结论，不是报告全文（全文在 markdown 列里）
MESSAGE_LIMIT = 500


def enabled() -> tuple[bool, str]:
    """这个作业开没开、没开的原因（只看设置，与账号角色无关）。"""
    raw = str(st.get("cred_weekly_time") or "").strip()
    if not raw:
        return False, "周报存档时间留空（单独关闭）"
    if st.cred_weekly_time() is None:
        return False, f"周报存档时间「{raw}」不是合法的 HH:MM，作业没有排期"
    return True, ""


def target_week(now=None) -> dict:
    """要存档的那一周：**上一个完整自然周**（周一到周日），以及代表「现在」的那一刻。

    取上周日 23:59:59 作为 collect() 的 now，于是 report["week"] 正好是上一个完整自然周
    （open=False），"上周" 那一列是再往前一周——与面板「上周」视图同输入同输出。
    """
    now_dt = credential_weekly._now(now)
    window = credential_weekly.week_bounds(now_dt, 1)
    sunday = window["sunday"]
    return {"start": window["start"], "end": sunday,
            "moment": datetime.combine(sunday, dtime(23, 59, 59))}


def _md(day) -> str:
    return day.strftime("%m-%d") if day is not None else ""


def _message(state: str, week: dict) -> str:
    """存档里的结论句：三种状态各一句话（空周也必须有话，不能是空串）。"""
    span = f"{_md(week['start'])} ~ {_md(week['end'])}"
    if state == "empty":
        return f"本周无相关事件：{span} 没有新增到期/失效、没有修复，也没有即将到期的凭据"
    if state == "failed":
        return f"周报生成失败：{span}"
    return f"已存档：{span} 的凭据健康周报"


def _persist(row: dict) -> int | None:
    """按 (owner_id, week_start) upsert：同一周重跑是覆盖，不堆重复行。写失败只记日志、返回 None。"""
    try:
        existing = db.one("SELECT id FROM cred_weekly_runs WHERE week_start = ? ORDER BY id DESC LIMIT 1",
                          (str(row["week_start"]),))
        payload = dict(row)
        payload["updated_at"] = db.now()
        if existing is not None:
            db.update("cred_weekly_runs", int(existing["id"]), payload)
            return int(existing["id"])
        payload["created_at"] = db.now()
        return int(db.insert("cred_weekly_runs", payload))
    except Exception as e:                       # noqa: BLE001 - 存档写不进去也要把结论返回给调用方
        runlog.warn("scheduler", f"周报存档写库失败：{type(e).__name__}: {e}")
        return None


def _prune(keep: int) -> int:
    """只保留最近 keep 周（按 week_start 倒序），多余的删掉。返回删了几行。"""
    keep = max(1, int(keep or KEEP_DEFAULT))
    try:
        doomed = db.all("SELECT id FROM cred_weekly_runs ORDER BY week_start DESC LIMIT -1 OFFSET ?", (keep,))
    except Exception:                             # noqa: BLE001 - 清理是维护动作，失败不影响本次结论
        return 0
    for row in doomed:
        try:
            db.execute("DELETE FROM cred_weekly_runs WHERE id = ?", (int(row["id"]),))
        except Exception:                         # noqa: BLE001
            continue
    return len(doomed)


def _archive_failed(now=None) -> int:
    """生成成功 → 把还挂着的「周报生成失败」未读告警归档（结论转好，别让角标一直挂着）。"""
    count = 0
    try:
        rows = db.all("SELECT id, event_date FROM cred_alerts WHERE read_at IS NULL AND kind = ?",
                      (ALERT_FAILED,))
    except Exception:                             # noqa: BLE001 - 归档失败不影响本次结论
        return 0
    for row in rows:
        try:
            count += cred_alert_center.archive(ALERT_FAILED, event_date=str(row["event_date"] or ""), now=now)
        except Exception:                         # noqa: BLE001
            continue
    return count


def _alert(row: dict, week: dict, now=None) -> dict:
    """失败 → 未读告警（复用 cred_alert_center，去重键含日期）；成功 → 归档那类告警。"""
    try:
        if str(row["state"]) == "failed":
            return cred_alert_center.record(
                ALERT_FAILED, alias="凭据健康周报", platform="凭据健康周报",
                reason=f"{_md(week['start'])} ~ {_md(week['end'])}：{row['message']}",
                action="health", action_label="去健康页看周报", now=now)
        return {"archived": _archive_failed(now=now)}
    except Exception as e:                       # noqa: BLE001 - 告警写不进去不能把结论吞掉
        runlog.warn("scheduler", f"周报存档告警写入失败：{type(e).__name__}: {e}")
        return {"error": runlog.redact(f"{type(e).__name__}: {e}")}


def run(trigger: str = "scheduled", now=None, keep: int | None = None) -> dict:
    """跑一次存档。**不抛异常**：取数失败也要留一条「失败」结论 + 一条未读告警。

    返回 {ok, state, conclusion, week_start, week_end, run_id, message, headline, elapsed_ms, alert}。
    """
    started = config.now()
    clock = time.monotonic()
    week = target_week(now)
    base_row = {"trigger": str(trigger), "week_start": week["start"].isoformat(),
                "week_end": week["end"].isoformat(), "generated_at": started,
                "no_events": 0, "headline": "", "headline_en": "",
                "markdown": "", "markdown_en": "", "report_json": "{}"}
    try:
        report = credential_weekly.collect(now=week["moment"])
        # 存档的是一整个自然周：把 week.open 归成 False，标题就写「12-28 至 01-03」，
        # 而不是「周一至今天」（"今天"对存档没有意义——那一周已经过完了）。只改这一个标签，数字不动。
        if isinstance(report.get("week"), dict):
            report["week"] = {**report["week"], "open": False}
        markdown = credential_weekly.render(report, "zh")
        markdown_en = credential_weekly.render(report, "en")
        no_events = bool(credential_weekly_view.blocks(report).get("no_events"))
        state = "empty" if no_events else "ok"
        row = {**base_row,
               "state": state, "conclusion": "empty" if no_events else "ok",
               "no_events": 1 if no_events else 0,
               "headline": credential_weekly.headline(report, "zh"),
               "headline_en": credential_weekly.headline(report, "en"),
               "markdown": markdown, "markdown_en": markdown_en,
               "message": runlog.redact(_message(state, week))[:MESSAGE_LIMIT],
               "report_json": json.dumps(report, ensure_ascii=False),
               "elapsed_ms": int((time.monotonic() - clock) * 1000)}
    except Exception as e:                       # 取数 / 排版任何一步炸掉：记失败态 + 未读告警
        reason = runlog.redact(f"{type(e).__name__}: {e}")
        runlog.warn("scheduler", f"周报生成失败（{trigger}）：{reason}")
        row = {**base_row, "state": "failed", "conclusion": "error",
               "message": f"{_message('failed', week)}：{reason}"[:MESSAGE_LIMIT],
               "elapsed_ms": int((time.monotonic() - clock) * 1000)}
    run_id = _persist(row)
    if run_id is not None:
        _prune(keep or KEEP_DEFAULT)
    alert = _alert(row, week, now=started)
    level = runlog.warn if row["state"] == "failed" else runlog.info
    level("scheduler", f"凭据健康周报存档（{trigger}）：{row['week_start']} ~ {row['week_end']} → "
                       f"{STATE_LABELS.get(row['state'], row['state'])}；{row['message']}")
    return {"ok": row["state"] != "failed", "state": row["state"], "conclusion": row["conclusion"],
            "week_start": row["week_start"], "week_end": row["week_end"], "run_id": run_id,
            "no_events": bool(row["no_events"]), "headline": row["headline"],
            "message": row["message"], "elapsed_ms": row["elapsed_ms"], "alert": alert,
            "trigger": str(trigger)}


def scheduled_run() -> dict:
    """调度器每周作业的入口（异常不外抛，避免打断调度线程）。"""
    try:
        return run("scheduled")
    except Exception as e:                       # 兜底：run 自己已处理绝大部分失败
        runlog.exception("scheduler", f"定时周报存档整体失败：{type(e).__name__}: {e}")
        return {"ok": False, "state": "failed", "error": f"{type(e).__name__}: {e}", "trigger": "scheduled"}


def _entry(row) -> dict:
    """库里的一行 → 面板 / 接口用的形状（report_json 解析不出来就当空报告，不抛）。"""
    try:
        report = json.loads(row["report_json"] or "{}")
    except (TypeError, ValueError):
        report = {}
    state = str(row["state"] or "")
    return {"id": int(row["id"]), "trigger": str(row["trigger"] or ""),
            "week_start": str(row["week_start"] or ""), "week_end": str(row["week_end"] or ""),
            "generated_at": row["generated_at"], "elapsed_ms": int(row["elapsed_ms"] or 0),
            "state": state, "state_label": STATE_LABELS.get(state, "未知"),
            "conclusion": str(row["conclusion"] or ""), "ok": state != "failed",
            "no_events": bool(int(row["no_events"] or 0)),
            "headline": str(row["headline"] or ""), "headline_en": str(row["headline_en"] or ""),
            "markdown": str(row["markdown"] or ""), "markdown_en": str(row["markdown_en"] or ""),
            "message": str(row["message"] or ""),
            "report": report}


def archived(week_start: str) -> dict | None:
    """取某一周（week_start = 该周周一）的存档行；没存档过返回 None（**不重算**）。"""
    key = str(week_start or "").strip()
    if not key:
        return None
    try:
        row = db.one("SELECT * FROM cred_weekly_runs WHERE week_start = ? ORDER BY id DESC LIMIT 1", (key,))
    except Exception:                             # noqa: BLE001 - 表还没建（极老库）就当没有存档
        return None
    return _entry(row) if row is not None else None


def history(limit: int = KEEP_DEFAULT) -> dict:
    """最近 N 周存档（面板下拉的数据源）：只回摘要，不把整份报告一起搬给前端。"""
    try:
        limit = max(1, min(int(limit or KEEP_DEFAULT), 60))
    except (TypeError, ValueError):
        limit = KEEP_DEFAULT
    try:
        rows = db.all("SELECT * FROM cred_weekly_runs ORDER BY week_start DESC LIMIT ?", (limit,))
    except Exception:                             # noqa: BLE001
        rows = []
    items = [{"week_start": str(row["week_start"] or ""), "week_end": str(row["week_end"] or ""),
              "state": str(row["state"] or ""),
              "state_label": STATE_LABELS.get(str(row["state"] or ""), "未知"),
              "no_events": bool(int(row["no_events"] or 0)),
              "headline": str(row["headline"] or ""),
              "generated_at": row["generated_at"]} for row in rows]
    ok, why = enabled()
    when = st.cred_weekly_time()
    return {"ok": True, "items": items, "total": len(items), "keep": KEEP_DEFAULT,
            "state_labels": STATE_LABELS, "enabled": ok, "enabled_reason": why,
            "weekday": WEEKDAY_LABEL,
            "time": (f"{when[0]:02d}:{when[1]:02d}" if when else ""),
            "marker": "每周一生成上一个完整自然周的周报并存档；无事件的周也存一条「本周无相关事件」"}
