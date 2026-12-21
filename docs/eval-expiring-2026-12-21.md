# 今晚到期积分池真实评测

- 时间：2026-12-21 19:05 +0800
- 网关：http://127.0.0.1:3425
- 路由组：group/codearts-tonight, group/dumate-tonight, group/loomy
- 方式：极短请求（max_tokens 见下表），不消耗其它池

| 组 | 用例 | 协议 | HTTP | 延迟ms | prompt | completion | total | 返回摘要 |
|---|---|---|---|---|---|---|---|---|
| group/codearts-tonight | short_qa | openai_chat | 200 | 2279 | 2613 | 115 | 2728 | HTTP 429 是 “Too Many Requests”（请求过多），表示客户端在给定时间窗内向该资源发送的请求超过 |
| group/codearts-tonight | short_qa | openai_stream | 200 | 2072 | - | - | - | HTTP 429 是 “Too Many Requests” 状态码：服务器因客户端在单位时间内请求过多触发了速率限制， |
| group/codearts-tonight | short_qa | anthropic_messages | 200 | 2695 | 53 | 114 | - | **429 Too Many Requests**——客户端在给定时间窗口内请求发得太多，被服务器限流拒绝，响应通常带  |
| group/codearts-tonight | short_qa | responses | 200 | 2770 | 2613 | 75 | 2688 | HTTP 429 表示「请求过多」（Too Many Requests）：客户端在给定时间内发送的请求超过了服务端设定的 |
| group/codearts-tonight | json_out | openai_chat | 200 | 2245 | 2618 | 101 | 2719 | {"status":"ok","code":0} |
| group/codearts-tonight | code | openai_chat | 200 | 4542 | 2621 | 211 | 2832 | ```python def is_pal(s):     return s == s[::-1] ``` |
| group/codearts-tonight | reason | openai_chat | 200 | 51781 | 2625 | 247 | 2872 | 问：「奖品在 1 号盒子里吗？」  答「是」→ 就是 1 号；答「否」→ 在 2、3 号里二选一。一个是否问题最多只能给 |
| group/dumate-tonight | short_qa | openai_chat | 200 | 1645 | 2621 | 110 | 2731 | HTTP 429 表示客户端在单位时间内发送了过多请求，触发了服务端限流。 |
| group/dumate-tonight | short_qa | openai_stream | 200 | 1522 | - | - | - | HTTP 429 表示客户端请求过多，触发了服务端的速率限制，需要稍后重试。 |
| group/dumate-tonight | short_qa | anthropic_messages | 200 | 1597 | 573 | 91 | - | HTTP 429 表示客户端在短时间内发送了过多请求，被服务器限流并建议稍后再试。 |
| group/dumate-tonight | short_qa | responses | 200 | 1362 | 2621 | 56 | 2677 | HTTP 429 表示“请求过多”，即客户端在短时间内发送了超过服务器允许速率的请求。 |
| group/dumate-tonight | json_out | openai_chat | 200 | 977 | 2624 | 43 | 2667 | {"status":"ok","code":0} |
| group/dumate-tonight | code | openai_chat | 200 | 2864 | 2626 | 176 | 2802 | ```python def is_pal(s):     return s == s[::-1] ``` |
| group/dumate-tonight | reason | openai_chat | None | None | - | - | - | timed out |
| group/loomy | short_qa | openai_chat | 200 | 4135 | 2942 | 63 | 3005 | HTTP 429 表示请求频率过高，服务器因限流而拒绝处理该请求，提示客户端稍后再试。 |
| group/loomy | short_qa | openai_stream | 200 | 3701 | - | - | - | **HTTP 429 表示请求过于频繁，服务器因限流（Too Many Requests）暂时拒绝处理，要求客户端在稍后 |
| group/loomy | short_qa | anthropic_messages | 200 | 3564 | 574 | 54 | - | HTTP 429 表示请求过于频繁，服务器因限流而暂时拒绝处理该请求，提示客户端需降低请求速率后重试。 |
| group/loomy | short_qa | responses | 200 | 4371 | 2942 | 66 | 3008 | HTTP 429 表示客户端请求过于频繁，已超出服务器允许的速率上限，服务器据此主动限制请求，要求客户端在后续重试前先等 |
| group/loomy | json_out | openai_chat | 200 | 3170 | 2945 | 31 | 2976 | {"status":"ok","code":0} |
| group/loomy | code | openai_chat | 200 | 12770 | 2949 | 196 | 3145 | ```python def is_pal(s):     """判断字符串 s 是否为回文（忽略大小写，可选去空格参数） |
| group/loomy | reason | openai_chat | None | None | - | - | - | timed out |


## 超时用例重跑（超时放宽到 300s）

| 组 | 用例 | HTTP | 延迟 | prompt | completion | reasoning | total | 结果 |
|---|---|---|---|---|---|---|---|---|
| group/dumate-tonight | reason | 200 | 176546 ms | 2631 | 16846 | 16822 | 19477 | 返回「无法保证：一个只能答是/否的问题只有两种答案，区分不了三个盒子的位置。」 |
| group/loomy | reason | - | - | - | - | - | - | 300s 仍 timed out |

## 发现

1. **三组 × 四协议全部打通**：OpenAI chat（非流式）、OpenAI 流式 SSE、Anthropic `/v1/messages`、Responses `/v1/responses` 在三个今晚到期路由组上均返回 200，协议兼容性验证通过。
2. **推理模型不守 `max_tokens`**：`dumate` 组 reason 用例 `max_tokens=80`，实际 completion 16,846（其中 16,822 是 reasoning tokens），耗时 176s。推理 token 不受 max_tokens 约束，是本次最大的隐性消耗源。
3. **`loomy` 组推理用例 300s 超时**：同一题在 loomy 组未能在 300s 内返回；其余用例（短答/JSON/代码）正常。
4. **prompt 固定开销约 2600–2950 tokens**：三个路由组都带系统提示词，极短请求也要付这笔固定成本。
5. **额度消耗实测**（对比 18:49 首次读数与 19:05 复查）：dumate 我谁敌 已用 9578.23→9579.10（+0.87）；loomy 150****9294 剩余 11264→11256（-8）、157****1251 剩余 12068→12063（-5）；codearts hw157account 已用 300→302（+2），其余 5 个号未变。整体消耗很小，未碰其它池。

## 结论

- 兼容性：三组 × 四协议 20/22 一次通过（2 例超时均为 reason 推理用例，放宽超时后 dumate 通过、loomy 仍超时）。
- 建议：用推理模型时**显式设低 `reasoning_effort` 或换非推理模型**，否则 reasoning tokens 会失控放大消耗。
- 脚本：`tools/eval_expiring_pools.py` 可复跑（`--groups` 指定组，`--out` 出报告）。
