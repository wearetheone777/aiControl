"""统一数据导出：签到记录 / 积分流水 / 到期记录 / 账号清单 → CSV 或 JSON，默认脱敏。

口径（与面板、/api 接口一致，不另立一套）：

- 数据集 ``dataset``：checkins / ledgers / expiries / accounts。
- CSV 表头用界面上的中文列名（Excel 直接打开不乱码），UTF-8 BOM + CRLF + RFC 4180 引号转义；
  公式前缀（= + - @）按 CWE-1236 前置单引号（复用 export_service._safe_cell）。
- JSON 用接口字段名（checkin_date / points_after / …），结构稳定：
  dataset / format / generated_at / range / limit / count / truncated / columns / rows。
- 未知值导出为空串（CSV）或 null（JSON），不写 0；只对界面自己就判「未知」的字段生效
  （签到后余额用 checkin_board 的同一判定、今日结果 / 今日获得没有记录时为空、到期剩余天数为空时为空），
  既不把真 0 当未知，也不拿 0 冒充未知。
- 时间一律 ISO 8601（2026-12-25T08:00:00）；日期列保持 YYYY-MM-DD。金额 / 积分原样输出，不取整、不换算。
- 脱敏：令牌、Cookie、密码、密钥、完整 auth 文件路径绝不出现在导出内容里；账号来源只给类型
  （authFile / oauth / cookie / apiKey / password / session），不给值、不给路径。
- 行数上限：默认 50000（设置 ``export_max_rows`` 可改，硬上限 200000）。超出即截断，
  并且只保留**最新的** N 行（倒序取再翻回正序）：备份/分析时要的是最近的数据。
  截断标记：CSV 在响应头 X-Export-Truncated / X-Export-Rows / X-Export-Limit，JSON 在 meta 字段。
"""
from __future__ import annotations

import csv
import io
import json
import re
from datetime import date

from .. import db, security
from . import export_service

DEFAULT_MAX_ROWS = 50000
MAX_ROWS_CAP = 200000
DATASETS = ("checkins", "ledgers", "expiries", "accounts")
FORMATS = ("csv", "json")


class ExportError(ValueError):
    """导出参数不合法（数据集 / 格式 / 时间范围 / 行数上限）→ 接口回 422。"""


# ──────────────────────────────────────────────────────────── 列定义（顺序稳定，新列追加在末尾）
CHECKIN_COLUMNS = ("日期", "账号ID", "账号", "平台", "结果", "获得积分", "签到前", "签到后",
                   "连签天数", "尝试次数", "结果码", "通道", "开始时间", "结束时间")
CHECKIN_KEYS = ("checkin_date", "account_id", "alias", "platform", "result", "gained_points",
                "points_before", "points_after", "streak_days", "attempts", "code", "channel",
                "started_at", "finished_at")
LEDGER_COLUMNS = ("时间", "账号ID", "账号", "平台", "类型", "变动", "变动后余额(本地流水累计)",
                  "关联单号", "说明")
LEDGER_KEYS = ("ts", "account_id", "alias", "platform", "reason", "change", "balance_after",
               "ref_id", "note")
EXPIRY_COLUMNS = ("到期日", "账号ID", "账号", "平台", "到期积分", "剩余天数", "紧急度",
                  "是否估算", "状态", "备注")
EXPIRY_KEYS = ("expire_at", "account_id", "alias", "platform", "points", "days_left", "level",
               "estimated", "status", "label")
ACCOUNT_COLUMNS = ("ID", "别名", "平台", "状态", "分组", "标签", "签到通道", "创建时间", "最近签到时间",
                   "今日结果", "今日获得积分", "今日到期积分", "凭据来源")
ACCOUNT_KEYS = ("id", "alias", "platform", "status", "group_name", "tags", "channel", "created_at",
                "last_checkin_at", "today_result", "today_gained", "today_expiring", "credential_source")

