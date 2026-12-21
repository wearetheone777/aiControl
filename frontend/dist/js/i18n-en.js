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
    "扫码登录": "QR login",
    "登录二维码": "Login QR code",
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
    "全部版本": "All editions",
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
    "按版本筛选": "Filter by edition",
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
    "套餐额度": "Plan quota",
    "加量包": "Add-on pack",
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
    "邀请码": "Invite codes",
    "上限": "Limit",
    "还没有邀请码": "No invite codes yet",
    "邀请码只读展示；邀请与绑定请到 Loomy 客户端里自己操作": "Invite codes are read-only here; do invites and binding in the Loomy client yourself",
    "开机自启": "Start on login",
    "登录系统后自动启动 aiControl 桌面壳": "Starts the aiControl desktop shell automatically after you sign in",
    "开机自动启动 aiControl": "Start aiControl automatically on login",
    "只写当前用户的启动项（不需要管理员权限）；取消勾选即删掉这一项": "Only writes the current user's startup entry (no admin rights needed); unchecking removes it",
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
    "模型限流：": "Model rate limit:",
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
    "例如 wb-pro, workbuddy/*": "e.g. wb-pro, workbuddy/*",
    "积分过期·紧急": "Points expiring · critical",
    "积分过期·预警": "Points expiring · warning",
    "签到没成功": "Check-in failed",
    "登录凭证将过期": "Credentials about to expire",
    "日报": "Daily report",
    "网关被风控拦截": "Gateway blocked by risk control",
    "网关收到空响应": "Gateway got an empty response",
    "已设置": "Set",
    "留空保持不变": "Leave empty to keep",
    "清除": "Clear",
    "已配置": "Configured",
    "未配置": "Not configured",
    "发送测试": "Send test",
    "告警事件": "Alert events",
    "出问题才发，正常时安静": "Sent only when something goes wrong — silent otherwise",
    "同一账号同一事件当天只发一次": "The same event for the same account is sent once a day",
    "剩余几天内算预警": "Warn threshold (days left)",
    "剩余几天内算紧急": "Critical threshold (days left)",
    "登录凭证提前几天提醒": "Credential expiry warning (days ahead)",
    "日报发送时间": "Daily report time",
    "批量签到错峰上限（秒）": "Batch check-in stagger cap (seconds)",
    "多账号批量 / 调度签到时，账号之间随机等 1–N 秒；0 = 关闭": "For batch / scheduled check-ins across accounts, wait a random 1–N seconds between accounts; 0 = off",
    "凭据巡视间隔（小时）": "Credential patrol interval (hours)",
    "每隔几小时看一遍凭据；0 = 关闭（改完保存后按新间隔重排）": "Check credentials every few hours; 0 = off (rescheduled at the new interval after saving)",
    "续期令牌满几天主动续": "Renew refresh tokens after this many days",
    "等 accessToken 过期再续风险太大；客户端正在登录的账号不插手": "Waiting for the accessToken to expire before renewing is too risky; accounts logged in through a client are left alone",
    "被限流、网络不通这类还会自动补跑的不算问题，等当天补跑结束仍没成才报。登录凭证只提醒不能自动续期的（凭据里没有续期令牌的）；到点时没开机，日报会在下次启动时补发。": "Rate limits and network errors that are retried automatically don't count as problems — they're only reported if the day's retries still fail. Credentials are only flagged when they can't be renewed automatically (no refresh token in the credentials); if the computer is off at the scheduled time, the daily report is sent at the next start.",
    "未配置渠道": "No channel",
    "重发": "Resend",
    "只看告警": "Alerts only",
    "渠道": "Channel",
    "事件": "Event",
    "标题": "Title",
    "暂无通知记录": "No notifications yet",
    "今天的日报": "Today's report",
    "这是现在发出去会看到的内容。预览本身不发送。": "This is what a send would look like right now. The preview itself sends nothing.",
    "立即发送": "Send now",
    "配额卡": "Quota card",
    "推送配额卡": "Push quota card",
    "立即推送": "Push now",
    "这是现在推出去会看到的内容。预览本身不发送。自定义 Webhook 的 JSON 里带 card 字段（type: quota_card），其它渠道发下面的文字版。": "This is what a push would look like right now. The preview itself sends nothing. The custom Webhook JSON carries the card in its card field (type: quota_card); other channels get the plain-text lines below.",
    "入站回调": "Inbound callback",
    "外部系统带签名调用 aiControl（只读）": "External systems call aiControl with a signature (read-only)",
    "外部系统可以 POST /api/inbound/event 读取这台机器的配额卡：请求头带 X-AIControl-Timestamp 与 X-AIControl-Signature（HMAC-SHA256，算法与自定义 Webhook 的签名相同）；只开放 ping 和 quota_card 两个只读动作，没有任何写操作。密钥留空表示未启用。": "External systems can POST /api/inbound/event to read this machine's quota card: send X-AIControl-Timestamp and X-AIControl-Signature headers (HMAC-SHA256, same scheme as the custom Webhook signature). Only two read-only actions are available, ping and quota_card — no write actions at all. Leave the secret empty to keep it disabled.",
    "入站回调签名密钥（可选）": "Inbound callback signing secret (optional)",
    "填了就启用；不能带空格": "Set to enable; no spaces allowed",
    "任务和手动执行都按这里的设置": "Tasks and manual runs both follow the settings here",
    "不可逆": "Irreversible",
    "已改": "Changed",
    "每个账号每天的写请求上限": "Daily write-request cap per account",
    "「只查不做」的子项只发查询，不消耗任何东西；要让它自动执行，只能在这里改，任务里不能把只查不做的升成自动。写请求指领取、派出、兑换、抽奖这类会改变平台状态的操作，查询不计入。": "Items set to “Check only” just send queries and consume nothing; to let one run automatically, change it here — tasks can't upgrade a check-only item to automatic. Write requests are operations that change platform state, such as claiming, dispatching, redeeming or drawing; queries don't count.",
    "成长中心的接口还没有用真实账号联调过，建议先保持默认。": "The Growth Center endpoints haven't been tried with a real account yet — keeping the defaults is recommended.",
    "保存成长中心设置": "Save Growth Center settings",
    "登录态检查": "Session check",
    "没有账号": "No accounts",
    "没有可用步骤": "No usable steps",
    "用请求模板接自建签到站、New API 中转站": "Connect self-hosted check-in sites and New API relays with request templates",
    "新建平台": "New platform",
    "还没有自定义平台": "No custom platforms yet",
    "就从那里取值，另有": "is taken from there; there are also",
    "{字段}": "{field}",
    "可以不写，会按常见字段名（quota、balance、credits 等）自动认，配完先点「测试」核对。": "can be left out — common field names (quota, balance, credits, etc.) are recognised automatically; click “Test” after configuring to check.",
    "字段名，如 token": "Field name, e.g. token",
    "字段名": "Field name",
    "显示名称，如 accessToken": "Display name, e.g. accessToken",
    "显示名称": "Display name",
    "必填": "Required",
    "新建自定义平台": "New custom platform",
    "平台标识": "Platform key",
    "小写字母开头，如 newapi": "Starts with a lowercase letter, e.g. newapi",
    "自建网关": "Self-hosted gateway",
    "面板上给自己看的备注": "A note for yourself, shown in the panel",
    "凭据字段": "Credential fields",
    "加一个字段": "Add a field",
    "请求模板（JSON）": "Request template (JSON)",
    "保存后在「添加账号」里就能选它；模板不合法会被拒绝并说明哪里不对。": "After saving it can be picked under “Add account”; an invalid template is rejected with an explanation of what's wrong.",
    "保存平台": "Save platform",
    "自定义平台已保存": "Custom platform saved",
    "自定义平台已创建": "Custom platform created",
    "填一份凭据，按模板试跑一遍。签到只查不做——不会真的领取。": "Fill in one set of credentials and do a dry run with the template. Check-in only queries — nothing is really claimed.",
    "请求会真的发到你填的地址，请确认那是你自己的服务。": "Requests really go to the address you entered — make sure it's your own service.",
    "开始测试": "Start test",
    "先填一份凭据": "Fill in a credential first",
    "正在按模板发请求…": "Sending requests with the template…",
    "还原": "Restore",
    "定时自动备份": "Scheduled automatic backup",
    "每天在这个时间用本机密钥把账号、设置与自定义平台备份到数据目录的 backups/ 里，保留最近若干份；不填时间就是关闭。自动备份只用于本机还原，换机器请用上面的口令备份。": "Every day at this time the accounts, settings and custom platforms are backed up with this machine's key into backups/ in the data directory, keeping the most recent few copies; leave the time empty to turn it off. Automatic backups are only for restoring on this machine — use the passphrase backup above to move to another machine.",
    "每天备份时间": "Daily backup time",
    "保留最近几份": "Copies to keep",
    "还没有自动备份": "No automatic backups yet",
    "保存设置": "Save settings",
    "立即备份": "Back up now",
    "自动备份文件": "Automatic backup files",
    "大小": "Size",
    "备份与迁移": "Backup & migration",
    "账号凭据 + 通知设置 + 自定义平台 + 网关 Key / 模型路由": "Account credentials + notification settings + custom platforms + gateway keys / model routes",
    "口令备份（跨机器搬运）": "Passphrase backup (move between machines)",
    "备份口令": "Backup passphrase",
    "导出和导入要用同一个口令": "Export and import must use the same passphrase",
    "包含账号凭据与通知密钥": "Include account credentials and notification secrets",
    "取消勾选只导出账号元数据（平台 / 别名 / 状态）、非密钥类设置与自定义平台，不含任何 token / Cookie / Webhook 地址 / 密码；文件仍用口令加密，还原后账号要重新填写凭据。网关 Key 里只有哈希，但取消勾选后会按「禁用」带过去，还原后要逐个重新启用": "Untick to export account metadata only (platform / alias / status), non-secret settings and custom platforms — no tokens / cookies / Webhook addresses / passwords; the file is still encrypted with the passphrase and credentials must be entered again after restoring. Gateway keys hold only hashes, but unticked they're carried over as “Disabled” and must be re-enabled one by one after restoring",
    "口令只用来派生密钥（PBKDF2-SHA256 + 随机盐），文件里不存口令；忘了口令这份备份就再也打不开。点导出后先显示导出预览，确认后才落盘。": "The passphrase only derives the key (PBKDF2-SHA256 + random salt) and isn't stored in the file; forget it and the backup can never be opened again. After clicking Export an export preview is shown first; the file is written only after you confirm.",
    "导出备份文件": "Export backup file",
    "导入还原": "Import & restore",
    "备份文件": "Backup file",
    "只补本机没有的": "Only add what this machine lacks",
    "同名账号、已有设置、同一把网关 Key 保留本机版本": "Accounts with the same name, existing settings and the same gateway key keep this machine's version",
    "覆盖还原": "Replace restore",
    "先清空本机账号、设置、自定义平台与网关 Key": "First clears this machine's accounts, settings, custom platforms and gateway keys",
    "还没选文件。": "No file selected yet.",
    "先看内容": "Preview contents",
    "诊断包": "Diagnostics bundle",
    "排障用 zip：doctor 自检报告 + 脱敏配置快照 + 数据表统计 + 聚合健康快照": "A zip for troubleshooting: doctor self-check report + redacted config snapshot + table statistics + aggregate health snapshot",
    "只读导出，不改任何数据。账号凭据、通知密码 / Webhook 地址、网关 Key 明文与前缀、会话令牌都不会打进包里（邮箱会打码）；多用户模式下仅管理员可以导出，把 zip 外传前仍请自行确认内容。": "Read-only export that changes no data. Account credentials, notification passwords / Webhook addresses, gateway key plaintext and prefixes, and session tokens are never included (email addresses are masked); in multi-user mode only admins can export — still check the contents yourself before sending the zip anywhere.",
    "文件名形如 aicontrol-diagnostics-YYYYMMDD-HHMMSS.zip": "The file is named like aicontrol-diagnostics-YYYYMMDD-HHMMSS.zip",
    "导出诊断包": "Export diagnostics bundle",
    "不含凭据": "without credentials",
    "含凭据": "with credentials",
    "池成员": "Pool members",
    "子 Key 的账号白名单": "Account allowlists of sub keys",
    "导出时间": "Exported at",
    "平台齐全": "All platforms present",
    "这份备份不含账号凭据（也没有通知密钥）：还原后这些账号要重新填写凭据。": "This backup contains no account credentials (or notification secrets): credentials must be entered again for these accounts after restoring.",
    "网关 Key 按禁用状态还原，确认无误后在网关页逐个重新启用。": "Gateway keys are restored as disabled — re-enable them one by one on the gateway page once you've checked everything.",
    "桌面安装包": "Desktop installer",
    "浏览器模式": "Browser mode",
    "安卓 App": "Android app",
    "后续版本": "In a later version",
    "未安装": "Not installed",
    "调试端口已开": "Debug port open",
    "运行中 · 没开调试端口": "Running · debug port closed",
    "已安装": "Installed",
    "桌面已解锁": "desktop unlocked",
    "桌面未解锁": "desktop locked",
    "未用真实客户端核对": "Not verified against a real client",
    "还没有可接管的客户端配置": "No client configurations to take over yet",
    "WorkBuddy 密钥": "WorkBuddy key",
    "客户端 5.6.2 起登录态是加密信封，导入前要先取得客户端内嵌的密钥": "Since client 5.6.2 the login state is an encrypted envelope; the client's embedded key must be obtained before importing",
    "本机缓存": "Local cache",
    "已就绪": "Ready",
    "没有": "None",
    "获取后经 Windows DPAPI 加密存在本机，换机器或换系统用户失效": "After being obtained it's stored on this machine encrypted with Windows DPAPI; it stops working on another machine or OS user",
    "本机登录态": "Local login states",
    "没有加密的登录态": "No encrypted login states",
    "需要获取": "Needed — not obtained",
    "对得上": "Matches",
    "没装 WorkBuddy 客户端": "WorkBuddy client not installed",
    "客户端正在运行：走内存扫描": "Client is running: memory scan",
    "客户端没在运行：走 --inspect（会临时启动一次）": "Client isn't running: --inspect (starts it once temporarily)",
    "获取方式": "Method",
    "自动（按客户端是否在运行选）": "Automatic (depends on whether the client is running)",
    "内存扫描（客户端在运行时）": "Memory scan (client running)",
    "--inspect（客户端没在运行时）": "--inspect (client not running)",
    "获取密钥": "Get key",
    "清除缓存": "Clear cache",
    "会读取客户端进程的内存，或临时把客户端带调试口启动一次：只读，不改客户端的任何文件。杀毒软件可能对此提示，需要时把 aiControl 加进白名单。": "Reads the client process's memory, or temporarily starts the client once with a debug port: read-only, no client files are changed. Antivirus software may flag this — add aiControl to its allowlist if needed.",
    "客户端代发自检": "Client proxy self-check",
    "让客户端查一次签到状态": "Have the client check the check-in status once",
    "只握手并做一次只读查询，不签到。要账号的「签到通道」选了「客户端代发」才会用它签到，并且要求 WorkBuddy 客户端一直在运行。": "Only handshakes and does one read-only query — no check-in. It's used for check-ins only when an account's “Check-in channel” is set to “Sent via client”, and it requires the WorkBuddy client to keep running.",
    "界面点击校准": "UI click calibration",
    "给没有调试端口的界面定坐标；比例按窗口客户区算，换分辨率和缩放不用改": "Set coordinates for UIs without a debug port; ratios are relative to the window's client area, so resolution and scaling changes need no adjustment",
    "窗口标题关键字": "Window title keyword",
    "刷新窗口列表": "Refresh window list",
    "先刷新窗口列表": "Refresh the window list first",
    "X 比例": "X ratio",
    "Y 比例": "Y ratio",
    "先置前，用真实鼠标点": "Bring to front first, click with the real mouse",
    "点击并截图": "Click and screenshot",
    "默认只把鼠标消息投给选中的窗口，不动你当前的焦点；勾上「置前」会抢焦点。这一期还没有客户端走界面点击，这里是校准工具。": "By default mouse messages are only posted to the selected window without touching your current focus; ticking “Bring to front” steals focus. No client uses UI clicks in this release yet — this is a calibration tool.",
    "桌面能力": "Desktop capabilities",
    "除 HTTP 接口外的能力都依赖这台电脑上的客户端或系统接口。账号可以在「账号详情」里指定签到通道；这里的两个开关决定什么时候自动改走客户端。": "Every capability except the HTTP API depends on a client or system interface on this computer. Accounts can pick their check-in channel under “Accounts”; the two switches here decide when to fall back to the client automatically.",
    "通道开关": "Channel switches",
    "可接管的客户端": "Clients that can be taken over",
    "定位配置在 app/channels/specs/，客户端改版后可在数据目录的 channel-clients/ 里覆盖": "Detection configs live in app/channels/specs/; after a client updates, override them in channel-clients/ in the data directory",
    "存储占用与清理": "Storage usage & cleanup",
    "「立即清理」会彻底删除：回收站里超过 30 天的账号、7 天前的留证截图、90 天前的网关用量、超出保留份数的自动备份。账号、设置与手动放进 backups/ 的文件不受影响。": "“Clean up now” permanently deletes: accounts past 30 days in the Recycle Bin, evidence screenshots older than 7 days, gateway usage older than 90 days, and automatic backups beyond the copies to keep. Accounts, settings and files placed in backups/ by hand are not affected.",
    "占用为打开本页时的实时统计。": "Usage is a live figure taken when this page was opened.",
    "立即清理过期数据": "Clean up expired data now",
    "密钥在本机加密保存，留空表示不修改。桌面端也可以用环境变量 AICTRL_SMTP_* / AICTRL_FEISHU_* 配置邮箱和飞书，在面板保存过的项以面板为准。": "Secrets are stored encrypted on this machine; leave a field empty to keep it unchanged. On the desktop app, email and Feishu can also be configured with the AICTRL_SMTP_* / AICTRL_FEISHU_* environment variables — anything saved in the panel takes precedence.",
    "查看今天的日报": "View today's report",
    "保存通知设置": "Save notification settings",
    "平台支持": "Platform support",
    "可真实签到：本版本已接入平台的签到接口。待实装：有开源实现可参考，还没有接入。其他：未发现可靠实现，或平台本身没有签到机制。悬停查看说明；真实账号在「账号详情」里添加。": "Real check-in: this release is wired to the platform's check-in API. Pending: an open-source implementation exists but isn't wired in yet. Other: no reliable implementation found, or the platform has no check-in at all. Hover for details; add real accounts under “Accounts”.",
    "核对要导出的内容。口令只用来加密这份文件，不会写进文件里；关掉窗口不会导出。": "Check what's about to be exported. The passphrase only encrypts this file and isn't written into it; closing the window exports nothing.",
    "只导元数据（平台 / 别名 / 状态），不含凭据": "Metadata only (platform / alias / status), no credentials",
    "含通知密钥（在加密文件里）": "Includes notification secrets (inside the encrypted file)",
    "不含通知密码 / Webhook 等密钥项": "No secret items such as notification passwords / Webhooks",
    "含标签 / 配额 / 模型与账号白名单": "Includes labels / quotas / models and account allowlists",
    "一律按「禁用」带过去，还原后要逐个重新启用": "All carried over as “Disabled”; re-enable them one by one after restoring",
    "跨池顺序、冷却、保留阈值等": "Cross-pool order, cooldowns, reserve thresholds, etc.",
    "包含": "Included",
    "不包含": "Not included",
    "文件泄露等于凭据泄露，请保管好": "A leaked file means leaked credentials — keep it safe",
    "可以放心分享配置文件": "The config file can be shared without worry",
    "文件用口令加密成 JSON，可以跨机搬运。": "The file is JSON encrypted with the passphrase and can be moved between machines.",
    "正在获取，内存扫描最长约 75 秒，--inspect 要等客户端起来…": "Getting it — a memory scan takes up to about 75 seconds, --inspect has to wait for the client to start…",
    "正在握手…": "Handshaking…",
    "最小化": "Minimized",
    "QQ 邮箱": "QQ Mail",
    "飞书机器人": "Feishu bot",
    "企业微信": "WeCom",
    "钉钉群机器人": "DingTalk group bot",
    "Server 酱": "ServerChan",
    "自定义 Webhook": "Custom Webhook",
    "企业微信应用": "WeCom app",
    "QQ 官方机器人": "QQ official bot",
    "目标类型": "Target type",
    "目标 ID": "Target ID",
    "发件账号": "From account",
    "收件人（可选）": "Recipients (optional)",
    "SMTP 服务器": "SMTP server",
    "端口": "Port",
    "API 域名（可选）": "API domain (optional)",
    "代理（可选）": "Proxy (optional)",
    "企业 ID（CorpID）": "Enterprise ID (CorpID)",
    "应用 AgentId": "App AgentId",
    "接收人（可选）": "Recipients (optional)",
    "授权码": "Authorization code",
    "Webhook 地址": "Webhook URL",
    "加签密钥（可选）": "Signing secret (optional)",
    "Webhook 地址或 key": "Webhook URL or key",
    "推送地址或 device_key": "Push URL or device_key",
    "地址": "URL",
    "Bearer Token（可选）": "Bearer token (optional)",
    "签名密钥（可选）": "Signing secret (optional)",
    "填了就带 X-AIControl-Timestamp 与 X-AIControl-Signature": "When set, sends X-AIControl-Timestamp and X-AIControl-Signature",
    "最小发送间隔（秒，可选）": "Minimum send interval (seconds, optional)",
    "0 = 不限；同一地址两次发送之间至少等这么久": "0 = no limit; minimum time between two sends to the same URL",
    "应用 Secret": "App secret",
    "推送地址": "Push URL",
    "访问令牌（可选）": "Access token (optional)",
    "QQ 邮箱生成的 SMTP 授权码（不是登录密码）": "The SMTP authorization code generated by QQ Mail (not the login password)",
    "留空发给自己": "Leave empty to send to yourself",
    "机器人开启签名校验时填写": "Fill in if the bot has signature verification on",
    "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=… 或只填 key": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=… or just the key",
    "Webhook 地址里 access_token= 后面那一串": "The string after access_token= in the Webhook URL",
    "机器人安全设置选「加签」时填写": "Fill in if the bot's security setting is “Sign”",
    "pushplus.plus 上复制的 token": "The token copied from pushplus.plus",
    "https://api.day.app/你的device_key": "https://api.day.app/your_device_key",
    "留空用 aiControl": "Leave empty to use aiControl",
    "找 @BotFather 创建机器人后拿到，形如 123456789:AA…": "From @BotFather after creating the bot, like 123456789:AA…",
    "纯数字；发到群组时是负数，也可以填 @频道用户名": "Digits only; negative for groups, or an @channel username",
    "默认 api.telegram.org；自建反代时填": "Defaults to api.telegram.org; fill in for a self-hosted reverse proxy",
    "填了就随请求头发 Authorization: Bearer …": "If set, sent as the Authorization: Bearer … header",
    "在「我的企业」页，形如 ww…": "On the “My Enterprise” page, like ww…",
    "纯数字，在应用详情页": "Digits only, on the app details page",
    "应用详情页的 Secret": "The Secret on the app details page",
    "QQ 开放平台机器人页面的 AppID": "AppID from the QQ Open Platform bot page",
    "QQ 开放平台机器人页面的 AppSecret": "AppSecret from the QQ Open Platform bot page",
    "group（群）/ user（单聊）/ channel（频道），留空为 group": "group, user (direct message), or channel; empty defaults to group",
    "群或用户的 OpenID；频道填频道 ID": "OpenID of the group or user; channel ID for a channel",
    "成员 UserID，多个用 | 分隔；留空发给 @all": "Member UserIDs separated by |; leave empty for @all",
    "https://ntfy.sh/你的话题名": "https://ntfy.sh/your_topic",
    "话题设置了保留、或自建服务器要鉴权时填": "Fill in if the topic has retention, or the self-hosted server requires auth",
    "积分将过期": "Points about to expire",
    "网关被拦或空响应": "Gateway blocked or empty response",
    "任务领奖": "Task rewards",
    "小程序任务": "Mini-program tasks",
    "活动任务": "Event tasks",
    "礼包与补偿": "Gift packs & compensation",
    "Buddy 旅行": "Buddy travel",
    "领养 Buddy": "Adopt a Buddy",
    "Buddy 盲盒": "Buddy mystery box",
    "补登卡": "Make-up card",
    "连登兑换": "Streak redemption",
    "开盲盒": "Open a mystery box",
    "读本机客户端登录态": "Read local client login state",
    "接管客户端（CDP）": "Take over the client (CDP)",
    "客户端代发（wbipc）": "Sent via client (wbipc)",
    "进程密钥": "Process key",
    "截图留证": "Evidence screenshots",
    "登录态切换": "Login state switch",
    "OpenAI 兼容网关": "OpenAI-compatible gateway",
    "浏览器兜底": "Browser fallback",
    "HTTP 走不通时改走本机客户端": "Fall back to the local client when HTTP fails",
    "客户端没开调试端口时自动重启": "Restart automatically when the client has no debug port",
    "数据库": "Database",
    "自动备份": "Automatic backups",
    "留证截图": "Evidence screenshots",
    "浏览器配置": "Browser profiles",
    "其他文件": "Other files",
    "SQLite 数据库（含 WAL / SHM）；网关用量保留 90 天": "SQLite database (with WAL / SHM); gateway usage is kept for 90 days",
    "自动备份按保留份数轮转，手动放入的文件不动": "Automatic backups rotate by keep count; files you put there yourself are left alone",
    "通道操作留证截图，保留 7 天自动清理": "Evidence screenshots for channel actions, cleaned up after 7 days",
    "浏览器登录 / 兜底会话的本地配置与登录档案": "Local config and login profiles for browser login / fallback sessions",
    "密钥、DPAPI 缓存、安装标识与其他文件": "Keys, DPAPI cache, installation ID and other files",
    "SCT… 或 sctp…t…": "SCT… or sctp…t…",
    "HTML 邮件，适合放日报和带明细的预警": "HTML email — good for the daily report and alerts with details",
    "群里的自定义机器人，发卡片消息；机器人开了签名校验就填加签密钥": "Custom group bot that sends card messages; fill the signing secret if the bot has signature verification enabled",
    "群聊里添加的机器人，发 Markdown 消息": "Bot added to a group chat, sends Markdown messages",
    "群里的自定义机器人；安全设置选「加签」时填加签密钥": "Custom group bot; fill the signing secret when its security setting is \"Sign\"",
    "微信里收消息：pushplus.plus 上申请一个 token": "Get messages in WeChat: apply for a token on pushplus.plus",
    "微信里收消息：填 Server 酱 Turbo 或 Server 酱³ 的 SendKey": "Get messages in WeChat: fill in the SendKey from ServerChan Turbo or ServerChan³",
    "iPhone 上的 Bark App：填 App 里复制的推送地址，或只填 device_key（用官方服务器）": "Bark app on iPhone: paste the push URL copied from the app, or just the device_key (uses the official server)",
    "机器人给指定聊天发消息。国内网络一般要填代理，或者自建反代的 API 域名": "Bot sends messages to a chosen chat. From mainland China you usually need a proxy, or your own reverse-proxy API domain",
    "POST 一段 JSON 到你的地址（n8n、Home Assistant、自己的服务都行）": "POST a JSON payload to your URL (n8n, Home Assistant, your own service — anything works)",
    "频道设置里「整合 → Webhook」创建的机器人：发一条左侧带级别颜色的卡片消息": "Bot created under channel settings → Integrations → Webhook: sends a card message with a severity colour bar on the left",
    "Slack 里建的 Incoming Webhook，往指定频道发一条文本消息": "Incoming Webhook created in Slack: sends a text message to the chosen channel",
    "企业微信自建应用（不是群机器人）：用 CorpID + AgentId + Secret 取 access_token 后给成员发消息": "WeCom custom app (not a group bot): gets an access_token from CorpID + AgentId + Secret and messages members",
    "手机装 ntfy App 订阅同一个话题就能收到：官方服务器填 https://ntfy.sh/话题名，自建填自己的地址": "Install the ntfy app on your phone and subscribe to the same topic: use https://ntfy.sh/<topic> for the official server, or your own server's URL",
    "QQ 开放平台机器人：用 AppID / AppSecret 获取令牌，向群、单聊或频道的目标 ID 主动推送": "QQ Open Platform bot: uses AppID / AppSecret to obtain a token, then pushes to a group, direct-message user, or channel target ID",
    "用账号库里加密保存的凭据直接调平台接口": "Calls the platform API directly with the encrypted credentials in the account store",
    "只读这台电脑上已登录客户端的登录文件，免手填凭据": "Reads the login files of clients already signed in on this computer — no need to type credentials",
    "带调试端口启动客户端，在它的界面里调它自己的签到接口；窗口最小化也能跑": "Starts the client with a debug port and calls its own check-in API from inside; works with the window minimized",
    "让运行中的 WorkBuddy 客户端用它自己的登录态发请求，aiControl 不接触凭据": "Lets the running WorkBuddy client send requests with its own session; aiControl never touches the credentials",
    "按窗口比例坐标或无障碍树里的文字点击，给没有调试端口的界面用；需要已解锁的桌面": "Clicks by window-relative coordinates or text in the accessibility tree, for interfaces without a debug port; needs an unlocked desktop",
    "解开 WorkBuddy 5.6.2+ 加密保存的登录态（内存扫描 / --inspect，逐次确认）": "Decrypts WorkBuddy 5.6.2+ encrypted sessions (memory scan / --inspect, confirmed each time)",
    "每次经客户端通道的操作截一张图，保留 7 天": "Takes a screenshot of every client-channel action, kept for 7 days",
    "把本机客户端切到指定账号": "Switches the local client to a chosen account",
    "把账号池的额度以 OpenAI / Anthropic / Codex 兼容协议暴露给本机其他工具，路径前缀 /gateway，默认关闭": "Exposes the account pool's quota to other local tools via OpenAI / Anthropic / Codex-compatible protocols, path prefix /gateway, off by default",
    "站点只认浏览器会话、返回质询页或 HTML 时，用系统 Edge / Chrome 补上": "Falls back to system Edge / Chrome when a site only accepts browser sessions or returns a challenge page or HTML",
    "安卓 App 在应用内打开平台登录页，登录后自动读取登录态并回到面板；桌面端和浏览器模式改用系统浏览器登录": "The Android app opens the platform's login page in-app and reads the session after login; desktop and browser modes use the system browser instead",
    "登录失效、被渠道拦截（11-128）、账号没有填凭据这三种情况，改由本机已登录的客户端去签到。冷却和普通失败不会触发。客户端通道没有用过真实账号核对，建议先手动试一次。": "In three cases — session expired, blocked by the channel (11-128), or no credentials filled in — check in through the local signed-in client instead. Cooldowns and ordinary failures don't trigger it. The client channel hasn't been tried with a real account; run it once by hand first.",
    "接管要求客户端带着调试端口启动；它已经在运行时默认只提示、不动它。打开后 aiControl 会先退出它再重新启动，签完保持运行 —— 会打断正在进行的对话。": "Taking over requires the client to start with a debug port; when it is already running we only warn and leave it alone. With this on, aiControl quits it and starts it again, leaving it running afterwards — any ongoing conversation is interrupted.",
    "领取已完成任务的奖励，并接下还没接的任务；不伪造任务进度": "Claims rewards for completed tasks and accepts tasks not yet taken; never fakes progress",
    "同一组任务接口换小程序渠道头再查一遍：部分任务只在这个渠道下发；账号没开这个通道时自动跳过": "Queries the same task API again with the mini-program channel header: some tasks are only offered there; skipped when the account hasn't enabled that channel",
    "活动页里已完成且没入账的任务奖励；只领已完成项，不伪造浏览或对话进度": "Uncredited rewards for completed activity-page tasks; only claims completed items, never fakes browsing or chat progress",
    "新手礼包、一次性补偿积分：先查状态，有可领的才发领取请求": "Newcomer gift packs and one-off compensation points: checks status first and only claims what's available",
    "领回已到达的旅行礼物，Buddy 空闲时派去第一个地点": "Collects travel gifts that have arrived and sends Buddy to the first destination when idle",
    "还没有 Buddy 时同意协议并领养第一只（不伪造活跃上报；门槛未达标时今日跳过）": "Accepts the terms and adopts the first Buddy when you don't have one yet (no fake activity reports; skipped today if the threshold isn't met)",
    "用能量开 Buddy 盲盒：能量够才开，每轮最多开一次（消耗能量，不可逆）": "Opens a Buddy blind box with energy: only when there's enough, at most once per run (spends energy, irreversible)",
    "用补登卡补上本月断签的日子，每次运行最多用一张": "Uses a make-up card for a missed day this month, at most one per run",
    "兑换已解锁的连登档位（入门 7 天 / 进阶 14 天 / 巅峰 28 天）": "Redeems unlocked streak tiers (Starter 7 days / Advanced 14 days / Peak 28 days)",
    "用掉一次抽奖机会，每次运行最多开一次": "Uses one draw chance, at most once per run",
    "剩余天数到了紧急 / 预警阈值时提醒，同一笔只提醒一次": "Reminds when days left hit the critical / warning threshold, once per expiry",
    "要人处理的失败当场报；还会自动补跑的等当天补跑结束仍没成才报": "Failures that need a human are reported right away; ones that will auto-retry are only reported if still unresolved when today's retries end",
    "账号需要重新登录，同一账号当天只报一次": "The account needs to log in again; reported once per account per day",
    "平台限制了账号，任务不再调度它": "The platform restricted the account; tasks stop scheduling it",
    "不能自动续期的登录凭证快到期时提醒": "Reminds when a credential that can't be auto-renewed is about to expire",
    "上游按请求指纹拦截（11128）或回了 200 空内容时提醒；前者会让该池冷却 10 分钟": "Reminds when the upstream blocks a request by fingerprint (11128) or returns an empty 200; the former cools the pool down for 10 minutes",
    "每天一份当天汇总；全部正常时也只有这一条": "One daily summary a day; it's the only message even when everything is normal",
    "预检": "Pre-check",
    "关闭客户端": "Stop client",
    "备份当前": "Back up current",
    "还原快照": "Restore snapshot",
    "重启客户端": "Restart client",
    "校验身份": "Verify identity",
    "回滚": "Roll back",
    "与标记不一致": "Doesn't match the marker",
    "未登录": "Not logged in",
    "未识别": "not detected",
    "未找到可执行文件": "Executable not found",
    "未运行": "Not running",
    "当前登录": "Signed in",
    "只读": "Read-only",
    "已建档": "Snapshots",
    "快照按账号两代备份 + last": "Two snapshot generations per account + last",
    "登录态目录": "Session folder",
    "只在本机生效": "Only works on this computer",
    "这台机器没装这个客户端": "This client isn't installed on this machine",
    "还没有建档的账号：先在客户端登录账号，再点「为当前账号建档」": "No snapshots yet: sign in to an account in the client, then click “Snapshot current account”",
    "回滚到上一个账号": "Roll back to previous account",
    "为当前账号建档": "Snapshot current account",
    "客户端已保存的账号档案": "Account profiles saved in the client",
    "在客户端里登录过的账号会自动出现在这里，可直接切换": "Accounts signed in to in the client show up here automatically and can be switched to directly",
    "已保存登录态": "session saved",
    "没有保存 Cookie": "no saved cookies",
    "切换到此账号": "Switch to this account",
    "缺少 Cookie，请重新登录": "Missing cookies — sign in again",
    "未绑定账号": "No account bound",
    "当前标记": "Current marker",
    "未知": "unknown",
    "绑定账号": "Bind account",
    "这台设备不支持登录态切换：只有 Windows 桌面端能操作客户端登录态": "Switching sessions isn't supported on this device: only the Windows desktop app can switch client sessions",
    "怎么用": "How it works",
    "整文件快照还原，不解密、不改写客户端登录态": "Whole-file snapshot restore — no decryption, no rewriting of the client session",
    "没有检出可切换的客户端（Trae / WorkBuddy / CodeBuddy / Qoder / 豆包 / 百度搭子）": "No switchable clients found (Trae / WorkBuddy / CodeBuddy / Qoder / Doubao / Baidu DuMate)",
    "关闭这个客户端": "stop this client",
    "这条快照归哪个账号（uid）": "Which account (uid) is this snapshot for",
    "客户端里的账号标识": "The account id in the client",
    "uid 是客户端登录态里的账号标识，不是 aiControl 的账号 ID；下面可以选一个 aiControl 账号绑定，方便以后看卡片": "uid is the account identifier in the client session, not aiControl's account ID; below you can bind an aiControl account to make the card easier to read",
    "绑定到 aiControl 账号（可选）": "Bind to an aiControl account (optional)",
    "不绑定": "Don't bind",
    "客户端里没保存的内容会丢失。": "Unsaved work in the client will be lost.",
    "确认建档": "Snapshot now",
    "知道了": "Got it",
    "先填 uid": "Enter a uid first",
    "建档完成": "Snapshot saved",
    "建档失败": "Snapshot failed",
    "正在切换…": "Switching…",
    "切换完成": "Switch complete",
    "切换失败": "Switch failed",
    "aiControl 账号": "aiControl account",
    "绑定": "Bind",
    "先选一个账号": "Pick an account first",
    "已回滚": "Rolled back",
    "回滚失败": "Rollback failed",
    "回滚到上一个账号？会还原切换前的 last 快照并重启客户端。": "Roll back to the previous account? The last snapshot from before the switch is restored and the client is restarted.",
    "还没有余额快照": "No balance snapshot yet",
    "管理员": "Admin",
    "普通用户": "User",
    "改角色": "Change role",
    "重置密码": "Reset password",
    "用户管理": "User management",
    "用户": "User",
    "角色": "Role",
    "创建时间": "Created",
    "最近登录": "Last login",
    "还没有用户": "No users yet",
    "新建用户": "New user",
    "登录用户名": "Login username",
    "初始密码": "Initial password",
    "创建用户": "Create user",
    "转移": "Transfer",
    "孤儿数据": "Orphan data",
    "用户已删除但业务数据还在，仅管理员可见": "The user is deleted but their data is still here; admins only",
    "账号 / 任务": "Accounts / Tasks",
    "签到 / 流水": "Check-ins / Ledger",
    "总量": "Total",
    "可以转给现有用户，或直接清空；清空不可恢复。": "Transfer it to an existing user, or clear it — clearing is irreversible.",
    "审计日志": "Audit log",
    "按用户名筛选": "Filter by username",
    "如 login / user.create": "e.g. login / user.create",
    "筛选": "Filter",
    "重置": "Reset",
    "详情": "Details",
    "来源 IP": "Source IP",
    "没有匹配的审计日志": "No matching audit entries",
    "全局设置": "Global settings",
    "开放注册": "Allow registration",
    "会话有效期（天）": "Session lifetime (days)",
    "会话天数改动后，之后新登录的会话按新设置过期；已有会话的有效期不变。": "Changing the session lifetime applies to sessions created afterwards; existing sessions keep their expiry.",
    "注册开关由服务端控制，客户端只保存这个标志。": "The registration switch is enforced by the server; the client only stores this flag.",
    "只有管理员可以查看用户与审计": "Only admins can view users and the audit log",
    "暂无抽奖活动": "No lottery campaigns yet",
    "选择百度搭子账号": "Select a Baidu DuMate account",
    "还没有可用的百度搭子账号": "No Baidu DuMate account available yet",
    "正在加载官方抽奖转盘…": "Loading the official prize wheel…",
    "请先在账号页添加百度搭子账号": "Add a Baidu DuMate account on the Accounts page first",
    "官方抽奖转盘加载超时，请刷新页面重试": "The official prize wheel timed out loading — refresh the page and try again",
    "出站代理": "Outbound proxy",
    "直连（不使用代理）": "Direct connection (no proxy)",
    "HTTP 接口、网关上游与官方抽奖代理走此出口；未绑定、停用或到期时自动直连。": "HTTP APIs, gateway upstreams and the official lottery proxy use this route; unbound, disabled or expired proxies fall back to direct.",
    "保存代理": "Save proxy",
    "出站代理池": "Outbound proxy pool",
    "按账号绑定 HTTP(S) / SOCKS5 代理；地址中的用户名密码加密保存且不回显": "Bind HTTP(S) / SOCKS5 proxies per account; credentials in the URL are encrypted and never shown",
    "批量导入": "Bulk import",
    "新建代理": "New proxy",
    "批量导入代理": "Bulk import proxies",
    "导入": "Import",
    "先粘贴至少一行代理": "Paste at least one proxy line first",
    "新建出站代理": "New outbound proxy",
    "代理名称": "Proxy name",
    "代理地址": "Proxy URL",
    "到期日（可选）": "Expiry date (optional)",
    "到期后自动停止使用并回退直连；面板在 3 天内提示": "Once expired it is disabled and traffic falls back to direct; the panel warns within 3 days",
    "保存后不会显示完整地址；需要换地址时请新建或重新填写。": "The full URL will not be shown again; create a new proxy or enter a new URL to change it.",
    "代理名称和地址都要填写": "Proxy name and URL are required",
    "代理已创建": "Proxy created",
    "检测出口": "Test egress",
    "代理已停用，绑定账号回退直连": "Proxy disabled; bound accounts fall back to direct",
    "代理已启用": "Proxy enabled",
    "代理只接管 HTTP 接口、网关上游与官方抽奖代理；依赖本机客户端窗口或浏览器配置的通道仍使用该客户端的网络。停用或到期后，绑定账号自动回退直连。": "The proxy covers HTTP APIs, gateway upstreams and the official lottery proxy; client-window and browser-profile channels use their own network. Disabled or expired proxies fall back to direct automatically.",
    "还没有代理。新建后在账号详情里绑定到具体账号。": "No proxies yet. Create one, then bind it to an account from the account details.",
    "尚未检测": "Not tested yet",
    "出站代理已保存": "Outbound proxy saved",
    "账号已恢复直连": "Account restored to direct connection",
    "可留空直连；代理在「设置 → 出站代理池」管理": "Leave empty for direct; manage proxies in Settings → Outbound proxy pool",
    "关联冷却（分钟）": "Related cooldown (minutes)",
    "账号被平台判为受限时，同平台、同一代理出口的其它账号在网关选号里避让这么久；0 = 关闭。改小或关闭只影响之后新触发的冷却，已经挂着的到点自动恢复，也可以在「API 网关」页手动解除": "When the platform restricts an account, other accounts of the same platform on the same proxy exit stay out of gateway selection for this long; 0 = off. Lowering or turning it off only affects cooldowns raised from then on — ones already in place expire on their own, or can be lifted by hand on the API gateway page",
    "保存关联冷却时长": "Save related cooldown",
    "关联冷却时长已保存": "Related cooldown duration saved",
    "关联冷却时长要填 0 到 10080 之间的整数（分钟）": "Related cooldown must be a whole number of minutes from 0 to 10080",
    "DNS 解析（DoH）": "DNS resolution (DoH)",
    "直连上游时用 DNS over HTTPS 解析出 IP 再连接，保留 SNI 与 Host": "Resolve upstream hostnames over DNS-over-HTTPS and connect by IP, keeping SNI and Host",
    "打开后，适配器与网关上游的直连请求先用 DoH 把域名解析成 IP，再按 IP 建连（TLS 仍按原域名校验、Host 头仍是原域名）。绑了出站代理的账号交给代理解析，不走这里；DoH 失败、超时或没有记录时自动退回系统 DNS。结果按记录 TTL 缓存（30 秒到 1 小时），失败结果缓存 30 秒。": "When on, direct adapter and gateway requests resolve the hostname over DoH and connect by IP (TLS still verifies the original hostname and Host stays the same). Accounts bound to an outbound proxy are resolved by the proxy instead. If DoH fails, times out or returns no records, the system DNS is used as before. Answers are cached for the record TTL (30 s to 1 h), failures for 30 s.",
    "开启 DoH 解析": "Enable DoH resolution",
    "只对没绑代理的上游请求生效：适配器（签到 / 余额 / 探测）与网关上游": "Only affects upstream requests without a proxy: adapters (check-in / balance / probe) and the gateway upstream",
    "地址族": "Address family",
    "auto：IPv4 优先，没有 IPv4 再试 IPv6": "auto: IPv4 first, IPv6 if there is no IPv4",
    "v4：只用 IPv4": "v4: IPv4 only",
    "v6：只用 IPv6": "v6: IPv6 only",
    "DoH 地址": "DoH endpoint",
    "填返回 Status / Answer 的 JSON 接口（GET ?name=…&type=A|AAAA）；默认阿里 DNS 的 223.5.5.5，用 IP 访问不依赖系统 DNS": "A JSON endpoint returning Status / Answer (GET ?name=…&type=A|AAAA); defaults to AliDNS at 223.5.5.5, reached by IP so it does not depend on system DNS",
    "改完点保存；正在跑的请求不受影响。": "Click save after editing; requests already in flight are not affected.",
    "保存 DNS 设置": "Save DNS settings",
    "DoH 地址要以 https:// 开头": "The DoH endpoint must start with https://",
    "DNS 设置已保存": "DNS settings saved",
    "云端同步（WebDAV）": "Cloud sync (WebDAV)",
    "每天自动备份之后，再把一份口令加密的备份上传到你自己的 WebDAV 目录（网盘、NAS 都支持这个协议）。换一台设备填同样的地址和同步口令，就能在下面列出云端的备份并还原。只动自己上传的 aicontrol-sync- 开头的文件，目录里的其它东西不读不删。": "After the daily local backup, a passphrase-encrypted copy is uploaded to your own WebDAV folder (most cloud drives and NAS boxes speak this protocol). On another device, enter the same address and sync passphrase to list the cloud backups below and restore one. Only files we uploaded ourselves (aicontrol-sync-*) are touched; nothing else in the folder is read or deleted.",
    "WebDAV 目录地址": "WebDAV folder URL",
    "WebDAV 账号（没有就留空）": "WebDAV username (leave empty if none)",
    "WebDAV 密码": "WebDAV password",
    "同步口令（加密云端备份，换设备还原时要用）": "Sync passphrase (encrypts cloud backups; needed to restore on another device)",
    "云端保留最近几份": "Copies to keep in the cloud",
    "开启定时同步": "Enable scheduled sync",
    "备份包含凭据": "Include credentials in the backup",
    "测试连接": "Test connection",
    "立即同步": "Sync now",
    "刷新列表": "Refresh list",
    "还原时覆盖本机": "Overwrite this device when restoring",
    "定时同步跟着上面的自动备份时间走：先在那里填好每天备份时间。": "Scheduled sync follows the automatic backup time above: set the daily backup time there first.",
    "云端目录里还没有同步备份。": "The cloud folder has no synced backups yet.",
    "还没有同步过": "Not synced yet",
    "云端备份": "Cloud backups",
    "云端保留份数要在 1–60 之间": "Copies to keep must be a whole number from 1 to 60",
    "用选中的云端备份还原？确定 = 只补本机没有的账号和设置；勾了「还原时覆盖本机」则是整库覆盖，当前的账号、设置、自定义平台与网关 Key 会被替换。": "Restore from the selected cloud backup? OK = only add accounts and settings this device is missing; with “Overwrite this device when restoring” ticked the whole library is replaced, including accounts, settings, custom platforms and gateway keys.",
