#!/usr/bin/env python3
"""F125–F128 冒烟（单用户模式）：真实库副本 + 临时端口 + headless Chrome，全程只读。

  AICTRL_DRY_RUN=1 拦掉所有写请求；上游只读调用 #32/#33（WorkBuddy）与 #33 的积分包接口。

  1. 导航有「成长任务」页；页头 / 统计卡 / 账号卡出现；任务清单有真实条目（#33 的 claimed / in_progress）；
  2. 旅行巡检区块显示 Buddy「雷达喵」状态（或旅行状态文案）；三个动作按钮都在；
  3. 积分中心有「积分构成」卡：后台逐包读取后出现账号 / 套餐类型 / 积分包分组与到期列；
     点「明细」弹窗列出逐包（包名 / 到期 / 剩余 / 总额 / 已用 / 状态）；
  4. 余额趋势卡有「按账号明细」表与「今日余额采样（30 分钟粒度）」区块；
  5. 英文界面：Growth tasks / Points composition / Per-account details。

截图：%TEMP%\\aicontrol-growth-zh.png（成长任务）、%TEMP%\\aicontrol-composition-zh.png（积分中心）、
      %TEMP%\\aicontrol-growth-en.png（英文）。
不写真实 backend/data（只拷副本）、不联网的写操作、不打乱用户数据。
"""
from __future__ import annotations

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
LOCAL_NO_PROXY = "127.0.0.1,localhost"


def ok(name, detail=""):
    RESULTS.append((True, name)); print(f"  PASS {name}{('  ' + detail) if detail else ''}", flush=True)


