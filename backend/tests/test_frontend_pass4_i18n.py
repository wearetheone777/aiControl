"""前端第四轮 · 条目三：i18n 补键（2026-12-25）。

用 node + vm 真实加载 i18n-en.js + i18n.js 的 t()：
- 今天前几批前端新增的中文失败文案 / 提示 / 确认句都能翻成英文（不再中文兜底）；
- 本批新增的「…加载失败：原因」「读取失败」「展开全文 / 收起」等也有对应键；
- 字典无重复键、pattern 全部整段锚定。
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


# 今天前几批（pass2 / pass3 / 健壮性 / 口径对齐）前端新增的中文失败文案与提示
NEW_MESSAGES = [
    "上一批操作还在进行中，请稍候",
    "正在执行，请稍候",
    "先勾选要启用的账号",
    "先勾选要停用的账号",
    "批量签到正在进行中，请等这一批跑完",
    "任务正在执行中，请等在跑的这一次结束",
    "请求失败",
    "请求异常",
    "后端未返回失败原因",
    "正在读取账号详情…",
    "正在读取执行日志…",
    "正在读取运行日志…",
    "展开全文",
    "收起",
    "按价格目录",
    "变动后余额(本地流水累计)",
    "本地流水累计的余额（不是平台实时余额）；导出 CSV 列名：变动后余额(本地流水累计)",
    "覆盖模式还原前会自动生成一份安全快照（auto-safety-…）作为回退点。",
    "（还原前会自动生成一份安全快照 auto-safety-… 作为回退点，仍建议先导出备份）",
    "账号详情加载失败：后端 500",
    "打开账号详情失败：后端 500",
    "执行日志加载失败：日志接口 503",
    "打开执行日志失败：日志接口 503",
    "待办加载失败：todos 502",
    "待办读取失败：todos 502",
    "余额趋势加载失败：trend timeout",
    "扫描失败：过期检查被限流",
    "启用选中的 3 个账号？启用后它们会进入定时签到与批量操作范围。",
    "停用选中的 3 个账号？停用后定时签到与批量操作都会跳过它们（记录保留，可再启用）。",
    "清空回收站（共 3 个账号）？里面的账号及其签到记录、积分流水会全部彻底删除，不能恢复。",
    "设分组（选中的 2 个账号）",
    "设标签（选中的 2 个账号）",
    "用自动备份 x.json 覆盖还原？当前的账号、设置与自定义平台会被替换；还原前会自动生成一份安全快照（auto-safety-…）作为回退点，仍建议先导出备份。",
    "流水已导出（账号 #7 · 近 7 天）",
    "流水已导出（全部账号 · 全部时间）",
    "用本机客户端当前登录态覆盖账号 #5 已保存的凭据？原凭据会被替换且无法找回。",
    "用本机浏览器登录态覆盖账号 #5 已保存的凭据？原凭据会被替换且无法找回。",
    "用新填写的凭据覆盖账号 #5 已保存的凭据？原凭据会被替换且无法找回，保存后会立即测试新凭据。",
    "分组：工作号",
    "标签：主力",
    "导出 CSV：账号 #7 · 近 7 天（变动后余额(本地流水累计)列与流水表一致；导出当前筛选的全部记录，不受页面最近 500 条限制）",
    "代理池加载失败：proxies 502",
    "自定义平台加载失败：custom 502",
    "自动备份列表加载失败：auto 502",
    "云端同步配置加载失败：sync 502",
    "模型规则加载失败：模型规则 502",
    "今日余额采样加载失败：采样接口 502",
    "运行日志加载失败：日志接口 500",
    "刷新运行日志失败：日志接口 500",
    "分组 / 标签读取失败：groups 502",
    "回收站数量读取失败：trash 502",
    "未定价 2 次",
    "近 7 天",
]


@pytest.fixture(scope="module")
def translated(tmp_path_factory):
    body = """
      (() => {
        const { t } = window.AIC_I18N_CORE;
        const keys = %s;
        const out = {};
        for (const k of keys) out[k] = t(k);
        return out;
      })()
    """ % json.dumps(NEW_MESSAGES, ensure_ascii=False)
    tmp = tmp_path_factory.mktemp("i18n")
    return run_node(tmp, "i18n-en.js,i18n.js", body)


def test_new_messages_are_translated_no_chinese_fallback(translated):
    missing = [k for k, v in translated.items() if v == k]
    assert not missing, f"这些新增中文文案在 i18n-en.js 里没有对应键，英文界面仍显示中文：{missing}"
    for k, v in translated.items():
        assert v != k
        assert isinstance(v, str) and v.strip(), k


def test_new_failure_messages_have_english_prefix_and_keep_reason(translated):
    samples = {
        "账号详情加载失败：后端 500": ("Failed to load account details:", "后端 500"),
        "执行日志加载失败：日志接口 503": ("Failed to load run logs:", "日志接口 503"),
        "待办加载失败：todos 502": ("Failed to load to-dos:", "todos 502"),
        "余额趋势加载失败：trend timeout": ("Failed to load balance trend:", "trend timeout"),
        "扫描失败：过期检查被限流": ("Scan failed:", "过期检查被限流"),
        "模型规则加载失败：模型规则 502": ("Failed to load model rules:", "模型规则 502"),
        "运行日志加载失败：日志接口 500": ("Failed to load run logs:", "日志接口 500"),
    }
    for src, (prefix, reason) in samples.items():
        val = translated[src]
        assert val.startswith(prefix), f"失败文案没有翻成英文前缀：{src} -> {val}"
        assert reason in val, f"翻译后原因不能丢：{src} -> {val}"
        for zh in ("加载失败：", "扫描失败："):
            assert zh not in val, val


def test_dictionary_well_formed_no_duplicate_anchored_patterns():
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
    for item in data["pattern"]:
        assert item[0].startswith("^") and item[0].endswith("$"), f"pattern 没整段锚定：{item[0]}"
        assert isinstance(item[1], str) and item[1].strip(), item
        if len(item) == 3:
            assert all(isinstance(g, int) and g >= 1 for g in item[2]), item
    # 固定文案的 exact 键确实存在
    for key in ("上一批操作还在进行中，请稍候", "正在执行，请稍候", "批量签到正在进行中，请等这一批跑完",
                "任务正在执行中，请等在跑的这一次结束", "请求失败", "请求异常", "后端未返回失败原因",
                "正在读取账号详情…", "正在读取执行日志…", "正在读取运行日志…", "展开全文", "收起"):
        assert key in data["exact"], f"exact 缺少固定文案：{key}"
