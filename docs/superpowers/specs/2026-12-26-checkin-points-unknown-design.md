# 签到积分「未知」口径设计（2026-12-26）

## 背景（用户报的真实缺陷）

签到看板上两个 MiniMax 账号显示：

| 账号 | 本次得分 | 积分变化 | 状态消息 |
| --- | --- | --- | --- |
| #48 157minimaxcode | +400 | `15,470 → 0`，红色 `-15,470` | 签到成功 +400 积分 |
| #38 MiniMax176273 | +400 | `5,841 → 0`，红色 `-5,841` | 签到成功 +400 积分 |

真实情况是 #48 `15,470 → 15,869.83`、#38 `5,841 → 6,240.56`（都是 +400）。同一个看板上
qwenwork 两行显示 `538 → 0`（状态「无活动」）。

## 根因（证据）

1. **适配器**：MiniMax 的签到响应 `POST /minimax-cloud/api/v1/signin/claim` 只给
   `{claim_id, claim_result, day_no, points}`，**没有签到后余额字段**；`MiniMaxAdapter._checkin`
   因此只设 `gained_points=points`，不设 `points_after`。
2. **契约**：`AdapterResult.points_after: int = 0`（默认 0）——「平台没给」和「真的是 0」是同一个值。
3. **回归点**：提交 `09df140`（2026-12-24 23:29）把
   `points_after = res.points_after or points_before + gained` 改成
   `res.points_after if res.points_after is not None else points_before + gained`。
   改前 `0 or X` 会回落到 X；改后默认值 0 被当真值使用 → `points_after=0` 落库。
   12-25、12-26 两天的 minimax 行全部变成 `before>0, after=0`；12-24 及更早的行正常。
4. **接口**：`services/checkin_board._item` 用 `int(rec["points_after"] or 0)` 把 NULL/0 归一成 0，
   `delta = after - before` 直接算出 -15470。数据库 `checkin_records.points_after` 是
   `INTEGER NOT NULL DEFAULT 0`，本来也存不下 NULL。
5. **前端**：`frontend/dist/js/pages/checkins.js` 的 `ckFacts` 用 `Number(x.delta) || 0` 与
   `ckN(x.points_after)` 渲染，null/0 一律显示成 `0`，负数标红。delta 是后端算的。

线上库副本（只读备份）实测 8 条脏行：minimax 4 条（12-25、12-26 各 2 条，result=ok，gained>0）、
qwenwork 4 条（result=unsupported，gained=0）。

**同类平台清单**（签到响应里不带余额、`_checkin` 也不回填 `points_after`）：
minimax、qwenwork（无签到接口，返回 unsupported）、modelscope、mirasim、catpaw，以及
session_quota / client 系适配器里没有走 `_with_balance` 的实现。
其中已在线下库留下 `after=0` 脏行的只有 minimax 与 qwenwork；其它平台要么签到响应自带余额、
要么当天没签到（12-26 实跑里 officeace/codearts/workbuddy/trae/qoder/loomy/doubao/badazi/xhx 全部 0 条脏行）。

## 设计原则

**「没拿到」与「真的是 0」必须在契约层分开**，一路传到前端。

### 1. 契约（`adapters/base.py`）

```python
points_after: int | None = None   # None = 平台没给、也取不到，不是 0
```

未知是默认值：适配器只在真的知道余额时才写数字。所有既有读取点（`or 0`、`is not None`、
`try: int(...)`）都已 None 安全，逐处审计过。

### 2. 取数优先级（`services/checkin_service._run_checkin`）

1. 签到响应里的余额（`res.points_after`）→ 口径 `reported`；
2. 缺：调用该平台自己的实时余额接口（`adapter.balance()`，就是 `/api/accounts/{id}/points`
   背后的同一实现）→ 口径 `balance_api`，顺带更新到期条目；
3. `already`：本次没有成功的写请求，余额没变，用同一次运行里签到前读到的平台余额 →
   口径 `unchanged`（不额外发请求）；
4. 仍取不到 → **未知**，不猜。

`points_after` 为 None 时不写 0 冒充：`checkin_records.points_after` 因 NOT NULL 仍写 0，
但 `detail_json` 里记 `points_after_known=false`、`points_after_basis="unknown"` 与
`points_unknown_reason`。**不改表结构、不做迁移、不回填线上库。**

### 3. 非 ok/already 的结果（无活动、失败、冷却…）

这些结果说明本次没有成功的写请求，余额不会变 → `points_after = points_before`，
口径 `unchanged`。qwenwork 的 `538 → 0` 因此变成 `538 → 538 ±0`。

### 4. 读取时解释老记录（`services/checkin_service.points_after_of`）

看板与接口统一用这个函数，只读解释、不改库：

