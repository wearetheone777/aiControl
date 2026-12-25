# 写请求收口与列表接口分页实施计划

**Goal:** 完成写请求 401 收口、小浣熊社区多步写未知语义、Generic/WorkBuddy 成长中心写口径、checkins/ledger 分页，全部带回归测试。

**Architecture:** 复用 `adapters/base.py` 的 `write_result_unknown` 与既有 `auth_refreshed` 结果口径；小浣熊社区通过 `_community_write` 统一分类；分页复用 `web.py` 的 `query_limit/query_offset`。

**Tech Stack:** Python 3.12、Starlette TestClient、httpx.MockTransport 回放、pytest。

## Global Constraints

- 只改 `backend/app/adapters/**` 与 `backend/app/api/checkins.py`；只新增 `backend/tests/test_adapter_write_convergence_*.py` 与 `docs/superpowers/{specs,plans}/2026-12-25-write-convergence-*.md`。
- 绝不改 services（含 qwen_tasks）、其它 api、gateway、web.py、既有测试、conftest、frontend、既有 docs、scripts。
- 所有 pytest 只在 `.worktrees/feat-write-convergence-20251225` 内跑；测试 `AICTRL_DATA_DIR` 用 `.testdata`；不设 `AICTRL_ALLOW_DATA_RESET`；不读写主库/留档文件。
- 只本地 commit，不 push、不发版、不改版本号/CI/依赖；收尾 rebase 最新 dev 后 fast-forward 合回并删除临时探针/数据目录。
- 每完成一个条目跑 `magpie quota --json` 读取千问办公 credits left，低于 60 立即停止并汇报。

---

### Task 1: 三个 401 重发位置收口（条目 1）

**Files:**
- Modify: `backend/app/adapters/workbuddy.py`、`qwenwork.py`、`session_quota.py`
- Create: `backend/tests/test_adapter_write_convergence_401.py`

- [x] Step 1: 写失败测试：WorkBuddy claim 401 同步后 claim 次数=1；QwenWork POST 401 不重发 + credential_update；小浣熊 community POST 与每日 grant 401 不重发 + credential_update；只读 GET 仍重试。
- [x] Step 2: 运行新测试确认失败（当前会重发）。
- [x] Step 3: 实现：WorkBuddy `_checkin` 401/403 同步成功返回 cooldown/auth_refreshed；QwenWork `_web_call` 写 401/403 只同步不重发并附统一标记；小浣熊 `_community` 只读重试、写走 `_community_write`，每日 grant 同步成功返回 cooldown/auth_refreshed。
- [x] Step 4: 跑新测试 + 受影响既有测试（test_qwenwork / test_qwen_tasks / test_session_quota / test_adapters / test_growth）。
- [x] Step 5: `magpie quota --json` 检查千问办公余量。
- [x] Step 6: 提交 `fix(adapters): 写请求 401/403 只续期不重发收口`。

### Task 2: 小浣熊社区多步写未知语义（条目 2）

**Files:**
- Modify: `backend/app/adapters/session_quota.py`
- Create: `backend/tests/test_adapter_write_convergence_community.py`

- [x] Step 1: 写失败测试：consent 503/超时、makeup 超时、reward 500、draw 中途超时 → write_result_unknown、停止后续步骤、detail step/writes/notes/draws；业务 4xx 仍走 draw_failed/既有语义；重试按最新资产不重复抽。
- [x] Step 2: 运行新测试确认失败。
- [x] Step 3: 实现 `_community_call` 返回 status、`_community_write` 分类、`_community_checkin` 各写点统一早退与 detail 汇总。
- [x] Step 4: 跑新测试 + `test_session_quota.py` + `test_xhx_tasks.py` + `test_s_fix_services.py`。
- [x] Step 5: `magpie quota --json` 检查余量。
- [x] Step 6: 提交 `fix(adapters): 小浣熊社区多步写结果未知时停止后续步骤并标记待确认`。

### Task 3: Generic 与 WorkBuddy 成长中心写口径（条目 3）

**Files:**
- Modify: `backend/app/adapters/generic.py`、`workbuddy.py`
- Create: `backend/tests/test_adapter_write_convergence_generic_growth.py`

- [ ] Step 1: 写失败测试：Generic checkin 网络 → write_result_unknown；500 保持 failed/500 + 未知标记；probe 网络保持 cooldown；WorkBuddy 旅行领奖 500 保持 cooldown + 未知标记 + UI 非成功；成长写 401 同步不重发；成长写超时 → write_result_unknown。
- [ ] Step 2: 运行新测试确认失败。
- [ ] Step 3: 实现 generic `_step` 写 checkin 网络/5xx 标记；workbuddy `_failed(write=)`、`_g_call(write=)`、`_g_write` 计数与写 401/网络口径。
- [ ] Step 4: 跑新测试 + `test_custom.py` + `test_growth.py` + `test_adapter_malformed_replies.py` + `test_growth_center.py`。
- [ ] Step 5: `magpie quota --json` 检查余量。
- [ ] Step 6: 提交 `fix(adapters): Generic/WorkBuddy 成长中心写请求未知语义与成长写 401 不重发`。

### Task 4: 列表接口分页（条目 4）

**Files:**
- Modify: `backend/app/api/checkins.py`
- Create: `backend/tests/test_adapter_write_convergence_pagination.py`

- [ ] Step 1: 写失败测试：/api/checkins 与 /api/credits/ledger 的 limit/offset、默认 500、超上限钳制、非法参数 422、过滤兼容。
- [ ] Step 2: 运行新测试确认失败。
- [ ] Step 3: 实现 `list_checkins` / `list_ledger` 分页。
- [ ] Step 4: 跑新测试 + `test_api.py` + `test_checkin_board.py` + `test_api_contract_paging.py` + `test_api_boundary_errors.py`。
- [ ] Step 5: `magpie quota --json` 检查余量。
- [ ] Step 6: 提交 `feat(api): checkins 与 credits/ledger 列表支持 limit/offset 分页`。

### Task 5: 收尾验证与合回

- [ ] Step 1: 清理工作树内临时探针脚本与自建临时数据目录。
- [ ] Step 2: 跑受影响主题（适配器主题既有测试 + 4 个新测试）全绿。
- [ ] Step 3: 工作树内全量 `python -m pytest tests -q`（仅允许已知环境失败 test_deploy_template::test_install_script_syntax_and_wiring 与 test_autostart::test_windows_registry_run_entry_toggle）。
- [ ] Step 4: 提交设计/计划文档（若未随实现提交）。
- [ ] Step 5: rebase 最新 dev → fast-forward 合回本地 dev（不 push），核对 `git log` 与主目录 `git status`（仅两个未跟踪 .testdata-* 保留）。
- [ ] Step 6: 汇报 4 条目证据、测试数字、提交 SHA/合回方式、工作树路径、查证但不成立清单、待登记条目清单、额度余量读数。
