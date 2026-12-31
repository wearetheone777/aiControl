"""签到失败根因归类：把近 N 天没签成的记录归到八类根因之一（单一真源）。

为什么单独做：签到页只有「失败 3 条」、质量报表只分「临时 / 终态 / 需重登 / 未知」——它们回答的是
「这条能不能自动重试」，回答不了「这三天为什么失败这么多」。本模块只回答后者：一条失败记录属于
哪种根因（凭据失效 / 网关 5xx / 限流风控 / 需人工验证 / 平台无接口 / 超时 / 上游异常 / 未识别），
并按根因聚合出条数、占比、涉及账号数、时间跨度与 1–2 条代表样本。只读：不发请求、不写库、不发通知。

口径（本模块自己定义、自己不漂移的一处实现；checkin_tally 的「今天没签成」口径不动）：

  · 统计窗口 = checkin_date 落在近 N 天（含今天）的记录，只数「没签成」的那些；
  · 不进统计的结论码（不算失败，也不该出现在这张表里）：
      ok / already           签上了（含此前已签）；
      cooldown               等自动补跑，还没到定论；
      partial                部分完成（抽奖明细里的历史码），按任务书不算失败；
      inactive / no_entry    平台本期没有签到活动（tally 里同属「平台无签到活动」）；
      dry_run                演练用的假执行，不产生真实结论；
  · unsupported **要进统计**：平台没有这个签到动作，用户点进去会发现没东西可签——这是要被人看见的
    根因（tally 把它算「平台无签到活动」，两处口径的差别就这一条，这里显式说出来）；
  · 认不出的记录一律进 unknown，**不并入任何已知类**（不许「看起来像 401 就当归凭据失效」），
    unknown 的样本与理由一并给出来，好让人去补规则；
  · 占比合计恒为 100.0%（含 unknown；一位小数，余数按最大余数法分配给小数部分最大的那几类），
    没有任何失败时全部为 0.0 并在 notes 里说明，不写「0% 失败率」这种假结论；
  · 样本脱敏：账号别名打码（留首尾、中间抹成 *）、平台原文过 runlog.redact（令牌 / Bearer / JWT 抹成 ***），
    不含凭据文件路径、不含完整账号名。

判据（RULES 表，按顺序判，先命中先生效；每条都给出 evidence 便于核对）：

  1. captcha_required  code 或 message 命中验证码词（captcha / 滑块 / 验证码 / 人机验证 / slider）；
  2. unsupported       result=unsupported，或 code ∈ {unsupported, unimplemented, intl, unsupported_host,
                       channel_unsupported}，或 message 命中「没有签到接口 / 不支持签到 / not implemented」；
  3. credential_expired result=no_session，或 code ∈ AUTH_CODES（401 / unauthorized / invalid_token /
                       revoked / expired / no_credential / login_required / token_expired），或 message 命中
                       「401 / token 过期 / 令牌失效 / 登录失效 / 请先登录 / unauthorized / revoked」；
  4. rate_limited      code=429 或风控业务码（200109 / 200114 / 710010702），或 message 命中
                       「429 / too many requests / rate limit / 限流 / 请求过于频繁 / 风控 / 异常调用」；
  5. gateway_5xx       code ∈ {502,503,504} 或 message 命中「502 Bad Gateway / 503 Service Unavailable /
                       504 Gateway Timeout」——**504 归这里而不是 timeout**（平台网关自己判了超时）；
  6. timeout           code ∈ {timeout, connect_timeout, read_timeout} 或 message 命中「timeout / timed out /
                       超时 / ETIMEDOUT / deadline exceeded / 无回应」；
  7. upstream_error    其它 5xx（500 / 501 / 505 …）与「连接被拒 / 连接重置 / 调用异常 / 结果未知」这类
                       非 5xx 的异常码；
  8. unknown           以上都不命中。

  这条记录自己的 result / code / message 先判；判不出来才看 detail.attempts_log 里逐次尝试的原文
  （老记录最后一次尝试的 message 可能只有一句「签到失败」，真正的原因留在 attempts_log 里）。
"""
from __future__ import annotations

