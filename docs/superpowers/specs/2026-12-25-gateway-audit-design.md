# 网关与凭据链路审计（2026-12-25）设计稿

> 编号标注：本批三条合并登记为 FEATURE-BACKLOG **F183**——凭据 owner 嵌套黑名单 + identity_claims、网关入参护栏与错误体/用量脱敏、网关请求摘要日志 + http_status 派生字段（2026-12-25 第九十四轮补登记）。

## 范围

只动 `backend/app/gateway/**` 与新增测试 `backend/tests/test_gateway_audit_*.py`；凭据指纹与 owner 判定的修复落在 `backend/app/adapters/credentials.py`（凭据链路核心模块，不在本批禁动清单内），网关侧的错误体与日志落点全在 `backend/app/gateway/**` 内。

不动：services/checkin_service.py、credit_service.py、task_service.py、export_service.py、settings.py、notifier.py、task_visualization.py、api/**、adapters/**（除 credentials.py 的最小改动）、frontend/**、docs/**、scripts/**。

基线：HEAD `f46dad4`，全量测试已知 3 项环境失败（deploy_template WSL bash、autostart 注册表、codearts 日期敏感）。

## 条目 1：凭据指纹与 owner 判定边界

### 探针复现（工作树内，合成凭据，不碰真实账号）

认错了「外部」的嵌套层：

- `{"session_owner": "aiControl", "auth": {"session_owner": "external"}}` → `session_owner_of` 返回 `aiControl`（应为 external，因为任意层带 external 都是黑名单）。
- `{"session_owner": "aiControl", "account": {"session_owner": "external"}}`、`{"session_owner": "aiControl", "extra": {"session_owner": "external"}}` 同理被误判成 aiControl。
- 带 `externalSession` 或 `authFile` 的凭据即便标了 aiControl 也会被 `session_owner_of` 判成 external（现有行为正确，保留）。

嵌套形状的身份判重认不出来：

- `{"auth": {"accessToken": <jwt>, ...}, "account": {"uid": "user-10002000"}}` 形态（WorkBuddy 客户端 auth 文件的标准写法）若交给顶层字段扫描，读不到 uid；本设计在 credentials.py 提供 `identity_claims(cred)` 纯函数同时扫描顶层 / auth / account 段，与同账号扁平写法 `{"accessToken": <jwt>, "uid": "user-10002000"}` 得到同一组身份。
- 说明：api/accounts.py 的 `_credential_identities` 不在本批可改范围，让导入判重实际调用 `identity_claims` 需另派单（写进汇报「待登记条目」）。

修法（最小改动）：

1. `adapters/credentials.py` 的 `session_owner_of` / `session_owner_markers` 改为检查顶层 + `auth` + `account` + `extra` 层（存在性红旗 + 白名单默认拒绝保持不变）。
2. 新增纯函数 `identity_claims(cred)`（从顶层 / auth / account 收集 uid / userId / account_id 与 token 的 jwt uid），不改 api 文件。

结论：owner 嵌套黑名单可复现并修；同账号多端不同 token 的 `jwt_uid` 判对（同账号 → 同 uid；token 只差末位签名字符时 payload 相同 → 同 uid，不把同一账号认成两个账号），列入「查证但不成立」。

## 条目 2：网关推理请求的输入护栏

### 探针复现

| 探针 | 现状 | 期望 |
| --- | --- | --- |
| `max_tokens: Infinity`（JSON 字面量，Python json 默认接受） | 500 `OverflowError` | 400 invalid_request |
| `max_tokens: 1e309` | 500 | 400 |
| `max_tokens: -5` | 静默置 None | 400（调用方显式给了非法值） |
| `max_tokens: 10**12` | 原样发给上游 | 400（上限 1_000_000，与 gateway/config 的 caps 上限一致） |
| `messages[...].tool_calls: "xx"` | 500 AttributeError | 400 |
| `messages[...].tool_calls: [1]` | 500 | 400 |
| `tools: "abc"` / `tools: {}` | 静默忽略继续 200 | 400 tools 必须是数组 |
| `model: "bad\nmodel\x00"` | 200 发上游，且原样回显进响应 | 400 非法模型名（控制字符 / 超长） |
| `count_tokens` 体为数组 `[1,2,3]` | 500 | 400 |
| `messages` 超长（20 万字符） | 200 直发 | 不加全局上限（上游自会拒） |

另外：`model` 出现在响应体 `model` 字段与 `gateway_usage.model` 列。探针里把 `sk-LEAKMODEL-...` 当 model 传，日志里**未脱敏**（`usage.record` 只对 `error` 做 redact，model 没做）。修：`usage.record` 对 `model` 也过 `runlog.redact`（截 80 字）。响应体回显 model 是协议要求，不脱敏，但入参校验已拒绝超长/控制字符，风险收敛。

错误体不含凭据：`_error` 产生的 message 统一过 `runlog.redact`（普通文案不受影响）；上游错误文字经 `_fail` → `usage.record` 已做 redact，响应体 message 在 `_error` 出口同样过一遍。

改点：

- `gateway/internal.py`：`normalize` 增加 `_validate` 辅助——model 规则（非空字符串、长度 ≤ 200、不含控制字符/换行/空白开头结尾），`max_tokens` 范围校验（只认 int/float、有限值、> 0、≤ 1_000_000，否则 BadRequest），`_tool_calls_of` 容错（非 list 或元素非 dict → BadRequest），`_tools_of` 要求 `tools` 是数组（否 → BadRequest）。
- `gateway/server.py`：`count_tokens` 复用 `_json` 后要求 dict（非 dict → 400）；`_error` 对 message 过 `runlog.redact` 并截 500。
- `gateway/usage.py`：`model` 过 redact。
- 不新增设置项，不改对外协议形状（错误体形状仍是 openai/anthropic 两种既有形）。

## 条目 3：网关日志敏感信息与可诊断性

### 探针复现

- 请求日志（`gateway_usage`）**不写** Authorization / Cookie / 请求体正文 / 凭据：探针查 `cookie-secret`、`TOP-SECRET-PRIVATE`、`at-secret` 均为 False。列入「查证但不成立」。
- 但 `model` 列会把作为 model 传入的 `sk-...` 原样落库（见条目 2 修复）。
- 可诊断性：`trace_id` / `ms` / `ttft_ms` / `status` / `code` / `pool` / `model` / `account_id` / `client_ip` / `user_agent` 已有；**缺**两条：
  1. 400 / 401 / 403 等被拒请求不写 `gateway_usage`（探针 rows_added=0），运行日志里网关入口也无摘要行；
  2. `_log_item` 没有独立的 http 状态码字段。
- runlog 的 redact 对 32 位以上的 `sk-` 形态串已能整段抹掉（探针验证），对短串不抹是既有口径，不改。

改点：

1. `gateway/server.py`：`_dispatch` 在拿到响应后写一条 `runlog.info("gateway", ...)` 摘要：`trace=<id> proto=<p> model=<redacted> status=<http status> pool=<...> ms=<...>`；成功与被拒（400/403/503）都写。只写元数据，绝不写请求体、Authorization、Cookie、消息正文；model 先过 redact。日志写失败 try/except 吞掉，不影响响应。
2. `gateway/usage.py`：`_log_item` 增 `http_status` 派生字段（`code` 为纯数字则转 int，否则 0）；不改表结构、不动 db.py（老库零迁移）。
3. 测试锁定：`test_gateway_audit_log_sanitize.py` 用带 Authorization / Cookie / 私密消息 / sk- 形态 model 的请求打完整链路，断言 gateway_usage 行与 runlog 磁盘文件都不含这些串，且摘要行含 trace / status / ms / pool / model。

不改：`runlog.redact` 本身，只在网关调用点保证经过它。

## 风险与边界

- 新入参校验会拒掉一批此前「静默忽略」的请求（`tools` 非数组、负 max_tokens、控制字符 model）。现网如真有客户端发 `tools: null`（JSON null）——`body.get("tools") or []` 已把 null 当空列表，不触发。
- `max_tokens` 上限 1_000_000 来自 `gateway/config._CAPS_LIMITS` 的既有约定。
- 不动 db.py 意味着不新增列，老库零迁移。
