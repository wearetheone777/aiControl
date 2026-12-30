"""告警条目一键处理：每条未读告警给「最合适的下一步动作」，动作之后自动重查并把结论写回同一条。

背景（2026-12-29）：告警条已经把「哪条没处理」摆到首页，但每一行只说「有问题」——
``no_session`` 与 ``backup_drill_failed`` 长得一模一样，用户得自己去找入口。这一步把
「事件类型 → 下一步动作」写成一张表，并把动作之后的核验也收回到后端：

- **映射只写一处**：``ACTION_PLANS``（kind → primary + secondary）。接口把它随条目返回，
  面板只负责画；文案不在后端拼，给 ``label``（词条码），中英各一份，见
  ``frontend/dist/js/i18n.js`` / ``i18n-en.js`` 的 ``cred_alert_act_*``。
- **只导航，不动手**：动作是「把人送到入口」——重登向导 / 凭据编辑器 / 每日签到页 / 定时作业页。
  本模块**不重登、不改凭据、不签到、不跑演练**：动作期间 ``credential_watch.run`` /
  ``checkin_service.run_checkin`` / ``backup_drill_job.run`` 一次都不会被调（测试里用监视断言锁住）。
  真正的写操作仍由用户本人或面板上已有的显式按钮完成。
- **动作之后自动核验**：``act()`` 把当前状态重查一遍（仍然只调 ``cred_alert_center.collect()``，只读）：
  已解决 → 标已读归档，并把「用哪个动作解决的」写进这条告警；仍未解决 → 保留未读，
  把「本次动作 + 时间 + 结果」写进同一条（``last_attempt_*`` 列，老库由 db.migrate 自动补列）。
- 不改 ``cred_alert_center`` 的去重实现：本模块只调它的 ``collect`` / ``mark_read`` / ``summary``。
  也不动它的写入方（签到失败 / 演练台账各写各的），这里只读它们落下的结论。

刻意不做的事：不认识 ``kind`` 时不返回空（那会变成一行没有出口的告警），一律给「查看详情」兜底；
动作码不认识时拒绝（422），不静默按主按钮执行——错点一次不该悄悄改掉别人的尝试记录。
"""
from __future__ import annotations

from datetime import datetime

from .. import config, db
from . import cred_alert_center

# ---- 动作码（机器可读；界面文案码 = "cred_alert_act_" + 动作码）-------------------------
#: 打开重登向导（账号详情的「恢复步骤」：本人去客户端登录，aiControl 不代输密码 / 验证码）
RELIGIN = "relogin"
#: 从浏览器重导（账号详情的凭据编辑器：本机已登录的浏览器里扫这个账号的登录态）
BROWSER_REIMPORT = "browser_reimport"
#: 立即续期尝试（账号详情的「凭据续期」卡：自动续期状态与显式续期入口都在那里）
RENEW_NOW = "renew_now"
#: 查看续期记录（运行日志页：续期成功 / 失败、退避重试时刻都记在那里）
RENEW_LOG = "renew_log"
#: 重跑演练（定时作业页：备份还原演练的结论卡与显式执行入口）
DRILL_RERUN = "drill_rerun"
#: 查看演练详情（定时作业页的演练详情弹窗）
DRILL_DETAIL = "drill_detail"
#: 看失败样本（每日签到页的失败根因卡：按根因归类 + 打码样本）
FAIL_SAMPLES = "fail_samples"
#: 重跑该账号签到（每日签到页：重跑失败按钮，写操作由用户点）
RERUN_CHECKIN = "rerun_checkin"
#: 查看详情（未知 kind 的兜底：账号详情入口）
DETAIL = "detail"

ACTION_CODES = (RELIGIN, BROWSER_REIMPORT, RENEW_NOW, RENEW_LOG, DRILL_RERUN, DRILL_DETAIL,
                FAIL_SAMPLES, RERUN_CHECKIN, DETAIL)


def _action(code: str, page: str, act: str | None = None) -> dict:
    """一个动作：动作码 + 文案码 + 落点（页面 / 页内动作）。落点由前端解释，后端不发请求。"""
    route = {"page": page}
    if act:
        route["act"] = act
    return {"action": code, "label": f"cred_alert_act_{code}", "route": route}


