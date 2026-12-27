"""每日账目自检的「异常清单 + 单条幂等重算」。

背景：daily_audit 只给一行结论（今天平不平），出问题还得人自己翻库找原因。这里把同一个口径
（本地流水净额 vs 平台余额变化）拆成**可逐条查看的异常条目**，每条带账号 / 日期 / 问题类型 /
差额 / 平台原文摘要 / 建议动作，并能对单条执行一次**幂等重算**。

五类问题（kind 是稳定值，前端按它分组；title / advice 直接可展示）：

  · missing_ledger      缺流水：平台余额动了，本地一笔流水都没有
  · diff_over_threshold 差额超阈：本地与平台都动了，但净额对不上（超阈值）
  · duplicate_ledger    重复入账：同一幂等键（ref_id）或完全相同的三要素在一日内出现多次
  · unknown_balance     未知余额：当天或基准日读不到余额 → 判不了，标「未知」而不是 0
  · late_reward_pending 迟到奖励未回扫：平台迟到到账（零收益签到记录 + 平台余额却涨了），
                        或本地证据已足够补记但还没补

重算口径（recalc）：
  · 幂等：所有写入都带天然键（signin:{账号}:{日期}、快照 (账号, 日期) 唯一），第二次执行不新增行；
  · 不改 done：某日签到已成功并入账（记录 ok + 流水在）时，重算只做「复核」，不写、不改结论；
    只有当重算真的测出超阈差额时才重新打开，并在原因里写清差额数值；
  · 未知得像未知：余额取不到就返回 unknown，绝不写 0 冒充；
  · 可观测：每次重算都写一条 audit_logs（action=audit.recalc），detail 是 JSON（条目、结果、
    是否改变结论、耗时、原因），失败同样留审计与原因，可用 history() 逐条查。
"""
from __future__ import annotations

import json
import time as time_module
from datetime import date, timedelta

from .. import db
from . import checkin_service as cs
from . import credit_service

# 区间上限：一次最多看 31 天（够月度回看，又不至于把一天一天的快照扫爆）
MAX_RANGE_DAYS = 31

KINDS = {
    "missing_ledger": {
        "title": "缺流水",
        "advice": "先点重算：能凭当天签到记录/余额采样补记就补记；仍补不上再手工核对平台账单",
    },
    "diff_over_threshold": {
        "title": "差额超阈",
        "advice": "点重算复核差额；确认是失败任务未记流水就补记，是真的口径差异再改阈值",
    },
    "duplicate_ledger": {
        "title": "重复入账",
        "advice": "核对这些流水 id：重复行不会被自动删除，确认后由人决定回滚方式",
    },
    "unknown_balance": {
        "title": "未知余额",
        "advice": "点重算用签到记录里的已知余额补一天快照；仍取不到就保持「未知」，不要当 0",
    },
    "late_reward_pending": {
        "title": "迟到奖励未回扫",
        "advice": "点重算按当天余额采样回扫补记（幂等）；证据不足会 refuse 并说明缺哪条",
    },
}

# 判定优先级：同一天命中多类时只报最具体的一类，避免一条账目刷出四条
_PRIORITY = ("duplicate_ledger", "late_reward_pending", "missing_ledger",
             "diff_over_threshold", "unknown_balance")


def _day_text(value, fallback: str | None = None) -> str:
    """把 'YYYY-MM-DD' / date / datetime 统一成日期串；空值用 fallback。"""
    if value is None or value == "":
        return fallback if fallback is not None else credit_service._today()
    return str(value)[:10]


def _parse_item_id(item_id: str) -> tuple[str, int, str]:
    """item_id 形如 late_reward_pending@41@2026-12-26；解析失败抛 ValueError。"""
    parts = str(item_id or "").split("@")
    if len(parts) != 3:
        raise ValueError("item_id 格式应为 {kind}@{account_id}@{YYYY-MM-DD}")
    kind, raw_acc, day = parts
    if kind not in KINDS:
        raise ValueError(f"未知的问题类型：{kind}")
    try:
        account_id = int(raw_acc)
    except (TypeError, ValueError):
        raise ValueError("item_id 里的账号不是整数") from None
    return kind, account_id, _day_text(day)


def _account_meta(account_id: int) -> dict:
    row = db.one("SELECT id, alias, platform FROM accounts WHERE id = ?", (int(account_id),))
    if row is None:
        return {"account_id": int(account_id), "alias": f"#{account_id}", "platform": ""}
    return {"account_id": int(row["id"]), "alias": row["alias"] or f"#{account_id}",
            "platform": row["platform"] or ""}