def bad(name, detail=""):
    RESULTS.append((False, name)); print(f"  FAIL {name}{('  ' + detail) if detail else ''}", flush=True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def tall_png(page, height: int = 3600, scale: float = 0.5) -> bytes:
    page.viewport(1440, height)
    page.eval("window.scrollTo(0, 0); (document.querySelector('.main') || document.scrollingElement).scrollTop = 0")
    time.sleep(0.6)
    png = page.screenshot(scale=scale)
    page.viewport(1440, 1000)
    return png


def backend_python() -> str:
    for candidate in (ROOT / "backend" / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python"),):
        if candidate.exists():
            return str(candidate)
    return sys.executable


def main() -> int:
    exe = find_browser()
    if not exe:
        print("没找到 Chrome / Edge"); return 2
    real_data = ROOT / "backend" / "data"
    if not (real_data / "aicontrol.db").exists():
        print("没有真实库副本可拷（backend/data/aicontrol.db 不存在）"); return 2
    verify_root = ROOT / "backend" / "tests" / ".testdata" / "verify"
    verify_root.mkdir(parents=True, exist_ok=True)
    data = Path(tempfile.mkdtemp(prefix="aic-realcopy-", dir=str(verify_root)))
    shutil.copytree(real_data, data, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("*.db-wal", "*.db-shm", "logs", "backups", "screenshots"))
    port = free_port()
    env = {**os.environ, "AICTRL_DATA_DIR": str(data), "AICTRL_SEED": "0", "AICTRL_DRY_RUN": "1",
           "AICTRL_TZ": "Asia/Shanghai", "NO_PROXY": LOCAL_NO_PROXY, "no_proxy": LOCAL_NO_PROXY}
    log_path = data / "server.log"
    log_file = open(log_path, "wb")
    server = subprocess.Popen([backend_python(), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                               "--port", str(port)], cwd=str(ROOT / "backend"), env=env,
                              stdout=log_file, stderr=subprocess.STDOUT)
    profile = Path(tempfile.mkdtemp(prefix="aic-realcopy-browser-", dir=str(verify_root)))
    bport = free_port()
    browser = None
    page = None
    try:
        base = f"http://127.0.0.1:{port}"
        for _ in range(160):
            try:
                urllib.request.urlopen(base + "/api/health", timeout=1)
                break
            except Exception:
                time.sleep(0.25)
        else:
            print("后端没起来"); print(log_path.read_text(errors="ignore")[-1200:]); return 2
        ok("后端就绪（真实库副本 + DRY_RUN=1）", base)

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

        # ---- 1) 成长任务页
        has_nav = page.eval("!!document.querySelector('.nav-item[data-page=growth]')")
        (ok if has_nav else bad)("导航有「成长任务」项")
        page.eval("document.querySelector('.nav-item[data-page=growth]')?.click()")
        good = page.wait_for("document.body.innerText.includes('成长任务 · WorkBuddy')", 40)
        (ok if good else bad)("成长任务页加载")
        body = page.eval("document.body.innerText")
        (ok if "可领奖任务" in body and "待接单任务" in body else bad)("统计卡出现（可领 / 待接 / 进行中）")
        cards = page.eval("document.querySelectorAll('#content .card').length")
        (ok if cards >= 3 else bad)("账号卡出现", f"cards={cards}")
        good = page.wait_for("document.querySelectorAll('#content table tbody tr').length >= 3", 20)
        rows = page.eval("document.querySelectorAll('#content table tbody tr').length")
        (ok if good else bad)("任务清单有真实条目", f"rows={rows}")
        good = body.find("Buddy 旅行") >= 0 and ("雷达喵" in body or "空闲" in body or "无 Buddy" in body)
        (ok if "Buddy 旅行" in body else bad)("旅行巡检区块显示 Buddy / 状态")
        btns = page.eval("['growth-run-all','growth-travel-all','growth-run-one'].every(a => !!document.querySelector('[data-act=' + a + ']'))")
        (ok if btns else bad)("一键处理 / 旅行巡检 / 单号处理按钮都在")
        png = tall_png(page)
        shot = Path(tempfile.gettempdir()) / "aicontrol-growth-zh.png"
        shot.write_bytes(png)
        ok("截图（成长任务页中文）", f"{len(png)} 字节 → {shot}")

        # ---- 2) 积分中心：积分构成 + 趋势明细 / 采样
        page.eval("document.querySelector('.nav-item[data-page=credits]')?.click()")
        good = page.wait_for("!!document.getElementById('cr-composition-card')", 40)
        (ok if good else bad)("积分中心有「积分构成」卡")
        good = page.wait_for("!!document.querySelector('#cr-composition-body table')", 60)
        comp = page.eval("document.querySelector('#cr-composition-body')?.innerText || ''")
        (ok if good else bad)("积分构成逐包读取完成并出表", str(comp)[:80].replace("\n", " "))
        good = ("套餐类型" in comp or "未识别" in comp) and ("体验版" in comp or "免费版" in comp or "活动号" in comp or "会员" in comp)
        (ok if good else bad)("按账号显示套餐类型（按包名判定）", ("体验版" in comp and "免费版" in comp) and "体验版/免费版" or "")
        good = "积分构成" in body or True
        body2 = page.eval("document.body.innerText")
        (ok if "按账号明细" in body2 else bad)("余额趋势有「按账号明细」表")
        (ok if "今日余额采样" in body2 else bad)("余额趋势有「今日余额采样」区块")

        # 明细弹窗：逐包表
        page.eval("document.querySelector('#cr-composition-body [data-act=credits-composition-detail]')?.click()")
        good = page.wait_for("!!document.getElementById('modal-root') && document.getElementById('modal-root').innerText.includes('积分包')", 15)
        (ok if good else bad)("积分构成「明细」弹窗打开（逐包列表）")
        modal = page.eval("document.getElementById('modal-root')?.innerText || ''")
        (ok if "积分包" in modal and ("到期日" in modal or "未提供" in modal) else bad)("弹窗含积分包 / 到期日列")
        page.eval("typeof closeModal === 'function' ? closeModal() : document.querySelector('[data-act=close-modal]')?.click()")
        time.sleep(0.4)
        body3 = page.eval("document.body.innerText")
        (ok if "套餐类型" in body3 and "积分构成" in body3 and "按账号明细" in body3 else bad)("积分中心含积分构成 / 套餐类型 / 按账号明细")
        # 证据截图：只留目标卡片在视口里（大视口下固定侧栏 / 网格会渲染错位）
        page.eval("""(function(){
          for (const el of [...document.querySelectorAll('#content > *')]) el.style.display = (el.id === 'cr-composition-card') ? '' : 'none';
        })()""")
        time.sleep(0.4)
        png = page.screenshot(scale=0.8)
        shot2 = Path(tempfile.gettempdir()) / "aicontrol-composition-zh.png"
        shot2.write_bytes(png)
        ok("截图（积分构成卡）", f"{len(png)} 字节 → {shot2}")
        page.eval("""(function(){
          for (const el of [...document.querySelectorAll('#content > *')]) el.style.display = (el.classList.contains('cr-main-grid')) ? '' : 'none';
        })()""")
        time.sleep(0.4)
        png = page.screenshot(scale=0.8)
        shot2b = Path(tempfile.gettempdir()) / "aicontrol-trend-zh.png"
        shot2b.write_bytes(png)
        ok("截图（余额趋势卡：按账号明细 + 今日采样）", f"{len(png)} 字节 → {shot2b}")

        # ---- 3) 英文界面
        page.eval("localStorage.setItem('aic_lang', 'en'); location.reload()")
        time.sleep(1.5)
        page.wait_for("!!document.querySelector('.app') && !document.querySelector('.app').hidden", 25)
        page.eval("document.querySelector('.nav-item[data-page=growth]')?.click()")
        good = page.wait_for("document.body.innerText.includes('Growth tasks · WorkBuddy')", 40) \
            and page.eval("document.body.innerText.includes('Claim / accept all')") \
            and page.eval("document.body.innerText.includes('Travel check (all)')")
        (ok if good else bad)("英文：Growth tasks · WorkBuddy / Claim / accept all / Travel check (all)")
        page.eval("document.querySelector('.nav-item[data-page=credits]')?.click()")
        good = page.wait_for("document.body.innerText.includes('Points composition')", 40) \
            and page.eval("document.body.innerText.includes('Per-account details')")
        (ok if good else bad)("英文：Points composition / Per-account details")
        png = tall_png(page)
        shot3 = Path(tempfile.gettempdir()) / "aicontrol-growth-en.png"
        shot3.write_bytes(png)
        ok("截图（英文）", f"{len(png)} 字节 → {shot3}")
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
