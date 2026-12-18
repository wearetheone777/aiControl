# AGENTS.md — aiControl 开发约定

给 AI 编码代理和新协作者：**开工前先读这份，再读 `docs/ITERATION.md`**。这里放不变的事实、命令与红线；`docs/ITERATION.md` 放会变的进度、候选队列与决策记录。

## 项目一句话

aiControl：本机常驻的 AI 平台签到管理台（签到引擎、积分账本、任务编排、通知、CDP / 客户端通道、登录态切换、OpenAI / Anthropic / Codex 兼容 API 网关）。**一套 Python 后端跑四端**：Tauri 2 桌面、Chaquopy Android APK、浏览器、Docker 多用户。

## 目录地图

- `backend/app/` — 唯一后端（Starlette + 标准库 sqlite3 + APScheduler）
  - `adapters/` 平台适配器　`api/` REST 路由　`channels/` 通道层（CDP / 界面点击 / 进程密钥 / RPC）　`gateway/` 兼容网关　`switcher/` 登录态切换　`services/` 业务服务　`logins/` 浏览器登录
- `backend/tests/` — pytest 测试（本地回放，不打真实接口）
- `frontend/dist/` — 零构建原生 JS 面板（`index.html`、`js/{api,app,ui,icons}.js`、`css/app.css`）
- `desktop-tauri/` — Tauri 2 壳（Rust）；版本号在 `desktop-tauri/src-tauri/tauri.conf.json`
- `android/` — Gradle + Chaquopy 壳；版本号在 `android/app/build.gradle`
- `tools/` — setup / build / verify_*.py 脚本
- `docs/` — `FEATURE-BACKLOG.md`（功能清单与状态）、`PLAN-github-fusion.md`（分期与每期记录）、`REAL-WORLD-VERIFICATION.md`（真实联调记录）、`ANDROID-VERIFICATION.md`、`DOCKER-VERIFICATION.md`、`ITERATION.md`（迭代总控）
- `.github/workflows/` — `tests.yml`（改 `backend/**` 跑 pytest）、`build.yml`（推 `v*` tag 出四平台产物）

## 硬约束（别踩）

- 后端只用纯 Python 依赖：Starlette、标准库 sqlite3、APScheduler、httpx、cryptography 等。**不引入 FastAPI / SQLAlchemy / pydantic-core 等带 Rust 扩展或安卓无 wheel 的包**——同一份后端要打进 APK（Chaquopy）。新增依赖前确认 `backend/requirements.txt` 与 `android/app/requirements.txt` 都能用。
- 不引入 Playwright 或浏览器内核。
- 新增后端模块要同步登记桌面端打包 spec（`aicontrol-backend.spec`，见 PLAN 横切事项）；APK 由 `tools/build_apk.py` 自动同步。
- 版本号两处同步：`desktop-tauri/src-tauri/tauri.conf.json` 与 `android/app/build.gradle`（README 里的 APK 文件名跟着改）。
- 前端零构建：直接改 `frontend/dist` 下的原生 JS / CSS / HTML，没有 npm 依赖和打包步骤。

## 开发与验证命令

```powershell
cd backend
python -m pip install -r requirements.txt   # 首次
python -m pytest tests -q                   # 全量；改完必须全绿（当前基线见 ITERATION.md）
python -m app.cli doctor                    # 运行环境自检
```

- 只跑相关文件更快：`python -m pytest tests/test_xxx.py -q`；收工前仍要跑全量。
- **看结果以 pytest 自己的汇总行为准（`N passed`）**，不要用 `| tail` 等截断把失败和退出码吞掉（踩过坑）。
- 本机（Windows + WSL bash）跑全量会有 1 项环境性失败：`tests/test_deploy_template.py::test_install_script_syntax_and_wiring`（PATH 上的 `bash` 是 WSL bash，不认 `C:\...` 路径）；其余应全绿。不要为它改测试，详情见 `docs/ITERATION.md`「已知坑」。
- 面板 / 接口冒烟（本机需装有 Chrome 或 Edge）：
  - `python tools/verify_panel.py --url http://127.0.0.1:8123 --username admin --password ...`
  - `python tools/verify_docker.py --base-url http://127.0.0.1:8123`
  - `python tools/verify_p1.py` 等按功能分脚本；完整清单见 README「开发」一节。
- 需要真实账号 / 真机 / 真实外部端点才能验证的，**不要声称已验证**：在文档里写「未验证：…」。

## 测试约定

- 适配器测试一律本地回放：`backend/tests/fake_platform.py`（`httpx.MockTransport` 模拟状态码与响应体），不打真实接口。
- 测试与冒烟一律用临时数据目录，**不要读写用户真实 `backend/data/`**。
- 新增用例放进对应主题文件（`test_adapters.py`、`test_p1.py`、`test_gateway_*.py`、`test_runlog.py` 等），沿用现有 fixture。
- 测试总数变化时同步 README「开发」一节与 `docs/ITERATION.md` 基线。

## 代码约定

- 平台适配器：`backend/app/adapters/` 新建类继承 `BaseAdapter`，实现 `probe / checkin / balance`（可选 `claim / reconcile / growth / lottery / points_detail`）；在 `factory.py` 的 `REAL_ADAPTERS` 登记（未登记走 `UnimplementedAdapter`）；`registry.py` 补平台条目与说明；`tests/test_adapters.py` 补回放用例。
- 后端分层：路由在 `app/api/`，业务在 `app/services/`，不要把逻辑堆进路由；网关在 `app/gateway/`；通道在 `app/channels/`。
- 前端沿用现有 `api.js` 封装与 `app.js` 的页面渲染方式；新页面在导航与路由表里登记。
- 改既有表结构用「老库自动补列」（见 `gateway_keys` 补列样例），不让用户手工迁移。
- 日志 / 面板 / 通知只输出结论字段；凭据只在 `CredentialStore` 内流转；运行日志出口走 `runlog.redact` 脱敏。

## 文档约定

- `docs/FEATURE-BACKLOG.md`：功能状态与验收的唯一清单。新增条目从 **F107** 起追加编号；做完把状态改 ✅ 并写清验收证据，部分完成写 🟡。
- `docs/PLAN-github-fusion.md`：分期记录，新一期追加 `### Pxx`。
- `docs/REAL-WORLD-VERIFICATION.md`：真实联调按编号追加；没做的写「未验证」。
- `docs/ITERATION.md`：每轮开工先读、收工必更（基线 / 候选队列 / 本轮记录 / 决策 / 已知坑）。
- README 里的功能说明与测试数量随代码同步。

## 红线（任何情况下不做）

- 不写入、不提交任何密钥、token、真实账号凭据、`backend/data/` 或 `data/` 下的用户数据、`.secret.key`。
- 不做批量注册小号、转售额度、绕过平台风控、伪造任务进度、自动破解人机验证、隐身浏览器内核、生成或重置设备标识（设备号只做每账号独立派生）。
- 非 MIT / AGPL / 无许可证来源只借鉴设计、不复制代码；新增参考写进 `THIRD-PARTY-NOTICES.md`。
- 不删用户数据、不做破坏性迁移、不改 CI / 发布流程、不加第三方依赖、不改对外 API / 数据格式 —— 这些**先问用户**。
- 不 push、不改写已有 git 历史、不删分支；只做本地 commit（当前工作分支 `dev`）。

## Git 约定

- 提交信息沿用现有风格：`feat(scope): …`、`fix(scope): …`、`docs: …`、`test(scope): …`，中文描述，写清做了什么、为什么。
- 一个可验收的增量一个 commit；每次 commit 时全量测试是绿的。
