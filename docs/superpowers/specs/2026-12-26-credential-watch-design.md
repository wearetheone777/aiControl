# 凭据到期前瞻（credential watch）设计

## 背景与真实证据（2026-12-26 只读核对线上库 `mode=ro`）

- **Qoder 国际版 #35**（`status=expired`，`credential_issued_at=2026-12-22T02:53:02`）：`checkin_records` id=165（12-26 00:35:38）`result=no_session, code=401`「登录态失效（HTTP 401），请打开对应版本的 Qoder 桌面端重新登录后更新凭据」；前一天 id=106（12-25 03:35:42）同样 401。凭据里是 `dt-` 开头的设备令牌（非 JWT）+ `refresh_token`（非 JWT，无 `exp`），库里没有 `expires_at`，**access 与 refresh 到期时间均不可推断**，只能凭 `status=expired` / 最近 401 或续期被拒判定已失效。适配器 `_refresh_manual` 支持用 `refresh_token` 续期（PAT `pt-` 不支持），但本账号刷新链路返回 401，必须人工在 Qoder 桌面端重登后更新凭据。
- **千问办公国际版 #40**（`status=expired`，`credential_issued_at=2026-12-22T21:05:19`）：`checkin_records` id=166（12-26 00:35:41）`result=no_session, code=401`「千问办公登录凭据已过期或无效（token 由官方客户端续期，本版本不自动续期）」（前一天 id=111 同样 401）。凭据里 `expiresAt` 对应 accessToken 已过期约 29.1 小时；`refreshToken` 不是 JWT（有效期不可推断）。只读检查本地 `authFile`（`local.read_qwenwork`，不联网、不改文件）发现**本地客户端里的 token 与库里相同、同样过期 29.07 小时**——即官方客户端自身会话也已失效，`QwenWorkAdapter._refresh_manual` 不存在（只有 `_sync_from_client` 在请求遇 401 时只读重读 `authFile`）。**必须人工重登**。
- **MiniMax #48**（`status=active`，`credential_issued_at` 由 `2026-12-26T00:32:33` 变为 `2026-12-26T01:59:28.688302`）：12-26 00:32:34 签到成功 id=140（+400，15470→15870），01:59:42 余额同步 action_record id=87 成功（15869.8）。手动 `POST /api/accounts/48/refresh` 用库里已有 `refreshToken` 续期成功。凭据有 `accessToken`（`mmoa…` 非 JWT）+ `refreshToken` + `expiresAtMs`：accessToken 有效期可推断（12 小时，探测时刻剩约 9.4 小时），refreshToken 非 JWT 无有效期。**注意**：`MiniMaxAdapter._refresh()` 成功后把 `expiresAtMs` 算成毫秒写入 `credential_update`，但 `credential_status()` 只读 `expiresAt`/`expires_at` 不读 `expiresAtMs`，导致 MiniMax accessToken 到期时间在前瞻里漏判（本批在新服务内补齐 `expiresAtMs` 读取，不改 `credential_service.py` 以免扩大范围）。
- **通知记录佐证**：`notifications` id=34 / id=35（12-25）`event=no_session, status=skipped, error=没有配置通知渠道`，说明现有「登录失效」通知只在签到失败后才发，且未提前预警。

## 既有机制盘点（可复用点与缺口）

1. **手动续期入口**：`credential_service.refresh_account(account_id)`（账号锁串行 + `channel_service.refresh_allowed_for` 守卫 + `adapter.refresh()` + `_keep` 回写新凭据刷新 `credential_issued_at` + `_mark` 更新 `status`）。注意它调 `channel_service.build` 返回的 `ChainedAdapter.__getattr__` 转发 `refresh` 到 HTTP 适配器；`BaseAdapter` 本身没定义 `refresh`，非 `HttpAdapter` 子类（如 `OfficeAceAdapter` 自带 `refresh`、`GenericAdapter` 继承 `HttpAdapter`）按各自实现处理。
2. **定时巡视**：`credential_service.patrol(age_days=15, do_refresh=True)` 由 `task_service._credential_patrol_job` 每 6 小时调用；只挑 `status='active'`、有 `refresh_token`/`refreshToken`、`refresh_allowed_for` 通过且（满 15 天或 refresh JWT exp ≤ 7 天窗口）的账号，已有 `renew_fail_count` / `renew_retry_at`（1h→2h→4h→8h→12h）退避与连续 3 次失败通知（`cred_patrol_failed`）。
   **缺口**：`renew_candidates` 只看「年龄满 15 天」与「refresh JWT exp ≤ 7 天」，**不看 accessToken 何时到期**（WorkBuddy access 7 天、MiniMax access 12 小时、Trae access 几小时~十几天，都不触发提前续）；`audit()` 只看 `refresh` JWT exp，也不看 accessToken exp 与 Cookie/token 类凭据；`notifier.check_credentials()` 只读 `expiry_risk_detail`（同样漏 `expiresAtMs`、非 JWT 过期时间，且不看 `status=expired` 或最近 401）。
