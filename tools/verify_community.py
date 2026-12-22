#!/usr/bin/env python3
"""F119 小浣熊社区 21 天打卡面板卡片冒烟（单用户模式）：临时数据目录 + 本机假社区端点 + headless Edge/Chrome。

  1. GET /api/accounts/{id}/community → XiaoHuanXiongAdapter.community_status() → 假社区端点（calendar / assets /
     lottery-records），只读：不消耗抽奖次数、不发写请求；
  2. 账号详情弹窗多一块「小浣熊社区打卡」：今日已打卡 / 累计打卡 N 天 / 剩余抽奖 N 次 / 坚果余额 / 抽奖奖品与时间；
  3. 别的平台（没有 community_status()）接口回 supported=false，未知账号 404；
  4. 英文界面下这一块翻成 Raccoon community check-in / Checked in / Draws left 等；
  5. 截图写到系统临时目录 aicontrol-community-smoke-zh.png。

全程临时数据目录（AICTRL_DATA_DIR），不碰真实 backend/data，不联网（只连 127.0.0.1）。
    python tools/verify_community.py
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
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.channels import cdp                # noqa: E402
from app.logins.browser import find_browser  # noqa: E402

RESULTS: list[tuple[bool, str]] = []
CST = timezone(timedelta(hours=8))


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
    if not python.exists():
        python = Path(sys.executable)
    port = free_port()
    data = Path(tempfile.mkdtemp(prefix="aic-community-"))
    today = datetime.now(CST).date().isoformat()
    day = datetime.now(CST).date()
    days = [(day - timedelta(days=i)).isoformat() for i in range(4, -1, -1)]

    seen: list[tuple[str, str]] = []
    calendar_body = {"biz_code": "success", "message": "", "data": {"activity_status": "active", "cycles": [{
        "cycle_index": 2, "cycle_start": (day - timedelta(days=2)).isoformat(),
        "cycle_end": (day + timedelta(days=4)).isoformat(), "consecutive_days": 3,
        "makeup_used": 0, "makeup_limit": 2,
        "days": [{"date": d, "status": "checked_auto"} for d in days]
        + [{"date": (day + timedelta(days=1)).isoformat(), "status": "future"}]}]}}
    assets_body = {"biz_code": "success", "message": "", "data": {
        "activity_code": "2026-winter", "draw_count": 0, "nut_balance": 52, "remaining_checkin_count": 0,
        "total_checkin_days": 5, "current_cycle_consecutive_days": 3, "remaining_makeup_quota": 0}}
    records_body = {"biz_code": "success", "message": "", "data": {
        "paging": {"offset": 0, "limit": 20, "total": 2},
        "items": [{"prize_name": "会员 8 折优惠券", "created_at": today + "T02:42:40.181886+08:00"},
                  {"prize_name": "坚果 ×8", "created_at": today + "T02:42:38.923602+08:00"}]}}
    balance_body = {"code": 0, "message": "success", "data": {
        "available_points": 12270, "daily_points": 300, "monthly_points": 0, "reward_points": 0,
        "topup_points": 11970}}

    class FakeCommunity(BaseHTTPRequestHandler):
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
            if self.path.startswith("/api/web/community/v1/activities/2026-winter/checkin/calendar"):
                return self._send(200, calendar_body)
            if self.path.startswith("/api/web/community/v1/activities/2026-winter/me/assets"):
                return self._send(200, assets_body)
            if self.path.startswith("/api/web/community/v1/activities/2026-winter/me/lottery-records"):
                return self._send(200, records_body)
            if self.path.startswith("/api/web/points/v1/balance"):
                return self._send(200, balance_body)
            return self._send(404, {"biz_code": "not_found", "message": "not found"})

        def do_POST(self):    # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            seen.append(("POST", self.path))
            return self._send(405, {"biz_code": "read_only_smoke", "message": "read only"})

    fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeCommunity)
    fake.daemon_threads = True
    uport = fake.server_address[1]
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    # 临时启动脚本：把社区 / 办公基址指到本机假上游，再用 uvicorn 起临时实例（临时端口，不碰 8123）
    runner = data / "run_srv.py"
    runner.write_text(
        "import os, sys\n"
        f"sys.path.insert(0, {str(ROOT / 'backend')!r})\n"
        "os.environ.setdefault('AICTRL_SEED', '0')\n"
        "from app.adapters import session_quota\n"
        f"session_quota.XiaoHuanXiongAdapter.COMMUNITY = {('http://127.0.0.1:%d' % uport)!r}\n"
        f"session_quota.XiaoHuanXiongAdapter.BASE = {('http://127.0.0.1:%d' % uport)!r}\n"
        "import uvicorn\n"
        "from app.main import app\n"
        f"uvicorn.run(app, host='127.0.0.1', port={port}, log_level='warning')\n",
        encoding="utf-8")
    env = {**os.environ, "AICTRL_DATA_DIR": str(data), "AICTRL_SEED": "0", "AICTRL_TZ": "Asia/Shanghai"}
    server = subprocess.Popen([str(python), str(runner)], cwd=str(ROOT / "backend"), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    profile = Path(tempfile.mkdtemp(prefix="aic-community-browser-"))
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
        ok("后端就绪（临时数据目录 + 临时端口）", base)

        cred = {"cookie": "raccoon_token=smoke-token"}
        code, acc = call(base, "POST", "/api/accounts",
                         {"platform": "xiaohuanxiong", "alias": "小浣熊社区冒烟", "credential_ref": json.dumps(cred)})
        if code != 200:
            print("建 xiaohuanxiong 账号失败", code, acc); return 2
        aid = acc["id"]
        code, other = call(base, "POST", "/api/accounts",
                           {"platform": "doubao", "alias": "别的平台", "credential_ref": json.dumps({"mock": True})})
        other_id = other.get("id")

        code, resp = call(base, "GET", f"/api/accounts/{aid}/community")
        good = (code == 200 and resp.get("ok") is True and resp.get("today_checked_in") is True
                and resp.get("total_checkin_days") == 5 and resp.get("draw_count") == 0
                and resp.get("nut_balance") == 52
                and [d["prize"] for d in resp.get("draws", [])] == ["会员 8 折优惠券", "坚果 ×8"])
        (ok if good else bad)("接口：GET /api/accounts/{id}/community 返回状态与 2 条抽奖记录", f"{code} {str(resp)[:160]}")
        code, resp = call(base, "GET", f"/api/accounts/{other_id}/community")
        good = code == 200 and resp.get("supported") is False and "社区打卡" in resp.get("message", "")
        (ok if good else bad)("别的平台（doubao）supported=false", str(resp)[:80])
        (ok if call(base, "GET", "/api/accounts/99999/community")[0] == 404 else bad)("未知账号 404")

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
        page.viewport(1280, 1100)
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
        good = page.wait_for(f"({modal}?.innerText || '').includes('小浣熊社区打卡') && "
                             f"({modal}?.innerText || '').includes('会员 8 折优惠券')", 25)
        if good:
            text = page.eval(f"{modal}.innerText")
            ok("账号详情里有「小浣熊社区打卡」块并显示奖品")
            good = all(word in text for word in ("今日社区打卡", "已打卡", "累计打卡", "5 天", "剩余抽奖",
                                                 "0 次", "坚果余额", "52", "坚果 ×8", "会员 8 折优惠券",
                                                 "抽奖奖品", "抽奖时间", "今日"))
            (ok if good else bad)("今日状态 / 累计天数 / 剩余抽奖 / 坚果余额 / 抽奖记录都在", f"{len(text)} 字")
            if not good:
                print(text[:900])
        else:
            bad("账号详情里有「小浣熊社区打卡」块", str(page.eval(f"({modal}?.innerText || '').slice(0, 240)")))

        page.eval("(() => { const s = [...document.querySelectorAll('#modal-root .modal .summary-grid')]"
                  ".find(el => (el.innerText || '').includes('今日社区打卡'));"
                  " if (s) s.scrollIntoView({block: 'center'}); return !!s; })()")
        time.sleep(0.5)
        png = page.screenshot(scale=0.6)
        shot = Path(tempfile.gettempdir()) / "aicontrol-community-smoke-zh.png"
        shot.write_bytes(png)
        ok("截图（中文）", f"{len(png)} 字节 → {shot}")

        page.eval("localStorage.setItem('aic_lang', 'en'); location.reload()")
        time.sleep(1.5)
        page.wait_for("!!document.querySelector('.app') && !document.querySelector('.app').hidden", 25)
        page.eval("document.querySelector('.nav-item[data-page=accounts]')?.click()")
        page.wait_for(f"!!document.querySelector('[data-act=detail][data-id=\"{aid}\"]')", 15)
        page.eval(f"document.querySelector('[data-act=detail][data-id=\"{aid}\"]').click()")
        good = page.wait_for(f"({modal}?.innerText || '').includes('Raccoon community check-in') && "
                             f"({modal}?.innerText || '').includes('坚果 ×8')", 25)
        if good:
            text = page.eval(f"{modal}.innerText")
            good = all(word in text for word in ("Checked in", "Total check-ins", "Draws left", "Nuts balance",
                                                 "Prize", "Draw time", "Today"))
            (ok if good else bad)("英文界面：Raccoon community check-in / Checked in / Draws left / Prize / Today",
                                  str(text[text.find('Raccoon'):text.find('Raccoon') + 180]).replace("\n", " | ")[:180])
        else:
            bad("英文界面有 Raccoon community check-in", str(page.eval(f"({modal}?.innerText || '').slice(0, 200)")))

        writes = [p for m, p in seen if m == "POST"]
        (ok if not writes else bad)("假社区端点没有收到写请求（只读，不消耗抽奖次数）", str(writes)[:80])
        need = ["/checkin/calendar", "/me/assets", "/me/lottery-records"]
        (ok if all(any(path.endswith(x) for _, path in seen) for x in ["/checkin/calendar", "/me/assets", "/lottery-records"])
         else bad)("只读接口覆盖 calendar / assets / lottery-records")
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
