# 前端口径展示对齐 + i18n 补齐设计（2026-12-25）

> 编号：F165（前端口径展示三处对齐 + i18n + 契约测试）。

范围：`frontend/dist/js/**`、`docs/**`、`backend/tests/**`（新增契约测试）。不改 `backend/app/**`，不动 `api/accounts.py` / `services/export_service.py`。

## 1. 小浣熊打卡天数口径：累计打卡 ≠ 连续

**后端真实返回**（已核对，不改后端）：
- `backend/app/services/xhx_tasks.py` `overview()`（约 730-741 行）给面板返回：
  - `streak_days`：优先 `_platform_checkin_days(account_id)`（取最近一条社区记录的 `detail.total_checkin_days`，平台日历/资产真值）；
  - `streak_source`：有平台记录为 `"platform_checkin"`，否则回退本机每日积分连续天数 `"local_daily_points"`；
  - `daily_points_streak`：本机 `daily_points` 任务连续完成天数（辅助字段）。
- `backend/app/services/xhx_tasks.py` `_sync_daily_checkin()`（约 480-504 行）：同步到签到记录时，`detail.streak_source` 写 `"platform_checkin"` 或 `"local"`，`streak_days` 写平台累计天数或本机推算值。
- `backend/app/services/checkin_service.py` `account_overview()`（约 769-780 行）把最近一条记录的 `detail_json.streak_source` 原样透传成账号列表的 `streak_source`（值可能是 `platform_checkin` / `local` / `reported`）。
- `backend/app/services/checkin_board.py` `_item()` 同样透传 `streak_source`。
- `backend/app/services/task_visualization.py` `_xhx_block()` 汇总只透传 `streak_days`（**未带 `streak_source`**，列入「需后端配合」）。