3. **续期归属守卫**：`channel_service.refresh_allowed_for(a)`：WorkBuddy 额外要求显式 `session_owner=aiControl`（白名单），其它平台检查非 `externalSession`、非客户端正在登录同一账号（`account_is_client_managed`）、非与客户端快照共享会话（`account_shares_client_session`）。**前瞻的「可自动续期」判定必须与 `refresh_account` 实际放行口径一致**：平台支持 + 凭据里有续期材料 + `refresh_allowed_for(a)` 为真；否则下一步只能提示「由客户端续期 / 人工更新凭据」，不能标成可自动续期。

## 平台续期能力 × 有效期可推断性（全量盘点）

| 平台 | 手动 `refresh()` 支持情况 | 有效期可否推断 | 证据 / 条件 |
|---|---|---|---|
| `minimax` MiniMax | 支持（`_refresh_manual`），需 `refreshToken` 且 `refresh_allowed_for` | access **可**（`expiresAtMs`/`expiresAt` 或 JWT exp，默认 12h）；refresh **不可**（非 JWT） | `minimax.py:533`；#48 实测续期成功 |
| `trae` Trae CN/国际版 | 支持（`_refresh_manual`），需 `refresh_token` + 设备密钥材料 + `refresh_allowed_for` | access **可**（JWT `token` 的 `exp` 或 `expires_at`）；refresh **不可**（非 JWT 轮换串） | `trae.py:635`、`trae.py:366,417`；#31 access 剩 14.2h |
| `qoder` Qoder（含国际版） | 支持（`_refresh_manual`），需 `refresh_token` 且非 PAT（`pt-`）；本账号 #35 refresh 已被拒 | access **视形状**：JWT 或凭据 `expires_at` 可推断；`dt-` 设备令牌无 `expires_at` 时**不可**；refresh **不可**（非 JWT） | `qoder.py:510,162`；#35 `dt-6…` 无 `expires_at` |
| `workbuddy` WorkBuddy | **受限支持**：`WorkBuddyAdapter._refresh_manual` 要求 `session_owner_allows_refresh`（显式 `session_owner=aiControl`）且 `refresh_allowed_for`（非客户端快照/客户端登录中）；不满足则返回 `renewal_not_ours` | access **可**（`expiresAt` 或 JWT exp）；refresh **可**（JWT `exp`，30 天 offline token） | `workbuddy.py:585`；#67 有 `session_owner=aiControl` 可续，#32/#33 无标记不可由 aiControl 续 |
| `youdao` LobsterAI（有道龙虾） | 支持（`_refresh_manual`），需 `refreshToken` | access **可**（JWT exp）；refresh 视是否为 JWT（`lobsterai.py:118` 用 JWT exp 判断） | `lobsterai.py:284` |
| `codearts` CodeArts | **条件支持**：仅 OAuth 临时凭据（带 `refresh_token`）走 `_refresh_token_now`；AK/SK 长期凭据返回 `no_refresh_token`「长期有效无需续期」 | access（STS 临时凭据）**可**（`expires_at` / `expiration`）；refresh **可**（JWT exp，实测 20 天）；AK/SK 长期无需到期概念 | `codearts.py:629`；库中 #55-#60 实测 `expires_at` 已过期 2.2h、refresh 剩 20.8 天，使用时 `prepare()`/`_signed()` 自动续 |
| `officeace` OfficeAce | **仅云端模式**（`mode=cloud` 或含 `security_token`/`securityToken`）且有 `refresh_token` 支持 `refresh()`；本地 `cookie`/`oc_sid` 模式返回 `readonly` 不支持续期 | 云端临时凭据 access **可**（`expires_at`）；refresh **可**（JWT exp）；本地 `oc_sid` cookie 有效期**不可**（不透明） | `officeace.py:625`；#61-#66 云端临时凭据 `expires_at` 已过期 2.3h，#42 本地 cookie 不支持续 |
| `qwenwork` 千问办公 | **不支持 HTTP refreshToken 续期**；仅 `authFile` 指向官方客户端文件时，401 后 `_sync_from_client()` **只读重读本地文件**里官方客户端已续好的新 token（本地文件也已过期则无效） | access **可**（`expiresAt` 或 JWT exp）；refresh **不可**（非 JWT） | `qwenwork.py:136-165`；#40 本地与库均过期 29h |
| Cookie / 会话 token 类（`badazi`、`doubao`、`modelscope`、`mirasim`、`loomy`、`zcode` API key、`mimo`/`longcat`/`meoo`/`tokenharbor`/`river`/`lingxi` 网页会话、`xiaohuanxiong` Cookie） | **不支持**自动续期（`_refresh_manual` 默认返回不支持；API key 长期有效不需续但无法续） | **部分可**：凭据或 Cookie 里 token 若为 JWT 或有 `expiresAt`/`expires_at` 可推断 access 到期；纯 Cookie / 不透明 API key **不可** | `http.py:310`、`registry.py` 凭据字段 |
| 自定义模板平台 `GenericAdapter` | 默认 `_refresh_manual` 未实现 → 不支持 | 视凭据是否含 JWT / `expiresAt` | `generic.py` 继承 `HttpAdapter` |

