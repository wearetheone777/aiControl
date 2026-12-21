#!/usr/bin/env python3
"""F02 补 百度搭子扫码登录冒烟（单用户模式）：临时数据目录 + 假扫码流程后端 + headless Edge/Chrome。

  1. GET /api/platforms 里 badazi 的 login 带 qr=True / qr_hint；
  2. POST /api/login/start {"platform":"badazi","options":{"method":"qr"}} 返回 kind=qr 与二维码 data URI；
     GET /api/login/status 显示 waiting / scanned 文案；POST /api/login/cancel 可取消；
  3. 面板「添加账号」选百度搭子：有「扫码登录」入口；点击后弹窗里显示二维码图片，
     状态文案从「请用百度 App 扫码登录」变成「已扫码，请在手机上确认」，随后自动建号并提示已添加；
  4. 英文界面按钮是「QR login」。

不联网（后端用假扫码流程，不访问百度），不碰真实 backend/data。退出码 0 全过，1 有失败，2 环境不满足。
    python tools/verify_dumate_qr.py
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
TINY_PNG = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII=")
QR_URI = "data:image/png;base64," + TINY_PNG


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
    req = urllib.request.Request(base + path, data=body, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8") or "{}")


def wait_for(fn, timeout=15.0, interval=0.25):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            value = fn()
            if value:
                return value
        except Exception:
            pass
        time.sleep(interval)
    return None


LAUNCHER = """
import os, sys, time
os.environ["AICTRL_DATA_DIR"] = r"__DATA__"
os.environ["AICTRL_SEED"] = "0"
os.environ["AICTRL_TZ"] = "Asia/Shanghai"
os.environ["NO_PROXY"] = "127.0.0.1,localhost"
sys.path.insert(0, r"__BACKEND__")

from app.services import login_service

class FakeQr:
    platform = "badazi"
    kind = "qr"
    hint = "请用百度 App 扫码登录"
    state = "waiting"
    qr = "__QR__"
    deadline = time.time() + 600

    def __init__(self):
        self.polls = 0
        self.account_id = None
        self.alias = ""

    def start(self):
        pass

    def poll(self):
        self.polls += 1
        if self.polls == 1:
            return {"status": "pending", "message": "请用百度 App 扫码登录", "qr": self.qr, "qr_status": "waiting"}
        if self.polls == 2:
            return {"status": "pending", "message": "已扫码，请在手机上确认", "qr": self.qr, "qr_status": "scanned"}
        return {"status": "ok", "message": "扫码登录成功",
                "credential": {"cookie": 'bce-sessionid=smoke; bce-user-info="smoke"', "csrf": "smoke"},
                "label": "扫码测试号"}

    def close(self):
        pass

    def cancel(self):
        pass

login_service.DumateQrFlow = FakeQr
login_service.in_app_login = lambda: False
login_service.creds.probe_account = lambda account_id: {"ok": True, "result": "ok", "message": "ok"}

