"""F79 网站国际化（简中 / English）：英文字典要和前端源码对得上；翻译核心函数用 node 跑一遍（没装 node 就跳过）。

字典是 frontend/dist/js/i18n-en.js 里挂到 window.AIC_I18N_EN 的 JSON 字面量，运行时在 js/i18n.js。
这里全是静态检查：不起服务、不碰数据目录。
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
DICT_FILE = DIST / "js" / "i18n-en.js"
CORE_FILE = DIST / "js" / "i18n.js"

# 运行时才拼出来的整句（源码里被插值或条件拆开，找不到原样），不按「必须出现在源码里」检查。
# 往字典里加这类条目时在这里登记一行，写明是哪段代码拼的
RUNTIME_JOINED = {
    "当前积分（平台实时）": "pages/accounts.js 账号详情：'当前积分' + 条件里的'（平台实时）'",
    "已保存的凭据不会回显：在下面重新填写。": "pages/accounts.js 更新凭据弹窗，条件为空时",
    "已保存的凭据不会回显：在下面重新填写，或者用浏览器登录 / 本机客户端导入覆盖。": "pages/accounts.js 更新凭据弹窗，条件成立时",
    "已保存的凭据不会回显：在下面重新填写，或者用浏览器登录覆盖。": "pages/accounts.js 更新凭据弹窗，宿主读不了本机客户端（安卓）时，F100",
    "版本：国内版": "pages/accounts.js 发现本机账号：'版本：' + EDITION_NAME",
    "版本：国际版": "pages/accounts.js 发现本机账号：'版本：' + EDITION_NAME",
    # 源码里写的是 HTML 实体（&lt;Key&gt;），渲染后的文字才是这个样子
    "与面板令牌分开；调用方带 Authorization: Bearer <Key>": "pages/gateway.js 网关 Key 卡片提示，&lt;Key&gt; 渲染后",
}

# 后端生成、直接显示在核心页面上的文字（待办标题、服务启动 / 停止、任务正在运行的 409）：按后端源码检查
BACKEND_ORIGIN = {
    "服务启动": "main.py",
    "服务停止": "main.py",
    "还没配置通知渠道": "services/credit_service.py",
    "告警和日报现在只留在面板里，发不出去": "services/credit_service.py",
    "任务正在运行，等上一次跑完再试": "api/tasks.py",
    # 网关「调度设置」里选号策略 / 合池方式的下拉选项（F79 补：这些是界面上固定出现的选项，不是长句）
    "最早过期优先": "gateway/config.py",
    "余额最多优先": "gateway/config.py",
    "轮询": "gateway/config.py",
    "加权随机（余额 × 成功率）": "gateway/config.py",
    "P2C（成功率 / 延迟二选一）": "gateway/config.py",
    "国内国际混在一个池": "gateway/config.py",
    "先用国内，国内都不可用才用国际": "gateway/config.py",
    "不混池，只走国内": "gateway/config.py",
}
BACKEND_APP = Path(__file__).resolve().parents[1] / "app"


def _pairs(pairs):
    out = {}
    for key, value in pairs:
        assert key not in out, f"字典里重复的条目：{key}"
        out[key] = value
    return out


def dictionary():
    text = DICT_FILE.read_text("utf-8")
    prefix = "window.AIC_I18N_EN = "
    assert text.count(prefix) == 1 and text.rstrip().endswith(";")
    return json.loads(text[text.index(prefix) + len(prefix):text.rstrip().rfind(";")], object_pairs_hook=_pairs)


def sources():
    files = [DIST / "index.html", *(DIST / "js").rglob("*.js")]
    return "\n".join(f.read_text("utf-8") for f in files if f.name not in ("i18n-en.js", "i18n.js"))


def test_dictionary_is_well_formed():
    data = dictionary()
    assert set(data) == {"exact", "pattern"}
    for key, value in data["exact"].items():
        assert isinstance(value, str) and value.strip(), key
        assert key == key.strip() and "\n" not in key, key
        assert any("\u4e00" <= ch <= "\u9fff" for ch in key), key       # 键是中文原文
    assert data["pattern"], "正则样式不能为空"
    for item in data["pattern"]:
        assert 2 <= len(item) <= 3, item
        source, replacement = item[0], item[1]
        assert source.startswith("^"), item                              # 整段匹配，不做子串替换
        assert isinstance(replacement, str) and replacement, item
        if len(item) == 3:
            assert all(isinstance(g, int) and g >= 1 for g in item[2]), item


def test_every_dictionary_entry_still_exists_in_the_frontend():
    """键是从界面文案抄下来的：哪条文案改了 / 删了，这里先发现，免得字典里留着翻不到的死条目。"""
    src = sources()
    stale = [key for key in dictionary()["exact"]
             if key not in RUNTIME_JOINED and key not in BACKEND_ORIGIN and key not in src]
    assert not stale, f"字典里这些中文在前端源码里找不到了：{stale}"


def test_backend_origin_entries_exist_in_the_backend():
    for key, rel in BACKEND_ORIGIN.items():
        assert key in (BACKEND_APP / rel).read_text("utf-8"), f"{key} 不在 app/{rel} 里了"


def test_runtime_joined_list_stays_honest():
    """登记成「运行时拼出来的」条目得真的是拼出来的：原样出现在源码里就该走正常的检查。"""
    src = sources()
    for key, where in RUNTIME_JOINED.items():
        assert where.strip(), key
        assert key not in src, f"{key} 在源码里有原样，不该登记在 RUNTIME_JOINED 里"
    assert set(RUNTIME_JOINED) <= set(dictionary()["exact"]), "RUNTIME_JOINED 里有字典中已经没有的条目"


def test_index_html_loads_i18n_before_the_page_scripts():
    html = (DIST / "index.html").read_text("utf-8")
    order = [html.index(name) for name in ("/js/i18n-en.js", "/js/i18n.js", "/js/icons.js", "/js/app.js")]
    assert order == sorted(order), "字典和 i18n.js 要排在页面脚本前面：首屏渲染时就得起作用"
    assert "aic_lang" in html and "setAttribute('lang'" in html, "首屏前要把 <html lang> 设好"


NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="没装 node：翻译核心函数是 JS，跑不了")
def test_core_translates_examples(tmp_path):
    script = tmp_path / "run.js"
    script.write_text(
        "globalThis.window = globalThis;\n" + DICT_FILE.read_text("utf-8") + "\n" + CORE_FILE.read_text("utf-8") + "\n" + r"""
