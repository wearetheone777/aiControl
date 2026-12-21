#!/usr/bin/env python3
"""F79 英文界面逐页核对：headless 浏览器把 aic_lang 设成 en，逐页扫残留中文。

    python tools/verify_i18n.py

全程临时数据目录（AICTRL_DATA_DIR）、AICTRL_SEED=0、只连 127.0.0.1，不碰真实数据。
扫描范围：#content 与弹窗里的文字节点、title / placeholder / aria-label / alt；
跳过 script / style / textarea / [data-i18n-skip] / [translate=no]（用户数据）。
退出码：0 全部页面加载成功；1 有页面加载失败；2 环境问题。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.channels import cdp                      # noqa: E402
from app.logins.browser import find_browser        # noqa: E402

LOCAL_NO_PROXY = "127.0.0.1,localhost,::1"
PAGES = [("dashboard", "总览"), ("accounts", "账号详情"), ("credits", "积分中心"),
         ("tasks", "任务可视化"), ("lottery", "抽奖面板"), ("gateway", "API 网关"),
         ("runlog", "运行日志"), ("settings", "通知与平台"), ("admin", "用户与审计")]

SCAN_JS = r"""
(() => {
  const SKIP = 'script, style, noscript, textarea, [data-i18n-skip], [translate="no"]';
  const HAS = /[\u4e00-\u9fff]/;
  const out = new Set();
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let n;
  while ((n = walker.nextNode())) {
    const t = (n.textContent || '').trim();
    if (!t || !HAS.test(t)) continue;
    const el = n.parentElement;
    if (!el || el.closest(SKIP)) continue;
    out.add(t);
  }
  document.querySelectorAll('[title],[placeholder],[aria-label],[alt]').forEach(el => {
    if (el.closest(SKIP)) return;
    ['title', 'placeholder', 'aria-label', 'alt'].forEach(a => {
      const v = el.getAttribute(a);
      if (v && HAS.test(v)) out.add(v.trim());
    });
  });
  return Array.from(out);
})()
"""

RESULTS = []


def ok(name: str, detail: str = "") -> None:
    RESULTS.append((True, name))
    print(f"  PASS {name}{('  ' + detail) if detail else ''}")


def bad(name: str, detail: str = "") -> None:
    RESULTS.append((False, name))
    print(f"  FAIL {name}{('  ' + detail) if detail else ''}")


def free_port() -> int:
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def main() -> int:
    exe = find_browser()
    if not exe:
        print("没找到 Chrome / Edge")
        return 2
    python = ROOT / "backend" / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    port = free_port()
    data = Path(tempfile.mkdtemp(prefix="aic-i18n-"))
    env = {**os.environ, "AICTRL_DATA_DIR": str(data), "AICTRL_SEED": "0",
           "AICTRL_TZ": "Asia/Shanghai", "NO_PROXY": LOCAL_NO_PROXY, "no_proxy": LOCAL_NO_PROXY}

    server = subprocess.Popen([str(python), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                               "--port", str(port)], cwd=str(ROOT / "backend"), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    profile = Path(tempfile.mkdtemp(prefix="aic-i18n-browser-"))
    bport = free_port()
    browser = None
    try:
        base = f"http://127.0.0.1:{port}"
        for _ in range(120):
            try:
                urllib.request.urlopen(base + "/api/health", timeout=1)
                break
            except Exception:
                time.sleep(0.25)
        else:
            print("后端没起来")
            return 2
        ok("后端就绪", base)

        browser = subprocess.Popen(
            [exe, "--headless=new", "--no-sandbox", f"--remote-debugging-port={bport}",
             f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
             "--disable-gpu", base],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(80):
            if cdp.version(bport):
                break
            time.sleep(0.25)
        target = cdp.pick_page(cdp.targets(bport), "127.0.0.1")
        if not target:
            print("没有页面 target")
            return 2
        page = cdp.Page(target["webSocketDebuggerUrl"])
        page.viewport(1280, 900)
        page.wait_for("location.protocol === 'http:' && document.readyState !== 'loading'", 20)
        page.eval("localStorage.setItem('aic_lang', 'en'); location.reload()")
        time.sleep(1.5)
        if not page.wait_for("!!document.querySelector('.app') && !document.querySelector('.app').hidden", 25):
            print("面板没加载出来")
            return 2
        ok("面板加载（英文）", page.eval("document.documentElement.lang || ''"))

        # 自检：注入一段中文，扫描器必须能扫到；否则后面的 0 残留不可信
        page.eval("(() => { const s = document.createElement('span'); s.id = '__i18n_probe'; s.textContent = '注入自检中文'; document.body.appendChild(s); return true; })()")
        probe = page.eval(SCAN_JS)
        if isinstance(probe, str):
            try:
                probe = json.loads(probe)
            except ValueError:
                probe = []
        page.eval("document.getElementById('__i18n_probe')?.remove()")
        if probe and "注入自检中文" in probe:
            ok("扫描器自检：能扫到注入的中文")
        else:
            bad("扫描器自检", f"没扫到注入的中文（{probe!r}）")
            return 2

        leaked: dict[str, list[str]] = {}
        for key, _title in PAGES:
            page.eval(f"document.querySelector('.nav-item[data-page={key}]')?.click()")
            time.sleep(0.8)
            title_now = page.eval("document.querySelector('#page-title')?.textContent || ''")
            body_len = page.eval("(document.querySelector('#content')?.innerText || '').length")
            print(f"    page={key} title={title_now!r} content_len={body_len}")
            raw = page.eval(SCAN_JS)
            if isinstance(raw, str):
                try:
                    raw = json.loads(raw)
                except ValueError:
                    raw = []
            raw = raw or []
            leaked[key] = raw
            if raw:
                bad(f"页面 {key} 残留中文 {len(raw)} 条", " / ".join(raw[:5])[:160])
            else:
                ok(f"页面 {key} 无残留中文")

        total = sum(len(v) for v in leaked.values())
        print(f"\nSUMMARY total_leaked={total}")
        if total:
            print(json.dumps(leaked, ensure_ascii=False, indent=1)[:4000])
        return 0 if all(ok_ for ok_, _ in RESULTS) else 1
    finally:
        try:
            if browser:
                browser.terminate()
        except Exception:
            pass
        try:
            server.terminate()
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
