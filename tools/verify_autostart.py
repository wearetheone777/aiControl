#!/usr/bin/env python3
"""F106 桌面壳开机自启冒烟（单用户模式）：临时数据目录起后端（伪装成桌面壳）+ headless Edge/Chrome。

  1. GET /api/capabilities 带 autostart 段（available / enabled / target）；浏览器模式（没探 host）不可用；
  2. 桌面形态（AICTRL_HOST=desktop + AICTRL_SHELL_EXE=临时假壳 exe）时，设置页「桌面能力」卡片里多一个
     「开机自启」checkbox（data-cap-flag=autostart），默认不勾；
  3. 勾上 → PUT /api/capabilities {"autostart": true} → 状态变 enabled；Windows 上只写测试用注册表子键
     （AICTRL_AUTOSTART_RUN_KEY），值是带引号的壳 exe 路径；再取消勾选 → 值被删掉；
  4. 英文界面下是「Start on login」。

全程临时数据目录（AICTRL_DATA_DIR），不碰真实 backend/data / 真实 HKCU Run 项，不联网。
    python tools/verify_autostart.py
退出码 0 全过，1 有失败，2 环境不满足。
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.channels import cdp                # noqa: E402
from app.logins.browser import find_browser  # noqa: E402

RESULTS: list[tuple[bool, str]] = []
WIN = sys.platform == "win32"


def ok(name, detail=""):
    RESULTS.append((True, name)); print(f"  PASS {name}{('  ' + detail) if detail else ''}", flush=True)


def bad(name, detail=""):
    RESULTS.append((False, name)); print(f"  FAIL {name}{('  ' + detail) if detail else ''}", flush=True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(base: str, method: str, path: str, payload=None):
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(base + path, data=body, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8") or "{}")


def wait_for(fn, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if fn():
                return True
        except Exception:
            pass
        time.sleep(0.3)
    return False


def main() -> int:
    exe = find_browser()
    if not exe:
        print("没找到 Chrome / Edge"); return 2
    python = ROOT / "backend" / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    port = free_port()
    data = Path(tempfile.mkdtemp(prefix="aic-autostart-"))
    shell_dir = Path(tempfile.mkdtemp(prefix="aic-autostart-exe-"))
    shell_exe = shell_dir / ("aiControl.exe" if WIN else "aiControl")
    shell_exe.write_bytes(b"")
    run_key = rf"Software\aiControl-smoke-autostart-{os.getpid()}"
    env = {**os.environ, "AICTRL_DATA_DIR": str(data), "AICTRL_SEED": "0", "AICTRL_TZ": "Asia/Shanghai",
           "AICTRL_HOST": "desktop", "AICTRL_SHELL_EXE": str(shell_exe), "AICTRL_AUTOSTART_RUN_KEY": run_key}

    server = subprocess.Popen([str(python), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                               "--port", str(port)], cwd=str(ROOT / "backend"), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    profile = Path(tempfile.mkdtemp(prefix="aic-autostart-browser-"))
    bport = free_port()
    browser = None
    page = None
    try:
        base = f"http://127.0.0.1:{port}"
        for _ in range(120):
            try:
                urllib.request.urlopen(base + "/api/health", timeout=1)
                break
            except Exception:
                time.sleep(0.25)
        else:
            print("后端没起来"); return 2
        ok("后端就绪", base)

        code, caps = call(base, "GET", "/api/capabilities")
        auto = caps.get("autostart") or {}
        good = code == 200 and auto.get("available") is True and auto.get("enabled") is False \
            and auto.get("target") == str(shell_exe)
        (ok if good else bad)("GET /api/capabilities 带 autostart 段（可用、未启用、指向假壳 exe）", str(auto)[:120])

        browser = subprocess.Popen(
            [exe, "--headless=new", f"--remote-debugging-port={bport}", f"--user-data-dir={profile}",
             "--no-first-run", "--no-default-browser-check", "--disable-gpu", base],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(80):
            if cdp.version(bport):
                break
            time.sleep(0.25)
        target = cdp.pick_page(cdp.targets(bport), "127.0.0.1")
        if not target:
            print("没有页面 target"); return 2
        page = cdp.Page(target["webSocketDebuggerUrl"])
        page.viewport(1280, 900)
        page.wait_for("location.protocol === 'http:' && document.readyState !== 'loading'", 20)
        page.eval("localStorage.setItem('aic_lang', 'zh'); location.reload()")
        time.sleep(1.5)
        if not page.wait_for("!!document.querySelector('.app') && !document.querySelector('.app').hidden", 25):
            print("面板没加载出来"); return 2
        ok("面板加载", page.eval("document.title") or "")

        page.eval("document.querySelector('.nav-item[data-page=settings]')?.click()")
        if not page.wait_for("!!document.querySelector('[data-cap-flag=autostart]')", 20):
            bad("设置页桌面能力卡片里有「开机自启」checkbox")
            return 1
        ok("设置页有「开机自启」checkbox")
        checked = page.eval("document.querySelector('[data-cap-flag=autostart]').checked")
        (ok if checked is False else bad)("默认不勾选")
        text = page.eval("document.querySelector('[data-cap-flag=autostart]').closest('.card')?.innerText || ''")
        (ok if "开机自启" in text and "开机自动启动 aiControl" in text else bad)("卡片里有「开机自启」说明")

        page.eval("document.querySelector('[data-cap-flag=autostart]').click()")
        good = wait_for(lambda: (call(base, "GET", "/api/capabilities")[1].get("autostart") or {}).get("enabled") is True)
        (ok if good else bad)("勾选后 autostart.enabled 变 True（PUT /api/capabilities）")
        if WIN:
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_READ) as key:
                    value, _kind = winreg.QueryValueEx(key, "aiControl")
                (ok if value == f'"{shell_exe}"' else bad)("测试用注册表子键里的值是带引号的壳 exe 路径", str(value)[:120])
            except OSError as e:
                bad("测试用注册表子键里写入了 aiControl 值", str(e)[:100])

        png = page.screenshot(scale=0.6)
        shot = Path(tempfile.gettempdir()) / "aicontrol-autostart-smoke.png"
        shot.write_bytes(png)
        ok("截图（中文）", f"{len(png)} 字节 → {shot}")

        page.eval("document.querySelector('[data-cap-flag=autostart]').click()")
        good = wait_for(lambda: (call(base, "GET", "/api/capabilities")[1].get("autostart") or {}).get("enabled") is False)
        (ok if good else bad)("再点一次取消勾选 → autostart.enabled 变 False")
        if WIN:
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_READ) as key:
                    winreg.QueryValueEx(key, "aiControl")
                bad("取消勾选后注册表值被删掉")
            except FileNotFoundError:
                ok("取消勾选后注册表值被删掉")

        # 英文界面
        page.eval("localStorage.setItem('aic_lang', 'en'); location.reload()")
        time.sleep(1.5)
        page.wait_for("!!document.querySelector('.app') && !document.querySelector('.app').hidden", 25)
        page.eval("document.querySelector('.nav-item[data-page=settings]')?.click()")
        good = page.wait_for("!!document.querySelector('[data-cap-flag=autostart]')", 20) and \
            page.eval("document.body.innerText.includes('Start on login')")
        (ok if good else bad)("英文界面是「Start on login」")
    finally:
        if browser is not None:
            try:
                cdp.Cdp(bport).call("Browser.close")
            except Exception:
                browser.kill()
        if page is not None:
            try:
                page.close()
            except Exception:
                pass
        server.terminate()
        try:
            server.wait(timeout=5)
        except Exception:
            server.kill()
        if WIN:
            import winreg
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, run_key)
            except OSError:
                pass
        shutil.rmtree(profile, ignore_errors=True)
        shutil.rmtree(data, ignore_errors=True)
        shutil.rmtree(shell_dir, ignore_errors=True)
    failed = [n for passed, n in RESULTS if not passed]
    print(f"\n{len(RESULTS)} 项：{len(RESULTS) - len(failed)} 通过 / {len(failed)} 失败")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