import re
from datetime import date, timedelta

from .. import config, db
from . import result_state

# ──────────────────────────────────────────────────────────── 八类根因（顺序 = 面板展示顺序）
REASON_CREDENTIAL_EXPIRED = "credential_expired"
REASON_GATEWAY_5XX = "gateway_5xx"
REASON_RATE_LIMITED = "rate_limited"
REASON_CAPTCHA_REQUIRED = "captcha_required"
REASON_UNSUPPORTED = "unsupported"
REASON_TIMEOUT = "timeout"
REASON_UPSTREAM_ERROR = "upstream_error"
REASON_UNKNOWN = "unknown"

#: 面板 / 导出的固定顺序：越靠前越「该先去处理」，unknown 永远排最后
REASONS = (REASON_CREDENTIAL_EXPIRED, REASON_CAPTCHA_REQUIRED, REASON_RATE_LIMITED, REASON_TIMEOUT,
           REASON_GATEWAY_5XX, REASON_UPSTREAM_ERROR, REASON_UNSUPPORTED, REASON_UNKNOWN)

REASON_LABELS = {
    REASON_CREDENTIAL_EXPIRED: "凭据失效",
    REASON_GATEWAY_5XX: "网关 5xx",
    REASON_RATE_LIMITED: "限流 / 风控",
    REASON_CAPTCHA_REQUIRED: "需人工验证",
    REASON_UNSUPPORTED: "平台无接口",
    REASON_TIMEOUT: "超时",
    REASON_UPSTREAM_ERROR: "上游异常",
    REASON_UNKNOWN: "未识别",
}

DEFAULT_DAYS = 7
MAX_DAYS = 30
MIN_DAYS = 1
MESSAGE_LIMIT = 180          # 样本里的平台原文摘要长度
SAMPLE_LIMIT = 2             # 每个根因给 1–2 条代表样本

#: 一句话口径（接口与面板直接展示，别在两处各写一遍）
DEFINITION = ("近 N 天「没签成」的签到记录按根因归类：凭据失效 / 需人工验证 / 限流风控 / 超时 / 网关 5xx / "
              "上游异常 / 平台无接口 / 未识别；占比合计 100%，未识别的记录单列、不并入任何已知类")

#: 不进统计的结论码：签上了、还没定论、不算失败、平台本期没活动、演练
EXCLUDED_RESULTS = frozenset((*result_state.DONE_RESULTS, "cooldown", "partial", "dry_run", "inactive", "no_entry", "skipped"))

# ──────────────────────────────────────────────────────────── 判据表（唯一的分类实现）
#: 鉴权 / 凭据失效的 code（凭据类 code 出现在「需重新登录」这条链路上，见 checkin_history.RELOGIN_*）
AUTH_CODES = frozenset({
    "401", "403", "unauthorized", "forbidden", "invalid_token", "invalid_grant", "token_expired",
    "access_token_expired", "refresh_token_expired", "expired", "revoked", "login_required",
    "not_logged_in", "no_credential", "auth_failed", "auth_refreshed", "session_expired",
    "200001", "200003", "4011", "12153",
})
#: 平台把这个账号判定成异常调用 / 风控（不是限流码但同样属于「平台不让做」）
RISK_CODES = frozenset({"200109", "200114", "710010702"})
RATE_CODES = frozenset({"429", "too_many_requests", "rate_limited", "rate_limit"})
GATEWAY_CODES = frozenset({"502", "503", "504", "bad_gateway", "service_unavailable", "gateway_timeout"})
TIMEOUT_CODES = frozenset({"timeout", "timed_out", "read_timeout", "connect_timeout", "etimedout",
                           "deadline_exceeded", "browser_page_timeout"})