# ---------------------------------------------------------------- 证据
def _day_ledgers(account_id: int, day: str) -> list:
    return db.all("SELECT id, ts, change, balance_after, reason, ref_id, note FROM point_ledgers "
                  "WHERE account_id = ? AND substr(ts, 1, 10) = ? ORDER BY id", (account_id, day))


def _duplicates(account_id: int, day: str) -> list[dict]:
    """重复入账检测：ref_id 撞车（确证）+ 三要素完全相同（疑似，没有天然键时只能提示）。

    只读、不删：重复行属于用户数据，回滚方式必须人来定（见 advice）。
    """
    rows = _day_ledgers(account_id, day)
    out: list[dict] = []
    by_ref: dict[str, list] = {}
    by_triple: dict[tuple, list] = {}
    for r in rows:
        ref = str(r["ref_id"] or "")
        if ref:
            by_ref.setdefault(ref, []).append(r)
        key = (str(r["reason"] or ""), int(r["change"] or 0), int(r["balance_after"] or 0))
        by_triple.setdefault(key, []).append(r)
    for ref, group in by_ref.items():
        if len(group) > 1:
            out.append({"confidence": "confirmed", "ref_id": ref,
                        "ledger_ids": [int(g["id"]) for g in group],
                        "change": int(group[0]["change"] or 0)})
    flagged = {frozenset(v["ledger_ids"]) for v in out}
    for (reason, change, balance_after), group in by_triple.items():
        if len(group) > 1 and change != 0 and frozenset(int(g["id"]) for g in group) not in flagged:
            out.append({"confidence": "suspect", "ref_id": "",
                        "ledger_ids": [int(g["id"]) for g in group],
                        "reason": reason, "change": change, "balance_after": balance_after})
    return out


def _record(account_id: int, day: str):
    return db.one("SELECT * FROM checkin_records WHERE account_id = ? AND checkin_date = ?", (account_id, day))


def _record_summary(rec) -> dict:
    if rec is None:
        return {}
    detail = db.loads(rec["detail_json"], {}) or {}
    return {"record_id": int(rec["id"]), "result": str(rec["result"] or ""),
            "gained_points": int(rec["gained_points"] or 0),
            "points_before": int(rec["points_before"] or 0), "points_after": int(rec["points_after"] or 0),
            "points_after_known": bool(detail.get("points_after_known")) if "points_after_known" in detail
            else None,
            "late_backfilled": bool(detail.get(cs.LATE_CREDIT_KEY)),
            "channel": str(rec["channel"] or ""), "finished_at": str(rec["finished_at"] or "")}


def _samples(account_id: int, day: str) -> list[int]:
    return [int(r["balance"]) for r in db.all(
        "SELECT balance FROM balance_samples WHERE account_id = ? AND substr(ts, 1, 10) = ? ORDER BY ts, id",
        (account_id, day))]


def _platform_text(day_row: dict, extra: dict | None = None) -> dict:
    """平台原文摘要：只放回放口径里能确证的数字，给人一眼能对上的证据。"""
    out = {"today_balance": day_row.get("today_balance"), "today_source": day_row.get("today_source"),
           "prev_day": day_row.get("prev_day"), "prev_balance": day_row.get("prev_balance"),
           "prev_source": day_row.get("prev_source"), "platform_delta": day_row.get("platform_delta"),
           "local_net": day_row.get("local_net"), "local_net_ex_adjust": day_row.get("local_net_ex_adjust"),
           "adjust_net": day_row.get("adjust_net")}
    if extra:
        out.update(extra)
    return out


# ---------------------------------------------------------------- 清单
def _classify(row: dict, rec: dict, dups: list[dict]) -> str | None:
    """一行 daily_audit 结果 → 问题类型（None = 这条账目没问题）。优先级见 _PRIORITY。"""
    hits: set[str] = set()
    if dups:
        hits.add("duplicate_ledger")
    if row.get("late_pending"):
        hits.add("late_reward_pending")
    diff = row.get("diff")
    if diff is not None:
        if row.get("anomaly"):
            platform_delta = row.get("platform_delta") or 0
            local_net = row.get("local_net") or 0
            if abs(local_net) < 0.5 and abs(platform_delta) >= 0.5:
                hits.add("missing_ledger")
            else:
                hits.add("diff_over_threshold")
        elif rec and rec.get("result") in ("failed", "already") and not rec.get("gained_points"):
            # 平台迟到到账但还没回扫：记录是「已签 +0」，平台余额却涨了——这不是账目错，是待回扫
            if (row.get("platform_delta") or 0) >= 1 and (row.get("local_net") or 0) == 0:
                hits.add("late_reward_pending")
    elif row.get("today_balance") is None or row.get("prev_balance") is None:
        hits.add("unknown_balance")
    for kind in _PRIORITY:
        if kind in hits:
            return kind
    return None


