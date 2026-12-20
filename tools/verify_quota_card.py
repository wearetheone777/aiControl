#!/usr/bin/env python3
"""F98 配额卡与签名 Webhook 冒烟（单用户模式）：临时数据目录起后端 + headless Edge/Chrome + 参考接收端。

  1. 通知与平台页有「推送配额卡」按钮，点开是配额卡预览（不发送、不落通知记录）；
  2. 在页面里把自定义 Webhook 指向本进程起的参考接收端（签名密钥 smoke-secret）并保存；
  3. 点「立即推送」→ 提示「配额卡已推送」；参考接收端验签收下：event / card.type / 合计与预览一致；
     通知记录多了一条 quota_card / sent；
  4. 参考接收端策略（真 HTTP，127.0.0.1）：同一个包再来一次 409（重放），坏签名 401。

全程临时数据目录（AICTRL_DATA_DIR=临时目录），不碰真实 backend/data，不联网。
    python tools/verify_quota_card.py
退出码 0 全过，1 有失败，2 环境不满足。
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "tools"))

from app.channels import cdp                # noqa: E402
from app.logins.browser import find_browser  # noqa: E402
import webhook_receiver as wr                # noqa: E402

RESULTS: list[tuple[bool, str]] = []
SECRET = "smoke-secret"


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


def post_raw(url: str, raw: bytes, headers: dict) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=raw, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def main() -> int:
    exe = find_browser()
    if not exe:
        print("没找到 Chrome / Edge"); return 2
    python = ROOT / "backend" / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    port = free_port()
    data = Path(tempfile.mkdtemp(prefix="aic-f98-"))
    env = {**os.environ, "AICTRL_DATA_DIR": str(data), "AICTRL_SEED": "1", "AICTRL_TZ": "Asia/Shanghai"}
    sink = wr.make_server("127.0.0.1", 0, wr.Receiver(SECRET))
    rport = sink.server_address[1]
    threading.Thread(target=sink.serve_forever, daemon=True).start()
    server = subprocess.Popen([str(python), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                               "--port", str(port)], cwd=str(ROOT / "backend"), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    profile = Path(tempfile.mkdtemp(prefix="aic-f98-browser-"))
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

        def api(path, payload=None):
            body = None if payload is None else json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(base + path, data=body, method="POST" if payload is not None else "GET",
                                         headers={"Content-Type": "application/json"})
            return json.loads(urllib.request.urlopen(req, timeout=10).read().decode("utf-8"))

        # 两个普通账号（不带 mock 标记——配额卡和积分中心都不算演示账号），其中一个给一份余额快照
        # → 配额卡合计 100 分、1 个账号余额未知
        cred = json.dumps({"token": "smoke-token"})
        acc = api("/api/accounts", {"platform": "minimax", "alias": "演示甲", "credential_ref": cred})
        api("/api/accounts", {"platform": "minimax", "alias": "演示乙", "credential_ref": cred})
        with sqlite3.connect(data / "aicontrol.db", timeout=10) as conn:
            conn.execute("INSERT INTO balance_snapshots (account_id, day, balance, source, ts) VALUES (?,?,?,?,?)",
                         (acc["id"], time.strftime("%Y-%m-%d"), 100, "reported",
                          time.strftime("%Y-%m-%dT%H:%M:%S")))
        ok("测试账号与余额快照已就绪", f"账号 #{acc['id']}")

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
        if page.wait_for("!!document.querySelector('[data-act=preview-quota-card]')", 15):
            label = page.eval("document.querySelector('[data-act=preview-quota-card]').innerText || ''")
            (ok if "推送配额卡" in label else bad)("通知与平台页有「推送配额卡」按钮", label.strip()[:20])
        else:
            bad("通知与平台页有「推送配额卡」按钮")

        page.eval("document.querySelector('[data-act=preview-quota-card]')?.click()")
        modal = "document.querySelector('#modal-root .modal')"
        if page.wait_for(f"({modal}?.innerText || '').includes('已知余额 100 分')", 10):
            text = page.eval(f"{modal}.innerText")
            checks = [text.find("配额卡") >= 0, "共 2 个账号（2 个启用）" in text, "1 个账号暂无余额" in text,
                      "MiniMax" in text, "立即推送" in text]
            (ok if all(checks) else bad)("配额卡预览弹窗", f"{len(text)} 字")
            if not all(checks):
                print(text[:400])
        else:
            bad("配额卡预览弹窗", str(page.eval(f"({modal}?.innerText || '').slice(0, 120)")))
        if api("/api/notify?event=quota_card") == [] and not sink.accepted:
            ok("预览本身不发送")
        else:
            bad("预览本身不发送", f"sink={len(sink.accepted)}")
        page.eval("closeModal()")

        # 在面板里把自定义 Webhook 指到参考接收端并保存
        page.eval(f"""(() => {{
            const form = document.getElementById('notify-form');
            const url = form.querySelector('[name=webhook_url]');
            url.value = {js(f'http://127.0.0.1:{rport}/hook')};
            url.dispatchEvent(new Event('input', {{bubbles: true}}));
            const sec = form.querySelector('[name=webhook_secret]');
            sec.value = {js(SECRET)};
            sec.dispatchEvent(new Event('input', {{bubbles: true}}));
            form.querySelector('[type=submit]').click();
            return true; }})()""")
        configured = False
        for _ in range(40):
            cfg = api("/api/notify/config")
            if any(c["key"] == "webhook" and c["configured"] for c in cfg["channels"]):
                configured = True
                break
            time.sleep(0.25)
        (ok if configured else bad)("面板保存了 Webhook 地址与签名密钥", f"127.0.0.1:{rport}/hook")
        # 保存后页面会整页重绘：等 Webhook 卡片上的标记变成「已配置」再继续点，避免点到正在被替换的旧节点
        if not page.wait_for("(document.querySelector('[data-channel=webhook]')?.innerText || '').includes('已配置')", 15):
            bad("保存后面板重绘出「已配置」的 Webhook 卡片")
            time.sleep(0.5)

        page.eval("document.querySelector('[data-act=preview-quota-card]')?.click()")
        if page.wait_for("!!document.querySelector('[data-act=send-quota-card]')", 10):
            ok("预览弹窗有「立即推送」按钮")
        else:
            bad("预览弹窗有「立即推送」按钮", str(page.eval(f"({modal}?.innerText || '').slice(0, 120)")))
        page.eval("document.querySelector('[data-act=send-quota-card]')?.click()")
        shown = "document.getElementById('toast')?.classList.contains('show') && (document.getElementById('toast')?.innerText || '')"
        if page.wait_for(shown + ".includes('配额卡已推送')", 10):
            ok("页面提示配额卡已推送")
        else:
            bad("页面提示配额卡已推送", str(page.eval(f"{shown}"))[:80])

        if len(sink.accepted) == 1:
            payload = sink.accepted[0]
            card = payload.get("card") or {}
            good = (payload.get("event") == "quota_card" and card.get("type") == "quota_card"
                    and card.get("version") == 1 and card.get("total", {}).get("accounts") == 2
                    and card.get("total", {}).get("balance") == 100
                    and [p["key"] for p in card.get("platforms", [])] == ["minimax"])
            (ok if good else bad)("参考接收端验签收下配额卡",
                                 f"event={payload.get('event')} card.type={card.get('type')} "
                                 f"balance={card.get('total', {}).get('balance')}")
        else:
            bad("参考接收端收到 1 份配额卡", f"收到 {len(sink.accepted)} 份")
        notes = api("/api/notify?event=quota_card")
        if notes and notes[0]["event"] == "quota_card" and notes[0]["status"] == "sent" and notes[0]["channel"] == "webhook":
            ok("通知记录里多了一条 quota_card / sent")
        else:
            bad("通知记录里多了一条 quota_card / sent", str(notes[:1])[:120])

        # 参考接收端的策略走真 HTTP：同一个包再来 409，坏签名 401
        raw = json.dumps({"event": "smoke_policy", "title": "策略核对"}, ensure_ascii=False,
                         sort_keys=True, separators=(",", ":")).encode("utf-8")
        stamp = str(int(time.time()))
        headers = {"Content-Type": "application/json", "X-AIControl-Timestamp": stamp,
                   "X-AIControl-Signature": wr.sign(SECRET, stamp, raw)}
        url = f"http://127.0.0.1:{rport}/hook"
        code, body = post_raw(url, raw, headers)
        (ok if code == 200 and body.get("ok") else bad)("自造签名包被收下", f"HTTP {code}")
        code, body = post_raw(url, raw, headers)
        (ok if code == 409 and body.get("error") == "replay" else bad)("同包重放被拒（409）", f"HTTP {code}")
        code, body = post_raw(url, raw + b" ", headers)
        (ok if code == 401 and body.get("error") == "bad_signature" else bad)("改了一个字节的包被拒（401）", f"HTTP {code}")

        png = page.screenshot(scale=0.6)
        shot = Path(tempfile.gettempdir()) / "aicontrol-quota-card-smoke.png"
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
        sink.shutdown()
        sink.server_close()
        shutil.rmtree(profile, ignore_errors=True)
        shutil.rmtree(data, ignore_errors=True)
    failed = [n for passed, n in RESULTS if not passed]
    print(f"\n{len(RESULTS)} 项：{len(RESULTS) - len(failed)} 通过 / {len(failed)} 失败")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
