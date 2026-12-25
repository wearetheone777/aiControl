# 适配器写请求安全性与凭据续期并发设计（2026-12-25）

## 1. 目标与范围

在 `backend/app/adapters/` 内完成 4 个条目，不改 services / api / gateway / 既有测试 / docs 既有文件：

1. Qoder `_claim_all`：PAT 401 时重新兑换 job token，但不重发 claim，返回 `cooldown` + `code="auth_refreshed"`，新凭据进 `credential_update`。
2. MiniMax `_request_checked`：POST 401 只续期不重发；GET/HEAD 保留「续期后重试」。
3. 写请求网络不确定（超时 / 连接重置 / 5xx）语义统一：不再盲目自动重试，返回明确的「结果未知，请到平台确认」。
4. 同一账号凭据续期并发：补齐 OfficeAce / CodeArts / LobsterAI 的按账号单飞（其余适配器已有），补并发回归测试。

非目标：不改服务层重试阶梯、API、前端、文档既有文件；不引入新依赖；不触碰真实账号。

## 2. 现状（探针/源码核对结论）

- 写重试点①：`qoder.py` `_claim_all` 在 PAT claim 收到 401 时 `_exchange_pat()` 成功后**再次** `self.send("POST", .../claim)`。
- 写重试点②：`minimax.py` `_request_checked` 对任意方法 401 都在 `_sync_from_client()` / `_refresh()` 成功后重发；POST claim 也因此重发。
- 写请求网络不确定：`HttpAdapter._guard` 把 `NetworkError` 统一翻成 `cooldown/network`（runner 会自动补跑）；多个适配器的 5xx 也返回 `cooldown/failed` 可重试态。适配器内部普遍不重试 5xx（`HttpAdapter.send` 对写请求换入口 503 直接返回），但返回值仍会诱导 runner 下一轮盲目重发写请求。Qoder claim 401 与 MiniMax POST 401 是仅有的两处**同一调用内重发写请求**。
- 续期并发：`refresh_guard.SingleFlight`（按 `refresh_guard.key_for(platform, account_id, credential)` 分键，非全局锁）+ `credential_service.account_lock` 已覆盖 minimax / qoder / trae / workbuddy；`officeace._refresh_token_now`、`codearts._refresh_token_now`、`lobsterai._refresh` 直接发令牌端点，**没有单飞/锁**，并发会各自用一次性 refresh_token 换取，后者可能把前者刚换到的令牌作废（同类事故：WorkBuddy 被互踢下线）。

## 3. 设计

### 3.1 统一写结果未知口径（条目 3）

- 在 `base.py` 增加常量 `WRITE_UNKNOWN_CODE = "write_result_unknown"`，并加入 `NO_RETRY_CODES`（`retryable("failed", "write_result_unknown") is False`，当天补跑阶梯不再自动重试）。
- 增加辅助函数 `write_result_unknown(what, *, writes=0, detail=None, reason="")`：
  - `result="failed"`、`code="write_result_unknown"`、`retry_after=0`
  - `detail["write_result"]="unknown"`、`detail["confirm_required"]=True`
  - `message` 含「结果未知，请到平台确认」；`reason` 用于附加 HTTP 状态/原因（如既有测试要求文案含 `HTTP 500`）。
- 适配器处置：
  - **改为 write_result_unknown**：Qoder claim（5xx/网络）、MiniMax claim（5xx/网络）、Trae claim（5xx/网络）、WorkBuddy 签到 claim（5xx/网络）、LobsterAI 签到（5xx/网络）、Loomy 签到（5xx/网络）、CodeArts claim（5xx/网络；其 `idempotentKey` 在单次调用内 401 重试时复用同一 body，安全）、百度搭子抽奖（5xx/网络；`X-Bce-Request-Id` 每次新 uuid，跨自动重试无法复用幂等键，故不自动重试）、WPS 灵犀签到（5xx/网络）。
  - **保持既有 cooldown 但加未知标记/文案（既有测试锁定 result/code）**：OfficeAce 云端签到 503/网络（现有测试断言 `("cooldown","503",300)` / `("cooldown","network",300)`；平台重复领取返回空 `bonus_skus` → already，重试幂等），在 message 追加「结果未知，请到平台确认」并在 detail 加 `write_result=unknown`。
  - **查证成立、平台自身幂等，不改**：百度搭子签到 claim（平台幂等 + 回查 `hasIssued`，既有测试证明 500 后回查仍 ok）、智谱签到（重复领取返回 STATUS_ALREADY）、豆包签到（平台返回 idempotent 标志 + 流水回查）、Trae/WorkBuddy/洛米/CodeArts 等在写前都先查今日状态。
  - **查证但不成立 / 不在本批硬改**：小浣熊社区多步写流程（补签/领奖/转盘，涉及业务码与既有 `draw_failed` 断言）、千问办公任务中心写（`services/qwen_tasks.py` 直接消费原始 Reply，服务层不可改）、GenericAdapter 自定义平台（平台幂等性未知、模板单发无内部重试）；WorkBuddy 成长中心 500 既有测试锁定 cooldown。以上写入汇报「查证但不成立」清单。
