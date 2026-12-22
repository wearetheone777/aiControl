#!/usr/bin/env python3
"""F122 / F123 / F124 冒烟（单用户模式）：临时数据目录起后端 + headless Edge/Chrome。

参考项目 misakano7545/workbuddy2api-panel（MIT）的「模型规则」/ 请求来源 / IP 黑名单，
按 aiControl 的结构接入后的页面与接口联验：

  1. 「API 网关」页有「模型规则」卡片，空状态文案出现；
  2. 点「新建规则」→ 填名字 / 黑名单 / 模型 / 积分线 / 勾账号 → 保存 → 接口与列表都出现；
  3. 点「编辑」改模型 → 保存 → 接口反映新模型，账号仍挂着；
  4. 规则确实挡住转发：开启网关后对全部账号挂 deny → /gateway/v1/chat/completions 回 400
     model_not_allowed（不打上游、不消耗额度）；
  5. 设置区有「网关来源 IP 黑名单」，填 CIDR 保存 → GET /api/gateway 反映，清空后再保存回到 []；
  6. 请求日志有「来源」列与 IP / User-Agent 两个筛选框；
  7. 英文界面是 Model rules / Gateway source IP denylist。

截图：%TEMP%\\aicontrol-wb2api-panel-smoke.png（中文模型规则卡片）、
      %TEMP%\\aicontrol-wb2api-panel-en.png（英文）

不联网、不碰真实 backend/data。
    python tools/verify_wb2api_panel.py
退出码 0 全过，1 有失败，2 环境不满足。
"""
from __future__ import annotations

import base64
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


def tall_png(page, height: int = 3600, scale: float = 0.5) -> bytes:
    """把视口临时拉高再截当前视口：面板内容在内部滚动容器里，滚下去之后 headless 视口截图会空白；
    视口变高 = 容器变高，不用滚动也能看到整页，固定顶栏 / 侧栏也不会被重复合成。"""
    page.viewport(1440, height)
    page.eval("window.scrollTo(0, 0); document.querySelector('.main')?.scrollTo?.(0, 0); "
              "(document.querySelector('.main') || document.scrollingElement).scrollTop = 0")
    time.sleep(0.6)
    png = page.screenshot(scale=scale)
    page.viewport(1440, 1000)
    return png


