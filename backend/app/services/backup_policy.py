"""P15 自动备份：保留策略 + 可观测作业。

这里放三件事，口径都只有一处：

1. 计划：默认**每天一次**（settings.AUTO_BACKUP_TIME_DEFAULT = 03:30），时间点、开关（时间留空 = 关）、
   目录（AUTO_BACKUP_DIR，留空 = 数据目录/backups）都是设置项。作业由既有调度器 task_service 挂，
   不引入新队列 / 新依赖。
2. 保留：三条上限同时生效，先删最旧——
     · 份数 AUTO_BACKUP_KEEP（默认 14）、
     · 天数 AUTO_BACKUP_DAYS（默认 14，按文件名里的 UTC 时间戳算）、
     · 总体积 AUTO_BACKUP_MAX_MB（默认 2048 = 2 GiB，0 = 不限）。
   最新一份永远留着（删到只剩它为止）。
3. 安全：删任何一个文件之前先 backup_service.verify_auto_backup 校验「名字 + v2 信封 + manifest 全段
   sha256」；对不上的**不删**并告警。历史 .db.bak-* 与手工放进目录的文件连名单都进不去。

可观测：备份成功 / 失败、manifest 校验失败、清理失败、达到体积上限仍未清干净，全部写审计（auth.audit）
并走既有通知通道（notifier.emit_verified）；通道不可用时结果里 delivered=False，problem 明说「通道不可用、
未送达」，不假装发过。
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path

from .. import db
from . import backup_service, runlog
from . import settings as st

# 文件名 → 时间戳（与 backup_service._backup_stamp 对应：UTC 时间，定宽所以字典序就是时间序）
_STAMP_FORMAT = "%Y%m%d%H%M%S"


def _int(value, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = int(default)
    return max(low, min(number, high))


def policy() -> dict:
    """当前的保留策略（设置里没有 / 写坏了都回落到模块默认值）。

    份数 / 天数 / 总体积是三条**独立**上限，同时生效：任一条超了就删最旧的（最新一份永远留着）。
    也就是说实际保留的是「三者里最严的那个」——天数是 14、份数调到 30 时只能留 14 份左右，
    要让份数单独说了算就把天数设成 0（= 不限天数，设置项允许 0）。
    """
    # 份数统一走 settings.backup_keep()（默认 14、面板设 3–90；旧键 auto_backup_keep 仍认），
    # 这里不再自己 int() 一把：保留份数只有一个口径。
    keep = st.backup_keep()
    days = _int(st.get("auto_backup_days"), st.AUTO_BACKUP_DAYS_DEFAULT, 0, 3650)
    max_mb = _int(st.get("auto_backup_max_mb"), st.AUTO_BACKUP_MAX_MB_DEFAULT, 0, 102400)
    return {"keep": keep, "days": days, "max_mb": max_mb, "max_bytes": max_mb * 1024 * 1024,
            "folder": backup_service.backups_dir(), "time": st.auto_backup_time()}


def _parse_now(now=None) -> datetime:
    if isinstance(now, datetime):
        return now.replace(tzinfo=None)
    text = str(now or db.now()).strip().replace("T", " ")
    for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, pattern)
        except ValueError:
            continue
    return datetime.now()


def _stamp_of(name: str) -> datetime | None:
    import re
    m = re.match(r"^auto-(\d{8})-(\d{6})", name)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1) + m.group(2), _STAMP_FORMAT)
    except ValueError:
        return None


def _own_files(folder: Path) -> list[dict]:
    """目录里属于本工具的普通自动备份（安全快照、手工放的文件、历史 .db.bak-* 一律不算）。"""
    out = []
    if not folder.is_dir():
        return out
    for path in folder.iterdir():
        try:
            if not path.is_file():
                continue
        except OSError:
            continue
        # 进不进候选只看这一条**显式白名单**：本工具生成的普通自动备份（auto-YYYYMMDD-HHMMSS.json）。
        # 手工放进目录的文件、auto-safety-* 安全快照、历史 .db.bak-* 在这里就被挡掉，后面几步没有
        # 「换个名字就能混进来」的路径——这是清理安全的第一道（也是唯一的）门。
        if not backup_service.is_deletable_by_keep(path.name):
            continue
        try:
            stat = path.stat()
            size = stat.st_size
        except OSError:
            size = 0
            stat = None
        # 时间优先取文件名里的时间戳（自动备份自己写的，与内容一致）；名字认不出就退回 mtime，
        # 不因为「名字不规整」把一份已经过了白名单的文件当不存在（它会照样被算进份数里）。
        at = _stamp_of(path.name) or datetime.fromtimestamp(stat.st_mtime if stat else 0)
        out.append({"name": path.name, "size": size, "at": at})
    out.sort(key=lambda item: item["name"])
    return out


def _limits(limits: dict | None = None) -> tuple[int, int | None, int]:
    current = policy()
    keep, days, max_bytes = current["keep"], current["days"], current["max_bytes"]
    if limits:
        if limits.get("keep") is not None:
            keep = max(1, int(limits["keep"]))
        if "days" in limits:
            days = None if limits["days"] is None else int(limits["days"])
        if limits.get("max_bytes") is not None:
            max_bytes = int(limits["max_bytes"])
    return keep, days, max_bytes


# 演练 / 恢复引用的保护窗口（小时）：台账里最近 N 小时内点过名的备份，本轮不删。
# 为什么是台账而不是内存标记：演练是只读的一次性动作（跑完就结束），进程里没有「正在跑」的句柄；
# 而台账（backup_drill_runs）每次都落库，重启后也读得到，正好当「最近引用」的凭据。
DRILL_REFERENCE_HOURS = 24


def protected_references(now=None) -> dict[str, str]:
    """本轮清理要绕开的备份：{文件名: 理由}。来源只有一个——演练台账最近 DRILL_REFERENCE_HOURS 小时的引用。

    为什么不读「有没有进程正拿着它」：演练 / 恢复都是秒级动作，进程内没有可查的句柄；台账是唯一落库、
    重启后也能读到的引用记录。只读，不改台账，也不因为台账读失败就阻断清理（读不到 = 没有保护名单，
    但下面每一份删前仍然要过 verify_auto_backup）。
    """
    try:
        since = (_parse_now(now) - timedelta(hours=DRILL_REFERENCE_HOURS)).strftime("%Y-%m-%dT%H:%M:%S")
        rows = db.all("SELECT file_name, started_at, trigger FROM backup_drill_runs "
                      "WHERE started_at >= ? ORDER BY started_at DESC, id DESC", (since,))
    except Exception as e:                        # noqa: BLE001 - 保护名单读不到不能连累备份与清理
        runlog.warn("backup", f"读演练台账失败，本次没有引用保护：{type(e).__name__}: {e}")
        return {}
    out: dict[str, str] = {}
    for row in rows:
        name = str(row["file_name"] or "").strip()
        if not name or name in out:
            continue
        out[name] = f"最近被演练引用（{db.iso(row['started_at'])}，{row['trigger'] or 'unknown'}）"
    return out


def prune(now=None, limits: dict | None = None) -> dict:
    """按份数 / 天数 / 总体积清理本工具的自动备份：从最旧开始，删前逐个校验，最新一份永远留着。

    limits 可覆盖策略（{"keep": int, "days": int | None, "max_bytes": int}），只给测试与旧接口用。
    返回 {removed, skipped, alerts, bytes_before, bytes_after, count_before, count_after, ...}；
    调用方（run）负责把 alerts / skipped 写成通知与审计。
    """
    folder = Path(policy()["folder"])
    keep, days, max_bytes = _limits(limits)
    days_cap = days if days else None            # 0 / None = 不限天数（份数单独说了算）
    entries = _own_files(folder)
    total = sum(item["size"] for item in entries)
    result = {"folder": str(folder), "keep": keep, "days": days, "max_bytes": max_bytes,
              "removed": [], "skipped": [], "alerts": [], "protected": [],
              "bytes_before": total, "bytes_after": total,
              "count_before": len(entries), "count_after": len(entries)}
    if not entries:
        return result
    now_dt = _parse_now(now)
    # 正在被演练 / 恢复引用的那份不删：从演练台账（backup_drill_runs）读最近引用，命中的整份绕过。
    # 它仍然算在「目录里还有几份」里，所以份数上限照旧收到位（删的是次旧的那份），不是直接放弃清理。
    protected = protected_references(now_dt)
    spared = [{"filename": item["name"], "reason": protected[item["name"]]}
              for item in entries if item["name"] in protected]
    newest = entries[-1]["name"]
    remaining = [item for item in entries if item["name"] not in protected]   # 最旧 → 最新
    live = len(entries)                           # 目录里本工具自动备份的实际份数（含被保护的）
    doomed = []
    while remaining:
        oldest = remaining[0]
        if oldest["name"] == newest:              # 最新一份永远留着，超体积的情况在下面报出来
            break
        over_count = live > keep
        over_age = days_cap is not None and (now_dt - oldest["at"]).days > days_cap
        over_size = max_bytes > 0 and total > max_bytes
        if not (over_count or over_age or over_size):
            break
        doomed.append(oldest)
        remaining.pop(0)
        live -= 1
        total -= oldest["size"]
    result["protected"] = spared
    for item in doomed:
        ok, why = backup_service.verify_auto_backup(item["name"])
        if not ok:
            result["skipped"].append({"filename": item["name"], "reason": why})
            result["alerts"].append(f"校验不通过，未删除 {item['name']}：{why}")
            continue
        try:
            (folder / item["name"]).unlink()
        except OSError as e:
            result["skipped"].append({"filename": item["name"], "reason": f"删除失败：{e}"})
            result["alerts"].append(f"清理失败，{item['name']} 删不掉：{e}")
            continue
        result["removed"].append(item["name"])
    after = _own_files(folder)
    result["count_after"] = len(after)
    result["bytes_after"] = sum(item["size"] for item in after)
    if max_bytes > 0 and result["bytes_after"] > max_bytes:
        result["alerts"].append(f"达到体积上限仍未清理：剩 {_mb(result['bytes_after'])} MB > 上限 "
                                 f"{_mb(max_bytes)} MB（可删的已删完或校验不通过，最新一份不删）")
    return result


def _mb(size: int) -> str:
    return f"{size / 1024 / 1024:.1f}"


def _deliver(level: str, title: str, lines: list[str], dedup_key: str | None) -> dict:
    """走既有通知通道并核实送达；没发出去就把原因写清楚（不假装发过）。"""
    from . import notifier
    try:
        result = notifier.emit_verified("backup", notifier.message(title, lines, level), dedup_key=dedup_key)
    except Exception as e:                       # 通知层自己出错也不能让备份结果丢
        runlog.warn("backup", f"备份通知发送出错：{type(e).__name__}: {e}")
        return {"delivered": False, "notify": "error",
                "problem": f"通道不可用、未送达：通知发送出错（{type(e).__name__}: {e}）"}
    if result.get("delivered"):
        return {"delivered": True, "notify": str(result.get("status") or "sent"), "problem": ""}
    problem = "通道不可用、未送达：" + (str(result.get("problem") or "没有可用的通知渠道"))
    return {"delivered": False, "notify": str(result.get("status") or "unknown"), "problem": problem}


def _audit(action: str, result: dict) -> bool:
    """写一条审计（动作 + 结论字段）。审计写不进去只告警，不影响已经落盘的备份。"""
    from . import auth
    detail = {"trigger": result.get("trigger"), "ok": bool(result.get("ok")),
              "filename": result.get("filename") or "", "size": int(result.get("size") or 0),
              "removed": len(result.get("removed") or []), "skipped": len(result.get("skipped") or []),
              "protected": len(result.get("protected") or []),
              "delivered": bool(result.get("delivered")),
              "problem": str(result.get("problem") or "")[:60],
              "error": str(result.get("error") or "")[:60],
              "folder": str(result.get("folder") or "")}
    try:
        auth.audit(action, json.dumps(detail, ensure_ascii=False))
    except Exception as e:
        runlog.warn("backup", f"审计写入失败（{action}）：{type(e).__name__}: {e}")
        return False
    return True


def run(trigger: str = "scheduled", now=None) -> dict:
    """做一次自动备份 + 按策略清理，并把结果通知出去、写进审计。调度器与面板「立即备份」都走这里。"""
    current = policy()
    folder = Path(current["folder"])
    result = {"trigger": trigger, "ok": False, "filename": "", "path": "", "size": 0, "accounts": 0,
              "history_total": 0, "removed": [], "skipped": [], "alerts": [], "protected": [], "error": "",
              "delivered": False, "problem": "", "notify": "unknown", "audit": False,
              "folder": str(folder), "keep": current["keep"], "days": current["days"],
              "max_mb": current["max_mb"], "bytes_after": 0, "count_after": 0}
    try:
        folder.mkdir(parents=True, exist_ok=True)
        info = backup_service.write_auto_backup(now)
    except Exception as e:
        reason = runlog.redact(f"{type(e).__name__}: {e}")
        result["error"] = reason
        result["alerts"].append(f"自动备份失败：{reason}")
        result.update(_deliver("critical", "自动备份失败",
                               [f"目录：{folder}", f"原因：{reason}",
                                "这次没有生成新备份（也不会留下半成品文件），上一份可用的自动备份还在；"
                                "请检查磁盘空间、目录权限或备份目录设置"], ""))
        result["audit"] = _audit("backup.auto.failed", result)
        runlog.warn("backup", f"自动备份失败：{reason}")
        return result
    summary = info["envelope"].get("summary") or {}
    result.update(ok=True, filename=info["filename"], path=info["path"], size=int(info["size"]),
                  accounts=int(summary.get("accounts") or 0),
                  history_total=int(summary.get("history_total") or 0))
    pruned = prune(now)
    result.update(removed=pruned["removed"], skipped=pruned["skipped"],
                  protected=pruned.get("protected") or [],
                  bytes_after=pruned["bytes_after"], count_after=pruned["count_after"])
    result["alerts"].extend(pruned["alerts"])
    day = _parse_now(now).strftime("%Y%m%d")
    lines = [f"{result['filename']}（{_mb(result['size'])} MB）：账号 {result['accounts']} 个、"
             f"历史记录 {result['history_total']} 条",
             (f"清理旧备份 {len(result['removed'])} 份" if result["removed"] else "没有到期的旧备份"),
             f"当前 {result['count_after']} 份、{_mb(result['bytes_after'])} MB；"
             + f"保留 {result['keep']} 份 / " + (f"{result['days']} 天" if result["days"] else "不限天数")
             + " / " + (f"≤ {result['max_mb']} MB" if result["max_mb"] else "不限体积"),
             f"目录：{folder}"]
    if result["alerts"]:
        lines.extend(result["alerts"][:3])
        result.update(_deliver("warn", "自动备份完成，但清理有需要处理的问题", lines,
                               f"backup:cleanup:{day}"))
        runlog.warn("backup", f"自动备份完成但清理有问题：{'；'.join(result['alerts'][:2])}")
    else:
        result.update(_deliver("info", "自动备份完成", lines, f"backup:ok:{day}"))
    if not result["delivered"]:
        # 通知没发出去本身就是一条要人处理的问题：写进 alerts，面板「立即备份」的提示里也会带出来
        result["alerts"].append(f"备份结果通知{result['problem']}")
    # 一次运行只写一条审计：动作按最终结论定（有清理问题 / 未送达都算 warn）
    result["audit"] = _audit("backup.auto.warn" if (result["alerts"] or result["skipped"]) else "backup.auto.ok",
                             result)
    return result


# ---------------------------------------------------------------- 启用条件与启动补跑
# 启用条件只有一条：设置里的自动备份时间（默认 03:30，留空 = 关闭），与账号角色无关。
# multi 模式限制的是「谁能调用宿主级备份接口」（web.require_admin），不是这份作业能不能排。
CATCH_UP_MIN_GAP_HOURS = 24     # 距上一份自动备份满这么多小时就认为今天那份错过了


def enabled() -> tuple[bool, str]:
    """这台设备的定时自动备份开没开、没开的原因（只看配置，不看角色）。"""
    raw = str(st.get("auto_backup_time") or "").strip()
    if not raw:
        return False, "自动备份时间留空（关闭）"
    if st.auto_backup_time() is None:
        return False, f"自动备份时间「{raw}」不是合法的 HH:MM，作业没有排期"
    return True, ""


def last_backup_at() -> datetime | None:
    """目录里最新一份本工具自动备份的时间（按文件名的时间戳）；一份都没有返回 None。"""
    entries = _own_files(Path(policy()["folder"]))
    return entries[-1]["at"] if entries else None


def due(now=None) -> tuple[bool, str]:
    """现在该不该补一份：没开 → 不补；一份都没有、或距上一份满 CATCH_UP_MIN_GAP_HOURS → 补。"""
    ok, reason = enabled()
    if not ok:
        return False, reason
    last = last_backup_at()
    if last is None:
        return True, "还没有任何自动备份"
    gap_hours = (_parse_now(now) - last).total_seconds() / 3600
    if gap_hours >= CATCH_UP_MIN_GAP_HOURS:
        return True, f"上一份自动备份是 {last:%Y-%m-%d %H:%M:%S}，已 {gap_hours:.1f} 小时没有新的"
    return False, f"上一份自动备份是 {last:%Y-%m-%d %H:%M:%S}（{gap_hours:.1f} 小时前），不用补"


def catch_up(now=None) -> dict:
    """启动补跑：桌面端 03:30 往往没在跑，CronTrigger 不会补，这里开机后补一次。

    一天最多补一份（门槛 CATCH_UP_MIN_GAP_HOURS），重复启动不会反复备份。
    返回 {ran, reason, ...run() 的结果}；ran=False 时 reason 说明为什么没补。
    """
    ok, reason = due(now)
    if not ok:
        return {"ran": False, "reason": reason}
    out = run("catch_up", now)
    out.update(ran=True, reason=reason)
    return out


def scheduled_run() -> dict:
    """调度器每日作业的入口（异常不外抛，避免打断调度线程）。"""
    started = time.monotonic()
    try:
        out = run("scheduled")
    except Exception as e:                       # 兜底：run 自己已经处理了绝大部分失败
        runlog.exception("backup", f"定时自动备份整体失败：{type(e).__name__}: {e}")
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "trigger": "scheduled"}
    out["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    return out