"网关开关与选号策略是整台设备的设置，多用户下由管理员修改。": "The gateway switch and routing strategy are device-wide settings; in multi-user mode only an administrator can change them.",
    "能力（可空）ctx=128k out=8k reasoning": "Capabilities (optional): ctx=128k out=8k reasoning"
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
    ],
    [
      "^瞬时错误会每 5 分钟自动重发一次，最多 (\\d+) 次$",
      "Transient errors are resent automatically every 5 minutes, up to $1 times"
    ],
    [
      "^自动重试 (\\d+/\\d+)$",
      "auto-retry $1"
    ],
    [
      "^最近 (\\d+) 条$",
      "Latest $1"
    ],
    [
      "^编辑自定义平台 · (.+)$",
      "Edit custom platform · $1"
    ],
    [
      "^模板只允许 https，且不能指向本机或链路本地地址（内网自建服务可以）。凭据字段决定「添加账号」里要填什么，(\\s+)模板里的$",
      "Templates must use https and can't point at this machine or link-local addresses (a self-hosted service on the LAN is fine). Credential fields decide what gets filled in under “Add account”,$1in the template"
    ],
    [
      "^。(\\s+)余额字段$",
      ".$1The balance field"
    ],
    [
      "^请求模板不是合法 JSON：(.+)$",
      "The request template isn't valid JSON: $1"
    ],
    [
      "^测试模板 · (.+)$",
      "Test template · $1"
    ],
    [
      "^余额 ([\\d.,-]+)$",
      "balance $1"
    ],
    [
      "^到账 ([\\d.,-]+)$",
      "credited $1"
    ],
    [
      "^已有 (\\d+) 份自动备份$",
      "$1 automatic backups exist"
    ],
    [
      "^已选文件：(.+)$",
      "Selected file: $1"
    ],
    [
      "^(\\d+)\\. (.+)$",
      "$1. $2",
      [
        2
      ]
    ],
    [
      "^(上移|下移)(.+)$",
      "$1 $2",
      [
        1,
        2
      ]
    ],
    [
      "^含凭据（(\\d+) 个）$",
      "with credentials ($1)"
    ],
    [
      "^新增 (\\d+)$",
      "$1 new"
    ],
    [
      "^同名 (\\d+)$",
      "$1 same name"
    ],
    [
      "^本机没有的 (\\d+)$",
      "$1 not on this machine"
    ],
    [
      "^模型路由 (\\d+) 条$",
      "$1 model routes"
    ],
    [
      "^网关设置 (\\d+) 项$",
      "$1 gateway settings"
    ],
    [
      "^对不上账号 (\\d+)$",
      "$1 unmatched"
    ],
    [
      "^缺平台：(.+)$",
      "Missing platforms: $1"
    ],
    [
      "^有 (\\d+) 条 Key 的账号白名单在备份里对不上账号（账号不在备份里，或缺平台 / 别名），还原时会跳过这几条。$",
      "$1 key allowlists in the backup don't match any account (the account isn't in the backup, or lacks platform / alias); these are skipped when restoring."
    ],
    [
      "^有 (\\d+) 个账号的凭据在导出的机器上就解不开（多半是数据目录换过机器、没带上 \\.secret\\.key），还原后这些账号要重新填写凭据。$",
      "$1 accounts' credentials couldn't be decrypted on the exporting machine either (most likely the data directory moved machines without .secret.key); credentials must be entered again for these accounts after restoring."
    ],
    [
      "^(\\d+) 份加密$",
      "$1 encrypted"
    ],
    [
      "^(\\d+) 份明文$",
      "$1 in plaintext"
    ],
    [
      "^(\\d+) 个文件$",
      "$1 files"
    ],
    [
      "^数据目录 (.+)$",
      "Data directory $1"
    ],
    [
      "^合计 (.+)$",
      "$1 in total"
    ],
    [
      "^可真实签到 (\\d+)$",
      "$1 with real check-in"
    ],
    [
      "^待实装 (\\d+)$",
      "$1 pending"
    ],
    [
      "^其他 (\\d+)$",
      "$1 other"
    ],
    [
      "^用自动备份 (.+) 覆盖还原？当前的账号、设置与自定义平台会被替换。$",
      "Replace-restore from the automatic backup $1? The current accounts, settings and custom platforms will be replaced."
    ],
    [
      "^其中 (\\d+) 个带凭据，(\\d+) 个本来就没填$",
      "$1 with credentials, $2 that never had any"
    ],
    [
      "^含 Key 的账号白名单 (\\d+) 条$",
      "Includes $1 key account allowlists"
    ],
    [
      "^已清除(.+)$",
      "Cleared $1",
      [
        1
      ]
    ],
    [
      "^用了 (\\d+) 秒$",
      "took $1 s"
    ],
    [
      "^连签 (\\d+) 天$",
      "$1-day streak"
    ],
    [
      "^加油站积分 ([\\d.,-]+)$",
      "$1 station points"
    ],
    [
      "^点击位置：屏幕 \\((.+?)\\)。窗口没显示出来时截到的是黑屏。$",
      "Click position: screen ($1). The screenshot is black when the window isn't shown."
    ],
    [
      "^第一次用：在客户端里登录账号 A → 回到这里点「为当前账号建档」；再换 B 登录 → 再建档。\\s+之后每个已建档账号都能一键切换：流程是「关闭客户端 → 备份当前 → 清残留 → 还原目标快照 → 重启 → 校验身份」，\\s+失败自动回滚。切换会关闭并重启客户端，里面的未保存内容可能丢失。\\s+快照可能有绑定本机与 Windows 用户的内容（DPAPI / safeStorage），换机器后无法还原。$",
      "First time: sign in to account A in the client → come back and click “Snapshot current account”; then sign in to B → snapshot again. After that any snapshotted account can be switched in one click: the flow is “stop the client → back up current → clean residue → restore target snapshot → restart → verify identity”, rolling back automatically on failure. Switching stops and restarts the client, so unsaved work in it may be lost. Snapshots may be tied to this machine and Windows user (DPAPI / safeStorage) and can't be restored on another machine."
    ],
    [
      "^这台机器没装：(.+?)。\\s+装了之后会自动出现在这里；路径不对可以在数据目录的 switcher-clients/ 下放一份同名覆盖配置。$",
      "Not installed on this machine: $1. Once installed it shows up here automatically; if a path is wrong, put an override config with the same name under switcher-clients/ in the data directory."
    ],
    [
      "^建档会先$",
      "Taking a snapshot first "
    ],
    [
      "^再读它的登录态文件（防止文件锁下拷贝出坏快照），读完自动重启。\\s+当前探测到客户端登录的是：$",
      "its session files (so file locks can't produce broken copies), then restarts it automatically. The client is currently signed in to: "
    ],
    [
      "^（(.+?)）。$",
      "($1).",
      [
        1
      ]
    ],
    [
      "^把快照$",
      "Snapshot"
    ],
    [
      "^绑到账号库里的某条账号，卡片上就会显示它的别名。$",
      "binds it to an account in the library so the card shows its alias."
    ],
    [
      "^为 (.+?) 建档$",
      "Snapshot $1",
      []
    ],
    [
      "^切换到账号 (.+?)？\\n\\n会关闭并重启「(.+?)」，客户端里未保存的内容可能丢失。\\n失败会自动回滚到切换前的登录态。$",
      "Switch to account $1?\n\nThe client “$2” will be closed and restarted; unsaved work in it may be lost.\nOn failure the previous session is restored automatically."
    ],
    [
      "^关闭 → 备份 → 还原 → 重启 → 校验，通常 10–40 秒。请不要同时操作客户端。$",
      "Stop → back up → restore → restart → verify, usually 10–40 seconds. Please don't use the client while this runs."
    ],
    [
      "^探测 (.+)$",
      "Check: $1"
    ],
    [
      "^共 (\\d+) 个账号$",
      "$1 account(s)"
    ],
    [
      "^共 (\\d+) 条$",
      "$1 in total"
    ],
    [
      "^孤儿数据加载失败：(.+)$",
      "Failed to load orphan data: $1"
    ],
    [
      "^加载失败：(.+)$",
      "Failed to load: $1"
    ],
    [
      "^账号 (\\d+) · 任务 (\\d+)$",
      "Accounts $1 · Tasks $2"
    ],
    [
      "^签到 (\\d+) · 流水 (\\d+)$",
      "Check-ins $1 · Ledger $2"
    ],
    [
      "^第 (\\d+)/(\\d+) 页$",
      "Page $1/$2"
    ],
    [
      "^关联冷却：同出口账号 #(\\d+) 受限$",
      "Related cooldown: account #$1 on the same exit is restricted"
    ],
    [
      "^已解除「(.+)」的冷却：同出口 (\\d+) 个账号的关联冷却一并解除，放回账号池$",
      "Lifted the cooldown for “$1”; the related cooldown of $2 account(s) on the same exit is lifted too — back in the pool"
    ],
    [
      "^已解除「(.+)」的关联冷却：同出口 (\\d+) 个账号一起放回账号池$",
      "Lifted the related cooldown for “$1”; $2 account(s) on the same exit are back in the pool"
    ],
    [
      "^已解除「(.+)」的冷却，同出口 (\\d+) 个账号的关联冷却一并解除$",
      "Lifted the cooldown for “$1”; the related cooldown of $2 account(s) on the same exit is lifted too"
    ],
    [
      "^已解除「(.+)」带出的关联冷却：同出口 (\\d+) 个账号一起放回账号池$",
      "Lifted the related cooldown raised by “$1”; $2 account(s) on the same exit are back in the pool"
    ],
    [
      "^关联冷却 (\\d+) 个$",
      "related cooldown: $1"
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
      "^上次同步：(.+?) · (.*)$",
      "Last sync: $1 · $2"
    ]
  ]
};
