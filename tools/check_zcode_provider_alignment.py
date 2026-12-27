#!/usr/bin/env python3
"""ZCode 提供方对齐巡检（只读）：诊断「ZCode 有 Start Plan 额度，但聊天里选不到 / 显示未就绪」。

读 ~/.zcode/v2 下的三份配置和客户端日志里的 billing/balance 行，回答三件事：
  ① 服务端当前账号有没有带额度的 Start Plan：providerId 形如 account:<家族>-start-plan，且 remaining_units > 0；
  ② setting.json 的连接选择是否与之一致：providerFamilyDomain、providerFamilyConnectionSelections[<家族>].kind；
  ③ provider_config.json 的 defaultModelSelection 是否指向那个带额度的 provider。
三者对不上就是「家族/套餐错位」。

额度以日志里最新一次成功的 billing/balance 响应为准：同一天里 zai 的 start-plan 用完、客户端换到 bigmodel 的
start-plan 是真发生过的，只看「曾经有一行有余额」会判错。默认只采信 48 小时内的行（--max-age-hours 可改）。

根因在上游：host 侧的 legacy 迁移（out/host/chunk-V5Y4MGRO.js:1127 的 migrateLegacyAccountConnectionSettings）
只在 providerFamilyConnectionSelections 不存在时，从 modelProviderFamilySelectedKeys 推导一次；之后这个键成了
权威，没有反迁移。客户端 UI 改连接时写的是（out/renderer/assets/styles-7PG7NJkP.js:531 的 Usn）：
    providerFamilyDomain = 家族
    providerFamilyDomainUpdatedAt = max(Date.now(), 旧值 + 1)
    providerFamilyDomainMigrated = true
    providerFamilyConnectionSelections = { ...原有, [家族]: {kind} }
然后从该 provider 的可用模型里挑一个，写 defaultModelSelection = {providerId, modelId}。本工具的建议照这套规则给。

默认 dry-run，只报告、不改文件；--apply 才写（先打 dry-run 预览、先备份原文件）。--json 给机器消费。
输出里只有结论字段：不打印凭据值，也不原样打印日志行。

    python tools/check_zcode_provider_alignment.py                  # dry-run（默认）
    python tools/check_zcode_provider_alignment.py --json
    python tools/check_zcode_provider_alignment.py --apply          # 先预览、先备份，再写
    python tools/check_zcode_provider_alignment.py --home D:/fake   # 指定 HOME（测试用）

退出码：0 一致；2 家族/套餐错位；3 没有 Start Plan 额度 / 未登录；1 工具自身或参数出错。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path

START_PROVIDER = re.compile(r"^account:(.+)-start-plan$")
LINE_TS = re.compile(r"^\[(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})(?:\.(\d+))?\]")
LOG_NAME_DATE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.log$")
INDENT = re.compile(r"\n([ \t]+)\"")
DEFAULT_MAX_AGE_HOURS = 48.0

# providerFamilyConnectionSelections[家族].kind 的三种取值（chunk-V5Y4MGRO.js:1127）
KIND_START = "start-plan"
KIND_CODING = "individual-coding-plan"
KIND_TEAM = "team-coding-plan"

EXIT_OK, EXIT_TOOL, EXIT_MISALIGNED, EXIT_NO_QUOTA = 0, 1, 2, 3
EXIT_BY_VERDICT = {"aligned": EXIT_OK, "misaligned": EXIT_MISALIGNED, "no_quota": EXIT_NO_QUOTA}

# 兜底脱敏：输出本来只取结论字段，这里再兜一层，免得哪个字段夹带长令牌
_SECRET_PATTERNS = (
    re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),    # JWT
    re.compile(r"\bsk-[A-Za-z0-9-]{16,}"),
    re.compile(r"\brt-[0-9a-fA-F]{16,}"),
    re.compile(r"\b[0-9a-fA-F]{32,}\b"),
    re.compile(r"\b[A-Za-z0-9_-]{48,}\b"),
)


# ------------------------------------------------------------------ 读文件
def resolve_home(explicit: str | None) -> Path:
    """与客户端 resolveUserHomeDir 同序：ZCODE_DESKTOP_HOME_DIR → HOME → USERPROFILE → ~。"""
    if explicit:
        return Path(explicit).expanduser()
    for name in ("ZCODE_DESKTOP_HOME_DIR", "HOME", "USERPROFILE"):
        value = os.environ.get(name, "").strip()
        if value:
            return Path(value)
    return Path.home()


def read_json(path: Path) -> tuple[bool, object]:
    """返回 (文件在不在, 解析出的对象)；解析失败给 None，不抛、也不带上文件内容。"""
    if not path.is_file():
        return False, None
    try:
        return True, json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return True, None


def provider_config_view(root) -> dict:
    """defaultModelSelection 可能直接在顶层，也可能包在 config 里：返回它所在的容器。"""
    if isinstance(root, dict) and isinstance(root.get("config"), dict):
        return root["config"]
    return root if isinstance(root, dict) else {}


# ------------------------------------------------------------------ 日志：billing/balance 行
def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def parse_log_line(line: str, fallback: datetime | None) -> dict | None:
    """一行日志 → {at, provider_id, success, remaining, total, used, show_name}；不是 billing/balance 行返回 None。

    只取结论字段。行里其它内容（请求头、payload、logid 之类）一概不带出来。
    """
    marker = line.find("billing/balance")
    if marker < 0:
        return None
    match = LINE_TS.match(line)
    if match:
        try:
            at = datetime.strptime(f"{match.group(1)} {match.group(2)}", "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    elif fallback is not None:
        at = fallback
    else:
        return None
    start, obj = line.find("{", marker), None
    for _ in range(5):
        if start < 0:
            break
        try:
            candidate, _end = json.JSONDecoder().raw_decode(line[start:])
        except ValueError:
            start = line.find("{", start + 1)
            continue
        if isinstance(candidate, dict) and "providerId" in candidate and "success" in candidate:
            obj = candidate
            break
        start = line.find("{", start + 1)
    if obj is None or not obj.get("providerId"):
        return None
    balances = obj.get("balances")
    record = {"at": at, "provider_id": str(obj["providerId"]), "success": obj.get("success") is True,
              "remaining": None, "total": None, "used": None, "show_name": ""}
    if isinstance(balances, list) and balances and isinstance(balances[0], dict):
        rows = [b for b in balances if isinstance(b, dict)]

        def total_of(key: str):
            values = [_number(b.get(key)) for b in rows]
            return sum(values) if any(v is not None for v in values) else None

        record.update(remaining=total_of("remaining_units"), total=total_of("total_units"),
                      used=total_of("used_units"), show_name=str(rows[0].get("show_name") or ""))
    return record


def _fallback_time(path: Path) -> datetime | None:
    """行首没有时间戳时的时刻：先看文件名里的日期，再退回文件修改时间。"""
    match = LOG_NAME_DATE.match(path.name)
    if match:
        try:
            return datetime.strptime(match.group(1), "%Y-%m-%d")
        except ValueError:
            pass
    try:
        return datetime.fromtimestamp(path.stat().st_mtime)
    except OSError:
        return None


def collect_billing(logs_dir: Path) -> dict:
    out = {"log_files": 0, "billing_lines": 0, "records": []}
    if not logs_dir.is_dir():
        return out
    for path in sorted(logs_dir.glob("*.log")):
        out["log_files"] += 1
        fallback = _fallback_time(path)
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                for lineno, line in enumerate(handle, 1):
                    record = parse_log_line(line, fallback)
                    if record is None:
                        continue
                    record["source"] = f"logs/{path.name}:{lineno}"
                    out["billing_lines"] += 1
                    out["records"].append(record)
        except OSError:
            continue
    return out


def _iso(at: datetime | None) -> str | None:
    return at.strftime("%Y-%m-%dT%H:%M:%S") if at else None


def judge_quota(billing: dict, now: datetime, max_age_hours: float) -> dict:
    """① 有没有带额度的 Start Plan。同一个 provider 以最新一次成功响应为准，再取最近有余额的那个。"""
    empty = {"found": False, "reason": "", "provider_id": None, "family": None, "plan": None,
             "remaining_units": None, "total_units": None, "used_units": None, "show_name": None,
             "at": None, "source": None, "others": [], "observed": None}

    def no_quota(reason: str, observed: dict | None = None) -> dict:
        return {**empty, "reason": reason, "observed": observed}

    records = billing["records"]
    if not records:
        return no_quota("billing_log_missing")
    cutoff = now - timedelta(hours=max_age_hours)
    fresh = [r for r in records if r["at"] is not None and r["at"] >= cutoff]
    if not fresh:
        return no_quota("billing_log_stale")
    succeeded = [r for r in fresh if r["success"]]
    if not succeeded:
        return no_quota("not_logged_in")
    with_balances = [r for r in succeeded if r["remaining"] is not None]
    if not with_balances:
        return no_quota("no_balance")
    start_rows = [r for r in with_balances if START_PROVIDER.match(r["provider_id"])]
    if not start_rows:
        latest = max(with_balances, key=lambda r: r["at"])
        return no_quota("no_start_plan_line", {"provider_id": latest["provider_id"],
                                               "remaining_units": latest["remaining"], "at": _iso(latest["at"])})
    latest_by_provider: dict[str, dict] = {}
    for row in sorted(start_rows, key=lambda r: r["at"]):
        latest_by_provider[row["provider_id"]] = row
    alive = [row for row in latest_by_provider.values() if (row["remaining"] or 0) > 0]
    if not alive:
        latest = max(latest_by_provider.values(), key=lambda r: r["at"])
        return no_quota("quota_exhausted", {"provider_id": latest["provider_id"],
                                            "remaining_units": latest["remaining"], "at": _iso(latest["at"])})
    best = max(alive, key=lambda r: r["at"])
    others = [{"provider_id": pid, "remaining_units": row["remaining"], "at": _iso(row["at"])}
              for pid, row in sorted(latest_by_provider.items()) if pid != best["provider_id"]]
    return {"found": True, "reason": "", "provider_id": best["provider_id"],
            "family": START_PROVIDER.match(best["provider_id"]).group(1), "plan": "start-plan",
            "remaining_units": best["remaining"], "total_units": best["total"], "used_units": best["used"],
            "show_name": best["show_name"] or None, "at": _iso(best["at"]), "source": best["source"],
            "others": others, "observed": None}


# ------------------------------------------------------------------ ②③ 对齐判定
def legacy_implied_kind(family: str, selected_key) -> str | None:
    """旧键 modelProviderFamilySelectedKeys 对应的连接种类，照 migrateLegacyAccountConnectionSettings 的映射。"""
    if not isinstance(selected_key, str):
        return None
    key = selected_key.strip()
    if key == f"coding-plan:builtin:{family}-start-plan":
        return KIND_START
    if key == f"coding-plan:builtin:{family}-coding-plan":
        return KIND_CODING
    if key.startswith(f"team-plan:builtin:{family}-coding-plan:"):
        return KIND_TEAM
    return None


def _kind_of(selection) -> str | None:
    return selection.get("kind") if isinstance(selection, dict) else None


def legacy_evidence(setting: dict, family: str | None) -> dict:
    """旧键 modelProviderFamilySelectedKeys 与权威键 providerFamilyConnectionSelections 的逐家族对照。

    旧键能推出连接种类、却又与权威键不一致，就是上游单向迁移留下的痕迹；额度所在的那个家族另给三个扁平字段。
    """
    legacy_keys = setting.get("modelProviderFamilySelectedKeys")
    legacy_keys = legacy_keys if isinstance(legacy_keys, dict) else {}
    selections = setting.get("providerFamilyConnectionSelections")
    selections = selections if isinstance(selections, dict) else {}
    families = {}
    names = {k for k in legacy_keys if isinstance(k, str)} | {k for k in selections if isinstance(k, str)}
    for name in sorted(names):
        key = legacy_keys.get(name)
        implied = legacy_implied_kind(name, key)
        actual = _kind_of(selections.get(name))
        families[name] = {"selected_key": key if isinstance(key, str) else None, "implied_kind": implied,
                          "authoritative_kind": actual, "diverges": implied is not None and implied != actual}
    mine = families.get(family, {}) if family else {}
    return {"families": families, "legacy_selected_key": mine.get("selected_key"),
            "legacy_implied_kind": mine.get("implied_kind"), "legacy_diverges": bool(mine.get("diverges"))}


def check_alignment(quota: dict, setting: dict, config: dict):
    """返回 (checks, problems, evidence)。没有额度时没有可对齐的对象。"""
    if not quota["found"]:
        return {}, [], legacy_evidence(setting, None)
    family, provider_id = quota["family"], quota["provider_id"]
    selections = setting.get("providerFamilyConnectionSelections")
    actual_kind = _kind_of(selections.get(family)) if isinstance(selections, dict) else None
    domain = setting.get("providerFamilyDomain")
    default = config.get("defaultModelSelection")
    default = default if isinstance(default, dict) else {}
    actual_default = default.get("providerId") or None

    checks = {
        "family_domain": {"ok": domain == family, "expected": family, "actual": domain or None},
        "connection_kind": {"ok": actual_kind == KIND_START, "family": family,
                            "expected": KIND_START, "actual": actual_kind or None},
        "default_model_selection": {"ok": actual_default == provider_id, "expected_provider_id": provider_id,
                                    "actual_provider_id": actual_default,
                                    "actual_model_id": default.get("modelId") or None},
    }
    problems = []
    if not checks["family_domain"]["ok"]:
        problems.append(f"providerFamilyDomain 是 {domain or '（没有）'}，额度所在的家族是 {family}")
    if not checks["connection_kind"]["ok"]:
        problems.append(f"providerFamilyConnectionSelections.{family}.kind 是 {actual_kind or '（没有）'}，"
                        f"带额度的是 {KIND_START}")
    if not checks["default_model_selection"]["ok"]:
        problems.append(f"默认模型没有指向带额度的 provider：defaultModelSelection.providerId 是 "
                        f"{actual_default or '（没有）'}，应为 {provider_id}")
    if problems:
        family_off = not checks["family_domain"]["ok"]
        kind_off = not checks["connection_kind"]["ok"]
        title = ("家族/套餐错位" if family_off and kind_off else "家族错位" if family_off
                 else "套餐错位" if kind_off else "默认模型未对齐")
        problems.insert(0, f"{title}：服务端额度在 {provider_id}，本地设置没有指向它")
    return checks, problems, legacy_evidence(setting, family)


# ------------------------------------------------------------------ 建议：照客户端 UI 的写法
def build_plan(quota: dict, setting: dict, config: dict, model: str | None, now: datetime) -> dict:
    """应写哪几个键、写成什么值。change 为真的才会在 --apply 时写入。"""
    if not quota["found"]:
        return {"needed": False, "model_id": None, "writes": []}
    family, provider_id = quota["family"], quota["provider_id"]
    default = config.get("defaultModelSelection")
    default = default if isinstance(default, dict) else {}
    rules = (config.get("modelConfigRules") or {}).get("providerModelRules") if isinstance(
        config.get("modelConfigRules"), dict) else None
    rule_model = next((r.get("modelId") for r in rules or []
                       if isinstance(r, dict) and r.get("providerId") == provider_id and r.get("modelId")), None)
    model_id = (model or "").strip() or default.get("modelId") or quota.get("show_name") or rule_model or None

    domain = setting.get("providerFamilyDomain")
    old_ts = setting.get("providerFamilyDomainUpdatedAt")
    old_ts = old_ts if isinstance(old_ts, (int, float)) and not isinstance(old_ts, bool) else 0
    new_ts = max(int(now.timestamp() * 1000), int(old_ts) + 1)
    migrated = setting.get("providerFamilyDomainMigrated")
    current_selections = setting.get("providerFamilyConnectionSelections")
    current_selections = dict(current_selections) if isinstance(current_selections, dict) else {}
    new_selections = {**current_selections, family: {"kind": KIND_START}}
    new_default = {"providerId": provider_id, "modelId": model_id}

    writes = [
        {"file": "setting.json", "key": "providerFamilyDomain", "current": domain or None,
         "value": family, "change": domain != family},
        {"file": "setting.json", "key": "providerFamilyDomainMigrated", "current": migrated,
         "value": True, "change": migrated is not True},
        {"file": "setting.json", "key": "providerFamilyConnectionSelections", "current": current_selections,
         "value": new_selections, "change": new_selections != current_selections},
        {"file": "provider_config.json", "key": "defaultModelSelection", "current": default or None,
         "value": new_default, "change": default != new_default},
    ]
    # 时间戳跟着每次连接变更一起走（Usn 每写一次都带新值）；没有别的键要改就不动它
    touched = any(w["change"] for w in writes)
    writes.insert(1, {"file": "setting.json", "key": "providerFamilyDomainUpdatedAt", "current": old_ts,
                      "value": new_ts, "change": touched})
    return {"needed": touched, "model_id": model_id, "writes": writes}


def credential_view(exists: bool, cred, provider_ids: list[str]) -> dict:
    """credentials.json 只看键名在不在，不读值。"""
    if not exists:
        return {"readable": False, "exists": False, "providers": {}}
    if not isinstance(cred, dict):
        return {"readable": False, "exists": True, "providers": {}}
    keys = [k for k in cred.keys() if isinstance(k, str)]
    providers = {}
    for provider_id in provider_ids:
        prefix = f"account-provider:{provider_id}:"
        providers[provider_id] = {"identity": f"{prefix}identity" in keys,
                                  "auth_source": f"{prefix}auth-source" in keys,
                                  "key_count": sum(1 for k in keys if k.startswith(prefix))}
    return {"readable": True, "exists": True, "providers": providers}


def diagnose(v2: Path, *, max_age_hours: float, model: str | None, now: datetime) -> dict:
    """只读盘点，返回结论字段（不含任何凭据值、不原样带日志行）。"""
    setting_exists, setting = read_json(v2 / "setting.json")
    config_exists, config = read_json(v2 / "provider_config.json")
    cred_exists, cred = read_json(v2 / "credentials.json")
    # 「能不能读」先按原样判，再把读不出来的归一化成空对象往下走
    files = {"setting": setting_exists and isinstance(setting, dict),
             "provider_config": config_exists and isinstance(config, dict),
             "credentials": cred_exists and isinstance(cred, dict)}
    setting = setting if isinstance(setting, dict) else {}
    config_view = provider_config_view(config)

    billing = collect_billing(v2 / "logs")
    quota = judge_quota(billing, now, max_age_hours)
    checks, problems, evidence = check_alignment(quota, setting, config_view)
    if not quota["found"]:
        problems = [NO_QUOTA_TEXT[quota["reason"]]]

    default = config_view.get("defaultModelSelection")
    default = default if isinstance(default, dict) else {}
    provider_ids = sorted({p for p in [quota["provider_id"], default.get("providerId"),
                                       *(o["provider_id"] for o in quota["others"])] if p})
    return {
        "tool": "check_zcode_provider_alignment",
        "verdict": "no_quota" if not quota["found"] else
                   ("aligned" if all(c["ok"] for c in checks.values()) else "misaligned"),
        "data_dir": str(v2),
        "max_age_hours": max_age_hours,
        "files": {**files, "log_files": billing["log_files"], "billing_lines": billing["billing_lines"]},
        "quota": quota,
        "checks": checks,
        "credentials": credential_view(cred_exists, cred, provider_ids),
        "evidence": evidence,
        "problems": problems,
        "plan": build_plan(quota, setting, config_view, model, now),
    }


NO_QUOTA_TEXT = {
    "billing_log_missing": "没有可判断的额度：日志里没有 billing/balance 记录。先在 ZCode 里打开一次模型选择，"
                           "让客户端拉一次余额",
    "billing_log_stale": "没有可判断的额度：日志里的 billing/balance 记录都超出采信窗口（--max-age-hours 可放宽）",
    "not_logged_in": "没有可判断的额度：窗口内的 billing/balance 请求都失败了，像是没有登录 Start Plan",
    "no_balance": "没有可判断的额度：窗口内的 billing/balance 响应都不带余额（balances 为空）",
    "no_start_plan_line": "没有 Start Plan 额度：余额落在别的套餐上，不是 account:<家族>-start-plan",
    "quota_exhausted": "没有 Start Plan 额度：start-plan 最近一次成功的响应里 remaining_units 已经是 0",
}


# ------------------------------------------------------------------ 文本报告
def _units(value) -> str:
    return f"{int(value):,}" if isinstance(value, (int, float)) else "—"


def _model(default) -> str:
    default = default if isinstance(default, dict) else {}
    return f"{default.get('providerId') or '（没有）'} / {default.get('modelId') or '—'}"


def _yes(ok: bool | None) -> str:
    return "✓" if ok else "✗"


def render_text(report: dict, title: str = "dry-run，不改文件") -> str:
    quota, checks, plan = report["quota"], report["checks"], report["plan"]
    files = report["files"]
    lines = [f"ZCode 提供方对齐巡检（{title}）", f"数据目录：{report['data_dir']}",
             f"文件：setting.json {'✓' if files['setting'] else '✗'}  "
             f"provider_config.json {'✓' if files['provider_config'] else '✗'}  "
             f"credentials.json {'✓' if files['credentials'] else '✗'}（只看键名）  "
             f"日志 {files['log_files']} 个文件，billing/balance 行 {files['billing_lines']} 条", ""]
    if quota["found"]:
        lines += [f"① 额度：有 Start Plan 额度",
                  f"   {quota['provider_id']}（家族 {quota['family']}，套餐 start-plan）",
                  f"   剩余 {_units(quota['remaining_units'])} / {_units(quota['total_units'])}，"
                  f"已用 {_units(quota['used_units'])}，模型 {quota['show_name'] or '—'}",
                  f"   来源 {quota['source']}，{quota['at']}"]
        for other in quota["others"]:
            lines.append(f"   另一个 start-plan：{other['provider_id']} 最近一次剩余 "
                         f"{_units(other['remaining_units'])}（{other['at']}）")
    else:
        lines.append(f"① 额度：{NO_QUOTA_TEXT[quota['reason']].rstrip('。')}（原因码 {quota['reason']}）")
        observed = quota.get("observed")
        if observed:
            lines.append(f"   看到的是 {observed['provider_id']}，剩余 {_units(observed['remaining_units'])}"
                         f"（{observed['at']}）")

    if checks:
        domain, kind, default = checks["family_domain"], checks["connection_kind"], checks["default_model_selection"]
        default_write = next(w for w in plan["writes"] if w["file"] == "provider_config.json")
        domain_note = "" if domain["ok"] else f"（应为 {domain['expected']}）"
        kind_note = "" if kind["ok"] else f"（应为 {kind['expected']}）"
        default_note = "" if default["ok"] else f"（providerId 应为 {default['expected_provider_id']}）"
        lines += ["", f"② 连接选择（setting.json）：{_yes(domain['ok'] and kind['ok'])}",
                  f"   providerFamilyDomain = {domain['actual'] or '（没有）'}{domain_note}",
                  f"   providerFamilyConnectionSelections.{kind['family']}.kind = {kind['actual'] or '（没有）'}{kind_note}",
                  f"③ 默认模型（provider_config.json）：{_yes(default['ok'])}",
                  f"   defaultModelSelection = {_model(default_write['current'])}{default_note}"]
    lines.append("")

    verdict = report["verdict"]
    lines.append({"aligned": "结论：一致（退出码 0）", "misaligned": "结论：家族/套餐错位（退出码 2）",
                  "no_quota": "结论：无 Start Plan 额度 / 未登录（退出码 3）"}[verdict])
    for problem in report["problems"]:
        lines.append(f"   - {problem}")
    for name, item in ((report.get("evidence") or {}).get("families") or {}).items():
        if item["diverges"]:
            lines.append(f"旁证：旧键 modelProviderFamilySelectedKeys.{name} = {item['selected_key']}"
                         f"（对应 {item['implied_kind']}），权威键却是 {item['authoritative_kind'] or '（没有）'}"
                         "——上游的 legacy 迁移是单向的")
    providers = report["credentials"]["providers"]
    if providers:
        lines.append("凭据键（只看有无）：" + "；".join(
            f"{pid} {'有' if p['identity'] else '没有'} identity 键" for pid, p in providers.items()))
        lines.append("   注意：start-plan 的登录态也可能存在 oauth / zcodejwttoken 这类前缀的键里，"
                     "「没有 identity 键」不等于没登录")

    lines.append("")
    if not plan["needed"]:
        lines.append("无需写入：连接选择和默认模型都已指向带额度的 provider。" if quota["found"]
                     else "没有可对齐的额度，不给写入建议。")
    else:
        lines.append("建议写入（照客户端 UI 选择连接时的写法，styles-7PG7NJkP.js:531）：")
        lines.append("  setting.json")
        for write in plan["writes"]:
            if write["file"] != "setting.json":
                continue
            lines.append(f"    {write['key']}：{_brief(write['current'])} → {_brief(write['value'])}"
                         if write["change"] else f"    {write['key']}：{_brief(write['current'])}（不变）")
        default_write = next(w for w in plan["writes"] if w["file"] == "provider_config.json")
        lines.append("  provider_config.json")
        default_line = f"    defaultModelSelection：{_model(default_write['current'])}"
        lines.append(f"{default_line} → {_model(default_write['value'])}" if default_write["change"]
                     else f"{default_line}（不变）")
        if not plan["model_id"]:
            lines.append("  不知道这个 provider 有哪些模型：用 --model 指定模型名，否则 defaultModelSelection 不会写")
    return "\n".join(lines)


def _brief(value) -> str:
    """按 JSON 的写法显示一个键的值（true / false 小写，对象不加空格）。"""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return "（没有）" if value is None else str(value)


def render_footer(report: dict) -> str:
    if report["mode"] == "apply":
        return "先退出 ZCode 再写入更稳妥：客户端运行时会用内存里的设置覆盖文件。"
    return ("默认只报告、不改文件。确认无误后加 --apply 写入（先打 dry-run 预览、先备份原文件），"
            "--json 输出机器可读的结果。")


# ------------------------------------------------------------------ --apply
def dump_like(original: str, obj) -> str:
    """按原文件的缩进风格输出，少制造无谓的 diff。"""
    match = INDENT.search(original)
    if match:
        return json.dumps(obj, ensure_ascii=False, indent=match.group(1)) + ("\n" if original.endswith("\n") else "")
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def write_keys(path: Path, writes: list[dict]) -> None:
    """只改列出的键，其余键值与顺序原样保留；先写临时文件再替换。"""
    original = path.read_text(encoding="utf-8-sig")
    root = json.loads(original)
    container = root["config"] if isinstance(root.get("config"), dict) else root
    for write in writes:
        target = container if write["key"] == "defaultModelSelection" else root
        target[write["key"]] = write["value"]
    eol = "\r\n" if "\r\n" in original else "\n"
    text = dump_like(original, root).replace("\n", eol)
    tmp = path.with_name(path.name + ".tmp-zcode-align")
    with tmp.open("w", encoding="utf-8", newline="") as handle:
        handle.write(text)
    os.replace(tmp, path)


def apply_plan(v2: Path, report: dict, say) -> dict:
    """先全部备份，任何一步失败都不写；然后只写 change 为真的键。"""
    todo: dict[str, list[dict]] = {}
    for write in report["plan"]["writes"]:
        if not write["change"]:
            continue
        if write["key"] == "defaultModelSelection" and not report["plan"]["model_id"]:
            say("defaultModelSelection 没有可写的模型名，跳过（用 --model 指定）")
            continue
        todo.setdefault(write["file"], []).append(write)
    result = {"ok": False, "written": [], "backups": [], "after_verdict": report["verdict"]}
    if not todo:
        return {**result, "note": "没有需要写入的键"}
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    for name in todo:
        src = v2 / name
        if not src.is_file():
            return {**result, "note": f"{name} 不存在，不新建"}
        dst = src.with_name(f"{src.name}.bak-{stamp}")
        shutil.copy2(src, dst)
        result["backups"].append(dst.name)
        say(f"已备份 {name} → {dst.name}")
    for name, writes in todo.items():
        write_keys(v2 / name, writes)
        result["written"].append(name)
        say(f"已写入 {name}：{', '.join(w['key'] for w in writes)}")
    result["ok"] = True
    return result


def scrub(value):
    """结论字段再过一遍脱敏，兜住任何夹带出来的长令牌。"""
    if isinstance(value, str):
        for pattern in _SECRET_PATTERNS:
            value = pattern.sub("***", value)
        return value
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    return value


# ------------------------------------------------------------------ 入口
class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        """参数出错用退出码 1：2 留给「家族/套餐错位」（argparse 默认也是 2，会混淆）。"""
        self.print_usage(sys.stderr)
        print(f"参数错误：{message}", file=sys.stderr)
        raise SystemExit(EXIT_TOOL)


def parse_args(argv=None):
    parser = _Parser(description="ZCode 提供方对齐巡检：有 Start Plan 额度却选不到 / 显示未就绪 时，看本地设置有没有对上。")
    parser.add_argument("--home", help="指定 HOME（默认按客户端的顺序取 ZCODE_DESKTOP_HOME_DIR / HOME / USERPROFILE）")
    parser.add_argument("--json", action="store_true", help="输出一份 JSON（dry-run 预览在 --apply 时走 stderr）")
    parser.add_argument("--apply", action="store_true", help="真的写入：先打 dry-run 预览、先备份原文件")
    parser.add_argument("--max-age-hours", type=float, default=DEFAULT_MAX_AGE_HOURS,
                        help=f"只采信多少小时内的 billing/balance 日志（默认 {DEFAULT_MAX_AGE_HOURS:g}）")
    parser.add_argument("--model", help="defaultModelSelection 要写的模型名（不知道时指定；默认沿用当前模型）")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    say = (lambda message: print(message, file=sys.stderr, flush=True)) if args.json else \
          (lambda message: print(message, flush=True))
    v2 = resolve_home(args.home) / ".zcode" / "v2"
    kwargs = {"max_age_hours": args.max_age_hours, "model": args.model}
    report = diagnose(v2, now=datetime.now(), **kwargs)
    report["mode"] = "apply" if args.apply else "dry-run"

    # 先打 dry-run 预览，再决定动不动文件
    if args.json:
        if args.apply:
            print(render_text(report, "dry-run 预览，写入前"), file=sys.stderr, flush=True)
    else:
        print(render_text(report, "dry-run，不改文件" if not args.apply else "dry-run 预览，写入前"))

    applied, final = None, report
    if args.apply:
        if report["verdict"] == "no_quota":
            say("没有可对齐的 Start Plan 额度，不写文件。")
            applied = {"ok": False, "written": [], "backups": [], "after_verdict": report["verdict"],
                       "note": "没有可对齐的 Start Plan 额度"}
        else:
            applied = apply_plan(v2, report, say)
            if applied["ok"]:
                # 写完复核：退出码与顶层结论都以复核为准，写入前的结论留在 before
                after = diagnose(v2, now=datetime.now(), **kwargs)
                applied["after_verdict"] = after["verdict"]
                final = {**after, "before": {"verdict": report["verdict"], "problems": report["problems"]}}
                say(f"复核：{'一致' if after['verdict'] == 'aligned' else '仍未对齐'}（{after['verdict']}）")
            else:
                say(f"{applied.get('note', '')}，不写文件。")

    final = {**final, "mode": report["mode"], "applied": applied}
    final["exit_code"] = EXIT_BY_VERDICT[final["verdict"]]
    if args.json:
        print(json.dumps(scrub(final), ensure_ascii=False, indent=2))
    else:
        print()
        print(render_footer(final))
    return final["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
