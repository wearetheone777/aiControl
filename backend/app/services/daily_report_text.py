"""日报正文的两种语言：一条消息 = code + 参数，中文与英文各一套模板。

为什么（2026-12-29）：英文界面下日报正文中英混排——"Check in: 21 succeeded · 本来已签 3 · 等自动补跑 1"。
根因是 services/notifier.report_message 用 f-string 只拼中文长句，不像体检报告有 markdown_en。
本模块把日报正文（签到 / 今日积分 / 近 7 天 / 最长连登 / 下次任务 / 需要处理逐条 / 即将过期 / 成长中心 /
昨日结论三块）收敛成与 services/report_text 完全同构的一份：code + 参数 + 双语词条表 + 未知 code 兜底。

口径（与 report_text 一致，不另起一套）：
  · 整句只写在本表里一次，业务代码只说 code 与参数（msg("daily.checkin", done=1, ...)）；
  · 参数只放数据（数字、账号别名、平台名、任务名、平台原文），句子结构留在模板里；
  · 中文模板逐字等于改动前的原文（tests/test_daily_report_i18n.py 有基线快照守着，中文表现不退化）；
  · 渲染与兜底直接复用 report_text.render：本表在导入时并进 report_text.MESSAGES，
    所以未知 code / 缺英文走的是同一套兜底（中文「文案缺失」、英文 ASCII 兜底），不另写一个渲染器；
  · 账号别名 / 任务名 / 平台显示名是数据，英文侧不翻译（与报告页 data-i18n-skip 同一口径）；
    平台显示名有英文名的走 report_text.platform_en（与体检报告、i18n-en.js 同一份译名）。

昨日结论三块的中文字面来自 services/daily_rollup（那一块的取数与口径在它里面，本模块不改它的实现），
中文模板直接透传它给的那一行；英文按同一份结构化 stats 渲染，不重新取数。
"""
from __future__ import annotations

from . import report_text
from .report_text import has_cjk, mlist, msg, plural, render        # 同一套构造 / 渲染 / 兜底

#: 英文界面下「平台原文是中文」时用的替代说法（绝不把中文原文丢进英文正文）
NO_ENGLISH_DETAIL = "no English detail from the platform"

#: 分项之间的连接符（中文「；」，英文「; 」）：与 report_text.LIST_SEP 同一个角色
JOIN_SEP = {"zh": "；", "en": "; "}

_WEEKDAYS_EN = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

#: 昨日结论三块：中文那一侧就是 daily_rollup 给的行，原样透传（它自己改口径时这边自动跟上）
_ROLLUP_BLOCKS = ("credential_alerts", "backup_drill", "checkin_points")


def data_en(text: str, limit: int = 160) -> str:
    """数据字段进英文正文：原文本身就是英文才带上，中文原文退回一句「平台没给英文说明」。

    与 health_report 里 reason_en 的处理同一条规则（平台报错原文是数据，不能机翻，也不能丢中文）。
    """
    raw = str(text or "").replace("\n", " ").replace("\r", " ").strip()
    if not raw or has_cjk(raw):
        return NO_ENGLISH_DETAIL
    return raw if len(raw) <= limit else raw[: max(1, limit - 1)].rstrip(" ,.;") + "…"


#: 机器码 → 英文显示名。全 ASCII 的名字会被当成「原文本来就是英文」直接印出去，
#: 于是平台侧的任务 key 在英文正文里就成了原始 key（如「新人任务」显示 newcomer_tasks）。
#: 只在英文正文里用；中文侧照旧走适配器/任务表给的原名。
CODE_EN = {
    "newcomer_tasks": "Newcomer tasks",
}

#: 面板自带的默认任务名（seed.py 建的）英文名。这几个是产品文案，不是用户起的名字；
#: 表里没有的名字按数据照原文（task_en 的口径）。
TASK_EN = {
    "每日全平台签到": "Daily check-in on every platform",
    "午间补跑 + 过期检查": "Midday catch-up run + expiry check",
}


def name_en(what: str, *fallbacks, generic: str = "Action") -> str:
    """动作 / 目标 / 成长项的显示名进英文：原文是英文就照原样，是中文就退回机器码，都不印中文。

    这些名字是适配器给的数据（账号别名、任务名之外的一类）；中文界面照原文显示不变，
    英文界面认不出来时给通用词，绝不让中文混进英文正文。
    """
    for item in (what, *fallbacks):
        text = str(item or "").strip()
        if text and not has_cjk(text):
            return CODE_EN.get(text, text)
    return generic


