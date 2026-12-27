"""前端时间与未知值口径（2026-12-28）。

把「时间怎么显示」收成一个函数：ui.js 的 fmtRel（相对时间）与 parseDateMs（秒/毫秒时间戳）、
relText（词条 + 未知 code 兜底）。这里钉住七类行为，并留一条「破坏必红」的反向验证：
把相对时间的阈值写错（1 小时内也算「今天」），第一条用例必须随之变红。

用户看到过的真实问题：账号页「最后成功鉴权」在天数舍入成 0 时显示「0 天前」；
秒级时间戳被当成毫秒解析，直接显示「—」；本地 toLocaleString 把「没取到」写成 0。
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
NODE = shutil.which("node")

_LOADER = r'''const fs = require('fs');
const path = require('path');
const vm = require('vm');
const dist = process.env.FE_DIST;
const ctx = {
  console,
  setTimeout: () => 0, clearTimeout: () => 0, setInterval: () => 0, clearInterval: () => 0,
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  location: { reload() {} },
};
ctx.window = ctx;
ctx.globalThis = ctx;
ctx.Icon = () => '';
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || 'ui.js').split(',')) {
  const file = path.join(dist, 'js', rel);
  vm.runInContext(fs.readFileSync(file, 'utf8'), ctx, { filename: rel });
}
const body = fs.readFileSync(process.env.FE_BODY, 'utf8');
process.stdout.write(JSON.stringify(vm.runInContext(body, ctx, { filename: 'body.js' })));'''


def run_node(tmp_path, body, load="ui.js", dist=None):
    if NODE is None:
        pytest.skip("没装 node：前端函数是 JS，跑不了")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(dist or DIST), "FE_BODY": str(bodyf), "FE_LOAD": load}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True,
                         encoding="utf-8", timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


# 固定「现在」，让边界判断与跑测试的机器时钟无关（本机时区，构造本地时间）
NOW_JS = "const NOW = new Date(2026, 11, 28, 15, 0, 0).getTime();"


def test_zero_seconds_ago_is_just_now(tmp_path):
    """① 0 秒前 → 「刚刚」；绝不能是「0 天前」「0 分钟前」"""
    out = run_node(tmp_path, "(() => {" + NOW_JS + r"""
      return {
        zero: fmtRel(NOW, { now: NOW }),
        oneSec: fmtRel(NOW - 1000, { now: NOW }),
        fiftyNine: fmtRel(NOW - 59000, { now: NOW }),
      };
    })()""")
    assert out["zero"] == "刚刚", out
    assert out["oneSec"] == "刚刚", out
    assert out["fiftyNine"] == "刚刚", out
    for v in out.values():
        assert "0 天前" not in v and "0 分钟前" not in v and "0 小时前" not in v, v


def test_25_hours_ago_is_yesterday_with_clock(tmp_path):
    """② 25 小时前 → 「昨天 HH:mm」（按本机时区的日历日切天，不按整数 24 小时）"""
    out = run_node(tmp_path, "(() => {" + NOW_JS + r"""
      const ts = NOW - 25 * 3600 * 1000;             // 2026-12-27 14:00（本地）
      return { v: fmtRel(ts, { now: NOW }), dt: fmtDT(ts) };
    })()""")
    assert out["dt"] == "2026-12-27 14:00", out       # 前提：构造出来的确实是昨天 14:00
    assert out["v"] == "昨天 14:00", out


def test_three_days_ago_is_days_ago(tmp_path):
    """③ 3 天前 → 「3 天前」"""
    out = run_node(tmp_path, "(() => {" + NOW_JS + r"""
      return { v: fmtRel(NOW - 3 * 86400 * 1000, { now: NOW }) };
    })()""")
    assert out["v"] == "3 天前", out


def test_second_and_millisecond_epoch_parse_the_same(tmp_path):
    """④ 秒级与毫秒级时间戳都解析正确（后端有的接口给秒，前端以前一律当毫秒）"""
    out = run_node(tmp_path, r"""
      (() => {
        const sec = 1766900000;                  // 2025-12-28T05:33:20Z 量级
        const ms = sec * 1000;
        return {
          a: parseDateMs(sec),
          b: parseDateMs(ms),
          c: parseDateMs(String(sec)),
          dtSec: fmtDT(sec),
          dtMs: fmtDT(ms),
          dtStr: fmtDT(String(ms)),
          iso: toSafeISOString(sec),
        };
      })()
    """)
    assert out["a"] == 1766900000 * 1000, out
    assert out["b"] == 1766900000 * 1000, out
    assert out["c"] == 1766900000 * 1000, out
    assert out["dtSec"] == out["dtMs"] == out["dtStr"], out
    assert out["iso"] == "2025-12-28T05:33:20.000Z", out
    # 秒级也不能被当成毫秒算成 1970/2026 之类的错年份
    assert out["dtSec"].startswith("202"), out


def test_unknown_values_show_unknown_not_zero(tmp_path):
    """⑤ 值未知 → 「未知」，且结果里不带 0 / NaN / 空串"""
    out = run_node(tmp_path, r"""
      (() => {
        const bad = [null, undefined, '', 'not-a-date', NaN, 0, -1, false, true, [], {}, Infinity];
        return {
          rel: bad.map(v => fmtRel(v)),
          explicit: fmtRel(null, { placeholder: '—' }),
        };
      })()
    """)
    for v in out["rel"]:
        assert v == "未知", f"未知值应显示「未知」，实际 {v!r}"
    assert out["explicit"] == "—", out          # 需要时仍可显式指定占位符
    assert "0" not in "".join(out["rel"]), out


def test_unknown_i18n_code_falls_back(tmp_path):
    """⑥ 未知 i18n code → 兜底文案（不把 code 丢给用户，也不返回空串）"""
    out = run_node(tmp_path, r"""
      (() => ({
        text: I18N.text('no_such_code'),
        code: aicCodeText('no_such_code'),
        rel: relText('no_such_code'),
        justNow: aicText('rel_just_now'),
      }))()
    """, load="i18n.js,ui.js")
    assert out["text"] == "", out               # i18n 对未知 code 自身返回空串（既有约定）
    assert out["code"] == "未知状态", out        # 状态码兜底
    assert out["rel"] == "未知", out             # 时间词条兜底，绝不留空
    assert out["justNow"] == "刚刚", out          # 已登记词条能取到


def test_dirty_values_never_throw_or_leak_nan(tmp_path):
    """⑦ 脏值不抛错、不显示 NaN / Invalid Date / Infinity / undefined / null"""
    out = run_node(tmp_path, r"""
      (() => {
        const bad = [undefined, null, '', '   ', NaN, Infinity, -Infinity, true, false,
                     [], {}, 'abc', '2026-13-45', 0, -1, 1e400, '2026-12-28 25:99'];
        const res = [];
        for (const v of bad) {
          try {
            res.push(fmtRel(v), fmtDT(v), fmtDate(v), fmtRel(v, { now: NaN }));
          } catch (e) {
            res.push('THROW:' + e.message);
          }
        }
        return res;
      })()
    """)
    for v in out:
        assert not v.startswith("THROW:"), v
        for word in ("NaN", "Invalid", "Infinity", "undefined", "null"):
            assert word not in v, f"脏值露出了 {word}：{v!r}"


def test_threshold_table(tmp_path):
    """相对时间判定表本身：每一档的边界都要说得出话"""
    out = run_node(tmp_path, "(() => {" + NOW_JS + r"""
      const at = ms => fmtRel(NOW - ms, { now: NOW });
      return {
        s59: at(59 * 1000), m1: at(60 * 1000), m59: at(59 * 60 * 1000),
        h1: at(60 * 60 * 1000), h5: at(5 * 3600 * 1000), h6: at(6 * 3600 * 1000),
        d1: at(10 * 3600 * 1000), d2: at(30 * 86400 * 1000), d3: at(31 * 86400 * 1000),
      };
    })()""")
    assert out["s59"] == "刚刚", out
    assert out["m1"] == "1 分钟前", out
    assert out["m59"] == "59 分钟前", out
    assert out["h1"] == "1 小时前", out
    assert out["h5"] == "5 小时前", out
    assert out["h6"] == "今天 09:00", out        # 6 小时是「N 小时前」与时钟的分界
    assert out["d1"] == "今天 05:00", out
    assert out["d2"] == "30 天前", out
    assert out["d3"] == "2026-11-27", out         # 30 天以前直接给日期


def test_last_auth_never_says_zero_days_ago(tmp_path):
    """真实 bug 回归：账号页「最后成功鉴权」不能在刚鉴权过时写「0 天前」"""
    out = run_node(tmp_path, "(() => {" + NOW_JS + r"""
      const cw = { account_id: 1, last_auth_ok_at: new Date(NOW - 3 * 3600 * 1000).toISOString(),
                   days_since_auth_ok: 0, days_since_auth_ok_anchor: 'auth_ok' };
      const iso = new Date(NOW - 3 * 3600 * 1000).toISOString();
      return {
        html: credLastAuthHtml(cw),
        nanDays: credLastAuthHtml({ account_id: 1, last_auth_ok_at: iso, days_since_auth_ok: NaN }),
        none: credLastAuthHtml(null),
      };
    })()""", load="i18n.js,labels.js,ui.js,pages/accounts.js")
    assert "0 天前" not in out["html"], out
    assert "今天 12:00" in out["html"], out
    assert "NaN" not in out["nanDays"], out
    assert "0" not in out["none"], out
    assert out["none"] == "未知", out


def test_mutation_wrong_threshold_turns_red(tmp_path):
    """反向验证：把「1 分钟内」的阈值写错（1 小时内也算「今天」）→ 第①条用例必然变红。

    这里真的把 ui.js 复制一份改坏再跑，证明那几条断言不是摆设。
    """
    mutated = tmp_path / "dist"
    shutil.copytree(DIST, mutated)
    ui = mutated / "js" / "ui.js"
    src = ui.read_text("utf-8")
    old = "if (diff < REL_MIN_MS) return relText('rel_just_now');"
    assert old in src, "找不到 fmtRel 的「刚刚」分支，改坏的位置变了——请同步更新这条反向用例"
    ui.write_text(src.replace(old, "if (diff < REL_HOUR_MS) return relText('rel_today_at', { at: hm });"),
                  encoding="utf-8")

    out = run_node(tmp_path, "(() => {" + NOW_JS + r"""
      return { v: fmtRel(NOW, { now: NOW }) };
    })()""", dist=mutated)
    assert out["v"] != "刚刚", "阈值改坏了「0 秒前」还显示「刚刚」——说明用例没咬住实现"
    assert out["v"].startswith("今天 "), out