_SPEC = {
    "checkins": (CHECKIN_COLUMNS, CHECKIN_KEYS),
    "ledgers": (LEDGER_COLUMNS, LEDGER_KEYS),
    "expiries": (EXPIRY_COLUMNS, EXPIRY_KEYS),
    "accounts": (ACCOUNT_COLUMNS, ACCOUNT_KEYS),
}


# ──────────────────────────────────────────────────────────── 脱敏
# 只抹凭据文件路径本身（auth.json / auth.v1.dat / *.info / .cookie-key / credentials.json），
# 本机路径里其它部分（用户名、目录）会留在「路径被抹掉」的痕迹里，但不再是一条可直接读的凭据位置。
# 段内不吃空白：备注里的路径后面常跟中文或空格，不能让匹配把尾巴也吞进去（否则文件名判不出来）
_WIN_PATH = re.compile(r"[A-Za-z]:\\(?:[^\s\\/:*?\"<>|\r\n]+\\)*[^\s\\/:*?\"<>|\r\n]+")
_POSIX_HOME = re.compile(r"(?<![\w.-])/(?:Users|home|root)/[^\s\"'`,;]+")
_CRED_NAME = re.compile(r"(?i)^(?:auth[^\\/]*\.(?:json|dat)|[^\\/]+\.info|\.cookie-key|\.?credentials\.json)$")


def _mask_credential_paths(text: str) -> str:
    """把凭据文件路径换成 ***：只认文件名像凭据存储的那几种，普通路径 / URL 不动。"""
    def swap(match: re.Match) -> str:
        value = match.group(0)
        tail = value.replace("\\", "/").rsplit("/", 1)[-1]
        return "***" if _CRED_NAME.match(tail) else value

    return _POSIX_HOME.sub(swap, _WIN_PATH.sub(swap, text))


def _redact_text(value):
    """字符串单元格过一遍脱敏：令牌 / Bearer / JWT / 长十六进制或 base64 抹成 ***，再加凭据路径抹除。

    走的是运行日志同一套 runlog.redact（F95），所以「日志里看不到的值，导出里也看不到」。
    """
    if not isinstance(value, str) or not value:
        return value
    from . import runlog
    return _mask_credential_paths(runlog.redact(value))


def _all_dicts(value, depth: int = 0) -> list[dict]:
    """凭据 JSON 里所有层级的字典（顶层 / auth / account / extra …）：判类型用，只读键名不取值。"""
    if depth > 4:
        return []
    if isinstance(value, dict):
        out = [value]
        for item in value.values():
            out.extend(_all_dicts(item, depth + 1))
        return out
    if isinstance(value, list):
        out = []
        for item in value:
            out.extend(_all_dicts(item, depth + 1))
        return out
    return []


def credential_source(credential_ref: str) -> str:
    """账号凭据的**来源类型**：authFile / oauth / cookie / apiKey / password / session / demo。

    只看凭据里出现了哪些键，绝不返回任何值或路径——这是导出里唯一允许出现「凭据」的地方。
    解不开（换了机器 / 换过主密钥）返回 encrypted：只知道有凭据、类型未知。
    """
    if not credential_ref:
        return ""
    try:
        cred = json.loads(security.decrypt(credential_ref) or "{}")
    except Exception:
        return "encrypted"
    if not isinstance(cred, dict) or not cred:
        return "unknown"
    layers = _all_dicts(cred)

    def has(*names: str) -> bool:
        return any(name in layer for layer in layers for name in names)

    if has("authFile"):
        return "authFile"
    if has("cookie", "Cookie", "cookies"):
        return "cookie"
    if has("ak", "sk") and not has("accessToken", "access_token", "refreshToken", "refresh_token"):
        return "apiKey"
    if has("password", "passwd"):
        return "password"
    if has("refreshToken", "refresh_token", "accessToken", "access_token", "token"):
        return "oauth"
    if any(layer.get("demo") for layer in layers):
        return "demo"
    return "session"