def task_en(name: str) -> str:
    """任务名进英文正文：面板自带的默认任务名给译名，其余照原文。

    面板 seed 出来的两个默认任务（seed.py）是产品给的文案，英文正文里给译名；
    用户自己起的 / 改过的任务名属于数据，照原文显示，不机翻（与「任务名是数据」同一口径）。
    """
    raw = str(name or "").strip()
    if not raw:
        return ""
    return TASK_EN.get(raw, raw)


def who(alias: str, platform: str) -> dict:
    """「账号别名（平台名）」：中文用全角括号 + 原显示名，英文用半角括号 + 平台英译名。"""
    name = str(platform or "").strip()
    return msg("daily.who", alias=str(alias or ""), platform=name, platform_en=report_text.platform_en(name))


def join(nodes, lang: str, sep: str | None = None) -> str:
    """把若干消息按该语言的连接符拼起来（中文「；」/ 英文「; 」）。只做列表连接，句子仍在词条表里。"""
    parts = [render(node, lang) for node in (nodes or [])]
    cut = sep if sep is not None else JOIN_SEP["en" if lang == "en" else "zh"]
    return cut.join(part for part in parts if part)


# ------------------------------------------------------------------ 日报正文的模板表
#: 中文 / 英文模板表。{name} 是参数占位；同一条消息在两种语言里可以引用不同的参数
#: （例如英文用 platform_en 与 day_plural，中文用 platform 与原文的天数）。
MESSAGES: dict[str, dict] = {
    # ---- 抬头
    "daily.title": {
        "zh": "aiControl 日报 · {stamp} 周{weekday}",
        "en": "aiControl daily report · {stamp} {weekday_en}",
    },
    # ---- 签到
    "daily.checkin": {
        "zh": "签到：成功 {done}{already}{waiting}{failed}{idle}（共 {active} 个启用账号）",
        "en": "Check in: {done} succeeded{already}{waiting}{failed}{idle} ({active} {account_plural} enabled)",
    },
    "daily.checkin.already": {"zh": " · 本来已签 {n}", "en": " · {n} already signed in"},
    "daily.checkin.waiting": {"zh": " · 等自动补跑 {n}", "en": " · {n} waiting to retry"},
    "daily.checkin.failed": {"zh": " · 没签成 {n}", "en": " · {n} failed"},
    "daily.checkin.idle": {"zh": " · 今天没跑 {n}", "en": " · {n} not run today"},
    # ---- 今日积分
    "daily.points": {
        "zh": "今日积分：{total}{parts}，当前余额合计 {balance}",
        "en": "Points today: {total}{parts} · total balance {balance}",
    },
    "daily.points.parts": {"zh": "（{items}）", "en": " ({items})"},
    "daily.points.reason.signin": {"zh": "签到 {n}", "en": "Check-in {n}"},
    "daily.points.reason.growth": {"zh": "成长中心 {n}", "en": "Growth center {n}"},
    "daily.points.reason.claim": {"zh": "任务奖励 {n}", "en": "Task rewards {n}"},
    "daily.points.reason.lottery": {"zh": "抽奖 {n}", "en": "Lottery {n}"},
    "daily.points.reason.adjust": {"zh": "余额校准 {n}", "en": "Balance adjustment {n}"},
    # 认不出的流水来源：中文照原文（不丢信息），英文也照原文（那是内部分类码，不是中文长句）
    "daily.points.reason.other": {"zh": "{label} {n}", "en": "{label} {n}"},
    # ---- 近 7 天
    "daily.points.week": {
        "zh": "近 7 天积分：获得 +{gained}、消耗 {spent}，净 {net}",
        "en": "Points over the last 7 days: +{gained} earned, {spent_abs} spent, net {net}",
    },
    # ---- 最长连登
    "daily.streak": {
        "zh": "最长连登：{alias} {kind} {days} 天",
        "en": "Longest streak: {alias} — {days} {day_plural} {kind}",
    },
    "daily.streak.continuous": {"zh": "连续", "en": "in a row"},
    "daily.streak.platform": {"zh": "累计打卡", "en": "in total"},
    # ---- 下次任务 / 等待补跑
    # 英文侧的 {name_en}：默认任务名给译名、用户起的名字照原文（见 task_en）；中文照旧用 {name}
    "daily.upcoming": {"zh": "{what}：{name} · {stamp}", "en": "{what}: {name_en} · {stamp}"},
    "daily.upcoming.retry": {"zh": "等待补跑", "en": "Waiting to retry"},
    "daily.upcoming.next": {"zh": "下次任务", "en": "Next job"},
    # ---- 需要处理
    "daily.todo.heading": {"zh": "需要处理：", "en": "Needs attention:"},
    "daily.todo.status.expired": {"zh": "登录失效", "en": "Signed out"},
    "daily.todo.status.restricted": {"zh": "账号受限", "en": "Restricted"},
    "daily.todo.accounts": {"zh": "{what}：{names}{more}", "en": "{what}: {names}{more}"},
    "daily.todo.accounts.more": {"zh": " 等 {n} 个", "en": " and {n} more"},
    "daily.who": {"zh": "{alias}（{platform}）", "en": "{alias} ({platform_en})"},
    "daily.checkin.label.cooldown": {"zh": "等自动补跑", "en": "Waiting to retry"},
    "daily.checkin.label.failed": {"zh": "没签成", "en": "Not signed in"},
    "daily.checkin.label.device_rejected": {"zh": "设备号被占", "en": "Device number already taken"},
    "daily.checkin.label.channel_blocked": {"zh": "被平台拦截", "en": "Blocked by the platform"},
    "daily.todo.checkin": {"zh": "{what}：{who}——{reason}", "en": "{what}: {who} — {reason_en}"},
    "daily.todo.action": {"zh": "{action} {what}：{who}——{reason}",
                          "en": "{action_en} {what}: {who} — {reason_en}"},
    "daily.todo.action.waiting": {"zh": "等自动补跑", "en": "waiting to retry"},
    "daily.todo.action.failed": {"zh": "没做成", "en": "not done"},
    "daily.todo.credential": {"zh": "{what}：{who}（{why}）", "en": "{what}: {who} ({why})"},
    "daily.cred.access.gone": {"zh": "登录凭证已过期", "en": "Login credential expired"},
    "daily.cred.access.left": {
        "zh": "登录凭证还有 {n} 天过期",
        "en": "Login credential expires in {n} {day_plural}",
    },
    "daily.cred.refresh.gone": {"zh": "续期令牌已过期", "en": "Refresh token expired"},
    "daily.cred.refresh.left": {
        "zh": "续期令牌还有 {n} 天过期",
        "en": "Refresh token expires in {n} {day_plural}",
    },
    "daily.cred.why.access": {"zh": "不会自动续期", "en": "it will not renew automatically"},
    "daily.cred.why.refresh": {
        "zh": "续期令牌到期后要重新登录",
        "en": "a re-login is needed once the refresh token expires",
    },
    "daily.todo.more": {"zh": "另有 {n} 项，详见面板", "en": "{n} more {item_plural} — see the panel"},
    "daily.todo.none": {"zh": "一切正常，没有需要处理的事项。", "en": "All good — nothing needs attention."},
    # ---- 即将过期的积分
    "daily.expiring": {
        "zh": "即将过期的积分：{count} 项共 {points} 分（{days} 天内{est}）——{items}{more}",
        "en": "Expiring points: {count} {entry_plural}, {points} points in total (within {days} days{est}) "
              "— {items_en}{more}",
    },
    "daily.expiring.est": {
        "zh": "，其中 {n} 项按平台积分时效规则估算",
        "en": ", {n} estimated from each platform's points-validity rule",
    },
    "daily.expiring.item": {
        "zh": "{alias} {points} 分 {days} 天后",
        "en": "{alias} {points} points in {days} {day_plural}",
    },
    "daily.expiring.more": {"zh": "…", "en": "…"},
    # ---- 成长中心
    "daily.growth": {"zh": "成长中心：{items}", "en": "Growth center: {items}"},
    "daily.growth.item": {"zh": "{name} +{n}", "en": "{name_en} +{n}"},
    # ---- 昨日结论（小标题 + 三块）
    "daily.rollup.heading": {"zh": "{line}", "en": "── Yesterday's results ──"},
    # 凭据：未读告警
    "daily.rollup.credential_alerts.attention": {
        "zh": "{line}",
        "en": "{unread} unread {alert_plural} ({groups}{system}); most urgent: {urgent}{external}",
    },
    "daily.rollup.credential_alerts.ok": {
        "zh": "{line}",
        "en": "{unread} unread {alert_plural} ({groups}{system}) — nothing in the four kinds needs a human{external}",
    },
    "daily.rollup.credential_alerts.not_run": {
        "zh": "{line}",
        "en": "not run (the unread ledger has no record at all: the credential patrol never ran, or the data was "
              "just reset){external}",
    },
    "daily.rollup.credential_alerts.unknown": {
        "zh": "{line}",
        "en": "unknown (this check itself failed: {error}){external}",
    },
    "daily.rollup.credential_alerts.groups": {
        "zh": "{expired} · {expiring} · {renew} · {nosession}",
        "en": "{expired} · {expiring} · {renew} · {nosession}",
    },
    "daily.alert_kind.expired": {"zh": "已失效 {n}", "en": "expired {n}"},
    "daily.alert_kind.expiring_soon": {"zh": "即将到期 {n}", "en": "expiring soon {n}"},
    "daily.alert_kind.renew_failed": {"zh": "续期失败 {n}", "en": "renewal failed {n}"},
    "daily.alert_kind.no_session": {"zh": "无会话 {n}", "en": "no session {n}"},
    "daily.rollup.credential_alerts.system": {"zh": " · 备份演练告警 {n}", "en": " · backup drill alerts {n}"},
    "daily.rollup.credential_alerts.urgent": {"zh": "{who} · {kind} · {when}", "en": "{who} — {kind}; {when}"},
    "daily.rollup.credential_alerts.when": {"zh": "到期 {when}", "en": "expires {when}"},
    "daily.rollup.credential_alerts.when_unknown": {"zh": "到期时间未知", "en": "expiry time unknown"},
    # 外部会话（客户端只读快照）单独一句：不是临期 / 失效 / 续期失败里的任何一类，而是「随时会被客户端切号带走，
    # 建议迁移」。中文由 daily_rollup 用同一条模板渲染成句子；英文由 _credential_block 作为后缀接上去。
    "daily.rollup.credential_alerts.external": {
        "zh": "外部会话 {n} 个（客户端导入的只读会话，客户端切号即失效）：建议到账号详情点「迁移到本项目登录」",
        "en": "; {n} {account_plural} are read-only sessions imported from a client and break as soon as that "
              "client switches accounts — open the account details and click "
              "\"Migrate to a sign-in of this project\"",
    },
    # 认不出的告警类型：英文给通用说法，绝不抄中文标签
    "daily.alert_kind.credential": {"zh": "凭据告警", "en": "credential alert"},
    # 「最紧迫的一条」是什么事（不带计数）：中文这一侧与 cred_alert_center 的标签同口径
    "daily.urgent_kind.expired": {"zh": "凭据已失效", "en": "credential rejected"},
    "daily.urgent_kind.expiring_soon": {"zh": "即将到期", "en": "expiring soon"},
    "daily.urgent_kind.renew_failed": {"zh": "续期失败", "en": "renewal failed"},
    "daily.urgent_kind.no_session": {"zh": "无会话", "en": "no session"},
    "daily.urgent_kind.credential": {"zh": "凭据告警", "en": "credential alert"},
    # 备份演练
    "daily.rollup.backup_drill.ok": {
        "zh": "{line}",
        "en": "Yesterday the drill {word} ({aligned}/{total} {table_plural} matched, {elapsed} ms){caveat}",
    },
    "daily.rollup.backup_drill.inconsistent": {
        "zh": "{line}",
        "en": "Yesterday the drill was inconsistent (needs attention: {problem}, {elapsed} ms; it went into the "
              "unread alerts)",
    },
    "daily.rollup.backup_drill.failed": {
        "zh": "{line}",
        "en": "Yesterday the drill failed ({message}, {elapsed} ms; it went into the unread alerts)",
    },
    "daily.rollup.backup_drill.not_run": {"zh": "{line}", "en": "not run ({why})"},
    "daily.rollup.backup_drill.unknown": {"zh": "{line}", "en": "unknown (this check itself failed: {error})"},
    "daily.drill.ok": {"zh": "一致", "en": "matched"},
    "daily.drill.degraded": {"zh": "降级通过", "en": "passed in degraded mode"},
    "daily.drill.degraded.caveat": {
        "zh": "—— 这份备份没有 manifest，只能比行数、无法校 sha256",
        "en": " — the backup has no manifest, so only row counts could be compared and sha256 could not be "
              "verified",
    },
    "daily.drill.problem.bad": {"zh": "{bad} 张表对不上、{differences} 处差异",
                                "en": "{bad} {table_plural} out of line, {differences} differences"},
    "daily.drill.problem.diff": {"zh": "{differences} 处差异", "en": "{differences} differences"},
    "daily.drill.not_run.disabled": {"zh": "作业未启用：{reason}", "en": "the job is disabled: {reason}"},
    "daily.drill.not_run.never": {"zh": "还没有任何演练记录：这个作业还没跑过",
                                  "en": "this job has never run, so there is no drill record yet"},
    "daily.drill.not_run.yesterday": {
        "zh": "昨天没有演练记录：作业未启用或昨天没开机；最近一次是 {latest}",
        "en": "no drill record for yesterday: the job is disabled or the machine was off; the latest one is "
              "{latest}",
    },
    "daily.rollup.failed": {
        "zh": "{line}",
        "en": "yesterday's results could not be checked ({error}); the three blocks are not trustworthy today",
    },
    # ---- 签到与积分
    "daily.rollup.checkin_points.ok": {"zh": "{line}", "en": "{counts}{points}{recon}"},
    "daily.rollup.checkin_points.attention": {"zh": "{line}", "en": "{counts}{points}{recon}"},
    "daily.rollup.checkin_points.unknown": {"zh": "{line}", "en": "{counts}{points}{recon}"},
    "daily.rollup.checkin_points.not_run": {
        "zh": "{line}",
        "en": "not run (no check-in record for yesterday: the check-in job is disabled or no account is enabled)",
    },
    "daily.rollup.checkin_points.counts": {
        "zh": "成功 {done} · 失败 {failed} · 需人工 {human}{waiting}",
        "en": "{done} succeeded · {failed} failed · {human} needed manual help{waiting}",
    },
    "daily.rollup.checkin_points.waiting": {"zh": " · 等自动补跑 {n}", "en": " · {n} waiting to retry"},
    "daily.rollup.checkin_points.credited": {"zh": "；积分入账 {gained}{spent}",
                                             "en": "; {gained} points credited{spent}"},
    "daily.rollup.checkin_points.spent": {"zh": "（另消耗 {n}）", "en": " ({n} spent)"},
    "daily.rollup.checkin_points.unknown_points": {
        "zh": "；{n} 个账号当日无积分流水，积分记「未知」不按 0",
        "en": "; {n} {account_plural} had no points ledger that day, so their points stay unknown, not 0",
    },
    "daily.rollup.checkin_points.unreadable": {
        "zh": "；积分入账 未知（当日流水读不出来：{error}）",
        "en": "; points credited: unknown (that day's ledger could not be read: {error})",
    },
    # 对账（2026-12-30）：签到得分与当日 signin 流水是否对得上。一致且没有延迟时整句不出现（不占位），
    # 所以这里只有「有差异」与「一致但有延迟」两种说法。
    "daily.rollup.checkin_points.recon": {
        "zh": "对账：{n} 个账号有差异",
        "en": "; reconciliation: {n} {account_plural} with differences",
    },
    "daily.rollup.checkin_points.recon_late": {
        "zh": "对账：一致（另 {n} 个账号到账延迟，已降级为提示）",
        "en": "; reconciliation: consistent ({n} {account_plural} were credited late and shown as a hint)",
    },
}


