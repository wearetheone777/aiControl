"""凭据告警收件箱：把「凭据要人处理」这件事落到面板首页，不依赖通知渠道是否配置。

背景（2026-12-29）：12-28 用户定了「通知渠道先不配」，于是千问 #39 的两条到期预警（提前 42.6h / 18.6h）
全部按 skipped 落库，界面上没有任何出口可以看见；账号在 12-29 02:05 静默过期。
没有通知渠道时，面板首页就是唯一出口——本模块负责把「未读告警」这件事落库、可数、可点掉。

红线与口径：
- **不复制判定**：状态与原因一律复用 ``credential_watch.inspect_credentials``（只读：不联网、不改账号、
  不发通知）与 ``accounts.status='expired'``；本模块不改 credential_watch 的告警生成与去重逻辑，
  也不动通知发送链路（``notifications`` 表只管「发出去没有」）。
- **未读落库**：去重键 = ``(owner_id, account_id, kind, event_date)``，见 ``KEY_COLUMNS``。
  同一天同一账号同一事件类型只算一条；换了日期（第二天仍未处理）就是新的一条未读——
  日期必须进键，历史上「去重键缺日期导致告警永不发」就是这么出的（见 test_cred_alert_badge 反向验证）。
- 已读由用户在面板上点开 / 点「标记已读」写入 ``read_at``；重启不丢（读的是库里的值，不用浏览器 localStorage）。
- 不存也不回传令牌、Cookie、密钥：只留别名 / 平台 / 结论句（经 ``runlog.redact`` 脱敏）。
- **原因给结构化 {code, params}**（2026-12-29 英文界面修复）：条目里的原因 / 剩余时间不再只是后端拼好的中文长句，
  而是 ``{"code": …, "params": {"hours": "42.6"}}``，与报告页 ``report_text.py`` 同一套口径——
  业务代码只说「哪一条、带什么参数」，整句由词条层按语言渲染。中文原文仍随条目返回（``reason_text`` /
  ``relative_text``），老前端与老库读回都能照旧显示；英文由前端按 code 渲染，未知 code 走英文兜底，
  绝不把中文丢给英文界面（英文界面曾出现「13 items凭据告警未读」这种中英混排）。
"""
from __future__ import annotations

import json
from datetime import datetime

from .. import config, db
from . import credential_watch, runlog

#: 需处理的事件类型（机器可读；界面文案见 KIND_LABELS）
NO_SESSION = "no_session"
EXPIRED = "expired"
EXPIRING_SOON = "expiring_soon"
RENEW_FAILED = "renew_failed"
KINDS = (NO_SESSION, EXPIRED, EXPIRING_SOON, RENEW_FAILED)
#: 非凭据类的系统告警（备份演练等）：同一个未读台账、同一套去重口径（键含日期），但**存活**
#: 由写入方自己维护——refresh() 的归档只归档凭据类 KINDS，不会把它们顺手标成已读。
SYSTEM_KINDS = ("backup_drill_inconsistent", "backup_drill_failed", "checkin_failure_streak",
                "cred_weekly_failed", "ledger_recon_diff")
KIND_LABELS = {
    NO_SESSION: "登录失效",
    EXPIRED: "凭据已失效",
    EXPIRING_SOON: "凭据即将到期",
    RENEW_FAILED: "续期失败",
    "backup_drill_inconsistent": "备份演练不一致",
    "backup_drill_failed": "备份演练失败",
    "checkin_failure_streak": "签到同根因连续失败",
    "cred_weekly_failed": "凭据健康周报生成失败",
    # 签到积分对账差异（2026-12-30）：签到得分与当日 signin 流水对不上，账目要人来核
    "ledger_recon_diff": "签到积分对账差异",
}

