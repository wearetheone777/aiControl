# 商汤豌豆荚「客户端领取迟到到账」在设计上如何体现改动（2026-12-26）

## 现象

账号 #41（xiaohuanxiong，桌面客户端）2026-12-26 的 `checkin_records`（id=163）写的是
`result=already / gained_points=0 / points_before=11302 / points_after=11302 / channel=http`，
而平台余额当天确实从 11002 涨到 11302（+300，就是每日积分）。面板因此显示「已签、+0」。

## 库内可还原的痕迹（只读取证）

| 证据 | 值 |
|---|---|
| `balance_samples` #41 | `2026-12-26T00:35:10` → 11002；`2026-12-26T01:09:37` → 11302（source=reported） |
| `balance_snapshots` #41 2026-12-26 | 11302 |
| `point_ledgers` id=215 | `ts=01:09:37 change=+300 balance_after=11302 reason=adjust ref=adjust:41:2026-12-26:163:3` |
| `point_ledgers` id=210 | `ts=00:35:10 change=-1289 balance_after=11002 reason=adjust ref=adjust:41:2026-12-26:163:1` |
| `checkin_records` id=163 | `attempts=3`、`started_at=00:35:09`、`finished_at=01:09:37` |

注意：`xhx_task_records` id=25 的 `points=300` 是「今日每日积分额度」而不是本次到账量
（`_daily_points_view` 对 already 返回 quota），不能当到账证据用。

## 根因

1. 客户端点「领取积分」后，`xhx_desktop._claim_daily_points_on` 只在 `CLAIM_TIMEOUT`（90 秒）内轮询
   `adapter.daily_state()`；平台把这次发放反映到 `daily_point_claim.status` 比 90 秒慢，于是回
   `claim_timeout`（TRANSIENT），被当成失败（`retry_after=900`），**而且没有留下任何「我们点过、
   基线余额是多少」的痕迹**。
2. 同一天下一次重跑时平台已经是 `claimed`，`_run_checkin` 因此拿到 `result=already`：
   `gained=0`，并且 `points_after` 走 `unchanged` 分支直接等于本次 `points_before`（已经是到账后的
   11302）。于是 `points_before == points_after == 11302`，+300 在记录里消失；
   与本地流水（11002）的差额被记成 `adjust`（余额校准）而不是 `signin`。

即：**到账是我们自己触发、时间点确定、金额确定，但确认窗口错过之后没有任何地方把这份证据
带回来**，下一次重跑反而把基线抬到了到账之后。

## 口径（与 #43 那条一致）

`ok / gained_points=本次到账 / points_before=点领取之前那次读数 / points_after=平台回读 /
channel=cdp / detail.source=platform_client`，并在 `detail.desktop_late_credit` 里写清
`baseline_points / points / gained / claim_at / claim_code / settled_at`。

## 改动

1. `_xhx_desktop_claim(adapter, res, points_before=...)` 每次经客户端领取都往 detail 写
   `desktop_claim = {at, baseline_points, quota, code, confirmed}`——无论成功还是超时。
   这一块随当天那条 `checkin_records.detail_json` 落库，供下一次重跑读取。
2. `_run_checkin` 在平台回 `already` 且平台余额可读时调用 `_settle_late_credit`：
   若当天记录里有 `desktop_claim` 基线（或旧记录的 `desktop` 瞬时失败码 + 该记录的
   `points_before`），且 `reported - baseline` 落在 `(0, quota]` 内，则把这次 already 还原成
   `ok`+`gained=delta`，`points_before` 回退到基线，通道 cdp；后续通用记账自然写
   `signin:{account}:{day}`，不再产生 `adjust` 双记。
   上界用 quota（每日额度，默认 300）挡住「期间自己买了积分 / 别处到账」的误判。
3. `backfill_late_credit(account_id, day, points, baseline, apply=False)`：历史那条的补记。
   只认「记录是 already/failed + 当天 balance_samples 同时出现过 baseline 与 baseline+points」
   这一种证据组合；幂等靠 detail 里的 `late_credit_backfill` 与 `signin:{account}:{day}` 唯一引用。
   顺带把那条与本次到账完全对应的 `adjust` 行改口径为 `signin`（change / balance_after 都不变，
   流水链与合计不变），否则 `credit_service.hourly` 的 `signin_gained` 会漏掉这 300。
   CLI：`python tools/backfill_late_credit.py`（默认 dry-run，`--apply` 才写）。

## 不做什么

- 不改确认窗口时长（拉长只是把问题推后），不改 already 对其它平台的语义。
- 不批量改写其它 already 记录：补记必须显式给账号 / 日期 / 金额 / 基线，且要过证据校验。

## 其它平台同类风险（查证结论）

`already` 分支是平台无关的，但「我们自己触发的写请求迟到到账」目前只有商汤桌面客户端这一条
（`desktop_claim` / `claim_timeout`）。其余适配器的 `already` 都对应「平台本来就说今天已到账」，
`gained=0` 是对的；它们的余额差额本来就走 `adjust`（余额校准），语义正确。