#: 日报最尾那一行凭据周报摘要（2026-12-29）。与日报其它行同一套 code + 参数 + 双语模板：
#: 页面 / 渠道只拿成品，不在业务代码里拼中文长句。
#: 口径：只有「本周与上周都没有新增到期、也没有修复、也没有窗口内到期」时才写「本周无相关事件」，
#: 不写「新增到期 0」——没数据不是 0；真为 0（例如上周 2 个、本周 0 个）照实写 0。
MESSAGES.update({
    "daily.weekly.none": {
        "zh": "凭据周报：本周无相关事件",
        "en": "Credential weekly: no credential events this week",
    },
    "daily.weekly.line": {"zh": "凭据周报：{body}{top}", "en": "Credential weekly: {body}{top}"},
    "daily.weekly.line.notop": {"zh": "凭据周报：{body}", "en": "Credential weekly: {body}"},
    "daily.weekly.body": {
        "zh": "本周新增到期 {new}、已修复 {fixed}、{days} 天内到期 {upcoming}",
        "en": "{new} new {expiry_plural}, {fixed} {recovery_plural}, {upcoming} expiring within {days} {day_plural}",
    },
    "daily.weekly.top": {"zh": "，最需处理：{who}", "en": "; top item: {who}"},
})

#: 不规则复数（只在英文模板里用）
IRREGULAR = {"entry": ("entry", "entries"), "day": ("day", "days"), "table": ("table", "tables")}


