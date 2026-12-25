# 实施计划：平台适配器剩余健壮性迭代（2026-12-25）

工作树：`.worktrees/feat-adapter-hardening-20251225`，分支 `feat/adapter-hardening-20251225`，基线 `1f14190`。
测试环境：仅在工作树内运行；`AICTRL_DATA_DIR` 一律 `.testdata`；不设 `AICTRL_ALLOW_DATA_RESET`。

**F 编号登记（F190–F193）**：步骤 1（新测试）与步骤 2（实现）的条目一/二/三/四依次对应 F190（适配器脏形状容错）/ F191（各适配器成功码判定统一）/ F192（网络与超时错误分类）/ F193（凭据缺失/过期发请求前短路）。

## 步骤 1：先写回归测试（红）

新增 `backend/tests/test_adapter_hardening_dirty_shapes.py`：
1. trae balance 的 entitlement pack `usage` 为非空字符串/列表时不抛异常，返回失败或按有效包计算，不误报余额。
2. trae status `checked_in: "false"` 不被当作已签；probe 不报 ok、checkin 不发 claim。
3. qoder campaigns 为 int/string/dict 时 probe/checkin/campaigns 均不抛异常，返回 failed/bad_shape 或 error，不发起 claim。
4. qoder HTTP 200 HTML 错误页：probe/checkin failed bad_response，不写积分不报已签。
5. officeace 本地 `{}` / 错误 JSON / bonusSkus 非数组；云端 `{}` / skus 非数组 / 非 JSON → 不报 ok、不报 0 余额。
6. lobsterai HTTP 200 HTML / JSON 数组 / 空 dict → failed bad_response，不当作无活动/已签到。

新增 `backend/tests/test_adapter_hardening_business_codes.py`：
1. trae `{"code": false}`、`{"code": ""}` 失败；`{"code": "0"}`、`{"code": 0.0}` 成功路径。
2. lobsterai `code: ""`、`code: false`、`code: null`、非零 HTTP 200 失败；`"0"`、`"00"`、0.0、缺省成功。
3. doubao `{"code": false}` 与小数码不成功；`"0"`/0.0 成功。
4. zcode `{"code": 0.0}`、`{"code": "00"}` 成功；`success: "false"` 失败。

新增 `backend/tests/test_adapter_hardening_network.py`：
1. officeace 云端 ConnectTimeout / ReadTimeout / ConnectError(refused) / ConnectError(getaddrinfo) / ConnectError(SSL cert) 分类不同 code 且消息可读、均为 cooldown。
2. officeace 云端 429/5xx/4xx/401 映射保持独立可读。
3. officeace claim 401 后续期成功：只发一次 claim（不重发），返回 cooldown auth_refreshed 且带 credential_update。
4. trae claim 401 后续期成功：只发一次 claim，返回 cooldown auth_refreshed 且带 credential_update。
5. lobsterai check_in POST 401 后续期成功：只发一次 POST，返回 cooldown auth_refreshed；GET 401 仍续期重试。

新增 `backend/tests/test_adapter_hardening_credentials.py`：
1. qoder 过期 JWT 无 refresh_token：probe/checkin/balance/campaigns 零请求、no_session expired；过期 JWT 有 refresh_token：先 refresh 再请求。
2. trae 过期 JWT 无 refresh_token：probe/checkin/balance 零请求、no_session expired；有 refresh_token 时可先续期。
3. officeace 云端过期 STS 无可用续期：probe/balance/checkin 零云端请求、no_session expired。
4. 空/缺失凭据：qoder/trae/officeace/doubao/lobsterai 零请求、no_credential。

运行新测试确认按预期失败（红）。

## 步骤 2：实现适配器修复（绿）

1. `trae.py`：`_biz_code`、`_flag`、`_status` 严格解析、`_balance_points` 保护、claim 401 不重发、`_ensure_live_token` 过期短路。
2. `qoder.py`：`campaign_rows` / `select_campaigns` 形状保护、`_probe/_checkin/campaigns/_claim_all` 异常形状明确失败、`_ensure_token` 过期/缺 token 预检。
3. `officeace.py`：本地/云端响应形状校验、网络错误分类、过期预检、云端写请求不重发、响应解析循环保护。
4. `lobsterai.py`：`_code_ok` 统一口径、`_call` 非 JSON 对象失败、`_refresh` 畸形响应不污染拒绝标志、POST 不重发。
5. `doubao.py`：`_code` 拒绝 bool/小数/非法。
6. `zcode.py`：`body_ok` 零值与 success 字符串口径。

逐个条目运行对应新测试并跑相关既有测试，保持既有契约全绿。

## 步骤 3：验证与收尾

1. 工作树内运行受影响主题：`python -m pytest tests/test_adapters.py tests/test_b_tier.py tests/test_codearts_officeace_cloud.py tests/test_s_fix_adapters.py tests/test_adapter_malformed_replies.py tests/test_adapter_hardening_*.py -q`（用全量文件名，PowerShell 不展开通配符）。
2. 工作树内跑全量 `python -m pytest tests -q`，确认仅两项已知环境失败。
3. 清理工作树内临时探针与临时数据目录（保留无需清理；若生成则删除）。
4. `git add` 适配器 + 新增测试 + spec/plan，本地 commit（不 push）。
5. fast-forward 合回本地 dev（若 dev 推进则 rebase），确认主库未触碰、主目录 git status 仍仅两个未跟踪 .testdata-* 目录。
6. 汇报：复现证据、实现要点、测试数字、提交 SHA、工作树路径、查证但不成立清单、待登记条目清单、额度余量。
