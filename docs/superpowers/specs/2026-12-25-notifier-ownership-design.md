# 系统级通知归属口径修复（notifier ownership）设计稿

日期：2026-12-25　分支：feat/notifier-ownership-20251225（基于 2b6f54d）
范围：只改 `backend/app/services/notifier.py`；测试只新增 `backend/tests/test_notifier_ownership_*.py`；不改 `db.py`。

## 1. 背景（已确认根因，本批不重做盘点）

`owner_scope` 不激活（后台线程 / `owner_scope(None)` 的管理员读全部作用域）时，`notifier._insert` 的原生
`INSERT INTO notifications (...)` 不带 owner_id，落表默认值 0（`ae00c66` 之后 `write_owner` 已能接管，
但没人给 notifier 传）。结果：multi 模式下无任务归属的通知写成 `owner_id=0`，普通用户在
`GET /api/notify`（按自己 owner 过滤）里读不到；反过来的错配也存在——管理员在面板触发的事件会写进
管理员名下，即使被通知的账号属于别人。

## 2. 入口分类清单（探针实测，修复前）

探针场景：multi，admin_id=4、alice_id=5、bob_id=6；alice 账号 id=3，bob 账号 id=4；一个恒成功的假渠道。

| # | 入口 | 场景 | 现在写成谁 | 应有归属 |
|---|------|------|------------|----------|
| 1 | `emit(..., account_id=X)`：`credential_service._notify_renew_failures` → `cred_patrol_failed` | 凭据巡视后台作业，外层 `db.owner_scope(None)`（无 write_owner） | **owner=0**（用户读不到） | 账号 owner（alice=5） |
| 2 | `account_event` / `failed_event` / `check_credentials` | 管理员在面板触发、但目标是别人的账号（管理员作用域 write_owner=admin） | **owner=4（管理员）** | 账号 owner（alice=5） |
| 3 | 同上，任务内触发 | 任务执行线程 `owner_scope(task.owner_id)`，账号属于任务 owner | owner=5 ✔ | 账号 owner（alice=5，保持） |
| 4 | `emit(...)` 无 account_id：`quota_card` / `gateway_blocked` 等 | 后台线程、无任何作用域 | **owner=0**（所有用户都读不到） | multi 下按用户扇出（4/5/6 各一行） |
| 5 | `emit(...)` 无 account_id：面板「推送配额卡」/ 手动发日报 | 用户请求作用域（管理员 write_owner=admin） | owner=4 ✔ | 操作者本人（admin=4，保持） |
| 6 | `checkin_service.check_expiries` → `emit("expire_*")` | 管理员作用域，targets 混了两个用户的账号 | **owner=4 一行，payload 里同时含 alice / bob 的账号** | 按目标账号分组：alice 一行、bob 一行 |
| 7 | `retry_due` → `resend_failed` → `deliver(row_id=)` | 后台重发 | 只 UPDATE 既有行，owner 保持原值 ✔（探针里保持 0 是因为源行本来就是 0） | 必须保持原 owner，不得改动 |
| 8 | `Channel.deliver`：面板「测试发送」`_test` / `send_email` / `send_feishu` | 用户请求作用域 | 当前用户 ✔ | 当前用户（保持） |

结论：真正错的是 #1（后台无作用域落 0）、#2（管理员作用域吃掉别人账号的告警）、#4（系统广播落 0 谁都看不见）、#6（多账号混发全归操作者）。#3 / #5 / #7 / #8 现状正确，本批用测试锁住不回归。

## 3. 口径选择

按「明确接收用户 → 当前作用域 → 系统广播扇出」三级解析，写入归属：

1. **有明确接收用户（带 `account_id`）**：一律落**账号的 owner**，跨 owner 读账号归属（`owner_scope(None)` 内查一次），
   与当前所在作用域无关。理由：告警讲的是某个账号的凭据 / 签到 / 网关状态，只有账号主人能处理。
2. **无账号、但当前有作用域**（用户请求、任务、管理员自己操作）：落当前写入 owner（`db.write_owner()`，
   管理员是 `write_owner` 而不是读全部的 None）。理由：操作者点出来的东西归操作者，管理员点「推送配额卡」
   不该往所有用户渠道里灌一份。
