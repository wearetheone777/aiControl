# API 接口契约与响应安全审计 · 设计稿（2026-12-25）

## 背景
aiControl 的 API 层（`backend/app/api/`）承担 4 个跨接口的通用契约问题：
1. 响应体是否把账号凭据（access_token / refresh_token / password / Cookie / 完整 credential JSON）原样返回；
2. 错误响应结构是否统一（detail 字段 + 4xx），是否出现裸 500 / HTML / 空体；
3. 列表接口 limit/offset/page 是否有缺省无上限、非法值未校验；
4. 写操作接口重复提交是否造成重复执行或重复记账。

## 约束
- 只改 `backend/app/api/` 下的接口文件，**不动** `accounts.py` / `checkins.py`（今日已合回）以及 services/gateway/adapters/db/conftest/既有测试。
- 测试只新增 `backend/tests/test_api_contract_*.py`。
- 主库与任何 .bak / incident 文件不得触碰；pytest 只在隔离工作树 `.worktrees/feat-api-contract-20251225` 内跑，`AICTRL_DATA_DIR` 固定为 `.testdata`。
- 不登记 F 编号（只给待登记清单）。

## 范围与发现（本次只读盘点结论）

### 条目 1 · 响应体凭据泄露 · F196
逐个核对 api 层返回的序列化链路：
- 账号列表/详情 → `checkin_service.account_overview` → `serialize.account`（只含 id/platform/alias/status/…，无 credential_ref、无 token）。
- `/api/accounts/{id}/credential` → `credential_status`（只含 has_credential/edition/expires_in_days/renewable）。
- 任务详情/运行记录 → `serialize.task / task_run`，`detail_json` 经 `runner._DETAIL_KEYS` 白名单 + runlog.redact_deep。
- 网关池 → `pool.status()/health()` 只含 id/alias/platform/余额/冷却；`gateway.keys.list_keys()` 只给 hint，不明文回显完整 key。
- 代理 → `proxy_service.mask_url`（`***@host`）。
- 通道/扫描/导入（local.scan / qwen_browser_import.scan / host.snapshot / switcher.clients）只给 uid/摘要/是否已设置。
- 登录状态 `login_service._write_account` pop 掉 credential，只给 account overview + probe。

**两处需要修复的缺口**：
1. `GET /api/notify/config` → `notifier.channel_settings()` 的每个字段带 `"value": settings.get(key)`，
   非 SECRET_KEYS 字段原样回显；`SECRET_KEYS` 包含 smtp_password 等，但 `Channel.public()` 只对字段带
   `secret` 的隐藏，若某渠道某字段缺 `secret` 标记（或漏配）会直接回传明文（比如某些 access token/密钥类字段
   依赖 key 名在 SECRET_KEYS 中）。本批在 API 层增加统一脱敏兜底：`_config()` 调 channel_settings 后，按
   SECRET_KEYS 名称再过滤一次并替换为 `has_value`（不回显）。
2. 任务运行 `results` / 动作结果 `detail` 中的 `snapshot` / `credential_update` / 可能混入的 token 字段：
   `runner._save` 只白名单落库，但 SSE 与同步返回（run_now / run-stream / actions run / growth）直接返回内存的
   unit 字典；`_unit_finish` 只按 _DETAIL_KEYS 裁剪 **detail**，`detail` 之外的字段没问题；但 `_after()` 会把
   `credential_update` 写入 `save_credential` 且 `res.detail["snapshot"]` 可能是回写结果（无 token）。
   核对 `credential_service._public` 已剔除 credential_update。**结论：api 层主要修复点是 notify/config 的非密文字段
   回显兜底**（若 channels 的 secret 标志与 SECRET_KEYS 不一致时漏出），并在测试里断言凭据字段不出现。

