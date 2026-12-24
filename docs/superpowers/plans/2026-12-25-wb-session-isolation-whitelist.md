# WorkBuddy 会话隔离白名单改造实施计划

> **For agentic workers:** 按任务顺序执行；每步先写失败测试再最小实现，最后全量回归。

**Goal:** 从机制上杜绝 WorkBuddy refreshToken 被桌面客户端 / wb2api / aiControl 共用或互踢。
**Architecture:** 凭据里新增 `session_owner`（aiControl / external）白名单；只有 `aiControl` 自己创建且无 `externalSession` / `authFile` 指针的凭据才允许刷新；WorkBuddy 适配器动作内不自动续期，刷新只走 `credential_service.refresh_account`；快照查重同时比对 access/refresh 的 sid/jti 与全部 auth 文件。
**Tech Stack:** Python 3.12 / Starlette / pytest（纯标准库 + 现有依赖，不新增）。

## Global Constraints
- 不合并回 dev、不 push、不碰真实在线账号；全部测试用合成 JWT + Fake 回放。
- 不改对外 API 结构、不改 CI / 版本号 / 依赖。

### Task 1: 凭据所有权字段与白名单判定
- 文件：`backend/app/adapters/credentials.py`、`backend/app/services/credential_service.py`、`backend/app/services/channel_service.py`
- 测试：`backend/tests/test_wb_session_isolation.py`
- 步骤：写 `test_external_owner_and_legacy_credential_are_not_refreshable` / `test_external_markers_block_refresh_even_if_owner_says_aicontrol`（RED）→ 在 credentials 加 `session_owner_of / session_owner_allows_refresh`，credential_service 加 `session_owner(a)` 与 `credential_fields(credential, default_owner)`，channel_service 的 WorkBuddy 分支按白名单判定 → GREEN。

### Task 2: 刷新唯一入口与适配器动作收口
- 文件：`backend/app/adapters/workbuddy.py`、`backend/tests/test_adapters.py`、`test_checkin_flow.py`、`test_growth.py`、`test_refresh_singleflight.py`
- 测试：`test_status_and_balance_never_trigger_refresh_even_for_expiring_token`、`test_probe_and_checkin_do_not_auto_refresh_in_actions`
- 步骤：移除 `_status / _probe / _checkin / growth / _g_call` 里的 `_refresh()` 顺手续期，手动 `_refresh_manual` 校验白名单 → 旧测试改到 refresh_account / adapter.refresh() 契约。

### Task 3: 快照 sid/jti 全文件查重与写前守卫
- 文件：`backend/app/switcher/sync.py`、`backend/app/switcher/renew.py`、`backend/app/switcher/auto.py`
- 测试：`test_snapshot_session_ids_include_sid_and_jti_all_files`、`test_account_shares_client_session_matches_refresh_sid_or_jti`、`test_write_snapshot_guard_blocks_sharing_credentials`
- 步骤：`snapshot_session_ids` 遍历快照全部 auth 文件并解出 access/refresh 的 sid/jti；`snapshot_guard_conflict` 用于 adopt 与写快照前查重；`adopt_account` 写 `session_owner=external`；`_synth_workbuddy` 按白名单拒绝合成。

### Task 4: 外部目录口径与文档
- 文件：`backend/app/switcher/renew.py`（`external_dir_is_foreign` + `workbuddy_auth_dirs` 口径注释）、`backend/app/services/settings.py` 注释、`docs/FEATURE-BACKLOG.md`、`docs/ITERATION.md`
- 测试：`test_external_auth_dirs_default_does_not_scan_wb2api`、`test_scan_external_auth_dir_imports_only_as_external`

### Task 5: 全量回归与交付
- 运行 `cd backend; python -m pytest tests -q`，记录结果与已知环境性失败；
- 本地 commit（不 push、不合并）；在 `docs/ITERATION.md` 记录基线。
