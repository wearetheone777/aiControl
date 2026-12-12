#!/usr/bin/env python3
"""桌面启动器（Windows / macOS / Linux 通用）：准备依赖 → 启动面板 → 打开浏览器。

    python run.py                      # 打开 http://127.0.0.1:8123
    python run.py --port 9000          # 指定端口
    python run.py --no-browser         # 不自动打开浏览器
    python run.py --data-dir D:/aic    # 数据目录（默认 backend/data）
    python run.py --tz Asia/Tokyo      # "今天"按哪个时区算（默认 Asia/Shanghai）

首次运行会在 backend/.venv 建虚拟环境并安装依赖（需要联网，之后不再需要）。
当前 Python 已经装好依赖时直接用它，不建虚拟环境。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"
VENV = BACKEND / ".venv"
REQUIRED = ("starlette", "uvicorn", "httpx", "apscheduler", "tzlocal", "tzdata", "cryptography")


def deps_ok() -> bool:
    return all(importlib.util.find_spec(name) is not None for name in REQUIRED)


def venv_python() -> Path:
    return VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def prepare_python() -> str:
    """返回一个依赖齐全的解释器路径；必要时建虚拟环境并安装。"""
    if deps_ok():
        return sys.executable
    ready = venv_python()
    if ready.exists():
        probe = subprocess.run([str(ready), "-c", "import " + ", ".join(REQUIRED)], capture_output=True)
        if probe.returncode == 0:
            return str(ready)
    print("首次运行：正在创建虚拟环境并安装依赖（只需这一次）…", flush=True)
    try:
        if not ready.exists():
            subprocess.check_call([sys.executable, "-m", "venv", str(VENV)])
        python = str(ready)
        subprocess.check_call([python, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                               "-r", str(BACKEND / "requirements.txt")])
        return python
    except subprocess.CalledProcessError as e:
        if os.name != "nt" and not ready.exists():
            # Debian/Ubuntu 需要单独装 python3-venv；退回到直接装进当前解释器
            print("无法创建虚拟环境，改为直接安装到当前 Python…", flush=True)
            subprocess.check_call([sys.executable, "-m", "pip", "install", "--quiet",
                                   "--disable-pip-version-check", "-r", str(BACKEND / "requirements.txt")])
            return sys.executable
        raise SystemExit(f"依赖安装失败（退出码 {e.returncode}）。请检查网络后重试，"
                         f"或手动执行：\n  {sys.executable} -m pip install -r backend/requirements.txt")


def is_ours(host: str, port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/health", timeout=1) as r:
            data = json.loads(r.read().decode("utf-8"))
        return data.get("service") == "aiControl" and data.get("ok") is True
    except (OSError, ValueError, urllib.error.URLError):
        return False


def port_bindable(host: str, port: int) -> bool:
    """能否绑定该端口。用 bind 而不是 connect：与 uvicorn 的判断方式保持一致。

    绑定成功后立刻释放，交给子进程去绑（两次绑定之间仍可能被抢，由调用方重试兜底）。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def free_port(host: str, port: int) -> tuple[int, bool]:
    """返回（最终端口, 是否已有本程序在跑）。端口被别的程序占用时向后找空闲端口。"""
    for candidate in range(port, port + 20):
        if is_ours(host, candidate):
            return candidate, True
        if port_bindable(host, candidate):
            return candidate, False
    raise SystemExit(f"{host}:{port} 起连续 20 个端口都不可用，请用 --port 另指定")


def wait_ready(host: str, port: int, proc: subprocess.Popen | None = None, tries: int = 100) -> bool:
    """轮询健康接口直到就绪；进程中途退出则立即返回 False，不干等。"""
    for _ in range(tries):
        if is_ours(host, port):
            return True
        if proc is not None and proc.poll() is not None:
            return False
        time.sleep(0.1)
    return False


def next_bindable(host: str, port: int, limit: int) -> int:
    while port < limit and not port_bindable(host, port):
        port += 1
    if port >= limit:
        raise SystemExit(f"{host}:{port} 起连续多个端口都不可用，请用 --port 指定")
    return port


def main() -> int:
    ap = argparse.ArgumentParser(description="aiControl 桌面启动器")
    ap.add_argument("--host", default="127.0.0.1", help="监听地址，默认 127.0.0.1（仅本机可访问）")
    ap.add_argument("--port", type=int, default=8123)
    ap.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    ap.add_argument("--data-dir", help="数据目录（SQLite、密钥）")
    ap.add_argument("--tz", help="时区，例如 Asia/Shanghai")
    args = ap.parse_args()

    python = prepare_python()
    port, running = free_port(args.host, args.port)
    if running:
        print(f"面板已经在运行：http://{args.host}:{port}")
        if not args.no_browser:
            webbrowser.open(f"http://{args.host}:{port}")
        return 0

    env = dict(os.environ)
    if args.data_dir:
        env["AICTRL_DATA_DIR"] = str(Path(args.data_dir).resolve())
    if args.tz:
        env["AICTRL_TZ"] = args.tz
    if port != args.port:
        print(f"端口 {args.port} 已被其他程序占用，改用 {port}")

    print("aiControl 正在启动… 按 Ctrl+C 停止")
    print(f"  面板：http://{args.host}:{port}\n  数据：{env.get('AICTRL_DATA_DIR', BACKEND / 'data')}")
    limit = args.port + 20
    for _ in range(20):  # 端口在探测与启动之间被抢占时自动换端口重试
        proc = subprocess.Popen(
            [python, "-m", "uvicorn", "app.main:app", "--host", args.host, "--port", str(port),
             "--app-dir", str(BACKEND)], cwd=ROOT, env=env)
        if wait_ready(args.host, port, proc):
            break
        if proc.poll() is None:  # 进程还在，只是慢：再给 15 秒
            if wait_ready(args.host, port, proc, 150):
                break
            print(f"\n服务在 {args.host}:{port} 迟迟没有就绪，按 Ctrl+C 结束。")
            return wait_exit(proc)
        port = next_bindable(args.host, port + 1, limit)
        print(f"上一个端口起服务失败，改用 {port} 重试…")
    else:
        raise SystemExit("连续 20 个端口都无法启动，请用 --port 指定一个空闲端口")

    url = f"http://{args.host}:{port}"
    print(f"  面板已就绪：{url}")
    if not args.no_browser:
        webbrowser.open(url)
    return wait_exit(proc)


def wait_exit(proc: subprocess.Popen) -> int:
    try:
        return proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        try:
            return proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
