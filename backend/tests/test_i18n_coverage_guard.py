"""i18n 英文覆盖守护：自动枚举 + 全量断言（2026-12-30）。

为什么有这条（补 test_i18n_audit_scan 的漏洞）：2026-12-30 拓凭据续期卡片时发现，单 credential_watch
能拼出的 13 句原因里有 11 句在英文界面仍是中文——而按样本抽查的 AUDITED_RENDERED 只钉住了审计当天
手写的那十几句样，写出一句新的（或改一下阈值 / 平台名）就漏了。抽查永远追不上分支数，所以这里改成
**从源码枚举**：

  1. 后端双语词条表（report_text / daily_report_text / doctor_text / credential_weekly …）——
     用 AST 扫全 backend/app，凡是「模块级字典、值又是 {zh, en}」的表都当成词条表，
     code 与英文都从源码读，不手抄清单；
  2. 后端「code → 中文标签」的映射（告警类型 / 失败根因 / 演练状态 / 常驻作业 / 周报三张英文表）——
     要求有配对的英文映射，且英文侧不含中日韩字符；
  3. 运行时拼出来的整句（凭据续期卡片的状态原因、下一步、客户端托管快照说明、活性原因、
     人工动作提示）——把 credential_watch / credential_probe 里那几个纯函数按**入参矩阵**
     全部驱动一遍，收集实际会产生的中文整句，逐句过翻译核心 t() 必须变英文；
  4. 前端 js/i18n.js 的词条表（TEXT / CRED_LIVENESS_TEXT / ALERT_TEXT / FAIL_TEXT …）——
     值就是界面上会出现的中文，全部过 t()；
  5. 翻译属性表（title / placeholder / aria-label / alt / label）——optgroup 就靠 label，
     掉一个就白翻。

口径：中文是这个项目的源语言，这里只查英文那一侧；中文原文一个字都不改。
认不出的 code 兜底必须是 ASCII。

反「假绿」：每张枚举面都有自己的最小条数，枚举不出东西（正则 / AST 走偏了）直接红，
不会因为「0 条缺失」而通过；另有两条自检用人为删掉词条的数据证明断言真会响。
"""
import ast
import json
import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
APP = BACKEND / "app"
DIST = BACKEND.parent / "frontend" / "dist"
DICT_FILE = DIST / "js" / "i18n-en.js"
CORE_FILE = DIST / "js" / "i18n.js"

#: 中日韩字符（含假名 / 谚文：漏进来同样算没翻）
CJK = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]")

#: 后端词条表里「刻意给空英文」的 code：(模块, code)。理由写在旁边，不许默默跳过。
EMPTY_EN_BY_DESIGN = {
    # 体检报告「凭据」节的原因句：英文侧整句不引用后端给的中文原因（doctor.cred.line 的英文模板
    # 自己写一句人话），所以这条只管中文，见 services/doctor_text.py 的表注。
    ("doctor_text", "doctor.cred.reason"),
}

#: 只在内部流转、不面向用户的 code：(模块, code)。放进来要写清为什么不给人看。
INTERNAL_CODES = {
    # report_text.mlist 的伪 code：它不是一条词条，是「把若干条拼起来」的构造标记，
    # 渲染在 render() 里特判，永远不会被当成文案查表。
    ("report_text", "__list__"),
}

#: 英文界面里允许出现中文的整句（只放「刻意保留中文」的，并写清理由）
ALLOW_CJK_SENTENCES = {
    # 语言切换：英文界面里也要让人看到「中文」两个字，否则找不到切回去的路
    "语言 / Language", "语言", "中文",
}

#: 各枚举面的最小条数：低于它说明枚举本身坏了（不是「都翻好了」）
MIN_COUNTS = {
    "tables": 300,             # 后端双语词条表的 code 总数
    "label_maps": 20,          # 配对的中文标签映射的 code 总数
    "reason_codes": 15,        # credential_watch 能给出的原因码
    "next_actions": 4,         # credential_watch 能给出的下一步动作码
    "frontend_entries": 200,   # 前端词条（TEXT + 活性文案 + 未知状态）的条数
}


