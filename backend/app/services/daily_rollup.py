"""日报尾部的三块昨日结论：凭据未读告警 / 备份演练 / 昨日签到与积分。

为什么（2026-12-29）：日报原来只有「今天签到 + 今天积分 + 待办」，新做的三块台账结论（凭据未读告警、
每日备份演练、签到与积分汇总）各自只在页面里，日报看不到——想看全还得一页页翻。这里把三块各压成一句
可读的话，追加在日报末尾；**原有段落一个字都不改，只追加**（老字段 title / lines / level 的口径不变）。

口径：
  · 只调用既有取数实现，不另算一套：未读告警 → ``cred_alert_center.summary(sync=False)``（只读，不触发
    同步写库）；备份演练 → ``backup_drill_job.history``（结论台账 + 四态文案），签到与积分 →
    ``checkin_records`` / ``point_ledgers``（与日报 / 看板同一个 ``stale_failure`` 口径）。
  · **无数据 / 没跑过一律写「未运行」并说清为什么，不写 0**：0 是「跑过了、结果就是 0」，两者不能混。
    读不出来的写「未知」；未知的积分单列，不当 0（与 docs/UNKNOWN-ZERO-AUDIT.md 同一口径）。
  · 降级（备份没有 manifest，只能比行数）是「降级通过」，**不是失败**，进不进未读告警由写入口径决定；
    这里在句子里写明「只能比行数、无法校 sha256」，免得被当成完全通过。
  · 只写账号别名 / 平台名 / 结论句；文本出口过 ``runlog.redact``。
"""
from __future__ import annotations

from datetime import datetime, timedelta

from .. import config, db
from ..adapters import registry
from . import report_text, runlog

#: 三块的固定顺序（日报尾部按这个顺序追加）
BLOCK_ORDER = ("credential_alerts", "backup_drill", "checkin_points")
BLOCK_LABELS = {"credential_alerts": "凭据", "backup_drill": "备份演练", "checkin_points": "签到与积分"}
#: 追加块的小标题（日报是纯行文本，Markdown 渲染时用它切成「### 昨日结论」一节）
ROLLUP_HEADING = "── 昨日结论 ──"
NOT_RUN = "未运行"
UNKNOWN = "未知"

#: 凭据未读告警的四类（顺序即展示顺序；kind 常量与 cred_alert_center 同值）
_ALERT_KINDS = (("expired", "已失效"), ("expiring_soon", "即将到期"),
                ("renew_failed", "续期失败"), ("no_session", "无会话"))
#: 演练四态的人话（与 backup_drill_job.STATE_LABELS 同口径：degraded 是「降级通过」，不是失败）
_DRILL_WORDS = {"ok": "一致", "degraded": "降级通过", "inconsistent": "不一致", "failed": "失败"}
#: 降级时必须在句子里写清的限定语
_DEGRADE_NOTE = "这份备份没有 manifest，只能比行数、无法校 sha256"


def _now(now=None) -> datetime:
    """汇总的「现在」：统一成本地 naive datetime（与 config.now / 库里存的一致）。"""
    current = now or config.now()
    return current.replace(tzinfo=None) if current.tzinfo is not None else current


def _clean(text, limit: int = 160) -> str:
    """一行可外发文本：脱敏 + 压成一行 + 截断（原因里可能带凭据片段或换行）。"""
    plain = runlog.redact(str(text or "")).replace("\n", " ").replace("\r", " ").strip()
    return plain if len(plain) <= limit else plain[: max(0, limit - 1)].rstrip(" ，,。；;") + "…"


def _stamp(value) -> str:
    """到期时间写成「2026-12-28 19:00」；解析不出来就返回空串（调用方写「到期时间未知」）。"""
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        moment = datetime.fromisoformat(raw.replace(" ", "T").replace("Z", ""))
    except ValueError:
        return raw[:16]
    return moment.strftime("%Y-%m-%d %H:%M")


def _block(key: str, status: str, conclusion: str, **extra) -> dict:
    """一块结论：label + 一句结论 + 状态（ok / attention / not_run / unknown）+ 明细数（stats）。

    ``line`` 是直接放进日报的那一行（「凭据：…」），``conclusion`` 是去掉标签后的那句话。
    """
    label = BLOCK_LABELS[key]
    said = str(conclusion).strip()
    return {"key": key, "label": label, "status": status, "conclusion": said,
            "line": f"{label}：{said}", **extra}


