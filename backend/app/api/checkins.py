"""签到、积分流水、过期 API。"""
from __future__ import annotations

import json
import threading
import time

from .. import db
from ..serialize import checkin as checkin_json, ledger as ledger_json
from ..services import checkin_retry
from ..services import checkin_service as cs
from ..services import credit_composition, credit_service as credit_service
from ..services import expiry_forecast
from starlette.responses import Response, StreamingResponse

from ..services import auth
from ..services import audit_items
from ..services import checkin_board
from ..services import checkin_failure_reason
from ..services import checkin_history as checkin_history_service
from ..services import checkin_quality
from ..services import export_service
from ..services import result_state
from ..services import runlog
from ..web import ApiError, endpoint, query_int, query_limit, query_offset, request_owner

MAX_STREAM_IDS = 200           # 批量签到一次最多选多少个账号
# 批量结果里的「成功」只认这两个：adapters.base.OK_RESULTS 还含 inactive（平台本期没有签到活动），
# 那是「已了结」不是「签上了」——直接拿它数成功，会把「没有签到活动」的账号报成签到成功。
SUCCESS_RESULTS = ("ok", "already")
EXPIRE_CHECK_INTERVAL = 60.0   # 过期检查（可能发通知）的两次触发最短间隔（秒）
_expire_lock = threading.Lock()
_expire_last = 0.0             # 上次触发时刻（time.monotonic）；0 表示还没触发过


def _claim_expire_check_slot() -> None:
    global _expire_last
    now = time.monotonic()
    with _expire_lock:
        if _expire_last and now - _expire_last < EXPIRE_CHECK_INTERVAL:
            raise ApiError(429, f"过期检查 {int(EXPIRE_CHECK_INTERVAL)} 秒内只能触发一次，请稍后再试")
        _expire_last = now


@endpoint("/api/checkins")
def list_checkins(request, body: dict):
    account_id = query_int(request, "account_id")
    limit = query_limit(request, 500, 500)
    offset = query_offset(request)
    # F132 补：可选 ?date=YYYY-MM-DD 只取某天；不带 date 时行为与原来完全一致（默认最近 500 条）
    date_value = (request.query_params.get("date") or "").strip()
    if date_value:
        try:
            checkin_board.parse_day(date_value)
        except ValueError as e:
            raise ApiError(422, str(e)) from None
    only_date = date_value or None
    rows = db.all("SELECT * FROM checkin_records WHERE (? IS NULL OR checkin_date = ?) "
                  "AND (? IS NULL OR account_id = ?) "
                  "ORDER BY checkin_date DESC, id DESC LIMIT ? OFFSET ?",
                  (only_date, only_date, account_id, account_id, limit, offset))
    return [checkin_json(r) for r in rows]


@endpoint("/api/checkins/daily")
def checkins_daily(request, body: dict):
    """F132 每日签到状态面板：?date=YYYY-MM-DD（缺省今天）→ 概览 + 逐账号明细 + 最近 7 天日期条。

    只读聚合 checkin_records / accounts / point_ledgers，不改写任何记录；逐账号带账号名、平台、
    状态（成功 / 已签 / 未成功 / 无活动 / 未参与）、通道、积分变化、失败原因与错误码、尝试次数、连签与时间。
    """
    day = (request.query_params.get("date") or "").strip() or None
    try:
        return checkin_board.board(day)
    except ValueError as e:
        raise ApiError(422, str(e)) from None


@endpoint("/api/checkins/history")
def checkin_history(request, body: dict):
    """账号签到历史（账号详情的「签到历史」区）：?account_id=N&days=14（1–90，默认 14）。

    逐日一条（含没跑签到的日子）：日期、结论（成功 / 已领取 / 失败 / 无活动 / 未执行）、获得积分、
    失败分类（临时失败 / 终态失败 / 需重新登录 / 未知）、平台原文摘要、是否重试过。
    口径与 /api/checkins/daily 同源（复用同一个日结论构造），同一账号同一天两页不会出现两种结论。
    """
    account_id = query_int(request, "account_id")
    if account_id is None:
        raise ApiError(422, "account_id 必填")
    days = query_int(request, "days", checkin_history_service.DEFAULT_DAYS)
    out = checkin_history_service.history(account_id, days)
    if out is None:
        raise ApiError(404, "账号不存在")
    return out


