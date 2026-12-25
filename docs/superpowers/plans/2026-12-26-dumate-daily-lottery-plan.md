# 百度搭子每日免费抽奖并入签到流程（实施计划）

配套设计：`docs/superpowers/specs/2026-12-26-dumate-daily-lottery-design.md`
工作树：`.worktrees/feat-dumate-lottery-daily-20251226`　分支：`feat/dumate-lottery-daily-20251226`（基于 `91b0ef4`）

## 步骤

### 1. 先红：新增测试（只新增文件）
- 文件：`backend/tests/test_dumate_daily_lottery.py`
- 6 个用例（见设计 §四）。
- 跑：`python -m pytest tests/test_dumate_daily_lottery.py -q`（工作树内，`AICTRL_DATA_DIR=<worktree>/backend/tests/.testdata`）
- 期望：全部失败（`run_checkin` 目前不带抽奖，`detail.lottery` 不存在）。

### 2. 后端实现
文件 1：`backend/app/services/runner.py`
- `_lottery` 内加一条闸：当天该活动已有 `result='failed' && code == WRITE_UNKNOWN_CODE` 的记录时，直接返回该记录（`skipped=True`），不再发请求；`force=True` 时仍可强制。
- 导入 `WRITE_UNKNOWN_CODE`（来自 `adapters.base`）。

文件 2：`backend/app/services/checkin_service.py`
- 新增 `DAILY_FREE_LOTTERY_PLATFORMS = ("badazi",)`（平台托管的免费抽奖：抽一次不花本地积分）。
- 新增 `daily_free_lottery(account_id, platform) -> dict | None`：
  - 不在白名单 / `DRY_RUN` / 平台没有启用中的活动 → 返回 `None`（不写任何东西，不产生噪声）；
  - 否则延迟导入 `runner` → `runner.run_action(account_id, "lottery")`，全异常兜底；
  - 汇总成 `{result, message, won_points, draws, skipped, failed, remaining_draws, prize, targets}`。
- 新增 `_with_daily_lottery(account_id, out)`：只有 `out["result"] in ("ok", "already")` 才抽；把摘要写进返回值 `out["lottery"]`，并把 `detail_json.lottery` 合并进当天签到记录（`UPDATE checkin_records SET detail_json = ? WHERE id = ?`，`runlog.redact_deep` 脱敏）。不改 `result` / `gained_points` / `points_*` / `message`。
- `run_checkin` 在 `account_write_scope` 内、`_run_checkin` 之后调用 `_with_daily_lottery`（`account_lock` 是 RLock，`run_action` 再次取同一把锁不会死锁）。

文件 3：`frontend/dist/js/pages/checkins.js`
- `ckReason()`：当日明细里有 `detail.lottery` 时多一行「抽奖」，文案取 `lottery.message`。
- `ckDetails()`：字段表里加一行 `lottery` 摘要。

### 3. 验证
- `python -m pytest tests/test_dumate_daily_lottery.py -q` → 6 passed
- 工作树全量：`python -m pytest tests -q` → 仅已知两项失败
- `python -m compileall -q app` 语法自检

### 4. 真实手动执行（今天）
- 用主目录代码（与 8123 同一份 `91b0ef4`）对 #36 / #52 各跑一次 `runner.run_action(account_id, "lottery")`：
  - 先记录抽奖前余额与剩余次数；
  - 记录接口返回关键字段（奖品名 / 分数 / 剩余次数）；
  - 记录抽奖后余额与 `point_ledgers` / `lottery_records` / `action_records` 落地值。
- 只读核对：schema 前后一致（`sqlite_master` 摘要比对）。

### 5. 收尾
- `git rebase dev` → 主目录 `git merge --ff-only`
- 清理临时探针脚本与自建 `.testdata-*`
- 报送里回答「是否需要重启 8123」

## 验收对照

| 用户要求 | 落点 |
| --- | --- |
| 签到每天默认把免费抽奖跑了 | `run_checkin` → `_with_daily_lottery` → `runner.run_action("lottery")` |
| 幂等（一天一次、不重复计分） | `action_records` SETTLED + 适配器先查次数 + write_unknown 闸 |
| 失败不阻断签到 | 抽奖摘要独立字段；`try/except` 全兜 |
| 真实记账 | `point_ledgers(reason=lottery)` + `lottery_records` + `action_records.gained_points` |
| 面板可见 | `checkin_records.detail_json.lottery` + 签到明细前端一行 |
| 明天自动跑 | 任务 #27 已含 `lottery` 动作（08:00）；签到路径也会抽，两条路径共用同一幂等键 |
