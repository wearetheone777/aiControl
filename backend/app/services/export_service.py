"""数据导出（P14/P1）：积分流水、签到记录、账号清单、任务运行日志的 CSV。

只导出业务数据，不含凭据、Cookie、令牌；CSV 用 UTF-8 BOM 开头，Excel 直接打开中文不乱码。
列顺序稳定，新列追加在末尾；字段里的逗号、引号、换行按 RFC 4180 转义。
"""
from __future__ import annotations

import csv
import io
import re
from datetime import date, timedelta

from .. import config, db

LEDGER_COLUMNS = ("时间", "账号", "平台", "类型", "变动", "变动后余额(本地流水累计)", "关联单号", "说明")
CHECKIN_COLUMNS = ("日期", "账号", "平台", "结果", "获得积分", "签到前", "签到后", "连签天数", "尝试次数", "结果码")
ACCOUNT_COLUMNS = ("ID", "别名", "平台", "状态", "分组", "标签", "签到通道", "创建时间", "最近签到时间",
                   "今日结果", "今日获得积分", "今日到期积分")
TASK_RUN_COLUMNS = ("运行ID", "任务ID", "任务名称", "类型", "状态", "补跑次数", "开始时间", "结束时间",
                    "计划补跑", "结果数", "未完成数", "积分合计", "日志")
_DONE_RESULTS = ("ok", "already", "inactive", "unsupported", "skipped")


def _platform_name(platform: str) -> str:
    if not platform:
        return ""
    try:
        from ..adapters import registry
        return registry.platform_name(platform) or platform
    except Exception:
        return platform


_NUMERIC_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
_FORMULA_PREFIX = ("=", "+", "-", "@", "\t", "\r")


def _safe_cell(value):
    """单元格转义防 CSV / 表格公式注入（CWE-1236）：以 = + - @ 或制表/回车开头的字符串前面加单引号，
    让 Excel / Sheets 当成文本而不是公式；纯数字（含负数）保持原样，不破坏金额列。"""
    if isinstance(value, str) and value[:1] in _FORMULA_PREFIX and not _NUMERIC_RE.match(value):
        return "'" + value
    return value


