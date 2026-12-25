# adapters 重试与超时口径一致性（2026-12-25）

分支 / 工作树：`feat/adapter-retry-20251225`（`.worktrees/feat-adapter-retry-20251225`，基线 dev `8a91e16`）
改动范围：`backend/app/adapters/**`；测试只新增 `backend/tests/test_adapter_retry_*.py`

## 1. 背景

前面几批已经把「写请求结果未知」「401 只续期不重发」这些口径陆续落到各适配器里，但落地程度不一致：
有的平台全量符合，有的只在主签到路径符合、副写流程（成长中心 / 任务领奖）漏了，还有的幂等键派生与注释写的不一致。
本批做一次**逐请求的系统性盘点**，只修其中 1–2 处最明确的不符，并把超时预算的差异列清单交回主控。

## 2. 已定口径（不重新定义，只对照）

1. **S1 写请求（POST）遇 401/403 只续期不重发**，返回 `cooldown` + `code="auth_refreshed"`；只读 GET/HEAD 保留续期后重试。
2. **S3 写请求遇超时 / 连接重置 / 5xx** 返回 `code="write_result_unknown"`（在 `NO_RETRY_CODES` 里，当天不自动重发）。
3. **S4 多步写流程任一步结果未知即停止后续步骤。**
4. **S5 幂等键按「账号 + 日期 + 活动」稳定派生。**

消费端：`base.retryable()` 被 `services/task_service.py:284` 用来决定一条运行单元是 `pending`（可补跑）还是 `fail`（当天不再自动重发）。

## 3. 盘点方法

- 逐文件读 `backend/app/adapters/` 下每个平台的**发请求处**（`self.send` / `self.http.request` / 自建 client），确认统一封装、超时、各状态码分支。这一步在代码上逐条核对，不靠猜。
- 再用探针（`tmp_probe_retry.py`，`httpx.MockTransport` 回放，不连真实网络）跑真实分支复现结论。探针实测输出：

```
=== 1 CodeArts 幂等键（两个不同活动同一天）
claim 次数: 2 campaignId: [1, 2]
idempotentKey: ['claim_ac0378e350289493', 'claim_ac0378e350289493'] -> 相同? True
=== 2 豆包 _claim：第一个任务 500，是否继续领第二个
claim 请求次数: 2 任务: ['t1', 't2']
结果: failed 'claim_failed' | retryable: True
=== 3 豆包 _checkin：签到写请求 500
结果: failed '500'
=== 4 智谱清言 _checkin：签到写请求 500
结果: failed '500'
```

## 4. 盘点清单（平台 → 请求 → 分支 → 结论）

统一封装：`HttpAdapter.send()` → `JsonClient.request()`（默认超时 20s，`http.DEFAULT_TIMEOUT`）。
下表「封装」列写 `send` 表示走它（含入口主备切换），写 `http.request` 表示绕过入口主备直连。

