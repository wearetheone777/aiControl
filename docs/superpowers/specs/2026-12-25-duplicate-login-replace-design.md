# 重复登录按 uid 替换账号设计（2026-12-25）

- 分支：`fix/login-duplicate-uid`，工作树 `.worktrees/fix-login-duplicate-uid`（基线 dev `8f612a9`）
- 背景：用户重登 WorkBuddy「如约而至」后新建 #67（session_owner=aiControl），旧 #49（缺 session_owner→external 只读）仍留在账号库，形成同 uid 两个账号。

## 根因

1. `api/login.py::_target` 把 `account_id` 为空直接解释为「新建账号」，面板「添加账号」的浏览器登录按钮不传 `account_id`（只有「更新凭据」弹窗才传）。
2. `login_service._write_account` 只在 `flow.account_id` 非空时走 `db.update`；否则无条件 `db.insert`。
3. 而 `api/accounts.py` 已有 `_find_credential_duplicate`（凭据内容判重，忽略 session_owner）与 `_find_identity_duplicate`（uid / account_id / accountId 长度 ≥8 判重），手动添加与批量导入都按身份字段防重；浏览器登录链路没接这条口径，所以同一 uid 重登会静默攒重复号。

## 设计

- 默认替换：`_write_account` 在 `flow.account_id` 为空且未显式要求新建时，复用 `accounts_api._find_identity_duplicate(flow.platform, cred)` 找同平台同身份账号，找到则 `db.update` 覆盖凭据、`credential_issued_at` 与 `status=active`，不新建行；结果带 `replaced=True` 供面板提示「凭据已更新」。
- 显式新建入口：`POST /api/login/start` 新增可选布尔 `create_new`；面板「添加账号」多一个「新建独立账号登录」按钮（只有它传 `create_new=true`），同 uid 允许并存，用于刻意给同一账号配独立会话。
- 兼容边界：
  - 旧凭据 external 只读：替换后新凭据由 `creds.credential_fields(..., default_owner=OWNER_AICONTROL)` 显式标 `session_owner=aiControl`，白名单恢复可自主续期；旧 external 凭据不再留存。
  - 登录态切换 / 客户端快照冲突守卫：换凭据时清掉该账号的 `account_profiles` 快照绑定，避免新会话被旧快照误判为共享/客户端托管（F143 白名单）；不自动迁移旧快照数据，需要时用户重新建档。
  - #67 这类白名单自有会话：本次只移除重复 #49，不做 #49→#67 数据迁移；同 uid 再次登录默认替换命中的那一条账号，#67 自身凭据与三端 sid 隔离不变。
  - `flow.account_id` 显式指定时仍严格覆盖该账号，不改判重行为；认证凭据不进响应日志。
- 测试：合成凭据回归覆盖「同 uid 重登替换旧凭据而非新建 + 白名单恢复 + credential_issued_at 刷新」「显式新建同 uid 并存」「替换后清旧快照绑定」，全部本地回放、不打真实接口。