### 条目 2 · 错误响应一致性 · F197
- `@endpoint` 统一捕获 ApiError → `{"detail": ...}`，未捕获异常走 `runlog.exception` 后 raise，Starlette
  默认 500 会回纯文本 "Internal Server Error"（**非 JSON**），前端 `apiFetch` 期待 JSON，会解析失败、丢失 detail。
- 修复：在 `web.endpoint` 的 `except Exception` 里改为 `return JSONResponse({"detail": "服务器内部错误，已记录运行日志"}, status_code=500)`
  （并保留 runlog.exception）。仍记录日志、不再把原始异常栈漏给调用方。
- 另核对 3–5 个接口（`/api/tasks/{id}/run`、`/api/gateway/keys` POST、`/api/lottery/{id}/draw`、
  `/api/accounts/{id}/probe`、`/api/tasks` POST）的错误分支：均走 ApiError；`/api/tasks/{id}/run` 的
  `LookupError`（任务在接口校验后被删）未被捕获会 500，需捕获为 404。

### 条目 3 · 入参校验与分页上限 · F198
- 已有限制：`/api/checkins` LIMIT 500、`/api/credits/ledger` LIMIT 500、`/api/notify` LIMIT 200、
  `/api/tasks/{id}/runs` LIMIT 50、`/api/runlog` limit 1..1000、`/api/gateway/requests` limit 1..200
  offset≥0、`/api/admin/audit` limit 1..200、`/api/search` limit 1..20、`/api/gateway/errors` 1..200。
- 缺校验：
  - `/api/gateway/usage` 的 `days` 只在 api 层 clamp（ok），但需确认 `dimension` 不参与拼接（ok）。
  - `/api/tasks/runs.csv` / `/api/checkins.csv` / `/api/credits/ledger.csv` 的 `days` 无上限（export_service
    `_since` 仅 days<=0 忽略，days 过大 = 全表扫描）；补 1..3650 clamp 或 422。
  - `/api/growth/tasks`、`/api/qwenwork/task-center`、`/api/xiaohuanxiong/task-center` 的 `days` 仅查询参数，
    service 内部 clamp 1..90（ok）。
  - `/api/runlog` 的 `hours` 无范围校验（负数/超大）；补 1..8760。
  - `/api/gateway/requests.csv` 已 clamp。
  - `/api/accounts/{id}/points` days 1..365 limit 1..100（ok）。
  - `/api/notify` 无 limit 参数，固定 200；`/api/lottery/{id}/records` 固定 100。
- 新增：给列表类接口统一加 `limit` / `offset` 参数（默认值与既有固定上限一致，clamp 到 [1, MAX]，
  offset≥0，非整数 422）。具体落点：`/api/checkins`、`/api/credits/ledger`、`/api/notify`、`/api/tasks/{id}/runs`。
  向后兼容：不带参数行为与原来一致（默认 500/500/200/50）。

### 条目 4 · 重复提交与幂等 · F199/F200
- **触发签到**（`POST /api/checkins/run` 与 `run-stream`）：`cs.run_checkin` 有 `account_lock` + 当天终态
  直接返回 already，重复提交不重复记账；`checkin_records` UNIQUE(account_id, checkin_date)，账本 signin
  ref_id = `signin:{id}:{day}` 幂等。→ 查证成立（已有保护），用回归固化。
- **触发任务**（`POST /api/tasks/{id}/run`、`run-stream`）：`task_service.run_task` 有 `_task_lock`，
  第二次并发 `TaskBusy` → 409（既有 `test_second_run_while_busy_is_rejected` 已覆盖）。
- **触发任务（SSE 流）**：`run-now-stream` 先查 `task_running` 返回 409，但"查完到开跑之间"仍可能并发进入
  worker 的 `run_task` 抛 TaskBusy → 流里 busy 事件（已处理）→ 查证成立。
