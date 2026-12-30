// F79 网站国际化（简中 / English）。
// 零构建的面板没有编译期的文案替换：页面代码照旧写中文，这里在 DOM 层做翻译——英文界面下，凡是文字节点、
// title / placeholder / aria-label / alt 里的中文在字典（js/i18n-en.js）里登记过，就换成英文；之后页面每次
// 改动 DOM，都由 MutationObserver 接着翻。字典里没有的（后端生成的长句、日志内容、别的页面还没补的文案）
// 保持原样，所以英文界面暂时会是中英混排，字典逐步补。
// 不翻译的：script / style / textarea 里的内容，以及标了 data-i18n-skip 的元素（账号名、任务名、分组、标签
// 这些用户自己起的名字，免得和界面文字撞车时被换掉）。其它地方的用户数据如果正好和某条界面文字一模一样，
// 会被当成界面文字翻掉——这是这种做法的已知局限。
// 语言：localStorage 的 aic_lang（zh / en），没存过就看浏览器语言是不是英文（index.html 的内联脚本在首屏前
// 把 <html lang> 设好）。切换语言是存偏好后整页刷新。
(function () {
  const DICT = (typeof window !== 'undefined' && window.AIC_I18N_EN) || { exact: {}, pattern: [] };
  const HAS_CJK = /[\u4e00-\u9fff]/;
  const MAX = 300;                       // 更长的多半是日志或后端的长句，不在字典里，不用白查
  const ATTRS = ['title', 'placeholder', 'aria-label', 'alt', 'label'];
  const SKIP = 'script, style, noscript, textarea, [data-i18n-skip], [translate="no"]';

  // 后端状态码 → 界面文案（凭据活性）。写法与 labels.js 的 pick 同一套：没登记的 code 一律走统一兜底
  // 「未知状态」，不把原始 code 丢给用户。英文由 js/i18n-en.js 的正则条目给出。
  const CRED_LIVENESS_TEXT = {
    alive: '活性正常',
    stale: '疑似已被吊销',
    revoked: '已被吊销（终态）',
    transient: '临时失败（可重试）',
    unknown: '活性未知',
  };
  const UNKNOWN_CODE_TEXT = '未知状态';
  function codeText(code) {
    return Object.prototype.hasOwnProperty.call(CRED_LIVENESS_TEXT, code) ? CRED_LIVENESS_TEXT[code] : UNKNOWN_CODE_TEXT;
  }
  // 带参数的界面文案：页面代码只传 code 与参数（I18N.text），中文原文集中在这张表里，不在页面里硬编码。
  // 拼出来的整句由 i18n-en.js 的正则词条翻成英文；没登记的 code 给空串（不把 code 丢给用户）。
  // 枚举类的标签（活性 / 来源 / 对齐状态）在 labels.js 与上面的 codeText 里，不在这里
  const TEXT = {
    // 账号页凭据单元格
    cred_writable: '本处可续期',
    cred_consumers: '消费方',
    cred_read_only_consumers: '该账号有 {n} 个消费方，本处只读',
    cred_last_auth: '最后成功鉴权',
    cred_never_auth: '从未成功过',
    cred_days_ago: '{n} 天前',
    // 天数是从「凭据写入时刻」起算的（一次都没成功鉴权时），说清起算点，别写成「从未成功过 6 天前」
    cred_days_since_issued: '凭据写入 {n} 天前',
    cred_never_auth_since_issued: '从未成功鉴权（凭据存入 {at}，{rel}）',
    // 时间与未知值（2026-12-28）：时间显示一律走 ui.js 的 fmtRel / fmtDT，文案集中在这里。
    // 「未知」是未知值的唯一写法——不再用 0、空串或「—」代表「没取到」
    value_unknown: '未知',
    rel_just_now: '刚刚',
    rel_minutes_ago: '{n} 分钟前',
    rel_hours_ago: '{n} 小时前',
    rel_today_at: '今天 {at}',
    rel_yesterday_at: '昨天 {at}',
    rel_days_ago: '{n} 天前',
    // 状态与「剩余」两格必须指的是同一件事：访问令牌过期了就说访问令牌过期，另有令牌名标注剩余时间
    cred_state_access_expired_renewable: '访问令牌已过期，可自动续期',
    cred_hours_left: '{h} 小时',
    cred_hours_expired: '已过期 {h} 小时',
    cred_token_access: '访问令牌',
    cred_token_refresh: '续期令牌',
    cred_expiry_unknown: '到期时间未知',
    // ZCode 卡片：provider 对齐
    align_title: 'Provider 对齐',
    align_checked_at: '检查于',
    align_read_only_hint: '只读检查：只看客户端的配置和日志，不改任何文件',
    align_cli_hint: '命令行复核：',
    align_cli_exit: '（退出码 0 = 一致，2 = 错位，3 = 无法判定）',
    align_recognized: '认到：{family} 家族的 {plan}（{provider}）',
    align_kinds: '期望 kind：{expected}；实际：{actual}',
    // 不再无条件叫人把连接方式改成 {kind}：那个套餐可能已经被官方停用了，先让人去客户端确认
    align_next_step: '下一步：先在客户端「设置 → 模型设置」确认 {family} 家族的 {kind} 仍可用，再把它选为连接方式',
    align_next_step_unavailable: '下一步：客户端里已经没有 {kind} 这个连接方式（{family} 家族可能已被官方停用）。打开客户端「设置 → 模型设置」看这一族现在还列得出哪些套餐，按选项选；不要再切到 {kind}',
    align_plan_unavailable: '目标套餐已不可用',
    align_recheck: '重新检查',
    align_recheck_ok: '已重新检查：{at}',
    align_recheck_failed: '重新检查失败：{reason}',
    // 客户端账号页：切换先走预检
    switch_via_precheck: '先预检再切换：看清会改写哪些文件，确认后才会动',
    preflight_failed_title: '预检没有完成',
    preflight_blocked: '预检没有通过，已阻止切换：{reason}',
    // 账号详情：重登引导。步骤码由后端按凭据来源给（relogin_guide），这里只放文案——
    // 客户端名、面板按钮名都写进句子里，不再是笼统的「需人工」
    relogin_title: '恢复步骤',
    relogin_client_relogin: '打开 {client}，退出当前账号后重新登录一次。登录由你本人完成，aiControl 不代输密码或验证码，也不会打开登录页。',
    relogin_client_check: '先打开 {client}，确认这个账号的登录态还在不在；已经掉线就退出后重新登录一次。',
    relogin_panel_reimport_local: '回到本面板的账号页：点这个账号的「凭据」→「从本机客户端导入」→ 在扫描结果里点「导入」。',
    relogin_panel_browser_login: '回到本面板的账号页：点这个账号的「凭据」→「浏览器登录」或「扫码登录」，由你本人在登录页完成登录。',
    relogin_panel_paste: '回到本面板的账号页：点这个账号的「凭据」，填入新导出的登录态，点「保存并测试」。',
    relogin_external_readonly: '本处对这个账号只读：不续期、不回写登录态，也没有续期按钮；会话由持有它的一方维护。',
    relogin_panel_sync: '回到本面板的账号页：点这个账号的「测试」同步最新登录态。',
    relogin_reexport: '回到原来导出这份登录态的地方（导出工具 / 备份文件），重新导出这个账号的登录态。',
    relogin_verify: '导入后 aiControl 会自动做一次只读验证：通过就恢复为正常并记下最后成功鉴权；仍失败会保持失效状态，并把平台返回的原因写进台账。',
    relogin_step_unknown: '到对应的客户端确认登录态，再回到本面板更新凭据。',
    relogin_entry: '重新导入登录态',
    relogin_identity_hint: '导入前会核对是不是同一个账号，不是同一个账号会被拒绝。',
    relogin_imported_verified: '已导入，验证通过：登录态已恢复',
    relogin_import_unverified: '已导入，但验证没有通过：{reason}',
    // 可操作向导：步骤条的序号 / 当前步标记 / 每步短标题 / 「复制」按钮 / 导入后的探针结果，中英都要有
    relogin_step_no: '第 {n} 步',
    relogin_now: '现在',
    relogin_step_title_client_relogin: '在客户端重新登录',
    relogin_step_title_client_check: '确认客户端登录态',
    relogin_step_title_panel_reimport_local: '回面板重新导入',
    relogin_step_title_panel_browser_login: '回面板浏览器登录',
    relogin_step_title_panel_paste: '回面板填入新凭据',
    relogin_step_title_external_readonly: '本处只读，不用操作',
    relogin_step_title_panel_sync: '回面板同步登录态',
    relogin_step_title_reexport: '重新导出登录态',
    relogin_step_title_verify_after_import: '自动验证',
    relogin_step_title_auto_retry: '等自动重试',
    relogin_step_title_unknown: '按下面这句操作',
    // 临时失败只有这一步：说清不用人工，别让人白跑一趟客户端
    relogin_auto_retry: '不用你处理：这次是网络 / 服务端临时故障，aiControl 已按退避自动重试，不会因为这一次就把账号判成失效。',
    relogin_copy_btn: '复制',
    relogin_copy_client: '客户端名',
    relogin_copy_path: '凭据文件路径（只读，不含令牌）',
    relogin_copied: '已复制，可以直接粘贴',
    relogin_copy_failed: '浏览器不允许复制，请手动选中那行文字',
    // 导入后的只读探针结果：成功与失败分开写，失败那句不许被当成成功
    relogin_verify_ok: '鉴权成功：{at} 这次只读探针平台认了这枚登录态，台账已记下「最后成功鉴权」。',
    relogin_verify_fail: '已导入，但验证没有通过：{at} 鉴权失败，这次只读探针没有通过平台鉴权，账号仍是失效状态，失败原因见下方。',
    relogin_import_unverified_short: '验证失败',
    relogin_verify_detail: '失败原因（展开看平台原文）',
    relogin_verify_kind: '失败分类',
    relogin_verify_platform: '平台原文',
    relogin_verify_code: '平台错误码',
    relogin_verify_http: 'HTTP 状态',
    // 上一次重新导入也没过：明说「你已经试过了」，别让人以为还没动手
    relogin_retry_hint: '上次重新导入（{at}）的登录态也没通过验证：先回第 1 步，确认客户端里已经切到这个账号并重新登录。',
    // MiniMax 专属的恢复步骤（2026-12-29）：根因是客户端切了号，从客户端导入的凭据不再代表原账号；
    // 去客户端重新登录修不好，得用本程序自己的设备授权（令牌与客户端无关）
    relogin_minimax_root_cause: '根因：2026-12-27 21:59 MiniMax 客户端切到了 157 号，从客户端导入的凭据不再代表 150 号——去客户端重新登录修不好这个账号。',
    relogin_minimax_device_auth: '点上面的「设备授权」按钮（或这个账号的「凭据」→「设备授权」）：浏览器打开 MiniMax 授权页，确认设备码即完成授权；拿到的是 aiControl 自己的令牌，客户端切号不影响它。',
    relogin_step_title_minimax_root_cause: '先看根因',
    relogin_step_title_minimax_device_auth: '做一次设备授权',
    relogin_entry_device_auth: '设备授权',
    relogin_device_auth_hint: '授权这一步由你本人在浏览器里完成：aiControl 只给出地址与设备码，不代填密码或验证码。',
    // ---- 外部会话迁移（2026-12-30）：external 凭据只是本机客户端 auth 文件的只读快照，客户端切号 / 重登
    // 之后就代表不了这个账号（12-27 21:59 #38 事故）。这里引导在这个账号上做一次本项目自己的登录，
    // 把来源换成 local；只做引导，不代填凭据、不代输验证码，也不改账号数据。
    migrate_title: '迁移到本项目登录',
    migrate_chip: '可迁移',
    migrate_action: '迁移',
    migrate_entry: '迁移到本项目登录',
    migrate_modal_title: '迁移到本项目登录',
    migrate_step_title_snapshot: '这份凭据从哪来',
    migrate_step_snapshot: '外部会话是从本机客户端导入的只读快照：凭据里只存了客户端登录文件的位置。客户端一切号或重新登录，这份快照就不再代表这个账号，签到与到期同步会失败。',
    migrate_step_title_login: '做一次本项目自己的登录',
    migrate_step_login: '在这个账号上发起一次本项目自己的登录 / 授权：拿到的是 aiControl 自己的会话，由本项目独立续期，之后客户端切号不影响它。',
    migrate_step_title_done: '迁移后的变化',
    migrate_step_done: '登录成功后这个账号的来源变为「本项目登录」，可自动续期，并自动从「通道 → 外部会话」筛选里消失。迁移之前不会改动账号的任何数据。',
    migrate_step_unknown: '点下面的按钮做一次本项目自己的登录。',
    migrate_hint: '登录 / 授权那一步由你本人完成：aiControl 只把登录地址（设备码流程则给出设备码）显示出来，不代填凭据、不代输验证码。',
    migrate_no_login: '这个平台还没有本项目自己的登录方式，暂时只能继续借用客户端会话。',
    migrate_started: '已发起本项目登录：按页面提示由你本人完成授权，完成后这个账号的来源会自动变成本项目登录。',
    // ---- 数据导出（2026-12-28）：签到 / 积分 / 到期 / 账号四页共用同一份入口 ----
    // 先摊开「将导出多少行、什么范围、上限多少」，点「导出」才落文件；结果写文件名与行数，行数未知不写 0
    export_preview_loading: '正在统计将导出的行数…',
    export_preview_failed: '行数统计失败：{reason}',
    export_rows: '将导出 {n} 行',
    export_cap: '上限 {n} 行',
    export_kept_latest: '已到上限，只保留最新的 {n} 行',
    export_done: '已导出 {n} 行 → {file}',
    export_failed: '导出失败：{reason}',
    // ---- 账目自检（2026-12-28）：单条幂等重算的结果必须说清「已平 / 仍异常 / 失败原因」 ----
    audit_kind_unknown: '未知类型',
    audit_recalc_running: '正在重算…',
    audit_recalc_resolved: '已重算：账已平（差额 {before} → {after}）',
    audit_recalc_resolved_flat: '已重算：无需改动，账已平（差额 {n}）',
    audit_recalc_already: '已重算：这天已经平了，重算不改结论',
    audit_recalc_noop: '已重算：没有需要补的，结论不变',
    audit_recalc_unresolved: '仍异常：差额仍为 {diff}（阈值 {threshold}）',
    audit_recalc_needs_review: '需要人工确认：{reason}',
    audit_recalc_unknown: '仍未知：{reason}（不写 0）',
    audit_recalc_failed: '重算失败：{reason}',
    audit_loading: '正在读取账目自检…',
    audit_load_failed: '账目自检读取失败：{reason}',
    audit_summary: '检查 {checked} 条 · 异常 {open} 条',
    audit_empty_range: '这段时间没有账目异常',
    audit_empty_today: '今天没有账目异常',
    audit_never_recalced: '还没有重算过',
    audit_last_prefix: '上次重算',
    audit_state_paid: '账已平',
    audit_state_open: '仍异常',
    audit_state_failed: '重算失败',
    // ---- 积分到期预测（2026-12-28）：按日聚合，金额未知的条目不按 0 计 ----
    fc_title: '未来 {n} 天到期预测',
    fc_hint: '按到期日分组 · 金额未知的条目不按 0 计',
    fc_total: '合计 {n}',
    fc_window_aria: '预测窗口',
    fc_loading: '正在读取到期预测…',
    fc_load_failed: '到期预测读取失败：{reason}',
    fc_empty: '未来 {n} 天没有积分到期',
    fc_day_empty: '这一天没有可列的到期条目',
    fc_partial_chip: '{n} 条未知',
    fc_partial_title: '这些条目平台没报分数，合计只算已知部分',
    fc_est_chip: '估算占 {n} 积分',
    fc_est_title: '按平台积分时效规则估算的部分',
    fc_points_unknown: '平台没有报这条的分数，不按 0 计',
    fc_unknown_items: '另有 {n} 条金额未知（不按 0 计）',
    fc_unknown_accounts: '{n} 个账号没有任何到期数据（未知，不当作 0）',
    fc_generated_at: '数据生成于 {at}',
    // ---- 签到重试次数（2026-12-28）：有重试就写「重试 N 次」，展开看每次尝试 ----
    ck_retry_count: '重试 {n} 次',
    ck_attempts_show: '看每次尝试',
    ck_attempts_title: '当天共 {n} 次尝试',
    ck_attempts_missing: '没有留下每次尝试的明细（老记录）',
    ck_attempt_no: '第 {n} 次',
    // ---- 通知历史页（2026-12-28）：送达 / 未送达与重投。未知 code 一律「未知状态」，不把 code 丢给用户 ----
    nb_title: '通知历史',
    nb_hint: '只有真的发出去才算送达；未送达带原因，可按原渠道重投',
    nb_col_time: '时间',
    // 时间列没有值时补的说明：修复前的记录落库没写时间，界面不能拿现在顶上（2026-12-28）
    // 时间列副标题：说清「为什么没有时间」——没发出去就没有发送时刻（2026-12-28 验收：
    // 那 59 条是 status=skipped、一个渠道都没配，从来没发过；写「旧记录未保存时间」会让人以为发成功了只是没记）
    nb_time_skipped_note: '已跳过，无发送时间',
    nb_time_unsent_note: '未发送，无发送时间',
    nb_time_missing_note: '无发送时间',
    nb_time_missing_hint: '这条通知没有保存发送时间：没有发出去（跳过 / 待发送 / 失败）就不会有发送时刻',
    nb_col_title: '标题',
    nb_col_actions: '操作',
    nb_channel: '渠道',
    nb_status: '状态',
    nb_range: '时间范围',
    nb_all_channels: '全部渠道',
    nb_channel_none: '未配置渠道',
    nb_channel_unknown: '未知渠道',
    nb_event_unknown: '未知事件',
    nb_status_sent: '已送达',
    nb_status_failed: '未送达',
    nb_status_skipped: '未送达（已跳过）',
    nb_status_pending: '未送达（待发送）',
    nb_status_sending: '重投中',
    nb_status_unknown: '未知状态',
    nb_reason: '原因',
    nb_reason_missing: '没有记录原因',
    nb_summary: '内容摘要',
    nb_status_code: '状态码',
    nb_untitled: '无标题',
    nb_expand: '展开原因',
    nb_collapse: '收起',
    nb_retry_planned: '计划自动重试',
    nb_retry_count: '已自动重试',
    nb_resend: '重投',
    nb_resend_confirm: '再点一次确认重投',
    nb_resend_hint: '按原渠道再发一次（同一条重复点只发一次）',
    nb_resend_ok: '重投成功：已送达',
    nb_resend_already: '已送达，无需重发',
    nb_resend_busy: '上一次重投还在进行中，请稍候',
    nb_resend_fail: '重投失败：{reason}',
    nb_resend_error: '重投失败：{reason}',
    nb_count: '共 {n} 条',
    nb_empty_filtered: '没有符合条件的通知记录',
    nb_empty_all: '还没有通知记录：告警、日报与测试消息都会记在这里',
    nb_loading: '正在读取通知历史…',
    nb_load_failed: '通知历史加载失败：{reason}',
    nb_refresh: '刷新',
    // 运行日志：等级码认不出来时不再把原始 code 丢给用户（runlog.js）
    rl_level_unknown: '未知级别',
    // ---- 定时作业区（2026-12-28）：周期 / 下次运行 / 上次结果与耗时 / 连续失败 ----
    jobs_title: '定时作业',
    jobs_hint: '常驻作业与用户任务的排期',
    jobs_col_job: '作业',
    jobs_col_schedule: '周期',
    jobs_col_next: '下次运行',
    jobs_col_last: '上次结果',
    jobs_col_streak: '连续失败',
    jobs_sum_total: '作业总数',
    jobs_generated_at: '数据生成于 {at}',
    jobs_refresh: '刷新',
    jobs_label_report: '日报',
    jobs_label_cred_patrol: '凭据巡视',
    jobs_label_credential_watch: '凭据到期前瞻',
    jobs_label_auto_backup: '定时自动备份',
    jobs_label_daily_digest: '每日异常汇总',
    jobs_label_gw_probe: '网关冷却测活',
    jobs_label_notify_retry: '通知失败重发',
    jobs_unknown_label: '未知作业',
    jobs_status_success: '成功',
    jobs_status_partial: '部分成功',
    jobs_status_failed: '失败',
    jobs_status_skipped: '跳过',
    jobs_status_unknown: '未知状态',
    jobs_never_run: '从未运行',
    jobs_duration: '耗时 {d}',
    jobs_attention_tag: '需要关注',
    jobs_attention_basic: '连续失败 {n} 次，达到阈值 {t} 次',
    jobs_attention_detail: '连续失败 {n} 次，达到阈值 {t} 次（最近一次：{e}）',
    jobs_dur_ms: '{n} 毫秒',
    jobs_dur_sec: '{n} 秒',
    jobs_dur_min_sec: '{m} 分 {s} 秒',
    jobs_every_minutes: '每 {n} 分钟',
    jobs_every_hours: '每 {n} 小时',
    jobs_every_days: '每 {n} 天',
    jobs_every_seconds: '每 {n} 秒',
    jobs_daily_at: '每天 {at}',
    jobs_cron_schedule: '按 cron 排期：{cron}',
    jobs_sched_none: '未排期',
    jobs_empty: '调度器里还没有作业',
    jobs_threshold_hint: '连续失败达到 {n} 次的作业标红',
    jobs_note: '常驻作业的上一次结果记在进程内的账本里，面板重启后从「从未运行」重新开始；用户任务的上一次结果读的是落库的执行记录。',
    // 账号健康总览（js/pages/health.js，GET /api/health/accounts）：页面只传 code 与参数，
    // 中文原文在这里，英文由 i18n-en.js 给；枚举（凭据状态 / 余额来源）在 labels.js 与 codeText 里，不在这里
    hlth_title: '账号健康',
    hlth_sub: '每个账号一行：凭据状态、最后成功鉴权、近 {n} 天签到成功率、最近余额与来源',
    hlth_hint: '凭据状态与账号详情页同一套词；成功率按签到记录算，没有记录就是未知，不按 0% 计；点一行去账号详情。',
    hlth_generated: '数据生成于 {at}',
    hlth_col_account: '账号 / 平台',
    hlth_col_cred: '凭据状态',
    hlth_col_last_auth: '最后成功鉴权',
    hlth_col_rate: '近 {n} 天成功率',
    hlth_col_balance: '最近余额与来源',
    hlth_col_reason: '原因',
    hlth_never_auth: '从未成功鉴权',
    hlth_rate_unknown: '无签到记录',
    hlth_rate_detail: '{ok}/{total} 次成功',
    hlth_balance_points: '{n} 积分',
    hlth_balance_unknown: '余额未知',
    hlth_placeholder_zero: '旧版占位值，不按 0 计',
    hlth_sort_label: '排序',
    hlth_sort_severity: '严重度优先',
    hlth_sort_name: '名称',
    hlth_sort_last_auth: '最近鉴权',
    hlth_sort_platform: '平台',
    hlth_refresh: '刷新',
    hlth_sum_total: '账号总数',
    hlth_attention: '需要关注',
    hlth_sum_unknown_rate: '成功率未知',
    hlth_empty: '还没有账号',
    hlth_reason_unknown: '原因未知',
    hlth_reason_revoked_days: '凭据已被服务端吊销（终态，不会自动重试），已 {n} 天没有成功鉴权',
    hlth_reason_revoked_never: '凭据已被服务端吊销（终态，不会自动重试），从未成功鉴权过',
    hlth_reason_stale_days: '凭据疑似被吊销，已 {n} 天没有成功鉴权',
    hlth_reason_stale_never: '凭据疑似被吊销，从未成功鉴权过',
    hlth_reason_transient: '最近一次鉴权失败是临时故障（可自动重试），近 {n} 天 {f} 次签到失败',
    hlth_reason_failed: '近 {n} 天 {t} 次签到里 {f} 次失败',
    // ---- 签到质量区（js/pages/checkins.js，GET /api/checkins/quality，2026-12-28）----
    // 失败分类 / 成功率 / 耗时 / 重试 / 与上期对比的文案集中在这里，页面只传 code 与参数。
    // 「未知」与「无数据」是两回事：未知 = 不该算出来的值（样本 0），无数据 = 这一格本来就没有样本。
    ck_rate_label: '今日成功率',
    ck_rate_detail: '{signed}/{total} 次成功',
    ck_rate_no_data: '无数据：当天没有可判定的签到',
    ckq_title: '签到质量',
    ckq_sub: '按平台看最近几天稳不稳：成功率、失败分类、耗时与重试、与上期对比',
    ckq_window: '统计窗口',
    ckq_days: '{n} 天',
    ckq_generated: '数据生成于 {at}',
    ckq_refresh: '刷新',
    ckq_loading: '正在读取签到质量…',
    ckq_load_failed: '签到质量读取失败：{reason}',
    ckq_empty: '还没有可统计的签到记录',
    ckq_col_platform: '平台',
    ckq_col_rate: '成功率（样本）',
    ckq_col_fail: '失败分布',
    ckq_col_duration: '平均耗时 / P95',
    ckq_col_retry: '重试占比',
    ckq_col_delta: '与上周期',
    ckq_rate_detail: '{signed}/{total} 次成功',
    ckq_rate_no_data: '无数据',
    ckq_accounts: '{n} 个账号',
    ckq_platform_unknown: '未知平台',
    ckq_fail_none: '没有失败',
    ckq_fail_show: '失败明细',
    ckq_fail_hide: '收起明细',
    ckq_fail_total: '失败共 {n} 条',
    ckq_kind_temporary: '临时',
    ckq_kind_terminal: '终态',
    ckq_kind_relogin: '需重登',
    ckq_kind_unknown: '未知',
    ckq_unknown_result: '{n} 条结果码不认识，按未成功计入分母',
    ckq_no_activity: '{n} 条无活动记录不进成功率分母',
    ckq_ms: '{n} 毫秒',
    ckq_sec: '{n} 秒',
    ckq_dur_no_sample: '无耗时样本',
    ckq_dur_missing: '{n} 条记录没有可用的起止时间，未计入平均耗时与 P95',
    ckq_dur_missing_short: '{n} 条缺时刻',
    ckq_retry_no_record: '无签到记录',
    ckq_retry_detail: '{done}/{total} 条重试过',
    ckq_retry_max: '最多 {n} 次',
    ckq_delta_value: '较上期 {delta} 个百分点',
    ckq_delta_no_previous: '未知（无上期数据）',
    ckq_delta_no_sample: '未知（本期无样本）',
    ckq_delta_flat: '持平',
    ckq_sum_total: '合计',
    ckq_total_records: '共 {n} 条记录',
    ckq_hint: '成功率 =（成功 + 已签）÷ 可判定记录，无活动与未签到不进分母；样本为 0 的行写「未知」，不按 0% 计，也不参与合计。',
    // 今日健康摘要（总览页顶部四格）：四类各一句结论；未知一律走 value_unknown，比率没样本不写 0%
    dh_title: '今日健康摘要',
    dh_hint_ok: '今天没有需要处理的事',
    dh_hint_alert: '发现 {n} 处需要关注',
    dh_hint_unknown: '有 {n} 项读不到（未知），其余正常',
    dh_read_failed: '读取失败：{reason}',
    dh_cell_cred: '凭据',
    dh_cell_checkin: '签到',
    dh_cell_expiry: '积分到期',
    dh_cell_jobs: '作业',
    dh_cred_ok_value: '正常',
    dh_cred_ok_sub: '{n} 个账号都正常',
    dh_cred_alert_value: '需关注 {n}',
    dh_cred_alert_sub: '共 {n} 个账号需处理',
    dh_cred_empty: '还没有账号',
    dh_checkin_ok_sub: '今日没有失败',
    dh_checkin_failed_sub: '失败 {n} 次',
    dh_checkin_no_data: '今日没有可判定的签到',
    dh_expiry_points_value: '{points} 积分',
    dh_expiry_unknown_value: '金额未知',
    dh_expiry_count_sub: '{n} 笔将在 24 小时内到期',
    dh_expiry_partial_sub: '{n} 笔（{unknown} 笔金额未知）',
    dh_expiry_unknown_sub: '{n} 个账号没有到期数据',
    dh_expiry_unknown_accounts_more: '另有 {n} 个账号没有到期数据',
    dh_expiry_none_value: '没有到期',
    dh_expiry_none_sub: '24 小时内没有到期',
    dh_jobs_ok_value: '正常',
    dh_jobs_alert_value: '需关注 {n}',
    dh_jobs_next: '下次运行 {rel}',
    dh_jobs_no_next: '下次运行未知',
    dh_jobs_partial: '部分成功 {n} 个（不算失败）',
    // ---- 30 天趋势区（js/trends.js，GET /api/trends，2026-12-28）----
    // 三条线：余额 / 签到成功率 / 到期积分。未知日 known=false、value=null —— 图上断开，
    // 图例里写明「空白=未知（断开，不画成 0）」；单位与小数位跟页面其它地方一致（比率一位小数）。
    tr_title: '{n} 天趋势',
    tr_hint: '按天聚合 · 空白=未知（不画成 0）',
    tr_group_total: '合计',
    tr_legend_gap: '空白=未知（断开，不画成 0）',
    tr_legend_more: '图上只画最近值最高的 {n} 条，其余见下表',
    tr_col_name: '名称',
    tr_col_current: '最近已知',
    tr_col_change: '区间变化',
    tr_col_known: '已知天数',
    tr_sum: '窗口 {from} → {to} · 已知 {known} 天 · 未知 {unknown} 天',
    tr_loading: '正在读取趋势…',
    tr_load_failed: '趋势加载失败：{reason}',
    tr_empty_balance: '这段时间还没有余额快照：签到或刷新余额后每天会记一次',
    tr_empty_rate: '这段时间还没有可判定的签到记录',
    tr_empty_expiry: '还没有任何到期记录：同步到期数据后这里会有走势',
    tr_tip_balance: '{date} · 余额 {value}',
    tr_tip_balance_partial: '{date} · 余额 {value}（{known}/{total} 个账号有快照，其余未计入）',
    tr_tip_balance_unknown: '{date} · 余额未知（当天及之前没有余额快照）',
    tr_tip_rate: '{date} · 成功率 {value} · {signed}/{samples} 次成功',
    tr_tip_rate_unknown: '{date} · 成功率未知（当天没有可判定的签到）',
    tr_tip_expiry: '{date} · 到期 {value} · {count} 笔',
    tr_tip_expiry_partial: '{date} · 到期 {value} · {count} 笔（{unknown} 笔金额未知，不按 0 计）',
    tr_tip_expiry_unknown: '{date} · 到期数据未知（还没有任何到期记录）',
    // 总览两卡片（2026-12-28 顺手修）：没数据的日子写「未知」，不画成 0
    dash_trend_hint: '成功次数 · 空白=当天没有签到记录',
    dash_trend_empty: '这 7 天还没有签到记录',
    dash_trend_unknown: '未知（当天没有签到记录）',
    dash_balance_empty_window: '这段窗口里还没有余额快照',
    dash_balance_unknown: '未知（当天及之前没有快照）',
    // ---- 体检报告（js/pages/report.js，GET /api/health/report，2026-12-28）----
    // 六类的标签 / 状态 / 关键数字集中在这里，页面只传 code 与参数；后端给的中文长句（结论、条目、
    // 建议内容）原样显示，由词典按需做正则翻译。拿不到的值一律 value_unknown，不写 0 / 0%。
    rpt_title: '体检报告',
    rpt_sub: '一次看全凭据、签到、账目、到期、作业、通知六类现状，可复制成 Markdown',
    rpt_refresh: '重新体检',
    rpt_generated: '生成于 {at}',
    rpt_version: '代码版本 {rev}',
    rpt_window: '窗口',
    rpt_days: '{n} 天',
    rpt_view_render: '渲染视图',
    rpt_view_markdown: '原始 Markdown',
    rpt_markdown_hint: '与命令行 python -m app.tools.health_report 同一份文本，原样可粘贴',
    rpt_chars: '{n} 字',
    rpt_copy: '复制 Markdown',
    rpt_copy_ok: '已复制 Markdown，可以直接粘贴',
    rpt_copy_failed: '浏览器不允许复制，请在文本框里手动全选复制',
    rpt_headline_ok: '六类均正常',
    rpt_headline_attention: '需关注 {n} 项',
    rpt_headline_attention_unknown: '需关注 {n} 项，{u} 类未知',
    rpt_headline_unknown_only: '没有需关注项，{u} 类未知',
    rpt_status_ok: '正常',
    rpt_status_attention: '需关注',
    rpt_status_unknown: '未知',
    rpt_status_unrecognized: '未知状态',
    rpt_sec_credential: '凭据',
    rpt_sec_checkin: '签到',
    rpt_sec_ledger: '账目',
    rpt_sec_expiry: '到期',
    rpt_sec_jobs: '作业',
    rpt_sec_notify: '通知',
    rpt_sec_unrecognized: '未知分类',
    rpt_section_count: '{n} 项',
    rpt_section_top: '最需处理的前 {n} 条',
    rpt_section_clear: '本节没有需要处理的条目',
    rpt_advice_title: '建议动作',
    rpt_advice_empty: '暂无建议动作',
    rpt_item_advice_label: '建议：',
    rpt_points: '{n} 积分',
    rpt_empty: '报告是空的：稍后重试或到运行日志看原因',
    rpt_load_failed: '体检报告生成失败：{reason}',
    rpt_stat_total: '账号总数',
    rpt_stat_revoked: '已吊销',
    rpt_stat_stale: '疑似吊销',
    rpt_stat_transient: '临时失败',
    rpt_stat_unknown_state: '活性未知',
    rpt_stat_needs: '需处理',
    rpt_stat_unknown_balance: '余额未知',
    rpt_stat_unknown_rate: '成功率未知',
    rpt_stat_rate: '成功率',
    rpt_stat_attempts: '可判定记录',
    rpt_stat_failed: '失败条数',
    rpt_stat_no_activity: '无活动记录',
    rpt_stat_checked: '自检账号日',
    rpt_stat_issues: '异常条数',
    rpt_stat_points: '合计积分',
    rpt_stat_expiry_count: '到期笔数',
    rpt_stat_unknown_count: '金额未知',
    rpt_stat_estimated: '估算积分',
    rpt_stat_unknown_accounts: '无到期数据账号',
    rpt_stat_failures: '上次失败',
    rpt_stat_partial: '部分成功',
    rpt_stat_never_run: '还没跑过',
    rpt_stat_jobs_total: '作业总数',
    rpt_stat_notify_total: '通知条数',
    rpt_stat_channels: '通知渠道',
    rpt_stat_undelivered: '未送达',
    // ---- 一键诊断（js/pages/diagnostics.js，GET /api/diagnostics/overview，2026-12-29）----
    // 五块（凭据 / 签到 / 备份演练 / 作业 / 性能）各一句话 + 一句下一步；三态文案只有三个词，
    // 认不出来的状态码走 doc_status_unrecognized，绝不冒充「正常」。复制相关的三句与体检报告同一套
    // （rpt_copy / rpt_copy_ok / rpt_copy_failed），不另存一份，两页的提示语因此不会各说各的。
    doc_title: '一键诊断',
    doc_sub: '凭据 / 签到 / 备份演练 / 作业 / 性能五块合成一条结论，可复制成 Markdown',
    doc_refresh: '重新诊断',
    doc_next: '下一步：{step}',
    doc_markdown_hint: '与命令行 python -m app.tools.doctor 同一份文本，原样可粘贴',
    doc_status_ok: '正常',
    doc_status_attention: '需关注',
    doc_status_unknown: '未知',
    doc_status_unrecognized: '未知状态',
    doc_block_credential: '凭据',
    doc_block_checkin: '签到',
    doc_block_drill: '备份演练',
    doc_block_jobs: '作业',
    doc_block_perf: '性能',
    doc_block_unrecognized: '未知块',
    doc_block_missing: '这块没有结论（未知）',
    doc_empty: '未运行：还没有生成过诊断',
    doc_empty_hint: '点「重新诊断」跑一次凭据 / 签到 / 备份演练 / 作业 / 性能五块检查。',
    doc_copy_empty: '还没有诊断结果：先点「重新诊断」跑一次',
    doc_load_failed: '诊断生成失败：{reason}',
    // 账号健康页 · 凭据健康周报（js/pages/health.js，GET /api/credentials/weekly）：
    // 只放这一块的界面词；表格里的值是数据（账号别名、平台名、日期、数字、后端给的英文标签）。
    // 与项目其他页面同一套：中文原文在这里，英文由 i18n-en.js 的字典给。
    wk_title: '凭据健康周报',
    wk_sub: '这一周凭据在变好还是变差：本周与上周对比、已修复、仍在使用中的即将到期、最需处理前 3 条',
    wk_open: '查看周报',
    // 历史周下拉：一条存档都没有时的说明（空着会让人以为控件坏了）
    wk_archive_empty: '还没有存档，周一 09:00 自动生成',
    wk_close: '收起',
    wk_refresh: '刷新',
    wk_copy: '复制 Markdown',
    wk_this: '本周',
    wk_last: '上周',
    wk_sec_compare: '本周 vs 上周',
    wk_sec_fixed: '已修复（本周内从告警恢复、此刻正常）',
    wk_sec_upcoming: '仍在使用中的即将到期',
    wk_sec_top: '最需处理前 3 条',
    wk_sec_unknown: '未知 / 判不了（不并入失效与修复）',
    wk_col_metric: '指标',
    wk_col_delta: '变化',
    wk_col_account: '账号 / 平台',
    wk_col_last_alert: '上次异常',
    wk_col_recovered: '恢复于',
    wk_col_kind: '类型',
    wk_col_expire: '到期时刻',
    wk_col_hours: '剩余小时',
    wk_col_state: '状态',
    wk_col_reason: '原因',
    wk_col_action: '建议',
    wk_metric_dead: '新增到期 / 失效',
    wk_metric_expiring: '新增即将到期',
    wk_metric_renew: '新增续期失败',
    wk_no_events: '本周无相关事件',
    wk_stat_total: '在册账号',
    wk_stat_ok: '正常',
    wk_stat_expiring: '快到期',
    wk_stat_expired: '已失效',
    wk_stat_unread: '未读告警',
    wk_empty_fixed: '本周没有从告警状态恢复的账号',
    wk_empty_upcoming: '这个窗口内没有即将到期的凭据',
    wk_empty_top: '现在没有需要人工处理的凭据事件',
    wk_empty_unknown: '没有未知项',
    wk_empty_snapshot: '库里还没有账号：先添加账号，周报才有可比的数',
    wk_unknown_expiry: '到期时间判不出来（仍在使用中）',
    wk_unknown_expired: '已失效但到期时刻也不知道',
    wk_unknown_liveness: '活性判不了',
    wk_note_last: '上周视图：以上周日为「现在」重算，与命令行 --at 同一口径；标题里的「今天」就是上周日',
    wk_raw: '原始 Markdown',
    wk_markdown_hint: '与命令行 python -m app.tools.weekly_credential 同一份文本，原样可粘贴',
    wk_load_failed: '周报生成失败',
    // 历史周存档（定时作业每周一生成上一个完整自然周）：下拉 + 来源标记 + 三态
    wk_archive_pick: '历史周存档',
    wk_archive_placeholder: '历史周…',
    wk_from_archive: '存档',
    wk_live: '实时预览',
    wk_archive_note: '历史周：读的是每周一生成的存档，不按当前库重算',
    wk_state_failed: '生成失败',
    // 作业页「上次演练结论」里的逐表对账（整句，英文由 i18n-en.js 的正则词条整段翻）
    jobs_drill_tables: '逐表对账 {ok}/{total} 张相符',
    // 更新凭据弹窗第一段：宿主能力与本机导入能力决定「或者用…覆盖」这一段，
    // 按参数选完整整句（中文原文逐字保留，英文在 i18n-en.js 给整套译文，不拼半句）
    cred_editor_hint_host: '已保存的凭据不会回显：在下面重新填写，或者用浏览器登录 / 本机客户端导入覆盖。保存会覆盖该账号已保存的凭据。',
    cred_editor_hint_browser: '已保存的凭据不会回显：在下面重新填写，或者用浏览器登录覆盖。保存会覆盖该账号已保存的凭据。',
    cred_editor_hint_plain: '已保存的凭据不会回显：在下面重新填写。保存会覆盖该账号已保存的凭据。',
  };
  function text(code, params) {
    if (!Object.prototype.hasOwnProperty.call(TEXT, code)) return '';
    return TEXT[code].replace(/\{(\w+)\}/g, (all, name) => (params && params[name] != null ? String(params[name]) : ''));
  }

  // ---- 凭据告警条（2026-12-29 英文界面修复）---------------------------------------------
  // 为什么单独一张双语表：这张条的标题带数量（「13 条凭据告警未读」）、原因又是后端给的 code，
  // 靠「中文整句 + DOM 层正则翻译」翻不干净——线上真的出现过「13 items凭据告警未读」：
  // 通用规则 ^(\\d+) 条(.*)$ 只翻掉数字那半句，剩下的标签与原因仍是中文。
  // 这里的口径：整句按语言各写一份（中文逐字等于改动前的原文），页面只传 code 与参数；
  // 未知 code 一律走 ALERT_FALLBACK：英文界面拿到的仍是英文，绝不把中文丢过去。
  // 数量词的单复数：英文可以写成 { one, other }，按参数 n 选（1 alert / 13 alerts）。
  const ALERT_TEXT = {
    // 标题与数量单位：数字与文字之间留空格，中英各按自己的量词
    cred_alerts_title: {
      zh: '{n} 条凭据告警未读',
      en: { one: '{n} unread credential alert', other: '{n} unread credential alerts' },
    },
    cred_alerts_sub: { zh: '{alias} · {kind}：{reason}', en: '{alias} · {kind}: {reason}' },
    cred_alerts_hint: { zh: '点开查看 · 打开即标为已读', en: 'Click to expand · opening marks all as read' },
    cred_alerts_more: {
      zh: '未读太多，先列出最近的，其余到「账号健康」页看',
      en: 'Too many unread alerts: the most recent ones are listed here; see the Account health page for the rest',
    },
    cred_alerts_read_hint: { zh: '点条目仍可去处理', en: 'Rows still open the account page' },
    cred_alerts_all_read: { zh: '凭据告警已全部标为已读', en: 'All credential alerts marked as read' },
    cred_alerts_read_all: { zh: '全部标为已读', en: 'Mark all as read' },
    cred_alert_btn_detail: { zh: '去处理', en: 'Resolve' },
    cred_alert_btn_read: { zh: '已读', en: 'Read' },
    cred_alert_marked_read: { zh: '已标为已读', en: 'Marked as read' },
    cred_alert_read_failed: { zh: '标记已读失败：{reason}', en: 'Failed to mark alerts as read: {reason}' },
    // 一键处理（2026-12-29）：每条告警的「主按钮 + 次按钮」。动作码由后端给（services/alert_actions），
    // 这里只管文案——中文是面板上的原文，英文与之同义，未知动作码走 ALERT_FALLBACK 不漏中文。
    cred_alert_act_relogin: { zh: '重新登录', en: 'Sign in again' },
    cred_alert_act_browser_reimport: { zh: '从浏览器重导', en: 'Import from browser' },
    cred_alert_act_renew_now: { zh: '立即续期尝试', en: 'Try renewing now' },
    cred_alert_act_renew_log: { zh: '查看续期记录', en: 'See renewal history' },
    cred_alert_act_drill_rerun: { zh: '重跑演练', en: 'Run the drill again' },
    cred_alert_act_drill_detail: { zh: '查看演练详情', en: 'See drill details' },
    cred_alert_act_fail_samples: { zh: '看失败样本', en: 'See failure samples' },
    cred_alert_act_rerun_checkin: { zh: '重跑该账号签到', en: "Re-run this account's check-in" },
    cred_alert_act_detail: { zh: '查看详情', en: 'See details' },
    // 动作之后的结果：已解决的那条当场归档；没解决的把这次尝试写在行里（谁、什么时候、结果）
    cred_alert_attempt_line: { zh: '上次尝试 {at} · {action} · {result}', en: 'Last attempt {at} · {action} · {result}' },
    cred_alert_attempt_resolved: { zh: '已解决', en: 'resolved' },
    cred_alert_attempt_unresolved: { zh: '仍未解决', en: 'still unresolved' },
    cred_alert_attempt_unknown: { zh: '结果未知', en: 'result unknown' },
    cred_alert_act_resolved: { zh: '已解决，这条告警已归档（{at}）', en: 'Resolved — this alert has been archived ({at})' },
    cred_alert_act_unresolved: { zh: '仍未解决，已记下这次尝试（{at}）', en: 'Still unresolved — this attempt was recorded ({at})' },
    cred_alert_act_failed: { zh: '处理动作失败：{reason}', en: 'Failed to record the action: {reason}' },
    // 展开列表的列名
    cred_alerts_head_account: { zh: '账号', en: 'Account' },
    cred_alerts_head_reason: { zh: '类型与原因', en: 'Type and reason' },
    cred_alerts_head_actions: { zh: '操作', en: 'Actions' },
    // 事件类型的标签（后端 kind_label 是中文，英文按 kind 码出）
    cred_alert_kind_no_session: { zh: '登录失效', en: 'Signed out' },
    cred_alert_kind_expired: { zh: '凭据已失效', en: 'Credential expired' },
    cred_alert_kind_expiring_soon: { zh: '凭据即将到期', en: 'Credential expiring soon' },
    cred_alert_kind_renew_failed: { zh: '续期失败', en: 'Renewal failed' },
    cred_alert_kind_unknown: { zh: '凭据告警', en: 'Credential alert' },
    // 备份演练结论（系统级告警）：与后端 cred_alert_center.KIND_LABELS 同名同义
    cred_alert_kind_backup_drill_inconsistent: { zh: '备份演练不一致', en: 'Backup drill found differences' },
    cred_alert_kind_backup_drill_failed: { zh: '备份演练失败', en: 'Backup drill failed' },
    // 签到同根因连续失败（2026-12-29 新增的系统级告警）：没登记时英文会退成「Credential alert」，
    // 对着一条签到告警说「凭据」是错的——它的中英标签与后端 cred_alert_center.KIND_LABELS(_EN) 同源
    cred_alert_kind_checkin_failure_streak: {
      zh: '签到同根因连续失败',
      en: 'Repeated check-in failures (same root cause)',
    },
    // 凭据健康周报存档失败（dev 周报批次新增的 kind）：同上，没登记时英文会退成「Credential alert」
    cred_alert_kind_cred_weekly_failed: {
      zh: '凭据健康周报生成失败',
      en: 'Credential health weekly report failed',
    },
    // 签到积分对账差异（2026-12-30 新增的系统级告警）：签到得分与当日 signin 流水对不上。
    // 与后端 cred_alert_center.KIND_LABELS(_EN) 同源同义——没登记时英文会退成「Credential alert」，
    // 而这条说的不是凭据，是账目。
    cred_alert_kind_ledger_recon_diff: {
      zh: '签到积分对账差异',
      en: 'Check-in points reconciliation mismatch',
    },
    // 对账差异的原因兜底（系统告警写台账时只有中文原文，没有结构化原因码）
    cred_alert_reason_ledger_recon_diff: {
      zh: '这一账号的签到得分与当天积分流水对不上，到账号详情核对签到记录与流水',
      en: "This account's check-in points do not match that day's points ledger — open the account to compare the record with the ledger",
    },
    // 原因：code 与后端 credential_watch.reason_code / cred_alert_center 的结构化原因一一对应。
    // 中文只是「后端没给原文时」的兜底（正常走 reason_text），英文是这一句的唯一来源。
    cred_alert_reason_unknown: { zh: '凭据需要处理', en: 'This credential needs attention' },
    // 系统级告警没有结构化原因码（写台账时只给中文原文）：英文兜底不能说「凭据」
    cred_alert_reason_system_unknown: {
      zh: '结论有异常，到「作业」页看详情',
      en: 'The drill reported a problem — open the Jobs page for details',
    },
    // 签到连续失败的原因兜底（同上：台账里只有中文原文，英文按 kind 出这一句）
    cred_alert_reason_checkin_failure_streak: {
      zh: '这一账号连续多天同一根因签到失败，到「签到」页看失败明细',
      en: 'This account has failed check-ins with the same root cause for several days — open the Daily check-in page for the failures',
    },
    no_credential: {
      zh: '账号未设置凭据，需要重新登录或导入凭据',
      en: 'No credential is set for this account — sign in again or import one',
    },
    invalid_credential: {
      zh: '凭据无法解析（格式损坏），需要重新登录或更新凭据',
      en: 'The credential cannot be parsed (damaged format) — sign in again or update it',
    },
    revoked_terminal: {
      zh: '登录态已被服务端吊销（终态，不会自动重试）',
      en: 'The platform revoked this session (terminal; it will not retry automatically)',
    },
    account_status_expired: {
      zh: '账号当前已被标记为登录失效（expired）',
      en: 'This account is marked as signed out (expired)',
    },
    refresh_expired: {
      zh: '续期令牌本身已过期，无法自动换新，必须人工重新登录',
      en: 'The refresh token itself has expired, so it cannot be renewed automatically — you must sign in again',
    },
    recent_no_session: {
      zh: '最近 {hours} 小时内签到返回登录失效（HTTP {http}），之后未更新凭据',
      en: 'A check-in within the last {hours} h returned signed-out (HTTP {http}) and the credential has not been updated since',
    },
    access_expired_renewable: {
      zh: 'accessToken 已过期，但 refreshToken 仍在有效期内，自动续期即可恢复',
      en: 'The access token has expired but the refresh token is still valid — automatic renewal restores it',
    },
    access_expiring_soon_renewable: {
      zh: 'accessToken 将在阈值内到期（剩约 {hours} 小时），可自动续期换新',
      en: 'The access token expires soon (about {hours} h left) and can be renewed automatically',
    },
    refresh_expiring_soon: {
      zh: '续期令牌将在阈值内到期，建议提前续期',
      en: 'The refresh token expires soon (about {hours} h left) — renew it in advance',
    },
    age_due_renewable: {
      zh: '凭据已满 15 天（{days} 天）未换，建议提前续期保持 refreshToken 新鲜',
      en: 'The credential has not been rotated for {days} days — renew it in advance to keep the refresh token fresh',
    },
    liveness_stale: {
      zh: '连续 {days} 天没有一次成功鉴权，令牌本地仍在有效期，疑似已被服务端吊销；请点「测试连接」确认',
      en: 'No successful authentication for {days} days (the last success was {last}); the token still looks valid locally, so the platform may have revoked it — click “Test connection” to confirm',
    },
    liveness_stale_never: {
      zh: '连续 {days} 天没有一次成功鉴权（从来没有成功过），令牌本地仍在有效期，疑似已被服务端吊销；请点「测试连接」确认',
      en: 'No successful authentication for {days} days and never any on record; the token still looks valid locally, so the platform may have revoked it — click “Test connection” to confirm',
    },
    access_expired: {
      zh: '登录凭据已过期（该类型不支持 aiControl 自动续期），需要重新登录或更新凭据',
      en: 'This credential has expired and its type cannot be renewed automatically — sign in again or update it',
    },
    access_expiring_soon: {
      zh: '登录凭据将在 {hours} 小时后过期（不支持自动续期），请提前处理',
      en: 'This credential expires in about {hours} h and cannot be renewed automatically — handle it in advance',
    },
    client_token_expired: {
      zh: '客户端 auth 文件里的令牌已过期 {hours} 小时：客户端下次启动会自动续期；若客户端已退出登录，需本人重登',
      en: 'The token in the client auth file expired {hours} h ago; the client renews it on next start, and if the client is signed out you must sign in again yourself',
    },
    client_snapshot_stale: {
      zh: '库内上次同步值显示令牌已过期 {hours} 小时（读不到客户端 auth 文件，可能只是陈年快照）',
      en: 'The last synced value shows the token expired {hours} h ago (the client auth file is unreadable, so this may be an old snapshot); confirm the client is signed in, then click “Test connection” to sync',
    },
    renew_failed: { zh: '续期已连续失败 {fails} 次', en: 'Renewal has failed {fails} times in a row' },
    renew_failed_retry: {
      zh: '续期已连续失败 {fails} 次，下次自动重试 {retry_at}',
      en: 'Renewal has failed {fails} times in a row; next automatic retry {retry_at}',
    },
    // 剩余时间：与后端的 relative.unknown / expired / hours_left 三个 code 对应
    'relative.unknown': { zh: '到期时间未知', en: 'Expiry time unknown' },
    'relative.expired': { zh: '已过期 {hours} 小时', en: 'expired {hours} h ago' },
    'relative.hours_left': { zh: '还剩 {hours} 小时', en: '{hours} h left' },
  };
  //: 未知 code 的兜底：两种语言各一句，英文侧绝不会因为「没登记」就漏出中文
  const ALERT_FALLBACK = { zh: '凭据需要处理', en: 'This credential needs attention' };

  // 一条告警文案：code + 参数 → 当前语言（或显式给的语言）的整句。
  // language 省略时跟随界面语言；测试在没有 DOM 的环境里也能显式指定 'en' / 'zh'。
  function alertText(code, params, language) {
    const target = language === 'en' || language === 'zh' ? language : lang;
    const entry = Object.prototype.hasOwnProperty.call(ALERT_TEXT, code) ? ALERT_TEXT[code] : null;
    let template = entry ? entry[target] : null;
    if (template && typeof template === 'object') {
      const n = Number(params && params.n);
      template = Number.isFinite(n) && n === 1 ? template.one : template.other;
    }
    const text = typeof template === 'string' && template ? template : ALERT_FALLBACK[target];
    return text.replace(/\{(\w+)\}/g, (all, name) => (params && params[name] != null ? String(params[name]) : ''));
  }
  // 这条 alert code 登记过没有：认不出的 kind 要靠它退回「Credential alert」这句短标签，
  // 而不是 alertText 的兜底长句（那句话是「原因」用的，拿来当标签读起来不通）
  function hasAlertText(code) {
    return Object.prototype.hasOwnProperty.call(ALERT_TEXT, String(code || ''));
  }
  // ---- 签到失败根因（2026-12-29）：八类根因的文案，中英各写一份 ---------------------------
  // 为什么又一张双语表：根因是后端枚举（credential_expired / gateway_5xx / …），面板只拿得到 code。
  // 靠「中文整句 + DOM 层正则翻译」在英文界面会中英混排（凭据告警条踩过：'13 items凭据告警未读'），
  // 所以这里按 code 直接给两种语言的整句；未知 code 走 FAIL_FALLBACK，英文侧不会漏出中文。
  // 中文逐字就是面板上显示的原文；数量词的英文复数用 { one, other } 按参数 n 选。
  const FAIL_TEXT = {
    cfr_title: { zh: '失败根因', en: 'Failure root causes' },
    cfr_sub: {
      zh: '近 N 天没签成的记录按根因归类：先看哪一类最多，再点账号去处理',
      en: 'Failed check-ins over the last N days grouped by root cause: see which one dominates, then open the account',
    },
    cfr_window: { zh: '统计窗口', en: 'Window' },
    cfr_days: { zh: '{n} 天', en: '{n} days' },
    cfr_refresh: { zh: '刷新', en: 'Refresh' },
    cfr_loading: { zh: '正在读取失败根因…', en: 'Loading failure root causes…' },
    cfr_load_failed: { zh: '失败根因读取失败：{reason}', en: 'Failed to load failure root causes: {reason}' },
    cfr_empty: { zh: '这段时间没有失败的签到记录', en: 'No failed check-ins in this period' },
    cfr_total: {
      zh: '{n} 条失败 · 涉及 {m} 个账号',
      en: { one: '{n} failure · {m} account', other: '{n} failures · {m} accounts' },
    },
    cfr_unknown_note: { zh: '其中未识别 {n} 条，不并入任何已知类', en: '{n} unrecognised, never merged into a known cause' },
    cfr_accts: { zh: '{n} 个账号', en: { one: '{n} account', other: '{n} accounts' } },
    // 「最近」与相对时间分两个文本节点：拼成一个节点时 t() 的「昨天 08:01」规则匹配不上，英文界面会漏中文
    cfr_last: { zh: '最近', en: 'last' },
    cfr_samples: { zh: '代表样本', en: 'Sample' },
    cfr_no_sample: { zh: '没有代表样本', en: 'No sample available' },
    cfr_hint: {
      zh: '口径：只数没签成的记录（不含已签 / 等补跑 / 部分完成 / 平台本期无活动）；占比合计 100%，未识别的单独一列、不并进任何已知类；样本里的账号名已打码。',
      en: 'Scope: only failed check-ins (signed, waiting to retry, partial and no-activity records are excluded). Shares add up to 100%; unrecognised records get their own bucket and are never merged; account names in samples are masked.',
    },
    cfr_reason_credential_expired: { zh: '凭据失效', en: 'Credential expired' },
    cfr_reason_gateway_5xx: { zh: '网关 5xx', en: 'Gateway 5xx' },
    cfr_reason_rate_limited: { zh: '限流 / 风控', en: 'Rate limited / risk control' },
    cfr_reason_captcha_required: { zh: '需人工验证', en: 'Human verification needed' },
    cfr_reason_unsupported: { zh: '平台无接口', en: 'No check-in API' },
    cfr_reason_timeout: { zh: '超时', en: 'Timeout' },
    cfr_reason_upstream_error: { zh: '上游异常', en: 'Upstream error' },
    cfr_reason_unknown: { zh: '未识别', en: 'Unrecognised' },
  };
  //: 未知根因码的兜底：两种语言各一句，别把裸 code 丢给用户
  const FAIL_FALLBACK = { zh: '其它失败', en: 'Other failure' };

  // 一条失败根因文案：code + 参数 → 当前语言（或显式给的语言）的整句
  function failText(code, params, language) {
    const target = language === 'en' || language === 'zh' ? language : lang;
    const entry = Object.prototype.hasOwnProperty.call(FAIL_TEXT, code) ? FAIL_TEXT[code] : null;
    let template = entry ? entry[target] : null;
    if (template && typeof template === 'object') {
      const n = Number(params && params.n);
      template = Number.isFinite(n) && n === 1 ? template.one : template.other;
    }
    const text = typeof template === 'string' && template ? template : FAIL_FALLBACK[target];
    return text.replace(/\{(\w+)\}/g, (all, name) => (params && params[name] != null ? String(params[name]) : ''));
  }
  const compiled = new Map();
  // 英文复数（2026-12-29）：字典是 JSON 字面量（test_i18n.py 用 json.loads 读它），写不了函数，
  // 所以用 {{p3:day|days}} 这种占位——「取第 3 个捕获组当数量：等于 1 用单数，其余用复数」。
  // 中文没有复数，「已知 8 天」这类数量词只能靠这条规则选形式，别再写 day(s) 那种占位。
  const PLURAL = /\{\{p(\d+):([^{}|]*)\|([^{}|]*)\}\}/g;
  // 递归翻译的层数上限：整句 → 分句 → 括号里的明细 → 明细里的每一项。体检报告的签到结论正好用到第 3 层
  // （今天/近 N 天两句 → 「（失败 2、等补跑 3）」 → 每一项），所以给到 4 层；再深就停，不会来回套。
  const MAX_DEPTH = 4;

  // 把 {{pN:单数|复数}} 换成对应写法；第 N 组拿到的不是数字（比如匹配到的是账号名）时按复数走
  function fillPlural(template, groups) {
    return template.replace(PLURAL, (all, index, one, other) => {
      const raw = String(groups[index] == null ? '' : groups[index]).replace(/[,\s]/g, '');
      const count = Number(raw);
      return Number.isFinite(count) && count === 1 ? one : other;
    });
  }

  // 一段文字（已 trim）→ 英文；字典里没有就原样返回。depth 防止字典里的样式互相套着匹配时停不下来
  function translate(core, depth) {
    if (!core || !HAS_CJK.test(core)) return core;
    // 精确条目是哈希查表，长句也照查（后端给的长提示常超过 MAX）；MAX 只用来挡住长句上的正则扫描
    if (Object.prototype.hasOwnProperty.call(DICT.exact, core)) return DICT.exact[core];
    if (core.length > MAX) return core;
    for (const [source, replacement, groups] of DICT.pattern) {
      let re = compiled.get(source);
      if (!re) {
        try { re = new RegExp(source); } catch (e) { re = null; }
        compiled.set(source, re);
      }
      if (!re) continue;
      const m = re.exec(core);
      if (!m) continue;
      return fillPlural(replacement, m).replace(/\$(\d+)/g, (all, n) => {
        const part = m[n] == null ? '' : m[n];
        return depth < MAX_DEPTH && groups && groups.includes(+n) ? translate(part, depth + 1) : part;
      });
    }
    // 几段文字用「 · 」接成的整句（运行日志的统计行、带账号名的标题…）：逐段再试一遍，哪段在字典里就换哪段
    const parts = core.split(' · ');
    if (parts.length > 1 && depth < MAX_DEPTH) {
      const out = parts.map(part => translate(part, depth + 1));
      if (out.some((part, i) => part !== parts[i])) return out.join(' · ');
    }
    // 顿号接成的一串列表（步骤名、选项名…）：只有每一段都不含中文（都翻出来了，或者本来就是英文 / 数字）才认，
    // 免得把后端给的长句（「登录失效、被渠道拦截、没填凭据这三种情况…」）里恰好认得的一段翻掉、剩下半句中文
    const items = core.split('、');
    if (items.length > 1 && depth < MAX_DEPTH) {
      const out = items.map(item => translate(item, depth + 1));
      if (out.some((item, i) => item !== items[i]) && out.every(item => !HAS_CJK.test(item))) return out.join(', ');
    }
    return core;
  }

  function t(text) {
    const core = String(text).trim();
    const out = translate(core, 0);
    return out === core ? String(text) : out;
  }

  // 存过的偏好（zh / en）优先；没存过（auto）时浏览器语言以 en 开头就用英文
  function resolveLang(stored, browserLanguage) {
    if (stored === 'zh' || stored === 'en') return stored;
    return String(browserLanguage || '').toLowerCase().indexOf('en') === 0 ? 'en' : 'zh';
  }

  function stored() {
    try { return localStorage.getItem('aic_lang') || 'auto'; } catch (e) { return 'auto'; }
  }

  let lang = 'zh';
  const I18N = window.I18N = {
    t,
    codeText,
    text,
    // 凭据告警条：code + 参数 → 当前语言的整句（英文按 code 出英文，未知 code 走英文兜底）
    alertText,
    hasAlertText,
    // 签到失败根因：同上，中英各一份整句（根因是后端枚举，靠正则翻译会中英混排）
    failText,
    resolveLang,
    stored,
    get lang() { return lang; },
    set(next) {
      try {
        if (next === 'auto') localStorage.removeItem('aic_lang');
        else localStorage.setItem('aic_lang', next);
      } catch (e) {}
      location.reload();
    },
  };
  // 纯函数部分单独挂出来，测试在没有 DOM 的环境里也能跑
  window.AIC_I18N_CORE = { t, translate, resolveLang, codeText, text, alertText, failText };

  if (typeof document === 'undefined') return;

  lang = resolveLang(stored(), navigator.language);

  function translateTextNode(node) {
    const raw = node.nodeValue;
    const core = raw.trim();
    if (!core || core.length > MAX || !HAS_CJK.test(core)) return;
    if (node.parentElement && node.parentElement.closest(SKIP)) return;
    const out = translate(core, 0);
    if (out !== core) node.nodeValue = raw.replace(core, () => out);      // 保留首尾空白
  }

  function translateElement(el) {
    if (!el.getAttribute) return;
    for (const name of ATTRS) {
      const raw = el.getAttribute(name);
      if (!raw) continue;
      const core = raw.trim();
      const out = translate(core, 0);
      if (out !== core) el.setAttribute(name, raw.replace(core, () => out));
    }
  }

  function translateRoot(root) {
    if (lang !== 'en' || !root) return;
    if (root.nodeType === 3) return translateTextNode(root);
    if (root.nodeType !== 1 && root.nodeType !== 9 && root.nodeType !== 11) return;
    if (root.nodeType === 1) translateElement(root);
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
      // 标了不翻译的元素自己还要过一遍属性（分组 / 标签的提示文字），只是不进它的文字内容
      acceptNode(node) { return NodeFilter.FILTER_ACCEPT; },
    });
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (node.nodeType === 1) translateElement(node);
      else translateTextNode(node);
    }
  }

  if (lang === 'en') {
    translateRoot(document.documentElement);
    // 自己改文字 / 属性也会进来：改完已经是英文（不含中文），再查一次字典不会命中，不会循环
    new MutationObserver(records => {
      for (const r of records) {
        if (r.type === 'childList') r.addedNodes.forEach(translateRoot);
        else if (r.type === 'characterData') translateTextNode(r.target);
        else if (r.type === 'attributes') translateElement(r.target);
      }
    }).observe(document.documentElement, {
      childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ATTRS,
    });
    // confirm / prompt 的文字不经过 DOM，在这里翻
    for (const name of ['confirm', 'prompt']) {
      const native = window[name];
      if (typeof native !== 'function') continue;
      window[name] = function (message) { return native.call(window, t(message)); };
    }
  }
})();