#: kind → 主按钮 + 次按钮（**唯一一处**：接口返回值与测试都以它为准，不许在别处再写一张）
ACTION_PLANS = {
    cred_alert_center.NO_SESSION: {
        # 登录态没了：主按钮去重登向导，次按钮直接开凭据编辑器（本机浏览器里通常还有登录态）
        "primary": _action(RELIGIN, "accounts", "detail"),
        "secondary": _action(BROWSER_REIMPORT, "accounts", "credential"),
    },
    cred_alert_center.EXPIRED: {
        "primary": _action(RELIGIN, "accounts", "detail"),
        "secondary": _action(BROWSER_REIMPORT, "accounts", "credential"),
    },
    cred_alert_center.EXPIRING_SOON: {
        # 快到期：续期是自动的，主按钮把人送到续期卡（能看见还剩多久、能不能自动续），次按钮看续期记录
        "primary": _action(RENEW_NOW, "accounts", "detail"),
        "secondary": _action(RENEW_LOG, "runlog"),
    },
    cred_alert_center.RENEW_FAILED: {
        "primary": _action(RENEW_NOW, "accounts", "detail"),
        "secondary": _action(RENEW_LOG, "runlog"),
    },
    "backup_drill_inconsistent": {
        "primary": _action(DRILL_RERUN, "jobs"),
        "secondary": _action(DRILL_DETAIL, "jobs", "drill_detail"),
    },
    "backup_drill_failed": {
        "primary": _action(DRILL_RERUN, "jobs"),
        "secondary": _action(DRILL_DETAIL, "jobs", "drill_detail"),
    },
    "checkin_failure_streak": {
        "primary": _action(FAIL_SAMPLES, "checkins"),
        "secondary": _action(RERUN_CHECKIN, "checkins"),
    },
    "ledger_recon_diff": {
        # 对账差异：人工去账号详情核「签到记录 vs 积分流水」——两样数据都在那一页，
        # 本模块只报数，不改任何一条账（补流水 / 改签到记录仍由人显式决定）
        "primary": _action(DETAIL, "accounts", "detail"),
        "secondary": None,
    },
}

#: 认不出的 kind 的兜底：给「查看详情」，绝不给空白（空白 = 这一行没有出口，等于回到改之前）
FALLBACK_PLAN = {"primary": _action(DETAIL, "accounts", "detail"), "secondary": None}

#: 尝试记录落在告警行自己身上（老库自动补列，历史行为空 / 0）：动作、时间、结论、次数
ATTEMPT_COLUMNS = ("last_attempt_at", "last_attempt_action", "last_attempt_result",
                   "last_attempt_note", "attempt_count")
#: 尝试结论：已解决（该行随即归档）/ 仍未解决（保留未读）/ 已打开（只登记了入口，没有结论）
RESULT_RESOLVED = "resolved"
RESULT_UNRESOLVED = "unresolved"


def _now(now: datetime | None = None) -> datetime:
    current = now or config.now()
    return current.replace(tzinfo=None) if current.tzinfo is not None else current


def _stamp(now: datetime | None = None) -> str:
    return _now(now).isoformat(timespec="seconds")


def _field(row, name: str, default=None):
    """读一列：老库补列之前写下的行可能没有这一列，按默认值给（不抛 KeyError）。"""
    try:
        keys = row.keys()
    except AttributeError:
        keys = row if isinstance(row, dict) else ()
    return row[name] if name in keys else default


def plan_for(kind: str, account_id: int | None = None) -> dict:
    """这个类型的告警该给哪两个动作（主 + 次）。未知类型走兜底，永远不是空的。

    ``account_id`` 只往「账号详情 / 凭据编辑器」这类按账号落地的动作上补——日志页、签到页、作业页
    是全局面板，塞账号 id 进去也没人读，反而让落点看起来比实际更精确。
    """
    plan = ACTION_PLANS.get(str(kind or "")) or FALLBACK_PLAN
    out = {}
    for slot in ("primary", "secondary"):
        node = plan.get(slot)
        if not node:
            out[slot] = None
            continue
        route = dict(node.get("route") or {})
        if account_id and route.get("page") == "accounts":
            route["account_id"] = int(account_id)
        out[slot] = {"action": node["action"], "label": node["label"], "route": route}
    return out


def action_codes(kind: str) -> tuple:
    """这个类型允许的动作码（校验用：不认识的码一律拒，不静默当主按钮执行）。"""
    plan = plan_for(kind)
    return tuple(node["action"] for node in (plan["primary"], plan["secondary"]) if node)


