# 凭据到期前瞻与可选自动续期 — 验收报告

日期：2026-12-26
工作树：`C:\code\zcode\aiControl\.worktrees\feat-auto-20261226-926d1e6a`
分支：`feat/auto-20261226-926d1e6a`
本地提交：`8dc23f0`（实现）、`41a65f0`（设计稿）；均未 push、未合回 dev；本报告为后续文档提交。

## 结论

已完成：只读检查（GET / 默认 POST）与默认只读、显式开启的自动续期均已具备；全程不重登、不索要密码或验证码。本批 12 条测试先红后绿，全量 `2914 passed / 1 failed / 5 xfailed`，唯一失败为已知 WSL bash 环境项。8123 仍为 PID 29164 旧进程，未加载新接口，需要合回后重启，本次未重启。

## 一、各平台续期能力与有效期推断

| 平台 | 自动续期 | 有效期能否推断 | 依据 / 条件 |
|---|---|---|---|
| MiniMax | 支持（`refreshToken`） | access **可**（`expiresAtMs`/`expiresAt`/JWT，默认约 12h）；refresh **不可**（非 JWT） | `minimax._refresh_manual`；#48 手动续期成功 |
| Trae CN / 国际版 | 支持（`refresh_token` + 设备密钥） | access **可**（JWT `exp` / `expires_at`）；refresh **不可**（非 JWT 轮换串） | `trae._refresh_manual` |
| Qoder 国内 / 国际版 | 条件支持（`dt-` 设备令牌 + `refresh_token`；PAT `pt-` 不支持） | access **默认不可**（`dt-` 不透明且无 `expires_at`；JWT / 显式 `expires_at` 时可推）；refresh **不可** | `qoder._refresh_manual`；#35 refresh 被拒 401 |
| WorkBuddy 国内 / 国际 | 条件支持：仅 `session_owner=aiControl` 且 `refresh_allowed_for` 为真；外部导入 / 客户端会话只读复用 | access **可**；refresh **可**（JWT `exp`，约 30 天 offline token） | `workbuddy._refresh_manual` |
| 有道 LobsterAI | 支持（`refreshToken`） | access **可**（JWT）；refresh 视是否 JWT | `lobsterai._refresh_manual` |
| CodeArts | 条件支持：仅 OAuth 临时凭据（`refresh_token`）；长期 AK/SK 无需续期 | STS access **可**（`expires_at`）；refresh **可**（JWT `exp`，约 20 天） | `codearts._refresh_token_now` |
| OfficeAce | 条件支持：仅云端 `mode=cloud` 或 `security_token`/`securityToken` + `refresh_token`；本地 `oc_sid` Cookie 不支持 | 云端 access **可**（`expires_at`）/ refresh **可**（JWT）；本地 Cookie **不可** | `officeace.refresh / _refresh_manual` |
| 千问办公 QwenWork | **不支持 HTTP refresh**；仅从官方客户端 `authFile` 只读重读已续好的 token（`local_sync`） | access **可**（`expiresAt` / JWT）；refresh **不可**（非 JWT） | #40 本地 authFile 与库内 token 均已过期约 29h |
| Cookie / 会话 token / API Key 平台：百度搭子、豆包、智谱清言、ModelScope、妙手 CatPaw、mirasim、Loomy、ZCode、小米 MiMo、LongCat、Meoo 秒悟、Token Harbor、River AI、办公小浣熊、WPS 灵犀，以及 ima / TeleAgent / AS Studio / AutoClaw | **不支持**自动续期，需人工更新凭据或重登 | 仅当 token / Cookie 内嵌 JWT 或显式 `expiresAt`/`expires_at` 时可推断；纯 Cookie / 不透明 API Key **不可** | 默认 `_refresh_manual` 返回不支持；自定义模板 `GenericAdapter` 默认同 |

分类口径：`expired` 已失效 / `expiring_soon` 即将到期 / `ok` 正常。`expiry_known=false` 表示有效期不可推断，不能当成永不过期；不可推断但无失效证据的账号归 `ok` 并如实标注。

