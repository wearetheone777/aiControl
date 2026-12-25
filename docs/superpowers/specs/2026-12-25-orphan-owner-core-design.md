# 设备级后台作业的无主行收口：积分 / 客户端同步 / 种子 / runner

日期：2026-12-25　基线：c23fdc5（dev）　分支：feat/orphan-owner-core-20251225

## 问题

multi 模式下 `OWNED_TABLES` 的行必须有 owner_id。上一批只读扫描列出 12 条「原生
`INSERT INTO <owned 表>` 且列清单没有 owner_id、全靠 `db_scope.rewrite` 补」的写路径；
在**没有作用域**的后台线程（`owner=None` → `_scope_active()` 为假 → rewrite 完全不激活）
里执行时，这些行直接落到表默认值 `owner_id=0`，任何用户都看不到，调度器却照常执行。

本批负责其中 7 处：

| # | 位置 | 表 |
|---|------|----|
| 1 | `services/credit_service.py:67` | balance_snapshots |
| 2 | `services/credit_service.py:88` | balance_samples |
| 3 | `services/credit_service.py:720` | point_expiries |
| 4 | `switcher/sync.py:418` | account_profiles |
| 5 | `seed.py:129` | accounts |
| 6 | `seed.py:138` | tasks |
| 7 | `services/runner.py:63` | point_ledgers |

## 实测：逐条定性（探针 tmp_probe_orphans.py，multi + 无作用域，每例独立 reset_data）

| # | 路径 | 触发场景 | 实测 owner_id=0 行 | 定性 | 处理 |
|---|------|----------|--------------------|------|------|
| 1 | `credit_service.snapshot` → `_upsert` | 签到 / 余额回读落当天快照；请求内与任务线程都会走 | **0 条** | 账号属主（已由 8a91e16 的 `_account_scope` 包住） | 不改写路径；加固「取不到归属时沿用当前作用域」并加防回归测试 |
| 2 | `credit_service.snapshot` → `_sample_upsert` | 同上（30 分钟桶采样） | **0 条** | 账号属主（同上） | 同上 |
| 3 | `credit_service.sync_package_expiries` | balance_sync 末尾逐包同步 WorkBuddy 到期 | **0 条** | 账号属主（同上） | 同上 |
| 4 | `switcher.sync.bind_account` | 切号 / 自动切号建档（自动切号线程无作用域） | **1 行 account_profiles** | 账号属主 | 改：写阶段绑账号作用域 |
| 5 | `seed.seed` → accounts | 首次启动、库里没有任何账号（`SAMPLES` 现为 `[]`，实际零写入） | 0 条（路径为死路） | 出厂示例账号：给第一个管理员（multi 无管理员则不写） | 改：显式写 owner_id，multi 无管理员时跳过 |
| 6 | `seed.seed` → tasks | 同上，写出厂「每日全平台签到」「午间补跑 + 过期检查」 | **2 行 tasks** | 出厂默认任务：给第一个管理员 | 改：显式写 owner_id，multi 无管理员时跳过 |
| 7 | `runner._save` → `_LEDGER_SQL` / `db.insert` | 任务调度与手动执行动作后落流水 / 动作记录 | **point_ledgers 2 行、action_records 1 行、point_expiries 1 行** | 账号属主 | 改：写阶段绑账号作用域 |
| 附加 | `credit_service.apply_expiry_rules`（`db.insert point_expiries`，原清单未列） | 积分同步内嵌步骤 + 待办 / 日报前置；`sync_expiries` 内部有作用域，但直接调用（runner 的 `_save` 尾部、qwen 等）没有 | **1 行 point_expiries** | 账号属主 | 改：逐账号绑作用域（与本批同口径） |

结论：**7 处里 3 处（credit_service 67/88/720）在 c23fdc5 上已经不落 0**，扫描只看了列清单、
没看外层作用域。真正的洞是 4（bind_account）、5/6（seed）、7（runner），外加同文件里
`apply_expiry_rules` 的 `db.insert`。

## 归属口径

- **账号属主优先**：写子表前按 `accounts.owner_id` 绑作用域（`checkin_service.account_write_scope`
  同一口径），不跟随操作人（管理员代操作也不该把别人的行写到自己名下）。
- **取不到归属时沿用当前作用域**，不切 `None`/`0`：否则「用户本人触发」的写会退回 0。
  账号存在但 `owner_id=0`（老库里的全局账号）仍按 0 写——那是它真实的归属。
- **写放大**：每条路径仍是「一次事件一次写」，不给每个用户各写一份。绑作用域不增加写语句，
  只有 `bind_account` 因为只拿到 account_id 会多 1 条 `SELECT owner_id`。

## seed 的定性（本批最需要说清的一条）

`seed()` 只有「库里一条账号都没有」时才跑，写的是出厂示例账号 / 两个默认任务 / 一张演示抽奖。

- `accounts`、`tasks` 都在 `OWNED_TABLES` 里：它们是**用户可管理的实体**，不是设备配置。
  multi 下落 0 的结果是「谁都看不见，但调度器每天照跑」——所以它不是全局数据，是
  **给第一个管理员造的默认数据**。
- 因此 multi 下归属 = 第一个启用的管理员（`users.role='admin'` 里 id 最小的）；**还没有管理员
  就整块跳过**，等管理员建好、库里仍无账号时下一次启动再补。single 模式仍是 0（唯一归属），
  行为零变化。
- `lotteries` 已移出 `OWNED_TABLES`，是真正的全局配置，保持全局写入（`ensure_platform_lotteries`、
  演示抽奖都写在 0 上，这对所有用户一致）。

## 不做什么

- 不动 `db.py` / `db_scope.py`：机制已经够用（`owner_scope(owner, write_owner=owner)` 对原生
  INSERT 也生效），问题只在调用方没绑作用域。
- 不动 `checkin_service.py` / `qwen_tasks.py` 里剩下的 5 条同类路径（另一批负责）。
- 不迁移存量 `owner_id=0` 行：本批只保证不再新增。存量回填建议写进 `db.migrate()`，
  但那是 db.py 范围，留给后续批次（见汇报「待登记条目」）。
- 不做写放大：没有一处改成「按用户扇出」。

## 验收

1. 三个新测试文件先红后绿（bind_account / seed×2 / runner / apply_expiry_rules / scope 兜底）。
2. 综合守门：初始化 + 积分同步 + 客户端同步 + runner 跑完 `orphan_total()==0`。
3. 改前 / 改后同数据同账号跑一遍典型周期，写入语句条数对比（见 plan 的「写入量」）。
4. 全量 pytest 绿（仅 `test_deploy_template::test_install_script_syntax_and_wiring` 为已知环境失败）。
