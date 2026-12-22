#!/usr/bin/env python3
"""F105 浏览器扩展弹窗冒烟：假面板服务器 + 注入 chrome API 存根 + headless Edge/Chrome。

  用 extension/popup.html / core.js / popup.js 原文件，在测试页里注入 chrome.* 存根（cookies / storage /
  tabs / scripting），点「读取并导入」按站点分别验证 POST /api/accounts 的请求体：
    1. 豆包：platform=doubao，credential_ref={"cookie":"sessionid=...; uid_tt=...; other=..."}，默认别名；
    2. 百度搭子：合并 console + www.baidu.com Cookie，csrf 去引号，bce-sessionid 取第一条；
    3. ModelScope：cookie 原样拼头；
    4. 智谱清言：token + localStorage 里的 chatglm-deid → device_id；
    5. 不支持的站点：按钮禁用并提示支持列表；
    6. 面板令牌随 X-AIC-Token 带上；面板地址保存在 chrome.storage.local。

不联网、不加载真实扩展（真实 chrome.cookies 权限与真实扩展安装未验证）。退出码 0 全过，1 失败，2 环境不满足。
    python tools/verify_extension.py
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.channels import cdp                # noqa: E402
from app.logins.browser import find_browser  # noqa: E402

EXT = ROOT / "extension"
RESULTS: list[tuple[bool, str]] = []

STUB = r"""
<script>
(function () {
  var site = new URLSearchParams(location.search).get('site') || 'doubao';
  var TABS = {
    doubao: {id: 1, url: 'https://www.doubao.com/chat/'},
    badazi: {id: 2, url: 'https://console.bce.baidu.com/dumate/channel'},
    modelscope: {id: 3, url: 'https://www.modelscope.cn/home'},
    zhipu: {id: 4, url: 'https://chatglm.cn/main'},
    qwenwork: {id: 6, url: 'https://qwenwork.cn/app/'},
    none: {id: 5, url: 'https://example.com/'}
  };
  var COOKIES = {
    doubao: {all: [{name: 'sessionid', value: 'sid-smoke'}, {name: 'uid_tt', value: 'uid1'},
                   {name: 'other', value: 'x'}, {name: 'empty', value: ''}]},
    badazi: {
      'console.bce.baidu.com': [{name: 'bce-user-info', value: '"csrf-smoke"'},
                                {name: 'bce-sessionid', value: 'sess-smoke'}],
      'www.baidu.com': [{name: 'BDUSS', value: 'bduss-smoke'}, {name: 'bce-sessionid', value: 'sess-dup'}]
    },
    modelscope: {all: [{name: 'm_session', value: 'ms-smoke'}]},
    zhipu: {all: [{name: 'chatglm_token', value: 'tok-smoke'}]},
    qwenwork: {all: [{name: 'qwenwork_session', value: 'qw-smoke'}, {name: 'cna', value: 'c1'}]},
    none: {all: []}
  };
  window.__saved = [];
  window.chrome = {
    runtime: {lastError: undefined},
    storage: {local: {
      get: function (defaults, cb) { cb({panelUrl: location.origin, token: 'smoke-token'}); },
      set: function (obj, cb) { window.__saved.push(obj); if (cb) cb(); }
    }},
    tabs: {query: function (q, cb) { cb([TABS[site]]); }},
    cookies: {getAll: function (opts, cb) {
      var host = new URL(opts.url).hostname;
      if (site === 'badazi') { cb(COOKIES.badazi[host] || []); return; }
      cb((COOKIES[site] && COOKIES[site].all) || []);
    }},
    scripting: {executeScript: function (opts, cb) {
      cb([{result: site === 'zhipu' ? 'deid-smoke' : null}]);
    }}
  };
})();
</script>
"""


def ok(name, detail=""):
    RESULTS.append((True, name)); print(f"  PASS {name}{('  ' + detail) if detail else ''}", flush=True)


def bad(name, detail=""):
    RESULTS.append((False, name)); print(f"  FAIL {name}{('  ' + detail) if detail else ''}", flush=True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(fn, timeout=15.0, interval=0.2):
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


def harness_html() -> bytes:
    html = (EXT / "popup.html").read_text(encoding="utf-8")
    need_sec_end = html.index("</head>")
    html = html[:need_sec_end] + STUB + html[need_sec_end:]
    html = html.replace('src="core.js"', 'src="/test/core.js"').replace('src="popup.js"', 'src="/test/popup.js"')
    return html.encode("utf-8")


def main() -> int:
    exe = find_browser()
    if not exe:
        print("没找到 Chrome / Edge"); return 2
    manifest = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("manifest_version") != 3 or manifest.get("action", {}).get("default_popup") != "popup.html":
        bad("manifest 是 MV3 且默认弹窗为 popup.html"); return 1
    ok("manifest 是 MV3 且默认弹窗为 popup.html")

    posted: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, body: bytes, ctype="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/test/harness.html":
                return self._send(200, harness_html(), "text/html; charset=utf-8")
            if path == "/test/core.js":
                return self._send(200, (EXT / "core.js").read_bytes(), "text/javascript; charset=utf-8")
            if path == "/test/popup.js":
                return self._send(200, (EXT / "popup.js").read_bytes(), "text/javascript; charset=utf-8")
            return self._send(404, b"{}")

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            posted.append({"body": body, "token": self.headers.get("X-AIC-Token") or ""})
            reply = json.dumps({"id": 7, "alias": body.get("alias")}).encode("utf-8")
            return self._send(200, reply)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    profile = Path(tempfile.mkdtemp(prefix="aic-ext-browser-"))
    bport = free_port()
    browser = subprocess.Popen(
        [exe, "--headless=new", "--no-sandbox", f"--remote-debugging-port={bport}", f"--user-data-dir={profile}",
         "--no-first-run", "--no-default-browser-check", "--disable-gpu", base + "/test/harness.html?site=doubao"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    page = None
    try:
        if not wait_for(lambda: cdp.version(bport) is not None, timeout=25, interval=0.4):
            bad("headless 浏览器调试端口就绪"); return 1
        target = wait_for(lambda: cdp.pick_page(cdp.targets(bport), "127.0.0.1"), timeout=15, interval=0.3)
        page = cdp.Page(target["webSocketDebuggerUrl"])
        page.viewport(1280, 800)
        page.wait_for("document.readyState === 'complete'", 20, 0.2)

        def open_site(site: str):
            page.eval(f"location.href = '/test/harness.html?site={site}'")
            page.wait_for("location.search.includes('site=%s') && document.readyState === 'complete'" % site, 15, 0.2)
            page.wait_for("!!document.getElementById('capture') && !document.getElementById('capture').disabled || "
                          "(document.getElementById('site')?.textContent || '').includes('不支持')", 15, 0.2)
            time.sleep(0.4)

        def site_text():
            return (page.eval("document.getElementById('site')?.textContent || ''") or "").strip()

        def alias_value():
            return (page.eval("document.getElementById('alias')?.value || ''") or "").strip()

        def capture_and_wait(before_count: int):
            page.eval("document.getElementById('capture').click()")
            good = wait_for(lambda: len(posted) > before_count and
                            "已导入" in (page.eval("document.getElementById('status')?.textContent || ''") or ""), timeout=10)
            return good

        # 1) 豆包
        open_site("doubao")
        (ok if site_text() == "豆包" and alias_value() == "豆包（网页导入）" else bad)(
            "豆包：识别站点并填默认别名", f"{site_text()} / {alias_value()}")
        n = len(posted)
        good = capture_and_wait(n)
        sent = posted[-1] if len(posted) > n else {}
        cred = json.loads(sent.get("body", {}).get("credential_ref") or "{}")
        (ok if good and sent.get("body", {}).get("platform") == "doubao"
         and cred.get("cookie") == "sessionid=sid-smoke; uid_tt=uid1; other=x"
         and sent.get("body", {}).get("alias") == "豆包（网页导入）" and sent.get("token") == "smoke-token" else bad)(
            "豆包：POST /api/accounts 带 Cookie 头 / 默认别名 / 令牌", json.dumps(cred, ensure_ascii=False)[:120])
        (ok if "已导入：豆包（网页导入）（#7）" in (page.eval("document.getElementById('status').textContent") or "") else bad)(
            "弹窗显示导入成功与账号编号", page.eval("document.getElementById('status').textContent") or "")
        saved = page.eval("JSON.stringify(window.__saved[0] || null)") or ""
        (ok if "smoke-token" in saved and base in saved else bad)(
            "面板地址与令牌写回 chrome.storage.local", saved[:100])

        # 2) 百度搭子
        open_site("badazi")
        n = len(posted)
        good = capture_and_wait(n)
        sent = posted[-1] if len(posted) > n else {}
        cred = json.loads(sent.get("body", {}).get("credential_ref") or "{}")
        ok_badazi = (good and sent.get("body", {}).get("platform") == "badazi"
                     and cred.get("csrf") == "csrf-smoke"
                     and "bce-sessionid=sess-smoke" in cred.get("cookie", "")
                     and "BDUSS=bduss-smoke" in cred.get("cookie", "")
                     and "sess-dup" not in cred.get("cookie", ""))
        (ok if ok_badazi else bad)("百度搭子：合并 Cookie、csrf 去引号、同名取第一条", json.dumps(cred, ensure_ascii=False)[:140])

        # 3) ModelScope
        open_site("modelscope")
        n = len(posted)
        good = capture_and_wait(n)
        sent = posted[-1] if len(posted) > n else {}
        cred = json.loads(sent.get("body", {}).get("credential_ref") or "{}")
        (ok if good and sent.get("body", {}).get("platform") == "modelscope"
         and cred.get("cookie") == "m_session=ms-smoke" else bad)("ModelScope：Cookie 导入", json.dumps(cred)[:100])

        # 4) 智谱清言
        open_site("zhipu")
        n = len(posted)
        good = capture_and_wait(n)
        sent = posted[-1] if len(posted) > n else {}
        cred = json.loads(sent.get("body", {}).get("credential_ref") or "{}")
        (ok if good and sent.get("body", {}).get("platform") == "zhipu"
         and cred == {"token": "tok-smoke", "device_id": "deid-smoke"} else bad)(
            "智谱清言：token + localStorage 设备号", json.dumps(cred)[:120])

        # 4b) 千问办公：网页登录态是 HttpOnly Cookie，整串 + edition=cn 进凭据
        open_site("qwenwork")
        (ok if site_text() == "千问办公 QwenWork" and alias_value() == "千问办公（网页导入）" else bad)(
            "千问办公：识别站点并填默认别名", f"{site_text()} / {alias_value()}")
        n = len(posted)
        good = capture_and_wait(n)
        sent = posted[-1] if len(posted) > n else {}
        cred = json.loads(sent.get("body", {}).get("credential_ref") or "{}")
        (ok if good and sent.get("body", {}).get("platform") == "qwenwork"
         and cred == {"cookie": "qwenwork_session=qw-smoke; cna=c1", "edition": "cn"} else bad)(
            "千问办公：Cookie + edition=cn 导入", json.dumps(cred, ensure_ascii=False)[:120])

        # 5) 不支持的站点
        open_site("none")
        disabled = page.eval("!!document.getElementById('capture').disabled")
        hint = page.eval("document.getElementById('hint').textContent || ''")
        site = site_text()
        (ok if disabled and "暂不支持" in site and "支持" in hint else bad)(
            "不支持的站点：按钮禁用并提示支持列表", f"{site} / {hint}")
    finally:
        if page is not None:
            try:
                page.close()
            except Exception:
                pass
        try:
            cdp.Cdp(bport).call("Browser.close")
        except Exception:
            browser.kill()
        try:
            server.shutdown()
        except Exception:
            pass
        shutil.rmtree(profile, ignore_errors=True)
    passed, total = sum(1 for flag, _ in RESULTS if flag), len(RESULTS)
    print(f"\n结果：{passed}/{total} 通过", flush=True)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
