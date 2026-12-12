<p align="center">
  <img src="desktop-tauri/app-icon/app-icon.png" width="128" alt="aiControl"/>
  <h1 align="center">aiControl · AI 签到管理平台</h1>
  <p align="center">
    可视化面板 + 多账号自动签到引擎<br/>
    Windows / macOS / Linux（Tauri 2）· Android（APK）· 浏览器
  </p>
</p>

<p align="center">
  <a href="https://github.com/wearetheone777/aiControl/actions/workflows/build.yml"><img src="https://github.com/wearetheone777/aiControl/actions/workflows/build.yml/badge.svg" alt="build"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT"/></a>
  <img src="https://img.shields.io/badge/python-3.10+-blue" alt="python"/>
  <img src="https://img.shields.io/badge/platform-windows%20%7C%20macos%20%7C%20linux%20%7C%20android-lightgrey" alt="platform"/>
</p>

> `wearetheone777` 替换为你的 GitHub 用户名后徽章即生效；预编译安装包在 [Releases](../../releases) 页（推送 `v*` tag 由 Actions 自动产出四平台产物）。

---

一个本机常驻的 AI 平台签到管理台：每日自动签到、积分流水与余额校准、过期红色预警（QQ 邮箱 + 飞书 + 系统通知）、cron 任务编排与断跑补跑、积分抽奖，并为国内主流 AI 平台预留可插拔适配器。

**一套 Python 后端跑遍四端**——不是重写四遍，是同一份代码分别装进 Tauri 壳、Chaquopy APK 和浏览器：

