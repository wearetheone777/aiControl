"""数据导出（P14）：积分流水、签到记录的 CSV。

只导出业务数据，不含凭据、Cookie、令牌；CSV 用 UTF-8 BOM 开头，Excel 直接打开中文不乱码。
列顺序稳定，新列追加在末尾；字段里的逗号、引号、换行按 RFC 4180 转义。
"""
from __future__ import annotations

import csv
import io
from datetime import date, timedelta

from .. import config, db

LEDGER_COLUMNS = ("时间", "账号", "平台", "类型", "变动", "变动后余额", "关联单号", "说明")
CHECKIN_COLUMNS = ("日期", "账号", "平台", "结果", "获得积分", "签到前", "签到后", "连签天数", "尝试次数", "结果码")


def _csv(header: tuple[str, ...], rows: list[list]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow(["" if v is None else v for v in row])
    return "﻿" + buf.getvalue()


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
        "SELECT c.checkin_date, c.result, c.gained_points, c.points_before, c.points_after, c.streak_days, "
        "c.attempts, c.code, COALESCE(a.alias, '') AS alias, COALESCE(a.platform, '') AS platform "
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
        out.append([r["checkin_date"], r["alias"], name, r["result"], r["gained_points"], r["points_before"],
                    r["points_after"], r["streak_days"], r["attempts"], r["code"]])
    return _csv(CHECKIN_COLUMNS, out)


def filename(kind: str) -> str:
    return f"aicontrol-{kind}-{config.today().isoformat()}.csv"
