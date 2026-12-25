# 写请求收口与列表接口分页设计（2026-12-25）

## 1. 目标与范围

在隔离工作树 `.worktrees/feat-write-convergence-20251225`（分支 `feat/write-convergence-20251225`）内完成 4 个条目：

1. 收口上一批留下的三个 401 重发位置：WorkBuddy 签到 claim、QwenWork `_web_call` 的 POST、小浣熊 `_community` 与每日 grant。写请求 401/403 只续期/同步、不重发；只读 GET/HEAD 保留续期后重试。
2. 小浣熊社区多步写（同意规则 → 补签 → 累计奖励 → 转盘）的网络/5xx 未知语义：明确口径、实现并补回归测试。
3. Generic 适配器与 WorkBuddy 成长中心的写请求口径：确认网络不确定时是否当成功；能安全修则修并补测试，不能则写「查证但不成立」。
4. `/api/checkins` 与 `/api/credits/ledger` 补 `limit/offset` 分页参数，套用 `web.query_limit/query_offset` 的上限与 422 校验口径。

改动范围：`backend/app/adapters/**`、仅 `backend/app/api/checkins.py` 一个 api 文件；测试只新增 `backend/tests/test_adapter_write_convergence_*.py`；设计稿/计划只新增 `docs/superpowers/{specs,plans}/2026-12-25-write-convergence-*.md`。不改 services（含 `services/qwen_tasks.py`）、其它 api、gateway、web.py、既有测试、conftest、frontend、既有 docs、scripts；不引入依赖；不改版本号/CI；只本地提交不 push。

## 2. 现状（源码核对与复现点）

- **WorkBuddy**：`_checkin` 的 POST claim 在 401/403 且 `_sync_from_client()` 成功后**再次** `send("POST", CLAIM_PATH)`（约 528-529 行）。`_sync_from_client()` 按独立会话白名单设计只借客户端 accessToken，不写 `credential_update`（既有测试 `test_workbuddy_borrows_client_token_on_401_without_persisting` 锁定）。成长中心 `_g_call` 对所有方法 401 都同步后重发，`_g_write` 也走它；`_failed` 把 5xx 映射为 `cooldown`。
- **QwenWork**：`_web_call` 对任意方法 401/403 且 `_sync_from_client()` 成功后原样再调用一次；POST `task_center_pending` / `task_center_start` 因此会重发。`_web_call` 返回 `Reply` 并被禁改的 `services/qwen_tasks.py` 直接消费（读取 `.status/.ok/.dict/.error()`）。
- **小浣熊**：`_community` 对任意方法 lost 后同步并重发，包括 POST；每日 grant 的 `_checkin` 在 401 同步后重发 POST grant。社区 `_community_checkin` 多步写中，POST 超时/5xx 目前会被 `_guard` 统一翻成 `cooldown/network` 自动重试，或把 5xx 当普通错误写入 notes 后继续后续步骤。
- **Generic**：`_step` 对 checkin POST 5xx 返回 `failed`；网络异常由 `HttpAdapter._guard` 翻成 `cooldown/network`。不会把未知当成功，但两者都可被补跑阶梯自动重试；既有测试锁定 checkin 500 = `("failed","500")`、probe 网络 = `cooldown/network`。
- **UI 口径**：`services/result_state.py` 把 `cooldown` 映射为 `limited`（限流/稍后重试），`frontend/dist/js/app.js` 的 `TAG_TEXT` 与 `ui.js` 也把 `cooldown` 显示为「稍后重试」；`ok`/`already` 才显示成功/已完成。WorkBuddy 旅行领奖 500 当前结果与文案都不会显示为「已领奖」。
- **分页**：`api/checkins.py` 的 `list_checkins` 与 `list_ledger` 固定 SQL `LIMIT 500`，忽略 `limit/offset`；`web.py` 已有 `query_limit(request, default, maximum)`（非正整数 422、超上限钳制）与 `query_offset(request)`（负数/非整数 422）。

