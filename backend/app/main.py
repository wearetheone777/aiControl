"""aiControl 服务入口（Starlette）。桌面启动器与安卓 App 共用同一个 app。

环境变量（安卓端由 bootstrap 在导入前设置）：
  AICTRL_DATA_DIR    数据目录（SQLite、密钥）
  AICTRL_STATIC_DIR  面板静态文件目录；不设则用 项目根/frontend/dist
  AICTRL_TOKEN       设置后 API 需带 X-AIC-Token 请求头（安卓端自动生成）
"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import config
from .db import init_db
from .seed import ensure_daily_lottery, ensure_platform_lotteries, ensure_xhx_daily_task, retire_demos, seed
from .services import auth as auth_service
from .services import custom_service, official_lottery, runlog
from .services.task_service import scheduler
from .gateway import server as gateway_server
from .web import HostOriginMiddleware, SecurityHeadersMiddleware, TokenMiddleware
from .web import routes as api_routes

# 路由在导入各 API 模块时注册，必须先导入再取
from .api import (accounts, actions, admin, auth as auth_api, backup, browser as browser_api, capture, checkins,
                  credential_alerts as credential_alerts_api, credential_weekly as credential_weekly_api,
                  dashboard, doctor as doctor_api,
                  export as export_api, gateway, growth as growth_api,
                  health_overview as health_overview_api, health_report as health_report_api,
                  host as host_api,
                  inbound, jobs as jobs_api, login, lottery, notify,
                  platforms, qwen_browser as qwen_browser_api, qwen_tasks as qwen_tasks_api,
                  rerun as rerun_api, search, tasks, proxies, sync,
                  task_visualization as task_visual_api,
                  trends as trends_api,
                  xhx_tasks as xhx_tasks_api,
                  switcher as switcher_api, runlog as runlog_api)  # noqa: F401


def static_dir() -> Path | None:
    path = Path(os.getenv("AICTRL_STATIC_DIR") or (config.BASE_DIR.parent / "frontend" / "dist"))
    return path if path.is_dir() else None


@asynccontextmanager
async def lifespan(app):
    # F76 运行日志：装不上（数据目录只读等）只会返回 False，不能拖垮启动
    runlog.install()
    runlog.info("app", "服务启动")
    if (config.AUTH_MODE == "single" and not config.API_TOKEN
            and config.LISTEN_HOST not in ("127.0.0.1", "localhost", "::1", "")):
        # 免登录的 single 模式只能监听环回地址；对外监听必须设令牌或改成 multi
        raise RuntimeError("single 模式监听非环回地址时必须设置 AICTRL_TOKEN，或使用 AICTRL_AUTH=multi")
    init_db()
    auth_service.prune_sessions()
    custom_service.refresh()      # 自定义平台要先进注册表，seed / 调度都可能用到
    from .services import maintenance
    maintenance.purge_expired_trash()   # F61：回收站里超过保留期的账号彻底删除
    from .gateway import usage as gateway_usage
    gateway_usage.prune()               # F87：网关用量保留 90 天，启动时清理一次（面板也能手动清理）
    from .services import credit_service as credit_svc
    credit_svc.prune_samples()          # F128：余额采样原始点保留 30 天（日粒度在 balance_snapshots 里）
    if config.SEED_ON_START:
        seed()
    retire_demos()                # 老库里早期种子的演示账号：平台有了真实适配器后补上显式的演示标记
    # 平台抽奖配置 + 默认签到任务里的抽奖动作：不开抽奖面板也要能每天自动抽（两者都幂等，只补缺失的）
    ensure_platform_lotteries()
    ensure_daily_lottery()
    ensure_xhx_daily_task()       # 有小浣熊账号时自动建「小浣熊每日任务」（幂等）
    scheduler.start()
    scheduler.reload()
    scheduler.catch_up()  # 设备休眠 / 关机期间错过的任务，启动时补跑
    yield
    scheduler.shutdown()
    runlog.info("app", "服务停止")


async def health(request):
    return JSONResponse({"ok": True, "service": "aiControl"})


async def healthz(request):
    """P1：聚合健康快照（池可用账号数、冷却数、调度器）；不包含账号别名与凭据。"""
    from .services import health as health_service
    return JSONResponse(health_service.snapshot())


def build_app() -> Starlette:
    paths = [*api_routes(), *gateway_server.routes(), *official_lottery.routes(), *inbound.routes(),
             Route("/api/health", health, methods=["GET"]), Route("/healthz", healthz, methods=["GET"])]
    static = static_dir()
    if static is not None:
        paths.append(Mount("/", app=StaticFiles(directory=str(static), html=True), name="spa"))
    # 安全响应头与 Host/Origin 校验始终挂；TokenMiddleware 只在 multi 或设了令牌时挂
    middleware = [Middleware(SecurityHeadersMiddleware), Middleware(HostOriginMiddleware)]
    if config.AUTH_MODE == "multi" or config.API_TOKEN:
        middleware.append(Middleware(TokenMiddleware, token=config.API_TOKEN))
    return Starlette(routes=paths, lifespan=lifespan, middleware=middleware)


app = build_app()
