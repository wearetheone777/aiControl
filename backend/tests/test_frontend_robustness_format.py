"""前端健壮性 · 条目二：脏值 / 空值显示兜底（2026-12-25）。

ui.js 的格式化函数（余额 / 积分 / 天数 / 百分比 / 时间戳）对 null / undefined / NaN / 空串 / 布尔 / 负数 /
超大数 / Infinity 不能露出 undefined / NaN / Infinity。用 node + vm 加载真实 ui.js / pages/*.js 调纯函数断言。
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
const fixture = JSON.parse(fs.readFileSync(process.env.FE_FIXTURE, 'utf8'));
const ctx = {
  console,
  setTimeout: () => 0, clearTimeout: () => 0, setInterval: () => 0, clearInterval: () => 0,
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  location: { reload() {} },
};
if (!process.env.FE_NODOC) {
  ctx.document = {
    querySelector: () => null, querySelectorAll: () => [], addEventListener() {},
    createElement: () => ({ style: {}, setAttribute() {}, appendChild() {}, querySelector: () => ({ addEventListener() {} }) }),
  };
}
ctx.window = ctx;
ctx.globalThis = ctx;
ctx.Icon = () => '';
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || 'ui.js').split(',')) {
  vm.runInContext(fs.readFileSync(path.join(dist, 'js', rel), 'utf8'), ctx, { filename: rel });
}
ctx.fixture = fixture;
const result = vm.runInContext(fs.readFileSync(process.env.FE_BODY, 'utf8'), ctx, { filename: 'body.js' });
process.stdout.write(JSON.stringify(result));'''


def run_node(tmp_path, load, body, fixture=None, *, no_doc=False):
    if NODE is None:
        pytest.skip("没装 node：前端函数是 JS，跑不了")
    fx = tmp_path / "fixture.json"
    fx.write_text(json.dumps(fixture or {}, ensure_ascii=False), encoding="utf-8")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_FIXTURE": str(fx),
           "FE_BODY": str(bodyf), "FE_LOAD": load, "FE_NODOC": "1" if no_doc else ""}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_formatters_never_leak_dirty_words(tmp_path):
    out = run_node(tmp_path, "ui.js,pages/expiry.js,pages/accounts.js", r"""
      (() => {
        const nums = [null, undefined, NaN, '', true, 0, -5, 1e400, 3.14159, '12.5'].map(v => fmtNum(v));
        const ints = [null, undefined, NaN, '', -3, 7, '8.9', Infinity].map(v => fmtInt(v));
        const pcts = [null, NaN, 0, 45.55, Infinity, '12'].map(v => fmtPct(v));
        return {
          dt: [fmtDT(null), fmtDT('bad-date'), fmtDT('2026-12-25T08:05:00'), fmtDT('')],
          nums, ints, pcts,
          rel: [expRel(NaN), expRel(undefined), expRel(-2), expRel(0), expRel(1), expRel(5)],
          rel2: [expDayRel(NaN), expDayRel(3)],
          streakBad: streakText({}),
          streakNan: streakText({streak_days: NaN, streak_source: 'local'}),
        };
      })()
    """, {})

    assert out["dt"] == ["—", "—", "2026-12-25 08:05", "—"], out["dt"]

    # 任何格式化结果都不能出现 dirty 词
    for group in ("nums", "ints", "pcts"):
        for v in out[group]:
            assert v not in ("undefined", "NaN", "Infinity"), f"{group} 露出了脏值：{v}"
            assert "Infinity" not in v and "NaN" not in v, f"{group} 露出了脏值：{v}"

    assert out["nums"][:5] == ["—", "—", "—", "—", "—"], out["nums"]
    assert out["nums"][5] == "0" and out["nums"][6] == "-5", out["nums"]
    assert out["nums"][7] == "—", out["nums"]        # 1e400 -> Infinity -> 占位符
    assert out["nums"][8] == "3.14", out["nums"]

    assert out["ints"][:4] == ["—", "—", "—", "—"], out["ints"]
    assert out["ints"][4] == "-3" and out["ints"][5] == "7" and out["ints"][6] == "8", out["ints"]
    assert out["ints"][7] == "—", out["ints"]

    assert out["pcts"] == ["—", "—", "0%", "45.6%", "—", "12%"], out["pcts"]

    assert out["rel"] == ["—", "—", "已过期 2 天", "今天到期", "明天到期", "还剩 5 天"], out["rel"]
    assert out["rel2"] == ["—", "3 天后"], out["rel2"]
    for s in (out["streakBad"], out["streakNan"]):
        assert "undefined" not in s and "NaN" not in s, s


def test_ui_formatters_are_present():
    ui = (DIST / "js" / "ui.js").read_text("utf-8")
    assert "function fmtNum(" in ui and "function fmtInt(" in ui and "function fmtPct(" in ui
    assert "Number.isNaN(d.getTime())" in ui, "fmtDT 要对 Invalid Date 兜底，别输出 NaN-NaN-NaN"
