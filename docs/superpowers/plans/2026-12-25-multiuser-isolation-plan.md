# 多用户隔离与权限边界审计 — 实施计划

日期：2026-12-25
基线：dev HEAD e8ec20d，工作树 `.worktrees/feat-multiuser-isolation-20251225`，分支 `feat/multiuser-isolation-20251225`
改动：`backend/app/services/auth.py` + 新增 `backend/tests/test_multiuser_isolation_*.py`

## 步骤

### 步骤 0：工作树与测试基线
- [x] `git worktree add -b feat/multiuser-isolation-20251225 .worktrees/feat-multiuser-isolation-20251225 e8ec20d`
- [x] 设计稿落到 `docs/superpowers/specs/2026-12-25-multiuser-isolation-design.md`
- [ ] 在工作树内跑既有相关测试确认基线绿：`tests/test_multiuser.py`、`tests/test_db_scope.py`、`tests/test_db_isolation_guard.py`

### 步骤 1：条目 1 — 跨用户越权读取（探针 → 修复 → 回归）
1. 写探针 `test_multiuser_isolation_read.py`：建 admin/A/B，A 造账号(credential_ref)+签到(checkin_records/point_ledgers)+任务(tasks/task_runs)，B 尝试读五类数据，断言 404/空。
2. 跑探针，记录哪些读路径漏过滤（预期 db_scope 已覆盖，重点查 auth.py 自身直读业务表的路径）。
3. 在 `auth.py` 修复任何漏过滤的读取（补 owner 过滤 / 走 scoped 连接）。
4. 探针转正为回归测试，断言 B 拿不到 A 的任何数据。

### 步骤 2：条目 2 — 共享/私有归属错配
1. 核对 `auth.py` 的 `_TRANSFER_TABLES`/`_ORPHAN_TABLES`/`_purge_data` 与 `db.OWNED_TABLES` 的差集。
2. 修复：补齐 5 张缺失表（proxies、qwen_task_records、gateway_model_rules、xhx_task_records、qoder_rotations）到转移/清空/孤儿扫描逻辑。
3. 写 `test_multiuser_isolation_ownership.py`：建用户并在全部私有表写数据，purge 后断言零孤儿行；transfer 后断言数据归属正确转移。

### 步骤 3：条目 3 — 身份传递缺归属即拒绝
1. 在 `auth.py` 增加 `require_owner_scope(owner_id)`：multi 模式 owner 为 None/0 时抛 AuthError(403)。
2. 修正 `resolve_session`：普通用户会话 owner_id 无效（0/None）时拒绝，避免退化成查全部/查全局。
3. 写 `test_multiuser_isolation_identity.py`：无 owner 作用域下调用被拒绝/返回空，而非返回全部。

### 步骤 4：条目 4 — 越权写
1. 写 `test_multiuser_isolation_write.py`：A 造数据，B 尝试 PUT/DELETE A 的账号/任务/记录，断言 404，无 500、无静默成功。
2. 核对 `auth.py` 写路径，修复任何跨用户写未被 owner 过滤挡住的地方。
3. 探针转正为回归测试。

### 步骤 5：验证
- [ ] 跑受影响主题测试（test_multiuser.py、test_db_scope.py、test_db_isolation_guard.py、新增 4 个文件）。
- [ ] 跑全量 pytest（工作树内）；已知环境失败：test_deploy_template::test_install_script_syntax_and_wiring、test_autostart::test_windows_registry_run_entry_toggle。
- [ ] 清理工作树内临时探针脚本与临时数据目录。

### 步骤 6：合回
- [ ] `git rebase dev`（工作树分支 rebase 到最新 dev）。
- [ ] 主目录 `git merge --ff-only feat/multiuser-isolation-20251225`。
- [ ] `git log` 核对提交在 dev 链上；不 push。

## 验收
- 4 条目均有回归测试且绿；全量 pytest 仅已知环境失败；主库未触碰；提交合回本地 dev（未 push）。