## 设计

### 1. 新模块 `backend/app/services/credential_watch.py`
只依赖标准库与既有 `db`、`security`、`config`、适配器纯函数与 `credential_service` / `channel_service` / `notifier` / `runlog`，不改 `credential_service.py`、`task_service.py`、`doctor.py`。

**分类口径（三态）**：
- `status`（分类键，前端可读字段）取三值之一：
  - `"expired"` **已失效**：`accounts.status == 'expired'`；或凭据缺失/解密失败；或**决定下次能否登录的那个令牌**已过期——具体取「有效凭据过期时间 `effective_exp`」：
    - 可自动续期（平台支持 + 有续期令牌 + `refresh_allowed_for`）且能算出 refresh exp：看 refresh exp（access 过期可以自动换新的，不算登录失效；但记录 `access_expires_at` / `access_expired` 供面板展示「access 已过期、续期可恢复」）。
    - 不可自动续期：看 access exp（`expiresAtMs`/`expiresAt`/`expires_at`/`expiration` → access token JWT `exp` → Cookie 中 JWT 的 `exp`）；无明确时间但最近 24 小时内有 `no_session` 签到记录也判 `expired`。
    - 对 CodeArts/OfficeAce 云端临时凭据：虽然库里 `expires_at` 已过，但**只要 refresh_token 有效且 `refresh_allowed_for`**，就归入 `expiring_soon`（原因注明「临时 access/STS 凭据已过期，可自动续期换新」）而非 `expired`（登录态未死，续一次即恢复）。若同时已触发最近 `no_session` 或 `renew_fail_count>0` 且 refresh 也快到期/失败，才按 expired。
  - `"expiring_soon"` **即将到期**：未达 `expired`，且（
    - 有效凭据剩余时间 ≤ `threshold_hours`（默认 72 小时，可通过参数/环境变量配置）；或
    - accessToken 剩余时间 ≤ `access_threshold_hours`（默认 24 小时，适用于可续期但希望提前续 access 的场景——默认对可自动续期账号只在「有效凭据 ≤ threshold」或「access ≤ access_threshold 且可续期」时提示可续期；为避免刷屏，可自动续期账号仅当**有效凭据（refresh 或不可续时的 access）≤ threshold_hours** 或 **不可续期 access ≤ threshold_hours** 时进入 `expiring_soon`）。
    - 简化定稿：**`expiring_soon` 的判定统一看「决定下次是否会失效的时间 `effective_exp`」≤ `threshold_hours`**；同时对「accessToken 已过期但仍可续期恢复」的账号标 `expiring_soon`（`reason_code="access_expired_renewable"`），提示「access 已过期，开启自动续期可换新」。
  - `"ok"` **正常**：其余有凭据且有效凭据剩余 > `threshold_hours`（或有效期不可推断、未标记 expired、近期无 `no_session` 的账号——归入 `ok` 并带 `expiry_known=False`、`expiry_source="unknown"`，如实说明「有效期不可推断」，绝不把不可推断当成永不过期）。
