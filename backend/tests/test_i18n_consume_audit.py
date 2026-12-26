"""消耗闸 / 每日账目自检 / 凭据续期：前端词条覆盖与未知 code 兜底自检。

中文是面板的源语言：页面模板里直接写中文，英文界面由 frontend/dist/js/i18n-en.js
按「中文原文 -> English」翻译。这里锁三件事：

1. 本批新增的消耗闸、daily-audit、凭据续期文案，在英文字典里都有条目；
2. 这些中文原文真的出现在前端源码里（防止只加词条、模板没用上）；
3. labels.js 对已知 code / reason / source / renew_owner 都有文案，未知值落到兜底，
   绝不把原始 code 直接显示给用户。
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
DICT_FILE = DIST / "js" / "i18n-en.js"
CORE_FILE = DIST / "js" / "i18n.js"
LABELS_FILE = DIST / "js" / "labels.js"

CONSUME_KEYS = [
    "任务消耗闸", "不划算跳过", "等待平台确认", "库存查询失败", "权益已领完",
    "会话执行失败", "平台暂未确认", "缺少会话 ID", "登录态已续期", "写入结果未知",
    "每日消耗上限", "今日已消耗", "积分 / 账号",
    "是否划算", "预计净得", "划算", "不划算", "不限",
]

AUDIT_KEYS = [
    "每日账目自检", "每日账目自检读取失败：", "本地流水净额与平台余额变化对账（只读）",
    "检查账号", "异常", "有平台差额", "阈值", "今天没有账目异常",
    "今日余额", "上一快照日", "上一快照", "上一来源",
    "平台变化", "本地净额", "不含校准", "差额",
    "今日无余额快照", "缺少上一快照", "差额超阈值", "含余额校准", "其他原因",
    "正常", "有异常", "其他来源",
    "平台上报", "余额接口", "签到后余额", "余额采样", "历史快照", "手工记录",
]

CREDENTIAL_KEYS = [
    "凭据续期", "续期归属", "续期方式", "客户端续期", "aiControl 自动续期",
    "不自动续期", "自动续期", "本地同步", "客户端托管", "不支持续期",
    "已失效", "未知归属", "未知状态", "小时",
]

ALL_KEYS = CONSUME_KEYS + AUDIT_KEYS + CREDENTIAL_KEYS


def _dictionary():
    text = DICT_FILE.read_text("utf-8")
    prefix = "window.AIC_I18N_EN = "
    assert text.count(prefix) == 1 and text.rstrip().endswith(";")
    return json.loads(text[text.index(prefix) + len(prefix):text.rstrip().rfind(";")])


def _sources():
    files = [DIST / "index.html", *(DIST / "js").rglob("*.js")]
    return "\n".join(f.read_text("utf-8") for f in files
                     if f.name not in ("i18n-en.js", "i18n.js"))


def test_all_new_keys_have_english_entries():
    exact = _dictionary()["exact"]
    missing = [key for key in ALL_KEYS if not str(exact.get(key, "")).strip()]
    assert not missing, f"英文字典缺少这些词条：{missing}"


def test_all_new_keys_are_actually_referenced_in_the_frontend():
    src = _sources()
    missing = [key for key in ALL_KEYS if key not in src]
    assert not missing, f"这些词条只写进了字典、页面模板里没有引用：{missing}"


def test_templates_reference_backend_fields():
    """新字段/新 code 必须在页面模板里有落点，不能只存在于字典。"""
    wanted = {
        "pages/qwen-tasks.js": ["consume_gate", "consume_cap", "consumed_today", "每日消耗上限", "今日已消耗"],
        "js/app.js": ["worthwhile", "expected_net_points", "blocked_by", "consume_cap"],
        "pages/task-visual.js": ["creditsDailyAudit", "prev_source", "local_net_ex_adjust", "reasons", "每日账目自检"],
        "pages/accounts.js": ["credentialExpiry", "renew_owner", "renew_capability", "renewCapabilityText"],
        "js/api.js": ["creditsDailyAudit", "credentialExpiry"],
    }
    failures = []
    for rel, needles in wanted.items():
        path = DIST / rel if rel.startswith("js/") else DIST / "js" / rel
        text = path.read_text("utf-8")
        missing = [needle for needle in needles if needle not in text]
        if missing:
            failures.append(f"{rel}: {missing}")
    assert not failures, "；".join(failures)


@pytest.mark.skipif(shutil.which("node") is None, reason="没装 node：跑不了 labels.js 的兜底断言")
def test_code_labels_cover_known_values_and_fall_back_for_unknown(tmp_path):
    script = tmp_path / "run-labels.js"
    script.write_text(
        "globalThis.window = globalThis;\n"
        + DICT_FILE.read_text("utf-8") + "\n"
        + CORE_FILE.read_text("utf-8") + "\n"
        + LABELS_FILE.read_text("utf-8") + "\n"
        + r"""
const assert = require('assert');
const L = window.AIC_LABELS;
// 任务结果 code：两个新 code 必须有中文标签，未知 code 不能原样透出
assert.strictEqual(L.taskCodeText('consume_cap'), '任务消耗闸');
assert.strictEqual(L.taskCodeText('not_worthwhile'), '不划算跳过');
assert.strictEqual(L.taskCodeText('a_brand_new_code'), '其他原因');
assert.notStrictEqual(L.taskCodeText('a_brand_new_code'), 'a_brand_new_code');
// daily-audit reasons：每个已知枚举都要有文案，未知走兜底
for (const [code, text] of Object.entries({
  no_snapshot: '今日无余额快照',
  no_prev_snapshot: '缺少上一快照',
  diff_over_threshold: '差额超阈值',
  has_adjust: '含余额校准',
})) assert.strictEqual(L.auditReasonText(code), text, code);
assert.strictEqual(L.auditReasonText('future_reason'), '其他原因');
// prev_source / today_source 的来源枚举
assert.strictEqual(L.auditSourceText('reported'), '平台上报');
assert.strictEqual(L.auditSourceText('balance_api'), '余额接口');
assert.strictEqual(L.auditSourceText('balance_sample'), '余额采样');
assert.strictEqual(L.auditSourceText('future_source'), '其他来源');
// 凭据续期归属：client_managed -> 客户端托管 / renew_owner=client -> 客户端续期
assert.strictEqual(L.renewOwnerText('client'), '客户端续期');
assert.strictEqual(L.renewOwnerText('aiControl'), 'aiControl 自动续期');
assert.strictEqual(L.renewOwnerText('future_owner'), '未知归属');
assert.strictEqual(L.renewCapabilityText('client_managed'), '客户端托管');
assert.strictEqual(L.renewCapabilityText('local_sync'), '本地同步');
assert.strictEqual(L.renewCapabilityText('future_capability'), '其他原因');
// 中英两种语言：中文原文 + 英文字典都要能出文案
const { t } = window.AIC_I18N_CORE;
assert.strictEqual(t('任务消耗闸'), 'Task consumption gate');
assert.strictEqual(t('每日账目自检'), 'Daily ledger audit');
assert.strictEqual(t('上一来源'), 'Previous source');
assert.strictEqual(t('不含校准'), 'Excl. adjustments');
assert.strictEqual(t('客户端托管'), 'Client-managed');
assert.strictEqual(t('客户端续期'), 'Renewed by client');
assert.strictEqual(t('其他原因'), 'Other reason');
""",
        encoding="utf-8",
    )
    out = subprocess.run([shutil.which("node"), str(script)], capture_output=True, text=True,
                         encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
