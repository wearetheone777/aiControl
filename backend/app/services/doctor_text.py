"""一键诊断的文案表：一条消息 = code + 参数，中文与英文各一套模板。

为什么（2026-12-29）：英文界面下「一键诊断」的卡片标题 / 徽标 / Next step 是英文，但正文结论全是
services/doctor_report 里 f-string 拼出来的中文长句（线上见过「Job Normal 11 个作业：从未运行 2 个、
需关注 0 … Next step: Nothing to do」）。根因不是翻译没做，而是这些话压根没有词条层，DOM 层的正则
翻译只能翻掉半句。本模块把面向用户的话收敛成一张表，口径与 services/report_text、
services/daily_report_text 完全同构：

  · 每种语言的整句只写在这里一次，业务代码只说 code 与参数（msg("doctor.jobs.summary", total=11, ...)）；
  · 渲染与兜底直接复用 report_text.render：本表在导入时用 setdefault 并进 report_text.MESSAGES，
    「缺英文 → ASCII 兜底 / 缺中文 → 文案缺失」这两条兜底只实现一次，不另写第二个渲染器；
  · 中文模板逐字等于改动前的原文（tests/test_doctor_i18n.py 有基线快照守着，改一个字就红）；
  · 英文模板里数字与单位之间一律带空格（"11 jobs"、"0 items"、"7 days"），与中文的「11 个作业」一致；
  · 平台显示名走 report_text.platform_en（与体检报告、i18n-en.js 同一份译名）。

口径：参数只放数字、时长、枚举码、账号别名这类数据；句子结构（顿号、括号、「下一步：」）留在模板里，
两种语言的标点与语序各按自己的习惯。英文侧不引用后端给的中文原句（原因、action_label）——
那些字段只有中文，写进英文模板就是漏中文。
"""
from __future__ import annotations

from . import report_text
from .report_text import has_cjk, mlist, msg, plural, render  # noqa: F401  同一套构造 / 渲染 / 兜底

#: 三态的中英文说法（doctor_report.STATUS_TEXT 从这里取中文，英文取第二份）
STATUS_TEXT = {"ok": ("正常", "Healthy"),
               "attention": ("需关注", "Needs attention"),
               "unknown": ("未知", "Unknown")}

#: 五块的名字
BLOCK_LABELS = {"credential": ("凭据", "Credentials"),
                "checkin": ("签到", "Check-ins"),
                "drill": ("备份演练", "Backup drill"),
                "jobs": ("作业调度", "Job scheduling"),
                "perf": ("性能", "Performance")}

#: 告警类型的英文名：**只认 cred_alert_center.KIND_LABELS_EN 那一份**（同一张映射的中英两半，
#: 前端 js/i18n.js 的 ALERT_TEXT 与它同源同义），认不出的 kind 用它给的兜底句
#: （英文侧绝不把中文标签或 kind 码丢给用户）。

#: 失败根因的英文名（checkin_failure_reason.REASON_LABELS 的英译；认不出给码本身）
REASON_EN = {
    "credential_expired": "credential expired",
    "captcha_required": "needs a human verification",
    "rate_limited": "rate limited / risk control",
    "timeout": "timeout",
    "gateway_5xx": "gateway 5xx",
    "upstream_error": "platform error",
    "unsupported": "no check-in endpoint",
    "unknown": "unrecognised cause",
}

#: 演练四态的英文名（backup_drill_job.STATE_LABELS 的英译）
DRILL_STATE_EN = {"ok": "consistent", "degraded": "passed degraded",
                  "inconsistent": "differences found", "failed": "drill failed"}

#: 常驻作业的英文名（job_overview.SYSTEM_LABELS 的英译；认不出就显示作业 id）
JOB_EN = {
    "report": "Daily report",
    "cred_patrol": "Credential patrol",
    "credential_watch": "Credential expiry watch",
    "auto_backup": "Scheduled backup",
    "backup_drill": "Backup restore drill",
    "daily_digest": "Daily anomaly digest",
    "cred_weekly": "Credential health weekly archive",
    "gw_probe": "Gateway cooldown probe",
    "notify_retry": "Notification retry",
}