def _batch_counts(results: list[dict]) -> dict:
    """批量签到结果分类计数：成功只算 ok / already，无活动与失败分开数。

    为什么要和 adapters.base.OK_RESULTS 区分开（2026-12-28 校对 checkin_records 字段时发现）：
    OK_RESULTS 里还有 inactive（平台本期没有签到活动），用它数「成功」会让「签到完成：成功 N/M」
    把没有签到活动的账号算成签上了，与签到页「成功 / 已签 / 无活动 / 未成功」的五态互相矛盾。
    无活动既不是成功也不是失败，按签到页同口径单列，别让统计口径漂移。
    """
    counts = {"success": 0, "already": 0, "skipped": 0, "no_activity": 0, "failed": 0}
    for item in results:
        result = str(item.get("result") or "")
        if result == "ok":
            counts["success"] += 1
        elif result == "already":
            counts["already"] += 1
        elif result == "skipped":
            counts["skipped"] += 1
        elif result in checkin_board.NO_ACTIVITY_RESULTS:
            counts["no_activity"] += 1
        else:
            counts["failed"] += 1
    return counts


def _batch_message(counts: dict, total: int) -> str:
    """一句结论：成功 N/M，后面只在真有时补「已签 / 无活动 / 失败」。"""
    message = f"签到完成：成功{counts['success']}/{total}"
    extra = [piece for piece, value in ((f"已签 {counts['already']}", counts["already"]),
                                        (f"无活动 {counts['no_activity']}", counts["no_activity"]),
                                        (f"跳过 {counts.get('skipped', 0)}", counts.get("skipped", 0)),
                                        (f"失败 {counts['failed']}", counts["failed"])) if value]
    return f"{message}（{' · '.join(extra)}）" if extra else message


@endpoint("/api/checkins/quality")
def checkins_quality(request, body: dict):
    """签到质量报表：?days=7（1–30，超过 30 截断并在 notes 里说明）&platform=&group_by=account。

    按平台聚合近 N 天的成功率（成功+已领取 / 可判定结果的记录）、失败分类分布
    （临时 / 终态 / 需重登 / 未知）、平均耗时与 P95、重试占比，并与紧邻的上一周期对比差值。
    样本为 0 时比率一律 null + no_data=true（不写 0%）；无活动与未知值不计入分母。
    """
    days = query_int(request, "days")
    platform = (request.query_params.get("platform") or "").strip() or None
    group_by = (request.query_params.get("group_by") or "").strip() or None
    try:
        return checkin_quality.report(days=days, platform=platform, group_by=group_by)
    except ValueError as e:
        raise ApiError(422, str(e)) from None


@endpoint("/api/checkins/failures")
def checkins_failures(request, body: dict):
    """签到失败根因：?days=7（1–30，超过 30 截断并在 notes 里说明）。

    把近 N 天「没签成」的记录归到八类根因之一（凭据失效 / 需人工验证 / 限流风控 / 超时 / 网关 5xx /
    上游异常 / 平台无接口 / 未识别），每类给条数、占比、涉及账号数、最早 / 最近时间与 1–2 条代表样本。
    归因规则只有一处实现：services/checkin_failure_reason.py 的 RULES；认不出的记录一律进 unknown，
    不并入任何已知类。占比合计 100%（含 unknown）。样本里的账号别名已打码、平台原文已脱敏。
    """
    days = query_int(request, "days")
    try:
        return checkin_failure_reason.report(days=days)
    except ValueError as e:
        raise ApiError(422, str(e)) from None

@endpoint("/api/checkins/run", methods=("POST",))
def run_checkins(request, body: dict):
    account_id = query_int(request, "account_id")
    ids = [r["id"] for r in db.all(
        "SELECT id FROM accounts WHERE status = 'active' AND (? IS NULL OR id = ?) ORDER BY id",
        (account_id, account_id))]
    results = []
    for index, account_id in enumerate(ids):
        cs.jitter(index, len(ids))
        try:
            results.append(cs.run_checkin(account_id, wait_budget=checkin_retry.inline_wait_budget()))
        except Exception as e:      # 单个账号异常不再拖垮整批：记成失败项，继续后面的账号
            row = db.one("SELECT alias, platform FROM accounts WHERE id = ?", (account_id,))
            results.append({"account_id": account_id, "alias": row["alias"] if row else "",
                            "platform": row["platform"] if row else "", "result": "failed",
                            "message": runlog.redact(f"{type(e).__name__}: {e}")})
    counts = _batch_counts(results)
    return {"ok": counts["success"] > 0, "message": _batch_message(counts, len(results)),
            "data": results, **counts}


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