def _item(kind: str, row: dict, rec: dict, dups: list[dict], samples: list[int],
          recalc: dict | None = None) -> dict:
    meta = KINDS[kind]
    acc = _account_meta(int(row["account_id"]))
    day = str(row["date"])
    evidence = _platform_text(row, {"balance_samples": samples[:20], "duplicates": dups,
                                   "record": rec})
    item = {
        "id": f"{kind}@{acc['account_id']}@{day}",
        "kind": kind, "title": meta["title"], "advice": meta["advice"],
        "account_id": acc["account_id"], "alias": acc["alias"], "platform": acc["platform"],
        "date": day,
        "diff": row.get("diff"), "local_net": row.get("local_net"), "platform_delta": row.get("platform_delta"),
        "expected": None if row.get("platform_delta") is None else row.get("platform_delta"),
        "actual": row.get("local_net"),
        "severity": "warn" if kind in ("diff_over_threshold", "duplicate_ledger") else "info",
        "evidence": evidence,
    }
    if recalc is not None:
        item["recalc"] = recalc
    return item


def _recalc_summary(day: str) -> dict[str, dict]:
    """该日的重算审计（一次查询，按 item 归并）：不新增表，靠 audit_logs 留痕。"""
    rows = db.all("SELECT ts, username, detail FROM audit_logs WHERE action = 'audit.recalc' "
                  "ORDER BY id DESC LIMIT 500")
    out: dict[str, dict] = {}
    suffix = "@" + day
    for r in rows:
        try:
            payload = json.loads(r["detail"] or "{}")
        except (TypeError, ValueError):
            continue
        item_id = str(payload.get("item") or "")
        if not item_id.endswith(suffix):
            continue                      # item_id 末尾就是日期
        slot = out.setdefault(item_id, {"count": 0, "changed": 0, "last": None})
        slot["count"] += 1
        slot["changed"] += 1 if payload.get("changed") else 0
        slot["last"] = {"ts": db.iso(r["ts"]), "result": payload.get("result"),
                        "reason": payload.get("reason") or "", "username": r["username"] or "",
                        "duration_ms": payload.get("ms")}
    return out


def collect(day_from: str | None = None, day_to: str | None = None, account_id: int | None = None,
            threshold: float | None = None, kinds: list[str] | None = None,
            include_ok: bool = False) -> dict:
    """异常清单：区间内逐账号逐日判定，只返回有问题（或 include_ok 时的全部）的条目。

    口径与 /api/credits/daily-audit 完全一致（直接复用 daily_audit，避免两套算法打架）。
    """
    day_from = _day_text(day_from)
    day_to = _day_text(day_to, day_from)
    if day_to < day_from:
        raise ValueError("结束日期不能早于开始日期")
    try:
        span = (date.fromisoformat(day_to) - date.fromisoformat(day_from)).days + 1
    except ValueError:
        raise ValueError("日期格式应为 YYYY-MM-DD") from None
    if span > MAX_RANGE_DAYS:
        raise ValueError(f"区间最多 {MAX_RANGE_DAYS} 天（当前 {span} 天）")
    wanted = [k for k in (kinds or []) if k in KINDS] or None
    days = [(date.fromisoformat(day_from) + timedelta(days=i)).isoformat() for i in range(span)]
    items: list[dict] = []
    checked = 0
    counts = {k: 0 for k in KINDS}
    for day in days:
        audit = credit_service.daily_audit(day, account_id, threshold)
        recalc_map = _recalc_summary(day)
        for row in audit["accounts"]:
            checked += 1
            row = {**row, "date": day}
            rec = _record_summary(_record(int(row["account_id"]), day))
            dups = _duplicates(int(row["account_id"]), day)
            kind = _classify(row, rec, dups)
            if kind is None:
                if include_ok:
                    items.append({"id": f"ok@{row['account_id']}@{day}", "kind": "ok", "title": "正常",
                                  "advice": "", "account_id": int(row["account_id"]),
                                  "alias": row.get("alias") or "", "platform": row.get("platform") or "",
                                  "date": day, "diff": row.get("diff"), "local_net": row.get("local_net"),
                                  "platform_delta": row.get("platform_delta")})
                continue
            if wanted is not None and kind not in wanted:
                continue
            counts[kind] += 1
            item = _item(kind, row, rec, dups, _samples(int(row["account_id"]), day),
                         recalc_map.get(f"{kind}@{row['account_id']}@{day}"))
            items.append(item)
    items.sort(key=lambda it: (it["date"], it["account_id"], _PRIORITY.index(it["kind"])
                               if it["kind"] in _PRIORITY else 99))
    return {"from": day_from, "to": day_to, "days": len(days), "account_id": account_id,
            "threshold": credit_service._daily_audit_threshold() if threshold is None else float(threshold),
            "summary": {"checked": checked, "items": len(items), "by_kind": counts,
                        "open": len([it for it in items if it["kind"] != "ok"])},
            "items": items}


