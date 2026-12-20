#!/usr/bin/env python3
"""F43 补 HTTPDNS（DoH）设置冒烟（单用户模式）：临时数据目录起后端 + headless Edge/Chrome。

  1. GET /api/notify/config 默认带 httpdns_enabled=false / httpdns_family=auto / 默认阿里 DoH 地址；
  2. PUT 校验：httpdns_enabled 只认 JSON 布尔、endpoint 只认 https://、family 只认 auto / v4 / v6，违规 422；
  3. 设置页有「DNS 解析（DoH）」卡片（勾选框默认不勾、地址族 auto、地址默认 223.5.5.5）；
  4. 勾上 + 改 v6 + 改地址 → 点保存 → GET 配置反映保存结果；点「保存 DNS 设置」走的是 /api/notify/config；
  5. 地址填 http:// → 面板 toast 报错且配置不变；
  6. 取消勾选 + 改回 auto / 默认地址 → 保存 → 配置回到关闭状态；
  7. 英文界面是「DNS resolution (DoH)」/「Enable DoH resolution」。
  截图：%TEMP%\\aicontrol-httpdns-smoke.png

不联网、不碰真实 backend/data；DoH 的真实解析与 TLS 由单测回放 + 真实联调记录覆盖。
    python tools/verify_httpdns.py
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
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.channels import cdp                # noqa: E402
from app.logins.browser import find_browser  # noqa: E402

RESULTS: list[tuple[bool, str]] = []
DEFAULT_EP = "https://223.5.5.5/resolve"
LOCAL_NO_PROXY = "127.0.0.1,localhost"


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


def cfg_get(base):
    return call(base, "GET", "/api/notify/config")[1]


def main() -> int:
    exe = find_browser()
    if not exe:
        print("没找到 Chrome / Edge"); return 2
    python = ROOT / "backend" / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    port = free_port()
    data = Path(tempfile.mkdtemp(prefix="aic-httpdns-"))
    env = {**os.environ, "AICTRL_DATA_DIR": str(data), "AICTRL_SEED": "0", "AICTRL_TZ": "Asia/Shanghai",
           "NO_PROXY": LOCAL_NO_PROXY, "no_proxy": LOCAL_NO_PROXY}

    server = subprocess.Popen([str(python), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                               "--port", str(port)], cwd=str(ROOT / "backend"), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    profile = Path(tempfile.mkdtemp(prefix="aic-httpdns-browser-"))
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

        cfg = cfg_get(base)
        good = cfg.get("httpdns_enabled") is False and cfg.get("httpdns_family") == "auto" \
            and cfg.get("httpdns_endpoint") == DEFAULT_EP
        (ok if good else bad)("GET /api/notify/config 默认关闭 / auto / 默认 DoH 地址",
                              f"enabled={cfg.get('httpdns_enabled')} family={cfg.get('httpdns_family')} ep={cfg.get('httpdns_endpoint')}")

        # 后端校验（PUT /api/notify/config）
        for name, payload in (
            ("httpdns_enabled 传字符串 true → 422", {"httpdns_enabled": "true"}),
            ("httpdns_enabled 传数字 1 → 422", {"httpdns_enabled": 1}),
            ("httpdns_endpoint 传 http:// → 422", {"httpdns_endpoint": "http://223.5.5.5/resolve"}),
            ("httpdns_family 传 v5 → 422", {"httpdns_family": "v5"}),
        ):
            code, body = call(base, "PUT", "/api/notify/config", payload)
            (ok if code == 422 else bad)(name + "（HTTP）", f"code={code}")
        cfg = cfg_get(base)
        (ok if cfg.get("httpdns_enabled") is False and cfg.get("httpdns_family") == "auto"
         and cfg.get("httpdns_endpoint") == DEFAULT_EP else bad)("非法 PUT 没有改掉配置")

        browser = subprocess.Popen(
            # 本机宿主在 Job 对象里跑命令时 Chrome 的渲染沙箱会崩，加 --no-sandbox 才能起来（headless 冒烟用）
            [exe, "--headless=new", "--no-sandbox", f"--remote-debugging-port={bport}", f"--user-data-dir={profile}",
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
        if not page.wait_for("!!document.querySelector('[data-card=httpdns]')", 20):
            bad("设置页有「DNS 解析（DoH）」卡片")
            return 1
        ok("设置页有「DNS 解析（DoH）」卡片")
        text = page.eval("document.querySelector('[data-card=httpdns]')?.innerText || ''")
        (ok if "DNS 解析（DoH）" in text and "开启 DoH 解析" in text and "DoH 地址" in text else bad)(
            "卡片文案含标题 / 开启开关 / DoH 地址")
        checked = page.eval("document.getElementById('httpdns-enabled')?.checked")
        family = page.eval("document.getElementById('httpdns-family')?.value")
        endpoint = page.eval("document.getElementById('httpdns-endpoint')?.value")
        good = checked is False and family == "auto" and endpoint == DEFAULT_EP
        (ok if good else bad)("默认不勾选 / 地址族 auto / 地址是默认值",
                              f"checked={checked} family={family} ep={endpoint}")

        # 勾上 + 改 v6 + 改地址 → 保存
        page.eval("""
          document.getElementById('httpdns-enabled').click();
          (function(){ const f = document.getElementById('httpdns-family'); f.value = 'v6';
            f.dispatchEvent(new Event('change', {bubbles: true})); })();
          (function(){ const e = document.getElementById('httpdns-endpoint');
            e.value = 'https://dns.example/resolve';
            e.dispatchEvent(new Event('input', {bubbles: true})); })();
          document.querySelector('[data-act=save-httpdns]').click();
        """)
        good = wait_for(lambda: (lambda c: c.get("httpdns_enabled") is True and c.get("httpdns_family") == "v6"
                                 and c.get("httpdns_endpoint") == "https://dns.example/resolve")(cfg_get(base)))
        (ok if good else bad)("勾选并保存后配置变为 enabled=true / family=v6 / 自定义地址",
                              str({k: cfg_get(base).get(k) for k in ("httpdns_enabled", "httpdns_family", "httpdns_endpoint")}))

        # 面板侧校验：http:// 地址点保存 → toast 报错且配置不变
        page.eval("""
          (function(){ const e = document.getElementById('httpdns-endpoint'); e.value = 'http://bad/resolve';
            document.querySelector('[data-act=save-httpdns]').click(); })();
        """)
        good = wait_for(lambda: "DoH 地址要以 https:// 开头" in (page.eval("document.getElementById('toast')?.innerText || ''")))
        (ok if good else bad)("面板地址校验：http:// 地址 → toast 报错")
        cfg = cfg_get(base)
        (ok if cfg.get("httpdns_enabled") is True and cfg.get("httpdns_endpoint") == "https://dns.example/resolve"
         else bad)("面板校验失败时没有改掉已保存的配置")

        # 取消勾选 + 改回 auto / 默认地址 → 保存
        page.eval("""
          document.getElementById('httpdns-enabled').click();
          (function(){ const f = document.getElementById('httpdns-family'); f.value = 'auto';
            f.dispatchEvent(new Event('change', {bubbles: true})); })();
          (function(){ const e = document.getElementById('httpdns-endpoint'); e.value = '%s';
            e.dispatchEvent(new Event('input', {bubbles: true})); })();
          document.querySelector('[data-act=save-httpdns]').click();
        """ % DEFAULT_EP)
        good = wait_for(lambda: (lambda c: c.get("httpdns_enabled") is False and c.get("httpdns_family") == "auto"
                                 and c.get("httpdns_endpoint") == DEFAULT_EP)(cfg_get(base)))
        (ok if good else bad)("再保存：回到关闭 / auto / 默认地址",
                              str({k: cfg_get(base).get(k) for k in ("httpdns_enabled", "httpdns_family", "httpdns_endpoint")}))

        png = page.screenshot(scale=0.6)
        shot = Path(tempfile.gettempdir()) / "aicontrol-httpdns-smoke.png"
        shot.write_bytes(png)
        ok("截图（中文）", f"{len(png)} 字节 → {shot}")

        # 英文界面
        page.eval("localStorage.setItem('aic_lang', 'en'); location.reload()")
        time.sleep(1.5)
        page.wait_for("!!document.querySelector('.app') && !document.querySelector('.app').hidden", 25)
        page.eval("document.querySelector('.nav-item[data-page=settings]')?.click()")
        good = page.wait_for("!!document.querySelector('[data-card=httpdns]')", 20) and \
            page.eval("document.body.innerText.includes('DNS resolution (DoH)')") and \
            page.eval("document.body.innerText.includes('Enable DoH resolution')")
        (ok if good else bad)("英文界面是「DNS resolution (DoH)」/「Enable DoH resolution」")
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
