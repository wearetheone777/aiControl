# 「未知值 / 缺失值被当成 0」全库审计（2026-12-28）

口径：**未知不得当 0**。以下三种情况都算未知，读出来必须是 `None`（CSV 空串 / JSON null）：

1. 平台接口没在响应里返回该字段；
2. 我们自己的余额 / 明细接口没取到；
3. 库里只有旧版本写的**占位 0**（`detail.points_after_known=false`，或 `balance_snapshots.source='reported'` 且值为 0）。

反向同样成立：**平台确实报了 0 就保留 0**，不能被“未知化”顺手改掉。

范围：`backend/app/**`（`or 0` / `else 0` / `int(x or 0)` / `get(..., 0)` / `points_after`·`delta`·`balance` 相关写法）。
本批不改前端、不改 `backend/app/switcher/**`、不改成功/失败判定规则、不改表结构、不改对外字段名。

---

## 一、真缺陷（4 处，已修 + 回归用例）

| # | 位置 | 场景 | 修前行为 | 修后行为 |
|---|------|------|----------|----------|
| D1 | `services/checkin_service.py:1334`（`account_overview`） | 账号详情「当前余额」：没有流水时直接取当天记录的 `points_after`（未知时是占位 0），也不看余额快照 | 15,470 → 显示 **0**；有快照也不用（`balance_source` 已可能声称 `snapshot`，值却不是快照） | 有流水仍按流水（保持抽奖 / 消耗后「跟随最新流水」的原语义）；无流水先取快照；再没有就按 `points_after_of` 判定，未知返回 `None` |
| D2 | `services/credit_service.py:184`（`codearts_points_detail`） | 平台余额接口 `result=ok` 但没给 `points` | 积分中心/账号详情显示 **0 分**（`ok=true` 让它看起来像真值） | `points=None` + 新增 `points_known=false`；真 0 仍为 0 且 `points_known=true` |
| D3 | `services/export_service.py:105`（`checkins_csv`，`/api/checkins/export/csv`） | 旧 CSV 导出直接写列值 | 未知余额导出成 **`0`**（新导出 `data_export` 早已改为空串，旧路径漏了） | 复用看板 `_points_after_of` → 未知导出为空串 |
| D4 | `services/credit_service.py:551`（`daily_audit`） | 每日账目自检：当天 `reported=0` 占位快照 | 当成「今天余额真的是 0」→ `platform_delta = -15,470` 假暴跌、报成账目不平 | 前一日有真值且当天流水无任何变动 → 按未知（`unknown_balance`）；有流水变动的真 0 仍按 0 判 |

D4 说明：昨日侧的同源缺陷早前已修（回落最后一个正向采样），当天侧漏了，本批对称补上。

回归用例：`backend/tests/test_unknown_zero_audit.py`（8 条，修前 5 红 1 绿 → 修后 8 绿）。
契约用例：`backend/tests/test_unknown_zero_contract.py`（9 条，覆盖四个入口）。

---

## 二、无害哨兵（只在计数 / 分页 / 端口 / 时间戳 / 循环累加里用，不影响落库与判定）

| 位置 | 用法 |
|------|------|
| `config.py:63`、`server.py:27`、`api/gateway.py:365` | `LISTEN_PORT = int(...)`：端口缺省 0 = 交给系统选 |
| `api/auth.py:99`、`api/actions.py:84`、`api/lottery.py:87`、`services/auth.py:363`、`services/credit_service.py:45,1040`、`services/gateway/pool.py:750` | owner_id / write_owner：0 是「无属主」，有专门作用域守卫 |
| `api/browser.py:38`、`channels/clients.py:105`、`channels/gui.py:200,212`、`channels/keys.py:397` | 查询参数 / 端口 / 窗口句柄 / 内存区地址 |
| `db.py:1332,1340`、`services/credit_service.py:107`、`services/notifier.py:311` | `rowcount` 计数 |
| `serialize.py:119`、`services/credential_watch.py:626,988`、`services/notifier.py:224,257` | `retry_count` / `renew_fail_count`：列缺省即真 0 次 |
| `api/gateway.py:60,61,123,259,269`、`services/gateway/usage.py:332` | 限额 / days / offset：0 是「不限」或「从头」 |
| `api/dashboard.py:25,34`、`services/credit_service.py:206,291-295,352-353,651-652` | 聚合 `SUM` + 空桶补 0：没有流水的那天进出确实是 0，另有 `observed` / `count` 标志 |
| `services/gateway/usage.py:41,52,82-263` | token / 耗时 / 调用次数 |
| `services/gateway/pool.py:447,456,579,604,794-802,879` | inflight / round 计数 |
| `services/task_visualization.py:113-313` | 任务进度、done/failed/total 计数 |
| `services/action_preview.py:44-88` | 预估积分 / 预估写请求 |
| `services/backup_service.py:228-308,1339`、`services/backup_policy.py:196-236` | 备份文件数 / 体积 / 各类计数 |
| `services/multi_switch_preflight.py:90,308`、`services/doctor.py:535-721`、`services/health.py:24` | 巡检各类计数 |
| `services/task_service.py:196,385,892-925`、`services/runlog.py:363`、`api/checkins.py:153`、`api/accounts.py:368-673` | 运行日志文案、成功数、分组计数 |
| `services/audit_items.py:114,233` | 去重三要素键 / 变更计数 |
| `services/checkin_board.py:113-115` | 最近 7 天日期条：当天没记录 → 0 条 / 0 分（另有 `has_record` 表达「没跑」） |
| `services/checkin_board.py:198-199` | 读记录原始列后立刻交给 `_points_after_of` 判定，最终值不是 0 |
| `services/xhx_tasks.py:280,326`、`services/qwen_tasks.py:239-263` | `gained = ... if result == "ok" else 0`：失败不计收益，是判定语义 |
| `services/runner.py:90,130,325,354,407` | 结果汇总累加 |
| `adapters/*` 的 `(p.get("left") or 0) > 0`、`sort(key=...)`、`expires_at` | 空包过滤、排序键、时间戳缺省 |

