"""每日备份还原演练作业：挑最新一份自动备份 → 只读演练 → 结论落库 → 异常进未读告警。

为什么单独一个模块：演练主体（app.services.backup_drill）是「随时能跑一次」的动作，CLI 与
/api/backup/drill 都直接调它，口径不能动；这里只做定时化那一层——**挑哪份、几点跑、结论存哪、
什么时候告警**。

三条口径：

1. **演练的是「最新一份自动备份」**：按文件名里的时间戳取最新（auto-YYYYMMDD-HHMMSS.json，
   安全快照 auto-safety-* 与手工放进目录的文件不算）。默认 03:45，晚于自动备份 03:30，
   所以演练的就是当天刚生成的那份。
2. **结论落库到 backup_drill_runs**：结论（ok / inconsistent / error）、给界面看的状态
   （ok / degraded / inconsistent / failed）、耗时、逐表对账摘要都在里面，只保留最近 N 次
   （KEEP_DEFAULT）。不复用 task_runs：那是用户任务的执行记录，演练没有任务行，塞进去等于凭空造
   一个假任务；也不复用进程内的作业账本：那个重启就丢，而「上次演练一不一致」正是重启后最想看的。
3. **降级不是失败**：备份没有 manifest（直接拷贝的 sqlite 库）时只能做 integrity_check +
   逐表行数对账，无法校验 sha256——这是「降级但通过」（state=degraded，ok=True），不产生告警；
   只有「不一致」（inconsistent）与「演练本身失败」（failed）才进未读告警，并且复用
   cred_alert_center 的台账与去重口径（键含日期），不另建一套。
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path

from .. import config, db
from . import backup_service, cred_alert_center, runlog
from .backup_drill import run_drill
from . import settings as st

#: 结论台账保留最近多少次（一轮演练几百毫秒、一行几十字节，30 次足够看出「最近一直在降级」）
KEEP_DEFAULT = 30
#: 告警类型：与 cred_alert_center.SYSTEM_KINDS 同一套常量值
ALERT_INCONSISTENT = "backup_drill_inconsistent"
ALERT_FAILED = "backup_drill_failed"
#: 面板三态（+ 降级）的人话
STATE_LABELS = {"ok": "一致", "degraded": "降级通过", "inconsistent": "不一致", "failed": "演练失败"}
CONCLUSION_LABELS = {"ok": "一致", "inconsistent": "不一致", "error": "演练失败"}
#: 差异清单最多存这么多条（再多也只是「很多处」，界面按摘要显示）
MAX_DIFFERENCES = 50


def enabled() -> tuple[bool, str]:
    """这个作业开没开、没开的原因（只看设置，与角色无关）。"""
    raw = str(st.get("backup_drill_time") or "").strip()
    if not raw:
        return False, "备份演练时间留空（单独关闭）"
    if st.backup_drill_time() is None:
        return False, f"备份演练时间「{raw}」不是合法的 HH:MM，作业没有排期"
    return True, ""


def latest_backup() -> Path | None:
    """backups/ 里最新一份**本工具的普通自动备份**（安全快照与手工文件不算）；一份都没有返回 None。"""
    folder = Path(backup_service.backups_dir())
    if not folder.is_dir():
        return None
    best: Path | None = None
    try:
        entries = list(folder.iterdir())
    except OSError as e:
        runlog.warn("backup", f"备份目录读不出来，无法挑最新备份演练：{type(e).__name__}: {e}")
        return None
    for path in entries:
        try:
            if not path.is_file():
                continue
        except OSError:
            continue
        name = path.name
        if backup_service.is_safety_name(name) or not backup_service.is_own_backup_name(name):
            continue
        # 文件名里的时间戳定宽，所以字典序就是时间序
        if best is None or name > best.name:
            best = path
    return best


def _classify(report: dict) -> dict:
    """把演练报告归成给界面看的状态：ok / degraded / inconsistent / failed。

    degraded 是「降级但通过」——没有 manifest 时只能比行数与完整性，比 sha256 弱，
    但**结论仍然是通过**，不能算失败（这也是反向验证要钉住的那条分界）。
    """
    conclusion = str(report.get("conclusion") or "")
    file = report.get("file") or {}
    manifest = report.get("manifest") or {}
    degraded = file.get("kind") == "sqlite" or manifest.get("present") is False
    reason = ""
    if degraded:
        reason = ("这份备份没有 manifest（直接拷贝的 sqlite 库），只能做 integrity_check + 逐表行数对账，"
                  "无法校验 sha256")
    if conclusion == "ok":
        state = "degraded" if degraded else "ok"
    elif conclusion == "inconsistent":
        state = "inconsistent"
    else:
        state = "failed"
    return {"state": state, "conclusion": conclusion or "error", "ok": conclusion == "ok",
            "degraded": bool(degraded), "degrade_reason": reason}


def _table_rows(report: dict) -> list[dict]:
    """逐表对账摘要：一行一张表，带「备份侧 / 演练库侧」的行数与结论。

    两种备份形态口径不同：
    - 信封备份：备份侧取差异项里的清单行数，没有差异就是两侧相同（「与清单一致」）；
    - 纯 sqlite 备份：备份侧是源库 SELECT count(*) 的结果（source_counts）。
    """
    reconcile = report.get("reconcile") or {}
    counts = reconcile.get("counts") or {}
    diffs = {}
    for item in report.get("differences") or []:
        table = item.get("table")
        if table and table not in diffs:
            diffs[table] = item
    source = reconcile.get("source_counts")
    rows = []
    for table in sorted(set(counts) | set(source or {})):
        hit = diffs.get(table)
        if source is not None:
            want = source.get(table)
            got = counts.get(table)
        else:
            want = (hit or {}).get("expected", counts.get(table))
            got = (hit or {}).get("actual", counts.get(table))
        rows.append({"table": str(table), "expected": want, "actual": got,
                     "ok": hit is None,
                     "note": (str(hit.get("detail") or "") if hit
                              else ("与清单一致" if source is None else "行数相符"))})
    return rows


def _detail(report: dict, classified: dict) -> dict:
    """落库的详情（界面展开时看这个）：逐表对账 + 差异清单 + 完整性 + 关键聚合。"""
    reconcile = report.get("reconcile") or {}
    differences = [{"stage": d.get("stage") or "", "kind": d.get("kind") or "",
                    "table": d.get("table") or d.get("section") or "",
                    "detail": str(d.get("detail") or "")}
                   for d in (report.get("differences") or [])[:MAX_DIFFERENCES]]
    return {
        "tables": _table_rows(report),
        "differences": differences,
        "differences_truncated": len(report.get("differences") or []) > MAX_DIFFERENCES,
        "integrity": reconcile.get("integrity") or {},
        "aggregates": reconcile.get("aggregates") or {},
        "manifest": {"ok": (report.get("manifest") or {}).get("ok"),
                     "present": (report.get("manifest") or {}).get("present"),
                     "sections": (report.get("manifest") or {}).get("sections"),
                     "problems": len((report.get("manifest") or {}).get("problems") or [])},
        "degraded": classified["degraded"], "degrade_reason": classified["degrade_reason"],
        "elapsed_ms": int(report.get("elapsed_ms") or 0),
    }


def _restore_name(message: str, file_name: str) -> str:
    """老台账正文里的文件名补回来（2026-12-29 之前落的行，正文被旧脱敏规则抹成了 ***.json）。

    只在**读出来给界面看**的这一份上补：名字取同一行的 file_name（那一列从来没脱敏过），库里的原始
    文本一个字都不改；扩展名对不上就原样返回，绝不拿别的串往上顶。
    """
    text = str(message or "")
    name = str(file_name or "").strip()
    if not text or not name or "***" not in text or name in text:
        return text
    suffix = "." + name.rsplit(".", 1)[1] if "." in name else ""
    return text.replace("***" + suffix, name, 1) if suffix else text


def _entry(row) -> dict:
    """库里的一行 → 接口 / 面板用的形状（detail_json 解析不出来就当空详情，不抛）。"""
    try:
        detail = json.loads(row["detail_json"] or "{}")
    except (TypeError, ValueError):
        detail = {}
    state = str(row["state"] or "")
    return {
        "id": int(row["id"]), "trigger": str(row["trigger"] or ""),
        "run_date": str(row["run_date"] or ""),
        "started_at": row["started_at"], "finished_at": row["finished_at"],
        "elapsed_ms": int(row["elapsed_ms"] or 0),
        "file_name": str(row["file_name"] or ""), "file_size": int(row["file_size"] or 0),
        "file_kind": str(row["file_kind"] or ""), "encryption": str(row["encryption"] or ""),
        "conclusion": str(row["conclusion"] or ""),
        "conclusion_label": CONCLUSION_LABELS.get(str(row["conclusion"] or ""), "未知"),
        "state": state, "state_label": STATE_LABELS.get(state, "未知"),
        "ok": state in ("ok", "degraded"),
        "degraded": bool(int(row["degraded"] or 0)),
        "degrade_reason": str(row["degrade_reason"] or ""),
        "message": _restore_name(str(row["message"] or ""), str(row["file_name"] or "")),
        "tables_total": int(row["tables_total"] or 0), "tables_ok": int(row["tables_ok"] or 0),
        "differences": int(row["differences"] or 0),
        "detail": detail,
    }


def _prune(keep: int) -> int:
    """只保留最近 keep 次结论，多余的删掉（演练结论是运维台账，不是用户数据）。"""
    keep = max(1, int(keep or KEEP_DEFAULT))
    doomed = db.all("SELECT id FROM backup_drill_runs ORDER BY id DESC LIMIT -1 OFFSET ?", (keep,))
    for row in doomed:
        db.execute("DELETE FROM backup_drill_runs WHERE id = ?", (int(row["id"]),))
    return len(doomed)


def _alert(classified: dict, filename: str, message: str, now=None) -> dict:
    """不一致 / 失败 → 未读告警；一致 / 降级通过 → 把当天那条未读归档。复用 cred_alert_center。"""
    reason = f"{filename}：{message}" if filename else message
    try:
        if classified["state"] == "inconsistent":
            return cred_alert_center.record(ALERT_INCONSISTENT, alias=filename or "备份演练",
                                            platform="备份演练", reason=reason,
                                            action="backup-drill", action_label="看演练结论", now=now)
        if classified["state"] == "failed":
            return cred_alert_center.record(ALERT_FAILED, alias=filename or "备份演练",
                                            platform="备份演练", reason=reason,
                                            action="backup-drill", action_label="看演练结论", now=now)
        archived = {kind: cred_alert_center.archive(kind, now=now)
                    for kind in (ALERT_INCONSISTENT, ALERT_FAILED)}
        return {"archived": archived}
    except Exception as e:                       # 告警写不进去不能把演练结论吞掉
        runlog.warn("backup", f"演练告警写入失败：{type(e).__name__}: {e}")
        return {"error": runlog.redact(f"{type(e).__name__}: {e}")}


def run(trigger: str = "scheduled", now=None, path=None, keep: int | None = None) -> dict:
    """跑一次演练并把结论落库。**不抛异常**：演练失败也要留一条「失败」结论 + 一条未读告警。

    返回 {ok, state, conclusion, file, run_id, degraded, degrade_reason, message, ...}。
    """
    started = config.now()
    clock = time.monotonic()
    target = Path(path) if path else latest_backup()
    if target is None:
        reason = "backups/ 里还没有自动备份，这一轮没有可演练的备份"
        runlog.warn("backup", reason)
        return {"ok": False, "skipped": True, "state": "failed", "conclusion": "error",
                "file": "", "run_id": None, "degraded": False, "degrade_reason": "",
                "message": reason, "reason": reason, "trigger": trigger}
    try:
        report = run_drill(str(target), "", restrict_to_backups=False)
        classified = _classify(report)
    except Exception as e:                       # 文件不在 / 口令不对 / 子进程起不来：都算「演练失败」
        runlog.warn("backup", f"演练没跑起来（{trigger}）：{type(e).__name__}: {e}")
        classified = {"state": "failed", "conclusion": "error", "ok": False, "degraded": False,
                      "degrade_reason": ""}
        report = {"conclusion": "error", "file": {"name": target.name, "size": 0},
                  "message": runlog.redact(f"演练没跑起来：{type(e).__name__}: {e}"),
                  "differences": [], "reconcile": {}}
    message = str(report.get("message") or "")
    detail = _detail(report, classified)
    tables = detail["tables"]
    elapsed = int(report.get("elapsed_ms") or (time.monotonic() - clock) * 1000)
    file_info = report.get("file") or {}
    row = {
        "trigger": str(trigger), "run_date": started.date().isoformat(), "started_at": started,
        "finished_at": config.now(), "elapsed_ms": elapsed,
        "file_name": str(file_info.get("name") or target.name),
        "file_size": int(file_info.get("size") or 0),
        "file_kind": str(file_info.get("kind") or ""),
        "encryption": str(file_info.get("encryption") or ""),
        "conclusion": classified["conclusion"], "state": classified["state"],
        "degraded": 1 if classified["degraded"] else 0,
        "degrade_reason": classified["degrade_reason"], "message": message,
        "tables_total": len(tables), "tables_ok": sum(1 for item in tables if item["ok"]),
        "differences": len(report.get("differences") or []),
        "detail_json": json.dumps(detail, ensure_ascii=False),
    }
    run_id = None
    try:
        run_id = db.insert("backup_drill_runs", row)
        _prune(keep or KEEP_DEFAULT)
    except Exception as e:                       # 落库失败也要把结论返回给调用方
        runlog.warn("backup", f"演练结论落库失败：{type(e).__name__}: {e}")
    alert = _alert(classified, row["file_name"], message, now=started)
    level = runlog.info if classified["state"] in ("ok", "degraded") else runlog.warn
    level("backup", f"备份还原演练（{trigger}）：{row['file_name']} → "
                    f"{STATE_LABELS.get(classified['state'], classified['state'])}"
                    + ("；降级：没有 manifest，只能比行数、无法校验 sha256" if classified["degraded"] else "")
                    + f"；{row['tables_ok']}/{row['tables_total']} 张表相符"
                    + (f"；{row['differences']} 处差异" if row["differences"] else "")
                    + f"；{elapsed} ms")
    return {"ok": classified["ok"], "state": classified["state"],
            "conclusion": classified["conclusion"], "degraded": classified["degraded"],
            "degrade_reason": classified["degrade_reason"], "file": row["file_name"],
            "run_id": int(run_id) if run_id is not None else None, "message": message,
            "tables_total": row["tables_total"], "tables_ok": row["tables_ok"],
            "differences": row["differences"], "elapsed_ms": elapsed,
            "trigger": str(trigger), "alert": alert}


def _due_at(now_dt: datetime | None = None) -> tuple[bool, str]:
    """启动补跑判定：今天 03:45 已过、且今天/昨天没有定时或补跑结论时才补。

    为什么只看今天这一轮：桌面端连着两天没开机时，昨天的备份已被保留策略清掉，
    补昨天没有意义；而手动演练（trigger='manual'）不算定时作业跑过——2026-12-29
    台账里的三条 manual 不能掩盖 03:45 的漏跑。显式时间可注入。
    """
    ok, reason = enabled()
    if not ok:
        return False, reason
    when = st.backup_drill_time()
    if when is None:
        return False, reason
    now_dt = now_dt or config.now()
    if isinstance(now_dt, datetime):
        now_dt = now_dt.replace(tzinfo=None)
    else:
        try:
            now_dt = datetime.fromisoformat(str(now_dt).strip().replace("T", " "))
        except ValueError:
            return False, "当前时间解析不出来，不做演练补跑"
    scheduled = datetime(now_dt.year, now_dt.month, now_dt.day, when[0], when[1])
    if now_dt < scheduled:
        return False, f"还没到今天的演练时间 {when[0]:02d}:{when[1]:02d}"
    day = now_dt.date().isoformat()
    yesterday = (now_dt.date() - timedelta(days=1)).isoformat()
    try:
        rows = db.all("SELECT run_date FROM backup_drill_runs "
                      "WHERE trigger IN ('scheduled', 'catch_up') AND run_date IN (?, ?)",
                      (day, yesterday))
    except Exception as e:                       # 台账读不出来不静默漏跑，宁可补一次
        runlog.warn("backup", f"读演练台账失败，按未演练处理：{type(e).__name__}: {e}")
        return True, "演练台账读不出来，按今天漏跑补一次"
    if any(str(row["run_date"] or "") == day for row in rows):
        return False, "今天已经有过定时/补跑演练结论，不重复补"
    if any(str(row["run_date"] or "") == yesterday for row in rows):
        return False, "昨天刚跑过定时/补跑演练，不补昨天那一轮"
    return True, f"今天 {when[0]:02d}:{when[1]:02d} 的演练没有执行痕迹（定时作业错过），启动补跑"


def due(now=None) -> tuple[bool, str]:
    """可注入时间的启动补跑判定（与 backup_policy.due 同签名口径）。"""
    if now is None:
        return _due_at()
    if isinstance(now, datetime):
        return _due_at(now)
    try:
        return _due_at(datetime.fromisoformat(str(now).strip().replace("T", " ")))
    except ValueError:
        return False, "补跑时间解析不出来"


def catch_up(now=None) -> dict:
    """启动补跑：今天 03:45 的演练错过就补一次，一天最多一条 catch_up 结论。

    返回 {ran, reason, ...run() 的结果}；ran=False 时 reason 说明为什么没补。
    演练本身失败照样落 failed 台账 + 未读告警（run 的口径不变）。
    """
    should, reason = due(now)
    if not should:
        return {"ran": False, "reason": reason}
    out = run("catch_up")
    out.update(ran=True, reason=reason)
    return out


def scheduled_run() -> dict:
    """调度器每日作业的入口（异常不外抛，避免打断调度线程）。"""
    clock = time.monotonic()
    try:
        out = run("scheduled")
    except Exception as e:                       # 兜底：run 自己已处理绝大部分失败
        runlog.exception("backup", f"定时备份演练整体失败：{type(e).__name__}: {e}")
        return {"ok": False, "state": "failed", "error": f"{type(e).__name__}: {e}", "trigger": "scheduled"}
    out["elapsed_ms"] = int((time.monotonic() - clock) * 1000)
    return out


def history(limit: int = 10) -> dict:
    """最近 N 次结论（界面「上次结论 + 逐表对账」的数据源）。"""
    try:
        limit = max(1, min(int(limit or 10), 50))
    except (TypeError, ValueError):
        limit = 10
    rows = db.all("SELECT * FROM backup_drill_runs ORDER BY id DESC LIMIT ?", (limit,))
    items = [_entry(row) for row in rows]
    ok, why = enabled()
    when = st.backup_drill_time()
    return {"items": items, "latest": items[0] if items else None, "total": len(items),
            "keep": KEEP_DEFAULT, "state_labels": STATE_LABELS,
            "enabled": ok, "enabled_reason": why,
            "time": (f"{when[0]:02d}:{when[1]:02d}" if when else ""),
            "marker": "降级通过（没有 manifest 只能比行数）不算失败，不会进未读告警"}
