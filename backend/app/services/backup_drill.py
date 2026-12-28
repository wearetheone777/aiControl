"""备份还原演练（只读）：校验备份完整性 → 在临时库里真还原一遍 → 对账。

出发点：备份有了、还原代码也有了，但没人验证过「这份备份真能还原成原来的数据」。这里把它做成一条
随时能跑的动作：

1. 完整性（只读）：逐段核对信封里的 manifest（表清单 / 每段行数 / 每段 sha256）。
   与 backup_service._validate_manifest 的分工：那个在第一个不符处就抛异常（还原时必须立刻停），
   演练要的是一份**完整差异清单**——哪几张表、清单写多少行、实际多少行、差几行、哪几段的 sha 变了。
2. 演练还原（隔离）：真正写库的那一步放在子进程里做（app.tools.backup_drill_worker），
   子进程的 AICTRL_DATA_DIR 指向 tempfile.mkdtemp() 建的一次性目录，config.DB_PATH /
   config.SECRET_KEY_PATH 全在那里面，它连生产库的路径都算不出来。父进程（CLI / 面板接口）
   只读文件、解密、核对 manifest，一行都不写。
3. 对账（差异清单）：子进程还原完，用**导出侧同一套函数**（backup_service._account_rows /
   _history_rows / _proxy_rows …）把临时库读回来，与备份负载逐表比行数、逐表比内容摘要，
   再比关键聚合（账号数、账号按平台分布、签到按日期 / 结果分布、积分流水条数与变更合计、
   动作记录、到期状态、余额快照、任务运行状态），并核对账号 / 任务外键有没有指空的孤儿行。

安全边界（三条，任何情况下都不破）：
1. 不写、不改、不删 backend/data 下的真实库与备份；备份文件只读一遍。
2. 临时目录只删本模块自己 mkdtemp 出来的那一个路径（名字必须以 aicontrol-drill- 开头），
   跑完即删；--keep-temp 只用于人工排查，默认不留。
3. 结论里只出现表名、行数、摘要、聚合数，不含任何凭据字段——凭据只报「能解 / 解不开」的条数。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

from . import backup_service, runlog

# 演练临时目录的前缀：清理时只认自己建的这个前缀
DRILL_PREFIX = "aicontrol-drill-"
# 子进程把结果写在这一行的前缀后面（父进程只认最后一条，别的输出一律忽略）
RESULT_PREFIX = "##DRILL_RESULT##"
CHILD_MODULE = "app.tools.backup_drill_worker"
CHILD_TIMEOUT = 600

# 对账里的聚合名 → 人话（差异清单里用）
FACT_LABELS = {
    "accounts_by_platform": "账号按平台",
    "checkin_by_date": "签到记录按日期",
    "checkin_by_result": "签到记录按结果",
    "action_by_action": "动作记录按动作",
    "expiry_by_status": "积分到期按状态",
    "snapshot_by_day": "余额快照按日期",
    "task_runs_by_status": "任务运行记录按状态",
}
# 标量聚合：名字 → 人话
SCALAR_LABELS = {
    "ledger_entries": "积分流水条数",
    "ledger_change_total": "积分流水变更合计",
    "tokens": "可解凭据条数",
}
# 孤儿行检查：子表.外键 → 父表
ORPHAN_CHECKS = (
    ("checkin_records", "account_id", "accounts"),
    ("point_ledgers", "account_id", "accounts"),
    ("point_expiries", "account_id", "accounts"),
    ("balance_snapshots", "account_id", "accounts"),
    ("balance_samples", "account_id", "accounts"),
    ("action_records", "account_id", "accounts"),
    ("qoder_rotations", "account_id", "accounts"),
    ("task_runs", "task_id", "tasks"),
)


class DrillError(backup_service.BackupError):
    """演练根本没法开始：文件不在、口令不对、备份不是 aiControl 的备份。

    继承 BackupError，接口侧沿用既有的 422 口径（「备份文件不对」与「演练参数不对」是同一类错误）。
    """


# ---------------------------------------------------------------- 读入手

def _resolve(file, restrict_to_backups: bool) -> Path:
    """定位要演练的备份文件。

    restrict_to_backups（接口侧）：只认 backups/ 目录下的**文件名**，不接路径——接口不能变成
    「读服务器上任意文件」的探针。CLI 侧放开：给了绝对 / 相对路径就按路径找，给的是裸文件名
    就先在 backups/ 里找。
    """
    raw = str(file or "").strip()
    if not raw:
        raise DrillError("要演练哪份备份？给 backups/ 下的文件名（接口）或备份文件路径（CLI）")
    if restrict_to_backups:
        name = os.path.basename(raw)
        if name != raw or raw in (".", "..") or "/" in raw or "\\" in raw:
            raise DrillError("接口只演练 backups/ 目录下的文件名，不接受路径")
        path = Path(backup_service.backups_dir()) / name
    else:
        path = Path(os.path.expanduser(raw)).expanduser()
        if not path.is_absolute() and not path.is_file():
            candidate = Path(backup_service.backups_dir()) / raw
            if candidate.is_file():
                path = candidate
    if not path.is_file():
        raise DrillError(f"备份文件不存在：{path}")
    return path


def load_payload(envelope: dict, passphrase: str = "") -> tuple[dict, dict, int]:
    """只读解开一份备份信封，返回 (信封, 负载, 版本)。本机密钥备份用 .secret.key 解，口令备份要口令。"""
    if not isinstance(envelope, dict):
        raise DrillError("备份内容不是一个备份信封（顶层不是 JSON 对象）")
    if envelope.get("format") != backup_service.FORMAT:
        raise DrillError("这不是 aiControl 的备份文件")
    version = backup_service._envelope_version(envelope)
    if version not in backup_service.SUPPORTED_VERSIONS:
        raise DrillError(f"备份版本不认识：{envelope.get('version')}")
    if envelope.get("mode") == "local_key":
        payload = backup_service._auto_payload(envelope)          # 本机密钥，只解密不写盘
    else:
        if not passphrase:
            raise DrillError("这份备份是口令加密的，演练要提供口令（CLI --passphrase / 接口 body.passphrase）")
        payload = backup_service._decrypt(envelope, passphrase)
    if not isinstance(payload, dict):
        raise DrillError("备份内容不完整：解出来不是一个 JSON 对象")
    return envelope, payload, version


# ---------------------------------------------------------------- 完整性（manifest）
def _section(payload: dict, key: str) -> tuple[object, str]:
    """取一段内容并按 manifest 的口径归一（settings / gateway_settings 是对象，其余是数组）。"""
    value = payload.get(key)
    if key in ("settings", "gateway_settings"):
        if value is None:
            return {}, ""
        if not isinstance(value, dict):
            return None, "类型不正确（应为对象）"
        return value, ""
    if key not in payload or value is None:
        return None, ""                                  # 缺失交给调用方报 table_missing，不要当成「0 行」
    if not isinstance(value, list):
        return None, "类型不正确（应为数组）"
    return value, ""


def check_manifest(payload: dict, manifest, envelope_tables=None) -> dict:
    """逐段核对 manifest，返回完整差异清单（不是遇到第一个不符就停）。

    每处不符都带 section（表名 / 段名）、kind、expected（清单值）、actual（实际值）、delta，
    面板与 CLI 直接能说出「哪张表、差多少行」，不用人再去猜。
    """
    sections = list(backup_service._MANIFEST_ORDER)
    problems: list[dict] = []
    checked: list[str] = []

    def add(section: str, kind: str, detail: str, expected=None, actual=None, delta=None) -> None:
        item: dict = {"section": section, "kind": kind, "detail": detail}
        if expected is not None:
            item["expected"] = expected
        if actual is not None:
            item["actual"] = actual
        if delta is not None:
            item["delta"] = delta
        problems.append(item)

    if not isinstance(manifest, dict):
        add("manifest", "missing", "备份信封里没有 manifest 清单，无法核对表清单 / 行数 / sha256")
        return {"ok": False, "algorithm": "", "sections": len(sections), "checked": [], "problems": problems}
    algorithm = str(manifest.get("algorithm") or "")
    if algorithm != "sha256":
        add("manifest", "algorithm", f"清单的校验算法是「{algorithm or '空'}」，只认 sha256")
    counts = manifest.get("counts")
    digests = manifest.get("sha256")
    if not isinstance(counts, dict):
        add("manifest", "missing", "清单缺少 counts（每段应有的行数）")
        counts = {}
    if not isinstance(digests, dict):
        add("manifest", "missing", "清单缺少 sha256（每段应有的内容摘要）")
        digests = {}
    # 负载里内嵌的那一份 manifest 与信封上的那份必须一致（有人解包改行再重封时最容易在这里露出来）
    inner = payload.get("manifest")
    if isinstance(inner, dict) and isinstance(manifest, dict) and inner != manifest:
        add("manifest", "embedded_mismatch", "负载内嵌的 manifest 与信封上的 manifest 不一致（内容被重新封装过）")
    for key in sections:
        value, trouble = _section(payload, key)
        if trouble:
            add(key, "shape", f"{key} {trouble}")
            continue
        if value is None:
            add(key, "table_missing", f"备份里没有清单声明的表 {key}")
            continue
        size = len(value)
        problems_before = len(problems)
        if key not in counts:
            add(key, "count_missing", f"清单里没有 {key} 的行数")
        else:
            expected = counts[key]
            if isinstance(expected, bool) or not isinstance(expected, int):
                add(key, "count", f"{key} 的清单行数不是整数（{expected!r}）")
            elif expected != size:
                delta = size - expected
                add(key, "count",
                    f"{key} 行数与清单不符：清单 {expected} / 实际 {size}（{'少' if delta < 0 else '多'} {abs(delta)} 行）",
                    expected=expected, actual=size, delta=delta)
        if key not in digests:
            add(key, "sha256_missing", f"清单里没有 {key} 的 sha256")
        else:
            digest = digests[key]
            actual_digest = backup_service._sha256_of(value)
            if not isinstance(digest, str) or digest != actual_digest:
                add(key, "sha256",
                    f"{key} 的 sha256 与清单不符（清单 {str(digest)[:12]}… / 实际 {actual_digest[:12]}…，内容被改过或已损坏）",
                    expected=str(digest)[:12], actual=actual_digest[:12])
        if len(problems) == problems_before:
            checked.append(key)
    for key in sorted(set(counts) - set(sections)):
        add(str(key), "count_unknown", f"清单里有备份并不携带的段 {key}")
    for table in backup_service.REQUIRED_V2_TABLES:
        if table not in payload:
            add(table, "table_missing", f"备份缺少 v2 必需表 {table}")
    if envelope_tables is not None:
        if not isinstance(envelope_tables, list) or any(not isinstance(t, str) for t in envelope_tables):
            add("tables", "shape", "信封的表清单 tables 格式不正确（应为字符串数组）")
        else:
            missing = [t for t in backup_service.REQUIRED_V2_TABLES if t not in envelope_tables]
            if missing:
                add("tables", "table_missing", "信封的表清单 tables 缺少 " + "、".join(missing))
    return {"ok": not problems, "algorithm": algorithm or "sha256", "sections": len(sections),
            "checked": checked, "problems": problems}


# ---------------------------------------------------------------- 对账事实

def _group(rows, column: str) -> dict:
    out: dict[str, int] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = row.get(column)
        label = "" if key is None else str(key)
        out[label] = out.get(label, 0) + 1
    return dict(sorted(out.items()))


def _change_total(rows) -> float:
    total = 0.0
    for row in rows:
        if not isinstance(row, dict):
            continue
        value = row.get("change")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        total += float(value)
    return round(total, 2)


def _digest_columns(table: str) -> tuple[str, ...]:
    """内容摘要用哪些列：历史表声明的列，去掉还原时会被改写成本机新 id 的外键。

    account_id / task_id 在还原时经 id_map 映射成新库里的 id（同一个账号换了 id），拿它算摘要必然不等；
    这两列的正确性由孤儿行检查（外键必须都能在父表里找到）负责。
    """
    spec = backup_service.HISTORY_TABLE_BY_NAME[table]
    return tuple(col for col in spec["columns"] if col not in ("account_id", "task_id"))


def _digest_rows(rows, columns) -> str:
    """把一组行按列规范化（键序、分隔符固定）后排序拼起来做 sha256：同一批数据不论行序都得到同一个摘要。"""
    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        items.append(backup_service._canonical_bytes({col: row.get(col) for col in columns}))
    items.sort()
    return hashlib.sha256(b"\n".join(items)).hexdigest()


def _history_facts(history: dict) -> tuple[dict, dict]:
    counts, digests = {}, {}
    for name in backup_service.HISTORY_TABLE_NAMES:
        rows = history.get(name)
        if rows is None:
            continue
        counts[name] = len(rows)
        digests[name] = _digest_rows(rows, _digest_columns(name))
    return counts, digests


def _facts(counts: dict, accounts: list, history: dict, tokens: int) -> dict:
    """两侧共用的「事实」形状：行数 + 关键聚合。摘要另由 _history_facts 提供。"""
    checkin = history.get("checkin_records") or []
    ledgers = history.get("point_ledgers") or []
    return {
        "counts": counts,
        "accounts_by_platform": _group(accounts, "platform"),
        "checkin_by_date": _group(checkin, "checkin_date"),
        "checkin_by_result": _group(checkin, "result"),
        "ledger_entries": len(ledgers),
        "ledger_change_total": _change_total(ledgers),
        "action_by_action": _group(history.get("action_records") or [], "action"),
        "expiry_by_status": _group(history.get("point_expiries") or [], "status"),
        "snapshot_by_day": _group(history.get("balance_snapshots") or [], "day"),
        "task_runs_by_status": _group(history.get("task_runs") or [], "status"),
        "tokens": int(tokens),
    }


def facts_from_payload(payload: dict) -> dict:
    """从备份负载算出「备份里应该有什么」。"""
    accounts = [a for a in (payload.get("accounts") or []) if isinstance(a, dict)]
    settings = payload.get("settings") if isinstance(payload.get("settings"), dict) else {}
    custom = [c for c in (payload.get("custom_platforms") or []) if isinstance(c, dict)]
    gateway_keys = [k for k in (payload.get("gateway_keys") or []) if isinstance(k, dict)]
    gateway_settings = payload.get("gateway_settings") if isinstance(payload.get("gateway_settings"), dict) else {}
    proxies = [p for p in (payload.get("proxies") or []) if isinstance(p, dict)]
    history = {name: payload[name] for name in backup_service.HISTORY_TABLE_NAMES
               if isinstance(payload.get(name), list)}
    counts, digests = _history_facts(history)
    tokens = sum(1 for a in accounts if str(a.get("credential") or "") and not a.get("unreadable"))
    facts = _facts({"accounts": len(accounts), "settings": len(settings), "custom_platforms": len(custom),
                    "gateway_keys": len(gateway_keys), "gateway_settings": len(gateway_settings),
                    "proxies": len(proxies), **counts}, accounts, history, tokens)
    facts["digests"] = digests
    return facts


def db_facts() -> dict:
    """读**当前连接的库**算出与 facts_from_payload 同形的事实。

    只在演练子进程里调用：那里 AICTRL_DATA_DIR / DB_PATH 都指向一次性临时目录。
    刻意复用导出侧那几个函数（_account_rows / _settings_rows / _history_rows / _proxy_rows …）：
    这样「备份里有什么」和「演练库里还原出什么」是同一把尺子量的，不会因为口径不同拿假差异糊弄人。
    """
    accounts = backup_service._account_rows()
    settings = backup_service._settings_rows()
    custom = backup_service._custom_rows()
    gateway_keys = backup_service._gateway_key_rows(True)
    gateway_settings = backup_service._gateway_settings_rows()
    proxies = backup_service._proxy_rows(True)
    history = backup_service._history_rows()
    counts, digests = _history_facts(history)
    tokens = sum(1 for a in accounts if a.get("credential") and not a.get("unreadable"))
    facts = _facts({"accounts": len(accounts), "settings": len(settings), "custom_platforms": len(custom),
                    "gateway_keys": len(gateway_keys), "gateway_settings": len(gateway_settings),
                    "proxies": len(proxies), **counts}, accounts, history, tokens)
    facts["digests"] = digests
    facts["orphans"] = orphan_rows()
    return facts


def orphan_rows() -> dict:
    """临时库里指向不存在父行的行数（账号 / 任务没还原出来时，子表会留下悬空外键）。"""
    from .. import db
    out = {}
    for table, column, parent in ORPHAN_CHECKS:
        try:
            out[table] = int(db.scalar(
                f"SELECT COUNT(*) FROM {table} WHERE {column} IS NOT NULL "
                f"AND {column} NOT IN (SELECT id FROM {parent})") or 0)
        except Exception:                       # 表不在（极老的备份 / 库）不算孤儿
            out[table] = 0
    return out


# ---------------------------------------------------------------- 比对
def compare(expected: dict, actual: dict) -> list[dict]:
    """把「备份里应该有」与「演练库里还原出」逐项比一遍，返回人话差异清单。"""
    diffs: list[dict] = []
    exp_counts = expected.get("counts") or {}
    act_counts = actual.get("counts") or {}
    for table in sorted(set(exp_counts) | set(act_counts)):
        want = int(exp_counts.get(table) or 0)
        got = int(act_counts.get(table) or 0)
        if want == got:
            continue
        delta = got - want
        diffs.append({"kind": "count", "table": table, "expected": want, "actual": got, "delta": delta,
                      "detail": f"{table} 行数不符：备份 {want} 行 / 演练库 {got} 行（{'少' if delta < 0 else '多'} {abs(delta)} 行）"})
    for fact, label in FACT_LABELS.items():
        exp_map = expected.get(fact) or {}
        act_map = actual.get(fact) or {}
        for key in sorted(set(exp_map) | set(act_map)):
            want = int(exp_map.get(key) or 0)
            got = int(act_map.get(key) or 0)
            if want == got:
                continue
            delta = got - want
            diffs.append({"kind": "aggregate", "fact": fact, "key": key, "expected": want, "actual": got,
                          "delta": delta,
                          "detail": f"{label}「{key}」不符：备份 {want} 条 / 演练库 {got} 条"
                                    f"（{'少' if delta < 0 else '多'} {abs(delta)} 条）"})
    for fact, label in SCALAR_LABELS.items():
        want = expected.get(fact)
        got = actual.get(fact)
        if want is None or got is None:
            continue
        same = (abs(float(want) - float(got)) < 0.005) if fact == "ledger_change_total" else int(want) == int(got)
        if same:
            continue
        diffs.append({"kind": "aggregate", "fact": fact, "expected": want, "actual": got,
                      "detail": f"{label}不符：备份 {want} / 演练库 {got}"})
    exp_digests = expected.get("digests") or {}
    act_digests = actual.get("digests") or {}
    for table in sorted(set(exp_digests) & set(act_digests)):
        if exp_digests[table] == act_digests[table]:
            continue
        diffs.append({"kind": "digest", "table": table,
                      "expected": exp_digests[table][:12], "actual": act_digests[table][:12],
                      "detail": f"{table} 内容摘要不一致：行数可能对得上，但行内容 / 字段值变了"})
    for table, count in sorted((actual.get("orphans") or {}).items()):
        if int(count or 0) <= 0:
            continue
        diffs.append({"kind": "orphan", "table": table, "expected": 0, "actual": int(count),
                      "delta": int(count),
                      "detail": f"{table} 有 {int(count)} 行指向不存在的父行（对应账号 / 任务没还原出来）"})
    return diffs


def _manifest_count_differences(declared, actual_counts: dict, covered: set) -> list[dict]:
    """清单声明的行数 vs 演练库实际行数：这份备份「按清单该有多少行」、真还原出来多少行。

    与 compare() 里的行数差异（kind=count，比的是「备份负载里带了几行」）互补：
    负载被改小之后，负载与演练库会一致（都小），只有拿清单来比才看得出「这份备份即便能还原，
    也比它自己声称的少 N 行」。同一张表两种差异同时出现时只报负载侧那条，不重复占两行。
    """
    if not isinstance(declared, dict):
        return []
    out: list[dict] = []
    for section in backup_service._MANIFEST_ORDER:
        want = declared.get(section)
        if isinstance(want, bool) or not isinstance(want, int):
            continue
        got = actual_counts.get(section)
        if got is None:
            continue
        got = int(got)
        if want == got or section in covered:
            continue
        delta = got - want
        out.append({"kind": "manifest_count", "table": section, "expected": want, "actual": got, "delta": delta,
                    "detail": f"{section}：清单声明 {want} 行，演练库实际 {got} 行"
                              f"（{'少' if delta < 0 else '多'} {abs(delta)} 行）——按清单应有 {want} 行，"
                              f"实际只还原出 {got} 行"})
    return out


# ---------------------------------------------------------------- 隔离子进程
def _run_child(request: dict, temp_dir: Path) -> dict:
    """把负载喂给演练子进程（标准输入），读回它算出的库侧事实。

    子进程的环境：AICTRL_DATA_DIR = 本次一次性临时目录，AICTRL_SEED=0（不种管理员），AICTRL_AUTH=single，
    并清掉可能把库指到别处的环境项（AICTRL_DATABASE_URL / AICTRL_ALLOW_DATA_RESET / AICTRL_TOKEN）。
    负载只走管道，不落盘：临时目录里除了子进程自己建的库与 .secret.key，不会多出明文副本。
    """
    backend = Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    for key in ("AICTRL_DATABASE_URL", "AICTRL_ALLOW_DATA_RESET", "AICTRL_TOKEN", "AICTRL_SETUP_TOKEN"):
        env.pop(key, None)
    env.update({"AICTRL_DATA_DIR": str(temp_dir), "AICTRL_SEED": "0", "AICTRL_AUTH": "single",
                "PYTHONIOENCODING": "utf-8"})
    env["PYTHONPATH"] = str(backend) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    body = json.dumps(request, ensure_ascii=False)
    try:
        done = subprocess.run([sys.executable, "-m", CHILD_MODULE], cwd=str(backend),
                              input=body.encode("utf-8"), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=CHILD_TIMEOUT, env=env)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"演练子进程 {CHILD_TIMEOUT} 秒没结束，已按超时终止"}
    except (OSError, ValueError) as e:
        return {"ok": False, "error": runlog.redact(f"演练子进程起不来：{type(e).__name__}: {e}")}
    for line in reversed((done.stdout or b"").decode("utf-8", "replace").splitlines()):
        if line.startswith(RESULT_PREFIX):
            try:
                result = json.loads(line[len(RESULT_PREFIX):].strip())
            except ValueError:
                return {"ok": False, "error": "演练子进程交回的结果不是合法 JSON"}
            return result if isinstance(result, dict) else {"ok": False, "error": "演练子进程交回的结果不是对象"}
    tail = [line for line in (done.stderr or b"").decode("utf-8", "replace").strip().splitlines() if line.strip()][-3:]
    return {"ok": False,
            "error": runlog.redact(f"演练子进程没有交出结果（退出码 {done.returncode}）：" + " | ".join(tail))}


def _cleanup(path: Path) -> bool:
    """只删本模块自己 mkdtemp 出来的那个路径：名字必须带演练前缀，删完确认不在了。"""
    if not path.name.startswith(DRILL_PREFIX):
        return False
    shutil.rmtree(path, ignore_errors=True)
    return not path.exists()


# ---------------------------------------------------------------- 备份形态识别（信封 / 纯 sqlite）
SQLITE_MAGIC = b"SQLite format 3\x00"
_SQLITE_HINT = ("①文件被别的进程占用（面板 / 签到 / 备份作业正在写它）——先停掉或错开时间再试；"
                "②文件不是完整的 sqlite 库（拷贝到一半 / 被压缩过 / 是加密容器）；"
                "③文件其实是别的格式")


def _sniff(path: Path) -> tuple[str, bytes]:
    """看文件头判断这是哪种备份：json 信封 / 纯 sqlite 库 / 都不是。

    历史留档（aicontrol.db.bak-*、aicontrol-bak-*.db、aicontrol-before-*.db）都是**直接拷的 sqlite 库**，
    没有 JSON 信封也没有 manifest；以前的实现一律按文本读，一喂就抛 UnicodeDecodeError。
    """
    try:
        with open(path, "rb") as fp:
            head = fp.read(16)
    except OSError as e:
        raise DrillError(runlog.redact(f"备份文件读不出来：{type(e).__name__}: {e}（检查路径与权限）")) from None
    if head.startswith(SQLITE_MAGIC):
        return "sqlite", head
    if head.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"{"):
        return "json", head
    return "unknown", head


def _unknown_message(path: Path, head: bytes, size: int) -> str:
    """既不是信封也不是 sqlite 时给一句能照着做的提示，而不是把 UnicodeDecodeError 甩出去。"""
    return (f"{path.name} 既不是 aiControl 的备份信封（JSON），也不是 sqlite 数据库"
            f"（{size} 字节，前 16 字节 {head.hex() or '空'}）。"
            f"演练只认两种形态：面板导出的 .json 备份信封，或直接拷贝的 .db / .bak sqlite 库。")


def _load_json(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise DrillError(runlog.redact(f"{path.name} 读不成 JSON：{type(e).__name__}: {e}")) from None
    try:
        return json.loads(text)
    except ValueError as e:
        raise DrillError(f"{path.name} 看起来是 JSON 但解析不了（{e}）：请重新导出这份备份；"
                         f"若它是直接拷贝的 sqlite 库，请用 .db / .bak 原文件演练") from None


def open_sqlite_ro(path: Path) -> sqlite3.Connection:
    """只读打开一份 sqlite 备份（mode=ro + immutable，不加锁、不建 -wal、绝不写它）。"""
    uri = "file:" + quote(path.resolve().as_posix(), safe="/:") + "?mode=ro&immutable=1"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5)
        conn.execute("SELECT name FROM sqlite_master LIMIT 1").fetchall()   # 真碰一下，确认能读
        return conn
    except sqlite3.DatabaseError as e:
        raise DrillError(f"读不了这份 sqlite 备份 {path.name}（{e}）：{_SQLITE_HINT}") from None


def sqlite_integrity(conn: sqlite3.Connection) -> str:
    """PRAGMA integrity_check：返回 "ok" 或具体报错（页损坏 / 索引错乱都会写在这里）。"""
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        return str(row[0]) if row else "unknown"
    except sqlite3.DatabaseError as e:
        return f"integrity_check 跑不动：{e}"


def _quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def sqlite_tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                        "AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
    return [str(row[0]) for row in rows]


def sqlite_counts(conn: sqlite3.Connection, tables=None) -> dict:
    """逐表 SELECT count(*)：读不动的表记 -1（单独标出来），不让整轮演练因此挂掉。"""
    out: dict[str, int] = {}
    for name in (sqlite_tables(conn) if tables is None else tables):
        try:
            out[str(name)] = int(conn.execute(f"SELECT COUNT(*) FROM {_quote_ident(name)}").fetchone()[0])
        except sqlite3.DatabaseError:
            out[str(name)] = -1
    return out


# ---------------------------------------------------------------- 主流程
def run_drill(file, passphrase: str = "", restrict_to_backups: bool = False,
              temp_root=None, keep_temp: bool = False) -> dict:
    """演练一份备份：只读校验 manifest → 临时库里还原 → 对账，返回结论与差异清单（结构化）。

    restrict_to_backups=True 时 file 只能是 backups/ 下的文件名（接口用）；CLI 传 False 可以用任意路径。
    temp_root 给测试指定临时目录的父目录；生产默认用系统临时目录。
    """
    started = time.monotonic()
    path = _resolve(file, restrict_to_backups)
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    kind, head = _sniff(path)
    if kind == "sqlite":
        # 直接拷贝的 sqlite 库（没有信封 / 没有 manifest）：走降级路径，只做完整性 + 行数对账
        return _run_sqlite_drill(path, size, temp_root=temp_root, keep_temp=keep_temp, started=started)
    if kind == "unknown":
        raise DrillError(_unknown_message(path, head, size))
    envelope, payload, version = load_payload(_load_json(path), passphrase)
    manifest = check_manifest(payload, envelope.get("manifest"), envelope.get("tables"))
    expected = facts_from_payload(payload)
    report = {
        "conclusion": "ok", "message": "",
        "file": {"name": path.name, "size": size, "format": str(envelope.get("format") or ""),
                 "kind": "envelope",
                 "version": version, "created_at": str(envelope.get("created_at") or ""),
                 "encryption": "local_key" if envelope.get("mode") == "local_key" else "passphrase"},
        "manifest": manifest,
        "isolation": {"engine": "subprocess", "data_dir": "", "db": "",
                      "temp_created": False, "temp_removed": False, "kept": False},
        "restore": {"ran": False},
        "reconcile": {"ok": False, "differences": [], "counts": expected["counts"]},
        "differences": [{"stage": "manifest", **item} for item in manifest["problems"]],
    }
    parent = Path(temp_root) if temp_root else None
    if parent is not None and not parent.is_dir():
        parent.mkdir(parents=True, exist_ok=True)
    temp_dir = Path(tempfile.mkdtemp(prefix=DRILL_PREFIX, dir=str(parent) if parent else None))
    report["isolation"].update(data_dir=str(temp_dir), db=str(temp_dir / "aicontrol.db"),
                               temp_created=True)
    child: dict = {"ok": False, "error": "演练没有执行"}
    try:
        child = _run_child({"payload": payload, "version": int(version)}, temp_dir)
    finally:
        if keep_temp:
            report["isolation"].update(kept=True)
        else:
            report["isolation"]["temp_removed"] = _cleanup(temp_dir)
    if not child.get("ok"):
        report["conclusion"] = "error"
        report["restore"] = {"ran": False, "error": str(child.get("error") or "")}
        report["message"] = (f"演练没跑完：临时库还原失败（{report['restore']['error']}）；"
                             + ("临时目录已清理" if report["isolation"]["temp_removed"] else "临时目录按 --keep-temp 保留"))
        report["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        return report
    actual = child.get("facts") or {}
    diffs = compare(expected, actual)
    declared_counts = (envelope.get("manifest") or {}).get("counts") if isinstance(envelope.get("manifest"), dict) else None
    diffs += _manifest_count_differences(declared_counts, actual.get("counts") or {},
                                         {d.get("table") for d in diffs if d.get("kind") == "count"})
    report["restore"] = {"ran": True, "summary": child.get("import") or {}, "scope": child.get("scope"),
                         "elapsed_ms": child.get("elapsed_ms")}
    report["reconcile"] = {
        "ok": not diffs, "differences": diffs,
        "counts": actual.get("counts") or {},
        "aggregates": {key: actual.get(key) for key in (*FACT_LABELS, *SCALAR_LABELS)},
        "digests": {table: {"expected": (expected.get("digests") or {}).get(table, "")[:12],
                            "actual": (actual.get("digests") or {}).get(table, "")[:12],
                            "ok": (expected.get("digests") or {}).get(table) == (actual.get("digests") or {}).get(table)}
                    for table in sorted((actual.get("digests") or {}))},
        "orphans": actual.get("orphans") or {},
    }
    report["differences"] = ([{"stage": "manifest", **item} for item in manifest["problems"]]
                             + [{"stage": "reconcile", **item} for item in diffs])
    problems = report["differences"]
    if problems:
        report["conclusion"] = "inconsistent"
        head = "；".join(str(item.get("detail") or "") for item in problems[:4])
        more = f"…等 {len(problems)} 处" if len(problems) > 4 else ""
        report["message"] = f"演练发现 {len(problems)} 处不一致：{head}{more}"
    else:
        tables = len(actual.get("counts") or {})
        report["message"] = (f"演练通过：manifest {manifest['sections']} 段全部核对一致，"
                             f"临时库还原后 {tables} 张表 / {len(FACT_LABELS) + len(SCALAR_LABELS)} 项聚合全部对得上，"
                             f"没有孤儿行；临时目录已清理")
    report["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    return report


def _run_sqlite_drill(path: Path, size: int, temp_root=None, keep_temp: bool = False,
                      started: float | None = None) -> dict:
    """纯 sqlite 备份的降级演练：integrity_check + 逐表行数 → 拷进临时库用当前版本打开并迁移 → 对账。

    这类备份（历史 aicontrol.db.bak-* / aicontrol-bak-*.db / aicontrol-before-*.db）是直接拷贝的库文件，
    没有信封也没有 manifest，所以只能做「完整性 + 行数」对账，**无法校验 sha256**——结论里必须写清这一点。
    源文件只用 mode=ro + immutable 读，绝不写；演练用的是拷进临时目录的那一份。
    """
    started = started or time.monotonic()
    conn = open_sqlite_ro(path)
    try:
        source_integrity = sqlite_integrity(conn)
        source_tables = sqlite_tables(conn)
        source_counts = sqlite_counts(conn, source_tables)
    finally:
        conn.close()
    if "accounts" not in source_counts:
        raise DrillError(f"{path.name} 是一份 sqlite 库，但不是 aiControl 的数据库（没有 accounts 表；"
                         f"现有表：{'、'.join(source_tables[:8]) or '无'}）。版本过旧或不是本项目的库时，演练没有意义")
    report = {
        "conclusion": "ok", "message": "",
        "file": {"name": path.name, "size": size, "format": "sqlite", "kind": "sqlite",
                 "version": None, "created_at": "", "encryption": "none"},
        "manifest": {"present": False, "ok": None, "sections": 0, "checked": [], "problems": [],
                     "note": "纯 sqlite 备份没有 manifest：本次只做 integrity_check + 行数对账，无法校验 sha256"},
        "isolation": {"engine": "subprocess", "data_dir": "", "db": "",
                      "temp_created": False, "temp_removed": False, "kept": False},
        "restore": {"ran": False, "mode": "sqlite-copy-migrate"},
        "reconcile": {"ok": False, "differences": [], "counts": {}, "integrity": {"source": source_integrity,
                                                                              "restored": ""},
                      "tables_added": [], "aggregates": {}},
        "differences": [],
    }
    parent = Path(temp_root) if temp_root else None
    if parent is not None and not parent.is_dir():
        parent.mkdir(parents=True, exist_ok=True)
    temp_dir = Path(tempfile.mkdtemp(prefix=DRILL_PREFIX, dir=str(parent) if parent else None))
    report["isolation"].update(data_dir=str(temp_dir), db=str(temp_dir / "aicontrol.db"), temp_created=True)
    child: dict = {"ok": False, "error": "演练没有执行"}
    try:
        try:
            shutil.copyfile(path, temp_dir / "aicontrol.db")      # 源只读，写在自建的临时目录
        except OSError as e:
            raise DrillError(runlog.redact(f"把备份拷进临时目录失败：{type(e).__name__}: {e}（检查磁盘空间）")) from None
        child = _run_child({"mode": "sqlite"}, temp_dir)
    finally:
        if keep_temp:
            report["isolation"].update(kept=True)
        else:
            report["isolation"]["temp_removed"] = _cleanup(temp_dir)
    if not child.get("ok"):
        report["conclusion"] = "error"
        report["restore"] = {"ran": False, "mode": "sqlite-copy-migrate", "error": str(child.get("error") or "")}
        report["message"] = (f"演练没跑完：临时库打不开或迁移失败（{report['restore']['error']}）；"
                             + ("临时目录已清理" if report["isolation"]["temp_removed"] else "临时目录按 --keep-temp 保留"))
        report["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        return report
    restored_counts = {str(k): int(v) for k, v in (child.get("inventory") or {}).items()}
    applied = list(child.get("applied") or [])
    facts = child.get("facts") or {}
    diffs: list[dict] = []
    for table in sorted(source_counts):
        want = source_counts[table]
        got = restored_counts.get(table)
        if want < 0:
            diffs.append({"kind": "unreadable", "table": table, "expected": 0, "actual": 0,
                          "detail": f"{table} 在备份里读不出来（表或页损坏），无法对账"})
            continue
        if got is None:
            diffs.append({"kind": "missing_table", "table": table, "expected": want, "actual": 0,
                          "delta": -want,
                          "detail": f"{table} 在演练库里不存在（备份里有 {want} 行）"})
            continue
        if got != want:
            delta = got - want
            diffs.append({"kind": "count", "table": table, "expected": want, "actual": got, "delta": delta,
                          "detail": f"{table} 行数不符：备份 {want} 行 / 演练库 {got} 行"
                                    f"（{'少' if delta < 0 else '多'} {abs(delta)} 行）"})
    added = sorted(set(restored_counts) - set(source_counts))
    for table in added:
        if restored_counts[table] <= 0:
            continue
        diffs.append({"kind": "extra_rows", "table": table, "expected": 0, "actual": restored_counts[table],
                      "detail": f"{table} 只在演练库里出现且有 {restored_counts[table]} 行（迁移凭空造了数据？）"})
    report["restore"] = {"ran": True, "mode": "sqlite-copy-migrate",
                         "summary": {"migrations": applied, "tables": len(restored_counts)},
                         "elapsed_ms": child.get("elapsed_ms")}
    report["reconcile"] = {
        "ok": not diffs, "differences": diffs, "counts": restored_counts, "source_counts": source_counts,
        "integrity": {"source": source_integrity, "restored": str(child.get("integrity") or "")},
        "tables_added": added,
        # tokens 在 sqlite 模式下没有意义：这份库里的凭据是用**生产 .secret.key** 加密的，
        # 演练用的是临时目录里新生成的密钥，解不开是必然的，不代表凭据坏了 → 报 None，不拿它误导人
        "aggregates": ({key: facts.get(key) for key in (*FACT_LABELS, *SCALAR_LABELS)} | {"tokens": None})
        if facts else {},
    }
    report["differences"] = [{"stage": "reconcile", **item} for item in diffs]
    if diffs:
        report["conclusion"] = "inconsistent"
        head = "；".join(str(item.get("detail") or "") for item in diffs[:4])
        more = f"…等 {len(diffs)} 处" if len(diffs) > 4 else ""
        report["message"] = (f"演练发现 {len(diffs)} 处不一致（这份是纯 sqlite 备份，没有 manifest："
                             f"只能做完整性 + 行数对账，无法校验 sha256）：{head}{more}")
    else:
        report["message"] = (f"演练通过（{path.name} 是纯 sqlite 备份，没有 manifest：本次只做完整性 + 行数对账，"
                             f"无法校验 sha256）：源库 integrity_check={source_integrity}，"
                             f"拷入临时库后用当前版本打开"
                             + (f"并补了 {len(applied)} 项迁移" if applied else "（无需迁移）")
                             + f"，{len(source_counts)} 张表行数逐一相符；临时目录已清理")
    report["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    return report

# ---------------------------------------------------------------- Markdown
def _mb(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / 1024 / 1024:.1f} MB"
    return f"{size / 1024:.1f} KB"


_CONCLUSION_TEXT = {"ok": "一致", "inconsistent": "不一致", "error": "演练失败"}


def render_markdown(report: dict) -> str:
    """把报告渲染成能直接贴给人的 Markdown。"""
    file = report.get("file") or {}
    manifest = report.get("manifest") or {}
    isolation = report.get("isolation") or {"db": "", "temp_removed": True, "kept": False}
    reconcile = report.get("reconcile") or {}
    lines = [f"## 备份演练：{file['name']}",
             "",
             f"**结论：{_CONCLUSION_TEXT.get(report['conclusion'], report['conclusion'])}** — {report['message']}",
             "",
             (f"- 备份：`{file['name']}`（{_mb(int(file.get('size') or 0))}，纯 sqlite 库，无 manifest）"
              if file.get("kind") == "sqlite" else
              f"- 备份：`{file['name']}`（{_mb(int(file.get('size') or 0))}，v{file['version']}，"
              f"{'本机密钥' if file['encryption'] == 'local_key' else '口令加密'}，生成于 {file['created_at'] or '未知'}）"),
             (f"- 完整性：manifest {manifest['sections']} 段，"
              + ("全部一致" if manifest["ok"] else f"{len(manifest['problems'])} 处不符"))
             if manifest.get("present") is not False else
             (f"- 完整性：没有 manifest —— 只做 integrity_check + 行数对账，无法校验 sha256"
              f"（源库 integrity_check={(reconcile.get('integrity') or {}).get('source') or '未取到'}）"),
             f"- 隔离：还原在临时库 `{isolation['db'] or '（未创建）'}`（子进程，AICTRL_DATA_DIR 指向一次性目录）"
             + ("，已清理" if isolation["temp_removed"] else "，按 --keep-temp 保留"),
             f"- 耗时：{report.get('elapsed_ms', 0)} ms"]
    restore = report.get("restore") or {}
    if restore.get("ran") and restore.get("mode") == "sqlite-copy-migrate":
        summary = restore.get("summary") or {}
        migrations = summary.get("migrations") or []
        lines.append(f"- 还原：拷进临时库后用当前版本打开并迁移（补迁移 {len(migrations)} 项），"
                     f"演练库里 {summary.get('tables', 0)} 张表、"
                     f"integrity_check={(reconcile.get('integrity') or {}).get('restored') or '未取到'}"
                     + (f"；迁移新增表：{'、'.join(reconcile.get('tables_added') or [])}" if reconcile.get("tables_added") else ""))
    elif restore.get("ran"):
        summary = restore.get("summary") or {}
        history = summary.get("history") or {}
        lines.append(f"- 还原：账号 {summary.get('accounts', 0)} 个、设置 {summary.get('settings', 0)} 项、"
                     f"自定义平台 {summary.get('custom_platforms', 0)} 个、网关 Key {summary.get('gateway_keys', 0)} 个；"
                     f"历史数据 {sum(int(v or 0) for v in history.values())} 条"
                     + (f"（跳过 {summary.get('history_skipped')} 条）" if summary.get("history_skipped") else ""))
    elif restore.get("error"):
        lines.append(f"- 还原：没跑完 — {restore['error']}")
    if reconcile.get("counts"):
        sqlite_mode = file.get("kind") == "sqlite"
        diffs_by_table = {d.get("table"): d for d in reconcile.get("differences") or []
                          if d.get("kind") in ("count", "manifest_count", "digest", "orphan",
                                                "missing_table", "extra_rows", "unreadable")}
        if sqlite_mode:
            lines += ["", "### 逐表对账", "", "| 表 | 备份 | 演练库 | 结果 |", "| --- | --- | --- | --- |"]
            source_counts = reconcile.get("source_counts") or {}
            for table in sorted(set(source_counts) | set(reconcile["counts"])):
                hit = diffs_by_table.get(table)
                status = "✅" if not hit else ("❌ " + str(hit.get("detail")))
                lines.append(f"| {table} | {source_counts.get(table, '—')} | {reconcile['counts'].get(table, '—')} | {status} |")
        else:
            lines += ["", "### 逐表对账", "", "| 表 | 演练库行数 | 结果 |", "| --- | --- | --- |"]
            for table, count in reconcile["counts"].items():
                hit = diffs_by_table.get(table)
                status = "✅" if not hit else ("❌ " + str(hit.get("detail")))
                lines.append(f"| {table} | {count} | {status} |")
        aggregates = reconcile.get("aggregates") or {}
        lines += ["", "### 关键聚合", ""]
        def _json(value) -> str:
            return json.dumps(value or {}, ensure_ascii=False, sort_keys=True)

        lines.append(f"- 账号按平台：{_json(aggregates.get('accounts_by_platform'))}")
        lines.append(f"- 签到按日期：{_json(aggregates.get('checkin_by_date'))}")
        lines.append(f"- 签到按结果：{_json(aggregates.get('checkin_by_result'))}")
        lines.append(f"- 积分流水：{aggregates.get('ledger_entries')} 条，变更合计 {aggregates.get('ledger_change_total')}")
        lines.append(f"- 动作记录按动作：{_json(aggregates.get('action_by_action'))}")
        lines.append(f"- 到期按状态：{_json(aggregates.get('expiry_by_status'))}")
        lines.append(f"- 余额快照按日期：{_json(aggregates.get('snapshot_by_day'))}")
        lines.append(f"- 任务运行按状态：{_json(aggregates.get('task_runs_by_status'))}")
        if aggregates.get("tokens") is not None:
            lines.append(f"- 可解凭据：{aggregates.get('tokens')} 条（只报条数，不涉凭据内容）")
        orphans = reconcile.get("orphans") or {}
        bad = {table: count for table, count in orphans.items() if int(count or 0) > 0}
        if orphans or report.get("file", {}).get("kind") != "sqlite":
            lines.append(f"- 孤儿行：{'无' if not bad else bad}")
    if report.get("differences"):
        lines += ["", "### 差异清单", ""]
        for item in report["differences"]:
            stage = "完整性" if item.get("stage") == "manifest" else "对账"
            lines.append(f"- [{stage}] {item.get('detail')}")
    return "\n".join(lines)