#: 英文侧的同一张映射（2026-12-29）：**键与 KIND_LABELS 必须一一对应**，认不出的 kind 走
#: KIND_LABEL_UNKNOWN_EN。英文界面按 kind 码取这一张（前端 js/i18n.js 的 ALERT_TEXT 同源同义），
#: 后端出英文文本（services/doctor_text）也取这一张——英文标签只有这一份，避免两处各说各的。
KIND_LABELS_EN = {
    NO_SESSION: "Signed out",
    EXPIRED: "Credential expired",
    EXPIRING_SOON: "Credential expiring soon",
    RENEW_FAILED: "Renewal failed",
    "backup_drill_inconsistent": "Backup drill found differences",
    "backup_drill_failed": "Backup drill failed",
    "checkin_failure_streak": "Repeated check-in failures (same root cause)",
    # 周报批次（dev 3468acd）新增的 kind：英文侧必须跟上，否则一一对应断言的英文界面会退成兜底
    "cred_weekly_failed": "Credential health weekly report failed",
    # 对账差异：英文侧必须跟上，否则英文界面会退成「Credential alert」（说的不是凭据）
    "ledger_recon_diff": "Check-in points reconciliation mismatch",
}
KIND_LABEL_UNKNOWN_EN = "Credential alert"

#: 去重键的列（顺序即 SQL 条件顺序）。**日期必须在里面**：缺日期 = 第二天起的新告警永远进不来。
KEY_COLUMNS = ("account_id", "kind", "event_date")

# ---- 结构化消息（code + 参数）：英文侧按 code 渲染，后端不拼英文句子 ------------------------
#: 相对时间三种结论的 code；params 只有 hours（保留一位小数，字符串）
RELATIVE_UNKNOWN = "relative.unknown"
RELATIVE_EXPIRED = "relative.expired"
RELATIVE_HOURS_LEFT = "relative.hours_left"
#: 原因认不出来时的 code（老库补列之前写下的行、或 credential_watch 新增了没登记的码）
REASON_UNKNOWN = "unknown"

#: 中文整句模板：**逐字等于改动前的原文**（相对时间、续期失败补充这两处是 cred_alert_center 自己拼的）。
#: 英文不在这里拼——英文由前端按 code 渲染（frontend/dist/js/i18n.js 的 ALERT_TEXT），
#: 这样后端只出口径、文案各语言各写一份，不会出现「半句中文 + 半句英文」。
TEXT_ZH = {
    RELATIVE_UNKNOWN: "到期时间未知",
    RELATIVE_EXPIRED: "已过期 {hours} 小时",
    RELATIVE_HOURS_LEFT: "还剩 {hours} 小时",
    "renew_failed": "续期已连续失败 {fails} 次",
    "renew_failed_retry": "续期已连续失败 {fails} 次，下次自动重试 {retry_at}",
}


def _msg(code: str, **params) -> dict:
    """一条结构化消息：``{code, params}``。params 只放数字 / 时间串 / 枚举码，绝不放拼好的句子。"""
    return {"code": str(code), "params": {key: value for key, value in params.items() if value is not None}}


def _render_zh(node: dict) -> str:
    """按中文模板渲染一条消息；没登记的 code 返回空串（调用方用后端给的原文兜底）。"""
    template = TEXT_ZH.get(str((node or {}).get("code") or ""))
    if template is None:
        return ""
    params = (node or {}).get("params") or {}
    return template.replace("{fails}", str(params.get("fails", "")))\
        .replace("{retry_at}", str(params.get("retry_at", "")))\
        .replace("{hours}", str(params.get("hours", "")))


def _now(now: datetime | None = None) -> datetime:
    current = now or config.now()
    return current.replace(tzinfo=None) if current.tzinfo is not None else current


def _stamp(now: datetime | None = None) -> str:
    return _now(now).isoformat(timespec="seconds")