def _with_plurals(code: str, params: dict) -> dict:
    """按英文模板实际引用的名词补单复数（模板里只写 {account_plural} 这类占位，不写条件判断）。"""
    template = (MESSAGES.get(code) or {}).get("en") or ""
    filled = dict(params)
    sources = {
        "account": ("active", "accounts", "unknown", "n"),
        "day": ("days", "n"),
        "item": ("items",),
        "entry": ("count",),
        "table": ("total", "bad"),
        "alert": ("unread", "n", "count"),
        "expiry": ("new",),
        "recovery": ("fixed",),
    }
    for noun, keys in sources.items():
        if f"{{{noun}_plural}}" not in template:
            continue
        for key in keys:
            value = params.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                one, many = IRREGULAR.get(noun, (noun, noun + "s"))
                filled[f"{noun}_plural"] = plural(value, one, many)
                break
    return filled


def build(code: str, **params) -> dict:
    """一条日报消息：code + 参数，英文侧要用的单复数在这里一次补好（模板里只写占位）。"""
    return msg(code, **_with_plurals(code, params))


def title(now) -> dict:
    """日报抬头：中文「aiControl 日报 · 12-29 周二」，英文「aiControl daily report · 12-29 Tue」。"""
    stamp = f"{now:%m-%d}"
    return build("daily.title", stamp=stamp, weekday="一二三四五六日"[now.weekday()],
                 weekday_en=_WEEKDAYS_EN[now.weekday()])