# ──────────────────────────────────────────────────────────── 行构造（每个数据集一个）

def _points_after(detail: dict, before, after, result: str, code: str):
    """签到后余额：直接用看板同一个判定（未知 → None），保证导出与界面口径一致。"""
    from . import checkin_board
    value, _basis = checkin_board._points_after_of(detail, before, after, result, code)
    return value


def _checkin_rows(start, end, account_id, limit) -> tuple[list[dict], bool]:
    where = ["(? IS NULL OR c.account_id = ?)"]
    params: list = [account_id, account_id]
    if start:
        where.append("substr(c.checkin_date, 1, 10) >= ?")
        params.append(start)
    if end:
        where.append("substr(c.checkin_date, 1, 10) <= ?")
        params.append(end)
    rows = db.all(
        "SELECT c.*, COALESCE(a.alias, '') AS alias, COALESCE(a.platform, '') AS platform "
        "FROM checkin_records c LEFT JOIN accounts a ON a.id = c.account_id "
        "WHERE " + " AND ".join(where) + " ORDER BY c.checkin_date DESC, c.id DESC LIMIT ?",
        tuple(params) + (limit + 1,))
    truncated = len(rows) > limit
    out = []
    for r in rows[:limit][::-1]:        # 取最新 N 行，再翻回时间正序
        detail = db.loads(r["detail_json"], {})
        detail = detail if isinstance(detail, dict) else {}
        channel = r["channel"] or (detail.get("channel") if isinstance(detail.get("channel"), str) else "")
        out.append({
            "checkin_date": r["checkin_date"],
            "account_id": r["account_id"],
            "alias": r["alias"],
            "platform": export_service._platform_name(r["platform"]),
            "result": r["result"],
            "gained_points": r["gained_points"],
            "points_before": r["points_before"],
            "points_after": _points_after(detail, r["points_before"], r["points_after"], r["result"],
                                          r["code"] or ""),
            "streak_days": r["streak_days"],
            "attempts": r["attempts"],
            "code": r["code"],
            "channel": channel,
            "started_at": db.iso(r["started_at"]),
            "finished_at": db.iso(r["finished_at"]),
        })
    return out, truncated


def _ledger_rows(start, end, account_id, limit) -> tuple[list[dict], bool]:
    where = ["(? IS NULL OR l.account_id = ?)"]
    params: list = [account_id, account_id]
    if start:
        where.append("substr(l.ts, 1, 10) >= ?")
        params.append(start)
    if end:
        where.append("substr(l.ts, 1, 10) <= ?")
        params.append(end)
    rows = db.all(
        "SELECT l.ts, l.change, l.balance_after, l.reason, l.ref_id, l.note, l.account_id, "
        "COALESCE(a.alias, '') AS alias, COALESCE(a.platform, '') AS platform "
        "FROM point_ledgers l LEFT JOIN accounts a ON a.id = l.account_id "
        "WHERE " + " AND ".join(where) + " ORDER BY l.id DESC LIMIT ?",
        tuple(params) + (limit + 1,))
    truncated = len(rows) > limit
    out = []
    for r in rows[:limit][::-1]:
        out.append({
            "ts": db.iso(r["ts"]),
            "account_id": r["account_id"],
            "alias": r["alias"],
            "platform": export_service._platform_name(r["platform"]),
            "reason": r["reason"],
            "change": r["change"],
            "balance_after": r["balance_after"],
            "ref_id": r["ref_id"],
            "note": r["note"],
        })
    return out, truncated