| # | 平台 | 请求 | 封装 | 超时 | 401/403 | 429 | 超时/断网 | 5xx | 结论 |
|---|------|------|------|------|---------|-----|-----------|-----|------|
| 1 | minimax | GET signin/status | send | 20s | 先同步客户端令牌重试，再 refresh 重试（只读，S1✓） | cooldown 300 | raise → cooldown/network | cooldown 300 | ✓ |
| 2 | minimax | POST signin/claim（写） | send | 20s | 401 续期不重发 → auth_refreshed ✓；**403 落到 failed/403** | cooldown 300 | write_result_unknown ✓ | write_result_unknown ✓ | ✗ S1（403 未收口，仅记录） |
| 3 | minimax | POST summary（只读语义） | send | 20s | 401 续期不重发 → auth_refreshed | cooldown 300 | cooldown/network | cooldown 300 | ✓（POST 按方法判，不重发是保守侧） |
| 4 | minimax | GET credits | send | 20s | 续期重试 ✓ | cooldown 300 | cooldown/network | cooldown 300 | ✓ |
| 5 | workbuddy | POST status（两个候选路径，只读语义） | send | 20s | 同步客户端令牌后重试（跨候选路径轮询） | cooldown | cooldown | 换下一候选路径 | ✓ |
| 6 | workbuddy | POST daily-checkin（写） | send | 20s | 401/403 只同步不重发 → auth_refreshed ✓ | cooldown 60 | write_result_unknown ✓ | write_result_unknown ✓ | ✓ |
| 7 | workbuddy | POST meter/resource（余额，只读语义） | send | 20s | 不续期、不重试，直接按失败 | — | cooldown/network | failed | △（POST 只读语义，按方法判不收口，见 §6） |
| 8 | workbuddy | 成长中心 GET 若干 | `_g_call` | 20s | GET 同步后重试 ✓ | 调用方判定 | cooldown | 调用方判定 | ✓ |
| 9 | workbuddy | 成长中心写 POST 若干 | `_g_call`(write) | 20s | 401 只同步不重发 → auth_refreshed ✓ | cooldown 60 | write_result_unknown ✓ | `_failed(write=True)`：cooldown 300 + detail 标 unknown，**code 仍是 503**（既有测试锁定） | △ S3 部分（只标记不复用统一 code） |
| 10 | trae | POST checkin_credits/status（只读语义） | send | 20s | 401/403 → no_session（令牌前置刷新） | cooldown | cooldown | cooldown（checked_in None） | ✓ |
| 11 | trae | POST checkin_credits/claim（写） | send | 20s | 续期不重发 → auth_refreshed ✓ | cooldown 9074/HTTP | write_result_unknown ✓ | write_result_unknown ✓ | ✓ |
| 12 | trae | POST entitle（余额，只读语义） | send | 20s | 无续期分支，points 取不到 → failed | — | cooldown/network | failed | △（只读语义的 POST） |
| 13 | qoder | POST pat/exchange（鉴权） | send | 20s | 401/403 → PAT 无效结果 | — | cooldown | cooldown | ✓ |
| 14 | qoder | POST token/refresh（鉴权） | send | 20s | 单飞 + 一次续期 | — | cooldown | cooldown | ✓ |
| 15 | qoder | GET campaigns（只读） | send | 20s | 401 重兑换/续期后重试 ✓ | cooldown | cooldown | cooldown | ✓ |
| 16 | qoder | POST campaigns/{id}/claim（写） | send | 20s | 401 续期不重发 → auth_refreshed ✓；403 → no_session | 记失败、继续下一个活动（不重发本次） | write_result_unknown ✓ | write_result_unknown ✓ | ✓ |
| 17 | qoder | GET me/usage（只读） | send | 20s | 401 重兑换后重试 ✓ | cooldown | cooldown | cooldown | ✓ |
| 18 | codearts | GET ops/delivery、GET statistics/plugin（只读） | http.request | 20s | 401/403、APIG.030x → no_session | cooldown 60 | cooldown/network（_with_balance 里吞掉） | cooldown 300 | ✓ |
| 19 | codearts | POST ops/claim（写） | http.request | 20s | AK/SK 无续期能力 → no_session（不重发） | cooldown 60，记失败继续下一活动 | write_result_unknown ✓ | write_result_unknown ✓ | ✗ **S5：幂等键派生漏了活动**（§5.1） |
| 20 | officeace | GET 127.0.0.1:3004 current（只读） | **自建 httpx.Client** | **15s**，`verify=False`、`trust_env=False` | 401/403 同步客户端 cookie 后重试一次 ✓ | — | 报「本地服务未运行」 | failed | △ 超时与 TLS/代理口径与其它平台不同（§7） |
| 21 | officeace | GET 华为云订阅 | http.request | 20s | 401/403 续期一次；GET 才重发 ✓ | — | cooldown 300 | failed | ✓ |
| 22 | officeace | POST 华为云 bonus/claim（写） | http.request | 20s | 401/403 续期不重发 → auth_refreshed ✓ | cooldown 60 | cooldown + detail 标 unknown | cooldown + detail 标 unknown（code 保留 5xx） | △ S3 部分（同 §6） |
| 23 | loomy | GET points-summary（只读） | send | 20s | 401 → no_session（不续期） | — | cooldown/network | failed | ✓（无续期能力，如实报） |
| 24 | loomy | POST points/daily-check-in（写） | send | 20s | 401 → no_session | — | write_result_unknown ✓ | write_result_unknown ✓ | ✓ |
| 25 | lobsterai | GET slot / context、GET 版本（只读） | `_call` | 20s | 续期后重试 ✓ | cooldown | raise → cooldown/network | cooldown | ✓ |
| 26 | lobsterai | POST daily_checkin action（写） | `_call` | 20s | 续期不重发 → auth_refreshed ✓ | cooldown | write_result_unknown ✓ | write_result_unknown ✓ | ✓ |
| 27 | doubao | POST detail / records / profile（只读语义） | send | 20s | 401/403、AUTH_CODES → no_session | — | failed（读路径不设冷却） | failed | △（读路径 5xx 未转 cooldown） |
| 28 | doubao | POST landing/checkin（写） | send | 20s | 401 → no_session | failed | **cooldown/network（retryable）** | **failed/'500'（retryable）** | ✗ S3（记录，本批未改） |
| 29 | doubao | POST item/reward/claim（写，多步） | send | 20s | 401 → no_session | 记失败继续下一任务 | 抛 NetworkError → cooldown/network，此前到账丢失 | **记失败后继续领下一个任务** | ✗ **S3+S4（本批修，§5.2）** |
| 30 | zhipu | GET member（只读） | send | 20s | 401/STATUS_LOGIN → no_session | — | failed | failed | △ |
| 31 | zhipu | POST checkin（写） | send | 20s | 401 → no_session | failed | cooldown/network | **failed/'500'（retryable）** | ✗ S3（记录，本批未改） |
| 32 | modelscope | GET balance / transactions（只读） | send | 20s | 401/403 → no_session | — | failed | failed | △（读路径 5xx 未转 cooldown） |
| 33 | catpaw | GET gateway/*（只读） | send | 20s | 401 / 4011 → no_session | — | failed | failed | △ |
| 34 | mirasim | GET auth/me、GET activity（只读） | send | 20s | 401 → no_session | cooldown 300 | failed | failed | △（429 已收口） |
| 35 | zcode | GET bigmodel/limit、subs、z.ai balance（只读） | send | 20s | 401 → no_session | — | failed | failed | △ |
| 36 | badazi | GET info / balance / lottery status（只读） | send | 20s | 401/403、code=Unauthorized → no_session | — | failed（抽奖状态另有 network 结果） | failed | △ |
| 37 | badazi | POST claim（写） | send | 20s | 401 → no_session | 记失败 → failed | failed（未套 unknown） | 回查状态后判 failed（retryable） | ✗ S3（按「回查确认」设计，见 §6） |
| 38 | badazi | POST lottery draw（写） | send | 20s | 401 → no_session | cooldown 60 | write_result_unknown ✓ | write_result_unknown ✓ | ✓ |
| 39 | qwenwork | GET context（web / native） | send | 20s | 401/403 同步后重试 ✓ | — | cooldown/network | cooldown/network | ✓ |
| 40 | qwenwork | POST 网页端写 | `_web_request` | 20s | 401/403 只同步不重发，原始 reply 交调用方 ✓ | 同上 | 抛 NetworkError | 同上 | ✓（判定在 services/qwen_tasks，非本批文件） |
| 41 | session_quota | GET userProfile / balance / user-current / dashboard / billing 等只读 | send | 20s | 401/403 或业务 AUTH_* → no_session | — | failed / cooldown | failed | △（读路径 5xx 未统一） |
| 42 | session_quota | POST token-packs/summary（只读语义） | send | 20s | 401/403 → no_session | — | failed | failed | △ |
| 43 | session_quota | POST daily grant（写） | send | 20s | 401/403 只同步客户端令牌不重发 → auth_refreshed ✓ | — | write_result_unknown ✓ | write_result_unknown ✓ | ✓ |
| 44 | session_quota | 社区多步写（同意规则 / 补签 / 累计奖励 / 转盘） | `_community_call` | 20s | 401/403 已同步 → auth_refreshed（不重发）✓ | 走 outcome 判定 | unknown → 停止后续步骤 ✓ | unknown → 停止后续步骤 ✓ | ✓（本仓最完整的一处） |
| 45 | session_quota | POST 灵犀 tasks/{key}/claim（写） | send | 20s | 401/403 → no_session | failed | write_result_unknown ✓ | write_result_unknown ✓ | ✓（429 未转冷却，小瑕疵） |
| 46 | generic | 模板 checkin 写 | send | 20s | session 条件命中 → no_session + needs_browser | failed | write_result_unknown ✓ | failed + detail 标 unknown，**code 仍是 500**（既有测试锁定） | △ S3 部分 |
| 47 | local / client / browser / browser_cookies / doubao_browser / mock / magpie_bridge | 非 JSON-HTTP 通道（本地文件、CDP、子进程） | 不走统一封装 | 15–45s | 各自 `no_session` / `client_*` | n/a | 通道级超时/失败 | n/a | 不适用本口径（见 §7 超时） |

结论分布：**完全符合 20 处**；**确认不符 6 处**（#2、#19、#28、#29、#31、#37）；
**部分符合、需主控拍板才能改 4 处**（#9、#22、#46 的 code 复用问题，#7/#12 的「POST 只读语义」怎么算）；
其余 △ 是**只读路径 5xx 未转 cooldown**（不是本批四条口径，列入待办）。

## 5. 本批修的 2 处

### 5.1 CodeArts 幂等键漏了「活动」（S5）

**现状**（`codearts.py:158`）：`_idempotent_key(uid, stamp_ms)` 的种子是 `f"{uid}|{stamp_ms}"`，
调用处 `codearts.py:553` 的注释却写「幂等键按『账号 + 当天 + 活动』稳定」。
探针实测：同一天两个不同 `campaignId` 拿到的 `idempotentKey` **完全相同**。

**风险**：平台按 `idempotentKey` 去重时，第二个活动的领取会被当成重复请求拒掉（或回 already），
表现为「只领到第一个活动」；反过来若平台按活动去重，这个键就是无效噪音。

**修法**：种子加活动标识 `f"{uid}|{stamp_ms}|{campaign}"`，调用处传 `cid`。
同一活动 + 同一天 + 同一账号仍然稳定（跨轮补跑、401 后重放都复用同一个键），不同活动必然不同。
函数签名第三参给默认值 `""`，既有用例 `test_idempotent_key_has_no_colon_and_is_stable_per_uid` 保持通过（不改既有断言）。

### 5.2 豆包任务领奖：多步写流程没在「结果未知」处停手（S3 + S4）

**现状**（`doubao.py:507`）：`for task in tasks` 里，只要 `_ok()` 不成立就 `failures.append` 然后**继续领下一个任务**；
网络异常完全没接（直接冒泡成 `cooldown/network`，前面已到账的条目也不在结果里）。
探针实测：第一个任务回 500 时，**仍然发出了第二个任务的领取请求**，最终 `failed/claim_failed`，`retryable=True`。

**风险**：一次 5xx 之后继续写，等于在不知道平台是否已处理的情况下叠加更多写；最终 code 可补跑，
runner 当天会重放整批领奖 → 重复领取 / 重复计数风险。

**修法**：
- `_post` 抛 `NetworkError` → `write_result_unknown(...)` 立即返回（带 `task_id`、已领列表）；
- `reply.status >= 500` → `write_result_unknown(...)` 立即返回，不再发后续任务的写请求；
- 4xx（平台明确拒了本次）仍然记失败、继续下一个任务（这是确定的拒绝，不是未知，继续是安全的）。

## 6. 本批**不**改、留给主控的项

| 项 | 位置 | 为什么本批不改 |
|----|------|----------------|
| minimax 写请求 403 落到 `failed/403` | `minimax.py:314` | 要动主签到路径的判定；403 在 MiniMax 可能带业务含义（权限/风控），先只记录 |
| 豆包签到写 5xx / 超时 | `doubao.py:365` | 与 710010702 风控分支相邻，改动会碰到 needs_browser 语义，需要单独一轮核对 |
| 智谱签到写 5xx | `zhipu.py:139` | 同属主签到路径；智谱无续期能力，5xx 语义要连同「客户端恢复」文案一起定 |
| 百度搭子 claim 5xx | `badazi.py:324` | 现设计是「写后回查双端状态」再判定，回查不到才算未知；要先确认回查是否足以代表真相 |
| workbuddy 成长中心 / officeace / generic 的 5xx 写 | 见 #9/#22/#46 | 都已有 `detail.write_result="unknown"` 标记，但 `code` 仍是 5xx（既有测试锁定 `cooldown`/`failed`），改 code 要改既有断言，先请示 |
| 只读路径 5xx 未转 cooldown（#27/#30/#32–#36/#41/#42） | 多处 | 属「只读失败该不该冷却」的独立口径，不在本批四条里 |

## 7. 超时预算清单（只给建议，不擅自统一）

| 类别 | 位置 | 现值 | 说明 | 建议 |
|------|------|------|------|------|
| JSON HTTP 默认 | `http.DEFAULT_TIMEOUT` | **20s** | 除 officeace 本地口外的全部平台 | 保持 |
| OfficeAce 本地口 | `officeace.py:260` | **15s** | 打 `127.0.0.1:3004`，**本机回环**，却比公网默认短 5s；同时 `verify=False`/`trust_env=False` 绕过 `JsonClient`（无 HTTPDNS、无代理、无统一 TLS 上下文） | 回环请求建议 **5s**（快失败、走客户端兜底），并把「不经代理」写进注释；若要纳入统一封装，需要 JsonClient 支持 per-client `verify/trust_env` |
| Cookie 读取子进程 | `browser_cookies.SELF_READ_TIMEOUT` | 45s | 解 Chromium 库的子进程 | 保持（首次解密可能慢），但应可配置 |
| CDP `page.eval` | `client.py:407` | 45s | 单次页内脚本 | 保持 |
| CDP 握手/导航 | `doubao_browser.py`（3 处） | 15s | Network.enable / cookie 注入 | 保持 |
| 本地客户端子进程 | `local.py:469` | 15s | `--account-stdin` | 保持 |

**明显不合理的两个**：
1. **OfficeAce 本地回环 15s**：回环请求不可能需要 15s，真卡住时白等，且它是面板「余额」页的主要路径。建议 5s。
2. **同类请求跨平台差异无解释**：同样是「读一次 JSON」，公网平台 20s、本地客户端 15s、CDP 45s、子进程 15s/45s ——
   差异本身不算错（不同介质），但**没有一处注释说明为什么**。建议在 `http.py` 里集中定义
   `TIMEOUT_PUBLIC_JSON / TIMEOUT_LOOPBACK / TIMEOUT_LOCAL_PROCESS / TIMEOUT_CDP` 四个常量并各自注释，
   各调用点引用常量（纯重构，不改数值）。

统一改超时影响面很大（16 个平台、四端），交回主控决定。

## 8. 兼容与风险

- 两处修复都只改派生逻辑与失败分支，不新增请求、不改 URL、不改成功路径；
- CodeArts 幂等键值变化：**已发出但未提交的键不会重放**（幂等键只在单次领取内使用），跨天自然变换；
- 豆包领奖在「未知」时提前返回：此前能领到后面任务的账号，遇到 5xx 会少领几个，
  但换来的是「不在未知状态继续写」，符合「宁可少领、不重复领」的既定纪律。
