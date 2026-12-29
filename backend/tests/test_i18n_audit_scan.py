"""i18n 全量审计的扫描测试（2026-12-29，F79 后续）。

为什么有这条：英文界面反复出现「中英混排」（告警条 → 日报正文 → 诊断页 → 告警类型标签，一次一次点出来修），
说明靠人眼一页页点是补不完的。这里把几条不变量固化成扫描，漏翻直接红：

1. 英文字典（js/i18n-en.js）的英文侧不允许出现中文：exact 的值、pattern 的替换串都要是英文；
2. js/i18n.js 里那几张双语表（告警 / 失败根因）的 en 侧、以及未知 code 的英文兜底，不许出现中文；
3. 前端静态界面标签（页面模板里写死的中文词组）都要在字典里有英文；
4. 审计时逐个核对过的「运行时拼出来的整句」要能用真实翻译核心翻成英文
   （这批句子是插值拼出来的，静态标签扫不到，列在这里钉住）；
5. 后端面向用户的词条表（report_text / daily_report_text / 凭据周报 / 体检报告）每个 code 都要有英文，
   且未知 code 的英文兜底是 ASCII。

口径：中文是这个项目的源语言，页面模板照旧写中文；这里只检查英文那一侧。
豁免只有 ALLOW_CJK 里那两个，理由写在旁边。
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
DICT_FILE = DIST / "js" / "i18n-en.js"
CORE_FILE = DIST / "js" / "i18n.js"
CJK = re.compile(r"[\u4e00-\u9fff]")

#: 英文界面里允许出现中文的地方。只放「刻意保留中文」的条目，并写明理由。
ALLOW_CJK = {
    # 设置页的语言切换标签：英文界面里也要让人看到「中文」两个字，否则找不到切回去的路
    "语言 / Language",
}


def _dictionary():
    text = DICT_FILE.read_text("utf-8")
    prefix = "window.AIC_I18N_EN = "
    assert text.count(prefix) == 1
    return json.loads(text[text.index(prefix) + len(prefix):text.rstrip().rfind(";")])


def _node():
    node = shutil.which("node")
    if node is None:
        pytest.skip("没装 node：翻译核心函数是 JS，跑不了")
    return node


def _translate(tmp_path, items):
    """把字典 + 翻译核心 + 待判文本一起丢给 node，拿 t() 的结果。"""
    node = _node()
    runner = tmp_path / "scan.js"
    runner.write_text(
        "globalThis.window = globalThis;\n"
        + DICT_FILE.read_text("utf-8") + "\n"
        + CORE_FILE.read_text("utf-8") + "\n"
        + "const fs=require('fs');\n"
        + "const items=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));\n"
        + "process.stdout.write(JSON.stringify(items.map(s=>window.AIC_I18N_CORE.t(s))));\n",
        "utf-8",
    )
    payload = tmp_path / "items.json"
    payload.write_text(json.dumps(list(items), ensure_ascii=False), "utf-8")
    out = subprocess.run([node, str(runner), str(payload)], capture_output=True, text=True,
                         encoding="utf-8", timeout=180)
    assert out.returncode == 0, out.stderr[:2000]
    return json.loads(out.stdout)


def test_english_side_of_the_dictionary_has_no_chinese():
    """字典的英文那一侧（exact 的值、pattern 的替换串）不许出现中文。"""
    data = _dictionary()
    bad = [f"exact[{key}] = {value}" for key, value in data["exact"].items()
           if key not in ALLOW_CJK and CJK.search(value)]
    bad += [f"pattern[{item[0]}] = {item[1]}" for item in data["pattern"] if CJK.search(item[1])]
    assert not bad, "英文字典里这些条目的英文侧还有中文：\n" + "\n".join(bad[:40])


def test_bilingual_tables_in_the_core_are_english_on_the_en_side():
    """js/i18n.js 的双语表（告警 / 失败根因）：en 侧与未知 code 的兜底都要是英文。"""
    src = CORE_FILE.read_text("utf-8")
    en_strings = re.findall(r"\ben:\s*'([^']*)'", src)
    assert len(en_strings) > 60, "没扫到双语表的 en 文案，正则可能要跟着 js 的写法改"
    assert not [text for text in en_strings if CJK.search(text)], \
        "双语表的英文侧还有中文：" + str([text for text in en_strings if CJK.search(text)][:10])
    fallbacks = re.findall(r"FALLBACK\w*\s*=\s*\{[^}]*en:\s*'([^']*)'", src)
    assert fallbacks, "没找到未知 code 的兜底"
    assert not [text for text in fallbacks if CJK.search(text)], f"未知 code 的英文兜底里还有中文：{fallbacks}"


def _static_labels():
    """前端里写死的短标签：一行内的 '...' / \"...\" 字面量，去掉含代码符号的与单字（那些是插值里的量词）。"""
    labels = {}
    for path in sorted((DIST / "js").rglob("*.js")):
        if path.name in ("i18n-en.js", "i18n.js"):
            continue
        rel = path.relative_to(DIST).as_posix()
        for line_no, line in enumerate(path.read_text("utf-8").splitlines(), 1):
            if line.lstrip().startswith("//"):
                continue
            for m in re.finditer(r"'([^'\\]*)'|\"([^\"\\]*)\"", line):
                raw = m.group(1) if m.group(1) is not None else m.group(2)
                if not raw or not CJK.search(raw):
                    continue
                if any(ch in raw for ch in "<${=():"):
                    continue
                text = " ".join(raw.split())
                if len(CJK.findall(text)) < 2:      # 「次」「天」「日」这类量词是插值的一部分，不是标签
                    continue
                labels.setdefault(text, {"file": rel, "line": line_no, "text": text})
    return list(labels.values())