- 停用（`disabled`）与回收站（`deleted`）账号：默认只统计未删除账号，`disabled` 单独标 `disabled=True` 但仍按凭据状态归类，或提供 `include_disabled` 参数（默认 False，排除 disabled 与 deleted，避免干扰）。

**每个 item 返回字段（面板可读、绝不含令牌值）**：
`account_id`, `alias`, `platform`, `platform_name`, `account_status`（库里的 status）, `state`（`expired`/`expiring_soon`/`ok`）, `kind`（同 `state`，方便前端）, `category_label`（已失效/即将到期/正常）, `expiry_known`（bool）, `access_expires_at`（ISO 或 None）, `access_expires_in_hours`（float 或 None）, `refresh_expires_at`（ISO 或 None）, `refresh_expires_in_hours`（float 或 None）, `effective_expires_at`（ISO 或 None）, `expires_in_hours`（有效凭据剩余小时，可为负表示已过期多少小时，或 None）, `expiry_source`（如 `expiresAtMs`/`jwt_access`/`jwt_refresh`/`authfile_expiresAt`/`account_status`/`recent_no_session`/`unknown`）, `renew_capability`（`auto` / `local_sync` / `client_managed` / `unsupported`）, `renewable`（bool：当前能否由 aiControl 自动续期）, `renew_block_reason`（不能自动续的原因，如外部会话/客户端托管/无 refreshToken/PAT/本地 Cookie）, `renew_fail_count`, `renew_retry_at`, `retry_deferred`（bool：退避窗口内）, `last_no_session_at`, `last_no_session_code`, `next_action`（`renew` / `relogin` / `sync_client` / `none`）, `action_label`（可执行下一步中文说明）, `next_step`（面板可执行动作描述，含接口提示但不带凭据）, `renew_attempt`（本次若执行了续期：`{"attempted": true, "ok": bool, "code": str, "message": 脱敏文本, "skipped": str|""}`；未尝试为 None）。

**过期时间提取（`_extract_expirations(cred, platform)`）**：
- access：`auth.expiresAtMs` → `auth.expiresAt`/`expires_at`/`expiration`（顶层与 `auth` 层都查）→ access token（`accessToken`/`access_token`/`token`/`securityToken`/`security_token`）JWT `exp` → 若是 JWT 从 `iat`+`expires_in` 推（有 `expires_in` 时）。
- refresh：`refreshToken`/`refresh_token`（顶层与 `auth` 层）的 JWT `exp`；其次 `refreshExpiresAt`/`refresh_expires_at`。非 JWT 返回 None（不可推断）。
- 统一用 `adapters.credentials.timestamp`（秒/毫秒/带时区 ISO），并对不带时区的 ISO 按本地时区处理（`datetime.fromisoformat` 后 `tzinfo=None` 用 `.astimezone()`）。
- `effective_exp`：当 `renewable=True` 且 `refresh_exp` 存在 → 用 `refresh_exp`；当 `renewable=True` 但 `refresh_exp` 不可知 → 用 `access_exp` 作参考但标记 `refresh_expiry_unknown=True`，此时若 `access_exp` 已过仍可续期 → `expiring_soon`（可续），若 `access_exp` 未过 → `ok`；当 `renewable=False` → 用 `access_exp`（没有 `access_exp` 时若有最近 `no_session` 记录 → expired，否则 `expiry_known=False` 归 `ok`）。
- 最近 `no_session` 查询：对非可续期或状态存疑的账号，读一次 `SELECT account_id, MAX(started_at) AS last_ns, code FROM checkin_records WHERE result='no_session' AND started_at >= (now - 24h) GROUP BY account_id` 做成字典（单次查询，不逐账号查库）；若 `account.status == 'active'` 但最近 24h 内有 `no_session` 且凭据写入时间早于该 `no_session`（说明之后没换过凭据）→ 判 `expired`（证据来源 `recent_no_session`）。