def _csv(header: tuple[str, ...], rows: list[list]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow([_safe_cell("" if v is None else v) for v in row])
    return "﻿" + buf.getvalue()


def _points_after_value(detail, before, after, result: str, code: str):
    """签到后余额：与看板 / 新导出（data_export）同一判定，未知返回 None → CSV 空串。

    旧版这里直接导出列值，老记录里「平台没给余额」的占位 0 就变成真的「0」（2026-12-28 全库审计 D3）。
    """
    detail = detail if isinstance(detail, dict) else {}
    try:
        from . import checkin_board
        value, _basis = checkin_board._points_after_of(detail, before, after, result, str(code or ""))
        return value
    except Exception:                     # noqa: BLE001 - 判定链路异常不能把整份导出弄挂，退回未知
        return None


def _since(days: int | None) -> str:
    if not days or days <= 0:
        return ""
    return (date.fromisoformat(config.today().isoformat()) - timedelta(days=int(days) - 1)).isoformat()


def ledger_csv(account_id: int | None = None, days: int | None = None) -> str:
    """积分流水 CSV。account_id 只看一个账号；days 只看最近 N 天（含今天）；都不限是全部。"""
    where = ["(? IS NULL OR l.account_id = ?)"]
    params: list = [account_id, account_id]
    since = _since(days)
    if since:
        where.append("substr(l.ts, 1, 10) >= ?")
        params.append(since)
    rows = db.all(
        "SELECT l.ts, l.change, l.balance_after, l.reason, l.ref_id, l.note, "
        "COALESCE(a.alias, '') AS alias, COALESCE(a.platform, '') AS platform "
        "FROM point_ledgers l LEFT JOIN accounts a ON a.id = l.account_id "
        "WHERE " + " AND ".join(where) + " ORDER BY l.id ASC", tuple(params))
    out = []
    for r in rows:
        platform = r["platform"]
        name = ""
        try:
            from ..adapters import registry
            name = registry.platform_name(platform) if platform else ""
        except Exception:
            name = platform
        out.append([r["ts"], r["alias"], name, r["reason"], r["change"], r["balance_after"], r["ref_id"], r["note"]])
    return _csv(LEDGER_COLUMNS, out)


def checkins_csv(account_id: int | None = None, days: int | None = None) -> str:
    """签到记录 CSV。"""
    where = ["(? IS NULL OR c.account_id = ?)"]
    params: list = [account_id, account_id]
    since = _since(days)
    if since:
        where.append("c.checkin_date >= ?")
        params.append(since)
    rows = db.all(
        "SELECT c.checkin_date, c.result, c.gained_points, c.points_before, c.points_after, c.detail_json, "
        "c.streak_days, c.attempts, c.code, COALESCE(a.alias, '') AS alias, COALESCE(a.platform, '') AS platform "
        "FROM checkin_records c LEFT JOIN accounts a ON a.id = c.account_id "
        "WHERE " + " AND ".join(where) + " ORDER BY c.id ASC", tuple(params))
    out = []
    for r in rows:
        platform = r["platform"]
        name = ""
        try:
            from ..adapters import registry
            name = registry.platform_name(platform) if platform else ""
        except Exception:
            name = platform
        after_value = _points_after_value(db.loads(r["detail_json"], {}), r["points_before"], r["points_after"],
                                          r["result"], r["code"])
        out.append([r["checkin_date"], r["alias"], name, r["result"], r["gained_points"], r["points_before"],
                    after_value, r["streak_days"], r["attempts"], r["code"]])
    return _csv(CHECKIN_COLUMNS, out)


def accounts_csv() -> str:
    """账号清单 CSV（P1）：状态、分组、标签、通道与今日签到结果；不含任何凭据。

    「今日结果」沿用面板 / 日报 / 看板的口径：换过凭据后当天的旧失败记录不再算今日失败
    （与 dashboard、notifier.report_message、checkin_board.board 共用 checkin_service.stale_failure）。
    """
    from . import checkin_service as cs
    today = config.today().isoformat()
    rows = db.all(
        "SELECT a.id, a.alias, a.platform, a.status, a.group_name, a.tags, a.channel, a.created_at, "
        "a.last_checkin_at, r.result AS today_result, r.gained_points AS today_gained, "
        "r.finished_at AS today_finished_at, a.credential_issued_at "
        "FROM accounts a LEFT JOIN checkin_records r ON r.account_id = a.id AND r.checkin_date = ? "
        "ORDER BY a.id", (today,))
    # 今日到期积分：point_expiries 中 expire_at = 今天的 points 合计（与面板到期口径一致，
    # 只计今天到期的，明天及以后的不计）；无到期记录的账号记 0。
    expiry_map = {
        row["account_id"]: int(row["exp"] or 0)
        for row in db.all(
            "SELECT account_id, SUM(points) AS exp FROM point_expiries "
            "WHERE expire_at = ? GROUP BY account_id", (today,))
    }
    out = []
    for r in rows:
        tags = db.loads(r["tags"], [])
        today_result, today_gained = r["today_result"], r["today_gained"]
        if today_result and cs.stale_failure({"credential_issued_at": r["credential_issued_at"]},
                                             {"result": today_result, "finished_at": r["today_finished_at"]}):
            today_result, today_gained = None, None
        out.append([r["id"], r["alias"], _platform_name(r["platform"]), r["status"], r["group_name"] or "",
                    "、".join(str(t) for t in tags) if isinstance(tags, list) else "",
                    r["channel"] or "", db.iso(r["created_at"]), db.iso(r["last_checkin_at"]),
                    today_result or "", today_gained if today_gained is not None else "",
                    expiry_map.get(r["id"], 0)])
    return _csv(ACCOUNT_COLUMNS, out)


def task_runs_csv(task_id: int | None = None, days: int | None = None) -> str:
    """任务运行日志 CSV（P1）：可按任务与最近 N 天筛选；汇总每个动作结果的数量、未完成数与积分。"""
    where = ["(? IS NULL OR r.task_id = ?)"]
    params: list = [task_id, task_id]
    since = _since(days)
    if since:
        where.append("substr(r.started_at, 1, 10) >= ?")
        params.append(since)
    rows = db.all(
        "SELECT r.*, COALESCE(t.name, '') AS task_name FROM task_runs r "
        "LEFT JOIN tasks t ON t.id = r.task_id WHERE " + " AND ".join(where) + " ORDER BY r.id ASC", tuple(params))
    out = []
    for r in rows:
        units = db.loads(r["results_json"], [])
        units = [u for u in units if isinstance(u, dict)] if isinstance(units, list) else []
        unfinished = sum(1 for u in units if not u.get("skipped") and u.get("result") not in _DONE_RESULTS)
        gained = sum(int(u.get("gained_points") or 0) for u in units if not u.get("skipped"))
        out.append([r["id"], r["task_id"], r["task_name"], "补跑" if r["kind"] == "retry" else "定时/手动",
                    r["status"], r["step"] or 0, db.iso(r["started_at"]), db.iso(r["finished_at"]),
                    db.iso(r["retry_at"]), len(units), unfinished, gained, r["log"] or ""])
    return _csv(TASK_RUN_COLUMNS, out)


def filename(kind: str) -> str:
    return f"aicontrol-{kind}-{config.today().isoformat()}.csv"


# ---------------------------------------------------------------- F52 补：网关请求日志 CSV
GATEWAY_REQUEST_COLUMNS = ("时间", "池", "模型", "账号", "Key", "协议", "流式", "状态", "错误码", "错误信息",
                           "入词", "出词", "缓存", "credits", "首字耗时(ms)", "总耗时(ms)", "输出速率(tok/s)")
MAX_GATEWAY_EXPORT_ROWS = 1000


def gateway_requests_csv(limit: int = MAX_GATEWAY_EXPORT_ROWS, **filters) -> str:
    """网关请求日志 CSV：筛选条件与 GET /api/gateway/requests 完全一致（status/pool/model/account_id/key_id/q/days）。

    最多导出 1000 条（最新在前）；不含任何凭据或 Key 明文（只带账号别名与 Key 名称）。
    """
    from ..gateway import usage

    limit = max(1, min(int(limit or MAX_GATEWAY_EXPORT_ROWS), MAX_GATEWAY_EXPORT_ROWS))
    page = usage.logs(limit=limit, offset=0, **filters)
    rows: list[list] = []
    for item in page["items"]:
        rows.append([item["ts"], item["pool"], item["model"], item["account"], item["key"],
                     item["protocol"], "是" if item["stream"] else "否",
                     "成功" if item["status"] == "ok" else "失败", item["code"], item["error"],
                     item["input_tokens"], item["output_tokens"], item["cached_tokens"], item["credits"],
                     item["ttft_ms"], item["ms"], item["tps"]])
    return _csv(GATEWAY_REQUEST_COLUMNS, rows)