UNSUPPORTED_CODES = frozenset({"unsupported", "unimplemented", "intl", "unsupported_host", "channel_unsupported"})
#: 上游异常：非 5xx 但确实是「这一下没通」的码（连接被拒 / 连接重置 / 通用异常 / 写结果未知）
UPSTREAM_CODES = frozenset({"500", "501", "505", "exception", "error", "network", "connect_error",
                            "connection_reset", "connection_refused", "write_result_unknown", "upstream_error"})

CAPTCHA_WORDS = ("captcha", "滑块", "验证码", "人机验证", "图形验证", "slider", "aliyun_slider")
UNSUPPORTED_WORDS = ("没有签到接口", "不支持签到", "无签到活动", "not implemented", "unimplemented",
                     "no checkin api", "没有这个动作")
AUTH_WORDS = ("401", "403", "unauthorized", "token 过期", "token过期", "令牌过期", "令牌失效", "令牌无效",
              "登录失效", "登录过期", "登录已过期", "请先登录", "未登录", "凭据失效", "凭据已失效",
              "session has been revoked", "reauthenticate", "re-authenticate", "invalid token")
RATE_WORDS = ("429", "too many requests", "rate limit", "限流", "请求过于频繁", "风控", "异常调用",
              "被临时限制", "账号已临时限制")
GATEWAY_WORDS = ("502 bad gateway", "503 service unavailable", "504 gateway timeout", "bad gateway",
                 "service unavailable", "gateway timeout", "网关 502", "网关502")
TIMEOUT_WORDS = ("timeout", "timed out", "超时", "etimedout", "deadline exceeded", "无回应")
UPSTREAM_WORDS = ("500 internal server error", "internal server error", "连接被拒绝", "连接被拒", "连接重置",
                  "connection reset", "connection refused", "调用异常", "结果未知", "服务暂时不可用")

#: 五位数以上的平台业务码不按 HTTP 状态看（200109 是风控码，不是「200 OK」）
_HTTP_STATUS = re.compile(r"(?<!\d)([1-5]\d\d)(?!\d)")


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


def is_failure(result) -> bool:
    """这条记录算不算「没签成」：签上了 / 等补跑 / 部分完成 / 平台本期无活动 / 演练都不算。"""
    text = str(result or "")
    if not text:
        return False
    return text not in EXCLUDED_RESULTS


def _clip(text, limit: int = MESSAGE_LIMIT) -> str:
    """平台原文摘要：空白压平 + 截断（完整原文仍在记录详情里）。"""
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _attempts_text(detail) -> str:
    """detail.attempts_log 里逐次尝试的原文（只在这条记录自己判不出来时才用）。"""
    if not isinstance(detail, dict):
        return ""
    log = detail.get("attempts_log")
    if not isinstance(log, list):
        return ""
    parts = []
    for entry in log[-6:]:
        if not isinstance(entry, dict):
            continue
        parts.append(f"{entry.get('result') or ''} {entry.get('code') or ''} {entry.get('message') or ''}")
    return " ".join(parts)


def _hit(words, hay: str) -> str:
    """命中的关键词（没有返回空串）：evidence 里要能看出是哪条判据生效。"""
    for word in words:
        if word and word in hay:
            return word
    return ""


def _http_status_in(hay: str, wanted) -> str:
    """message / code 里出现的 HTTP 状态码（只认独立的 3 位数，不把 200109 当成 200）。"""
    for status in _HTTP_STATUS.findall(hay):
        if status in wanted:
            return status
    return ""


