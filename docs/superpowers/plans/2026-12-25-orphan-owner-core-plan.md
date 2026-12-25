# 无主行收口（积分 / 客户端同步 / 种子 / runner）实施计划

日期：2026-12-25　工作树：`.worktrees/feat-orphan-owner-core-20251225`

## 步骤

1. **探针定性**（已完成）：`tmp_probe_orphans.py` 在 multi + 无作用域下逐条跑，得到
   67/88/720 = 0 行；418 = 1 行；seed = 2 行 tasks；runner._save = 4 行；apply_expiry_rules = 1 行。
2. **先红**：新增测试（只新增，不改既有文件）
   - `tests/test_orphan_owner_credits_write_scope.py`
     - 67/88/720 锁定「已按账号属主落库」+ 作用域兜底（账号行不存在时沿用当前 owner）
     - apply_expiry_rules 按账号属主落 point_expiries ← **红**
   - `tests/test_orphan_owner_sync_seed_runner_write_scope.py`
     - bind_account → account_profiles 归属 ← **红**
     - seed multi + 管理员 → tasks 归管理员 ← **红**
     - seed multi 无管理员 → 不写出厂账号 / 任务 ← **红**
     - runner._save → point_ledgers / action_records 归账号属主 ← **红**
   - `tests/test_orphan_owner_sync_seed_runner_guard.py`
     - 初始化 → 积分同步 → 客户端同步 → runner 一条链路跑完 `orphan_total()==0` ← **红**
3. **改代码**（四处文件、改动最小化）
   - `services/credit_service.py`：`_account_owner` 用 `None` 表示「取不到归属」，
     `_account_scope` 取不到时沿用当前 `owner/write_owner`；`apply_expiry_rules` 的读写
     逐账号包作用域。
   - `switcher/sync.py`：`bind_account` 写事务包 `checkin_service.account_write_scope(account_id)`
     （函数内导入，避免模块级循环依赖）。
   - `seed.py`：新增 `_seed_owner()`（single→0，multi→第一个启用的管理员，没有→None）；
     `seed()` 为 None 时跳过出厂账号 / 任务，两处原生 INSERT 显式写 `owner_id`。
   - `services/runner.py`：`_save` 的写事务与尾部 `apply_expiry_rules` 一起包
     `cs.account_write_scope(a)`。
4. **转绿**：跑三个新文件 → 绿；再跑相关既有文件（tasks / b_tier / multiuser / isolation /
   legacy_ownership_* / credits / switcher）→ 绿。
5. **写入量对比**：`tmp_probe_writes.py` 统计 `db._scope_sql` 实际执行的语句（按动词分桶），
   同一份数据（3 用户 × 2 账号）在基线工作树（c23fdc5）与修复后工作树各跑一遍。
6. **全量**：`python -m pytest tests -q`（隔离工作树、`AICTRL_DATA_DIR=.testdata`），
   只允许 `test_deploy_template::test_install_script_syntax_and_wiring` 失败。
7. **收尾**：删探针与自建 `.testdata-*`；`git rebase dev` → 主目录 `git merge --ff-only`；
   只提交本地，不 push。

## 风险

- `_account_owner` 语义从「int（缺失=0）」改为「int | None」：只在本文件内使用，调用方是
  `_account_scope`，已一并改。
- seed 在 multi 下不再无条件建默认任务：老库已有账号时 seed 本来就早退，不受影响；
  single 模式行为不变。
- 作用域内读 `point_expiries` 会带上 owner 条件：存量 `owner_id=0` 的行读不到，可能出现
  「同账号同到期日两条（一条 0、一条属主）」。这是存量迁移问题，本批不处理，已在汇报里列为待登记。

## 写入量（实测，tmp_probe_writes.py：3 用户 × 2 账号，同一份数据）

| 指标 | 基线 c23fdc5 | 本批 a9e45f5 | 变化 |
|------|--------------|---------------|------|
| 写语句（INSERT+UPDATE+DELETE） | 54 | 54 | 0（无写放大） |
| INSERT | 42 | 42 | 0 |
| UPDATE | 12 | 12 | 0 |
| SELECT | 84 | 96 | +12（bind_account 每账号 1 条、apply_expiry_rules 每账号 1 条，全走主键 / 索引） |
| 缓冲后仍有的无主行 | account_profiles 6 / tasks 0（本数据 seed 早退）/ point_ledgers 12 / action_records 6 / point_expiries 6 | 0 | 归零 |

结论：归属改造只增加按主键查 owner 的 SELECT，不增加任何写语句、也没有按用户扇出。
