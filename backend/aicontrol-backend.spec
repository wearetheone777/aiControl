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
    datas=[(os.path.join("..", "frontend", "dist"), "frontend/dist")],
    hiddenimports=[
        "app.main",
        "app.api.accounts", "app.api.checkins", "app.api.dashboard",
        "app.api.lottery", "app.api.notify", "app.api.tasks",
        "app.adapters.mock", "app.adapters.registry",
        # APScheduler / uvicorn 按字符串动态导入，显式列出防漏
        "apscheduler.triggers.cron", "apscheduler.triggers.date", "apscheduler.jobstores.memory",
        "apscheduler.executors.default",
        "uvicorn.logging", "uvicorn.loops.auto", "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets.auto", "uvicorn.lifespan.on",
        "tzlocal", "tzdata",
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
