# 2026-12-26 CLI 退出码可判 + 可选回填计数口径（实施计划）

设计：`docs/superpowers/specs/2026-12-26-cli-exit-and-count-design.md`
工作树：`.worktrees/feat-cli-exit-count-20251226`（分支 `feat/cli-exit-count-20251226`，基于 dev `847de2c`）
测试纪律：只在工作树内跑；`AICTRL_DATA_DIR` = `backend/tests/.testdata`；不设 `AICTRL_ALLOW_DATA_RESET`；
主目录与主库一行不动。

## 步骤（TDD：先红后绿）

1. **写设计稿与计划**（本文件）——已做。
2. **先红**：新增 `backend/tests/test_cli_exit_codes_and_counts.py`（不碰既有测试文件），覆盖
   - 条目 1：0/1/2/3 四情形 + `--help` 文案 + `subprocess` 真实进程退出码 + assign-owner 对齐（failed → 3）；
   - 条目 2：`same_batch_dup` 与 `merged` 的区分、dry == apply 五项逐项相等、计数不漏行、审计字段、跳过态结构稳定；
   - 条目 3：预检第五节的三分数字与 `db` dry-run / apply 逐项对得上。
   跑 `python -m pytest tests/test_cli_exit_codes_and_counts.py -q` → 必须红（`cli.EXIT_OK` 等常量还不存在、
   `same_batch_dup` 还没有）。
3. **实现条目 1**：`backend/app/cli.py`
   - 常量 `EXIT_OK / EXIT_SKIPPED / EXIT_MISSING_DB / EXIT_FAILED` + `_EXIT_TEXT` + `EXIT_CODES_HELP`；
   - `_backfill_exit_code()` / `_assign_owner_exit_code()`；
   - `cmd_backfill_legacy` 三条出口都返回算出来的码，`--json` 带 `exit_code`，文本末尾打一行结论；
   - 两个子命令的 `--help` epilog 用 `EXIT_CODES_HELP`，模块 docstring 同步。
4. **实现条目 2**：`backend/app/db.py`
   - `_optional_backfill_result` / `_optional_backfill_rows` 骨架加 `same_batch_dup` / `same_batch_dup_ids`；
   - `seen` 换成 `carriers`（记录本批已转走的载体 id），同键判定用 `key in carriers`；
   - **写入分支与审计 payload 都不动**（审计新增字段属于改数据格式，按红线要先问用户；
     同批互并的解释只放在 CLI / 预检报表与 runbook 里，测试锁住审计没有多出字段）。
5. **实现条目 3**：`backend/app/services/multi_switch_preflight.py`
   - `_optional_backfill()` 记本批已出现的天然键，新增 `same_batch_dup`；`out` 加合计；
   - `render()` 第五节三分（转移 / 并入已有属主行 / 同批互并）+ 一句结果说明。
6. **文档**：`docs/MULTI-SWITCH-RUNBOOK.md`
   - 工具表下方加「退出码」提示；新增第 10 节「退出码与计数口径（脚本可判）」；
   - 步骤 4/5 的样板输出补 `同批互并` 与退出码（副本实测那条路会返回 1，并解释为什么是预期）；
   - 第 7.3 节「不可无损还原」补一句：同批互并的行内容并进载体、**不是内容丢失**，但仍只能靠备份核对。
7. **跑测试**：新文件全绿 → 相关既有文件（`test_optional_ledger_checkin_backfill.py`、
   `test_assign_owner_batch_tool.py`、`test_preflight_dirty_owner.py`、`test_doctor_backfill_collectable.py`、
   `test_dryrun_missing_db_guard.py`、`test_multi_switch_preflight_report.py`）全绿 → 全量。
8. **收尾**：删 `tmp_probe_dup.py` 与自建 `.testdata-*`（工作树内）；`git rebase dev` → 主目录 `git merge --ff-only`；
   只提交本地，不 push、不登记 F 号。

## 验收清单

- [ ] `backfill-legacy`：`failed` → 3、有阻断行 → 1、无事可做/全部处理完 → 0、缺库 → 2；`--json` 有 `exit_code`；
- [ ] `assign-owner`：`failed` → 3，其余 `skipped` → 1，正常 → 0（与 backfill-legacy 同码同文案）；
- [ ] `--help` 与 runbook 都写清四个码；
- [ ] dry-run 的 `backfilled / merged / same_batch_dup` 与 apply 逐项相等，且真跑后没有 counted-as-merged 的行留在 0 号；
- [ ] 预检第五节的「转移 / 并入已有属主行 / 同批互并」与真跑数字一致；
- [ ] 新增测试全绿、全量仅已知环境失败（WSL `test_deploy_template`）。
