# 适配器与 API 契约健壮性迭代设计（2026-12-25）

> 编号：F160–F164（该批次原自标编号与已登记后端行撞号，2026-12-25 统一重排为 F160–F164；逐条见 E1/E2/E4/E5/E6，旧→新映射见 docs/ITERATION.md 第九十二轮）。

## 背景与范围

在 aiControl 仓库（分支 `dev`）上做一批**适配器与 API 契约**层面的自主迭代。只动
`backend/app/adapters/**` 与 `backend/app/api/**` 及对应新增测试文件；不改
`backend/app/services/**`、`frontend/**`、`docs/**`（本设计/计划文件除外）、
`backend/app/api/accounts.py` 与 `backend/app/services/export_service.py`。

只挑选**不需要用户拍板、不需要真实账号写操作或外部授权**的契约与健壮性缺陷。
每个条目配回归测试，先写失败测试（TDD）再实现。

## 目标

第三方平台的响应形状与错误体在同族适配器/接口之间保持一致的容错口径：
- 响应体为 None / 空 dict / 缺字段 / 非 JSON（HTML）时不抛 500，翻成明确的失败结果；
- 业务码（数字 0 与字符串 "0"）的判定口径统一；
- 请求期才暴露的配置异常（模板地址被拦）不产生 500；
- 列表/流式接口的元素校验收紧（bool / 非整数不静默转换）。

## 条目（5 条）

### E1 `Reply.business_ok()` 不认字符串业务码 "0"（adapters/http.py）

**根因**：`Reply.business_ok()` 的判定是 `code is None or code == 0`。`business_code()`
返回 `dict.get("code")` 原值，若平台返回字符串 `"0"`（部分第三方接口把业务码序列化成字符串），
`"0" == 0` 为 False，`business_ok()` 判失败。workbuddy.py 有 30+ 处调用
`reply.business_ok()`，一旦平台返回字符串码，签到/成长中心/余额链路会被整体误判为失败。

**修复**：统一业务码的判定口径——数字 0、浮点 0.0、字符串 "0" / "00" 都算成功；
布尔与其它值不算。

**验收**：`Reply(200, {"code": "0"}).business_ok()` 为 True；`{"code": 0}`、`{"code": "00"}`
为 True；`{"code": "1"}`、`{"code": True}` 为 False。

### E2 Loomy `_call` 与 `_invites_call` 信封判定不一致（adapters/loomy.py）

**根因**：`_call`（积分汇总/签到）要求 `payload.get("success") is True` 才算成功；
`_invites_call`（邀请码）接受 `code` 缺省或 `code in ("0","000000")`。同一适配器内两种
信封判定口径不一致：若 Loomy 的 points-summary 返回 `{"code":"0","data":{...}}`（不带
`success`），`_call` 会误判失败，而 `_invites_call` 会接受。`points_of()` 本身已兼容两种形状。

**修复**：`_call` 的成功判定改为与 `_invites_call` 同口径：`success is True` 或
（`success` 缺省且 `code` 缺省 / `code in _POINTS_OK_CODES` 且 payload 非空）。
`success` 显式为 false、或非 JSON（payload 为空）时一律失败。

**验收**：回放 `{"code":"0","data":{...}}`（无 success）时 `_summary()` 返回积分口径；
`{"success":true,...}`、`{"success":false,...}`、非 JSON 文本的行为保持正确。

### E3 （已排除）备份导入/还原的 mode 参数

盘点时初判 `/api/backup/import` 与 `/api/backup/auto/restore` 的 mode 无校验，但核对
`backup_service.import_backup` 后确认**服务层已校验** `mode in ("merge","replace")` 并抛
`BackupError`（API 层转 422）。**不是缺陷，不做**。

### E4 `GenericAdapter._step` 请求期 `check_url` 抛 TemplateError → 500（adapters/generic.py）

**根因**：`_step` 在发请求前调用 `check_url(...)`（模板保存时校验过，但请求期还会再查一次：
`host_allowed` 做 DNS 解析，解析到回环/链路本地地址会抛 `TemplateError`（ValueError 子类）。
`HttpAdapter._guard` 只捕获 `CredentialError` 与 `NetworkError`，`TemplateError` 直接冒泡
→ 接口 500。模板地址在保存后被 DNS 重绑定到本机、或模板早于校验逻辑存在时都会触发。

**修复**：`_step` 内把 `check_url` 包进 try/except `TemplateError`，翻成
`AdapterResult(result="failed", code="template_url")` 的明确失败结果。

**验收**：模板 base_url 指向被拦地址时 `probe()` 返回 failed 结果（不抛异常）。

### E5 `/api/checkins/run-stream` 的 ids 元素校验过松（api/checkins.py）

**根因**：`run_checkins_stream` 对 `ids` 元素用 `int(value)` 转换：`True` 被当成 1、
`1.5` 被截断成 1，布尔/非整数浮点被静默接受，可能误指向账号 1 或截断后的账号。

**修复**：校验元素必须是整数（拒绝 bool 与非整数 float）→ 422。

**验收**：`ids=[true]`、`ids=[1.5]` → 422；`ids=[1,2]` 正常。

### E6 `badazi._succeeded` 业务码零值口径与 `Reply.business_ok` 不一致（adapters/badazi.py）

**根因**：`DumateAdapter._succeeded` 是本地辅助函数，判定为
`reply.ok and (reply.dict.get("success") is True or reply.dict.get("code") == 0)`。
`code == 0` 不认字符串 `"0"`：若百度搭子接口把业务码序列化成字符串 `"0"`，签到/余额/抽奖
状态会被误判为失败。它没有复用共享的 `Reply.business_ok()`，与同族适配器的业务码口径不统一。

**修复**：`_succeeded` 复用 `Reply.business_ok()` 的零值口径（`Reply.business_ok` 在 E1 中
已统一），即改为 `reply.ok and reply.business_ok()`（`business_ok` 已包含 `success is True`
或零值 code 的判定；注意 `business_ok` 不认 `success:false`，与原 `_succeeded` 的
`success is True or code==0` 等价且更宽松地认字符串 "0"）。

**验收**：`Reply(200, {"code":"0"}).business_ok()` 为 True 后，`badazi._succeeded` 对
`{"code":"0"}` 返回 True；对 `{"success":false}`、`{"code":"1"}` 返回 False。

## 非目标

- 不改任何写操作逻辑、不引入新依赖、不改对外 API 数据格式（仅收紧非法输入的拒绝口径）。
- 不碰 services / frontend / 受保护文件；不重启 8123 服务。

## 测试策略

- 适配器条目（E1/E2/E4/E6）：用 `tests/helpers.Fake`（httpx.MockTransport 回放）与
  `get_adapter(..., transport=fake)`，不联网、不打真实接口。
- API 条目（E5）：请求级测试（临时数据目录）。
- 每个条目先写失败测试看到 RED，再实现看到 GREEN。

## 交付

- 5 个条目实现 + 回归测试；设计稿与计划落在 `docs/superpowers/`（只新增文件）；
- `docs/FEATURE-BACKLOG.md` 登记新条目（F160 起，若该文件正被他人改动冲突则只在汇报中给出待登记条目）；
- 提交合回本地 dev（fast-forward 优先，不 push、不发版、不改版本号/CI/依赖）。
