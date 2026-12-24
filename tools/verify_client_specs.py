#!/usr/bin/env python3
"""F03 客户端定位配置验证（离线）：静态校验所有 spec，并用 headless 浏览器跑模拟页面。

    python tools/verify_client_specs.py

静态部分：app/channels/specs/*.json 的结构自检（clients.problems）+ 调试端口不重复。
动态部分：起 headless Chrome / Edge，加载三份**按公开实现搭的模拟页面**，拿配置里的
ready_js / state_js / click_js / balance_js 与点击步骤实际跑一遍：
  · 豆包：弹窗「今日签到领 200 额度」→ state_js 找到「立即签到」坐标 → 点击 → 回读已签到；
  · AS Studio：侧边栏底部账号 → state_js 读到账号名 → 点开菜单 → balance_js 读到 1,234；
  · AutoClaw：右上角积分数字 → click_js 返回坐标 → 点击弹层 → balance_js 读「1.2万」= 12000。
这只证明配置里的 JS / 选择器在对应 DOM 形状上能用，不等于对着真实客户端核对过（真机核对见文档「未验证」）。
不启动任何 AI 客户端、不联网、不碰真实数据目录。退出码 0 全过，1 有失败，2 环境不满足。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
WORK = Path(tempfile.mkdtemp(prefix="aic-specs-"))
os.environ["AICTRL_DATA_DIR"] = str(WORK / "data")
os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")

from app.channels import cdp, clients      # noqa: E402
from app.logins.browser import find_browser  # noqa: E402

RESULTS: list[bool] = []

DOUBAO_HTML = """<!doctype html><meta charset="utf-8"><title>豆包</title>
<body style="margin:0"><div style="padding:20px">豆包工作 · 今日签到领 200 额度 · 每日签到卡片，签到后额度当天有效</div>
<div id="panel" style="margin:20px"><button id="sign" style="width:120px;height:40px"
 onclick="document.getElementById('panel').innerHTML='<div>今日已签到，明天再来</div>'">立即签到</button></div>
<button id="acct" style="position:fixed;left:8px;bottom:8px;width:200px;height:44px;text-align:left"
 onclick="toggleMenu()">账号甲<div style="font-size:10px">免费体验</div></button>
<div id="menu" style="display:none;position:fixed;left:8px;bottom:56px;width:220px;height:220px;background:#fff;border:1px solid #ccc">
  <div style="height:32px;width:180px" onclick="pick('账号甲')">账号甲</div>
  <div style="height:32px;width:180px" onclick="pick('账号乙')">账号乙</div>
  <div style="height:32px;width:180px">添加账号</div>
  <div style="height:32px;width:180px" onclick="openTask()">免费用豆包工作</div>
  <div style="height:32px;width:180px">退出登录</div>
</div>
<script>
function toggleMenu(){ var m=document.getElementById('menu'); m.style.display = m.style.display === 'none' ? 'block' : 'none'; }
function pick(name){ document.getElementById('acct').innerHTML = name + '<div style="font-size:10px">免费体验</div>'; document.getElementById('menu').style.display = 'none'; }
function openTask(){ window.open('agent-explore.html', '_blank'); document.getElementById('menu').style.display = 'none'; }
</script>
</body>"""

AGENT_EXPLORE_HTML = """<!doctype html><meta charset="utf-8"><title>豆包任务</title>
<body style="margin:0"><div style="padding:20px">免费用豆包工作 · 每日任务</div>
<div data-reward-code="daily_signin" id="card" style="margin:20px;width:260px;padding:12px;border:1px solid #ccc">
  <div>每日签到</div>
  <button id="go" style="width:100px;height:32px"
   onclick="document.getElementById('card').innerHTML += '<span class=&quot;rewarded-nPpEuG&quot;>已领取</span>'">领取</button>