- detail 里有 `points_after_known`：按它判定；
- 没有（老记录）：`after == 0 and before > 0` 且 result 是 ok/already → 判定为**未知**；
  其它 result → 判定为「余额未变」，用 before 显示；
- `before == 0`（真 0 余额）或 after 非 0 → 原样保留。

`delta` 只在 after 已知时计算；未知时 `delta = None`。

### 5. 接口（`/api/checkins/daily`）

`items[]` 增加（纯加法，既有字段形状不变）：

- `points_after`: `int | null`（未知为 null）
- `delta`: `int | null`
- `points_after_basis`: `reported | balance_api | unchanged | unknown | ""`
- `points_known`: bool
- `points_note`: 未知时的原因文案（空串表示已知）

### 6. 前端（`frontend/dist/js/pages/checkins.js`）

- null 渲染成 `—`（`ckPts`），不再用 `Number(x) || 0`；
- delta 为 null 显示 `—`，不加红；
- 未知行加一个 muted chip「未知」+ `title` 写 `points_note`；
- 未知行给一个「刷新余额」按钮，走现成接口
  `POST /api/accounts/{id}/actions/run {action: "balance_sync"}`（只读余额 + 校准账本流水，
  不改写签到记录），跑完重载看板。

### 7. 账本

流水 `balance_after` 必须是个数：未知时用 `local_before + gained`（本地累计口径，与既有
「变动后余额(本地流水累计)」一致）。未知时**不写余额快照**，避免趋势图里多一个假的 0。

## 不做（明确出界）

- 不回填历史 `points_after`、不改线上库、不改 `/api/checkins`（`checkin_json`）既有字段形状；
- 不改 `checkin_records` 表结构；
- 不为「未知」编造具体数字，不用 `gained_points` 冒充余额变化。

## 线上库副本回放证据（2026-12-26）

副本：`sqlite3` 只读 backup 出来的 `aicontrol.db`（源库 `backend/data/aicontrol.db`，全程未写线上库）。

原始库值（`checkin_records`）：

| id | account | date | result | gained | points_before | points_after | channel |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 139 | #38 minimax | 2026-12-26 | ok | 400 | 5,841 | **0** | http |
| 140 | #48 minimax | 2026-12-26 | ok | 400 | 15,470 | **0** | http |
| 109 | #38 minimax | 2026-12-25 | ok | 1000 | 9,383 | **0** | http |
| 116 | #48 minimax | 2026-12-25 | ok | 1000 | 14,470 | **0** | http |
| 149 | #39 qwenwork | 2026-12-26 | unsupported | 0 | 538 | **0** | http |
| 150 | #46 qwenwork | 2026-12-26 | unsupported | 0 | 522 | **0** | http |

`points_before` 是当天签到前 `adapter.balance()` 读到的平台真实余额，所以「平台不返回签到后余额」是唯一的解释。

前端 `ckFacts` 渲染文本（真实 dist + 真实数据）：

- 修前 #48：`积分变化 15,470 → 0  -15,470`
- 修后 #48：`积分变化 15,470 → —  —  未知  刷新余额`
- 修前 #38：`积分变化 5,841 → 0  -5,841`
- 修后 #38：`积分变化 5,841 → —  —  未知  刷新余额`

## 次生残留（未改线上库，给出方案）

同一批缺陷把当天余额快照也写成了 0（`source=reported`），趋势图会把今天画成掉到 0：

```
balance_samples   id=236 account=38 ts=2026-12-26T00:32:33 balance=0 source=reported
balance_samples   id=237 account=48 ts=2026-12-26T00:32:35 balance=0 source=reported
balance_snapshots id=139 account=38 day=2026-12-26 balance=0 source=reported
balance_snapshots id=140 account=48 day=2026-12-26 balance=0 source=reported
```

本次**不回填**（不改线上库）。写入侧已修：未知时不再写快照，以后不会新增这类假 0。

若之后要回填，建议方案（需用户批准后另行执行，先备份）：

```
UPDATE checkin_records SET points_after=15870 WHERE id=140;   -- #48 真实 15,869.83
UPDATE checkin_records SET points_after=6241  WHERE id=139;   -- #38 真实 6,240.56
UPDATE balance_snapshots SET balance=15870 WHERE id=140;
UPDATE balance_snapshots SET balance=6241  WHERE id=139;
UPDATE balance_samples SET balance=15870 WHERE id=237;
UPDATE balance_samples SET balance=6241  WHERE id=236;
```

影响面：4 个账号（#38/#48 三条记录 + #39/#46 的 unsupported 行）与两张余额表各 2 行；只影响这两天的签到看板与趋势图，
不动 `point_ledgers`（流水里的 `balance_after` 已经是正确的本地累计）。