import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=__PORT__, log_level="warning")
"""


def main() -> int:
    exe = find_browser()
    if not exe:
        print("没找到 Chrome / Edge"); return 2
    python = ROOT / "backend" / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    port, bport = free_port(), free_port()
    tmp = Path(tempfile.mkdtemp(prefix=".verify-dumate-qr-", dir=str(ROOT / "backend")))
    data = tmp / "data"
    data.mkdir(parents=True, exist_ok=True)
    launcher = tmp / "launcher.py"
    launcher.write_text(LAUNCHER.replace("__DATA__", str(data)).replace("__BACKEND__", str(ROOT / "backend"))
                        .replace("__QR__", QR_URI).replace("__PORT__", str(port)), encoding="utf-8")
    env = {**os.environ, "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost", "PYTHONPATH": ""}
    server_log = open(tmp / "server.log", "wb")
    server = subprocess.Popen([str(python), str(launcher)], env=env, stdout=server_log, stderr=server_log)
    profile = tmp / "browser"
    browser = page = None
    try:
        base = f"http://127.0.0.1:{port}"
        if not wait_for(lambda: urllib.request.urlopen(base + "/api/health", timeout=1), timeout=30):
            server_log.flush()
            print("后端没起来：\n" + (tmp / "server.log").read_text(encoding="utf-8", errors="replace")[-1500:])
            return 2
        ok("后端就绪", base)

        code, plats = call(base, "GET", "/api/dashboard/platforms")
        badazi = next((p for p in (plats if isinstance(plats, list) else [])
                       if isinstance(p, dict) and p.get("key") == "badazi"), {})
        login = badazi.get("login") or {}
        good = code == 200 and login.get("qr") is True and "扫码" in str(login.get("qr_hint") or "")
        (ok if good else bad)("GET /api/dashboard/platforms：badazi 的 login 带 qr 标记与扫码说明", str(login)[:120])

        code, started = call(base, "POST", "/api/login/start", {"platform": "badazi", "options": {"method": "qr"}})
        good = code == 200 and started.get("kind") == "qr" and started.get("qr", "").startswith("data:image/png;base64,")
        (ok if good else bad)("POST /api/login/start 走扫码流程并返回二维码", f"kind={started.get('kind')} qr={'有' if started.get('qr') else '无'}")
        sid = started.get("session_id")
        if sid:
            _, first = call(base, "GET", f"/api/login/status?session_id={sid}")
            (ok if first.get("qr_status") == "waiting" and "扫码" in str(first.get("message")) else bad)(
                "状态轮询：等待扫码", f"{first.get('qr_status')} / {first.get('message')}")
            _, second = call(base, "GET", f"/api/login/status?session_id={sid}")
            (ok if second.get("qr_status") == "scanned" and "确认" in str(second.get("message")) else bad)(
                "状态轮询：已扫码待确认", f"{second.get('qr_status')} / {second.get('message')}")
            call(base, "POST", "/api/login/cancel", {"session_id": sid})

        browser = subprocess.Popen(
            [exe, "--headless=new", "--no-sandbox", f"--remote-debugging-port={bport}", f"--user-data-dir={profile}",
             "--no-first-run", "--no-default-browser-check", "--disable-gpu", base],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not wait_for(lambda: cdp.version(bport) is not None, timeout=25, interval=0.4):
            bad("headless 浏览器调试端口就绪"); return 1
        target = wait_for(lambda: cdp.pick_page(cdp.targets(bport), "127.0.0.1"), timeout=15, interval=0.3)
        page = cdp.Page(target["webSocketDebuggerUrl"])
        page.viewport(1280, 900)
        page.wait_for("location.protocol === 'http:' && document.readyState !== 'loading'", 20, 0.2)
        page.eval("localStorage.setItem('aic_lang', 'zh'); location.reload()")
        page.wait_for("!!document.querySelector('.app') && !document.querySelector('.app').hidden", 25)
        page.wait_for("!!document.querySelector('.nav-item[data-page=accounts]')", 25)
        page.wait_for("(document.getElementById('content')?.innerText || '').length > 20", 25)
        time.sleep(1.0)
        ok("面板加载", page.eval("document.title") or "")

        page.eval("document.querySelector('.nav-item[data-page=accounts]')?.click()")
        if not page.wait_for("!!document.querySelector('[data-act=add-account]')", 20):
            print("账号页没出现添加账号按钮：", page.eval("(document.body.innerText || '').slice(0, 300)"))
            return 1
        page.eval("document.querySelector('[data-act=add-account]').click()")
        page.wait_for("!!document.querySelector('#add-platform')", 15)
        page.eval("""
          (function(){ const s = document.getElementById('add-platform'); s.value = 'badazi';
            s.dispatchEvent(new Event('change', {bubbles: true})); })();
        """)
        page.wait_for("!!document.querySelector('.local-import [data-act=start-login][data-method=qr]')", 10)
        text = page.eval("document.querySelector('.local-import')?.innerText || ''")
        (ok if "扫码登录" in text and "用百度 App 扫码登录" in text else bad)(
            "添加账号里出现「扫码登录」入口与说明", text.replace("\n", " ")[:120])
        page.eval("document.querySelector('.local-import [data-act=start-login][data-method=qr]').click()")
        has_qr = page.wait_for(
            f"!!document.querySelector('#modal-root img[data-role=qr]') && "
            f"(document.querySelector('#modal-root img[data-role=qr]').getAttribute('src') || '').startsWith('data:image/png;base64,')", 15)
        (ok if has_qr else bad)("点击后弹窗显示二维码图片")
        scanned = page.wait_for(
            "(document.querySelector('#modal-root [data-role=status]')?.textContent || '').includes('已扫码，请在手机上确认')", 12)
        (ok if scanned else bad)("轮询后状态变为「已扫码，请在手机上确认」",
                                 page.eval("document.querySelector('#modal-root [data-role=status]')?.textContent || ''"))
        added = page.wait_for(
            "!document.querySelector('#modal-root .modal') && "
            "document.body.innerText.includes('扫码测试号')", 15)
        toast = page.eval("document.getElementById('toast')?.innerText || ''")
        (ok if added and "已添加" in toast else bad)("扫码成功后自动建号并关弹窗", toast[:80])

        page.eval("localStorage.setItem('aic_lang', 'en'); location.reload()")
        page.wait_for("!!document.querySelector('.app') && !document.querySelector('.app').hidden", 25)
        page.wait_for("!!document.querySelector('.nav-item[data-page=accounts]')", 25)
        page.wait_for("(document.getElementById('content')?.innerText || '').length > 20", 25)
        time.sleep(1.0)
        page.eval("document.querySelector('.nav-item[data-page=accounts]')?.click()")
        if not page.wait_for("!!document.querySelector('[data-act=add-account]')", 20):
            print("账号页没出现添加账号按钮：", page.eval("(document.body.innerText || '').slice(0, 300)"))
            return 1
        page.eval("document.querySelector('[data-act=add-account]').click()")
        page.wait_for("!!document.querySelector('#add-platform')", 15)
        page.eval("""
          (function(){ const s = document.getElementById('add-platform'); s.value = 'badazi';
            s.dispatchEvent(new Event('change', {bubbles: true})); })();
        """)
        english = page.wait_for(
            "(document.querySelector('.local-import [data-act=start-login][data-method=qr]')?.innerText || '').trim() === 'QR login'", 10)
        (ok if english else bad)("英文界面按钮是「QR login」",
                                 page.eval("(document.querySelector('.local-import [data-act=start-login][data-method=qr]')?.innerText || '').trim()"))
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
        try:
            server.terminate()
            server.wait(timeout=5)
        except Exception:
            server.kill()
        shutil.rmtree(tmp, ignore_errors=True)
    passed, total = sum(1 for flag, _ in RESULTS if flag), len(RESULTS)
    print(f"\n结果：{passed}/{total} 通过", flush=True)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
