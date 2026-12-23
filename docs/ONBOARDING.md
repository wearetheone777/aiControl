# 新协作者上手指南

> 本文由 2026-12-23「小浣熊积分消耗」任务产出的两份草稿（原 `out-02-onboarding.md` 第一节、`out-03-onboarding-part2.md` 第二节）合并整理，已按当前仓库现状校对。
> 不变的事实、命令与红线以 [AGENTS.md](../AGENTS.md) 为准；会变的进度、基线、候选队列与决策记录以 [ITERATION.md](ITERATION.md) 为准；功能清单与验收见 [FEATURE-BACKLOG.md](FEATURE-BACKLOG.md)。
> 文中配图为 AI 生成的示意图（非面板截图）；真实界面截图在 [screenshots/](screenshots/)，配图来源与清单见 [illustrations/README.md](illustrations/README.md)。

![aiControl 文档配图封面](illustrations/img-41-14-docs-cover.jpg)

## 1. 开工先读什么

先读 `AGENTS.md`，再读 `docs/ITERATION.md`。前者放不变的事实、命令与红线；后者放会变的进度、候选队列与决策记录。这个顺序不要反。

## 2. 项目定位

**aiControl：本机常驻的 AI 平台签到管理台**，包含签到引擎、积分账本、任务编排、通知、CDP / 客户端通道、登录态切换、OpenAI / Anthropic / Codex 兼容 API 网关。核心事实是**一套 Python 后端跑四端**，不是重写四遍。

后端采用纯 Python 依赖：Starlette、标准库 `sqlite3`、APScheduler、httpx、cryptography 等；不引入 FastAPI / SQLAlchemy / pydantic-core 这类带 Rust 扩展或安卓无 wheel 的包（同一份后端要打进 Chaquopy APK）。前端是零构建原生 JS 面板，直接改 `frontend/dist/`，没有 npm 依赖与打包步骤。

## 3. 四端形态

![四端形态示意：桌面、Android、浏览器、Docker 多用户共用一套后端](illustrations/img-43-02-four-ends.jpg)

1. **Tauri 2 桌面端**：壳在 `desktop-tauri/`（Rust），拉起 Python 后端子进程。
2. **Chaquopy Android APK**：壳在 `android/`（Gradle + Chaquopy，内置 CPython 与依赖）。
3. **浏览器端**：零构建原生 JS 面板。
4. **Docker 多用户端**：同一套后端以 Docker 多用户形态运行。

四端共用后端；前端不是 npm 工程，而是 `frontend/dist/` 下的原生 JS / CSS / HTML。

## 4. 目录地图

### 4.1 根目录先建立坐标：后端唯一、面板零构建、双壳与工具文档并列

先按根目录建立坐标，再进具体目录，能避免把该改后端的东西改到壳里、把零构建前端当成 npm 工程。仓库根目录下，`backend/app/` 是唯一后端，技术栈是 Starlette + 标准库 `sqlite3` + APScheduler；`backend/tests/` 是 pytest 测试目录；`frontend/dist/` 是零构建原生 JS 面板；`desktop-tauri/` 是 Tauri 2 壳（Rust）；`android/` 是 Gradle + Chaquopy 壳；`tools/` 放 setup、build、`verify_*.py` 脚本；`docs/` 放功能、计划、联调和迭代文档；`.github/workflows/` 管 CI，其中 `tests.yml` 在改 `backend/**` 时跑 pytest，`build.yml` 在推 `v*` tag 时出四平台产物。第一次进仓库不要只看单个文件，先确认改动属于后端、前端面板、桌面壳、安卓壳、脚本还是文档。

### 4.2 backend/app 分层：按 adapters、api、channels、gateway、switcher、services、logins 识别职责

`backend/app/` 的分层不是目录装饰，而是改代码前必须先确认的边界：

