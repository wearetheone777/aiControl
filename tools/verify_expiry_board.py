"""F129 积分到期面板冒烟：临时数据目录起后端 + headless Chrome，浏览器里走一遍新页面。

    python tools/verify_expiry_board.py                      # 合成数据（账号 + 到期条目）
    python tools/verify_expiry_board.py --db-source C:\\...\\aicontrol.db --shots runs/expiry-board
                                                             # 用真实库的只读副本（不会改动原库）

检查：导航入口、概览卡、时间线逐笔、倒计时每秒刷新、紧急度 / 来源筛选、搜索空状态、按账号 / 按平台视图、
英文界面无残留中文、窄屏不横向溢出、空数据状态；并把截图写到 --shots 目录。
全程只读面板接口；写操作只发生在临时数据目录里。退出码 0 全过 / 1 有失败 / 2 环境不满足。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.channels import cdp                      # noqa: E402
from app.logins.browser import find_browser      # noqa: E402

RESULTS: list[tuple[bool, str]] = []


def ok(name: str, detail: str = "") -> None:
    RESULTS.append((True, name))
    print(f"  PASS {name}{('  ' + detail) if detail else ''}", flush=True)


def bad(name: str, detail: str = "") -> None:
    RESULTS.append((False, name))
    print(f"  FAIL {name}{('  ' + detail) if detail else ''}", flush=True)


def check(cond, name: str, detail: str = "") -> bool:
    (ok if cond else bad)(name, detail)
    return bool(cond)


def js(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def copy_db(src: Path, dst_dir: Path) -> None:
    """只读打开真实库，用 sqlite backup 复制一份到临时目录（含 WAL 里尚未落盘的数据）。"""
    dst = dst_dir / "aicontrol.db"
    ro = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True, timeout=10)
    out = sqlite3.connect(dst)
    try:
        ro.backup(out)
    finally:
        out.close()
        ro.close()
    key = src.parent / ".secret.key"
    if key.exists():
        shutil.copy2(key, dst_dir / ".secret.key")


def start_server(data_dir: Path, port: int) -> subprocess.Popen:
    env = {**os.environ, "AICTRL_DATA_DIR": str(data_dir), "AICTRL_SEED": "0", "AICTRL_TZ": "Asia/Shanghai",
           "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}
    env.pop("AICTRL_TOKEN", None)
    return subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                             "--port", str(port)], cwd=str(ROOT / "backend"), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait_health(base: str, timeout: float = 40) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            urllib.request.urlopen(base + "/api/health", timeout=1)
            return True
        except Exception:
            time.sleep(0.25)
    return False


def get_json(base: str, path: str):
    with urllib.request.urlopen(base + path, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def post_json(base: str, path: str, payload: dict | None = None, timeout: int = 90):
    req = urllib.request.Request(base + path, data=json.dumps(payload or {}).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


MOCK_PKG_POINTS = 77
WB_PACKAGES_PATH = "/v2/billing/meter/get-user-resource"
WB_RESOURCE_PATH = "/billing/meter/get-user-resource-summary"


def start_mock_workbuddy():
    """本机假 WorkBuddy 上游：逐包接口返回一笔 2 小时后到期的 77 积分奖励包，余额接口回 123。"""
    from datetime import datetime, timedelta, timezone
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(length)
            path = self.path.split("?", 1)[0]
            hits.append(path)
            if path in (WB_PACKAGES_PATH, "/billing/meter/get-user-resource"):
                ms = int((datetime.now(timezone.utc) + timedelta(hours=2)).timestamp() * 1000)
                payload = {"code": 0, "msg": "OK", "data": {"Response": {"Data": {"Accounts": [{
                    "PackageName": "定时同步验证包", "PackageCode": "TCACA_SYNC", "CapacityUnit": "credits",
                    "CycleCapacitySize": 100, "CycleCapacityRemain": MOCK_PKG_POINTS, "CycleCapacityUsed": 23,
                    "DeductionEndTime": ms, "CreateTime": ms - 3600_000, "DealName": "deal-sync-auto",
                    "AccountAttributes": [{"Key": "grantReason", "Value": "Buddy 加油站签到", "Type": 0}]}]}}}}
            elif path == WB_RESOURCE_PATH:
                payload = {"code": 0, "data": {"TotalCredits": 123}}
            else:
                self.send_response(404)
                self.end_headers()
                return
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, hits


def seed_synthetic(data_dir: Path) -> None:
    """合成数据：5 个账号 + 各种偏移的到期条目（含已过期未标记、规则估算、已提醒、演示账号）。"""
    from datetime import date, timedelta
    today = date.today()
    def day(off):
        return (today + timedelta(days=off)).isoformat()
    db = sqlite3.connect(data_dir / "aicontrol.db", timeout=10)
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    accounts = [
        ("trae", "demo-main", "active", "http", "Work", json.dumps(["vip"])),
        ("workbuddy", "demo-work", "active", "", "", "[]"),
        ("minimax", "demo-mini", "disabled", "", "", "[]"),
        ("badazi", "demo-old", "active", "rpc", "", "[]"),
        ("trae", "demo-mock", "active", "", "", "[]"),
    ]
    ids = []
    for platform, alias, status, channel, group, tags in accounts:
        cur = db.execute("INSERT INTO accounts (platform, alias, status, credential_ref, channel, group_name, tags, created_at) "
                         "VALUES (?,?,?,?,?,?,?,?)", (platform, alias, status, "", channel, group, tags, now))
        ids.append(cur.lastrowid)
    main, work, mini, old, mock = ids
    # 演示账号：凭据带 mock 键 → 不应出现在面板里（但本脚本用 sqlite 直接塞，凭据留空就不是演示）
    rows = [
        (main, 50, day(-1), '{"critical": true}', "notified", "reported"),   # 昨天到期未标记
        (main, 30, day(0), '{"critical": true}', "notified", "reported"),    # 今天到期，已提醒紧急
        (main, 20, day(2), '{"warn": true}', "notified", "reported"),        # 2 天后，已提醒预警
        (work, 80, day(5), "{}", "pending", "reported"),                    # 5 天后
        (work, 120, day(20), "{}", "pending", "rule"),                      # 20 天后，规则估算
        (mini, 300, day(45), "{}", "pending", "reported"),                 # 45 天后
        (old, 60, day(3), "{}", "pending", "reported"),
    ]
    for acc, pts, exp, flags, status, source in rows:
        db.execute("INSERT INTO point_expiries (account_id, points, expire_at, notified_flags, status, source, ref_id) "
                   "VALUES (?,?,?,?,?,?,?)", (acc, pts, exp, flags, status, source, ""))
    db.commit()
    db.close()
    return ids


def shot(page, path: Path, full: bool = True) -> None:
    if full:
        h = page.eval("Math.min(3600, Math.max(900, document.documentElement.scrollHeight))")
        page.viewport(1280, int(h or 900))
        time.sleep(0.4)
    path.write_bytes(page.screenshot(scale=0.75))
    if full:
        page.viewport(1280, 900)


OFFENDER_JS = r"""
(() => {
  const root = document.getElementById('content');
  const out = [];
  const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) {
    const p = n.parentElement;
    if (!p || p.closest('[data-i18n-skip]') || p.closest('script,style')) continue;
    const t = (n.nodeValue || '').trim();
    if (t && /[\u4e00-\u9fff]/.test(t)) out.push(t.slice(0, 60));
  }
  const attrs = [];
  root.querySelectorAll('[title],[placeholder],[aria-label]').forEach(el => {
    if (el.closest('[data-i18n-skip]')) return;
    for (const a of ['title', 'placeholder', 'aria-label']) {
      const v = (el.getAttribute(a) || '').trim();
      if (v && /[\u4e00-\u9fff]/.test(v)) attrs.push(a + '=' + v.slice(0, 40));
    }
  });
  return { texts: out.slice(0, 20), attrs: attrs.slice(0, 20), titles: [document.getElementById('page-title')?.textContent || ''] };
})()
"""

WAIT_READY = "!!document.querySelector('#content .exp-stats') && !document.querySelector('#content .skeleton')"


def open_expiry(page) -> None:
    page.eval("document.querySelector('.nav-item[data-page=expiry]')?.click()")
    page.wait_for("document.querySelector('#page-title')?.textContent === '积分到期' && " + WAIT_READY, 15)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db-source", default="", help="真实库路径：只读复制一份数据来跑")
    ap.add_argument("--shots", default="", help="截图输出目录（默认临时目录）")
    args = ap.parse_args()

    exe = find_browser()
    if not exe:
        print("没找到 Chrome / Edge")
        return 2
    shots = Path(args.shots) if args.shots else Path(tempfile.mkdtemp(prefix="aic-exp-shots-"))
    shots.mkdir(parents=True, exist_ok=True)

    data = Path(tempfile.mkdtemp(prefix="aic-exp-"))
    if args.db_source:
        copy_db(Path(args.db_source), data)
        mode = "真实库副本"
    else:
        mode = "合成数据"
    port = free_port()
    server = start_server(data, port)
    base = f"http://127.0.0.1:{port}"
    profile = Path(tempfile.mkdtemp(prefix="aic-exp-browser-"))
    bport = free_port()
    browser = None
    page = None
    mock_server = None
    mock_hits: list[str] = []
    sync_acct = None
    try:
        if not wait_health(base):
            print("后端没起来")
            return 2
        if not args.db_source:
            seed_synthetic(data)
            # 后端启动时会建表；账号 / 到期条目是启动后直接写进临时库的，重新连库即可读到（每次请求都新连接）
            mock_server, mock_hits = start_mock_workbuddy()
            endpoint = f"http://127.0.0.1:{mock_server.server_address[1]}"
            cred = {"accessToken": "sync-auto-token", "refreshToken": "do-not-rotate",
                    "uid": "sync-auto-user-0001", "domain": "codebuddy.cn", "endpoint": endpoint}
            created = post_json(base, "/api/accounts", {"platform": "workbuddy", "alias": "定时同步验证号",
                                                          "credential_ref": json.dumps(cred), "channel": "http"})
            sync_acct = created["id"]
        board = get_json(base, "/api/credits/expiry-board")
        total = board["total"]["count"]
        print(f"数据：{mode} · 到期条目 {total} 笔 / {board['total']['points']} 积分 / {board['total']['accounts']} 个账号")

        browser = subprocess.Popen(
            [exe, "--headless=new", "--no-sandbox", f"--remote-debugging-port={bport}",
             f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check", "--disable-gpu", base],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(120):
            if cdp.version(bport) is not None:
                break
            time.sleep(0.5)
        if cdp.version(bport) is None:
            print("调试端口没起来")
            return 2
        target = cdp.pick_page(cdp.targets(bport), f"127.0.0.1:{port}")
        page = cdp.Page(target["webSocketDebuggerUrl"])
        page.viewport(1280, 900)
        page.wait_for("location.protocol === 'http:' && document.readyState !== 'loading'", 20)
        page.eval("localStorage.setItem('aic_lang','zh'); localStorage.setItem('aic_theme','light'); location.reload()")
        time.sleep(1.5)
        page.wait_for("!!document.querySelector('.nav-item[data-page=expiry]')", 15)

        # 1) 导航入口
        nav_text = page.eval("document.querySelector('.nav-item[data-page=expiry] .nav-text')?.textContent || ''")
        check(nav_text == "积分到期", "导航里有「积分到期」入口", nav_text)
        open_expiry(page)
        check(bool(page.eval(WAIT_READY)), "页面主体渲染完成（无骨架屏残留）")

        # 2) 概览卡与口径：数字与接口一致
        stats_n = page.eval("document.querySelectorAll('#content .exp-stat').length")
        check(stats_n == 6, "6 张概览卡", f"实际 {stats_n}")
        b = board["buckets"]
        today_text = page.eval("document.querySelectorAll('#content .exp-stat')[0]?.innerText || ''")
        today_pts = f"{b['today']['points']:,}"
        check(today_pts in today_text and f"{b['today']['count']} 笔" in today_text and "今日到期" in today_text,
              "今日到期卡与接口口径一致", today_text.replace(chr(10), ' '))
        lv = board["levels"]
        leg_n = page.eval("document.querySelectorAll('#content .exp-leg-row').length")
        check(leg_n == 6, "紧急度分布 6 档图例", f"实际 {leg_n}")
        check(sum(x["count"] for x in lv) == total, "互斥分组条目数之和 = 总数", f"{sum(x['count'] for x in lv)} vs {total}")

        # 3) 时间线逐笔
        rows_n = page.eval("document.querySelectorAll('#content .exp-row').length")
        check(rows_n == total, "时间线逐笔条目数 = 接口总数", f"页面 {rows_n} / 接口 {total}")
        first_row = page.eval("document.querySelector('#content .exp-row')?.innerText || ''")
        items_sorted = sorted(board["items"], key=lambda x: (x["expire_at"], -x["points"], x["account_id"]))
        if items_sorted:
            first = items_sorted[0]
            check(first["alias"] in first_row and first["expire_at"] in first_row
                  and ("规则估算" if first["estimated"] else "平台上报") in first_row,
                  "首行显示账号 / 到期日 / 来源", first_row.replace(chr(10), ' ')[:90])

        # 4) 倒计时每秒刷新
        cd1 = page.eval("document.querySelector('#content [data-exp-end]')?.textContent || ''")
        time.sleep(1.4)
        cd2 = page.eval("document.querySelector('#content [data-exp-end]')?.textContent || ''")
        if board["next"]:
            check(bool(cd1) and bool(cd2) and cd1 != cd2, "倒计时每秒递减", f"{cd1} → {cd2}")
        else:
            check(not cd1, "没有即将到期时不出倒计时", repr(cd1))
        shot(page, shots / "zh-timeline.png")

        # 5) 紧急度筛选（7 天内 = 0..7 天）
        page.eval("document.querySelector('[data-exp-act=urgency][data-arg=d7]').click()")
        page.wait_for("document.querySelector('[data-exp-act=urgency][data-arg=d7]').classList.contains('active')", 10)
        time.sleep(0.6)
        page.wait_for(WAIT_READY, 10)
        rows_d7 = page.eval("document.querySelectorAll('#content .exp-row').length")
        want_d7 = b["within_7d"]["count"]
        check(rows_d7 == want_d7, "紧急度筛选：7 天内", f"页面 {rows_d7} / 接口 {want_d7}")

        # 5b) 回到「全部」
        page.eval("document.querySelector('[data-exp-act=urgency][data-arg=all]').click()")
        time.sleep(0.6)
        page.wait_for(WAIT_READY, 10)

        # 6) 来源筛选（规则估算）
        page.eval("(() => { const s = [...document.querySelectorAll('#content select')].find(x => x.dataset.expChange === 'source'); s.value = 'rule'; s.dispatchEvent(new Event('change', {bubbles: true})); })()")
        time.sleep(0.8)
        page.wait_for(WAIT_READY, 10)
        rows_rule = page.eval("document.querySelectorAll('#content .exp-row').length")
        want_rule = len([x for x in board["items"] if x["source"] == "rule"])
        check(rows_rule == want_rule and want_rule > 0, "来源筛选：规则估算", f"页面 {rows_rule} / 预期 {want_rule}")

        # 7) 搜索无结果 → 空状态 → 重置
        page.eval("(() => { const el = document.getElementById('exp-search'); el.value = 'zzz-no-such-account'; el.dispatchEvent(new Event('input', {bubbles: true})); })()")
        page.wait_for("(() => { const e = document.querySelector('#content .empty'); return !!e && e.innerText.includes('没有符合筛选条件'); })()", 10)
        ok("搜索无结果时显示空状态")
        page.eval("document.querySelector('#content [data-exp-act=reset]').click()")
        page.wait_for(WAIT_READY, 10)
        page.wait_for("document.querySelectorAll('#content .exp-row').length === " + str(total), 10)
        ok("重置筛选后恢复全部条目", f"{page.eval('document.querySelectorAll(\"#content .exp-row\").length')} 笔")

        # 8) 按账号视图
        page.eval("document.querySelector('[data-exp-act=group][data-arg=account]').click()")
        page.wait_for("!!document.querySelector('#content .exp-gcard')", 10)
        gcards = page.eval("document.querySelectorAll('#content .exp-gcard').length")
        want_accts = len({x["account_id"] for x in board["items"]})
        check(gcards == want_accts, "按账号分组：卡片数 = 涉及账号数", f"页面 {gcards} / 接口 {want_accts}")
        shot(page, shots / "zh-account.png")

        # 9) 按平台视图 + 点平台筛选
        page.eval("document.querySelector('[data-exp-act=group][data-arg=platform]').click()")
        page.wait_for("!!document.querySelector('#content .exp-pf-row')", 10)
        pfn = page.eval("document.querySelectorAll('#content .exp-pf-row').length")
        want_pf = len({x["platform_key"] for x in board["items"]})
        check(pfn == want_pf, "按平台分组：行数 = 涉及平台数", f"页面 {pfn} / 接口 {want_pf}")
        shot(page, shots / "zh-platform.png")
        if pfn:
            top_key = page.eval("[...document.querySelectorAll('#content .exp-pf-row')].sort((a,b) => (Number(b.innerText.replace(/[^0-9]/g,'')) - Number(a.innerText.replace(/[^0-9]/g,''))))[0]?.getAttribute('data-arg') || ''")
            page.eval("[...document.querySelectorAll('#content .exp-pf-row')].find(x => x.dataset.arg === " + js(top_key) + ")?.click()")
            time.sleep(0.8)
            page.wait_for(WAIT_READY, 10)
            wait_pf_rows = [x for x in board["items"] if x["platform_key"] == top_key]
            got = page.eval("document.querySelectorAll('#content .exp-pf-row').length")
            check(got == len({x["platform_key"] for x in wait_pf_rows}), "点平台行只看该平台", f"{top_key}: {got} 行")
            page.eval("document.querySelector('#content [data-exp-act=reset]').click()")
            time.sleep(0.6)
            page.wait_for(WAIT_READY, 10)

        # 10) 英文界面：除用户数据（data-i18n-skip）外不应残留中文
        page.eval("localStorage.setItem('aic_lang','en'); location.reload()")
        time.sleep(1.5)
        page.wait_for("!!document.querySelector('.nav-item[data-page=expiry]')", 15)
        page.eval("document.querySelector('.nav-item[data-page=expiry]')?.click()")
        page.wait_for("!!document.querySelector('#content .exp-stats') && !document.querySelector('#content .skeleton')", 15)
        time.sleep(0.5)
        off = page.eval(OFFENDER_JS)
        check(not off["texts"] and not off["attrs"], "英文界面无残留中文（用户数据除外）",
              f"texts={off['texts'][:6]} attrs={off['attrs'][:4]} title={off['titles']}")
        shot(page, shots / "en-timeline.png")

        # 11) 深色模式
        page.eval("localStorage.setItem('aic_lang','zh'); localStorage.setItem('aic_theme','dark'); location.reload()")
        time.sleep(1.5)
        page.wait_for("!!document.querySelector('.nav-item[data-page=expiry]')", 15)
        open_expiry(page)
        shot(page, shots / "dark-timeline.png")
        page.eval("localStorage.setItem('aic_theme','light'); location.reload()")
        time.sleep(1.2)
        page.wait_for("!!document.querySelector('.nav-item[data-page=expiry]')", 15)
        open_expiry(page)

        # 12) 窄屏不横向溢出
        page.viewport(420, 900)
        time.sleep(0.6)
        overflow = page.eval("document.documentElement.scrollWidth - window.innerWidth")
        check(overflow <= 1, "窄屏（420px）不横向溢出", f"超出 {overflow}px")
        shot(page, shots / "narrow-420.png", full=False)
        page.viewport(1280, 900)

        # 12b) 定时链路同步后 24 小时卡变化：用模板建「刷新余额」任务并运行 → WorkBuddy 逐包接口写入 → 到期页 24h 卡更新
        if sync_acct:
            print("定时同步 24 小时卡变化…")
            before = get_json(base, "/api/credits/expiry-board")
            tpl = post_json(base, "/api/tasks/templates/balance_sync", {"account_id": sync_acct})
            run = post_json(base, f"/api/tasks/{tpl['id']}/run", {})
            data_run = run.get("data") or {}
            check(run.get("ok") is True or data_run.get("status") == "success", "定时刷新余额任务执行成功",
                  str(run.get("message") or data_run.get("status") or "")[:70])
            after = get_json(base, "/api/credits/expiry-board")
            delta = after["buckets"]["within_24h"]["points"] - before["buckets"]["within_24h"]["points"]
            check(delta == MOCK_PKG_POINTS, "定时同步后 24 小时桶增加逐包积分",
                  f"{before['buckets']['within_24h']['points']} → {after['buckets']['within_24h']['points']} (+{delta})")
            item = next((x for x in after["items"] if x.get("account_id") == sync_acct), None)
            check(item is not None and item["points"] == MOCK_PKG_POINTS and item["label"] == "Buddy 加油站签到"
                  and item["precise"] is True and item["bucket"] in ("today", "d3"),
                  "到期清单出现定时同步写入的逐包条目", str(item and {k: item[k] for k in ("points", "label", "bucket")}))
            check(mock_hits.count(WB_PACKAGES_PATH) == 1, "逐包接口只请求一次（节流生效）", str(mock_hits))
            page.eval("location.reload()")
            time.sleep(1.5)
            page.wait_for("!!document.querySelector('.nav-item[data-page=expiry]')", 15)
            open_expiry(page)
            stat24 = page.eval("document.querySelectorAll('#content .exp-stat')[1]?.innerText || ''")
            want = f"{after['buckets']['within_24h']['points']:,}"
            check(want in stat24, "浏览器 24 小时内卡片随定时同步更新", stat24.replace(chr(10), ' ')[:70])
            shot(page, shots / "zh-after-timed-sync.png")

        # 13) 空数据状态：另起一个空数据目录的后端
        print("空数据状态…")
        empty_dir = Path(tempfile.mkdtemp(prefix="aic-exp-empty-"))
        eport = free_port()
        eserver = start_server(empty_dir, eport)
        try:
            ebase = f"http://127.0.0.1:{eport}"
            if wait_health(ebase):
                page.eval(f"location.href = {js(ebase)}")
                time.sleep(2.0)
                page.wait_for("!!document.querySelector('.nav-item[data-page=expiry]')", 15)
                open_expiry(page)
                emptied = page.eval("(() => { const e = document.querySelector('#content .empty'); return e ? e.innerText : ''; })()")
                check("暂无积分到期记录" in emptied, "空数据：显示空状态说明", emptied.replace(chr(10), ' ')[:60])
                zeros = page.eval("document.querySelector('#content .exp-stat .stat-value')?.innerText || ''")
                check("0" in zeros, "空数据：概览卡为 0", zeros.replace(chr(10), ' '))
                nos = page.eval("document.querySelector('#content .ue-empty')?.innerText || ''")
                check("当前没有即将到期的积分" in nos, "空数据：倒计时卡提示", nos)
                shot(page, shots / "empty.png")
                page.eval(f"location.href = {js(base)}")
            else:
                bad("空数据后端启动")
        finally:
            eserver.kill()

        print(f"\n截图目录：{shots}")
    finally:
        try:
            cdp.Cdp(bport).call("Browser.close")
        except Exception:
            if browser:
                browser.kill()
        if page is not None:
            try:
                page.close()
            except Exception:
                pass
        server.kill()
        if mock_server is not None:
            try:
                mock_server.shutdown()
                mock_server.server_close()
            except Exception:
                pass
        shutil.rmtree(data, ignore_errors=True)
        shutil.rmtree(profile, ignore_errors=True)

    failed = [name for passed, name in RESULTS if not passed]
    print(f"\n{len(RESULTS)} 项：{len(RESULTS) - len(failed)} 通过 / {len(failed)} 失败")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
