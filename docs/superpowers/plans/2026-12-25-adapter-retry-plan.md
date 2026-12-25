# 实施计划：adapters 重试/超时口径一致性（2026-12-25）

设计：`docs/superpowers/specs/2026-12-25-adapter-retry-design.md`
基线：dev `8a91e16`；工作树 `.worktrees/feat-adapter-retry-20251225`（分支 `feat/adapter-retry-20251225`）

## 步骤

1. **探针复现**（已完成）：`tmp_probe_retry.py` 用 `httpx.MockTransport` 回放，确认
   - CodeArts 两个活动同一天派生出同一个 `idempotentKey`；
   - 豆包 `_claim` 第一步 500 之后仍发第二个领取请求，最终 code 可补跑。
2. **写回归测试（先红）**：新增两个文件，只加不减：
   - `backend/tests/test_adapter_retry_codearts_key.py`：两个活动 → 两个不同键；同活动跨轮稳定；
     键不含冒号（既有不变式）仍成立。
   - `backend/tests/test_adapter_retry_doubao_claim.py`：第一步 500 → 只发 1 次领取、结果为
     `write_result_unknown` 且 `retryable()` 为 False；第一步超时 → 同上；第一步 4xx → 仍继续领下一个（防过度收紧）。
3. **跑测试确认红**：`python -m pytest tests/test_adapter_retry_codearts_key.py tests/test_adapter_retry_doubao_claim.py -q`，
   必须看到失败（证明断言真的在测缺陷）。
4. **改实现**（最小改动）：
   - `codearts._idempotent_key(uid, stamp_ms, campaign="")` 种子加活动；调用处传 `cid`。
   - `doubao._claim`：`NetworkError` 与 `status >= 500` 立即返回 `write_result_unknown`，不继续后续任务。
5. **跑测试确认绿**：同一命令 + 相关既有主题文件
   （`test_codearts_adapter.py`、`test_adapters.py`、`test_adapter_write_safety_network.py`）。
6. **全量**：`cd backend; $env:AICTRL_DATA_DIR="...\backend\tests\.testdata"; python -m pytest tests -q`。
   已知环境失败只允许 `tests/test_deploy_template.py::test_install_script_syntax_and_wiring` 一项。
7. **清理**：删除 `tmp_probe_retry.py`、`.pytest_cache`、`backend/tests/.testdata`（自建的）。
8. **提交**：一个 commit（`fix(adapters): …`），只本地。
9. **合回**：`git rebase dev` → 回主目录 `git merge --ff-only`；不 push。

## 验收标准

- 两个新测试文件在修复前失败、修复后通过（先把红的输出留档到汇报里）；
- `codearts` / `doubao` 之外没有文件被改动；
- 全量测试除已知环境失败外全绿；
- 盘点清单（spec §4）覆盖 adapters 下每个平台的每个请求。
