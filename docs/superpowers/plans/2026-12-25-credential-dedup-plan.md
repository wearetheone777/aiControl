# 实施计划：凭据导入判重与账号去重（TDD 先红后绿）

> 编号标注：本计划四条对应 FEATURE-BACKLOG **F179–F182**——条目1→F179、条目2→F180、条目3→F181、条目4→F182（2026-12-25 第九十四轮补登记）。

分支 feat/credential-dedup-20251225。全部在隔离工作树 .worktrees/feat-credential-dedup-20251225 内执行。

## 条目与对应回归测试

- [ ] 条目1 导入判重改用 identity_claims
  - test_credential_identities_delegates_to_identity_claims
  - test_import_flat_then_nested_same_uid_is_one_account（红：现状 2 行）
- [ ] 条目2 同账号不同 token 去重（命中即替换）
  - test_import_flat_same_account_new_token_replaces（绿，锁定）
  - test_import_nested_same_account_new_token_replaces（红：现状 2 行）
- [ ] 条目3 uid 边界/空值不误合并
  - test_import_uid_one_char_apart_are_two_accounts
  - test_import_empty_uid_does_not_merge_distinct_accounts
  - test_import_missing_uid_does_not_merge_distinct_accounts
  - test_import_malformed_jwt_does_not_merge_distinct_accounts
- [ ] 条目4 owner 语义落地（外部导入不覆盖 aiControl 自有账号）
  - test_import_external_credential_must_not_overwrite_aicontrol_account（红：现状覆盖→409）
  - test_import_batch_external_credential_does_not_overwrite_aicontrol_account（红：现状覆盖→skip）

## 步骤

1. 写测试文件（已写）→ 跑红：
   .worktrees/.../backend: python -m pytest tests/test_credential_identity_dedup_import.py -q
   期望：条目1/2b/4 失败，S3/S2a 通过。
2. 改 backend/app/api/accounts.py：
   - 顶层导入改为 from ..adapters.credentials import identity_claims, session_owner_of, OWNER_AICONTROL
   - _credential_identities 委托 identity_claims；删除重复 helper 与 re/unquote/jwt_uid 导入
   - 新增 _existing_owner(account_id)：解密已有凭据 → session_owner_of
   - import_local 重复分支：若 _existing_owner==OWNER_AICONTROL → ApiError(409)
   - import_batch 重复分支：若 _existing_owner==OWNER_AICONTROL → 记 skipped + 说明
3. 跑绿：同一条命令全绿。
4. 受影响主题：pytest tests/test_credential_identity_dedup_import.py tests/test_xhx_tasks.py tests/test_p1.py tests/test_gateway_audit_credentials.py tests/test_api.py -q
5. 全量：python -m pytest tests -q（仅已知 2 项环境/沙箱失败允许）。
6. 提交本地、fast-forward 合回 dev（dev 若已推进先 rebase），不 push。清理探针脚本与临时数据目录。
