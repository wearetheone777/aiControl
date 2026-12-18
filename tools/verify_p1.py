#!/usr/bin/env python3
"""P1 面板冒烟（单用户模式）：安全响应头 / /healthz、账号导出与一键发现、任务日志导出、
网关子 Key 新字段与 IP 白名单、签到错峰设置。

起临时数据目录的后端，headless Edge/Chrome 打开面板操作；不碰真实 backend/data，不发起真实签到（演示账号走 mock）。
    python tools/verify_p1.py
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


def fetch(url, payload=None, headers=None):
    data = None if payload is None else json.dumps(payload).encode()
    request_headers = {"Content-Type": "application/json", **(headers or {})} if data is not None else (headers or {})
    req = urllib.request.Request(url, data=data, headers=request_headers)
    with urllib.request.urlopen(req) as resp:
        return resp.status, dict(resp.headers), resp.read()


def main() -> int:
    exe = find_browser()
    if not exe:
        print("没找到 Chrome / Edge"); return 2
    python = ROOT / "backend" / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    port = free_port()
    data = Path(tempfile.mkdtemp(prefix="aic-p1-"))
    env = {**os.environ, "AICTRL_DATA_DIR": str(data), "AICTRL_SEED": "1", "AICTRL_TZ": "Asia/Shanghai"}
    server = subprocess.Popen([str(python), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                               "--port", str(port)], cwd=str(ROOT / "backend"), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    profile = Path(tempfile.mkdtemp(prefix="aic-p1-browser-"))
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

        # 1) 安全响应头 / healthz
        status, headers, raw = fetch(base + "/healthz")
        lower = {key.lower(): value for key, value in headers.items()}
        if status == 200 and "default-src 'self'" in lower.get("content-security-policy", ""):
            ok("安全响应头", lower.get("x-content-type-options", "") + " / CSP")
        else:
            bad("安全响应头", str(lower))
        snapshot = json.loads(raw)
        if snapshot.get("ok") and "accounts" in snapshot and "scheduler" in snapshot:
            ok("/healthz", f"accounts={snapshot['accounts']['total']} gateway={snapshot['gateway']['enabled']}")
        else:
            bad("/healthz", str(snapshot))

        # 加两个演示账号
        cred = json.dumps({"mock": True, "points": 100, "signin_points": 10})
        for alias, group, tags in (("P1甲", "工作", "主力"), ("P1乙", "工作", "备用")):
            fetch(base + "/api/accounts", {"platform": "minimax", "alias": alias, "credential_ref": cred,
                                           "group_name": group, "tags": tags})
        # 本机有百度搭子登录态时加一个真实账号，用来验证「积分中心」的平台真实积分区块
        from app.adapters.local import read_dumate_auth
        try:
            read_dumate_auth()
            has_dumate = True
        except Exception:
            has_dumate = False
        if has_dumate:
            fetch(base + "/api/accounts", {"platform": "badazi", "alias": "百度搭子-真实",
                                           "credential_ref": json.dumps({"local": True})})
            fetch(base + "/api/accounts", {"platform": "badazi", "alias": "百度搭子-二号",
                                           "credential_ref": json.dumps({"local": True})})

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
        # 内联首屏主题脚本在 CSP 下仍可执行
        if page.eval("['light','dark'].includes(document.documentElement.getAttribute('data-theme'))"):
            ok("CSP 下内联主题脚本生效", str(page.eval("document.documentElement.getAttribute('data-theme')")))
        else:
            bad("CSP 下内联主题脚本生效")

        # 2) 账号页：导出 CSV + 发现本机账号弹窗
        page.eval("document.querySelector('.nav-item[data-page=accounts]')?.click()")
        if page.wait_for("!!document.querySelector('[data-act=export-accounts-csv]') && !!document.querySelector('[data-act=scan-all]')", 10):
            ok("账号页有导出与发现按钮")
        else:
            bad("账号页有导出与发现按钮")
        page.eval("document.querySelector('[data-act=export-accounts-csv]').click()")
        if page.wait_for("(document.getElementById('toast')?.textContent || '').includes('账号清单已导出')", 8):
            ok("账号清单导出点击")
        else:
            bad("账号清单导出点击", str(page.eval("document.getElementById('toast')?.textContent")))
        status, headers, raw = fetch(base + "/api/accounts.csv")
        if status == 200 and raw.startswith("﻿".encode("utf-8")) and "别名" in raw.decode("utf-8"):
            ok("账号清单 CSV 接口", f"{len(raw)} 字节")
        else:
            bad("账号清单 CSV 接口", str(status))
        page.eval("document.querySelector('[data-act=scan-all]').click()")
        if page.wait_for("!!document.querySelector('#modal-root .modal') && (document.getElementById('modal-root')?.textContent || '').includes('发现本机账号')", 15):
            ok("发现本机账号弹窗打开")
        else:
            bad("发现本机账号弹窗打开", str(page.eval("(document.getElementById('modal-root')?.textContent || '').slice(0,120)")))
        page.eval("document.querySelector('#modal-root [data-act=close-modal]')?.click()")
        time.sleep(0.3)

        # 3) 任务页：导出日志 CSV
        page.eval("document.querySelector('.nav-item[data-page=tasks]')?.click()")
        if page.wait_for("!!document.querySelector('[data-act=export-task-runs-csv]')", 10):
            page.eval("document.querySelector('[data-act=export-task-runs-csv]').click()")
            if page.wait_for("(document.getElementById('toast')?.textContent || '').includes('任务运行日志已导出')", 8):
                ok("任务日志导出点击")
            else:
                bad("任务日志导出点击", str(page.eval("document.getElementById('toast')?.textContent")))
        else:
            bad("任务页有导出日志按钮")

        # 4) 网关页：IP 白名单保存 + 生成带限制的子 Key
        page.eval("document.querySelector('.nav-item[data-page=gateway]')?.click()")
        if page.wait_for("!!document.querySelector('[data-gw=gateway_ip_allowlist]')", 10):
            if "百度搭子" in (page.eval("document.getElementById('content').textContent") or ""):
                ok("网关页列出百度搭子池")
            else:
                bad("网关页列出百度搭子池")
            page.eval("""(() => { const input = document.querySelector('[data-gw=gateway_ip_allowlist]');
                input.value = '127.0.0.1, 10.0.0.0/8'; return true; })()""")
            page.eval("document.querySelector('[data-act=save-gateway]').click()")
            time.sleep(1.0)
            gw = json.loads(fetch(base + "/api/gateway")[2])
            allow = gw["settings"].get("gateway_ip_allowlist")
            if allow == ["127.0.0.1", "10.0.0.0/8"]:
                ok("网关 IP 白名单保存", str(allow))
            else:
                bad("网关 IP 白名单保存", str(allow))
        else:
            bad("网关页有 IP 白名单输入框")
        page.eval("document.querySelector('[data-act=gw-new-key]').click()")
        if page.wait_for("!!(() => { const m = document.getElementById('k-models'); return m; })", 8):
            ok("网关 Key 弹窗有新字段")
            page.eval("""(() => {
                document.getElementById('k-label').value = 'P1 限模型';
                document.getElementById('k-total').value = '20';
                document.getElementById('k-expires').value = '2099-01-01T00:00';
                document.getElementById('k-models').value = 'wb-*, trae/x';
                document.querySelector('#modal-root input[name="k-pool"][value="workbuddy"]').checked = true;
                return true; })()""")
            page.eval("document.querySelector('[data-act=gw-create-key]').click()")
            time.sleep(1.2)
            keys = json.loads(fetch(base + "/api/gateway/keys")[2])
            key = next((k for k in keys if k["label"] == "P1 限模型"), None)
            if (key and key["total_limit"] == 20 and key["models"] == ["wb-*", "trae/x"]
                    and key["pool_scope"] == ["workbuddy"] and key["expires_at"] == "2099-01-01T00:00:00"):
                ok("子 Key 限制字段落库", json.dumps({k: key[k] for k in ("models", "pool_scope", "total_limit", "expires_at")}, ensure_ascii=False))
            else:
                bad("子 Key 限制字段落库", str(key))
        else:
            bad("网关 Key 弹窗有新字段")
        page.eval("document.querySelector('#modal-root [data-act=close-modal]')?.click()")

        # 5) 设置页：批量签到错峰设置保存
        page.eval("document.querySelector('.nav-item[data-page=settings]')?.click()")
        if page.wait_for("!!document.querySelector('input[name=checkin_jitter_seconds]')", 10):
            page.eval("""(() => { document.querySelector('input[name=checkin_jitter_seconds]').value = '4'; return true; })()""")
            page.eval("document.querySelector('#notify-form button[type=submit]').click()")
            time.sleep(1.0)
            cfg = json.loads(fetch(base + "/api/notify/config")[2])
            if cfg.get("checkin_jitter_seconds") == 4:
                ok("签到错峰设置保存", "checkin_jitter_seconds=4")
            else:
                bad("签到错峰设置保存", str(cfg.get("checkin_jitter_seconds")))
        else:
            bad("设置页有错峰输入框")
        # 6) 积分中心：真实积分区块（余额 / 积分包 / 消耗与发放流水）
        page.eval("document.querySelector('.nav-item[data-page=credits]')?.click()")
        if has_dumate:
            if page.wait_for("(document.getElementById('content')?.textContent || '').includes('平台通道') && (document.getElementById('content')?.textContent || '').includes('百度搭子-真实') && (document.getElementById('content')?.textContent || '').includes('平台真实积分')", 20):
                text = page.eval("document.getElementById('content').textContent") or ""
                if all(word in text for word in ("账号列表", "平台真实积分", "可用积分", "积分包", "消耗记录", "发放记录", "签到通道")):
                    ok("积分中心显示真实积分工作台", "平台通道 + 账号列表 + 详情")
                else:
                    bad("积分中心真实积分区块内容", text[:180])
                if "@usecanwe777" in text and "用户名" in text:
                    ok("积分中心显示平台用户名", "@usecanwe777")
                else:
                    bad("积分中心显示平台用户名", text[:180])
                if "百度搭子-二号" in text and "P1甲" not in text:
                    ok("积分中心多账号显示账号名称且隐藏演示账号", "百度搭子-真实 / 百度搭子-二号")
                else:
                    bad("积分中心账号列表", text[:180])
                # 点击左侧账号列表的另一账号：右侧详情切过去
                page.eval("""(() => { const btn = [...document.querySelectorAll('#content [data-act=credits-select]')]
                    .find(b => (b.textContent || '').includes('百度搭子-二号')); if (btn) btn.click(); return !!btn; })()""")
                if page.wait_for("(document.querySelector('#content .pts-detail h2')?.textContent || '').includes('百度搭子-二号')", 8):
                    ok("积分中心切换账号", "选中 百度搭子-二号 显示其详情")
                else:
                    bad("积分中心切换账号", str(page.eval("document.querySelector('#content .pts-detail h2')?.textContent")))
                # 切换签到通道：点「HTTP 接口」并确认后端落库
                page.eval("""(() => { const btn = [...document.querySelectorAll('#content [data-act=credits-set-channel]')]
                    .find(b => b.dataset.channel === 'http'); if (btn) btn.click(); return !!btn; })()""")
                time.sleep(1.2)
                accts = json.loads(fetch(base + "/api/accounts")[2])
                two = next((a for a in accts if a["alias"] == "百度搭子-二号"), None)
                if two and two["channel"] == "http":
                    ok("积分详情内切换签到通道", "百度搭子-二号 → HTTP 接口")
                else:
                    bad("积分详情内切换签到通道", str(two and two.get("channel")))
                # 平台通道标签只显示百度搭子账号
                page.eval("""(() => { const tab = [...document.querySelectorAll('#content [data-act=credits-channel-tab]')]
                    .find(b => (b.textContent || '').includes('百度搭子')); if (tab) tab.click(); return !!tab; })()""")
                time.sleep(0.5)
                text2 = page.eval("document.getElementById('content').textContent") or ""
                if "百度搭子-真实" in text2 and "百度搭子-二号" in text2 and "P1乙" not in text2:
                    ok("平台通道标签筛选账号")
                else:
                    bad("平台通道标签筛选账号", text2[:160])
            else:
                bad("积分中心显示真实积分工作台", str(page.eval("(document.getElementById('content')?.textContent || '').slice(0, 180)")))
        else:
            ok("积分中心真实积分检查（本机无百度搭子登录态，跳过）")
        # 7) 抽奖面板：只嵌入百度搭子官方抽奖转盘弹窗（只读查看，不点击抽奖）
        page.eval("document.querySelector('.nav-item[data-page=lottery]')?.click()")
        if page.wait_for("!!document.querySelector('.lottery-real select') && !!document.querySelector('.official-lottery-frame')", 25):
            text = page.eval("document.getElementById('content').textContent") or ""
            has_select = page.eval("!!document.querySelector('.lottery-real select')")
            if has_select and "百度搭子积分抽奖" not in text and "badazi" not in text and not page.eval("!!document.querySelector('[data-act=official-lottery-open]')"):
                ok("抽奖面板只保留账号选择与官方抽奖转盘")
            else:
                bad("抽奖面板只保留账号选择与官方抽奖转盘", text[:200])
            opts = page.eval("(() => { const s = document.querySelector('.lottery-real select'); return s ? Array.from(s.options).slice(1).map(o => o.textContent) : []; })()") or []
            if opts and all("百度搭子" in o for o in opts) and not any("P1" in o for o in opts):
                ok("真实抽奖账号只列该平台账号", f"{len(opts)} 个")
            else:
                bad("真实抽奖账号只列该平台账号", str(opts))
            src = page.eval("document.querySelector('.official-lottery-frame')?.getAttribute('src') || ''") or ""
            if src.startswith("/app/booster?account_id="):
                ok("官方抽奖页同源代理地址", src)
            else:
                bad("官方抽奖页同源代理地址", src)
            loaded = page.wait_for("(() => { try { const f = document.querySelector('.official-lottery-frame'); const t = (f.contentDocument?.body?.innerText || ''); return !!document.querySelector('.official-widget-shell.is-ready') && t.includes('MacBook Air') && !t.includes('双端签到') && !t.includes('我的奖品') && !t.includes('抽中了'); } catch (e) { return false; } })()", 40)
            if loaded:
                ok("官方抽奖转盘已在面板内加载（只截取转盘弹窗）")
            else:
                bad("官方抽奖转盘已在面板内加载", str(page.eval("(() => { try { return (document.querySelector('.official-lottery-frame')?.contentDocument?.body?.innerText || '').slice(0, 120); } catch (e) { return String(e); } })()")))
            # 切换账号后仍只显示转盘弹窗，不能回到完整充能计划页面/任务弹窗
            opts_values = page.eval("[...document.querySelectorAll('.lottery-real select option')].map(o => o.value).filter(Boolean)") or []
            if len(opts_values) >= 2:
                page.eval("(() => { const s = document.querySelector('.lottery-real select'); s.value = " + json.dumps(opts_values[1]) + "; s.dispatchEvent(new Event('change', { bubbles: true })); })()")
                switched = page.wait_for("(() => { try { const f = document.querySelector('.official-lottery-frame'); const t = (f.contentDocument?.body?.innerText || ''); return !!document.querySelector('.official-widget-shell.is-ready') && f.src.includes('account_id=' + " + json.dumps(opts_values[1]) + ") && t.includes('MacBook Air') && !t.includes('双端签到') && !t.includes('每日推荐任务') && !t.includes('抽中了'); } catch (e) { return false; } })()", 35)
                if switched:
                    ok("切换百度搭子账号后仍只显示官方转盘")
                else:
                    bad("切换百度搭子账号后仍只显示官方转盘", str(page.eval("(() => { try { const f=document.querySelector('.official-lottery-frame'); return {src:f?.src, ready:!!document.querySelector('.official-widget-shell.is-ready'), text:(f?.contentDocument?.body?.innerText || '').slice(0,120)}; } catch(e) { return String(e); } })()")))
        else:
            bad("抽奖面板显示百度搭子真实抽奖", str(page.eval("(document.getElementById('content')?.textContent || '').slice(0, 200)")))
        # 8) 客户端账号页 / 百度搭子 DuMate 账号档案探测
        status, headers, raw = fetch(base + "/api/switcher/clients")
        switcher = json.loads(raw)
        badazi = next((c for c in switcher.get("clients", []) if c.get("key") == "badazi_cn"), None)
        active = next((p for p in (badazi or {}).get("profiles", []) if p.get("active")), None)
        if badazi and badazi.get("installed") and active:
            ok("百度搭子客户端档案探测", f"{len(badazi['profiles'])} 个档案，当前 {active.get('name') or active.get('uid')}")
        else:
            bad("百度搭子客户端档案探测", str(badazi))
        page.eval("document.querySelector('.nav-item[data-page=switcher]')?.click()")
        if page.wait_for("(document.getElementById('content')?.textContent || '').includes('百度搭子 DuMate')", 10):
            ok("客户端账号页显示百度搭子")
        else:
            bad("客户端账号页显示百度搭子", str(page.eval("(document.getElementById('content')?.textContent || '').slice(0, 120)")))
        if "客户端已保存的账号档案" in (page.eval("document.getElementById('content')?.textContent || ''") or ""):
            ok("客户端账号页显示已保存账号档案")
        else:
            bad("客户端账号页显示已保存账号档案")
        png = page.screenshot(scale=0.5)
        if png:
            ok("截图", f"{len(png)} 字节")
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
    failed = [name for passed, name in RESULTS if not passed]
    print(f"\n{len(RESULTS)} 项：{len(RESULTS) - len(failed)} 通过 / {len(failed)} 失败")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
