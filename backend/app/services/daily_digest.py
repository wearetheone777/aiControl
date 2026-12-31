"""每日异常汇总：把当天五类异常合成一条通知，一天一条。

为什么（2026-12-28）：告警是一事一发——凭据快到期、provider 错位、账目差额、签到失败、备份失败各发一条，
一天下来十几条消息容易刷屏，也容易漏（尤其渠道没配全的时候，几条告警悄悄滑过去没人看见）。
这里每天固定时间（默认 21:00，可配、留空 = 关闭）把五类的**计数 + 最该处理的前 3 条**合成一条，
正文控制在一屏内（≤ MAX_BODY_CHARS 字），超了截断并提示去面板看。

口径：全部复用既有结论，不另算一套——
  · 凭据：``credential_watch.inspect_credentials`` 的 expired / expiring_soon（含疑似被吊销）；
  · provider 对齐：``credential_watch.provider_alignment_report`` 的 misaligned（错位）/ no_quota（无法判定）；
  · 账目：``audit_items.collect`` 当天区间里的异常条目数；
  · 签到：当天 ``checkin_records`` 的失败条数与平台分布（换过凭据的旧失败按 ``checkin_service.stale_failure`` 剔除）。
    「失败」与「需你处理」（登录失效这类，三态 partial）分开计数、不混算，「等自动补跑」单列（2026-12-28 三态口径）；
  · 备份：当天审计里的 ``backup.auto.failed`` / 清理跳过，加上「最新一份还新不新鲜、能不能过校验」。

纪律：
  · 只读：不改任何模块的状态、不发网络请求（发通知本身除外）；
  · 无异常默认不发（``daily_digest_always`` = False）；要「一切正常也发一条」把开关打开；
  · ``dedup_key`` 按日期：同一天重跑只发一条（deduped），跨天各发一条；
  · 未送达必带原因：走 ``notifier.emit_verified``，没渠道 / 渠道失败都写清 problem；
  · 某一类自己检查出错**不当作 0**：记一条「这一类检查出错」，宁可报一条也不假装一切正常。
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .. import config, db
from ..adapters import registry
from . import result_state, runlog, settings

# 通知事件名（通知历史按它筛）与去重键前缀
EVENT = "daily_digest"
# 每一类最多列几条：列表只给「最该先动手的」，完整清单在面板里
TOP_N = 3
# 正文总长上限（含标题）：手机上一屏能看完的量级
MAX_BODY_CHARS = 1200
TRUNCATE_NOTE = "（正文已截断，完整清单去面板看）"
# 最新一份自动备份超过这么久没更新就算「该有却没有」（自动备份默认 03:30 一次，21:00 汇总时约 17.5 小时）
BACKUP_STALE_HOURS = 26.0

SECTION_ORDER = ("credential", "provider", "ledger", "checkin", "backup")
SECTION_LABELS = {"credential": "凭据", "provider": "provider 对齐", "ledger": "账目",
                  "checkin": "签到", "backup": "备份"}

# 签到结果里不算「失败」的：没签到动作 / 已经成功 / 换凭据前的旧结论。
# no_session（以及凭据类码）不在这里：它是「需你处理」（三态 partial），单列一类，不和失败混算。
_CHECKIN_SKIP = ("ok", "already", "inactive", "unsupported", "no_entry", "skipped")
# 三态 partial 里「要本人动手」的那类，写清要做什么（别让人以为这是自动化没干成）
_CHECKIN_HUMAN = {"no_session": "登录态失效"}
_CHECKIN_HUMAN_ADVICE = "到「账号」页给这个账号重新登录 / 更新凭据；这一项不占补跑阶梯"
_CHECKIN_LABEL = {"failed": "没签成", "device_rejected": "设备号被占", "channel_blocked": "被平台拦截"}
_CHECKIN_ADVICE = {
    "device_rejected": "这个平台的设备号被别的账号占了：先在平台网页确认本账号状态，必要时重新导入设备标识",
    "channel_blocked": "平台按请求特征拦了这次调用：先在平台网页确认账号可用，再换通道（客户端 / 接口）重试",
}
_DEFAULT_CHECKIN_ADVICE = "到「签到」页手动重试这一条；还失败就按凭据提示重新登录"


def _now(now=None) -> datetime:
    """汇总的「现在」：统一成本地 naive datetime（与 config.now / 库里存的一致）。"""
    current = now or config.now()
    return current.replace(tzinfo=None) if current.tzinfo is not None else current


def _clean(text, limit: int = 200) -> str:
    """一行可外发文本：脱敏 + 压成一行 + 截断（平台回的原文可能带凭据片段）。

    截断时补一个省略号：一行里出现「…更新凭据（凭据里没有 refreshToken / refresh_to」这种半截词，
    比少一行更难读。
    """
    plain = runlog.redact(str(text or "")).replace("\n", " ").replace("\r", " ").strip()
    return plain if len(plain) <= limit else plain[: max(0, limit - 1)].rstrip(" ，,。；;") + "…"


def _entry(account, reason, advice) -> dict:
    return {"account": str(account or "").strip(), "reason": str(reason or "").strip(),
            "advice": str(advice or "").strip()}


def _section(key: str, items: list[dict], detail: str = "", count: int | None = None, **extra) -> dict:
    """一类异常：计数（默认就是 items 的条数）、一句话分布、最多 TOP_N 条待办。

    count 要显式给的时候是「明细只截了前 3 条，但总数不是 3」——账目那一类就是这样。
    """
    total = len(items) if count is None else int(count)
    return {"key": key, "label": SECTION_LABELS[key], "count": total,
            "detail": str(detail or "").strip(), "items": items[:TOP_N], **extra}


def _failed_section(key: str, exc: BaseException) -> dict:
    """这一类的检查自己出错：记一条问题，而不是当成 0（「看不到」不等于「没问题」）。"""
    runlog.warn("notify", f"每日异常汇总：{SECTION_LABELS[key]}这一类检查出错（{type(exc).__name__}）")
    return _section(key, [_entry("", f"这一类检查出错（{type(exc).__name__}），今天的结论不可信",
                                "看运行日志里的堆栈；修好后重跑一次汇总")], "检查出错",
                    error=type(exc).__name__)


# ------------------------------------------------------------------ 五类异常
#: 排序权重：已失效 > 疑似被吊销 > 临期；同档按剩余时间从少到多
_CRED_STATE_RANK = {"expired": 0, "expiring_soon": 1}
_CRED_REASON_RANK = {"revoked_terminal": 0, "liveness_stale": 1}
#: 凭据类「下一步」的短动作。面板上的 action_label 是详情页看的整句（还会带「凭据里没有 refreshToken…」
#: 这种解释），一屏汇总里只要动作本身；映射认 next_action 这个稳定码，认不出才回落到整句。
_CRED_ACTION = {"relogin": "到「账号详情」重新登录或重新导入",
                "sync_from_client": "先在客户端确认已登录，再点「测试连接」同步",
                "renew": "点「续期」或开自动续期提前换新",
                "sync_client": "打开官方客户端保持登录后同步凭据"}


def _credential_section(now_dt: datetime, day: str) -> dict:
    """凭据：已失效 / 疑似被吊销 / 临期。全部来自 credential_watch 的只读盘点。"""
    from . import credential_watch

    report = credential_watch.inspect_credentials(now=now_dt)
    ranked, expired, expiring = [], 0, 0
    for item in report.get("items") or []:
        state = str(item.get("state") or "")
        if state not in _CRED_STATE_RANK:
            continue
        expired += 1 if state == "expired" else 0
        expiring += 1 if state == "expiring_soon" else 0
        hours = item.get("expires_in_hours")
        try:
            span = abs(float(hours)) if hours is not None else 10 ** 6
        except (TypeError, ValueError):
            span = 10 ** 6
        reason = str(item.get("reason") or "")
        ranked.append(((_CRED_STATE_RANK[state], _CRED_REASON_RANK.get(str(item.get("reason_code") or ""), 2), span),
                       _entry(f"{item.get('alias')}（{item.get('platform_name')}）",
                              reason or ("登录态已失效" if state == "expired" else "登录凭据临期"),
                              _CRED_ACTION.get(str(item.get("next_action") or ""))
                              or item.get("action_label") or "到「账号详情」重新登录或重新导入，更新凭据")))
    ranked.sort(key=lambda pair: pair[0])
    detail = " · ".join(part for part in (f"已失效 {expired}" if expired else "",
                                          f"临期 {expiring}" if expiring else "") if part)
    return _section("credential", [entry for _rank, entry in ranked], detail)


def _provider_section(now_dt: datetime, day: str) -> dict:
    """provider 对齐：错位 / 无法判定（没装客户端、一致都算 0 —— 那不是要人处理的事）。"""
    from . import credential_watch

    report = credential_watch.provider_alignment_report(now=now_dt)
    state = str(report.get("state") or "")
    family = report.get("family") or ""
    if state == "misaligned":
        # 只写「应为 / 实际」这一句：check 的 note 是把三条问题用「；」拼起来的，塞进一行只会被截成半句
        reason = (f"{family} 家族的连接方式错位：应为 {report.get('expected') or '（没有）'}，"
                  f"实际 {report.get('actual') or '（没有）'}")
        return _section("provider", [_entry("ZCode 客户端", reason,
                                            report.get("suggestion") or "在客户端「设置 → 模型设置」把连接方式与默认模型指到有额度的那个")],
                        "错位")
    if state == "no_quota":
        why = report.get("note") or report.get("quota_reason") or "没读到带额度的 Start Plan"
        return _section("provider", [_entry("ZCode 客户端", f"无法判定是否对齐：{why}",
                                            "确认客户端已登录且今天跑过一次；仍判不出来就手动跑 tools/check_zcode_provider_alignment.py 看细节")],
                        "无法判定")
    if state == "error":
        return _section("provider", [_entry("ZCode 客户端", f"对齐检查出错：{report.get('reason') or 'unknown'}",
                                            "看运行日志；修好后重跑一次汇总")], "检查出错")
    return _section("provider", [], "")


def _ledger_reason(item: dict) -> str:
    kind = str(item.get("kind") or "")
    if kind == "missing_ledger":
        return "平台余额动了，本地一笔流水都没有"
    if kind == "diff_over_threshold":
        return f"本地净额与平台变化对不上，差 {item.get('diff')}"
    if kind == "duplicate_ledger":
        return "同一笔流水出现了多次"
    if kind == "unknown_balance":
        return "读不到余额，判不了（不按 0 算）"
    if kind == "late_reward_pending":
        return "平台迟到到账，还没回扫补记"
    return str(item.get("title") or kind or "账目异常")


def _ledger_section(now_dt: datetime, day: str) -> dict:
    """账目：复用「异常清单 + 单条重算」的口径，只数当天。"""
    from . import audit_items

    out = audit_items.collect(day_from=day, day_to=day)
    items = list(out.get("items") or [])
    by_kind = {key: int(value) for key, value in ((out.get("summary") or {}).get("by_kind") or {}).items() if value}
    entries = [_entry(f"{item.get('alias')}（{item.get('platform')}）",
                      f"{str(item.get('date') or day)[5:]} {item.get('title')}：{_ledger_reason(item)}",
                      item.get("advice") or "到「账目」页对这一条点重算")
               for item in items]
    detail = " · ".join(f"{audit_items.KINDS[key]['title']} {value}" for key, value in by_kind.items()
                        if key in audit_items.KINDS)
    return _section("ledger", entries, detail, count=len(items))


def _checkin_section(now_dt: datetime, day: str) -> dict:
    """签到：当天失败条数与平台分布。

    三态口径（result_state.outcome_of）——「失败 / 需你处理 / 等自动补跑」三类分开数：
      · 失败：真失败（没签成 / 设备被占 / 被拦截…），count 里算它；
      · 需你处理：登录失效、凭据要重导这类（三态 partial）——单独计数，不与失败混算，但一样算「要人看」；
      · 等自动补跑：cooldown，补跑阶梯还排着队，不算失败。
    """
    from . import checkin_service as cs

    rows = db.all("SELECT r.account_id, r.result, r.detail_json, r.finished_at, "
                  "a.alias, a.platform, a.credential_issued_at "
                  "FROM checkin_records r LEFT JOIN accounts a ON a.id = r.account_id "
                  "WHERE r.checkin_date = ? ORDER BY r.id", (day,))
    failed, needs_you, waiting, by_platform = [], [], 0, {}
    for row in rows:
        result = str(row["result"] or "")
        if result in _CHECKIN_SKIP:
            continue
        if cs.stale_failure(row, row):        # 换过凭据后，换之前留下的当天失败不算今日失败
            continue
        if result == "cooldown":
            waiting += 1
            continue
        detail = db.loads(row["detail_json"], {}) or {}
        platform = str(row["platform"] or "")
        name = registry.platform_name(platform) if platform else "未知平台"
        who = f"{row['alias'] or ('#' + str(row['account_id']))}（{name}）"
        text = detail.get("message") or result
        if result_state.outcome_of(result, detail.get("code") or "") == result_state.OUTCOME_PARTIAL:
            needs_you.append(_entry(who, f"需你处理 · {_CHECKIN_HUMAN.get(result, '要本人处理')}：{text}",
                                    _CHECKIN_HUMAN_ADVICE))
            continue
        by_platform[name] = by_platform.get(name, 0) + 1
        failed.append(_entry(who, f"{_CHECKIN_LABEL.get(result, '没签成')}：{text}",
                             _CHECKIN_ADVICE.get(result, _DEFAULT_CHECKIN_ADVICE)))
    dist = " · ".join(f"{name} {count}" for name, count in
                      sorted(by_platform.items(), key=lambda pair: (-pair[1], pair[0])))
    parts = [dist] if dist else []
    if failed:
        parts.append(f"失败 {len(failed)}")
    if needs_you:
        parts.append(f"需你处理 {len(needs_you)}")
    if waiting:
        parts.append(f"等自动补跑 {waiting}")
    # count 是「要你动手的项」= 失败 + 需你处理（两边各自还带独立计数，不混算）；等补跑的不算进来
    return _section("checkin", failed + needs_you, " · ".join(parts),
                    count=len(failed) + len(needs_you), failed=len(failed), needs_you=len(needs_you),
                    waiting=waiting, platforms=by_platform)


def _newest_backup(backup_service) -> str:
    """备份目录里最新一份本工具的自动备份文件名；没有就返回空串。"""
    try:
        folder = Path(backup_service.backups_dir())
        names = sorted(path.name for path in folder.glob("auto-*.json")
                       if backup_service.is_own_backup_name(path.name))
    except Exception:                                   # 目录读不了由下面的「太旧 / 没有」兜住
        return ""
    return names[-1] if names else ""


def _backup_section(now_dt: datetime, day: str) -> dict:
    """备份：当天失败 / 清理跳过，加上「最新一份新不新鲜、能不能过校验」。"""
    from . import backup_policy, backup_service

    items = []
    for row in db.all("SELECT action, detail FROM audit_logs WHERE substr(ts, 1, 10) = ? "
                      "AND action LIKE 'backup.auto.%' ORDER BY id", (day,)):
        detail = db.loads(row["detail"], {}) or {}
        if str(row["action"]) == "backup.auto.failed" or detail.get("ok") is False:
            items.append(_entry("自动备份", f"备份失败：{detail.get('error') or '作业返回失败'}",
                                "检查磁盘空间与备份目录权限，或在面板点「立即备份」"))
        elif int(detail.get("skipped") or 0) > 0:
            items.append(_entry("自动备份", f"清理时有 {int(detail.get('skipped') or 0)} 份旧备份校验或删除失败",
                                "看运行日志里被跳过的文件名：目录权限与文件完整性都要查"))
    detail = ""
    enabled, _why = backup_policy.enabled()
    if enabled:
        last = backup_policy.last_backup_at()
        if last is None:
            items.append(_entry("自动备份", "还没有任何自动备份", "在面板点「立即备份」，或检查备份目录设置"))
            detail = "没有备份"
        else:
            gap = (now_dt - last).total_seconds() / 3600.0
            detail = f"最近一份 {gap:.1f} 小时前"
            if gap > BACKUP_STALE_HOURS:
                items.append(_entry("自动备份",
                                    f"最近一份自动备份是 {last:%m-%d %H:%M}，已 {gap:.0f} 小时没有新的",
                                    "看那天 03:30 的运行日志：磁盘满了 / 目录不可写都会这样"))
    else:
        detail = "自动备份已关闭"
    newest = _newest_backup(backup_service)
    if newest:
        ok, why = backup_service.verify_auto_backup(newest)
        if not ok:
            items.append(_entry("自动备份", f"最新一份 {newest} 校验不通过：{why}",
                                "备份文件可能被截断或改过：不要拿它还原，等下一份自动备份"))
    return _section("backup", items, detail)


# ------------------------------------------------------------------ 汇总
_COLLECTORS = {"credential": _credential_section, "provider": _provider_section, "ledger": _ledger_section,
               "checkin": _checkin_section, "backup": _backup_section}


def collect(now=None) -> dict:
    """扫一遍当天五类异常：{day, generated_at, sections, counts, total}。只读。"""
    now_dt = _now(now)
    day = now_dt.date().isoformat()
    sections = {}
    for key in SECTION_ORDER:
        try:
            sections[key] = _COLLECTORS[key](now_dt, day)
        except Exception as exc:                        # noqa: BLE001 - 一类炸了不能拖垮整条汇总
            sections[key] = _failed_section(key, exc)
    counts = {key: int(sections[key]["count"]) for key in SECTION_ORDER}
    return {"day": day, "generated_at": now_dt.isoformat(timespec="seconds"),
            "sections": sections, "counts": counts, "total": sum(counts.values())}


def _header(key: str, section: dict) -> str:
    label = SECTION_LABELS.get(key, key)
    count = int(section.get("count") or 0)
    if not count:
        return f"{label}：0"
    detail = str(section.get("detail") or "").strip()
    more = f"，只列前 {TOP_N}" if count > TOP_N else ""
    inner = f"{detail}{more}"
    return f"{label}：{count} 项" + (f"（{inner}）" if inner else "")


def _bullet(entry: dict) -> str:
    account = _clean(entry.get("account"), 32)
    reason = _clean(entry.get("reason"), 74)
    advice = _clean(entry.get("advice"), 50)
    head = f"{account}：{reason}" if account else reason
    return f"· {head}" + (f" —— 建议：{advice}" if advice else "")


def _fit(title: str, rows: list[tuple[str, str]], limit: int = MAX_BODY_CHARS) -> tuple[list[str], bool]:
    """把正文压进 limit：先从头保留，超了从后往前撤掉最不重要的「· 待办」行，再超就整段硬截。"""
    kept = list(rows)
    note_cost = len(TRUNCATE_NOTE) + 1

    def size(candidate) -> int:
        return len(title) + 1 + sum(len(text) + 1 for _kind, text in candidate)

    while kept and size(kept) + note_cost > limit:
        index = next((i for i in range(len(kept) - 1, -1, -1) if kept[i][0] == "bullet"), None)
        if index is None:
            break
        kept.pop(index)
    truncated = len(kept) != len(rows)
    lines = [text for _kind, text in kept]
    if truncated:
        lines.append(TRUNCATE_NOTE)
    body = "\n".join(lines)
    if len(title) + 1 + len(body) > limit:               # 极端情况（单行就超）：整段硬截
        lines = [body[: max(0, limit - len(title) - 2)] + "…"]
        truncated = True
    return lines, truncated


def build_message(report: dict, now=None) -> dict:
    """把 collect() 的结果排成一条通知：每类计数 + 每类前 TOP_N 条（带账号、原因、建议）。"""
    from . import notifier

    now_dt = _now(now)
    weekday = "一二三四五六日"[now_dt.weekday()]
    total = int(report.get("total") or 0)
    if total == 0:
        title = f"每日异常汇总 · {now_dt:%m-%d} 周{weekday}：一切正常"
        rows = [("text", "今天没有需要处理的事项：凭据、provider 对齐、账目、签到、备份五项都是 0。")]
        level = "info"
    else:
        title = f"每日异常汇总 · {now_dt:%m-%d} 周{weekday}：{total} 项待处理"
        rows = []
        for key in SECTION_ORDER:
            section = (report.get("sections") or {}).get(key) or {}
            rows.append(("header", _header(key, section)))
            rows.extend(("bullet", _bullet(entry)) for entry in (section.get("items") or [])[:TOP_N])
        level = "critical" if int(((report.get("sections") or {}).get("credential") or {}).get("count") or 0) else "warn"
    lines, truncated = _fit(title, rows)
    msg = notifier.message(title, lines, level)
    msg["truncated"] = truncated
    return msg


# ------------------------------------------------------------------ 发/不发
#: dedup_key 按天：同一天重跑只发一条（跨天各发一条，因为「今天有没有异常」是每天的事）
def dedup_key(day: str) -> str:
    return f"{EVENT}|{day}"


def enabled() -> tuple[bool, str]:
    """这台设备的每日汇总开没开、没开的原因（只看配置）。留空 = 用户主动关掉。"""
    raw = str(settings.get("daily_digest_time") or "").strip()
    if not raw:
        return False, "每日汇总时间留空（关闭）"
    if settings.daily_digest_time() is None:
        return False, f"每日汇总时间「{raw}」不是合法的 HH:MM，作业没有排期"
    return True, ""


def run(now=None, *, always_send=None) -> dict:
    """扫一遍并发一条汇总（同一天只发一条）。无异常且没开「一切正常也发」时什么都不发。

    always_send 只给测试 / 手动调用覆盖用；正常走设置项 daily_digest_always。
    返回 {day, counts, total, status, sent, delivered, problem, title, text, notified}。
    """
    from . import notifier

    now_dt = _now(now)
    day = now_dt.date().isoformat()
    report = collect(now_dt)
    always = settings.daily_digest_always() if always_send is None else bool(always_send)
    base = {"day": day, "counts": report["counts"], "total": report["total"],
            "dedup_key": dedup_key(day), "always_send": always}
    if report["total"] == 0 and not always:
        # 无异常不打扰：不写任何通知记录（不制造一条「什么都没发生」的假通知）
        runlog.info("notify", f"每日异常汇总：{day} 五类异常都是 0，按「无异常不打扰」不发")
        return {**base, "status": "all_clear", "sent": False, "delivered": False, "problem": "",
                "notified": False, "title": "", "text": "", "truncated": False}
    msg = build_message(report, now_dt)
    # always=True 不是「手动发」的意思：新增的事件组一旦被写进用户保存过的 notify_events 列表就会漏掉它，
    # 于是这个作业「永不发」——本批要修的正是这类去重/开关写错导致的静默。汇总的开关只由发布方自己
    # 的时间设置（daily_digest_time 留空 = 关）决定。
    result = notifier.emit_verified(EVENT, msg, dedup_key=base["dedup_key"], always=True)
    out = {**base, "status": str(result.get("status") or ""), "sent": bool(result.get("sent")),
           "delivered": bool(result.get("delivered")), "problem": str(result.get("problem") or ""),
           "channels": result.get("channels") or {}, "notified": True,
           "title": msg["title"], "text": notifier.plain(msg), "truncated": bool(msg.get("truncated"))}
    if out["delivered"]:
        tail = "今天已经发过，跳过" if out["status"] == "deduped" else "已送达"
        runlog.info("notify", f"每日异常汇总：{day} 共 {report['total']} 项，{tail}")
    else:
        runlog.warn("notify", f"每日异常汇总没发出去（{out['status']}）：{day} 共 {report['total']} 项；{out['problem']}")
    return out


def if_due(now=None) -> dict:
    """到点了吗：汇总时间已过就发（当天已发过由 dedup_key 去重）；没到点 / 关闭什么都不做。"""
    now_dt = _now(now)
    ok, reason = enabled()
    if not ok:
        return {"status": "disabled", "reason": reason, "sent": False, "delivered": False,
                "problem": "", "notified": False}
    hour, minute = settings.daily_digest_time()
    if (now_dt.hour, now_dt.minute) < (hour, minute):
        return {"status": "not_due", "reason": f"还没到 {hour:02d}:{minute:02d}", "sent": False,
                "delivered": False, "problem": "", "notified": False}
    return run(now_dt)
