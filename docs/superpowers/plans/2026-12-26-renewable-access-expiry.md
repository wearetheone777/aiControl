# 可续期账号 access 临期口径 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 可续期账号 access 剩余 ≤ threshold_hours 时判 `expiring_soon` 且 `next_action` 仍为 `renew`，不改变续期行为。

**Architecture:** 仅改 `backend/app/services/credential_watch.py` 的 `_state_for` 可续期分支与 `inspect_credentials` 的 `effective_exp` 选择，并新增纯加法字段 `access_expiring_soon`；`run()` / `_should_attempt()` / 退避 / 留痕 / 通知不动。

**Tech Stack:** Python 3.12 标准库 + pytest / Starlette TestClient。

## Global Constraints
- 只在隔离工作树改代码与跑测试；`AICTRL_DATA_DIR` 指向 `backend/tests/.testdata`；不设 `AICTRL_ALLOW_DATA_RESET`。
- 不重启 8123，不 push，不改版本号/依赖/CI，不动 FEATURE-BACKLOG / ITERATION / README。

---

### Task 1: 先红——新增回归测试并调整 1 处既有断言

**Files:**
- Modify: `backend/tests/test_credential_watch.py`

- [ ] Step 1: 在文件末尾新增 5 条测试：可续期 access 8h/阈值72 → expiring_soon + renew；可续期 access 100h → ok；不可续期 access 将到期 → expiring_soon/relogin；GET 不产生 credential_renew 写入；可续期 refresh 可知但 access 临期时 effective_expires_at 指向 access。
- [ ] Step 2: 将 `test_explicit_auto_renew_renews_once_clears_backoff_and_leaves_trace` 中续期后的 `state == "ok"` 改为 `expiring_soon` + `next_action == "renew"`（理由：新口径下 MiniMax 续期后 access 12h ≤ 阈值 24h）。
- [ ] Step 3: 隔离工作树运行 `python -m pytest tests/test_credential_watch.py -q`，确认新测试按预期红（state=ok / reason_code=renewable_ok / access_expiring_soon 缺失 / effective 指向 refresh）。

### Task 2: 转绿——实现分类与有效到期时间口径

**Files:**
- Modify: `backend/app/services/credential_watch.py`

- [ ] Step 1: `_state_for` 可续期分支在 access 已过期判断之后新增：`access_exp and (access_exp - now_ts) <= threshold_hours * 3600` → `expiring_soon / access_expiring_soon_renewable`，文案点明可自动续期。
- [ ] Step 2: `inspect_credentials` 中可续期且 access 已过期或临期时 `eff_exp=access_exp`、`eff_source=access_src`，否则沿用原规则；item 增加 `access_expiring_soon` 布尔字段。
- [ ] Step 3: 运行 `python -m pytest tests/test_credential_watch.py -q` 确认全绿。

### Task 3: 全量验证与提交

- [ ] Step 1: 隔离工作树跑全量 `python -m pytest tests -q`，确认仅已知环境项 `test_deploy_template::test_install_script_syntax_and_wiring` 失败。
- [ ] Step 2: 核对 `git diff` 仅涉及服务、测试与设计/计划文档；本地提交（不 push）。
