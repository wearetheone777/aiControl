# 前端第五轮实施计划（2026-12-25）

基线 `dev@8a91e16`，工作树 `.worktrees/feat-frontend-pass5-20261225`，分支 `feat/frontend-pass5-20261225`。

## 先复现，再改

三个条目都用「真起 uvicorn + headless chromium」的临时探针复现（探针跑在独立临时端口 + 工作树内 `.testdata-pass5`，不碰 8123 与主库）。

### 条目一：i18n 长尾

复现：用 node 加载真实 `t()`，把前端全部 JS 的渲染单元扫一遍。

同一把尺子量两次（严格口径：翻完还含中文就算没命中；2033 个渲染单元）：

- **改动前（HEAD 的字典，4182 exact / 365 pattern）：263 个未命中，命中率 87.06%**；
- 英文界面实测残留中文：**84 条**（其中 `gateway` 30、`switcher` 25、`credits` 20）。

改动（`frontend/dist/js/i18n-en.js`）：

| 批次 | exact | pattern | 内容 |
| --- | --- | --- | --- |
| data1 | 63 | 49 | app.js 用户删除 / 改密、accounts.js 详情与凭据、admin、dashboard、credits 概览 |
| data2 | 100 | 36 | expiry、gateway（价格目录 / 客户端接入 / 失败诊断）、growth、settings、switcher、tasks、ui 计数文案 |
| data3 | 3 | 10 | 跨标签切开的半句、growth 多行说明、切换账号确认句 |
| data5 | 52 | 46 | 第二轮扫出来的长尾（回收站、轮换、成长中心、备份提示…） |
| data7/8/9 | 4 | 5 | 收尾零散（`(无标题)`、模型配额探测、`共 N 条失败。`、属性 `title`） |

同时修掉两条字典自身的缺陷：

1. `^· (.+)$` 原本排在字典中部，替换结果与原文相同，把后面所有更具体的 `·` 样式全部吞掉 —— 挪到末尾；
2. `^(\d+) 天(.*)$`、`^(.+) 个未用完(.*)$`、`^数据目录 (.+)$` 抢在窄样式前面 —— 用负向断言 / 排除字符收窄。

结果：**2033 个渲染单元里 30 个未命中，命中率 98.52%（263 → 30）；字典 4313 exact / 509 pattern**；英文界面残留中文 84 → 53，其中 24 条是 `switcher` 的后端客户端描述、8 条是 `gateway` 的后端说明、3 条是我自己造的探针账号名（`data-i18n-skip`，本来就该原样）。

### 条目二：键盘可达性与焦点（复现到 3 个真缺陷）

`headless chromium` 在账号页点「添加账号」打开 `openModal`，实测：

| 项 | 改动前 | 改动后 |
| --- | --- | --- |
| 打开后焦点 | `BUTTON|btn primary sm`（还是触发按钮） | `BUTTON|Close`（弹窗内的关闭按钮） |
| 焦点是否在弹窗内 | `false` | `true` |
| 第 1 次 Tab | `INPUT|acct-search[OUT]` —— 直接跑到身后页面 | `SELECT|add-platform[in]` |
| 21 次 Tab 是否出界 | `true`（第 1 次就出界） | `false` |
| Esc 能否关闭 | `true` | `true` |
| 关闭后焦点是否回到触发元素 | `false`（落在 `BODY`/别的按钮） | `true`（`BUTTON|add-account`） |

表格行：账号表 3 行真数据，`<tr>` 没有 `data-act` / `tabindex`（行本身不可点），行内 4 个动作 `run-one / probe / edit-credential / detail` 都是原生 `<button>`，`firstControlFocusable: true` —— 键盘能到、Enter 能触发。**这条查证后不成立，没有缺陷**，所以没有为它改代码。

改动：`frontend/dist/js/ui.js` 的 `openModal` / `closeModal`（见设计稿）。

### 条目三：错误态与重试（复现到 11/11 无重试入口）

把除 `/api/auth/**`、`/api/health`、`/api/capabilities` 之外的 `/api/**` 全部打成 500，逐页看：

- 11 个页面每页 1 个错误区块，**有重试入口的：0 个**（`withRetry: 0`）；
- 解除故障后点重试（改动前根本没有按钮，只能切页）。

改动：`ui.js` 加 `retryBlock()`，`app.js` 加 `retry-page` 动作，8 个调用点挂上（整页失败、总览两处、积分中心三处、网关模型规则、账号页两处、用户与审计两处、两个弹窗）。

复测（保持故障点重试 → 解除故障再点重试）：

| 页面 | 有重试入口 | 故障中点重试仍失败 | 解除后点重试 | 错误区块 |
| --- | --- | --- | --- | --- |
| dashboard | ✓ | 1 | 0 | 内容 666 字符 |
| accounts | ✓ | 1 | 0 | 内容 701 字符 |
| credits | ✓ | 1 | 0 | 内容 4135 字符 |
| gateway | ✓ | 1 | 0（剩一条是「没有符合条件的失败请求」空态） | 内容 6062 字符 |
| settings | ✓ | 1 | 0 | 首屏骨架（1.2s 内未画完，非错误） |

## 测试

新增三个文件（全部静态 + node 真跑 `t()`，不依赖浏览器）：

- `backend/tests/test_frontend_pass5_i18n_longtail.py`：内嵌扫描器，断言命中率 ≥ 0.98、未命中 ≤ 30、且没有整句长句残留；另断言 15 条代表性长尾（含带插值的）整段翻完无中文；
- `backend/tests/test_frontend_pass5_keyboard.py`：`ui.js` 的焦点进入 / Tab 环 / 焦点归还 / 监听摘除，以及 `retry-page` 动作存在；
- `backend/tests/test_frontend_pass5_error_retry.py`：逐页扫每个「加载失败」区块后面 260 字内必须有重试入口。

## 验收

1. 改动 JS 全部 `node --check` 通过；
2. 新增测试 16 项全绿；
3. 全量 `pytest`（工作树内，`AICTRL_DATA_DIR` 指向 `backend/tests/.testdata`，不设 `AICTRL_ALLOW_DATA_RESET`）只剩已知环境失败；
4. 浏览器实测证据见上文表格；
5. `git rebase dev` 后在主目录 `git merge --ff-only`，只提交本地。
