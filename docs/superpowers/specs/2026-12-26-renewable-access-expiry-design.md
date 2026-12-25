# 可续期账号 access 临期口径设计（2026-12-26）

## 背景

`credential_watch._state_for` 对 `renewable=true` 的账号只看 refresh 到期、access 已过期、凭据满 15 天，不看 access 剩余时间。结果 #48（MiniMax，access 剩约 8.3h，阈值 72h）被判 `ok / renewable_ok / next_action=none`，与「即将到期」的直觉口径不符。

## 最终分类口径

| access 状态 | 是否可自动续期（`renewable`） | state | reason_code | next_action |
|---|---|---|---|---|
| 已过期（≤0h） | 是 | `expiring_soon` | `access_expired_renewable`（不变） | `renew` |
| 剩余 0 < h ≤ 阈值 | 是 | `expiring_soon`（新） | `access_expiring_soon_renewable`（新） | `renew` |
| 剩余 > 阈值，refresh ≤ 阈值 | 是 | `expiring_soon` | `refresh_expiring_soon`（不变） | `renew` |
| 剩余 > 阈值，凭据满 15 天 | 是 | `expiring_soon` | `age_due_renewable`（不变） | `renew` |
| 其余（access 未知或剩余 > 阈值且无其他提醒） | 是 | `ok` | `renewable_ok`（不变） | `none` |
| 已过期（≤0h） | 否 | `expired` | `access_expired`（不变） | `relogin` |
| 剩余 0 < h ≤ 阈值 | 否 | `expiring_soon` | `access_expiring_soon`（不变） | `relogin`（或既有能力分支） |
| 剩余 > 阈值或未知 | 否 | `ok` | `ok`（不变） | `none` |

- 可续期分支的判断顺序：access 已过期 → access 临期（新）→ refresh 临期 → 凭据满 15 天 → ok。
- 非可续期分支一行不改。
- `renewable` / `renew_capability` / `renew_block_reason` 保持不变；可续期的 `expiring_soon` 仍走既有 `_next_step_for` 返回 `renew`。

## 字段口径

- 新增纯加法布尔字段 `access_expiring_soon`：`access_exp` 存在且 `0 < 剩余小时 ≤ threshold_hours` 时为 `true`（不区分是否可续期）。
- `reason` 文案点明「可自动续期」。
- `effective_expires_at` / `expires_in_hours` / `expiry_source`：可续期账号在 access 已过期或临期（access 为触发原因）时取 access 到期时间与来源，使输出能解释「access 即将到期」；其余仍按原规则（refresh 可知时优先 refresh）。
- `access_expires_at` / `access_expires_in_hours` 不变。

## 续期行为

- `run()`、`_should_attempt()`、退避、单飞（`refresh_account` 内部）、留痕、通知代码不改。
- GET 走 `auto_renew=False` 只读路径，不产生 `credential_renew` 写入；`auto_renew` 仍需显式布尔 `true`。

## 测试

1. 可续期 access 剩 8h + 阈值 72 → `expiring_soon`、`reason_code=access_expiring_soon_renewable`、`next_action=renew`、`renewable=true`、`effective_expires_at=access_expires_at`、`access_expiring_soon=true`。
2. 可续期 access 剩 100h + 阈值 72 → `ok`、`next_action=none`、`access_expiring_soon=false`。
3. 不可续期 access 将到期 → `expiring_soon`、`reason_code=access_expiring_soon`、`next_action=relogin`（不回归）。
4. GET 全流程不调用 `refresh_account`、无 `credential_renew` action_records、无 audit_logs 写入、凭据时间不变。
5. 可续期且 refresh 可知但 access 临期 → `effective_expires_at` 指向 access，说明触发原因。

既有断言调整（单列理由）：`test_explicit_auto_renew_renews_once_clears_backoff_and_leaves_trace` 中「续期后 state == ok」在新口径下对 MiniMax（续期后 access 12h、阈值 24h）应为 `expiring_soon` 且 `next_action=renew`；其余断言（单次尝试、清退避、留痕脱敏）不变。

## summary 影响

重启 8123 后阈值 72h 下 #48 由 `ok` 变 `expiring_soon`：`expiring_soon +1`、`ok -1`，`total` 与 `renewable` 不变；其它可续期账号若 access 剩余 ≤72h 也会同步改判。