# ------------------------------------------------------------------ 昨日结论三块
def _kind_node(kind: str, count: int) -> dict:
    """告警四类的一项：「已失效 1」/「expired 1」；认不出的类型按通用说法，不抄中文标签。"""
    code = kind if kind in ("expired", "expiring_soon", "renew_failed", "no_session") else "credential"
    return build(f"daily.alert_kind.{code}", n=count)


def _account_platform(account_id) -> str:
    """最紧迫那条的账号所属平台显示名（账号别名与平台名是数据，英文侧只换平台的英译名）。"""
    from .. import db
    from ..adapters import registry

    try:
        row = db.one("SELECT platform FROM accounts WHERE id = ?", (int(account_id),))
    except Exception:                                   # noqa: BLE001 - 取不到平台名不影响这一句
        return ""
    return registry.platform_name(row["platform"]) if row else ""


def _credential_block(block: dict) -> dict:
    """凭据未读告警：中文透传 daily_rollup 那一行；英文按同一份 stats 渲染（四类分项 + 最紧迫的一条）。"""
    kinds = {str(key): int(value or 0) for key, value in (block.get("kinds") or {}).items()}
    unread = int(block.get("unread") or 0)
    system = sum(kinds.get(kind, 0) for kind in
                 ("backup_drill_inconsistent", "backup_drill_failed"))
    groups = build("daily.rollup.credential_alerts.groups",
                   expired=_kind_node("expired", kinds.get("expired", 0)),
                   expiring=_kind_node("expiring_soon", kinds.get("expiring_soon", 0)),
                   renew=_kind_node("renew_failed", kinds.get("renew_failed", 0)),
                   nosession=_kind_node("no_session", kinds.get("no_session", 0)))
    urgent = block.get("most_urgent") or {}
    who_node = who(str(urgent.get("alias") or ""), _account_platform(urgent.get("account_id")))
    urgent_kind = str(urgent.get("kind") or "")
    kind_node = msg("daily.urgent_kind." + (urgent_kind if urgent_kind in
                                            ("expired", "expiring_soon", "renew_failed", "no_session")
                                            else "credential"))
    when = str(urgent.get("expire_at") or "").replace("T", " ")[:16]
    when_node = (build("daily.rollup.credential_alerts.when", when=when) if when
                 else msg("daily.rollup.credential_alerts.when_unknown"))
    status = str(block.get("status") or "")
    code = {"attention": "daily.rollup.credential_alerts.attention",
            "not_run": "daily.rollup.credential_alerts.not_run",
            "unknown": "daily.rollup.credential_alerts.unknown"}.get(
        status, "daily.rollup.credential_alerts.ok")
    # 外部会话（只读快照）：有账号才接这一句，没有就一个字都不加（不占位、不写「0 个」）
    ext_count = int((block.get("external") or {}).get("count") or 0)
    return build(code, line=block.get("line") or "", unread=unread, groups=groups,
                 system=build("daily.rollup.credential_alerts.system", n=system) if system else "",
                 urgent=(build("daily.rollup.credential_alerts.urgent", who=who_node, kind=kind_node,
                               when=when_node) if urgent else ""),
                 external=(build("daily.rollup.credential_alerts.external", n=ext_count) if ext_count else ""),
                 error=str(block.get("error") or ""))


