# 前端面板健壮性与安全性迭代 · 设计（2026-12-25）

范围：只改 `frontend/dist/js/**`（含 `pages/**`）与 `frontend/dist/css/**`；测试只新增
`backend/tests/test_frontend_robustness_*.py`；不动后端、既有测试、conftest、CI、版本号。

> 编号标注：本批四条对应 FEATURE-BACKLOG **F171–F174**——条目一→F171、条目二→F172、条目三→F173、条目四→F174（2026-12-25 第九十三轮补登记）。

## 背景
F165 已完成「三处口径展示对齐 + i18n 14 条 exact + 2 条正则 + 共享函数」。本批在其基础上处理
健壮性/安全，不重做口径对齐。

## 条目一：未转义内容插入 DOM 的注入面
盘点结论：账号别名 / 昵称 / 平台名 / 签到结果 / 通道 / 来源 / 运行日志 / 结果说明等平台可控文本，
绝大多数经 `esc()`（`ui.js`）转义后进 innerHTML。少数直接走 `openModal` 标题、`toast`、`confirm`
的也分别在 `openModal`（`esc(title)`）、`toast`（`esc(msg)`）里再次转义；confirm 为纯文本不解析 HTML。
真实缺口：到期时间 `expire_at`（平台积分包回读）在两处以未转义形式拼进 innerHTML：
- `pages/credits.js` 到期表格行 `${x.expire_at}`；
- `pages/dashboard.js` 即将过期行的 `${x.expire_at}`。
修法：统一改成 `esc(x.expire_at)`。测试：用 `compositionBody` / `runlogLine`（纯函数）喂含
`<script>` 与双引号的恶意 alias/message/source，断言输出无 `<script>`、已转义成 `&lt;script&gt;`；
并对源码做静态断言：credits.js / dashboard.js 里不再有未转义的 `${x.expire_at}`。

## 条目二：脏值 / 空值显示兜底（ui.js 格式化函数）
`ui.js` 新增纯函数 `fmtNum`（余额/积分，最多两位小数）、`fmtInt`（天数/计数/账号数，取整）、
`fmtPct`（百分比）；三者对 null / undefined / 空串 / 布尔 / NaN / ±Infinity 一律回落到占位符（默认 `—`），
超大有限数照常显示（不出现 Infinity 字样）。`fmtDT` 修正：`new Date('非法串')` 是 Invalid Date（真值），
旧实现会输出 `NaN-NaN-NaN NaN:NaN`；改为 `Number.isNaN(d.getTime())` 时回落 `—`。
顺手修掉真正会露脏文案的地方：`pages/expiry.js` 的 `expRel` / `expDayRel`（`Number(undefined)=NaN` 会输出
「还剩 NaN 天」）加非有限数守卫；`pages/accounts.js` 详情头部与列表行的 `points_after / streak_days /
total_days` 走 `fmtNum` / `fmtInt`；`pages/dashboard.js` 的 `'+' + gained_points` 兜底。
测试：逐个断言 null/undefined/NaN/''/负数/超大数/Infinity 的显示，绝不等于 undefined/NaN/Infinity。

## 条目三：i18n 缺失与回退
F165 新增条目双向核对：英文条目都在 `i18n-en.js` 且能翻译；正则词条 `^累计打卡 (\d+) 天$`、
`^本机连续打卡 (\d+) 天$` 是整段锚定（^…$），不会把「累计打卡 7 天（社区日历）」「我累计打卡 7 天」
等普通文案误替换；字典缺失时 `t()` 原样返回中文（中英混排属可接受回退，不崩）。
测试：正/反例边界、pattern 必须锚定且可编译、未登记中文原样返回。死条目方向由既有 `test_i18n.py` 覆盖。

## 条目四：重复渲染的事件重复绑定
查证：`pages/checkins.js` 的 click/change/input 是**模块顶层** `document.addEventListener`（脚本加载时注册一次），
页面内重复 `render` 只换 innerHTML，不重新注册；`pages/accounts.js` 自身**没有任何 addEventListener**，
动作走 `app.js` 模块顶层的一次性委托。故两页重复渲染均不会重复绑定 → 记入「查证但不成立」。
另外 `pages/lottery.js` 的 `window.addEventListener('resize')` 已用 `window._aicOfficialFit` 标记位保证只绑一次
（正面样例）。测试：静态断言 accounts.js 无 addEventListener、checkins.js 全部是顶层 document 委托；
动态断言加载 checkins.js 恰好注册 3 个 document 监听（click/change/input），不随渲染累加。
