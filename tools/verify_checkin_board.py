"""F132 每日签到状态面板冒烟：临时数据目录起后端 + headless Chrome，浏览器里走一遍新页面。

    python tools/verify_checkin_board.py                      # 合成数据（覆盖全部五态 + 未记录通道）
    python tools/verify_checkin_board.py --db-source C:\\...\\aicontrol.db --shots runs/checkin-board
                                                             # 用真实库的只读副本（不会改动原库）

检查：导航入口、8 张概览卡与接口一致、未成功高亮区（错误码 + 原文）、逐账号明细、细节展开、
状态 / 平台 / 通道筛选、搜索与空状态、排序、按平台 / 按状态分组、日期切换与无记录日期、
英文界面无残留中文、深色模式、窄屏不溢出、空数据状态；截图写到 --shots 目录。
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
from datetime import date, timedelta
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
    env = {**os.environ, "AICTRL_DATA_DIR": str(data_dir), "AICTRL_SEED": "0", "AICTRL_TZ": "Asia/Shanghai"}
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


def seed_synthetic(data_dir: Path, today: str) -> None:
    """合成数据：7 个账号覆盖 成功 / 已签 / 未成功（冷却 + 登录失效）/ 无活动 / 未参与，含未记录通道。"""
    db = sqlite3.connect(data_dir / "aicontrol.db", timeout=10)
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    accounts = [
        ("trae", "主号·成功", "active", "Work", json.dumps(["vip"], ensure_ascii=False)),
        ("qoder", "Qoder 国内版", "active", "", "[]"),
        ("workbuddy", "备用号", "active", "", "[]"),
        ("qwenwork", "千问办公", "disabled", "", "[]"),
        ("minimax", "没签上的号", "active", "", "[]"),
        ("doubao", "没跑签到", "active", "", "[]"),
        ("officeace", "OfficeAce", "active", "", "[]"),
    ]
    ids = []
    for platform, alias, status, group, tags in accounts:
        cur = db.execute(
            "INSERT INTO accounts (platform, alias, status, credential_ref, channel, group_name, tags, created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (platform, alias, status, "", "", group, tags, now))
        ids.append(cur.lastrowid)
    main, qoder, backup, qwen, mini, idle, office = ids
    recs = [
        (main, "ok", 400, 8820, 9220, 2, 1, "", "http",
         {"message": "签到成功 +400 积分", "streak_source": "reported", "channel": "http"},
         f"{today}T08:00:00", f"{today}T08:00:03"),
        (qoder, "cooldown", 0, 1100, 1100, 0, 5, "not_delivered", "http",
         {"message": "活动列表里还没有可领取的 Credits（可能尚未下发），稍后再试", "retry_after": 3600, "failed": []},
         f"{today}T08:00:10", f"{today}T08:50:00"),
        (backup, "already", 0, 500, 500, 9, 2, "", "",
         {"message": "今日已签到", "channel": "browser", "streak_source": "local"},
         f"{today}T08:01:00", f"{today}T08:01:05"),
        (qwen, "inactive", 0, 10, 10, 0, 1, "", "",
         {"message": "千问办公（QwenWork）的积分按套餐发放，没有每日签到接口"},
         f"{today}T08:02:00", f"{today}T08:02:02"),
        (mini, "failed", 0, 30, 30, 0, 3, "expired", "http",
         {"message": "登录失效", "failed": ["登录失效"]},
         f"{today}T08:03:00", f"{today}T08:03:04"),
        (office, "unsupported", 0, 330, 330, 0, 2, "", "",
         {"message": "OfficeAce 没有每日签到，只有订阅积分（只读）"},
         f"{today}T08:04:00", f"{today}T08:04:02"),
    ]
    for acc, result, gained, before, after, streak, attempts, code, channel, detail, started, finished in recs:
        db.execute(
            "INSERT INTO checkin_records (account_id, checkin_date, result, gained_points, points_before, "
            "points_after, streak_days, detail_json, started_at, finished_at, attempts, code, channel) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (acc, today, result, gained, before, after, streak, json.dumps(detail, ensure_ascii=False),
             started, finished, attempts, code, channel))
    db.execute("INSERT INTO point_ledgers (account_id, ts, change, balance_after, reason, ref_id, note) "
               "VALUES (?,?,?,?,?,?,?)", (main, f"{today}T08:00:03", 400, 9220, "signin", "synth:1", ""))
    db.execute("INSERT INTO point_ledgers (account_id, ts, change, balance_after, reason, ref_id, note) "
               "VALUES (?,?,?,?,?,?,?)", (backup, f"{today}T08:01:05", -10, 490, "adjust", "synth:2", ""))
    db.commit()
    db.close()


def shot(page, path: Path, full: bool = True) -> None:
    if full:
        h = page.eval("Math.min(5200, Math.max(900, document.documentElement.scrollHeight))")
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
  const psub = document.getElementById('page-sub');
  return { texts: out.slice(0, 20), attrs: attrs.slice(0, 20),
           title: document.getElementById('page-title')?.textContent || '',
           sub: psub ? psub.textContent : '' };
})()
"""

