# 平台适配器剩余健壮性迭代设计（2026-12-25）

## 背景与范围

今日已完成 F160–F164 与 F183 审计批（Reply.business_ok 认字符串 "0"、Loomy 信封、generic._step 兜底、run-stream ids、badazi _succeeded、credentials.py owner/identity_claims）。本批不重复这些条目，不改 credentials.py。

首批只读盘点确认今日已被改过的适配器：badazi、codearts、credentials、generic、http、loomy、workbuddy。
本批只改今天完全没被碰过的适配器：**trae.py、qoder.py、officeace.py、lobsterai.py、doubao.py、zcode.py**。
测试只新增 `backend/tests/test_adapter_hardening_*.py`，不改既有测试与 conftest；不改 api/services/gateway/db/frontend/docs 既有文件。

## 条目一：平台响应的脏形状容错（trae / qoder / officeace / lobsterai）· F190

目标：异常形状（HTML 登录页、非 JSON、空 dict、字段类型不对、嵌套/大小写不符）不得抛未捕获异常，也不得被当成正常数据写入积分/签到结论。

- **trae**
  - `_balance_points`：entitlement pack 的 `usage` 是非空字符串/列表时 `.get` 抛 AttributeError → 用 isinstance 保护（与 `_packages` 同口径）。
  - `_status`：`checked_in` 用严格布尔解析（接受 bool、0/1、"true"/"false"），"false" 字符串不再被 bool() 当成已签到；缺失/未知类型返回 None，probe/checkin 走"状态查询未成功"分支且不发领取。
  - `_status`：缺失/结构异常字段视为异常响应；HTTP 200 非 JSON 已是 code=-1 失败，保持不变。
- **qoder**
  - 新增 `campaign_rows(payload)`：非 dict、`campaigns` 不是 list 时返回明确错误；不再在 `select_campaigns` / `_probe`（`len(...)`）/ `campaigns()` / `_checkin` 抛 TypeError 或把非列表当空活动。
  - HTTP 200 但 body 不是 JSON 对象（HTML 错误页/空串）：明确 `failed` / `bad_response`，不当作"今天没活动"或"已签"。
  - 查询活动 / 余额 / 活动档期统一校验响应形状；非预期形状返回可读失败原因，不发起领取。
- **officeace**
  - 本地订阅响应校验：必须是含订阅字段的 JSON 对象（空 dict / 错误页 JSON / bonusSkus 非数组 → failed bad_response，不返回"登录态正常"或 0 余额）。
  - 云端订阅响应校验：skus / bonus_skus 字段存在且为数组或 null；非预期形状 failed bad_response；解析循环对非数组/非 dict 元素做保护。
  - checkin 已提交但响应无法确认时保持既有 `unconfirmed` cooldown（F-01 行为不变）。
- **lobsterai**
  - `_call`：HTTP 200 但响应不是非空 JSON 对象（HTML/纯文本/JSON 数组/空 dict）→ failed bad_response，不再以空 data 冒充成功。
  - `_refresh`：畸形 200 响应不再被永久标记为 `_refresh_rejected`。

## 条目二：业务成功码零值与字符串口径（trae / lobsterai / doubao / zcode）· F191

统一到 F160 `Reply.business_ok` 口径：HTTP 2xx 且业务码为零值（数字 0 / 0.0、字符串 "0"/"00"）或按平台惯例缺省；{{false}}、空串、非零码（即使 HTTP 200）都不算成功。

- **trae**：新增 `_biz_code(body)`，拒绝 bool（`false` 不再变成 0）、拒绝空串/非整数，接受 int/float 0.0 与字符串 "0"/"00"；`_status` 与 claim 判定统一使用。
- **lobsterai**：`_call` 与 `_refresh` 用统一 `_code_ok(body)`：缺 code 视为 0；空串、null、false、非零失败；"00"、0.0 成功；不再出现空串成功或 0.0/"00" 被误判失败。
- **doubao**：`_code` 拒绝 bool 与小数/非法值（`{"code": false}` 不再等于 0）；字符串 "0"、0.0 仍认可。
- **zcode**：`body_ok` 对齐零值口径（数字 0/0.0、字符串 "0"/"00"，保留平台特有 "200"；`success` 为 false/"false" 都失败）。

## 条目三：网络与超时错误分类 + 写请求不自动重发（officeace / trae / lobsterai）· F192

- **officeace**：`_cloud_request` 不再把所有 NetworkError 压成 status=0 + 通用"不可达"。新增分类：timeout / tls_error / dns_error / connect_refused；通用连接失败与其它网络错误沿用既有 code=network（保持既有调用方契约，消息保留连接失败细节），429/5xx/401/403/4xx 原有区分保留。
- **写请求重试防重复**：
  - officeace 云端 401/403 自动续期仅对 GET/HEAD 重发；POST claim 已发出后只续期不重发，返回 cooldown `auth_refreshed` 并带回新凭据。
  - trae claim 已发出后收到 401/403 或鉴权业务码：只续期不重发 claim，返回 cooldown `auth_refreshed` 并带回新凭据；续期不可用才 no_session。
  - lobsterai `_call` 仅 GET/HEAD 在 401/403 续期后重发；POST（签到写请求）续期后返回 cooldown `auth_refreshed`，不重发。
  - 所有只读状态/列表请求保持原有 401/403 续期后重试行为。

## 条目四：凭据缺失与已知过期发请求前短路（qoder / trae / officeace）· F193

- **qoder**：`prepare` 后若 token 已知过期（`expires_at` <= now），有可用 refresh_token 时先续期再发活动/余额请求；无 refresh_token、allow_refresh=false 或续期失败则直接 no_session `expired`，不发请求。token 为空但有 refresh_token 时先续期，失败短路。
- **trae**：`_probe/_checkin/_balance` 在发请求前检查 JWT `expires_at`；已过期时先尝试本机客户端同步或 refresh_token 续期，仍不可用则直接 no_session `expired`，不发送 status/claim/balance 请求。
- **officeace**：云端凭据 `expires_at` 已过期且 prepare 中续期未成功/不可用时，probe/balance/checkin 直接返回 no_session `expired`，不发送云端订阅/签到请求。
- 空/被删凭据继续由 prepare + HttpAdapter._guard 返回 `no_credential`；新测试对 qoder/trae/officeace/doubao/lobsterai 断言零请求。

## 测试与验收

新增四个测试文件（本地回放 Fake，不联网，AICTRL_DATA_DIR 固定 .testdata）：
- `test_adapter_hardening_dirty_shapes.py`
- `test_adapter_hardening_business_codes.py`
- `test_adapter_hardening_network.py`
- `test_adapter_hardening_credentials.py`

TDD 先红后绿；受影响主题 + 全量 pytest 在隔离工作树运行。已知环境失败仅：test_deploy_template::test_install_script_syntax_and_wiring（WSL bash 路径）、test_autostart::test_windows_registry_run_entry_toggle（沙箱注册表 WinError 5）。

## 风险与不做

- 不改 http.py / credentials.py / services / api / gateway；不引入新依赖、不改数据格式/外部 API。
- 对真实平台新形状不猜测放宽：异常形状一律明确失败而非伪造成功。
- 只提交本地，不 push、不发版、不改版本号/CI。
