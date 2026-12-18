"""APK 内的 Python 入口：原生壳通过 Python.getModule("bootstrap") 调用这里。

后端模块在导入时读取环境变量，所以必须先设好 AICTRL_* 再导入 app.server。
本文件不依赖后端以外的任何东西，保证壳在服务启动失败时也能拿到明确的错误信息。
"""
import json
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


NOT_RUNNING = "面板服务还没起来"


def _running() -> bool:
    """面板服务起来之前不导入后端模块：后端在导入时读环境变量（数据目录等），那时 _run 还没设好，
    抢先导入会让这个进程里的后端一直用错的目录。进程被系统回收后又恢复了登录页时会碰上这种情况。"""
    return status()["running"]


def login_report(session_id: str, url: str, cookies_json: str) -> dict:
    """应用内登录页（F100）：原生壳把登录页当前地址和 Cookie 快照交回后端。

    cookies_json 是 JSON 数组，每项 {"name", "value", "url"}；url 是登录页当前地址。
    总回 {"status": ok|pending|failed, "message": …}，不抛异常：壳那边只认这两个字段。
    凭据只进后端，这里和接口一样不往回带。
    """
    if not _running():
        return {"status": "pending", "message": NOT_RUNNING}     # 壳会隔两秒再报：服务起来了会话多半已不在，到时再收尾
    try:
        cookies = json.loads(cookies_json or "[]")
    except ValueError:
        cookies = []
    return _login_call("host_complete", session_id, url or "", cookies if isinstance(cookies, list) else [])


def login_cancel(session_id: str) -> dict:
    """用户在登录页上点了取消（或按了返回）。登录恰好已经成功时后端不动结论，照样回 ok。"""
    if not _running():
        return {"status": "failed", "message": "登录会话不存在或已经结束，请重新发起"}
    return _login_call("cancel", session_id)


def _login_call(name: str, session_id: str, *args) -> dict:
    from app.services import login_service

    try:
        return getattr(login_service, name)(session_id, *args)
    except LookupError:
        return {"status": "failed", "message": "登录会话不存在或已经结束，请重新发起"}
    except login_service.LoginError as e:
        return {"status": "failed", "message": str(e)}
    except Exception as e:  # 没预料到的异常：记进运行日志（写盘前脱敏），给壳一句结论
        from app.services import runlog

        runlog.exception("login", "应用内登录页交回登录态时出错")
        return {"status": "failed", "message": f"登录服务出错（{type(e).__name__}），请重新发起"}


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