**续期能力判定（`_renew_capability(a, cred)`）**：
- 平台在 `_REFRESH_SUPPORTED_PLATFORMS = {"minimax", "trae", "qoder", "workbuddy", "youdao", "codearts", "officeace"}`：
  - 无 `credential_ref` → `unsupported`。
  - `qoder`：token 以 `pt-` 开头 → `unsupported`（PAT）；无 `refresh_token` → `unsupported`（无 refresh_token）。
  - `workbuddy`：显式 `session_owner_allows_refresh(cred)` 为假 → `unsupported` 或 `client_managed`（外部导入/客户端快照归客户端续）。
  - `officeace`：非云端（无 `security_token`/`securityToken` 且 `mode != cloud`）→ `unsupported`（本地 Cookie 模式）。
  - `codearts`：无 `refresh_token`（长期 AK/SK）→ `unsupported`（长期 AK/SK 无需续期），但分类上 AK/SK 无 `expires_at` 所以归 `ok`、`expiry_known=False`。
  - 其余平台缺 `refresh_token`/`refreshToken` → `unsupported`。
  - 有续期材料后再看 `channel_service.refresh_allowed_for(a)`：为 False → `renew_capability="client_managed"`（或 external），`renewable=False`，`renew_block_reason` 说明归属限制；为 True → `renew_capability="auto"`，`renewable=True`。
- `qwenwork`：若 `authFile` 存在 → `renew_capability="local_sync"`（只能从官方客户端本地文件同步已续 token，不主动联网刷新），`next_action="sync_client"`（当已过期时下一步说明：先打开官方千问办公客户端确认已登录续期，再点测试连接/重新导入；若本地文件同样过期 → `next_action="relogin"`）。其余 → `unsupported`。

**只读保证**：
- 检查函数 `inspect_credentials(threshold_hours=None, now=None, account_id=None)` **不发任何网络请求、不写任何表、不改账号 status、不写 runlog 文件**（仅纯读取 `accounts` / `checkin_records` 与本地 `authFile` 文件只读检查可选——为严格只读，千问本地 `authFile` 只在**显式 `check_local_files=True`** 时读，默认只按凭据自身字段判断）。
- `run(threshold_hours=None, auto_renew=False, notify=False, account_id=None, now=None)`：
  - 先跑 `inspect_credentials` 得基线列表。
  - `auto_renew=False`（默认）：不调用 `refresh_account`、不发通知、不写 `action_records` / `audit_logs` / `notifications`，完全只读，返回 `mode="readonly"` 与汇总。
  - `auto_renew=True`：仅对 `renewable=True` 且属于「已失效但 refresh 仍可能有效」或 `expiring_soon` 或「access 已过期/临近过期」的账号执行续期；`ok` 且 access 剩余 > access 阈值的账号不续（不浪费 refresh 轮换次数）。续期前检查 `renew_retry_at` 退避（未到点记 `skipped="backoff"` 不续），并加**最小重试间隔保护**（同一进程内若距上次尝试失败不足退避时间则跳过；跨进程靠 `accounts.renew_retry_at` 持久化）。每个账号每次调用最多尝试 **1 次**（绝不循环重试；`refresh_account` 内部自带账号锁与 `refresh_guard` 单飞）。
    - 成功：复用 `credential_service.patrol` 的做法清 `renew_fail_count=0, renew_retry_at=None`，写一条 `action_records`（`action="credential_renew"`, `result="ok"`, `code=...`）+ `runlog.info("credential", ...)`；重新读取该账号凭据状态刷新 item（若续期后状态恢复 → `state` 更新并在 item 里保留 `was_state`）。
    - 失败：累加 `renew_fail_count` 并按 `credential_service.renew_backoff_seconds(count)` 写 `renew_retry_at`（1h→2h→4h→8h→12h 封顶），写 `action_records`（`result="no_session"` 或 `"failed"`, `detail_json` 经 `runlog.redact_deep` 脱敏）+ `runlog.warn`，连续失败达到 3 次或本次为 `no_session`（续期被拒）时发一次通知（复用 `notifier.emit` + `cred_expiring` 事件组）。
    - 审计：`auth.audit("credential.renew_batch", detail=...)`（只记账号 id 与成败计数，不含凭据），API 层记录操作者。
  - `notify=True`（需同时显式传或单独参数 `notify=True`）：对 `expired` 与 `expiring_soon` 生成一条汇总通知（或按账号分档去重）走 `notifier.emit("cred_expiring", msg, account_id=..., dedup_key=...)`，复用既有 `cred_expiring` 告警组（已在 `settings.EVENT_GROUPS` 中，用户可在通知设置里开关，无需改 `settings.py`）。另提供纯构造函数 `build_alert_message(report)` 返回 `{title, lines, text, level}` 供面板预览与发送共用。

