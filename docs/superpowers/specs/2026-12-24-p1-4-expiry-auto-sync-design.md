# P1-4 积分到期自动同步闭环设计（2026-12-24）

## 目标

把积分到期同步接到定时任务链：`balance_sync` 成功后同步账号到期信息（WorkBuddy 走只读逐包接口），`expire_check` 扫描前做一次全平台自动同步；自动路径带节流与单轮预算，失败只归因到 `action_records`，不打断签到或过期检查；`keepalive` 显式不做逐包同步。

## 设计

- `credit_service.sync_expiries(..., auto=True, only_workbuddy=False, max_packages=N)`：自动路径按账号 10 分钟节流（进程内单调时钟），每轮最多 20 次 WorkBuddy 逐包请求；跳过项在结果中标 `skipped/reason`；线程池 worker 继承 owner 作用域。
- `runner._balance_sync` 成功后：WorkBuddy 触发 `sync_expiries([id], auto=True, only_workbuddy=True)`；其它平台已在 `_save` 的 `register_expiry` 中登记，只标记节流时间。动作选项 `expiry: false` 可关闭（`keepalive` 模板使用）。
- `expire_check`（任务分支与手动接口）扫描前调用 `sync_expiries(auto=True)`，异常/失败不阻断通知扫描。
- WorkBuddy 逐包接口只读当前访问令牌；401/403/会话下线归为 `no_session` 并提示重登，不触发 refreshToken 轮换。
- 失败记录：`action_records` 写 `action='expiry_sync'`（仅失败，结果 `failed` / `no_session`，脱敏）。
- 口径：豆包优先剩余字段（`remain` / `consumable` 系列），否则余额仍沿用累计值但标 `balance_basis=cumulative`、`expiry_note=累计口径，不入账`；千问办公标 `expiry_note=无到期字段`；Trae 404/不支持单账号跳过并写明原因。
- 验证：新增回放/临时库测试；`tools/verify_expiry_board.py` 用本机假 WorkBuddy 上游跑模板任务，断言 24h 桶与页面卡片变化。
