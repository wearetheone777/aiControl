# 审计字段补齐 + doctor 可执行下一步 Implementation Plan

> **For agentic workers:** 本批由单会话内联执行（不派子 Agent），步骤用 `- [ ]` 跟踪。
> 主目录禁止跑 pytest；一切测试在工作树 `.worktrees/feat-audit-doctor-next-20251226` 内、
> `AICTRL_DATA_DIR=backend/tests/.testdata` 下进行。

**Goal:** 审计 detail 纯加法补 `same_batch_dup` / `exit_code`；doctor 给出带真实 id、带预期退出码的下一步命令；修掉 doctor「今日签到」分子分母口径错。

**Architecture:** 退出码判定下沉到 `db`（审计在 db 里写，cli 引用同一份，杜绝两处手抄）；doctor 的
`_migration` 改为返回只读事实字典，由新的 `_next_steps()` 生成结构化建议，`run()` 追加
`next_steps` / `next_steps_note` 两个顶层键。所有改动都是加法，既有键名与口径不变。

**Tech Stack:** Python 3.12 / Starlette / 标准库 sqlite3 / argparse / pytest。

## Global Constraints

- 只改 `backend/app/services/doctor.py`、`backend/app/cli.py`、`backend/app/db.py`、
  `backend/app/services/multi_switch_preflight.py`、`docs/MULTI-SWITCH-RUNBOOK.md` 与新增测试。
- `db.py` 只允许「审计 detail 加字段」与「只读查询 / 纯函数」；不得改 `_backfill_owner_rows`、
  `assign_account_owner` 的写入与合并逻辑、`_optional_backfill_rows` 的判定。
- 不改 `EXIT_CODES_HELP` 的四值口径、不改 SCHEMA、版本号、CI、依赖、前端；不登记 F 号。
- 测试只用 `.testdata`；不设 `AICTRL_ALLOW_DATA_RESET`；不碰主库 / `.bak` / incident；不跑 `--apply` 打真库。
- 已知环境失败：`tests/test_deploy_template.py::test_install_script_syntax_and_wiring`。

---

### Task 1: 退出码单一事实源（db 提供，cli 引用）

**Files:**
- Modify: `backend/app/db.py`（可选回填段之前插入常量与两个纯函数）
- Modify: `backend/app/cli.py:35-48`（常量改为引用 db）、`cli.py:151-176`（两个函数改为委托）
- Test: `backend/tests/test_audit_detail_additive.py`（Task 2 一起写）

**Interfaces (Produces):** `db.EXIT_OK=0` / `db.EXIT_SKIPPED=1` / `db.EXIT_MISSING_DB=2` /
`db.EXIT_FAILED=3`；`db.backfill_exit_code(result: dict) -> int`；
`db.owner_assign_exit_code(result: dict) -> int`；`cli.EXIT_*` 为同值别名。

- [ ] 把四个码值与 `backfill_exit_code` / `owner_assign_exit_code` 落到 `db`；`cli` 的
      `_backfill_exit_code` / `_assign_owner_exit_code` 改为「逐项求 `db.*` 后取 `max`」。
- [ ] 确认 `cli.EXIT_OK == db.EXIT_OK == 0` 等四值不变（既有 `test_exit_code_taxonomy_is_stable` 即证据）。

### Task 2: 审计 detail 纯加法

**Files:**
- Modify: `backend/app/db.py`（`run_optional_backfill` 成功/失败审计、`assign_account_owner` 成功/失败审计）
- Test: `backend/tests/test_audit_detail_additive.py`

**Interfaces (Produces):** 三个 action 的 detail 新增 `same_batch_dup`(int) / `same_batch_dup_ids`(list) /
`exit_code`(int)；`_failed` 两条恒 `0 / [] / 3`。

- [ ] **Step 1: 写红测**（5 个用例：ledger 成功案、checkin 成功案、有 no_owner 时 exit_code=1、
      assign 成功案、两条 failed 审计 `exit_code=3`；每个成功案都逐键比对旧键）
- [ ] **Step 2: 跑红**：`python -m pytest tests/test_audit_detail_additive.py -q` → KeyError / 断言失败
- [ ] **Step 3: 实现**：

