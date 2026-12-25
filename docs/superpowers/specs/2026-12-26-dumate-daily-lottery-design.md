# 百度搭子每日免费抽奖并入签到流程（设计）

日期：2026-12-26　分支：`feat/dumate-lottery-daily-20251226`（基于 `91b0ef4`）　工作树：`.worktrees/feat-dumate-lottery-daily-20251226`

用户要求原话：「百度搭子的签到每天默认也要把一次的免费抽奖给跑了，有积分收益的，修改一下，现在手动跑，明天自动跑」

## 一、只读盘点：现有能力 vs 本批缺口

先说结论：**平台真实抽奖能力与「每日任务里的抽奖动作」都已经在 dev 上存在并且真的跑过**；缺的是**签到这条路径自己不抽**。

| 能力 | 位置 | 现状 |
| --- | --- | --- |
| 平台抽奖状态（剩余次数 / 奖品池 / 中奖记录） | `backend/app/adapters/badazi.py` `lottery_status()` | ✅ 有 |
| 平台抽奖（先查次数再 POST draw，`X-Bce-Request-Id` 幂等键，回读真实余额） | `badazi.py` `lottery()` | ✅ 有 |
| 抽奖记账（流水 + 中奖记录） | `checkin_service.run_lottery()` | ✅ `point_ledgers(reason='lottery')` + `lottery_records` |
| 任务里的抽奖动作（每账号每活动每天一次） | `services/runner.py` `_lottery()` | ✅ `action_records(action='lottery', target=lottery_id)`，`SETTLED_RESULTS` 命中即跳过 |
| 出厂「每日全平台签到」任务补抽奖动作 | `seed.ensure_daily_lottery()` | ✅ 只补仍保持出厂形状（`[checkin]`）的任务 |
| 生产库事实 | `backend/data/aicontrol.db`（只读） | 任务 #27 `[checkin, lottery]`；#36/#52 在 2026-12-24 00:31、2026-12-25 08:00 都抽过（+10 / +50） |

缺口（本批要补的）：

1. **签到路径不带抽奖**。`POST /api/checkins/run`、`POST /api/checkins/run-stream`、账号页单账号签到、`python -m app.cli checkin` 都只走 `checkin_service.run_checkin()`，只写 `checkin_records`，不触发抽奖。所以「签到完成」不等于「当天抽奖完成」：要么等 08:00 的任务，要么去抽奖页手动点。
   - 证据：2026-12-26 00:32:24 / 00:32:27 两个账号 `checkin_records` 各 +500（`channel=http`），`action_records` 里 2026-12-26 一条 lottery 记录都没有。
2. **写请求结果未知时的重复风险**：`write_result_unknown`（POST 已发出但超时 / 5xx）在 `_lottery` 里不会被当天拦下，只有适配器侧「先查剩余次数」兜底；平台不回报次数时可能重复 POST。

## 二、方案

在 `run_checkin` 收尾处加一步「每日免费抽奖」，复用既有动作入口，不新写一套抽奖逻辑：

```
run_checkin(account_id)                     # 持 account_lock（RLock，可重入）
  └─ _run_checkin(...)                      # 原样不动：probe → balance → checkin → 落 checkin_records
  └─ _with_daily_lottery(account_id, out)   # 新增：仅 ok / already 且平台在白名单内
       └─ daily_free_lottery(account_id)    # 新增：先看该平台有没有启用中的活动
            └─ runner.run_action(account_id, "lottery")   # 既有入口：幂等 + 落 action_records + 记账
```

设计取舍：

- **为什么复用 `runner.run_action("lottery")` 而不是在签到里直接调 `adapter.lottery()`**：任务动作和签到路径必须共用同一个幂等键（`account_id + 日期 + action='lottery' + lottery_id`）。共用之后，「签到里抽过」和「任务里的抽奖动作」互相看得见：谁先跑谁抽，后跑的那条 `skipped`，一天真正只抽一次、只记一次分。
- **为什么用平台白名单**：只有「平台托管的免费次数」才该跟着签到自动跑。本地奖池活动（如 `ima 每日抽奖`，`cost_points=10`）会扣本地积分，自动抽等于替用户花钱——不碰。白名单 `DAILY_FREE_LOTTERY_PLATFORMS = ("badazi",)`，以后加平台是一行。
- **为什么 `already` 也要抽**：`already` 表示「今天签上了」。签上了但没抽（手动签到、早先版本、客户端自己签的）正是要补的场景。`failed` / `no_session` / `cooldown` 等一律不抽。

