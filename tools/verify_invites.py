#!/usr/bin/env python3
"""F19 补 Loomy 邀请码只读展示冒烟（单用户模式）：临时数据目录起后端 + 本机假 Loomy 端点 + headless Edge/Chrome。

  1. 账号详情弹窗里多一块「邀请码」表格（邀请码 / 已用 / 上限 / 状态）与只读说明；
  2. 数据来自 GET /api/accounts/{id}/invites → LoomyAdapter.invites() → 假 Loomy 的 /api/v1/invitation-codes；
  3. 别的平台（没有 invites()）接口回 supported=false，面板里没有「邀请码」这一块；
  4. 只读：没有任何邀请 / 绑定按钮，假端点也没收到写请求（除有空列表时的 first-login 初始化）；
  5. 英文界面下这一块是「Invite codes」。

全程临时数据目录（AICTRL_DATA_DIR），不碰真实 backend/data，不联网（只连 127.0.0.1）。
    python tools/verify_invites.py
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
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
    data = Path(tempfile.mkdtemp(prefix="aic-invites-"))
    env = {**os.environ, "AICTRL_DATA_DIR": str(data), "AICTRL_SEED": "0", "AICTRL_TZ": "Asia/Shanghai"}

    seen: list[tuple[str, str]] = []
    invites_body = {"code": "000000", "data": {"list": [
        {"inviteCode": "LOOMYINV1", "usedCount": 2, "maxUses": 15, "status": "active"},
        {"inviteCode": "LOOMYINV2", "usedCount": 0, "maxUses": 3, "status": "expired"},
    ]}}
    today = date.today().isoformat()
    summary_body = {"success": True, "data": {"permanent": 1200, "daily": 0,
                                              "dailyCheckIn": {"status": "claimed", "amount": 5000,
                                                               "businessDate": today}}}

    class FakeLoomy(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code: int, body: dict):
            text = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(text)))
            self.end_headers()
            self.wfile.write(text)

        def do_GET(self):     # noqa: N802
            seen.append(("GET", self.path))
            if self.path.startswith("/api/v1/invitation-codes"):
                return self._send(200, invites_body)
            if self.path.startswith("/api/workspace/auth/points-summary"):
                return self._send(200, summary_body)
            return self._send(404, {"error": "not found"})

        def do_POST(self):    # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            seen.append(("POST", self.path))
            if self.path.startswith("/api/workspace/points/first-login"):
                return self._send(200, {"success": True, "data": {}})
            return self._send(404, {"error": "not found"})

    fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeLoomy)
    fake.daemon_threads = True
    uport = fake.server_address[1]
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    server = subprocess.Popen([str(python), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                               "--port", str(port)], cwd=str(ROOT / "backend"), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    profile = Path(tempfile.mkdtemp(prefix="aic-invites-browser-"))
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

        cred = {"token": "smoke-token", "points_base": f"http://127.0.0.1:{uport}",
                "workspace_base": f"http://127.0.0.1:{uport}/api/workspace"}
        code, acc = call(base, "POST", "/api/accounts",
                         {"platform": "loomy", "alias": "Loomy 冒烟", "credential_ref": json.dumps(cred)})
        if code != 200:
            print("建 loomy 账号失败", code, acc); return 2
        aid = acc["id"]
        ok("测试账号已就绪（loomy → 本机假端点）", f"账号 #{aid}")
        code, other = call(base, "POST", "/api/accounts",
                           {"platform": "doubao", "alias": "别的平台",
                            "credential_ref": json.dumps({"mock": True})})
        if code != 200:
            print("建 doubao 账号失败", code, other); return 2
        other_id = other["id"]

        code, resp = call(base, "GET", f"/api/accounts/{aid}/invites")
        good = (code == 200 and resp.get("ok") is True and [v["code"] for v in resp.get("invites", [])]
                == ["LOOMYINV1", "LOOMYINV2"])
        (ok if good else bad)("接口：GET /api/accounts/{id}/invites 返回两条邀请码", f"{code} {str(resp)[:120]}")
        good = resp.get("invites", [{}])[0] == {"id": "LOOMYINV1", "code": "LOOMYINV1", "used": 2, "limit": 15,
                                                "status": "active"}
        (ok if good else bad)("字段归一：id / code / used / limit / status", str(resp.get("invites", [None])[0]))
        (ok if ("GET", "/api/v1/invitation-codes") in seen else bad)("假 Loomy 端点收到 invitation-codes 请求")
        code, resp = call(base, "GET", f"/api/accounts/{other_id}/invites")
        good = code == 200 and resp.get("supported") is False and "邀请码" in resp.get("message", "")
        (ok if good else bad)("别的平台（doubao）supported=false", str(resp)[:80])
        (ok if call(base, "GET", "/api/accounts/99999/invites")[0] == 404 else bad)("未知账号 404")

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

        page.eval("document.querySelector('.nav-item[data-page=accounts]')?.click()")
        if not page.wait_for(f"!!document.querySelector('[data-act=detail][data-id=\"{aid}\"]')", 15):
            bad("账号页有详情按钮"); return 1
        page.eval(f"document.querySelector('[data-act=detail][data-id=\"{aid}\"]').click()")
        modal = "document.querySelector('#modal-root .modal')"
        good = page.wait_for(f"(({modal}?.innerText || '').includes('邀请码') && "
                             f"({modal}?.innerText || '').includes('LOOMYINV1'))", 25)
        if good:
            text = page.eval(f"{modal}.innerText")
            ok("账号详情里有「邀请码」块并显示两条邀请码")
            good = all(word in text for word in ("LOOMYINV1", "LOOMYINV2", "已用", "上限", "状态",
                                                 "active", "expired", "只读展示"))
            (ok if good else bad)("表格列与只读说明都在", f"{len(text)} 字")
            if not good:
                print(text[:600])
            buttons = page.eval(f"""[...document.querySelectorAll('#modal-root .modal button')]
                .map(b => (b.innerText || '').trim()).filter(t => /邀请|绑定/.test(t))""")
            (ok if not buttons else bad)("没有邀请 / 绑定按钮（只读）", str(buttons)[:80])
        else:
            bad("账号详情里有「邀请码」块", str(page.eval(f"({modal}?.innerText || '').slice(0, 200)")))

        png = page.screenshot(scale=0.6)
        shot = Path(tempfile.gettempdir()) / "aicontrol-invites-smoke.png"
        shot.write_bytes(png)
        ok("截图（中文）", f"{len(png)} 字节 → {shot}")

        # 英文界面：这一块翻成 Invite codes
        page.eval("localStorage.setItem('aic_lang', 'en'); location.reload()")
        time.sleep(1.5)
        page.wait_for("!!document.querySelector('.app') && !document.querySelector('.app').hidden", 25)
        page.eval("document.querySelector('.nav-item[data-page=accounts]')?.click()")
        page.wait_for(f"!!document.querySelector('[data-act=detail][data-id=\"{aid}\"]')", 15)
        page.eval(f"document.querySelector('[data-act=detail][data-id=\"{aid}\"]').click()")
        good = page.wait_for(f"({modal}?.innerText || '').includes('Invite codes') && "
                             f"({modal}?.innerText || '').includes('LOOMYINV1')", 25)
        (ok if good else bad)("英文界面是「Invite codes」", str(page.eval(f"({modal}?.innerText || '').slice(0, 160)")))

        writes = [p for m, p in seen if m == "POST"]
        (ok if not writes else bad)("假端点没有收到写请求（只读）", str(writes)[:80])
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
        fake.shutdown()
        fake.server_close()
        shutil.rmtree(profile, ignore_errors=True)
        shutil.rmtree(data, ignore_errors=True)
    failed = [n for passed, n in RESULTS if not passed]
    print(f"\n{len(RESULTS)} 项：{len(RESULTS) - len(failed)} 通过 / {len(failed)} 失败")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