```python
# run_optional_backfill 成功审计里
"same_batch_dup": info["same_batch_dup"],
"same_batch_dup_ids": info["same_batch_dup_ids"],
"exit_code": backfill_exit_code(out),
# assign_account_owner 成功审计里
"same_batch_dup": 0, "same_batch_dup_ids": [],
"exit_code": owner_assign_exit_code(out),
# 两条 _failed 审计里
"same_batch_dup": 0, "same_batch_dup_ids": [], "exit_code": EXIT_FAILED,
```

- [ ] **Step 4: 跑绿**：同一条命令 → 5 passed
- [ ] **Step 5: 改既有断言**（单列说明）：
      `tests/test_cli_exit_codes_and_counts.py::test_same_batch_dup_is_split_from_owner_merge`
      里 `"same_batch_dup" not in detail` → 断言 `detail["same_batch_dup"] == 1`、
      `detail["same_batch_dup_ids"] == [second]`、`detail["exit_code"] == 0`，
      并保留 `detail["merged_ids"] == [second]`（旧键不变）。
- [ ] **Step 6: commit**：`feat(cli): 审计 detail 补 same_batch_dup 与 exit_code（纯加法）`

### Task 3: doctor 下一步建议

**Files:**
- Modify: `backend/app/services/doctor.py`（`_migration` 返回事实、新增 `_owner_facts` /
  `_next_steps` / `_step` / `NEXT_STEPS_NOTE`、`run()` 追加两个键）
- Modify: `backend/app/cli.py:cmd_doctor`（文本模式打印）
- Test: `backend/tests/test_doctor_next_steps.py`

**Interfaces (Produces):** `doctor.run()["next_steps"]` 为
`[{"key","title","command","expect_exit_code","expect","note"}]`；`["next_steps_note"]` 为 str。

- [ ] **Step 1: 写红测**（a 空库结构与空数组；b 真实 id；c 无管理员说「先建管理员」；
      d 可选回填 dry-run 与预期 0；e 有 no_owner 时预期 1；f 四表指向 preflight-multi；
      g 任何 command 不含 `--apply`；h 生成过程零写入；i CLI 打印；j 多账号截断到 5 条）
- [ ] **Step 2: 跑红**
- [ ] **Step 3: 实现** 生成规则（按优先级，最多 4 条）：assign-owner / create_admin →
      backfill-legacy（dry-run） → preflight-multi（四表 + 不在回填范围）。
      同时修掉「四表也让你跑 backfill-legacy」的错话（改指 `migrate()` + `preflight-multi` 第三节）。
- [ ] **Step 4: 跑绿**
- [ ] **Step 5: commit**：`feat(doctor): 按库内真实 id 给出下一步命令与预期退出码`

### Task 4: doctor「今日签到」分子口径（条目 3）

**Files:**
- Modify: `backend/app/services/doctor.py:_tasks`
- Test: `backend/tests/test_doctor_today_active_only.py`

- [ ] **Step 1: 写红测**：1 个活跃账号 + 1 个回收站账号今天各一条 `ok` → 读数是 `1/1`（旧实现给 `2/1`）
- [ ] **Step 2: 跑红**（断言失败，实际 `2/1`）
- [ ] **Step 3: 实现**：`done` 只统计 `account_id IN (SELECT id FROM accounts WHERE status='active')`
- [ ] **Step 4: 跑绿**
- [ ] **Step 5: commit**：`fix(doctor): 今日签到只统计活跃账号，避免回收站账号把分子顶过分母`

### Task 5: runbook + 证据 + 全量

- [ ] `docs/MULTI-SWITCH-RUNBOOK.md` 第 10 节新增 10.3：审计新增字段与退出码的关系
      （每步/每账号语义、整体码取最严重值、失败审计恒 3、旧键不变）
- [ ] 真库**副本**上跑 `python -m app.cli doctor`（`AICTRL_DATA_DIR` 指向副本目录），
      把完整建议文本写进汇报；副本用完删除
- [ ] 工作树内全量：`python -m pytest tests -q`（预期基线 + 新增用例数，仅 1 项已知环境失败）
- [ ] `git rebase dev` → 主目录 `git merge --ff-only`；清掉临时目录与副本；不 push