def backend_python() -> str:
    for candidate in (ROOT / "backend" / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python"),
                      ROOT.parent.parent / "backend" / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")):
        if candidate.exists():
            return str(candidate)
    return sys.executable


def main() -> int:
    exe = find_browser()
    if not exe:
        print("没找到 Chrome / Edge"); return 2
    port = free_port()
    # 数据目录 / 浏览器 profile 放工作区内被 .gitignore 忽略的临时目录：
    # 本机沙箱里 sqlite 在 %TEMP%（AppData）建不了文件（unable to open database file）
    verify_root = ROOT / "backend" / "tests" / ".testdata" / "verify"
    verify_root.mkdir(parents=True, exist_ok=True)
    data = Path(tempfile.mkdtemp(prefix="aic-wb2api-", dir=str(verify_root)))
    env = {**os.environ, "AICTRL_DATA_DIR": str(data), "AICTRL_SEED": "0", "AICTRL_TZ": "Asia/Shanghai",
           "NO_PROXY": LOCAL_NO_PROXY, "no_proxy": LOCAL_NO_PROXY}
    log_path = data / "server.log"
    log_file = open(log_path, "wb")
    server = subprocess.Popen([backend_python(), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                               "--port", str(port)], cwd=str(ROOT / "backend"), env=env,
                              stdout=log_file, stderr=subprocess.STDOUT)
    profile = Path(tempfile.mkdtemp(prefix="aic-wb2api-browser-", dir=str(verify_root)))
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
            print("后端没起来"); print(log_path.read_text(errors="ignore")[-1200:]); return 2
        ok("后端就绪", base)

        # 两个 workbuddy 账号供规则挂载（不会打上游：端点指向本机不可达端口，规则会先挡住）
        ids = []
        for alias in ("演示 WB 甲", "演示 WB 乙"):
            cred = {"accessToken": "at-smoke", "uid": "u-smoke", "endpoint": "http://127.0.0.1:9"}
            code, acc = call(base, "POST", "/api/accounts",
                             {"platform": "workbuddy", "alias": alias, "credential_ref": json.dumps(cred)})
            if code != 200:
                print("建账号失败", code, acc); return 2
            ids.append(acc["id"])
        ok("测试账号已就绪", f"#{ids[0]} #{ids[1]}")

        browser = subprocess.Popen(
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
        page.viewport(1440, 1000)
        page.wait_for("location.protocol === 'http:' && document.readyState !== 'loading'", 20)
        page.eval("localStorage.setItem('aic_lang', 'zh'); location.reload()")
        time.sleep(1.5)
        if not page.wait_for("!!document.querySelector('.app') && !document.querySelector('.app').hidden", 25):
            print("面板没加载出来"); return 2
        ok("面板加载", page.eval("document.title") or "")

        page.eval("document.querySelector('.nav-item[data-page=gateway]')?.click()")
        good = page.wait_for("[...document.querySelectorAll('.card-title')].some(x => x.textContent.trim() === '模型规则')", 25)
        (ok if good else bad)("网关页有「模型规则」卡片")
        body = page.eval("document.body.innerText")
        (ok if "还没有模型规则" in body else bad)("空状态文案出现")

        # 新建规则：黑名单 + 积分线 + 挂到第一个账号
        page.eval("document.querySelector('[data-act=gw-rule-new]')?.click()")
        page.wait_for("!!document.getElementById('rule-name')", 10)
        page.eval("""
          (function(){
            const set = (id, v) => { const el = document.getElementById(id); el.value = v;
              el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true})); };
            set('rule-name', '贵模型只给高积分号');
            document.getElementById('rule-mode').value = 'deny';
            set('rule-models', 'hy4, workbuddy/*pro*');
            set('rule-min', '500');
            const boxes = document.querySelectorAll('#modal-root input[name=rule-acct]');
            if (boxes.length) boxes[0].click();
            document.querySelector('[data-act=gw-rule-save]')?.click();
          })();
        """)
        good = wait_for(lambda: len(call(base, "GET", "/api/gateway/model-rules")[1].get("rules") or []) == 1)
        rules = call(base, "GET", "/api/gateway/model-rules")[1].get("rules") or []
        rule = rules[0] if rules else {}
        good = good and rule.get("name") == "贵模型只给高积分号" and rule.get("models") == ["hy4", "workbuddy/*pro*"] \
            and rule.get("min_credits") == 500 and rule.get("accounts") == [ids[0]] and rule.get("mode") == "deny"
        (ok if good else bad)("面板新建规则落库：名字 / 模型 / 积分线 / 挂载账号", json.dumps(rule, ensure_ascii=False)[:160])
        shown = page.wait_for("document.body.innerText.includes('贵模型只给高积分号')", 15)
        listed = page.eval("[...document.querySelectorAll('#content .table-wrap td')].map(x => x.innerText).join(' | ')")
        (ok if shown and "黑名单" in listed else bad)("列表出现新规则与模式标签", str(listed)[:120])

        # 编辑规则：改模型
        page.wait_for("!!document.querySelector('[data-act=gw-rule-edit]')", 15)
        page.eval("document.querySelector('[data-act=gw-rule-edit]')?.click()")
        if not page.wait_for("!!document.getElementById('rule-models')", 10):
            bad("点「编辑」打开编辑弹窗"); 
            raise RuntimeError("编辑弹窗没打开")
        page.eval("""
          (function(){
            const el = document.getElementById('rule-models'); el.value = 'hy4';
            el.dispatchEvent(new Event('input', {bubbles: true}));
            document.querySelector('[data-act=gw-rule-save]')?.click();
          })();
        """)
        good = wait_for(lambda: (call(base, "GET", "/api/gateway/model-rules")[1].get("rules") or [{}])[0].get("models") == ["hy4"])
        rule = (call(base, "GET", "/api/gateway/model-rules")[1].get("rules") or [{}])[0]
        (ok if good and rule.get("accounts") == [ids[0]] else bad)("编辑规则改模型后接口反映、账号仍挂着", json.dumps(rule.get("models")))

        # 规则挡住转发：把两个号都挂上 deny hy4，开启网关后点名 hy4 → 400 model_not_allowed（不打上游）
        call(base, "PUT", f"/api/gateway/model-rules/{rule['id']}",
             {"models": ["hy4"], "accounts": ids})
        call(base, "PUT", "/api/gateway", {"gateway_enabled": True})
        code, body_out = call(base, "POST", "/gateway/v1/chat/completions",
                              {"model": "hy4", "messages": [{"role": "user", "content": "hi"}]})
        err = (body_out or {}).get("error") or {}
        good = code == 400 and err.get("code") == "model_not_allowed" and "model_rules: 2/2" in err.get("message", "")
        (ok if good else bad)("全部候选被规则挡住 → 400 model_not_allowed（不打上游）", f"HTTP {code} {err.get('message', '')[:80]}")
        call(base, "PUT", "/api/gateway", {"gateway_enabled": False})

        # 设置区：IP 黑名单保存 / 清空
        page.eval("render('gateway')")
        page.wait_for("!!document.querySelector('input[data-gw=gateway_ip_blacklist]')", 20)
        page.eval("""
          (function(){
            const el = document.querySelector('input[data-gw=gateway_ip_blacklist]');
            el.value = '10.0.0.0/8, 192.168.5.5';
            el.dispatchEvent(new Event('input', {bubbles: true}));
            document.querySelector('[data-act=save-gateway]')?.click();
          })();
        """)
        good = wait_for(lambda: call(base, "GET", "/api/gateway")[1]["settings"].get("gateway_ip_blacklist") == ["10.0.0.0/8", "192.168.5.5"])
        (ok if good else bad)("保存 IP 黑名单后 GET /api/gateway 反映", str(call(base, "GET", "/api/gateway")[1]["settings"].get("gateway_ip_blacklist")))
        page.wait_for("!!document.querySelector('input[data-gw=gateway_ip_blacklist]')", 15)
        page.eval("""
          (function(){
            const el = document.querySelector('input[data-gw=gateway_ip_blacklist]');
            el.value = '';
            el.dispatchEvent(new Event('input', {bubbles: true}));
            document.querySelector('[data-act=save-gateway]')?.click();
          })();
        """)
        good = wait_for(lambda: call(base, "GET", "/api/gateway")[1]["settings"].get("gateway_ip_blacklist") == [])
        (ok if good else bad)("清空黑名单再保存回到空列表")

        # 请求日志：来源列 + 两个筛选框
        page.wait_for("[...document.querySelectorAll('#content th')].some(x => x.textContent.trim() === '来源')", 20)
        has_col = page.eval("[...document.querySelectorAll('#content th')].some(x => x.textContent.trim() === '来源')")
        has_ip = page.eval("!!document.getElementById('gw-req-ip') && !!document.getElementById('gw-req-ua')")
        (ok if has_col and has_ip else bad)("请求日志有「来源」列与 IP / User-Agent 筛选框", f"col={has_col} inputs={has_ip}")

        # 截图（中文，滚到模型规则卡片）
        page.wait_for("document.body.innerText.includes('贵模型只给高积分号')", 15)
        page.eval("""(function(){
          const card = document.querySelector('[data-act=gw-rule-new]').closest('.card');
          card.scrollIntoView({block: 'center'});
        })()""")
        png = tall_png(page)
        shot = Path(tempfile.gettempdir()) / "aicontrol-wb2api-panel-smoke.png"
        shot.write_bytes(png)
        ok("截图（中文模型规则卡片）", f"{len(png)} 字节 → {shot}")

        # 英文界面
        page.eval("localStorage.setItem('aic_lang', 'en'); location.reload()")
        time.sleep(1.5)
        page.wait_for("!!document.querySelector('.app') && !document.querySelector('.app').hidden", 25)
        page.eval("document.querySelector('.nav-item[data-page=gateway]')?.click()")
        good = page.wait_for("[...document.querySelectorAll('.card-title')].some(x => x.textContent.trim() === 'Model rules')", 25) \
            and page.eval("document.body.innerText.includes('Gateway source IP denylist')") \
            and page.eval("document.body.innerText.includes('New rule')")
        (ok if good else bad)("英文界面：Model rules / Gateway source IP denylist / New rule")
        page.wait_for("document.body.innerText.includes('贵模型只给高积分号')", 15)
        page.eval("""(function(){
          const card = document.querySelector('[data-act=gw-rule-new]').closest('.card');
          card.scrollIntoView({block: 'center'});
        })()""")
        png = tall_png(page)
        shot_en = Path(tempfile.gettempdir()) / "aicontrol-wb2api-panel-en.png"
        shot_en.write_bytes(png)
        ok("截图（英文）", f"{len(png)} 字节 → {shot_en}")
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
