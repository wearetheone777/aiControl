# 签到与千问链路无主行收口（owner 归属逐条定性 + 修复）

日期：2026-12-25　分支：`feat/orphan-owner-checkin-20251225`　基线：c23fdc5

## 1. 背景与口径

上一批只读扫描列出 12 条「原生 `INSERT INTO <owned 表>` 且列清单不含 `owner_id`」的写路径。这类语句的
归属完全依赖 `db_scope.rewrite` 在**作用域激活时**补列；调度线程与 `ThreadPoolExecutor` 工作线程没有
owner 作用域，写入即落 `owner_id=0`。本批只处理其中落在 `checkin_service.py`（40 / 469 / 633 / 789）
与 `qwen_tasks.py`（40）的 5 处。

既定口径（`fddbbfc` 同源）：设备级后台作业不再「无作用域 → 落 0」，改为**逐账号绑定属主**——
`checkin_service.account_write_scope(account)` 在 multi 下按账号 `owner_id` 绑定
`db.owner_scope(owner, write_owner=owner)`，取不到归属时**沿用当前作用域**而不是切 None。
性能红线：不得把「一条无主行」换成「按每个用户各写一份」的写放大。

## 2. 实测取证（探针，未改代码前）

探针在 multi 模式、`DRY_RUN=0`、工作线程（无 owner 作用域）下调用各条真实代码路径，读回 `owner_id`；
账号属主 = 2（bob），管理员 = 1。

| 探针 | 触发路径 | 结果 |
|---|---|---|
| A | `run_checkin` → `_LEDGER_SQL`（340/345/348） | 无 0 行，流水归 2 ✅ |
| B | `sync_claim_record` → `INSERT INTO checkin_records`(633) + `_LEDGER_SQL`(641/645) | 无 0 行，记录与流水归 2 ✅ |
| C | `register_expiry` → `INSERT INTO point_expiries`(469)，无作用域 | `point_expiries` owner_id=**0** ❌ |
| D | `run_lottery` → `_LEDGER_SQL`(786) + `INSERT INTO lottery_records`(789)，调度线程 | `point_ledgers`、`lottery_records` owner_id=**0** ❌ |
| D2 | 同上，管理员作用域 `owner=None, write_owner=1` | 无 0 行，但 `lottery_records`=1、新流水=1，**记在管理员名下** ❌ |
| E | `qwen_tasks._write_ledger` → `_LEDGER_SQL`(40)，无作用域 | 无 0 行，流水归 2 ✅ |
| E2 | `qwen_tasks.save_record`，无作用域 | 无 0 行，记录归 2 ✅ |

## 3. 逐条定性

| # | 位置 | 表 | 触发场景 | 现状判定 | 正确归属 |
|---|---|---|---|---|---|
| 1 | checkin_service.py:40 `_LEDGER_SQL`（用点 340/345/348） | point_ledgers | `run_checkin` 签到记账 | 已由 `run_checkin` 的 `account_write_scope` 覆盖 | 账号属主 ✅ |
| 2 | checkin_service.py:633 + 40（用点 641/645） | checkin_records / point_ledgers | `sync_claim_record`（xhx 任务路径） | 已由 `sync_claim_record` 的 `account_write_scope` 覆盖 | 账号属主 ✅ |
| 3 | checkin_service.py:469 | point_expiries | `register_expiry` 的 4 个调用方；其中 `credit_service.py:873` 在 ThreadPoolExecutor 里 `db.tx()` + 无作用域 | **真实缺口** | 账号属主 🔧 |
| 4 | checkin_service.py:786/789 | point_ledgers / lottery_records | `run_lottery`：`runner.py:295`（调度线程）、`api/lottery.py:122`（管理员代操作） | **真实缺口** | 账号属主 🔧 |
| 5 | qwen_tasks.py:40 `_LEDGER_SQL`（用点 `_write_ledger`） | point_ledgers | `_reconcile_today` / `run_account` 任务完成记账 | 已由 `_write_ledger` 自绑作用域覆盖 | 账号属主 ✅ |

**没有任何一条属于设备级全局**：5 处写的都是「某个账号的签到记录 / 积分流水 / 到期条目 / 抽奖记录」，
天然属于账号主人。因此不保留任何全局口径，也不需要「一条只写一份 vs 扇出」的取舍——本来就是一个账号一份。

## 4. 修法

### 4.1 `register_expiry`（条目 3）

在函数体内自包含绑定作用域：

```python
owner = None
if config.AUTH_MODE == "multi":
    row = db.one("SELECT owner_id FROM accounts WHERE id = ?", (int(account_id),))
    owner = int(row["owner_id"] or 0) if row is not None else None
with account_write_scope(account_id):      # 取不到归属 → 沿用当前作用域，不切 None
    ...
```

为什么写在函数体内而不是调用方：`register_expiry` 的 4 个调用方里有 2 个（`credit_service.py:873`、
`runner.py:145`）**本批禁改**，把绑定下沉到函数内部才能一次性覆盖全部入口，且不依赖调用方记得包。

### 4.2 `run_lottery`（条目 4）

只把落库阶段 `with db.tx() as c:` 包进 `account_write_scope(a)`；读余额与适配器调用、扣分前置校验都在
作用域外（它们不写库，包进去只会扩大作用域而没有任何收益）：

```python
if not config.DRY_RUN:
    with account_write_scope(a):        # 抽奖流水/记录跟账号属主，不跟操作人也不落 0
        with db.tx() as c:
            ...
```

### 4.3 其余三处（条目 1 / 2 / 5）

**不改实现**，理由见 §2 探针 A/B/E：归属已由调用方（`run_checkin` / `sync_claim_record`）或
`_write_ledger` 自身的 `account_write_scope` 覆盖。本批只补回归测试锁死现状，防止后来者把调用方的
作用域摘掉而无人发现。`qwen_tasks._write_ledger` 加一行注释说明它自己负责归属。

## 5. 性能与可观测

- 改动只增加 contextvars 绑定（`owner_scope` set/reset），**不新增任何 SQL、不新增任何行**。
- 写入次数基线（3 个 doubao 账号 + 1 个千问账号，典型周期）：
  checkin=18、lottery=6、expiry=1、qwen=2、**合计 27**。改动后必须仍是 27；若上升即为写放大，必须说明。
- 不引入「按每个用户各写一份」：作用域绑定只决定**已有那一行**的 owner_id 取值，行数与归属逻辑无关。

## 6. 测试

| 文件 | 覆盖 | 预期 |
|---|---|---|
| `tests/test_orphan_owner_checkin_ledger.py` | 条目 3（`register_expiry` 无作用域）、条目 4（`run_lottery` 调度线程 / 管理员代操作）、条目 1/2 现状锁死、single 模式零回归 | 修前红、修后绿 |
| `tests/test_orphan_owner_qwen_ledger.py` | 条目 5（`_write_ledger` / `save_record` 现状锁死）+ **综合守门**：multi 下跑一遍签到 + 抽奖 + 到期登记 + 千问任务后 `orphan_total()==0` | 绿 |

守门口径沿用 `test_legacy_ownership_no_new_orphans.py` 的 `orphan_total()`（`OWNED_TABLES` 中
`owner_id=0` 计数，豁免 `settings` / `custom_platforms`），**不削弱**既有断言，只是把本批路径纳入覆盖。

## 7. 边界

- 不碰 `db.py` / `db_scope.py` / `credit_service.py` / `runner.py` / `seed.py` / `switcher/**` 等禁改模块。
- 剩余 7 条扫描路径（seed ×2、switcher/sync、credit_service ×3、runner:63）留给后续批次。
