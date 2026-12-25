# 作用域高风险入口收口实施计划（2026-12-25）

执行方式：TDD（先红后绿），每条目独立回归测试文件；单用户行为不变。

## 步骤 0：准备
- [ ] 工作树 `.worktrees/feat-scope-hardening-20251225`（分支 `feat/scope-hardening-20251225`，基于 5176222）。
- [ ] 设计稿落 `docs/superpowers/specs/2026-12-25-scope-hardening-design.md`。

## 条目 1：official_lottery 鉴权 + owner scope
- [ ] 新增 `tests/test_scope_hardening_official_lottery.py`（multi fixture，A/B 两个普通用户各建 badazi 账号）：
  - 未登录请求 `/app/booster` → 401；
  - A 用 B 的 account_id 请求 `/app/booster` → 404，`_forward` 未收到 B 的 Cookie；
  - A 用 B 的 account_id 请求 `/api/dumate/user/info` → 401，`_forward` 未被调用（或未使用 B 凭据）；
  - A 带 B 的 `aic_official_acct` cookie 请求 `/api/dumate/user/info` → 用 A 自己的账号；
  - A 没有自己的 badazi 账号时不会回落到 B 的账号（API 401）。
- [ ] 跑新测试确认红。
- [ ] 改 `backend/app/web.py`：TokenMiddleware multi 分支覆盖 `/app` 与 `/app/*`。
- [ ] 改 `backend/app/services/official_lottery.py`：multi 鉴权兜底；`owner_scope(request_owner(request))` 包裹账号选取 / cookie 校验；`_fetch_cached` 接受并复用已取到的 account 行。
- [ ] 跑新测试 + `test_p1.py` + `test_proxy_e2e.py` 转绿。

## 条目 2：custom_service 无作用域不跨 owner
- [ ] 新增 `tests/test_scope_hardening_custom.py`（multi 下 alice / bob 同名 key + 全局 owner 0 行；无作用域只取全局；作用域各取自己的；single 保持）。
- [ ] 跑新测试确认红。
- [ ] 改 `backend/app/services/custom_service.py`：`get` / `template_for` / `_visible_rows` 统一带 `owner_id = _owner()`，移除无作用域分支。
- [ ] 跑新测试 + `test_custom.py` + `test_multi_panel_scope.py` 转绿。

## 条目 3：credit_service 子表归属跟随账号属主
- [ ] 新增 `tests/test_scope_hardening_credit.py`（multi 下 alice 建 codearts / workbuddy 账号；管理员触发 `sync_expiries`；校验 `point_expiries` / `balance_snapshots` / `balance_samples` 的 owner_id == alice id）。
- [ ] 跑新测试确认红。
- [ ] 改 `backend/app/services/credit_service.py`：`sync_expiries.one` 按账号 `row["owner_id"]` 绑定作用域；新增 `_account_owner`，`sync_package_expiries` / `snapshot` 写入前切到账号属主作用域。
- [ ] 跑新测试 + `test_expiry_board.py` + `test_credits.py` + `test_balance_samples.py` 转绿。

## 条目 4：login / gateway 缺失归属守卫
- [ ] 新增 `tests/test_scope_hardening_login_gateway.py`（multi 无作用域 start → LoginError；HostedLogin 无 scope poll → AuthError；`_owner_of` multi 缺归属 403 / single 回落 0；缺归属 Key 请求网关 403 missing_owner）。
- [ ] 跑新测试确认红。
- [ ] 改 `backend/app/services/login_service.py`：start 捕获前校验写归属；`_write_account` 多用户守卫。
- [ ] 改 `backend/app/gateway/server.py`：`_owner_of` 显式口径 + `authorize` 校验。
- [ ] 跑新测试 + `test_login_host.py` + `test_login.py` + `test_gateway*.py` 转绿。

## 收尾验证
- [ ] 受影响主题：`test_multiuser*.py`、`test_scope_consistency_*.py`、`test_db_scope.py`、`test_db_isolation_guard.py`、`test_multi_panel_scope.py`、`test_p1.py`、`test_credit*.py`、`test_expiry_board.py`、`test_login*.py`、`test_gateway*.py`、新增 4 个文件。
- [ ] 全量 pytest（工作树内），只允许两项已知环境失败：`test_deploy_template.py::test_install_script_syntax_and_wiring`、`test_autostart.py::test_windows_registry_run_entry_toggle`。
- [ ] 清理工作树内临时探针与 `.testdata-*`；确认 git status 只含预期文件；本地提交（不 push）。
- [ ] 汇报：复现证据、实现要点、测试数字、提交 SHA 与合回方式、查证但不成立清单、待登记条目清单、额度余量。
