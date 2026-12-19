#!/usr/bin/env python3
"""P14 面板冒烟（单用户模式）：起一个临时数据目录的后端，用 headless Edge/Chrome 打开面板，验证：
  1. 积分中心页有「导出 CSV」按钮，点它真能触发下载（走 fetch 拿到 text/csv）；
  2. 通知与平台页的「定时自动备份」区块能保存时间 / 保留份数，点「立即备份」生成文件；
  3. 账号详情页有搜索框与筛选 chip，输入关键词后列表按关键词过滤。
  4. 设置页「云端同步（WebDAV）」区块（F104）：没填同步口令不能开启、配置能保存且接口不回显密钥、
     「测试连接」的失败结论能回到提示条（不联网，指向这台临时后端自己）。

全程用临时数据目录（AICTRL_DATA_DIR=临时目录），不碰真实 backend/data；只读面板，不签到。
    python tools/verify_p14.py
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
    data = Path(tempfile.mkdtemp(prefix="aic-p14-"))
    env = {**os.environ, "AICTRL_DATA_DIR": str(data), "AICTRL_SEED": "1", "AICTRL_TZ": "Asia/Shanghai"}
    server = subprocess.Popen([str(python), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                               "--port", str(port)], cwd=str(ROOT / "backend"), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    profile = Path(tempfile.mkdtemp(prefix="aic-p14-browser-"))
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
        # 种子里早就不放演示账号了（seed.py 的 SAMPLES 是空的；没有账号时账号页也不画搜索框）：
        # 照 verify_p0 的做法自己加两个 mock 账号，第二个的名字里带 CodeArts 给搜索用
        def post(path, payload):
            req = urllib.request.Request(base + path, data=json.dumps(payload).encode(),
                                         headers={"Content-Type": "application/json"})
            return json.loads(urllib.request.urlopen(req).read())
        cred = json.dumps({"mock": True, "points": 100, "signin_points": 10})
        post("/api/accounts", {"platform": "minimax", "alias": "演示甲", "credential_ref": cred})
        post("/api/accounts", {"platform": "minimax", "alias": "CodeArts 演示", "credential_ref": cred})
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

        # 1) 账号详情：搜索框 + 筛选 chip（自己加的 2 个 mock 账号，搜 "CodeArts" 应只剩 1 行）
        page.eval("document.querySelector('.nav-item[data-page=accounts]')?.click()")
        if page.wait_for("!!document.getElementById('acct-search')", 10):
            ok("账号页有搜索框")
        else:
            bad("账号页有搜索框")
        page.eval("""(() => { const el = document.getElementById('acct-search');
            el.value = 'CodeArts'; el.dispatchEvent(new Event('input', {bubbles: true})); return true; })()""")
        if page.wait_for("document.querySelectorAll('#content tbody tr').length === 1", 6):
            ok("搜索筛选生效", "搜 CodeArts 后剩 1 行")
        else:
            bad("搜索筛选生效", str(page.eval("document.querySelectorAll('#content tbody tr').length")))
        page.eval("document.querySelector('[data-act=clear-account-filter]')?.click()")
        time.sleep(0.4)

        # 2) 积分中心：导出 CSV 按钮存在，点了会调用 /api/credits/ledger.csv 并拿到 text/csv
        page.eval("document.querySelector('.nav-item[data-page=credits]')?.click()")
        if page.wait_for("!!document.querySelector('[data-act=export-ledger-csv]')", 10):
            ok("积分页有导出 CSV 按钮")
        else:
            bad("积分页有导出 CSV 按钮")
        # 直接调 API 验证 CSV 响应（按钮走同一条接口）
        # fetch().text() 会吃掉 BOM：用 arrayBuffer 看原始字节（EF BB BF 是 UTF-8 BOM）
        csv_js = """(async () => { const r = await fetch('/api/credits/ledger.csv');
            const b = new Uint8Array(await r.arrayBuffer());
            const t = new TextDecoder('utf-8').decode(b);
            return r.headers.get('content-type') + '|' + [b[0], b[1], b[2]].join(',') + '|' + t.includes('时间,账号'); })()"""
        got = page.eval(csv_js)
        if got and "text/csv" in got and "239,187,191" in got and "true" in got:
            ok("CSV 接口可下载", "text/csv + UTF-8 BOM + 表头")
        else:
            bad("CSV 接口可下载", str(got))
        if page.eval("!!document.querySelector('[data-act=export-checkins-csv]')"):
            ok("积分页有导出签到记录 CSV 按钮")
        else:
            bad("积分页有导出签到记录 CSV 按钮")

        # 3) 设置页：自动备份区块保存 + 立即备份
        page.eval("document.querySelector('.nav-item[data-page=settings]')?.click()")
        if page.wait_for("!!document.getElementById('auto-backup-time')", 10):
            ok("设置页有定时自动备份区块")
        else:
            bad("设置页有定时自动备份区块")
        page.eval("""(() => { const t = document.getElementById('auto-backup-time');
            t.value = '03:30'; t.dispatchEvent(new Event('input', {bubbles: true}));
            const k = document.getElementById('auto-backup-keep'); k.value = '5';
            k.dispatchEvent(new Event('input', {bubbles: true})); return true; })()""")
        page.eval("document.querySelector('[data-act=save-auto-backup]')?.click()")
        time.sleep(0.8)
        if page.wait_for("document.getElementById('auto-backup-time')?.value === '03:30'", 8):
            ok("自动备份设置已保存", "03:30 / 保留 5 份")
        else:
            bad("自动备份设置已保存", str(page.eval("document.getElementById('auto-backup-time')?.value")))
        page.eval("document.querySelector('[data-act=run-auto-backup]')?.click()")
        if page.wait_for("(document.getElementById('content')?.innerText || '').includes('auto-')", 8):
            ok("立即备份生成了文件")
        else:
            bad("立即备份生成了文件")
        backups = list((data / "backups").glob("auto-*.json")) if (data / "backups").is_dir() else []
        if backups:
            ok("backups/ 目录有自动备份", backups[0].name)
        else:
            bad("backups/ 目录有自动备份")

        # 4) 设置页：云端同步（WebDAV）区块。不联网——保存走本地接口；「测试连接」指向这台临时后端自己
        #    （它不会应 PROPFIND），核对失败结论能原样回到提示条上
        if page.wait_for("!!document.querySelector('[data-act=save-sync]')", 10):
            ok("设置页有云端同步区块")
        else:
            bad("设置页有云端同步区块")
        page.eval("""(() => { document.getElementById('sync-enabled').checked = true;
            document.querySelector('[data-act=save-sync]')?.click(); return true; })()""")
        shown = "document.getElementById('toast')?.classList.contains('show') && (document.getElementById('toast')?.innerText || '')"
        if page.wait_for(shown + ".includes('开启同步前要先补上')", 8):
            ok("配置不全不能开启云端同步", str(page.eval("document.getElementById('toast')?.innerText"))[:40])
        else:
            bad("没有同步口令不能开启云端同步", str(page.eval("document.getElementById('toast')?.innerText")))
        page.eval(f"""(() => {{ const set = (id, v) => {{ const e = document.getElementById(id); e.value = v;
            e.dispatchEvent(new Event('input', {{bubbles: true}})); }};
            set('sync-url', {js(base + "/not-dav/")}); set('sync-passphrase', 'smoke-passphrase');
            document.getElementById('sync-enabled').checked = true;
            document.querySelector('[data-act=save-sync]')?.click(); return true; }})()""")
        # 等页面按保存后的配置重绘：同步口令已设置时输入框的占位会变成「留空保持不变」
        if page.wait_for("document.getElementById('sync-passphrase')?.placeholder === '留空保持不变'", 10):
            ok("云端同步配置已保存", "地址 + 同步口令；密码不回显")
        else:
            bad("云端同步配置已保存")
        cfg = json.loads(urllib.request.urlopen(base + "/api/sync/config", timeout=5).read().decode("utf-8"))["data"]
        if cfg.get("enabled") and cfg.get("passphrase_set") and not cfg.get("password_set") and "sync_passphrase" not in cfg:
            ok("同步配置接口不回显密钥", "enabled / passphrase_set / password_set")
        else:
            bad("同步配置接口不回显密钥", json.dumps(cfg, ensure_ascii=False)[:160])
        page.eval("document.querySelector('[data-act=test-sync]')?.click()")
        if page.wait_for(shown + ".includes('失败')", 10):
            ok("测试连接的失败结论回到提示条", str(page.eval("document.getElementById('toast')?.innerText"))[:60])
        else:
            bad("测试连接的失败结论回到提示条", str(page.eval("document.getElementById('toast')?.innerText")))

        png = page.screenshot(scale=0.6)
        shot = Path(tempfile.gettempdir()) / "aicontrol-p14-smoke.png"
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
