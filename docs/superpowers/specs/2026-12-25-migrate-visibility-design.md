# 迁移结果可见性与单模式口径实测 —— 设计稿

- 日期：2026-12-25
- 分支 / 工作树：`feat/migrate-visibility-20251225` / `.worktrees/feat-migrate-visibility-20251225`（基于 dev `e766603`）
- 允许改动：`backend/app/db.py`（仅初始化返回值处理、日志与只读查询）、`backend/app/services/doctor.py`、三份文档、新增 `backend/tests/test_migrate_visibility_*.py`
- 明确不动：SCHEMA、`owner_scope`、`write_owner`、`_write_owner_insert`、`_backfill_owner_rows`、`_run_legacy_owner_backfill` 的合并规则；`gateway/**`、`frontend/**`、`services/**`（除 doctor.py）、`adapters/**`、`api/backup.py`、`seed.py`、`switcher/**`

## 1. 问题（已实测确认，本批不重做盘点）

1. `db.init_db()`（`backend/app/db.py:464`）写的是 `migrate()` 无返回值调用——`applied` 列表被直接丢弃。
   `_run_legacy_owner_backfill` 辛苦算出来的 `legacy_owner_backfill:skipped=N` 因此既进不了启动日志，也进不了 `doctor`。
   线上现状：single 模式、`users` 表 0 行、34 个账号 `owner_id` 全 0，四张归属表合计 561 行 `owner_id=0` 全部按 `no_owner` 跳过（233 `point_expiries` + 96 `balance_snapshots` + 226 `balance_samples` + 6 `account_profiles` = 561）。
   等于「悄悄跳过 561 行」没人知道。
2. 此前 multi 模式搭出过「用户视角到期 60 / 后台无作用域 160」的差额，用户担心线上也有。线上是 single，按设计读路径不加作用域，两侧应一致，但没人用真库实测过。

## 2. 目标

- `init_db()` 不再丢弃 `migrate()` 的返回值：迁移标记写进启动日志，并能在 `doctor` 里看到。
- `doctor` 只读：不执行迁移、不改库。
- 用只读方式在线上真库上把「面板/接口视角」与「后台无作用域」四项读数对一遍，给出结论。

## 3. 方案选择

### 方案 A：只在内存里记（`_LAST_MIGRATION`）

- 优点：零落盘、零新文件。
- 缺点：`python -m app.cli doctor` 与 `/api/doctor` 虽是同进程（CLI 的 `main()` 会先 `db.init_db()`，服务的 lifespan 也会），但**任何没有走过初始化链的只读调用**（诊断包导出脚本、`python -c "from app.services import doctor"`、将来别的入口）都读不到；重启后记录也没了。可见性只覆盖一部分场景。

### 方案 B：写进 `settings` 表

- 优点：跨进程可靠。
- 缺点：`settings` 是 OWNED 表，写 `owner_id=0` 行在 multi 下是全局键，等于引入一条新的归属口径；`doctor` 明明只要读，却要依赖一条启动期写入的库记录。与「只读检查」的定位冲突，且扩大改动面。

### 方案 C（选定）：内存 + 数据目录状态文件 + 只读重算兜底

1. `init_db()` 收下 `applied`，交给 `_publish_migration(applied)`：
   - 写模块级 `_LAST_MIGRATION`（本进程可读）；
   - 原子落盘 `DATA_DIR/migration-state.json`（tmp + `os.replace`，失败静默——数据目录只读也不拖垮启动）；
   - 启动日志：`runlog.info("db", ...)` 记一条汇总，出现 `legacy_owner_backfill:skipped=N` 时用 `runlog.warn`（该字符串进的就是用户在面板「运行日志」里看的 `logs/run.log`）。
2. `db.last_migration_state()`：内存优先，其次读状态文件；文件缺失 / JSON 坏 / 形状不对一律当「没有记录」，不抛异常。
3. `db.legacy_backfill_pending()`：**只读**重算四张表里仍 `owner_id=0` 的行数（按「账号已删 `no_account`」「账号仍无主 `no_owner`」分解）。这是 `doctor` 在没有启动记录时也能说出「还有 561 行待处理」的兜底，逻辑是纯 SELECT，不复用也不改动回填的写入路径。
4. `doctor._migration(checks)`：新增一项 `migration` 检查，显示「最近一次迁移（时间 + 实际补的标记）」与「当前库里还有多少行待归属」；有待归属行 → `warn`，提示 single 下这是预期（账号本身无主）、切 multi 前要先给账号定 `owner_id`；全清 → `ok`。

