"""签到编排与积分记账。

原则：每日幂等（账号 + 日期唯一）、probe → checkin → balance、失败不盲目重试、全部留痕。
幂等只认终态：签上了、本来就签过、平台没有活动。失败 / 冷却 / 登录失效都不算，
同一天的补跑会重试，并原地更新同一条记录（attempts 加一），不会出现"早上失败、
中午补跑却报已签到"。
"""
from __future__ import annotations

import json
import random
import time
from datetime import date, datetime, timedelta

from .. import config, db, security
from ..adapters import registry
from ..adapters.base import OK_RESULTS, TERMINAL_RESULTS
from ..adapters.credentials import merge_update
from ..adapters.factory import REAL_ADAPTERS
from ..serialize import account as account_json
from . import account_identity, channel_service, checkin_retry, result_state, runlog
from . import settings as settings
from .locks import account_lock

# 测试里替换成记录函数，避免真的 sleep
_sleep = time.sleep


def jitter(index: int, total: int) -> None:
    """P1 错峰：多账号批量 / 调度执行时，账号之间随机等 1–N 秒（N=设置 checkin_jitter_seconds，0 关闭）。

    最后一个账号之后不等；只影响账号与账号之间，不改变单账号的执行逻辑。
    """
    if index >= total - 1:
        return
    limit = int(settings.get("checkin_jitter_seconds") or 0)
    if limit > 0:
        _sleep(random.randint(1, limit))

_LEDGER_SQL = ("INSERT INTO point_ledgers (account_id, ts, change, balance_after, reason, ref_id, note) "
               "VALUES (?,?,?,?,?,?,?)")
# 需要人看一眼的结果：面板的失败清单、总览的失败计数都按这个集合算（冷却也在其中，否则"还没到点"的账号会凭空消失）
PROBLEM_RESULTS = ("failed", "no_session", "no_entry", "device_rejected", "restricted", "channel_blocked", "cooldown")
# 小浣熊网页端领每日积分要过阿里云滑块：适配器把这个场景标成 manual + 这个码（需人工，不是失败也不进失败清单）
XHX_CAPTCHA_CODE = "captcha_required"
XHX_CLAIM_URL = "https://www.xiaohuanxiong.com/work"
# 小浣熊风控码（与 adapters/session_quota.py 的 RISK_CODES 同一口径）：
#   200109 = HTTP 429「检测到异常调用或非官方客户端访问，账号已临时限制使用，限制将在几小时后自动解除」
#            → 临时限制：退避后可再试；而且这时更该走官方客户端（裸 HTTP 发放正是被标记的原因）
#   200114 = HTTP 403 平台拒绝为该账号提供服务 → 平台侧不解除，重试不会变（保持终态）
XHX_RISK_CODES = ("200109", "200114")
XHX_RISK_TEMPORARY = "200109"


def get_account(account_id: int, include_trashed: bool = False):
    """按 id 取账号。回收站（软删除）里的账号默认视为不存在——所有执行链路
    （签到 / 续期 / 网关 / 抽奖 / 任务）都不会碰它，只有回收站接口能列与恢复。"""
    if include_trashed:
        return db.one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    return db.one("SELECT * FROM accounts WHERE id = ? AND status != 'deleted'", (account_id,))


def last_known_points(account_id: int) -> tuple[bool, int]:
    """(是否有流水, 最近一次已知余额)。流水只记活动增减，balance_after 才是平台上报的真实余额。"""
    row = db.one("SELECT balance_after FROM point_ledgers WHERE account_id = ? ORDER BY id DESC LIMIT 1",
                 (account_id,))
    return (row is not None, int(row["balance_after"]) if row else 0)


POINTS_AFTER_UNKNOWN_NOTE = "平台未在签到响应里返回余额，实时余额接口也没有取到"
# 老记录的说明：写入时（2026-12-26 01:27 前的版本）根本没有调实时余额接口，不能沿用上面那句
# 「实时余额接口也没有取到」——那是谎报，会把排查直接带偏（#38 / #48 就这样被误判成接口坏了）。
LEGACY_POINTS_AFTER_UNKNOWN_NOTE = ("这条签到记录写入时还没接平台实时余额接口（旧版本），签到后余额没有采集；"
                                    "点「刷新余额」即可补记平台真实余额")
# 签到后余额的口径：签到响应 / 平台实时余额接口 / 没有写请求时沿用签到前读数 / 未知
POINTS_AFTER_BASES = ("reported", "balance_api", "unchanged", "unknown")
# 商汤豌豆荚：经官方桌面客户端点「领取积分」时把「点之前那次余额」记在当天记录里。
# 平台把发放反映过来可能比回读窗口慢，下一次重跑只看到 already —— 没有这份基线，
# 那笔到账就会从记录里消失（2026-12-26 #41：余额 11002→11302，记录却是已签 +0）。
DESKTOP_CLAIM_KEY = "desktop_claim"
LATE_CREDIT_KEY = "late_credit_backfill"
# 每日积分额度兜底（平台没给 quota 时用来挡住「期间自己在别处买了积分」的误判）
LATE_CREDIT_DEFAULT_QUOTA = 300


def points_after_of(detail: dict, before, after, result: str) -> tuple[int | None, str]:
    """一条签到记录里「签到后余额」的可信值与口径；未知返回 (None, "unknown")。

    新记录按 detail 里写的 points_after_known / points_after_basis 判定。老记录没有这两个键，
    按已知缺陷推断——平台没在签到响应里给余额时曾被写成 0（2026-12-26 的 #38 / #48）：
      · ok / already 且 after=0、before>0 → 0 是占位符，判未知（不显示、不参与 delta）
      · 其它结果本次没有成功的写请求、余额不会变 → 按签到前读数显示，口径 unchanged
    真 0 余额（before 也是 0）与显式声明已知的记录原样保留。
    """
    if isinstance(detail, dict) and "points_after_known" in detail:
        if not detail.get("points_after_known"):
            return None, "unknown"
        return int(after or 0), str(detail.get("points_after_basis") or "reported")
    before_v, after_v = int(before or 0), int(after or 0)
    if after_v == 0 and before_v > 0:
        if result in ("ok", "already"):
            return None, "unknown"
        return before_v, "unchanged"
    return after_v, ""


def points_after_note(detail: dict) -> str:
    """「签到后余额未知」的原因文案（看板 points_note）：优先用记录里写的，老记录给默认说明。"""
    detail = detail if isinstance(detail, dict) else {}
    note = str(detail.get("points_unknown_reason") or "").strip()
    if note:
        return note
    # 没有 points_after_known 键 = 老版本写的记录：那时余额接口一次都没被调用过，不能照抄新口径的文案
    return POINTS_AFTER_UNKNOWN_NOTE if "points_after_known" in detail else LEGACY_POINTS_AFTER_UNKNOWN_NOTE


def backfill_points_after(account_id: int, points, source: str = "balance_api") -> bool:
    """平台实时余额接口读到了真值：把当天那条「签到后余额未知」的签到记录补记成真实余额。

    为什么需要：签到记录是终态（ok / already），当天不会再重跑，老版本写下的「未知」就永远没有机会
    被改正；而平台余额接口一直是好的（2026-12-26 直连取证：#38 = 6240.561、#48 = 15869.831）。
    只填空缺、不覆盖已知值：已有真值的记录（平台在签到响应里给了、或此前已补记过）一律不动。
    补记完同时写一条 source=source（默认 balance_api）的当天余额快照，看板与趋势按它取真值——
    区别于旧版本把「没取到」写成 0 的那类 reported 快照。
    """
    if points is None or isinstance(points, bool):
        return False
    try:
        value = int(round(float(points)))
    except (TypeError, ValueError):
        return False
    a = get_account(account_id)
    if not a:
        return False
    rec = db.one("SELECT * FROM checkin_records WHERE account_id = ? AND checkin_date = ?",
                 (account_id, config.today().isoformat()))
    if rec is None or rec["result"] not in ("ok", "already"):
        return False
    detail = db.loads(rec["detail_json"], {}) or {}
    known, _basis = points_after_of(detail, rec["points_before"], rec["points_after"], rec["result"])
    if known is not None:
        return False
    detail.pop("points_unknown_reason", None)
    detail["points_after_known"] = True
    detail["points_after_basis"] = source
    detail["points_after_backfilled"] = True
    detail["points_after_observed_at"] = db.now()
    with account_write_scope(a):
        db.update("checkin_records", rec["id"], {
            "points_after": value,
            "detail_json": json.dumps(runlog.redact_deep(detail), ensure_ascii=False)})
    from . import credit_service as credits
    credits.snapshot(account_id, value, source)
    return True


def backfill_late_credit(account_id: int, day: str, *, points: int, baseline: int, apply: bool = False) -> dict:
    """把「客户端领取迟到到账」补记进某账号某天的签到记录（历史数据修复，幂等，只动这一条）。

    只认一种证据组合（缺一条就 refused，宁可留着也不凭猜改历史）：
      · 当天 balance_samples 同时出现过 baseline 与 baseline+points；
      · 这条记录的 points_after 已经是 baseline+points（说明它就是到账之后读的那次）。
    幂等：detail 里写了 late_credit_backfill 就不再改；流水靠 signin:{账号}:{日期} 唯一引用，
    原来那条与到账完全对应的 adjust（余额校准）改口径为 signin 而不是再加一条，合计不变。
    """
    points, baseline = int(points or 0), int(baseline or 0)
    if points <= 0 or baseline <= 0:
        return {"status": "refused", "reason": "bad_args"}
    a = get_account(account_id, include_trashed=True)
    rec = db.one("SELECT * FROM checkin_records WHERE account_id = ? AND checkin_date = ?", (account_id, str(day)))
    if a is None or rec is None:
        return {"status": "no_record", "account_id": account_id, "day": str(day)}
    detail = db.loads(rec["detail_json"], {}) or {}
    if detail.get(LATE_CREDIT_KEY):
        return {"status": "already_backfilled", "record_id": rec["id"], "gained": int(rec["gained_points"] or 0)}
    if rec["result"] not in ("already", "failed") or int(rec["gained_points"] or 0) != 0:
        return {"status": "refused", "reason": "not_a_zero_gain_record", "record_id": rec["id"]}
    after_target = baseline + points
    if int(rec["points_after"] or 0) != after_target:
        return {"status": "refused", "reason": "points_after_mismatch", "record_id": rec["id"],
                "points_after": int(rec["points_after"] or 0), "expected": after_target}
    samples = [int(r["balance"]) for r in db.all(
        "SELECT balance FROM balance_samples WHERE account_id = ? AND substr(ts, 1, 10) = ? ORDER BY ts, id",
        (account_id, str(day)[:10]))]
    if baseline not in samples or after_target not in samples:
        return {"status": "refused", "reason": "evidence_missing", "record_id": rec["id"],
                "balance_samples": samples}
    signin_ref = f"signin:{account_id}:{day}"
    ledger_hit = db.one("SELECT id FROM point_ledgers WHERE account_id = ? AND ref_id = ?", (account_id, signin_ref))
    reclassify = None
    if ledger_hit is None:
        row = db.one("SELECT id FROM point_ledgers WHERE account_id = ? AND reason = 'adjust' AND change = ? "
                     "AND balance_after = ? AND substr(ts, 1, 10) = ? ORDER BY id DESC LIMIT 1",
                     (account_id, points, after_target, str(day)[:10]))
        reclassify = int(row["id"]) if row is not None else None
    before = {"result": rec["result"], "gained_points": int(rec["gained_points"] or 0),
              "points_before": int(rec["points_before"] or 0), "points_after": int(rec["points_after"] or 0),
              "channel": str(rec["channel"] or ""), "attempts": int(rec["attempts"] or 0)}
    after = {"result": "ok", "gained_points": points, "points_before": baseline, "points_after": after_target,
             "channel": "cdp"}
    plan = {"status": "planned", "record_id": int(rec["id"]), "account_id": account_id, "day": str(day),
            "before": before, "after": after, "balance_samples": samples,
            "ledger_reclassify": reclassify, "ledger_signin_ref": signin_ref}
    if not apply:
        return plan
    new_detail = dict(detail)
    new_detail.update(channel="cdp", granted=True, source="platform_client", source_label="平台客户端领取")
    if not new_detail.get("status"):
        new_detail["status"] = "claimed"
    new_detail[LATE_CREDIT_KEY] = {
        "points": points, "baseline": baseline, "points_after": after_target, "backfilled_at": db.now(),
        "evidence": {"baseline": baseline, "points_after": after_target, "balance_samples": samples,
                     "record_attempts": before["attempts"], "record_finished_at": str(rec["finished_at"] or ""),
                     "ledger": ("reclassified" if reclassify else ("existing_signin" if ledger_hit else "none"))}}
    with account_write_scope(a):
        with db.tx() as c:
            c.execute("UPDATE checkin_records SET result = 'ok', gained_points = ?, points_before = ?, "
                      "points_after = ?, channel = 'cdp', detail_json = ? WHERE id = ?",
                      (points, baseline, after_target,
                       json.dumps(runlog.redact_deep(new_detail), ensure_ascii=False), rec["id"]))
            if reclassify:
                c.execute("UPDATE point_ledgers SET reason = 'signin', ref_id = ?, note = ? WHERE id = ?",
                          (signin_ref, registry.platform_name(a["platform"]), reclassify))
    return {**plan, "status": "applied"}


