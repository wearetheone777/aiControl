# 实施计划：商汤签到全自动（2026-12-26）

工作树 `.worktrees/feat-xhx-auto-checkin-20251226`，分支 `feat/xhx-auto-checkin-20251226`。

## Task 1 每日积分签到内建客户端兜底
- 文件：`backend/app/services/checkin_service.py`
- 新增 `_xhx_desktop_claim(adapter, res)`；`_run_checkin` 在 `res = adapter.checkin()` 之后接线。
- 测试：`tests/test_xhx_tasks.py`
  - `test_checkin_desktop_claim_succeeds_when_http_grant_false`
  - `test_checkin_desktop_claim_transient_failure_retryable`

## Task 2 社区打卡取文方式与等待策略
- 文件：`backend/app/services/xhx_desktop.py`
- `_body_text` / `_composer_text` 用 textContent；`_community_daily_checkin_on` 轻推首页 + 新增
  `case_button_not_clickable`。
- 测试：
  - `test_body_text_reads_text_content_when_inner_text_empty`
  - `test_community_checkin_works_when_inner_text_empty`
  - `test_community_checkin_nudges_home_at_most_three_times`

## Task 3 瞬时失败可重试
- 文件：`backend/app/services/xhx_tasks.py`、`backend/app/services/runner.py`
- 测试：`test_xhx_tasks_transient_desktop_failure_is_retryable`

## Task 4 实跑验证
- 独立端口实例 + 库副本：`AICTRL_DATA_DIR=backend/tests/.testdata`、端口 8199。
- 真跑：`checkin_service.run_checkin(41)`、`run_checkin(43)`、`xhx_tasks.run_account`；
  记录余额变化、`checkin_records.channel/code/gained_points`；确认 `auth.json` 还原为 #41。