def _relative_parts(hours) -> tuple[dict, str]:
    """相对时间 → (结构化消息, 中文原文)。绝对时间另给 expire_at。

    说清是「还剩」还是「已过期」，未知就写未知：两半都从同一个判断出来，英文与中文不可能各说各的。
    """
    if hours is None:
        return _msg(RELATIVE_UNKNOWN), _render_zh(_msg(RELATIVE_UNKNOWN))
    try:
        value = float(hours)
    except (TypeError, ValueError):
        return _msg(RELATIVE_UNKNOWN), _render_zh(_msg(RELATIVE_UNKNOWN))
    if value <= 0:
        node = _msg(RELATIVE_EXPIRED, hours=f"{abs(value):.1f}")
        return node, _render_zh(node)
    node = _msg(RELATIVE_HOURS_LEFT, hours=f"{value:.1f}")
    return node, _render_zh(node)


def _hours_param(value):
    """小时数参数：统一一位小数（英文模板里只会嵌这个字符串，不做二次格式化）。"""
    try:
        return f"{float(value):.1f}"
    except (TypeError, ValueError):
        return None


def _days_since(issued_at, now_dt: datetime):
    """凭据写入到现在过了几天（age_due_renewable 的参数）。解析不了就给 None，不猜。"""
    raw = str(issued_at or "").strip()
    if not raw:
        return None
    try:
        stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is not None:
        stamp = stamp.replace(tzinfo=None)
    return f"{round((now_dt - stamp).total_seconds() / 86400.0, 1)}"


def _reason_message(item: dict, now_dt: datetime) -> dict:
    """原因 → ``{code, params}``：code 沿用 credential_watch 的 ``reason_code``（可追溯），
    params 只从条目里取纯数据。整句由前端词条层按语言渲染（英文按 code，未知 code 走英文兜底）。"""
    code = str(item.get("reason_code") or "") or REASON_UNKNOWN
    if code == "recent_no_session":
        return _msg(code, hours=credential_watch.NO_SESSION_LOOKBACK_HOURS,
                    http=str(item.get("last_no_session_code") or "401"))
    if code in ("client_token_expired", "client_snapshot_stale"):
        hours = _hours_param(item.get("access_expires_in_hours"))
        if hours is None:
            hours = _hours_param(item.get("expires_in_hours"))
        return _msg(code, hours=None if hours is None else f"{abs(float(hours)):.1f}")
    if code in ("access_expiring_soon_renewable", "access_expiring_soon"):
        hours = _hours_param(item.get("access_expires_in_hours"))
        return _msg(code, hours=hours if hours is not None else _hours_param(item.get("expires_in_hours")))
    if code == "refresh_expiring_soon":
        return _msg(code, hours=_hours_param(item.get("refresh_expires_in_hours")))
    if code == "age_due_renewable":
        return _msg(code, days=_days_since(item.get("credential_issued_at"), now_dt))
    if code == "liveness_stale":
        days = item.get("days_since_auth_ok")
        last = str(item.get("last_auth_ok_at") or "")[:16].replace("T", " ")
        # 「从来没有成功过」与「最后一次成功在 X」是两种句子，给两个 code，英文不用拼接
        return _msg("liveness_stale_never" if not last else code,
                    days=str(int(days)) if isinstance(days, (int, float)) else None,
                    last=last or None)
    return _msg(code)


def _renew_failed_message(item: dict) -> dict | None:
    """续期失败的补充说明（没失败过就没有）：只在 params 里给次数与重试时刻，句子由词条层出。"""
    try:
        fails = int(item.get("renew_fail_count") or 0)
    except (TypeError, ValueError):
        fails = 0
    if fails <= 0:
        return None
    # 中文原文里带的是库里的原样时刻（曾是「，下次自动重试 2026-12-29T10:00:00」），这里不截断不换分隔符，
    # 免得中文表现跟着变；英文模板直接嵌这个 ISO 时刻，两边都读得懂
    retry_at = str(item.get("renew_retry_at") or "")
    return _msg("renew_failed_retry" if retry_at else "renew_failed", fails=fails, retry_at=retry_at or None)


