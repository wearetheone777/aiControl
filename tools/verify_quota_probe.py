#!/usr/bin/env python3
"""F53 补 主动模型配额探测冒烟（单用户模式）：临时数据目录起后端 + headless Edge/Chrome + 本机假上游。

  1. 网关页「账号池健康」里每个能用的账号多一个「测模型配额」按钮；
  2. 点它先弹确认（会消耗真实额度），确认后按路由里的模型逐个发一次 max_tokens=1 的最小请求；
  3. 假上游（127.0.0.1）收到的是每个模型一条：model 对得上、max_tokens == 1；
     200 的模型回「可用」、429 的模型回「被限流」并记上该模型的冷却；
  4. 接口层：POST /api/gateway/pool-health/{id}/probe-models 带 {"models": [...]} 同样生效；
     未知账号 404、models 不是字符串数组 422。

全程临时数据目录（AICTRL_DATA_DIR=临时目录），不碰真实 backend/data，不联网（只连 127.0.0.1）。
    python tools/verify_quota_probe.py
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
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.channels import cdp                # noqa: E402
from app.logins.browser import find_browser  # noqa: E402

RESULTS: list[tuple[bool, str]] = []
LIMITED_MODEL = "quota-limited-model"
OK_MODEL = "smoke-model"


def ok(name, detail=""):
    RESULTS.append((True, name)); print(f"  PASS {name}{('  ' + detail) if detail else ''}", flush=True)


def bad(name, detail=""):
    RESULTS.append((False, name)); print(f"  FAIL {name}{('  ' + detail) if detail else ''}", flush=True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def js(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def call(base: str, method: str, path: str, payload=None):
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(base + path, data=body, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8") or "{}")


def main() -> int:
    exe = find_browser()
    if not exe:
        print("没找到 Chrome / Edge"); return 2
    python = ROOT / "backend" / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    port = free_port()
    data = Path(tempfile.mkdtemp(prefix="aic-qprobe-"))
    env = {**os.environ, "AICTRL_DATA_DIR": str(data), "AICTRL_SEED": "0", "AICTRL_TZ": "Asia/Shanghai"}

    seen: list[dict] = []

    class FakeUpstream(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):     # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            try:
                body = json.loads(raw.decode("utf-8"))
            except ValueError:
                body = {}
            seen.append({"path": self.path, "model": body.get("model"), "max_tokens": body.get("max_tokens")})
            if body.get("model") == LIMITED_MODEL:
                text = json.dumps({"code": "429", "msg": "too many requests"}).encode("utf-8")
                self.send_response(429)
                self.send_header("Content-Type", "application/json")
                self.send_header("Retry-After", "180")
                self.send_header("Content-Length", str(len(text)))
                self.end_headers()
                self.wfile.write(text)
                return
            frames = (b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
                      b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":3,"completion_tokens":1}}\n\n'
                      b"data: [DONE]\n\n")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(frames)))
            self.end_headers()
            self.wfile.write(frames)

    upstream_srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeUpstream)
    upstream_srv.daemon_threads = True
    uport = upstream_srv.server_address[1]
    threading.Thread(target=upstream_srv.serve_forever, daemon=True).start()

    server = subprocess.Popen([str(python), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                               "--port", str(port)], cwd=str(ROOT / "backend"), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    profile = Path(tempfile.mkdtemp(prefix="aic-qprobe-browser-"))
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

        # 一个 workbuddy 池的账号，endpoint 指到本机假上游（不碰真实 WorkBuddy）
        cred = {"accessToken": "at-smoke", "uid": "u-smoke", "endpoint": f"http://127.0.0.1:{uport}"}
        code, acc = call(base, "POST", "/api/accounts",
                         {"platform": "workbuddy", "alias": "演示 WB", "credential_ref": json.dumps(cred)})
        if code != 200:
            print("建账号失败", code, acc); return 2
        aid = acc["id"]
        ok("测试账号已就绪（workbuddy → 本机假上游）", f"账号 #{aid}")
        routes = {OK_MODEL: {"pool": "workbuddy", "model": OK_MODEL},
                  LIMITED_MODEL: {"pool": "workbuddy", "model": LIMITED_MODEL}}
        code, _ = call(base, "PUT", "/api/gateway", {"gateway_model_routes": routes})
        if code != 200:
            print("网关路由保存失败", code); return 2
        ok("网关路由里有两个待探测模型", f"{OK_MODEL} / {LIMITED_MODEL}")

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

        page.eval("document.querySelector('.nav-item[data-page=gateway]')?.click()")
        if page.wait_for("!!document.querySelector('[data-act=gw-probe-models]')", 15):
            label = page.eval("document.querySelector('[data-act=gw-probe-models]').innerText || ''")
            (ok if "测模型配额" in label else bad)("账号池健康里有「测模型配额」按钮", label.strip()[:20])
        else:
            bad("账号池健康里有「测模型配额」按钮")

        # 原生 confirm 改成直接同意，免得 headless 弹窗卡住
        page.eval("window.__confirmSeen = []; window.confirm = m => { window.__confirmSeen.push(m); return true; }")
        page.eval("document.querySelector('[data-act=gw-probe-models]')?.click()")
        modal = "document.querySelector('#modal-root .modal')"
        if page.wait_for(f"({modal}?.innerText || '').includes('模型配额探测')", 30):
            text = page.eval(f"{modal}.innerText")
            good = OK_MODEL in text and LIMITED_MODEL in text and "可用" in text and "被限流" in text
            (ok if good else bad)("点按钮后弹结果：一个可用、一个被限流", f"{len(text)} 字")
            if not good:
                print(text[:400])
        else:
            bad("点按钮后弹结果", str(page.eval(f"({modal}?.innerText || '').slice(0, 120)")))
        confirm_seen = page.eval("(window.__confirmSeen || []).join('|')")
        (ok if "会消耗" in confirm_seen else bad)("点击前有「会消耗真实额度」的确认", str(confirm_seen)[:60])

        models_sent = [x["model"] for x in seen]
        good = sorted(models_sent) == sorted([OK_MODEL, LIMITED_MODEL]) and all(x["max_tokens"] == 1 for x in seen)
        (ok if good else bad)("假上游收到的都是 max_tokens=1 的最小请求", f"{models_sent}")

        # 接口层：上一次点按钮已经记下 quota-limited-model 的冷却
        code, health = call(base, "GET", "/api/gateway/pool-health")
        item = next((a for a in health.get("accounts", []) if a["id"] == aid), None) or {}
        cooling = item.get("model_cooling") or []
        good = any(c["model"] == LIMITED_MODEL for c in cooling)
        (ok if good else bad)("被限流的模型记进了模型冷却", str([c.get("model") for c in cooling])[:80])
        (ok if item.get("cooling") is None else bad)("账号本身没被冷却（只冷却那个模型）")

        code, out = call(base, "POST", f"/api/gateway/pool-health/{aid}/probe-models", {"models": [OK_MODEL]})
        good = code == 200 and out["results"][0]["result"] == "ok" and out["checked"] == 1
        (ok if good else bad)("接口层按指定模型探测 → ok", f"{code} {str(out)[:80]}")
        code, _ = call(base, "POST", "/api/gateway/pool-health/99999/probe-models", {"models": ["x"]})
        (ok if code == 404 else bad)("未知账号 404", str(code))
        code, _ = call(base, "POST", f"/api/gateway/pool-health/{aid}/probe-models", {"models": "not-a-list"})
        (ok if code == 422 else bad)("models 不是数组 422", str(code))

        png = page.screenshot(scale=0.6)
        shot = Path(tempfile.gettempdir()) / "aicontrol-quota-probe-smoke.png"
        shot.write_bytes(png)
        ok("截图", f"{len(png)} 字节 → {shot}")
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
        upstream_srv.shutdown()
        upstream_srv.server_close()
        shutil.rmtree(profile, ignore_errors=True)
        shutil.rmtree(data, ignore_errors=True)
    failed = [n for passed, n in RESULTS if not passed]
    print(f"\n{len(RESULTS)} 项：{len(RESULTS) - len(failed)} 通过 / {len(failed)} 失败")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
