# 后端健壮性加固批次三 · 设计稿（2026-12-25）

> 目标：延续 F144/F145 的「后端自主盘点 + 探针复现 + 回归锁定」路线，处理上一批强调的
> 「尚未被 API 边界探测覆盖」的四类路径：设置写路径、导出与报表口径、积分窗口统计、积分读路径健壮性。
> 全部条目均先用探针在临时库复现真实缺陷，再动手；纯本地回放，无真实账号写操作、无外部授权。

## 背景与查证过程

已修：F144（抽奖边界 / 导入 account_id / CSV 公式注入 / 模板 status）、F145（备份还原与设置**读**路径健壮性）。
结论：API 边界层已饱和（27 个写/读接口非法入参均返回规范 4xx）。因此本轮转向「值层健壮性 / 跨接口口径 / 窗口统计」。

探针（临时数据目录）复现结果：
- **P1 设置写路径**：库里把 `expire_warn_days` 写成字符串 `"abc"` 后，`settings.update()` 在
  `if critical > warn` 处抛 `TypeError: '>' not supported between 'int' and 'str'` → 经 `PUT /api/notify/config`
  变 500；写成 `null` 抛 `'>' between 'str' and 'NoneType'`；把 `expire_critical_days` 写坏则抛
  「紧急阈值不能大于预警阈值」的**误导性** 422。F145 只加固了 `_safe_int` 的**读**接口，写路径的比较仍是裸 `get()`。
- **P2 导出/报表口径**：`accounts_csv` 的「今日结果」直接用 `checkin_records` 的原值，未过 `stale_failure`；
  而 `/api/dashboard`、`notifier.report_message`、`checkin_board.board`、`credit_service.todos`、
  `checkin_service.account_overview` 全部用 `cs.stale_failure` 过滤「换凭据后旧失败」。探针：同一账号上午失败、
  09:00 重登后，看板显示「未参与」，但 accounts.csv 仍显示「failed」→ 跨接口不一致。
- **P3 积分窗口统计**：`by_platform` 的「近 N 天进出」查询是 `substr(ts,1,10) >= since`，**只有下界没有上界**。
  探针：一条 2099 年的流水被算进「近 30 天」，gained=510 而真实只有今天的 10。
- **P4 积分读路径健壮性**：`balance_snapshots.balance` 出现非数字文本时，`trend` / `by_platform` 直接
  `int(r["balance"])` 抛 `ValueError` → 500；`latest_balance`（被日报 / 待办调用）同样会 500。

被否掉的假设（记录以免重复）：导出 `task_runs_csv` 的「完成/未完成」与 `runner.DONE_RESULTS` 分类经逐值核对
**一致**（无漂移）；`result_state.describe` 对全部结果码覆盖正常。

## 条目与根因

### F146 设置写路径数值健壮性
- 根因：`settings.update()` 用裸 `get()` 读旧阈值参与 `critical > warn` 比较，脏值（str / None）触发 TypeError(500) 或误导性 422。
- 修复：比较前用 `_safe_int` 归一（与读接口同口径），脏值回落默认；合法越界仍抛 ValueError（→422）。

### F147 账号清单 CSV 今日口径统一
- 根因：`export_service.accounts_csv` 未套用 `stale_failure`，与面板 / 日报 / 看板口径分裂。
- 修复：查询补 `r.finished_at` 与 `a.credential_issued_at`，逐行用 `cs.stale_failure` 判断；
  过期的当天失败记录把「今日结果 / 今日获得积分」清空（等价于「今日未签」）。

### F148 分平台窗口统计上界
- 根因：`by_platform` 的进出流水只加下界 `>= since`，未来日期流水被算进「近 N 天」。
- 修复：加 `substr(ts,1,10) <= today` 上界；与 `report_message` 的 `BETWEEN ... AND today` 口径对齐。

### F149 积分读路径脏值容错
- 根因：`trend` / `by_platform` / `latest_balance` / `balance_history` / `account_stats` 对 `balance` 直接 `int()`，脏值 500。
- 修复：新增 `_safe_balance(value) -> int | None`；非数字 / bool / None 返回 None，逐处跳过该行（按未知余额处理），不改变正常数据行为。

## 影响面与非目标
- 只动 `settings.py`、`export_service.py`、`credit_service.py` 三个服务文件，均为读 / 写值层健壮性，不动路由、不改对外字段结构。
- 不碰受保护对象（WorkBuddy 凭据 / wb2api / claude-remote / magpie / 库内签到积分记录 / 旧工作树 / wb2api auths）。
- 不引依赖、不改 CI / 版本号 / 对外 API 形状。

## 测试策略
新增 `backend/tests/test_backend_hardening3.py`，每条目 1–2 个用例（共 6 项），全部临时数据目录：
- F146：脏阈值下保存无关设置返回 200 且阈值回落默认；真实越界仍 422。
- F147：换凭据后的旧失败在 CSV 里清空；正常 ok 记录保留。
- F148：未来流水不计入 by_platform gained。
- F149：脏余额快照下 trend / by_platform / latest_balance 不 500，取到正常值。
