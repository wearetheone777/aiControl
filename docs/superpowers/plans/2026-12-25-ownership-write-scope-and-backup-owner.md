# 归属写入的隐形失效修复：实施计划（2026-12-25）

配套设计稿：`docs/superpowers/specs/2026-12-25-ownership-write-scope-and-backup-owner.md`。
工作树：`.worktrees/feat-ownership-write-scope-20251225`，分支 `feat/ownership-write-scope-20251225`，基于 dev `98bf8c2`。

## 1. brainstorming（结论式记录）

商品（本批两条）都在「归属写入」这条线上，但根因不同：

- 条目 1 是**机制层**：`owner_scope(None, write_owner=X)` 的 write_owner 只对 `db.insert` 生效，
  原生 SQL INSERT 落 0。要么让它生效，要么让它报错。全仓 grep 过 30 处原生 INSERT：
  **全部是单行 + 显式列清单 + VALUES 之后没有占位符**（唯一的异形 `INSERT OR IGNORE ... SELECT`
  带显式 owner_id，重写会跳过），所以「补 owner 列」是可安全自动化的。
  报错方案会让管理员会话下所有这类 INSERT 变 500（notifier / switcher / 备份还原都中），
  影响面比修好它大得多 → **选「让它生效」**，并用 fail-closed 兜住解析不了的异形。
- 条目 2 是**口径层**：备份还原三张表各写各的归属。三种方案里「统一到 0」在多用户下等于丢数据，
  「按原 owner 精确还原」会把行写进别人的命名空间（还原者看不见自己的数据 + merge 去重打架），
  只有「统一到还原者」既不丢数据也不越权 → **选这条**；源 owner 只作为记录随备份带走。
- 关键交互：条目 1 修好后，条目 2 的症状在管理员作用域里会自动消失——所以条目 2 的重点不是救火，
  而是把口径写成显式的一句（不依赖环境作用域）、并补上「旧备份兼容 + 源 owner 记录」这两块。

## 2. 步骤

1. （已完成）只读盘点 `db.owner_scope / _write_owner_var / db_scope.rewrite / db.insert / backup_service.import` 的现状，
   确认缺陷 A/B 的形状，写进设计稿。
2. 条目 1 先红测试：`backend/tests/test_ownership_write_scope_native_insert.py`（9 条：db.execute / tx 代理 /
   显式 0 / 未声明 write_owner / 两入口一致 / OR REPLACE 语义 / 显式 owner_id 列 / 共享表 / single 模式）。
3. 实现（只动 `db.py`）：`_write_owner_insert()` + `_scope_sql()`，`_exec` 与 `_ScopedConnection.execute/executemany`
   统一走 `_scope_sql`；`owner_scope` docstring 写清 write_owner 的真实作用范围。
4. 全量测试评估影响面（方案 a 的风险证据）。
5. 条目 2 先红测试：`backend/tests/test_backup_owner_roundtrip_scope.py`（8 条：replace / merge 口径统一 /
   导出记录源 owner / 还原用还原者并提示源 owner / 同 owner 不提示 / 旧格式（无 owner 字段）管理员作用域 /
   旧格式 single 模式 / 新增字段不触发历史表校验）。
6. 实现（只动 `backup_service.py`）：导出侧给账号 / 自定义平台 / 代理 / 历史表行加 `owner_id`；还原侧
   `target_owner = db.write_owner() or 0` 统一口径，custom_platforms 改 `INSERT ... ON CONFLICT(owner_id, key)`；
   summary 增 `source_owners` / `owner_note`。
7. 复跑新测试 → 受影响主题 → 全量；写文档；提交；`git rebase dev`；主目录 `git merge --ff-only`。

## 3. 先红证据（改动前）

### 条目 1（工作树内，`db.py` 未改）

```
$env:AICTRL_DATA_DIR="<worktree>/backend/tests/.testdata"
python -m pytest tests/test_ownership_write_scope_native_insert.py -q

E  assert [0] == [7]           # db.execute：管理员作用域（write_owner=7）原生 INSERT 落 owner_id=0
E  assert [0] == [7]           # tx() 代理里的 c.execute 同样落 0
E  assert [7, 0] == [7, 7]     # db.insert 写 7、原生 INSERT 写 0：同一作用域两个答案
E  assert [0] == [7]           # INSERT OR REPLACE 同样落 0
4 failed, 5 passed
```

### 条目 2（工作树内，把 `db.py` 修复 stash 掉以复现原始状态）

```
$env:AICTRL_DATA_DIR="<worktree>/backend/tests/.testdata"
python -m pytest tests/test_backup_owner_roundtrip_scope.py -q

E  AssertionError: 自定义平台归属与其他表不一致（落 0 就是孤儿行）
E  assert [0] == [7]           # accounts / settings / tasks / checkin_records 是 7，custom_platforms 是 0
E  KeyError: 'source_owners'   # 备份里没有源 owner 记录
6 failed, 2 passed
```

顺带暴露的既有缺陷（同一条 INSERT 引起）：`INSERT OR REPLACE INTO custom_platforms` 在**普通用户作用域**
（multi，owner=alice）里会被 `db_scope` 判成「无法识别的业务表引用：custom_platforms」→
`ValueError` → 接口 500。即「非管理员用带自定义平台的备份还原」以前是直接失败。
本批改成 `INSERT INTO ... ON CONFLICT(owner_id, key) DO UPDATE` 一并修掉（`db_scope` 认 `INSERT INTO` 开头）。

## 4. 影响面实测（方案 a 的风险证据）

- 全量（`db.py` 已改、备份未改）：**2635 passed, 1 failed（已知环境失败）, 5 xfailed**。
  1 项失败是 `tests/test_deploy_template.py::test_install_script_syntax_and_wiring`（WSL bash 不认 `C:\` 路径），与本批无关。
- 结论：**没有任何既有测试依赖「管理员作用域原生 INSERT 落 0」这个缺陷行为**，
  方案 (a) 的实际影响面只在「孤儿行改为归管理员」，没有测试层面的语义冲突。

## 5. 验证记录（改动后）

```
python -m pytest tests/test_ownership_write_scope_native_insert.py tests/test_backup_owner_roundtrip_scope.py -q
17 passed

python -m pytest <18 个受影响主题文件> -q
134 passed

python -m pytest tests -q
1 failed, 2643 passed, 5 xfailed      # 唯一失败仍是那条已知环境失败
```

## 6. 不改的东西

- `db.py` 的 SCHEMA / `migrate()` 一行没动；`db_scope.py` 一行没动（逻辑放在 `db.py` 的写入口）。
- 备份格式 `VERSION` 保持 2（新增字段是可选增量，旧备份没有该字段照常还原）。
- 不动 `_clear` / `_protected_account_ids` / 历史表校验的既有行为；不为存量 owner=0 行做数据迁移（另立条目）。