# ────────────────────────────────────────────────────── 源码枚举（后端）
def _constant_str(node, consts: dict, all_consts: dict | None = None) -> str:
    """一个字符串字面量节点。

    也认「以模块级字符串常量为 key」的写法：KIND_LABELS 用本模块的 NO_SESSION，
    credential_weekly.KIND_EN 用 cred_alert_center.NO_SESSION——后者靠 all_consts 里的全量常量表解。
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name) and node.id in consts:
        return consts[node.id]
    if isinstance(node, ast.Attribute) and all_consts is not None:
        key = (node.value.id, node.attr) if isinstance(node.value, ast.Name) else None
        if key and key in all_consts:
            return all_consts[key]
    raise ValueError("非字符串常量")


def _eval_map(node, consts: dict, all_consts: dict | None = None):
    """把 dict 字面量求值成 dict（键可以是常量名，值可以是字符串或内层 dict）。"""
    if not isinstance(node, ast.Dict):
        raise ValueError("不是字典字面量")
    out = {}
    for key_node, value_node in zip(node.keys, node.values):
        if key_node is None:                               # {**other}：拼接出来的表不在这里解析
            raise ValueError("字典里有展开语法")
        key = _constant_str(key_node, consts, all_consts)
        if isinstance(value_node, ast.Dict):
            out[key] = _eval_map(value_node, consts, all_consts)
        else:
            out[key] = _constant_str(value_node, consts, all_consts)
    return out


def _module_dicts(path: Path) -> dict:
    """模块里的「名字 → 常量表」字典（AST 求值，不 import、不执行代码）。

    两遍：先收模块级字符串常量（告警类型映射的键就是它们），再把这些常量用在映射表上。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    pairs, consts = [], {}
    for node in tree.body:
        name = value = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name, value = node.targets[0].id, node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name, value = node.target.id, node.value
        if not name or value is None or name.startswith("_"):
            continue
        pairs.append((name, value))
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            consts[name] = value.value
    all_consts = _global_consts()
    found = {}
    for name, value in pairs:
        try:
            found[name] = _eval_map(value, consts, all_consts)
            continue
        except (ValueError, SyntaxError, TypeError):
            pass
        try:
            found[name] = ast.literal_eval(value)
        except (ValueError, SyntaxError, TypeError):
            continue
    return found


_GLOBAL_CONSTS: dict = {}