def _drill_block(block: dict) -> dict:
    """备份演练：中文透传；英文按四态各一句（降级是「降级通过」，并写明无法校 sha256）。"""
    state = str(block.get("state") or "")
    elapsed = int(block.get("elapsed_ms") or 0)
    total = int(block.get("tables_total") or 0)
    aligned = int(block.get("tables_ok") or 0)
    differences = int(block.get("differences") or 0)
    status = str(block.get("status") or "")
    common = {"line": block.get("line") or "", "elapsed": elapsed, "total": total,
              "differences": differences, "error": str(block.get("error") or "")}
    if status == "not_run":
        return build("daily.rollup.backup_drill.not_run", why=_drill_not_run_why(block), **common)
    if status == "unknown":
        return build("daily.rollup.backup_drill.unknown", **common)
    if state in ("ok", "degraded"):
        caveat = ""
        if state == "degraded":
            caveat = msg("daily.drill.degraded.caveat")
        return build("daily.rollup.backup_drill.ok", aligned=aligned, word=msg(f"daily.drill.{state}"),
                     caveat=caveat, **common)
    if state == "inconsistent":
        bad = max(total - aligned, 0)
        problem = (build("daily.drill.problem.bad", bad=bad, differences=differences) if bad
                   else build("daily.drill.problem.diff", differences=differences))
        return build("daily.rollup.backup_drill.inconsistent", problem=problem, **common)
    return build("daily.rollup.backup_drill.failed", message=data_en(_drill_message(block)), **common)