def _kinds_for(item: dict) -> list:
    """这个账号现在要人处理哪几件事。

    一个账号可以同时有两件事（例：登录已失效 + 续期也失败过），它们恢复路径不同，各记一条。
    同一根因不重复计：``status='expired'`` 的账号只报「登录失效」，不再叠一条「凭据已失效」。
    """
    account_status = str(item.get("account_status") or "")
    state = str(item.get("state") or "")
    out = []
    if account_status == "expired":
        out.append(NO_SESSION)
    elif state == "expired":
        out.append(EXPIRED)
    elif state == "expiring_soon":
        out.append(EXPIRING_SOON)
    try:
        fails = int(item.get("renew_fail_count") or 0)
    except (TypeError, ValueError):
        fails = 0
    if fails > 0:
        out.append(RENEW_FAILED)
    return out


def collect(now: datetime | None = None) -> list[dict]:
    """当前所有「要人处理」的凭据事件（只读聚合，一份实现）。

    数据源只有一处：``credential_watch.inspect_credentials``（已失效 / 即将到期 / 正常 +
    原因 + 有效到期时间 + 续期失败次数 + 下一步动作），加上它已经算好的 ``account_status``。
    """
    now_dt = _now(now)
    report = credential_watch.inspect_credentials(now=now_dt)
    day = now_dt.date().isoformat()
    out = []
    for item in report.get("items") or []:
        kinds = _kinds_for(item)
        if not kinds:
            continue
        reason = str(item.get("reason") or "")
        detail = _renew_failed_message(item) if RENEW_FAILED in kinds else None
        if detail is not None:
            extra = _render_zh(detail)
            reason = f"{reason}；{extra}" if reason else extra
        reason_msg = _reason_message(item, now_dt)
        for kind in kinds:
            out.append({
                "account_id": int(item["account_id"]),
                "kind": kind,
                "event_date": day,
                "alias": str(item.get("alias") or ""),
                "platform": str(item.get("platform") or ""),
                # 原因是结构化消息（英文侧按 code 渲染）；中文原文另给一份，老前端 / 老库读回照旧
                "reason": reason_msg,
                "reason_detail": detail,
                "reason_text": runlog.redact(reason)[:500],
                "expire_at": item.get("effective_expires_at"),
                "expires_in_hours": item.get("expires_in_hours"),
                "action": str(item.get("next_action") or ""),
                "action_label": str(item.get("action_label") or ""),
                # 这个账号是按多少小时阈值判成临期的（与 credential_watch 同一份口径，只作留痕）
                "lead_hours": item.get("lead_hours"),
            })
    return out


def _key(item) -> tuple:
    """去重键的值（item 可以是待写入的 dict，也可以是库里读出来的行）。键的列只在 KEY_COLUMNS 里写一次。"""
    return tuple(item[col] for col in KEY_COLUMNS)


def _find(item: dict):
    """按去重键找已有行（列顺序取自 KEY_COLUMNS，改键只需改那一处）。"""
    where = " AND ".join(f"{col} = ?" for col in KEY_COLUMNS)
    return db.one(f"SELECT * FROM cred_alerts WHERE {where} ORDER BY id LIMIT 1", _key(item))