def _classify_one(result: str, code: str, message: str) -> tuple[str, str]:
    """一条记录自己的字段 → （根因, 判据）。按 RULES 的顺序判，先命中先生效。"""
    code_l = str(code or "").strip().lower()
    msg_l = " ".join(str(message or "").lower().split())
    hay = f"{result} {code_l} {msg_l}"

    # 1) 需人工验证：阿里云滑块 / 图形验证码，重试一万次也过不去
    word = _hit(CAPTCHA_WORDS, hay)
    if word or "captcha" in code_l:
        return REASON_CAPTCHA_REQUIRED, f"code={code_l}" if "captcha" in code_l else f"message~{word}"
    # 2) 平台无接口：结论码就是 unsupported 时最确定
    if result == "unsupported" or code_l in UNSUPPORTED_CODES:
        return REASON_UNSUPPORTED, f"result={result}" if result == "unsupported" else f"code={code_l}"
    word = _hit(UNSUPPORTED_WORDS, hay)
    if word:
        return REASON_UNSUPPORTED, f"message~{word}"
    # 3) 凭据失效：结论码 no_session 最确定，其次是 401 / 令牌过期一类
    if result == "no_session":
        return REASON_CREDENTIAL_EXPIRED, "result=no_session"
    if code_l in AUTH_CODES:
        return REASON_CREDENTIAL_EXPIRED, f"code={code_l}"
    status = _http_status_in(hay, ("401", "403"))
    if status:
        return REASON_CREDENTIAL_EXPIRED, f"http={status}"
    word = _hit(AUTH_WORDS, hay)
    if word:
        return REASON_CREDENTIAL_EXPIRED, f"message~{word}"
    # 4) 限流 / 风控：429 与平台风控业务码
    if code_l in RATE_CODES:
        return REASON_RATE_LIMITED, f"code={code_l}"
    if code_l in RISK_CODES:
        return REASON_RATE_LIMITED, f"risk_code={code_l}"
    status = _http_status_in(hay, ("429",))
    if status:
        return REASON_RATE_LIMITED, f"http={status}"
    word = _hit(RATE_WORDS, hay)
    if word:
        return REASON_RATE_LIMITED, f"message~{word}"
    # 5) 网关 5xx：502 / 503 / 504（504 也归这里，不归 timeout）
    if code_l in GATEWAY_CODES:
        return REASON_GATEWAY_5XX, f"code={code_l}"
    status = _http_status_in(hay, ("502", "503", "504"))
    if status:
        return REASON_GATEWAY_5XX, f"http={status}"
    word = _hit(GATEWAY_WORDS, hay)
    if word:
        return REASON_GATEWAY_5XX, f"message~{word}"
    # 6) 超时
    if code_l in TIMEOUT_CODES:
        return REASON_TIMEOUT, f"code={code_l}"
    word = _hit(TIMEOUT_WORDS, hay)
    if word:
        return REASON_TIMEOUT, f"message~{word}"
    # 7) 上游异常：其它 5xx 与非 5xx 的连接 / 接口异常
    if code_l in UPSTREAM_CODES:
        return REASON_UPSTREAM_ERROR, f"code={code_l}"
    status = _http_status_in(hay, ("500", "501", "505", "506", "507", "508", "510", "511"))
    if status:
        return REASON_UPSTREAM_ERROR, f"http={status}"
    word = _hit(UPSTREAM_WORDS, hay)
    if word:
        return REASON_UPSTREAM_ERROR, f"message~{word}"
    # 8) 认不出：不许「就近归类」，一律 unknown
    return REASON_UNKNOWN, "no_rule_matched"


def classify(result, code="", message="", detail=None) -> dict:
    """一条记录 → {reason, evidence, source, reason_label}。

    source 说明判据来自哪里：record（这条记录自己的 result / code / message）或 attempts_log
    （自己的字段判不出来，才去看逐次尝试的原文）。两条路都认不出 → unknown。
    """
    result = str(result or "")
    code = str(code or "")
    message = str(message or "")
    reason, evidence = _classify_one(result, code, message)
    if reason != REASON_UNKNOWN:
        return {"reason": reason, "evidence": evidence, "source": "record",
                "reason_label": REASON_LABELS[reason]}
    log_text = _attempts_text(detail)
    if log_text:
        reason, evidence = _classify_one("", "", log_text)
        if reason != REASON_UNKNOWN:
            return {"reason": reason, "evidence": evidence, "source": "attempts_log",
                    "reason_label": REASON_LABELS[reason]}
    return {"reason": REASON_UNKNOWN, "evidence": "no_rule_matched", "source": "record",
            "reason_label": REASON_LABELS[REASON_UNKNOWN]}