## 二、今天 #35 / #40 / #48 的真实证据（线上库只读 mode=ro）

- **#35 Qoder 国际版**（`id=35`，alias `Qoder 国际版 com.qoder.app.stable`）：`status=expired`，`credential_issued_at=2026-12-22T02:53:02.276556`；`checkin_records id=165`（2026-12-26 00:35:38）`result=no_session, code=401`，原因「登录态失效（HTTP 401），请打开对应版本的 Qoder 桌面端重新登录后更新凭据」；前一日 `id=106`（2026-12-25 03:35:42）同为 401。凭据形状：`token`（`dt-` 设备令牌，27 字符）+ `refresh_token`（28 字符），无 `expires_at`；**access / refresh 到期均不可推断**，且刷新链路返回 401 → **必须人工重登**。
- **#40 千问办公（国际版）**（`id=40`，alias `千问办公（国际版） gugeqianwen`）：`status=expired`，`credential_issued_at=2026-12-22T21:05:19.901974`；`checkin_records id=166`（2026-12-26 00:35:41）`result=no_session, code=401`，原因「千问办公登录凭据已过期或无效（token 由官方客户端续期，本版本不自动续期）」；前一日 `id=111` 同样 401。凭据 `expiresAt=2026-12-24T23:34:50+08:00`（对应 access 已过期约 29h），`refreshToken` 非 JWT；本地 `authFile`（`QwenWork\auth-v2.dat`）与库内 token 相同且同样过期 → **必须人工重登**；若官方客户端先恢复登录，可再「测试连接 / 重新导入」同步。
- **#48 MiniMax Code 157**（`id=48`，alias `MiniMax Code 157（157minimaxcode）`）：`status=active`，`credential_issued_at=2026-12-26T01:59:28.688302`；`checkin_records id=140`（2026-12-26 00:32:34）`result=ok`「签到成功 +400 积分」；`action_records id=87`（01:59:42）`balance_sync ok`，积分 15869.8。凭据 `accessToken` + `refreshToken`，`expiresAtMs=1798264768688` → `2026-12-26T13:59:28+08:00`，**access 到期可推断（约 12h）**，refresh 非 JWT 不可推断；此前手动 `POST /api/accounts/48/refresh` 已成功。
- 通知记录 `notifications id=34/35`（12-25）均为 `event=no_session, status=skipped, error=没有配置通知渠道`，说明旧机制只在签到失败后报、没有提前预警。

## 三、只读检查接口与返回字段

- `GET /api/accounts/credential-expiry`：纯只读。查询参数 `threshold_hours`（1–720，默认 72）、`account_id`（可选）。
- `POST /api/accounts/credential-expiry`：默认只读；请求体 `{auto_renew:false, notify:false, threshold_hours:72, account_id:null}`。只有显式 JSON 布尔 `auto_renew=true` 才续期；`"true"` 字符串、`1` 等一律 422；`notify=true` 才发送通知（走既有 `cred_expiring` 事件组）。
- 顶层返回：`ok`、`mode`（`readonly`/`auto_renew`）、`generated_at`、`threshold_hours`、`summary`（`total / expired / expiring_soon / ok / renewable / renew_attempted / renewed / renew_failed / renew_deferred`）、`items[]`、`platform_capability_summary`、`notification_preview`、`notify_result`。
- 每项 `items[]`：`account_id / alias / platform / platform_name / account_status / state（=kind）/ category_label / reason_code / reason / expiry_known / expiry_source / access_expires_at / access_expires_in_hours / refresh_expires_at / refresh_expires_in_hours / refresh_expiry_known / effective_expires_at / expires_in_hours / credential_issued_at / renew_capability（auto / local_sync / client_managed / unsupported）/ renewable / renew_block_reason / renew_fail_count / renew_retry_at / retry_deferred / last_no_session_at / last_no_session_code / next_action（renew / relogin / sync_client / none）/ action_label（=next_step）/ renew_attempt`。
- 三态可区分：`expired` 已失效（含 `reason_code=no_credential/invalid_credential/account_status_expired/refresh_expired/recent_no_session/access_expired`）；`expiring_soon` 即将到期（含 `access_expired_renewable/refresh_expiring_soon/age_due_renewable/access_expiring_soon`）；`ok` 正常。`next_action` 给出下一步：`renew`（可自动续期）、`relogin`（人工重登）、`sync_client`（千问客户端同步）、`none`。