## 三、幂等 / 不阻断 / 记账 / 面板

**（1）幂等**（三道闸）

1. 动作记录：`action_records` 以 `(account_id, checkin_date, action, target)` 唯一，`result` 命中 `SETTLED_RESULTS`（ok / already / inactive / device_rejected / restricted / channel_blocked / unsupported）→ 直接 `skipped`，不发任何请求。
2. 平台侧：`badazi.lottery()` 先 `lottery_status()` 读剩余次数，`<= 0` 直接返回 `already/no_draws`，不发 POST。
3. 新增：当天该活动已有 `write_result_unknown` 记录时，签到路径也不再触发（沿用 `NO_RETRY_CODES` 既有口径「写请求已发出但没拿到可确认结果，当天不自动重发」）。

**（2）不阻断**

抽奖整段 `try/except` 全兜住；结果只写到：
- `checkin_records.detail_json.lottery`（附加字段，不影响 `result` / `gained_points` / `points_before` / `points_after` / `message` / `detail.failed`）；
- `action_records`（`action='lottery'`，各自独立一条）；
- 返回值里多一个 `lottery` 键（纯加法，老调用方忽略）。

签到结论永远是签到自己的结论：抽奖失败 / 网络异常 / 抛异常，签到照样 `ok`。

**（3）记账落点**

- 积分流水：`point_ledgers`，`reason='lottery'`，`change = 平台回读余额差`（中奖才为正），`ref_id='lottery:{lottery_id}:{account}:{ns}'`；
- 中奖记录：`lottery_records`（`cost_points=0`、`won_points`、`prize`）；
- 动作结果：`action_records.gained_points = won_points - cost`，`detail.prize`（已有白名单字段）。
- 不新增表、不改表结构。

**（4）面板**

签到的逐账号明细本来就带 `detail`（`/api/checkins/daily` → `checkin_board`），所以：
- 后端零改动即可在「查看尝试与诊断细节」的原始 JSON 里看到 `lottery`；
- 前端 `frontend/dist/js/pages/checkins.js` 再加两处：`ckReason()` 多一行「抽奖 +10 积分」，`ckDetails()` 字段表多一个 `lottery` 行。

## 四、测试（先红后绿）

新文件 `backend/tests/test_dumate_daily_lottery.py`（不与既有文件撞名）：

1. `test_checkin_success_draws_daily_lottery_once`：签到 ok → 抽奖被调用 1 次，`action_records` 有一条 `lottery/ok`，`lottery_records` 一条，`point_ledgers` 有一条 `lottery` +10，`checkin_records.detail_json.lottery.won_points == 10`。
2. `test_second_checkin_same_day_does_not_draw_again`：再调一次 `run_checkin` → 抽奖函数调用次数仍为 1，`action_records` 仍 1 条，流水仍 1 条（不重复计分、不耗免费次数）。
3. `test_lottery_failure_keeps_checkin_ok`：`lottery()` 抛异常 / 返回 failed → 签到仍 `ok`，`gained_points` 仍 500，`detail.lottery.result == 'failed'`，`detail.failed` 为空。
4. `test_won_points_recorded_in_ledger_and_detail`：中奖 10 分 → 流水 +10 且 `balance_after` 正确、`detail.lottery.won_points == 10`、`action_records.gained_points == 10`。
5. `test_local_pool_lottery_is_not_auto_drawn`：非白名单平台（本地奖池、扣本地积分）签到后不抽奖。
6. `test_write_unknown_not_retried_same_day`：当天已有 `write_result_unknown` → 再签到不触发抽奖（`lottery()` 不再被调用）。

全量：`python -m pytest tests -q`（工作树内，`AICTRL_DATA_DIR=<worktree>/backend/tests/.testdata`），已知失败两项照旧：`test_deploy_template::test_install_script_syntax_and_wiring`、`test_autostart::test_windows_registry_run_entry_toggle`。

## 五、不做的事 / 边界

- 不改 `db.py` 任何 SCHEMA，不新增表、不新增列。
- 不改 `test_adapters.py` 既有断言，不改「百度搭子抽奖」适配器行为。
- 不动 version、CI、依赖、package 锁。
- 不改线上库数据（唯一的真实写入是「今天两个账号各抽一次奖」，这是用户明确要求的手动执行）。
- 不重启 8123：本改动是后端 + 前端静态资源，见报送里的「是否需要重启」一节。