def _drill_message(block: dict) -> str:
    """演练失败原因：台账里的原文（数据），英文侧只在它是英文时带上。"""
    return str(block.get("message") or "")


def _drill_not_run_why(block: dict) -> dict:
    """昨天为什么没有演练记录：作业被关 / 从没跑过 / 昨天没跑（最近一次是哪天）。与 daily_rollup 同一判断顺序。"""
    from . import backup_drill_job

    latest = str(block.get("latest") or "")
    try:
        enabled, why = backup_drill_job.enabled()
    except Exception:                                   # noqa: BLE001 - 判断不出来就只说「没有记录」
        enabled, why = True, ""
    if not enabled:
        return build("daily.drill.not_run.disabled", reason=data_en(why, 60))
    if latest:
        return build("daily.drill.not_run.yesterday", latest=latest)
    return msg("daily.drill.not_run.never")


def _checkin_points_block(block: dict) -> dict:
    """昨日签到与积分：中文透传；英文按三态计数 + 积分入账（未知不按 0）。"""
    done = int(block.get("done") or 0)
    failed = int(block.get("failed") or 0)
    human = int(block.get("human") or 0)
    waiting = int(block.get("waiting") or 0)
    gained = int(block.get("gained") or 0)
    spent = int(block.get("spent") or 0)
    unknown = int(block.get("unknown") or 0)
    status = str(block.get("status") or "")
    counts = build("daily.rollup.checkin_points.counts", done=done, failed=failed, human=human,
                   waiting=build("daily.rollup.checkin_points.waiting", n=waiting) if waiting else "")
    if status == "unknown":
        # 「当日流水读不出来」与「没有流水」不是一回事：这里不写 0，只写未知
        points = build("daily.rollup.checkin_points.unreadable", error=str(block.get("error") or ""))
    else:
        points = build("daily.rollup.checkin_points.credited",
                       gained=f"+{gained}" if gained else str(gained),
                       spent=build("daily.rollup.checkin_points.spent", n=-spent) if spent else "")
        if unknown:
            points = build("daily.rollup.checkin_points.unknown_points", n=unknown)
    code = {"attention": "daily.rollup.checkin_points.attention",
            "unknown": "daily.rollup.checkin_points.unknown",
            "not_run": "daily.rollup.checkin_points.not_run"}.get(status, "daily.rollup.checkin_points.ok")
    # 对账那一句：有差异 / 有延迟才出（中文那一侧由 daily_rollup 拼进 line，这里只补英文那一侧）
    recon_stats = block.get("recon") or {}
    recon = ""
    if status != "not_run":
        if int(recon_stats.get("diff") or 0):
            recon = build("daily.rollup.checkin_points.recon", n=int(recon_stats["diff"]))
        elif int(recon_stats.get("late") or 0):
            recon = build("daily.rollup.checkin_points.recon_late", n=int(recon_stats["late"]))
    return build(code, line=block.get("line") or "", counts=counts, points=points, recon=recon)


