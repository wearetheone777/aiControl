"""可嵌入的服务启动：在当前进程的后台线程里跑 uvicorn。

安卓 App（Kotlin 前台服务）通过它把面板跑在应用进程内；桌面端的自检也用它。
必须在设置好 AICTRL_* 环境变量之后再导入本模块。
"""
from __future__ import annotations

import threading

import uvicorn

from . import config
from .main import app

DEFAULT_PORT = 8123

_server: uvicorn.Server | None = None
_thread: threading.Thread | None = None


def start(host: str = "127.0.0.1", port: int = DEFAULT_PORT, log_level: str = "info") -> uvicorn.Server:
    """启动服务并立即返回（不等待就绪，用 started() 轮询）。重复调用返回同一个实例。"""
    global _server, _thread
    if _server is not None and not _server.should_exit:
        return _server
    config.LISTEN_HOST = host
    config.LISTEN_PORT = int(port or 0)
    _server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level=log_level,
                                            access_log=False))
    _thread = threading.Thread(target=_server.run, name="aiControl-server", daemon=True)
    _thread.start()
    return _server


def started() -> bool:
    return bool(_server is not None and _server.started and not _server.should_exit)


def port() -> int | None:
    """实际监听端口（以 0 启动时由系统分配）。未就绪返回 None。"""
    if not started():
        return None
    try:
        actual = int(_server.servers[0].sockets[0].getsockname()[1])
    except (AttributeError, IndexError):
        return None
    config.LISTEN_PORT = actual          # 网关要给自己的 Base URL
    return actual


def failed() -> bool:
    """服务线程已退出但没启动成功（典型原因：端口绑定失败）。"""
    return bool(_thread is not None and not _thread.is_alive() and not started())


def stop() -> None:
    if _server is not None:
        _server.should_exit = True
