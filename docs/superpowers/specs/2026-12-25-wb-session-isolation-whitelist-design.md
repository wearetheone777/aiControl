# WorkBuddy 会话隔离白名单改造设计（2026-12-25）

- 分支：`fix/wb-session-isolation-20261225`（工作树 `.worktrees/fix-wb-session-isolation-20261225`，基线 dev `6b1c3f6`）
- 背景：2026-12-24 两次掉线，wb2api / 桌面客户端 / aiControl 共用同一份一次性轮换 refreshToken 会互踢并触发服务端吊销。
- 约束：不合并、不 push、不碰真实在线账号；全部验证用合成 JWT 与本地回放；不改对外 API 结构（仅新增可选凭据字段与只读提示）。

## 根因与漏洞（对照现行代码）

1. 现行刷新归属靠"黑名单"：只有带 `externalSession` 或 `authFile` 指针的凭据被 `WorkBuddyAdapter.prepare()` 禁刷；手工粘贴、备份导入、只带 `refreshToken` 的导入凭据没有标记 → 仍由 aiControl 续期，一旦来源其实是外部工具就互踢。
2. `refresh_allowed_for` 未把 `session_owner`、`externalSession`、`authFile` 三者统一为白名单判定。
3. `account_shares_client_session` 只比对 accessToken 的 `sid`（未比 `jti`，也未看 refreshToken 的 `sid`/`jti`，且只读 main 快照不读快照的全部 auth 文件；写快照 / adopt 前未查重）。
4. `_status()` / `_balance()` / `_checkin()` 等动作内部还有多处 `_refresh()` 顺手续期路径，未强制收口到唯一入口。
5. 默认外部目录与配置说明未明确"外部目录 = 外管凭据，只读不刷新"。

## 设计

- **白名单模型**：凭据内新增 `session_owner` 字段（`aiControl` 自己创建 / 续期 / 登录的会话标 `aiControl`；外部导入 / adopt / 带 `authFile` / 带 `externalSession` / 来源不明的历史凭据一律 `external`）。`refresh_allowed_for` 只放行 `session_owner == aiControl` 且不带 `externalSession`、不带 `authFile` 的凭据。
- **刷新唯一入口**：`credential_service.refresh_account` 用白名单守卫；适配器侧动作不再"顺手"刷新（WorkBuddy 的 `_probe / _checkin / growth / _g_call / _sync_from_client` 续期链收口为只读或交由唯一入口），手动 `adapter.refresh()` 仍检查 `allow_refresh`。
- **快照查重**：`account_shares_client_session` 同时比对快照里**全部** auth 文件的 accessToken 与 refreshToken 的 `sid`/`jti`；任一相同 → `allow_refresh=False`。`adopt_account` 与快照写入前做同口径校验。
- **外部目录口径**：`workbuddy_auth_dirs` 只认外部来源（外管凭据只读不刷新），默认不扫 `C:/code/wb2api/auths`，并在设置注释/文案里写明。
- **兼容与迁移**：老库凭据没有 `session_owner` 时默认按 `external`（保守：不猜它是 aiControl 自己的会话）；通过"重新登录 / 粘贴凭据 / 重新导入"写入时明确标 `aiControl`。
- **测试**（合成 JWT + Fake 回放）：外部导入刷新被拒；同 sid 快照判共享；refresh 唯一入口守卫；`_status` / `_balance` 401 不触发刷新；扫外部 auth 目录只导入为 external；`_guard` 不凭空刷新。