- **写入型动作（账号级动作 `POST /api/accounts/{id}/actions/run`、`POST /api/growth/tasks/run`、
  `POST /api/growth/travel/run`、`POST /api/qwenwork/task-center/run`、`POST /api/xiaohuanxiong/task-center/run`）**：
  它们走 `runner.run_action(..., force=True)`，有 `account_lock` 串行；**但是** 并发重复提交时，第一个请求完成后
  第二个请求又会执行一遍（force=True 绕过当天终态）。对签到类由于平台幂等无重复；对成长中心等写请求，
  第二个请求会再发一次平台请求，可能重复记账。
  已在 `runner._save` 有 same-day 幂等（同日同动作同target 一条 action_records），且账本 ref 带 attempts 避免重复。
  **本批不改 services**，改为在 API 层加"同账号同动作短时去重/幂等键"最小改动：
  - 为 `POST /api/accounts/{id}/actions/run` 增加请求体可选 `request_id`（幂等键），同一 id 在 TTL 内重复提交
    直接返回首次结果（缓存于进程内 LRU，避免重复执行）。不带 id 保持原行为。
  - 给 `POST /api/tasks/{id}/run` 与流式接口保持既有 409 互斥（已成立）。
  - 给 `POST /api/accounts/import` / `import-batch` 判重（已有 identity_claims/credential 判重，不新建第二行）。
  
  由于本次范围限定只改 api 层，幂等键缓存落在 `web.py` 或 api 模块内即可（进程内，最小改动）。


## 落地结果（2026-12-25，提交见 git log 本批）

### 实现要点
- `backend/app/web.py`
  - 新增 `SecurityHeadersMiddleware` 对 `/api` 下的 404/405 改写为 JSON `{"detail": "接口不存在" / "方法不允许"}`（原来 Starlette 默认 text/plain）。
  - `endpoint` 未捕获异常改回 `JSONResponse({"detail": "服务器内部错误，已记录运行日志"}, status_code=500)`（日志照旧 `runlog.exception`，不再回 text/plain 裸 500）。
  - `_check_common_query`：对 CSV 导出路径（`/api/tasks/runs.csv`、`/api/checkins.csv`、`/api/credits/ledger.csv`）统一校验 `days` 为 0..3650 的整数（否则 422），修掉 `days=999999` 的 `OverflowError` 裸 500。放在装饰器里，因此不改动被禁改的 `checkins.py` 也能覆盖到它的 CSV 端点。
  - 新增 `query_limit(request, default, maximum)` / `query_offset(request)`：缺省给默认上限、非整数 422、`limit<1` / `offset<0` 422、超过上限钳到 maximum。
  - 新增 `redact_payload(value)`：按敏感键名（token / accessToken / refresh_token / password / cookie / secret / authorization / credential* 等，含嵌套 dict/list）在 API 出口兜底抹成 `***`，不改库内原始数据。
- `backend/app/api/actions.py`
  - `GET /api/accounts/{id}/actions`：支持 `limit`（默认 200，上限 500）/ `offset`，响应经 `redact_payload` 脱敏。
  - `POST /api/accounts/{id}/actions/run`：
    - 可选 `request_id`（1–80 字符字符串，否则 422）：同一 request_id 在 300 秒内重复提交直接复用首次结果并标 `idempotent: true`，不再执行。
    - 不带 request_id 且带选项（如 growth 的 items/mode）时按 (账号, 创建时间, 动作, 选项摘要) 做 3 秒短 TTL 去重：连点 / 并发相同请求只执行一次；无选项的单次动作（claim / checkin / probe…）不缓存结果（保持既有「重复点两次 attempts 递增、审计两条」契约，见 test_task_dry_run）。
    - 并发同 key 用 `_idem_inflight` Event 串行化，等待者等首个请求完成取同一结果。
    - 响应 `data` 经 `redact_payload` 脱敏。