def weekly_line(report: dict) -> dict:
    """日报最尾那一行凭据周报摘要（一条消息：code + 参数）。

    report 是 services.credential_weekly.collect() 的结果——同一份取数与判定，这里只挑几个数、
    再拼一句话，不重新算「谁是新增、谁算修复」。

    没有任何周事件时不写 0（口径：未知 / 无数据不当作 0）：整行退成「凭据周报：本周无相关事件」；
    有事件就照实写本周新增、已修复、窗口内到期三个数，并把最需处理的那一条带出来。
    """
    compare = (report or {}).get("compare") or {}
    dead = compare.get("dead") or {}
    fixed = (report or {}).get("fixed") or []
    upcoming = (report or {}).get("upcoming") or []
    days = int((report or {}).get("upcoming_days") or 7)
    new, last = int(dead.get("this") or 0), int(dead.get("last") or 0)
    if new == 0 and last == 0 and not fixed and not upcoming:
        return build("daily.weekly.none")
    body = build("daily.weekly.body", new=new, fixed=len(fixed), upcoming=len(upcoming), days=days)
    top = (report or {}).get("top") or []
    if not top:
        return build("daily.weekly.line.notop", body=body)
    first = top[0]
    # 账号别名与平台名是数据：中文侧用平台的显示名，英文侧换 report_text.platform_en 那一份译名
    who_node = who(str(first.get("alias") or ""), _account_platform(first.get("account_id")))
    return build("daily.weekly.line", body=body, top=build("daily.weekly.top", who=who_node))


_COLLECTORS = {"credential_alerts": _credential_block, "backup_drill": _drill_block,
               "checkin_points": _checkin_points_block}


def rollup_nodes(report: dict) -> list[dict]:
    """日报尾部三块昨日结论的消息节点（小标题 + 三块）。没有块时返回空列表（= 不追加）。"""
    blocks = (report or {}).get("blocks") or {}
    if not blocks:
        return []
    out = [build("daily.rollup.heading", line="── 昨日结论 ──")]
    for key in _ROLLUP_BLOCKS:
        block = blocks.get(key) or {}
        if not str(block.get("line") or "").strip():
            continue
        try:
            out.append(_COLLECTORS[key](block))
        except Exception:                               # noqa: BLE001 - 一块渲染不出来不能吞掉整份日报
            out.append(build("daily.rollup.heading", line=str(block.get("line") or "")))
    return out


# ------------------------------------------------------------------ 并进 report_text 那一张表
def register() -> None:
    """把日报的 code 并进 report_text.MESSAGES：同一张表、同一个 render、同一套未知 code 兜底。

    「缺英文 → ASCII 兜底 / 缺中文 → 文案缺失」这两条兜底只实现一次（report_text.render），
    日报这边不再写第二个渲染器；后加的不覆盖已有同名条目（将来搬进 report_text 时不会双份）。
    """
    for code, entry in MESSAGES.items():
        report_text.MESSAGES.setdefault(code, dict(entry))


register()