def account_write_scope(account):
    """按「账号属主」绑定写作用域（multi）：代操作写出的子表行归属跟随账号，而不是操作人。

    管理员请求的 owner 是 None（读全部），db 层的 owner 重写因此不激活：`db.insert` 会用
    write_owner（管理员自己）写行、`tx()` 里的原生 SQL 直接落到 owner_id=0——两种都错，
    用户按自己的 owner 过滤时看不到这些记录与流水。后台线程 / 网关转发这类没有作用域的调用
    同样落 0。行为同「作用域高风险入口收口批」（8a91e16）的信用 / 登录链路：逐账号绑定。

    account 可以是账号行（sqlite3.Row / dict），也可以是账号 id。取不到归属时原样沿用当前
    作用域——不能把作用域切丢，否则写会从「用户本人」退回 owner_id=0。
    """
    owner = None
    if config.AUTH_MODE == "multi":
        if isinstance(account, int) and not isinstance(account, bool):
            row = db.one("SELECT owner_id FROM accounts WHERE id = ?", (int(account),))
            owner = int(row["owner_id"] or 0) if row is not None else None
        elif account is not None:
            try:
                owner = int(account["owner_id"] or 0)
            except (TypeError, KeyError, IndexError, ValueError):
                owner = None
    if owner is None:
        return db.owner_scope(db.current_owner(), write_owner=db.current_write_owner())
    return db.owner_scope(owner, write_owner=owner)


def _streak_from_days(days) -> int:
    """给一组「签上了的日期」，从今天往前数连续天数（本地推算的唯一实现）。"""
    streak, d = 0, config.today()
    while d.isoformat() in days:
        streak += 1
        d -= timedelta(days=1)
    return streak


def _calc_streak(account_id: int) -> int:
    """从本地签到记录推算连续天数（适配器没有上报时的兜底）。在客户端自己签过、这里记成"已签"的日子也算。"""
    days = {r[0] for r in db.all(
        "SELECT DISTINCT checkin_date FROM checkin_records WHERE account_id = ? AND result IN ('ok', 'already')",
        (account_id,))}
    return _streak_from_days(days)


def streak_source_of(detail) -> str:
    """签到记录 detail 里的连续天数来源（reported / local / platform_checkin / local_daily_points）。

    老记录没有这个字段时返回空串：来源不明就不编——不能把平台没上报过的天数标成 reported。
    签到看板（/api/checkins/daily）与账号概览（/api/accounts）都走这里，同一份记录两处标签不会不一样。
    """
    if not isinstance(detail, dict):
        return ""
    return str(detail.get("streak_source") or "")


def _recover_bound_session(a) -> bool:
    """独立会话原则下，签到这边不再拿客户端快照/浏览器会话去恢复账号库凭据。

    WorkBuddy 的 refreshToken 一次性轮换：把客户端快照里的会话写进账号库，两个消费者各续一次
    就会互相吊销（2026-12-24 01:28 事故）。账号库凭据失效就如实标待重登；客户端那条会话由客户端
    自己续期，互不干扰。保留函数名给旧调用方，固定返回 False。
    """
    return False


def save_credential(a, patch: dict) -> list[dict]:
    """适配器续期后产生的新凭据合回账号库并重新加密；refreshToken 多为一次性轮换，不回写下次就失效。

    账号绑定了客户端快照时，顺手把新 token 写回快照（只 Trae / Qoder 能离线重新加密）。
    返回回写结果列表，供任务明细 / 面板展示；快照写失败不影响账号库里的新凭据。
    """
    try:
        current = json.loads(security.decrypt(a["credential_ref"]) or "{}")
    except ValueError:
        current = {}
    merged = merge_update(current if isinstance(current, dict) else {}, patch)
    from . import credential_service, locks    # 延迟导入：credential_service 依赖本模块

    def write() -> None:
        db.update("accounts", a["id"], {
            # 续期拿到的新令牌同时刷新"凭据写入时刻"，F16 的令牌年龄从这里重新起算
            **credential_service.credential_fields(json.dumps(merged, ensure_ascii=False)),
            "last_checkin_at": db.now()})

    try:
        with locks.process_lock(a["id"]):      # 写入与别的进程的续期互斥（refresh_account 持锁期间再调到这里可重入）
            write()
    except locks.LockBusy:
        # 等太久没拿到跨进程锁：刚轮换到的 refreshToken 不能弄丢——照常落库，并留一行日志
        runlog.warn("credential", f"账号 #{a['id']} 的跨进程锁繁忙，凭据回写没有等锁、直接落库")
        write()
    try:
        from ..switcher import sync as switcher_sync
        return switcher_sync.write_back(a, merged)
    except Exception as e:          # 快照回写是尽力而为：账号库里的新凭据已经落库
        return [{"ok": False, "message": f"快照回写失败：{type(e).__name__}: {e}"}]


def mark_status(a, status: str, reason: str = "") -> dict:
    """账号状态变成失效 / 受限：记下来并发告警。已经是这个状态的不重复报。

    返回告警的送达结果（notifier.emit_verified：status / sent / delivered / problem）——告警没发出去这件事
    本身要可观测，调用方与运行日志都看得见。
    """
    if status == "restricted":
        # F42 补：受限是出口层面的信号——同平台、同出口的兄弟账号跟着避让一段。放在「已经是受限」的
        # 早退之前：上一段关联冷却到期后再次被判受限，要能重新起一段（没到期时不会续时，见 proxy_service）
        from . import proxy_service
        proxy_service.on_restricted(a["id"], reason)
    if a["status"] == status:
        return {"status": "unchanged", "sent": False, "delivered": True, "problem": ""}
    db.update("accounts", a["id"], {"status": status})
    from . import notifier
    return notifier.account_event("no_session" if status == "expired" else "restricted", a, reason)


def mark_restricted(account_id: int) -> None:
    """平台明确说账号受限（如 WorkBuddy 的 11140）：标记后任务不再调度它，测试连接通过时自动恢复。

    签到、任务动作、网关测活都走这里；同出口兄弟账号的关联冷却由 mark_status 统一触发。
    """
    a = get_account(account_id)
    if a:
        mark_status(a, "restricted")


def _record_detail(res, platform_name: str, channel: str = "") -> dict:
    """落库的 detail：成功 / 失败清单（面板沿用）加原始 message，补跑和排错都要用。

    续期产生的新凭据不能进来：这张表经 /api/checkins 原样返回，也会进备份。
    """
    detail = {key: value for key, value in res.detail.items() if key != "credential_update"}
    ok = res.result in ("ok", "already")
    problem = res.message if res.result in ("failed", "no_session", "no_entry", "device_rejected") else ""
    detail.setdefault("succeeded", [platform_name] if ok else [])
    detail.setdefault("failed", [problem] if problem else [])
    detail["message"] = res.message
    if channel:
        detail.setdefault("channel", channel)     # 这次实际走的通道，面板写着"经 HTTP 接口 / 经客户端接管"
    if res.retry_after:
        detail["retry_after"] = res.retry_after
    if res.checkin_after:
        detail["checkin_after"] = res.checkin_after
    return runlog.redact_deep(detail)      # F95 补：这张表经 /api/checkins 原样返回、也进备份，整包脱敏


def _with_attempt_log(detail: dict, existing, attempts: int, res, exec_ms: int | None = None) -> dict:
    """每次尝试都留一条：第几次、结果码、平台原文、这次发没发写请求、（有的话）这次执行多久。

    exec_ms 是这一次执行的毫秒数（单调时钟，从进签到流程到落库；不含退避等待与排队）。
    同时写进 detail.exec_ms（质量报表只认它）与 attempts_log[].ms（逐次可见）。

    为什么要在同一条记录里再存一份：checkin_records 每天只有一条（账号 + 日期唯一），
    attempts 只记得「一共试了几次」，看不到中间为什么失败。面板 / 排查要的是
    「第 1 次 503 network busy，第 2 次成了」这样的过程，所以 detail 里单独存 attempts_log；
    最终状态仍然只看记录本身的 result（= 最后一次尝试的结论），不把中间失败写成终态失败。
    """
    log = []
    if existing is not None:
        previous = db.loads(existing["detail_json"], {}) or {}
        log = list(previous.get("attempts_log") or [])
    entry = {"n": int(attempts), "at": db.now(), "result": str(res.result or ""),
             "code": str(res.code or ""), "message": runlog.redact(res.message),
             "writes": int(res.writes or 0)}
    if exec_ms is not None:
        entry["ms"] = int(exec_ms)
        detail["exec_ms"] = int(exec_ms)      # 执行耗时只认这一项（质量报表的 duration 样本）
    log.append(entry)
    detail["attempts_log"] = log[-checkin_retry.MAX_LOG:]
    return detail


def _outcome(base: dict, res, gained: int = 0, before: int = 0, after: int = 0, attempts: int = 1,
             channel: str = "") -> dict:
    return {**base, "result": res.result, "gained_points": gained, "points_before": before,
            "points_after": after, "message": runlog.redact(res.message), "code": res.code, "attempts": attempts,
            "retry_after": res.retry_after, "checkin_after": res.checkin_after, "channel": channel}


def _stale_terminal(a, existing) -> bool:
    """当天结论比当前凭据更早：说明中途换过凭据（重新登录 / 重新导入），旧结论不再可信。

    失败 / 未开放 / 设备被占这类终态允许当天重跑一次（结果原地更新同一条记录）；
    ok / already 不算过期，照旧幂等跳过。
    """
    if existing["result"] in ("ok", "already"):
        return False
    issued = str((a["credential_issued_at"] if "credential_issued_at" in a.keys() else "") or "")
    finished = str(existing["finished_at"] or "")
    return bool(issued and finished and issued > finished)


