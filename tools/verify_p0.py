#!/usr/bin/env python3
"""P0 面板冒烟（单用户模式）：暗色模式、账号多选批量操作、分组/标签、网关模型路由。

起临时数据目录的后端，headless Edge/Chrome 打开面板操作；不碰真实 backend/data，不发起真实签到（用演示账号走 mock）。
    python tools/verify_p0.py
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


def js(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def main() -> int:
    exe = find_browser()
    if not exe:
        print("没找到 Chrome / Edge"); return 2
    python = ROOT / "backend" / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    port = free_port()
    data = Path(tempfile.mkdtemp(prefix="aic-p0-"))
    env = {**os.environ, "AICTRL_DATA_DIR": str(data), "AICTRL_SEED": "1", "AICTRL_TZ": "Asia/Shanghai"}
    server = subprocess.Popen([str(python), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                               "--port", str(port)], cwd=str(ROOT / "backend"), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    profile = Path(tempfile.mkdtemp(prefix="aic-p0-browser-"))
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
        # 先加两个带分组/标签的 mock 账号（种子有 1 个 CodeArts 演示）
        def post(path, payload):
            req = urllib.request.Request(base + path, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
            return json.loads(urllib.request.urlopen(req).read())
        cred = json.dumps({"mock": True, "points": 100, "signin_points": 10})
        post("/api/accounts", {"platform": "minimax", "alias": "批量甲", "credential_ref": cred, "group_name": "工作", "tags": "主力"})
        post("/api/accounts", {"platform": "minimax", "alias": "批量乙", "credential_ref": cred, "group_name": "工作", "tags": "备用"})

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
        # F79：界面语言默认跟随浏览器，这里断言的都是中文文案——先钉成简体中文再刷新
        page.wait_for("location.protocol === 'http:' && document.readyState !== 'loading'", 20)
        page.eval("localStorage.setItem('aic_lang', 'zh'); location.reload()")
        time.sleep(1.5)
        if not page.wait_for("!!document.querySelector('.app') && !document.querySelector('.app').hidden", 25):
            print("面板没加载出来"); return 2
        ok("面板加载", page.eval("document.title") or "")

        # 1) 暗色模式：顶栏有切换按钮，点一下切到另一种主题（初始跟随系统），刷新后保持；再确保切到暗色截图、切回浅色
        if page.eval("!!document.getElementById('btn-theme')"):
            ok("顶栏有主题切换按钮")
        else:
            bad("顶栏有主题切换按钮")
        initial = page.eval("document.documentElement.getAttribute('data-theme')")
        flipped = "dark" if initial == "light" else "light"
        page.eval("document.getElementById('btn-theme').click()")
        time.sleep(0.6)
        theme = page.eval("document.documentElement.getAttribute('data-theme')")
        if theme == flipped and page.eval("localStorage.getItem('aic_theme')") == flipped:
            ok("主题切换生效", f"{initial} → {theme}，已写入 localStorage")
        else:
            bad("主题切换生效", f"初始 {initial}，切换后 {theme}，localStorage={page.eval('localStorage.getItem(\'aic_theme\')')}")
        page.eval("location.reload()")
        time.sleep(1.5)
        page.wait_for("!!document.querySelector('.app') && !document.querySelector('.app').hidden", 15)
        if page.eval("document.documentElement.getAttribute('data-theme')") == flipped:
            ok("刷新后保持所选主题")
        else:
            bad("刷新后保持所选主题")
        if flipped != "dark":
            page.eval("document.getElementById('btn-theme').click()")
            time.sleep(0.5)
        bg = page.eval("getComputedStyle(document.body).getPropertyValue('--bg').trim()")
        if bg.lower() == "#0f1115":
            ok("暗色主题变量生效", f"--bg={bg}")
        else:
            bad("暗色主题变量生效", f"--bg={bg}（当前 data-theme={page.eval('document.documentElement.getAttribute(\'data-theme\')')}）")
        png = page.screenshot(scale=0.6)
        (Path(tempfile.gettempdir()) / "aicontrol-p0-dark.png").write_bytes(png)
        ok("暗色截图", f"{len(png)} 字节")
        page.eval("localStorage.setItem('aic_theme', 'light'); document.getElementById('btn-theme').click(); document.getElementById('btn-theme').click()")
        time.sleep(0.4)
        if page.eval("document.documentElement.getAttribute('data-theme')") == "light":
            page.eval("localStorage.setItem('aic_theme', 'light'); document.documentElement.setAttribute('data-theme', 'light')")
        time.sleep(0.3)

        # 2) 账号页：多选 + 批量设分组 / 批量签到 / 分组筛选（种子数据不放演示账号，账号就是上面加的那两个）
        page.eval("document.querySelector('.nav-item[data-page=accounts]')?.click()")
        if page.wait_for("!!document.querySelector('.batch-bar') && document.querySelectorAll('[data-acct-check]').length >= 2", 10):
            ok("账号页有多选与批量条")
        else:
            bad("账号页有多选与批量条")
        # 勾选后两个（两个演示账号，都走不出网的 Mock）
        page.eval("""(() => { const all = [...document.querySelectorAll('[data-acct-check]')];
            const cbs = all.slice(-2);
            cbs.forEach(cb => { cb.click(); }); return cbs.length; })()""")
        if page.wait_for("(document.querySelector('[data-role=batch-count]')?.textContent || '').includes('已选 2')", 5):
            ok("勾选 2 个账号")
        else:
            bad("勾选 2 个账号", str(page.eval("document.querySelector('[data-role=batch-count]')?.textContent")))
        # F12：批量签到是实时进度弹窗，逐个出结果，跑完标题写「签到完成」
        page.eval("document.querySelector('[data-act=batch-checkin]').click()")
        if page.wait_for("(document.getElementById('bp-count')?.textContent || '').includes('签到完成')", 10):
            ok("批量签到", str(page.eval("document.getElementById('bp-count').textContent")) + "，" +
               str(page.eval("[...document.querySelectorAll('#bp-list .bp-row')].map(r => r.className.split(' ').pop()).join('/')")))
        else:
            bad("批量签到", repr(page.eval("document.getElementById('bp-count')?.textContent")) + " | " +
                repr(page.eval("(() => { try { return typeof ACT['batch-checkin'] + ':' + (window._err || ''); } catch (e) { return String(e); } })()")))
        page.eval("closeModal()")
        time.sleep(0.6)
        # 分组下拉筛选
        if page.eval("!!document.getElementById('acct-group-filter')"):
            page.eval("""(() => { const s = document.getElementById('acct-group-filter'); s.value = '工作';
                s.dispatchEvent(new Event('change', {bubbles: true})); return true; })()""")
            if page.wait_for("document.querySelectorAll('#content tbody tr').length === 2", 6):
                ok("分组筛选生效", "工作组 2 行")
            else:
                bad("分组筛选生效", str(page.eval("document.querySelectorAll('#content tbody tr').length")))
        else:
            bad("分组筛选下拉框")

        # 3) 网关页：模型路由可加带上游别名的路由并保存
        page.eval("document.querySelector('.nav-item[data-page=gateway]')?.click()")
        if page.wait_for("!!document.querySelector('[data-act=gw-add-route]')", 10):
            page.eval("document.querySelector('[data-act=gw-add-route]').click()")
            page.eval("""(() => { const row = document.querySelector('#gw-routes [data-route-row]:last-child');
                row.querySelector('[data-rm]').value = 'gpt-5-mini'; row.querySelector('[data-rp]').value = 'workbuddy';
                row.querySelector('[data-ru]').value = 'wb-real'; return true; })()""")
            page.eval("document.querySelector('[data-act=save-gateway]').click()")
            time.sleep(1.0)
            gw = json.loads(urllib.request.urlopen(base + "/api/gateway").read())
            r = gw["settings"].get("gateway_model_routes", {}).get("gpt-5-mini")
            if r == {"pool": "workbuddy", "model": "wb-real"}:
                ok("网关模型路由保存", str(r))
            else:
                bad("网关模型路由保存", str(r))
        else:
            bad("网关页有加路由按钮")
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
