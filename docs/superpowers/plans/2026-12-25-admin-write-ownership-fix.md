# 管理员代操作写子表归属：实施计划（2026-12-25）

配套设计稿：`docs/superpowers/specs/2026-12-25-admin-write-ownership-audit.md`。
工作树：`.worktrees/feat-admin-write-ownership-20251225`，分支 `feat/admin-write-ownership-20251225`，基于 dev `0307081`。

## 1. brainstorming（结论式记录）

- 现象：管理员在 multi 模式下代用户跑签到/任务，用户看不到记录。根因不是某一条 SQL 写错，而是「管理员作用域 owner=None → `db._scope_active()` 为 False → owner 重写整体不激活」。
- 备选修法：
  1. 改 `db_scope`，让 `write_owner` 对原生 INSERT 也生效（最根上，但 `db.py`/`db_scope.py` 属并行批次，本批禁改）。
  2. 在每个写函数里按账号属主重绑作用域（与 8a91e16 已落地的 credit_service / login_service 口径一致）。→ **选这条**。
  3. 让管理员也用「写入即管理员」的强作用域（owner=管理员），代价是管理员读不到别人的账号 → 不可行。
- 关键约束：取不到账号归属时**不能**把作用域切成 `None`，那会让写从「用户本人」退回 0；必须原样沿用当前作用域。
- 兼容底线：single 模式 owner_scope 不激活，行为必须与改动前逐字节一致（`owner_id=0`）。

## 2. 步骤

1. （已完成）只读盘点七个服务的写路径，逐条记入口/表/owner 来源，写入设计稿第 1 节。
2. 写回归测试（先红）：
   - `backend/tests/test_admin_write_ownership_checkin.py`：管理员签到时 `checkin_records` / `point_ledgers` 归属；任务链 `sync_claim_record` 同口径；single 模式不变。
   - `backend/tests/test_admin_write_ownership_qwen.py`：管理员跑千问任务时 `qwen_task_records` / `point_ledgers` 归属；single 模式不变。
3. 复现（红）并贴出实际错误值。
4. 实现 `checkin_service.account_write_scope()`，在 `run_checkin` / `sync_claim_record` 的锁内包住写阶段。
5. 在 `qwen_tasks.save_record` / `_write_ledger` 内包 `cs.account_write_scope(account_id)`。
6. 复跑（绿），再跑受影响主题，最后全量。
7. 提交 → `git rebase dev` → 主目录 `git merge --ff-only`。

## 3. 先红证据（改动前，工作树内）

```
$env:AICTRL_DATA_DIR="<worktree>/backend/tests/.testdata"
python -m pytest tests/test_admin_write_ownership_checkin.py tests/test_admin_write_ownership_qwen.py -q

FF.F.
E  assert [1] == [2]        # 管理员代跑签到：checkin_records.owner_id = 管理员 1，期望账号属主 2
E  assert [0] == [2]        # sync_claim_record：checkin_records.owner_id = 0，期望 2
E  assert [1] == [2]        # qwen save_record：qwen_task_records.owner_id = 管理员 1，期望 2
3 failed, 2 passed in 2.06s
```

> 说明：两条 `passed` 是 single 模式基线用例（改动前 owner 本来就是 0），用来证明后续修复没有波及单机模式。

## 4. 后绿证据（改动后）

```
.....                                                                     [100%]
5 passed in 1.61s
```

受影响主题（签到 / 千问 / 归属 / 多用户 / 到期 / 积分，27 个文件）：

```
245 passed in 34.89s
```

全量（工作树 `backend/tests`）：

```
1 failed, 2609 passed, 5 xfailed in 364.41s
FAILED tests/test_deploy_template.py::test_install_script_syntax_and_wiring
```

失败原因：`/bin/bash: C:codezcodeaiControl...install_systemd.sh: No such file or directory` —— WSL bash 不认 `C:\\` 路径，是本批已知环境失败（与本改动无关，改动前后表现一致）。

## 5. 验收

- 设计稿第 1 节的 31 条路径逐条给出入口/表/owner 来源/实际归属/是否错配/依据。
- 两处缺陷各配先红后绿回归测试（共 5 个用例，含 2 个 single 模式基线）。
- 全量 2609 passed，唯一失败为已知环境项。
- 改动只在 `backend/app/services/checkin_service.py`、`backend/app/services/qwen_tasks.py`、两份新增测试、两份新增文档。
- 合回方式：`git rebase dev` → 主目录 `git merge --ff-only`，只提交本地，不 push。
