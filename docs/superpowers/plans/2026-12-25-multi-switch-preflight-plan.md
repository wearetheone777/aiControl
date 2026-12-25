# 实施计划：单模式 → 多用户切换预检（3 条）

分支 `feat/multi-switch-preflight-20251225`，工作树 `.worktrees/feat-multi-switch-preflight-20251225`，基线 `77484ad`。
测试纪律：只在工作树内跑；`AICTRL_DATA_DIR` = `backend/tests/.testdata`；不设 `AICTRL_ALLOW_DATA_RESET`。

## 步骤

1. **文档**：本 spec + 本 plan（仅新增，不改 FEATURE-BACKLOG / ITERATION / README）。
2. **条目 3 先红**：`backend/tests/test_multi_switch_preflight_migration_count.py`
   - 造一个库：四张回填表 0 行、`notifications`/`point_ledgers` 各有 0 号行 → 断言 doctor 的
     「数据迁移」项是 `warn` 且 message 里出现**全库** 0 号行数（当前实现会给出 `ok` 且只说 561/0 → 红）。
   - 断言 `db.owner_zero_census()` 的 `total` = 各表之和（函数不存在 → 红）。
3. **条目 3 绿**：`db.owner_zero_census()`（只读）+ `doctor._migration` 改写 message/hint。
4. **条目 1 先红**：`backend/tests/test_multi_switch_preflight_report.py`
   - 单模式、users 空、账号 0 号 → `report()["adoption"]["mode"] == "first_admin"` 且 rows 计数正确（模块不存在 → 红）；
   - users 非空且账号 0 号 → `mode == "blocked" `，steps 里有「先解决 owner 归属」；
   - 只读：调用前后 `aiocontrol.db` 的 sha256 与 `migration-state.json` 均不变，`audit_logs` 行数不变；
   - CLI：`cli.main(["preflight-multi"])` 输出含「切换预检」且不触发 `db.migrate`（monkeypatch 成抛错仍能跑）。
5. **条目 1 绿**：`services/multi_switch_preflight.py` + `cli.py` 子命令（该命令跳过 `init_db`）。
6. **条目 2**：`backend/tests/test_multi_switch_preflight_ownership.py` —— multi 下无环境作用域跑
   `run_checkin` / `sync_claim_record` / `notifier.emit(account_id)` / 系统广播，断言三张表归属与
   「无 owner 0 新行」；并锁定 `_BACKFILL_TABLES` 仍是四张（三张表的存量回填需独立开关步骤）。
7. **真库副本实跑**：把线上库 `sqlite3 backup` 到工作树 `.testdata`，用副本跑
   `python -m app.cli preflight-multi`，把输出贴进汇报（副本用完删除）。
8. **验证**：相关测试 → 全量 `python -m pytest tests -q`（只允许已知 \
   `test_deploy_template::test_install_script_syntax_and_wiring` 失败）。
9. **提交**：一个增量一个 commit（3 条可分开），`git rebase dev` → 主目录 `git merge --ff-only`，不 push。
10. **收尾**：删 `tmp_probe_*.py` 与自建 `.testdata*`，保留主目录两个未跟踪目录不动。
