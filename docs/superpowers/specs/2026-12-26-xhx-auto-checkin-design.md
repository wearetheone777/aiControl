# 商汤豌豆荚每日签到全自动（2026-12-26）

## 结论先行

「以前是怎么成功的」= **经官方桌面客户端首页点「领取积分」+ 点「去打卡」→「发送」**，落库通道字段是 `channel=cdp`：

- `checkin_records` **#112**（#41，2026-12-25）：`result=ok / gained=300 / channel=cdp`，
  detail `source=platform_client`、`daily_grant=2026-12-25T04:20:33`、
  同一条的 `earlier` 里留着 03:35:53 的 `failed/manual_claim`（先 HTTP 失败、后客户端成功）。
- `checkin_records` **#113**（#43，2026-12-25）：同上，`channel=cdp`、`daily_grant=05:36:21`。
- `checkin_records` **#86 / #88**（#41 / #43，2026-12-24）：`channel=http`、`result=already`
  ——那天 00:00 平台自动发放了 300，HTTP 只是回读。
- 代码与文档：`services/xhx_desktop.py` 模块注释、`docs/REAL-WORLD-VERIFICATION.md` 第 140 条、
  `docs/FEATURE-BACKLOG.md` F136（#41 点「领取积分」12275→12575、#41/#43 点「去打卡」发今日案例）。

即：**成功路径一直是「HTTP 判状态 → 未到账就用官方客户端真实点击」**，不需要网页滑块，也不需要人工。

## 2026-12-26 00:31–00:45 失败的真实原因（实测证据）

1. **#41 `claim_timeout`（偶发，非路径失效）**
   - 库内 #163：00:35:09→00:38:21、`code=manual_claim`，detail 里 `desktop.code=claim_timeout`、
     余额 11002→11002。
   - 01:00 用同一段代码（`xhx_desktop.claim_daily_points_on`）实机重放：点击后 **5 秒内**
     `daily_state.claimed=true`，余额 **11002 → 11302**。同一按钮、同一账号，说明 00:35 那次是
     「点了但平台没发放」的瞬时失败，而当前实现把它当成了当天的终态人工项。
2. **#43 根本没走客户端**
   - 库内 #164（#43，00:35:31）：detail 里没有 `desktop` 字段，只有适配器 HTTP 的 `manual_claim`。
   - 原因：客户端回退只写在 `services/xhx_tasks.py`（「商汤每日任务」动作）里；「全平台签到」走的是
     `checkin_service.run_checkin → adapter.checkin()`，那条路对 xiaohuanxiong 没有客户端兜底。
3. **「去打卡」找不到按钮 = 用错了 DOM 取文方式（确定性缺陷）**
   - 实机 `document.body.innerText` 只有 310 字，而 `textContent` 有 37585 字；
     首页横幅「打卡抽好礼 / 去打卡」只出现在 `textContent` 里。
   - `_body_text()` 用的是 `innerText` → `"去打卡" in body` 恒为 False → 永远返回
     `case_button_missing`；同一时刻 `page.click_text(["去打卡"])` 是能点到的（已实测返回 "去打卡"）。
   - 02:0x 实测：`click_text` 成功、元素 rect 1041,68 36x16 可见可点，bug 只在「判断有没有这个按钮」这一步。

## 设计

### 1. 每日积分：签到主流程内建客户端兜底（`services/checkin_service.py`）

`_run_checkin` 里 `res = adapter.checkin()` 之后，若：

- `platform == "xiaohuanxiong"`
- `res.result == "failed"` 且 `res.code == "manual_claim"`（HTTP 发放 `granted=false` 且状态仍 claimable）

则调 `xhx_desktop.claim_daily_points(adapter)`：

- 成功 → 重读 `daily_state` + `balance`，产出 `result=ok`、`gained=本次到账`、
  `detail.channel="cdp"`、`source=platform_client`，签到记录 `channel` 落 **cdp**；
- 失败 → 保留 failed，并把客户端真实原因写进 message/detail；瞬时类失败码
  （`claim_timeout` / `claim_button_missing` / `claim_button_not_clickable`）带 `retry_after=900`，
  交给补跑阶梯，而不是「需人工」。

平台账户切换沿用 `xhx_desktop._client_session` 现有语义（**已具备**，本次不重写，只补验证）：
退出运行中的客户端 → 备份 `~/.office-raccoon/agent/config/auth.json` → 写入目标账号令牌 →
启动客户端 → `getWebAuth` 的 JWT `sub` 与目标账号一致才算登录成功 → 用完退出 →
回写续期令牌 → **还原原 auth.json 并比对令牌**。任一步失败抛 `ChannelError`，
`finally` 分支仍会还原。

### 2. 社区今日打卡：修「找不到去打卡」（`services/xhx_desktop.py`）

- `_body_text` 改为取 `textContent`（不回退 `innerText`）——客户端大量节点不在 innerText 里；
  `_composer_text` 同样加 `textContent` 兜底。
- 等按钮出现时**不要每 1.5 秒点一次「首页」**（会把懒加载的横幅反复打断）：改为「先在窗口内等，
  第 5/10/15 个 tick 才轻推一次首页」，并把「文案在但点不到」单独报 `case_button_not_clickable`。

### 3. 瞬时可重试（`services/xhx_tasks.py` + `services/runner.py`）

- 「商汤每日任务」里客户端领取遇到瞬时失败码：状态由 `manual` 改为 `failed` 并带 `retry_after=900`
  （`manual` 不会被补跑阶梯重试，`failed` 会）。
- `runner._xhx_tasks` 把 item 的 `retry_after` 透传进 `AdapterResult`，让 task_service 的补跑阶梯生效。

## 安全边界

- 只动商汤客户端 `auth.json`，且「备份 → 校验身份 → 还原 → 比对」四步齐全；不碰 WorkBuddy 登录态。
- 不新增依赖、不改对外 API 字段、不改版本号 / CI。
- 不伪造社区打卡进度：仍然让客户端自己生成今日案例首轮并上报 `local_turns`。