def _failed(key: str, exc: BaseException) -> dict:
    """这一块自己检查出错：写「未知」并带上异常类型，而不是当成 0（「看不到」不等于「没问题」）。"""
    runlog.warn("notify", f"日报昨日结论：{BLOCK_LABELS[key]}这一块检查出错（{type(exc).__name__}）")
    return _block(key, "unknown", f"{UNKNOWN}（这一类检查出错：{type(exc).__name__}）",
                  error=type(exc).__name__)


# ------------------------------------------------------------------ 凭据：未读告警
def _relative_sentence(item: dict) -> str:
    """相对时间的中文整句。

    ``relative`` 自 2026-12-29 告警 i18n 起变成结构化消息 ``{code, params}``（英文侧按 code 渲染），
    中文整句改由 ``relative_text`` 提供；这里若还拿 ``relative`` 去 ``str()``，日报里就会印出
    ``{'code': 'relative.expired', 'params': {'hours': '2.5'}}`` 这种原始 JSON。
    老结构（``relative`` 本身就是整句）仍照旧读；认不出来写「到期时间未知」，不编时间。
    """
    text = str(item.get("relative_text") or "").strip()
    if text:
        return text
    legacy = item.get("relative")
    if isinstance(legacy, str) and legacy.strip():          # 老结构 / 手写条目：仍是整句
        return legacy.strip()
    return "到期时间未知"


def _urgency(item: dict) -> tuple:
    """最紧迫的排序键：已过期的排最前（过期越久越前），其次按剩余小时从少到多，未知时间的放最后。"""
    try:
        hours = float(item.get("expires_in_hours"))
    except (TypeError, ValueError):
        return (2, 0.0)
    return (0, hours) if hours <= 0 else (1, hours)


def _external_sessions() -> dict:
    """外部会话（客户端导入的只读快照）账号数：日报凭据块那一行建议用。

    取数与判定复用 ``credential_watch.external_sessions``（同一个 session_source 口径），不另算一套。
    读不出来时按 0 处理并在运行日志留痕：这一行是建议级附加信息，不能因为取数失败把整块凭据结论拖下水，
    真正该报的失效 / 临期仍由下面的未读台账负责。
    """
    try:
        from . import credential_watch
        return credential_watch.external_sessions()
    except Exception as exc:                        # noqa: BLE001
        runlog.warn("notify", f"日报昨日结论：外部会话账号数取不出来（{type(exc).__name__}）")
        return {"count": 0, "accounts": [], "error": type(exc).__name__}


def _external_sentence(external: dict) -> str:
    """外部会话那一句（中文）；没有 external 账号时返回空串 = 不占位、不写「0 个」。

    句子与英文那一句是同一张词条表里的两条模板（daily_report_text 的
    ``daily.rollup.credential_alerts.external``），不在这里手写第二份中文。
    """
    count = int((external or {}).get("count") or 0)
    if count <= 0:
        return ""
    from . import daily_report_text
    return report_text.render(daily_report_text.build("daily.rollup.credential_alerts.external", n=count), "zh")