def _stream_events(queue: list[dict], owner_id: int | None, write_owner: int | None):
    """逐个账号签到、逐条推送的生成器（SSE 文本）。客户端断开时 Starlette 会把它关掉：
    手上的账号跑完就不往下走，没轮到的不执行。

    它在线程池里逐段执行，请求时的 owner 作用域到不了这里，所以每段执行前各自重新绑定一次
    （否则 multi 模式下签到记录会落到 owner_id=0）；with 不能跨 yield 持有——下一段可能换线程，上下文是新的。
    """
    def scoped(fn):
        with db.owner_scope(owner_id, write_owner=write_owner):
            return fn()

    total = len(queue)
    yield _sse({"type": "start", "total": total,
                "queue": [{"id": q["id"], "alias": q["alias"], "platform": q["platform"]} for q in queue]})
    ok = 0
    for index, item in enumerate(queue):
        if item["missing"]:
            result = {"ok": False, "result": "failed", "message": "账号不存在"}
        else:
            scoped(lambda: cs.jitter(index, total))
            yield _sse({"type": "running", "index": index, "id": item["id"]})
            try:
                budget = checkin_retry.inline_wait_budget()
                r = scoped(lambda: cs.run_checkin(item["id"], wait_budget=budget))
                state = result_state.describe(r.get("result"), r.get("code", ""), r.get("retry_after", 0),
                                              checkin_after=r.get("checkin_after"))
                result = {"ok": r.get("result") in SUCCESS_RESULTS, "result": r.get("result"),
                          "gained_points": r.get("gained_points", 0), "message": r.get("message", ""),
                          "state": state["state"], "state_kind": state["kind"], "state_text": state["text"],
                          "retry_at": state["retry_at"]}
            except Exception as e:          # 单个账号出错不影响后面的账号
                result = {"ok": False, "result": "failed", "message": runlog.redact(f"{type(e).__name__}: {e}")}
        if "state" not in result:              # 账号不存在 / 执行抛错：同样按七态给一个失败徽标
            state = result_state.describe(result["result"], "", 0)
            result = {**result, "state": state["state"], "state_kind": state["kind"],
                      "state_text": state["text"], "retry_at": state["retry_at"]}
        ok += 1 if result["ok"] else 0
        yield _sse({"type": "result", "index": index, "total": total, "id": item["id"], **result})
    yield _sse({"type": "done", "total": total, "ok": ok})


