#!/usr/bin/env python3
"""F02 补 本地抓包代理冒烟：临时数据目录起后端 + headless Edge/Chrome 走一遍「新建自定义平台」弹窗里的抓包入口。

  1. 弹窗里「从本地抓包生成」区域默认未开始，按钮是「开始抓包」；
  2. 点「开始抓包」→ 后端 /api/capture/status 变 running，弹窗里出现代理地址 127.0.0.1:<port> 与「下载 CA 证书」；
  3. GET /api/capture/ca.pem 返回 PEM 证书（不是 JSON 报错）；
  4. 没抓到请求时点「生成草稿」→ 弹窗里提示「还没有抓到请求…」；
  5. 点「停止抓包」→ 状态回 running=false，按钮变回「开始抓包」；
  6. 英文界面是「Start capture」/「Capture from a local proxy」。

全程临时数据目录（AICTRL_DATA_DIR），不碰真实 backend/data，不联网。
    python tools/verify_capture_proxy.py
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


def ok(name, detail=""):
    RESULTS.append((True, name)); print(f"  PASS {name}{('  ' + detail) if detail else ''}", flush=True)


def bad(name, detail=""):
    RESULTS.append((False, name)); print(f"  FAIL {name}{('  ' + detail) if detail else ''}", flush=True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(base: str, method: str, path: str, payload=None, raw: bool = False):
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    req = urllib.request.Request(base + path, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            text = r.read().decode("utf-8")
            return r.status, (text if raw else json.loads(text))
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
    data = Path(tempfile.mkdtemp(prefix="aic-capture-"))
    env = {**os.environ, "AICTRL_DATA_DIR": str(data), "AICTRL_SEED": "0", "AICTRL_TZ": "Asia/Shanghai",
           "NO_PROXY": "127.0.0.1,localhost"}
    server = subprocess.Popen([str(python), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                               "--port", str(port)], cwd=str(ROOT / "backend"), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    profile = Path(tempfile.mkdtemp(prefix="aic-capture-browser-"))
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

        browser = subprocess.Popen(
            [exe, "--headless=new", "--no-sandbox", f"--remote-debugging-port={bport}",
             f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check", "--disable-gpu", base],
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
        if not page.wait_for("!!document.querySelector('[data-act=new-platform]')", 20):
            bad("设置页有「新建平台」按钮"); return 1
        page.eval("document.querySelector('[data-act=new-platform]').click()")
        if not page.wait_for("!!document.querySelector('#cap-toggle') && !!document.querySelector('#cap-box .hint')", 20):
            bad("新建自定义平台弹窗里有抓包区域"); return 1
        ok("新建自定义平台弹窗里有「从本地抓包生成」区域")
        text = page.eval("document.querySelector('#cap-box').innerText || ''")
        (ok if "开始抓包" in text or "开始抓包" in page.eval("document.querySelector('#cap-toggle').innerText") else bad)(
            "初始按钮是「开始抓包」")
        st0 = call(base, "GET", "/api/capture/status")[1]
        (ok if st0.get("running") is False else bad)("初始状态未在抓包")

        page.eval("document.querySelector('#cap-toggle').click()")
        good = wait_for(lambda: call(base, "GET", "/api/capture/status")[1].get("running") is True)
        if not good:
            bad("点「开始抓包」后后端 running=True"); return 1
        port_on = call(base, "GET", "/api/capture/status")[1].get("port")
        ok("点「开始抓包」后后端 running=True", f"端口 {port_on}")
        good = page.wait_for(f"(document.querySelector('#cap-box .mono')?.textContent || '').includes('127.0.0.1:{port_on}')", 15)
        (ok if good else bad)("弹窗里出现代理地址 127.0.0.1:<port>", f"127.0.0.1:{port_on}")
        (ok if page.eval("!!document.querySelector('[data-act=cap-ca]')") else bad)("弹窗里有「下载 CA 证书」按钮")
        code, pem = call(base, "GET", "/api/capture/ca.pem", raw=True)
        (ok if code == 200 and pem.startswith("-----BEGIN CERTIFICATE-----") else bad)("GET /api/capture/ca.pem 返回 PEM 证书")

        page.eval("document.querySelector('[data-act=cap-draft]').click()")
        good = page.wait_for("(document.querySelector('#pf-har-notes')?.innerText || '').includes('还没有抓到请求')", 15)
        (ok if good else bad)("没抓到请求时点「生成草稿」给出提示")

        page.eval("document.querySelector('#cap-toggle').click()")
        good = wait_for(lambda: call(base, "GET", "/api/capture/status")[1].get("running") is False)
        (ok if good else bad)("点「停止抓包」后后端 running=False")
        good = wait_for(lambda: "开始抓包" in (page.eval("document.querySelector('#cap-toggle')?.innerText || ''") or ""), 10)
        (ok if good else bad)("停止后按钮变回「开始抓包」")

        # 英文界面
        page.eval("localStorage.setItem('aic_lang', 'en'); location.reload()")
        time.sleep(1.5)
        page.wait_for("!!document.querySelector('.app') && !document.querySelector('.app').hidden", 25)
        page.eval("document.querySelector('.nav-item[data-page=settings]')?.click()")
        page.wait_for("!!document.querySelector('[data-act=new-platform]')", 20)
        page.eval("document.querySelector('[data-act=new-platform]').click()")
        good = page.wait_for("!!document.querySelector('#cap-toggle')", 20) and \
            page.eval("(document.body.innerText.includes('Capture from a local proxy') && "
                      "document.body.innerText.includes('Start capture'))")
        (ok if good else bad)("英文界面是「Capture from a local proxy」/「Start capture」")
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
        shutil.rmtree(profile, ignore_errors=True)
        shutil.rmtree(data, ignore_errors=True)
    failed = [n for passed, n in RESULTS if not passed]
    print(f"\n{len(RESULTS)} 项：{len(RESULTS) - len(failed)} 通过 / {len(failed)} 失败")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
