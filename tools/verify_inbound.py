#!/usr/bin/env python3
"""F98 入站回调冒烟（单用户模式）：临时数据目录起后端 + headless Edge/Chrome。

  1. 通知与平台页有「入站回调」卡片和密钥输入框（密码框，不回显）；
  2. 在面板里填签名密钥并保存 → `/api/notify/config` 的 inbound_secret_set 为 True、响应里没有密钥原文
     → 页面重绘后输入框占位变成「留空保持不变」；
  3. POST /api/inbound/event（带 X-AIControl-Timestamp / X-AIControl-Signature，HMAC-SHA256）：
     ping 200 · quota_card 200（返回的卡与账号余额对得上）· 未知动作（checkin）400 且只列 ping / quota_card
     · 无签名 401 · 错签名 401 · 旧时间戳 401 · 同签名重放 409。

全程临时数据目录（AICTRL_DATA_DIR=临时目录），不碰真实 backend/data，不联网（只连 127.0.0.1）。
    python tools/verify_inbound.py
退出码 0 全过，1 有失败，2 环境不满足。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import shutil
import socket
import sqlite3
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
SECRET = "smoke-inbound-secret"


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


def sign(secret: str, stamp: str, raw: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), stamp.encode("ascii") + b"." + raw,
                                hashlib.sha256).hexdigest()


def inbound(base: str, raw: bytes, headers: dict) -> tuple[int, dict]:
    req = urllib.request.Request(base + "/api/inbound/event", data=raw, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def signed_post(base: str, payload: dict, *, secret: str = SECRET, stamp: str | None = None):
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    stamp = str(int(time.time())) if stamp is None else stamp
    headers = {"Content-Type": "application/json", "X-AIControl-Timestamp": stamp,
               "X-AIControl-Signature": sign(secret, stamp, raw)}
    return inbound(base, raw, headers), headers, raw


def main() -> int:
    exe = find_browser()
    if not exe:
        print("没找到 Chrome / Edge"); return 2
    python = ROOT / "backend" / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    port = free_port()
    data = Path(tempfile.mkdtemp(prefix="aic-inbound-"))
    env = {**os.environ, "AICTRL_DATA_DIR": str(data), "AICTRL_SEED": "1", "AICTRL_TZ": "Asia/Shanghai"}
    server = subprocess.Popen([str(python), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                               "--port", str(port)], cwd=str(ROOT / "backend"), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    profile = Path(tempfile.mkdtemp(prefix="aic-inbound-browser-"))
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

        # 一个普通账号（不带 mock 标记）+ 一份余额快照 → 配额卡合计 100 分
        acc = api("/api/accounts", {"platform": "minimax", "alias": "演示甲",
                                    "credential_ref": json.dumps({"token": "smoke-token"})})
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
        if page.wait_for("!!document.querySelector('#notify-form input[name=inbound_secret]')", 15):
            info = page.eval("""(() => { const el = document.querySelector('#notify-form input[name=inbound_secret]');
                const card = el.closest('.card'); return (el.type || '') + '|' + ((card && card.innerText) || ''); })()""")
            has_card = "入站回调" in info and "只读" in info and info.startswith("password|")
            (ok if has_card else bad)("通知与平台页有「入站回调」卡片与密码框", info.split("|")[0])
        else:
            bad("通知与平台页有「入站回调」卡片与密码框")

        page.eval(f"""(() => {{ const form = document.getElementById('notify-form');
            const el = form.querySelector('input[name=inbound_secret]');
            el.value = {js(SECRET)};
            el.dispatchEvent(new Event('input', {{bubbles: true}}));
            form.querySelector('[type=submit]').click();
            return true; }})()""")
        configured = False
        cfg_text = ""
        for _ in range(40):
            cfg_text = urllib.request.urlopen(base + "/api/notify/config", timeout=5).read().decode("utf-8")
            if json.loads(cfg_text).get("inbound_secret_set") is True:
                configured = True
                break
            time.sleep(0.25)
        (ok if configured else bad)("面板保存了入站签名密钥（inbound_secret_set）")
        (ok if SECRET not in cfg_text else bad)("配置接口不回显入站密钥")
        if page.wait_for("document.querySelector('input[name=inbound_secret]')?.placeholder === '留空保持不变'", 15):
            ok("重绘后输入框显示「留空保持不变」")
        else:
            bad("重绘后输入框显示「留空保持不变」")
        page.eval("closeModal()")

        (status, body), headers, raw = signed_post(base, {"action": "ping"})
        if status == 200 and body.get("ok") is True and body.get("action") == "ping" and body.get("data", {}).get("pong") is True:
            ok("带签名 ping → 200 pong")
        else:
            bad("带签名 ping → 200 pong", f"{status} {str(body)[:100]}")

        (status, body), _, _ = signed_post(base, {"action": "quota_card"})
        card = (body.get("data") or {}).get("card") or {}
        good = (status == 200 and body.get("action") == "quota_card" and card.get("type") == "quota_card"
                and card.get("total", {}).get("accounts") == 1 and card.get("total", {}).get("balance") == 100)
        (ok if good else bad)("带签名 quota_card → 200 返回配额卡",
                             f"accounts={card.get('total', {}).get('accounts')} balance={card.get('total', {}).get('balance')}")

        (status, body), _, _ = signed_post(base, {"action": "checkin"})
        good = status == 400 and body.get("error") == "unknown_action" and body.get("actions") == ["ping", "quota_card"]
        (ok if good else bad)("只读白名单：checkin 等写动作 400 并列出允许动作", f"{status} {str(body)[:80]}")

        status, body = inbound(base, raw, {"Content-Type": "application/json"})
        (ok if status == 401 and body.get("error") == "missing_signature" else bad)("无签名 401 missing_signature", f"{status}")
        (status, body), _, _ = signed_post(base, {"action": "ping"}, secret="wrong-secret")
        (ok if status == 401 and body.get("error") == "bad_signature" else bad)("错签名 401 bad_signature", f"{status}")
        (status, body), _, _ = signed_post(base, {"action": "ping"}, stamp=str(int(time.time() - 400)))
        (ok if status == 401 and body.get("error") == "timestamp_out_of_window" else bad)("旧时间戳 401 timestamp_out_of_window", f"{status}")
        # 同一个签名再发一次 → 409 重放
        status, body = inbound(base, raw, headers)
        (ok if status == 409 and body.get("error") == "replay" else bad)("同签名重放 409 replay", f"{status}")

        png = page.screenshot(scale=0.6)
        shot = Path(tempfile.gettempdir()) / "aicontrol-inbound-smoke.png"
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
        shutil.rmtree(profile, ignore_errors=True)
        shutil.rmtree(data, ignore_errors=True)
    failed = [n for passed, n in RESULTS if not passed]
    print(f"\n{len(RESULTS)} 项：{len(RESULTS) - len(failed)} 通过 / {len(failed)} 失败")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
