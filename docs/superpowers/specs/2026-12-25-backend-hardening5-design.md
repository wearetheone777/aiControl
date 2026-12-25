# 后端健壮性加固批次五 设计（2026-12-25）

> 路线：沿用「后端自主盘点 + 探针复现，先写失败测试再改」。历史批次 F144–F153 已覆盖 API 入参边界、
> 备份还原、设置读写、积分读路径、任务状态机、批量部分失败、错误体脱敏（只读平台接口）。本批转向
> 尚未覆盖的四类出口：批量签到写路径的错误体、代理脏值回退、任务补跑脏时间、适配器逐包错误形状。

## 探针复现证据（临时库，改前实测）

| 探针 | 场景 | 改前实测 |
|---|---|---|
| 1 | `POST /api/checkins/run` / SSE `/run-stream`，run_checkin 抛含 `access_token=…` / `Bearer …` 的异常 | 响应体 / SSE 原样回显明文令牌 |
| 2 | `accounts.proxy_id='abc'`（手工改库），`proxy_service.for_account(row)` | `ValueError: invalid literal for int() with base 10: 'abc'`（该账号签到 / 网关 500） |
| 3 | `tasks.last_run='不是时间'`，`task_service.missed_tasks(...)`（lifespan 的 catch_up 直接调） | `ValueError: Invalid isoformat string`（启动补跑整体失败，服务起不来） |
| 4 | WorkBuddy 账号 package_detail 返回 `remain="abc"`，GET `/api/credits/composition` | `ValueError: could not convert string to float: 'abc'` → 整页 500 |

## 条目与修复

### F154 批量签到失败项脱敏（错误体凭据泄露）
- 根因：`run_checkins` 的逐账号 `except Exception` 与 SSE `_stream_events` 抛错兜底都用
  `f"{type(e).__name__}: {e}"` 直接进 API/SSE 响应；F153 只补了只读平台接口，这两处仍是未脱敏出口。
- 修复：两处 message 改 `runlog.redact(f"{type(e).__name__}: {e}")`，保留类型+文字便于定位、抹掉令牌。

### F155 代理脏值回退直连（代理失效语义）
- 根因：`for_account` 承诺「未绑定 / 停用 / 过期回落直连」，但 `int(proxy_id)` 对非整数脏值抛
  ValueError，反而让该账号签到 / 网关转发失败。
- 修复：`int()` 包 try/except，脏值按未绑定返回 None；`_cool_siblings` 先调 `for_account`，自然回落直连。

### F156 任务补跑脏 last_run 容错（启动读路径）
- 根因：`missed_tasks` 直接 `datetime.fromisoformat(last_run)`；`Scheduler.catch_up()` 在 lifespan
  里无 try，一条脏任务就阻断整个启动补跑甚至起服务。
- 修复：解析包 try/except，脏值当作「没跑过」照常补跑，不阻断启动。

### F157 积分构成逐账号隔离（适配器错误形状）
- 根因：`_fetch` 只把适配器调用包在 try，逐包字段解析（`float(remain)` 等）在 try 外，一个坏包数据
  经 `pool.map` 冒泡让整页 500，违背「单账号失败不影响其它账号」。
- 修复：解析段抽成 `_compose(item, data, row)`，`_fetch` 用 try/except 包住；异常账号返回
  `ok=False, error="积分包数据异常：…"`，其它账号照常展示。

## 已查证不成立 / 不在本批
- 账号 proxy_id 经 API create/update（`_bound_proxy`）与备份还原（按 label/source id 映射为 int）都已归一为整数；
  本批只兜底手工改库 / 外部写入的脏值（与 F152 脏 checkin_date 同一定位）。
- `sync_package_expiries` 已对 `float(remain)` 包 try/except（同批数据），说明 _fetch 的缺漏确属遗漏。
- `gateway/keys._is_expired`、`checkin_service.expiry_list`、`maintenance.trash_list` 的时间解析均已 try/except，不重复处理。
