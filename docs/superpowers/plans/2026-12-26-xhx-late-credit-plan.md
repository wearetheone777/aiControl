# 商汤豌豆荚「客户端领取迟到到账」实施计划（2026-12-26）

## 步骤（TDD：先红后绿）

1. **RED**：新增 `backend/tests/test_xhx_late_credit.py`
   - `test_already_after_client_claim_timeout_records_the_gain`
     （第一轮 claim_timeout 落 failed + 基线；第二轮平台 claimed/余额 11302 → 记录 ok/300/11002→11302/cdp，流水一条 signin）
   - `test_already_without_claim_attempt_keeps_zero_gain`（没有点过领取 → 仍然 already/0，不误判）
   - `test_late_credit_settlement_is_idempotent`（成功后再跑一次：仍然 300，只有一条 signin）
   - `test_backfill_late_credit_is_idempotent`（补记两次结果一致、流水不叠加）
   - `test_backfill_refuses_without_sample_evidence`（没有余额采样证据 → 拒绝写入）
   - `test_backfill_only_touches_the_target_record`（同一天另一账号的 already 记录不动）
2. 跑这些用例，确认全部失败、且失败原因就是缺实现（不是语法 / fixture 错）。
3. **GREEN**：
   - `checkin_service._desktop_claim_anchor` / `_settle_late_credit`；
   - `_xhx_desktop_claim(adapter, res, points_before=...)` 写 `desktop_claim`；
   - `_run_checkin` 接上 `_settle_late_credit`；
   - `checkin_service.backfill_late_credit(...)`；
   - `tools/backfill_late_credit.py`（默认 dry-run，`--apply` 才写）。
4. 单文件绿 → 全量 `python -m pytest tests -q`（隔离工作树、`AICTRL_DATA_DIR=backend/tests/.testdata`）。
5. 线上补记：先 `sqlite3` 在线 backup（记文件名 + 字节数）→ dry-run 看 diff → `--apply` → 再 `--apply` 一次确认幂等。
6. 合回本地 dev（只提交不 push），清理临时探针与自造 `.testdata-*`。

## 验收

- #41 2026-12-26：`ok / 300 / 11002→11302 / cdp`，detail 有 `desktop_late_credit` 与补记依据。
- 补记两次：字段与流水不变（幂等）。
- 回归用例覆盖「HTTP already 但客户端迟到到账」与「补记幂等」。