def credential_alerts(now_dt: datetime) -> dict:
    """凭据：未读告警几条、按四类分组、最紧迫的一条给账号与到期时间。全部来自未读台账（只读）。

    另加一句「外部会话 N 个，建议迁移」（独立原因，不属于临期 / 失效 / 续期失败四类）：
    这批账号是客户端 auth.json 的只读快照，客户端切号就失效；没有 external 账号时这句不出现。
    """
    from . import cred_alert_center

    external = _external_sessions()
    ext_sentence = _external_sentence(external)
    ext_tail = f"；{ext_sentence}" if ext_sentence else ""

    try:
        total_rows = int(db.one("SELECT COUNT(*) AS n FROM cred_alerts")["n"] or 0)
    except Exception as exc:                        # noqa: BLE001 - 台账读不出来要写「未知」，不能当 0
        return _failed("credential_alerts", exc)
    if total_rows == 0:
        # 一行记录都没有 = 台账还没开始收集（凭据巡视没跑过 / 数据刚被重置），这与「看过、现在是 0」不同
        return _block("credential_alerts", "not_run",
                      f"{NOT_RUN}（未读台账里还没有任何记录：凭据巡视没跑过，或数据刚被重置）{ext_tail}",
                      unread=0, kinds={}, external=external)
    try:
        summary = cred_alert_center.summary(sync=False)          # sync=False：只读，不改台账
    except Exception as exc:                        # noqa: BLE001
        return _failed("credential_alerts", exc)
    kinds = {str(key): int(value or 0) for key, value in (summary.get("kinds") or {}).items()}
    unread = int(summary.get("unread") or 0)
    groups = " · ".join(f"{label} {kinds.get(kind, 0)}" for kind, label in _ALERT_KINDS)
    system = sum(kinds.get(kind, 0) for kind in cred_alert_center.SYSTEM_KINDS)
    head = f"未读告警 {unread} 条（{groups}" + (f" · 备份演练告警 {system}" if system else "") + "）"
    items = list(summary.get("items") or [])
    if not unread or not items:
        return _block("credential_alerts", "ok", head + "——四类都没有要人处理的项" + ext_tail,
                      unread=0, kinds=kinds, external=external)
    urgent = sorted(items, key=_urgency)[0]
    who = str(urgent.get("alias") or "凭据").strip()
    platform = str(urgent.get("platform") or "")
    if platform:
        who = f"{who}（{registry.platform_name(platform)}）"
    kind_label = str(urgent.get("kind_label") or "凭据告警")
    relative = _relative_sentence(urgent)
    when = _stamp(urgent.get("expire_at"))
    when_tail = f"（到期 {when}）" if when else "（到期时间未知）"
    return _block("credential_alerts", "attention",
                  f"{head}；最紧迫：{who} · {kind_label} · {relative}{when_tail}{ext_tail}",
                  unread=unread, kinds=kinds, external=external, most_urgent={
                      "account_id": int(urgent.get("account_id") or 0), "alias": str(urgent.get("alias") or ""),
                      "kind": str(urgent.get("kind") or ""), "expire_at": urgent.get("expire_at")})


# ------------------------------------------------------------------ 备份演练：昨日结论
def _drill_state(row: dict) -> str:
    """台账一行 → 四态（ok / degraded / inconsistent / failed）。

    **degraded 是「降级但通过」，不能当失败**（反向验证打的正是这条分界）。认不出的结论按 failed 算——
    演练结论这种东西宁可报一条，也不能藏起来当通过。
    """
    state = str(row.get("state") or "")
    if state in _DRILL_WORDS:
        return state
    conclusion = str(row.get("conclusion") or "")
    if conclusion == "ok":
        return "ok"
    return "inconsistent" if conclusion == "inconsistent" else "failed"


def backup_drill(now_dt: datetime) -> dict:
    """备份演练：昨天那次的结论（四态）+ 耗时 + 逐表相符数；降级时写明「只能比行数、无法校 sha256」。"""
    from . import backup_drill_job

    yesterday = (now_dt.date() - timedelta(days=1)).isoformat()
    try:
        history = backup_drill_job.history(backup_drill_job.KEEP_DEFAULT)
    except Exception as exc:                        # noqa: BLE001
        return _failed("backup_drill", exc)
    items = list(history.get("items") or [])
    row = next((item for item in items if str(item.get("run_date") or "") == yesterday), None)
    if row is None:
        enabled, why = backup_drill_job.enabled()
        if not enabled:
            return _block("backup_drill", "not_run", f"{NOT_RUN}（作业未启用：{_clean(why)}）",
                          state="", day=yesterday)
        if not items:
            return _block("backup_drill", "not_run",
                          f"{NOT_RUN}（还没有任何演练记录：这个作业还没跑过）", state="", day=yesterday)
        latest = str(items[0].get("run_date") or "近期")
        return _block("backup_drill", "not_run",
                      f"{NOT_RUN}（昨天没有演练记录：作业未启用或昨天没开机；最近一次是 {latest}）",
                      state="", day=yesterday, latest=latest)
    state = _drill_state(row)
    word = _DRILL_WORDS[state]
    elapsed = int(row.get("elapsed_ms") or 0)
    total = int(row.get("tables_total") or 0)
    aligned = int(row.get("tables_ok") or 0)
    differences = int(row.get("differences") or 0)
    fact = f"{aligned}/{total} 张表相符，耗时 {elapsed} ms"
    stats = {"state": state, "day": yesterday, "elapsed_ms": elapsed, "tables_total": total,
             "tables_ok": aligned, "differences": differences}
    if state == "degraded":
        return _block("backup_drill", "ok", f"昨日{word}（{fact}）—— {_DEGRADE_NOTE}", **stats)
    if state == "ok":
        return _block("backup_drill", "ok", f"昨日{word}（{fact}）", **stats)
    if state == "inconsistent":
        bad = max(total - aligned, 0)
        problem = f"{bad} 张表对不上、{differences} 处差异" if bad else f"{differences} 处差异"
        return _block("backup_drill", "attention",
                      f"昨日{word}（需关注：{problem}，耗时 {elapsed} ms；已进未读告警）", **stats)
    message = _clean(row.get("message") or "演练本身没跑起来", 60)
    return _block("backup_drill", "attention",
                  f"昨日{word}（{message}，耗时 {elapsed} ms；已进未读告警）", **stats)


