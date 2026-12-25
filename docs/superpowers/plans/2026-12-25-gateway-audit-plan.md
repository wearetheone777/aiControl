# 网关与凭据链路审计（2026-12-25）实施计划

> 编号标注：本计划三条合并登记为 FEATURE-BACKLOG **F183**——凭据 owner/identity_claims、网关入参护栏与脱敏、网关摘要日志（2026-12-25 第九十四轮补登记）。

基线：工作树 `.worktrees/feat-gateway-audit-20261225`，分支 `feat/gateway-audit-20261225`，基于 `f46dad4`。
测试数据目录一律 `backend/tests/.testdata`（模块顶层 `AICTRL_DATA_DIR` 设成该目录），只在工作树内跑 pytest。

## 任务 1：凭据 owner 嵌套黑名单 + identity_claims（红→绿）

1. 新增 `backend/tests/test_gateway_audit_credentials.py`：
   - `session_owner_of` 对嵌套 auth/account/extra 带 externalSession / authFile / session_owner=external 一律 external；只有顶层或 auth 显式 aiControl 且无任何外部标记才 aiControl。
   - `session_owner_allows_refresh` 与之一致。
   - `identity_claims`：扁平 `{"accessToken": jwt, "uid": "user-10002000"}` 与嵌套 `{"auth": {"accessToken": jwt}, "account": {"uid": "user-10002000"}}` 得到同一组身份；只差一位字符的 uid 不误判为同一账号；同账号多端不同 token 得到同一 uid（同账号不被判成两个）；非 JWT 短 token 不产生身份。
2. 跑测试确认红。
3. 改 `backend/app/adapters/credentials.py`：`session_owner_of` / `session_owner_markers` 增加 account/extra 层检查 + 顶层/auth 白名单；新增 `identity_claims(cred)` 纯函数。
4. 重跑转绿；再跑 `tests/test_wb_session_isolation.py tests/test_login_duplicate.py tests/test_credential_patrol.py` 确认无回归。

## 任务 2：网关入参护栏与错误体脱敏（红→绿）

1. 新增 `backend/tests/test_gateway_audit_input.py`：
   - `internal.normalize` 的边界：max_tokens Infinity/NaN/负数/超 1_000_000/字符串 → BadRequest；max_tokens 合法值保留；model 含控制字符/换行/NUL/超 200 字 → BadRequest；tools 非数组 → BadRequest；messages 项 tool_calls 非数组或元素非 dict → BadRequest；空 messages 仍 BadRequest；正常请求形状不变（回归项记录 `max_tokens=128`）。
   - HTTP 级：`/gateway/v1/chat/completions` 对上述坏体返回 400 + JSON 错误体（不 500），`count_tokens` 数组体 400。
   - 错误体不含凭据：错误信息里注入 `Authorization: Bearer sk-...` 时，响应体与 `gateway_usage.error` 都不含该串。
2. 跑测试确认红。
3. 改 `gateway/internal.py` 增加 `_validate_model` 与 max_tokens / tools / tool_calls 校验；改 `gateway/server.py` `count_tokens` 校验 body 为 dict、`_error` 统一 `runlog.redact` 入 message；`usage.record` 的 model 过 redact。
4. 转绿；重跑全部 `tests/test_gateway*.py` 回归。

## 任务 3：网关日志脱敏与摘要诊断（红→绿）

1. 新增 `backend/tests/test_gateway_audit_log_sanitize.py`：
   - 完整转发一条带 Authorization / Cookie / 私密消息体的请求：`gateway_usage` 行不含 token/cookie/消息正文；runlog 内存缓冲与磁盘文件不含这些串。
   - 网关对每个请求（成功 / 400 被拒）写一条摘要：含 trace_id / 协议 / 模型（脱敏后）/ HTTP 状态 / 耗时 ms / 池；用 `runlog.read()` 断言。
   - `usage.record` 的 model 含 sk- 形态串时落库为 `***`。
2. 跑测试确认红。
3. 改 `gateway/server.py`：`_dispatch` 后写摘要 runlog；`_error` 过 redact；改 `gateway/usage.py` `_log_item` 增 `http_status` 派生字段。
4. 转绿。

## 任务 4：全量验证与收尾

1. 工作树内跑受影响主题 `tests/test_gateway*.py` + `tests/test_wb_session_isolation.py` + `tests/test_login_duplicate.py` + `tests/test_credential_patrol.py`。
2. 工作树内跑全量 `python -m pytest tests -q`，记录 passed / failed 与失败项（只接受已知 3 项）。
3. 确认 `git status` 干净（探针脚本不提交；提交前清理工作树内临时探针文件），提交到分支 `feat/gateway-audit-20261225`。
4. 若 dev 已推进，rebase 到最新 dev 后 fast-forward 合回本地 dev；不 push。
