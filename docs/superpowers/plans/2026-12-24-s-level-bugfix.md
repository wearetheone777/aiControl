# 12 条 S 级缺陷修复 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans（本会话内联按批次 TDD 执行，用户已拍板「全部做吧」）。Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在独立工作树按 TDD 修复清单中确认成立的账本/终态缺陷，跳过与现行契约冲突项并记录证据，提交到 `fix/s-bugs-20261224`（不合回 dev、不 push）。

**Architecture:** 局部修改既有适配器与服务函数，复用现有 `cooldown + code="unconfirmed"` 待确认七态、`_guard` 凭据回写与 `_save_record` 状态映射，不改 schema / 对外接口结构。

**Tech Stack:** Python 3.12、Starlette、pytest（httpx.MockTransport / 本地回放）。

## Global Constraints

- 只用合成凭据与 mock transport；严禁真实 refresh / 触碰用户在线账号。
- 不 push、不合并回主目录 dev；不动版本号、CI、依赖与第三方包。
- 每批先 RED 再 GREEN；新中文提示若进入 i18n 检查范围须同步字典或复用已登记文案。

---

### Task 1: 批次 A — 适配器终态（F-01, F-02 回归, F-06, F-08 锁定, F-09, F-14）

**Files:**
- Modify: `backend/app/adapters/officeace.py`, `backend/app/adapters/workbuddy.py`, `backend/app/adapters/doubao_browser.py`, `backend/app/adapters/lobsterai.py`
- Test: `backend/tests/test_officeace.py`, `backend/tests/test_doubao_browser.py`, `backend/tests/test_b_tier.py`, `backend/tests/test_codearts_adapter.py`, `backend/tests/test_growth.py`（或新建 `test_s_bugfix_adapters.py` 集中放合成用例）

- [ ] Step 1: 在测试文件追加失败用例（OfficeAce 空体/非 JSON→非终态 unconfirmed；本地 cookie+refresh_token→local；growth 乱序写 out 后抛 _Stop 仍 key 对齐；doubao 两次 navigate 后无状态→_page 清空且 browser_setup_failed；lobsterai 未发放→非 already 且 retryable；codearts 401 刷新重试成功 detail 含 credential_update）。
- [ ] Step 2: 运行新用例确认预期失败（RED）。
- [ ] Step 3: 最小修改上述适配器实现，同步调整被旧错误行为锁住的旧断言（`test_officeace.py` 2 处、`test_b_tier.py` 1 处），处理 `test_i18n.py` 字典残留键检查。
- [ ] Step 4: 跑相关测试确认全绿，提交 commit。

### Task 2: 批次 B — 账本与小浣熊终态（F-21, F-24, F-27, F-30；F-29 跳过记录）

**Files:**
- Modify: `backend/app/adapters/generic.py`, `backend/app/services/checkin_service.py`, `backend/app/services/xhx_tasks.py`, `backend/app/services/task_visualization.py`
- Test: `backend/tests/test_custom.py`, `backend/tests/test_xhx_tasks.py`, 以及幂等早退测试所在文件

- [ ] Step 1: 追加失败用例（generic checkin 无余额字段 points_after 非 0 / auto_points 宽度上限；run_checkin 幂等早退含 streak_days/streak_source；community_daily 单跑时桌面成功/回读并集 checked_today=True；community_checkin desktop_required 记 manual 而非 done）。
- [ ] Step 2: 运行确认 RED。
- [ ] Step 3: 最小实现修复。
- [ ] Step 4: 跑 `test_custom.py test_xhx_tasks.py test_tasks.py test_pipeline.py` 等确认 GREEN，提交 commit。

### Task 3: 批次 C — 网关尝试预算（F-36）

**Files:**
- Modify: `backend/app/gateway/server.py`
- Test: `backend/tests/test_gateway.py`

- [ ] Step 1: 写跨池尝试测试并明确预算语义。
- [ ] Step 2: 确认 RED / 语义差异后最小修改 `_dispatch_traced`。
- [ ] Step 3: 跑网关测试确认 GREEN，提交 commit。

### Task 4: 全量验证与收尾

- [ ] Step 1: 更新 README 与 `docs/ITERATION.md` 测试计数。
- [ ] Step 2: 工作树全量 `python -m pytest tests -q` 记录 passed/failed。
- [ ] Step 3: 提交最终 commit（不 push、不合回 dev）。