def test_static_ui_labels_have_english(tmp_path):
    """页面模板里写死的中文标签，字典里必须有英文（新加文案漏翻会红在这里）。"""
    labels = _static_labels()
    assert len(labels) > 1000, f"只扫到 {len(labels)} 条静态标签，提取逻辑可能坏了"
    translated = _translate(tmp_path, [item["text"] for item in labels])
    leaks = [{**item, "en": en} for item, en in zip(labels, translated)
             if CJK.search(en) and item["text"] not in ALLOW_CJK]
    detail = "\n".join(f"{u['file']}:{u['line']} {u['text']}" for u in leaks[:30])
    assert not leaks, f"这些界面标签没有英文（{len(leaks)} 条）：\n{detail}"


#: 审计（2026-12-29）时逐个核对过的「运行时拼出来的整句」：模板里只有半句，静态标签扫不到，
#: 这里钉住整句 → 英文。改这些句子 / 删字典条目会直接红。
AUDITED_RENDERED = [
    "获取 WorkBuddy 密钥（内存扫描）：会读取 WorkBuddy 客户端进程的内存，或临时把客户端带调试口启动一次。\n"
    "只读，不改客户端的任何文件；杀毒软件可能对此提示。继续？",
    "会打开一个浏览器窗口停在这个站点。在窗口里登录完成后，后端探测到登录态会自动关闭它。\n\n"
    "登录窗口会保持到探测到登录成功或超时。",
    "把 owner #3 留下的账号、任务、流水、设置等转给下面选中的用户。",
    "将备份并改写这些本机客户端配置文件的连接字段：a.json、b.json。\n原文件会先备份到数据目录，之后可以一键恢复。继续？",
    "这段时间多了 12 分。",
    "这段时间少了 12 分。",
    "登录态正常，余额 300",
    "回收站 (12)",
    "回收站数量读取失败：network down",
    "近 30 天共 12 笔，合计消耗 456.7 积分",
    "近 30 天共 12 笔",
    "近 30 天共 12 笔，合计消耗 456.7 积分 · 显示最近 15 笔",
    "剩余 12 天（按 60 天窗口示意）",
    "到期日",
    "（今天） · 倒计时约",
    "（明天） · 倒计时",
    " · 倒计时约",
    "红色 ≤ 7 天 · 橙色 ≤ 30 天",
    "读取积分构成失败：timeout",
    "这笔占该账号到期合计 12.5%",
    "rate limited · 30 秒后恢复",
    "rate limited · 30 分钟后恢复",
    "3 个忙碌 · 2 个余额不足",
    "近 7 天 · 记录保留 90 天 · 成本按下方价格目录估算（USD）",
    "数据目录 /data/aic · 合计 1.2 MB",
    "今日 3/20 完成 · +12 积分 · 余额 100 · 累计打卡 5 天",
    "今日 +12 积分 · 余额 100 · 连签 5 天 · 最近 2026-12-29 08:00",
    "2026-12-29 08:05 补跑",
    "部分渠道读取不完整：timeout；429",
    "旅行状态：timeout",
    "2026-12-29 08:05 · 下次",
    "流水已导出（账号 #3 · 近 30 天）",
    "· 包号 12",
    "凭据已更新 main，登录态正常，余额 300",
    "已添加 main，登录态正常",
    " · 今日已签到，连签 5 天，加油站积分 120",
    " · 今日未签到",
    "（另有 3 个轮转备份，合计 1.2 MB）",
    "按时间先后 · 共 120 条（扫描 120 条）",
    "重跑今天所有可重跑失败？",
    "1 项将于 08:05 补跑",
    "已写入 main，但测试连接没通过：未知原因",
    # 更新凭据弹窗第一段（三种宿主能力组合的完整整句，含真实拼接片段「，或者用浏览器登录 / 本机客户端导入覆盖」）
    "已保存的凭据不会回显：在下面重新填写，或者用浏览器登录 / 本机客户端导入覆盖。保存会覆盖该账号已保存的凭据。",
    "已保存的凭据不会回显：在下面重新填写，或者用浏览器登录覆盖。保存会覆盖该账号已保存的凭据。",
    "已保存的凭据不会回显：在下面重新填写。保存会覆盖该账号已保存的凭据。",
    # 账号详情「凭据续期」卡片的原因句（2026-12-30）：后端 credential_watch 拼中文，英文由 i18n-en.js 出。
    # 第一句就是英文界面漏翻的那条「凭据未到期」；其余是同一张卡片其他状态的实测句样——它们此前也是
    # 中文漏出（抽查 13 句里 11 句没有英文），这里一次钉住，谁再漏就红在这条用例上。
    "凭据未到期",
    "凭据有效期未标明（无法推断到期时刻），当前无失效记录",
    "凭据在有效期内（可自动续期；access 到期可自动换新）",
    "账号未设置凭据，需要重新登录或导入凭据",
    "凭据无法解析（格式损坏），需要重新登录或更新凭据",
    "登录态已被服务端吊销（终态，不会自动重试）",
    "账号当前已被标记为登录失效（expired）",
    "续期令牌本身已过期，无法自动换新，必须人工重新登录",
    "accessToken 已过期，但 refreshToken 仍在有效期内，自动续期即可恢复",
    "登录凭据已过期（该类型不支持 aiControl 自动续期），需要重新登录或更新凭据",
    "最近 24 小时内签到返回登录失效（HTTP 401），之后未更新凭据",
    "accessToken 将在 72 小时阈值内到期（剩约 30 小时），可自动续期换新",
    "续期令牌将在 72 小时阈值内到期，建议提前续期",
    "凭据已满 15 天（16.4 天）未换，建议提前续期保持 refreshToken 新鲜",
    "登录凭据将在 5.5 小时后过期（不支持自动续期），请提前处理",
    "连续 3 天没有一次成功鉴权（最后一次成功 2026-12-25 08:00），令牌本地仍在有效期，疑似已被服务端吊销；请点「测试连接」确认",
    "连续 3 天没有一次成功鉴权（从来没有成功过），令牌本地仍在有效期，疑似已被服务端吊销；请点「测试连接」确认",
    "客户端 auth 文件里的令牌已过期 5.0 小时：客户端下次启动会自动续期；若客户端已退出登录，需本人重登",
    "库内上次同步值显示令牌已过期 5.0 小时（读不到客户端 auth 文件，可能只是陈年快照；先确认客户端已登录，再点「测试连接」同步）",
    "库内上次同步值显示令牌已过期 5.0 小时（客户端文件里没有可读的到期时间；先确认客户端已登录，再点「测试连接」同步）",
    "由客户端续期，客户端文件里的令牌还剩约 12.3 小时（到期由客户端自动换新，aiControl 只读同步）",
    "按库内上次同步值还剩约 12.3 小时（读不到客户端 auth 文件，可能滞后；确认客户端登录后点「测试连接」同步）",
    "按库内上次同步值还剩约 12.3 小时（客户端文件里没有可读的到期时间；确认客户端登录后点「测试连接」同步）",
]