def _expiry_rows(start, end, account_id, limit) -> tuple[list[dict], bool]:
    """到期记录：直接用 /api/credits/expiries 同一个来源（checkin_service.expiry_list），
    再按账号与到期日区间筛、按行数上限截。"""
    from . import checkin_service as cs
    items = cs.expiry_list() or []
    picked = []
    for item in items:
        day = str(item.get("expire_at") or "")
        if account_id is not None and item.get("account_id") != account_id:
            continue
        if start and day < start:
            continue
        if end and day > end:
            continue
        picked.append(item)
    truncated = len(picked) > limit
    out = []
    for item in picked[:limit]:
        days_left = item.get("days_left")
        out.append({
            "expire_at": item.get("expire_at"),
            "account_id": item.get("account_id"),
            "alias": item.get("alias") or "",
            "platform": item.get("platform_name") or export_service._platform_name(item.get("platform")),
            "points": item.get("points"),
            "days_left": float(days_left) if days_left is not None else None,
            "level": item.get("level") or "",
            "estimated": bool(item.get("estimated")),
            "status": item.get("status") or "",
            "label": item.get("label") or "",
        })
    return out, truncated


def _account_rows(start, end, account_id, limit) -> tuple[list[dict], bool]:
    """账号清单：今日结果沿用面板 / 日报 / 看板的 stale_failure 口径（换过凭据当天的旧失败不算失败）。"""
    from . import checkin_service as cs
    today = _today()
    where = ["a.status != 'deleted'", "(? IS NULL OR a.id = ?)"]
    params: list = [account_id, account_id]
    if start:
        where.append("substr(a.created_at, 1, 10) >= ?")
        params.append(start)
    if end:
        where.append("substr(a.created_at, 1, 10) <= ?")
        params.append(end)
    rows = db.all(
        "SELECT a.id, a.alias, a.platform, a.status, a.group_name, a.tags, a.channel, a.created_at, "
        "a.last_checkin_at, a.credential_ref, a.credential_issued_at, "
        "r.result AS today_result, r.gained_points AS today_gained, r.finished_at AS today_finished_at "
        "FROM accounts a LEFT JOIN checkin_records r ON r.account_id = a.id AND r.checkin_date = ? "
        "WHERE " + " AND ".join(where) + " ORDER BY a.id DESC LIMIT ?",
        (today,) + tuple(params) + (limit + 1,))
    truncated = len(rows) > limit
    rows = rows[:limit][::-1]        # 与其它数据集同口径：截断保留最新的 N 个账号，再翻回 id 正序
    expiry_map = {
        row["account_id"]: int(row["exp"] or 0)
        for row in db.all("SELECT account_id, SUM(points) AS exp FROM point_expiries "
                          "WHERE expire_at = ? GROUP BY account_id", (today,))
    }
    out = []
    for r in rows:
        tags = db.loads(r["tags"], [])
        today_result, today_gained = r["today_result"], r["today_gained"]
        if today_result and cs.stale_failure({"credential_issued_at": r["credential_issued_at"]},
                                             {"result": today_result, "finished_at": r["today_finished_at"]}):
            today_result, today_gained = None, None
        expiring = expiry_map.get(r["id"])
        out.append({
            "id": r["id"],
            "alias": r["alias"],
            "platform": export_service._platform_name(r["platform"]),
            "status": r["status"],
            "group_name": r["group_name"] or "",
            "tags": "、".join(str(t) for t in tags) if isinstance(tags, list) else "",
            "channel": r["channel"] or "",
            "created_at": db.iso(r["created_at"]),
            "last_checkin_at": db.iso(r["last_checkin_at"]),
            "today_result": today_result or None,
            "today_gained": today_gained,
            # 今天没有到期记录 → 未知（空），不写 0
            "today_expiring": expiring,
            "credential_source": credential_source(r["credential_ref"] or ""),
        })
    return out, truncated


_BUILDERS = {
    "checkins": _checkin_rows,
    "ledgers": _ledger_rows,
    "expiries": _expiry_rows,
    "accounts": _account_rows,
}


# ──────────────────────────────────────────────────────────── 参数、序列化

def _today() -> str:
    from .. import config
    return config.today().isoformat()