NO_ACTIVITY_RESULTS = ("inactive", "unsupported", "no_entry", "skipped")


def stale_failure(a, existing) -> bool:
    """当天那条记录是失败类结论、且发生在当前凭据写入之前：换过凭据后旧失败不再算今日失败。

    与 run_checkin 的 _stale_terminal 同口径（旧结论允许当天重跑）；只收失败类结果——
    inactive / unsupported / no_entry 不是「失败」，诊断面板照原样显示「无可领」。
    """
    if existing is None or existing["result"] in ("ok", "already"):
        return False
    if existing["result"] in NO_ACTIVITY_RESULTS:
        return False
    return _stale_terminal(a, existing)


def run_checkin(account_id: int, wait_budget: int | None = None) -> dict:
    """对单个账号执行签到。当天已有终态结果直接返回；否则执行并写入 / 更新当天那一条记录。

    同一个账号串行执行：refreshToken 是一次性轮换，并发续期会互相作废。
    """
    with account_lock(account_id):
        # 管理员（owner=None）/ 后台线程代操作：记录与流水归属必须跟账号属主，不能落管理员或 0
        with account_write_scope(account_id):
            out = _run_checkin(account_id)
            # 可重试失败（网络 / 5xx / 超时 / 平台短暂异常）按退避策略再试；终态失败一次都不重试。
            # 每次尝试都在 _run_checkin 里落一条记录（detail.attempts_log），最终状态取最后一次。
            if str(out.get("platform") or "") not in checkin_retry.INLINE_RETRY_EXEMPT_PLATFORMS:
                out = checkin_retry.run_with_backoff(out, lambda: _run_checkin(account_id), sleep=_sleep,
                                                     wait_budget=wait_budget)
            if out.get("platform") == "qoder" and out.get("code") != "rotation":
                try:
                    from . import qoder_rotation
                    qoder_rotation.record(account_id, out)
                except Exception:
                    pass              # 轮换记录是附加信息，失败不影响签到结论
            return _with_daily_lottery(account_id, out)


# 跟着每日签到自动跑的免费抽奖：只收「平台托管次数、抽一次不花本地积分」的平台。
# 本地奖池（cost_points > 0）不在白名单里——自动抽就等于替用户花积分。
DAILY_FREE_LOTTERY_PLATFORMS = ("badazi",)


def _lottery_summary(units: list[dict]) -> dict:
    """把 runner 的抽奖动作结果压成签到明细里那一行（结果 / 中奖分 / 奖品 / 跳过数）。"""
    live = [unit for unit in units if not unit.get("skipped")]
    drawn = [unit for unit in live if unit.get("result") == "ok"]
    won = sum(int(unit.get("gained_points") or 0) for unit in units)
    if not live:
        # 当天已经有记录：抽成功的报「跳过」，失败 / 结果未知的原样报出来（并注明不再重发）
        waiting = [unit for unit in units if unit.get("result") not in ("ok", "already")]
        if waiting:
            result = str(waiting[0].get("result") or "failed")
            message = "；".join(str(unit.get("message") or "") for unit in waiting)
        else:
            result, message = "skipped", "今天已经抽过，跳过"
    elif drawn:
        result = "ok" if len(drawn) == len(live) else "partial"
        message = "；".join(str(unit.get("message") or "") for unit in drawn)
    else:
        result = str(live[0].get("result") or "failed")
        message = "；".join(str(unit.get("message") or "") for unit in live)
    prize = ""
    if drawn:
        detail = drawn[0].get("detail")
        prize = str(detail.get("prize") or "") if isinstance(detail, dict) else ""
    return {"result": result, "message": runlog.redact(message), "won_points": won,
            "draws": len(drawn), "skipped": len(units) - len(live),
            "failed": sum(1 for unit in live if unit.get("result") != "ok"), "prize": prize,
            "targets": [{"lottery_id": unit.get("target"), "result": unit.get("result"),
                          "won_points": int(unit.get("gained_points") or 0),
                          "message": runlog.redact(str(unit.get("message") or ""))} for unit in units]}


def daily_free_lottery(account_id: int, platform: str) -> dict | None:
    """签到之后的每日免费抽奖：直接复用 runner 的 lottery 动作（同一个幂等键、同一套记账）。

    不需要抽的时候返回 None，什么都不写：平台不在白名单、dry_run、该平台没有启用中的抽奖活动。
    抽奖失败只回到摘要里，绝不抛出——签到结论由签到自己决定。
    """
    if platform not in DAILY_FREE_LOTTERY_PLATFORMS or config.DRY_RUN:
        return None
    if db.one("SELECT 1 FROM lotteries WHERE platform = ? AND enabled = 1 LIMIT 1", (platform,)) is None:
        return None
    from . import runner                       # 延迟导入：runner 依赖本模块
    try:
        units = runner.run_action(account_id, "lottery")
    except Exception as e:                     # noqa: BLE001 - 抽奖是附加步骤，任何异常都不许冒到签到
        return {"result": "failed", "message": runlog.redact(f"{type(e).__name__}: {e}"),
                "won_points": 0, "draws": 0, "skipped": 0, "failed": 1, "prize": "", "targets": []}
    return _lottery_summary(list(units or []))


def _with_daily_lottery(account_id: int, out: dict) -> dict:
    """签到收尾：签上了（ok / already）就顺手把当天的免费抽奖抽掉。

    只写两处：返回值里的 lottery 摘要，和当天签到记录 detail_json 的同名字段。
    签到自己的 result / gained_points / points_before / points_after / message 一律不动，
    抽奖的失败也不进 detail.failed —— 抽奖与签到分别归类，抽奖失败不许把签到弄成失败。
    """
    if out.get("result") not in ("ok", "already"):
        return out
    summary = daily_free_lottery(account_id, str(out.get("platform") or ""))
    if summary is None:
        return out
    out["lottery"] = summary
    try:
        rec = db.one("SELECT id, detail_json FROM checkin_records WHERE account_id = ? AND checkin_date = ?",
                     (account_id, config.today().isoformat()))
        if rec is not None:
            detail = db.loads(rec["detail_json"], {}) or {}
            detail["lottery"] = summary
            db.update("checkin_records", rec["id"],
                      {"detail_json": json.dumps(runlog.redact_deep(detail), ensure_ascii=False)})
    except Exception as e:                     # noqa: BLE001 - 明细写失败不影响签到结论
        runlog.exception("task", f"签到明细写入抽奖结果失败：{type(e).__name__}: {e}")
    return out