# ---------------------------------------------------------------- 单条重算
_DONE_RESULTS = ("ok", "already")


def _signin_ref(account_id: int, day: str) -> str:
    return f"signin:{account_id}:{day}"


def _rescan_late(account_id: int, day: str) -> dict:
    """迟到奖励回扫（幂等）：只凭本地证据，不联网。参数从当天签到记录推。"""
    rec = _record(account_id, day)
    if rec is None:
        return {"status": "no_record", "reason": "当天没有签到记录，无法回扫（建议人工核对平台账单）"}
    points = int(rec["points_after"] or 0) - int(rec["points_before"] or 0)
    baseline = int(rec["points_before"] or 0)
    if points <= 0 or baseline <= 0:
        return {"status": "refused", "reason": "签到记录里没有「基线 + 到账量」证据（points_before/points_after 不足）"}
    return cs.backfill_late_credit(account_id, day, points=points, baseline=baseline, apply=True)


def _materialize_missing_ledger(account_id: int, day: str) -> dict:
    """签到已成功但流水没落：按记录补一条 signin 流水（天然键幂等）。

    未知余额（points_after 未知）时拒绝写流水——balance_after 只能写真实读数，不能拿 0 顶。
    """
    rec = _record(account_id, day)
    if rec is None:
        return {"status": "no_record", "reason": "当天没有签到记录"}
    gained = int(rec["gained_points"] or 0)
    if str(rec["result"] or "") not in _DONE_RESULTS or gained <= 0:
        return {"status": "refused", "reason": f"签到记录不是「已签到且有收益」（result={rec['result']}, gained={gained}）"}
    detail = db.loads(rec["detail_json"], {}) or {}
    if not (detail.get("points_after_known") or float(rec["points_after"] or 0) > 0):
        return {"status": "refused", "reason": "签到后余额未知，不写入流水（不把未知当 0）"}
    ref = _signin_ref(account_id, day)
    hit = db.one("SELECT id FROM point_ledgers WHERE account_id = ? AND ref_id = ?", (account_id, ref))
    if hit is not None:
        return {"status": "already", "ledger_id": int(hit["id"]), "ref_id": ref}
    a = cs.get_account(account_id, include_trashed=True)
    if a is None:
        return {"status": "no_account", "reason": "账号不存在"}
    ts = str(rec["finished_at"] or "") if str(rec["finished_at"] or "")[:10] == day else day + "T23:59:59"
    with cs.account_write_scope(a):
        with db.tx() as c:
            c.execute(cs._LEDGER_SQL, (account_id, ts, gained, int(rec["points_after"]),
                                       "signin", ref, "重算补记（签到记录已判定 done，流水缺失）"))
    row = db.one("SELECT id FROM point_ledgers WHERE account_id = ? AND ref_id = ?", (account_id, ref))
    return {"status": "applied", "ledger_id": int(row["id"]) if row else None, "ref_id": ref, "change": gained}


