# 后端健壮性加固批次 Implementation Plan

> **For agentic workers:** 内联按 TDD 执行（先 RED 再 GREEN）。

**Goal:** 修复 5 条可独立验证的后端健壮性缺陷，各带回归测试，合回本地 dev、不 push。

**Architecture:** 局部最小改动，复用现有 API 校验风格、`_csv` 共用出口、`validate_template` 校验框架；不改 schema / 接口结构。

**Tech Stack:** Python 3.12、Starlette、pytest（临时数据目录 + httpx.MockTransport）。

### Task 1: 抽奖 cost_points 边界（H1）+ 负成本钳制（H2）
- [x] `api/lottery.py`：写入前归一 `cost_points`（非负整数，拒绝 bool/非数字/负/非整 float → 422）；`run_lottery` 负成本钳为 0 并兜底脏值。
- [x] 测试：坏 cost_points（"abc"/-5/1.5/True/[1]）→ 422；正常 10 → 200；负成本抽奖不铸分（points_after 不变、账本 change=0）。

### Task 2: 导入 account_id 边界（H3）
- [x] `api/accounts.py`：`account_id` 非整数 → 422（原 500）。
- [x] 测试：`{platform:trae, source:x, account_id:"abc"}` → 422。

### Task 3: CSV 公式注入防护（H4）
- [x] `services/export_service.py`：新增 `_safe_cell`，`_csv` 逐格转义；数字（含负）保持原样。
- [x] 测试：`reason="=cmd|' /C calc'!A0"` / `note="@SUM(1+1)"` 被前缀 `'` 中和；`change=-5` 保持 `-5`。

### Task 4: 自定义模板 status 健壮性（H5）
- [x] `adapters/generic.py`：`_status_codes`/`_is_status_code` + `_step` 归一判定 + `validate_template` 校验 status。
- [x] 测试：`status:200`（int）运行不抛、判定 ok；`status:"abc"` 模板校验报问题；`[200,"201"]` 通过。

### Task 5: 收尾
- [x] 相关主题回归 + 全量 `python -m pytest tests -q`（2097 passed / 1 known env failed）。
- [x] 文档：FEATURE-BACKLOG（F144）/ ITERATION 基线 / README 测试数。
- [x] 本地 commit（worktree 分支），fast-forward 合回 dev，不 push。