def block_label(key: str, lang: str = "zh") -> str:
    """块名：中文 / 英文；没登记的 key 原样给（不猜）。"""
    pair = BLOCK_LABELS.get(str(key))
    if pair is None:
        return str(key)
    return pair[1] if str(lang).lower() == "en" else pair[0]


def status_text(status: str, lang: str = "zh") -> str:
    """三态说法；认不出的状态码给「未知 / Unknown」（不冒充正常）。"""
    pair = STATUS_TEXT.get(str(status)) or STATUS_TEXT["unknown"]
    return pair[1] if str(lang).lower() == "en" else pair[0]


def alert_kind(kind: str, lang: str = "zh") -> str:
    """告警类型标签：中文取 cred_alert_center.KIND_LABELS，英文取本表 ALERT_KIND_EN。"""
    from . import cred_alert_center

    code = str(kind or "")
    if str(lang).lower() == "en":
        return cred_alert_center.KIND_LABELS_EN.get(code, cred_alert_center.KIND_LABEL_UNKNOWN_EN)
    return cred_alert_center.KIND_LABELS.get(code, code or "未知问题")


def reason_label(reason: str, lang: str = "zh") -> str:
    """失败根因标签：中文取 checkin_failure_reason.REASON_LABELS，英文取 REASON_EN。"""
    code = str(reason or "")
    if str(lang).lower() == "en":
        return REASON_EN.get(code, code or "unknown")
    from . import checkin_failure_reason

    return checkin_failure_reason.REASON_LABELS.get(code, code)


def drill_state(state: str, lang: str = "zh") -> str:
    """演练四态：中文取 backup_drill_job.STATE_LABELS；认不出给空串（调用方判未知，不猜成「一致」）。"""
    code = str(state or "")
    if str(lang).lower() == "en":
        return DRILL_STATE_EN.get(code, "")
    from . import backup_drill_job

    return backup_drill_job.STATE_LABELS.get(code, "")


def job_label(job: dict, lang: str = "zh") -> str:
    """作业名：常驻作业查 JOB_EN / SYSTEM_LABELS，用户任务一律「任务：名字 / Task: name」。"""
    from . import job_overview

    job = job or {}
    if job.get("task_id") is not None:
        name = str(job.get("name") or "").strip()
        task_id = int(job["task_id"])
        if str(lang).lower() == "en":
            return f"Task: {name}" if name else f"Task #{task_id}"
        return f"任务：{name}" if name else f"任务 #{task_id}"
    job_id = str(job.get("id") or "")
    if str(lang).lower() == "en":
        return JOB_EN.get(job_id, job_id)
    return job_overview.SYSTEM_LABELS.get(job_id, job_id)