## 四、自动续期的开启、留痕与不重试风暴

- **开启**：显式调用 `POST /api/accounts/credential-expiry` 并传 JSON 布尔 `auto_renew=true`（可同时 `notify=true`）；或服务层 `credential_watch.run(auto_renew=True)`。默认 GET / 空 POST / `auto_renew=false` 完全只读。**本批未接入 task_service 定时作业**（该文件禁改），因此不会在后台悄悄续期，需主控另行安排周期调用或外部调度。
- **留痕**：每账号每自然日一条 `action_records.action='credential_renew'`（重复尝试累加 `attempts`，`detail_json` 经 `runlog.redact_deep` 脱敏）；`runlog.info/warn` 记录账号 id 与结果；`auth.audit('credential.renew_batch')` 记录批次尝试/成功/失败/退避数量；通知 `notifier.emit('cred_expiring', ..., dedup_key=...)`。
- **不会重试风暴**：每个账号每轮最多调用 `credential_service.refresh_account` 1 次；失败累加 `renew_fail_count` 并持久化 `renew_retry_at`，退避 1h→2h→4h→8h→12h 封顶；窗口内 `retry_deferred=true`、`renew_attempt.skipped='backoff'`，不再发请求；refresh JWT 已明确过期时直接 `relogin`、不白发续期；`refresh_account` 自带账号锁与 `refresh_guard` 单飞。
- **不重登、不索要密码/验证码**：只调用 `credential_service.refresh_account` 用库内 refreshToken 换新；代码不触碰登录流程、浏览器登录、switcher，不接收也不记录密码/验证码；失败只把 `next_action` 标为 `relogin` 由人工处理。响应、日志、通知均经 `runlog.redact`，测试断言不含 accessToken / refreshToken 明文。

## 五、测试与运行环境

- 新增 `backend/tests/test_credential_watch.py`：**12 条**（服务层 10 + API 2）。
- **先红后绿**：临时隐藏实现（`git stash -u` 掉 `credential_watch.py` 与 `accounts.py` 路由）后运行 → `12 failed in 1.34s`（`ImportError: cannot import name 'credential_watch'` / 接口 404）；恢复后 → `12 passed in 1.21s`。
- **全量**（工作树内，`AICTRL_DATA_DIR=backend/tests/.testdata`，未设 `AICTRL_ALLOW_DATA_RESET`）：
  `2914 passed / 1 failed / 5 xfailed in 353.26s (0:05:53)`，共 2920 项；唯一失败为已知环境项 `tests/test_deploy_template.py::test_install_script_syntax_and_wiring`（PATH 上 bash 是 WSL bash，不认 Windows 路径），与本批改动无关。
- `scripts/check_feature_ids.py` 退出码 0，无编号冲突；本批未自行登记 F 号，待登记条目：**凭据到期前瞻（credential watch）**。

## 六、8123 与合回

- 当前 8123 监听进程：**PID 29164**，命令 `python -m uvicorn app.main:app --host 127.0.0.1 --port 8123 --app-dir C:\code\zcode\aiControl\backend`；它运行主目录代码，主目录无 `credential_watch.py`，因此新接口尚未生效。
- **需要重启 8123**：合回 dev 后重启即可加载新接口；本次按约定未自行重启。
- 分支基于 `a762f0d`，主 `dev` 当前为 `b801423`；合回前需先 rebase 到最新 dev，再在主目录 `git merge --ff-only`，本次未执行合并。