## 3. 设计

### 3.1 写请求 401/403 只续期不重发

统一结果口径：`AdapterResult(result="cooldown", code="auth_refreshed", retry_after=300, writes>=1)`，message 明确「凭据已续期/同步，未自动重发写请求」，新凭据由 `_guard` 挂到 `detail["credential_update"]`；只读 GET/HEAD 保持同步/续期后重试一次。

- **WorkBuddy 签到 claim**：401/403 且非渠道拦截/受限时调用 `_sync_from_client()`；成功则立即返回 `cooldown/auth_refreshed`（`writes=1`），不再发第二次 claim。客户端同步按独立会话原则不写 `credential_update`（既有测试锁定，保持不变）。
- **WorkBuddy 成长中心写**：`_g_call` 增加 `write=False` 参数，`_g_write` 传 `write=True` 并先计数；写请求 401 且 `_sync_from_client()` 成功时抛 `_Stop(cooldown/auth_refreshed)`，终止本轮后续写；只读请求（含读接口的 POST 查询）保留续期后重试。写请求网络异常转为 `write_result_unknown`。
- **QwenWork `_web_call`**：按 `method.upper() in ("GET","HEAD")` 区分；写请求 401/403 且 `_sync_from_client()` 成功后**不重发**，返回原 401 Reply 并在对象上附 `result="cooldown"`、`code="auth_refreshed"`、`retry_after=300`、`credential_update`，新 token 同时写入 `adapter.credential_update`。因返回值被禁改的 `qwen_tasks` 当作 Reply 消费，服务层仍按 401 判 `no_session` 并中止本轮（不再重复写）；GET/HEAD 保持重试。
- **小浣熊社区**：`_community_call` 额外返回 HTTP status；`_community` 只对 GET/HEAD 在同步后重试。所有社区写请求改走 `_community_write`：401/403 同步成功 → `cooldown/auth_refreshed` 不重发；同步失败 → `_lost`；网络异常/HTTP 5xx → `unknown`；其余交给调用方按原业务语义处理。
- **小浣熊每日 grant**：POST grant 401/403 且 `_sync_from_client()` 成功 → 立即返回 `cooldown/auth_refreshed`（`writes=1`），不重发；网络异常/5xx → `write_result_unknown`。

### 3.2 小浣熊社区多步写网络未知语义

口径：**写请求结果未知（网络异常/超时/HTTP 5xx）时立即停止后续所有写步骤，整体返回 `failed + code="write_result_unknown"`（进入 `NO_RETRY_CODES`，当天不自动重发），detail 记录 `write_result="unknown"`、`confirm_required=True`、`step`、已发 `writes`、`notes` 与当前状态；4xx 业务错误保持既有语义（补签失败记录后继续/按限额 break、领奖失败继续、转盘失败仍走 `draw_failed` + `actionable` 等，既有测试全部保持）**。

- 允许用户手动重试而不重复计：每次重试仍先读 consent/日历/资产/奖励，平台已生效的步骤会被跳过（已同意、日期不再 missed、奖励 claimed、抽奖次数已扣减）；未知步骤本身不再自动重发。转盘未知时 detail 保留此前已成功的 `draws` 与当时已知的 `draw_count`，不猜测未知那一抽的结果。
- 同意规则 / 补签 / 累计奖励 / 转盘任一步 unknown 都会早退，不再发后续 GET 写前查询或后续写。

### 3.3 Generic 与 WorkBuddy 成长中心

