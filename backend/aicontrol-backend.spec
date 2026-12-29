# -*- coding: utf-8 -*-
# PyInstaller 打包配置：python -m PyInstaller aicontrol-backend.spec （在 backend/ 目录下执行）
# 产出 dist/aicontrol-backend/ —— tools/build_desktop.py 会把入口 exe 拷进 Tauri 资源目录
import os

block_cipher = None

a = Analysis(
    ["desktop_main.py"],
    pathex=[os.path.abspath(".")],
    binaries=[],
    # 面板静态文件随包分发，运行时从 sys._MEIPASS/frontend/dist 读取
    datas=[(os.path.join("..", "frontend", "dist"), "frontend/dist"),
           # 客户端定位配置（可接管哪些客户端、怎么操作它们的界面）随包分发，运行时按 __file__ 找
           (os.path.join("app", "channels", "specs"), os.path.join("app", "channels", "specs")),
           # 切换用客户端定位配置（登录态文件清单、残留文件、探测与校验方式）同样随包分发
           (os.path.join("app", "switcher", "clients"), os.path.join("app", "switcher", "clients")),
           # 网关成本核算的内置价格目录（静态 JSON，离线可用）
           (os.path.join("app", "gateway", "pricing.json"), os.path.join("app", "gateway"))],
    hiddenimports=[
        "app.main",
        "app.api.accounts", "app.api.actions", "app.api.backup", "app.api.checkins", "app.api.dashboard",
        "app.api.host", "app.api.inbound", "app.api.login", "app.api.lottery", "app.api.notify", "app.api.platforms",
        "app.api.tasks",
        # 数据导出（CSV / JSON）：签到记录 / 积分流水 / 到期记录 / 账号清单，默认脱敏
        "app.services.data_export", "app.api.export",
        "app.api.proxies", "app.api.sync",
        "app.adapters.mock", "app.adapters.registry",
        # 真实签到适配器：工厂按平台名查表构造，静态分析看不到，显式列出防漏
        "app.adapters.base", "app.adapters.factory", "app.adapters.http", "app.adapters.credentials",
        # 鉴权 / 续期失败的三段式分类（被吊销 / 临时失败 / 已过期）：适配器与服务层共用
        "app.adapters.authfail",
        "app.adapters.entries", "app.adapters.refresh_guard", "app.adapters.modelscope", "app.adapters.catpaw", "app.adapters.qwenwork", "app.adapters.officeace",
        "app.adapters.mirasim", "app.adapters.loomy", "app.adapters.zcode", "app.adapters.session_quota",
        "app.adapters.trae", "app.adapters.workbuddy", "app.adapters.qoder", "app.adapters.badazi",
        "app.adapters.doubao", "app.adapters.doubao_browser", "app.adapters.lobsterai", "app.adapters.zhipu",
        "app.adapters.minimax", "app.adapters.codearts",
        "app.adapters.local", "app.adapters.generic", "app.adapters.client",
        # 任务体系：动作入口、成长中心设置、按账号的执行锁；积分中心的快照 / 趋势 / 待办；
        # 自定义平台与加密备份由面板按需调用，同样列出来防漏
        "app.services.runner", "app.services.growth_policy", "app.services.locks", "app.services.credit_service",
        # F132 每日签到状态面板：按日期聚合签到记录（api.checkins 调用）
        "app.services.checkin_board",
        # 签到失败的退避重试策略（checkin_service 顶层导入；集中次数上限 / 间隔 / 分级）
        "app.services.checkin_retry",
        # 面板一键补跑：准入判定（看板 / 任务列表 / 接口共用）、执行与幂等窗口、四个补跑接口
        "app.services.rerun_policy", "app.services.rerun_service", "app.api.rerun",
        "app.services.checkin_board", "app.services.checkin_history",
        # 签到质量报表（api.checkins 的 /api/checkins/quality 调用）：近 N 天分平台成功率 / 失败分类 / 耗时 / 重试
        "app.services.checkin_quality",
        # 今日签到结论的单一真源（健康摘要 / 总览统计卡 / 待办三处共用）；不登记会在桌面打包里漏掉
        "app.services.checkin_tally",
        # 近 N 天趋势（余额 / 签到成功率 / 到期积分，api.trends 调用；未知日 value=null）
        "app.services.trends", "app.api.trends",
        "app.services.custom_service", "app.services.backup_service", "app.services.proxy_service",
        # F02 补 本地抓包代理（MITM）与它的接口：按需由面板调用
        "app.services.capture_proxy", "app.api.capture",
        # F43 补 HTTPDNS（DoH）：适配器 JsonClient / 网关上游 / 模型配额探测共用
        "app.services.httpdns",
        # F104 云端同步（WebDAV）：由定时备份作业和面板的管理员接口调用
        "app.services.sync_service",
        # F98 配额卡 / 入站回调：面板的配额卡接口与 /api/inbound/event 用到
        "app.services.quota_card", "app.services.inbound",
        # F121 千问办公任务中心：api 由 main 导入，services 由 runner 的 qwen_tasks 动作按需 import
        "app.api.qwen_tasks", "app.services.qwen_tasks",
        # 小浣熊每日任务：api 由 main 导入，services 由 runner 的 xhx_tasks 动作按需 import
        "app.api.xhx_tasks", "app.services.xhx_tasks",
        # 定时作业总览：调度器作业的名字 / 周期 / 下次运行 / 上次结果与耗时 / 连续失败（api 由 main 导入）
        "app.api.jobs", "app.services.job_overview",
        # 任务可视化统一总览（WorkBuddy 成长任务 / 千问办公 / 小浣熊）
        "app.api.task_visualization", "app.services.task_visualization",
        # F131 千问办公：从本机浏览器登录态导入（不装扩展）——浏览器 Cookie 只读 + 扫描/导入服务
        "app.api.qwen_browser", "app.services.qwen_browser_import", "app.adapters.browser_cookies",
        # 通道层（P7）：宿主能力矩阵、通道选择、CDP 接管、界面点击、进程密钥、本机 RPC、截图留证
        "app.services.host", "app.services.channel_service", "app.services.health",
        # 每日账目自检的异常清单 + 单条幂等重算（api 由 main 导入，services 由 api.checkins 按需 import）
        "app.services.audit_items",
        # 账号健康总览（api 由 main 导入）：凭据状态 / 最后成功鉴权 / 近 N 天签到成功率 / 余额与来源 / 到期
        "app.api.health_overview", "app.services.account_health",
        # 一键体检：六类现状聚合成一份可粘贴的 Markdown（api 由 main 导入，cli 是 python -m app.tools.health_report）
        "app.api.health_report", "app.services.health_report", "app.services.report_text",
        "app.tools.health_report",
        # 一键诊断（2026-12-29）：凭据 / 签到 / 演练 / 作业 / 性能五块合成一条命令的结果，
        # services 由 CLI 与以后的接口调用，入口是 python -m app.tools.doctor
        "app.services.doctor_report", "app.tools.doctor",
        # 日报（2026-12-29）：services.daily_rollup 是日报尾部三块昨日结论的取数实现（由 services.notifier
        # 按需 import，静态分析看不到），app.tools.daily_report 是 python -m 的 Markdown 命令行入口
        "app.services.daily_rollup", "app.tools.daily_report",
        # 备份还原演练（2026-12-29）：只读核对 manifest + 临时库里还原对账；worker 是被 services.backup_drill
        # 以 python -m app.tools.backup_drill_worker 起的子进程，静态分析看不到，必须显式登记
        "app.services.backup_drill", "app.tools.backup_drill", "app.tools.backup_drill_worker",
        # 凭据告警未读台账（2026-12-29）：首页告警条的唯一数据源，没有通知渠道时的唯一出口
        "app.api.credential_alerts", "app.services.cred_alert_center",
        # 续期成功率统计（2026-12-29）：按平台与账号统计近 7/30 天续期成败与错误码分布，
        # 入口是 python -m app.tools.cred_renew_stats（静态分析看不到，显式登记）
        "app.services.cred_renew_stats", "app.tools.cred_renew_stats",
        "app.channels.cdp", "app.channels.clients", "app.channels.evidence", "app.channels.gui",
        "app.channels.keys", "app.channels.procs", "app.channels.takeover",
        # 网关（P8）：路由、选号、Key、用量与四个上游适配都是按需 import，静态分析看不到
        "app.gateway.server", "app.gateway.pool", "app.gateway.keys", "app.gateway.usage",
        "app.gateway.internal", "app.gateway.config", "app.gateway.quota_probe", "app.gateway.pricing",
        # P0-2 本机客户端配置一键接入（Claude Code / Codex）与备份恢复
        "app.services.client_config",
        "app.gateway.upstreams.workbuddy", "app.gateway.upstreams.trae",
        "app.gateway.upstreams.qoder", "app.gateway.upstreams.codearts", "app.gateway.upstreams.badazi",
        # 登录态切换（P9）：快照库、六步流程、定位配置加载与身份探测按需 import；mutex 是切号与后台作业的互斥
        "app.api.switcher", "app.switcher.profiles", "app.switcher.flow", "app.switcher.locator",
        "app.switcher.identity", "app.switcher.sync", "app.switcher.mutex",
        # 多用户与服务端形态（P11）：owner 隔离重写、鉴权服务、会话、审计、管理员接口
        "app.db_scope", "app.services.auth", "app.api.auth", "app.api.admin",
        # 浏览器兜底（P10）：系统浏览器启动、页面内请求、模板驱动的浏览器适配器、登录接口
        "app.channels.browser", "app.adapters.browser", "app.api.browser",
        # 浏览器登录：各平台的登录流程与公共部件（回调监听、调试协议、登录窗口）；
        # F100 的 logins.host（应用内登录页的宿主会话）与原生挂钩 services.device 只在安卓壳里被用到，一并列出
        "app.services.login_service", "app.services.credential_service", "app.services.device",
        # 凭据活性探针（凭据面板 / 巡检按需 import）：最后成功鉴权与「吊销 / 疑似 / 临时失败」三态判定
        "app.services.credential_probe",
        # ZCode provider 对齐的只读判定（每日凭据前瞻按需 import；tools/check_zcode_provider_alignment.py 也用它）
        "app.services.zcode_provider_check",
        # provider 家族/套餐对齐的「只算不写」预览（面板接口 /api/switcher/zcode/provider-dryrun 用它）
        "app.services.provider_dryrun",
        "app.services.session_source", "app.services.session_writers", "app.services.process_lock",
        "app.logins.base", "app.logins.manager", "app.logins.installation", "app.logins.trae",
        "app.logins.qoder", "app.logins.workbuddy", "app.logins.cdp", "app.logins.browser", "app.logins.host",
        # MiniMax 自己的设备授权（client mcode-public + PKCE），不借客户端登录态
        "app.logins.minimax",
        # 华为云授权码登录（CodeArts / OfficeAce 共用的回环首授权）
        "app.logins.huawei",
        # APScheduler / uvicorn 按字符串动态导入，显式列出防漏
        # （3.11 起 executors/default.py 并入了 base.py，旧名字会让打包多一条"找不到"的告警）
        "apscheduler.triggers.cron", "apscheduler.triggers.date", "apscheduler.jobstores.memory",
        "apscheduler.executors.base", "apscheduler.executors.pool",
        "uvicorn.logging", "uvicorn.loops.auto", "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets.auto", "uvicorn.lifespan.on",
        "tzlocal", "tzdata", "socksio",
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=["pytest", "tkinter", "unittest"],
    cipher=block_cipher,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,   # 目录模式：启动比单文件快，SQLite/WAL 也更稳
    name="aicontrol-backend",
    debug=False,
    strip=False,
    upx=False,
    # console=True：就绪协议走 stdout 管道，windowed 模式下 PyInstaller 会把 stdout 变成空设备。
    # 无黑框由 Tauri 壳负责：子进程用 CREATE_NO_WINDOW 创建。
    console=True,
)

coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="aicontrol-backend")
