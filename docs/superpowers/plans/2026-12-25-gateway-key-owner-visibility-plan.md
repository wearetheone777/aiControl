# 网关 Key 归属可见性：实施计划

分支 `feat/key-owner-visibility-20251225`（基于 dev `2b8ba0c`），工作树
`.worktrees/feat-key-owner-visibility-20251225`。测试只在工作树内跑，
`AICTRL_DATA_DIR=<worktree>/backend/tests/.testdata`，不设 `AICTRL_ALLOW_DATA_RESET`。

## 条目 1：`keys.public()` 输出归属

1. 新增 `backend/tests/test_gateway_key_owner_visibility_public.py`：
   - multi 下建 admin + 普通用户 + 无主 Key + 指向已删用户的 Key；
   - 断言 `list_keys()` / `get()` 带 `owner_id`、`owner_name`、`owner_missing`；
   - 断言 single 下返回键集合与改动前一致（`OWNER_FIELDS` 都不在）。
   先跑：应为 FAIL（字段不存在）。
2. 改 `backend/app/gateway/keys.py`：
   - `_owner_names()` 一次性取 `{id: username}`；
   - `public(row, owners=None)` 只在 multi 追加三个字段；
   - `list_keys()` 传映射，`get()` 单行解析。
3. 再跑：PASS。

## 条目 2：面板展示

1. 新增 `backend/tests/test_gateway_key_owner_visibility_panel.py`：node + vm 加载
   `frontend/dist/js/pages/gateway.js`（stub `esc/tag/fmtDT/Icon/emptyBlock/api`），调 `gatewayKeys()`：
   - 带 `owner_name` 的 Key → HTML 含用户名；
   - 带 `owner_missing` 的 Key → HTML 含「归属缺失」；
   - 不带 owner 字段（single 形态）→ 两者都不含。
   先跑：FAIL。
2. 改 `frontend/dist/js/pages/gateway.js` 的 `gatewayKeys()`，并在卡片提示里补归属缺失说明。
3. `frontend/dist/js/i18n-en.js` 补 `归属` / `归属缺失` / 说明长句的英文（长句用 `pattern` 或整段 `exact`）。
4. 再跑：PASS。

## 条目 3：审计动作文案

1. 同一面板测试文件里加用例：node 加载 `admin.js`（stub 依赖），断言三个动作码都能映射到中文可读名；
   并断言 `i18n-en.js` 的三条英文存在。
2. 改 `frontend/dist/js/pages/admin.js`：新增 `AUDIT_ACTION_LABEL`，审计行渲染「可读名 + 动作码」。
3. `i18n-en.js` 补三条英文；再跑：PASS。

## 回归与收尾

- 受影响主题：`test_gateway.py`、`test_legacy_ownership_gateway_keys.py`、
  `test_frontend_pass4_i18n.py`、`test_frontend_pass5_i18n_longtail.py`、`test_i18n.py`、
  `test_backup_gateway.py`、`test_gateway_audit_log_sanitize.py`、`test_multi_panel_scope.py`。
- 全量 `python -m pytest tests -q`：仅允许已知环境失败
  `test_deploy_template.py::test_install_script_syntax_and_wiring`。
- 三次提交（一条目一个 commit）→ `git rebase dev` → 主目录 `git merge --ff-only` → 只本地，不 push。
- 清理 `.testdata*` 与临时探针；不碰主目录两个未跟踪 `.testdata-*`。