def refresh(now: datetime | None = None) -> dict:
    """把当前需处理项同步进未读台账（幂等）。

    - 键不存在 → 记一条未读；
    - 键已存在 → 只刷新展示字段（原因 / 到期时间 / 下一步），**不动 read_at 与 seen_at**，
      所以「点掉之后重启仍是已读」；
    - 账号当天已经处理好的（当天那条未读不再出现在当前清单里）→ 自动归档，不让角标一直挂着。
    """
    now_dt = _now(now)
    stamp = _stamp(now_dt)
    items = collect(now_dt)
    created = updated = archived = 0
    alive = set()
    for item in items:
        key = _key(item)
        if key in alive:
            continue
        alive.add(key)
        row = _find(item)
        payload = {"alias": item["alias"], "platform": item["platform"], "reason": item["reason_text"],
                   "reason_code": item["reason"]["code"],
                   "reason_params": json.dumps(item["reason"].get("params") or {}, ensure_ascii=False),
                   "reason_detail": json.dumps(item["reason_detail"], ensure_ascii=False) if item["reason_detail"] else "",
                   "expire_at": item["expire_at"], "expires_in_hours": item["expires_in_hours"],
                   "action": item["action"], "action_label": item["action_label"], "updated_at": stamp}
        if row is None:
            db.insert("cred_alerts", {**payload, "account_id": item["account_id"], "kind": item["kind"],
                                      "event_date": item["event_date"], "seen_at": stamp, "read_at": None})
            created += 1
            continue
        changes = {name: value for name, value in payload.items() if row[name] != value}
        if changes:
            db.update("cred_alerts", int(row["id"]), changes)
            updated += 1
    # 当天已不需要处理的未读 → 归档（read_at 写上），第二天若再出问题会记新的未读
    day = now_dt.date().isoformat()
    # 只归档凭据类：系统告警（SYSTEM_KINDS）由写入方自己归档，不能被这一轮同步顺手标成已读
    kind_slots = ",".join("?" for _ in KINDS)
    for row in db.all("SELECT id, account_id, kind, event_date FROM cred_alerts "
                      f"WHERE read_at IS NULL AND event_date = ? AND kind IN ({kind_slots})",
                      (day, *KINDS)):
        if _key(row) not in alive:
            db.update("cred_alerts", int(row["id"]), {"read_at": stamp})
            archived += 1
    return {"created": created, "updated": updated, "archived": archived, "candidates": len(items)}


def _field(row, name: str, default=""):
    """读一列：老库补列之前写下的行可能没有这一列，按默认值给（不抛 KeyError）。"""
    try:
        keys = row.keys()
    except AttributeError:
        keys = row if isinstance(row, dict) else ()
    return row[name] if name in keys else default