# ------------------------------------------------------------------ 签到与积分：昨日
def _recon(day_str: str):
    """昨日对账结论（只读）：算不出来返回 None——「没查过」不能写成「一致」。"""
    from . import ledger_recon

    return ledger_recon.summary_for(day_str)


def _recon_sentence(report) -> tuple[str, dict]:
    """对账那一句 + 明细数。

    一致且没有延迟 → 返回空串（用户 2026-12-30 明确要求：无差异时不占位）；
    一致但有到账延迟 → 也要写出来（降级为提示不等于藏起来）。
    句子取自 daily_report_text 的同一张词条表（中文一条、英文一条），不在这里手写第二份。
    """
    if not report:
        return "", {"state": "", "diff": 0, "late": 0, "unknown": 0}
    diff = len(report.get("differences") or [])
    late = len(report.get("late") or [])
    unknown = len(report.get("unknown") or [])
    stats = {"state": "diff" if diff else ("late" if late else "ok"),
             "diff": diff, "late": late, "unknown": unknown}
    if diff:
        code, n = "daily.rollup.checkin_points.recon", diff
    elif late:
        code, n = "daily.rollup.checkin_points.recon_late", late
    else:
        return "", stats
    from . import daily_report_text
    return report_text.render(daily_report_text.build(code, n=n), "zh"), stats