def _run_checkin(account_id: int) -> dict:
    a = get_account(account_id)
    base = {"account_id": account_id, "platform": a["platform"] if a else "",
            "alias": a["alias"] if a else ""}
    if not a:
        return {**base, "result": "failed", "gained_points": 0, "points_before": 0,
                "points_after": 0, "message": "账号不存在"}

    todays = config.today().isoformat()
    existing = db.one("SELECT * FROM checkin_records WHERE account_id = ? AND checkin_date = ?",
                      (account_id, todays))
    if existing and existing["result"] in TERMINAL_RESULTS and not _stale_terminal(a, existing):
        # 签上了按"已签到"返回；没有活动 / 设备被占则原样返回当时的结论，不包装成成功
        done = existing["result"] == "ok"
        existing_detail = db.loads(existing["detail_json"], {}) or {}
        rep_streak = int(existing["streak_days"] or 0)
        # 老记录里「平台没给余额被写成 0」的那类，回给调用方时按未知（None），别把 0 当真值传出去
        after_value, _after_basis = points_after_of(existing_detail, existing["points_before"],
                                                    existing["points_after"], existing["result"])
        return {**base, "result": "already" if done else existing["result"], "gained_points": 0,
                "points_before": existing["points_before"], "points_after": after_value,
                "message": "今日已签到（幂等跳过）" if done else existing_detail.get("message", ""),
                "code": str(existing["code"] or ""), "attempts": existing["attempts"],
                "retry_after": int(existing_detail.get("retry_after") or 0),
                "checkin_after": str(existing_detail.get("checkin_after") or ""),
                "streak_days": rep_streak,
                "streak_source": str(existing_detail.get("streak_source") or ("reported" if rep_streak else "local")),
                "channel": (existing["channel"] if "channel" in existing.keys() else "")
                           or existing_detail.get("channel", "")}
    attempts = (existing["attempts"] or 1) + 1 if existing else 1

    if a["platform"] == "qoder":
        # F06：国际版每台设备每天限领一个账号——按设备分组、按账号顺序每天轮换，
        # 没轮到的账号不发请求，只把「今天轮到谁 / 本账号下次哪天」带回去。
        from . import qoder_rotation
        decision = qoder_rotation.gate(account_id)
        if decision.get("applicable") and not decision.get("allowed"):
            return {**base, "result": "cooldown", "gained_points": 0, "points_before": 0, "points_after": 0,
                    "message": decision.get("message", ""), "code": "rotation", "attempts": attempts,
                    "retry_after": int(decision.get("retry_after") or 0)}

    adapter = channel_service.build(a, dry_run=config.DRY_RUN)
    started = db.now()
    # 这一次执行真正花了多久：从此刻到落库。用单调时钟（不受系统时间调整影响），
    # 也不含退避等待与跨补跑的排队——checkin_records.started_at → finished_at 那个区间
    # 是「当天第一次尝试开始 → 最后一次写入」，含排队与等待，不能当执行耗时
    # （2026-12-28 验收：平均 42794.9 秒 / P95 76404.9 秒就是这么算出来的）。
    mark = time.monotonic()

    def elapsed_ms() -> int:
        return int(round((time.monotonic() - mark) * 1000))

    def keep_credential(res) -> None:
        if res.detail.get("credential_update"):
            notes = save_credential(a, res.detail["credential_update"])
            if notes:
                res.detail["snapshot"] = notes

    def channel_now() -> str:
        """这次实际走的通道；链路回退后 adapter.active 已经指向切过去的那条"""
        return channel_service.actual_channel(adapter)

    def no_session(res) -> dict:
        keep_credential(res)
        channel = channel_now()
        detail = _record_detail(res, adapter.platform_name, channel)
        detail = _with_attempt_log(detail, existing, attempts, res, exec_ms=elapsed_ms())
        _write_record(a, existing, todays, started, res, detail, 0, 0, 0, 0, attempts, channel)
        mark_status(a, "expired", res.message)
        return _outcome(base, res, attempts=attempts, channel=channel)

    # probe：登录态检查；失效先自动恢复一次（快照续期 / 账号库凭据 / 浏览器登录态），
    # 恢复成功就用新凭据重试，仍失效才只记账并标记账号，不触发签到
    probe = adapter.probe()
    if probe.result == "no_session" and _recover_bound_session(a):
        a = get_account(account_id) or a
        adapter = channel_service.build(a, dry_run=config.DRY_RUN)
        probe = adapter.probe()
    if probe.result == "no_session":
        return no_session(probe)
    if probe.result == "restricted":
        mark_restricted(account_id)
    keep_credential(probe)

    # 签到前积分：优先平台上报值，否则用本地最近已知余额
    bal = adapter.balance()
    keep_credential(bal)
    reported = bal.detail.get("points")
    has_ledger, local_before = last_known_points(account_id)
    # 签到前读数是不是平台真值：只有 balance() 真的给了数字才算；否则 points_before 只是本地流水累计，
    # 不能拿来当「余额没变」的证据（qwenwork 无签到接口 + 余额读失败时曾因此写 local=0 快照）。
    points_before_known = isinstance(reported, (int, float)) and not isinstance(reported, bool)
    points_before = int(reported) if points_before_known else local_before

    if a["platform"] == "xiaohuanxiong":
        # 小浣熊每日积分：客户端真实点击优先、客户端不可用才发 HTTP 发放、风控码退避 / 终态，
        # 全部在 xhx_daily_points_checkin 里收口（和「小浣熊每日任务」共用同一条路径，
        # 免得两处各判断一次「要不要走客户端」）。
        res = xhx_daily_points_checkin(adapter, points_before)
    else:
        res = adapter.checkin()
    # 商汤豌豆荚：当天点过客户端领取、平台稍后才记账 —— 平台这次回 already 时把这笔到账补进记录，
    # 不能只写「已签 +0」而把余额实际涨的 300 丢掉（2026-12-26 #41）。
    if a["platform"] == "xiaohuanxiong" and res.result == "already":
        res, points_before = _settle_late_credit(res, existing, reported, points_before)
    if res.result == "no_session":
        return no_session(res)
    if res.result == "restricted":
        mark_restricted(account_id)
    keep_credential(res)
    # 适配器明确给了到账数额就用它（余额查不到的平台也能记账）；否则按前后余额差算
    if res.result == "ok":
        gained = res.gained_points or max(0, (res.points_after or points_before) - points_before)
    else:
        gained = 0
    # 签到后余额取数优先级：签到响应 → 平台自己的实时余额接口 → 未知。
    # 「没拿到」绝不能当 0：平台不返回余额时写 0 会算出 -15470 这种假跌幅（2026-12-26 用户报的缺陷）。
    points_after, after_basis = res.points_after, "reported"
    after_bal = None
    after_bal_failure: dict = {}
    if points_after is None:
        if res.result not in ("ok", "already") or (res.result == "already" and points_before_known):
            # 没有成功的写请求（无活动 / 失败 / 冷却 / 已签）：余额不会变，按签到前那次读数。
            # 但签到前读数必须是平台真值；本地流水累计（常见 0）不能当余额，未知就保持未知。
            if points_before_known:
                points_after, after_basis = points_before, "unchanged"
        else:
            # 签到响应里没带余额：调平台自己的实时余额接口（与 /api/accounts/{id}/points 同一实现）
            after_bal = adapter.balance()
            keep_credential(after_bal)
            got = after_bal.detail.get("points") if after_bal.result == "ok" else None
            if isinstance(got, (int, float)) and not isinstance(got, bool):
                points_after, after_basis = int(round(got)), "balance_api"
            if after_bal.result != "ok":
                # 这次余额接口为什么没取到要留住：否则「未知」永远只有一句笼统的文案，
                # 下次排查又得从头猜（2026-12-26 就是因为没留证据，把好接口当成了坏的）。
                after_bal_failure = {"result": after_bal.result, "code": str(after_bal.code or ""),
                                     "message": runlog.redact(after_bal.message)}
    if points_after is None:
        after_basis = "unknown"
    # 列是 NOT NULL：未知时写占位 0，靠 detail 里的 points_after_known=false 表达未知（不改表结构）
    points_after_value = points_after if points_after is not None else 0
    # 连续天数口径：平台报了连续天数就用平台的；没报就按本机签到记录推算，
    # 推算出来的只是"这台机器见过的连续天数"，面板要标成"本期累计"，不能当平台连登说。
    # 今天的记录这会儿还没落库，签成了要自己算上这一天。
    reported_streak = int(res.streak_days or 0)
    local_streak = _calc_streak(account_id) + (1 if res.result in OK_RESULTS else 0)
    streak = reported_streak or local_streak
    channel = channel_now()
    if str((res.detail or {}).get("channel") or "") == "cdp":
        channel = "cdp"                       # 本次实际是经官方桌面客户端领到的，记录通道照实写 cdp
    detail = _record_detail(res, adapter.platform_name, channel)
    detail = _with_attempt_log(detail, existing, attempts, res, exec_ms=elapsed_ms())
    detail["streak_source"] = "reported" if reported_streak else "local"
    # 余额口径随记录落库：看板与接口据此区分「真是 0」与「没拿到」
    detail["points_before_known"] = points_before_known
    detail["points_after_known"] = points_after is not None
    detail["points_after_basis"] = after_basis
    if after_bal_failure:
        detail["balance_api"] = after_bal_failure
    if points_after is None:
        reason = POINTS_AFTER_UNKNOWN_NOTE
        if after_bal_failure:
            code = after_bal_failure.get("code") or after_bal_failure.get("result") or ""
            reason = f"{reason}（{code}：{after_bal_failure.get('message') or '未给出原因'}）"
        detail["points_unknown_reason"] = reason

    with db.tx() as c:
        rec_id = _write_record(a, existing, todays, started, res, detail, gained, points_before, points_after_value,
                               streak, attempts, channel)
        if not config.DRY_RUN:
            now = db.now()
            # 余额校准：平台余额与本地记录不一致（例如在别处消费过），先补一条 adjust 流水，
            # 让流水的 balance_after 始终等于平台真实余额
            adjust_ref = f"adjust:{account_id}:{todays}:{rec_id}:{attempts}"
            if has_ledger and reported is not None and points_before != local_before:
                c.execute(_LEDGER_SQL, (account_id, now, points_before - local_before, points_before,
                                        "adjust", adjust_ref, "余额校准"))
            # 流水里的变动后余额必须是数：未知时用本地累计（与「变动后余额(本地流水累计)」同口径）
            ledger_after = points_after if points_after is not None else local_before + gained
            if gained > 0:
                ref = f"signin:{account_id}:{todays}"
                if not c.execute("SELECT 1 FROM point_ledgers WHERE ref_id = ?", (ref,)).fetchone():
                    c.execute(_LEDGER_SQL, (account_id, now, gained, ledger_after, "signin", ref,
                                            registry.platform_name(a["platform"])))
            elif has_ledger and points_after is not None and points_after != points_before:
                c.execute(_LEDGER_SQL, (account_id, now, points_after - points_before, points_after,
                                        "adjust", adjust_ref, "余额校准"))

        register_expiry(c, account_id, bal.detail)
        register_expiry(c, account_id, res.detail)
        if after_bal is not None:
            register_expiry(c, account_id, after_bal.detail)      # 余额接口顺手报的到期条目
        c.execute("UPDATE accounts SET last_checkin_at = ? WHERE id = ?", (db.now(), account_id))

    if not config.DRY_RUN:
        from . import credit_service as credits
        # 余额快照：只有平台真值才落库——签到响应（reported）或签到前/后的实时余额接口（balance_api）。
        # unchanged 的值来自签到前 balance()，同样标 balance_api；未知时不写（snapshot 对 None 也会跳过）。
        if points_after is not None:
            snapshot_source = ("reported" if after_basis == "reported"
                               else "balance_api" if after_basis in ("balance_api", "unchanged")
                               else "local")
            credits.snapshot(account_id, points_after, snapshot_source)
        credits.apply_expiry_rules(account_id)

    return {**_outcome(base, res, gained, points_before, points_after, attempts, channel), "streak_days": streak,
            "streak_source": detail["streak_source"]}


def _desktop_claim_quota(detail: dict) -> int:
    """每日积分额度（detail 里 daily_points / points）：迟到到账的合理上界，挡住别处到账的误判。"""
    for key in ("daily_points", "points"):
        value = (detail or {}).get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return int(round(value))
    return LATE_CREDIT_DEFAULT_QUOTA


def _late_credit_baseline(existing) -> tuple[int | None, dict]:
    """当天这条记录里「我们点过客户端领取、当时没到账」的基线余额与锚点。

    优先用 desktop_claim.baseline_points（本次修复起每次点领取都会写）；
    旧记录（本修复之前写的）只有 desktop 块：瞬时失败码 + 该记录的签到前读数就是基线。
    """
    if existing is None:
        return None, {}
    detail = db.loads(existing["detail_json"], {}) or {}
    anchor = detail.get(DESKTOP_CLAIM_KEY)
    if isinstance(anchor, dict):
        baseline = anchor.get("baseline_points")
        if isinstance(baseline, int) and not isinstance(baseline, bool):
            return baseline, anchor
    desktop = detail.get("desktop")
    if isinstance(desktop, dict) and str(desktop.get("code") or ""):
        from . import xhx_desktop
        if str(desktop.get("code")) in xhx_desktop.TRANSIENT_CODES:
            try:
                before = int(existing["points_before"] or 0)
            except (TypeError, ValueError):
                before = 0
            if before > 0:
                return before, {"at": str(existing["finished_at"] or ""), "code": str(desktop.get("code"))}
    return None, {}


def _settle_late_credit(res, existing, reported, points_before: int):
    """平台回 already，但当天我们自己点过客户端领取、余额比那次基线高 → 把这次 already 还原成「本次到账」。

    为什么需要：客户端点「领取积分」后只在回读窗口内确认，平台稍后才记账时当次会被判
    claim_timeout；下一次重跑平台已是 claimed，旧实现按 already 落库并把 points_before 抬到
    到账之后的余额，+300 就从记录里消失了（2026-12-26 #41：11002→11302 却写「已签 +0」）。
    与 #43 的口径一致：ok / gained=本次到账 / before=点领取之前那次读数 / channel=cdp。
    """
    if res.result != "already":
        return res, points_before
    if not isinstance(reported, (int, float)) or isinstance(reported, bool):
        return res, points_before          # 平台余额没读到：算不出到账量，宁可保持 already
    baseline, anchor = _late_credit_baseline(existing)
    if not baseline:
        return res, points_before
    quota = int(anchor.get("quota") or 0) or _desktop_claim_quota(res.detail)
    delta = int(round(float(reported))) - int(baseline)
    if delta <= 0 or delta > quota:
        return res, points_before
    from ..adapters.base import AdapterResult
    old = db.loads(existing["detail_json"], {}) or {}
    detail = dict(res.detail or {})
    if isinstance(old.get("desktop"), dict) and "desktop" not in detail:
        detail["desktop"] = old["desktop"]          # 保留那次客户端领取的结果，排错要看
    detail.update(granted=True, channel="cdp", source="platform_client", source_label="平台客户端领取")
    if not detail.get("status"):
        detail["status"] = "claimed"
    detail[DESKTOP_CLAIM_KEY] = {**anchor, "confirmed": True}
    detail["desktop_late_credit"] = {
        "baseline_points": int(baseline), "points": int(round(float(reported))), "gained": delta,
        "claim_at": str(anchor.get("at") or existing["finished_at"] or ""),
        "claim_code": str(anchor.get("code") or ""), "settled_at": db.now()}
    message = (f"经官方桌面客户端领取每日积分 +{delta}"
               "（点「领取积分」时回读未到账，平台稍后才记账；按平台余额把本次到账补进记录）")
    return (AdapterResult(result="ok", gained_points=delta, points_after=int(round(float(reported))),
                          message=message, detail=detail), int(baseline))


