"""统一数据导出：签到记录 / 积分流水 / 到期记录 / 账号清单 → CSV 或 JSON，默认脱敏。

口径（与面板、/api 接口一致，不另立一套）：

- 数据集 ``dataset``：checkins / ledgers / expiries / accounts（既有四类）+ cred_alerts / backups / trends
  （导出中心扩展的三类：凭据告警台账 / 备份清单 / 趋势数据）+ failures（签到失败根因汇总）。
  ``build`` 认的是三者之和 ``ALL_DATASETS``，``DATASETS`` 保持「既有四类」的原口径、
  ``NEW_DATASETS`` 保持「扩展三类」的原口径不变（老入口与老测试按它们取数）；失败根因单独一个
  ``REASON_DATASETS``。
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
from datetime import date, timedelta
from pathlib import Path

from .. import db, security
from . import export_service

DEFAULT_MAX_ROWS = 50000
MAX_ROWS_CAP = 200000
DATASETS = ("checkins", "ledgers", "expiries", "accounts")
#: 导出中心扩展的三类（2026-12-29）：凭据告警台账 / 备份清单 / 趋势数据。
#: 单独列一份而不是直接塞进 DATASETS：既有四类的口径（老导出入口、老用例按 DATASETS 遍历）保持不变。
NEW_DATASETS = ("cred_alerts", "backups", "trends")
#: 失败根因汇总（2026-12-29）：把近 N 天没签成的记录按八类根因摊成每类一行。
#: 同样单独列一份，不让上面两份既有口径的元组跟着变（老测试按 NEW_DATASETS 逐项校验）。
REASON_DATASETS = ("failures",)
ALL_DATASETS = DATASETS + NEW_DATASETS + REASON_DATASETS
#: 扩展三类不给时间范围时的默认窗口：近 30 天（含今天）。给了 start / end 就按给的来。
DEFAULT_RANGE_DAYS = 30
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

#: 凭据告警台账：账号 / 类型 / 事件日期 / 是否已读 / 原因（导出时账号别名打码）
CRED_ALERT_COLUMNS = ("事件日期", "账号ID", "账号", "平台", "类型", "是否已读", "原因", "到期时间", "剩余小时",
                      "建议动作")
CRED_ALERT_KEYS = ("event_date", "account_id", "alias", "platform", "kind_label", "read", "reason",
                   "expire_at", "expires_in_hours", "action_label")
#: 备份清单：文件名 / 大小 / 时间 / 是否有 manifest / 最近一次演练结论（没演练过 = 空，不写「一致」）
BACKUP_COLUMNS = ("文件名", "大小(KB)", "备份时间", "是否安全快照", "是否有清单", "最近演练结论", "最近演练时间")
BACKUP_KEYS = ("filename", "size_kb", "created_at", "safety", "manifest", "drill_conclusion", "drill_at")
#: 趋势数据：按日 × 指标（余额 / 签到成功率 / 到期），未知日 数值为空 + 是否有数据=否
TREND_COLUMNS = ("日期", "指标", "分组", "数值", "单位", "是否有数据", "采样数")
TREND_KEYS = ("date", "metric", "group", "value", "unit", "known", "samples")
#: 失败根因汇总：根因 / 条数 / 占比 / 账号数 / 时间跨度 / 代表样本（样本里的账号已打码、原文已脱敏）
FAILURE_COLUMNS = ("根因", "根因码", "条数", "占比(%)", "涉及账号数", "最早时间", "最近时间", "代表样本")
FAILURE_KEYS = ("label", "reason", "count", "share_pct", "accounts", "first_at", "last_at", "samples")

#: 指标名 / 单位 / 排序：与面板趋势图同一套说法（趋势模块的 METRICS 三类）
TREND_METRIC_LABELS = {"balance": "积分余额", "checkin_rate": "签到成功率", "expiry": "到期积分"}
TREND_UNIT_LABELS = {"balance": "积分", "checkin_rate": "%", "expiry": "积分"}
TREND_METRIC_ORDER = {"积分余额": 0, "签到成功率": 1, "到期积分": 2}

_SPEC = {
    "checkins": (CHECKIN_COLUMNS, CHECKIN_KEYS),
    "ledgers": (LEDGER_COLUMNS, LEDGER_KEYS),
    "expiries": (EXPIRY_COLUMNS, EXPIRY_KEYS),
    "accounts": (ACCOUNT_COLUMNS, ACCOUNT_KEYS),
    "cred_alerts": (CRED_ALERT_COLUMNS, CRED_ALERT_KEYS),
    "backups": (BACKUP_COLUMNS, BACKUP_KEYS),
    "trends": (TREND_COLUMNS, TREND_KEYS),
    "failures": (FAILURE_COLUMNS, FAILURE_KEYS),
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


def _mask_alias(alias) -> str:
    """账号别名打码：留首尾各一个字，中间全抹成 *（扩展三项默认脱敏的一部分）。

    为什么不是「原样导出」：告警台账 / 备份清单 / 趋势数据都会被拿去发给别人看（贴到群里、发给客服），
    账号名一露就是身份信息。首尾留字是为了还能在面板上认出是哪个号，又拼不回全名：
    「测试号」→「测*号」（4 个字以上首尾之间都抹掉），2 个字 →「甲*」，1 个字 →「*」。
    空别名原样返回空串（未知就是未知，不编一个）。
    """
    text = str(alias or "").strip()
    if not text:
        return ""
    if len(text) <= 1:
        return "*"
    if len(text) == 2:
        return text[0] + "*"
    return text[0] + "*" * (len(text) - 2) + text[-1]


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


def _checkin_rows(start, end, account_id, limit) -> tuple[list[dict], bool, dict]:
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
    return out, truncated, {}


def _ledger_rows(start, end, account_id, limit) -> tuple[list[dict], bool, dict]:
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
    return out, truncated, {}


def _expiry_rows(start, end, account_id, limit) -> tuple[list[dict], bool, dict]:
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
    return out, truncated, {}


def _account_rows(start, end, account_id, limit) -> tuple[list[dict], bool, dict]:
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
    return out, truncated, {}



def _cred_alert_rows(start, end, account_id, limit) -> tuple[list[dict], bool, dict]:
    """凭据告警台账（未读 + 历史已读都在）：账号 / 类型 / 事件日期 / 是否已读 / 原因。

    只读台账表 ``cred_alerts``（``cred_alert_center.refresh`` 写进去的那张），**导出不触发同步**：
    导一份 CSV 不能顺手把库里的「已读」状态改掉、也不该新记告警。账号别名一律打码（见 _mask_alias）。
    """
    from . import cred_alert_center as cac
    where = ["(? IS NULL OR account_id = ?)"]
    params: list = [account_id, account_id]
    if start:
        where.append("substr(event_date, 1, 10) >= ?")
        params.append(start)
    if end:
        where.append("substr(event_date, 1, 10) <= ?")
        params.append(end)
    rows = db.all(
        "SELECT * FROM cred_alerts WHERE " + " AND ".join(where)
        + " ORDER BY event_date DESC, id DESC LIMIT ?",
        tuple(params) + (limit + 1,))
    truncated = len(rows) > limit
    out = []
    for r in rows[:limit][::-1]:        # 取最新 N 行，再翻回事件日期正序
        kind = str(r["kind"] or "")
        account_id_value = int(r["account_id"])
        raw_alias = str(r["alias"] or "").strip()
        masked_alias = _mask_alias(raw_alias) or f"#{account_id_value}"
        # 原因句里也常把账号名写进去（「账号 X 的凭据即将到期」）：整句里的原名同样换成打码形式，
        # 否则打码了「账号」列、又把全名留在「原因」列，等于白打
        reason = str(r["reason"] or "")
        if raw_alias:
            reason = reason.replace(raw_alias, masked_alias)
        out.append({
            "event_date": str(r["event_date"] or ""),
            "account_id": account_id_value,
            # 别名打码；台账里连别名都没有时退回 #id（只有数字，不泄露名字）
            "alias": masked_alias,
            "platform": export_service._platform_name(str(r["platform"] or "")),
            "kind_label": cac.KIND_LABELS.get(kind, "凭据告警"),
            "read": r["read_at"] is not None,
            "reason": reason,
            "expire_at": r["expire_at"] or None,
            "expires_in_hours": (float(r["expires_in_hours"])
                                 if r["expires_in_hours"] is not None else None),
            "action_label": str(r["action_label"] or ""),
        })
    return out, truncated, {}


#: 备份文件名里的时间戳：20261229-033000（list_backups 给的就是这个形状）
_BACKUP_STAMP = re.compile(r"^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})")
#: 只看备份文件的最后这么多字节判「有没有 manifest」：信封把 tables / manifest / summary 写在末尾
_MANIFEST_TAIL_BYTES = 262144


def _backup_created_at(raw) -> str:
    """``20261229-033000`` → ``2026-12-29T03:30:00``；认不出就原样返回（不编时间）。"""
    text = str(raw or "").strip()
    match = _BACKUP_STAMP.match(text)
    if not match:
        return text
    year, month, day, hour, minute, second = match.groups()
    return f"{year}-{month}-{day}T{hour}:{minute}:{second}"


def _manifest_present(path: Path):
    """备份信封里有没有 manifest 清单：只看文件尾部，不整份载入、不解密、不碰 payload。

    读不到（文件被删 / 没权限）返回 None —— 导出里就是空（未知），不写「没有清单」。
    纯 sqlite 备份的尾部是数据页，判不出 manifest 也算「没有」（它就是没有）。
    """
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            if size > _MANIFEST_TAIL_BYTES:
                handle.seek(size - _MANIFEST_TAIL_BYTES)
            tail = handle.read().decode("utf-8", "ignore")
    except OSError:
        return None
    return '"manifest"' in tail


def _backup_rows(start, end, account_id, limit) -> tuple[list[dict], bool, dict]:
    """备份清单：文件名 / 大小 / 时间 / 是否有 manifest / 最近一次演练结论。

    清单来自 ``backup_service.list_backups()``（面板同一个来源），演练结论来自 ``drill_ledger``
    （/api/backup/drill 每跑完记一条）。备份是文件系统里的东西，**没有账号维度**：
    account_id 在这个数据集上不生效，notes 里说明，不装作筛过。
    """
    from . import backup_service, drill_ledger
    drills = drill_ledger.latest_by_file()
    folder = Path(backup_service.backups_dir())
    out = []
    for item in backup_service.list_backups() or []:
        name = str(item.get("filename") or "")
        if not name:
            continue
        created = _backup_created_at(item.get("created_at"))
        day = created[:10]
        if day:                                  # 时间认不出的备份不因为「没日期」被筛掉
            if start and day < start:
                continue
            if end and day > end:
                continue
        drill = drills.get(name) or {}
        out.append({
            "filename": name,
            "size_kb": round(int(item.get("size") or 0) / 1024, 1),
            "created_at": created,
            "safety": bool(item.get("safety")),
            "manifest": _manifest_present(folder / name),
            # 没演练过的备份：结论与时间都为空（未知），绝不写「一致」
            "drill_conclusion": drill.get("label") or None,
            "drill_at": drill.get("ran_at") or None,
        })
    out.sort(key=lambda row: (row["created_at"], row["filename"]))
    truncated = len(out) > limit
    notes = []
    if account_id is not None:
        notes.append("备份清单按文件列出，没有账号维度：account_id 在这个数据集上不生效")
    if not out:
        notes.append("backups/ 下没有自动备份，或都不在所选时间范围内")
    return out[-limit:] if truncated else out, truncated, {"notes": notes}


def _trend_samples(metric: str, point: dict):
    """采样数：余额 = 当天有快照的账号数；成功率 = 可判定记录数；到期 = 到期条目数。"""
    if metric == "checkin_rate":
        return point.get("samples")
    if metric == "expiry":
        return point.get("count")
    return point.get("accounts_known")


def _trend_rows(start, end, account_id, limit) -> tuple[list[dict], bool, dict]:
    """趋势数据：按日 × 指标（余额 / 签到成功率 / 到期积分），未知日数值为空、是否数据=否。

    取数一律走 ``trends.report``（面板趋势图同一个函数），不另写一套算法：三个指标各取一次，
    再把每个分组的点摊成「一天一指标一行」。未知（value=null，known=false）原样保留，**不写 0**。
    时间跨度上限沿用趋势模块（最多 90 天）：请求更大范围时按 90 天算，并把实际窗口写进 meta。
    """
    from . import trends as tr
    end_day = end or _today()
    start_day = start or (date.fromisoformat(end_day) - timedelta(days=DEFAULT_RANGE_DAYS - 1)).isoformat()
    span = (date.fromisoformat(end_day) - date.fromisoformat(start_day)).days + 1
    if span < 1:
        raise ExportError("start 不能晚于 end")
    group_by = tr.GROUP_ACCOUNT if account_id is not None else tr.GROUP_TOTAL
    last_day = date.fromisoformat(end_day)
    out: list[dict] = []
    notes: list[str] = []
    clamped = False
    window_from, window_to = "", ""
    for metric in tr.METRICS:
        report = tr.report(days=span, metric=metric, group_by=group_by, today=last_day)
        clamped = clamped or bool(report.get("days_clamped"))
        window = report.get("window") or {}
        begin, finish = str(window.get("from") or ""), str(window.get("to") or "")
        window_from = min(window_from, begin) if window_from else begin
        window_to = max(window_to, finish) if window_to else finish
        label = TREND_METRIC_LABELS.get(metric, metric)
        unit = TREND_UNIT_LABELS.get(metric, "")
        series = report.get("series") or []
        if account_id is not None:
            series = [s for s in series if str(s.get("key")) == str(account_id)]
        for item in series:
            # 只有「按账号」分组的标签才是账号名，要打码；合计（全部账号）/ 平台名不是人名，别乱抹
            raw_label = str(item.get("label") or "")
            group_label = _mask_alias(raw_label) if group_by == tr.GROUP_ACCOUNT else raw_label
            for point in item.get("points") or []:
                out.append({
                    "date": point.get("date"),
                    "metric": label,
                    "group": group_label,
                    "value": point.get("value"),
                    "unit": unit,
                    "known": bool(point.get("known")),
                    "samples": _trend_samples(metric, point),
                })
        for note in report.get("notes") or []:
            if note and note not in notes:
                notes.append(note)
    out.sort(key=lambda row: (row["date"] or "", TREND_METRIC_ORDER.get(row["metric"], 9), row["group"] or ""))
    truncated = len(out) > limit
    if truncated:
        out = out[-limit:]           # 与其它数据集同口径：截断保留最新的行（按日期靠后的）
    if account_id is not None and not out:
        notes.append(f"账号 #{account_id} 在所选范围内没有趋势数据（已删除 / 演示账号不计）")
    return out, truncated, {"start": window_from or start_day, "end": window_to or end_day,
                            "notes": notes[:8], "clamped": clamped}


def _failure_rows(start, end, account_id, limit) -> tuple[list[dict], bool, dict]:
    """签到失败根因汇总：每类根因一行（根因 / 条数 / 占比 / 账号数 / 时间跨度 / 代表样本）。

    取数一律走 ``checkin_failure_reason.report_range``（面板 / 接口同一个函数），不在这里再判一次根因：
    导出与面板结论必须同源，否则同一批记录会出现两种归类。
    不给时间范围时按近 30 天（该模块的 MAX_DAYS 上限），区间过长会截到 30 天并把实际窗口写进 meta。
    样本里的账号别名已在那边打码、平台原文已过 runlog.redact，这里不再二次加工（二次打码会把 * 越抹越多）。
    """
    from . import checkin_failure_reason as cfr
    try:
        data = cfr.report_range(start, end, account_id)
    except ValueError as exc:              # 区间不合法 → 422（接口只认 ExportError）
        raise ExportError(str(exc)) from None
    out = []
    for item in data.get("reasons") or []:
        samples = " · ".join(
            " ".join(piece for piece in (
                str(sample.get("alias") or f"#{sample.get('account_id')}"),
                str(sample.get("checkin_date") or ""),
                str(sample.get("code") or ""),
                str(sample.get("message") or ""),
            ) if piece)
            for sample in (item.get("samples") or []))
        out.append({
            "label": item.get("label"),
            "reason": item.get("reason"),
            "count": item.get("count"),
            "share_pct": item.get("share_pct"),
            "accounts": item.get("accounts"),
            "first_at": item.get("first_at") or None,
            "last_at": item.get("last_at") or None,
            "samples": " ".join(samples.split())[:240] if samples else None,
        })
    truncated = len(out) > limit
    notes = list(data.get("notes") or [])
    notes.insert(0, "只导出根因汇总（每类一行）；要逐条失败记录请用 checkins 数据集")
    if account_id is not None:
        notes.append(f"已按账号 #{account_id} 过滤")
    window = data.get("window") or {}
    return out[:limit], truncated, {"start": window.get("from"), "end": window.get("to"), "notes": notes[:8]}


_BUILDERS = {
    "checkins": _checkin_rows,
    "ledgers": _ledger_rows,
    "expiries": _expiry_rows,
    "accounts": _account_rows,
    "cred_alerts": _cred_alert_rows,
    "backups": _backup_rows,
    "trends": _trend_rows,
    "failures": _failure_rows,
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
        "generated_at": meta.get("generated_at") or db.iso(db.now()),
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
    if dataset not in ALL_DATASETS:
        raise ExportError(f"dataset 只能是 {' / '.join(ALL_DATASETS)}")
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
    # 扩展三类的默认时间窗：不给范围就按近 30 天（含今天），并在 meta.notes 里说清楚是默认来的
    defaulted = False
    if dataset in NEW_DATASETS and not start_day and not end_day:
        end_day = _today()
        start_day = (date.fromisoformat(end_day) - timedelta(days=DEFAULT_RANGE_DAYS - 1)).isoformat()
        defaulted = True
    rows, truncated, extra = _BUILDERS[dataset](start_day, end_day, account_id, rows_limit)
    notes = list(extra.get("notes") or [])
    if defaulted:
        notes.insert(0, f"未指定时间范围：按该数据集的默认近 {DEFAULT_RANGE_DAYS} 天导出"
                        f"（{start_day} ~ {end_day}）")
    meta = {"dataset": dataset, "format": fmt, "rows": len(rows), "limit": rows_limit,
            "truncated": truncated,
            # start / end 是**文件里实际包含**的范围（趋势被 90 天上限截过时，这里是截后的窗口）
            "start": extra.get("start", start_day), "end": extra.get("end", end_day),
            "generated_at": db.iso(db.now()), "notes": notes, "range_defaulted": defaulted}
    if fmt == "csv":
        return {"text": to_csv(dataset, rows), "media_type": "text/csv; charset=utf-8",
                "filename": filename(dataset, "csv"), "meta": meta}
    return {"text": to_json(dataset, rows, meta), "media_type": "application/json; charset=utf-8",
            "filename": filename(dataset, "json"), "meta": meta}
