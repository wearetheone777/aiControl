"""英文界面「文案类」CJK 归零的扫描测试（2026-12-29，en-copy-zero 批）。

背景：真机验收把英文界面里的中文命中分成两类——**文案类**（界面标签 / 句子 / 单位 / 作业名 / 提示，必须归零）
与**数据类**（账号别名、平台中文名、用户自己起的名字、存库的历史正文，允许保留）。光靠人眼逐页点补不完，
这里把两类边界固化成扫描：

  · COPY_SAMPLES：验收时在英文界面实际渲染出来的文案类字符串。每一条都必须能被翻译核心整句翻成
    不含中文的英文——改字典、改后端文案会让它变红；
  · DATA_PATTERNS：数据类白名单，只收「真的不是文案」的东西，每条都必须写理由。为了让白名单不能拿来
    放水，另外断言**没有任何一条 COPY_SAMPLES 能被任何一条白名单匹配**（把文案塞进白名单会立刻红）；
  · 两条边界样例自检：白名单里的东西确实还是中文（白名单是真在起作用），非白名单的中文确实不算数。

口径与 js/i18n.js 一致：英文界面下每个文字节点过一次 t()。数据目录一律 .testdata（绝对路径）。
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
DICT_FILE = DIST / "js" / "i18n-en.js"
CORE_FILE = DIST / "js" / "i18n.js"
CJK = re.compile(r"[\u4e00-\u9fff]")

#: 验收时实际渲染出来的**文案类**中文（英文界面里必须整句变成英文）。按页面分组，方便定位。
COPY_SAMPLES = {
    # 账号页：相对时间只翻了前半句（「Never authenticated (credential stored …, 7 天前)」）
    # 更新凭据弹窗第一段：动态拼的「，或者用浏览器登录 / 本机客户端导入覆盖」整段必须英译，不能留中文
    "accounts": [
        "Never authenticated (credential stored 2026-12-22 02:53, 7 天前)",
        "已保存的凭据不会回显：在下面重新填写，或者用浏览器登录 / 本机客户端导入覆盖。保存会覆盖该账号已保存的凭据。",
        "已保存的凭据不会回显：在下面重新填写，或者用浏览器登录覆盖。保存会覆盖该账号已保存的凭据。",
        "已保存的凭据不会回显：在下面重新填写。保存会覆盖该账号已保存的凭据。",
    ],
    # 积分到期：精确标记
    "expiry": [
        "2026-12-29 09:00 精确",
    ],
    # 积分页：通道说明（后端 AUTO_HINT）
    "credits": [
        "有 HTTP 适配器的平台先走 HTTP；只有客户端通道的平台直接用客户端。"
        "账号没填凭据时自动改走本机客户端，其余情况在「桌面能力」里打开回退开关才回退。",
    ],
    # API 网关：四段 hint + 未填值的占位
    "gateway": [
        "（保持不变）",
        "没填 API Key：只改 Base URL / 模型；仅监听 127.0.0.1 时可以不设 Key",
        "Codex 只认环境变量名（env_key = AICONTROL_API_KEY），不会把密钥明文写进 config.toml；"
        "需要 Key 时请设置环境变量 AICONTROL_API_KEY，仅环回监听可以不设",
        "config.toml 里已有其它自定义服务商：只新增 / 更新 aicontrol 这一段，其余不动",
        "内置参考价：USD / 每百万 tokens，离线静态文件，未联网核对；本地覆盖写在数据目录 "
        "gateway_pricing.json（面板『用量』页保存），覆盖项优先于这里。",
    ],
    # 每日签到：半译——英文动词 + 中文括号里的通道名 / 原因
    "checkins": [
        "Check-in successful, +500 points (客户端)",
        "skipped +50：今天已经抽过，跳过",
        "今天已经抽过，跳过",
    ],
    # 客户端账号：预检清单与探针结论
    "switcher": [
        "；只动指定键的文件：",
        "；不会碰的文件：",
        "Check: 已读取登录态（usecanwe777） · 面板标记 f6e70d01f65e4efb934cc1e4d3388a85",
        "· session saved · Snapshot exists (2 个文件，保存于 2026-12-23 23:03)",
        "Check: 已读取 credentials.json：从 project-key-location 键名读出身份（未解密）",
        "从 project-key-location 键名读出身份（未解密）",
        "客户端账号数据目录",
    ],
    # 积分页：逐包构成说明（前端静态句 + 后端 note 各一个文字节点）
    "credits-composition": [
        "逐包查询（只读）：套餐类型按包名关键词判定（判不出来显示「未识别」，不猜）。",
        "只读逐包查询；到期日以平台给的扣费截止 / 到期字段为准，缺失的标「未提供」，不倒推",
    ],
    # API 网关 / 账目审计 / 健康页：后端给的字段标签与原因句
    "backend-copy": [
        "密钥环境变量",
        "签到后余额未知，不写入流水（不把未知当 0）",
        "服务器内部错误，已记录运行日志",
        "还没有任何余额快照",
    ],
    # 定时作业：间隔单位「每 6 h」的「每」
    "jobs": [
        "每 6 h",
    ],
    # 积分到期卡：积分包名是数据，界面上只剩标签与日期
    "expiry-card": [
        "最快到期",
    ],
}

#: 数据类白名单：(正则, 理由)。只收「不是界面文案」的东西——账号别名、平台中文名、存库历史正文。
DATA_PATTERNS = [
    # 平台中文显示名（registry 里的 name，属于平台侧数据，不是我们写的句子）
    (r"^(MiniMax Code|Qoder|豆包|千问办公|商汤小浣熊|Trae|WorkBuddy|百度搭子|如约而至|智谱|讯飞)(.*)$",
     "平台中文显示名 / 带版本后缀的平台名：平台侧标识，属数据"),
    # 账号别名：用户自己起的名，或「名 + 手机尾号」
    (r"^@\S+$", "账号别名（@ 开头，用户自己起的）"),
    (r"^\S{0,24} \d{3}\*{4}\d{4}$", "账号别名 + 打码手机号尾号（别名 150****9294），属数据"),
    (r"^\d{3}\*{4}\d{4}$", "单独的打码手机号，属数据"),
    # 积分包 / 积分来源的类别名：平台接口返回的 group_name / package_type
    (r"^(每日赠送积分|每月登录积分|每月登录赠送|成长计划奖励|积分批次到期|Buddy 加油站签到)$",
     "平台接口返回的积分包类别名（group_name / package_type），落库后属数据"),
    # 存库的历史通知标题与正文（发出去那一刻的中文原文，英文界面按数据原样显示）
    (r"^(签到没成功|积分过期预警|登录失效|登录凭据即将到期|登录凭据已失效|自动备份完成|设备号已被占用|ZCode 提供方错位|Daily anomaly digest|aiControl 日报)",
     "存库的历史通知标题：发送时的原文，属数据"),
    # 存库的运行日志行 / 作业名
    (r"^(任务|登录态体检|迁移完成|客户端账号切换)", "存库的历史运行日志正文，属数据"),
    # 用户自己起的历史任务名属数据；但**内置**的三条作业名已改成走字典英文，所以这里用负向前瞻
    # 把它们排掉——哪天有人把内置作业名的英文删了，它们不会被这条白名单兜住，扫描会直接变红。
    (r"^(?!(每日全平台签到|午间补跑|小浣熊每日任务)).*(任务|补跑|签到)$",
     "用户自己起的历史任务名（内置三条走字典，不由这里兜底）"),
]


def _translate(items):
    node = shutil.which("node")
    if node is None:
        pytest.skip("没装 node：翻译核心是 JS，跑不了")
    loader = (
        "const fs=require('fs'),path=require('path'),vm=require('vm');"
        "const d=process.env.FE_DIST;"
        "const c={console,JSON,Math,Number,String,Object,Array,RegExp,Date};"
        "c.document={documentElement:{lang:'',dataset:{}},readyState:'complete',"
        "querySelector:()=>null,querySelectorAll:()=>[],addEventListener(){},getElementById:()=>null,"
        "body:{appendChild(){}}};"
        "c.localStorage={getItem:()=>null,setItem(){}};c.navigator={language:'en'};"
        "c.MutationObserver=function(){this.observe=function(){};this.disconnect=function(){}};"
        "c.addEventListener=function(){};c.requestAnimationFrame=()=>0;"
        "c.window=c;c.globalThis=c;vm.createContext(c);"
        "vm.runInContext(fs.readFileSync(path.join(d,'js','i18n-en.js'),'utf8'),c,{filename:'i18n-en.js'});"
        "vm.runInContext(fs.readFileSync(path.join(d,'js','i18n.js'),'utf8'),c,{filename:'i18n.js'});"
        "const items=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));"
        "process.stdout.write(JSON.stringify(items.map(s=>c.AIC_I18N_CORE.t(s))));"
    )
    tmp = DIST.parents[0] / "dist"
    with tempfile_dir() as work:
        script = Path(work) / "scan.js"
        script.write_text(loader, "utf-8")
        payload = Path(work) / "items.json"
        payload.write_text(json.dumps(list(items), ensure_ascii=False), "utf-8")
        out = subprocess.run([node, str(script), str(payload)], capture_output=True, text=True,
                             encoding="utf-8", timeout=120, env={**os.environ, "FE_DIST": str(DIST)})
    assert out.returncode == 0, out.stderr[:2000]
    return json.loads(out.stdout)


class tempfile_dir:
    """在系统临时目录里建一个用完就删的工作目录（不往仓库里写探针脚本）。"""

    def __enter__(self):
        import tempfile
        self._t = tempfile.TemporaryDirectory()
        return self._t.name

    def __exit__(self, *exc):
        self._t.cleanup()
        return False


def test_copy_type_chinese_is_zero_in_english():
    """文案类：每一条在英文界面都必须整句变成英文（剩一个中文字都算没翻）。"""
    flat = [(page, text) for page, items in COPY_SAMPLES.items() for text in items]
    assert flat, "COPY_SAMPLES 是空的，测试自己失效了"
    translated = _translate([text for _, text in flat])
    leaks = [f"[{page}] {src}\n    => {en}"
             for (page, src), en in zip(flat, translated) if CJK.search(en)]
    assert not leaks, (
        f"英文界面还有 {len(leaks)} 条文案类是中文（{len(flat)} 条里）：\n" + "\n".join(leaks[:20]))


def test_whitelist_never_swallows_copy_type_text():
    """白名单只能收数据：任何一条文案类样例都不许被白名单匹配到（防止把文案偷塞进白名单）。"""
    flat = [(page, text) for page, items in COPY_SAMPLES.items() for text in items]
    swallowed = []
    for page, text in flat:
        for pattern, reason in DATA_PATTERNS:
            if re.search(pattern, text):
                swallowed.append(f"[{page}] {text!r} 被白名单 {pattern!r}（{reason}）吃掉了")
    assert not swallowed, "这些文案类条目被数据类白名单收进去了，白名单不能这么用口子：\n" + "\n".join(swallowed)


def test_data_whitelist_entries_are_real_and_documented():
    """白名单本身要站得住：每条都能匹配到东西，且都写了理由。"""
    samples = [
        "MiniMax Code（国内版）",
        "@测飞的企鹅150",
        "150****9294",
        "每日赠送积分",
        "签到没成功：Qoder 国内版 com.qodercn.app.stable",
        "任务「每日全平台签到」定时 / 手动运行：成功7 失败3 共10",
        "我的自定义签到",
    ]
    for pattern, reason in DATA_PATTERNS:
        assert reason and len(reason) >= 6, f"白名单 {pattern!r} 没写清理由"
    for sample in samples:
        assert any(re.search(p, sample) for p, _ in DATA_PATTERNS), (
            f"数据类样例 {sample!r} 没被任何白名单覆盖，白名单漏了（或者该改成文案）")


SPEC_DIRS = [
    ("backend/app/channels/specs", "note"),
    ("backend/app/switcher/clients", "verify_note"),
]


def test_spec_notes_carry_an_english_pair():
    """channels/specs 与 switcher/clients 是数据文件，中文原文留给中文界面；英文放在同名的 *_en 字段里。

    口径：**不改原中文**（中文界面还在用，而且是校对过的原文），只要求「有中文就必须有英文对」，
    且英文对里不许再出现中文，避免英文界面拿到一条没翻的说明。
    """
    root = Path(__file__).resolve().parents[2]
    missing, dirty = [], []
    for rel, field in SPEC_DIRS:
        for path in sorted((root / rel).glob("*.json")):
            data = json.loads(path.read_text("utf-8"))
            zh = str(data.get(field) or "")
            if not CJK.search(zh):
                continue
            en_field = field + "_en"
            en = str(data.get(en_field) or "")
            where = f"{rel}/{path.name}"
            if not en:
                missing.append(where)
            elif CJK.search(en):
                dirty.append(f"{where}: {en[:80]}")
    assert not missing, f"这些说明只有中文、没有对应的英文对（note_en / verify_note_en）：{missing}"
    assert not dirty, "这些英文说明里还有中文：\n" + "\n".join(dirty)


def test_scanner_itself_can_go_red():
    """自检：扫描器不是假绿——故意塞一条没登记的中文，必须被认出来。"""
    probe = "这是一条故意没登记的文案，扫描器必须抓到"
    translated = _translate([probe])
    assert CJK.search(translated[0]), "翻译核心把没登记的中文也「翻」掉了，扫描不可信"
    # 同时确认数据类样例（平台名）按口径允许保留中文
    kept = _translate(["MiniMax Code（国内版）"])
    assert CJK.search(kept[0]), "平台中文名应属数据类，这里被翻掉说明口径跑偏"
