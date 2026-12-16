# 真实环境联调记录（P12）

> 目的：把"只在本地回放里跑过"的适配器 / 通道逐步换成真实平台结果。本文只记录结论，不记录令牌、Cookie、昵称或邮箱。
> 最近更新：2026-12-16

## 怎么跑

在 `backend/` 目录（仓库自带 venv）：

```bash
python -m app.cli doctor                 # 先确认环境：数据目录、密钥、数据库、任务、网关
python -m app.cli probe --all            # 只读：登录态 + 余额，不签到、不记账
python -m app.cli probe 5 --json         # 单账号，看详细结果（输出里不含凭据）
python -m app.cli checkin 5              # 真实签到（会写记录；确认后再跑）
python -m app.cli checkin --all          # 全部启用中的账号各签一次
```

- `probe` 只调用只读接口；遇到 token 快到期时可能自动续期（新凭据会写回账号库）。
- 出现 `11128`（请求指纹拦截）或 `11140`（账号受限）立即停止，不改写请求绕过。
- 同一账号一天只跑一次真实签到；重复跑应返回 `already`。

## 结果

| # | 平台 | 版本 | 只读探测 | 签到 | 备注 |
|---|---|---|---|---|---|
| 1 | 豆包 | CN | ok（Mock） | 待跑 | 旧演示账号，P12 已按凭据形状补 `mock` 标记 |
| 2 | 智谱清言 | CN | ok（Mock） | 待跑 | 同上 |
| 3 | Trae | CN | ok（Mock） | 待跑 | 同上；旧数据里平台/别名被改过，仍按演示处理 |
| 4 | MiniMax | CN | ok（Mock） | 待跑 | 平台未实装，走演示 |
| 5 | WorkBuddy | CN | ok，今日未签到 | 本轮不跑 | 真实账号；用户选择先保持只读，签到写路径继续标待验证 |
| 6 | WorkBuddy | CN | no_session | 未跑 | 续期被拒（refreshToken 失效），已在探测时标为 expired；需重新登录后导入 |

## 本轮发现并修复

1. **改名后的旧演示账号被真实适配器当成真号**：P0 起真实平台必须显式写 `"mock": true`，但早期种子账号只按"平台 + 别名"匹配，用户改过别名或平台后匹配不到，探测/签到会报"凭据不可用"。
   - 修复：`seed.retire_demos()` 改为按**凭据形状**匹配已知示例（整份 JSON 相等、且不含 token/cookie 等真实字段），不再依赖别名。
   - 测试：`tests/test_b_tier.py::test_renamed_old_demo_account_still_marked_as_demo`。
2. **`python -m app.cli probe` 只能测一个账号**：联调时逐个敲 ID 太慢，新增 `probe --all [--json]`。
3. **`doctor` 自检**：新增 `app/services/doctor.py`、`GET /api/doctor`、`python -m app.cli doctor`，覆盖数据目录 / 密钥 / 数据库 / 凭据 / 宿主 / 通知 / 任务 / 网关 / 截图 / 时区。

## 还没验证

- WorkBuddy 真实账号的**自动签到写路径**（账号 5，等确认）。
- Trae / Qoder / 百度搭子 / LobsterAI / 智谱清言的真实账号：当前库里没有真实凭据，只有演示账号。需要先在面板或 `python -m app.cli import` 导入后再跑。
- Qoder 国际版"每设备每日一个账号"、Trae 一设备一账号等平台限制：需要对应账号。
- 网关 Trae / Qoder / CodeArts 三个池对真实服务发对话请求（需先有真实账号并开启网关）。
- 登录态切换的写路径（会关闭并重启客户端，需单独安排时间）。

## 记录模板

```
日期：
账号 # / 平台 / 版本：
命令：
结果：ok / already / inactive / no_session / restricted / cooldown / failed / device_rejected
错误码：
结论（适配器问题 / 平台限制 / 凭据问题）：
修复提交：
```