def reason_of(result, code="", message="", detail=None) -> str:
    """只要根因 key 时的简写（导出 / 报表里按类取数用）。"""
    return classify(result, code, message, detail)["reason"]


def mask_alias(alias) -> str:
    """账号别名打码：留首尾各一个字，中间抹成 *（与 data_export._mask_alias 同一套规则）。

    样本会被贴到群里、发给客服，账号名一露就是身份信息；留首尾是为了还能认出是哪个号、
    又拼不回全名：「测试号」→「测*号」，2 个字 →「甲*」，1 个字 →「*」，空 → 空串。
    """
    text = str(alias or "").strip()
    if not text:
        return ""
    if len(text) <= 1:
        return "*"
    if len(text) == 2:
        return text[0] + "*"
    return text[0] + "*" * (len(text) - 2) + text[-1]


def _redact(text) -> str:
    """平台原文过一遍运行日志同一套脱敏（令牌 / Bearer / JWT 抹成 ***）。"""
    from . import runlog
    return runlog.redact(str(text or ""))


def _share_pcts(counts: dict[str, int]) -> dict[str, float]:
    """占比（百分数，一位小数）：合计恒为 100.0，余数按最大余数法分给小数部分最大的那几类。

    为什么不用「各自四舍五入」：三类各 1/3 时四舍五入是 33.3+33.3+33.3=99.9，面板上看着像丢了 0.1%。
    没有失败（合计 0）时全部 0.0——不编比例。
    """
    total = sum(int(v or 0) for v in counts.values())
    if total <= 0:
        return {key: 0.0 for key in counts}
    tenths = {key: int(counts[key]) * 1000 / total for key in counts}       # 精确到 0.1% 的浮点值
    floors = {key: int(tenths[key]) for key in counts}
    left = 1000 - sum(floors.values())
    order = sorted(counts, key=lambda k: (-(tenths[k] - floors[k]), REASONS.index(k) if k in REASONS else 99))
    for key in order[:max(0, left)]:
        floors[key] += 1
    return {key: round(value / 10, 1) for key, value in floors.items()}


def _collect(start_day: str, end_day: str, account_id=None) -> dict:
    """窗口内的失败记录 → 按根因聚合（report / 导出共用这一份实现）。"""
    sql = ("SELECT r.account_id, r.checkin_date, r.result, r.code, r.detail_json, r.finished_at, r.started_at, "
           "COALESCE(a.alias, '') AS alias, COALESCE(a.platform, '') AS platform "
           "FROM checkin_records r LEFT JOIN accounts a ON a.id = r.account_id "
           "WHERE r.checkin_date >= ? AND r.checkin_date <= ?")
    params: list = [start_day, end_day]
    if account_id is not None:
        sql += " AND r.account_id = ?"
        params.append(int(account_id))
    rows = db.all(sql + " ORDER BY r.checkin_date DESC, r.id DESC", tuple(params))

    buckets = {reason: {"count": 0, "accounts": set(), "first_at": "", "last_at": "", "samples": [],
                        "evidence": {}} for reason in REASONS}
    records_total = 0
    failures = 0
    for row in rows:
        records_total += 1
        result = str(row["result"] or "")
        if not is_failure(result):
            continue
        detail = db.loads(row["detail_json"], {})
        detail = detail if isinstance(detail, dict) else {}
        # 平台原文：message 在 detail 里（签到落库时写入），回落到平台原始 error 字段
        message = (detail.get("message") or detail.get("platform_error_description")
                   or detail.get("platform_error") or "")
        verdict = classify(result, row["code"], message, detail)
        bucket = buckets[verdict["reason"]]
        bucket["count"] += 1
        failures += 1
        bucket["accounts"].add(int(row["account_id"]))
        at = str(row["finished_at"] or row["started_at"] or "")
        if at:
            bucket["first_at"] = min(bucket["first_at"], at) if bucket["first_at"] else at
            bucket["last_at"] = max(bucket["last_at"], at) if bucket["last_at"] else at
        bucket["evidence"][verdict["evidence"]] = bucket["evidence"].get(verdict["evidence"], 0) + 1
        if len(bucket["samples"]) < SAMPLE_LIMIT:
            bucket["samples"].append({
                "account_id": int(row["account_id"]),
                "alias": mask_alias(row["alias"]) or "",       # 打码：不给完整账号名
                "platform": str(row["platform"] or ""),
                "checkin_date": str(row["checkin_date"] or ""),
                "result": result,
                "code": str(row["code"] or ""),
                "at": at,
                # 平台原文摘要，过 runlog.redact：令牌 / Bearer / JWT 一律 ***
                "message": _clip(_redact(message)),
                "evidence": verdict["evidence"],
            })

    shares = _share_pcts({reason: buckets[reason]["count"] for reason in REASONS})
    items = []
    for reason in REASONS:
        bucket = buckets[reason]
        items.append({
            "reason": reason,
            "label": REASON_LABELS[reason],
            "count": bucket["count"],
            "share_pct": shares[reason],
            "accounts": len(bucket["accounts"]),
            "first_at": bucket["first_at"],
            "last_at": bucket["last_at"],
            # 哪条判据命中了多少条：规则改坏时一眼能看出来
            "evidence": dict(sorted(bucket["evidence"].items(), key=lambda kv: (-kv[1], kv[0]))),
            "samples": bucket["samples"],
        })
    return {"records_total": records_total, "total": failures,
            "accounts": len(set().union(*[buckets[r]["accounts"] for r in REASONS]) if failures else set()),
            "reasons": items}