选 C 的理由：`doctor` 的两类入口（CLI 与 API）都能看到启动日志里同一份标记，跨进程 / 重启也不丢；状态文件只是「最近一次启动的记账」，真需要判断「现在还有多少行」时有只读重算兜底，不依赖任何写入。

## 4. 行为规格

- `init_db() -> list[str]`：返回 `migrate()` 的 `applied`（返回值从 `None` 改为列表，向后兼容：既有调用方都不接返回值）。
- 状态文件形如 `{"at": "2026-12-25T21:58:03", "applied": ["legacy_owner_backfill:skipped=561"]}`；`applied` 为空也照写（表示「本次启动没有需要补的」）。
- 日志只在 `applied` 非空时写（空迁移不刷启动日志）：0 项时打一行「applied=0」既是噪声，也会打乱运行日志里「服务启动」之后第一条业务记录的预期顺序（既有 `test_runlog::test_api_endpoints` 就按精确顺序断言）。
- 日志文案（可在 run.log 里 grep）：`迁移完成：applied=0 项` / `迁移完成：applied=2 项（accounts.tags、legacy_owner_backfill:skipped=561）`；出现 `legacy_owner_backfill:` 且含 `skipped=` 时用 WARNING 级别，并把「跳过原因」写清楚。
- `doctor` 的 `migration` 项：
  - 有标记：`最近一次迁移 2026-12-25T21:58:03：legacy_owner_backfill:skipped=561`
  - 无标记但有待归属行：`没有最近一次迁移记录；库里仍有 561 行 owner_id=0 待归属（point_expiries 233 / balance_snapshots 96 / balance_samples 226 / account_profiles 6）`
  - 两者都空：`ok` /「没有待归属的存量行」
- `doctor.run()` 全程不调用 `migrate()`（用 monkeypatch 断言）。

## 5. 测试策略（先红后绿）

新增 `backend/tests/test_migrate_visibility_state.py` 与 `backend/tests/test_migrate_visibility_doctor.py`（`AICTRL_DATA_DIR` 指向 `backend/tests/.testdata`，不设 `AICTRL_ALLOW_DATA_RESET`）：

1. 红：`init_db()` 后 `db.last_migration_state()` 里能看到 `legacy_owner_backfill:skipped=2`（改前：没有这个函数 / 拿不到）。
2. 红：启动日志（`aicontrol.run` 记录器）里出现同一字符串（改前：没有）。
3. 红：`doctor.run(include_host=False)` 的 `checks` 里有 `migration` 项且 message 含该标记（改前：没有该项）。
4. 绿后补护栏：状态文件回读、坏文件容错、`legacy_backfill_pending()` 读数、`doctor` 不触发 `migrate()`。

## 6. 单模式口径实测（只读，副本上跑）

方法：用 `sqlite3` 的 backup API 从 `mode=ro` 连接把线上库复制到 `backend/tests/.testdata-measure/aicontrol.db`，所有查询打在副本上；线上库零写入。
「面板视角」= 面板/接口实际调用的函数（`checkin_service.expiry_list`、`credit_service.balance_history` / `trend`、`account_profiles` 读路径）；
「后台无作用域」= 同一副本上的裸 SQL。

实测（账号 #33 / workbuddy，`owner_id=0`）：

| 读数 | 面板/接口视角 | 后台无作用域 | 结论 |
| --- | --- | --- | --- |
| 到期合计 | 3367（35 笔） | 3367（35 笔） | 一致 |
| 余额快照天数（30 天） | 4 | 4（全量 4） | 一致 |
| 采样点数（近 30 天） | 4 | 4 | 一致 |
| 客户端绑定 | uid `2d0e117c-…` / 1 个文件 / 2026-12-23T23:38:23 | 同上 | 一致 |

对照：把同一份数据临时按 multi + `owner_scope(1)` 读（只读），四项全变 0 / `None`；管理员无作用域视图与 single 完全一致。
→ **结论：single 线上不存在「面板 60 / 后台 160」那种差额**；差额只在 multi 的作用域读路径上出现（用户视角按 `owner_id` 过滤，后台扫描不加过滤），本批不动该路径。

全库口径：233 笔未过期到期行、合计 54622 分，全部 `owner_id=0`，与 561 行待归属口径吻合（233+96+226+6=561）。

## 7. 风险与边界

- 状态文件是新增落盘物，只写不读业务数据；写入失败（只读目录 / 磁盘满）静默，不影响启动。
- `doctor` 多一项检查，会改变 `summary` 计数与前端检查列表长度——前端按数组渲染，无硬编码数量。
- 迁移合并规则一行未改；`migrate()` 的返回值语义只从「丢弃」变成「交付」。
