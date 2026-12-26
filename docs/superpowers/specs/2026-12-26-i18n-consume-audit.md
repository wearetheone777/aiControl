# 消耗闸 / 每日账目自检 / 凭据续期：前端词条补齐记录（2026-12-26）

## 1. i18n 机制

- 中文是面板源语言：页面 JS 直接写中文。
- `frontend/dist/js/i18n.js` 在英文界面下做 DOM 层翻译（文字节点与 title / placeholder / aria-label / alt）。
- `frontend/dist/js/i18n-en.js` 是「中文原文 → English」字典：`exact` 整段相等，`pattern` 处理带数字 / 名称的运行时拼接句。
- 没有独立的中文语言包；「中文词条」以页面源码里的原文为准，新增文案必须与后端实际 code / 字段口径一致。

## 2. 盘点：本批前缺失的词条

以下 key 在 `i18n-en.js` 的 `exact` 中均无条目（MISS），页面模板也未引用后端新字段：

### 消耗闸 / 任务 code
`任务消耗闸`、`不划算跳过`、`等待平台确认`、`库存查询失败`、`权益已领完`、`会话执行失败`、`平台暂未确认`、`缺少会话 ID`、`登录态已续期`、`写入结果未知`、`每日消耗上限`、`今日已消耗`、`积分 / 账号`、`是否划算`、`预计净得`、`划算`、`不划算`、`不限`

### 每日账目自检（daily-audit）
列名：`每日账目自检`、`每日账目自检读取失败：`、`检查账号`、`异常`、`有平台差额`、`阈值`、`今日余额`、`上一快照日`、`上一快照`、`上一来源`、`平台变化`、`本地净额`、`不含校准`、`差额`、`原因`

reasons：`今日无余额快照`（no_snapshot）、`缺少上一快照`（no_prev_snapshot）、`差额超阈值`（diff_over_threshold）、`含余额校准`（has_adjust）、兜底 `其他原因`

prev_source / today_source：`平台上报`（reported）、`余额接口`（balance_api）、`签到后余额`（checkin）、`余额采样`（balance_sample）、`历史快照`（snapshot）、`手工记录`（manual）、兜底 `其他来源`

状态：`正常`、`有异常`、`今天没有账目异常`

### 凭据续期口径
`凭据续期`、`续期归属`、`续期方式`、`客户端续期`（renew_owner=client）、`aiControl 自动续期`（renew_owner=aiControl）、`不自动续期`（renew_owner=none）、`自动续期`（renew_capability=auto）、`本地同步`（local_sync）、`客户端托管`（client_managed）、`不支持续期`（unsupported）、`已失效`、`未知归属`、`未知状态`、`小时`

## 3. 实现

- 新增 `frontend/dist/js/labels.js`：集中维护任务 code / daily-audit reason / source / 凭据续期归属的中文枚举文案与兜底函数。
  - 未知 code / reason / source / owner 一律落 `其他原因` / `其他来源` / `未知归属` / `未知状态`，不把原始 code 显示给用户。
- `frontend/dist/js/i18n-en.js`：补齐上述 exact 词条，并新增 pattern 处理消耗闸动态消息（预计消耗 / 每日上限 / 已达上限）与凭据 client_managed 动态说明。
- 页面接线：
  - `pages/qwen-tasks.js`：任务中心卡片显示 `每日消耗上限 / 今日已消耗 / 剩余`（来自 `consume_gate`）。
  - `js/app.js`：执行前预览新增 `是否划算 / 预计净得` 列，动作列显示 `blocked_by` 枚举；执行结果弹窗把 `consume_cap / not_worthwhile` 显示为对应中文标签（不再落到「未启用」）。
  - `pages/task-visual.js`：三平台总览新增 `每日账目自检` 卡片与明细表（今日余额 / 上一快照日 / 上一快照 / 上一来源 / 平台变化 / 本地净额 / 不含校准 / 差额 / 原因），列名和 reason 全部走词条；调用 `API.creditsDailyAudit()`。
  - `pages/accounts.js`：账号详情新增 `凭据续期` 区块，显示 `renew_owner`、`renew_capability` 与说明；调用 `API.credentialExpiry()`。
  - `js/api.js`：新增 `creditsDailyAudit` 与 `credentialExpiry` 封装。
  - `index.html`：在页面脚本前加载 `labels.js`。

## 4. 验证

- 新增 `backend/tests/test_i18n_consume_audit.py`：
  - 断言上述所有中文 key 在 `i18n-en.js` 都有非空英文条目；
  - 断言这些 key 都真实出现在前端源码（模板有引用，不是只加词条）；
  - 用 node 执行 `labels.js` 与 `i18n.js`，断言 `consume_cap / not_worthwhile / no_snapshot / no_prev_snapshot / diff_over_threshold / has_adjust` 都有文案，未知 code 落兜底且不等于原 code；
  - 断言中英两种语言都能翻译（如 `任务消耗闸` → `Task consumption gate`、`不含校准` → `Excl. adjustments`）。
- 先红后绿：新增测试首跑 `4 failed`（缺词条 / 缺模板引用 / 缺 labels.js），实现后 `4 passed`；合并既有 `test_i18n.py` 共 `10 passed`。
- 全量：`2994 passed / 1 failed / 5 xfailed`；唯一失败为已知环境项 `tests/test_deploy_template.py::test_install_script_syntax_and_wiring`（PATH 上的 bash 是 WSL bash，不认 Windows 路径）。
- i18n 长尾扫描：`2105` 个渲染单元、未命中 `30`（阈值 ≤30），本批新增文案无新增未命中。

## 5. 8123

本批只改前端静态文件，未重启 8123。静态资源以 `Cache-Control: no-cache` + ETag 提供，合回主目录后刷新页面即可看到；当前 8123 仍在运行主目录旧代码，需先由主控把工作树合回 dev（无需因本批重启后端进程）。
