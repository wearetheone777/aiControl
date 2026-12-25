# 任务盈亏对账与消耗闸 设计（2026-12-26）

## 目标
1. 「今天获得 / 消耗 / 净额」三件事在库表与面板上一次对得上；提供只读自检：本地净额 vs 平台余额变化。
2. 给千问任务加消耗闸：预检判断划不划算 + 可配置的每日消耗上限，超限即停。

## 现状盘点（2026-12-26 04:36 生产库只读）
- 今日流水（point_ledgers）58 行：adjust +44484 / -14649（净 29835），lottery +130，signin +7725，task +85（3 条）→ 全站净 37775。
- 今日 checkin_records ok 27 条 gained 合计 7725 = 流水 signin 7725（这一项平）。
- 今日 qwen_task_records 6 条：done 3（+30×3，消耗 1.8752/0.649/1.6971），failed 3（消耗 1.04/1.3819/0.8478），
  合计获得 90、消耗 7.491、净 82.509。流水 task 只有 3 条合计 85（28+29+28），且为 int(round(net))：丢小数、失败消耗 0 条流水。
- action_records qwen_tasks 6 条：3 条 ok（gained 30×3，detail 带 consumed_points/reconciled）与 3 条 failed（gained 0，detail 无 consumed_points）。
  04:09 对账补记把 3 条从 failed/pending 原地改成 ok 并写 3 条 task 流水，但 detail 是人工脚本拼的（reconciled:true 源码里不存在）。
- 失败未写消耗：```point_ledgers``` 无 reason='task' 的负数行；```consumed``` 只存在 qwen_task_records.consumed_points。
- 对账滞后：_reconcile_today 只改 qwen_task_records + _write_ledger，不写 action_records；runner._qwen_tasks 以 force=True 重跑时 6 条会被重写。
- 签到与任务是否重复计：qwenwork 无每日签到接口（checkin_records result=unsupported），签到不写 task；任务写 reason='task'，两套口径不重叠。
  但旧版 checkin 对 unsupported 的 qwenwork 写了两条互抵 adjust（+538/-538、+522/-522）并把 points_after 写 0，造成 balance_after 链断到 0。
- 平台余额变化（昨日快照 → 今日快照）与流水净额对不上的账号（差 = 流水净额 - 余额变化）：
  36 badazi +120（流水 lottery +120 夹带当天每日积分 100）、38 minimax +13115、39 qwenwork +57（平台 588.055 vs 本地 57）、
  41 xhhx -815、43 xhhx -626、46 qwenwork +28（平台 593.96 vs 本地 28）、48 minimax +31340、53 loomy -4612、54 loomy -5528、
  55~60 codearts 各 -15~-51、61~66 officeace -1~-13、67 workbuddy +119、47 trae -50、33 workbuddy -104。
  即「本地累计净额 vs 平台余额变化」全站层面必然不平；根因是 adjust 与跨平台口径混杂。

## 方案
### A. 统一任务落点（qwen_tasks）
- `_write_task_ledger(account_id, run_date, task_id, reward, consumed, balance_after=None)`：
  以 ref=`qwen_tasks:{acc}:{date}:{task_id}` 幂等写**一条** net = round(reward - consumed, 4)（可为负、保留 4 位小数，SQLite INTEGER 亲和列会存 REAL）；
  balance_after 有平台读数用读数，否则沿用本地累计 + net。
- 每次任务结果（ok / failed / pending / 对账 done）统一调用：`_sync_task_outcome` 写 qwen_task_records + point_ledgers + action_records。
- `action_records`（action='qwen_tasks', target=task_id）就地 upsert，detail_json 写全 reward_points / consumed_points / net_points / model / session_id / task_id / reconciled；
  gained_points = reward（done 时 30，否则 0），幂等不叠加。
- `_reconcile_today` 补记后同步 action_records 与流水；重复执行不叠加（同 ref 唯一、同 (account,date,action,target) 唯一）。
- 失败的净额 = -consumed（有消耗就写负数流水）；pending 的净额 = reward - consumed（奖励未到账前只写消耗？——按用户口径「每次任务执行无论成功失败都把获得/消耗/净额写全」，
  pending 记净额 = -consumed（奖励未到账不算获得），done 记 reward - consumed。对账补记后由 _write_task_ledger 用同 ref 更新 change 为 reward - consumed。

### B. 每日账目自检（credit_service.daily_audit）
- 只读函数 + 路由 `GET /api/credits/daily-audit?date=YYYY-MM-DD`（或 /api/credits/reconcile；命名见实现）。
- 对每个有当天余额快照的账号：local_net = 当天流水 SUM(change)（排除 adjust？——提供两种：net_all 与 net_excluding_adjust），
  platform_delta = 当天快照 - 昨天最近快照；diff = local_net - platform_delta；|diff| > 阈值（默认 1，可由 opts/threshold 参数与设置项配置）→ 列入 anomalies 并标 reason。
- 返回 {date, threshold, accounts:[{account_id, alias, platform, local_net, platform_delta, diff, level, reasons}], summary:{checked, anomalies, ok}}。
- 阈值依据：今天真实数据里整数口径账号（30/32/36/37/41/43/47/50/52/53/54/55~66）很多差 1~几十，根本原因是 adjust 记录方式与平台口径（小数额度、跨天）。
  阈值默认 1 只报「真不平」，另提供 tolerance=0 严格模式；对「流水含 adjust」的账号单独标 reason='has_adjust' 并单列 adjust 净额，避免误报。

### C. 消耗闸（qwen_tasks.preview + run_account）
- 常量与配置：
  - EXPECTED_CONSUME_PER_TASK = 0.4（历史实测 flash 0.39~1.88，取 0.4 为基线；可用 opts/设置项覆盖）
  - 每日消耗上限：设置项 `qwen_daily_consume_cap`（默认 5.0 积分/账号/天，可面板/设置改；0=不限）；
    也支持任务选项 `consume_cap` 覆盖（但 runner.check_action_options 白名单不含它——不越界，先在 API 层过滤并说明）。
  - 划算判断：预计消耗 ≥ 奖励（或预计净 ≤ 0）→ will_run=False，message 说明「预计消耗 X ≥ 奖励 Y，不划算，默认不执行」；
    预计消耗 ≥ 奖励×0.5 时给 warning。
- run_account 执行前：算当天已消耗（SUM(-change) where reason='task' and change<0 或 qwen_task_records 当天 consumed 合计），
  已消耗 + 预计消耗 > cap → 返回 result='inactive' code='consume_cap' message 标明「今日消耗已达上限 X（已用 Y，预计 Z）」并停止后续任务。
- 预检 preview 返回每项：estimated_consumption、expected_net、worthwhile(bool)、consume_cap、consumed_today、remaining_budget；
  summary 里带 gate 信息。
