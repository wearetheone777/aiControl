"""体检报告的文案表：一条消息 = code + 参数，中文与英文各一套模板。

为什么（2026-12-29）：英文界面下报告外壳已经是英文，但「需先处理」的建议句与六节结论句仍是后端拼出来的中文长句
（例如「千问办公 QwenWork 失败 3 条，成功率 0.0%（需重新登录 3）」）。根因是这些句子在 services/health_report 里
用 f-string 直接拼中文，绕过了词条层。本模块把面向用户的话收敛成一张表：

  · 每种语言的整句只写在这里一次（不散落在业务代码里，也不做「半句 + 值 + 半句」的拼接）；
  · 业务代码只说 code 与参数（`msg("checkin.item.what", count=3, rate="0.0%", ...)`），参数里可以再嵌一条消息；
  · 中文模板逐字等于改动前的原文（中文表现不退化，tests/test_health_report_i18n.py 有基线快照守着）；
  · 英文界面用英文模板，缺英文时返回 ASCII 兜底句，绝不把中文丢给英文界面。

口径：参数只放数字、枚举码、账号别名这类数据；句子结构（顿号、括号、「建议：」这些）一律留在模板里，
这样两种语言的标点与语序各按自己的习惯，不做逐段机翻。
"""
from __future__ import annotations

import re

#: 英文界面拿不到英文文案时的兜底（只放 ASCII：英文页不允许漏出中文）
FALLBACK_EN = "(text unavailable)"
#: 中文侧的兜底（正常不会出现：中文模板是权威的一份；真缺了要能一眼看出来）
FALLBACK_ZH = "（文案缺失：{code}）"

#: 列表连接符：中文用顿号，英文用逗号
LIST_SEP = {"zh": "、", "en": ", "}

_PLACEHOLDER = re.compile(r"\{(\w+)\}")


def msg(code: str, **params) -> dict:
    """一条消息：{code, params}。params 里的值可以是数字、字符串，也可以再嵌一条消息或一组消息。"""
    return {"code": str(code), "params": dict(params)}


def mlist(items) -> dict:
    """一串消息按语言自己的连接符拼起来（中文「、」/ 英文「, 」）：给「失败 3、等补跑 1」这种分项用。"""
    return {"code": "__list__", "params": {"items": [item for item in (items or []) if item is not None]}}


def plural(count, one: str, other: str) -> str:
    """英文名词单复数：只在英文模板里用，中文模板不引用这个参数。"""
    return one if int(count) == 1 else other


def _template(code: str, lang: str):
    entry = MESSAGES.get(code)
    if not entry:
        return None
    return entry.get(lang)


def render(node, lang: str = "zh") -> str:
    """把一条消息渲染成一句话。lang="en" 时绝不回落到中文（缺英文 → ASCII 兜底）。"""
    lang = "en" if str(lang).lower() == "en" else "zh"
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if not isinstance(node, dict):
        return str(node)
    code = str(node.get("code") or "")
    params = node.get("params") or {}
    if code == "__list__":
        sep = LIST_SEP[lang]
        return sep.join(render(item, lang) for item in (params.get("items") or []))
    template = _template(code, lang)
    if template is None:
        # 未知 code / 该语言还没写：中文给「文案缺失」，英文给 ASCII 兜底，都不抛异常
        if lang == "zh":
            return FALLBACK_ZH.format(code=code)
        return FALLBACK_EN

    def sub(match):
        name = match.group(1)
        if name not in params:
            return ""
        return render(params[name], lang)

    return _PLACEHOLDER.sub(sub, template)


