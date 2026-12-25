# 签到积分「未知」口径实施计划（2026-12-26）

设计稿：`docs/superpowers/specs/2026-12-26-checkin-points-unknown-design.md`

工作树：`.worktrees/feat-checkin-points-fix-20251226`，分支 `feat/checkin-points-fix-20251226`（基于 `91b0ef4`）。
测试只在工作树内跑，`AICTRL_DATA_DIR` = 工作树下 `backend/tests/.testdata`。

## 步骤（TDD：先红后绿）

### S1 先写失败测试 `backend/tests/test_checkin_points_unknown.py`

| 用例 | 锁定的缺陷 |
| --- | --- |
| `test_adapter_result_points_after_defaults_to_unknown` | 契约：默认值必须是 None |
| `test_board_legacy_ok_row_with_zero_after_is_unknown` | 老记录 15470→0 必须变「未知」，delta 为 None |
| `test_board_legacy_no_write_row_shows_unchanged` | qwenwork 538→0（unsupported）显示 538→538、delta 0 |
| `test_board_keeps_known_values_and_zero_delta` | 回归：100→150 delta 50；500→500 delta 0；0→0 delta 0 |
| `test_run_checkin_fills_after_from_balance_api` | 签到响应无余额时调平台余额接口，落库为真实值 |
| `test_run_checkin_unknown_after_is_not_written_as_zero` | 余额接口也失败时 detail 记 known=false，账本用本地累计，不写快照 |
| `test_minimax_checkin_response_has_no_balance` | 回放 MiniMax 真实响应形状：`_checkin` 不给 points_after |

### S2 后端契约与取数

1. `adapters/base.py`：`points_after: int | None = None`。
2. `services/checkin_service.py`：
   - 新增 `points_after_of(detail, before, after, result)`（唯一判定口径，看板复用）；
   - `_run_checkin` 按「签到响应 → balance() → unchanged / unknown」取值，写 detail 标志；
   - 账本 `balance_after` 与快照在未知时用本地累计 / 跳过。
3. `services/checkin_board.py`：`_item` 用 `cs.points_after_of`，输出
   `points_after/delta/points_after_basis/points_known/points_note`。

### S3 前端

`frontend/dist/js/pages/checkins.js`：`ckPts` 占位、null delta、未知 chip、刷新余额按钮；
`frontend/dist/css/app.css` 补 chip / 按钮样式。

### S4 验证

- `python -m pytest tests/test_checkin_points_unknown.py -q`（新用例全绿）
- `python -m pytest tests -q`（全量；已知环境失败：deploy_template bash 路径、autostart 注册表）
- 线上库副本回放：只读备份 → 旧代码渲染 vs 新代码渲染文本对比 → 独立端口 + 库副本起临时实例截图
- 清掉 `tmp_probe_*.py`、`.livecopy`、`.testdata-*` 等临时物

### S5 合回

`git rebase dev` → 主目录 `git merge --ff-only`（不 push、不发版、不改版本号）。