---

## 三、存疑（需口径确认，本批未改，列出来钉住）

| 位置 | 疑点 | 建议 |
|------|------|------|
| `services/checkin_service.py:611`（`ledger_after = points_after if ... else local_before + gained`） | 未知余额时流水 `balance_after` 写的是**本地累计**，列名已写「变动后余额(本地流水累计)」 | 已标口径，保留；前端不要把这一列当平台余额（本批不动前端） |
| `services/checkin_service.py:58`（`last_known_points`） | 无流水时返回 `(False, 0)`：第二项是哨兵，靠第一项区分 | 建议长期改成返回 `None`；本批已让唯一读它的 `account_overview` 先看 bool |
| `services/checkin_service.py:1337-1338` | `today_gained` 无记录写 0（`data_export` 同字段写 None） | 两处口径拉齐（同时有 `today_result=None` 可判「没跑」） |
| `services/export_service.py:132` | 「今日到期积分」`expiry_map.get(id, 0)`（`data_export` 是 None） | 统一为未知 → 空 |
| `services/credit_service.py:192-195` | CodeArts `total/used/expiring` 未知写 0 | 看平台返包是否总有这几个字段；有则无害 |
| `services/credit_service.py:249-255`（`trend`） | 全未知的日子合计 `balance=0` + `observed=false`，`current=None` | 前端只画 `balance` 会看成 0；建议按 `observed` 断线 |
| `adapters/generic.py:442-447`、`adapters/base.py:187`、`adapters/client.py:431`、`adapters/doubao.py:334`、`adapters/doubao_browser.py:376,408` | 解析失败 / 没解析到 → `points_after=0` | 建议改 `None`（契约里 0 与未知必须分开），需逐平台核对存量用例 |
| `adapters/codearts.py:469` | `"used": ... if stats["used"] is not None else 0` | 未知 used → 0；建议 None |
| `adapters/workbuddy.py:1508-1520`、`adapters/minimax.py:486-488`、`adapters/officeace.py:332-444`、`adapters/session_quota.py:1036-1097` | 额度明细字段未知写 `0.0` | 只影响「额度 / 到期」展示，不影响签到判定；按平台返包逐个定 |
| `services/credit_service.py:551-552` | `float(led_row["net"] if led_row is not None else 0 or 0)` 括号歧义（实际按 `else (0 or 0)`） | 行为正确但难读，建议加括号 |
| `services/task_visualization.py:46,252`、`services/growth_center.py:71` | `points = int(x or 0)`（只有 done 才算分） | 语义正确，保持 |

---

## 四、既有断言的改动（1 处，理由如下）

`backend/tests/test_api.py:113` `test_account_crud`：`assert a["points_after"] == 0` → `is None`。

该断言锁定的是**旧占位口径**：刚建好、没有流水 / 没有快照 / 没有签到记录的账号，`points_after` 被写成 0。
按「未知不得当 0」，这里应当给 `None`（看板早就是这么给的：`_item` 对没有记录的账号已返回 `None`）。
本批没有为此改写任何成功 / 失败判定，只是把「新建账号的当前余额」从占位 0 改成未知。

反向保护：`test_lottery_flow`（抽奖扣 5 分后账号详情必须显示 107 而不是签到快照的 112）原样通过——
有流水时仍以流水为准，说明 D1 没有把既有语义改掉。

## 五、验证方式

- 先红：`tests/test_unknown_zero_audit.py` 修前 **5 failed / 1 passed**（D1 两条、D2 两条、D3 一条、D4 一条）。
- 后绿：修后 **8 passed**。
- 契约：`tests/test_unknown_zero_contract.py` **9 passed**，四个入口（签到结果 / 余额快照 / 账目流水 / 导出）各有一条「未知不为 0」+ 一条「真 0 仍是 0」。
- 反向验证：把 D2 改回 `int(raw_points or 0)` → 契约用例 `test_entry_balance_snapshot_unknown_is_not_zero` 立刻变红（`assert 0 is None`），恢复后复绿。
- 数据目录：worktree 内的 `backend/tests/.testdata`（隔离，不碰生产库、不真实调平台接口）。
- 全量回归：`python -m pytest tests -q` → **3413 passed, 1 skipped, 5 xfailed**（分块跑，全部退出码 0）。