def _global_consts() -> dict:
    """全 backend/app 的「(模块名, 常量名) → 字符串」：跨模块引用的枚举键靠它解。"""
    if not _GLOBAL_CONSTS:
        for path in sorted(APP.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in tree.body:
                targets = node.targets if isinstance(node, ast.Assign) else (
                    [node.target] if isinstance(node, ast.AnnAssign) and node.value is not None else [])
                for target in targets:
                    if (isinstance(target, ast.Name) and isinstance(node.value, ast.Constant)
                            and isinstance(node.value.value, str)):
                        _GLOBAL_CONSTS[(path.stem, target.id)] = node.value.value
    return _GLOBAL_CONSTS


@lru_cache(maxsize=1)
def _bilingual_tables() -> dict:
    """{(模块名, code): {zh, en}}：扫全 backend/app，凡是值带 zh / en 的模块级字典都算词条表。"""
    out = {}
    modules = set()
    for path in sorted(APP.rglob("*.py")):
        for name, value in _module_dicts(path).items():
            if not isinstance(value, dict) or not value:
                continue
            pairs = list(value.values())
            if not all(isinstance(item, dict) and ("zh" in item or "en" in item) for item in pairs):
                continue
            modules.add(path.stem)
            del name
            for code, entry in value.items():
                out[(path.stem, str(code))] = entry
    assert modules, "backend/app 里一个双语词条表都没扫到：AST 枚举坏了"
    return out


def _all_string_maps() -> dict:
    """{(模块名, 表名): {code: 字符串}}：所有模块级「code → 字符串」的字典（标签映射的原料）。"""
    maps = {}
    for path in sorted(APP.rglob("*.py")):
        for name, value in _module_dicts(path).items():
            if isinstance(value, dict) and value and all(isinstance(item, str) for item in value.values()):
                maps[(path.stem, name)] = value
    return maps


#: 中文标签映射 → 它的英文侧在哪儿。配对表不在同一个模块时写在这里（一张映射只登记一次）。
LABEL_PAIRS = {
    ("cred_alert_center", "KIND_LABELS"): ("cred_alert_center", "KIND_LABELS_EN"),
    ("checkin_failure_reason", "REASON_LABELS"): ("doctor_text", "REASON_EN"),
    ("backup_drill_job", "STATE_LABELS"): ("doctor_text", "DRILL_STATE_EN"),
    ("job_overview", "SYSTEM_LABELS"): ("doctor_text", "JOB_EN"),
}

#: 「没有后端配对英文表、英文由前端字典 js/i18n-en.js 出」的中文标签映射：
#: 逐个中文值过 t() 必须变英文。这些多是「后端出中文标签、面板按 DOM 翻译」的老路径。
T_VERIFIED_LABELS = {
    ("backup_drill_job", "CONCLUSION_LABELS"): "演练结论（一致 / 不一致 / 演练失败）由面板按字典翻",
    ("job_overview", "STATUS_TEXT"): "作业状态（成功 / 部分成功 / 失败 / 跳过）由面板按字典翻",
    ("daily_rollup", "BLOCK_LABELS"): "昨日结论三块的块名（凭据 / 备份演练 / 签到与积分）",
}

#: 本身就带英文的映射（表名以 _EN 结尾）：只查英文侧不含中文，code 域由周报用例核。
EN_ONLY_MAPS = {
    ("credential_weekly", "REASON_EN"), ("credential_weekly", "ACTION_EN"), ("credential_weekly", "KIND_EN"),
    ("doctor_text", "REASON_EN"), ("doctor_text", "JOB_EN"), ("doctor_text", "DRILL_STATE_EN"),
    ("report_text", "PLATFORM_EN"), ("cred_alert_center", "KIND_LABELS_EN"),
}


@lru_cache(maxsize=1)
def _label_maps() -> list:
    """[{'module','name','zh','en_module','en_name','en'}]：配对的中文标签映射（含英文侧）。"""
    maps = _all_string_maps()
    assert len(maps) >= 10, f"只扫到 {len(maps)} 张字符串映射表：AST 枚举坏了"
    out = []
    for key, (en_mod, en_name) in LABEL_PAIRS.items():
        zh = maps.get(key)
        assert zh, f"没找到中文标签映射 {key[0]}.{key[1]}：枚举坏了或映射被改名"
        out.append({"module": key[0], "name": key[1], "zh": zh, "en_module": en_mod, "en_name": en_name,
                    "en": maps.get((en_mod, en_name))})
    # 交由前端字典翻的那几张映射也要真存在：映射改名后这条例外就失效了
    for key, reason in T_VERIFIED_LABELS.items():
        assert key in maps, f"没找到 {key[0]}.{key[1]}：枚举坏了或映射被改名"
        assert reason.strip(), f"{key[0]}.{key[1]} 没写为什么交给前端字典翻"
    return out


@lru_cache(maxsize=1)
def _t_verified_labels() -> dict:
    """{标识: [中文标签]}：英文由 i18n-en.js 出，逐个值过 t() 必须变英文。"""
    maps = _all_string_maps()
    out = {}
    for key in T_VERIFIED_LABELS:
        for code, text in maps[key].items():
            out.setdefault(f"{key[0]}.{key[1]}[{code}]", []).append(text)
    assert out, "T_VERIFIED_LABELS 一个标签都没取到：枚举坏了"
    return out


@lru_cache(maxsize=1)
def _reason_codes() -> dict:
    """驱动 credential_watch 的纯函数矩阵，收集「原因码 → 实际会渲染出来的中文整句」。

    为什么用矩阵而不是手抄：这些原因句是 f-string 加分支拼出来的（阈值、平台、有没有客户端
    auth 文件都影响措辞），只钉住审计当天手写的几个样，改一下阈值或平台名就漏。这里把入参空间
    穷举一遍，分支新增时自然多出新的句子。
    """
    from app.services import credential_probe, credential_watch

    now_ts = 1_798_000_000.0            # 钉一个固定时刻：「剩约 N 小时」这类句子才稳定
    hour = 3600.0
    samples = {}
    blocks = _block_reasons()
    aux = _AUX_SENTENCES.setdefault("notes", {})       # 拼在原因句后面的附加说明，单独核（不是原因码）

    def add(code, text):
        text = str(text or "").strip()
        if text:
            samples.setdefault(str(code), set()).add(text)

    for access in (None, now_ts - 5 * hour, now_ts + 3 * hour):
        for read in (True, False):
            for from_client in (True, False):
                info = {"_access_exp": access, "_client_snapshot_read": read,
                        "_access_from_client": from_client, "renew_capability": "client_managed",
                        "renewable": False, "renew_block_reason": ""}
                _, code, text = credential_watch._client_managed_state(info, now_ts)
                add(code, text)

    for access in (None, now_ts - 5 * hour, now_ts + 5 * hour):
        for pointer in (True, False):
            for mtime in (0.0, now_ts - 9 * hour, now_ts + 2 * hour):
                info = {"renew_capability": "local_sync", "_client_pointer": "p" if pointer else "",
                        "_access_exp": access, "_client_snapshot_ts": mtime}
                note = credential_watch._client_snapshot_note(info, now_ts)
                if note:
                    aux.setdefault("client_snapshot_note", set()).add(note)

    for cred_state in ("missing", "invalid", "ok"):
        for status in ("active", "expired"):
            for probe in (None, {"state": credential_probe.REVOKED, "reason": ""}):
                for cap in ("auto", "client_managed", "local_sync", "read_only"):
                    for renewable in (True, False):
                        for access in (None, now_ts - 3 * hour, now_ts + 5 * hour, now_ts + 500 * hour):
                            for refresh in (None, now_ts - 3 * hour, now_ts + 5 * hour):
                                for recent in (None,
                                               {"started_at": "2026-12-30T06:00:00", "code": "401"},
                                               {"started_at": "2026-12-30T06:00:00", "code": ""}):
                                    for issued in ("", "2026-10-01T00:00:00"):
                                        for days, last_ok, live in ((None, "", 0), (5.0, "", 3.0),
                                                                    (5.0, "2026-12-25T08:00:00", 3.0)):
                                            a = {"id": 1, "alias": "测试号", "platform": "workbuddy",
                                                 "status": status, "credential_issued_at": issued}
                                            info = {"renewable": renewable, "_access_exp": access,
                                                    "_refresh_exp": refresh, "renew_capability": cap,
                                                    "_client_pointer": "p" if cap in ("client_managed",
                                                                                      "local_sync") else "",
                                                    "_client_snapshot_ts": 0.0,
                                                    "renew_block_reason": blocks[0],
                                                    "_client_snapshot_read": True,
                                                    "_access_from_client": False}
                                            try:
                                                _, code, text = credential_watch._state_for(
                                                    a, {}, cred_state, info, recent, now_ts, 72.0,
                                                    days, last_ok, live, probe)
                                            except Exception as exc:      # noqa: BLE001
                                                pytest.fail(f"_state_for 在矩阵点 ({cap}/{status}) 抛异常：{exc!r}")
                                            add(code, text)

    # 活性原因（连续 N 天没成功鉴权）就是 liveness_stale 这个原因码的正文
    for days, last_at in ((3.0, ""), (12.5, "2026-12-20T08:00:00")):
        add("liveness_stale", credential_probe.liveness_reason(days, last_at, 3.0))

    return {code: sorted(texts) for code, texts in samples.items()}


#: 面板上直接显示、但不是原因码的整句（人工动作提示、客户端快照说明）。_reason_codes 顺手收集。
_AUX_SENTENCES: dict = {}


@lru_cache(maxsize=1)
def _aux_sentences() -> dict:
    """面板上另外两类整句：人工动作提示（按平台各一句）与客户端快照的补充说明。"""
    from app.services import credential_probe

    _reason_codes()                                    # 跑一遍矩阵，顺手把「快照说明」收进 notes
    out = {code: set(texts) for code, texts in _AUX_SENTENCES.get("notes", {}).items()}
    for platform in sorted(credential_probe._CLIENT_HINT):
        for state in ("revoked", "stale", "transient"):
            item = credential_probe.manual_action(platform, state, days=6.0, last_at="2026-12-24T08:00:00")
            if isinstance(item, dict) and item.get("label"):
                out.setdefault(f"manual_action.{state}.{platform}", set()).add(item["label"])
    return {code: sorted(texts) for code, texts in out.items()}


def _block_reasons() -> list:
    """renew_capability_for 里的「本处只读 / 不续期」原因（第三步句子的嵌入部分）。

    从源码取：那条句子的英文要靠正则把原因一起翻掉，原因换个字就得跟着补词条，所以不许在测试
    里手写几条差不多的中文充当样本。
    """
    tree = ast.parse((APP / "services" / "credential_watch.py").read_text(encoding="utf-8"))
    reasons = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or node.name != "renew_capability_for":
            continue
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Return) or not isinstance(sub.value, ast.Tuple):
                continue
            if len(sub.value.elts) < 2:
                continue
            second = sub.value.elts[1]
            if isinstance(second, ast.Constant) and isinstance(second.value, str):
                reasons.append(second.value)
            elif isinstance(second, ast.JoinedStr):
                # f-string：占位部分换成真实形状的样值（客户端 / 平台名是数据，句子结构才是要翻的部分）
                parts = [piece.value if isinstance(piece, ast.Constant) else "WorkBuddy 客户端"
                         for piece in second.values]
                joined = "".join(parts).strip()
                if joined:
                    reasons.append(joined)
    assert reasons, "没从 renew_capability_for 里取到任何原因句：AST 枚举坏了"
    return [reason for reason in dict.fromkeys(reasons) if reason]


