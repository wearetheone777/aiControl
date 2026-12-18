// F79 英文字典（简中 → English）。由 js/i18n.js 在英文界面下使用：页面代码照旧写中文，
// 这里登记英文。exact 是整段文字完全相等的；pattern 是 [正则, 替换, 需要再翻一遍的捕获组号]，
// 按顺序取第一个匹配上的，$1… 是捕获组。新增界面文字后在这里补一行即可，
// backend/tests/test_i18n.py 会检查字典里的中文确实还出现在前端源码里。
// 目前覆盖：登录、导航与顶栏、总览、账号、任务、运行日志；其余页面还是中文，逐步补。
window.AIC_I18N_EN = {
  "exact": {
    "aiControl · AI 签到管理平台": "aiControl · AI check-in manager",
    "AI 签到管理平台": "AI check-in manager",
    "监控": "Monitor",
    "自动化": "Automation",
    "总览": "Overview",
    "账号详情": "Accounts",
    "积分中心": "Points",
    "任务可视化": "Tasks",
    "抽奖面板": "Lottery",
    "API 网关": "API gateway",
    "运行日志": "Run log",
    "客户端账号": "Client accounts",
    "通知与平台": "Notifications & platforms",
    "用户与审计": "Users & audit",
    "搜索": "Search",
    "深色": "Dark",
    "浅色": "Light",
    "服务运行中": "Service running",
    "服务离线": "Service offline",
    "立即签到": "Check in now",
    "过期检查": "Expiry check",
    "全局搜索": "Global search",
    "全局搜索（Ctrl+K）": "Global search (Ctrl+K)",
    "切换浅色 / 深色": "Switch light / dark",
    "退出登录": "Log out",
    "修改密码": "Change password",
    "主导航": "Main navigation",
    "今日签到与积分全景": "Today's check-ins and points at a glance",
    "每个 AI 账号的签到与积分情况": "Check-ins and points of every AI account",
    "流水明细与过期预警": "Points ledger and expiry alerts",
    "自动化任务编排与执行记录": "Task scheduling and run history",
    "百度搭子官方抽奖转盘": "Official Baidu Badazi lottery wheel",
    "账号池的兼容接口、Key 与用量": "Compatible endpoints, keys and usage of the account pools",
    "服务端运行日志（写盘前已脱敏）": "Server run log (redacted before it is written to disk)",
    "把本机客户端一键切到指定账号的登录态": "Switch the local desktop client to a chosen account in one click",
    "通知通道配置与平台支持清单": "Notification channels and platform support",
    "多用户账号、操作审计与全局设置": "Multi-user accounts, audit log and global settings",
    "保存": "Save",
    "取消": "Cancel",
    "关闭": "Close",
    "打开": "Open",
    "复制": "Copy",
    "刷新": "Refresh",
    "停止": "Stop",
    "编辑": "Edit",
    "删除": "Delete",
    "应用": "Apply",
    "设置": "Settings",
    "查看": "View",
    "恢复": "Restore",
    "彻底删除": "Delete permanently",
    "确认导出": "Export",
    "导出 CSV": "Export CSV",
    "立即运行": "Run now",
    "登录": "Log in",
    "签到": "Check in",
    "测试": "Test",
    "明细": "Details",
    "凭据": "Credentials",
    "账号": "Account",
    "任务": "Task",
    "平台": "Platform",
    "分组": "Group",
    "标签": "Tag",
    "密钥": "Key",
    "通知": "Notifications",
    "通知记录": "Notification history",
    "结果": "Result",
    "说明": "Description",
    "动作": "Action",
    "日期": "Date",
    "版本": "Edition",
    "用户名": "Username",
    "密码": "Password",
    "清空": "Clear",
    "全部": "All",
    "积分": " points",
    "项": " items",
    "累计": "Total",
    "连续": "streak",
    "本期": "this period",
    "获得": "Earned",
    "已启用": "Enabled",
    "已停用": "Disabled",
    "启用": "Enable",
    "停用": "Disable",
    "自动": "Auto",
    "受限": "Restricted",
    "登录失效": "Session expired",
    "成功": "Success",
    "已签到": "Checked in",
    "今日未签": "Not checked in today",
    "今日未签到": "Not checked in today",
    "已发送": "Sent",
    "已跳过": "Skipped",
    "待发送": "Pending",
    "部分成功": "Partially done",
    "已完成": "Completed",
    "未完成": "Unfinished",
    "运行中": "Running",
    "无签到活动": "No check-in activity",
    "稍后重试": "Retry later",
    "设备号已用": "Device already used",
    "未实装": "Not built yet",
    "演练": "Dry run",
    "账号受限": "Account restricted",
    "渠道拦截": "Blocked by channel",
    "不支持": "Not supported",
    "无可领": "Nothing to claim",
    "限流": "Rate-limited",
    "限流（可再试）": "Rate-limited (can retry)",
    "待确认": "Unconfirmed",
    "已关闭": "Closed",
    "已删除": "Deleted",
    "已清除": "Cleared",
    "已还原": "Restored",
    "已上移": "Moved up",
    "已下移": "Moved down",
    "已显示": "Shown",
    "已隐藏": "Hidden",
    "内存扫描": "Memory scan",
    "国内版": "CN edition",
    "国际版": "International edition",
    "待实装": "Not built yet",
    "待验证": "Unverified",
    "无签到机制": "No check-in",
    "需浏览器 / GUI": "Needs browser / GUI",
    "需浏览器登录": "Browser login needed",
    "HTTP 接口": "HTTP API",
    "客户端代发": "Sent via client",
    "客户端接管": "Client takeover",
    "界面点击": "UI clicks",
    "浏览器登录": "Browser login",
    "添加账号": "Add account",
    "等待中": "Waiting",
    "签到中": "Checking in",
    "成长中心": "Growth Center",
    "巡检补签": "Retry missed check-ins",
    "领任务奖励": "Claim task rewards",
    "刷新余额": "Refresh balance",
    "抽奖": "Lottery",
    "豆包": "Doubao",
    "百度搭子": "Baidu Badazi",
    "登录 aiControl": "Log in to aiControl",
    "用你的账号登录，继续管理签到平台。": "Log in to keep managing your check-ins.",
    "注册账号": "Sign up",
    "注册并登录": "Sign up and log in",
    "注册后直接登录，账号和数据只属于你自己。": "You are logged in right after signing up; the account and its data are yours alone.",
    "创建管理员": "Create administrator",
    "初始化管理员": "Set up administrator",
    "第一次进入多用户模式，先设置管理员账号。": "This is the first time in multi-user mode — set up the administrator account first.",
    "用户名和密码都要填": "Enter both username and password",
    "两次输入的密码不一致": "The two passwords don't match",
    "操作失败": "Action failed",
    "账号总数": "Accounts",
    "今日签到成功": "Checked in today",
    "今日获得积分": "Points earned today",
    "待处理": "To handle",
    "启用中": "Enabled",
    "流水累计": "Ledger total",
    "一切正常": "All good",
    "一切正常，没有要处理的事": "All good — nothing to handle",
    "任务总数": "Tasks",
    "上次执行": "Last run",
    "尚未运行": "Not run yet",
    "查看任务": "View tasks",
    "近 7 日签到趋势": "Check-in trend, last 7 days",
    "成功次数": "Successful check-ins",
    "近 14 日余额": "Balance, last 14 days",
    "全部账号合计": "All accounts combined",
    "待办": "To do",
    "出问题时才出现": "Appears when something needs attention",
    "即将过期": "Expiring soon",
    "按剩余天数排序": "Sorted by days left",
    "通知设置": "Notification settings",
    "暂无即将过期的积分": "No points expiring soon",
    "去签到": "Check in",
    "首页卡片都已隐藏": "All overview cards are hidden",
    "到「通知与平台 → 外观 → 首页卡片」里可以把它们重新打开。": "You can turn them back on under “Notifications & platforms → Appearance → Overview cards”.",
    "给账号加一个「刷新余额」动作，或在任务里勾上它，就会开始记录每天的真实余额。": "Add a “Refresh balance” action to an account, or tick it in a task, and the real daily balance starts being recorded.",
    "（沿用上次快照）": "(carried over from the previous snapshot)",
    "，其余沿用上一次（图上空心点）": " (the rest carry over the previous one; hollow dots on the chart)",
    "今日获得": "Earned today",
    "余额趋势": "Balance trend",
    "全部分组": "All groups",
    "全部标签": "All tags",
    "全部账号": "All accounts",
    "未分组": "Ungrouped",
    "表格": "Table",
    "卡片": "Cards",
    "勾选账号后可批量操作": "Tick accounts to run bulk actions",
    "批量签到": "Check in (batch)",
    "批量测试": "Test (batch)",
    "批量启用": "Enable (batch)",
    "批量停用": "Disable (batch)",
    "设分组": "Set group",
    "设标签": "Set tags",
    "设置分组": "Set group",
    "设置标签": "Set tags",
    "取消选择": "Clear selection",
    "移入回收站": "Move to Recycle Bin",
    "发现本机账号": "Accounts found on this computer",
    "账号回收站": "Account Recycle Bin",
    "回收站": "Recycle bin",
    "还没有账号，点右上角「添加账号」": "No accounts yet — click “Add account” in the top right",
    "没有匹配的账号": "No matching accounts",
    "账号不存在": "Account not found",
    "账号名称": "Account name",
    "签到记录": "Check-in records",
    "签到天数": "Days checked in",
    "签到前 → 签到后": "Before → after",
    "今日签到": "Today",
    "累计签到": "Total check-ins",
    "获得积分": "Points earned",
    "积分变化": "Points change",
    "最近结果": "Latest result",
    "成功 / 失败": "OK / failed",
    "可恢复": "Recoverable",
    "删除时间": "Deleted",
    "子项": "Item",
    "选择": "Select",
    "关闭窗口": "Close window",
    "再次检查": "Check again",
    "再试一次": "Try again",
    "取消登录": "Cancel login",
    "重新打开登录页": "Reopen login page",
    "登录页已打开": "Login page opened",
    "正在开始…": "Starting…",
    "正在读取余额记录…": "Loading balance history…",
    "通道留证截图": "Channel evidence screenshot",
    "（按平台规则估算）": " (estimated from the platform's rules)",
    "暂时算不出变化。": "The change cannot be computed yet.",
    "有失败": "Some failed",
    "没有启用中的账号": "No enabled accounts",
    "没有启用中的账号，没有可签到的": "No enabled accounts, nothing to check in",
    "连接中断，没有拿到结果": "Connection lost, no result",
    "已取消登录": "Login cancelled",
    "已导入账号": "Account imported",
    "已用本机登录态更新凭据": "Credentials updated from the local session",
    "登录链接已复制": "Login link copied",
    "先勾选账号": "Select accounts first",
    "先勾选要导入的登录态": "Select the sessions to import first",
    "凭据必须是 JSON 对象": "Credentials must be a JSON object",
    "平台没有上报连续天数，这是本机按签到记录数出来的": "The platform doesn't report streak days; this is counted locally from check-in records",
    "逐个账号签到，账号之间按「错峰」设置等待": "Accounts are checked in one by one, waiting in between as set under “Stagger”",
    "凭据在本机加密保存，不会回显。": "Credentials are encrypted on this machine and never shown again.",
    "凭据（JSON，可选；已实装的平台之外只用于演示）": "Credentials (JSON, optional; only used for demos on platforms without real support)",
    "分组（可选）": "Group (optional)",
    "标签（可选，逗号分隔）": "Tags (optional, comma-separated)",
    "删除的账号保留 30 天，到期后自动彻底删除。恢复会回到删除前的状态；彻底删除会连带签到记录与积分流水，不可恢复。": "Deleted accounts stay here for 30 days and are then removed permanently. Restoring brings an account back to its previous state; deleting permanently also removes its check-in records and points ledger entries — this cannot be undone.",
    "只读取这台电脑上已登录客户端的登录态，不改动客户端文件；已导入过的凭据会自动跳过。": "Only reads the saved sessions of clients logged in on this computer and never changes client files; credentials that were already imported are skipped.",
    "读取这台电脑上已登录客户端的登录态（只读，不改客户端文件）": "Read saved sessions of clients logged in on this computer (read-only, client files are not changed)",
    "登录链接（浏览器没有自动打开时，复制到浏览器里打开）": "Login link (if the browser didn't open by itself, copy it into the browser)",
    "窗口保持打开，登录好之后点下面的「再次检查」；不想再用了就点「关闭窗口」。": "Keep this window open and click “Check again” below once you have logged in; click “Close window” to give up.",
    "自定义平台：按面板里配置的请求模板发请求，改了模板下次签到就生效": "Custom platform: requests follow the template configured in the panel; a changed template applies from the next check-in",
    "请先填写设备号：浏览器登录不会注册设备，要用装过 Trae 客户端的机器上的那个号": "Enter the device ID first: browser login doesn't register a device, so use the one from a machine that had the Trae client installed",
    "请先粘贴回调链接": "Paste the callback link first",
    "请填写凭据，或用「从本机客户端导入」": "Enter credentials, or use “Import from the local client”",
    "请填写账号名称": "Enter an account name",
    "请按 Ctrl+C 复制选中的链接": "Press Ctrl+C to copy the selected link",
    "这个平台没有签到机制，添加后不会产生签到记录": "This platform has no check-in, so the account will have no check-in records",
    "这个平台还没有实装真实签到，签到时会如实显示\"未实装\"": "Real check-in isn't built for this platform yet; a check-in will honestly report “Not built yet”",
    "这个账号还没有余额快照：跑一次「刷新余额」或签到后就会记录每天的真实余额。": "This account has no balance snapshots yet: run “Refresh balance” or check in once and the real daily balance starts being recorded.",
    "这次登录已经结束，请重新点「浏览器登录」": "This login has ended — click “Browser login” again",
    "这台设备不支持": "Not supported on this device",
    "至少要留一个凭据字段": "Keep at least one credential field",
    "当前积分": "Points",
    "当前积分（平台实时）": "Points (live from the platform)",
    "已保存的凭据不会回显：在下面重新填写。": "Saved credentials are never shown again: enter them again below.",
    "已保存的凭据不会回显：在下面重新填写，或者用浏览器登录 / 本机客户端导入覆盖。": "Saved credentials are never shown again: enter them again below, or overwrite them via browser login / import from the local client.",
    "已保存的凭据不会回显：在下面重新填写，或者用浏览器登录覆盖。": "Saved credentials are never shown again: enter them again below, or overwrite them via browser login.",
    "版本：国内版": "Edition: CN",
    "版本：国际版": "Edition: International",
    "签到通道": "Check-in channel",
    "保存通道": "Save channel",
    "保存并测试": "Save & test",
    "查询": "Query",
    "执行": "Run",
    "截图": "Screenshot",
    "新建任务": "New task",
    "编辑任务": "Edit task",
    "从模板新建任务": "New task from template",
    "从模板新建": "New from template",
    "任务名称": "Task name",
    "任务不存在": "Task not found",
    "任务已保存": "Task saved",
    "任务已创建": "Task created",
    "任务已删除": "Task deleted",
    "已取消补跑": "Retry cancelled",
    "补跑": "retry",
    "补跑 · 取消": "retry · cancel",
    "上次运行": "Last run",
    "下次运行": "Next run",
    "自动化任务": "Automated tasks",
    "账号范围": "Account scope",
    "账号范围与动作": "Account scope and actions",
    "全部启用中的账号": "All enabled accounts",
    "全部完成": "All done",
    "运行时间": "Schedule",
    "运行时间（cron，五段：分 时 日 月 周）": "Schedule (cron, five fields: min hour day month weekday)",
    "启用这个任务": "Enable this task",
    "当天截止": "Daily cutoff",
    "没做完时自动补跑": "Retry automatically when unfinished",
    "每隔多久补跑一次（分钟）": "Retry interval (minutes)",
    "调度器未启动": "Scheduler not running",
    "日志": "Log",
    "任务执行日志": "Task run log",
    "导出日志 CSV": "Export log CSV",
    "暂无执行日志": "No run log yet",
    "无需处理": "Nothing to do",
    "按设置": "Use settings",
    "按模板默认范围": "Template default",
    "只查不做": "Check only",
    "只查未做": "Checked, not done",
    "自动执行": "Run automatically",
    "各动作的平台不同（保持原样）": "Platforms differ per action (left as is)",
    "至少勾选一个动作": "Pick at least one action",
    "请填写任务名称": "Enter a task name",
    "补跑间隔要填 1–720 之间的分钟数，多个用逗号分隔": "Retry intervals must be minutes between 1 and 720, separated by commas",
    "要有 5 段：分 时 日 月 周，例如 0 8 * * *": "Use 5 fields: min hour day month weekday, e.g. 0 8 * * *",
    "只在模板指定的账号范围上生效；「过期检查」对全部账号生效，不受影响。建好后随时可以编辑。": "Only applies to the account scope given by the template; “Expiry check” applies to all accounts regardless. You can edit it any time after creation.",
    "成长中心子项：留「按设置」就用「通知与平台」里的开关；这里只能把子项关掉或降成只查，不能把只查不做的改成自动。": "Growth Center items: leave “Use settings” to follow the switches under “Notifications & platforms”; here an item can only be turned off or reduced to check-only, never upgraded from check-only to automatic.",
    "被限流、网络不通、服务端异常的项目按上面的间隔各补跑一次，只补当天还没有结论的账号和动作。需要人处理的（登录失效、账号受限、渠道拦截）不补跑。": "Items that were rate-limited, hit network errors or server errors are retried once at each interval above, only for accounts and actions still unresolved today. Things that need a person (expired session, restricted account, blocked by channel) are not retried.",
    "从内置模板一键创建": "Create from a built-in template in one click",
    "例如：早间签到": "e.g. Morning check-in",
    "取消这次补跑": "Cancel this retry",
    "被限流、网络不通的项目按这个间隔自动补跑": "Items that were rate-limited or hit network errors are retried at these intervals",
    "错误": "Errors",
    "警告": "Warning",
    "严重": "Critical",
    "信息": "Info",
    "全部时间": "All time",
    "最近 1 小时": "Last hour",
    "最近 24 小时": "Last 24 hours",
    "最近 7 天": "Last 7 days",
    "自动刷新": "Auto-refresh",
    "再点一次确认清空": "Click again to confirm clearing",
    "运行日志已清空": "Run log cleared",
    "没有符合条件的日志": "No log entries match",
    "还没有日志：接口异常、调度器或网关报错时会记在这里": "No log entries yet — API errors and scheduler or gateway errors will be recorded here",
    "进程刚启动或日志刚清空，显示的是日志文件回读": "The process just started or the log was just cleared; this was read back from the log file",
    "写盘前已脱敏：令牌、密钥、密码一律记成 ***": "Redacted before writing to disk: tokens, keys and passwords are always logged as ***",
    "搜来源 / 内容": "Search source / message",
    "时间范围": "Time range",
    "每 5 秒刷新一次列表": "The list refreshes every 5 seconds",
    "清空内存缓冲、日志文件和轮转备份": "Clear the in-memory buffer, the log file and rotated backups",
    "打开目录": "Open folder",
    "把当前列表里的日志复制成纯文本": "Copy the logs currently listed as plain text",
    "在文件管理器里打开日志所在的文件夹": "Open the log folder in your file manager",
    "没有可复制的日志": "Nothing to copy",
    "浏览器不允许复制，请在列表里手动选中复制": "The browser blocked copying — select the lines in the list and copy them manually",
    "已打开日志目录": "Log folder opened",
    "日志文件": "Log file",
    "Ctrl / ⌘ + K 随时呼出": "Press Ctrl / ⌘ + K any time",
    "↑ ↓ 选择 · Enter 打开 · Esc 关闭": "↑ ↓ to choose · Enter to open · Esc to close",
    "公开模型 → 池 / 上游模型": "Public model → pool / upstream model",
    "网关设置": "Gateway settings",
    "请求模板与字段定义": "Request template and field definitions",
    "模型路由": "Model routes",
    "网关 Key": "Gateway keys",
    "自定义平台": "Custom platforms",
    "Key 已启用": "Key enabled",
    "Key 已禁用": "Key disabled",
    "X / Y 是 0 到 1 之间的比例": "X / Y are ratios between 0 and 1",
    "任务运行日志已导出": "Task run log exported",
    "保留份数要在 1–60 之间": "Keep between 1 and 60 backups",
    "先刷新并选中一个窗口": "Refresh and select a window first",
    "先勾选要分组的账号": "Select the accounts to group first",
    "先勾选要删除的账号": "Select the accounts to delete first",
    "先勾选要设标签的账号": "Select the accounts to tag first",
    "先填备份口令": "Enter the backup passphrase first",
    "先选一个备份文件": "Choose a backup file first",
    "分组名（留空 = 移出分组）": "Group name (leave empty to remove from the group)",
    "外观已更新": "Appearance updated",
    "导出参数已失效，请重新点导出": "Export parameters have expired — click Export again",
    "导出预览": "Export preview",
    "已关闭定时自动备份": "Scheduled automatic backup turned off",
    "成长中心设置已保存": "Growth Center settings saved",
    "搜索失败：": "Search failed: ",
    "标签（逗号分隔，留空 = 清空标签）": "Tags (comma-separated; leave empty to clear)",
    "没有匹配的窗口": "No matching window",
    "流水已导出": "Ledger exported",
    "签到记录已导出": "Check-in records exported",
    "账号清单已导出": "Account list exported",
    "网关请求": "Gateway requests",
    "请求日志已导出：当前筛选最多 1000 条，不含凭据": "Request log exported: up to 1000 rows for the current filter, no credentials",
    "通知设置已保存": "Notification settings saved",
    "清理过期数据？会彻底删除回收站超期账号、7 天前截图、90 天前网关用量和超出的自动备份，不能恢复。": "Clean up expired data? This permanently deletes accounts past their Recycle Bin period, screenshots older than 7 days, gateway usage older than 90 days and surplus automatic backups. It cannot be undone.",
    "清空回收站？里面的账号及其签到记录、积分流水会全部彻底删除，不能恢复。": "Empty the Recycle Bin? The accounts in it, together with their check-in records and points ledger entries, will be deleted permanently. This cannot be undone.",
    "覆盖还原会先清空本机的账号、通知设置与自定义平台，确定继续？": "A replace-restore first clears the accounts, notification settings and custom platforms on this machine. Continue?",
    "输入关键词：账号名 / @用户名 / 平台 / 分组 / 标签 / 任务 / 通知 / 网关模型或错误码 / 任务日志": "Type a keyword: account / @username / platform / group / tag / task / notification / gateway model or error code / task log",
    "搜索账号 / @用户名 / 任务 / 通知 / 网关请求 / 任务日志…": "Search accounts / @usernames / tasks / notifications / gateway requests / task logs…",
    "搜索账号 / 平台 / 标签…": "Search accounts / platforms / tags…",
    "搜索账号": "Search accounts",
    "全局搜索关键词": "Global search keyword",
    "工作号": "work account",
    "主力, 常用": "primary, paid",
    "例如：主号、工作号": "e.g. main, work",
    "例如：主力, 付费": "e.g. primary, paid",
    "例如：工作号": "e.g. work account",
    "按分组筛选": "Filter by group",
    "按标签筛选": "Filter by tag",
    "账号列表视图": "Account list view",
    "点击后的窗口截图": "Screenshot of the window after clicking",
    "签到时的界面截图": "Screenshot of the UI at check-in time",
    "这次动作经的通道": "Channel used for this action",
    "登录链接": "Login link",
    "删除的账号在这里恢复或彻底删除": "Restore accounts here or delete them permanently",
    "外观": "Appearance",
    "语言 / Language": "Language / 语言",
    "界面语言：默认跟随浏览器，只存在这台设备": "UI language: follows the browser by default; stored on this device only",
    "主题色 / 界面密度 / 字体大小 · 只存在这台设备的浏览器里，点一下立即生效": "Accent color / density / font size · stored only in this device's browser, applied immediately",
    "主题色": "Accent color",
    "浅色 / 深色主题各有适配": "Both the light and dark themes are adapted",
    "默认蓝": "Indigo",
    "翡翠绿": "Emerald",
    "琥珀橙": "Amber",
    "玫红": "Rose",
    "紫罗兰": "Violet",
    "界面密度": "Density",
    "舒适": "Comfortable",
    "紧凑": "Compact",
    "小": "Small",
    "标准": "Normal",
    "大": "Large",
    "按时间先后": "Newest first",
    "紧凑会压缩内容间距、卡片内边距与表格行高": "Compact tightens spacing, card padding and row height",
    "字体大小": "Font size",
    "整页等比缩放（小 94% / 标准 / 大 108%）": "Scales the whole page (small 94% / normal / large 108%)",
    "首页卡片": "Overview cards",
    "点一下显示 / 隐藏总览页的对应卡片，箭头调整先后（只存在这台设备）": "Click to show / hide the matching card on the overview page; the arrows change the order (stored on this device only)",
    "显示顺序（从上到下）": "Display order (top to bottom)",
    "指标卡": "Stats",
    "签到趋势": "Check-in trend",
    "任务条": "Task strip",
    "上移": "Move up",
    "下移": "Move down",
    "已签": "Checked in",
    "令牌失效": "Session expired",
    "服务启动": "Service started",
    "服务停止": "Service stopped",
    "还没配置通知渠道": "No notification channel configured",
    "告警和日报现在只留在面板里，发不出去": "Alerts and the daily report stay in the panel for now and can't be sent",
    "停用任务": "Disable task",
    "启用任务": "Enable task",
    "任务 · 立即执行": "Task · Run now",
    "逐个账号、逐个动作执行，出一条结果显示一条；账号之间按「错峰」设置等待": "Runs account by account and action by action, showing each result as it arrives; waits between accounts as set under “Stagger”",
    "执行中": "Running",
    "未执行": "Not run",
    "结果未收到，见执行日志": "Result not received — see the run log",
    "已有结论，未重复执行": "Settled earlier today, not run again",
    "部分完成": "Partially done",
    "待补跑": "To retry",
    "今天不再补跑": "No more retries today",
    "失败": "Failed",
    "执行日志": "Run log",
    "任务执行": "Task run",
    "任务正在运行，等上一次跑完再试": "The task is still running — wait for it to finish",
    "从 HAR 文件猜一份": "Draft one from a HAR file",
    "选择 HAR 文件": "Choose HAR file",
    "在浏览器开发者工具的「网络」面板里操作一遍签到，右键「另存为 HAR」，再选进来：按地址认出签到 / 查余额的接口，把凭据换成占位符，填好下面的表单——过目改完再保存。文件只在本地解析，不会保存。": "Check in once in your browser with DevTools' Network panel open, right-click → \"Save all as HAR\", then pick that file here: the sign-in and balance endpoints are picked out by their URLs and credentials become placeholders, filling in the form below — review, adjust, then save. The file is parsed locally and is never stored.",
    "发放积分": "Points grant",
    "活动奖励": "Event bonus",
    "订阅": "Subscription",
    "每日签到": "Daily check-in",
    "每日登录赠送": "Daily login bonus",
    "成长计划奖励": "Growth plan bonus",
    "奖励": "Reward",
    "免费发放": "Free grant",
    "浏览器": "Browser",
    "今日已签到": "Checked in today",
    "无活动": "No activity",
    "签到失败": "Check-in failed",
    "冷却中": "Cooling down",
    "通道拦截": "Blocked by channel",
    "未知错误": "Unknown error",
    "模型调用消耗": "Model call usage",
    "消耗": "Spent",
    "查询失败": "Query failed",
    "积分包": "Points packages",
    "到期日": "Expiry date",
    "类型": "Type",
    "剩余": "Remaining",
    "总额": "Total",
    "已用": "Used",
    "状态": "Status",
    "没有未用完的积分包": "No unused points packages",
    "消耗记录": "Usage records",
    "时间": "Time",
    "变动": "Change",
    "这段时间没有消耗记录": "No usage records in this period",
    "发放记录": "Grant records",
    "来源": "Source",
    "这段时间没有发放记录": "No grants in this period",
    "可用积分": "Available points",
    "总积分 / 已用": "Total / used",
    "订阅账号": "Subscribed account",
    "平台口径": "As reported by the platform",
    "未用完积分包": "Packages still in use",
    "平台发放记录": "Grants from the platform",
    "平台实时": "Live (platform)",
    "本地快照": "Local snapshot",
    "本地记账": "Local ledger",
    "暂无记录": "No records yet",
    "用户名未获取": "Username not available",
    "不可用": "Unavailable",
    "仅本地记录": "Local records only",
    "平台真实数据": "Live platform data",
    "平台读取失败": "Platform read failed",
    "这个平台暂未提供平台真实积分明细，下面显示本地记录。": "This platform doesn't offer a real points breakdown yet; local records are shown below.",
    "改名": "Rename",
    "签到明细": "Check-in details",
    "用户名：": "Username: ",
    "未获取": "Not available",
    "当前通道：": "Current channel: ",
    "平台状态：": "Platform status: ",
    "最近成功：": "Last success: ",
    "平台真实积分": "Real points (platform)",
    "来自平台接口 · 实时": "From the platform API · live",
    "该平台暂未提供平台明细接口": "This platform doesn't offer a points detail API yet",
    "本地记录概览": "Local records at a glance",
    "本地已知余额": "Locally known balance",
    "平台快照": "Platform snapshot",
    "本地流水推算": "Derived from the local ledger",
    "本期累计": "This period",
    "连续签到": "Streak",
    "本机按签到记录数": "Counted locally from check-in records",
    "平台上报": "Reported by the platform",
    "还没有真实账号的积分数据：添加账号或跑一次「刷新余额」后会出现在这里": "No points data from real accounts yet: add an account or run “Refresh balance” once and it shows up here",
    "只看这个平台的账号": "Show only this platform's accounts",
    "还没有积分流水": "No points ledger entries yet",
    "按本地记账流水，不是平台逐笔流水": "Based on the local ledger, not the platform's per-transaction records",
    "未来 60 天没有会过期的积分": "No points expiring in the next 60 days",
    "从今天起 60 天，格子里是几号": "The next 60 days from today; each cell is a day of the month",
    "7 天内": "Within 7 days",
    "8–30 天": "8–30 days",
    "31–60 天": "31–60 days",
    "悬停看当天有哪些账号的积分过期": "Hover to see whose points expire that day",
    "全部通道": "All channels",
    "过期": "Expiry",
    "调整": "Adjustment",
    "签到奖励": "Check-in reward",
    "平台没报过期日，按该平台公开的积分时效规则估算": "The platform reports no expiry date; estimated from the platform's published points validity rule",
    "估算": "Estimated",
    "已提醒": "Reminded",
    "未提醒": "Not reminded",
    "本地记账流水": "Local ledger",
    "30 天内将过期": "Expiring within 30 days",
    "7 天内将过期": "Expiring within 7 days",
    "已发送提醒": "Alerts sent",
    "同一笔积分只提醒一次": "Each points entry is alerted only once",
    "分平台概览": "By platform",
    "点卡片只看该平台的账号": "Click a card to show only that platform's accounts",
    "本地记账流水的获得与消耗": "Gains and spending from the local ledger",
    "到期日历 · 未来 60 天": "Expiry calendar · next 60 days",
    "颜色越深将过期的积分越多": "Darker cells mean more points expiring",
    "红 ≤ 7 天，橙 ≤ 30 天": "red ≤ 7 days, orange ≤ 30 days",
    "平台通道": "Platform channels",
    "切换通道筛选账号": "Switch channel to filter accounts",
    "账号列表": "Accounts",
    "搜索账号名称 / 平台 / #ID…": "Search account name / platform / #ID…",
    "还没有真实账号：先在「账号详情」页添加或从本机客户端导入": "No real accounts yet: add one on the “Accounts” page or import from the local client",
    "签到 / 抽奖 / 余额校准的本地记录（不是平台逐笔流水）": "Local records of check-ins / lotteries / balance adjustments (not the platform's per-transaction records)",
    "余额": "Balance",
    "暂无流水": "No ledger entries yet",
    "过期清单（全部账号）": "Expiry list (all accounts)",
    "红色 ≤ 7 天": "Red ≤ 7 days",
    "橙色 ≤ 30 天": "Orange ≤ 30 days",
    "导出签到记录 CSV": "Export check-in records CSV",
    "过期日": "Expiry",
    "暂无过期积分": "No expiring points",
    "修改账号名称": "Rename account",
    "账号名称（用于区分多个账号，最长 40 字）": "Account name (tells accounts apart, up to 40 characters)",
    "账号名称不能为空": "Account name can't be empty",
    "账号名称已修改": "Account name changed",
    "把账号池的额度以 OpenAI / Anthropic / Codex 兼容协议给本机其他工具用": "Expose the account pool's quota to other tools on this computer through OpenAI / Anthropic / Codex compatible protocols",
    "已开启": "On",
    "开启网关": "Enable gateway",
    "关闭时 /gateway 一律回 404，账号不会被外部工具消耗": "While off, /gateway always returns 404 and accounts can't be used up by external tools",
    "工具里填这个，模型名可写": "Enter this in the tool; write the model as",
    "池/模型": "pool/model",
    "指定走哪个池": "to pick a pool",
    "监听": "Listening on",
    "仅本机": "This computer only",
    "非环回": "Non-loopback",
    "只有这台电脑能连": "Only this computer can connect",
    "还没建 Key，开启后任何人都能连——先建 Key": "No key yet — once on, anyone can connect. Create a key first",
    "已建 Key，请确认每个 Key 的配额": "Keys exist — check each key's quota",
    "已接入池": "Registered pools",
    "无": "None",
    "出站请求头每行写成「Name: value」": "Write each outbound header on its own line as “Name: value”",
    "已加上禁止训练头（X-Private-Data）": "No-training header added (X-Private-Data)",
    "调度设置": "Routing settings",
    "选号策略、保留阈值、换号上限与会话粘连": "Account selection strategy, reserve threshold, switch limit and session stickiness",
    "选号策略": "Selection strategy",
    "国内 / 国际合池": "Mainland / international pooling",
    "同一平台国内版与国际版账号怎么进池：合并 / 国内优先 / 只走国内": "How mainland and international accounts of one platform share a pool: merged / mainland first / mainland only",
    "余额保留阈值": "Balance reserve threshold",
    "低于这个余额的账号不参与网关": "Accounts below this balance are left out of the gateway",
    "单账号并发": "Per-account concurrency",
    "同一个账号同时跑几个请求": "How many requests one account runs at the same time",
    "每请求最多换号": "Max account switches per request",
    "首字发出后不再换号": "No switching once the first token has been sent",
    "会话粘连（分钟）": "Session stickiness (minutes)",
    "同一会话在这段时间内固定用同一个账号": "The same session sticks to the same account for this long",
    "SSE 空闲（秒）": "SSE idle (seconds)",
    "上游安静多久发一次 keep-alive 注释帧": "How long the upstream stays quiet before a keep-alive comment frame is sent",
    "上游超时（秒）": "Upstream timeout (seconds)",
    "整个请求的等待上限": "Upper limit on waiting for the whole request",
    "冷却测活间隔（分钟）": "Cooldown probe interval (minutes)",
    "每这么久对冷却中的账号只读探测一次，恢复了提前放回池子；0 = 关闭": "Every this long, accounts in cooldown get one read-only probe and return to the pool early once they've recovered; 0 = off",
    "池顺序": "Pool order",
    "跨池顺序（逗号分隔，靠前的先用）": "Cross-pool order (comma-separated, earlier first)",
    "来源 IP 白名单": "Source IP allowlist",
    "留空表示允许所有来源；填 IP 或 CIDR（逗号分隔，如 192.168.1.0/24），只放行列表里的来源": "Leave empty to allow every origin; enter IPs or CIDRs (comma-separated, e.g. 192.168.1.0/24) to let only listed origins through",
    "网关来源 IP 白名单": "Gateway source IP allowlist",
    "留空不限，例如 127.0.0.1, 192.168.1.0/24": "Empty = no restriction, e.g. 127.0.0.1, 192.168.1.0/24",
    "自定义出站请求头": "Custom outbound headers",
    "随每个上游请求额外带上的 HTTP 头；上游适配器已经设置的同名头不会被覆盖": "Extra HTTP headers sent with every upstream request; headers of the same name already set by the upstream adapter are not overridden",
    "出站请求头（一行一个「Name: value」，也可以写 JSON 对象；典型用法是 X-Private-Data 这类\"不要拿我的对话去训练\"的隐私头）": "Outbound headers (one “Name: value” per line; a JSON object works too; a typical use is privacy headers such as X-Private-Data, “don't train on my conversations”)",
    "加上禁止训练头": "Add no-training header",
    "把公开模型名指到某个池并（可选）改写上游模型名；优先于跨池顺序，也列在 /v1/models": "Point a public model name at a pool and (optionally) rewrite the upstream model name; takes precedence over the cross-pool order and is listed in /v1/models",
    "公开模型名": "Public model name",
    "池，如 workbuddy": "Pool, e.g. workbuddy",
    "上游模型名（可空）": "Upstream model name (optional)",
    "改完点保存；下一批请求就按新设置选号。": "Click Save when done; the next batch of requests picks accounts by the new settings.",
    "加一条路由": "Add a route",
    "保存网关设置": "Save gateway settings",
    "可用": "Available",
    "冷却": "Cooldown",
    "没有正在冷却的账号。": "No accounts are cooling down.",
    "账号池": "Account pools",
    "池": "Pool",
    "可用 / 总数": "Available / total",
    "还没有接入的池": "No pools registered yet",
    "正在冷却": "Cooling down",
    "忙碌": "Busy",
    "余额不足": "Low balance",
    "缺凭据": "No credentials",
    "手动清除冷却与熔断计数": "Clear the cooldown and circuit-breaker count by hand",
    "解除冷却": "Lift cooldown",
    "只读探测一次登录态，通过就放回账号池": "Probe the login state once (read-only); put back in the pool if it passes",
    "测活": "Probe",
    "账号池健康": "Pool health",
    "网关池里的全部账号": "All accounts in gateway pools",
    "现在能被选中": "Can be picked right now",
    "并发": "Concurrency",
    "7 日成功率": "7-day success rate",
    "最近失败": "Last failure",
    "操作": "Actions",
    "网关池里还没有账号": "No accounts in gateway pools yet",
    "主 Key": "Master key",
    "已禁用": "Disabled",
    "已过期": "Expired",
    "不限请求数": "No daily limit",
    "不限总量": "No total limit",
    "从未": "never",
    "禁用": "Disable",
    "与面板令牌分开；调用方带 Authorization: Bearer <Key>": "Separate from the panel token; callers send Authorization: Bearer <Key>",
    "生成 Key": "Generate key",
    "还没有 Key：只监听本机时可以不建，工具直接连就行": "No key yet: when listening on this computer only you don't need one — tools can connect directly",
    "次数": "Calls",
    "入词": "Input tokens",
    "出词": "Output tokens",
    "未记账号": "Account not recorded",
    "还没有请求": "No requests yet",
    "用量": "Usage",
    "请求": "Requests",
    "按池": "By pool",
    "按模型": "By model",
    "按账号": "By account",
    "按 Key": "By key",
    "每日": "Daily",
    "请求数": "Requests",
    "出词 tokens": "Output tokens",
    "流式": "streaming",
    "非流式": "non-streaming",
    "本机": "Local",
    "请求日志": "Request log",
    "最新在前": "Newest first",
    "按当前筛选导出（最多 1000 条，不含凭据）": "Export the current filter (up to 1000 rows, no credentials)",
    "今天": "Today",
    "按池筛选": "Filter by pool",
    "全部池": "All pools",
    "搜模型 / 错误码 / 错误信息": "Search model / error code / error message",
    "池 / 模型": "Pool / model",
    "协议": "Protocol",
    "耗时": "Time",
    "入 / 出 tokens": "In / out tokens",
    "速率": "Rate",
    "没有符合条件的请求": "No requests match the filter",
    "速率按首字之后的解码时间算（没有 TTFT 记录时按总耗时算）。": "The rate is computed over decoding time after the first token (over the total time when no TTFT was recorded).",
    "上一页": "Previous",
    "下一页": "Next",
    "次请求": "requests",
    "生成网关 Key": "Generate gateway key",
    "名称": "Name",
    "例如：本机 Claude Code": "e.g. Local Claude Code",
    "子 Key（可限配额与账号）": "Sub key (quota and accounts can be limited)",
    "主 Key（不限）": "Master key (unlimited)",
    "每天请求数": "Daily request limit",
    "0 表示不限": "0 means unlimited",
    "总请求上限": "Total request limit",
    "到期时间（可选）": "Expiry (optional)",
    "留空表示永不过期": "Leave empty for no expiry",
    "限定账号（留空表示全部）": "Accounts allowed (leave empty for all)",
    "账号 ID，逗号分隔": "Account IDs, comma-separated",
    "限定模型（留空表示全部，逗号分隔，支持 * 通配）": "Models allowed (leave empty for all; comma-separated; * wildcard supported)",
    "限定池（不选表示全部池）": "Pools (leave unchecked for all pools)",
    "生成后只显示这一次。": "It is shown only this once, after generation.",
    "生成": "Generate",
    "未命名": "Untitled",
    "Key 已生成": "Key generated",
    "把它填到工具的 API Key 里，Base URL 用网关地址。关掉这个窗口就再也看不到完整 Key 了。": "Enter it as the tool's API key, with the gateway address as the Base URL. Once this window is closed the full key can't be shown again.",
    "我已保存": "I've saved it",
    "网关设置已保存": "Gateway settings saved",
    "最早过期优先": "Earliest expiry first",
    "余额最多优先": "Highest balance first",
    "轮询": "Round robin",
    "加权随机（余额 × 成功率）": "Weighted random (balance × success rate)",
    "P2C（成功率 / 延迟二选一）": "P2C (pick of two by success rate / latency)",
    "国内国际混在一个池": "Mainland and international in one pool",
    "先用国内，国内都不可用才用国际": "Mainland first; international only when no mainland account is available",
    "不混池，只走国内": "Separate pools, mainland only",
    "例如 wb-pro, workbuddy/*": "e.g. wb-pro, workbuddy/*"
  },
  "pattern": [
    [
      "^已按 HAR 填好表单：认出 (\\d+) 个凭据字段，请核对后保存$",
      "Form filled in from the HAR: $1 credential field(s) found — check it, then save"
    ],
    [
      "^HAR 文件太大了（超过 64 MB）：(.+)$",
      "HAR file is too large (over 64 MB): $1",
      [
        1
      ]
    ],
    [
      "^HAR 文件不是合法的 JSON：(.+)$",
      "The HAR file is not valid JSON: $1",
      [
        1
      ]
    ],
    [
      "^(.+?)：完成 (\\d+)/(\\d+)$",
      "$1: $2 of $3 done",
      [
        1
      ]
    ],
    [
      "^(立即签到|批量签到)：成功 (.+?) / (.+)$",
      "$1: $2 of $3 succeeded",
      [
        1
      ]
    ],
    [
      "^目录 (.+)$",
      "Folder $1"
    ],
    [
      "^已复制 (\\d+) 条日志$",
      "Copied $1 log lines"
    ],
    [
      "^(已上移|已下移|已显示|已隐藏|已清除)：(.+)$",
      "$1: $2",
      [
        1
      ]
    ],
    [
      "^搜索失败：(.+)$",
      "Search failed: $1"
    ],
    [
      "^（最多显示 (\\d+) 条）$",
      "(showing up to $1)"
    ],
    [
      "^，(.+?) 分钟后可再试$",
      ", retry in $1 min"
    ],
    [
      "^找到 (\\d+) 个窗口$",
      "$1 windows found"
    ],
    [
      "^没有找到和「(.+)」匹配的账号、任务、通知或日志$",
      "Nothing matches “$1” among accounts, tasks, notifications or logs"
    ],
    [
      "^删除自定义平台「(.+)」？该平台的账号要先删掉。$",
      "Delete custom platform “$1”? Delete its accounts first."
    ],
    [
      "^把选中的 (\\d+) 个账号移入回收站？回收站保留 30 天，期间可恢复；到期后自动彻底删除。$",
      "Move $1 selected accounts to the Recycle Bin? They stay there for 30 days and can be restored; after that they are deleted permanently."
    ],
    [
      "^彻底删除「(.+)」？签到记录与积分流水会一起删除，不能恢复。$",
      "Permanently delete “$1”? Its check-in records and points ledger entries go with it. This cannot be undone."
    ],
    [
      "^已开启：每天 (.+?) 自动备份，保留 (\\d+) 份$",
      "On: automatic backup daily at $1, keeping $2 copies"
    ],
    [
      "^用自动备份 (.+?) 覆盖还原？当前的账号、设置与自定义平台会被替换。$",
      "Restore from the automatic backup $1 and overwrite? Current accounts, settings and custom platforms will be replaced."
    ],
    [
      "^删除网关 Key「(.+)」？正在用它的工具会立刻连不上。$",
      "Delete gateway key “$1”? Tools using it will lose access immediately."
    ],
    [
      "^解除「(.+)」的冷却，立即放回账号池？如果平台仍在限流或账号确实有问题，下一次请求会再触发冷却与告警。$",
      "Lift the cooldown on “$1” and put it back in the pool now? If the platform is still rate-limiting or the account really has a problem, the next request will trigger the cooldown and alert again."
    ],
    [
      "^为「(.+)」设置新密码（至少 8 位）：$",
      "Set a new password for “$1” (at least 8 characters):"
    ],
    [
      "^获取 WorkBuddy 密钥（(.+?)）：会读取 WorkBuddy 客户端进程的内存，或临时把客户端带调试口启动一次。\\n只读，不改客户端的任何文件；杀毒软件可能对此提示。继续？$",
      "Get the WorkBuddy key ($1): reads the WorkBuddy client's process memory, or temporarily starts the client once with a debugging port.\nRead-only — no client files are changed; antivirus software may warn about this. Continue?",
      [
        1
      ]
    ],
    [
      "^\\s*· 今日已签到(，连签 (.+?) 天)?(，加油站积分 (.+?))?\\s*$",
      " · Checked in today$1$3",
      [
        1,
        3
      ]
    ],
    [
      "^\\s*· 今日未签到(，连签 (.+?) 天)?(，加油站积分 (.+?))?\\s*$",
      " · Not checked in today$1$3",
      [
        1,
        3
      ]
    ],
    [
      "^，连签 (.+) 天$",
      ", $1-day streak"
    ],
    [
      "^，加油站积分 (.+)$",
      ", $1 station points"
    ],
    [
      "^点击位置：屏幕 \\((.+)\\)。窗口没显示出来时截到的是黑屏。$",
      "Click position: screen ($1). If the window isn't visible the screenshot comes out black."
    ],
    [
      "^还有 (.+?) 项，见积分中心$",
      "$1 more — see Points"
    ],
    [
      "^余额取平台回读到的真实值，(.+?) 天有快照(，其余沿用上一次（图上空心点）)?。(.*)$",
      "Balances are real values read back from the platform; snapshots cover $1 of the days$2. $3",
      [
        2,
        3
      ]
    ],
    [
      "^两周内多了 (.+) 分。$",
      "Up $1 points in the last two weeks."
    ],
    [
      "^两周内少了 (.+) 分。$",
      "Down $1 points in the last two weeks."
    ],
    [
      "^已签到 (.+?) · 失败 (.+)$",
      "already $1 · failed $2"
    ],
    [
      "^共 (.+?) 件事 · 7 天内过期 (.+) 分$",
      "$1 things · $2 points expiring within 7 days"
    ],
    [
      "^(.+?) 过期(（按平台规则估算）)?$",
      "expires $1$2",
      [
        2
      ]
    ],
    [
      "^(.+?) 天后$",
      "in $1 days"
    ],
    [
      "^(.+) 项要处理$",
      "$1 to handle"
    ],
    [
      "^积分 · (.+)$",
      "points · $1",
      [
        1
      ]
    ],
    [
      "^全选当前 (.+?) 个$",
      "Select all $1 shown"
    ],
    [
      "^已选 (.+?) 个$",
      "$1 selected"
    ],
    [
      "^签到完成：成功 (.+?) / (.+)$",
      "Done: $1 of $2 succeeded"
    ],
    [
      "^出错：(.+)$",
      "Error: $1"
    ],
    [
      "^已停止：完成 (.+?) / (.+)$",
      "Stopped: $1 of $2 done"
    ],
    [
      "^连接中断：完成 (.+?) / (.+)$",
      "Connection lost: $1 of $2 done"
    ],
    [
      "^经(.+)$",
      "via $1",
      [
        1
      ]
    ],
    [
      "^(.+) 成功$",
      "$1 OK"
    ],
    [
      "^(\\d+) 成功 / (\\d+) 失败$",
      "$1 succeeded / $2 failed"
    ],
    [
      "^(.+) 失败$",
      "$1 failed"
    ],
    [
      "^选择 (.+)$",
      "Select $1"
    ],
    [
      "^签到通道：(.+)$",
      "Check-in channel: $1",
      [
        1
      ]
    ],
    [
      "^积分时效：(.+?)。平台没报过期日时，过期提醒按这条规则估算。$",
      "Points validity: $1. When the platform reports no expiry date, expiry alerts are estimated from this rule."
    ],
    [
      "^这段时间多了 (.+) 分。$",
      "Up $1 points over this period."
    ],
    [
      "^这段时间少了 (.+) 分。$",
      "Down $1 points over this period."
    ],
    [
      "^每个账号每天最多 (.+?) 个写请求 · 开关在「通知与平台」里改$",
      "At most $1 write requests per account per day · the switches are under “Notifications & platforms”"
    ],
    [
      "^请填写(.+)$",
      "Please fill in $1",
      [
        1
      ]
    ],
    [
      "^更新凭据 · (.+)$",
      "Update credentials · $1"
    ],
    [
      "^登录态正常，余额 (.+)$",
      "Session OK, balance $1"
    ],
    [
      "^这台电脑上没有找到 (.+?) 的登录态。请先安装客户端并登录一次，再点一遍。$",
      "No saved session for $1 was found on this computer. Install the client and log in once, then try again."
    ],
    [
      "^共发现 (.+?) 个可导入登录态$",
      "$1 importable sessions found"
    ],
    [
      "^已写入 (.+?)，但测试连接没通过：(.+)$",
      "Saved $1, but the connection test failed: $2"
    ],
    [
      "^调度器运行中 · (.+?) 个任务作业( · 日报 (.+))?$",
      "Scheduler running · $1 task jobs$2",
      [
        2
      ]
    ],
    [
      "^ · 日报 (.+)$",
      " · daily report $1"
    ],
    [
      "^ 目前只有 (.+?) 接入。$",
      " Only $1 is supported so far."
    ],
    [
      "^第 (.+?) 段「(.+?)」不是合法的取值$",
      "Field $1 (“$2”) is not a valid value"
    ],
    [
      "^第 (.+?) 段「(.+?)」超出范围 (.+?)–(.+)$",
      "Field $1 (“$2”) is out of range $3–$4"
    ],
    [
      "^已创建「(.+)」$",
      "Created “$1”"
    ],
    [
      "^(.+) 补跑 · 取消$",
      "retry $1 · cancel"
    ],
    [
      "^(.+) 分钟后补跑 · (.+?) 截止$",
      "retry after $1 min · until $2"
    ],
    [
      "^(.+) 分钟后补跑$",
      "retry after $1 min"
    ],
    [
      "^· 耗时 (.+?)s$",
      "· took $1s"
    ],
    [
      "^按时间先后 · 共 (.+?) 条（扫描 (.+?) 条）$",
      "Newest first · $1 shown ($2 scanned)"
    ],
    [
      "^符合条件的超过 (\\d+) 条，只显示最新 (\\d+) 条$",
      "More than $1 entries match; showing the latest $2"
    ],
    [
      "^日志文件 (.+)$",
      "Log file $1"
    ],
    [
      "^共 (.+?) 条（扫描 (.+?) 条）$",
      "$1 shown ($2 scanned)"
    ],
    [
      "^（另有 (.+?) 个轮转备份，合计 (.+?)）$",
      " (plus $1 rotated backups, $2 in total)"
    ],
    [
      "^限流 (\\d+) 分钟$",
      "Rate-limited, $1 min"
    ],
    [
      "^待确认（(\\d+) 分钟后复核）$",
      "Unconfirmed (recheck in $1 min)"
    ],
    [
      "^未开窗 (.+)$",
      "Opens in $1"
    ],
    [
      "^到点再试：(.+)$",
      "Retry at $1"
    ],
    [
      "^启用中 (.+)$",
      "$1 enabled"
    ],
    [
      "^流水累计 (.+)$",
      "ledger total $1"
    ],
    [
      "^共 (.+?) 个$",
      "$1 total"
    ],
    [
      "^(\\d+) 个账号登录失效$",
      "$1 account(s) with expired sessions"
    ],
    [
      "^(\\d+) 个账号被平台限制$",
      "$1 account(s) restricted by the platform"
    ],
    [
      "^(\\d+) 个账号今天还没有签到结论$",
      "$1 account(s) not checked in yet today"
    ],
    [
      "^(\\d+) 个账号今天没签成$",
      "$1 account(s) failed to check in today"
    ],
    [
      "^(\\d+) 个任务在等补跑$",
      "$1 task(s) waiting to retry"
    ],
    [
      "^(\\d+) 笔积分 (\\d+) 天内过期$",
      "$1 points entries expiring within $2 days"
    ],
    [
      "^(\\d+) 个账号的登录凭证快过期$",
      "$1 account(s) whose credentials are about to expire"
    ],
    [
      "^结果分布：(.+)；已停自动补跑的会另外告警$",
      "Results: $1; items no longer retried automatically are alerted separately"
    ],
    [
      "^(.+)：重新登录后才会继续签到$",
      "$1: check-ins resume after logging in again"
    ],
    [
      "^(.+)：任务已跳过它们，请先到平台上确认$",
      "$1: tasks skip them — confirm on the platform first"
    ],
    [
      "^(.+)：可以手动跑一次签到$",
      "$1: you can run a check-in manually"
    ],
    [
      "^最近一次 (.+?)；(.+)$",
      "next $1; $2"
    ],
    [
      "^合计 (.+) 分，最早 (.+)$",
      "$1 points in total, earliest $2"
    ],
    [
      "^每天 (\\d\\d:\\d\\d)$",
      "Daily at $1"
    ],
    [
      "^工作日 (\\d\\d:\\d\\d)$",
      "Weekdays at $1"
    ],
    [
      "^任务「(.+)」 · 立即执行$",
      "Run now · task “$1”"
    ],
    [
      "^执行完成：(.+?)，(\\d+) 项将于 (\\d\\d:\\d\\d) 补跑$",
      "Finished: $1, $2 will be retried at $3",
      [
        1
      ]
    ],
    [
      "^执行完成：(.+)$",
      "Finished: $1",
      [
        1
      ]
    ],
    [
      "^任务已中止：成功 (\\d+) 失败 (\\d+) 共 (\\d+)$",
      "Task stopped: $1 succeeded, $2 failed, $3 in total"
    ],
    [
      "^已中止：(.+)$",
      "Stopped: $1",
      [
        1
      ]
    ],
    [
      "^(\\d+) 项将于 (\\d\\d:\\d\\d) 补跑$",
      "$1 will be retried at $2"
    ],
    [
      "^(\\d+) 项没完成，今天不再补跑$",
      "$1 unfinished, no more retries today"
    ],
    [
      "^共 (\\d+)（另有 (\\d+) 项当天已有结论，未重复执行）$",
      "$1 in total (another $2 settled earlier today, not run again)"
    ],
    [
      "^已停止：已出结果 (\\d+) 项，后面的没有执行$",
      "Stopped: $1 done, the rest were not run"
    ],
    [
      "^连接中断：已出结果 (\\d+) 项，其余见执行日志$",
      "Connection lost: $1 done — see the run log for the rest"
    ],
    [
      "^任务执行：连接中断，已出结果 (\\d+) 项$",
      "Task run: connection lost, $1 done"
    ],
    [
      "^共 (\\d+) 项$",
      "$1 items"
    ],
    [
      "^共 (\\d+)$",
      "$1 in total"
    ],
    [
      "^成功 (\\d+)$",
      "$1 succeeded"
    ],
    [
      "^失败 (\\d+)$",
      "$1 failed"
    ],
    [
      "^待补跑 (\\d+)$",
      "$1 to retry"
    ],
    [
      "^第 (\\d+) 项$",
      "item $1"
    ],
    [
      "^平台真实积分读取失败：(.+)$",
      "Failed to read real points from the platform: $1",
      [
        1
      ]
    ],
    [
      "^(-?\\d+) 天$",
      "$1 days"
    ],
    [
      "^技能 (.+)$",
      "Skill $1"
    ],
    [
      "^近 (\\d+) 天共 (\\d+) 笔，合计消耗 ([\\d.]+) 积分$",
      "Last $1 days: $2 entries, $3 points used in total"
    ],
    [
      "^显示最近 (\\d+) 笔$",
      "showing the latest $1"
    ],
    [
      "^近 (\\d+) 天共 (\\d+) 笔$",
      "Last $1 days: $2 entries"
    ],
    [
      "^(\\d+) 个未用完$",
      "$1 not used up"
    ],
    [
      "^只显示最早到期的 (\\d+) 个$",
      "only the $1 earliest to expire are shown"
    ],
    [
      "^平台实时余额（整数显示 ([\\d.—]+)）$",
      "Live platform balance (shown as a whole number: $1)"
    ],
    [
      "^另有 (\\d+) 个已用完$",
      "$1 more already used up"
    ],
    [
      "^近 (\\d+) 天消耗$",
      "Used in the last $1 days"
    ],
    [
      "^(\\d+) 笔$",
      "$1 entries"
    ],
    [
      "^近 (\\d+) 天发放$",
      "Granted in the last $1 days"
    ],
    [
      "^数据直接来自平台接口（quota_overview / records/usage / records/charge），只读查询、不消耗积分；抓取于 (.+)。$",
      "Data comes straight from the platform API (quota_overview / records/usage / records/charge); read-only queries that cost no points; fetched at $1."
    ],
    [
      "^数据直接来自平台接口（余额接口），只读查询、不消耗积分；抓取于 (.+)。$",
      "Data comes straight from the platform API (balance endpoint); read-only queries that cost no points; fetched at $1."
    ],
    [
      "^账号 #(.+)$",
      "Account #$1"
    ],
    [
      "^账号 #(\\d+) (.+)$",
      "Account #$1 $2"
    ],
    [
      "^（#(\\d+) · (.+)）$",
      "(#$1 · $2)",
      [
        2
      ]
    ],
    [
      "^来自本机签到与流水（账号 #(\\d+)，不是平台实时值）$",
      "From local check-ins and the ledger (account #$1, not live platform values)"
    ],
    [
      "^(\\d+) 个账号( · (\\d+) 个启用)?$",
      "$1 account(s)$2",
      [
        2
      ]
    ],
    [
      "^(\\d+) 个启用$",
      "$1 enabled"
    ],
    [
      "^(\\d+) 个账号余额未知$",
      "$1 account(s) with unknown balance"
    ],
    [
      "^近 (\\d+) 天$",
      "Last $1 days"
    ],
    [
      "^([\\d,]+) 将过期$",
      "$1 expiring"
    ],
    [
      "^(\\d+) 天内无过期$",
      "Nothing expires within $1 days"
    ],
    [
      "^(\\d{4}-\\d\\d-\\d\\d)：获得 ([\\d,]+) · 消耗 ([\\d,]+)$",
      "$1: gained $2 · spent $3"
    ],
    [
      "^获得 ([\\d,]+)$",
      "Gained $1"
    ],
    [
      "^消耗 ([\\d,]+)$",
      "Spent $1"
    ],
    [
      "^(\\d{4}-\\d\\d-\\d\\d)：([\\d,]+) 积分过期$",
      "$1: $2 points expire"
    ],
    [
      "^(\\d{4}-\\d\\d-\\d\\d)：没有过期$",
      "$1: nothing expires"
    ],
    [
      "^(.+) 等$",
      "$1 etc.",
      [
        1
      ]
    ],
    [
      "^仅 (.+)$",
      "Only $1"
    ],
    [
      "^(\\d+) 个真实账号，已知余额合计 ([\\d,]+)(（(\\d+) 个账号余额未知）)?$",
      "$1 real account(s), known balance totals $2$3",
      [
        3
      ]
    ],
    [
      "^（(\\d+) 个账号余额未知）$",
      " ($1 with unknown balance)"
    ],
    [
      "^当前 (\\d+) 个真实账号（演示数据不显示）$",
      "currently $1 real account(s) (demo data isn't shown)"
    ],
    [
      "^近 (\\d+) 天每日积分进出$",
      "Daily points in and out, last $1 days"
    ],
    [
      "^(\\d+) 笔为规则估算$",
      "$1 estimated by rule"
    ],
    [
      "^账号「(.+)」签到通道已设为「(.+)」$",
      "Check-in channel for “$1” set to “$2”",
      [
        2
      ]
    ],
    [
      "^网关用的是账号库里保存的凭据，与签到共用同一套续期逻辑；网关请求本身就算账号活跃，不另发保活请求。(\\s+)上游会按请求指纹拦截非官方客户端（11128）：aiControl 收到即停、给该池冷却 10 分钟并告警，不改写请求绕过判定。(\\s+)按平台自己的说明，反复触发可能导致账号被封。$",
      "The gateway uses the credentials saved in the account library and shares the same renewal logic as check-ins; a gateway request itself counts as account activity, so no extra keep-alive requests are sent.$1Upstreams block unofficial clients by request fingerprint (11128): when aiControl sees this it stops at once, cools that pool for 10 minutes and alerts — it does not rewrite requests to get around the check.$2By the platforms' own wording, repeated hits can get the account banned."
    ],
    [
      "^Key 只在生成那一次显示，库里存的是哈希。主 Key 不限账号；子 Key 可以设每日请求数与账号白名单。(\\s+)监听地址改成非环回后必须至少有一个启用的 Key。$",
      "A key is shown only once, when generated; the database stores its hash. A master key isn't limited to accounts; a sub key can have a daily request limit and an account allowlist.$1Once the listening address is non-loopback there must be at least one enabled key."
    ],
    [
      "^(\\d+) 次$",
      "$1 calls"
    ],
    [
      "^出词 ([\\d,]+) tokens$",
      "$1 output tokens"
    ],
    [
      "^(\\d+) 秒后恢复$",
      "recovers in $1 seconds"
    ],
    [
      "^下次测活 (\\d+) 分钟后$",
      "next probe in $1 min"
    ],
    [
      "^将测活 (\\d+) 分钟后$",
      "first probe in $1 min"
    ],
    [
      "^下次测活 (.+)后$",
      "next probe in $1",
      [
        1
      ]
    ],
    [
      "^(\\d+) 小时 (\\d+) 分后恢复$",
      "recovers in $1 h $2 min"
    ],
    [
      "^(\\d+) 分 (\\d+) 秒后恢复$",
      "recovers in $1 min $2 s"
    ],
    [
      "^在跑的请求 (\\d+) 个$",
      "$1 request(s) in flight"
    ],
    [
      "^保留阈值 ([\\d.]+)$",
      "reserve threshold $1"
    ],
    [
      "^近 (\\d+) 天质量$",
      "$1-day quality"
    ],
    [
      "^单账号并发 ([\\d.]+)$",
      "$1 concurrent per account"
    ],
    [
      "^在途 (\\d+)$",
      "$1 in flight"
    ],
    [
      "^(\\d+) 个忙碌$",
      "$1 busy"
    ],
    [
      "^(\\d+) 个余额不足$",
      "$1 low on balance"
    ],
    [
      "^失效 (\\d+)$",
      "$1 expired"
    ],
    [
      "^受限 (\\d+)$",
      "$1 restricted"
    ],
    [
      "^停用 (\\d+)$",
      "$1 disabled"
    ],
    [
      "^缺凭据 (\\d+)$",
      "$1 without credentials"
    ],
    [
      "^每天 (\\d+) 次$",
      "$1 calls per day"
    ],
    [
      "^总计 (\\d+) 次$",
      "$1 calls in total"
    ],
    [
      "^限定 (\\d+) 个账号$",
      "limited to $1 account(s)"
    ],
    [
      "^模型 (.+)$",
      "models: $1"
    ],
    [
      "^池 (.+)$",
      "pools: $1"
    ],
    [
      "^到期 (.+)$",
      "expires $1"
    ],
    [
      "^最后使用 (.+)$",
      "last used $1",
      [
        1
      ]
    ],
    [
      "^缓存命中 ([\\d,]+)$",
      "$1 cache hits"
    ],
    [
      "^首字 ([\\d,]+) / ([\\d,]+) ms$",
      "first token $1 / $2 ms"
    ],
    [
      "^记录保留 (\\d+) 天$",
      "records kept for $1 days"
    ],
    [
      "^(\\d+) 小时 (\\d+) 分$",
      "$1 h $2 min"
    ],
    [
      "^(\\d+) 分 (\\d+) 秒$",
      "$1 min $2 s"
    ],
    [
      "^(\\d+) 分$",
      "$1 min"
    ],
    [
      "^(\\d+) 秒$",
      "$1 s"
    ],
    [
      "^第 (\\d+)–(\\d+) 条，共 (\\d+) 条$",
      "rows $1–$2 of $3"
    ],
    [
      "^每页 (\\d+) 条$",
      "$1 per page"
    ],
    [
      "^· (.+)$",
      "· $1",
      [
        1
      ]
    ]
  ]
};
