# 备份还原跨用户清库防护（设计稿）

日期：2026-12-25　仓库：C:\code\zcode\aiControl　基线：dev @ 2b6f54d
范围：只改 `backend/app/services/backup_service.py`（必要时 `backend/app/api/backup.py` 入参校验），测试只新增 `backend/tests/test_backup_cross_owner_*.py`

## 1. 背景（前两批已确认，本批不重做盘点）

「归属写入失效修复批」（2b6f54d / ae00c66）把还原归属统一成「执行还原的人」：multi 下取 `db.write_owner()`，
管理员会话就是管理员自己；single / 无作用域为 0。该批明确留下两条高风险未做：

1. `_clear()` 在 multi 管理员作用域下做 replace 还原会跨 owner 清库。
2. 备份 merge 去重按全库 key 判断，管理员作用域下会把别人的同名 key 当成「已有」而跳过。

## 2. 根因（代码级）

- `db._scope_active()` 只在 `config.AUTH_MODE == "multi"` 且 `_owner_var.get() is not None` 时隔离；
  管理员作用域是 `owner_scope(None, write_owner=管理员)`，即「读全部」。于是 `db_scope.rewrite` 不激活，
  `db.execute("DELETE FROM accounts")` 原样下发 → 整表、所有 owner 的行一起删。
- `_clear()` 里两条残留引用处理 `UPDATE lottery_records SET account_id = NULL` /
  `UPDATE gateway_usage SET key_id = NULL` 同理没有 owner 条件，把别的 owner 的引用一并置空。
- `_verify_restore()` 用 `SELECT COUNT(*) FROM {table}`（全表）核对行数，在管理员作用域下统计的是所有人的行；
  一旦按 owner 收敛清库，replace 的「必须相等」会假报不一致。
- merge 去重：`known = {(platform, alias): id for r in db.all("SELECT id, platform, alias FROM accounts")}`、
  `existing_settings`、`custom_platforms` 的 key 查重、`proxy_ids` 标签映射、`_import_history` 的 `seen` 签名，
  全部读的是「管理员可见的全部行」。管理员 merge 时别人的同名 key 会命中「已有」→ 计为 skipped → 还原结果缺项；
  更糟的是 `proxy_ids` 可能把账号的外键指到别人的代理行。

## 3. 三种口径的影响面

| 口径 | 做法 | 影响面 | 取舍 |
| --- | --- | --- | --- |
| (a) 只清还原者范围 | multi 下 replace 只删 `owner_id = 还原者` 的行，并同样只重写自己那份引用 | 管理员自己的数据被覆盖；其他用户数据不动；single 行为不变 | **选它**：与「行归还原者」的既定语义务一致；整机重装场景（全库都属于管理员/owner 0）行为等价于清全库 |
| (b) 整机清库 + 显式开关 | 保留清全库，要求 `allow_cross_owner=true` 并写审计 | 语义仍是「整机还原」，但一次误点即可清空所有用户数据；且备份里的 owner 只记录不改写，无法真正重建别人的行 | 否：开关只防误点，不解决语义错配（清掉别人的数据却按还原者写回 = 既丢原始归属又丢数据） |
| (c) multi 禁止 replace | 只允许 merge | 最安全，但管理员失去「用备份重建自己那份」的能力，自动备份回退点也失效 | 否：能力被砍掉，而 (a) 已经能安全地满足这一需求 |

**选定 (a)**：默认行为不再静默清库，且 `summary.scope` 明确写出「清了哪个 owner、保留了几个 owner」，
还原记录本身就是审计凭据。

## 4. 实现口径（(a)）

1. `_owner_filter(target_owner)`：multi 模式返回 `(" AND owner_id = ?", (target_owner,))`，否则原样空（single 不过滤）。
2. `_clear()`：multi 下每张表改成 `DELETE FROM t WHERE owner_id = ?`（accounts 的 protected 分支叠加 AND），
   两条引用置空的 UPDATE 同样加 owner 条件；返回 `(protected_ids, cleared_counts)`。
   single / 无作用域：保持 `DELETE FROM t` 全表（行为不变）。
3. `summary["scope"] = {"mode": "owner"|"all", "owner": target_owner, "cleared": {table: n}, "preserved_owners": [ids]}`
   —— 审计字段，同时 `log.info` 记一行。
4. `_verify_restore()`：multi 下按 `owner_id = target_owner` 计数，避免用别人的行冒充「核对通过」。
5. merge 去重（条目 2）：accounts / settings / custom_platforms / proxies / 历史表 `seen` 一律按
   `owner_id = target_owner` 取现有行；single 保持全表（owner 0 唯一归属）。gateway_keys 按 `key_hash` 全库唯一，
   去重口径不变（表上有 UNIQUE 约束，别处同名哈希本来就插不进去）。

## 5. 不做 / 边界

- 不改对外 API 形状：`/api/backup/import` 入参仍是 `{file, passphrase, mode}`；replace 语义在 multi 下收敛为「还原者范围」，
  summary 里新增 `scope` 字段（新增字段，不改既有字段）。
- 不做 owner=0 存量行迁移（另立条目）。
- 未验证：真实多用户 Docker 实例上的端到端演练（本批只有本地回放测试）。
