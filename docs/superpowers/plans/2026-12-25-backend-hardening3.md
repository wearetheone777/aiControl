# 后端健壮性加固批次三 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development（推荐）或
> superpowers:executing-plans 逐任务执行。步骤用 `- [ ]` 跟踪。

**Goal:** 修复设置写路径、账号 CSV 口径、分平台窗口统计、积分读路径四处已复现的后端缺陷，各配回归测试。

**Architecture:** 只改三个服务文件（settings / export_service / credit_service）的值层逻辑，不改路由与字段。

**Tech Stack:** Python 3 / Starlette / 标准库 sqlite3 / pytest（本地回放，临时数据目录）。

## Global Constraints
- 只用临时数据目录（`AICTRL_DATA_DIR=.testdata` + `clean` fixture 覆盖），不碰真实 data/。
- 不引第三方依赖、不改 CI / 版本号 / 对外 API 形状。
- 不碰受保护对象（WorkBuddy 凭据 / wb2api / claude-remote / magpie / 库内签到积分记录 / 旧工作树）。
- 行为改动仅限「脏值不 500 / 未来流水不计入 / CSV 口径与面板一致」。

---

### Task 1: F146 设置写路径数值健壮性

**Files:** Modify `backend/app/services/settings.py`（`update()` 内 `critical > warn` 比较处）；
Test `backend/tests/test_backend_hardening3.py`。

- [ ] Step 1: 写失败测试 `test_settings_update_survives_corrupt_stored_numbers` + `test_settings_update_still_rejects_real_inversion`。
- [ ] Step 2: 运行 → 预期 RED（第一支 PUT 500 / TypeError）。
- [ ] Step 3: 把比较两侧改用 `_safe_int` 归一（`data` 有则取 data，否则取 `get()`，再 `_safe_int`）。
- [ ] Step 4: 运行 → 两支都过；`test_notify`/`test_multi_settings_updates` 不回归。

### Task 2: F147 账号清单 CSV 今日口径统一
**Files:** Modify `backend/app/services/export_service.py`（`accounts_csv`）；Test 同上文件。
- [ ] Step 1: 写 `test_accounts_csv_hides_stale_failure_after_new_credential` + `test_accounts_csv_keeps_real_today_result`。
- [ ] Step 2: 运行 → RED（CSV 里仍出现 failed）。
- [ ] Step 3: 查询补 `r.finished_at AS today_finished_at` 与 `a.credential_issued_at`；逐行用 `cs.stale_failure` 清空。
- [ ] Step 4: 运行 → 过；`test_p1::test_accounts_csv_export_has_no_credentials` 不回归。

### Task 3: F148 分平台窗口统计上界
**Files:** Modify `backend/app/services/credit_service.py`（`by_platform` 进出查询）；Test 同上。
- [ ] Step 1: 写 `test_by_platform_ignores_future_dated_ledgers`。
- [ ] Step 2: 运行 → RED（gained=510）。
- [ ] Step 3: 查询加 `AND substr(ts,1,10) <= today`。
- [ ] Step 4: 运行 → 过；`test_credits_platform` 不回归。

### Task 4: F149 积分读路径脏值容错
**Files:** Modify `backend/app/services/credit_service.py`（新增 `_safe_balance` 并用于 trend/by_platform/latest_balance/balance_history/account_stats）；Test 同上。
- [ ] Step 1: 写 `test_credit_read_tolerates_non_numeric_balance_snapshot`。
- [ ] Step 2: 运行 → RED（trend/by-platform 500）。
- [ ] Step 3: 加 `_safe_balance` 并替换四处 int() 读。
- [ ] Step 4: 运行 → 过；`test_credits`/`test_balance_samples` 不回归。

### Task 5: 收尾
- [ ] 受影响主题测试 + 全量 `python -m pytest tests -q`（预期仅 `test_deploy_template` 已知环境失败）。
- [ ] 登记 F146–F149 到 `docs/FEATURE-BACKLOG.md` 与 `docs/ITERATION.md`；本地提交（不 push）。