def _xhx_try_client(res) -> bool:
    """这次 HTTP 结论要不要再经官方桌面客户端点一次（唯一合规通道）。

    认三种：
      · manual_claim / captcha_required —— 发放没到账、网页端要过阿里云滑块；
      · 200109 —— 平台按「非官方客户端访问」临时限制，裸 HTTP 再发只会加深标记，
        而客户端真实点击才是官方通道，必须先试；
    200114 不在这里：平台已经拒绝为该账号服务，客户端点了也一样，试了只是白冷启动一次
    （文案里会写清「平台侧解除前重试也不会变」）。
    """
    code = str(res.code or "")
    if res.result in ("failed", "manual") and code in ("manual_claim", XHX_CAPTCHA_CODE):
        return True
    return res.result == "restricted" and code == XHX_RISK_TEMPORARY


def _xhx_risk_outcome(res):
    """小浣熊风控码收口：200109 退避重试（不是当天终态），200114 保持终态但说清原因。"""
    from ..adapters.base import AdapterResult
    from . import xhx_desktop

    detail = dict(res.detail or {})
    code = str(res.code or "")
    risk = code if code in XHX_RISK_CODES else str(detail.get("risk_code") or "")
    if risk not in XHX_RISK_CODES:
        return res
    detail["risk_code"] = risk
    # 下一步做成结构化字段（面板 / 日报按 code 取词），同时把中文提示写进 message，日志里可读
    extra = xhx_desktop.explain(risk)
    detail["next_action"] = extra["next_action"]
    detail["next_action_hint"] = extra["next_action_hint"]
    if risk == XHX_RISK_TEMPORARY:
        backoff = int(xhx_desktop.RISK_BACKOFF_SECONDS)
        detail["backoff_seconds"] = backoff
        return AdapterResult(result="cooldown", code=risk, retry_after=backoff, writes=res.writes,
                             message=(f"{res.message}；平台说明几小时后自动解除，已按 {backoff // 3600} 小时退避"
                                      "再试（不当成当天终态）"),
                             detail=detail, points_after=res.points_after,
                             session_valid=res.session_valid, streak_days=res.streak_days)
    return AdapterResult(result="restricted", code=risk, writes=res.writes,
                         message=f"{res.message}；平台侧解除前重试也不会变，已停止自动重试",
                         detail=detail, points_after=res.points_after,
                         session_valid=res.session_valid, streak_days=res.streak_days)


def xhx_daily_points_checkin(adapter, points_before=None, *, state=None):
    """小浣熊每日积分：客户端真实点击优先，客户端不可用/失败才发 HTTP 发放，风控码统一收口。

    为什么改这个顺序（证据）：库内 2026-12-25 起的每一次到账，detail 里都是 granted=false 之后
    由客户端「领取积分」补上的——那条 POST desktop/v1/login/points/grant 带着 X-Client-Platform:
    desktop-windows 却并不是官方客户端发的，平台风控码 200109 的原话就是「非官方客户端访问」。
    也就是说：它从来不发积分，只负责把账号标记出来。装了客户端就先点客户端，这条裸请求只在
    客户端没成时兜底（不多发、也不丢当天）。
    """
    from ..adapters.base import AdapterResult
    from . import xhx_desktop

    if config.DRY_RUN or not xhx_desktop.available():
        res = adapter.checkin()
        if _xhx_try_client(res):
            res = _xhx_desktop_claim(adapter, res, points_before)
        return _xhx_risk_outcome(res)
    # 装了客户端：先只读看今日是否已到账（GET setting_info，不发写请求）
    state = state if isinstance(state, dict) and state else (adapter.daily_state() or {})
    if state.get("claimed"):
        res = adapter.checkin()                            # 已到账：只读判定拿 already 与余额
        if _xhx_try_client(res):
            # 状态说已领、实际仍待领取（滑块 / 待确认）：照样走客户端，别因一次只读结论就放弃
            res = _xhx_desktop_claim(adapter, res, points_before)
        return _xhx_risk_outcome(res)
    outcome, info = _claim_now(adapter)
    return xhx_claim_outcome(adapter, outcome, points_before, info=info)


def _claim_now(adapter):
    """在官方客户端点一次「领取积分」→ (outcome, info)。异常也收成失败结论，不打断签到主流程。"""
    from . import xhx_desktop

    info: dict = {}
    try:
        outcome = xhx_desktop.claim_daily_points(adapter, info=info) or {}
    except Exception as e:                        # noqa: BLE001
        outcome = {"ok": False, "code": "desktop_error", "points": 0,
                   "message": f"接管客户端出错：{type(e).__name__}: {e}"}
    return outcome, info


def _xhx_desktop_claim(adapter, res, points_before=None):
    """改经官方桌面客户端点「领取积分」，并把结果并进已有结论（不补发 HTTP，调用方自己决定）。"""
    outcome, info = _claim_now(adapter)
    return _xhx_claim_result(adapter, res, outcome, points_before, info)


def xhx_claim_outcome(adapter, outcome, points_before=None, *, info=None, allow_http=True):
    """客户端领取结果 → 签到结论；客户端没成且 allow_http 时补发一次 HTTP 发放（不丢当天）。

    单独抽出来是为了「小浣熊每日任务」能在同一次客户端会话里先领积分再打卡
    （claim_and_checkin_in_one_session）：结论仍从这里出，免得一处在会话里点、另一处又冷启动一次。
    """
    from ..adapters.base import AdapterResult

    pending = AdapterResult(result="manual", code=XHX_CAPTCHA_CODE,
                            message="今日每日积分未到账：先经官方桌面客户端点「领取积分」")
    first = _xhx_claim_result(adapter, pending, outcome, points_before, info or {})
    if first.result in ("ok", "already") or not allow_http:
        return _xhx_risk_outcome(first)
    http = adapter.checkin()                              # 客户端没成：仍按原路补发一次
    if http.result in ("ok", "already"):
        return _xhx_risk_outcome(http)
    if first.result == "failed" and str(first.code or "") not in ("manual_claim", XHX_CAPTCHA_CODE):
        # 保留客户端那条更具体的原因（已带上 HTTP 原文），并把平台这次的风控码留住
        detail = {**dict(first.detail or {}), "http_code": str(http.code or ""),
                  "http_message": runlog.redact(http.message)}
        if str(http.code or "") in XHX_RISK_CODES:
            detail["risk_code"] = str(http.code)
        merged = AdapterResult(result=first.result, code=first.code, message=first.message,
                               retry_after=first.retry_after, writes=first.writes, detail=detail,
                               points_after=http.points_after, session_valid=http.session_valid)
        return _xhx_risk_outcome(merged)
    return _xhx_risk_outcome(first)


def _xhx_claim_result(adapter, res, outcome, points_before=None, info=None):
    """把客户端「领取积分」的结果并进签到结论（HTTP 原文 + 客户端失败原因 + 到账回读）。"""
    from ..adapters.base import AdapterResult
    from . import xhx_desktop

    info = info if info is not None else {}
    outcome = outcome if isinstance(outcome, dict) else {}
    detail = dict(res.detail or {})
    if str(res.code or "") in XHX_RISK_CODES:
        # 平台那条结论是风控码：换成客户端结论后仍然要留着，后面据它决定「退避」还是「终态」
        detail["risk_code"] = str(res.code)
    detail["desktop"] = {key: outcome.get(key) for key in ("ok", "code", "points", "message")}
    if outcome.get("next_action"):
        detail["next_action"] = outcome["next_action"]
        detail["next_action_hint"] = outcome.get("next_action_hint") or ""
    # 点领取之前那次的余额基线：随当天记录落库，下一次重跑撞到 already 时靠它把到账算回来
    detail[DESKTOP_CLAIM_KEY] = {
        "at": db.now(),
        "baseline_points": points_before if isinstance(points_before, int) and not isinstance(points_before, bool) else None,
        "quota": _desktop_claim_quota(detail),
        "code": str(outcome.get("code") or ""),
        "confirmed": bool(outcome.get("ok")),
    }
    if info.get("credential_update"):
        detail["credential_update"] = info["credential_update"]     # 客户端续期的新令牌回写账号库
    if info.get("restore_error"):
        detail["restore_error"] = info["restore_error"]
    if outcome.get("ok"):
        fresh = adapter.daily_state() or {}
        try:
            gained = int(round(float(outcome.get("points") or fresh.get("points") or 0)))
        except (TypeError, ValueError):
            gained = 0
        after = None
        try:
            bal = adapter.balance()
        except Exception:                         # noqa: BLE001 - 回读余额失败不影响已确认的到账结论
            bal = None
        value = (getattr(bal, "detail", None) or {}).get("points")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            after = int(round(value))
        detail.update(status=fresh.get("status") or "claimed", granted=True, channel="cdp",
                      source="platform_client", source_label="平台客户端领取")
        message = str(outcome.get("message") or f"经官方桌面客户端领取每日积分 +{gained}")
        if gained <= 0 or str(outcome.get("code") or "") == "already":
            return AdapterResult(result="already", message=message + "（今日已到账）", detail=detail)
        return AdapterResult(result="ok", gained_points=gained, points_after=after or 0,
                             message=message, detail=detail)
    code = str(outcome.get("code") or res.code or "manual_claim")
    detail["channel"] = "cdp"
    detail["source"] = "http_failed"
    detail["source_label"] = "HTTP 领取失败"
    message = "；".join(x for x in (res.message,
                                    f"自动经桌面客户端领取也没成功：{outcome.get('message') or code}") if x)
    if code in xhx_desktop.TRANSIENT_CODES:
        return AdapterResult(result="failed", code=code, message=message, detail=detail,
                             retry_after=xhx_desktop.RETRY_SECONDS)
    if str(res.code or "") == XHX_CAPTCHA_CODE:
        # 客户端这条路也没成，剩下的就是网页端那道阿里云滑块：如实标「需人工（滑块）」并给链接。
        # 不算失败（不进连续失败计数、不排补跑阶梯），也不能当成已领。
        detail.update(source="manual_captcha", source_label="需人工（滑块）")
        return AdapterResult(result="manual", code=XHX_CAPTCHA_CODE,
                             message=f"{message}；剩下的只剩网页端那道阿里云滑块，需人工到 {XHX_CLAIM_URL} 领取",
                             detail=detail)
    return AdapterResult(result="failed", code=code, message=message, detail=detail)


def _expire_text_ok(text: str) -> bool:
    """到期时间串：YYYY-MM-DD，或带时分秒的 YYYY-MM-DD HH:MM:SS（WorkBuddy 逐包奖励积分）。"""
    if not isinstance(text, str) or len(text) < 10:
        return False
    try:
        date.fromisoformat(text[:10])
    except ValueError:
        return False
    if len(text) > 10:
        try:
            datetime.fromisoformat(text.replace(" ", "T")[:19])
        except ValueError:
            return False
    return True


def _points_int(value) -> int:
    """平台上报的分数 → 整数；缺失 / 非数字 / 负数一律返回 0 表示「未知」，不替平台猜值。

    为什么单独一个函数：写入侧多处都是 `int(x or 0)`，那会把「没报」和「报了 0」混成同一个 0，
    再被后面的「<= 0 跳过」或「拿余额去顶」误当成已知数据。这里只负责把「不可用」收敛成 0，
    由调用方按各自的契约决定「跳过（不写 0 行）」还是「未知就不写」。
    """
    if value is None or isinstance(value, bool):
        return 0
    try:
        return max(0, int(round(float(str(value).strip()))))
    except (TypeError, ValueError, OverflowError):
        return 0


PKG_REF_PREFIX = "pkg:"


def _reported_pkg_rows(c, account_id: int) -> dict:
    """该账号「按到期日同步」那一类的平台上报条目（pkg:<日期>，含旧版本留下的空 ref 单条）。"""
    return {row["ref_id"]: row for row in c.execute(
        "SELECT id, ref_id, expire_at, points FROM point_expiries "
        "WHERE account_id = ? AND source = 'reported' AND (ref_id LIKE 'pkg:%' OR ref_id = '')",
        (account_id,)).fetchall()}