@lru_cache(maxsize=1)
def _next_actions() -> dict:
    """驱动 _next_step_for 的矩阵，收集「下一步动作码 → 中文说明」。

    block_reason 也一起穷举：只读 / 不支持续期那几种说法会把原因原样嵌进句子
    （「本处只读（原因）；…」），英文要连原因一起翻出来，所以原因换个字就得补词条。
    """
    from app.services import credential_watch

    samples = {}
    for state in ("ok", "expiring_soon", "expired"):
        for cap in ("auto", "client_managed", "local_sync", "read_only"):
            for pointer in (True, False):
                for reason in _block_reasons():
                    for reason_code in ("", "no_credential", "invalid_credential", "liveness_stale"):
                        info = {"renew_capability": cap, "renew_block_reason": reason,
                                "renewable": False, "_client_pointer": "p" if pointer else ""}
                        action, label = credential_watch._next_step_for(
                            state, info, {"platform": "workbuddy"}, reason_code)
                        text = str(label or "").strip()
                        if text:
                            samples.setdefault(str(action), set()).add(text)
    return {code: sorted(texts) for code, texts in samples.items()}


@lru_cache(maxsize=1)
def backend_chinese_strings() -> frozenset:
    """后端会显示给用户的中文全集（词条表 zh 侧 + 运行时整句 + 标签映射）。

    给 tests/test_i18n.py 的「字典里有没有死条目」检查用：那边的白名单（RUNTIME_JOINED /
    BACKEND_ORIGIN）是手抄的，漏一个就红；这里改成从源码枚举，谁也不用再抄第二份。
    """
    texts = set()
    for entry in _bilingual_tables().values():
        zh = entry.get("zh")
        if isinstance(zh, str) and zh:
            texts.add(zh)
    for mapping in (_reason_codes(), _aux_sentences(), _next_actions(), _t_verified_labels()):
        for items in mapping.values():
            texts.update(items)
    for item in _label_maps():
        texts.update(item["zh"].values())
    for reason in _block_reasons():
        texts.add(reason)
    vocab = _probe_vocabulary()
    texts.update(vocab["clients"])
    texts.update(vocab["acts"])
    # 快照说明里「两条恢复路径：…」那半句单独登记成词条，长句本身不是 key
    for note in _aux_sentences().get("client_snapshot_note", []):
        texts.update(part for part in note.split("；") if part)
        if "两条恢复路径：" in note:
            texts.add("两条恢复路径：" + note.split("两条恢复路径：", 1)[1])
    assert texts, "后端枚举出 0 条中文：枚举坏了"
    return frozenset(texts)


