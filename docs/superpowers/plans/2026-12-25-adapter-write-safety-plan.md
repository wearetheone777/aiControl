# 适配器写请求安全性与凭据续期并发实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** 修复 Qoder/MiniMax 写请求重复提交，统一写请求网络不确定语义，补齐 OfficeAce/CodeArts/LobsterAI 凭据续期按账号单飞。

**Architecture:** 在 `backend/app/adapters/base.py` 增加统一 `write_result_unknown` 结果；各适配器把写请求 5xx/网络不确定映射到该结果，并保留既有测试锁定的兼容分支；OfficeAce/CodeArts/LobsterAI 的刷新远端调用收进 `refresh_guard.single_flight`，按 `refresh_guard.key_for(platform, account_id, credential)` 分键。

**Tech Stack:** Python 3.12、标准库 threading、httpx.MockTransport 回放测试、pytest。

## Global Constraints

- 只改 `backend/app/adapters/**` 下文件；只新增 `backend/tests/test_adapter_write_safety_*.py` 与 `docs/superpowers/{specs,plans}/2026-12-25-adapter-write-safety-*.md`。
- 不碰 `backend/app/services/**`、`backend/app/api/**`、`backend/app/gateway/**`、`backend/app/web.py`、既有测试、`conftest.py`、`frontend/**`、既有 `docs/**` 文件、`scripts/**`。
- 新测试 import app 前设置 `os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")`，不设 `AICTRL_ALLOW_DATA_RESET`，只用 `.testdata`。
- 测试只用回放 / 测试替身，不访问真实账号；所有 pytest 只在隔离工作树 `.worktrees/feat-adapter-write-safety-20251225` 内跑。
- 不改版本号 / CI / 依赖；不 push；只本地 commit，收尾 rebase 最新 dev 后 fast-forward 合回。
- 既有测试不得修改；新行为必须兼容既有断言（OfficeAce 503/network cooldown、Lingxi 500 文案含 HTTP 500 等）。

---

### Task 1: 统一写结果未知口径 + Qoder / MiniMax 写请求不重发（条目 1、2、3 基础）

**Files:**
- Modify: `backend/app/adapters/base.py`（新增 `WRITE_UNKNOWN_CODE`、加入 `NO_RETRY_CODES`、新增 `write_result_unknown`）
- Modify: `backend/app/adapters/qoder.py`（`_exchange_pat` 新 personal_token、`_claim_all` 401 不重发 / 5xx / NetworkError、`_checkin` 跳过 auth_refreshed 余额）
- Modify: `backend/app/adapters/minimax.py`（`_request_checked(write=)`、POST 401 只续期、claim 5xx/NetworkError 未知）
- Create: `backend/tests/test_adapter_write_safety_qoder_minimax.py`

**Interfaces:**
- Produces: `base.WRITE_UNKNOWN_CODE = "write_result_unknown"`；`base.write_result_unknown(what: str, *, writes: int = 0, detail: dict | None = None, reason: str = "") -> AdapterResult`。
- Produces: `MiniMaxAdapter._request_checked(method, path, body=None, params=None, *, write=False)`。

- [x] **Step 1: 写失败测试**（新增文件，import 前设置 `AICTRL_DATA_DIR=os.path.join(os.path.dirname(__file__), ".testdata")`）
  - Qoder 用例：PAT `pt-secret`；`QD_PAT_EXCHANGE` 依次返回 `{"token":"jt-1"}`、`{"token":"jt-2"}`；`QD_CAMPAIGNS` 返回可领活动；`QD_CLAIM` 返回 401。断言：`res.result=="cooldown"`、`res.code=="auth_refreshed"`、claim 请求次数 == 1、`res.detail["credential_update"]["jobToken"]=="jt-2"`、`credential_update["token"]=="pt-secret"`。
  - Qoder 5xx 用例：`QD_CLAIM` 返回 503 → `("failed", "write_result_unknown")`、`res.detail["write_result"]=="unknown"`，claim 次数 1。
  - Qoder 网络用例：`QD_CLAIM` 抛 `httpx.ReadTimeout` → `write_result_unknown`，claim 尝试 1 次。
  - MiniMax 写 401 用例：`STATUS` 面板未领；`CLAIM` 返回 401；`TOKEN` 返回新令牌。断言：`("cooldown","auth_refreshed")`、CLAIM 次数 1、`credential_update["accessToken"]=="mm-access-2"`；再跑只读 GET 401 用例（既有 `test_401_refreshes_token_and_retries` 保持通过）。
  - MiniMax claim 5xx / ReadTimeout → `write_result_unknown`。
