"""前端健壮性 · 条目三：i18n 缺失与回退（2026-12-25）。

核对 F165 新增英文条目可用（t() 能翻）；正则词条 ^累计打卡 (\\d+) 天$ / ^本机连续打卡 (\\d+) 天$ 整段锚定，
不误替换普通文案；字典缺条目时 t() 原样返回中文（中英混排属可接受回退）。死条目方向由既有 test_i18n.py 覆盖。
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
DICT_FILE = DIST / "js" / "i18n-en.js"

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
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || 'ui.js').split(',')) {
  vm.runInContext(fs.readFileSync(path.join(dist, 'js', rel), 'utf8'), ctx, { filename: rel });
}
const result = vm.runInContext(fs.readFileSync(process.env.FE_BODY, 'utf8'), ctx, { filename: 'body.js' });
process.stdout.write(JSON.stringify(result));'''


def run_node(tmp_path, load, body):
    if NODE is None:
        pytest.skip("没装 node：前端函数是 JS，跑不了")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_LOAD": load, "FE_BODY": str(bodyf)}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


F165 = {
    "当日到期额度": "Expiring today",
    "余额口径": "Balance breakdown",
    "平台累计": "Platform total",
    "平台客户端": "Platform client",
    "平台客户端领取": "Claimed via platform client",
    "平台客户端回读已到账": "Already credited (read back from platform client)",
    "HTTP 每日积分发放": "HTTP daily points grant",
    "平台已到账": "Already credited by platform",
    "HTTP 领取失败": "HTTP claim failed",
    "这次签到 / 每日积分的来源": "Source of this check-in / daily points",
    "已从浏览器登录态导入": "Imported from browser session",
    "平台累计打卡天数": "Platform cumulative check-in days",
    "平台侧累计打卡天数": "Platform cumulative check-in days",
}


def test_f165_entries_translate_and_regex_boundaries(tmp_path):
    body = """
      (() => {
        const D = window.AIC_I18N_EN;
        const { t } = window.AIC_I18N_CORE;
        const keys = %s;
        const tr = {}; for (const k of keys) tr[k] = t(k);
        return {
          hasAll: keys.every(k => Object.prototype.hasOwnProperty.call(D.exact, k)),
          tr,
          p1: [t('累计打卡 7 天'), t('累计打卡 7 天（社区日历）'), t('我累计打卡 7 天')],
          p2: [t('本机连续打卡 2 天'), t('本机连续打卡 2 天了')],
          patterns: D.pattern.map(p => p[0]),
          bad: [t('完全没登记的中文XYZ'), t(''), t('Plain English')],
        };
      })()
    """ % json.dumps(list(F165), ensure_ascii=False)
    out = run_node(tmp_path, "i18n-en.js,i18n.js", body)

    assert out["hasAll"], "F165 这些条目有中文键在字典里缺了"
    for k, v in F165.items():
        assert out["tr"][k] == v, f"{k} 翻译不对：{out['tr'][k]!r} != {v!r}"

    # 正则整段锚定：正常文案翻译，带前后缀 / 括号的不误伤
    assert out["p1"] == ["7 total check-ins", "累计打卡 7 天（社区日历）", "我累计打卡 7 天"], out["p1"]
    assert out["p2"] == ["2-day local streak", "本机连续打卡 2 天了"], out["p2"]

    # 每条正则都要以 ^ 开头 $ 结尾（整段匹配，不做子串替换）
    for src in out["patterns"]:
        assert src.startswith("^") and src.endswith("$"), f"正则没锚定：{src}"

    # 缺失时原样返回中文，不崩、不乱翻
    assert out["bad"] == ["完全没登记的中文XYZ", "", "Plain English"], out["bad"]


def test_dictionary_has_no_duplicate_keys():
    text = DICT_FILE.read_text("utf-8")
    prefix = "window.AIC_I18N_EN = "
    assert text.count(prefix) == 1 and text.rstrip().endswith(";")
    raw = text[text.index(prefix) + len(prefix):text.rstrip().rfind(";")]
    dup = []

    def hook(pairs):
        seen = set()
        for k, _ in pairs:
            if k in seen:
                dup.append(k)
            seen.add(k)
        return dict(pairs)

    data = json.loads(raw, object_pairs_hook=hook)
    assert not dup, f"字典里重复的条目：{dup}"
    assert set(data) == {"exact", "pattern"}
