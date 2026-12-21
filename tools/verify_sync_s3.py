#!/usr/bin/env python3
"""F104 补 S3 兼容对象存储同步冒烟：临时数据目录起后端 + 本机假 S3 服务 + headless Edge/Chrome。

  1. 设置页「云端同步（WebDAV / S3）」卡片：后端下拉默认 webdav，WebDAV 输入组可见、S3 输入组隐藏；
  2. 切到 s3 → S3 输入组显示、WebDAV 输入组隐藏；
  3. 填 S3 表单（端点指向本机假 S3、桶 / 区域 / 前缀 / AK / SK / 同步口令）并保存 → 配置落库；
  4. 点「测试连接」→ 假 S3 收到 ListObjectsV2，toast 提示连接正常；
  5. 点「立即同步」→ 假 S3 收到 PUT（backups/aicontrol-sync-*.json），配置里 last_result 写「已上传」；
  6. 点「刷新列表」→ 页面表格出现云端备份文件名；
  7. 英文界面是「Cloud sync (WebDAV / S3)」/「S3 endpoint URL」。

全程临时数据目录（AICTRL_DATA_DIR），不碰真实 backend/data，不联网（假 S3 就在本机回环）。
    python tools/verify_sync_s3.py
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
from urllib.parse import unquote, urlsplit, parse_qs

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
    req = urllib.request.Request(base + path, data=body, method=method, headers={"Content-Type": "application/json"})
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


class FakeS3Server:
    """本机假 S3（路径风格）：ListObjectsV2 / PUT / DELETE，只用来看后端真的发了请求。"""

    def __init__(self, bucket="smoke-bucket"):
        self.bucket = bucket
        self.objects: dict[str, bytes] = {}
        self.calls: list[tuple[str, str, dict]] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _send(self, status, body=b"", ctype="application/xml"):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def _key(self):
                path = unquote(urlsplit(self.path).path)
                prefix = "/" + owner.bucket + "/"
                return path[len(prefix):] if path.startswith(prefix) else ""

            def do_GET(self):
                query = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
                owner.calls.append(("GET", self.path, query))
                if query.get("list-type") == "2":
                    prefix = query.get("prefix", "")
                    rows = "".join(
                        f"<Contents><Key>{k}</Key><LastModified>2026-12-22T01:00:00.000Z</LastModified>"
                        f"<Size>{len(v)}</Size></Contents>"
                        for k, v in sorted(owner.objects.items()) if k.startswith(prefix))
                    body = ('<?xml version="1.0" encoding="UTF-8"?>'
                            '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                            f"<Name>{owner.bucket}</Name><Prefix>{prefix}</Prefix><IsTruncated>false</IsTruncated>"
                            + rows + "</ListBucketResult>").encode()
                    self._send(200, body)
                    return
                key = self._key()
                if key in owner.objects:
                    self._send(200, owner.objects[key], "application/json")
                else:
                    self._send(404, b"<Error><Code>NoSuchKey</Code><Message>no key</Message></Error>")

            def do_PUT(self):
                size = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(size) if size else b""
                owner.calls.append(("PUT", self.path, {}))
                owner.objects[self._key()] = body
                self._send(200)

            def do_DELETE(self):
                owner.calls.append(("DELETE", self.path, {}))
                if owner.objects.pop(self._key(), None) is not None:
                    self._send(204)
                else:
                    self._send(404, b"<Error><Code>NoSuchKey</Code><Message>no key</Message></Error>")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def main() -> int:
    exe = find_browser()
    if not exe:
        print("没找到 Chrome / Edge"); return 2
    python = ROOT / "backend" / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    port = free_port()
    data = Path(tempfile.mkdtemp(prefix="aic-syncs3-"))
    env = {**os.environ, "AICTRL_DATA_DIR": str(data), "AICTRL_SEED": "0", "AICTRL_TZ": "Asia/Shanghai",
           "NO_PROXY": "127.0.0.1,localhost"}
    s3 = FakeS3Server()
    server = subprocess.Popen([str(python), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                               "--port", str(port)], cwd=str(ROOT / "backend"), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    profile = Path(tempfile.mkdtemp(prefix="aic-syncs3-browser-"))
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
        page.viewport(1280, 1000)
        page.wait_for("location.protocol === 'http:' && document.readyState !== 'loading'", 20)
        page.eval("localStorage.setItem('aic_lang', 'zh'); location.reload()")
        time.sleep(1.5)
        if not page.wait_for("!!document.querySelector('.app') && !document.querySelector('.app').hidden", 25):
            print("面板没加载出来"); return 2
        ok("面板加载", page.eval("document.title") or "")

        page.eval("document.querySelector('.nav-item[data-page=settings]')?.click()")
        if not page.wait_for("!!document.querySelector('#sync-backend')", 20):
            bad("设置页有云端同步卡片与后端下拉"); return 1
        ok("设置页有「云端同步（WebDAV / S3）」卡片与后端下拉")
        good = page.eval("document.getElementById('sync-backend').value === 'webdav' && "
                         "!document.querySelector('[data-sync-pane=webdav]').hidden && "
                         "document.querySelector('[data-sync-pane=s3]').hidden")
        (ok if good else bad)("默认 WebDAV：WebDAV 输入组显示，S3 输入组隐藏")

        page.eval("""(() => { const sel = document.getElementById('sync-backend'); sel.value = 's3';
            sel.dispatchEvent(new Event('change', {bubbles: true})); return true; })()""")
        good = page.eval("document.querySelector('[data-sync-pane=webdav]').hidden && "
                         "!document.querySelector('[data-sync-pane=s3]').hidden")
        (ok if good else bad)("切到 S3：S3 输入组显示，WebDAV 输入组隐藏")

        page.eval(f"""(() => {{
            const set = (id, v) => {{ document.getElementById(id).value = v; }};
            set('s3-endpoint', 'http://127.0.0.1:{s3.port}');
            set('s3-bucket', 'smoke-bucket'); set('s3-region', 'us-east-1'); set('s3-prefix', 'backups');
            set('s3-access-key', 'AKSMOKE'); set('s3-secret-key', 'SKSMOKE'); set('sync-passphrase', 'smoke-pass');
            set('sync-keep', '5'); document.getElementById('sync-enabled').checked = true;
            document.querySelector('[data-act=save-sync]')?.click(); return true; }})()""")
        good = wait_for(lambda: call(base, "GET", "/api/sync/config")[1]["data"].get("backend") == "s3")
        (ok if good else bad)("保存 S3 配置 → GET /api/sync/config 的 backend = s3")
        cfg = call(base, "GET", "/api/sync/config")[1]["data"]
        good = (cfg.get("configured") is True and cfg.get("bucket") == "smoke-bucket" and cfg.get("prefix") == "backups"
                and cfg.get("access_key") == "AKSMOKE" and cfg.get("secret_key_set") is True
                and cfg.get("passphrase_set") is True and "s3_secret_key" not in cfg
                and "SKSMOKE" not in json.dumps(cfg))
        (ok if good else bad)("配置落库且不回显 Secret Key / 同步口令")

        # 保存后页面会整块重绘：等重绘完成（后端下拉已反映 s3）再点，免得点在正在被替换的按钮上
        page.wait_for("document.getElementById('sync-backend')?.value === 's3' && "
                      "!!document.querySelector('[data-act=test-sync]')", 15)
        time.sleep(0.5)
        page.eval("document.querySelector('[data-act=test-sync]')?.click()")
        good = wait_for(lambda: "连接正常" in (page.eval("document.getElementById('toast')?.innerText || ''") or ""), 15)
        (ok if good else bad)("点「测试连接」→ toast 提示连接正常")
        (ok if any(c[0] == "GET" and c[2].get("list-type") == "2" for c in s3.calls) else bad)(
            "假 S3 收到 ListObjectsV2 请求")

        page.eval("document.querySelector('[data-act=run-sync]')?.click()")
        good = wait_for(lambda: "已上传" in str(call(base, "GET", "/api/sync/config")[1]["data"].get("last_result", "")), 20)
        (ok if good else bad)("点「立即同步」→ 上次同步结果写「已上传」")
        uploaded = [c for c in s3.calls if c[0] == "PUT"]
        good = bool(uploaded) and uploaded[-1][1].startswith("/smoke-bucket/backups/aicontrol-sync-")
        (ok if good else bad)("假 S3 收到 PUT backups/aicontrol-sync-*.json", uploaded[-1][1] if uploaded else "无")

        page.wait_for("!!document.querySelector('[data-act=sync-list]')", 10)
        page.eval("document.querySelector('[data-act=sync-list]')?.click()")
        good = wait_for(lambda: "aicontrol-sync-" in (page.eval("document.body.innerText || ''") or ""), 15)
        (ok if good else bad)("点「刷新列表」→ 页面出现云端备份文件名")

        # 英文界面
        page.eval("localStorage.setItem('aic_lang', 'en'); location.reload()")
        time.sleep(1.5)
        page.wait_for("!!document.querySelector('.app') && !document.querySelector('.app').hidden", 25)
        page.eval("document.querySelector('.nav-item[data-page=settings]')?.click()")
        page.wait_for("!!document.querySelector('#sync-backend')", 20)
        text = page.eval("document.body.innerText || ''")
        (ok if "Cloud sync (WebDAV / S3)" in text else bad)("英文界面是「Cloud sync (WebDAV / S3)」")
        page.eval("""(() => { const sel = document.getElementById('sync-backend'); sel.value = 's3';
            sel.dispatchEvent(new Event('change', {bubbles: true})); return true; })()""")
        (ok if "S3 endpoint URL" in (page.eval("document.body.innerText || ''") or "") else bad)(
            "英文界面 S3 表单是「S3 endpoint URL」")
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
        s3.close()
        shutil.rmtree(profile, ignore_errors=True)
        shutil.rmtree(data, ignore_errors=True)
    failed = [n for passed, n in RESULTS if not passed]
    print(f"\n{len(RESULTS)} 项：{len(RESULTS) - len(failed)} 通过 / {len(failed)} 失败")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
