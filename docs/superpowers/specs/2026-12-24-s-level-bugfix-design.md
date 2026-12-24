# 12 条 S 级（账本/终态类）缺陷修复设计

- 日期：2026-12-24
- 分支：`fix/s-bugs-20261224`（工作树 `.worktrees/fix-s-bugs-20261224`，基线 `c9c3672`）
- 来源：《03-代码修复清单.md》「落地建议 1」12 条：F-01、F-02、F-06、F-08、F-09、F-14、F-21、F-24、F-27、F-29、F-30、F-36
- 约束：不改对外 API / 数据表结构 / CI / 版本号 / 第三方依赖；测试全部本地回放或合成凭据，严禁真实 refresh；不 push。

## 一、根因核查结论（对照现行代码事实）

| 编号 | 核查结论 | 真实根因与处理口径 |
|---|---|---|
| F-01 | 属实 | `officeace.py::checkin`：2xx 空 body 返回 `ok`，非 JSON 返回 `already`（均为当日终态，不再补跑）。改为：`bonus_skus` 为非空列表且解析出条目才 `ok`；`bonus_skus == []` 保留 `already`；空体/非 JSON/缺 `bonus_skus` 字段一律 `cooldown, code="unconfirmed", retry_after=120`（对齐 WorkBuddy/result_state 七态「待确认」，非终态可复核），同步更新 `test_officeace.py` 对应草稿断言。 |
| F-02 | 已在阶段一修复 | `c9c3672` 已将 `_is_cloud` 改为仅认 `security_token/securityToken` 或 `mode=cloud`，并修正测试断言。本阶段补一条「本地 cookie + refresh_token 共存仍走本地」回归用例。 |
| F-06 | 部分属实（加固） | `workbuddy.py::growth` 当前步骤函数本身不往 `out` 写键，`len(out)` 在正常路径恰好等于已完成步数；但若未来子项内部或钩子写入 `out`（或乱序插入），`wanted[len(out):]` 按位置切片就会错位。改为显式按 `wanted` 顺序遍历：`for key in wanted: if key not in out: out[key] = replace(stop.result)`（NetworkError 同理），保证 key 集合与顺序恒等于 `wanted`。 |
| F-08 | 清单主诉不成立（补测试锁定） | `credential_update` 已由 `HttpAdapter._guard` 统一挂到 `result.detail`（`codearts.py` 的 `_probe/_balance/_checkin` 均经 `_guard`）。原文真正风险是 `refresh_huawei_token` 内部把网络异常包成 `RefreshError(permanent=False)`，`codearts.py` 只捕 `RefreshError`：若 monkeypatch/替身直接抛 `NetworkError` 等异常会漏出，但生产 `refresh_huawei_token` 已包成 `RefreshError`。此处不硬改业务逻辑，补「401 触发续期重试成功后，最终 `AdapterResult.detail.credential_update` 含新 ak/sk/security_token/refresh_token」回归测试。 |
| F-09 | 部分属实 | `doubao_browser.py::_prepare_page`：`_apply_client_identity` 失败的 `except` 分支已 `_drop_page()`；但 `page.navigate` 后 30s 轮询仍未见卡片/登录墙（`state` 为空或无目标标志）时直接 `return page, state`，保留半初始化页并命中缓存（下次 `_ensure_page(fresh=False)` 复用）。修法：循环内若 `not state`（页面未加载出可识别状态）视为本次尝试失败，`_drop_page()` 后重试一次，两次都失败抛 `BrowserError("browser_setup_failed")`；已有「有明确状态但无卡片」仍正常返回由上层报 `browser_no_card`。 |
| F-14 | 属实 | `lobsterai.py::_checkin`：未确认到账且回读成功时返回 `already`（终态，不再补跑）。改为 `cooldown, code="unconfirmed", retry_after=120, writes=1`（对齐同文件 `unverified` 分支与七态「待确认」，补跑会重试；`already` 仅首次读态 `claimed_today=True` 返回）。同步改 `test_b_tier.py` 第 559 行旧断言，并更新 `test_i18n.py` 字典键处理（旧文案若不再被前端/后端引用需清理或保留在前端源码中——检查后处理）。 |
| F-21 | 属实 | `generic.py`：`auto_points` 无节点数上限（宽 dict 全遍历）；`_step` 的 checkin/already 分支 `points_after=points or 0` 把未知余额写成 0。改为：`auto_points` 设 `MAX_NODES = 2000` 遍历预算；checkin/already 的 `points_after=points`（缺失为 `None`，由 `_with_balance` 或 `checkin_service` 回查/本地余额补齐）；`checkin_service.py` 的 `points_after = res.points_after if res.points_after is not None else points_before + gained`（顺带修掉真实 0 余额被 `or` 当假值的问题）。 |
| F-24 | 属实 | `checkin_service.py::_run_checkin` 幂等早退分支缺 `streak_days` / `streak_source`（以及 `code` / `retry_after` / `checkin_after` 键与 `_outcome` 对齐）。补 `"streak_days": int(existing["streak_days"] or 0)`、`"streak_source": existing_detail.get("streak_source", "reported" if existing["streak_days"] else "local")` 及 `code` 等稳定键（`points_after` 保持历史终态快照，符合幂等语义）。 |
| F-27 | 属实 | `xhx_tasks.py::run_account`：单独跑 `community_daily` 时 `status_info = adapter.community_status()` 被放进 `community_unit`，其 `detail` 就是 `status_info` 本身（含 `today_checked_in`），但第 230 行 `checked_today = bool(detail.get("today_checked_in"))` 未合并 `today_info`（桌面端自动打卡前 `today_info` 是 False，若打卡后 `community_status()` 回读到 True 则一致；真正的错位在：桌面端刚打卡成功、`community_status()` 失败或返回旧值/不含字段时 `checked_today` 变 False，与 `community_daily` 的完成事实矛盾）。修法：`checked_today = bool(detail.get("today_checked_in")) or bool(today_info.get("today_checked_in"))`（若桌面端 `daily_attempt.ok` 为真且 `community_status` 未明确 False 时也视为已打卡——取并集保守口径）。 |
| F-29 | **跳过**（与现行契约及测试冲突） | 现行 `xhx_tasks.py:185-201` 注释与 `test_xhx_tasks.py`（第 159/172-174/232-233/247-252/344 行等 6 处）明确锁定：`xhx_task_records.points` 是面板展示的「今日每日积分额度（已到账=300）」，而 `point_ledgers` 流水与 runner `gained_points` 在 `already` 时已严格为 `0`（不会重复记账）。清单声称「多次运行面板口径失真」不成立：`_save_record` 按 `(account_id, run_date, task_key)` 唯一键就地 UPDATE，不会累加翻倍。若把 `points` 改成 0 反而让已到账账号面板显示「今日 +0」。按任务约定跳过并说明。 |
| F-30 | 属实 | `xhx_tasks.py:245-246`：`community_checkin` 返回 `failed + desktop_required`（今日尚未打卡）时被标 `auto_status="done"` 并写库 `status="done"`（「已完成」）且 runner item `result="ok"`。改为 `auto_status="manual"`（库内状态 `manual` = 「需人工」，与 `community_daily` 一致），runner item 映射 `manual` 为 `result="failed", code="desktop_required"`（与现有 `community_daily` item 契约一致，不新增 runner 未知 result）；`task_visualization._xhx_task` 对非 `done` 状态 `reward_label` 固定 `"—"`。 |
| F-36 | 属实（语义对齐） | `gateway/server.py::_dispatch_traced`：`while len(tried) < attempts` 用跨池共享的 `len(tried)` 做条件。设置项 `gateway_max_switches` 注释为「一个请求最多换几个账号」，即**全局共享预算**；当首池候选不足或预算用完后，后续池行为应显式一致：选**每池独立尝试预算 + 全局预算上限对齐语义**——按设置文案「一个请求最多换 N 个账号」保持全局预算（避免跨池放大上游请求量），并在预算耗尽时显式 `break` 外层循环；同时修复 `not pool.acquire(account_id)` 时 `continue` 死循环风险（若 acquire 持续失败且候选重复选中会死循环——加 acquire 失败也计入尝试/放弃该账号保护）。为确保首池「无候选」不消耗预算、后续健康池仍能被尝试：只有真正发起 `_attempt` 才计入 `tried`（现行已是）；当 `len(tried) >= attempts` 时 `break` 外层池循环。补跨池测试锁定所选语义并写清注释。 |

## 二、验证策略

- 每条改动先写失败测试（RED）→ 最小实现（GREEN）→ 相关主题回归。
- 批次 A：`test_officeace.py`、`test_codearts_officeace_cloud.py`、`test_codearts_adapter.py`、`test_doubao_browser.py`、`test_b_tier.py`、`test_growth.py`（或 workbuddy growth 测试）、`test_i18n.py`。
- 批次 B：`test_custom.py`、`test_pipeline.py`、`test_tasks.py`、`test_xhx_tasks.py`、`test_task_visualization.py`（如存在）。
- 批次 C：`test_gateway.py` 及网关相关测试。
- 收尾：工作树全量 `python -m pytest tests -q`。
