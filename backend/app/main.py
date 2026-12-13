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
from .seed import seed
from .services.task_service import scheduler
from .web import TokenMiddleware
from .web import routes as api_routes

# 路由在导入各 API 模块时注册，必须先导入再取
from .api import accounts, actions, checkins, dashboard, login, lottery, notify, tasks  # noqa: F401


def static_dir() -> Path | None:
    path = Path(os.getenv("AICTRL_STATIC_DIR") or (config.BASE_DIR.parent / "frontend" / "dist"))
    return path if path.is_dir() else None


@asynccontextmanager
async def lifespan(app):
    init_db()
    if config.SEED_ON_START:
        seed()
    scheduler.start()
    scheduler.reload()
    scheduler.catch_up()  # 设备休眠 / 关机期间错过的任务，启动时补跑
    yield
    scheduler.shutdown()


async def health(request):
    return JSONResponse({"ok": True, "service": "aiControl"})


def build_app() -> Starlette:
    paths = [*api_routes(), Route("/api/health", health, methods=["GET"])]
    static = static_dir()
    if static is not None:
        paths.append(Mount("/", app=StaticFiles(directory=str(static), html=True), name="spa"))
    middleware = [Middleware(TokenMiddleware, token=config.API_TOKEN)] if config.API_TOKEN else []
    return Starlette(routes=paths, lifespan=lifespan, middleware=middleware)


app = build_app()