- [x] **Step 2: 运行新测试确认失败**（`Set-Location <worktree>\backend; python -m pytest tests/test_adapter_write_safety_qoder_minimax.py -q`）
- [x] **Step 3: 实现**
  - `base.py`：
    ```python
    WRITE_UNKNOWN_CODE = "write_result_unknown"
    NO_RETRY_CODES = (*NO_RETRY_CODES, WRITE_UNKNOWN_CODE)

    def write_result_unknown(what: str, *, writes: int = 0, detail: dict | None = None, reason: str = "") -> AdapterResult:
        why = reason or "网络超时 / 连接中断 / 服务端 5xx"
        out = {"write_result": "unknown", "confirm_required": True}
        if detail:
            out.update(detail)
        return AdapterResult(result="failed", code=WRITE_UNKNOWN_CODE, writes=writes,
                             message=f"{what}请求已发出，但没拿到可确认的结果（{why}）：结果未知，请到平台确认后再决定是否重试；本工具不会自动重发写请求",
                             detail=out)
    ```
  - `qoder.py`：`_exchange_pat` 若响应带 `personal_token`/`personalToken` 则更新 `self.token` 与 `self.pat`；`_claim_all` 包 `NetworkError` → `write_result_unknown("Qoder 领取", writes=1, detail={"campaign": key})；401 时 PAT 重兑换 / 非 PAT `_refresh()` 成功则设 `credential_update` 并返回 `cooldown/auth_refreshed`（不重发）；5xx → `write_result_unknown(..., reason=f"HTTP {reply.status}")`；`_checkin` 遇到 `code=="auth_refreshed"` 直接返回不补余额。
  - `minimax.py`：`_request_checked` 增 `write` 参数；只读逻辑保持原样；POST 401 续期/同步成功即 `cooldown/auth_refreshed retry_after=300` 不重发；`write=True` 的 `NetworkError` / 5xx → `write_result_unknown("MiniMax 签到", writes=1, ...)`；`_checkin` 的 claim 调用传 `write=True`。
- [x] **Step 4: 运行新测试 + 受影响既有测试**（`test_minimax.py`、`test_adapters.py`、`test_adapter_hardening_*.py`）全绿。
- [x] **Step 5: 提交** `feat(adapters): Qoder/MiniMax 写请求只续期不重发并统一写结果未知口径`

### Task 2: 写请求网络不确定语义覆盖其余写适配器（条目 3）

**Files:**
- Modify: `backend/app/adapters/trae.py`、`workbuddy.py`、`lobsterai.py`、`loomy.py`、`codearts.py`、`badazi.py`、`officeace.py`、`session_quota.py`（Lingxi）
- Create: `backend/tests/test_adapter_write_safety_network.py`

**Interfaces:**
- Consumes: `write_result_unknown` / `WRITE_UNKNOWN_CODE`（Task 1）。

- [x] **Step 1: 写失败测试**（每个适配器至少 1 条 5xx 或网络用例）：
  - Trae claim 503 / ReadTimeout → `write_result_unknown`；Trae 状态查询 ConnectError 仍 `cooldown/network`（既有测试）。
  - WorkBuddy 签到 claim 503 → `write_result_unknown`；状态查询 503 仍 `cooldown`。
  - LobsterAI checkin 503 / ReadTimeout → `write_result_unknown`；GET slot 503 仍 `cooldown`（只读）。
  - Loomy checkin 503 / ReadTimeout → `write_result_unknown`；GET summary 500 仍 `failed`。
  - CodeArts claim 503 / ReadTimeout → `write_result_unknown`，且请求带 `idempotentKey`。
  - 百度搭子抽奖 503 / ReadTimeout → `write_result_unknown`（detail 带 `request_id`）。
  - Lingxi checkin 500 → `result="failed"`、`code="write_result_unknown"`、`"HTTP 500" in message`；ReadTimeout → `write_result_unknown`。
  - OfficeAce checkin 503 / ConnectError 保持 `("cooldown","503",300)` / `("cooldown","network",300)`，message 含「结果未知，请到平台确认」，detail `write_result=="unknown"`。
  - 回归：`base.retryable("failed", "write_result_unknown") is False`。
- [x] **Step 2: 运行新测试确认失败**
- [x] **Step 3: 实现**
  - Trae：claim 发送包 `NetworkError` / `reply.status >= 500` → `write_result_unknown("Trae 领取", writes=1)`；status 读逻辑不动。
  - WorkBuddy：签到 claim 发送包 `NetworkError` / 5xx → `write_result_unknown("WorkBuddy 签到领取", writes=1)`；growth `_failed` 不动（既有测试锁定）。
  - LobsterAI：`_call` 区分只读/写：写请求 `NetworkError` / 5xx → `_ApiFailure(write_result_unknown(what, writes=1))`；只读保持原 cooldown。
  - Loomy：`_call` 包 `NetworkError`；写请求 5xx/网络 → `(None, write_result_unknown("Loomy 签到", writes=1), WRITE_UNKNOWN_CODE)`；GET 不动。
  - CodeArts：claim `NetworkError` / 5xx → `write_result_unknown("CodeArts 领取", writes=self._writes + 1)`；429 保持 cooldown；同一请求 401 重试复用 `idempotentKey`。
  - Badazi 抽奖：`NetworkError` / 5xx → `write_result_unknown("百度搭子抽奖", writes=1, detail={"request_id": request_id})`；429 保持 cooldown。
  - OfficeAce：503/网络保留 cooldown 结果码与 retry_after，message 追加「结果未知，请到平台确认」，detail 加 `write_result=unknown`/`confirm_required=True`。
  - Lingxi：`_checkin` 包 `NetworkError` / 5xx → `write_result_unknown("WPS 灵犀签到", writes=1, reason=f"HTTP {reply.status}")`。
- [x] **Step 4: 运行新测试 + 受影响既有主题测试**（`test_adapters.py`、`test_officeace.py`、`test_loomy.py`、`test_session_quota.py`、`test_codearts_adapter.py`、`test_s_fix_adapters.py`、`test_growth.py`、`test_b_tier.py`）全绿。
- [x] **Step 5: 提交** `fix(adapters): 写请求网络不确定时返回结果未知语义，不再盲目自动重试`

### Task 3: 凭据续期按账号单飞补齐（条目 4）

**Files:**
- Modify: `backend/app/adapters/officeace.py`、`codearts.py`、`lobsterai.py`
- Create: `backend/tests/test_adapter_write_safety_refresh.py`

**Interfaces:**
- Consumes: `refresh_guard.single_flight(key, fn, stale=None)`、`refresh_guard.key_for(platform, account_id, credential)`。
- Produces: 三个适配器各自的 `_refresh_remote()` / `_refresh_outcome()` 与 `self._refresh_key`。

- [x] **Step 1: 写失败测试**（ThreadSafeFake + threading.Barrier/Event，无真实网络）：
  - OfficeAce：两个线程同凭据、近过期，同时 `probe()`；STS 端点只被请求 1 次，两个结果都成功且 `credential_update["ak"]=="NEWAK"`。
  - CodeArts：两个线程同凭据近过期同时 `probe()`；STS 只 1 次，两边新 AK/refresh_token 一致。
  - LobsterAI：两个线程同凭据、`accessToken` 距过期 < 7 天，同时 `probe()`；`/api/auth/refresh` 只 1 次，两边 `credential_update["accessToken"]` 一致。
  - 非全局锁：两个不同凭据（不同 refresh_token）并发刷新，用 Event/Barrier 验证两者可以同时在途（上游最多等待 2 个请求，不串行）。
- [x] **Step 2: 运行新测试确认失败（刷新次数为 2）**
- [x] **Step 3: 实现**
  - `officeace.py`：`import` `refresh_guard`；`_prepare_cloud` 设 `_refresh_key`；拆 `_refresh_remote()` 返回 `{"ok": True, "update": {...}}` 或 `{"ok": False, "error": RefreshError}`；adopt_from_magpie 回退与 `mirror_to_magpie` 在 owner 的 remote 内执行；`_refresh_token_now` 走 `single_flight(..., stale=self.refresh_token)` 后应用 update。
  - `codearts.py`：同 OfficeAce 模式，在 `prepare` 设 `_refresh_key`（`_load_fields` 之后、自动续期之前）。
  - `lobsterai.py`：`import` `refresh_guard`；`prepare` 设 `_refresh_key`；拆 `_refresh_remote()` 返回 `{"ok": True, "accessToken", "refreshToken", "expiresAt"}` 或 `{"ok": False, "rejected": bool}`；`_refresh` 走 `single_flight(..., stale=self.refresh_token)` 并应用。
- [x] **Step 4: 运行新测试 + 既有相关测试**（`test_refresh_singleflight.py`、`test_officeace.py`、`test_codearts_officeace_cloud.py`、`test_codearts_adapter.py`、`test_s_fix_adapters.py`、`test_credential_patrol.py`）全绿。
- [x] **Step 5: 提交** `fix(adapters): OfficeAce/CodeArts/LobsterAI 续期按账号单飞，避免并发轮换互相作废`

### Task 4: 收尾验证与合回

- [x] **Step 1: 清理临时探针 / 临时数据目录**（工作树内 `tmp_probe_*`、自建临时目录）
- [x] **Step 2: 受影响主题全跑**（适配器相关既有测试 + 3 个新测试文件）
- [x] **Step 3: 全量 pytest 在工作树内跑**：`cd <worktree>\backend; $env:PYTHONPATH=''; python -m pytest tests -q`；仅允许已知环境失败 `test_deploy_template::test_install_script_syntax_and_wiring` 与 `test_autostart::test_windows_registry_run_entry_toggle`；以 pytest 汇总行为准。
- [x] **Step 4: 提交** `docs(superpowers): 2026-12-25 适配器写请求安全性与续期并发设计/计划`（若尚未随实现提交）
- [x] **Step 5: rebase 最新 dev → fast-forward 合回本地 dev（不 push）**，核对 `git log --oneline -3`、`git status`（主目录仍只有两个未跟踪 `.testdata-*`）。
- [x] **Step 6: 汇报** 4 条目证据、测试数、提交 SHA / 合回方式、工作树路径、查证但不成立清单、待登记条目清单、额度余量。
