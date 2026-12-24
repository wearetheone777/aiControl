# 备份还原与配置读写健壮性批次设计（F145）

- 日期：2026-12-25
- 分支：`feat/backend-hardening2-20261225`（工作树 `.worktrees/feat-backend-hardening2-20261225`，基于 dev HEAD `b40e8c8`）
- 来源：自主盘点。**API 边界校验层已基本饱和**——本轮先用黑盒探测把 27 个写/读接口的非法入参打了一遍（账号 / 备份 / 代理 / 平台 / 网关 / 任务 / 签到 / 登录 / 宿主动作 / 抽奖 / 积分），全部返回规范 4xx（422/404/409），无一个 500。因此本轮转向**还没被边界测试覆盖的"外部数据接入与还原"路径**：备份还原、自动备份还原、设置导入与读取。
- 约束：不改对外 API 结构 / 数据表结构 / CI / 版本号 / 依赖；测试全部本地回放 + 临时数据目录，不碰真实 `backend/data/`；只提交本地、不 push。

## 一、条目选择与理由（每条都先跑出 500 复现根因）

| # | 条目 | 模块 | 类别 | 根因（已复现的现行代码事实） |
|---|---|---|---|---|
| H1 | 备份导入 / 预览的负载结构校验 | `services/backup_service.py` | 数据还原健壮性 | `_decrypt`/`_auto_payload` 只校验 `accounts` 是 list，不校验元素是否 dict；`preview` 里 `a.get(...)`、`_import_payload` 里 `item.get(...)` / `row.get(...)` 直接对非 dict 条目取值 → `AttributeError` → 500（实测 `preview`/`import` 传 `accounts:[null]`、`custom_platforms:[null]`、`settings` 为非对象均 500） |
| H2 | 自动备份还原对损坏文件的容错 | `services/backup_service.py` | 数据还原健壮性 | `restore_auto` 读文件 `json.loads` 后直接 `envelope.get(...)`，文件内容若是 JSON 数组/标量（损坏 / 手改）→ `AttributeError` → 500（实测 `auto-*.json` 写 `[1,2,3]` 还原 500） |
| H3 | 备份导入的设置值类型 / 范围校验 | `services/backup_service.py` | 数据还原健壮性 + 配置正确性 | `_import_payload` 的设置循环对非密钥项只做 `json.dumps(value)` 原样落库，不像 `settings.update` 那样校验类型与范围。一份畸形/旧版备份把 `smtp_port="notaport"`、`expire_warn_days=99999` 写进库后，`settings.public()` 的 `int(...)` 直接抛错（实测 GET /api/notify/config 500），且语义被污染 |
| H4 | 设置读取对脏数据的容错 | `services/settings.py` | 配置读取健壮性（纵深防御） | `smtp()` / `expire_days()` / `cred_warn_days()` / `public()` 对 `get(...)` 结果直接 `int(...)`，遇到库里被写坏（手工改库、老版本、未走校验的写入路径）的非数字值 → `ValueError` → GET /api/notify/config 500（实测 `smtp_port="notaport"` 直接 500） |

## 二、逐条设计（最小改动）

- **H1**：新增 `_check_payload_shape(payload)`：`accounts` 必须是 list 且每个元素是 dict；`settings`（若存在）必须是 dict；`custom_platforms`（若存在）必须是 list 且每个元素是 dict；不满足抛 `BackupError`（接口 → 422）。在 `preview` 取到 payload 后、`_import_payload` 开头各调一次（导入在**任何写入前**先整份校验，避免半还原）。
- **H2**：`restore_auto` 中 `json.loads` 后补 `if not isinstance(envelope, dict): raise BackupError("自动备份内容不是对象，文件可能已损坏")`。
- **H3**：`_import_payload` 的设置循环前加 `_valid_setting_value(key, value)`：按 `st.RANGES`（整数且在范围内，拒绝 bool）、`st.BOOL_KEYS`（必须是 bool）、`st.TEXT_KEYS`/`st.SECRET_KEYS`（必须是 str）、`notify_events`（字符串数组且都在 `_ALL_GROUPS`）分别校验；`daily_report_time`/`auto_backup_time` 额外要求 `HH:MM` 或空。不合法 → 跳过并 `settings_skipped += 1`（不再原样落库）。合法值沿用既有存法（密钥加密），时间项规范化成 `HH:MM`。
- **H4**：`settings` 新增 `_safe_int(value, key)`：`int(value)` 失败或 bool → 回落到 `_DEFAULTS[key]()`（默认值）。`smtp()` 的 port、`expire_days()` 两项、`cred_warn_days()`、`public()` 里 `auto_backup_keep` / `checkin_jitter_seconds` / `credential_patrol_hours` / `credential_renew_age_days` / `credential_refresh_window_days` / `proxy_group_cooldown_minutes` 的 `int(...)` 全部改走它。

## 三、测试与验证策略

- 新建 `backend/tests/test_backup_restore_robustness.py`，每条一个（或参数化）用例，全部临时数据目录：
  - H1：`preview` 传 `accounts:[null]`、`import` 传 `custom_platforms:[null]` / `settings:[...]` → 422（修复前 500）。
  - H2：`auto-*.json` 写 `[1,2,3]` 后 `POST /api/backup/auto/restore` → 422（修复前 500）。
  - H3：导入含坏 `smtp_port`/`expire_warn_days` 的备份 → 200、坏值被跳过计数、`GET /api/notify/config` 仍 200、坏值未落库、合法值（`cred_warn_days=5`）保留。
  - H4：直接写坏的 settings 行（模拟脏库）→ `GET /api/notify/config` 200 且数值回落默认（修复前 500）。
- 先 RED（4 组 6+ 用例全 500/断言失败，失败原因与根因一一对应）→ 再实现 → GREEN → 相关主题回归（test_backup / test_p1 / test_settings_global / test_notify / test_sync）→ 全量 `python -m pytest tests -q`。
- 全量预期：仅已知环境失败 `test_deploy_template::test_install_script_syntax_and_wiring`（WSL bash 不认 Windows 路径）。

## 四、非目标

- 不重构备份/设置模块；不改备份文件格式与对外接口形状（H1/H2 只是把 500 变 422，H3 只是拒绝非法值，H4 只是脏值回落默认）；不引入依赖；不碰上一轮改过的 `api/accounts.py` 与 `services/export_service.py`。