3. **真正的系统级广播（无账号、无作用域）**：multi 下**按用户扇出**——每个启用用户一行，投递时切到该用户
   作用域，用他自己的渠道配置、事件开关与去重键；single 下保持原样（`owner_id=0`）。

为什么选扇出而不是「统一落 0 + 读取侧对所有人可见」：

- 读取侧在 `backend/app/api/notify.py`，本批范围只允许改 `notifier.py`；要让 owner=0 对所有用户可见必须改读取面，越界。
- 即使改了读取面，owner=0 行的 `payload` 是**操作者作用域下生成的汇总内容**（如管理员看到的全部账号过期清单），
  对普通用户可见就是跨用户信息泄露；扇出后每行内容就是该用户自己的。
- 渠道配置是 per-owner 的（`settings` 表按 owner 隔离）。0 行只能按「无作用域」的渠道配置投递，multi 下那就是
  没有主人的配置；扇出则每个用户用自己的 webhook / 邮箱，与日报（`report_if_due` 已经按 owner 循环）口径一致。

去重依旧是 per-owner：`emit` 里「认领 + 插 pending」的事务放进该 owner 的作用域，`dedup_key` 相同的广播
在每个人名下各记一次，互不干扰。

## 4. 与「过期预警混多账号」的差别

过期预警的一条消息里可能装多个账号（targets 里每项都带 `account_id`）。这类按目标账号分组：每个 owner 拿到
只含自己账号的一条消息（标题里的「N 项」跟着变），不再把别人的 alias / 积分写进你的通知。实现上由
`expire_message()` 把 `targets` 挂进消息体，`emit` 见到 `expire_*` 且带 targets 时分组，其它事件不受影响。

## 5. 实现（只动 notifier.py）

新增 3 个模块内辅助：

- `_account_owner(account_id)`：multi 下跨作用域读 `accounts.owner_id`，取不到返回 None。
- `_all_owners()`：跨作用域读 `users`（`disabled = 0`）的 owner 列表，供扇出使用。
- `_write_owners(account_id)`：返回本次要投递的作用域列表（`[None]` 表示单用户 / 无作用域）。

`emit()` 拆成两层：外层算出 `[(owner, msg)]` 投递计划并逐个在 `db.owner_scope(owner)` 里执行，内层
`_emit_one()` 保留原来的「事件开关 → 去重认领 → 插 pending → 各渠道 deliver」逻辑与返回值形状。
聚合返回值仍是 `{"status", "sent", "channels"}`（多 owner 时 status 按 sent > failed > skipped > deduped > disabled
优先，channels 合并），另加 `"owners"` 便于排查；`device.notify`（安卓系统通知）整条消息只发一次，不随扇出重复。

`resend_failed` / `retry_due` 不动：既有行只 `db.update` 状态字段，owner 不可能被改写；本批只补测试锁住。

## 6. 兼容与边界

- single 模式：`_write_owners` 直接返回 `[None]`，与修复前逐字节相同（owner_id=0、无扇出）。
- 已存在的 owner=0 历史行：不迁移（本批不改 db.py、不做数据迁移），只是新行不再落 0；重试它们仍按 0 作用域处理。
- 账号本身 `owner_id=0`（无主账号）：按账号 owner=0 投递（仅管理员可见），不猜主人。
- 管理员作用域触发的过期检查：会按目标账号拆成多行；`check_expiries` 的返回结构不变。

## 7. 验证

- 新测试 `test_notifier_ownership_write.py`：入口矩阵 6 条（后台账号事件、管理员跨 owner、任务内正确、系统广播扇出、
  管理员广播归自己、过期预警拆分 + 单用户模式不变）。
- 新测试 `test_notifier_ownership_isolation.py`：A 读不到 B（API 层）、A 看得到自己的、管理员读全部；
  重试不改 owner；系统行重试仍为 0 且用户读不到。
- 全量 `python -m pytest tests -q`（工作树内，`AICTRL_DATA_DIR=backend/tests/.testdata`），已知环境失败
  `test_deploy_template::test_install_script_syntax_and_wiring` 单独排除即可。