#: 中英文模板表。{name} 是参数占位；同一条消息在两种语言里可以引用不同的参数
#: （中文带后端给的原句，英文只引用纯数据）。
MESSAGES: dict[str, dict] = {
    # ---- 通用
    "doctor.nothing": {"zh": "无需处理", "en": "Nothing to do"},
    "doctor.failed.summary": {
        "zh": "{label}这块没取到：取数时出错（{error}），所以既不能判正常也不能判失败",
        "en": "{label_en}: this block could not be read (the collector raised {error}), so it is "
              "neither healthy nor failed",
    },
    "doctor.failed.next": {
        "zh": "先修这块的取数（运行日志里有堆栈），改完再跑一次 doctor",
        "en": "Fix this block's data collection first (the stack trace is in the run log), then run doctor again",
    },
    # ---- ① 凭据
    "doctor.cred.none": {
        "zh": "未读告警 {unread} 条，当前没有要处理的凭据问题",
        "en": "{unread} unread {alerts}, and no credential problem to handle right now",
    },
    "doctor.cred.summary": {
        "zh": "未读告警 {unread} 条；当前需处理 {n} 项（登录失效 {no_session}、凭据已失效 {expired}、"
              "续期失败 {renew}、即将到期 {expiring}）",
        "en": "{unread} unread {alerts}; {n} {items} to handle (signed out {no_session}, credential "
              "expired {expired}, renewal failed {renew}, expiring soon {expiring})",
    },
    # 按多少小时判「即将到期」（含被平台覆盖的那几项）：口径唯一落点是 services/cred_lead_hours.py
    "doctor.cred.threshold": {
        "zh": "按 {hours} 小时阈值判定「即将到期」{overrides}",
        "en": "Expiring-soon is judged at a {hours}-hour lead{overrides_en}",
    },
    "doctor.cred.head": {"zh": "{who}（{platform}）：{kind}",
                         "en": "{who} ({platform_en}): {kind_en}"},
    "doctor.cred.head.noplat": {"zh": "{who}：{kind}", "en": "{who}: {kind_en}"},
    # 原因只有中文原文（cred_alert_center 的 reason_text）：英文侧不引用，只留动作
    "doctor.cred.reason": {"zh": "，{reason}", "en": ""},
    "doctor.cred.step": {"zh": " → 下一步：{step}", "en": " → Next step: {step}"},
    # 动作句：中文用后端给的 action_label（逐字不变），英文按 kind 码出英文
    "doctor.cred.step.text": {"zh": "{action}", "en": "{action_en}"},
    "doctor.cred.line": {"zh": "{head}{reason}{step}", "en": "{head}{step}"},
    "doctor.cred.more": {"zh": "另有 {n} 项未列出，详见面板首页告警条",
                         "en": "{n} more {items} are not listed here — see the alert strip on the "
                               "dashboard home page"},
    "doctor.cred.next.strip": {"zh": "到面板首页告警条逐条处理",
                               "en": "Open the alert strip on the dashboard home page and work through them"},
    "doctor.cred.next.no_session": {"zh": "打开官方客户端重新登录这个账号",
                                    "en": "Open the official client and sign this account in again"},
    "doctor.cred.next.expired": {"zh": "重新登录或换一份能用的 refreshToken",
                                 "en": "Sign in again, or supply a refresh token that still works"},
    "doctor.cred.next.renew_failed": {"zh": "先看网络 / 代理，再手动续期一次",
                                      "en": "Check the network / proxy first, then renew once by hand"},
    "doctor.cred.next.expiring_soon": {"zh": "到期前续期一次（或打开自动续期）",
                                       "en": "Renew once before it expires (or turn automatic renewal on)"},
    # ---- ② 签到
    "doctor.checkin.nodata": {
        "zh": "近 {days} 天没有能判定结论的签到记录（未知：既不是成功也不是失败）",
        "en": "No decidable check-in record in the last {days} days (unknown: neither success nor failure)",
    },
    "doctor.checkin.nodata.line": {"zh": "窗口 {from} ~ {to} 内没有可判定的记录",
                                   "en": "Nothing decidable inside the window {from} ~ {to}"},
    "doctor.checkin.next.run": {
        "zh": "先跑一次签到（面板「立即签到」或 python -m app.cli checkin）",
        "en": "Run one check-in first (the “Check in now” button, or python -m app.cli checkin)",
    },
    "doctor.checkin.head": {
        "zh": "{prefix}：成功 {signed}、失败 {failed}（其中需人工 {manual}、未识别 {unknown}）{retrying}；"
              "成功率 {rate}",
        "en": "{prefix}: {signed} checked in, {failed} failed ({manual} need a human, {unknown} "
              "unrecognised){retrying}; success rate {rate_en}",
    },
    "doctor.checkin.head.prefix": {"zh": "近 {days} 天 {records} 条记录",
                                   "en": "{records} records in the last {days} days"},
    "doctor.checkin.head.retrying": {"zh": "、等补跑 {n}", "en": ", {n} awaiting retry"},
    "doctor.checkin.top": {"zh": "失败根因 Top{n}：{items}", "en": "Top {n} failure causes: {items}"},
    "doctor.checkin.reason": {"zh": "{label} {count} 条（{share}%）",
                              "en": "{label_en} {count} ({share}%)"},
    "doctor.checkin.noreason": {"zh": "失败根因：窗口内没有失败记录",
                                "en": "Failure causes: no failed record in the window"},
    "doctor.checkin.noactivity": {
        "zh": "另有 {n} 条无活动记录（平台本期没有签到活动，不进成功率分母）",
        "en": "{n} more no-activity records (the platform has no check-in activity this period, so they "
              "stay out of the success-rate denominator)",
    },
    "doctor.checkin.next.logs": {"zh": "看运行日志里这些账号的平台原文",
                                 "en": "Read the platform's own message for these accounts in the run log"},
    "doctor.reason.next.credential_expired": {
        "zh": "打开官方客户端重登该平台账号",
        "en": "Open the official client and sign this platform account in again",
    },
    "doctor.reason.next.captcha_required": {
        "zh": "由本人到官方客户端完成一次人工验证后再签",
        "en": "Complete the verification yourself in the official client, then check in",
    },
    "doctor.reason.next.rate_limited": {
        "zh": "错开时间再跑，别连续触发（等冷却或换时段）",
        "en": "Run it later instead of back to back (wait out the cooldown or pick another time slot)",
    },
    "doctor.reason.next.timeout": {"zh": "稍后重跑；连续超时看网络与代理",
                                   "en": "Run it again later; if it keeps timing out, check the network and proxy"},
    "doctor.reason.next.gateway_5xx": {"zh": "平台侧故障，等一段时间再重跑",
                                       "en": "The platform side is failing — run it again later"},
    "doctor.reason.next.upstream_error": {
        "zh": "稍后重跑；持续失败看运行日志里该账号的原文",
        "en": "Run it again later; if it keeps failing, read that account's platform message in the run log",
    },
    "doctor.reason.next.unsupported": {"zh": "该平台没有签到接口，属正常，不用处理",
                                       "en": "This platform has no check-in endpoint, which is normal — "
                                             "nothing to do"},
    "doctor.reason.next.unknown": {
        "zh": "看运行日志里该账号的平台原文，再补一条判据",
        "en": "Read that account's platform message in the run log, then add a rule for it",
    },
    # ---- ③ 备份演练
    "doctor.drill.none": {"zh": "演练状态未知：台账里还没有任何结论（没演练过 ≠ 备份可用）",
                          "en": "Drill state unknown: the ledger has no conclusion yet (never drilled is "
                                "not the same as a usable backup)"},
    "doctor.drill.none.line": {"zh": "backup_drill_runs 里没有记录：手动演练与每日演练都没跑过",
                               "en": "No row in backup_drill_runs: neither a manual nor a scheduled drill "
                                     "has run"},
    "doctor.drill.none.next": {"zh": "先跑一次演练：python -m app.tools.backup_drill <备份文件>",
                               "en": "Run one drill first: python -m app.tools.backup_drill <backup file>"},
    "doctor.drill.badstate": {
        "zh": "最近一次演练的状态码 {state} 认不出来，无法判断结论",
        "en": "The state code {state_en} of the latest drill is not recognised, so the conclusion is "
              "unknown",
    },
    "doctor.drill.badstate.line": {"zh": "文件 {file}，开始于 {started}",
                                   "en": "File {file}, started at {started}"},
    "doctor.drill.badstate.next": {"zh": "再跑一次演练刷新台账", "en": "Run one more drill to refresh the ledger"},
    "doctor.drill.last": {"zh": "最近一次演练：{started}（{since}）",
                          "en": "Latest drill: {started} ({since})"},
    "doctor.drill.since": {"zh": "距今 {days} 天", "en": "{days} days ago"},
    "doctor.drill.since.unknown": {"zh": "距今天数未知", "en": "days since unknown"},
    "doctor.drill.file": {"zh": "文件：{file}；差异 {n} 条", "en": "File: {file}; {n} differences"},
    "doctor.drill.degraded": {
        "zh": "降级通过：无法校 sha256 —— {reason}",
        # 台账里的降级原因只有中文原文：英文给缩短的那一句，不把中文抄过去
        "en": "Passed degraded: sha256 could not be verified",
    },
    "doctor.drill.degraded.short": {"zh": "降级通过：无法校 sha256",
                                    "en": "Passed degraded: sha256 could not be verified"},
    "doctor.drill.head": {"zh": "最近一次结论：{state}{since}",
                          "en": "Latest conclusion: {state_en}{since}"},
    "doctor.drill.head.since": {"zh": "，距今 {days} 天", "en": ", {days} days ago"},
    "doctor.drill.next.inconsistent": {
        "zh": "按差异条数核对那份备份，必要时重新导出一份",
        "en": "Check that backup against the listed differences, and export a new one if needed",
    },
    "doctor.drill.next.failed": {
        "zh": "先重跑一次演练；仍失败就看演练报错（文件损坏 / 口令不对）",
        "en": "Run the drill again first; if it still fails, read its error (damaged file / wrong passphrase)",
    },
    "doctor.drill.next.degraded": {
        "zh": "改用带 manifest 的信封备份，才能校 sha256（这次只验了行数与完整性）",
        "en": "Switch to an envelope backup with a manifest so sha256 can be verified (this time only row "
              "counts and integrity were checked)",
    },
    "doctor.drill.next.stale": {"zh": "结论超过 {days} 天没更新，先跑一次演练",
                                "en": "The conclusion is older than {days} days — run one drill first"},
    # ---- ④ 作业调度
    "doctor.jobs.summary": {"zh": "共 {total} 个作业：从未运行 {never} 个、需关注 {attention} 个",
                            "en": "{total} {jobs}: {never} never ran, {attention} {attention_verb} attention"},
    # 取数口径与时间戳：页面在服务进程里看得到调度器快照，命令行进程没有调度器——两边都写清来源与时刻
    "doctor.jobs.source": {"zh": "数据来源：{source}；取数时间 {at}",
                           "en": "Data source: {source}; read at {at}"},
    "doctor.jobs.source.scheduler": {
        "zh": "本进程调度器快照 + 库里任务（调度器可见 {sched} 个常驻作业）",
        "en": "this process's scheduler snapshot plus tasks in the database ({sched} resident jobs visible)",
    },
    "doctor.jobs.source.db": {
        "zh": "库里任务（本进程没有调度器快照，常驻作业的状态看不到）",
        "en": "tasks in the database (this process has no scheduler snapshot, so resident job state is "
              "invisible)",
    },
    "doctor.jobs.item": {"zh": "· {label}：{reason}", "en": "· {label_en}: {reason_en}"},
    "doctor.jobs.reason.streak": {"zh": "连续失败 {n} 次，达到阈值 {threshold} 次",
                                  "en": "{n} failures in a row (threshold {threshold})"},
    "doctor.jobs.never": {"zh": "从未运行：{names}{more}", "en": "Never ran: {names_en}{more_en}"},
    "doctor.jobs.never.more": {"zh": " 等", "en": " and more"},
    "doctor.jobs.ok.line": {"zh": "全部作业都有运行记录，没有连续失败",
                            "en": "Every job has a run record and none is failing repeatedly"},
    "doctor.jobs.notasks": {"zh": "本进程没有调度器快照，库里也没有任何任务：作业状态未知",
                            "en": "No scheduler snapshot in this process and no task in the database: job "
                                  "state is unknown"},
    "doctor.jobs.notasks.line": {"zh": "作业清单来自调度器，命令行进程没有起调度器",
                                 "en": "The job list comes from the scheduler, and a command-line process "
                                       "does not start one"},
    "doctor.jobs.notasks.next": {"zh": "在服务进程里看面板「作业」页；或先建一个定时签到任务",
                                 "en": "Open the Jobs page in the service process, or create a scheduled "
                                       "check-in task first"},
    "doctor.jobs.disabled": {"zh": "{n} 个任务里没有启用的，签到不会被自动调度",
                             "en": "None of the {n} tasks is enabled, so check-ins are never scheduled"},
    "doctor.jobs.disabled.line": {"zh": "任务全部处于停用状态", "en": "Every task is disabled"},
    "doctor.jobs.disabled.next": {"zh": "到面板「任务」页启用或新建一个定时签到任务",
                                  "en": "Enable a task on the Tasks page, or create a scheduled check-in task"},
    "doctor.jobs.unseen": {
        "zh": "本进程没有调度器快照，{n} 个启用任务的执行记录里也没看到连续失败"
              "（看得见的不代表全好，所以判未知而不是正常）",
        "en": "No scheduler snapshot in this process and no repeated failure among the {n} enabled tasks "
              "(what is visible is not everything, so this is unknown rather than healthy)",
    },
    "doctor.jobs.unseen.line": {"zh": "作业清单来自调度器：命令行进程没有起调度器，改用任务执行记录",
                                "en": "The job list comes from the scheduler; a command-line process has "
                                      "none, so task run records were used instead"},
    "doctor.jobs.unseen.next": {"zh": "在服务进程里看面板「作业」页确认排期与下次运行",
                                "en": "Confirm the schedule and next run on the Jobs page in the service process"},
    "doctor.jobs.next.retry": {"zh": "到面板「作业」页看那次失败的原因再重试",
                               "en": "Open the Jobs page, read why that run failed and retry"},
    # ---- ⑤ 性能
    "doctor.perf.missing": {"zh": "{missing}/{total} 个接口没取到耗时：未知（不是慢，也不是快）",
                            "en": "{missing}/{total} {endpoints} have no timing: unknown (neither slow nor "
                                  "fast)"},
    "doctor.perf.missing.next": {"zh": "确认服务能起来 / 鉴权配置正常，再跑一次 doctor",
                                 "en": "Make sure the service starts and authentication is configured, then "
                                       "run doctor again"},
    "doctor.perf.line.missing": {"zh": "{path}：未取到耗时（{error}，预算 {budget} ms）",
                                 "en": "{path}: no timing ({error_en}, budget {budget} ms)"},
    "doctor.perf.line.ok": {"zh": "{path}：中位数 {median} ms（{samples} 次采样，预算 {budget} ms，{verdict}）",
                            "en": "{path}: median {median} ms ({samples} samples, budget {budget} ms, "
                                  "{verdict})"},
    "doctor.perf.verdict.over": {"zh": "超出预算", "en": "over budget"},
    "doctor.perf.verdict.within": {"zh": "在预算内", "en": "within budget"},
    "doctor.perf.slow": {"zh": "{names} 的中位数超过 150 ms 基线",
                         "en": "The median for {names} is above the 150 ms baseline"},
    "doctor.perf.slow.next": {"zh": "先看账号数与记录数是否过大，再看运行日志里这两次请求的耗时",
                              "en": "Check whether the number of accounts or records is too large, then read "
                                    "the timing of these two requests in the run log"},
    "doctor.perf.ok": {"zh": "两个关键接口中位数都在 150 ms 基线内（最慢 {worst} ms）",
                       "en": "Both key endpoints are within the 150 ms baseline (slowest {worst} ms)"},
    # ---- 汇总与 Markdown
    "doctor.overall": {"zh": "{n} 块里正常 {ok}、需关注 {attention}、未知 {unknown}{failed}",
                       "en": "Of {n} blocks, {ok} healthy, {attention} needing attention, {unknown} "
                             "unknown{failed}"},
    "doctor.overall.failed": {"zh": "；取数出错 {n} 块（{names}）",
                              "en": "; {n} {blocks} could not be read ({names_en})"},
    "doctor.md.title": {"zh": "# 一键诊断（近 {days} 天｜{at}）",
                        "en": "# One-click diagnosis (last {days} days | {at})"},
    "doctor.md.overview": {"zh": "总览：{overall}；退出码 {exit}",
                           "en": "Overview: {overall}; exit code {exit}"},
    "doctor.md.block": {"zh": "## {index}. {label} · {status}",
                        "en": "## {index}. {label} · {status}"},
    "doctor.md.next": {"zh": "下一步：{step}", "en": "Next step: {step}"},
}

#: 并进 report_text 那一张表：同一张表、同一个 render、同一套未知 code 兜底。
#: 后加的不覆盖已有同名条目（将来若搬进 report_text 不会出现双份）。
for _code, _entry in MESSAGES.items():
    report_text.MESSAGES.setdefault(_code, dict(_entry))