def _parse_day(value, name: str) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        raise ExportError(f"{name} 必须是 YYYY-MM-DD") from None


def max_rows() -> int:
    """单次导出行数上限：设置项 export_max_rows 可改，缺省 50000，硬上限 200000。"""
    raw = None
    try:
        from . import settings as st
        raw = st.get("export_max_rows")
    except Exception:
        raw = None
    if raw is None or str(raw).strip() == "":
        return DEFAULT_MAX_ROWS
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return DEFAULT_MAX_ROWS
    if value < 1:
        return DEFAULT_MAX_ROWS
    return min(value, MAX_ROWS_CAP)


def _cell(value):
    """CSV 单元格：None → 空串（未知不写 0）、布尔 → 是/否、字符串过脱敏、公式前缀前置单引号。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "是" if value else "否"
    return export_service._safe_cell(_redact_text(value) if isinstance(value, str) else value)


def to_csv(dataset: str, rows: list[dict]) -> str:
    """CSV 文本：UTF-8 BOM 开头 + CRLF 换行 + RFC 4180 引号/换行转义（交给 csv.writer）。"""
    columns, keys = _SPEC[dataset]
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([_cell(row.get(key)) for key in keys])
    return "\ufeff" + buf.getvalue()


def to_json(dataset: str, rows: list[dict], meta: dict) -> str:
    """JSON 文本：结构稳定、字段名用接口口径、未知为 null。"""
    columns, keys = _SPEC[dataset]
    payload = {
        "dataset": dataset,
        "format": "json",
        "generated_at": db.iso(db.now()),
        "range": {"start": meta.get("start"), "end": meta.get("end")},
        "limit": meta.get("limit"),
        "count": meta.get("rows"),
        "truncated": bool(meta.get("truncated")),
        "columns": [{"key": key, "label": label} for key, label in zip(keys, columns)],
        "rows": [{key: _redact_text(row.get(key)) if isinstance(row.get(key), str) else row.get(key)
                  for key in keys} for row in rows],
    }
    return json.dumps(payload, ensure_ascii=False)


def filename(dataset: str, fmt: str) -> str:
    return f"aicontrol-{dataset}-{_today()}.{fmt}"


def build(dataset: str, fmt: str = "csv", start=None, end=None, account_id=None,
          limit=None) -> dict:
    """导出入口：返回 {text, media_type, filename, meta}。

    meta: dataset / format / rows / limit / truncated / start / end。参数不合法抛 ExportError（接口回 422）。
    """
    dataset = str(dataset or "").strip().lower()
    if dataset not in DATASETS:
        raise ExportError(f"dataset 只能是 {' / '.join(DATASETS)}")
    fmt = str(fmt or "csv").strip().lower()
    if fmt not in FORMATS:
        raise ExportError("format 只能是 csv 或 json")
    start_day, end_day = _parse_day(start, "start"), _parse_day(end, "end")
    if start_day and end_day and start_day > end_day:
        raise ExportError("start 不能晚于 end")
    if account_id is not None:
        if isinstance(account_id, bool) or not isinstance(account_id, int):
            raise ExportError("account_id 必须是整数")
    cap = max_rows()
    if limit is None:
        rows_limit = cap
    else:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ExportError("limit 必须是正整数")
        rows_limit = min(limit, cap)
    rows, truncated = _BUILDERS[dataset](start_day, end_day, account_id, rows_limit)
    meta = {"dataset": dataset, "format": fmt, "rows": len(rows), "limit": rows_limit,
            "truncated": truncated, "start": start_day, "end": end_day}
    if fmt == "csv":
        return {"text": to_csv(dataset, rows), "media_type": "text/csv; charset=utf-8",
                "filename": filename(dataset, "csv"), "meta": meta}
    return {"text": to_json(dataset, rows, meta), "media_type": "application/json; charset=utf-8",
            "filename": filename(dataset, "json"), "meta": meta}