- 429 保持原冷却语义（限流通常在处理前拒绝），不列入未知。

### 3.2 Qoder 写请求不重发（条目 1）

- `_claim_all` claim 401：
  - PAT：清空 `job_token` 并 `_exchange_pat()`；成功后**不重发 claim**，返回 `cooldown` + `code="auth_refreshed"` + `retry_after=300`，并把 `credential_update` 设为 `{"token": self.token, "jobToken": self.job_token}`（若上游返回新 `personal_token`，`_exchange_pat` 更新 `self.token` 并在下一轮以新 PAT 识别；不把短期 job token 写进 `token` 字段，避免覆盖 PAT 导致下次失效）。
  - 非 PAT 且可续期：`_refresh()` 成功后同样返回 `cooldown/auth_refreshed`，`credential_update` 带新 `token`/`refresh_token`。
  - 兑换/续期失败：返回兑换失败结果或 `_auth_error(reply)`。
- `_checkin` 对 `code=="auth_refreshed"` 跳过 `_with_balance`（避免再发余额请求）。
- GET `_fetch` 的 PAT 401 重兑换并重试保持原样（只读请求，既有测试锁定）。

### 3.3 MiniMax 写请求不重发（条目 2）

- `_request_checked(method, path, body=None, params=None, *, write=False)`：
  - `read_only = method.upper() in ("GET", "HEAD")`。
  - 只读：保持原逻辑（`_sync_from_client()` 成功重发；仍 401 且 `_refresh()` 成功再重发）。
  - 写（POST）：401 时只做 `_sync_from_client()` 或 `_refresh()` 之一（成功即止），**不重发**；成功则返回 `(reply, AdapterResult(result="cooldown", code="auth_refreshed", retry_after=300, message="...已续期凭据但未自动重发写请求（避免重复领取）..."))`；失败/未续期则按 401 → `no_session`。
  - `write=True` 时 `NetworkError` 与 HTTP 5xx 返回 `write_result_unknown`（claim 调用点 `_checkin` 传 `write=True`；余额 summary 的只读 POST 不传）。

### 3.4 凭据续期并发（条目 4）

- `refresh_guard.key_for(platform, account_id, credential)` 已按账号 id（服务层 `channel_service.build` 设置 `adapter.account_id`）或平台 + 凭据指纹分键，不是全局锁。
- 对 OfficeAce / CodeArts / LobsterAI：
  - `prepare` 设置 `self._refresh_key = refresh_guard.key_for(self.platform_key, getattr(self, "account_id", None), self.credential)`。
  - 把远端刷新逻辑拆成 `_refresh_remote() -> dict`（成功带完整 update/token 字段；失败带 error/rejected），网络/令牌请求只由 owner 执行。
  - `_refresh_token_now` / `_refresh` 通过 `refresh_guard.single_flight(self._refresh_key, self._refresh_remote, stale=self.refresh_token)` 执行，再把 outcome 应用到各自实例；OfficeAce/CodeArts 的 magpie adopt 回退与 mirror 放在 owner 的 remote 内，outcome 带完整 update 给等待方复用。
- 复用窗口（stale）：稍后到达但拿同一枚旧 refresh_token 的线程直接复用刚换到的结果，不再二次轮换。

## 4. 测试设计（只新增文件）

- `backend/tests/test_adapter_write_safety_qoder_minimax.py`：条目 1/2 回归（claim 次数=1、auth_refreshed、credential_update、GET 仍重试、POST 5xx/网络未知）。
- `backend/tests/test_adapter_write_safety_network.py`：条目 3 回归（各适配器写请求 5xx/网络 → write_result_unknown；既有 idempotent 平台行为不回退）。
- `backend/tests/test_adapter_write_safety_refresh.py`：条目 4 并发回归（OfficeAce/CodeArts/LobsterAI 双线程只刷新一次、两个不同凭据不互相阻塞；用 ThreadSafeFake + Barrier/Event，不用真实账号）。
- 所有新测试在 import app 前设置 `AICTRL_DATA_DIR=.../tests/.testdata`，不触碰真实库。
