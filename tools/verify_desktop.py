"""桌面端端到端自检（Windows）：壳 → 后端子进程 → 就绪协议 → 令牌 → 进程回收。

    python tools/verify_desktop.py [--exe 路径]

默认检查 debug 壳；--exe 可指向安装包解出的 exe。全部通过时打印 PASS 并退出 0。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EXE = ROOT / "desktop-tauri/src-tauri/target/debug/aicontrol-desktop.exe"


def ps(cmd: str) -> str:
    return subprocess.run(["powershell", "-NoProfile", "-Command", cmd],
                          capture_output=True, text=True, encoding="utf-8", errors="replace").stdout or ""


# 按进程名精确匹配：只按 CommandLine 匹配会把执行查询的 shell 自身也算进去（命令行里含关键字）
BACKEND_QUERY = ("Get-CimInstance Win32_Process | Where-Object {$_.Name -eq 'aicontrol-backend.exe' -or "
                 "($_.Name -match '^python' -and $_.CommandLine -match 'desktop_main.py')} | "
                 "Select-Object -ExpandProperty ProcessId")


def find_backend(timeout: int = 60) -> tuple[int, int]:
    """返回（后端 PID, 端口）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rows = ps(BACKEND_QUERY)
        for bpid in [int(x) for x in rows.split() if x.isdigit()]:
            ports = ps("Get-NetTCPConnection -OwningProcess " + str(bpid) +
                       " -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty LocalPort")
            for p in [int(x) for x in ports.split() if x.isdigit()]:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{p}/api/health", timeout=2) as r:
                        if json.loads(r.read()).get("service") == "aiControl":
                            return bpid, p
                except OSError:
                    pass
        time.sleep(1)
    raise RuntimeError(f"{timeout}s 内未发现就绪的后端进程")


def check_single_instance(exe: str) -> bool:
    """已有实例在跑时二次启动：不产生新后端、第二个壳自行退出。"""
    before = set(int(x) for x in ps(BACKEND_QUERY).split() if x.isdigit())
    second = subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        second.wait(timeout=30)
    except subprocess.TimeoutExpired:
        second.kill()
        print("  FAIL: 二次启动的壳没有退出")
        return False
    time.sleep(4)
    after = set(int(x) for x in ps(BACKEND_QUERY).split() if x.isdigit())
    extra = after - before
    if extra:
        print(f"  FAIL: 二次启动多出后端 {extra}")
        for pid in extra:
            subprocess.run(["taskkill", "/PID", pid, "/F"], capture_output=True)
        return False
    print("  二次启动未产生新后端进程（单实例生效）")
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", default=str(DEFAULT_EXE))
    args = ap.parse_args()
    if not Path(args.exe).exists():
        print(f"FAIL: 找不到 {args.exe}")
        return 1

    before = set(int(x) for x in ps(BACKEND_QUERY).split() if x.isdigit())
    # 清掉残留实例：否则单实例插件会把本次启动转发给旧实例，验证对象就错了
    if before:
        subprocess.run(["taskkill", "/IM", "aicontrol-desktop.exe", "/F"], capture_output=True)
        subprocess.run(["taskkill", "/IM", "aicontrol-backend.exe", "/F"], capture_output=True)
        time.sleep(3)
        before = set()
    shell = subprocess.Popen([args.exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        bpid, port = find_backend()
        print(f"backend pid={bpid} port={port}")

        wv = ps("Get-CimInstance Win32_Process | Where-Object {$_.Name -eq 'msedgewebview2.exe'} | "
                "Measure-Object | Select-Object -ExpandProperty Count").strip()
        assert int(wv or 0) > 0, "未发现 WebView2 进程（窗口未创建）"
        print(f"webview2 processes: {wv}")

        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/accounts", timeout=3)
            raise AssertionError("无令牌竟然 200（令牌校验未生效）")
        except urllib.error.HTTPError as e:
            assert e.code == 401, f"无令牌返回 {e.code}，预期 401"
        print("no-token -> 401")

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=3) as r:
            assert r.status == 200 and b"aiControl" in r.read()
        print("static panel -> 200")

        check_single_instance(args.exe)  # 此时已有实例在跑，正好验证转发
    finally:
        subprocess.run(["taskkill", "/PID", str(shell.pid), "/F"], capture_output=True)
        subprocess.run(["taskkill", "/IM", "aicontrol-desktop.exe", "/F"], capture_output=True)
        subprocess.run(["taskkill", "/IM", "aicontrol-backend.exe", "/F"], capture_output=True)

    for i in range(15):
        time.sleep(1)
        if str(bpid) not in ps("Get-Process -Id " + str(bpid) + " -ErrorAction SilentlyContinue | "
                               "Select-Object -ExpandProperty Id"):
            print(f"backend reclaimed after {i + 1}s")
            # PyInstaller 引导器的子进程会稍晚退出：轮询到清空为止（最多再等 10s）
            left = []
            for _ in range(10):
                left = [p for p in ps(BACKEND_QUERY).split() if p.isdigit() and int(p) not in before]
                if not left:
                    break
                time.sleep(1)
            assert not left, f"残留后端进程: {left}"
            print("PASS")
            return 0
    print("FAIL: 壳退出 15 秒后后端仍在运行")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