</div>
</body>"""

ASTUDIO_HTML = """<!doctype html><meta charset="utf-8"><title>AS Studio</title>
<body style="margin:0"><div style="padding:20px">AS Studio 工作区 · 对话 · 代码 · 项目 · 设置 · 退出登录</div>
<div data-slot="sidebar-footer" style="position:fixed;left:0;bottom:0;width:240px;height:48px;cursor:pointer"
 onclick="document.getElementById('menu').style.display='block'"><div>张三</div><div>专业版</div></div>
<div id="menu" data-slot="menu-popup" style="display:none;position:fixed;left:240px;bottom:0;width:220px">
<div>积分余额</div><div>1,234</div><div>套餐：专业版</div></div>
</body>"""

AUTOCLAW_HTML = """<!doctype html><meta charset="utf-8"><title>AutoClaw</title>
<body style="margin:0"><div style="padding:20px">AutoClaw 工作台 · 项目 · 任务 · 对话 · 知识库 · 自动化 · 设置 · 帮助与反馈 · 更多入口说明</div>
<div style="position:fixed;top:10px;right:30px;width:80px;height:24px;cursor:pointer"
 onclick="document.getElementById('pop').style.display='block'">2600</div>
<div id="pop" style="display:none;position:fixed;top:50px;right:30px;width:220px">
<div>总积分</div><div>1.2万</div><div>奖励积分</div><div>3000</div></div>
</body>"""


def ok(name: str, detail: str = "") -> bool:
    RESULTS.append(True)
    print(f"  PASS {name}{('  ' + detail) if detail else ''}", flush=True)
    return True


def bad(name: str, detail: str = "") -> bool:
    RESULTS.append(False)
    print(f"  FAIL {name}{('  ' + detail) if detail else ''}", flush=True)
    return False


def wait_until(pred, timeout: float = 20.0, interval: float = 0.3) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if pred():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


def present(selector: str) -> str:
    return f"!!document.querySelector({json.dumps(selector)})"


def new_page(port: int, url: str):
    request = urllib.request.Request(f"http://127.0.0.1:{port}/json/new?{urllib.parse.quote(url, safe='')}",
                                     method="PUT")
    with urllib.request.urlopen(request, timeout=10) as reply:
        info = json.loads(reply.read().decode("utf-8"))
    page = cdp.Page(info["webSocketDebuggerUrl"])
    page.wait_for("document.readyState === 'complete'", 15.0, 0.2)
    return page


def load_spec(key: str) -> dict:
    return json.loads((clients.BUILT_IN / f"{key}.json").read_text(encoding="utf-8"))


def check_static() -> None:
    print("== 静态：内置定位配置结构 ==", flush=True)
    specs = clients.reload()
    problems = {key: clients.problems(spec) for key, spec in specs.items()}
    broken = {key: items for key, items in problems.items() if items}
    if broken:
        for key, items in broken.items():
            bad(f"{key} 定位配置结构", "；".join(items))
    else:
        ok("全部定位配置通过结构自检", f"{len(specs)} 份")
    ports = [spec["port"] for spec in specs.values() if spec.get("channel") == "cdp"]
    (ok if len(ports) == len(set(ports)) else bad)("调试端口不重复", str(sorted(ports)))
    for key, port, flow in (("doubao", 9531, "dom"), ("astudio", 9535, "visit"), ("autoclaw", 9532, "visit")):
        spec = specs.get(key)
        good = bool(spec) and spec.get("port") == port and spec.get("flow") == flow
        (ok if good else bad)(f"{key} 配置已登记（端口 {port} / flow={flow}）",
                              f"port={spec.get('port') if spec else None} flow={spec.get('flow') if spec else None}")


def check_pages(exe: str) -> int:
    port = cdp.free_port()
    profile = WORK / "profile"
    fixture = {
        "doubao.html": DOUBAO_HTML,
        "agent-explore.html": AGENT_EXPLORE_HTML,
        "astudio.html": ASTUDIO_HTML,
        "autoclaw.html": AUTOCLAW_HTML,
    }
    for name, html in fixture.items():
        (WORK / name).write_text(html, encoding="utf-8")
    command = [exe, "--headless=new", "--no-sandbox", f"--remote-debugging-port={port}",
               f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check", "--disable-gpu",
               (WORK / "doubao.html").as_uri()]
    proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        if not wait_until(lambda: cdp.version(port) is not None, 25.0, 0.5):
            print("调试端口没有就绪（headless 浏览器没起来）", flush=True)
            return 2
        ok("headless 浏览器调试端口就绪", f"端口 {port}")

        # ---- 豆包：弹窗签到 ----
        print("== 动态：豆包弹窗签到 ==", flush=True)
        spec = load_spec("doubao")
        page = new_page(port, (WORK / "doubao.html").as_uri())
        page.viewport(1208, 777)
        (ok if page.eval(spec["ready_js"]) else bad)("豆包 ready_js 在模拟聊天页成立")
        state = page.eval(spec["state_js"])
        ready = isinstance(state, dict) and state.get("signed") is False
        box = state.get("btn") if isinstance(state, dict) else None
        good = ready and isinstance(box, dict) and isinstance(box.get("x"), (int, float)) \
            and isinstance(box.get("y"), (int, float))
        (ok if good else bad)("state_js：未签到时 signed=false，并给出「立即签到」坐标", str(state)[:160])
        if good:
            page.click(box["x"], box["y"])
            after = {}
            wait_until(lambda: isinstance(page.eval(spec["state_js"]), dict)
                       and page.eval(spec["state_js"]).get("signed") is True, 5.0, 0.2)
            after = page.eval(spec["state_js"])
            (ok if isinstance(after, dict) and after.get("signed") is True else bad)(
                "点「立即签到」后 state_js 回读 signed=true", str(after)[:160])
        page.close()

        # ---- 豆包：多账号切号 + 任务面板兜底 ----
        print("== 动态：豆包多账号切号与任务面板兜底 ==", flush=True)
        spec = load_spec("doubao")
        page = new_page(port, (WORK / "doubao.html").as_uri())
        page.viewport(1208, 777)
        btn = page.eval(spec["accounts"]["button_js"])
        found_btn = isinstance(btn, dict) and isinstance(btn.get("x"), (int, float)) and btn.get("name") == "账号甲"
        (ok if found_btn else bad)("button_js 找到左下角账号按钮（账号甲）", str(btn)[:120])
        if found_btn:
            page.click(btn["x"], btn["y"])
            time.sleep(0.3)
            state = page.eval(spec["accounts"]["popover_js"])
            listed = isinstance(state, dict) and state.get("open") and set(state.get("names") or []) >= {"账号甲", "账号乙"} \
                and state.get("current") == "账号甲"
            (ok if listed else bad)("popover_js 读到账号列表与当前账号", str(state)[:160])
            click_js = spec["accounts"]["click_js"].replace("__TARGET__", json.dumps("账号乙", ensure_ascii=False))
            box = page.eval(click_js)
            if isinstance(box, dict):
                page.click(box["x"], box["y"])
            time.sleep(0.3)
            name = (page.eval(spec["accounts"]["button_js"]) or {}).get("name")
            (ok if name == "账号乙" else bad)("click_js 点中「账号乙」后当前账号切换", str(name))
            state2 = page.eval(spec["accounts"]["popover_js"])
            if not (isinstance(state2, dict) and state2.get("open")):
                again = page.eval(spec["accounts"]["button_js"])
                if isinstance(again, dict):
                    page.click(again["x"], again["y"])
                    time.sleep(0.3)
            clicked = page.click_text(["免费用豆包工作"])
            (ok if clicked else bad)("账号菜单里点得到「免费用豆包工作」入口", str(clicked))
            wait_until(lambda: cdp.pick_page(cdp.targets(port), "agent-explore") is not None, 10.0, 0.3)
            target = cdp.pick_page(cdp.targets(port), "agent-explore")
            if target is None:
                bad("点击后打开了任务面板页面（agent-explore）")
            else:
                ok("点击后打开了任务面板页面（agent-explore）")
                panel = cdp.Page(target["webSocketDebuggerUrl"])
                panel.wait_for("document.readyState === 'complete'", 10.0, 0.2)
                card = panel.eval(spec["fallback"]["card_state_js"])
                good = isinstance(card, dict) and card.get("found") is True and card.get("done") is False \
                    and isinstance(card.get("btn"), dict)
                (ok if good else bad)("card_state_js 找到「每日签到」卡片与按钮", str(card)[:160])
                if good:
                    panel.click(card["btn"]["x"], card["btn"]["y"])
                    wait_until(lambda: (panel.eval(spec["fallback"]["card_state_js"]) or {}).get("done") is True, 5.0, 0.2)
                    after_card = panel.eval(spec["fallback"]["card_state_js"])
                    (ok if isinstance(after_card, dict) and after_card.get("done") is True else bad)(
                        "点卡片按钮后 card_state_js 回读 done=true", str(after_card)[:160])
                panel.close()
        page.close()

        # ---- AS Studio：账号菜单读余额 ----
        print("== 动态：AS Studio 账号菜单余额 ==", flush=True)
        spec = load_spec("astudio")
        page = new_page(port, (WORK / "astudio.html").as_uri())
        page.viewport(1440, 900)
        (ok if page.eval(spec["ready_js"]) else bad)("AS Studio ready_js 在模拟页成立")
        state = page.eval(spec["state_js"])
        good = isinstance(state, dict) and state.get("account") == "张三" and state.get("signed") is True
        (ok if good else bad)("state_js 读到侧边栏账号名", str(state)[:160])
        step = spec["balance_steps"][0]
        clicked = page.click_selector(step["click_selector"])
        opened = bool(clicked) and page.wait_for(present(step["wait_for"]), 5.0, 0.2)
        (ok if opened else bad)("点侧边栏底部后账号菜单出现", f"selector={step['click_selector']}")
        balance = page.eval(spec["balance_js"])
        (ok if balance == 1234 else bad)("balance_js 从菜单「积分余额 1,234」读到 1234", repr(balance))
        page.close()

        # ---- AutoClaw：右上角积分弹层读总积分 ----
        print("== 动态：AutoClaw 积分弹层 ==", flush=True)
        spec = load_spec("autoclaw")
        page = new_page(port, (WORK / "autoclaw.html").as_uri())
        page.viewport(1208, 777)
        (ok if page.eval(spec["ready_js"]) else bad)("AutoClaw ready_js 在模拟页成立")
        step = spec["balance_steps"][0]
        box = page.eval(step["click_js"])
        good = isinstance(box, dict) and isinstance(box.get("x"), (int, float)) \
            and isinstance(box.get("y"), (int, float))
        (ok if good else bad)("click_js 找到右上角积分数字坐标", str(box))
        if good:
            page.click(box["x"], box["y"])
            time.sleep(0.4)
            balance = page.eval(spec["balance_js"])
            (ok if balance == 12000 else bad)("balance_js 把「总积分 1.2万」读成 12000", repr(balance))
        page.close()
    finally:
        try:
            cdp.Cdp(port).call("Browser.close")
        except Exception:
            proc.kill()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
    return 0


def main() -> int:
    exe = find_browser()
    if not exe:
        print("没找到 Chrome / Edge：动态部分需要已经安装的浏览器", flush=True)
        check_static()
        return 2
    try:
        check_static()
        code = check_pages(exe)
        passed, total = sum(RESULTS), len(RESULTS)
        print(f"\n结果：{passed}/{total} 通过", flush=True)
        return 0 if code == 0 and passed == total else 1
    finally:
        shutil.rmtree(WORK, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