- `adapters/` 放平台适配器；`api/` 放 REST 路由；
- `channels/` 是通道层，覆盖 CDP、界面点击、进程密钥、RPC；
- `gateway/` 是兼容网关；`switcher/` 负责登录态切换；
- `services/` 承载业务服务；`logins/` 负责浏览器登录。

定位需求时先判断它属于平台适配、接口暴露、通道控制、兼容转发、登录态切换、业务编排还是浏览器登录，再决定落点。

后端依赖约束要同时记住：只用纯 Python 依赖；不引入 FastAPI、SQLAlchemy、pydantic-core 等带 Rust 扩展或安卓无 wheel 的包；也不引入 Playwright 或浏览器内核。新增后端模块时，除了放进正确分层，还要同步登记桌面端打包 spec `aicontrol-backend.spec`，否则桌面打包可能漏文件。涉及已有表结构变更时，沿用「老库自动补列」的方式，不让用户手工迁移。日志、面板、通知只输出结论字段；凭据只在 `CredentialStore` 内流转；运行日志出口走 `runlog.redact` 脱敏。这些不是可选风格，而是后端改动的一部分。

### 4.3 frontend/dist：没有 npm 依赖和打包步骤，直接改原生 JS/CSS/HTML

`frontend/dist/` 是零构建前端，直接改原生 JS / CSS / HTML，不要假设存在 npm 依赖或打包步骤。目录里的核心文件包括 `index.html`、`js/{api,app,ui,icons}.js` 和 `css/app.css`（页面级脚本在 `js/pages/`）。前端沿用现有 `api.js` 封装与 `app.js` 的页面渲染方式；新增页面时，要在导航与路由表里登记，而不是只新增一个孤立文件。改面板时先看现有页面如何取数、如何渲染、如何挂导航，再按同一模式接入。因为零构建，提交的就是最终运行文件；不要引入构建产物目录、npm 脚本或额外打包流程。改界面文案要同步中英文词典（`js/i18n-en.js`，见 `tests/test_i18n.py`）。

### 4.4 桌面端与安卓：版本号两处同步，新增后端模块同步打包 spec

只要动版本号，就必须同时检查桌面端与安卓两端，不能只改一处：桌面端版本号在 `desktop-tauri/src-tauri/tauri.conf.json`，安卓端在 `android/app/build.gradle`。若新增后端模块，还要回看桌面端打包 spec `aicontrol-backend.spec` 是否已登记，避免开发环境能跑、桌面产物缺模块；APK 由 `tools/build_apk.py` 自动同步。桌面端和安卓端都是壳，不是业务后端；排查问题时先区分问题在壳的打包/配置、`backend/app` 的业务逻辑，还是 `frontend/dist` 的面板资源。

### 4.5 tools/ 与 docs/：脚本管搭建构建验证，文档管状态、计划、联调和迭代

`tools/` 与 `docs/` 不是附属品：前者负责可重复执行，后者负责留下判断依据。`tools/` 放 setup、build、`verify_*.py` 脚本，搭建、构建和验证优先复用这些脚本，不要把一次性命令散落在提交说明里。`docs/` 各文档用途要分清：`FEATURE-BACKLOG.md` 记功能清单与状态；`PLAN-github-fusion.md` 记分期与每期记录；`REAL-WORLD-VERIFICATION.md` 记真实联调记录；`ANDROID-VERIFICATION.md` 记安卓验证；`DOCKER-VERIFICATION.md` 记 Docker 验证；`ITERATION.md` 是迭代总控。改功能状态、补联调结论、调整测试基线时，去对应文档更新，不要把所有信息塞进一个文件。提交信息沿用现有风格：`feat(scope): …`、`fix(scope): …`、`docs: …`、`test(scope): …`，中文描述写清做了什么、为什么。

### 4.6 测试约定：pytest 本地回放，临时数据目录，新增用例归主题文件