**面板当前显示（改前）**：
- `pages/xhx-tasks.js`：硬编码「累计打卡 ${a.streak_days || 0} 天」，不区分来源；上一轮工作树草稿改成 platform_checkin 用「累计打卡」、其余显示「连续打卡 N 天」。
- `pages/accounts.js` `streakText()`：`streak_source === 'local'` 显示「本期 N」`，其余一律「连续 N」→ `platform_checkin` 被误标成「连续」；账号详情摘要同样 `local ? 本期累计 : 连续签到`。
- `pages/credits.js` 账号概览行：`local ? 本期累计 : 连续签到`，`platform_checkin` 误标「连续签到」。
- `pages/checkins.js` `ckFacts()`：固定标签「连签天数」，`platform_checkin` 没有来源徽标。

**改后显示（前端统一口径）**：
- 在 `js/ui.js` 增加共享函数 `streakLabel(source, fallback)`：
  - `platform_checkin` →「累计打卡」；
  - `local` / `local_daily_points` →「本期累计」；
  - 其它（`reported`）→ `fallback`（列表「连续」/ 详情「连续签到」/ 看板「连签天数」）。
- `pages/xhx-tasks.js` `xhxStreakLabel(a)`：`platform_checkin` →「累计打卡 N 天」；否则「本机连续打卡 N 天」（不冒充平台累计）。
- `pages/accounts.js`：列表 `platform_checkin` →「累计打卡 N」；`local/local_daily_points` →「本期 N」；其余「连续 N」。详情摘要用 `streakLabel(a.streak_source, '连续签到')`。
- `pages/credits.js` 概览行同上；小字来源：平台累计 ->「平台累计打卡天数」，本机 ->「本机按签到记录数」，其余「平台上报」。
- `pages/checkins.js` `ckFacts()`：标签用 `streakLabel(x.streak_source, '连签天数')`；`platform_checkin` 加「平台累计」徽标（title 平台侧累计打卡天数）。
- `pages/task-visual.js`：维持「累计打卡 N 天」（与需求一致；因后端汇总未带 `streak_source`，无法本地/平台区分，列入「需后端配合」）。

## 2. CodeArts 当日到期额度与已用/剩余展示

**后端真实返回**：
- `backend/app/adapters/codearts.py`：capabilities 只有 `("probe", "checkin", "balance")`，**没有公开的 `points_detail`**（已读一次确认）。`GET /api/accounts/{id}/points` 在 `api/accounts.py` 里仅当适配器有 callable `points_detail` 才返回明细，所以 CodeArts 走该接口返回 `supported=false`（积分中心显示本地记账）。
- CodeArts `_balance()`（约 444-455 行）返回 `AdapterResult.detail`：
  - `points` = remain（平台真实剩余，优先 `package_credit_remain`）
  - `total` = package_credit_amount
  - `used` = package_credit_used
  - `expiring` = package_credit_expiring_amount（当日签到所得、次日过期的额度）
  - `expire_at` = 到期日（有则带）
- `_probe()` / `_checkin()` 都经 `_with_balance(detail_keys=("total","used","expire_at","expiring"))` 把上述字段写进结果 detail；`checkin_service._record_detail()` 把 result.detail 原样写进 `checkin_records.detail_json`（除 `credential_update`），所以账号详情读 `API.checkins(id)` 的最新记录即可拿到这些字段。

**面板当前显示（改前）**：`pages/accounts.js` `checkinResultSection()` 只显示积分变化、通道与消息，`total/used/expiring` 完全没展示；`realPointsBody()` 对 CodeArts 不会被调用（points 接口 supported=false）。

**改后显示**：`js/ui.js` 新增 `checkinBalanceSummary(detail)`：仅当 detail 带 `total` / `used` / `expiring` 时才输出一行「余额口径」，展示：
`剩余 points · 总额 total · 已用 used · 当日到期额度 expiring · 到期 expire_at`。
`pages/accounts.js` `checkinResultSection()` 在最新签到结果卡里渲染（`余额口径` 标签 + 该行）；无这些字段的平台不显示空行。数字按最多两位小数展示。

## 3. 签到来源标注（platform_client / cdp）

**后端真实返回**：
- `backend/app/services/xhx_tasks.py`（约 240-270、316-320 行）：每日积分经桌面客户端（channel=`cdp`）领取时，`detail.source="platform_client"`、`detail.source_label` 为「平台客户端领取」/「平台客户端回读已到账」；HTTP 路径为 `http` + `http_grant` / `platform_already` / `http_failed`。
- `checkin_service.sync_claim_record()` 把 `detail` 与 `channel` 写入 `checkin_records`（record_detail 含 `source` / `source_label`，channel 列 = cdp/http）。
- `checkin_board._item()` 返回 `channel` 与完整 `detail`；`API.checkins(id)` 返回记录的 `detail_json`。

**面板当前显示（改前）**：`pages/checkins.js` `ckChannelChip()` 只显示通道（cdp ->「客户端接管」），不显示来源；`pages/accounts.js` `channelChip()` / 历史表 `via` 同样只显示通道。`CHANNEL_NAME` / `CK_CHANNEL` 没有 `platform_client` 兜底。

**改后显示**：`js/ui.js` 新增 `signinSourceLabel(detail)`（优先 `detail.source_label`，否则按 `detail.source` 映射：`platform_client` ->「平台客户端领取」、`http_grant` ->「HTTP 每日积分发放」、`platform_already` ->「平台已到账」、`http_failed` ->「HTTP 领取失败」）和 `signinSourceChip(detail)`（带 `data-signin-source`）。
- `pages/checkins.js`：`ckChannelChip()` 在通道徽标后追加来源徽标；筛选搜索纳入来源文案；`ckDetails()` 列出 `source`。`CK_CHANNEL` 补 `platform_client` 兜底。
- `pages/accounts.js`：`channelChip(channel, detail)` 追加来源徽标；账号详情完整签到历史行 `via` 追加来源徽标；`CHANNEL_NAME` 补 `platform_client` 兜底。

## 4. i18n 补齐

`frontend/dist/js/i18n-en.js`：
- exact 新增：`当日到期额度`、`余额口径`、`平台累计`、`平台累计打卡天数`、`平台侧累计打卡天数`、`平台侧累计打卡天数（小浣熊社区日历真值）`、`平台客户端`、`平台客户端领取`、`平台客户端回读已到账`、`HTTP 每日积分发放`、`平台已到账`、`HTTP 领取失败`、`这次签到 / 每日积分的来源`、`当日到期额度：平台返回的 package_credit_expiring_amount（签到所得当日额度次日过期）`。
- pattern：`^累计打卡 (\d+) 天$` → `$1 total check-ins`；`^本机连续打卡 (\d+) 天$` → `$1-day local streak`（替换上一轮草稿里未使用的「连续打卡」条目/正则）。
- 已有词条沿用：`剩余`/`总额`/`已用`/`到期`/`累计打卡`/`本期累计`/`本期`/`连签天数`/`平台上报`/`本机统计`/`连续签到`/`本机按签到记录数`/`已从浏览器登录态导入`。

## 5. 契约测试（新增 `backend/tests/test_fe_docs_display_alignment.py`）

按现有约定：临时数据目录 `.testdata-fecontract`、`init_db/reset_data`；前端行为用 node + `vm` 直接加载真实页面 JS 调用函数（没装 node 则 skip，与 `test_i18n.py` 一致）：
1. **小浣熊累计口径**：真实 `xhx_tasks.overview()` 造「platform_checkin」与「local_daily_points」两种账号；断言后端字段值；把后端返回对象喂给 node 里真实的 `xhxStreakLabel` / `streakText` / `ckFacts`，断言 platform_checkin 显示「累计打卡 N 天」且不含「连续 N 天」，本机回退显示「本机连续打卡」/「本期」。
2. **CodeArts 余额口径**：真实 `codearts.parse_stats()` + 按 `_balance()` 同构组装 detail；断言字段；喂给 node 里真实 `checkinBalanceSummary`，断言输出含「剩余 50 / 总额 350 / 已用 300 / 当日到期额度 50 / 到期 2026-12-26」；字段缺失时输出空串。
3. **签到来源口径**：真实 `checkin_service.sync_claim_record()` 落一条 channel=cdp、detail.source=platform_client / source_label=平台客户端领取、streak_source=platform_checkin 的记录；真正 `checkin_board.board()` 读取后断言字段；喂给 node 里真实 `channelChip` / `ckChannelChip` / `ckFacts`，断言同时出现「客户端接管」与「平台客户端领取」，以及「累计打卡」。
4. **i18n 模式**：node 加载真实 `i18n-en.js` + `i18n.js` 核心，断言新增动态句与词条翻译生效。

## 6. 需后端配合（本批不改 `backend/app/**`）

1. `task_visualization.py` `_xhx_block()` 的小浣熊账号 summary 只带 `streak_days`，缺 `streak_source` / `daily_points_streak`，`task-visual.js` 无法区分平台累计与本机回退（当前统一显示「累计打卡」，回退场景可能误导）。
2. `CodeArtsAdapter` 无 `points_detail`：`/api/accounts/{id}/points` 返回 `supported=false`，积分中心/账号详情「平台真实积分」块看不到余额；本批改为在签到记录 detail 里展示 `total/used/remaining/expiring`。若要积分中心也显示 CodeArts 余额/到期明细，需要后端给 CodeArts 实现 `points_detail` 或让账号积分接口回落到 `balance()`。
3. `notifier.py` 通知文案「最长连登：… 连续 N 天」对 `platform_checkin` 记录仍说「连续」，若要统一口径需后端按 `streak_source` 换词。
4. `index.html` 的 JS 版本查询串（`?v=`）不在本批改动范围，未更新，浏览器缓存可能延迟生效。
5. `backend/app/services/export_service.py` 的「连签天数」CSV 列名未改（本批限制不动导出）。
