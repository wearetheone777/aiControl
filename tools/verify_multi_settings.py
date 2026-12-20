#!/usr/bin/env python3
"""多用户模式的面板冒烟：整台设备的设置只对管理员显示、只有管理员改得动。

起一个临时数据目录的多用户后端（AICTRL_AUTH=multi），用 headless Edge/Chrome 分别以管理员和普通用户的
登录态打开「通知与平台」页，核对：
  1. 管理员看得到凭据巡视 / 续期天数 / 关联冷却时长三处输入框，以及定时自动备份、云端同步两张卡片；
  2. 普通用户这几处都不显示，自己的通知设置还在；
  3. 接口层：管理员能改整台设备的设置；普通用户带了这些键也能保存自己的设置，但整台设备的值不变；
     云端同步、定时自动备份的接口对普通用户是 403；
  4. 逐页过一遍（总览 / 账号 / 积分中心 / 任务 / 抽奖 / 网关 / 设置，管理员另加运行日志、用户与审计）：
     页面加载时的每个请求都不该是 4xx / 5xx——仅管理员的接口不该去请求，请求了就是 403
     （/api/credits/by-platform 曾对普通用户 500）；
  5. 普通用户的页面上没有仅管理员的入口（网关设置、诊断包、存储清理、定时自动备份、云端同步、客户端切换）；
  6. 普通用户直接路由到仅管理员的页面（客户端账号 / 运行日志 / 用户与审计）会回到总览，不发那几页的请求。

全程用临时数据目录，不碰真实 backend/data；不联网。
    python tools/verify_multi_settings.py
另有逐页核对（18 项里的后 5 项）：管理员与普通用户各把每页加载一遍，断言没有 4xx / 5xx、普通用户页面上没有仅管理员的入口、直接路由到仅管理员的页面会回到总览。

退出码 0 全过，1 有失败，2 环境不满足。
"""
from __future__ import annotations

import json
import os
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

from app.channels import cdp                     # noqa: E402
from app.logins.browser import find_browser     # noqa: E402

RESULTS: list[bool] = []
ADMIN_PASSWORD = "Admin@12345"
USER_PASSWORD = "Alice@12345"