测试先守住三条：本地回放、不打真实接口、不碰用户真实数据。`backend/tests/` 使用 pytest，走本地回放，不打真实接口。测试与冒烟一律用临时数据目录，不要读写用户真实 `backend/data/`。新增用例放进对应主题文件，例如 `test_adapters.py`、`test_p1.py`、`test_gateway_*.py`、`test_runlog.py` 等，并沿用现有 fixture，不要另起一套测试基建。测试总数发生变化时，同步 README 开发一节与 `docs/ITERATION.md` 基线。涉及日志脱敏、凭据流转、面板输出时，测试也要按「只输出结论字段、凭据只在 `CredentialStore` 内、运行日志走 `runlog.redact`」的约定检查，避免把敏感信息带进断言输出或快照。

## 5. 最小上手路径：首次跑测试

1. 进入后端目录，首次安装依赖并做环境自检：

```powershell
cd backend
python -m pip install -r requirements.txt
python -m app.cli doctor
```

2. 跑全量测试：

```powershell
python -m pytest tests -q
```

只跑相关文件更快：`python -m pytest tests/test_xxx.py -q`；但收工前仍要跑全量。改完必须全绿，当前基线见 `docs/ITERATION.md`。

3. 看结果以 pytest 自己的汇总行为准（`N passed`），不要用 `| tail` 等截断把失败和退出码吞掉。

4. 本机 Windows + WSL bash 跑全量会有 1 项环境性失败：`tests/test_deploy_template.py::test_install_script_syntax_and_wiring`，原因是 PATH 上的 `bash` 是 WSL bash，不认 `C:\...` 路径；其余应全绿。不要为它改测试，详情见 `docs/ITERATION.md`「已知坑」。

5. 需要面板 / 接口冒烟时，用 `tools/` 下的脚本（本机需装有 Chrome 或 Edge）：

```powershell
python tools/verify_panel.py --url http://127.0.0.1:8123 --username admin --password ...
python tools/verify_docker.py --base-url http://127.0.0.1:8123
```

其余 `tools/verify_*.py` 按功能各有一份，完整清单见 README「开发」一节。

![任务流水线示意：cron 任务、逐项执行、异常补跑](illustrations/img-41-07-task-pipeline.jpg)

## 6. 第一次提交检查清单

1. 改动是否落在正确目录：后端分层、`frontend/dist`、桌面壳、安卓壳、`tools/` 或 `docs/`，没有把业务逻辑放错层。
2. 新增后端模块是否同步登记 `aicontrol-backend.spec`；涉及前端新页面是否已在导航与路由表登记。
3. 涉及版本号时，是否同步 `desktop-tauri/src-tauri/tauri.conf.json` 与 `android/app/build.gradle`。
4. 测试是否使用临时数据目录、本地回放，不访问真实接口，不读写用户真实 `backend/data/`；新增用例是否放进对应主题文件并沿用 fixture。
5. 测试总数变化是否同步 README 开发一节与 `docs/ITERATION.md` 基线；相关功能状态或联调记录是否更新到对应 `docs/` 文档。
6. 是否遵守日志与凭据约定：日志、面板、通知只输出结论字段，凭据只在 `CredentialStore` 内流转，运行日志出口走 `runlog.redact`；提交信息是否使用约定前缀并用中文写清做了什么、为什么。

## 7. 延伸阅读

- [AGENTS.md](../AGENTS.md)：不变的事实、命令、红线
- [ITERATION.md](ITERATION.md)：迭代总控与当前基线
- [FEATURE-BACKLOG.md](FEATURE-BACKLOG.md)：功能状态与验收
- [REAL-WORLD-VERIFICATION.md](REAL-WORLD-VERIFICATION.md)：真实联调记录与「未验证」清单
- [notes/README.md](notes/README.md)：2026-12-23 小浣熊任务产出的代码审查清单与测试草稿（草稿性质，未改代码）
- [illustrations/README.md](illustrations/README.md)：AI 生成配图的来源与主题清单