### 2. API 路由（挂在既有 `backend/app/api/accounts.py`，不改 `main.py` 与打包 spec）
选择挂在已导入且负责 `/api/accounts` 的 `accounts.py` 尾部，路径用 `/api/accounts/credential-expiry`（两段固定段，与既有 `/api/accounts/nicknames/refresh` 同级，不与 `/api/accounts/{account_id}` 冲突——Starlette 按注册顺序匹配，且 `/api/accounts/credential-expiry` 注册在 `@endpoint("/api/accounts/{account_id}")` 之前或注意 Starlette 的 `convertor`：`{account_id}` 默认 str 转换器会匹配 `credential-expiry`！必须检查 `accounts.py` 里 `/api/accounts/{account_id}` 的路由注册顺序，**把新路由定义在 `/api/accounts/{account_id}` 之前**，或采用独立前缀避免歧义）。为彻底避开路径参数捕获，路由放 `accounts.py` 但路径为：
- `GET /api/accounts-credential-expiry`？不够 REST 美观。更好：检查 `accounts.py` 是否用 `{account_id}` 注册——在 `accounts.py` **文件前部**（第一个 `@endpoint("/api/accounts/{account_id}")` 之前）注册 `/api/accounts/credential-expiry` 即可保证 Starlette 先匹配固定路径；同时测试 `GET /api/accounts/credential-expiry` 与 `GET /api/accounts/123` 各自正常。查询参数：`threshold_hours`（可选 int/float，1~720，默认 72）、`account_id`（可选 int，只查一个）。
- `POST /api/accounts/credential-expiry`：请求体 `{"auto_renew": false, "notify": false, "threshold_hours": 72, "account_id": null}`。`auto_renew` 与 `notify` 必须是 JSON `true`（显式布尔真才开启，字符串 `"true"` 一律 422 拒绝，防止误开）。返回 `{ok, mode, threshold_hours, generated_at, summary:{total, expired, expiring_soon, ok, renew_attempted, renewed, renew_failed, renew_deferred}, items:[...], notify_result: ...|null}`。

### 3. 测试（`backend/tests/test_credential_watch.py`）
- 三态分类：expired（`status=expired` / 无 refresh 的 access 已过期 / 凭据写入早于最近 401）、expiring_soon（阈值内、可续期但 access 已过期）、ok（剩余充足 / 不可推断但无失效证据），以及 `threshold_hours` 可配置。
- 字段兼容：MiniMax `expiresAtMs`（毫秒）能被正确算出小时数（修复前瞻盲区）；`expires_at` ISO 带/不带时区；JWT `exp`；refresh 非 JWT 时 `refresh_expiry_unknown`。
- 续期能力映射：`minimax`/`trae`/`qoder`/`youdao` 有 refresh 且 `refresh_allowed_for` → `auto`；`workbuddy` 无 `session_owner=aiControl` → 不可自动续，有则可；`qoder` PAT → 不可续；`officeace` 本地 Cookie → 不可续、云端有 refresh → 可续；`codearts` AK/SK → 长期有效不可续、`refresh_token` → 可续；`qwenwork` → `local_sync`（不可自动 HTTP 续）；Cookie 平台 → 不可续。
- 只读默认：`run()` / GET 接口不改 `credential_issued_at`、不改 `status`、不写 `action_records`、不发通知、不调用 `refresh_account`。
- 显式续期：`auto_renew=True` 调一次 `refresh_account`（monkeypatch 替身计数验证每账号只调 1 次，绝不重试）；成功清退避并留痕（`action_records` + `runlog`）；失败累加 `renew_fail_count` 并按 1h→2h→4h 退避，第二次立即再跑（退避窗口内）**不再调用** `refresh_account`（`renew_deferred` 计数、不重试风暴）。
- 通知：默认不发；`notify=True` 时通过 `notifier.emit` 发出且 payload 不含 accessToken/refreshToken 原文（`runlog.redact_deep`），同账号同档位去重。
- API：GET 只读 200；POST 默认只读；`auto_renew: "true"` 字符串返回 422；`threshold_hours` 越界返回 422；多用户 `owner_scope` 下只列自己可见账号（`db.all` 自动带 owner 过滤，无需裸写跨库 SQL）；`/api/accounts/{account_id}` 既有路由不受影响。

## 不做（YAGNI / 红线）
- 不改 `task_service.py` 定时作业（自动接入调度需用户拍板，本批只提供可手动调用的服务与接口；汇报中说明）。
- 不改 `notifier.py` / `settings.py`（直接复用 `notifier.emit` 与既有 `cred_expiring` 事件组）。
- 不做重登、不启动浏览器登录流程、不索要密码/验证码、不碰 `switcher` 快照恢复链。
