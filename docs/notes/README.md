# docs/notes

这里放**草稿性质**的参考材料：由外部任务 / AI 生成、尚未逐条复核、也不作为正式文档或验收依据。正式结论仍以 [../ITERATION.md](../ITERATION.md)、[../FEATURE-BACKLOG.md](../FEATURE-BACKLOG.md)、[../REAL-WORLD-VERIFICATION.md](../REAL-WORLD-VERIFICATION.md) 为准。

## 2026-12-23 小浣熊积分消耗任务产出

来源：`artifacts/raccoon-magpie-consume/`（任务 mvs_898dc1652ba14dfd9884e97d7bcaae8d，2026-12-23）。文字产出经 magpie 网关调模型生成，图片经小浣熊生图接口生成。

| 文件 | 内容 | 状态 |
| --- | --- | --- |
| [2026-12-23-session-quota-review.md](2026-12-23-session-quota-review.md) | `session_quota.py` 代码审查清单（P1 / P2 条目 + 测试建议） | 草稿，未改代码、未逐条复核 |
| [2026-12-23-session-quota-test-draft.md](2026-12-23-session-quota-test-draft.md) | `test_session_quota.py` 补充用例草稿（小浣熊 + 灵犀） | 草稿，**未**放进 `backend/tests/`；粘进正式测试前需按当前 fixture 跑通 |

同一批产出的取舍（其余未进仓库）：

- `out-02-onboarding.md` + `out-03-onboarding-part2.md` → 合并校对后成为 [../ONBOARDING.md](../ONBOARDING.md)。
- 27 张配图 → 挑 14 张进 [../illustrations/](../illustrations/README.md)。
- `out-05-expiry-page-doc.md`（《积分到期页说明》）**未采用**：通用的积分营销式说明，与仓库实际的「积分到期」页（6 张概览卡 + 时间线 / 按账号 / 按平台视图 + 倒计时，见 F129）实现不符，且含「推荐优先消耗批次」等代码里没有的功能描述。
- `out-08-daily-report.md`（今日积分日报）**未采用**：一次性运行日报，含真实账号后四位与余额快照，不适合进仓库文档。
- `REPORT.md` / `ledger.jsonl` / `img-ledger.jsonl` / 脚本与提示词：过程账本，留在任务产出目录，不进仓库。