def check(name, cond, detail=""):
    RESULTS.append(bool(cond))
    print(f"  {'PASS' if cond else 'FAIL'} {name}" + (f"  {detail}" if detail else ""), flush=True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(base, method, path, payload=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(base + path, data=json.dumps(payload).encode() if payload is not None else None,
                                 headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


# 页面上这几处控件在不在（凭据巡视与关联冷却的输入框只在整张「通知与平台」页渲染出来后才查得到）
STATE = """(() => ({ mode: typeof AUTH === 'undefined' ? null : AUTH.mode,
  who: typeof AUTH === 'undefined' || !AUTH.user ? null : AUTH.user.username,
  admin: typeof isAdmin === 'function' ? isAdmin() : null,
  patrol: !!document.querySelector('[name=credential_patrol_hours]'),
  renew: !!document.querySelector('[name=credential_renew_age_days]'),
  cooldown: !!document.getElementById('proxy-group-cooldown'),
  cooldownBtn: !!document.querySelector('[data-act=save-proxy-cooldown]'),
  daily: !!document.querySelector('[name=daily_report_time]'),
  syncCard: !!document.querySelector('[data-act=save-sync]'),
  autoTime: !!document.getElementById('auto-backup-time'),
  saveAuto: !!document.querySelector('[data-act=save-auto-backup]'),
  runAuto: !!document.querySelector('[data-act=run-auto-backup]'),
  inbound: !!document.querySelector('#notify-form input[name=inbound_secret]') }))()"""

# 逐页过一遍时挂在 fetch 上的记录器：记下每个请求的路径和状态码（只看 4xx / 5xx）
HOOK = """(() => {
  if (window.__aic_hooked) return true;
  window.__aic_hooked = true; window.__aic_reqs = [];
  const of = window.fetch.bind(window);
  window.fetch = async function (input, init) {
    const req = new Request(input, init);
    const rec = { method: req.method, url: new URL(req.url).pathname };
    window.__aic_reqs.push(rec);
    try { const r = await of(input, init); rec.status = r.status; return r; }
    catch (e) { rec.status = 0; throw e; }
  };
  return true; })()"""
PAGES = ["dashboard", "accounts", "credits", "tasks", "lottery", "gateway", "settings"]
# 这些入口背后的接口多用户下仅管理员：普通用户的页面上不该出现
ADMIN_ONLY_ACTS = {"save-gateway", "gw-add-route", "export-diagnostics", "cleanup-storage",
                   "save-auto-backup", "run-auto-backup", "save-sync", "sw-switch", "sw-snapshot"}


def main() -> int:
    exe = find_browser()
    if not exe:
        print("没找到 Chrome / Edge")
        return 2
    python = ROOT / "backend" / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    port, bport = free_port(), free_port()
    data = Path(tempfile.mkdtemp(prefix="aic-multi-settings-"))
    profile = Path(tempfile.mkdtemp(prefix="aic-multi-settings-browser-"))
    env = {**os.environ, "AICTRL_DATA_DIR": str(data), "AICTRL_SEED": "0", "AICTRL_AUTH": "multi",
           "AICTRL_TZ": "Asia/Shanghai"}
    server = subprocess.Popen([str(python), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                               "--port", str(port)], cwd=str(ROOT / "backend"), env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
        check("后端就绪（多用户模式）", True, base)
        code, out = call(base, "POST", "/api/auth/init", {"username": "admin", "password": ADMIN_PASSWORD})
        assert code == 200, out
        admin_token = out["token"]
        code, out = call(base, "POST", "/api/admin/users", {"username": "alice", "password": USER_PASSWORD,
                                                             "role": "user"}, token=admin_token)
        assert code == 200, out
        user_token = call(base, "POST", "/api/auth/login",
                          {"username": "alice", "password": USER_PASSWORD})[1]["token"]
        # 各页要有数据才画得全：两边各建两个演示账号和一条任务（mock 凭据，不出网）
        cred = json.dumps({"mock": True, "points": 100, "signin_points": 10})
        for token, alias in ((admin_token, "管理员演示号"), (user_token, "alice 的演示号")):
            for platform in ("minimax", "doubao"):
                code, _ = call(base, "POST", "/api/accounts", {"platform": platform, "alias": alias,
                                                               "credential_ref": cred}, token=token)
                assert code == 200, f"建演示账号失败 {code}"
            code, _ = call(base, "POST", "/api/tasks", {"name": "每日签到", "cron": "30 9 * * *",
                                                        "platforms": ["minimax"], "actions": ["checkin"]}, token=token)
            assert code == 200, f"建演示任务失败 {code}"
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
            print("没有页面 target")
            return 2
        page = cdp.Page(target["webSocketDebuggerUrl"])
        page.viewport(1280, 900)
        page.wait_for("location.protocol === 'http:' && document.readyState !== 'loading'", 20)
        page.eval("localStorage.setItem('aic_lang', 'zh')")

        def open_settings(token):
            # 多用户模式的会话存在 sessionStorage 的 aic_session 里（aic_token 是单用户模式的访问令牌）
            page.eval(f"sessionStorage.setItem('aic_session', {json.dumps(token)}); sessionStorage.removeItem('aic_token');"
                      "location.reload(); true")
            if not page.wait_for("!!document.querySelector('.app') && !document.querySelector('.app').hidden", 25):
                return {"who": None}
            page.wait_for("typeof AUTH !== 'undefined' && !!AUTH.user", 20)
            page.eval("document.querySelector('.nav-item[data-page=settings]')?.click(); true")
            page.wait_for("!!document.querySelector('[data-card=proxies]')", 15)
            time.sleep(0.3)
            return page.eval(STATE)

        admin = open_settings(admin_token)
        print("管理员页面：", json.dumps(admin, ensure_ascii=False))
        check("管理员看到凭据巡视 / 续期天数 / 关联冷却时长", admin.get("admin") is True and admin["patrol"]
              and admin["renew"] and admin["cooldown"] and admin["cooldownBtn"])
        check("管理员看到定时自动备份与云端同步", admin["autoTime"] and admin["saveAuto"] and admin["runAuto"]
              and admin["syncCard"])
        check("管理员看到入站回调的签名密钥输入框（F98）", admin.get("inbound") is True)
        code, _ = call(base, "PUT", "/api/notify/config",
                       {"auto_backup_time": "03:30", "proxy_group_cooldown_minutes": 45}, token=admin_token)
        check("管理员能改整台设备的设置", code == 200)

        user = open_settings(user_token)
        print("普通用户页面：", json.dumps(user, ensure_ascii=False))
        check("普通用户看不到凭据巡视 / 续期天数 / 关联冷却时长",
              user.get("who") == "alice" and user.get("admin") is False and not user["patrol"]
              and not user["renew"] and not user["cooldown"] and not user["cooldownBtn"])
        check("普通用户看不到定时自动备份与云端同步（接口本来就仅管理员）",
              not user["syncCard"] and not user["autoTime"] and not user["saveAuto"] and not user["runAuto"])
        check("普通用户看不到入站回调的签名密钥输入框（F98：整台设备的设置）", user.get("inbound") is False)
        check("普通用户自己的通知设置还在", user["daily"])
        code, out = call(base, "PUT", "/api/notify/config", {"daily_report_time": "08:00", "auto_backup_time": "01:00",
                                                             "proxy_group_cooldown_minutes": 0}, token=user_token)
        check("普通用户带了整台设备的键也能保存自己的设置", code == 200 and out.get("daily_report_time") == "08:00")
        check("整台设备的值没被普通用户改掉", out.get("auto_backup_time") == "03:30"
              and out.get("proxy_group_cooldown_minutes") == 45)
        for path in ("/api/sync/upload", "/api/backup/auto"):
            code, _ = call(base, "GET" if path == "/api/backup/auto" else "POST", path,
                           {} if path == "/api/sync/upload" else None, token=user_token)
            check(f"{path} 对普通用户是 403", code == 403, str(code))

        # 逐页过一遍：加载每个页面都不该有 4xx / 5xx（仅管理员的接口不该去请求，请求了就是 403；
        # /api/credits/by-platform 曾对普通用户 500）。管理员一侧照样过一遍作对照。
        def sweep(token, pages):
            open_settings(token)                       # 复用换登录态的那段（会重新加载页面）
            page.eval(HOOK)
            acts, bad = set(), []
            for name in pages:
                page.eval(f"window.__aic_reqs = []; render({json.dumps(name)}); true")
                time.sleep(1.6)
                info = page.eval("({ reqs: window.__aic_reqs, acts: [...document.querySelectorAll('#content [data-act]')]"
                                 ".filter(e => e.offsetParent !== null).map(e => e.dataset.act) })")
                acts.update(info["acts"])
                bad += [(name, r["method"], r["url"], r.get("status")) for r in info["reqs"]
                        if (r.get("status") or 0) >= 400]
            return acts, bad

        def redirects(token):
            open_settings(token)
            page.eval(HOOK)
            out = []
            for name in ("switcher", "runlog", "admin"):
                page.eval(f"window.__aic_reqs = []; render({json.dumps(name)}); true")
                time.sleep(1.2)
                out.append((name, page.eval("document.querySelector('.nav-item.active')?.dataset.page || ''"),
                            [r["url"] for r in page.eval("window.__aic_reqs")
                             if r["url"].startswith(("/api/switcher/", "/api/runlog", "/api/admin/"))]))
            return out

        admin_acts, admin_bad = sweep(admin_token, PAGES + ["switcher", "runlog", "admin"])
        check("管理员逐页加载没有 4xx / 5xx", not admin_bad, str(admin_bad)[:200])
        # sw-* 两个入口要本机装了对应客户端才画得出来，「管理员必须有」里不强制它们
        must_see = ADMIN_ONLY_ACTS - {"sw-switch", "sw-snapshot"}
        check("管理员页面上仅管理员的入口都在", must_see <= admin_acts, str(sorted(must_see - admin_acts)))
        user_acts, user_bad = sweep(user_token, PAGES)
        check("普通用户逐页加载没有 4xx / 5xx", not user_bad, str(user_bad)[:200])
        check("普通用户页面上没有仅管理员的入口", not (ADMIN_ONLY_ACTS & user_acts),
              str(sorted(ADMIN_ONLY_ACTS & user_acts)))
        landed = redirects(user_token)
        check("普通用户直接路由到仅管理员的页面会回到总览", all(p == "dashboard" and not urls for _, p, urls in landed),
              str(landed)[:200])
    finally:
        if browser:
            browser.kill()
        server.kill()
    passed = sum(RESULTS)
    print(f"\n{len(RESULTS)} 项：{passed} 通过 / {len(RESULTS) - passed} 失败")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
