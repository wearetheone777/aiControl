"""APK 内的 Python 入口：原生壳通过 Python.getModule("bootstrap") 调用这里。

后端模块在导入时读取环境变量，所以必须先设好 AICTRL_* 再导入 app.server。
本文件不依赖后端以外的任何东西，保证壳在服务启动失败时也能拿到明确的错误信息。
"""
import os
import socket
import sys
import threading
import time

FALLBACK_TZ = "Asia/Shanghai"
START_TIMEOUT = 60  # 秒：低端机上首次导入依赖可能较慢

# 宿主标记：后端的能力矩阵（app/services/host.py）据此判断"这是安卓"，隐藏桌面专属入口
os.environ.setdefault("AICTRL_HOST", "android")

_lock = threading.Lock()
_run_lock = threading.Lock()
_args = None            # (data_dir, www_dir, tz, port, token)
_server = None          # app.server 模块，启动后才有
_port = 0
_error = None


def _safe_tz(tz: str) -> str:
    """安卓的时区 ID 都是 IANA 名；个别 ROM 返回非标准值时回落到北京时间。"""
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(tz)
        return tz
    except Exception:
        return FALLBACK_TZ


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _run() -> None:
    global _port, _error, _server
    data_dir, www_dir, tz, port, token = _args
    os.environ["AICTRL_DATA_DIR"] = data_dir
    os.environ["AICTRL_STATIC_DIR"] = www_dir
    os.environ["AICTRL_TZ"] = _safe_tz(tz)
    if token:
        os.environ["AICTRL_TOKEN"] = token
    try:
        os.makedirs(data_dir, exist_ok=True)
        from app import server
        _server = server
        if not _port_free(port):
            port = 0  # 被其他程序占用：交给系统分配空闲端口，壳从 status() 读取
        server.start("127.0.0.1", port, log_level="warning")
        deadline = time.monotonic() + START_TIMEOUT
        while not server.started() and not server.failed() and time.monotonic() < deadline:
            time.sleep(0.2)
        _port = server.port() or 0
        if not _port:
            _error = "面板服务启动失败：端口无法绑定"
    except BaseException as e:  # 启动阶段的任何异常都要送到界面上，而不是让应用白屏
        _error = f"{type(e).__name__}: {e}"
        print(f"[aiControl] 启动失败: {_error}", file=sys.stderr)


def start(data_dir: str, www_dir: str, tz: str, port: int, token: str = "") -> dict:
    """启动面板服务。幂等且立即返回，用 status() 轮询就绪。"""
    global _args
    with _lock:
        if _args is not None:
            return status()
        _args = (data_dir, www_dir, tz, port, token)
    threading.Thread(target=_run, name="aiControl-bootstrap", daemon=True).start()
    return status()


def status() -> dict:
    running = _port > 0 and _server is not None and _server.started()
    # error 用空串而不是 None：Chaquopy 的 Java 侧直接 isNone() 判断即可
    return {"running": running, "port": _port if running else 0, "error": _error or ""}


def stop() -> None:
    """停掉调度器与 Web 服务（原生服务被系统销毁时调用）。"""
    if _server is None:
        return
    from app.services.task_service import scheduler
    scheduler.shutdown()
    _server.stop()


def next_due() -> int:
    """最早的下一个调度时间（epoch 秒）：任务、补跑或日报；都没有返回 0。原生壳据此排后台作业。"""
    if not status()["running"]:
        return 0
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.config import TIMEZONE
    from app.services.task_service import scheduler

    local = scheduler.next_run()
    if local is None:
        from app import db

        row = db.one("SELECT MIN(next_run) AS n FROM tasks WHERE enabled = 1 AND next_run IS NOT NULL")
        if not row or not row["n"]:
            return 0
        local = datetime.fromisoformat(row["n"].replace(" ", "T"))
    return int(local.replace(tzinfo=ZoneInfo(TIMEZONE)).timestamp())


def run_due() -> str:
    """后台作业入口：同步补跑今天错过的任务，做一次到期检查，日报到点没发就补发。返回一行摘要。"""
    if not status()["running"]:
        return "服务未运行，跳过"
    from app.services import checkin_service as cs
    from app.services import notifier
    from app.services import task_service as ts

    with _run_lock:
        # 后台作业可能在面板服务之外的进程里跑，先把自定义平台读回注册表再动账号
        from app.services import custom_service

        custom_service.refresh()
        ran = []
        for task_id in ts.missed_tasks():
            try:
                r = ts.run_task(task_id)
                ran.append(f"{r['status']}({r['ok']}成功/{r['failed']}失败)")
            except Exception as e:
                ran.append(f"error({e})")
        # 过期检查每天至少扫一次，不依赖任务里是否配了这一步；同一笔积分只提醒一次
        exp = cs.check_expiries(do_notify=True)
        # 日报时间已经过了、今天还没发过的，开机晚了在这里补上
        report = notifier.report_if_due()
    return f"补跑 {len(ran)} 个任务 [{' '.join(ran)}] 紧急{len(exp['critical'])} 预警{len(exp['warn'])} 日报{report['status']}"