def test_audited_rendered_sentences_have_english(tmp_path):
    """审计时核对过的整句：过一遍 t() 之后必须是英文，不许留中文。"""
    translated = _translate(tmp_path, AUDITED_RENDERED)
    leaks = [(src, en) for src, en in zip(AUDITED_RENDERED, translated) if CJK.search(en)]
    detail = "\n".join(f"{src[:60]!r} => {en[:60]!r}" for src, en in leaks[:20])
    assert not leaks, f"这些整句在英文界面还是中文（{len(leaks)} 条）：\n{detail}"


def test_backend_message_tables_have_english_for_every_code():
    """后端面向用户的词条表：每个 code 都要有英文，且英文里不含中文。"""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app.services import report_text

    tables = {"report_text": report_text.MESSAGES}
    for name in ("daily_report_text", "credential_weekly", "health_report"):
        module = __import__(f"app.services.{name}", fromlist=["MESSAGES"])
        table = getattr(module, "MESSAGES", None)
        if isinstance(table, dict) and table:
            tables[name] = table

    assert "daily_report_text" in tables, "日报正文的模板表没找到"
    problems = []
    for table_name, table in tables.items():
        for code, entry in table.items():
            if not isinstance(entry, dict) or not ("zh" in entry or "en" in entry):
                continue
            en = entry.get("en")
            if (table_name, code) in EMPTY_EN_BY_DESIGN:
                # 刻意给空英文的条目：英文侧整段不出现，不是漏翻（理由见常量注释）
                assert en == "", f"{table_name}: {code} 已按设计豁免空英文，却被填了 {en!r}"
                continue
            if not en:
                problems.append(f"{table_name}: {code} 缺英文")
            elif CJK.search(str(en)):
                problems.append(f"{table_name}: {code} 的英文里有中文 -> {en}")
    assert not problems, "后端词条表缺英文 / 英文里混了中文：\n" + "\n".join(problems[:40])


#: 后端词条表里「刻意给空英文」的 code：(表名, code)。只放真的不该有英文的条目，理由写在旁边。
EMPTY_EN_BY_DESIGN = {
    # 原因只有中文原文（cred_alert_center 的 reason_text），英文侧整句不引用原因，只留动作，
    # 见 app/services/doctor_text.py 的 `doctor.cred.reason` 与 `doctor.cred.line` 的英文模板
    ("report_text", "doctor.cred.reason"),
}


def test_unknown_message_code_falls_back_to_ascii():
    """未知 code：英文侧必须是 ASCII（绝不把中文丢进英文界面），中文侧给可读的「文案缺失」。"""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app.services import report_text

    en = report_text.render({"code": "__definitely_not_a_code__", "params": {}}, "en")
    assert en and not CJK.search(en), f"未知 code 的英文兜底漏中文：{en}"
    zh = report_text.render({"code": "__definitely_not_a_code__", "params": {}}, "zh")
    assert CJK.search(zh), "中文侧未知 code 要给可读的「文案缺失」，不是英文"