def _fill_unknown_snapshot(account_id: int, day: str) -> dict:
    """未知余额：用当天签到记录里的已知 points_after 补一天快照（(账号,日期) 唯一，幂等）。"""
    rec = _record(account_id, day)
    if rec is None:
        return {"status": "no_record", "reason": "当天没有签到记录，也没有别的余额证据"}
    detail = db.loads(rec["detail_json"], {}) or {}
    known = detail.get("points_after_known")
    value = credit_service._safe_balance(rec["points_after"])
    if value is None or (known is False) or (known is None and value == 0 and int(rec["points_before"] or 0) > 0):
        return {"status": "unknown", "reason": "签到记录里「签到后余额」也是未知，保持未知（不写 0）"}
    hit = db.one("SELECT id, balance, source FROM balance_snapshots WHERE account_id = ? AND day = ?",
                 (account_id, day))
    if hit is not None:
        return {"status": "already", "snapshot_id": int(hit["id"]), "balance": credit_service._safe_balance(hit["balance"])}
    a = cs.get_account(account_id, include_trashed=True)
    if a is None:
        return {"status": "no_account", "reason": "账号不存在"}
    with cs.account_write_scope(a):
        with db.tx() as c:
            c.execute("INSERT INTO balance_snapshots (account_id, day, balance, source, ts) VALUES (?,?,?,?,?)",
                      (account_id, day, value, "checkin_record", db.now()))
    return {"status": "applied", "balance": value, "source": "checkin_record"}


def _measure(account_id: int, day: str, threshold: float) -> dict:
    """重算后重新量一次差额（只读），拿它判断结论有没有真的变。"""
    out = credit_service.daily_audit(day, int(account_id), threshold)
    row = next((r for r in out["accounts"] if int(r["account_id"]) == int(account_id)), None)
    if row is None:
        return {"diff": None, "anomaly": False, "missing": True}
    return {"diff": row.get("diff"), "anomaly": bool(row.get("anomaly")), "missing": False,
            "late_pending": bool(row.get("late_pending")), "local_net": row.get("local_net"),
            "platform_delta": row.get("platform_delta")}


def recalc(item_id: str, *, user=None, ip: str = "", threshold: float | None = None) -> dict:
    """对一条异常条目做一次幂等重算，返回结果并写审计（action=audit.recalc）。

    「幂等」的落点：每次写入都走天然键（signin:{账号}:{日期} / 快照唯一键），且重算前先量一次差额，
    已经平了就直接返回 noop——所以第二次执行不会新增流水、不会改结论。
    「不改 done」：某日签到已成功并入账时，除非重算真的测出超阈差额，否则结论保持 done。
    """
    started = time_module.monotonic()
    threshold = credit_service._daily_audit_threshold() if threshold is None else max(0.0, float(threshold))
    try:
        kind, account_id, day = _parse_item_id(item_id)
    except ValueError as exc:
        duration = int((time_module.monotonic() - started) * 1000)
        _audit(str(item_id), "invalid", False, duration, str(exc), user=user, ip=ip)
        return {"ok": False, "item_id": str(item_id), "result": "invalid", "changed": False,
                "resolved": False, "duration_ms": duration, "message": str(exc), "kind": ""}

    before = _measure(account_id, day, threshold)
    writes: list[dict] = []
    result, changed, message, reason = "noop", False, "", ""
    try:
        done = _done_guard(account_id, day)
        if done["done"] and not before["anomaly"]:
            result, message = "already_done", done["message"]
        elif kind == "duplicate_ledger":
            dups = _duplicates(account_id, day)
            if not dups:
                result, changed, message = "resolved", True, "重复行已不存在（可能已人工处理）"
            else:
                result = "needs_review"
                message = (f"仍有 {len(dups)} 组重复流水（id={[d['ledger_ids'] for d in dups]}）；"
                           "不自动删除用户数据，请人工确认回滚方式")
        elif kind == "unknown_balance":
            step = _fill_unknown_snapshot(account_id, day)
            writes.append({"step": "fill_snapshot", **step})
            if step["status"] == "applied":
                result, changed = "resolved", True
                message = f"已用签到记录里的余额补记 {day} 快照：{step['balance']}"
            elif step["status"] == "already":
                result, message = "already_done", f"{day} 的快照已存在：{step.get('balance')}"
            else:
                result, reason = "unknown", step.get("reason") or "余额仍然未知"
                message = f"余额仍未知，保持未知（不写 0）：{reason}"
        else:
            # missing_ledger / diff_over_threshold / late_reward_pending 走同一条修复链：
            # 先按迟到回扫（幂等），再按「签到已 done 但缺流水」补记，最后重新量差额定结论。
            late = _rescan_late(account_id, day)
            writes.append({"step": "rescan_late", **late})
            if late.get("status") == "applied":
                changed = True
            miss = _materialize_missing_ledger(account_id, day)
            writes.append({"step": "materialize_ledger", **miss})
            if miss.get("status") == "applied":
                changed = True
            after = _measure(account_id, day, threshold)
            if after["missing"]:
                result, reason = "error", "重算后取不到该账号的账目行"
                message = reason
            elif not after["anomaly"] and not after.get("late_pending"):
                result = "resolved"
                if changed:
                    message = f"已补齐：差额从 {before['diff']} 变为 {after['diff']}"
                else:
                    message = f"已平：差额 {after['diff']} 在阈值 {threshold} 内，未新增流水"
                    changed = before["anomaly"] is True
            else:
                result = "unresolved"
                reason = (f"重算后差额仍为 {after['diff']}（阈值 {threshold}）；"
                          f"缺什么：{[w for w in writes if w.get('status') in ('refused', 'no_record')] or '本地证据不足'}")
                message = reason
                changed = bool(before["anomaly"]) != bool(after["anomaly"])
    except Exception as exc:                                    # noqa: BLE001 - 失败也要留审计与原因
        duration = int((time_module.monotonic() - started) * 1000)
        reason = f"{type(exc).__name__}: {exc}"
        _audit(item_id, "error", False, duration, reason, user=user, ip=ip)
        return {"ok": False, "item_id": item_id, "kind": kind, "account_id": account_id, "day": day,
                "result": "error", "changed": False, "resolved": False, "duration_ms": duration,
                "message": f"重算失败：{reason}", "reason": reason, "writes": writes,
                "before": before, "after": None}

    after = _measure(account_id, day, threshold)
    duration = int((time_module.monotonic() - started) * 1000)
    _audit(item_id, result, changed, duration, reason or message, user=user, ip=ip)
    return {"ok": result in ("resolved", "already_done", "noop"), "item_id": item_id, "kind": kind,
            "account_id": account_id, "day": day, "alias": _account_meta(account_id)["alias"],
            "result": result, "changed": changed, "resolved": result in ("resolved", "already_done"),
            "duration_ms": duration, "message": message, "reason": reason, "writes": writes,
            "before": before, "after": after, "threshold": threshold}