const assert = require('assert');
const { t, resolveLang } = window.AIC_I18N_CORE;
assert.strictEqual(t('取消'), 'Cancel');
assert.strictEqual(t('全选当前 10 个'), 'Select all 10 shown');                  // 正则 + 捕获组
assert.strictEqual(t('批量启用：完成 2/3'), 'Enable (batch): 2 of 3 done');      // 捕获组再翻一遍
assert.strictEqual(t('未登记的中文'), '未登记的中文');                            // 不在字典里：原样
assert.strictEqual(t('Dashboard'), 'Dashboard');                                // 没有中文：原样
assert.strictEqual(t('  取消  '), 'Cancel');                                    // 首尾空白不算
assert.strictEqual(t('选择 演示1'), 'Select 演示1');                             // 动态部分不动
assert.strictEqual(t('签到成功'), '签到成功');                                    // 样式要求前面有空格，不会误伤别的句子
assert.strictEqual(
  t('余额取平台回读到的真实值，12/14 天有快照，其余沿用上一次（图上空心点）。两周内多了 40 分。'),
  "Balances are real values read back from the platform; snapshots cover 12/14 of the days (the rest carry over the previous one; hollow dots on the chart). Up 40 points in the last two weeks.");
assert.strictEqual(t('余额取平台回读到的真实值，14/14 天有快照。'),
  "Balances are real values read back from the platform; snapshots cover 14/14 of the days. ");
assert.strictEqual(t('已签到 12 · 失败 3'), 'already 12 · failed 3');
assert.strictEqual(t('2026-12-22 过期（按平台规则估算）'), "expires 2026-12-22 (estimated from the platform's rules)");
assert.strictEqual(t('经HTTP 接口'), 'via HTTP API');
assert.strictEqual(t('限流 5 分钟'), 'Rate-limited, 5 min');
for (const [source] of window.AIC_I18N_EN.pattern) new RegExp(source);         // 字典里的每个正则都要能编译
assert.strictEqual(resolveLang('zh', 'en-US'), 'zh');
assert.strictEqual(resolveLang('en', 'zh-CN'), 'en');
assert.strictEqual(resolveLang('auto', 'en-GB'), 'en');
assert.strictEqual(resolveLang(null, 'zh-CN'), 'zh');
assert.strictEqual(resolveLang(null, 'en'), 'en');
// F12 后续：任务「立即执行」的实时进度弹窗（pages/progress.js + pages/tasks.js）
assert.strictEqual(t('任务「早间签到」 · 立即执行'), 'Run now · task “早间签到”');      // 标题：任务名是用户起的，原样留着
assert.strictEqual(t('任务 · 立即执行'), 'Task · Run now');
assert.strictEqual(t('执行完成：部分完成，1 项将于 08:05 补跑'), 'Finished: Partially done, 1 will be retried at 08:05');
assert.strictEqual(t('执行完成：全部完成'), 'Finished: All done');
assert.strictEqual(t('执行完成：部分完成 · 成功 1 · 失败 1 · 待补跑 1 · 共 3（另有 2 项当天已有结论，未重复执行） · 1 项将于 08:05 补跑'),
  'Finished: Partially done · 1 succeeded · 1 failed · 1 to retry · 3 in total (another 2 settled earlier today, not run again) · 1 will be retried at 08:05');
assert.strictEqual(t('已停止：已出结果 3 项，后面的没有执行'), 'Stopped: 3 done, the rest were not run');
assert.strictEqual(t('任务正在运行，等上一次跑完再试'), 'The task is still running — wait for it to finish');
assert.strictEqual(t('成长中心 · 第 1 项'), 'Growth Center · item 1');
assert.strictEqual(t('已中止：成功 1 · 失败 1 · 共 3'), 'Stopped: 1 succeeded · 1 failed · 3 in total');
// F79 补：积分中心（pages/credits.js）。带插值的整句走正则样式；「N 成功 / M 失败」排在更宽的「(.+) 失败」前面才轮得到
assert.strictEqual(t('近 30 天共 12 笔，合计消耗 456.7 积分 · 显示最近 15 笔'), 'Last 30 days: 12 entries, 456.7 points used in total · showing the latest 15');
assert.strictEqual(t('3 成功 / 1 失败'), '3 succeeded / 1 failed');
assert.strictEqual(t('账号 #12 主号'), 'Account #12 主号');                      // 账号名是用户起的，原样留着
assert.strictEqual(t('积分 · 1 个账号余额未知'), 'points · 1 account(s) with unknown balance');
assert.strictEqual(t('2026-12-25：1,234 积分过期 · 主号（500）、工作号（734） 等'), '2026-12-25: 1,234 points expire · 主号（500）、工作号（734） etc.');
""", "utf-8")
    out = subprocess.run([NODE, str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
