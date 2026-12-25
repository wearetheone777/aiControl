# 作用域与归属一致性收尾 — 实施计划

日期：2026-12-25
基线：dev HEAD `4787384`；工作树 `.worktrees/feat-scope-consistency-20251225`，分支 `feat/scope-consistency-20251225`
改动：`backend/app/db_scope.py`、`backend/app/services/auth.py`、`backend/app/gateway/model_rules.py`
新增测试：`backend/tests/test_scope_consistency_*.py`

## 步骤

### 步骤 0：工作树与探针（已完成）
- [x] `git worktree add -b feat/scope-consistency-20251225 .worktrees/feat-scope-consistency-20251225 4787384`
- [x] 只读盘点 `db_scope.py` / `auth.py` / `db.py` / `gateway/**` / `api/**` / `services/**`
- [x] 临时探针复现：gateway_model_rules 写入 ValueError、initialize 回填缺口与全局设置键被划走、
      lotteries 跨 owner 不可见、qoder_rotations 跨 owner 唯一键冲突
- [x] 设计稿 `docs/superpowers/specs/2026-12-25-scope-consistency-design.md` 落盘

### 步骤 1：条目 1（TDD）
- [x] 写 `tests/test_scope_consistency_db_scope.py`：rewrite 单测（INSERT/UPDATE/SELECT 带 accounts 列、
      引号表名 / 逗号连接 / 子查询 / schema 限定仍拒绝）+ 集成（A 作用域写入 gateway_model_rules 成功、
      行归属 A、B 读不到）
- [x] 跑新测试确认红（当前 ValueError）
- [x] 改 `db_scope.py`：`_table_refs` + 位置感知的 `_unrecognized` + `_table_alias` 复用
- [x] 跑 `tests/test_db_scope.py` + 新测试确认绿

### 步骤 2：条目 2（TDD）
- [x] 写 `tests/test_scope_consistency_ownership.py`：
  - 22 张 `OWNED_TABLES` 每张都有 `owner_id` 列；
  - `auth` 的归属集合（transfer / orphan / purge 覆盖）与 `db.OWNED_TABLES` 一致；
  - `initialize()` 把 5 张此前漏回填表的 owner_id=0 行归给首位管理员，且旧 17 张不回退；
  - `initialize()` 不把全局设置键（gateway_* / GLOBAL_KEYS / SYNC_KEYS / gateway_state）划给管理员，
    用户级设置（如 smtp_host）仍回填给管理员
- [x] 跑新测试确认红
- [x] 改 `auth.py`：`_OWNED_TABLES` 派生集合 + 回填全量归属表 + settings 全局键豁免
- [x] 跑 `tests/test_multiuser*.py` + 新测试确认绿

### 步骤 3：条目 3（盘点 + 可修部分）
- [x] 盘点清单落盘（design / 汇报）：`db_scope` / `owner_scope` / `require_owner_scope`、
      `@endpoint` 与裸路由、后台线程入口逐条判断依据
- [x] `gateway/model_rules.py` 写入口（create / update / remove / apply）调用
      `auth.require_owner_scope(db.write_owner())`（读路径保持无作用域可用，保证网关转发）
- [x] 写 `tests/test_scope_consistency_guards.py`：multi 无作用域写 model_rules 被 403 拒绝；
      owner 作用域写成功并落 owner_id；单用户模式不受影响；读规则在无作用域仍可用
- [x] 跑 `tests/test_gateway_model_rules.py` + `tests/test_multiuser*.py` + 新测试确认绿

### 步骤 4：验证
- [x] 受影响主题：`test_multiuser.py`、`test_multiuser_isolation_*.py`、`test_db_scope.py`、
      `test_db_isolation_guard.py`、`test_multi_panel_scope.py`、`test_gateway_model_rules.py`、新增 3 个文件
- [x] 全量 `python -m pytest tests -q`（工作树内）；已知失败：`test_deploy_template.py::test_install_script_syntax_and_wiring`、
      `test_autostart.py::test_windows_registry_run_entry_toggle`
- [x] 清理临时探针脚本（`tmp_probe_scope.py`）与自建数据目录

### 步骤 5：合回
- [x] `git rebase dev`（工作树分支）
- [x] 主目录 `git merge --ff-only feat/scope-consistency-20251225`
- [x] `git log` 核对提交在 dev 链上；不 push

## 验收
- 3 条目有回归测试且绿；全量 pytest 仅已知环境失败；作用域写入路径清单完整给出；
  主库与受保护文件未被触碰；提交合回本地 dev（未 push）。
