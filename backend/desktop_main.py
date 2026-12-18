"""桌面端后端入口：被 Tauri 壳以子进程方式启动，也支持命令行直接运行。

协议（壳侧按此解析）：
  就绪后向 stdout 打印一行  AIC_READY {"port": 12345, "pid": 678}  并 flush；
  启动失败打印  AIC_ERROR {"message": "..."}  并以非零码退出。
  之后保持前台运行，收到终止信号 / 父进程 kill 时退出。
  运行期间的事件通知（签到没成功、登录失效、积分将过期等）另打一行
  AIC_NOTIFY {"title": "...", "body": "..."}（纯 ASCII，见 services/device.py），壳据此弹系统通知；
  日报不发。stdout 是终端（没人解析）时不打。

参数：
  --port 0        系统分配空闲端口（壳用这个，避免多实例抢端口）
  --token STR     设置后 API 需带 X-AIC-Token（壳生成并随 URL 传给面板）
  --data-dir DIR  数据目录；缺省 backend/data
  --tz TZ         时区
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _parent_alive(pid: int) -> bool:
    """壳被强杀时不留孤儿后端：Windows 查进程句柄状态，POSIX 查 getppid 是否被重新收养。"""
    if pid <= 0:
        return True
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.windll.kernel32
        handle = wintypes.HANDLE(kernel32.OpenProcess(0x00100000, False, pid))  # SYNCHRONIZE
        if not handle:
            return False
        exited = kernel32.WaitForSingleObject(handle, 0) == 0  # WAIT_OBJECT_0
        kernel32.CloseHandle(handle)
        return not exited
    return os.getppid() == pid


def main() -> int:
    ap = argparse.ArgumentParser(description="aiControl 桌面后端")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8123)
    ap.add_argument("--token", default="")
    ap.add_argument("--data-dir", default="")
    ap.add_argument("--tz", default="")
    ap.add_argument("--parent-pid", type=int, default=0, help="壳进程 PID，其退出后本进程自动退出")
    args = ap.parse_args()

    if args.data_dir:
        os.environ["AICTRL_DATA_DIR"] = args.data_dir
    if args.tz:
        os.environ["AICTRL_TZ"] = args.tz
    if args.token:
        os.environ["AICTRL_TOKEN"] = args.token
    # 宿主标记：能力矩阵据此区分桌面安装包与浏览器模式
    os.environ.setdefault("AICTRL_HOST", "desktop")

    # PyInstaller 冻结模式：面板静态文件在解包目录里；开发模式用仓库路径
    frozen = getattr(sys, "frozen", False)
    if frozen:
        static = Path(sys._MEIPASS) / "frontend" / "dist"  # type: ignore[attr-defined]
        if static.is_dir():
            os.environ["AICTRL_STATIC_DIR"] = str(static)

    try:
        from app import server
    except Exception as e:  # 依赖缺失等导入错误也要按协议报给壳
        print("AIC_ERROR " + json.dumps({"message": f"后端导入失败: {e}"}, ensure_ascii=False), flush=True)
        return 1

    srv = server.start(args.host, args.port, log_level="warning")
    deadline = time.monotonic() + 60
    while not server.started() and not server.failed() and time.monotonic() < deadline:
        time.sleep(0.1)
    port = server.port()
    if not port:
        print("AIC_ERROR " + json.dumps({"message": "服务未能绑定端口"}, ensure_ascii=False), flush=True)
        return 1
    print("AIC_READY " + json.dumps({"port": port, "pid": os.getpid()}), flush=True)

    try:  # 保持存活；壳 kill 本进程，或壳意外死亡时由 parent-pid 看门狗退出
        while not srv.should_exit and _parent_alive(args.parent_pid):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
