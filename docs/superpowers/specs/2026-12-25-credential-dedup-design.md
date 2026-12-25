# 凭据导入判重与账号去重迭代 — 设计稿

> 编号标注：本批四条对应 FEATURE-BACKLOG **F179–F182**——导入判重改用 identity_claims→F179、同账号不同 token 去重替换→F180、uid 边界与空值不误合并→F181、owner 语义落地→F182（2026-12-25 第九十四轮补登记）。

- 日期：2026-12-25
- 分支：feat/credential-dedup-20251225（基于 dev 5506bc3）
- 改动范围：backend/app/api/accounts.py（+ 新增测试 backend/tests/test_credential_identity_dedup_import.py）
- 只读参考：backend/app/adapters/credentials.py（不改）

## 顺延项来源

上一批（提交 313c091）在 adapters/credentials.py 新增纯函数 identity_claims(cred)：扫描顶层 + auth + account 三段身份指纹，使扁平写法 {"accessToken":…,"uid":…} 与客户端 auth 文件嵌套写法 {"auth":{"accessToken":…},"account":{"uid":…}} 得到同一身份。但 api/accounts.py 的 _credential_identities 仍只扫顶层，嵌套写法导入时认不出同账号 → 产生重复账号。

## 探针证据（改动前，隔离工作树 .testdata）

| 场景 | 结果 | 判定 |
|---|---|---|
| S1 扁平后嵌套（同 account.uid，opaque token） | 账号数=2 | 条目1 BUG 复现 |
| S2a 扁平同账号两 token（payload 相同） | 账号数=1，replaced=True | 已正确 |
| S2b 嵌套同账号两 token | 账号数=2，无 replaced | 条目2 嵌套 BUG 复现 |
| S3 uid 差一位 / uid 空 / uid 缺失 / JWT 解析失败 | 均=2，不误合并 | 已正确（补回归锁定） |
| S4 aiControl 自有账号 + 外部导入同 uid | status=200，owner aiControl→external，token 被替换 | 条目4 BUG 复现 |

## 四个条目与技术方案

1. **导入判重改用 identity_claims**：_credential_identities 委托 identity_claims；删除重复的本地抽取 helper（_identity_value_ok / _cookie_jwt_uid / _IDENTITY_KEYS / _COOKIE_TOKEN_RE / _JWT_RE）与不再使用的 re / unquote / jwt_uid 导入。扁平与嵌套得到一致身份，S1 由 2→1。
2. **同账号不同 token 去重**：import_local 命中重复走 db.update 替换（S2a 已正确）；嵌套随条目1修复后替换（S2b red→green）。import_batch 保持“跳过已存在”（既有测试 test_scan_all_and_import_batch 锁定 skip 语义，且其重导为内容相同，不在本条范围）。
3. **uid 边界与空值**：identity_claims 的 _claim_ok 阈值保证短值/空值/缺失/JWT 解析失败不产生身份指纹 → 不同账号不误合并。探针四项均已正确，补回归测试锁定。
4. **owner 语义落地**：导入路径此前只把入库凭据标 external，但自动判重命中已有账号时无条件 db.update 覆盖——会把 aiControl 自有账号（登录路径写入 session_owner=aiControl）降级成 external、被客户端会话顶替（S4 证据）。修复：导入命中重复时用 session_owner_of(已有凭据) 读归属（含顶层/auth/account/extra 四层黑名单），若为 aiControl 则拒绝覆盖：单条 import 抛 409、批量 import 记 skip 并说明。不改 login_service（其走 _find_identity_duplicate 直接 update，语义不变：允许 external→aiControl 升级）。

## 边界与不做

- 不改 backend/app/services/**（含 credential_fields、login_service）、gateway、adapters 其它文件。
- 不改 import_local 显式 account_id 覆盖分支：为用户显式指定目标（重新登录覆盖），非自动“混同”路径，作为已知边界记录。
- 不改 import_batch skip→replace：既有测试锁定 skip；且用户“重复应替换”对应的是单条添加/导入路径（import_local）。

## 测试策略

新增 backend/tests/test_credential_identity_dedup_import.py，自包含 fixtures（隔离 .testdata、init_db/reset_data、monkeypatch local.credential_for），覆盖条目 1（委托一致 + 扁平嵌套同账号）、2（flat/nested 新 token 替换）、3（四种边界不误合并）、4（单条 409 / 批量 skip，aiControl 账号不被覆盖）。不改既有测试文件。