def _expiry_items_of(detail: dict) -> list[dict]:
    """从适配器 detail 里取「平台上报的即将过期积分」。

    两种形状：expiries=[{expire_at, points, label?}]（积分包按到期日合并）；
    或 expire_at + expire_points（平台只报最近一笔）。平台只报「最早到期日」而没报分数时
    （如 CodeArts 的剩余积分整体到期），用 detail 里的余额 points 当作那天到期的分数。
    """
    raw = detail.get("expiries")
    items: list[dict] = []
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            exp_at = str(item.get("expire_at") or "").strip()
            # 金额未知（没报 / 非数字 / 报 0）都不写行：point_expiries.points 是 NOT NULL，
            # 写 0 会让到期面板和预测把「不知道」显示成「0 分」。
            points = _points_int(item.get("points"))
            if points <= 0 or not _expire_text_ok(exp_at):
                continue
            items.append({"expire_at": exp_at, "points": points, "label": str(item.get("label") or "")[:120]})
    elif raw is None:
        exp_at = str(detail.get("expire_at") or "").strip()
        raw_points = detail.get("expire_points")
        reported = raw_points is not None and str(raw_points).strip() != ""
        if reported:
            # 平台报了 expire_points：这就是这一笔的到期分。报了 0（或报了不可用的值）时是
            # 「知道这天没有分要过期」，不能反手拿余额去顶——那会把已知写成猜测的大数字。
            points = _points_int(raw_points)
            if points <= 0:
                return []
        else:
            # 只报最早到期日、没报分数（如 CodeArts 的剩余积分整体到期）：整笔余额那天到期。
            # 余额也未知时 _points_int 给 0，后面 points > 0 不成立 → 不写行，保持未知。
            points = _points_int(detail.get("points"))
        if points > 0 and _expire_text_ok(exp_at):
            items.append({"expire_at": exp_at, "points": points, "label": str(detail.get("expire_label") or "")[:120]})
    return items


def register_expiry(c, account_id: int, detail: dict) -> None:
    """按「账号属主」绑定写作用域后交给 _register_expiry_locked 落库。

    为什么绑定写在函数内部而不是调用方：本函数的调用方里有本批禁改的无作用域路径——
    credit_service.sync_expiries 在 ThreadPoolExecutor 里 `with db.tx()` 调本函数，runner 的
    调度线程同样没有 owner 作用域；原生 `INSERT INTO point_expiries`（不写 owner_id 列）在那里
    会落 owner_id=0，用户按自己的 owner 过滤时看不到自己的到期条目。绑定下沉到这里才能一次覆盖
    全部入口，不能指望每个调用方都记得包一层。
    取不到账号归属时沿用当前作用域——切 None 会让写从「用户本人」退回 owner_id=0。
    """
    with account_write_scope(account_id):
        _register_expiry_locked(c, account_id, detail)


def _register_expiry_locked(c, account_id: int, detail: dict) -> None:
    """把平台上报的「即将过期积分」登记进 point_expiries（按到期日整组同步）。

    detail 里有到期信息（expiries 列表，或 expire_at）时，该账号的平台上报条目以这一次为准：
      · 同一（到期日）原地更新分数 / 来源标签，保留 notified_flags 与提醒状态；
      · 不再出现的到期日、旧版本留下的空 ref 单条删掉；
      · expiries 是空列表 → 平台明确说当前没有到期条目，清掉这类条目。
    detail 里完全没有到期信息时不动已有条目（避免一次不带明细的签到/领奖调用把到期数据抹掉）。
    WorkBuddy 逐包（ref='wbpkg:…'）与规则估算（source='rule'）的条目这里不碰。
    """
    raw = detail.get("expiries")
    if raw is not None and not isinstance(raw, list):
        raw = None
    has_info = isinstance(raw, list) or bool(str(detail.get("expire_at") or "").strip())
    if not has_info:
        return
    full_sync = isinstance(raw, list)          # 列表形状 = 平台报了全部到期日；单条形状只报最近一笔，不能替平台清别的日期
    items = _expiry_items_of(detail)
    grouping: dict[str, dict] = {}
    for item in items:
        hit = grouping.setdefault(item["expire_at"], {"points": 0, "label": ""})
        hit["points"] += item["points"]
        if item["label"] and not hit["label"]:
            hit["label"] = item["label"]
    existing = _reported_pkg_rows(c, account_id)
    seen = set()
    for exp_at, item in grouping.items():
        ref = PKG_REF_PREFIX + exp_at
        seen.add(ref)
        row = existing.get(ref)
        if row:
            old_label = row["label"] if "label" in row.keys() else ""
            label = item["label"] or str(old_label or "")
            if int(row["points"]) != item["points"] or label != str(old_label or ""):
                try:
                    c.execute("UPDATE point_expiries SET points = ?, label = ? WHERE id = ?",
                              (item["points"], label, row["id"]))
                except Exception:
                    pass        # 撞上 (account_id, expire_at, points) 唯一约束时保持旧值
        else:
            c.execute("INSERT INTO point_expiries "
                      "(account_id, points, expire_at, notified_flags, status, source, ref_id, label) "
                      "VALUES (?,?,?,'{}','pending','reported',?,?)",
                      (account_id, item["points"], exp_at, ref, item["label"]))
    for ref, row in existing.items():
        if ref in seen:
            continue
        if full_sync or ref == "":             # 整组同步按平台清单删；单条形状只清旧版本的空 ref 单条
            c.execute("DELETE FROM point_expiries WHERE id = ?", (row["id"],))


def _span_ms(start, end) -> int | None:
    """两个时间戳之间多少毫秒；解析不了 / 结束早于开始（脏值）返回 None。"""
    try:
        first = datetime.fromisoformat(str(start or "").replace(" ", "T"))
        second = datetime.fromisoformat(str(end or "").replace(" ", "T"))
    except (TypeError, ValueError):
        return None
    value = int(round((second - first).total_seconds() * 1000))
    return None if value < 0 else value


def _write_record(a, existing, todays: str, started: str, res, detail: dict,
                  gained: int, before: int, after: int, streak: int, attempts: int,
                  channel: str = "") -> int:
    """插入当天记录；当天已有非终态记录则原地更新。账号 + 日期唯一，所以每个账号每天只有一条。

    注意 started_at 的语义：当天第一次尝试开始的时刻（后续尝试原地更新不覆盖它），
    finished_at 是最后写入时刻。两者之差含退避等待与跨补跑排队，**不是执行耗时**；
    执行耗时记在 detail.exec_ms（见 _with_attempt_log）。
    """
    values = {"result": res.result, "gained_points": gained, "points_before": before, "points_after": after,
              "streak_days": streak, "detail_json": json.dumps(detail, ensure_ascii=False),
              "code": str(res.code or ""), "attempts": attempts, "finished_at": db.now(),
              "channel": str(channel or "")}
    if existing:
        sets = ", ".join(f"{k} = ?" for k in values)
        db.execute(f"UPDATE checkin_records SET {sets} WHERE id = ?", (*values.values(), existing["id"]))
        return existing["id"]
    head = {"account_id": a["id"], "checkin_date": todays, "started_at": started}
    return db.insert("checkin_records", {**head, **values})


def sync_claim_record(a, day: str, *, result: str = "ok", gained: int = 0,
                      points_before: int | None = None, points_after: int | None = None,
                      streak_days: int = 0, detail: dict | None = None,
                      message: str = "", code: str = "", channel: str = "",
                      started_at: str | None = None, finished_at: str | None = None,
                      expiry_detail: dict | None = None,
                      ledger_ts: str | None = None, adjust_ts: str | None = None) -> dict:
    """把任务路径确认的每日积分结果同步进 checkin_records 与积分账本（小浣熊 xhx_tasks 用）。

    与 run_checkin 共用落库口径：每账号每天一条签到记录；真领到积分时按
    ref=signin:{account_id}:{day} 幂等写 signin 流水，余额和本地流水对不上时补一条
    adjust 校准（流水链末尾始终等于平台读数）；写当天余额快照并登记到期。
    当天已有 ok 记录时，后来的 already / 失败重跑不会把它降级或把 gained 归零。

    并发契约：本函数自带 per-account 串行化——读 existing、判定与落库整段持有
    account_lock(account_id)（RLock，与生产路径 xhx_tasks.run_account /
    checkin_service.run_checkin 同一把锁，可重入：调用方已持锁时直接复用，不会死锁）。
    因此同一账号同一时刻只允许一个 sync_claim_record 落库，不会撞
    UNIQUE(account_id, checkin_date) 抛 IntegrityError，也不会重复记账。
    注意：锁只在进程内有效，跨进程/多实例部署时本函数不保证互斥（SQLite 写事务
    只兜底单库，多库场景需由调度层保证同账号串行）。
    """
    if config.DRY_RUN:
        return {"dry_run": True}
    account_id = int(a["id"])
    # 并发契约（见 docstring）：读 existing → 判定 → 落库整段在 per-account 锁内完成，
    # 同一账号并发调用由 RLock 串行化，不撞 UNIQUE(account_id, checkin_date)。
    with account_lock(account_id):
        with account_write_scope(a):        # 同上：记录 / 流水归属跟随账号属主
            return _sync_claim_record_locked(
                a, account_id, day, result=result, gained=gained, points_before=points_before,
                points_after=points_after, streak_days=streak_days, detail=detail, message=message,
                code=code, channel=channel, started_at=started_at, finished_at=finished_at,
                expiry_detail=expiry_detail, ledger_ts=ledger_ts, adjust_ts=adjust_ts)