WAIT_READY = "!!document.querySelector('#content .ck-stats') && !document.querySelector('#content .skeleton')"


def open_checkins(page, english: bool = False) -> None:
    page.eval("document.querySelector('.nav-item[data-page=checkins]')?.click()")
    if english:
        page.wait_for(WAIT_READY, 15)
    else:
        page.wait_for("document.querySelector('#page-title')?.textContent === '每日签到' && " + WAIT_READY, 15)
    time.sleep(0.3)


def num(n) -> str:
    return f"{int(n or 0):,}"


def signed(n) -> str:
    n = int(n or 0)
    return f"+{num(n)}" if n > 0 else (num(n) if n < 0 else "±0")


def hay_of(x: dict) -> str:
    uname = x.get("username") or ""
    parts = [uname, ("@" + uname) if uname else "", x.get("alias"),
             x.get("platform"), x.get("platform_name"), "#" + str(x.get("account_id")),
             x.get("result"), x.get("code"), x.get("message"), " ".join(x.get("failed") or []),
             x.get("group_name"), " ".join(x.get("tags") or []), x.get("channel") or ""]
    return " ".join(str(p or "") for p in parts).lower()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db-source", default="", help="真实库路径：只读复制一份数据来跑")
    ap.add_argument("--shots", default="", help="截图输出目录（默认临时目录）")
    args = ap.parse_args()

    exe = find_browser()
    if not exe:
        print("没找到 Chrome / Edge")
        return 2
    shots = Path(args.shots) if args.shots else Path(tempfile.mkdtemp(prefix="aic-ck-shots-"))
    shots.mkdir(parents=True, exist_ok=True)

    data = Path(tempfile.mkdtemp(prefix="aic-ck-"))
    if args.db_source:
        copy_db(Path(args.db_source), data)
        mode = "真实库副本"
    else:
        mode = "合成数据"
    port = free_port()
    server = start_server(data, port)
    base = f"http://127.0.0.1:{port}"
    profile = Path(tempfile.mkdtemp(prefix="aic-ck-browser-"))
    bport = free_port()
    browser = None
    page = None
    try:
        if not wait_health(base):
            print("后端没起来")
            return 2
        if not args.db_source:
            today = get_json(base, "/api/checkins/daily")["today"]
            seed_synthetic(data, today)
        board = get_json(base, "/api/checkins/daily")
        s = board["summary"]
        items = board["items"]
        total = s["accounts_total"]
        print(f"数据：{mode} · {board['date']} · 账号 {total} · 成功 {s['success']} / 已签 {s['already']} / "
              f"未成功 {s['failed']} / 无活动 {s['no_activity']} / 未参与 {s['not_run']} · 得分 {s['gained_points']}")
        if total == 0:
            print("数据为空，无法做页面验证")
            return 2

        browser = subprocess.Popen(
            [exe, "--headless=new", f"--remote-debugging-port={bport}", f"--user-data-dir={profile}",
             "--no-first-run", "--no-default-browser-check", "--disable-gpu", base],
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
        page.wait_for("!!document.querySelector('.nav-item[data-page=checkins]')", 15)

        # 1) 导航入口与页面标题
        nav_text = page.eval("document.querySelector('.nav-item[data-page=checkins] .nav-text')?.textContent || ''")
        check(nav_text == "每日签到", "导航里有「每日签到」入口", nav_text)
        open_checkins(page)
        check(bool(page.eval(WAIT_READY)), "页面主体渲染完成（无骨架屏残留）")
        sub = page.eval("document.getElementById('page-sub')?.textContent || ''")
        check("签到状态" in sub, "页面副标题说明信息范围", sub)

        # 2) 概览卡：8 张，与接口一致
        stats_n = page.eval("document.querySelectorAll('#content .ck-stat').length")
        check(stats_n == 8, "8 张概览卡", f"实际 {stats_n}")
        vals = page.eval("[...document.querySelectorAll('#content .ck-stat .stat-value')].map(x => x.innerText.trim())")
        want = [num(total), num(s["success"]), num(s["already"]), num(s["failed"]),
                num(s["no_activity"]), num(s["not_run"]), signed(s["gained_points"]), signed(s["ledger_points"])]
        check(vals == want, "概览卡数值与接口口径一致", f"{vals} vs {want}")
        first_sub = page.eval("document.querySelector('#content .ck-stat .stat-sub')?.innerText || ''")
        check(f"参与 {num(s['participated'])} 个账号" in first_sub, "覆盖账号卡显示参与数", first_sub)

        # 3) 未成功高亮区块（错误码 + 原文）
        bad_items = [x for x in items if x["state"] == "failed"]
        has_bad = page.eval("!!document.querySelector('#content .ck-alert-bad')")
        check(has_bad == bool(bad_items), "未成功高亮区按接口有 / 无显示")
        if bad_items:
            n_bad = page.eval("document.querySelectorAll('#content .ck-alert-item').length")
            check(n_bad == len(bad_items), "高亮区列出全部未成功账号", f"{n_bad} vs {len(bad_items)}")
            alert_text = page.eval("document.querySelector('#content .ck-alert-bad')?.innerText || ''")
            codes = [x["code"] for x in bad_items if x["code"]]
            check(all(c in alert_text for c in codes), "高亮区显示错误码", ", ".join(codes))
            msgs = [x["message"] for x in bad_items if x["message"]]
            check(all(m[:24] in alert_text for m in msgs), "高亮区显示失败原因原文")
            check("只看未成功" in alert_text, "高亮区有「只看未成功」入口")
        else:
            ok_txt = page.eval("document.querySelector('#content .ck-alert-ok')?.innerText || ''")
            check("当天没有未成功账号" in ok_txt, "无未成功时显示正常提示", ok_txt[:40])

        # 4) 逐账号明细：数量与关键字段
        rows_n = page.eval("document.querySelectorAll('#content .ck-row').length")
        check(rows_n == total, "逐账号明细行数 = 接口账号数", f"页面 {rows_n} / 接口 {total}")

        def row_text(account_id):
            return page.eval(f"document.querySelector('#content .ck-row[data-account=\"{account_id}\"]')?.innerText || ''")

        succ = [x for x in items if x["state"] == "success"]
        if succ:
            x = succ[0]
            txt = row_text(x["account_id"])
            check(x["alias"] in txt and x["platform_name"] in txt and f"#{x['account_id']}" in txt,
                  "成功行显示账号名 / 平台 / id", txt.replace("\n", " ")[:80])
            want_gain = f"+{num(x['gained_points'])}"
            check((want_gain in txt) if x["gained_points"] else True, "成功行显示本次得分", want_gain)
            check(num(x["points_before"]) in txt and num(x["points_after"]) in txt, "成功行显示积分变化",
                  f"{num(x['points_before'])} → {num(x['points_after'])}")
            if x["channel"]:
                check("HTTP 接口" in txt or "浏览器" in txt or "客户端" in txt or "界面点击" in txt,
                      "成功行显示通道", x["channel"])
            streak_word = "本机统计" if x["streak_source"] == "local" else "平台上报"
            check(f"{num(x['streak_days'])} 天" in txt and streak_word in txt,
                  "成功行显示连签天数与来源", f"{x['streak_days']} 天 · {streak_word}")
            check(f"× {x['attempts']}" in txt, "成功行显示尝试次数", f"× {x['attempts']}")

        if bad_items:
            x = bad_items[0]
            txt = row_text(x["account_id"])
            check("未成功" in txt and (x["code"] in txt if x["code"] else True),
                  "未成功行有状态标签与错误码", f"{x['result']} / {x['code']}")
            check(x["message"][:24] in txt, "未成功行显示失败原因原文", x["message"][:30])
            if x.get("retry_at"):
                check("下次重试" in txt, "未成功行显示下次重试时间")

        no_chan = [x for x in items if x["has_record"] and not x["channel"]]
        if no_chan:
            txt = row_text(no_chan[0]["account_id"])
            check("未记录" in txt, "老记录通道为空显示「未记录」")

        not_run = [x for x in items if x["state"] == "not_run"]
        if not_run:
            txt = row_text(not_run[0]["account_id"])
            check("未参与" in txt and "当天没有签到记录" in txt, "未参与行显示状态与说明")

        # 4b) 账号昵称 / 用户名：接口每条都带 username，行标题显著显示；取不到标「用户名未获取」
        named = [x for x in items if x.get("username")]
        check(all("username" in x for x in items), "接口每条记录都带 username 字段")
        if named:
            x = named[0]
            txt = row_text(x["account_id"])
            check(x["username"] in txt, "行标题显示账号昵称 / 用户名", x["username"])
            if x["alias"] and x["alias"] != x["username"]:
                check(x["alias"] in txt and "别名" in txt, "昵称与别名不同时同时显示别名", x["alias"])
            if bad_items and any(b.get("username") for b in bad_items):
                b = next(b for b in bad_items if b.get("username"))
                alert_txt = page.eval("document.querySelector('#content .ck-alert-bad')?.innerText || ''")
                check(b["username"] in alert_txt, "未成功高亮区也显示账号昵称", b["username"])
        else:
            unnamed = [x for x in items if not x.get("username")]
            if unnamed:
                check("用户名未获取" in row_text(unnamed[0]["account_id"]), "取不到昵称时显示「用户名未获取」")

        # 5) 展开诊断细节
        if any(x["has_record"] for x in items):
            det = page.eval("""(() => {
              const row = document.querySelector('#content .ck-row .ck-detail');
              if (!row) return null;
              row.querySelector('summary').click();
              const json = row.querySelector('.ck-json')?.innerText || '';
              return { open: row.open, json, summary: row.querySelector('summary')?.innerText || '' };
            })()""")
            check(bool(det) and det["open"] and '"message"' in det["json"],
                  "诊断细节可展开（含 detail_json 原文）", (det or {}).get("summary", ""))
            shot(page, shots / "zh-expanded.png")

        # 6) 状态筛选 + 重置
        page.eval("document.querySelector('#content [data-ck-act=state][data-arg=failed]').click()")
        time.sleep(0.4)
        page.wait_for(WAIT_READY, 10)
        f_rows = page.eval("document.querySelectorAll('#content .ck-row').length")
        check(f_rows == s["failed"], "状态筛选：未成功", f"页面 {f_rows} / 接口 {s['failed']}")
        if s["failed"]:
            shot(page, shots / "zh-failed-filter.png")
        page.eval("document.querySelector('#content [data-ck-act=state][data-arg=all]').click()")
        page.wait_for("document.querySelectorAll('#content .ck-row').length === " + str(total), 10)
        ok("状态筛选切回全部恢复行数")

        # 7) 平台筛选 + 重置
        platforms = []
        for x in items:
            if x["platform"] not in platforms:
                platforms.append(x["platform"])
        if platforms:
            pk = platforms[0]
            expect = len([x for x in items if x["platform"] == pk])
            page.eval("(() => { const s = document.querySelector('#content [data-ck-change=platform]'); s.value = "
                      + js(pk) + "; s.dispatchEvent(new Event('change', {bubbles:true})); })()")
            time.sleep(0.4)
            page.wait_for("document.querySelectorAll('#content .ck-row').length === " + str(expect), 10)
            ok("平台筛选", f"{pk}: {expect} 个账号")
            page.eval("document.querySelector('#content [data-ck-act=reset]')?.click()")
            page.wait_for("document.querySelectorAll('#content .ck-row').length === " + str(total), 10)
            ok("重置筛选恢复全部行")

        # 8) 通道筛选（优先测未记录）
        chan_key, chan_expect = "", 0
        if no_chan:
            chan_key, chan_expect = "__none", len(no_chan)
        else:
            chans = []
            for x in items:
                if x["has_record"] and x["channel"] and x["channel"] not in chans:
                    chans.append(x["channel"])
            if chans:
                chan_key = chans[0]
                chan_expect = len([x for x in items if x["has_record"] and x["channel"] == chan_key])
        if chan_key:
            page.eval("(() => { const s = document.querySelector('#content [data-ck-change=channel]'); s.value = "
                      + js(chan_key) + "; s.dispatchEvent(new Event('change', {bubbles:true})); })()")
            time.sleep(0.4)
            page.wait_for("document.querySelectorAll('#content .ck-row').length === " + str(chan_expect), 10)
            ok("通道筛选", f"{chan_key}: {chan_expect} 个账号")
            page.eval("document.querySelector('#content [data-ck-act=reset]')?.click()")
            page.wait_for("document.querySelectorAll('#content .ck-row').length === " + str(total), 10)

        # 9) 搜索命中 + 空状态 + 重置
        pick = succ[0] if succ else items[0]
        q = "#" + str(pick["account_id"])
        expect_q = len([x for x in items if q.lower() in hay_of(x)])
        page.eval("(() => { const el = document.getElementById('ck-search'); el.value = " + js(q)
                  + "; el.dispatchEvent(new Event('input', {bubbles:true})); })()")
        time.sleep(0.7)
        page.wait_for(WAIT_READY, 10)
        q_rows = page.eval("document.querySelectorAll('#content .ck-row').length")
        check(q_rows == expect_q, "搜索账号 ID 命中", f"页面 {q_rows} / 预期 {expect_q}")
        if named:
            q = named[0]["username"]
            expect_u = len([x for x in items if q.lower() in hay_of(x)])
            page.eval("(() => { const el = document.getElementById('ck-search'); el.value = " + js(q)
                      + "; el.dispatchEvent(new Event('input', {bubbles:true})); })()")
            time.sleep(0.7)
            page.wait_for(WAIT_READY, 10)
            u_rows = page.eval("document.querySelectorAll('#content .ck-row').length")
            check(u_rows == expect_u, "搜索账号昵称命中", f"{q}: 页面 {u_rows} / 预期 {expect_u}")
        page.eval("(() => { const el = document.getElementById('ck-search'); el.value = 'zzz-no-such-account'; "
                  "el.dispatchEvent(new Event('input', {bubbles:true})); })()")
        page.wait_for("(() => { const e = document.querySelector('#content .empty'); return !!e && e.innerText.includes('没有符合筛选条件'); })()", 10)
        ok("搜索无结果时显示空状态")
        page.eval("document.querySelector('#content [data-ck-act=reset]').click()")
        page.wait_for("document.querySelectorAll('#content .ck-row').length === " + str(total), 10)
        ok("搜索重置后恢复全部行")

        # 10) 排序：按签到得分
        max_gain = max((x["gained_points"] or 0) for x in items)
        top_ids = [x["account_id"] for x in items if (x["gained_points"] or 0) == max_gain]
        page.eval("(() => { const s = document.querySelector('#content select[data-ck-change=sort]'); s.value = 'points'; "
                  "s.dispatchEvent(new Event('change', {bubbles:true})); })()")
        time.sleep(0.4)
        page.wait_for(WAIT_READY, 10)
        first_id = page.eval("Number(document.querySelector('#content .ck-row')?.dataset.account || 0)")
        check(first_id in top_ids, "排序：按签到得分（最高分置顶）", f"#{first_id} / {top_ids}")
        page.eval("(() => { const s = document.querySelector('#content select[data-ck-change=sort]'); s.value = 'problem'; "
                  "s.dispatchEvent(new Event('change', {bubbles:true})); })()")
        time.sleep(0.4)
        page.wait_for(WAIT_READY, 10)

        # 11) 分组：按平台 / 按状态
        pf_set = {x["platform"] for x in items}
        page.eval("document.querySelector('#content [data-ck-act=group][data-arg=platform]').click()")
        page.wait_for("document.querySelectorAll('#content .ck-group').length > 0", 10)
        groups = page.eval("document.querySelectorAll('#content .ck-group').length")
        check(groups == len(pf_set), "按平台分组：分组数 = 平台数", f"页面 {groups} / 预期 {len(pf_set)}")
        if any(x["state"] == "failed" for x in items):
            shot(page, shots / "zh-group-platform.png")
        page.eval("document.querySelector('#content [data-ck-act=group][data-arg=state]').click()")
        time.sleep(0.4)
        page.wait_for("document.querySelectorAll('#content .ck-group').length > 0", 10)
        state_set = {x["state"] for x in items}
        sgroups = page.eval("document.querySelectorAll('#content .ck-group').length")
        check(sgroups == len(state_set), "按状态分组：分组数 = 状态数", f"页面 {sgroups} / 预期 {len(state_set)}")
        page.eval("document.querySelector('#content [data-ck-act=group][data-arg=list]').click()")
        page.wait_for("document.querySelectorAll('#content .ck-row').length === " + str(total), 10)
        ok("切回列表视图")

        # 12) 日期切换：前一天、无记录日期、回到今天
        today = board["today"]
        yday = (date.fromisoformat(today) - timedelta(days=1)).isoformat()
        page.eval("document.querySelector('#content [data-ck-act=prev]').click()")
        time.sleep(0.5)
        page.wait_for("document.getElementById('ck-date')?.value === " + js(yday) + " && " + WAIT_READY, 10)
        yboard = get_json(base, "/api/checkins/daily?date=" + yday)
        if yboard["summary"]["participated"] > 0:
            y_rows = page.eval("document.querySelectorAll('#content .ck-row').length")
            check(y_rows == yboard["summary"]["accounts_total"], "前一天：行数与接口一致",
                  f"{y_rows} vs {yboard['summary']['accounts_total']}")
        else:
            empty_txt = page.eval("document.querySelector('#content .empty')?.innerText || ''")
            check("这一天没有签到记录" in empty_txt, "前一天无记录：显示空状态", empty_txt.replace("\n", " "))
        page.eval("(() => { const el = document.getElementById('ck-date'); el.value = '2000-01-01'; "
                  "el.dispatchEvent(new Event('change', {bubbles:true})); })()")
        page.wait_for("(() => { const e = document.querySelector('#content .empty'); return !!e && e.innerText.includes('这一天没有签到记录'); })()", 10)
        ok("无记录日期显示空状态")
        nr = page.eval("document.querySelectorAll('#content .ck-stat .stat-value')[5]?.innerText.trim() || ''")
        check(nr == num(total), "无记录日期：未签到数 = 账号数", f"{nr} vs {num(total)}")
        page.eval("document.querySelector('#content [data-ck-act=today]').click()")
        time.sleep(0.5)
        page.wait_for("document.getElementById('ck-date')?.value === " + js(today) + " && " + WAIT_READY, 10)
        ok("回到今天恢复当天数据")
        shot(page, shots / "zh-overview.png")

        # 13) 英文界面：除用户数据（data-i18n-skip）外无残留中文
        page.eval("localStorage.setItem('aic_lang','en'); location.reload()")
        time.sleep(1.5)
        page.wait_for("!!document.querySelector('.nav-item[data-page=checkins]')", 15)
        open_checkins(page, english=True)
        off = page.eval(OFFENDER_JS)
        check(not off["texts"] and not off["attrs"], "英文界面无残留中文（用户数据除外）",
              f"texts={off['texts'][:8]} attrs={off['attrs'][:4]}")
        check(off["title"] == "Daily check-in", "英文页面标题", off["title"])
        check(not any("\u4e00" <= ch <= "\u9fff" for ch in off["sub"]), "英文副标题", off["sub"])
        shot(page, shots / "en-overview.png")

        # 14) 深色模式
        page.eval("localStorage.setItem('aic_lang','zh'); localStorage.setItem('aic_theme','dark'); location.reload()")
        time.sleep(1.5)
        page.wait_for("!!document.querySelector('.nav-item[data-page=checkins]')", 15)
        open_checkins(page)
        shot(page, shots / "dark-overview.png")
        page.eval("localStorage.setItem('aic_theme','light'); location.reload()")
        time.sleep(1.2)
        page.wait_for("!!document.querySelector('.nav-item[data-page=checkins]')", 15)
        open_checkins(page)

        # 15) 窄屏 420px 不横向溢出
        page.viewport(420, 900)
        time.sleep(0.6)
        overflow = page.eval("document.documentElement.scrollWidth - window.innerWidth")
        check(overflow <= 1, "窄屏（420px）不横向溢出", f"超出 {overflow}px")
        shot(page, shots / "narrow-420.png", full=False)
        page.viewport(1280, 900)

        # 16) 空数据状态：另起一个空数据目录的后端
        print("空数据状态…")
        empty_dir = Path(tempfile.mkdtemp(prefix="aic-ck-empty-"))
        eport = free_port()
        eserver = start_server(empty_dir, eport)
        try:
            ebase = f"http://127.0.0.1:{eport}"
            if wait_health(ebase):
                page.eval(f"location.href = {js(ebase)}")
                time.sleep(2.0)
                page.wait_for("!!document.querySelector('.nav-item[data-page=checkins]')", 15)
                open_checkins(page)
                emptied = page.eval("(() => { const e = document.querySelector('#content .empty'); return e ? e.innerText : ''; })()")
                check("还没有账号" in emptied, "空数据：显示空状态说明", emptied.replace("\n", " ")[:60])
                zeros = page.eval("[...document.querySelectorAll('#content .ck-stat .stat-value')].map(x => x.innerText.trim())")
                check(zeros[0] == "0" and zeros[6] == "±0", "空数据：概览卡为 0", str(zeros))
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
        shutil.rmtree(data, ignore_errors=True)
        shutil.rmtree(profile, ignore_errors=True)

    failed = [name for passed, name in RESULTS if not passed]
    print(f"\n{len(RESULTS)} 项：{len(RESULTS) - len(failed)} 通过 / {len(failed)} 失败")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