def _probe_vocabulary() -> dict:
    """credential_probe 里写死的人工动作话术：{"clients": …, "acts": …}（面板上照原样显示）。"""
    from app.services import credential_probe

    return {
        "clients": {client for client, _ in credential_probe._CLIENT_HINT.values()}
                   | {credential_probe._DEFAULT_HINT[0]},
        "acts": {act for _, act in credential_probe._CLIENT_HINT.values()}
                | set(credential_probe._ACTION_TEXT.values()) | {credential_probe._DEFAULT_HINT[1]},
    }


# ────────────────────────────────────────────────────── 源码枚举（前端）
_NODE_RUNNER = r"""
const fs = require('fs');
const [dictPath, corePath, itemsPath] = process.argv.slice(2);
const src = fs.readFileSync(corePath, 'utf8');
const TICK = String.fromCharCode(96);

// 从 i18n.js 里把一张 const 表原样取出来（跳过字符串与注释里的花括号），再 eval 成对象。
// 不手写解析：表里既有 '{n} 天前' 这种带花括号的字符串，也有 /* */ 注释。
function grab(name) {
  const head = new RegExp('const\\s+' + name + '\\s*=\\s*').exec(src);
  if (!head) return null;
  const after = head.index + head[0].length;
  const start = src[after] === '{' ? after : src.indexOf('{', after);
  let depth = 0, quote = null;
  for (let j = start; j < src.length; j += 1) {
    const ch = src[j];
    if (quote) {
      if (ch === '\\') { j += 1; continue; }
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'" || ch === TICK) { quote = ch; continue; }
    if (ch === '/' && src[j + 1] === '/') { const nl = src.indexOf('\n', j); j = nl < 0 ? src.length : nl; continue; }
    if (ch === '/' && src[j + 1] === '*') { const end = src.indexOf('*/', j + 2); j = end < 0 ? src.length : end + 1; continue; }
    if (ch === '{') depth += 1;
    else if (ch === '}') { depth -= 1; if (depth === 0) return src.slice(start, j + 1); }
  }
  return null;
}

const tables = {};
for (const name of ['TEXT', 'ALERT_TEXT', 'FAIL_TEXT', 'CRED_LIVENESS_TEXT', 'ALERT_FALLBACK', 'FAIL_FALLBACK']) {
  const block = grab(name);
  tables[name] = block ? eval('(' + block + ')') : null;
}
const attrsMatch = /const ATTRS = \[([^\]]*)\]/.exec(src);
const attrs = attrsMatch ? eval('([' + attrsMatch[1] + '])') : [];

globalThis.window = globalThis;
eval(fs.readFileSync(dictPath, 'utf8'));
eval(fs.readFileSync(corePath, 'utf8'));
const core = window.AIC_I18N_CORE;
const items = JSON.parse(fs.readFileSync(itemsPath, 'utf8'));
const translated = {};
for (const item of items) translated[item] = core.t(item);
process.stdout.write(JSON.stringify({ tables, attrs, translated }));
"""


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("没装 node：翻译核心 t() 是 JS，跑不了")
    return node


