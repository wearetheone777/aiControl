# 跨接口口径自检 Implementation Plan

> 编号：F158（自检脚本）/ F159（契约回归）。

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新增只读跨接口口径自检脚本与 pytest 契约回归，把已修复口径锁成护栏、把仍存在的口径差固化为 xfail 并汇报。

**Architecture:** `scripts/selfcheck.py` 用标准库 urllib 只发 GET，拉取 10 个只读接口后做纯函数式比对并输出 Markdown 表格；`backend/tests/test_e2e_contracts.py` 用独立临时库 + TestClient 构造最小场景，正向断言现有正确口径，`xfail(strict=True)` 记录未修缺陷。

**Tech Stack:** Python 标准库（urllib / json / csv / argparse / datetime）+ Starlette TestClient + pytest。

## Global Constraints

- 只新增：`scripts/selfcheck.py`、`backend/tests/test_e2e_contracts.py`、`docs/superpowers/specs/2026-12-25-e2e-selfcheck-design.md`、`docs/superpowers/plans/2026-12-25-e2e-selfcheck.md`；不改任何既有文件、不改版本号 / CI / 依赖。
- 自检脚本严格只读（仅 GET），默认 base URL `http://127.0.0.1:8123`，支持 `--date`、`--token`、`--timeout`；服务不可用给出清晰提示、退出码 2，不打印堆栈；退出码 0/1 分别表示无不一致 / 有不一致。
- 测试一律使用临时数据目录，不碰真实 `backend/data/`。
- 只在本地提交、不 push；工作树 `.worktrees/feat-e2e-selfcheck-20261225`，分支 `feat/e2e-selfcheck-20261225`。

---

### Task 1: 设计与计划文档

**Files:**
- Create: `docs/superpowers/specs/2026-12-25-e2e-selfcheck-design.md`
- Create: `docs/superpowers/plans/2026-12-25-e2e-selfcheck.md`

- [ ] **Step 1: 写入设计稿**（包含数据源、比对口径、输出格式、已知缺陷与验证方式）。
- [ ] **Step 2: 写入实施计划**（本文件）。
- [ ] **Step 3: 提交文档**

```bash
git add docs/superpowers/specs/2026-12-25-e2e-selfcheck-design.md docs/superpowers/plans/2026-12-25-e2e-selfcheck.md
git commit -m "docs: 跨接口口径自检与契约回归设计稿与实施计划"
```

### Task 2: 契约回归测试（TDD 先行）

**Files:**
- Create: `backend/tests/test_e2e_contracts.py`

**Interfaces:**
- 产出：`client` fixture（临时数据目录 + `init_db()` + `reset_data()` + `TestClient`）、`add_account()`、`add_record()`、`_csv_rows()` 辅助函数。
- 覆盖测试：重登后今日状态三处一致、小浣熊 streak 平台累计口径、任务 next_run 清洁态一致、以及 5 个 `xfail(strict=True)` 缺陷复现。

- [ ] **Step 1: 写正向与 xfail 测试**

```python
import csv, io, json, os
from datetime import timedelta
import pytest
from starlette.testclient import TestClient

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
```

（完整测试代码见 Task 3 前写入文件；包含 `test_relogin_after_morning_failure_is_consistent_across_dashboard_daily_csv`、`test_xhx_streak_prefers_platform_cumulative_over_local_streak`、`test_tasks_next_run_matches_scheduler_snapshot_in_clean_state` 以及 `@pytest.mark.xfail(strict=True)` 的演示余额 / 已删流水 / no_entry 失败计数 / 任务运行后 next_run 陈旧 / streak_source 标注 5 个用例。）

- [ ] **Step 2: 运行新测试确认预期结果**

Run: `cd backend && python -m pytest tests/test_e2e_contracts.py -q`
Expected: 正向用例 passed；4 个 xfail 用例 xfailed（strict 下若 XPASS 会失败，证明缺陷是否存在）。

- [ ] **Step 3: 提交测试**

```bash
git add backend/tests/test_e2e_contracts.py
git commit -m "test(contracts): 固化跨接口口径回归与未修缺陷 xfail"
```

### Task 3: 只读自检脚本

**Files:**
- Create: `scripts/selfcheck.py`

**Interfaces:**
- CLI：`python scripts/selfcheck.py [--base-url http://127.0.0.1:8123] [--date YYYY-MM-DD] [--token TOKEN] [--timeout 15]`
- 纯函数：`load_sources(base_url, date, token, timeout) -> dict`、`check_all(sources) -> list[dict]`、`render_table(rows) -> str`
- 行结构：`{"category", "account", "field", "side_a", "value_a", "side_b", "value_b", "note"}`

- [ ] **Step 1: 实现 HTTP GET 与错误处理**：仅构造 `urllib.request.Request(url, method="GET")`；捕获 `HTTPError` / `URLError` / `TimeoutError` / `json.JSONDecodeError`，输出 `无法连接 aiControl（...）` 等提示并 `sys.exit(2)`。
- [ ] **Step 2: 实现逐账号比对**：daily / accounts / accounts_csv / xhx / ledger / trend 的今日结果、增量、余额、连签字段两两比对；非今日日期跳过今日作用域来源并打印说明。
- [ ] **Step 3: 实现汇总 / 积分接口 / 任务调度比对**：daily 内部、dashboard、trend vs by-platform、ledger 完整性判定、tasks vs jobs/now 的 next_run / retry_at / 作业存在性。
- [ ] **Step 4: 渲染并设置退出码**：Markdown 表格；有不一致退出 1，否则 0。
- [ ] **Step 5: 实测**

```bash
python scripts/selfcheck.py
python scripts/selfcheck.py --date 2026-12-24
python scripts/selfcheck.py --base-url http://127.0.0.1:1
```

Expected: 8123 输出不一致表并退出 1；历史日期打印作用域跳过说明；不可达地址输出清晰提示退出 2、无堆栈。

- [ ] **Step 6: 提交脚本**

```bash
git add scripts/selfcheck.py
git commit -m "feat(scripts): 新增跨接口口径只读自检脚本"
```

### Task 4: 全量验证与合回本地 dev

- [ ] **Step 1: 全量 pytest**

Run: `cd backend && python -m pytest tests -q`
Expected: 仅已知环境失败 `tests/test_deploy_template.py::test_install_script_syntax_and_wiring`（以及若沙箱出现 `test_autostart.py::test_windows_registry_run_entry_toggle`，单跑通过）。

- [ ] **Step 2: 清理临时探针文件并检查工作树**

```bash
git status --short
```

Expected: 仅 4 个新增文件；无 `_probe_live.py`、`_probe_contracts_test.py`。

- [ ] **Step 3: 合并回本地 dev（fast-forward 优先）**

```bash
git -C C:/code/zcode/aiControl merge --ff-only feat/e2e-selfcheck-20261225
```

若 dev 已被并行批次推进导致无法 ff，则在主工作树手工合并并只保留本批 4 个新增文件，记录冲突处理。

- [ ] **Step 4: 汇报**：新增用例与断言意图、测试数字、提交 SHA 与合回方式、工作树路径、自检发现的不一致清单、发现但未修缺陷与最小复现。
