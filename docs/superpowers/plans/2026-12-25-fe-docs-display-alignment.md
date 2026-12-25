# 前端口径展示对齐 + i18n 补齐 实施计划（2026-12-25）

> 编号：F165。

## 前置
- 工作树：`.worktrees/feat-fe-docs-panel-copy-20261225`（分支 `feat/fe-docs-panel-copy-20261225`），已 reset 到 dev HEAD `c3d6317` 并保留上一轮未提交草稿；旧草稿临时脚本 `.check_*.py` / `.scan_i18n.py` 不提交并清理。
- 红线：不改 `backend/app/**`、`backend/app/api/accounts.py`、`backend/app/services/export_service.py`；只提交本地，不 push。

## 步骤
1. 写设计稿 `docs/superpowers/specs/2026-12-25-fe-docs-display-alignment-design.md` 与本计划。
2. `frontend/dist/js/ui.js` 增加共享口径函数：`streakLabel`、`signinSourceLabel` / `signinSourceChip`、`checkinBalanceSummary`。
3. 对齐展示：
   - `pages/xhx-tasks.js`：`xhxStreakLabel` → platform_checkin「累计打卡 N 天」，否则「本机连续打卡 N 天」。
   - `pages/accounts.js`：`streakText` / 详情摘要 / 列表统计口径；`channelChip` 与历史行 `via` 追加来源徽标；`checkinResultSection` 渲染「余额口径」。
   - `pages/credits.js`：账号概览连签口径改用 `streakLabel`。
   - `pages/checkins.js`：`ckFacts` 动态标签 + 平台累计徽标；`ckChannelChip` / 筛选 / 详情展示来源。
4. `frontend/dist/js/i18n-en.js` 补齐 exact + pattern，清理上一轮未使用的「连续打卡」条目；保持 `test_i18n.py` 的源码存在性检查通过。
5. 新增 `backend/tests/test_fe_docs_display_alignment.py`（先写测试并确认失败，再实现到绿——本批因上一轮已有部分草稿，提交前逐项跑断言确认覆盖）。
6. 验证：`node --check` 覆盖所有改动 JS；跑新增 tests、受影响的 `test_i18n.py` / `test_xhx_tasks.py` / `test_codearts_adapter.py` / `test_checkin_board.py` / `test_task_visualization.py`；再跑全量 `python -m pytest tests -q`（已知环境失败两项：`test_deploy_template.py::test_install_script_syntax_and_wiring`、`test_autostart.py::test_windows_registry_run_entry_toggle` 单跑可过）。
7. 工作树提交（按逻辑拆分或一个可验收增量），回主目录 `dev` 做 `git merge --ff-only`，核对 `git log` 与 `git status`，不 push。
8. 汇报：三处「后端真实返回 → 改前 → 改后」对照、测试与断言、提交 SHA、工作树路径、需后端配合清单。
