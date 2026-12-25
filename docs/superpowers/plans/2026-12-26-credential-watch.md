# Credential Watch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新增只读凭据到期前瞻服务、API 与显式开启的自动续期及通知留痕，附平台盘点与先红后绿测试。

**Architecture:** 新服务 `app/services/credential_watch.py` 纯本地解析凭据有效期与续期归属（不发网络请求），分类为 `expired` / `expiring_soon` / `ok`；显式 `auto_renew=True` 时调用 `credential_service.refresh_account` 并复用 `renew_fail_count`/`renew_retry_at` 退避与 `action_records` 留痕；通知走 `notifier.emit("cred_expiring", ...)`；路由挂在已导入的 `app/api/accounts.py` 中并放在 `/api/accounts/{account_id}` 之前。

**Tech Stack:** Python 3.12 标准库 + Starlette（既有 `@endpoint`）+ pytest / TestClient。

## Global Constraints
- 只在隔离工作树 `C:\code\zcode\aiControl\.worktrees\feat-auto-20261226-926d1e6a` 改代码与跑测试，`AICTRL_DATA_DIR` 指向 `backend/tests/.testdata`。
- 不动 `doctor.py`、`cli/**`、`task_service.py`、`qwen_tasks.py`、`credit_service.py`、`checkin_board.py`、`adapters/minimax.py`、前端文件、`docs/ITERATION.md`、`FEATURE-BACKLOG.md`、`README.md`。
- 不改 `main.py` 与 `aicontrol-backend.spec`（服务被 `accounts.py` 直接 import，路由已在 `accounts.py` 注册）。
- 绝不重登、不索要密码/验证码、不泄露令牌明文；默认只读。

---

### Task 1: 凭据前瞻服务（纯函数解析 + 三态分类 + 续期能力判定）

**Files:**
- Create: `backend/app/services/credential_watch.py`
- Test: `backend/tests/test_credential_watch.py`

**Interfaces:**
- Produces: `inspect_credentials(threshold_hours=None, now=None, account_id=None) -> dict`、`renew_capability_for(a, cred=None) -> tuple[str, str]`、`effective_threshold_hours()`。

- [ ] Step 1: 写三态分类、`expiresAtMs`/JWT/refresh exp 解析、各平台续期能力的失败测试并运行确认红（模块不存在）。
- [ ] Step 2: 实现 `credential_watch.py` 的解析与 `inspect_credentials`，跑测试转绿。

### Task 2: 显式自动续期、退避留痕与通知

**Files:**
- Modify: `backend/app/services/credential_watch.py`
- Test: `backend/tests/test_credential_watch.py`

**Interfaces:**
- Consumes: Task 1 `inspect_credentials`；`credential_service.refresh_account`、`credential_service.renew_backoff_seconds`；`notifier.emit`、`notifier.message`。
- Produces: `run(threshold_hours=None, auto_renew=False, notify=False, account_id=None, now=None, request=None) -> dict`、`build_alert_message(report) -> dict`。

- [ ] Step 1: 写默认只读无副作用、`auto_renew=True` 单次尝试、成功清退避、失败退避与窗口内跳过（不重试风暴）、留痕脱敏与 `notify=True` 去重通知的失败测试，确认红。
- [ ] Step 2: 实现 `run` / `build_alert_message` 转绿。

### Task 3: API 路由与全量验证

**Files:**
- Modify: `backend/app/api/accounts.py`（在 `/api/accounts/{account_id}` 之前注册 `/api/accounts/credential-expiry`）
- Test: `backend/tests/test_credential_watch.py`

**Interfaces:**
- Produces: `GET /api/accounts/credential-expiry`、`POST /api/accounts/credential-expiry`。

- [ ] Step 1: 写 GET/POST 接口与参数校验（422）及 `/api/accounts/{id}` 回归测试，确认红（404/路由被参数捕获）。
- [ ] Step 2: 在 `accounts.py` 前部加路由转绿。
- [ ] Step 3: 隔离工作树内跑全量 `python -m pytest tests -q` 与 `scripts/check_feature_ids.py`（若存在），核对 `git status` 与本地 commit。