def _sync_claim_record_locked(a, account_id: int, day: str, *, result: str = "ok", gained: int = 0,
                              points_before: int | None = None, points_after: int | None = None,
                              streak_days: int = 0, detail: dict | None = None,
                              message: str = "", code: str = "", channel: str = "",
                              started_at: str | None = None, finished_at: str | None = None,
                              expiry_detail: dict | None = None,
                              ledger_ts: str | None = None, adjust_ts: str | None = None) -> dict:
    """sync_claim_record 的锁内实现：整段持有 account_lock，判定与落库不可被同账号并发穿插。"""
    platform_name = registry.platform_name(a["platform"])
    day = str(day)
    now = db.now()
    result = str(result or "ok")
    if result not in ("ok", "already", "failed"):
        result = "failed"
    gained = max(0, int(gained or 0))
    if result == "ok" and gained <= 0:
        result = "already"
    existing = db.one("SELECT * FROM checkin_records WHERE account_id = ? AND checkin_date = ?",
                      (account_id, day))
    existing_gain = int(existing["gained_points"] or 0) if existing is not None else 0
    if existing is not None and result == "failed" and existing["result"] in ("ok", "already"):
        return {"record_id": existing["id"], "result": existing["result"], "gained": existing_gain,
                "points_before": existing["points_before"], "points_after": existing["points_after"],
                "streak_days": existing["streak_days"], "ledger_written": False, "skipped": "already_signed"}
    if existing is not None and result in ("ok", "already"):
        if existing["result"] == "ok" and existing_gain > 0 and gained == 0:
            return {"record_id": existing["id"], "result": "ok", "gained": existing_gain,
                    "points_before": existing["points_before"], "points_after": existing["points_after"],
                    "streak_days": existing["streak_days"], "ledger_written": False, "skipped": "already_recorded"}
        if existing["result"] == "already" and result == "already":
            return {"record_id": existing["id"], "result": "already", "gained": 0,
                    "points_before": existing["points_before"], "points_after": existing["points_after"],
                    "streak_days": existing["streak_days"], "ledger_written": False, "skipped": "already_recorded"}

    rec_gained = (max(gained, existing_gain if existing is not None and existing["result"] == "ok" else 0)
                  if result == "ok" else 0)
    reported_before = isinstance(points_before, (int, float)) and not isinstance(points_before, bool)
    reported_after = isinstance(points_after, (int, float)) and not isinstance(points_after, bool)
    before_in = int(points_before) if reported_before else None
    after_in = int(points_after) if reported_after else None
    attempts = int(existing["attempts"] or 1) + 1 if existing is not None else 1
    started = str(started_at or (existing["started_at"] if existing is not None else now) or now)
    finished = str(finished_at or now)
    base_detail = {k: v for k, v in (detail or {}).items() if k != "credential_update"}
    record_detail = runlog.redact_deep(base_detail)
    clean_message = runlog.redact(message or str(record_detail.get("message") or ""))
    record_detail["message"] = clean_message
    if channel:
        record_detail["channel"] = channel
    # 执行耗时：只有调用方真的把「本次执行」的起止时刻一起给了才算（xhx 每日任务路径）。
    # 没给就留着——不拿 existing 的 started_at 凑，那是当天第一次尝试，含排队与重试等待。
    if started_at:
        span_ms = _span_ms(started_at, finished)
        if span_ms is not None:
            record_detail["exec_ms"] = span_ms
    if result in ("ok", "already"):
        record_detail["succeeded"] = record_detail.get("succeeded") or [platform_name]
        record_detail["failed"] = []
    else:
        record_detail["succeeded"] = record_detail.get("succeeded") or []
        failed_items = record_detail.get("failed")
        if not isinstance(failed_items, list) or not failed_items:
            record_detail["failed"] = [clean_message] if clean_message else []
    if existing is not None:
        old_detail = db.loads(existing["detail_json"], {}) or {}
        earlier = list(old_detail.get("earlier") or [])
        if existing["result"] != result or existing["result"] == "failed":
            earlier.append({"at": existing["finished_at"], "status": existing["result"],
                            "code": existing["code"] or "",
                            "message": old_detail.get("message") or "",
                            "points_before": existing["points_before"],
                            "points_after": existing["points_after"]})
        if earlier:
            record_detail["earlier"] = earlier[-10:]

    ledger_written = False
    with db.tx() as c:
        last = c.execute("SELECT balance_after FROM point_ledgers WHERE account_id = ? "
                         "ORDER BY id DESC LIMIT 1", (account_id,)).fetchone()
        has_ledger = last is not None
        local_before = int(last["balance_after"]) if last is not None else 0
        before = before_in
        if before is None:
            before = int(existing["points_before"] or 0) if existing is not None else local_before
        after = after_in
        if after is None:
            if result == "already" and existing is not None:
                after = int(existing["points_after"] or 0) or before
            else:
                after = before + rec_gained
        detail_json = json.dumps(runlog.redact_deep(record_detail), ensure_ascii=False)
        values = {
            "result": result, "gained_points": rec_gained, "points_before": before,
            "points_after": after, "streak_days": int(streak_days or 0),
            "detail_json": detail_json, "code": "" if result in ("ok", "already") else str(code or ""),
            "attempts": attempts, "finished_at": finished, "channel": str(channel or ""),
        }
        if existing is not None:
            rec_id = int(existing["id"])
            sets = ", ".join(f"{key} = ?" for key in values)
            c.execute(f"UPDATE checkin_records SET {sets} WHERE id = ?", (*values.values(), rec_id))
        else:
            head = {"account_id": account_id, "checkin_date": day, "started_at": started}
            data = {**head, **values}
            cols = ", ".join(data)
            marks = ", ".join("?" * len(data))
            cur = c.execute(f"INSERT INTO checkin_records ({cols}) VALUES ({marks})", tuple(data.values()))
            rec_id = int(cur.lastrowid)
        if result == "ok" and rec_gained > 0:
            ref = f"signin:{account_id}:{day}"
            hit = c.execute("SELECT id FROM point_ledgers WHERE ref_id = ?", (ref,)).fetchone()
            if hit is None:
                signin_ts = str(ledger_ts or finished or now)
                signin_after = local_before + rec_gained if has_ledger else after
                c.execute(_LEDGER_SQL, (account_id, signin_ts, rec_gained, signin_after,
                                        "signin", ref, platform_name))
                ledger_written = True
                if has_ledger and after != signin_after:
                    c.execute(_LEDGER_SQL, (account_id, str(adjust_ts or now), after - signin_after, after,
                                            "adjust", f"adjust:{account_id}:{day}:{rec_id}:{attempts}",
                                            "余额校准"))
        if expiry_detail:
            register_expiry(c, account_id, expiry_detail)
        c.execute("UPDATE accounts SET last_checkin_at = ? WHERE id = ?", (finished, account_id))

    if result in ("ok", "already"):
        from . import credit_service as credits
        credits.snapshot(account_id, after, "reported" if reported_after else "local")
        if expiry_detail or rec_gained:
            credits.apply_expiry_rules(account_id)
    return {"record_id": rec_id, "result": result, "gained": rec_gained, "points_before": before,
            "points_after": after, "streak_days": int(streak_days or 0), "ledger_written": ledger_written}


def expire_level(days_left: int) -> str:
    """面板分级：≤ EXPIRE_RED_DAYS 红，≤ EXPIRE_ORANGE_DAYS 橙，其余绿。"""
    if days_left <= config.EXPIRE_RED_DAYS:
        return "red"
    if days_left <= config.EXPIRE_ORANGE_DAYS:
        return "orange"
    return "green"


def expiry_list() -> list[dict]:
    """未标记过期的过期积分，附带账号信息、剩余天数与分级。

    expire_at 可能是日期（YYYY-MM-DD，平台只报日期）或带时分秒（YYYY-MM-DD HH:MM:SS，
    WorkBuddy 逐包「平台奖励积分」）。days_left 按到期日相对今天算；精确到秒的倒计时
    由 credit_service.expiry_items 按完整时刻算。label 是来源标签（可空）。
    """
    today = config.today()
    rows = db.all(
        "SELECT e.id, e.account_id, e.points, e.expire_at, e.notified_flags, e.status, e.source, e.label, "
        "       a.alias, a.platform "
        "FROM point_expiries e JOIN accounts a ON a.id = e.account_id "
        "WHERE e.status != 'expired' ORDER BY e.expire_at")
    out = []
    for e in rows:
        exp_text = str(e["expire_at"] or "").strip()
        try:
            expires_day = date.fromisoformat(exp_text[:10])
        except ValueError:
            continue
        days_left = (expires_day - today).days
        source = e["source"] if "source" in e.keys() else "reported"
        out.append({
            "id": e["id"], "account_id": e["account_id"], "alias": e["alias"],
            "platform": e["platform"], "platform_name": registry.platform_name(e["platform"]),
            "points": e["points"], "expire_at": exp_text, "days_left": days_left,
            "precise": len(exp_text) > 10,
            "label": (e["label"] if "label" in e.keys() else "") or "",
            "level": expire_level(days_left), "notified_flags": db.loads(e["notified_flags"], {}),
            # source=rule 的条目是本机按平台积分时效规则估的，不是平台说的
            "source": source, "estimated": source == "rule",
            "status": e["status"]})
    return out


def check_expiries(do_notify: bool = True) -> dict:
    """到期检查：扫描即将过期的积分，按阈值去重后发到各通知渠道；顺带看一眼快过期的登录凭证。

    通知分级：≤ 紧急阈值（默认 3 天）紧急，≤ 预警阈值（默认 7 天）预警；同一笔只提醒一次。
    阈值可在面板改。安卓端再补一条系统通知。
    """
    from . import notifier
    from . import credit_service as credits
    credits.apply_expiry_rules()          # 平台没报过期日的，先按规则把估算条目补齐再扫
    warn_days, critical_days = settings.expire_days()
    critical, warn = [], []
    for e in expiry_list():
        if e["points"] <= 0:
            continue
        if e["days_left"] < 0:
            db.update("point_expiries", e["id"], {"status": "expired"})
            continue
        flags = dict(e["notified_flags"] or {})
        level = None
        if e["days_left"] <= critical_days and not flags.get("critical"):
            level = "critical"
        elif (e["days_left"] <= warn_days and not flags.get("warn")
              and not (flags.get("critical") or flags.get("warn"))):
            level = "warn"
        if not level:
            continue
        flags[level] = True
        db.update("point_expiries", e["id"],
                  {"notified_flags": json.dumps(flags), "status": "notified"})
        (critical if level == "critical" else warn).append({
            "alias": e["alias"], "platform": e["platform_name"], "points": e["points"],
            "expire_at": e["expire_at"], "days_left": e["days_left"], "estimated": e["estimated"],
            "account_id": e["account_id"], "expiry_id": e["id"]})

    results = {"critical": critical, "warn": warn, "email": None, "feishu": None, "channels": {}, "sent": False,
               "cred_expiring": notifier.check_credentials(do_notify=do_notify)}
    targets = critical or warn
    if targets and do_notify:
        level = "critical" if critical else "warn"
        out = notifier.emit(f"expire_{level}", notifier.expire_message(targets, level), dedup_key="")
        results.update(channels=out["channels"], sent=out["sent"])
        for key in ("email", "feishu"):      # 老字段：面板过期检查按钮还在看这两个渠道的结果
            channel = notifier.channel(key)
            results[key] = out["channels"].get(key) or {
                "ok": False, "status": "skipped" if not channel.configured() else "disabled",
                "message": f"{channel.name}未配置" if not channel.configured() else "积分过期提醒已关闭"}
    return results