- **Generic**：确认不会把未知当成功（5xx → failed，网络 → cooldown，均非 ok/already）。安全收敛：`_step` 对写类型 checkin 捕获 `NetworkError` 返回 `write_result_unknown(writes=1)`；checkin 5xx 保留既有 `("failed", code="500")` 与原文案（既有测试锁定），同时补 `detail.write_result="unknown"`、`detail.confirm_required=True` 并在 message 追加「结果未知，请到平台确认」。因既有测试锁定 result/code，无法在不改既有测试的情况下阻止 500 的自动补跑（写入「查证但不成立」的剩余限制）。只读 probe/balance 行为不变。
- **WorkBuddy 成长中心**：`_failed(reply, label, write=True)` 对写请求 5xx（非 429）保留既有 `cooldown` 结果与 retry_after（既有测试锁定），追加 `detail.write_result="unknown"`、`confirm_required=True` 与 message「结果未知，请到平台确认」；429 仍按限流。旅行领奖 500 保持 cooldown 但语义明确标为未知；UI 端 `result_state` 与前端标签显示「限流/稍后重试」，不会显示「已领奖/已完成」。所有成长中心写失败调用点传 `write=True`。

### 3.4 列表接口分页

`api/checkins.py` 引入 `query_limit, query_offset`：

- `/api/checkins`：`limit = query_limit(request, 500, 500)`、`offset = query_offset(request)`，SQL 改为 `LIMIT ? OFFSET ?`；保留 `account_id` 与 `date` 过滤，默认仍返回最近 500 条。
- `/api/credits/ledger`：同样 `query_limit(request, 500, 500)`、`query_offset(request)` 与 `LIMIT ? OFFSET ?`，保留 `account_id` 过滤。
- 校验口径：`limit` 非整数/<=0 → 422；`offset` 非整数/<0 → 422；`limit > 500` 钳到 500 且 200。

## 4. 测试设计（只新增 `test_adapter_write_convergence_*.py`）

- `test_adapter_write_convergence_401.py`：WorkBuddy claim 401 同步后 claim 次数=1 + cooldown/auth_refreshed；小浣熊社区 consent POST 401 不重发 + credential_update；小浣熊每日 grant 401 不重发 + credential_update；QwenWork POST 401 同步不重发 + credential_update；只读 GET 401 仍重试；WorkBuddy growth 写 401 不重发。
- `test_adapter_write_convergence_community.py`：同意规则 POST 503/超时、补签超时、领奖 500、转盘中途超时分别停止后续步骤并返回 write_result_unknown；detail step/writes/notes；既有 draw_failed 业务错误语义不回退；重试基于最新资产不重复抽。
- `test_adapter_write_convergence_generic_growth.py`：Generic checkin 网络 → write_result_unknown；checkin 500 保留 result/code 且打未知标记；probe 网络仍 cooldown；WorkBuddy 旅行领奖 500 保持 cooldown + 未知标记 + UI 结果态非成功；写请求超时 → write_result_unknown。
- `test_adapter_write_convergence_pagination.py`：checkins/ledger limit+offset 切片、默认 500、上限钳制 200、非法参数 422、过滤条件仍生效。

所有测试 import app 前设 `AICTRL_DATA_DIR=.../tests/.testdata`，不设 `AICTRL_ALLOW_DATA_RESET`，只用测试替身 / 临时目录；pytest 只在隔离工作树运行。

## 5. 已知限制 / 查证但不成立

- QwenWork `_web_call` 返回 Reply 被禁改的 `services/qwen_tasks.py` 消费，无法在不改服务层的前提下把 cooldown/auth_refreshed 传成服务层结果；本批保证不重发并暴露 credential_update，服务层按原 401 逻辑中止本轮。
- WorkBuddy 客户端同步按独立会话硬约束不回写 credential_update（既有测试锁定），因此该路径只保证不重发，不产生 credential_update。
- Generic checkin 5xx 既有测试锁定 `("failed","500")`，本批只补未知标记/文案，无法阻止该码的自动补跑。
- WorkBuddy 成长中心与 Generic 的 5xx 保留 cooldown/failed 结果码（既有测试锁定），仅补未知语义标记与文案；如后续允许改既有测试，可进一步收敛为 write_result_unknown。