def checkin_points(now_dt: datetime) -> dict:
    """昨日签到三态计数 + 积分入账。

    三态口径与看板 / 日报一致（result_state.outcome_of）：成功（ok / already）、失败（真失败）、
    需人工（no_session 这类只有本人能解开的）。等自动补跑（cooldown）单列，不算失败。
    积分入账只认当日流水；**签到成功但当日没有任何流水的账号记「未知」，不按 0 算**。
    """
    from . import checkin_service as cs
    from . import result_state

    yesterday = (now_dt.date() - timedelta(days=1)).isoformat()
    try:
        rows = db.all("SELECT r.account_id, r.result, r.detail_json, r.finished_at, "
                      "a.alias, a.platform, a.credential_issued_at "
                      "FROM checkin_records r LEFT JOIN accounts a ON a.id = r.account_id "
                      "WHERE r.checkin_date = ? ORDER BY r.id", (yesterday,))
    except Exception as exc:                        # noqa: BLE001
        return _failed("checkin_points", exc)
    if not rows:
        return _block("checkin_points", "not_run",
                      f"{NOT_RUN}（昨天没有签到记录：签到作业未启用或没有启用中的账号）",
                      day=yesterday, done=0, failed=0, human=0, waiting=0)
    done = failed = human = waiting = 0
    done_ids: list[int] = []
    for row in rows:
        result = str(row["result"] or "")
        if result in result_state.NO_ACTIVITY_RESULTS:          # 平台本来没这个活动，不算签到结果
            continue
        if cs.stale_failure(row, row):                          # 换过凭据后，换之前的旧失败不算
            continue
        if result == "cooldown":
            waiting += 1
            continue
        if result in result_state.DONE_RESULTS:
            done += 1
            done_ids.append(int(row["account_id"]))
            continue
        detail = db.loads(row["detail_json"], {}) or {}
        if result_state.outcome_of(result, str(detail.get("code") or "")) == result_state.OUTCOME_PARTIAL:
            human += 1
            continue
        failed += 1

    # 积分入账：回收站（软删除）账号的流水不计（与日报「今日积分」同一规则）
    kept = {int(item["id"]) for item in db.all("SELECT id, status FROM accounts")
            if str(item["status"] or "") != "deleted"}
    gained = spent = 0
    seen: set[int] = set()
    points_problem = ""
    try:
        for item in db.all("SELECT account_id, change FROM point_ledgers "
                           "WHERE substr(ts, 1, 10) = ?", (yesterday,)):
            account_id = int(item["account_id"])
            seen.add(account_id)
            if account_id not in kept:
                continue
            change = int(item["change"] or 0)
            if change > 0:
                gained += change
            else:
                spent += change
    except Exception as exc:                        # noqa: BLE001 - 读不出来是「未知」，不能当 0
        points_problem = type(exc).__name__
    unknown = [account_id for account_id in done_ids if account_id in kept and account_id not in seen]

    # 对账（2026-12-30）：签到得分与当日 signin 流水对不上就是账目漂移，必须出现在日报里。
    # 一字不差地复用 ledger_recon 的结论，不在这里另算一套；一致且没有延迟时 recon_text 为空 = 不占位。
    recon_report = _recon(yesterday)
    recon_text, recon_stats = _recon_sentence(recon_report)

    words = [f"成功 {done}", f"失败 {failed}", f"需人工 {human}"]
    if waiting:
        words.append(f"等自动补跑 {waiting}")
    conclusion = " · ".join(words)
    if points_problem:
        conclusion += f"；积分入账 {UNKNOWN}（当日流水读不出来：{points_problem}）"
    else:
        conclusion += f"；积分入账 {'+' if gained else ''}{gained}"
        if spent:
            conclusion += f"（另消耗 {spent}）"
        if unknown:
            conclusion += f"；{len(unknown)} 个账号当日无积分流水，积分记「{UNKNOWN}」不按 0"
    if recon_text:
        conclusion += "；" + recon_text
    status = "unknown" if points_problem else ("attention" if (failed or human or recon_stats.get("diff")) else "ok")
    return _block("checkin_points", status, conclusion, day=yesterday, done=done, failed=failed,
                  human=human, waiting=waiting, gained=gained, spent=spent, unknown=len(unknown),
                  recon=recon_stats)


# ------------------------------------------------------------------ 汇总
_COLLECTORS = {"credential_alerts": credential_alerts, "backup_drill": backup_drill,
               "checkin_points": checkin_points}


def collect(now=None) -> dict:
    """扫一遍三块昨日结论：{day, yesterday, generated_at, blocks, counts, attention}。只读。"""
    now_dt = _now(now)
    day = now_dt.date().isoformat()
    yesterday = (now_dt.date() - timedelta(days=1)).isoformat()
    blocks = {}
    for key in BLOCK_ORDER:
        try:
            blocks[key] = _COLLECTORS[key](now_dt)
        except Exception as exc:                    # noqa: BLE001 - 一块炸了不能拖垮整份日报
            blocks[key] = _failed(key, exc)
    counts = {key: int(blocks[key].get("unread") if key == "credential_alerts" else 0) for key in BLOCK_ORDER}
    attention = [key for key in BLOCK_ORDER if blocks[key].get("status") == "attention"]
    return {"day": day, "yesterday": yesterday, "generated_at": now_dt.isoformat(timespec="seconds"),
            "blocks": blocks, "counts": counts, "attention": attention}


def lines(report: dict | None = None, now=None) -> list[str]:
    """日报尾部要追加的那几行（小标题 + 三块各一行）；三块都没有时返回空列表（= 不追加）。"""
    data = report if report is not None else collect(now)
    blocks = (data or {}).get("blocks") or {}
    if not blocks:
        return []
    out = [ROLLUP_HEADING]
    for key in BLOCK_ORDER:
        line = str((blocks.get(key) or {}).get("line") or "").strip()
        if line:
            out.append(line)
    return out
