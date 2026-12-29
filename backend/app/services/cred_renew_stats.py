"""续期成功率统计：按平台与账号看近 N 天续期「尝试 → 成功 / 失败」的比率、错误码分布与反复失败账号。

为什么单独做（2026-12-29）：凭据面板现在只说「当前活不活着」（credential_watch 的三态）与
「续期已连续失败 N 次」（accounts.renew_fail_count / cred_alert_center 台账），答不了
「这一周哪家平台续期总失败、哪个账号反复刷不过」。本模块只回答后者。

数据源（只读）：action_records 里 action='credential_renew' 的续期行（写入口是
credential_service.record_renew_attempt，同一账号同一天原地更新一行）。每次尝试的结论记在该行
detail_json.history 里（at / ok / result / code / trigger / message，本批新增的逐次留痕）：
attempts 列只是计数、result 只留最后一次，靠它们算不出成功率。
老记录没有 history 键 → 按「当天最后一次结果各计 1 次尝试」纳入，并在 notes 里写明可能少计。

口径：
  · 窗口 = 近 N 天（含今天）：start 为 (今天 - N + 1) 的 00:00，end 为「现在」；每条尝试按它自己的
    时刻 at 落窗口（没有 at 的老记录退回该行 checkin_date，已在 SQL 里按日期先筛）；
  · 尝试次数 = 窗口内留痕条数；成功 = ok 的条数；失败 = 其余（含 revoked / 认不出的结论）；
  · 成功率 = 成功 / 尝试；**分母为 0 时不给 0%**，一律写「无续期尝试」（success_rate 为 None）；
  · 错误码分布只数失败尝试，按出现次数取 Top3；没有错误码的失败进「（无错误码）」一档；
  · 失败根因复用 checkin_failure_reason.classify（八类判据的唯一实现，这里不另建一套枚举），
    判不出的**单列 unknown，不并入任何已知类**；
  · 「反复失败」= 从最近一次往前连续失败 ≥N 次（默认 3），或 窗口成功率 <50% 且尝试 ≥3 次的账号；
  · 别名打码（checkin_failure_reason.mask_alias）、平台原文过 runlog.redact、输出不含任何凭据字段。
只读：不发网络请求、不写库、不发通知。
"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timedelta

from .. import config, db
from ..adapters import registry
from . import checkin_failure_reason, report_text
from .report_text import msg, render

#: 续期行在 action_records 里的 action 名（与 credential_service.RENEW_ACTION 同一个值，只读引用）
RENEW_ACTION = "credential_renew"

DEFAULT_DAYS = 7
MIN_DAYS = 1
MAX_DAYS = 30
DEFAULT_MIN_STREAK = 3        # 连续失败几次算「反复失败」
DEFAULT_LOW_RATE = 0.5        # 窗口成功率低于这个值（且尝试够多）也算「反复失败」
DEFAULT_MIN_ATTEMPTS = 3      # 成功率判据要求的最少尝试次数
TOP_CODES = 3                 # 错误码分布取前几名
MESSAGE_LIMIT = 120           # 平台原文摘要长度（表格里一行能放下）
NO_CODE_LABEL = "（无错误码）"
NO_CODE_LABEL_EN = "(no code)"

#: 八类根因的英文名（与 checkin_failure_reason.REASON_LABELS 一一对应；只做展示，不改判据）
REASON_EN = {
    checkin_failure_reason.REASON_CREDENTIAL_EXPIRED: "credential expired",
    checkin_failure_reason.REASON_GATEWAY_5XX: "gateway 5xx",
    checkin_failure_reason.REASON_RATE_LIMITED: "rate limited / risk control",
    checkin_failure_reason.REASON_CAPTCHA_REQUIRED: "needs human verification",
    checkin_failure_reason.REASON_UNSUPPORTED: "no platform API",
    checkin_failure_reason.REASON_TIMEOUT: "timeout",
    checkin_failure_reason.REASON_UPSTREAM_ERROR: "upstream error",
    checkin_failure_reason.REASON_UNKNOWN: "unclassified",
}

#: 一句话口径（CLI / 后续面板直接展示，别在两处各写一遍）
DEFINITION = ("近 N 天每次续期尝试各计一次：尝试数 / 成功数 / 失败数 / 成功率（分母为 0 时写「无续期尝试」，"
              "不写 0%），失败按八类根因归类并给错误码 Top3；「反复失败」= 连续失败 ≥N 次或窗口成功率 <50% "
              "且尝试 ≥3 次的账号，未识别原因单列、不并入已知类")
DEFINITION_EN = ("Every renewal attempt in the last N days counts once: attempts / succeeded / failed / success rate "
                 "(with a zero denominator the rate reads \"no renewal attempts\", never 0%); failures are classified "
                 "by the eight root causes with the top 3 error codes; \"repeatedly failing\" means a streak of at "
                 "least N or a success rate under 50% with at least 3 attempts; unclassified reasons are listed "
                 "separately and never merged into a known class.")


# ──────────────────────────────────────────────────────────── 双语词条（与 report_text 同一套渲染 / 兜底）
MESSAGES: dict[str, dict] = {
    "renew.title": {"zh": "# 凭据续期成功率 · 近 {days} 天（{start} ~ {end}）",
                    "en": "# Credential renewal success rate · last {days} days ({start} ~ {end})"},
    "renew.definition": {"zh": "口径：{definition}", "en": "Definition: {definition_en}"},
    "renew.section.totals": {"zh": "## 总览", "en": "## Summary"},
    "renew.totals.line": {"zh": "- 续期尝试 {attempts} 次：成功 {ok} / 失败 {fail}，成功率 {rate}",
                          "en": "- Renewal attempts {attempts}: {ok} succeeded / {fail} failed, success rate {rate}"},
    "renew.totals.none": {"zh": "- 窗口内没有续期尝试记录：成功率不计算，也不写成 0%",
                          "en": "- No renewal attempts in this window: the rate is not computed and never shown as 0%"},
    "renew.totals.scope": {"zh": "- 涉及平台 {platforms} 个、有尝试的账号 {accounts} 个；{idle} 个账号窗口内无续期尝试",
                           "en": "- {platforms} platforms, {accounts} accounts with attempts; {idle} {idle_plural} had none"},
    "renew.totals.failing": {"zh": "- 反复失败账号 {failing} 个（其中未识别原因 {unknown} 个）",
                             "en": "- {failing} repeatedly failing accounts ({unknown} with unclassified reasons)"},
    "renew.section.platforms": {"zh": "## 按平台", "en": "## By platform"},
    "renew.section.accounts": {"zh": "## 按账号", "en": "## By account"},
    "renew.section.failing": {"zh": "## 反复失败（连续失败 ≥{streak} 次，或成功率 <{low} 且尝试 ≥{attempts} 次）",
                              "en": "## Repeatedly failing (streak ≥ {streak}, or success rate < {low} with ≥ {attempts} attempts)"},
    "renew.section.unknown": {"zh": "## 未识别原因（需补规则，未并入已知类）",
                              "en": "## Unclassified reasons (new rules needed; not merged into known classes)"},
    "renew.section.notes": {"zh": "## 备注", "en": "## Notes"},
    "renew.rate.none": {"zh": "无续期尝试", "en": "no renewal attempts"},
    "renew.rate.value": {"zh": "{rate}%", "en": "{rate}%"},
    "renew.hdr.platform": {"zh": "平台", "en": "Platform"},
    "renew.hdr.account": {"zh": "账号", "en": "Account"},
    "renew.hdr.attempts": {"zh": "尝试", "en": "Attempts"},
    "renew.hdr.ok": {"zh": "成功", "en": "OK"},
    "renew.hdr.fail": {"zh": "失败", "en": "Failed"},
    "renew.hdr.rate": {"zh": "成功率", "en": "Success rate"},
    "renew.hdr.last_failure": {"zh": "最近一次失败（代码 · 归类 · 平台原文）", "en": "Last failure (code · cause · platform message)"},
    "renew.hdr.codes": {"zh": "错误码 Top3", "en": "Top 3 error codes"},
    "renew.cell.last_failure": {"zh": "{at} · {err} · {reason} · 「{message}」",
                                "en": "{at} · {err} · {reason} · \"{message}\""},
    "renew.cell.code": {"zh": "{err}×{count}（{reason}）", "en": "{err}×{count} ({reason})"},
    "renew.cell.dash": {"zh": "—", "en": "—"},
    "renew.failing.item": {"zh": "{idx}. {alias}（{platform}）· 尝试 {attempts} · 成功 {ok} · 失败 {fail} · 连续失败 {streak} 次 · 成功率 {rate}",
                           "en": "{idx}. {alias} ({platform}) · attempts {attempts} · ok {ok} · failed {fail} · streak {streak} · success rate {rate}"},
    "renew.failing.item.rate": {"zh": "{idx}. {alias}（{platform}）· 尝试 {attempts} · 成功 {ok} · 失败 {fail} · 成功率 {rate}（最近一次是成功，按成功率判据进来）",
                                 "en": "{idx}. {alias} ({platform}) · attempts {attempts} · ok {ok} · failed {fail} · success rate {rate} (latest attempt succeeded; flagged by the rate rule)"},
    "renew.failing.reason": {"zh": "   - 最可能原因：{reason}（判据 {evidence}）",
                             "en": "   - Most likely cause: {reason} (evidence {evidence})"},
    "renew.failing.message": {"zh": "   - 平台原文：「{message}」（{at} · 错误码 {err} · 触发 {trigger}）",
                              "en": "   - Platform message: \"{message}\" ({at} · code {err} · trigger {trigger})"},
    "renew.failing.unknown": {"zh": "   - 这条原因未识别：判据没命中八类中的任何一类，别按已知类处理，先补规则。",
                              "en": "   - This reason is unclassified: no rule matched, do not treat it as a known class."},
    "renew.failing.empty": {"zh": "没有账号触发反复失败阈值。", "en": "No account passed the repeated-failure thresholds."},
    "renew.unknown.item": {"zh": "- {alias}（{platform}）· 失败 {fail} 次 · 最近错误码 {err} · 平台原文「{message}」（判据 {evidence}）",
                           "en": "- {alias} ({platform}) · {fail} failures · last code {err} · platform message \"{message}\" (evidence {evidence})"},
    "renew.unknown.empty": {"zh": "没有未识别的失败原因。", "en": "No unclassified failure reasons."},
    "renew.notes.item": {"zh": "- {note}", "en": "- {note}"},
    "renew.note.clamped": {"zh": "只统计最近 {max} 天（请求 {requested} 天）",
                           "en": "Only the last {max} days are counted ({requested} requested)"},
    "renew.note.idle": {"zh": "窗口内没有尝试的平台 / 账号显示「{none}」，不写 0%",
                        "en": "Platforms and accounts without attempts show \"{none}\", never 0%"},
    "renew.note.legacy": {"zh": "{n} 次尝试来自老记录（当日只有合并结论、没有逐次留痕），按当日最后一次结果各计 1 次",
                          "en": "{n} attempts came from legacy rows (day-level merged result, no per-attempt trail); each is counted once with that day's last result"},
    "renew.note.nothing": {"zh": "窗口内没有任何续期尝试：所有比率都不计算", 
                           "en": "No renewal attempts in this window: no rate is computed"},
}

#: 并进 report_text 的主表：渲染 / 兜底 / 嵌套消息都走同一套实现（中文缺词条报「文案缺失」，英文给 ASCII 兜底）
report_text.MESSAGES.update(MESSAGES)


# ──────────────────────────────────────────────────────────── 基础工具
def _now(now: datetime | None = None) -> datetime:
    current = now or config.now()
    return current.replace(tzinfo=None) if current.tzinfo is not None else current


def _span(days) -> tuple[int, int, bool]:
    """（实际窗口天数, 请求天数, 是否被截断）。缺省 7；非法值抛 ValueError（CLI / 接口层翻 2 / 422）。"""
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


def _thresholds(min_streak=None, low_rate=None, min_attempts=None) -> dict:
    """三个判据参数：非法值抛 ValueError（别让「连续失败 0 次」这种输入把清单刷成全量）。"""
    def _int(value, default, name, low=1):
        if value is None or str(value).strip() == "":
            return default
        try:
            out = int(value)
        except (TypeError, ValueError):
            raise ValueError(f"{name} 必须是整数") from None
        if out < low:
            raise ValueError(f"{name} 至少 {low}")
        return out

    if low_rate is None or str(low_rate).strip() == "":
        rate = DEFAULT_LOW_RATE
    else:
        try:
            rate = float(low_rate)
        except (TypeError, ValueError):
            raise ValueError("low_rate 必须是 0–1 之间的小数") from None
        if not (0.0 < rate <= 1.0):
            raise ValueError("low_rate 必须是 0–1 之间的小数（例如 0.5）")
    return {"min_streak": _int(min_streak, DEFAULT_MIN_STREAK, "min_streak"),
            "min_attempts": _int(min_attempts, DEFAULT_MIN_ATTEMPTS, "min_attempts"),
            "low_rate": rate}


def _parse_dt(value) -> datetime | None:
    """秒 / 毫秒 / ISO → 本地 naive datetime；解析不了给 None（不猜）。"""
    if value is None or isinstance(value, bool) or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, (int, float)):
        try:
            dt = datetime.fromtimestamp(float(value))
        except (OverflowError, OSError, ValueError):
            return None
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


def _clip(text, limit: int = MESSAGE_LIMIT) -> str:
    raw = str(text or "").replace("\n", " ").replace("\r", " ").strip()
    if len(raw) <= limit:
        return raw
    return raw[: max(1, limit - 1)].rstrip(" ,.;，。；") + "…"


def _safe_message(text) -> str:
    """平台原文：先过运行日志同一套脱敏（令牌 / Bearer / JWT → ***），再截断。"""
    from . import runlog
    return _clip(runlog.redact(str(text or "")))


def _rate_text(ok: int, attempts: int) -> str | None:
    """成功率的百分数文本；**分母为 0 时返回 None**（调用方渲染「无续期尝试」，绝不写 0%）。"""
    if attempts <= 0:
        return None
    return f"{ok / attempts * 100:.1f}"


def _platform_display(key: str, lang: str = "zh") -> str:
    name = registry.platform_name(str(key or "")) if key else ""
    if not name:
        return "（未知平台）" if lang == "zh" else "(unknown platform)"
    return report_text.platform_en(name) if lang == "en" else name


def _reason_label(reason: str, lang: str = "zh") -> str:
    if lang == "en":
        return REASON_EN.get(reason, REASON_EN[checkin_failure_reason.REASON_UNKNOWN])
    return checkin_failure_reason.REASON_LABELS.get(reason, checkin_failure_reason.REASON_LABELS[checkin_failure_reason.REASON_UNKNOWN])


# ──────────────────────────────────────────────────────────── 取数：窗口内的每一次尝试
def _load_attempts(start_day: date, end_day: date, start_dt: datetime, end_dt: datetime) -> list[dict]:
    """窗口内的续期尝试（一条一个 dict）。有逐次留痕的用留痕，老记录退回「当天最后一次结果」。"""
    rows = list(db.all(
        "SELECT r.account_id, r.checkin_date, r.result, r.code, r.detail_json, r.attempts, "
        "r.started_at, r.finished_at, COALESCE(a.alias, '') AS alias, COALESCE(a.platform, '') AS platform "
        "FROM action_records r LEFT JOIN accounts a ON a.id = r.account_id "
        "WHERE r.action = ? AND r.checkin_date >= ? AND r.checkin_date <= ? "
        "ORDER BY r.checkin_date, r.id",
        (RENEW_ACTION, start_day.isoformat(), end_day.isoformat())))

    attempts: list[dict] = []
    for row in rows:
        detail = db.loads(row["detail_json"], {}) or {}
        if not isinstance(detail, dict):
            detail = {}
        history = detail.get("history") if isinstance(detail.get("history"), list) else None
        entries: list[dict] = []
        if history:
            for item in history:
                if not isinstance(item, dict):
                    continue
                entries.append({
                    "at": _parse_dt(item.get("at")),
                    "ok": bool(item.get("ok")),
                    "result": str(item.get("result") or ""),
                    "code": str(item.get("code") or ""),
                    "trigger": str(item.get("trigger") or ""),
                    "message": str(item.get("message") or ""),
                    "legacy": False,
                })
        else:
            # 老记录：只有「当天最后一次结论」。按 1 次尝试计（attempts 列含多次但分不出成败，宁可少计不瞎拆）
            entries.append({
                "at": _parse_dt(row["finished_at"]) or _parse_dt(row["checkin_date"]),
                "ok": str(row["result"] or "") == "ok",
                "result": str(row["result"] or ""),
                "code": str(row["code"] or ""),
                "trigger": str(detail.get("trigger") or ""),
                "message": str(detail.get("message") or ""),
                "legacy": True,
            })
        for entry in entries:
            at = entry["at"]
            if at is not None and (at < start_dt or at > end_dt):
                continue                      # 同一行里更早 / 更晚的尝试不落窗口
            if at is None and str(row["checkin_date"] or "") < start_day.isoformat():
                continue
            entry.update({
                "account_id": int(row["account_id"]),
                "platform": str(row["platform"] or ""),
                "alias": str(row["alias"] or ""),
                "at_text": at.isoformat(timespec="seconds") if at else str(row["checkin_date"] or ""),
            })
            if not entry["ok"]:
                verdict = checkin_failure_reason.classify(entry["result"], entry["code"], entry["message"])
                entry["reason"] = verdict["reason"]
                entry["reason_label"] = verdict["reason_label"]
                entry["evidence"] = verdict["evidence"]
                entry["classify_source"] = verdict["source"]
            attempts.append(entry)
    attempts.sort(key=lambda item: (item["at"] or datetime.min, item["account_id"]))
    return attempts


def _top_codes(items: list[dict], limit: int = TOP_CODES) -> list[dict]:
    """错误码分布（只数失败）：按出现次数取前几名，每个码带上它最常见的归类。"""
    grouped: dict[str, list[dict]] = {}
    for item in items:
        grouped.setdefault(str(item.get("code") or ""), []).append(item)
    out = []
    for code, group in grouped.items():
        reasons = Counter(item["reason"] for item in group)
        # 同一错误码既有识别出的归类也有认不出的：以出现次数最多的那一类为准，同票按 REASONS 顺序
        reason = sorted(reasons.items(), key=lambda kv: (-kv[1], checkin_failure_reason.REASONS.index(kv[0])
                                                        if kv[0] in checkin_failure_reason.REASONS else 99))[0][0]
        out.append({"code": code, "count": len(group), "reason": reason,
                    "reason_label": checkin_failure_reason.REASON_LABELS.get(reason, ""),
                    "reason_label_en": REASON_EN.get(reason, ""),
                    "unknown": reason == checkin_failure_reason.REASON_UNKNOWN})
    out.sort(key=lambda item: (-item["count"], item["code"]))
    return out[:limit]


def _last_failure(items: list[dict]) -> dict | None:
    failures = [item for item in items if not item["ok"]]
    if not failures:
        return None
    last = max(failures, key=lambda item: (item["at"] or datetime.min))
    return {"at": last["at_text"], "code": str(last.get("code") or ""), "reason": last["reason"],
            "reason_label": last["reason_label"], "evidence": last["evidence"],
            "message": _safe_message(last.get("message")), "trigger": str(last.get("trigger") or "")}


def _row(items: list[dict]) -> dict:
    ok = sum(1 for item in items if item["ok"])
    rate = _rate_text(ok, len(items))
    return {"attempts": len(items), "ok": ok, "fail": len(items) - ok,
            "success_rate": (ok / len(items)) if items else None, "rate_text": rate,
            "top_codes": _top_codes([item for item in items if not item["ok"]]),
            "last_failure": _last_failure(items)}


def _streak(items: list[dict]) -> int:
    """从最近一次往前连续失败几次（中间只要有一次成功就断）。"""
    streak = 0
    for item in sorted(items, key=lambda x: (x["at"] or datetime.min), reverse=True):
        if item["ok"]:
            break
        streak += 1
    return streak


# ──────────────────────────────────────────────────────────── 汇总
def collect(days=None, now: datetime | None = None, min_streak=None, low_rate=None, min_attempts=None) -> dict:
    """近 N 天续期成功率：按平台与账号两个维度 + 「反复失败」清单（只读）。"""
    span, requested, clamped = _span(days)
    limits = _thresholds(min_streak, low_rate, min_attempts)
    moment = _now(now)
    today = moment.date()
    first = today - timedelta(days=span - 1)
    start_dt = datetime.combine(first, time.min)
    end_dt = moment

    attempts = _load_attempts(first, today, start_dt, end_dt)
    accounts_meta = {int(row["id"]): {"alias": str(row["alias"] or ""), "platform": str(row["platform"] or ""),
                                      "status": str(row["status"] or "")}
                     for row in db.all("SELECT id, alias, platform, status FROM accounts")}

    # ---- 按账号
    by_account: dict[int, list[dict]] = {}
    for item in attempts:
        by_account.setdefault(item["account_id"], []).append(item)
    account_rows = []
    failing = []
    for aid, items in by_account.items():
        meta = accounts_meta.get(aid, {})
        row = _row(items)
        streak = _streak(items)
        account_rows.append({"account_id": aid, "alias": str(items[0]["alias"] or meta.get("alias") or ""),
                             "platform": str(items[0]["platform"] or meta.get("platform") or ""),
                             "status": meta.get("status", ""), "streak": streak, **row})
        hit_streak = streak >= limits["min_streak"]
        hit_rate = (row["attempts"] >= limits["min_attempts"] and row["success_rate"] is not None
                    and row["success_rate"] < limits["low_rate"])
        if not (hit_streak or hit_rate):
            continue
        failures = [item for item in items if not item["ok"]]
        reasons = Counter(item["reason"] for item in failures)
        reason = sorted(reasons.items(), key=lambda kv: (-kv[1], checkin_failure_reason.REASONS.index(kv[0])
                                                         if kv[0] in checkin_failure_reason.REASONS else 99))[0][0]
        latest = max(failures, key=lambda item: (item["at"] or datetime.min))
        failing.append({
            "account_id": aid,
            "alias": str(items[0]["alias"] or meta.get("alias") or ""),
            "alias_masked": checkin_failure_reason.mask_alias(items[0]["alias"] or meta.get("alias") or ""),
            "platform": str(items[0]["platform"] or meta.get("platform") or ""),
            "attempts": row["attempts"], "ok": row["ok"], "fail": row["fail"],
            "success_rate": row["success_rate"], "rate_text": row["rate_text"], "streak": streak,
            "triggered_by": "+".join(part for part, hit in (("streak", hit_streak), ("rate", hit_rate)) if hit),
            "most_likely": {"reason": reason, "reason_label": checkin_failure_reason.REASON_LABELS.get(reason, ""),
                            "reason_label_en": REASON_EN.get(reason, ""),
                            "evidence": latest["evidence"], "message": _safe_message(latest.get("message")),
                            "code": str(latest.get("code") or ""), "at": latest["at_text"],
                            "trigger": str(latest.get("trigger") or ""), "classify_source": latest["classify_source"],
                            "unknown": reason == checkin_failure_reason.REASON_UNKNOWN},
            "reason_counts": dict(reasons.most_common()),
        })
    failing.sort(key=lambda item: (item["most_likely"]["unknown"], -item["streak"], -item["fail"], -item["attempts"]))
    account_rows.sort(key=lambda item: (-item["fail"], -item["attempts"], item["account_id"]))

    # ---- 按平台：有账号的平台一律列出（窗口内没尝试的显示「无续期尝试」，不写 0%）
    by_platform: dict[str, list[dict]] = {}
    for item in attempts:
        by_platform.setdefault(item["platform"], []).append(item)
    keys = set(by_platform) | {meta["platform"] for meta in accounts_meta.values()}
    platform_rows = []
    for key in keys:
        items = by_platform.get(key, [])
        row = _row(items)
        platform_rows.append({"platform": key, **row})
    platform_rows.sort(key=lambda item: (-item["fail"], -item["attempts"], str(item["platform"])))

    ok = sum(1 for item in attempts if item["ok"])
    idle_accounts = sum(1 for aid in accounts_meta if aid not in by_account)
    legacy = sum(1 for item in attempts if item["legacy"])

    notes = []
    if clamped:
        notes.append(("clamped", requested))
    if not attempts:
        notes.append(("nothing", None))
    else:
        notes.append(("idle", None))
    if legacy:
        notes.append(("legacy", legacy))

    return {
        "days": span, "requested_days": requested, "days_clamped": clamped,
        "today": today.isoformat(),
        "window": {"from": first.isoformat(), "to": today.isoformat(),
                   "start_at": start_dt.isoformat(timespec="seconds"),
                   "end_at": end_dt.isoformat(timespec="seconds")},
        "definition": DEFINITION, "definition_en": DEFINITION_EN,
        "thresholds": limits,
        "action": RENEW_ACTION,
        "totals": {"attempts": len(attempts), "ok": ok, "fail": len(attempts) - ok,
                   "success_rate": (ok / len(attempts)) if attempts else None,
                   "rate_text": _rate_text(ok, len(attempts)),
                   "platforms": len(by_platform), "accounts": len(by_account),
                   "accounts_without_attempts": idle_accounts,
                   "legacy_attempts": legacy},
        "platforms": platform_rows,
        "accounts": account_rows,
        "failing": failing,
        "failing_count": len(failing),
        "unknown_count": sum(1 for item in failing if item["most_likely"]["unknown"]),
        "unknown_failures": [{"account_id": item["account_id"], "alias_masked": item["alias_masked"],
                              "platform": item["platform"], "fail": item["fail"],
                              "code": item["most_likely"]["code"], "message": item["most_likely"]["message"],
                              "evidence": item["most_likely"]["evidence"], "at": item["most_likely"]["at"]}
                             for item in failing if item["most_likely"]["unknown"]],
        "notes": notes,
    }


# ──────────────────────────────────────────────────────────── 渲染
def _rate_cell(row: dict, lang: str = "zh") -> str:
    """成功率单元格：有分母给百分数，**分母 0 写「无续期尝试」**。"""
    if row.get("attempts", 0) <= 0 or row.get("rate_text") is None:
        return render(msg("renew.rate.none"), lang)
    return render(msg("renew.rate.value", rate=row["rate_text"]), lang)


def _code_cell(row: dict, lang: str, limit: int = TOP_CODES) -> str:
    codes = row.get("top_codes") or []
    if not codes:
        return render(msg("renew.cell.dash"), lang)
    parts = []
    for item in codes[:limit]:
        code = item["code"] or (NO_CODE_LABEL_EN if lang == "en" else NO_CODE_LABEL)
        label = item["reason_label_en"] if lang == "en" else item["reason_label"]
        parts.append(render(msg("renew.cell.code", err=code, count=item["count"], reason=label or "-"), lang))
    return "、".join(parts) if lang != "en" else " · ".join(parts)


def _failure_cell(row: dict, lang: str) -> str:
    failure = row.get("last_failure")
    if not failure:
        return render(msg("renew.cell.dash"), lang)
    message = failure.get("message") or ""
    if lang == "en":
        from .daily_report_text import data_en
        message = data_en(message, limit=80)
    return render(msg("renew.cell.last_failure",
                      at=failure.get("at") or "-",
                      err=failure.get("code") or (NO_CODE_LABEL_EN if lang == "en" else NO_CODE_LABEL),
                      reason=_reason_label(failure.get("reason") or "", lang),
                      message=message or "-"), lang)


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join(" --- " for _ in header) + "|"]
    out += ["| " + " | ".join(row) + " |" for row in rows]
    return out


def render_markdown(report: dict, lang: str = "zh") -> str:
    """把 collect() 的结果渲染成可直接粘贴的 Markdown（zh / en 各一份，词条在上面的 MESSAGES 里）。"""
    lang = "en" if str(lang).lower() == "en" else "zh"
    limits = report.get("thresholds") or {}
    lines = [render(msg("renew.title", days=report.get("days"), start=report.get("window", {}).get("from", ""),
                        end=report.get("window", {}).get("to", "")), lang), ""]
    lines.append(render(msg("renew.definition", definition=report.get("definition"),
                            definition_en=report.get("definition_en")), lang))
    lines.append("")

    # ---- 总览
    totals = report.get("totals") or {}
    lines.append(render(msg("renew.section.totals"), lang))
    if totals.get("attempts"):
        lines.append(render(msg("renew.totals.line", attempts=totals["attempts"], ok=totals["ok"],
                                fail=totals["fail"], rate=_rate_text(totals["ok"], totals["attempts"]) + "%"), lang))
        idle = totals.get("accounts_without_attempts", 0)
        lines.append(render(msg("renew.totals.scope", platforms=totals.get("platforms", 0),
                                accounts=totals.get("accounts", 0), idle=idle,
                                idle_plural=report_text.plural(idle, "account", "accounts")), lang))
    else:
        lines.append(render(msg("renew.totals.none"), lang))
    lines.append(render(msg("renew.totals.failing", failing=report.get("failing_count", 0),
                            unknown=report.get("unknown_count", 0)), lang))
    lines.append("")

    # ---- 按平台
    lines.append(render(msg("renew.section.platforms"), lang))
    header = [render(msg("renew.hdr.platform"), lang), render(msg("renew.hdr.attempts"), lang),
              render(msg("renew.hdr.ok"), lang), render(msg("renew.hdr.fail"), lang),
              render(msg("renew.hdr.rate"), lang), render(msg("renew.hdr.codes"), lang),
              render(msg("renew.hdr.last_failure"), lang)]
    rows = []
    for row in report.get("platforms") or []:
        rows.append([_platform_display(row.get("platform") or "", lang), str(row.get("attempts", 0)),
                     str(row.get("ok", 0)), str(row.get("fail", 0)), _rate_cell(row, lang),
                     _code_cell(row, lang), _failure_cell(row, lang)])
    lines += _table(header, rows)
    lines.append("")

    # ---- 按账号
    lines.append(render(msg("renew.section.accounts"), lang))
    header = [render(msg("renew.hdr.account"), lang), render(msg("renew.hdr.platform"), lang),
              render(msg("renew.hdr.attempts"), lang), render(msg("renew.hdr.ok"), lang),
              render(msg("renew.hdr.fail"), lang), render(msg("renew.hdr.rate"), lang),
              render(msg("renew.hdr.last_failure"), lang)]
    rows = []
    for row in report.get("accounts") or []:
        rows.append([checkin_failure_reason.mask_alias(row.get("alias")) or "-",
                     _platform_display(row.get("platform") or "", lang), str(row.get("attempts", 0)),
                     str(row.get("ok", 0)), str(row.get("fail", 0)), _rate_cell(row, lang),
                     _failure_cell(row, lang)])
    if rows:
        lines += _table(header, rows)
    else:
        lines.append(render(msg("renew.rate.none"), lang))
    lines.append("")

    # ---- 反复失败
    lines.append(render(msg("renew.section.failing", streak=limits.get("min_streak"),
                            low=f"{float(limits.get('low_rate') or 0) * 100:.0f}%",
                            attempts=limits.get("min_attempts")), lang))
    known = [item for item in report.get("failing") or [] if not item["most_likely"]["unknown"]]
    if not known:
        lines.append(render(msg("renew.failing.empty"), lang))
    for index, item in enumerate(known, 1):
        # 连续失败 0 次（最近一次其实成功了、只因窗口成功率低进来）就别写「连续失败 0 次」这种别扭话
        common = {"idx": index, "alias": item["alias_masked"],
                  "platform": _platform_display(item.get("platform") or "", lang),
                  "attempts": item["attempts"], "ok": item["ok"], "fail": item["fail"],
                  "rate": item["rate_text"] + "%"}
        node = msg("renew.failing.item", streak=item["streak"], **common) if item["streak"] else msg("renew.failing.item.rate", **common)
        lines.append(render(node, lang))
        lines.append(render(msg("renew.failing.reason", reason=_reason_label(item["most_likely"]["reason"], lang),
                                evidence=item["most_likely"]["evidence"]), lang))
        message = item["most_likely"]["message"] or "-"
        if lang == "en":
            from .daily_report_text import data_en
            message = data_en(message, limit=100)
        lines.append(render(msg("renew.failing.message", message=message, at=item["most_likely"]["at"] or "-",
                                err=item["most_likely"]["code"] or "-",
                                trigger=item["most_likely"]["trigger"] or "-"), lang))
    lines.append("")

    # ---- 未识别原因单列
    lines.append(render(msg("renew.section.unknown"), lang))
    unknown = [item for item in report.get("failing") or [] if item["most_likely"]["unknown"]]
    if not unknown:
        lines.append(render(msg("renew.unknown.empty"), lang))
    for item in unknown:
        message = item["most_likely"]["message"] or "-"
        if lang == "en":
            from .daily_report_text import data_en
            message = data_en(message, limit=100)
        lines.append(render(msg("renew.unknown.item", alias=item["alias_masked"],
                                platform=_platform_display(item.get("platform") or "", lang),
                                fail=item["fail"], err=item["most_likely"]["code"] or "-",
                                message=message, evidence=item["most_likely"]["evidence"]), lang))
        lines.append(render(msg("renew.failing.unknown"), lang))
    lines.append("")

    # ---- 备注
    notes = report.get("notes") or []
    if notes:
        lines.append(render(msg("renew.section.notes"), lang))
        for kind, value in notes:
            if kind == "clamped":
                node = msg("renew.note.clamped", max=MAX_DAYS, requested=value)
            elif kind == "idle":
                node = msg("renew.note.idle", none=render(msg("renew.rate.none"), lang))
            elif kind == "legacy":
                node = msg("renew.note.legacy", n=value)
            else:
                node = msg("renew.note.nothing")
            lines.append(render(msg("renew.notes.item", note=render(node, lang)), lang))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def headline(report: dict, lang: str = "zh") -> str:
    """一句话结论（CLI / 后续通知与面板标题用）。"""
    totals = report.get("totals") or {}
    if not totals.get("attempts"):
        return render(msg("renew.totals.none"), lang).lstrip("- ")
    rate = _rate_text(totals.get("ok", 0), totals["attempts"])
    head = render(msg("renew.totals.line", attempts=totals["attempts"], ok=totals["ok"], fail=totals["fail"],
                      rate=rate + "%"), lang).lstrip("- ")
    if report.get("failing_count"):
        head += "；" if lang != "en" else "; "
        head += render(msg("renew.totals.failing", failing=report["failing_count"],
                           unknown=report.get("unknown_count", 0)), lang).lstrip("- ")
    return head