def run_lottery(account_id: int, lottery) -> dict:
    """抽奖：adapter.lottery() → 扣积分（仅本地奖池）→ 记流水与中奖记录。

    平台真实抽奖（适配器提供 lottery_status，如百度搭子）消耗的是平台次数，不扣本地积分；
    结果为 ok 才落流水和中奖记录，already / inactive / failed 等不记账。
    """
    a = get_account(account_id)
    adapter = channel_service.build(a, dry_run=config.DRY_RUN)
    before = last_known_points(account_id)[1]
    managed = callable(getattr(adapter, "lottery_status", None))
    try:
        cost = 0 if managed else max(0, int(lottery["cost_points"] or 0))
    except (TypeError, ValueError):
        cost = 0
    if not config.DRY_RUN and before < cost:
        return {"ok": False, "result": "failed", "message": "积分不足", "points_before": before}
    try:
        res = adapter.lottery({"prizes": db.loads(lottery["prizes"], []), "name": lottery["name"]})
    except Exception as e:
        return {"ok": False, "result": "failed", "message": f"{type(e).__name__}: {e}", "points_before": before}
    if res.result != "ok":
        return {"ok": False, "result": res.result, "code": res.code, "message": res.message,
                "points_before": before, "detail": res.detail}
    prize = res.detail.get("prize", res.message)
    gain = int(res.gained_points or 0)
    reported = res.points_after if (managed and res.points_after) else None
    after = reported if reported is not None else before - cost + gain
    if not config.DRY_RUN:
        # 「抽奖」这一条只算抽到的分：平台回读余额里可能夹着别的原因造成的变化（例如当天另发的
        # 每日登录积分），把它算成抽奖收益会让这一条对不上——多出来的部分单独记一条 adjust，
        # 流水链末尾仍然等于平台真实余额（口径同 runner._save）。
        booked = after - before if reported is None else gain
        # 抽奖是「某个账号的一次动作」：积分流水与中奖记录都归账号属主。两个调用入口都错得不一样——
        # runner 的调度线程没有 owner 作用域（原生 INSERT 落 owner_id=0），api/lottery 的管理员会话
        # owner=None 只会把行写给管理员自己。所以写阶段按账号逐次绑定，行数不变、只改归属。
        with account_write_scope(a):
            with db.tx() as c:
                now, stamp = db.now(), time.time_ns()
                c.execute(_LEDGER_SQL, (account_id, now, booked, before + booked, "lottery",
                                        f"lottery:{lottery['id']}:{account_id}:{stamp}",
                                        f"{lottery['name']}->{prize}"))
                if reported is not None and reported != before + booked:
                    c.execute(_LEDGER_SQL, (account_id, now, reported - before - booked, reported, "adjust",
                                            f"lottery-adjust:{lottery['id']}:{account_id}:{stamp}", "余额校准"))
                c.execute("INSERT INTO lottery_records (lottery_id, account_id, ts, cost_points, won_points, prize) "
                          "VALUES (?,?,?,?,?,?)",
                          (lottery["id"], account_id, now, cost, gain, prize))
    return {"ok": True, "result": res.result, "prize": prize, "cost_points": cost, "won_points": gain,
            "points_before": before, "points_after": after, "message": res.message, "detail": res.detail}


def account_overview_prefetch(account_ids) -> dict:
    """列表页一次取回 account_overview 要的五类数据，结构与逐账号查询完全一致。

    为什么快（2026-12-29 实测）：/api/accounts 原来是 for 每个账号 → account_overview() → 5 条 SQL
    （账号行、全部签到记录、余额快照、最新流水、有签到的日期）。29 个账号就是 145 次往返（外加 145 次
    owner 作用域重写），账号越多线性增长。这里改成五类数据各查一条 IN (...)（共 5 条），SQL 次数与账号数
    无关。索引沿用既有 UNIQUE(account_id, checkin_date) 自动索引与 ix_point_ledgers_account_ts，
    EXPLAIN QUERY PLAN 仍是 SEARCH ... USING INDEX，没有引入新的全表扫。

    返回 {"accounts": {id: row}, "records": {id: [row...]}, "snapshots": {id: 余额},
          "ledgers": {id: 最新 balance_after}, "signed_days": {id: {日期...}}}。
    """
    ids = [int(i) for i in account_ids]
    out = {"accounts": {}, "records": {}, "snapshots": {}, "ledgers": {}, "signed_days": {}}
    if not ids:
        return out
    from . import credit_service as credits
    marks = ",".join("?" for _ in ids)
    params = tuple(ids)
    for row in db.all(f"SELECT * FROM accounts WHERE id IN ({marks}) AND status != 'deleted'", params):
        out["accounts"][int(row["id"])] = row
    # 同一账号内仍按 checkin_date 倒序（与原实现只按这一列排序一致）
    for row in db.all(
            "SELECT account_id, checkin_date, result, gained_points, points_before, points_after, streak_days, "
            "code, detail_json, finished_at, channel FROM checkin_records "
            f"WHERE account_id IN ({marks}) ORDER BY account_id, checkin_date DESC", params):
        out["records"].setdefault(int(row["account_id"]), []).append(row)
    # 等价于每账号一条 ORDER BY day DESC, id DESC LIMIT 1
    for row in db.all("SELECT account_id, balance FROM balance_snapshots "
                      f"WHERE account_id IN ({marks}) ORDER BY account_id, day DESC, id DESC", params):
        out["snapshots"].setdefault(int(row["account_id"]), credits.balance_of_snapshot(row["balance"]))
    for row in db.all("SELECT account_id, balance_after FROM point_ledgers "
                      f"WHERE account_id IN ({marks}) ORDER BY account_id, id DESC", params):
        out["ledgers"].setdefault(int(row["account_id"]), int(row["balance_after"]))
    for row in db.all("SELECT DISTINCT account_id, checkin_date FROM checkin_records "
                      f"WHERE account_id IN ({marks}) AND result IN ('ok', 'already')", params):
        out["signed_days"].setdefault(int(row["account_id"]), set()).add(row["checkin_date"])
    return out


def account_overview(account_id: int, prefetch: dict | None = None) -> dict | None:
    """账号详情：基本信息 + 今日签到 + 积分 + 天数 + 成功/失败清单。

    prefetch 是 account_overview_prefetch() 的产物（列表接口用）：给了就不再按账号各查一遍，
    取回的数据与逐账号查询逐字段相同——两种口径必须给出同一个 payload，由
    tests/test_perf_accounts.py 的对比用例钉死。
    """
    from . import credit_service as credits
    account_id = int(account_id)
    if prefetch is None:
        a = get_account(account_id)
        if not a:
            return None
        todays = config.today()
        recs = db.all(
            "SELECT checkin_date, result, gained_points, points_before, points_after, streak_days, code, detail_json, "
            "finished_at, channel "
            "FROM checkin_records WHERE account_id = ? ORDER BY checkin_date DESC", (account_id,))
        snapshot = credits.latest_balance(account_id)
        has_ledger, ledger_points = last_known_points(account_id)
        streak = _calc_streak(account_id)
    else:
        a = prefetch["accounts"].get(account_id)
        if not a:
            return None
        todays = config.today()
        recs = prefetch["records"].get(account_id, [])
        snapshot = prefetch["snapshots"].get(account_id)
        has_ledger = account_id in prefetch["ledgers"]
        ledger_points = prefetch["ledgers"].get(account_id, 0)
        streak = _streak_from_days(prefetch["signed_days"].get(account_id, ()))
    today_rec = next((r for r in recs if r["checkin_date"] == todays.isoformat()), None)
    # 换过凭据后，换之前留下的当天失败记录不再算今日失败（显示「今日未签」/待签；记录本身保留在库里）
    stale_today = bool(today_rec is not None and stale_failure(a, today_rec))
    if stale_today:
        today_rec = None
    # F13 七态：今天这条记录（没有就是"今日未签"）换成面板要的状态 + 限流倒计时
    today_detail = db.loads(today_rec["detail_json"], {}) if today_rec else {}
    today_state = result_state.describe(
        today_rec["result"] if today_rec else None, today_rec["code"] if today_rec else "",
        int(today_detail.get("retry_after") or 0), today_rec["finished_at"] if today_rec else None,
        checkin_after=today_detail.get("checkin_after"))
    if has_ledger:
        # 有流水时沿用原口径：当前积分跟着最新流水的变动后余额（抽奖 / 消耗后要立刻反映）；
        # balance_source 的标法也沿用原样（有平台快照就标 snapshot，否则标 ledger）。
        points_now = ledger_points
        balance_source = "snapshot" if snapshot is not None else "ledger"
    elif snapshot is not None:
        points_now, balance_source = snapshot, "snapshot"
    elif today_rec is not None:
        # 没有流水也没有快照：只能看今天这条记录；未知就是 None，不拿占位 0 冒充余额
        points_now, _basis = points_after_of(today_detail, today_rec["points_before"],
                                             today_rec["points_after"], today_rec["result"])
        balance_source = "none"
    else:
        points_now, balance_source = None, "none"

    # 连续天数以适配器上报值为准（含接入前已有的连续记录）；仅当最近一次签到在 2 天内、
    # 连续未被中断时采用，否则回落到本地记录推算（streak 已在上面的取数分支里算好）
    streak_source = "local"
    latest = recs[0] if recs else None
    days_since_latest = None
    if latest and latest["streak_days"]:
        try:                                    # 脏 checkin_date（历史 / 导入 / 手工改库）不能让整个账号列表 500
            days_since_latest = (todays - date.fromisoformat(str(latest["checkin_date"]))).days
        except (TypeError, ValueError):
            days_since_latest = None
    if latest and latest["streak_days"] and days_since_latest is not None and days_since_latest <= 1:
        streak = latest["streak_days"]
        streak_source = streak_source_of(db.loads(latest["detail_json"], {}))

    meta = registry.get_platform(a["platform"]) or {}
    # 昵称与演示标记统一走 account_identity.credential_profile（按凭据密文缓存）：原来每个账号每次请求
    # 都要重解一次凭据，trae / qoder / 豆包 / MiniMax 还要读本机客户端的 storage.json 等文件。
    username, demo = account_identity.credential_profile(a["platform"], a["credential_ref"])
    from ..gateway.pool import edition_of as _edition_of
    return {
        **account_json(a),
        # F05 补：账号属于平台的国内版还是国际版（凭据里 edition=intl 或国际站域名；读不出来按国内版）
        "edition": _edition_of(a),
        # 签到通道：指定了哪条、这台宿主上还能选哪些
        "channel_info": channel_service.describe(a),
        "platform_name": registry.platform_name(a["platform"]),
        # 平台用户名（不是备注别名）：工作台里用来区分多个账号；取不到为空串，不拿别名冒充
        "username": username,
        "verified": bool(meta.get("verified", False)),
        "tier": meta.get("tier", "D"),
        "real": a["platform"] in REAL_ADAPTERS or a["platform"] in registry.custom_keys(),
        "demo": demo,
        "custom": a["platform"] in registry.custom_keys(),
        "has_credential": bool(a["credential_ref"]),
        "today_result": today_rec["result"] if today_rec else None,
        "today_gained": today_rec["gained_points"] if today_rec else 0,
        # 今天这次实际走的通道（老记录为空串，前端显示"未记录"）
        "today_channel": ((today_rec["channel"] if today_rec else "") or today_detail.get("channel", "")),
        # F13：七态结果机（ok / todo / none / limited / unconfirmed / failed / no_session）
        "today_state": today_state["state"],
        "today_state_kind": today_state["kind"],          # window = 还没到平台开窗时间
        "today_state_text": today_state["text"],
        "today_retry_at": today_state["retry_at"],
        "today_retry_after": today_state["retry_after"],
        # 今天这次失败是不是"浏览器兜底可能救得回来"（面板据此显示「需要浏览器登录」）
        "needs_browser": bool(today_rec and today_rec["result"] == "failed" and (
            today_rec["code"] in ("challenge", "html_response")
            or (db.loads(today_rec["detail_json"], {}) or {}).get("needs_browser"))),
        "points_before": today_rec["points_before"] if today_rec else None,
        "points_after": points_now,
        "total_days": len({r["checkin_date"] for r in recs if r["result"] == "ok"}),
        "streak_days": streak,
        # local 表示这台机器按签到记录数出来的，面板要写"本期累计"而不是"连续"
        "streak_source": streak_source,
        # 余额来源：snapshot 是平台回读到的真实余额快照，ledger 只是本地流水推算，none 是未知
        "balance_source": balance_source,
        "validity": credits.rule_for(a["platform"]),
        "success_list": [{"date": r["checkin_date"], "gained": r["gained_points"]}
                         for r in recs if r["result"] == "ok"][:30],
        "fail_list": [{"date": r["checkin_date"], "result": r["result"],
                       "reason": (db.loads(r["detail_json"], {}) or {}).get("failed", [])}
                      for r in recs if r["result"] in PROBLEM_RESULTS
                      and not (stale_today and r["checkin_date"] == todays.isoformat())][:30],
    }