def has_cjk(text: str) -> bool:
    """这句里有中日韩字符吗（英文界面的自检用）。"""
    return bool(re.search(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]", str(text or "")))


#: 平台显示名的英文名：只登记显示名里带中文的那些（纯英文显示名原样用）。
#: 与 js/i18n-en.js 里平台词条的译名保持一致，免得同一个平台在两个页面两种叫法。
PLATFORM_EN = {
    "百度搭子 DuMate": "Baidu DuMate", "豆包": "Doubao", "有道 LobsterAI": "Youdao LobsterAI",
    "智谱清言": "Zhipu Qingyan", "ModelScope 魔搭": "ModelScope", "妙手 CatPaw": "Miaoshou CatPaw",
    "千问办公 QwenWork": "QwenWork", "讯飞 Loomy": "iFlytek Loomy",
    "ZCode 智谱 CLI": "ZCode Zhipu CLI", "小米 MiMo": "Xiaomi MiMo", "Meoo 秒悟": "Meoo Miaowu",
    "办公小浣熊": "Office Raccoon", "WPS 灵犀": "WPS Lingxi", "扣子 Coze": "Coze",
    "秘塔 AI": "Metaso AI", "海螺 AI": "Hailuo AI", "360 智脑": "360 Zhinao",
    "通义千问": "Qwen", "腾讯元宝": "Tencent Yuanbao", "文心一言": "ERNIE Bot",
    "讯飞星火": "iFlytek Spark", "知乎直答": "Zhihu Zhida",
}


def platform_en(name: str) -> str:
    """平台显示名 → 英文名；不在表里就原样给（原本就是英文名的情况占多数）。"""
    text = str(name or "")
    return PLATFORM_EN.get(text, text)


#: 六节的节名
SECTION_LABELS = {
    "credential": ("凭据", "Credentials"),
    "checkin": ("签到", "Check-ins"),
    "ledger": ("账目", "Ledger"),
    "expiry": ("到期", "Expiry"),
    "jobs": ("作业", "Jobs"),
    "notify": ("通知", "Notifications"),
}

#: 中文/英文模板表。{name} 是参数占位；同一条消息在两种语言里可以引用不同的参数
#: （比如作业的「连续失败 N 次」中文要把平台给的原文带上，英文只需要数字）。
MESSAGES: dict[str, dict] = {
    # ---- 通用
    "section.failed": {
        "zh": "{label}：检查出错（{error}），这一类结论不可信",
        "en": "{label}: the check itself failed ({error}); this section cannot be trusted",
    },
    "section.failed.what": {"zh": "检查出错（{error}）", "en": "the check itself failed ({error})"},
    "section.failed.advice": {"zh": "看运行日志里的堆栈，修好后重新体检",
                              "en": "Look at the stack trace in the run log, fix it and run the checkup again"},
    # ---- 抬头
    "headline.ok": {"zh": "六类均正常", "en": "All six areas are healthy"},
    "headline.unknown_only": {"zh": "没有需关注项，{n} 类未知",
                              "en": "Nothing needs attention, {n} {area_plural} unknown"},
    # 英文的动词也要跟数量走（1 item needs / 2 items need），所以动词也当参数传
    "headline.attention": {"zh": "需关注 {n} 项", "en": "{n} {item_plural} {item_verb} attention"},
    "headline.attention_unknown": {"zh": "需关注 {n} 项，{u} 类未知",
                                   "en": "{n} {item_plural} {item_verb} attention, {u} {area_plural} unknown"},
    # ---- 凭据
    "credential.none": {
        "zh": "在册账号 0 个（无样本）：先导入一个账号，才有凭据现状可看",
        "en": "No account on file yet (no sample): import one account first to see credential status",
    },
    "credential.summary": {
        "zh": "在册账号 {total} 个：正常 {alive}、已吊销 {revoked}、疑似吊销 {stale}、临时失败 {transient}{unknown}；"
              "需处理 {needs} 个",
        "en": "{total} {account_plural} on file: {alive} healthy, {revoked} revoked, {stale} probably revoked, "
              "{transient} temporary failure{unknown}; {needs} need attention",
    },
    "credential.summary.unknown": {"zh": "、活性未知 {n}", "en": ", liveness unknown for {n}"},
    # 条目里的「什么事」：中文用 account_health 给的原文，英文按状态给一句人话（不逐字机翻）
    "credential.item.revoked": {"zh": "{reason}", "en": "the credential was revoked by the service (terminal)"},
    "credential.item.stale": {"zh": "{reason}", "en": "probably revoked: no successful auth for a while"},
    "credential.item.transient": {"zh": "{reason}", "en": "temporary authentication failures"},
    "credential.item.unknown": {"zh": "{reason}", "en": "the credential state needs attention"},
    "credential.item.generic": {"zh": "需要处理", "en": "Needs attention"},
    "credential.advice.revoked": {
        "zh": "到「账号详情」重新登录或重新导入凭据（终态，不会自动重试）",
        "en": "Re-login or re-import the credential on the account detail page (terminal — it will not be retried "
              "automatically)",
    },
    "credential.advice.stale": {
        "zh": "先在官方客户端确认已登录，再回面板点「测试连接」同步",
        "en": "Confirm in the official client that you are signed in, then come back and click “Test connection” "
              "to sync",
    },
    "credential.advice.transient": {
        "zh": "等自动重试；连续失败再查渠道与网络",
        "en": "Wait for the automatic retry; if it keeps failing, check the channel and the network",
    },
    "credential.advice.default": {"zh": "到「账号」页点「测试连接」看明细",
                                  "en": "Click “Test connection” on the Accounts page to see the details"},
    # ---- 签到（今天这一行与首页统计卡同源）
    "checkin.today.none": {"zh": "今天没有在册且启用的账号（无样本）",
                           "en": "No enabled account on file today (no sample)"},
    "checkin.today": {
        "zh": "今天：在册且启用 {accounts} 个，已签 {signed}、没签成 {concluded}{parts}{not_run}{deleted}",
        "en": "Today: {accounts} enabled {account_plural} on file, {signed} checked in, {concluded} not checked in"
              "{parts}{not_run}{deleted}",
    },
    "checkin.today.parts": {"zh": "（{items}）", "en": " ({items})"},
    "checkin.today.not_run": {"zh": "，未开始 {n}", "en": ", {n} not started"},
    "checkin.today.deleted": {"zh": "；回收站 {n} 个账号今天有记录不计入",
                              "en": "; {n} {account_plural} in the recycle bin have records today and are not counted"},
    "checkin.nodata": {
        "zh": "{today}；近 {days} 天没有可判定的签到记录：成功率未知（{no_activity} 条无活动记录不进分母）",
        "en": "{today}; no decidable check-in record in the last {days} days: success rate unknown "
              "({no_activity} no-activity records stay out of the denominator)",
    },
    "checkin.window": {
        "zh": "{today}；近 {days} 天（在册，含停用 / 失效）成功率 {rate}（{signed}/{attempts} 条），失败 {failed} 条{delta}",
        "en": "{today}; success rate over the last {days} days (accounts on file, including disabled / failed "
              "ones): {rate} ({signed}/{attempts} records), {failed} failed{delta}",
    },
    "checkin.delta.none": {"zh": "；上期无样本", "en": "; no sample in the previous period"},
    "checkin.delta": {"zh": "；比上期{sign}{pct}pp", "en": "; {sign}{pct} pp vs the previous period"},
    "checkin.item.what": {"zh": "失败 {count} 条，成功率 {rate}{kinds}",
                          "en": "{count} failed, success rate {rate}{kinds}"},
    "checkin.item.kinds": {"zh": "（{items}）", "en": " ({items})"},
    "checkin.advice": {
        "zh": "到「签到」页看失败明细；同一账号反复失败按凭据提示重新登录",
        "en": "Check the failure details on the Daily check-in page; if one account keeps failing, follow the "
              "credential hint and sign in again",
    },
    # ---- 账目
    "ledger.none": {
        "zh": "近 {days} 天没有可自检的账目（无样本）：先跑一轮签到与余额读数",
        "en": "No auditable ledger entry over the last {days} days (no sample): run one round of check-ins and "
              "balance reads first",
    },
    "ledger.ok": {"zh": "近 {days} 天自检 {checked} 个账号日，账目都对得上",
                  "en": "Audited {checked} {day_plural} over the last {days} days: the ledger all balances out"},
    "ledger.issues": {"zh": "近 {days} 天自检 {checked} 个账号日，异常 {count} 条（{detail}）",
                      "en": "Audited {checked} {day_plural} over the last {days} days: "
                            "{count} {issue_plural} ({detail})"},
    "ledger.item.what": {"zh": "{title}（{date}）{diff}", "en": "{title} ({date}){diff}"},
    "ledger.item.diff": {"zh": "：差额 {diff}", "en": ": difference {diff}"},
    "ledger.item.title.other": {"zh": "账目异常", "en": "Ledger anomaly"},
    # 认不出的账目问题分类：中文用后端给的标题原文（不丢信息），英文给通用标题
    "ledger.item.title.passthrough": {"zh": "{title}", "en": "Ledger anomaly"},
    "ledger.item.advice.default": {"zh": "到「账目」页对这一条点重算",
                                   "en": "Click recalculate on the Ledger page for this row"},
    # 认不出的账目问题分类：中文照原样显示（不丢信息），英文给一句通用动作，绝不把中文抄过去
    "ledger.item.advice.other": {"zh": "{advice}", "en": "Open the Ledger page and check this row"},
    # ---- 到期
    "expiry.none.unknown": {
        "zh": "未来 {days} 天没有已知到期；{n} 个账号没有到期数据（未知）",
        "en": "Nothing known expires in the next {days} days; {n} {account_plural} have no expiry data "
              "(unknown)",
    },
    "expiry.none": {"zh": "未来 {days} 天没有已知到期（无样本）",
                    "en": "Nothing known expires in the next {days} days (no sample)"},
    "expiry.unknown_amount": {"zh": "未来 {days} 天 {count} 笔到期，金额全部未知",
                              "en": "{count} {entry_plural} expiring in the next {days} days, all with an "
                                    "unknown amount"},
    "expiry.known": {"zh": "未来 {days} 天 {count} 笔到期共 {points} 积分{extra}",
                     "en": "{count} {entry_plural} expiring in the next {days} days, {points} points in "
                           "total{extra}"},
    "expiry.extra": {"zh": "（另有 {n} 笔金额未知）", "en": " (another {n} with an unknown amount)"},
    "expiry.amount.points": {"zh": "{n} 积分", "en": "{n} points"},
    "expiry.amount.unknown": {"zh": "金额未知", "en": "amount unknown"},
    "expiry.item.what": {"zh": "{amount}，{expire_at} 到期（{left} 天后）",
                         "en": "{amount}, expiring {expire_at} (in {left} {day_plural})"},
    "expiry.advice.use": {"zh": "到期前用掉或转成长期额度",
                          "en": "Use it up before it expires, or convert it into a long-term quota"},
    "expiry.advice.unknown": {
        "zh": "金额未知：先到平台页面确认具体数额，再决定怎么用",
        "en": "Amount unknown: check the exact amount on the platform page first, then decide how to use it",
    },
    # ---- 作业
    "jobs.none": {
        "zh": "调度器里没有作业（无样本）：服务可能没在跑，或这一进程没有排期",
        "en": "No job in the scheduler (no sample): the service may not be running, or this process has "
              "nothing scheduled",
    },
    "jobs.summary": {"zh": "{total} 个作业：需关注 {needs}，上次失败 {failures}，部分成功 {partial}{never}",
                     "en": "{total} {job_plural}: {needs} need attention, {failures} failed last time, "
                           "{partial} partially done{never}"},
    "jobs.never": {"zh": "；{n} 个还没跑过（上次结果未知）",
                   "en": "; {n} never ran (last result unknown)"},
    "jobs.item.attention": {"zh": "{reason}", "en": "{n} consecutive failures — needs attention"},
    "jobs.item.failures": {"zh": "连续失败 {n} 次", "en": "{n} consecutive failures"},
    "jobs.advice": {"zh": "到「作业」页看运行日志，先修最近一次的错误",
                    "en": "Check the run log on the Scheduled jobs page and fix the latest error first"},
    # ---- 通知
    "notify.no_channel": {
        "zh": "没有配置任何通知渠道：告警发不出去，送达情况未知",
        "en": "No notification channel is configured: alerts cannot go out and delivery status is unknown",
    },
    "notify.undelivered": {"zh": "近 {days} 天 {n} 条通知没送达（共 {total} 条）",
                           "en": "{n} {notice_plural} could not be delivered in the last {days} days "
                                 "({total} in total)"},
    "notify.delivered": {"zh": "近 {days} 天 {total} 条通知全部送达",
                         "en": "All {total} {notice_plural} {note_verb} delivered in the last {days} days"},
    "notify.none_sent": {"zh": "近 {days} 天没有发过通知（送达情况无样本）",
                         "en": "No notification was sent in the last {days} days (no delivery sample)"},
    "notify.item.who": {"zh": "{channel} 渠道", "en": "{channel} channel"},
    "notify.item.who_event": {"zh": "{channel} 渠道「{event}」", "en": "{channel} channel “{event}”"},
    # 平台的错误原文是数据：中文照原文给；英文只在原文本身就是英文时带上，否则只说状态码（不把中文丢给英文界面）
    "notify.item.what": {"zh": "{n} 条：{reason}",
                         "en": "{n} {notice_plural} could not be delivered ({reason_en})"},
    "notify.item.status": {"zh": "状态 {status}", "en": "status {status}"},
    "notify.item.advice": {
        "zh": "检查渠道配置与网络；到「通知」页对失败的记录点重发",
        "en": "Check the channel configuration and the network; resend the failed records from the "
              "Notifications page",
    },
    "notify.item.no_channel_who": {"zh": "通知渠道", "en": "Notification channel"},
    "notify.item.no_channel": {"zh": "一个渠道都没配，告警无法发出",
                               "en": "No channel is configured, so alerts cannot be sent"},
    "notify.advice.configure": {
        "zh": "到「通知」页配置一个渠道（Webhook / 邮件 / 飞书任选）",
        "en": "Configure a channel on the Notifications page (Webhook / email / Feishu — any one)",
    },
    # ---- 建议动作
    "advice.item": {"zh": "{label}：{text}", "en": "{label}: {text}"},
    "advice.hint": {"zh": "{label}：{hint}", "en": "{label}: {hint}"},
    "advice.none": {"zh": "六类均正常，暂时不用处理；过几天再看一次。",
                    "en": "All six areas are healthy — nothing to do for now; check again in a few days."},
    # ---- Markdown 排版
    "md.title": {"zh": "# aiControl 体检报告 · {stamp}{rev}", "en": "# aiControl health report · {stamp}{rev}"},
    "md.rev": {"zh": "（{rev}）", "en": " ({rev})"},
    "md.window": {"zh": "近 {days} 天窗口 · {headline}", "en": "Last {days} days · {headline}"},
    "md.section": {"zh": "## {index}. {label}", "en": "## {index}. {label}"},
    "md.conclusion": {"zh": "结论：{text}", "en": "Conclusion: {text}"},
    "md.bullet_who": {"zh": "- {who}：{what}{advice}", "en": "- {who}: {what}{advice}"},
    "md.bullet": {"zh": "- {what}{advice}", "en": "- {what}{advice}"},
    "md.advice_part": {"zh": "｜建议：{advice}", "en": " | Advice: {advice}"},
    "md.advice_title": {"zh": "## 建议动作", "en": "## Suggested actions"},
    "md.advice_item": {"zh": "{index}. {text}", "en": "{index}. {text}"},
    "md.truncated": {"zh": "（已压缩：条目按重要度截断，六节结论没删）",
                     "en": "(compacted: items were cut by importance, section conclusions were kept)"},
    # ---- 某一类没样本时怎么补样本（建议动作里用）
    "hint.credential": {
        "zh": "先在「账号」页导入或重新登录一个账号，才有凭据现状可看",
        "en": "Import or re-login one account on the Accounts page to see the credential state",
    },
    "hint.checkin": {"zh": "先跑一轮签到，成功率才有样本",
                     "en": "Run one round of check-ins to get a success-rate sample"},
    "hint.ledger": {"zh": "签到与余额读数各跑一天，账目才有可自检的样本",
                    "en": "Run check-ins and balance reads for one day each to get ledger data worth auditing"},
    "hint.expiry": {"zh": "到期数据要平台上报或规则估算一次才有",
                    "en": "Expiry data appears only after the platform reports it or the rules estimate it once"},
    "hint.jobs": {"zh": "确认服务在跑、作业已排期，作业总览才有上次结果",
                  "en": "Make sure the service is running and the jobs are scheduled to get last-run results"},
    "hint.notify": {"zh": "到「通知」页配置一个渠道并发一条测试，送达情况才有样本",
                    "en": "Configure a channel on the Notifications page and send one test to get delivery data"},
    # ---- 首页待办（总览页「待办」卡，口径来自 services/credit_service.todos）------------------
    # 为什么也放进这张表（2026-12-29 en-residue-2）：待办是后端拼的中文整句，英文界面靠 js/i18n-en.js
    # 的正则二次加工，结果出现「Total 14264 分，最早 …」「未成功 5（等补跑 1…）；已停自动补跑的会另外告警」
    # 「next 2026-…; 午间补跑 + expires检查」三种半翻。这里按同一套 code + 参数给中英各一份整句，
    # 后端同时下发 title / title_en 与 detail / detail_en，页面只挑语言、不再让正则改成品正文。
    # 中文模板逐字等于改动前的 f-string（tests/test_en_residue_two.py 有基线守卫）。
    "todo.no_session.title": {"zh": "{n} 个账号登录失效",
                              "en": "{n} {account_plural} can no longer sign in"},
    "todo.no_session.detail": {"zh": "{names}：重新登录后才会继续签到",
                               "en": "{names}: check-ins resume after signing in again"},
    "todo.restricted.title": {"zh": "{n} 个账号被平台限制",
                              "en": "{n} {account_plural} restricted by the platform"},
    "todo.restricted.detail": {"zh": "{names}：任务已跳过它们，请先到平台上确认",
                               "en": "{names}: tasks skip them — confirm on the platform first"},
    "todo.no_checkin_task.title": {"zh": "没有启用的签到任务", "en": "No check-in task is enabled"},
    "todo.no_checkin_task.detail": {
        "zh": "{n} 个启用账号不会被自动签到；到「任务」页新建或启用一个签到任务",
        "en": "{n} enabled {account_plural} will not be checked in automatically; create or enable a "
              "check-in task on the Tasks page",
    },
    "todo.not_run.title": {"zh": "{n} 个账号今天还没有签到结论",
                           "en": "{n} {account_plural} without a check-in result today"},
    "todo.not_run.detail": {"zh": "{names}：可以手动跑一次签到",
                            "en": "{names}: you can run a check-in manually"},
    "todo.checkin_failed.title": {"zh": "{n} 个账号今天没签成",
                                  "en": "{n} {account_plural} did not check in today"},
    "todo.checkin_failed.detail": {"zh": "未成功 {n}（{parts}）", "en": "{n} not successful ({parts})"},
    "todo.checkin_failed.detail_plain": {"zh": "未成功 {n}", "en": "{n} not successful"},
    "todo.checkin_failed.deleted": {
        "zh": "；另有回收站 {n} 个账号今天有记录，单独计数、不计入",
        "en": "; plus {n} {account_plural} in the recycle bin with records today, counted separately "
              "and not included",
    },
    "todo.checkin_failed.tail": {"zh": "；已停自动补跑的会另外告警",
                                 "en": "; ones that have stopped auto catch-up get a separate alert"},
    "todo.retry_pending.title": {"zh": "{n} 个任务在等补跑",
                                 "en": "{n} {task_plural} waiting to retry"},
    "todo.retry_pending.detail": {"zh": "最近一次 {at}；{name}",
                                  "en": "Most recent {at}; {name}"},
    "todo.expire.title": {"zh": "{n} 笔积分 {days} 天内过期",
                          "en": "{n} {entry_plural} expiring within {days} days"},
    "todo.expire.detail": {"zh": "合计 {points} 分，最早 {date}",
                           "en": "{points} points in total, earliest {date}"},
    "todo.cred_expiring.title": {"zh": "{n} 个账号的登录凭证快过期",
                                 "en": "{n} {account_plural} with a credential expiring soon"},
    "todo.cred_expiring.item": {"zh": "{alias}（{days} 天）", "en": "{alias} ({days} d)"},
    "todo.cred_expiring.why.all_refresh": {
        "zh": "续期令牌也要到期，之后自动续期会失败",
        "en": "the renewal token expires too, so automatic renewal will fail afterwards",
    },
    "todo.cred_expiring.why.no_refresh": {
        "zh": "这类凭据不能自动续期，过期后要重新登录",
        "en": "this kind of credential cannot be renewed automatically; sign in again once it expires",
    },
    "todo.cred_expiring.why.mixed": {
        "zh": "有的不能自动续期，有的续期令牌也要到期",
        "en": "some cannot be renewed automatically and some renewal tokens expire too",
    },
    "todo.cred_expiring.detail": {"zh": "{names}：{why}", "en": "{names}: {why}"},
    "todo.proxy_expiring.title": {"zh": "{n} 个出站代理 7 天内到期或已过期",
                                  "en": "{n} outbound {proxy_plural} expire within 7 days or are already expired"},
    "todo.proxy_expiring.item": {"zh": "{label}（{days} 天）", "en": "{label} ({days} d)"},
    "todo.proxy_expiring.item_expired": {"zh": "{label}（已过期）", "en": "{label} (expired)"},
    "todo.proxy_expiring.detail": {
        "zh": "{names}：到期后绑定账号会自动回退直连",
        "en": "{names}: the accounts bound to them fall back to direct connections on expiry",
    },
    "todo.no_channel.title": {"zh": "还没配置通知渠道", "en": "No notification channel configured yet"},
    "todo.no_channel.detail": {"zh": "告警和日报现在只留在面板里，发不出去",
                               "en": "Alerts and the daily report stay in the panel for now and cannot be sent"},
    #: 名单尾巴：超过 3 个时中文写「等」、英文写 " and more"（拼在名字串后面，不是另一句）
    "todo.names.more": {"zh": "等", "en": " and more"},
}


#: 外部会话（客户端 auth.json 的只读快照）的迁移建议（2026-12-30）。
#: 与临期 / 失效 / 续期失败是两件事：那三类说「已经坏了或快坏了」，这一类说「随时会被客户端切号带走」——
#: 所以 code 单列（credential_watch.EXTERNAL_REASON_CODE），文案只在这里写一份（中英各一条）。
MESSAGES.update({
    "cred.external.reason": {
        "zh": "这是从客户端 auth.json 导入的只读会话（{platform}）：客户端一切号这份快照就作废，aiControl 不能替它续期",
        "en": "read-only session imported from the {platform_en} client auth.json: it stops working as soon as "
              "that client switches accounts, and aiControl cannot renew it",
    },
    "cred.external.next": {
        "zh": "下一步：到「账号」里打开这个账号的详情，点「迁移到本项目登录」；迁移成功后它就不再依赖客户端切号",
        "en": "next: open this account's details under Accounts and click \"Migrate to a sign-in of this project\"; "
              "after that it no longer depends on the client switching accounts",
    },
    "cred.external.next.no_login": {
        "zh": "下一步：这个平台还没有本项目自己的登录方式，只能继续保留这份只读快照——客户端切号后需要重新导入",
        "en": "next: this platform has no sign-in of its own in this project yet, so it stays a read-only "
              "snapshot; re-import it after the client switches accounts",
    },
    "cred.external.title": {
        "zh": "外部会话凭据：{alias} 会被客户端切号带走，建议迁移到本项目登录",
        "en": "External session credential: {alias} breaks when the client switches accounts - migrate it to "
              "a sign-in of this project",
    },
})


def _fill_codes() -> None:
    """把节名、签到分项、账目问题分类这些「口径在别处」的文案挂进来，避免同一个词两处各写一份。

    · 节名与 checkin_tally.BREAKDOWN_PARTS 的中文名、audit_items.KINDS 的标题 / 建议都必须与既有
      接口、页面显示逐字一致，所以中文这一侧直接取自那两处常量；
    · 英文这一侧是本模块的译者口径（现有英文词条里已有的译法照抄）。
    """
    from . import audit_items, checkin_tally

    for key, (zh, en) in SECTION_LABELS.items():
        MESSAGES.setdefault(f"section.{key}", {"zh": zh, "en": en})
    for state, label in checkin_tally.BREAKDOWN_PARTS:
        MESSAGES.setdefault(f"checkin.part.{state}", {"zh": "{n}", "en": "{n}"})
        MESSAGES[f"checkin.part.{state}"]["zh"] = label + " {n}"
    MESSAGES["checkin.part.failed"]["en"] = "{n} failed"
    MESSAGES["checkin.part.retrying"]["en"] = "{n} waiting to retry"
    MESSAGES["checkin.part.not_run"]["en"] = "{n} not started"
    MESSAGES["checkin.part.no_activity"]["en"] = "{n} with no check-in activity"

    kinds_en = {
        "missing_ledger": "Missing ledger",
        "diff_over_threshold": "Difference over threshold",
        "duplicate_ledger": "Duplicate entries",
        "unknown_balance": "Unknown balance",
        "late_reward_pending": "Late reward not backfilled",
    }
    kinds_en_advice = {
        "missing_ledger": "Click recalculate first: it backfills from that day's check-in records / balance "
                          "samples, and anything still missing has to be checked against the platform bill by hand",
        "diff_over_threshold": "Click recalculate to re-check the difference; if a failed task never wrote its "
                               "ledger entry, backfill it — only change the threshold when the difference is real",
        "duplicate_ledger": "Check these ledger ids: duplicate rows are never deleted automatically, a human "
                            "decides how to roll them back",
        "unknown_balance": "Click recalculate to fill one day's snapshot from the balance already known in the "
                           "check-in record; if it still cannot be read, keep it unknown — never 0",
        "late_reward_pending": "Click recalculate to backfill from that day's balance samples (idempotent); with "
                               "too little evidence it refuses and says which piece is missing",
    }
    for kind, meta in audit_items.KINDS.items():
        MESSAGES[f"ledger.item.title.{kind}"] = {"zh": meta["title"],
                                                 "en": kinds_en.get(kind, "Ledger anomaly")}
        MESSAGES[f"ledger.count.{kind}"] = {"zh": meta["title"] + " {n}",
                                            "en": kinds_en.get(kind, "Ledger anomaly") + " {n}"}
        MESSAGES[f"ledger.advice.{kind}"] = {"zh": meta["advice"],
                                             "en": kinds_en_advice.get(kind, "Open the Ledger page and check this row")}


_fill_codes()

#: 签到失败分类（口径来自 checkin_history.failure_kind）：中文名与 health_report 原来那句逐字一致
CHECKIN_KIND = {
    "temporary": ("临时故障", "{n} temporary"),
    "terminal": ("终态失败", "{n} terminal"),
    "relogin": ("需重新登录", "{n} need re-login"),
    "unknown": ("说不清", "{n} unclear"),
}
for _kind, (_zh_label, _en) in CHECKIN_KIND.items():
    MESSAGES[f"checkin.kind.{_kind}"] = {"zh": _zh_label + " {n}", "en": _en}
MESSAGES["checkin.kind.other"] = {"zh": "{label} {n}", "en": "{n} other"}