| 端 | 形态 | 说明 |
|---|---|---|
| Windows / macOS / Linux | Tauri 2 桌面应用（约 15 MB） | Rust 壳拉起 Python 后端子进程，窗口加载本地面板，单实例、关窗回收 |
| Android | APK（约 44 MB，arm64-v8a / x86_64） | [Chaquopy](https://chaquo.com/chaquopy/) 内置 CPython 3.12 与全部依赖，前台服务常驻 + WorkManager 补跑 + 开机自启 |
| 任意平台 | 浏览器模式 | `./start.sh` / `start.bat`，零壳，自动建环境开面板 |

## 界面

<table>
  <tr>
    <td><img src="docs/screenshots/dashboard.png" alt="总览"/></td>
    <td><img src="docs/screenshots/accounts.png" alt="账号详情"/></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/credits.png" alt="积分中心"/></td>
    <td><img src="docs/screenshots/tasks.png" alt="任务可视化"/></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/lottery.png" alt="抽奖面板"/></td>
    <td><img src="docs/screenshots/settings.png" alt="通知与平台"/></td>
  </tr>
</table>

手机宽度（≤600px）自动切换底部标签栏布局，APK 内即此形态：

<img src="docs/screenshots/mobile.png" alt="移动端" width="900"/>

## 核心能力

- **签到引擎**：`probe → checkin → balance` 分层，账号+日期唯一键幂等（重复跑不重复加分），登录失效自动标记账号
- **积分账本**：每笔流水记录增减与平台真实余额；余额对不上（在别处消费过）自动补一条 `adjust` 校准流水
- **过期预警**：≤3 天紧急 / ≤7 天预警（阈值面板可调），同一笔积分只提醒一次；QQ 邮箱 HTML 邮件 + 飞书红色卡片 + 安卓系统通知三路推送
- **任务编排**：cron 表达式、启停、执行日志；设备休眠/关机错过的任务，启动时自动补跑（当天 20 小时内），安卓端另有 WorkManager 定时唤醒
- **抽奖面板**：活动配置、权重奖品池、一键抽奖、消耗/中奖记录
- **凭据安全**：账号凭据与通知密钥 Fernet 加密落库；本地 API 带随机令牌，同机其他进程无法访问

## 快速开始

### 桌面应用

```bash
python tools/setup_desktop.py --install    # 一次性：Rust 工具链 + 检查 MSVC / WebView2
python tools/build_desktop.py              # 开发构建（后端用仓库 venv，改代码即生效）
python tools/build_desktop.py --bundle     # 出安装包 → dist/aiControl_*-setup.exe / .dmg / .deb
python tools/verify_desktop.py --exe <安装后的 exe>   # 装完自检
```

### Android APK

```bash
python tools/setup_android.py    # 一次性：JDK 17 / Android SDK / Gradle 装进 .toolchain/，不碰系统环境
python tools/build_apk.py        # → dist/aiControl-<版本>-release.apk（自动同步源码 + 校验产物）
adb install -r dist/aiControl-1.0.0-release.apk
```

要求 Android 8.0+。构建脚本会把 `backend/app` 与 `frontend/dist` 同步进工程，并校验 APK 内容（Python 运行时 / 后端模块 / cryptography 原生扩展 / 面板文件）。

### 浏览器模式

```bash
./start.sh          # Windows 双击 start.bat，macOS 双击 start.command
```

首次运行自动建 `backend/.venv` 并装依赖，打开 **http://127.0.0.1:8123**。参数：`--port`（被占自动顺延）、`--data-dir`、`--tz`、`--no-browser`。

首次启动自动建库并写入示例数据（4 账号 / 2 任务 / 1 抽奖），面板即刻可玩。

## 通知配置

推荐在「通知与平台」页直接填表保存（安卓端只能这样配）：SMTP 服务器/账号/授权码/收件人、飞书 Webhook 与加签密钥、紧急/预警阈值。密钥 Fernet 加密存库，界面只回显"已设置"。

桌面/浏览器模式也可用环境变量（面板保存过的项优先）：

```bash
AICTRL_SMTP_USER=你的QQ号@qq.com  AICTRL_SMTP_PASSWORD=邮箱授权码   # 不是登录密码
AICTRL_MAIL_TO=接收邮箱@qq.com
AICTRL_FEISHU_WEBHOOK=https://open.feishu.cn/open-apis/bot/v2/hook/xxx
AICTRL_FEISHU_SECRET=加签密钥            # 可选
AICTRL_EXPIRE_CRITICAL_DAYS=3  AICTRL_EXPIRE_WARN_DAYS=7
AICTRL_TZ=Asia/Shanghai  AICTRL_DRY_RUN=0  AICTRL_TOKEN=随机串
```

QQ 邮箱授权码：邮箱设置 → 账户 → 开启 SMTP 服务生成。飞书：群设置 → 群机器人 → 自定义机器人。保存后点「发送测试」验证送达；未配置时通知记为 `skipped`，不影响其他功能。

## 平台适配器

33 个国内主流 AI 平台已注册（面板内可见分级），**当前全部走 MockAdapter 演示全链路**——不虚报真实接口支持：

- **已验证（13）**：豆包、WorkBuddy、Trae、智谱清言、MiniMax、CodeArts、扣子、ima、Qoder、百度搭子等——有开源参考实现
- **待验证（20）**：文心一言、通义千问、Kimi、DeepSeek、腾讯元宝、讯飞星火等——已预留适配器位

接入真实平台：

1. `backend/app/adapters/` 新建类，继承 `BaseAdapter`，实现 `probe/checkin/balance`（可选 `claim/reconcile/lottery`）
2. `factory.py` 的 `get_adapter()` 按平台 key 注册
3. 面板添加账号（凭据 JSON，自动加密）
4. 单测覆盖后把 `registry.py` 该平台标 `verified=True`

纯 Python 适配器无需改安卓工程即可进 APK。机制调研融合了这些开源项目：

| 项目 | 借鉴机制 |
|---|---|
| `l-da-da/credit-board` (MIT) | probe→checkin→claim→balance 分层、能力标记 |
| `BorisSun0424-boop/zaoba` (MIT) | 主跑+补跑调度、dry-run、登录态持久化 |
| `Minatoxiaohu/agent-auto-signin` | 纯 HTTP 适配器、幂等返回 |
| `luoleiyong/TraeAutoCheckin` | Trae 凭据/token 刷新、多账号 |
| `baidang201/agent-checkin-automation` | 只读 probe→幂等写→失败不重试 |

## 架构

```
aiControl/
├── backend/                  # 唯一后端（纯 Python，无编译依赖）
│   ├── app/                  #   Starlette + 标准库 sqlite3 + APScheduler
│   │   ├── adapters/         #   平台适配器层（可插拔）
│   │   ├── services/         #   签到 / 积分 / 过期 / 通知 / 调度 / 设置
│   │   └── api/              #   REST 路由
│   ├── desktop_main.py       #   桌面入口（Tauri 壳子进程，AIC_READY 协议）
│   └── tests/                #   27 项黑盒测试
├── frontend/dist/            # 零构建原生 JS 面板（桌面/手机自适应）
├── desktop-tauri/src-tauri/  # Tauri 2 壳：Rust 管理后端进程 + 窗口 + NSIS
├── android/                  # Gradle + Chaquopy 壳：前台服务 + WebView + WorkManager
├── tools/                    # setup/build/verify 脚本（安卓与桌面各一套）
└── .github/workflows/        # Actions：APK + NSIS + dmg + deb/AppImage 四平台产物
```

为什么后端不用 FastAPI/SQLAlchemy：安卓端 Chaquopy 的包仓库没有 pydantic-core（Rust 扩展）和 SQLAlchemy 的 wheel——纯 Python + sqlite3 标准库才能一套代码进 APK。

## CI / Releases

推送 `v*` tag（或手动 Dispatch）触发 [`.github/workflows/build.yml`](.github/workflows/build.yml)：android（ubuntu + Chaquopy）与 desktop 三平台矩阵并行构建，产物挂到 GitHub Release。本地工具链（`.toolchain/`，约 1.6 GB）只在需要本地打包时才安装。

## 开发

```bash
cd backend && python -m pip install -r requirements.txt
python -m pytest tests -q     # 27 项：签到幂等 / 余额校准 / 过期去重 / 通知留痕 /
                              # 抽奖 / 补跑 / 面板设置存取 / API 令牌 / 嵌入式服务
```

已实测（Windows 11）：桌面端到端（壳→后端→窗口→令牌 401→强杀后 1s 回收→单实例转发）、NSIS 静默安装、APK 构建与内容校验、面板六页桌面 1280px / 手机 390px 渲染、通知配置保存校验清除、端口冲突顺延、启动补跑。

**已知边界**：APK 真机运行未验证（无可用设备/模拟器）；macOS/Linux 产物由 CI 生成、本机未跑；各端数据独立不互通（无同步）；release APK 使用调试证书签名；macOS 包未做公证。

## License

[MIT](LICENSE)