def _json_object(text) -> dict | None:
    """库里的 JSON 列 → dict；空串 / 坏数据一律 None（不因为一条老行把整页告警条弄挂）。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _entry(row) -> dict:
    kind = str(row["kind"] or "")
    code = str(_field(row, "reason_code") or "") or REASON_UNKNOWN
    params = _json_object(_field(row, "reason_params")) or {}
    detail = _json_object(_field(row, "reason_detail"))
    relative, relative_text = _relative_parts(_field(row, "expires_in_hours", None))
    return {
        "id": int(row["id"]),
        "account_id": int(row["account_id"]),
        "alias": str(row["alias"] or "") or f"#{int(row['account_id'])}",
        "platform": str(row["platform"] or ""),
        "kind": kind,
        "kind_label": KIND_LABELS.get(kind, "凭据告警"),
        # 原因给结构化 {code, params}；reason_text 是中文原文（老前端、老库读回照旧显示）
        "reason": {"code": code, "params": params},
        "reason_text": str(row["reason"] or ""),
        "reason_detail": detail,
        "expire_at": row["expire_at"],
        "expires_in_hours": row["expires_in_hours"],
        "relative": relative,
        "relative_text": relative_text,
        "event_date": str(row["event_date"] or ""),
        "action": str(row["action"] or ""),
        "action_label": str(row["action_label"] or ""),
        "seen_at": row["seen_at"],
        "read_at": row["read_at"],
    }


def summary(now: datetime | None = None, sync: bool = True) -> dict:
    """首页告警条的数据：未读条数 + 未读清单（按事件日期倒序）。

    ``sync=True``（默认）先把当前状态同步进台账，所以接口拿到的永远是「此刻」的结论；
    台账里只存结论句，不含任何令牌 / Cookie / 凭据路径。
    """
    if sync:
        refresh(now)
    rows = db.all("SELECT * FROM cred_alerts WHERE read_at IS NULL "
                  "ORDER BY event_date DESC, id DESC")
    items = [_entry(row) for row in rows]
    kinds = {kind: 0 for kind in (*KINDS, *SYSTEM_KINDS)}
    for item in items:
        kinds[item["kind"]] = kinds.get(item["kind"], 0) + 1
    accounts = {item["account_id"] for item in items}
    return {
        "ok": True,
        "unread": len(items),
        "accounts": len(accounts),
        "kinds": kinds,
        "items": items,
        "generated_at": _stamp(now),
        "marker": "见 panel 首页告警条：没有通知渠道时这里是唯一出口",
    }


def record(kind: str, *, reason: str, alias: str = "", platform: str = "", action: str = "",
           action_label: str = "", account_id: int = 0, event_date: str | None = None,
           now: datetime | None = None) -> dict:
    """写一条**系统告警**（备份演练结论等）到同一个未读台账，去重键仍是 KEY_COLUMNS（含日期）。

    与 refresh() 的分工：系统告警不参与「当前状态同步」——它没有「自己会恢复」这回事，
    所以由写入方在结论转好时调 archive() 显式归档；refresh() 的归档只碰凭据类 KINDS。
    同一天同一条（同 key）重复写入只刷新原因，不新增未读；用户点掉之后当天再次出问题会重新变未读
    （点掉不等于永久静音）。
    """
    now_dt = _now(now)
    day = str(event_date or now_dt.date().isoformat())
    stamp = _stamp(now_dt)
    key = {"account_id": int(account_id), "kind": str(kind), "event_date": day}
    payload = {"alias": str(alias or ""), "platform": str(platform or ""),
               "reason": runlog.redact(str(reason or ""))[:500],
               "action": str(action or ""), "action_label": str(action_label or ""),
               "updated_at": stamp}
    row = _find(key)
    if row is None:
        row_id = db.insert("cred_alerts", {**payload, **key, "expire_at": None, "expires_in_hours": None,
                                           "seen_at": stamp, "read_at": None})
        return {"created": True, "id": int(row_id), "reopened": False}
    changes = {name: value for name, value in payload.items() if row[name] != value}
    reopened = row["read_at"] is not None
    if reopened:
        changes["read_at"] = None
    if changes:
        db.update("cred_alerts", int(row["id"]), changes)
    return {"created": False, "id": int(row["id"]), "reopened": reopened}


def archive(kind: str, *, account_id: int = 0, event_date: str | None = None,
            now: datetime | None = None) -> int:
    """把某类系统告警当天的未读行标为已读（结论转好时由写入方调用）。返回归档条数。"""
    stamp = _stamp(now)
    day = str(event_date or _now(now).date().isoformat())
    rows = db.all("SELECT id FROM cred_alerts WHERE read_at IS NULL AND account_id = ? "
                  "AND kind = ? AND event_date = ?", (int(account_id), str(kind), day))
    for row in rows:
        db.update("cred_alerts", int(row["id"]), {"read_at": stamp})
    return len(rows)


def mark_read(ids=None, all_rows: bool = False, now: datetime | None = None) -> dict:
    """标记已读（用户点开 / 点「标记已读」）。

    ``all_rows=True`` 清空全部未读；给了 ``ids`` 就只清这几条。返回清完之后的最新汇总，
    前端据此直接把角标改成新数字，不必再发一次请求。
    """
    stamp = _stamp(now)
    if all_rows:
        db.execute("UPDATE cred_alerts SET read_at = ? WHERE read_at IS NULL", (stamp,))
    for raw in ids or []:
        try:
            row_id = int(raw)
        except (TypeError, ValueError):
            continue
        db.update("cred_alerts", row_id, {"read_at": stamp})
    return summary(now=now, sync=False)
