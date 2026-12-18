#!/usr/bin/env python3
"""面板真浏览器冒烟：用系统 Edge / Chrome 的 headless 模式，登录并逐页打开面板。

    python tools/verify_panel.py --url http://127.0.0.1:8123 --username admin --password ...

只做只读操作：登录、切换页面、读标题和少量文本、截一张图。适合验证 multi 模式的
登录页 / 管理员页 / 各业务页在真实浏览器里能正常渲染，不写账号、不跑签到。

退出码：0 全过；1 有失败；2 没找到浏览器或连不上面板。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.channels import cdp                      # noqa: E402
from app.logins.browser import find_browser        # noqa: E402

RESULTS: list[tuple[bool, str]] = []


def ok(name: str, detail: str = "") -> None:
    RESULTS.append((True, name))
    print(f"  PASS {name}{('  ' + detail) if detail else ''}")


def bad(name: str, detail: str = "") -> None:
    RESULTS.append((False, name))
    print(f"  FAIL {name}{('  ' + detail) if detail else ''}")


def js_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8123")
    parser.add_argument("--username", required=True)
    parser.add_argument("--password", required=True)
    parser.add_argument("--timeout", type=float, default=40)
    args = parser.parse_args()

    exe = find_browser()
    if not exe:
        print("没找到 Chrome / Edge：这项要在装了浏览器的桌面上跑")
        return 2
    port = cdp.free_port()
    profile = Path(tempfile.mkdtemp(prefix="aic-panel-"))
    print(f"浏览器：{exe}\n调试端口：{port}  配置目录：{profile}")
    proc = subprocess.Popen(
        [exe, "--headless=new", f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
         "--no-first-run", "--no-default-browser-check", "--disable-gpu", args.url],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    page = None
    try:
        deadline = time.time() + args.timeout
        while time.time() < deadline and cdp.version(port) is None:
            time.sleep(0.5)
        if cdp.version(port) is None:
            bad("调试端口就绪", f"{args.timeout:.0f} 秒内没有响应")
            return 2
        ok("调试端口就绪", cdp.version(port).get("Browser", ""))

        target = cdp.pick_page(cdp.targets(port), args.url.split("//")[-1].split("/")[0])
        if not target:
            bad("面板页面", "没有找到页面 target")
            return 2
        page = cdp.Page(target["webSocketDebuggerUrl"])
        page.viewport(1280, 900)
        # F79：界面语言默认跟随浏览器，这里断言的都是中文文案——先钉成简体中文再刷新
        page.wait_for("location.protocol === 'http:' && document.readyState !== 'loading'", 20)
        page.eval("localStorage.setItem('aic_lang', 'zh'); location.reload()")
        time.sleep(1.5)

        if not page.wait_for("!!document.querySelector('#auth-form')", 20):
            bad("登录页", "没有出现 #auth-form")
            return 1
        ok("登录页", "出现用户名/密码表单")

        login_js = f"""
        (() => {{
          const f = document.querySelector('#auth-form');
          const set = (name, value) => {{
            const el = f.querySelector(`[name="${{name}}"]`);
            el.value = value;
            el.dispatchEvent(new Event('input', {{bubbles: true}}));
          }};
          set('username', {js_string(args.username)});
          set('password', {js_string(args.password)});
          f.requestSubmit();
          return true;
        }})()
        """
        page.eval(login_js)
        if not page.wait_for("(() => { const a = document.querySelector('.app'); "
                             "return !!(a && !a.hidden) && document.getElementById('auth-root')?.hidden; })()", 20):
            err = page.eval("document.getElementById('auth-error')?.textContent || ''")
            bad("登录", f"没有进入主界面 {err}")
            return 1
        ok("登录", "进入主界面")

        pages = [("dashboard", "总览"), ("accounts", "账号详情"), ("credits", "积分中心"),
                 ("tasks", "任务可视化"), ("lottery", "抽奖面板"), ("gateway", "API 网关"),
                 ("settings", "通知与平台"), ("admin", "用户与审计")]
        for key, title in pages:
            page.eval(f"document.querySelector('.nav-item[data-page={key}]')?.click()")
            got = page.wait_for(
                f"document.querySelector('#page-title')?.textContent === {js_string(title)} && "
                f"document.querySelector('#page-title')?.textContent", 10)
            if got:
                ok(f"页面：{title}")
            else:
                current = page.eval("document.querySelector('#page-title')?.textContent")
                bad(f"页面：{title}", f"实际标题 {current!r}")

        page.eval("document.querySelector('.nav-item[data-page=admin]')?.click()")
        body = page.wait_for(
            "(() => { const t = document.querySelector('#content')?.innerText || ''; "
            "return t.includes('p12user') ? t.slice(0, 80) : ''; })()", 10)
        if body:
            ok("管理员页读到测试用户", body.splitlines()[0][:60])
        else:
            bad("管理员页读到测试用户", "页面里没有 p12user")

        png = page.screenshot(scale=0.6)
        shot = Path(tempfile.gettempdir()) / "aicontrol-panel-smoke.png"
        shot.write_bytes(png)
        ok("截图", f"{len(png)} 字节 → {shot}")
    finally:
        try:
            cdp.Cdp(port).call("Browser.close")
        except Exception:
            proc.kill()
        if page is not None:
            try:
                page.close()
            except Exception:
                pass

    failed = [name for passed, name in RESULTS if not passed]
    print(f"\n{len(RESULTS)} 项：{len(RESULTS) - len(failed)} 通过 / {len(failed)} 失败")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