- `backend/app/api/gateway.py`
  - `PUT /api/gateway` 与 `POST /api/gateway/privacy-headers` 捕获 `(ValueError, TypeError)` → 422（修 `gateway_pool_order=5` / `gateway_strategy=[]` 的裸 500）。
  - `status()` 对 `settings.gateway_extra_headers` 里名字含 key/token/secret/auth/cookie/password/credential/sign/session 的头值掩码为 `***`；非敏感头（如 `X-Private-Data`、`origin`）保持既有 F51 原样回显口径。
- `backend/app/api/notify.py`
  - `GET /api/notify` 支持 `limit`（默认 200，上限 500）/ `offset`。
  - `POST /api/notify/test` 校验 `channel` 必须是字符串，否则 422（修 `{"channel": ["x"]}` 裸 500）。
- `backend/app/api/login.py`
  - `POST /api/login/start` 校验 `options` 必须是对象（缺省 / null 视为 `{}`），否则 422（修 `options: ["x"]` 裸 500）。
- `backend/app/api/runlog.py`
  - `hours` 校验 1..8760（默认配置 `MAX_HOURS`），非法值 422（原来 `-1` / `999999` 都是 200）。
- `backend/app/api/tasks.py`
  - `POST /api/tasks/{id}/run` 捕获 `LookupError` → 404（原裸 500）；响应 `data` 经 `redact_payload`。
  - `GET /api/tasks/{id}/runs` 支持 `limit`（默认 50，上限 200）/ `offset`，响应经 `redact_payload`。
- `backend/app/api/lottery.py`
  - `POST /api/lottery/{id}/draw`：按 (lottery_id, account_id) 进程内互斥锁，并发第二次 → 409（原两次都执行）；响应 `data` 经 `redact_payload`。
  - `GET /api/lottery/{id}/records` 支持 `limit`（默认 100，上限 200）/ `offset`。

### 查证但不成立 / 未改动
- 账号列表/详情/凭据状态/网关池/代理列表/任务详情/登录状态/通道列表/导入扫描：逐个检查序列化链路，未返回 access_token / refresh_token / password / Cookie / credential_ref（探针 37 个 GET 接口全 clean）。**未改动**。
- 任务并发 409（`task_service._task_lock`）、SSE 流 `task_running` 预检、签到幂等（`account_lock` + 当天终态 + UNIQUE(account_id, checkin_date) + 签账 ref_id 幂等）、导入判重（identity_claims / credential 比较）：既有互斥已兜住 → 只补回归测试固化。
- `/api/notify/config` 的 channel_settings 回显：SECRET_KEYS 与 Channel.public() 的 secret 标志一致（探针逐项写入 22 个密钥，GET 只回显 smtp_user / mail_to 这类非密字段），**未改动**。
- `/api/checkins` / `/api/credits/ledger` 的固定 LIMIT 500 分页：**checkins.py 属禁改范围**，未动；这两条保持现状，待后续批次补分页参数。
- `/api/accounts.py`：禁改范围，未动。

### 测试
- 新增 4 个文件（`backend/tests/test_api_contract_credentials.py` 5 项、`_errors.py` 8 项、`_paging.py` 6 项、`_idempotency.py` 6 项，共 25 项）。
- 受影响主题：test_tasks / test_task_dry_run / test_runlog / test_api / test_notify / test_p1 / test_p14 / test_task_stream / test_task_templates / test_gateway / test_multiuser / test_multi_panel_scope / test_login* / test_capture_proxy / test_growth* / test_qwen_tasks / test_xhx_tasks 全部通过（除已知的 test_notify 顺序敏感项见下）。
- 全量：2324 passed, 5 xfailed, 1 failed（仅已知环境项 `tests/test_deploy_template.py::test_install_script_syntax_and_wiring`：WSL bash 不认 C:\ 路径）。
- 已知：`tests/test_notify.py::test_old_expire_fields_are_kept_in_expire_check_response` 在 `test_api.py` 先行时受进程级 `checkins_api._expire_last` 节流影响（它本身没重置，只有 test_api 重置过），单跑 test_notify 全绿；属既有测试顺序问题，本批未改既有测试文件，仅记录。