def _run_node(tmp_path: Path, items) -> dict:
    """把前端词条表 + 待判中文一起交给 node：要表也要 t() 的结果（一次进程两种用途）。"""
    runner = tmp_path / "guard.js"
    runner.write_text(_NODE_RUNNER, encoding="utf-8")
    payload = tmp_path / "items.json"
    payload.write_text(json.dumps(sorted(set(items)), ensure_ascii=False), "utf-8")
    out = subprocess.run([_node(), str(runner), str(DICT_FILE), str(CORE_FILE), str(payload)],
                         capture_output=True, text=True, encoding="utf-8", timeout=180)
    assert out.returncode == 0, out.stderr[:2000]
    return json.loads(out.stdout)


def _js_block(src: str, name: str) -> str:
    """i18n.js 里某张 const 表的花括号范围（跳过字符串里的花括号）。"""
    head = re.search(r"const\s+" + name + r"\s*=\s*", src)
    assert head, f"i18n.js 里找不到 {name} 表：枚举坏了"
    start = src.index("{", head.end())
    depth = 0
    quote = None
    i = start
    while i < len(src):
        ch = src[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "'\"" + chr(96):
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return src[start:i + 1]
        i += 1
    raise AssertionError(f"{name} 表没有闭合：枚举坏了")


#: 词条模板里的占位符 → 样值：面板渲染时这些位置已经是真数据，所以要先填上再判翻译
_PARAM_SAMPLES = {"n": "2", "m": "2", "h": "2", "at": "2026-12-29 08:00", "reason": "timeout",
                  "client": "WorkBuddy", "platform": "WorkBuddy", "kind": "expired", "alias": "acct",
                  "name": "task", "date": "2026-12-29", "days": "3", "fails": "2", "retry_at": "08:00",
                  "hours": "2", "action": "renew", "result": "ok", "family": "zhipu", "kind_expected": "plan",
                  "plan": "Start", "provider": "z.ai", "actual": "plan", "expected": "plan",
                  "step": "1", "text": "text", "label": "label", "who": "acct", "what": "x",
                  "index": "1", "diff": "+2", "title": "x", "advice": "x"}


def _fill_params(template: str) -> str:
    """把 {name} 换成样值：面板渲染时占位符早已被真数据替换，模板本身不需要单独有条目。"""
    return re.sub(r"\{(\w+)\}", lambda match: _PARAM_SAMPLES.get(match.group(1), "2"), template)


def _frontend_entries() -> dict:
    """前端词条：{表名: {code: 中文}}。值就是界面上会出现的文字（占位符先填样值）。"""
    src = CORE_FILE.read_text(encoding="utf-8")
    out = {}
    for name in ("TEXT", "CRED_LIVENESS_TEXT"):
        entries = {}
        for match in re.finditer(r"[\"']?([\w.]+)[\"']?\s*:\s*'((?:[^'\\]|\\.)*)'", _js_block(src, name)):
            value = _fill_params(match.group(2).replace("\\'", "'"))
            if CJK.search(value):
                entries[match.group(1)] = value
        out[name] = entries
    unknown = re.search(r"const UNKNOWN_CODE_TEXT = '((?:[^'\\]|\\.)*)'", src)
    if unknown:
        out["UNKNOWN_CODE_TEXT"] = {"UNKNOWN_CODE_TEXT": unknown.group(1)}
    return out


# ────────────────────────────────────────────────────── 枚举非空（反假绿）
def test_enumeration_finds_every_surface():
    """每一张枚举面都得真扫出东西来；枚举走偏（0 条）时必须红，不能因为「0 条缺失」而通过。"""
    counts = {
        "tables": len(_bilingual_tables()),
        "label_maps": sum(len(item["zh"]) for item in _label_maps()),
        "reason_codes": len(_reason_codes()),
        "next_actions": len(_next_actions()),
        "frontend_entries": sum(len(entries) for entries in _frontend_entries().values()),
    }
    short = {name: (counts[name], MIN_COUNTS[name]) for name in MIN_COUNTS if counts[name] < MIN_COUNTS[name]}
    assert not short, f"枚举条数低于下限（枚举坏了，不是「都翻好了」）：{short}"


# ────────────────────────────────────────────────────── 后端词条表
def test_backend_message_tables_are_english_on_the_en_side():
    """后端每张双语词条表的每个 code 都要有英文，且英文里不许夹中文。"""
    missing, leaks = [], []
    for (module, code), entry in _bilingual_tables().items():
        if (module, code) in INTERNAL_CODES:
            continue
        en = entry.get("en")
        if (module, code) in EMPTY_EN_BY_DESIGN:
            assert en == "", f"{module}: {code} 已按设计豁免空英文，却被填了 {en!r}"
            continue
        if not en:
            missing.append(f"{module} :: {code}")
        elif CJK.search(str(en)):
            leaks.append(f"{module} :: {code} -> {en}")
    assert not missing, (f"后端词条表有 {len(missing)} 个 code 没英文（新加文案请补 en）：\n"
                         + "\n".join(missing[:40]))
    assert not leaks, f"后端词条表的英文侧夹了中文（{len(leaks)} 条）：\n" + "\n".join(leaks[:40])


def test_backend_label_maps_have_english_partners():
    """code → 中文标签的映射，每个 code 都要有英文对应物（配对映射或同源英文表）。"""
    problems = []
    for item in _label_maps():
        en = item["en"]
        if en is None:
            problems.append(f"{item['module']}.{item['name']} 的英文侧 {item['en_module']}.{item['en_name']} 不存在")
            continue
        for code, text in item["zh"].items():
            english = en.get(code)
            if not english:
                problems.append(f"{item['module']}.{item['name']}[{code}] -> {text} 缺英文"
                                f"（{item['en_module']}.{item['en_name']}）")
            elif CJK.search(str(english)):
                problems.append(f"{item['module']}.{item['name']}[{code}] 的英文里有中文 -> {english}")
    assert not problems, f"标签映射缺英文（{len(problems)} 条）：\n" + "\n".join(problems[:40])


def test_en_only_maps_are_english():
    """本身就是英文的映射（REASON_EN / JOB_EN / PLATFORM_EN …）不许夹中文。"""
    maps = _all_string_maps()
    problems = []
    for key in sorted(EN_ONLY_MAPS):
        table = maps.get(key)
        assert table, f"没找到英文表 {key[0]}.{key[1]}：枚举坏了或表被改名"
        for code, text in table.items():
            if CJK.search(str(text)):
                problems.append(f"{key[0]}.{key[1]}[{code}] -> {text}")
    assert not problems, f"英文表里夹了中文（{len(problems)} 条）：\n" + "\n".join(problems[:40])


def test_weekly_reason_action_kind_en_covers_every_code():
    """周报三张英文表要覆盖 credential_watch 真能给出的码，否则周报里会印「reason code x」。"""
    from app.services import cred_alert_center, credential_weekly

    reasons = set(_reason_codes())
    reasons.add("external_session_expiring")           # 巡检侧独立码（由 external_advisory 给）
    actions = set(_next_actions())
    # 周报摘要只印凭据类的四种事件；系统级告警（演练 / 签到连续失败 / 周报失败）走另一张 KIND_LABELS_EN
    kinds = set(credential_weekly.CRED_KINDS)
    assert kinds <= set(cred_alert_center.KIND_LABELS), "周报的凭据类 kind 不在告警中心那张表里"

    problems = [f"credential_weekly.REASON_EN 缺 {code}" for code in sorted(reasons - set(credential_weekly.REASON_EN))]
    problems += [f"credential_weekly.ACTION_EN 缺 {code}"
                 for code in sorted(actions - set(credential_weekly.ACTION_EN))]
    problems += [f"credential_weekly.KIND_EN 缺 {code}" for code in sorted(kinds - set(credential_weekly.KIND_EN))]
    assert not problems, "周报英文表没覆盖全：\n" + "\n".join(problems[:40])


# ────────────────────────────────────────────────────── 运行时整句
def _leaks(tmp_path, mapping: dict, allow=()):
    """{标识: [中文整句]} → 缺英文的条目清单（逐标识、逐句）。

    拿不到翻译结果也算缺（不让「没查过」被当成「翻好了」）。
    """
    flat = sorted({text for texts in mapping.values() for text in texts})
    translated = _run_node(tmp_path, flat)["translated"]
    out = []
    for ident, texts in mapping.items():
        for text in texts:
            if text in allow:
                continue
            english = translated.get(text)
            if english is None:
                out.append(f"{ident} :: {text} -> （没有翻译结果）")
            elif CJK.search(english):
                out.append(f"{ident} :: {text}")
    return out


def test_credential_reason_sentences_have_english(tmp_path):
    """凭据续期卡片 / 巡检的每条原因（含阈值、平台、客户端快照等分支）在英文界面必须是英文。"""
    mapping = _reason_codes()
    assert len(mapping) >= MIN_COUNTS["reason_codes"], f"原因码只枚举到 {len(mapping)} 个：矩阵坏了"
    leaks = _leaks(tmp_path, mapping, ALLOW_CJK_SENTENCES)
    assert not leaks, f"这些原因句在英文界面仍是中文（{len(leaks)} 条）：\n" + "\n".join(leaks[:30])


def test_aux_panel_sentences_have_english(tmp_path):
    """面板另外两类整句（人工动作提示、客户端快照说明）也要有英文：它们直接显示在账号详情里。"""
    mapping = _aux_sentences()
    assert len(mapping) >= 10, f"附加整句只枚举到 {len(mapping)} 组：矩阵坏了"
    leaks = _leaks(tmp_path, mapping, ALLOW_CJK_SENTENCES)
    assert not leaks, f"这些面板整句在英文界面仍是中文（{len(leaks)} 条）：\n" + "\n".join(leaks[:30])


def test_frontend_translated_labels_have_english(tmp_path):
    """后端出中文标签、英文由前端字典出的那几张映射：逐个值过 t() 必须变英文。"""
    leaks = _leaks(tmp_path, _t_verified_labels(), ALLOW_CJK_SENTENCES)
    assert not leaks, f"这些后端标签在英文界面仍是中文（{len(leaks)} 条）：\n" + "\n".join(leaks[:30])


def test_credential_next_step_labels_have_english(tmp_path):
    """下一步动作说明（本处只读 / 客户端托管 / 需要人工重登 …）也要有英文。"""
    mapping = _next_actions()
    assert len(mapping) >= MIN_COUNTS["next_actions"], f"下一步动作只枚举到 {len(mapping)} 个：矩阵坏了"
    leaks = _leaks(tmp_path, mapping, ALLOW_CJK_SENTENCES)
    assert not leaks, f"这些下一步说明在英文界面仍是中文（{len(leaks)} 条）：\n" + "\n".join(leaks[:30])


# ────────────────────────────────────────────────────── 前端
def test_frontend_text_entries_have_english(tmp_path):
    """i18n.js 的词条表（TEXT / CRED_LIVENESS_TEXT / 未知状态）：每个中文值都要翻得出来。"""
    entries = _frontend_entries()
    mapping = {f"{table}.{code}": [value] for table, items in entries.items() for code, value in items.items()}
    assert len(mapping) >= MIN_COUNTS["frontend_entries"], f"前端词条只枚举到 {len(mapping)} 条：枚举坏了"
    leaks = _leaks(tmp_path, mapping, ALLOW_CJK_SENTENCES)
    assert not leaks, f"前端词条没有英文（{len(leaks)} 条）：\n" + "\n".join(leaks[:30])


def test_frontend_bilingual_tables_are_english_on_the_en_side(tmp_path):
    """ALERT_TEXT / FAIL_TEXT 这两张双语表：每个 code 都要有 en，且 en 侧不许夹中文。"""
    tables = _run_node(tmp_path, [])["tables"]
    problems = []
    total = 0
    for name in ("ALERT_TEXT", "FAIL_TEXT"):
        table = tables.get(name)
        assert table, f"没从 i18n.js 取到 {name}：枚举坏了"
        for code, entry in table.items():
            assert isinstance(entry, dict), f"{name}[{code}] 不是 zh/en 双语结构"
            total += 1
            forms = entry.get("en")
            candidates = list(forms.values()) if isinstance(forms, dict) else [forms]
            if not forms or not any(str(form or "").strip() for form in candidates):
                problems.append(f"{name}[{code}] 缺英文")
            for form in candidates:
                if form and CJK.search(str(form)):
                    problems.append(f"{name}[{code}] 的英文里有中文 -> {form}")
    assert total >= 80, f"双语表只枚举到 {total} 个 code：枚举坏了"
    assert not problems, f"前端双语表英文侧不全（{len(problems)} 条）：\n" + "\n".join(problems[:40])


def test_translation_covers_label_attributes(tmp_path):
    """label 属性也要翻（optgroup 分组名就靠它）；掉一个就白翻，所以在这里钉住。"""
    attrs = _run_node(tmp_path, [])["attrs"]
    for name in ("title", "placeholder", "aria-label", "alt", "label"):
        assert name in attrs, f"翻译属性表里没有 {name}：界面上这类文字会漏中文"


# ────────────────────────────────────────────────────── 反假绿：断言真的会响
def test_guard_actually_catches_a_missing_entry():
    """把一条现成的英文词条删掉，检测逻辑必须报出来（证明上面那些断言不是摆设）。"""
    tables = _bilingual_tables()
    module, code = next(key for key in tables
                        if key not in EMPTY_EN_BY_DESIGN and key not in INTERNAL_CODES)
    broken = dict(tables)
    broken[(module, code)] = {"zh": tables[(module, code)]["zh"], "en": ""}

    missing = [f"{mod} :: {c}" for (mod, c), entry in broken.items()
               if (mod, c) not in EMPTY_EN_BY_DESIGN and (mod, c) not in INTERNAL_CODES and not entry.get("en")]
    assert f"{module} :: {code}" in missing, f"删掉 {module}::{code} 的英文后检测逻辑没反应"


def test_reason_matrix_sentences_are_all_chinese():
    """原因句的枚举本身要可信：矩阵产出的每一句都必须是中文（造数据走偏时先红在这里）。"""
    mapping = _reason_codes()
    assert mapping, "原因句枚举是空的：矩阵坏了"
    orphans = [text for texts in mapping.values() for text in texts if not CJK.search(text)]
    assert not orphans, f"枚举到的原因句不是中文（矩阵造数据走偏）：{orphans[:5]}"
