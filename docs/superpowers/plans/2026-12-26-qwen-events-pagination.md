# 千问办公会话事件分页修复 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:test-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让千问任务会话事件读取覆盖第 200 条之后的完成/错误信号，同时有严格条数、页数与墙钟上限。

**Architecture:** 在 `QwenWorkAdapter.task_center_events` 内按 `total` 顺序翻页合并 `items`，用 `max_pages=25`、`max_events=5000`、`deadline_seconds=8.0` 限制开销；`qwen_tasks._session_finished` 不改。

**Tech Stack:** Python 标准库 + Starlette/httpx（既有），pytest 本地回放。

## Global Constraints
- 纯 Python 依赖、零新增依赖；不改对外 API 格式；不改版本号/CI/README/FEATURE-BACKLOG/ITERATION。
- 只在隔离工作树跑测试，`AICTRL_DATA_DIR` 指向工作树内 `backend/tests/.testdata`，不设 `AICTRL_ALLOW_DATA_RESET`。
- 本地 commit 并合回 dev，不 push；不重启 8123。

### Task 1: task_center_events 分页合并与上限

**Files:**
- Create: `backend/tests/test_qwenwork_events_pagination.py`
- Modify: `backend/app/adapters/qwenwork.py`（`import time` 与 `task_center_events`）

**Interfaces:**
- Consumes: 既有 `_web_call("GET", path, params)` 返回的 `Reply`（`reply.ok` / `reply.dict` / `reply.status`）。
- Produces: `task_center_events(session_id: str, limit: int = 200, *, max_pages: int = 25, max_events: int = 5000, deadline_seconds: float = 8.0)` 返回合并后的 `Reply`。

- [ ] Step 1: 编写回归测试文件（覆盖 246 条完成信号、total=200/201 边界、error 判失败、max_pages/max_events/墙钟上限与非 2xx 中止）。
- [ ] Step 2: 在隔离工作树内跑 `pytest tests/test_qwenwork_events_pagination.py -q`，确认全部按预期失败（红）。
- [ ] Step 3: 实现 `task_center_events` 分页合并与上限。
- [ ] Step 4: 重跑新测试 + `test_qwen_tasks.py` + `test_qwenwork.py`（绿）。
- [ ] Step 5: 跑全量 pytest（AICTRL_DATA_DIR=工作树内 backend/tests/.testdata），记录汇总行。
- [ ] Step 6: 本地 commit，并合回本地 dev（不 push），清理临时文件。