def attempt_of(row) -> dict | None:
    """这一行上次尝试的结果（没试过 → None）。"""
    action = str(_field(row, "last_attempt_action", "") or "")
    at = _field(row, "last_attempt_at")
    if not action and not at:
        return None
    return {
        "action": action,
        "label": f"cred_alert_act_{action}" if action else "",
        "at": str(at or ""),
        "result": str(_field(row, "last_attempt_result", "") or ""),
        "note": str(_field(row, "last_attempt_note", "") or ""),
        "count": int(_field(row, "attempt_count", 0) or 0),
    }


def decorate(summary: dict) -> dict:
    """给 summary 的每一条补上「动作」与「上次尝试」。只加字段，不改 ``cred_alert_center`` 的口径。"""
    if not isinstance(summary, dict):
        return summary
    rows = {}
    ids = [int(item["id"]) for item in summary.get("items") or [] if item.get("id") is not None]
    if ids:
        marks = ",".join("?" for _ in ids)
        for row in db.all(f"SELECT * FROM cred_alerts WHERE id IN ({marks})", tuple(ids)):
            rows[int(row["id"])] = row
    for item in summary.get("items") or []:
        row = rows.get(int(item.get("id") or 0))
        item["actions"] = plan_for(item.get("kind"), item.get("account_id"))
        item["attempt"] = attempt_of(row) if row is not None else None
    return summary


def _alive_keys(items: list) -> set:
    """当前仍然成立的事件（账号 + 类型）。不比较日期：跨天遗留的未读只要问题还在就该给「没解决」。"""
    return {(int(item["account_id"]), str(item["kind"])) for item in items}


def act(alert_id: int, action: str, now: datetime | None = None) -> dict:
    """执行一条告警的「下一步动作」= 登记 + 只读核验，然后按结论归档或保留。

    **不重登、不改凭据、不签到、不跑演练**：这里只重查一次当前状态（``cred_alert_center.collect()``
    是只读聚合：不联网、不改账号、不发通知），再把结论写回这条告警。
    入口的打开由前端完成（``route`` 交给面板导航），所以这个函数在「用户点了按钮」时调用。

    返回：``{ok, id, resolved, action, attempt, summary}``——``summary`` 是归档/保留之后的最新未读清单，
    面板据此就地更新角标，不必再发一次请求。
    """
    row = db.one("SELECT * FROM cred_alerts WHERE id = ?", (int(alert_id),))
    if row is None:
        raise LookupError("告警不存在（可能已被归档或清理）")
    kind = str(row["kind"] or "")
    code = str(action or "").strip()
    if code not in action_codes(kind):
        raise ValueError(f"动作 {code or '（空）'} 不适用于 {kind or '（未知类型）'} 告警")
    now_dt = _now(now)
    stamp = _stamp(now_dt)
    current = cred_alert_center.collect(now_dt)          # 只读聚合：不联网、不改账号、不发通知
    alive = _alive_keys(current)
    resolved = (int(row["account_id"]), kind) not in alive
    # 本次尝试的结果：已解决记解决方式；没解决就记下「此刻的状态」，让下一次点开的人知道试过什么
    note = ""
    if not resolved:
        for item in current:
            if (int(item["account_id"]), str(item["kind"])) == (int(row["account_id"]), kind):
                note = str(item.get("reason_text") or "")
                break
    count = int(_field(row, "attempt_count", 0) or 0) + 1
    db.update("cred_alerts", int(row["id"]), {
        "last_attempt_at": stamp,
        "last_attempt_action": code,
        "last_attempt_result": RESULT_RESOLVED if resolved else RESULT_UNRESOLVED,
        "last_attempt_note": note[:300],
        "attempt_count": count,
    })
    if resolved:
        # 归档走既有入口（只调用，不改它的去重实现）：read_at 写上，这一条从此不再算未读
        cred_alert_center.mark_read(ids=[int(row["id"])], now=now_dt)
    attempt = {"action": code, "label": f"cred_alert_act_{code}", "at": stamp,
               "result": RESULT_RESOLVED if resolved else RESULT_UNRESOLVED,
               "note": note[:300], "count": count}
    return {"ok": True, "id": int(row["id"]), "kind": kind, "account_id": int(row["account_id"]),
            "resolved": resolved, "action": code, "attempt": attempt,
            "summary": decorate(cred_alert_center.summary(now=now_dt, sync=False))}
