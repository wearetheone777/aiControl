# session_quota.py 代码审查清单（草稿）

> 来源：2026-12-23 小浣熊积分消耗任务（`out-04-session-quota-review.md`），AI 生成。
> 状态：**草稿 / 未改代码 / 未逐条复核**。抽查过一处：`LingxiAdapter._task_info` 在 reward 缺失时确实回落 `100.0`（见 `backend/app/adapters/session_quota.py`）。条目里写的类 / 方法名在当前 `session_quota.py` 中存在，但行号未标，转 issue 或动手前请以当前源码为准。
> 不要把这里的结论当成本轮改动；采纳其中任一条时按 `AGENTS.md` 的测试约定补回放用例并走正式迭代流程。

![代码审查示意](../illustrations/img-43-12-code-review.jpg)

> 源文件未带行号，以下用「类/方法」定位，转 issue 时可替换为实际行号。

- `[P1] LongCatAdapter._probe/_balance、MeooAdapter._get、RiverAdapter._fetch、LingxiAdapter._lost_reply、XiaoHuanXiongAdapter._unpack` — 3xx 重定向处理不一致，LongCat/Meoo/River/Lingxi/小浣熊可能把登录跳转当 failed 或解析错误；`_is_redirect` 还包含 304 — 抽公共 `_is_auth_lost(reply)`，统一把 301/302/303/307/308 判 no_session，排除 304。
- `[P1] MiMoAdapter._balance、RiverAdapter._balance、TokenHarborAdapter._balance` — 元/美元/百分比被写入 `points_before/after`，与积分、Token、灵点站点共用字段，聚合和展示会混单位 — AdapterResult 增加明确 `unit`；非积分类不写 `points_*`，或写最小单位并在 service 按 unit 展示。
- `[P1] MeooAdapter._balance、LingxiAdapter._balance` — points 来自账户余额，expiries 却来自 packages 合计，二者未对账，过期提醒可能多扣/少扣 — 写入 `detail["expiries"]` 前比较 `sum(left)` 与 points，差异超阈值置空并告警。
- `[P1] LongCatAdapter._probe、TokenHarborAdapter._probe、XiaoHuanXiongAdapter._probe/_balance` — detail/message 存或拼 email、username，TokenHarbor 正则还可能匹配页面任意邮箱 — email 打码/移除，message 只留 uid；`userEmail` 只从 SSR state 精确取。
- `[P1] LingxiAdapter._task_info` — reward 缺失时默认 100，签到成功会虚报 `gained_points` — 缺失返回 `None`，成功结果标“积分未知”，不要兜底假数。
- `[P1] _expiry_groups` — `left` 未走 `_num`，非数字会抛异常；整数 round 后分组和与 points 易偏移 — 用 `_num` 过滤，汇总保留 float，最后再 round；负数/NaN 丢弃。
- `[P1] MeooAdapter._balance` — `used_points` 固定 0，与 packages 的 `used` 矛盾 — 改为 `sum(p["used"])` 或 `None`。
- `[P2] MiMoAdapter._profile、LongCatAdapter._probe` — 用 `or` 取 uid/loginStatus，0/False 会被跳过 — 显式 `if x is None`；loginStatus 兼容 `0/"0"/False`。
- `[P2] LongCatAdapter._lc_day` — 未过滤 9999 占位日期，`_day_of` 有过滤 — 解析后 `if year >= 9000: return ""`，或统一复用 `_day_of`。
- `[P2] TokenHarborAdapter._balance/_probe` — `_LOGIN_RE` 的 `login/sign in` 过宽，正常页面含词会误判 no_session — 只在无 Free allowance/email 且出现登录表单/`/login?next=` 时判失效。
- `[P2] XiaoHuanXiongAdapter._daily_state、LingxiAdapter._task_info` — `"CLAIMED"` 大小写敏感；`enabled="false"` 被当 True — status 统一 `.lower()`；enabled 显式解析 `False/0/"false"/"0"`。
- `[P2] MeooAdapter._get、XiaoHuanXiongAdapter._unpack/_community_call、LingxiAdapter._tasks` — 解包/鉴权/错误文案重复，且 `_sync_from_client` 裸 `except Exception` 吞错 — 抽公共 `_unpack`，异常至少 debug 日志或注入回调，便于回放断言。

**测试建议**
1. 假 transport 返回 302/304 到登录页，断言各站点均为 `no_session`，且不解析 HTML、不把 304 当失效。
2. 构造 Meoo/Lingxi 的 balance 与 packages 合计不一致、expire_at 含 9999/空/非法值，断言 expiries 被置空或与 points 一致且不崩溃。
3. 构造上游 message/detail 含 email、name、cookie 片段，断言 message/detail 已脱敏；TokenHarbor 页面含无关邮箱和 login 词时，断言不泄露且不误判。
