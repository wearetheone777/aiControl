# aiControl · AI 签到管理平台

可视化面板 + 多账号自动签到引擎。覆盖账号详情、每日签到与积分变化、积分流水、过期红色预警（QQ 邮箱 + 飞书 + 手机系统通知）、可编排自动化任务、积分抽奖，并预留国内主流 AI 平台的可插拔适配器。

**多端同一套代码**：桌面端为 **Tauri 2** 应用（Rust 壳 + WebView2/WKWebView，Windows / macOS / Linux），Android 打包成 APK——后端是同一份纯 Python（Starlette + 标准库 sqlite3），APK 用 [Chaquopy](https://chaquo.com/chaquopy/) 把 CPython 3.12 和后端一起装进手机；桌面壳把后端作为子进程拉起，窗口加载本地面板。不想装壳时也可以直接用浏览器模式（`run.py`）。

## 快速启动

### Tauri 桌面应用（推荐）

```bash
# 一次性环境（缺什么装什么）：
python tools/setup_desktop.py --install     # Rust 工具链 + 检查 MSVC / WebView2
# 开发构建（后端用仓库 venv，改代码即生效）：
python tools/build_desktop.py
#   → desktop-tauri/src-tauri/target/debug/aicontrol-desktop.exe 双击运行
# 出安装包：
python tools/build_desktop.py --bundle
#   → dist/aiControl_1.0.0_x64-setup.exe（NSIS，约 15MB，含 PyInstaller 打包的独立后端）
# 装完自检（壳→后端→窗口→令牌→进程回收）：
python tools/verify_desktop.py --exe "$LOCALAPPDATA/aiControl/aicontrol-desktop.exe"
```

macOS / Linux 同一条命令（`--bundle` 分别产 dmg / deb+AppImage，需系统自带 clang / gcc）。

### 浏览器模式（零壳，三平台）

```bash
./start.sh            # 或 Windows 双击 start.bat / macOS 双击 start.command
```

首次运行自动在 `backend/.venv` 建虚拟环境并装依赖，然后打开浏览器访问 **http://127.0.0.1:8123**。常用参数：

```bash
python run.py --port 9000          # 指定端口（被占用时自动顺延）
python run.py --data-dir D:/aic    # 数据目录（默认 backend/data）
python run.py --tz Asia/Tokyo      # "今天"按哪个时区算（默认 Asia/Shanghai）
python run.py --no-browser         # 不自动开浏览器
```

首次启动自动创建 SQLite 库、Fernet 密钥、4 个示例账号、2 个定时任务、1 个抽奖活动。设备休眠/关机错过的任务，启动时自动补跑（当天 20 小时内有效）。桌面应用的数据在系统应用数据目录（Windows 为 `%APPDATA%\com.aicontrol.desktop\data`），与浏览器模式相互独立。

## 安卓 APK

```bash
python tools/setup_android.py    # 一次性：JDK 17 / Android SDK / Gradle 装进 .toolchain/，不碰系统环境
python tools/build_apk.py        # 产出 dist/aiControl-<版本>-release.apk（约 44 MB）
python tools/build_apk.py --debug            # 可 chrome://inspect 调试 WebView 的包
python tools/build_apk.py --abi arm64-v8a    # 只打一个 ABI，体积约省一半
```

构建脚本自动把 `backend/app` 同步进 APK 的 Python 源集、`frontend/dist` 同步进 assets，并校验产物（Python 运行时、后端模块、cryptography 原生扩展、面板文件）。安装：

```bash
.toolchain/android-sdk/platform-tools/adb.exe install -r dist/aiControl-1.0.0-release.apk
```

APK 行为：前台服务常驻（通知栏可见）→ 进程内启动 Python 面板 → WebView 加载 `127.0.0.1`；本地 API 带随机令牌，其他 App 无法访问；WorkManager 在下一个调度点唤醒补跑，开机自启。手机系统通知会推送过期预警。

**已知限制**：APK 在各设备上单机独立运行，数据不互通；本次构建在 Windows 上完成，真机安装运行未验证（无可用设备/模拟器）。要求 Android 8.0+，arm64-v8a / x86_64。

## 面板功能

| 页面 | 内容 |
|---|---|
| 总览 | 账号数、今日签到成功/失败、今日积分、7 天内过期积分、7 日趋势图、过期清单 |
| 账号详情 | 每账号今日签到状态、获得积分、签到前/后积分、累计/连续签到天数、成功失败清单、明细弹窗 |
| 积分中心 | 流水明细（时间/变动/余额/原因）、过期清单（红≤7天、橙≤30天、通知状态） |
| 任务可视化 | cron 任务列表、启停、下次运行时间、步骤编排、立即运行、执行日志 |
| 抽奖面板 | 抽奖活动、奖品池、消耗积分、一键抽奖、中奖记录 |
| 通知与平台 | 通知配置表单、测试邮件/飞书卡片、通知记录、平台支持清单 |

顶栏「立即签到」「过期检查」可手动触发全链路。手机宽度（≤600px）自动切换为底部标签栏布局。

## 配置通知

推荐直接在「通知与平台」页填表保存（安卓端只能这样配）：QQ 邮箱的 SMTP 服务器/账号/授权码/收件人、飞书 Webhook 与加签密钥、紧急/预警阈值。授权码、Webhook 用 `data/.secret.key` Fernet 加密后存库，界面只回显"已设置"。

桌面端也可以用环境变量（未被面板覆盖时生效）：

```bash
AICTRL_SMTP_HOST=smtp.qq.com  AICTRL_SMTP_PORT=465
AICTRL_SMTP_USER=你的QQ号@qq.com  AICTRL_SMTP_PASSWORD=邮箱授权码   # 不是登录密码
AICTRL_MAIL_TO=接收邮箱@qq.com
AICTRL_FEISHU_WEBHOOK=https://open.feishu.cn/open-apis/bot/v2/hook/xxx
AICTRL_FEISHU_SECRET=加签密钥        # 可选，机器人开了签名校验才填
AICTRL_EXPIRE_CRITICAL_DAYS=3       # ≤3天：红色紧急
AICTRL_EXPIRE_WARN_DAYS=7           # ≤7天：黄色预警并发通知
AICTRL_MORNING_CRON="0 8 * * *"     # 种子任务时间
AICTRL_DRY_RUN=0                    # 1=只探测不加分
AICTRL_TOKEN=随机串                 # 设置后 API 需带 X-AIC-Token 请求头（安卓端自动）
```

保存后点「发送测试」验证送达。未配置时通知记录显示 `skipped`，不影响其他功能。同一笔积分的同一级别只提醒一次。

## 架构与目录

```
aiControl/
├── run.py                     # 浏览器模式启动器（三平台通用：建环境→查端口→起服务→开浏览器）
├── start.bat / start.sh / start.command
├── backend/
│   ├── app/
│   │   ├── config.py          # 环境变量 + 时区
│   │   ├── db.py              # 标准库 sqlite3：建表 / 线程本地连接 / tx
│   │   ├── web.py             # Starlette 路由封装 + API 令牌中间件
│   │   ├── security.py        # 凭据与密钥 Fernet 加解密
│   │   ├── server.py          # 嵌入式启动（壳/安卓调用）
│   │   ├── adapters/          # 签到适配器层（probe/checkin/balance/…，可插拔）
│   │   │   └── registry.py    # 33 个平台注册表（13 已验证 / 20 待验证）
│   │   ├── services/          # 签到编排 / 积分 / 过期 / 通知 / 调度 / 面板设置 / 设备挂钩
│   │   ├── api/               # REST 路由
│   │   └── main.py            # Starlette 入口 + 生命周期（建表→种子→调度→补跑）
│   ├── desktop_main.py        # 桌面端入口（Tauri 壳以子进程启动，AIC_READY 协议）
│   ├── aicontrol-backend.spec # PyInstaller 打包配置（--bundle 用）
│   └── tests/                 # 27 项：API 固化 + 业务链路
├── frontend/dist/             # 零构建原生 JS 面板（桌面/手机自适应）
├── desktop-tauri/             # Tauri 2 桌面壳
│   └── src-tauri/
│       ├── src/main.rs        # 拉起/回收后端、建窗口、关窗退出
│       ├── src/backend.rs     # 子进程管理 + 就绪协议解析
│       ├── tauri.conf.json    # 打包配置（NSIS / 资源 / 图标）
│       └── capabilities/      # 权限（仅 core:default，面板走本地 HTTP）
├── android/                   # Gradle 工程：Java 壳 + Chaquopy
│   └── app/src/main/
│       ├── java/com/aicontrol/app/   # 前台服务 / WebView / WorkManager / 开机自启 / 桥
│       └── python/bootstrap.py       # APK 内 Python 入口（设环境→起服务→run_due）
└── tools/
    ├── setup_desktop.py       # 桌面构建环境检查/安装（Rust 走 rsproxy 镜像 + MSVC + WebView2）
    ├── build_desktop.py       # 桌面构建：dev（cargo build）/ --bundle（PyInstaller + NSIS）
    ├── make_icons.py          # 应用图标生成（Pillow → png/ico/icns）
    ├── setup_android.py       # 安卓工具链一键安装（JDK/SDK/Gradle → .toolchain/）
    └── build_apk.py           # 同步源码 → gradle assemble → 校验 APK 内容
```

## GitHub 项目融合

方案调研并融合了以下开源项目的机制（当前全部平台走 MockAdapter 演示全链路，真实接口需提供账号凭据逐个接入）：

| 项目 | 借鉴机制 |
|---|---|
| `Minatoxiaohu/agent-auto-signin` | 纯 HTTP 适配器、幂等返回、本机凭据读取 |
| `l-da-da/credit-board` (MIT) | probe→checkin→claim→balance 分层、能力标记、CDP/GUI 通道 |
| `BorisSun0424-boop/zaoba` (MIT) | 主跑+补跑调度、dry-run、日报、登录态持久化 |
| `luoleiyong/TraeAutoCheckin` | Trae 凭据/token 刷新、多账号 deviceId |
| `baidang201/agent-checkin-automation` | 只读 probe→幂等写→巡检→失败不重试 |

**平台分级**：豆包、WorkBuddy、Trae、智谱清言、MiniMax、CodeArts、扣子、ima、Qoder、百度搭子等 13 个有开源参考实现（标「已验证」）；文心一言、通义千问、Kimi、DeepSeek、元宝、讯飞星火等 20 个未发现可信通用签到仓库（标「待验证」，预留插件位，不虚报支持）。

## 接入真实平台

1. 在 `backend/app/adapters/` 新建适配器，继承 `BaseAdapter`，实现 `probe/checkin/balance`（可选 `claim/reconcile/lottery`），返回 `AdapterResult`。
2. 在 `factory.py` 的 `get_adapter()` 里按 `platform_key` 注册你的类。
3. 面板添加账号，填入平台 key 与凭据 JSON（会被 Fernet 加密存储）。
4. 单测覆盖后把该平台在 `registry.py` 里确认 `verified=True`。

未实装真实接口的平台统一回落到 MockAdapter，保证面板全链路始终可演示。新适配器如果是纯 Python 或已有 Chaquopy 预编译 wheel，无需改安卓工程即可进 APK。

## 验证

```bash
cd backend
python -m pytest tests -q        # 27 项：签到/幂等/余额校准/过期去重/通知载荷与留痕/
                                 # 抽奖/错过任务补跑/面板设置存取/API 令牌/嵌入式服务
```

已实测（Windows）：签到加分与同日幂等、过期预警分级与去重、任务执行日志、面板六页渲染（桌面 1280px 与手机 390px）、通知配置保存/校验/清除、端口冲突自动顺延、启动补跑错过的当日任务、APK 构建与内容校验；Tauri 壳端到端：拉起 venv 后端 → WebView2 窗口 → 无令牌 API 401 → 强杀壳后后端 1 秒内被看门狗回收；PyInstaller 冻结后端独立运行（就绪协议 / 令牌 / 静态面板 / 种子数据）。未执行：macOS/Linux 上的构建与安装、NSIS 安装包装机后运行、APK 真机运行。