def report(days=None) -> dict:
    """近 N 天失败根因聚合（只读）：?days=7|14|30（1–30，超过 30 截断并写进 notes）。"""
    span, requested, clamped = _span(days)
    today = config.today()
    first = today - timedelta(days=span - 1)
    out = _collect(first.isoformat(), today.isoformat())
    notes = []
    if clamped:
        notes.append(f"只统计最近 {MAX_DAYS} 天（请求 {requested} 天）")
    if not out["total"]:
        notes.append("窗口内没有失败的签到记录：八类根因全部为 0，占比不计算（显示 0.0%）")
    return {
        "days": span,
        "requested_days": requested,
        "days_clamped": clamped,
        "today": today.isoformat(),
        "window": {"from": first.isoformat(), "to": today.isoformat()},
        "definition": DEFINITION,
        "reasons_order": list(REASONS),
        "labels": dict(REASON_LABELS),
        "records_total": out["records_total"],
        "total": out["total"],
        "accounts": out["accounts"],
        "reasons": out["reasons"],
        "unknown_count": next((item["count"] for item in out["reasons"] if item["reason"] == REASON_UNKNOWN), 0),
        "notes": notes,
    }


def report_range(start=None, end=None, account_id=None) -> dict:
    """按日期区间聚合（导出用）：不给范围按近 30 天；区间不合法抛 ValueError。"""
    def parse(value, name):
        if value is None or str(value).strip() == "":
            return None
        try:
            return date.fromisoformat(str(value).strip()[:10])
        except ValueError:
            raise ValueError(f"{name} 必须是 YYYY-MM-DD") from None

    start_day, end_day = parse(start, "start"), parse(end, "end")
    end_day = end_day or config.today()
    start_day = start_day or (end_day - timedelta(days=MAX_DAYS - 1))
    if start_day > end_day:
        raise ValueError("start 不能晚于 end")
    span = (end_day - start_day).days + 1
    notes = []
    if span > MAX_DAYS:
        notes.append(f"只统计最近 {MAX_DAYS} 天（请求 {span} 天）")
        start_day = end_day - timedelta(days=MAX_DAYS - 1)
    out = _collect(start_day.isoformat(), end_day.isoformat(), account_id)
    if not out["total"]:
        notes.append("区间内没有失败的签到记录")
    return {"window": {"from": start_day.isoformat(), "to": end_day.isoformat()},
            "definition": DEFINITION, **out, "notes": notes}