def _done_guard(account_id: int, day: str) -> dict:
    """该日结论是否已经「done」：签到成功 + 收益流水在 + 差额在阈值内。"""
    rec = _record(account_id, day)
    if rec is None or str(rec["result"] or "") not in _DONE_RESULTS:
        return {"done": False, "message": ""}
    gained = int(rec["gained_points"] or 0)
    if gained <= 0:
        return {"done": False, "message": ""}
    ref = _signin_ref(account_id, day)
    if db.one("SELECT id FROM point_ledgers WHERE account_id = ? AND ref_id = ?", (account_id, ref)) is None:
        return {"done": False, "message": ""}
    return {"done": True,
            "message": f"该日签到已判定 done（+{gained}，流水 {ref} 在），账目已平，重算不修改既有结论"}


def _audit(item_id: str, result: str, changed: bool, duration_ms: int, reason: str,
           user=None, ip: str = "") -> None:
    """写重算审计。detail 是 JSON（≤500 字），history() 按它反查。"""
    from . import auth as auth_service
    payload = {"item": str(item_id)[:120], "result": str(result)[:24], "changed": bool(changed),
               "ms": int(duration_ms), "reason": str(reason or "")[:240]}
    try:
        auth_service.audit("audit.recalc", json.dumps(payload, ensure_ascii=False), user=user, ip=ip)
    except Exception:                                          # noqa: BLE001 - 审计失败不允许把重算结果吞掉
        pass


def history(item_id: str | None = None, account_id: int | None = None, day: str | None = None,
            limit: int = 50) -> dict:
    """重算历史（读 audit_logs，不新增表）：可按条目 / 账号 / 日期过滤。"""
    limit = max(1, min(int(limit or 50), 200))
    rows = db.all("SELECT id, ts, username, detail, ip FROM audit_logs WHERE action = 'audit.recalc' "
                  "ORDER BY id DESC LIMIT 500")
    out = []
    for r in rows:
        try:
            payload = json.loads(r["detail"] or "{}")
        except (TypeError, ValueError):
            continue
        item = str(payload.get("item") or "")
        if item_id and item != item_id:
            continue
        if account_id is not None and f"@{int(account_id)}@" not in item:
            continue
        if day and not item.endswith(f"@{day}"):
            continue
        out.append({"audit_id": int(r["id"]), "ts": db.iso(r["ts"]), "username": r["username"] or "",
                    "item_id": item, "result": payload.get("result"), "changed": bool(payload.get("changed")),
                    "reason": payload.get("reason") or "", "duration_ms": payload.get("ms"),
                    "ip": r["ip"] or ""})
        if len(out) >= limit:
            break
    return {"item_id": item_id, "count": len(out), "events": out}