@endpoint("/api/checkins/run-stream", methods=("POST",))
def run_checkins_stream(request, body: dict):
    """F12 批量签到的实时进度：每完成一个账号推一条（SSE），面板不用等全部跑完才看到结果。

    body 的 ids 省略时 = 当前全部启用的账号。看不到的 / 已删除的 id 不执行，但照常推一条「账号不存在」，
    让总数和勾选数对得上。
    """
    raw_ids = body.get("ids")
    if raw_ids is None:
        ids = [r["id"] for r in db.all("SELECT id FROM accounts WHERE status = 'active' ORDER BY id")]
    elif isinstance(raw_ids, list) and raw_ids:
        if len(raw_ids) > MAX_STREAM_IDS:
            raise ApiError(422, f"ids 最多 {MAX_STREAM_IDS} 个")
        ids = []
        for value in raw_ids:
            # bool 是 int 的子类、float 会被 int() 静默截断：都拒绝，只收真正的整数
            if isinstance(value, bool) or not isinstance(value, int):
                raise ApiError(422, "ids 里只能有整数")
            ids.append(value)
    else:
        raise ApiError(422, "ids 必须是非空数组")
    ids = list(dict.fromkeys(ids))          # 勾选里重复的只跑一次
    queue = []
    for account_id in ids:
        row = db.one("SELECT id, alias, platform FROM accounts WHERE id = ? AND status != 'deleted'", (account_id,))
        queue.append({"id": account_id, "alias": row["alias"] if row else "",
                      "platform": row["platform"] if row else "", "missing": row is None})
    return StreamingResponse(_stream_events(queue, *request_owner(request)), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@endpoint("/api/credits/ledger")
def list_ledger(request, body: dict):
    account_id = query_int(request, "account_id")
    limit = query_limit(request, 500, 500)
    offset = query_offset(request)
    rows = db.all("SELECT * FROM point_ledgers WHERE (? IS NULL OR account_id = ?) "
                  "ORDER BY id DESC LIMIT ? OFFSET ?", (account_id, account_id, limit, offset))
    return [ledger_json(r) for r in rows]


def _csv_response(text: str, filename: str) -> Response:
    return Response(text, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@endpoint("/api/credits/ledger.csv")
def ledger_csv(request, body: dict):
    """积分流水 CSV：?account_id=&days=（最近 N 天）。不含任何凭据。"""
    account_id = query_int(request, "account_id")
    days = query_int(request, "days")
    text = export_service.ledger_csv(account_id, days)
    return _csv_response(text, export_service.filename("ledger"))


@endpoint("/api/checkins.csv")
def checkins_csv(request, body: dict):
    """签到记录 CSV：?account_id=&days=。"""
    account_id = query_int(request, "account_id")
    days = query_int(request, "days")
    text = export_service.checkins_csv(account_id, days)
    return _csv_response(text, export_service.filename("checkins"))


@endpoint("/api/credits/expiries")
def list_expiries(request, body: dict):
    # 对外只暴露平台显示名（与前端约定一致）
    return [{"id": e["id"], "account_id": e["account_id"], "platform": e["platform_name"],
             "alias": e["alias"], "points": e["points"], "expire_at": e["expire_at"],
             "days_left": e["days_left"], "level": e["level"], "estimated": e["estimated"],
             "notified_flags": e["notified_flags"], "status": e["status"],
             "precise": bool(e.get("precise")), "label": e.get("label") or ""}
            for e in cs.expiry_list()]


@endpoint("/api/credits/trend")
def credits_trend(request, body: dict):
    """余额趋势：?account_id=（不传是全部账号合计）&days=7|14|30。"""
    account_id = query_int(request, "account_id")
    days = query_int(request, "days") or 30
    return credit_service.trend(account_id, days)


@endpoint("/api/credits/hourly")
def credits_hourly(request, body: dict):
    """积分中心「一天以内」按小时分桶（F133）：?date=YYYY-MM-DD（缺省今天）&account_id=。

    返回该日 0–23 时每小时一个桶（获得 / 消耗 / 笔数 / 签到得分与笔数），空的时段补 0；
    7 天 / 30 天等更长的范围仍走 /api/credits/trend 的按天口径，两者互不影响。
    """
    account_id = query_int(request, "account_id")
    day = (request.query_params.get("date") or "").strip() or None
    if day:
        try:
            day = checkin_board.parse_day(day).isoformat()
        except ValueError as e:
            raise ApiError(422, str(e)) from None
    return credit_service.hourly(day, account_id)


@endpoint("/api/credits/daily-audit")
def credits_daily_audit(request, body: dict):
    """每日账目自检（只读）：本地流水净额 vs 平台余额变化，差额超阈值报出。?date=YYYY-MM-DD&account_id=&threshold="""
    day = (request.query_params.get("date") or "").strip() or None
    if day:
        try:
            day = checkin_board.parse_day(day).isoformat()
        except ValueError as e:
            raise ApiError(422, str(e)) from None
    account_id = query_int(request, "account_id")
    raw_threshold = (request.query_params.get("threshold") or "").strip()
    threshold = None
    if raw_threshold:
        try:
            threshold = float(raw_threshold)
        except ValueError:
            raise ApiError(422, "threshold 必须是数字") from None
    return credit_service.daily_audit(day, account_id, threshold)


@endpoint("/api/credits/audit-items")
def credits_audit_items(request, body: dict):
    """每日账目自检升级版：给可逐条查看的异常清单（不是只回一句「有异常」）。

    参数：?date=YYYY-MM-DD（单日）或 ?from=&to=（区间，最多 31 天）、?account_id=、
    ?threshold=、?kind=late_reward_pending（可重复，按问题类型过滤）。
    每条带：账号 / 日期 / 问题类型 / 差额 / 平台原文摘要 / 建议动作 / 最近一次重算摘要。
    """
    day = (request.query_params.get("date") or "").strip() or None
    day_from = (request.query_params.get("from") or "").strip() or None
    day_to = (request.query_params.get("to") or "").strip() or None
    try:
        if day:
            day = checkin_board.parse_day(day).isoformat()
            day_from = day_from or day
            day_to = day_to or day
        elif day_from:
            day_from = checkin_board.parse_day(day_from).isoformat()
            day_to = checkin_board.parse_day(day_to).isoformat() if day_to else day_from
        else:
            day_from = day_to = credit_service._today()
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    account_id = query_int(request, "account_id")
    raw_threshold = (request.query_params.get("threshold") or "").strip()
    threshold = None
    if raw_threshold:
        try:
            threshold = float(raw_threshold)
        except ValueError:
            raise ApiError(422, "threshold 必须是数字") from None
    kinds = [k.strip() for k in request.query_params.getlist("kind") if k.strip()] or None
    try:
        return audit_items.collect(day_from, day_to, account_id, threshold, kinds)
    except ValueError as e:
        raise ApiError(422, str(e)) from None


@endpoint("/api/credits/audit-items/recalc", methods=("POST",))
def credits_audit_recalc(request, body: dict):
    """对单条异常做一次幂等重算：?item_id=kind@account@YYYY-MM-DD（或 body.item_id）。

    结果里 result ∈ resolved / already_done / noop / unresolved / needs_review / unknown / error，
    changed 表示结论是否真的变了（第二次执行必然 changed=false、resolved=true）；
    每次重算都写一条 audit_logs（action=audit.recalc），失败也留原因。
    """
    payload = body if isinstance(body, dict) else {}
    item_id = (request.query_params.get("item_id") or payload.get("item_id") or "").strip()
    if not item_id:
        raise ApiError(422, "缺少 item_id")
    raw_threshold = (request.query_params.get("threshold") or "").strip()
    threshold = None
    if raw_threshold:
        try:
            threshold = float(raw_threshold)
        except ValueError:
            raise ApiError(422, "threshold 必须是数字") from None
    user, ip = getattr(request.state, "user", None), auth.ip_of(request)
    out = audit_items.recalc(item_id, user=user, ip=ip, threshold=threshold)
    if out.get("result") == "invalid":
        raise ApiError(422, out.get("message") or "item_id 不合法")
    if out.get("result") == "error":
        # 失败也要让调用方拿到原因（审计已经写了），所以 502 而不是 500 静默
        raise ApiError(502, out.get("message") or "重算失败")
    return out


@endpoint("/api/credits/audit-items/history")
def credits_audit_history(request, body: dict):
    """重算历史（读 audit_logs）：?item_id=（单条）?account_id= ?date= ?limit=。"""
    day = (request.query_params.get("date") or "").strip() or None
    if day:
        try:
            day = checkin_board.parse_day(day).isoformat()
        except ValueError as e:
            raise ApiError(422, str(e)) from None
    return audit_items.history((request.query_params.get("item_id") or "").strip() or None,
                               query_int(request, "account_id"), day, query_int(request, "limit") or 50)


@endpoint("/api/credits/composition")
def credits_composition(request, body: dict):
    """F127 积分构成：每个账号余额由哪些积分包组成 + 套餐类型（只读；?platform= 过滤，?refresh=1 绕过 60 秒缓存）。"""
    platform = str(request.query_params.get("platform") or "").strip().lower()
    refresh = request.query_params.get("refresh") == "1"
    return credit_composition.overview(platform, refresh)


@endpoint("/api/credits/balance-history")
def credits_balance_history(request, body: dict):
    """F128 余额采样序列（30 分钟一个桶，最多近 30 天）：?days=1..30&account_id=。"""
    days = min(max(query_int(request, "days") or 1, 1), 30)
    account_id = query_int(request, "account_id")
    return credit_service.balance_history(days, account_id)


@endpoint("/api/credits/expiry-board")
def credits_expiry_board(request, body: dict):
    """积分到期面板（F129）：今日 / 24 小时 / 3 天 / 7 天 / 30 天概览 + 逐笔清单（平台通道、账号、紧急度、提醒状态）。"""
    return credit_service.expiry_board()


@endpoint("/api/credits/expiry-sync", methods=("POST",))
def credits_expiry_sync(request, body: dict):
    """把各平台当前的「即将过期积分」同步进 point_expiries（只读上游，不改登录态）。

    WorkBuddy 走逐包接口（精确到秒 + 来源标签），其它平台用余额接口带回的到期日 / 积分包；
    ?account_id= 可只同步一个账号；返回每个账号的同步结果（ok / synced / error）。
    """
    account_id = query_int(request, "account_id")
    return credit_service.sync_expiries([account_id] if account_id else None)


@endpoint("/api/credits/expiry-forecast")
def credits_expiry_forecast(request, body: dict):
    """积分到期预测（只读）：未来 N 天按日聚合 + 按账号清单。?days=，默认取设置（7 天）。

    返回每天的到期条目（账号、平台、到期分、来源记录 ref_id、是否估算）与两份合计；
    金额未知的条目 points 是 null、账号完全没有到期数据时 state=unknown，都不当 0 算。
    """
    return expiry_forecast.forecast(query_int(request, "days"))


@endpoint("/api/credits/expiry-remind", methods=("POST",))
def credits_expiry_remind(request, body: dict):
    """提前 X 天到期提醒：?lead_days=（默认取设置 2 天）&days=&notify=false 只算不发。

    dedup_key 是「事件|账号|到期日」，同一账号同一到期日那一批只提醒一次，重复调用只去重；
    没发出去的写进 undelivered 明说。
    """
    lead = query_int(request, "lead_days")
    if lead is None and isinstance(body.get("lead_days"), int):
        lead = body["lead_days"]
    days = query_int(request, "days")
    notify = request.query_params.get("notify", "true") != "false"
    user, ip = getattr(request.state, "user", None), auth.ip_of(request)
    out = expiry_forecast.remind(lead_days=lead, days=days, do_notify=notify)
    auth.audit("credits.expiry_remind",
               f"到期预测提醒：提前{out['lead_days']}天 notify={notify} → 新发{out['sent']} "
               f"去重{out['deduped']} 未送达{len(out['undelivered'])}",
               user=user, ip=ip)
    return out


@endpoint("/api/credits/by-platform")
def credits_by_platform(request, body: dict):
    """分平台汇总（F30）：账号数、余额合计、近 N 天积分进出、N 天内将过期积分。?days=，默认 30。"""
    return credit_service.by_platform(query_int(request, "days") or 30)


@endpoint("/api/credits/expire-check", methods=("POST",))
def expire_check(request, body: dict):
    notify = request.query_params.get("notify", "true") != "false"
    _claim_expire_check_slot()
    user, ip = getattr(request.state, "user", None), auth.ip_of(request)
    try:                              # 扫描前先自动同步一次到期积分（带节流；失败不阻断过期检查）
        credit_service.sync_expiries(auto=True)
    except Exception:                 # noqa: BLE001 - 同步失败由过期检查照常报告原结果
        pass
    try:
        r = cs.check_expiries(do_notify=notify)
    except Exception as e:
        auth.audit("credits.expire_check", f"扫描过期积分：notify={notify} → 失败（{type(e).__name__}）",
                   user=user, ip=ip)
        raise
    cred = f" 凭证{len(r['cred_expiring'])}" if r["cred_expiring"] else ""
    auth.audit("credits.expire_check",
               f"扫描过期积分：notify={notify} → 紧急{len(r['critical'])} 预警{len(r['warn'])}{cred}",
               user=user, ip=ip)
    return {"ok": True, "message": f"扫描完成：紧急{len(r['critical'])} 预警{len(r['warn'])}{cred}",
            "data": {"critical": r["critical"], "warn": r["warn"], "email": r["email"], "feishu": r["feishu"],
                     "channels": r["channels"], "sent": r["sent"], "cred_expiring": r["cred_expiring"]}}
