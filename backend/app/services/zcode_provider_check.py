"""ZCode provider 对齐的只读判定：有 Start Plan 额度，本地设置却没有指向它（家族/套餐错位）。

为什么（2026-12-27）：ZCode 桌面端有 Start Plan 额度，聊天里却选不到 / 显示「未就绪」。根因在上游——
host 侧的 legacy 迁移（out/host/chunk-V5Y4MGRO.js:1127）只在 providerFamilyConnectionSelections 不存在时，
从 modelProviderFamilySelectedKeys 推导一次，之后没有反迁移；权威键停在个人编程套餐上。
现象、两次复现与源码位置见 docs/known-issues/zcode-provider-family-migration.md。

回答三件事：
  ① 服务端当前账号有没有带额度的 Start Plan：日志里 billing/balance 的 providerId 形如 account:<家族>-start-plan，
     且 remaining_units > 0。以最新一次成功响应为准——同一天里 zai 的额度用完、客户端换到 bigmodel 是真发生过的，
     只看「曾经有一行有余额」会判错。默认只采信 48 小时内的行；
  ② setting.json 的 providerFamilyDomain、providerFamilyConnectionSelections[<家族>].kind 是否与之一致；
  ③ provider_config.json 的 defaultModelSelection 是否指向那个带额度的 provider。

只读：不联网、不写任何文件。日志行只取结论字段，不原样带出；credentials.json 可看可不看（巡检不看）。

判定逻辑只有这一份：tools/check_zcode_provider_alignment.py（命令行，dry-run / --apply）和每日凭据前瞻
（credential_watch.run）都直接 import 本模块，不 shell 出子进程。

与 switcher/provider_align.py 的分工：那边是切号后拿 aiControl 自有会话问服务端余额、然后**写**客户端配置；
这边只读本机日志与配置、只出结论（aligned / misaligned / no_quota 三态），要动手的交给人或那个工具。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

START_PROVIDER = re.compile(r"^account:(.+)-start-plan$")
LINE_TS = re.compile(r"^\[(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})(?:\.(\d+))?\]")
LOG_NAME_DATE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.log$")
DEFAULT_MAX_AGE_HOURS = 48.0

# providerFamilyConnectionSelections[家族].kind 的三种取值（chunk-V5Y4MGRO.js:1127）
KIND_START = "start-plan"
KIND_CODING = "individual-coding-plan"
KIND_TEAM = "team-coding-plan"

STATE_ALIGNED = "aligned"
STATE_MISALIGNED = "misaligned"
STATE_NO_QUOTA = "no_quota"

# 错位告警走现有的「登录凭证将过期」告警组（cred_expiring）：本就是凭据前瞻这一类告警的开关，
# 不新增事件组（新增要动设置项与前端文案）。dedup_key 用专属前缀区分，同一错位同一天只报一次。
ALERT_EVENT = "cred_expiring"
ALERT_KIND = "zcode_provider_misaligned"


# ------------------------------------------------------------------ 读文件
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


def _file_day(path: Path):
    match = LOG_NAME_DATE.match(path.name)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y-%m-%d").date()
    except ValueError:
        return None


def collect_billing(logs_dir: Path, now: datetime | None = None,
                    max_age_hours: float | None = None) -> dict:
    """日志目录里所有 billing/balance 行的结论字段。

    给了 now 与 max_age_hours 时，文件名带日期、且日期早于采信窗口起点的日志整个跳过，不逐行解析——
    日志一天一个文件、会一直涨，每日巡检不必翻完历史。文件名不带日期的照常解析。
    """
    out = {"log_files": 0, "skipped_log_files": 0, "billing_lines": 0, "records": []}
    if not logs_dir.is_dir():
        return out
    oldest = (now - timedelta(hours=max_age_hours)).date() if now and max_age_hours else None
    for path in sorted(logs_dir.glob("*.log")):
        out["log_files"] += 1
        day = _file_day(path)
        if oldest is not None and day is not None and day < oldest:
            out["skipped_log_files"] += 1
            continue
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


#: 判不出额度时的原因码 → 人话（命令行工具和巡检共用）
NO_QUOTA_TEXT = {
    "billing_log_missing": "日志里没有 billing/balance 记录（客户端还没拉过余额）",
    "billing_log_stale": "日志里的 billing/balance 记录都超出采信窗口",
    "not_logged_in": "窗口内的 billing/balance 请求都失败了，像是没有登录 Start Plan",
    "no_balance": "窗口内的 billing/balance 响应都不带余额",
    "no_start_plan_line": "余额落在别的套餐上，不是 account:<家族>-start-plan",
    "quota_exhausted": "start-plan 最近一次成功的响应里 remaining_units 已经是 0",
}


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
    kind = str(quota.get("plan") or KIND_START)      # 目标连接方式：自动判定给的、或调用方指定的
    selections = setting.get("providerFamilyConnectionSelections")
    actual_kind = _kind_of(selections.get(family)) if isinstance(selections, dict) else None
    domain = setting.get("providerFamilyDomain")
    default = config.get("defaultModelSelection")
    default = default if isinstance(default, dict) else {}
    actual_default = default.get("providerId") or None

    checks = {
        "family_domain": {"ok": domain == family, "expected": family, "actual": domain or None},
        "connection_kind": {"ok": actual_kind == kind, "family": family,
                            "expected": kind, "actual": actual_kind or None},
        "default_model_selection": {"ok": actual_default == provider_id, "expected_provider_id": provider_id,
                                    "actual_provider_id": actual_default,
                                    "actual_model_id": default.get("modelId") or None},
    }
    problems = []
    if not checks["family_domain"]["ok"]:
        problems.append(f"providerFamilyDomain 是 {domain or '（没有）'}，额度所在的家族是 {family}")
    if not checks["connection_kind"]["ok"]:
        problems.append(f"providerFamilyConnectionSelections.{family}.kind 是 {actual_kind or '（没有）'}，"
                        f"带额度的是 {kind}")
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
    """应写哪几个键、写成什么值（给命令行工具的 dry-run / --apply 用）。change 为真的才会被写入。"""
    if not quota["found"]:
        return {"needed": False, "model_id": None, "writes": []}
    family, provider_id = quota["family"], quota["provider_id"]
    kind = str(quota.get("plan") or KIND_START)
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
    new_selections = {**current_selections, family: {"kind": kind}}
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
    """只读盘点（命令行工具用的完整版），返回结论字段（不含任何凭据值、不原样带日志行）。"""
    setting_exists, setting = read_json(v2 / "setting.json")
    config_exists, config = read_json(v2 / "provider_config.json")
    cred_exists, cred = read_json(v2 / "credentials.json")
    # 「能不能读」先按原样判，再把读不出来的归一化成空对象往下走
    files = {"setting": setting_exists and isinstance(setting, dict),
             "provider_config": config_exists and isinstance(config, dict),
             "credentials": cred_exists and isinstance(cred, dict)}
    setting = setting if isinstance(setting, dict) else {}
    config_view = provider_config_view(config)

    billing = collect_billing(v2 / "logs", now, max_age_hours)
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


# ------------------------------------------------------------------ 每日巡检用的三态判定与告警文案
def default_live_dir() -> Path | None:
    """巡检默认看哪份 ZCode 数据目录：与切号流程同一套定位（switcher.locator.live_dir，认 %USERPROFILE%
    与 setting.json 的 dataBaseDir——数据目录被挪到别的盘时两边看的才是同一份数据）。

    没有这个客户端的定位配置、或目录不存在 → None（没装客户端，不是问题）。
    """
    try:
        from ..switcher import locator
        spec = locator.get("zcode")
        if not spec:
            return None
        live = Path(locator.live_dir(spec))
    except Exception:
        return None
    return live if live.is_dir() else None


# 目标套餐在客户端里还列不列得出来：config.json 的 provider 是客户端自己那份供应商清单，
# 键不见了 / 被关掉 = 客户端不再提供这个连接方式（Start Plan 被官方停用后就是这样）。
AVAIL_ENABLED = "enabled"
AVAIL_PRESENT = "present"
AVAIL_MISSING = "missing"
AVAIL_DISABLED = "disabled"
AVAIL_UNKNOWN = "unknown"


#: 连接方式 kind → 客户端 config.json 里 provider 键的后缀。**两套命名不是一回事**：
#: 账号 provider 叫 account:<家族>-individual-coding-plan，而 config.json 的供应商键叫
#: builtin:<家族>-coding-plan（团队套餐也用这个键——见 legacy_implied_kind 里 team-plan 的写法）。
#: 只有 start-plan 两边同名。以前 plan_availability 直接拼 <家族>-<kind>，对非 start-plan 的套餐
#: 会去查一个不存在的键，于是把「个人编程套餐」误判成 missing。
PROVIDER_KEY_SUFFIX = {KIND_START: "start-plan", KIND_CODING: "coding-plan", KIND_TEAM: "coding-plan"}


def provider_key_for(family: str, kind: str) -> str:
    """(家族, 连接方式) → 客户端 config.json 里的 provider 键；认不出返回空串（不猜）。"""
    suffix = PROVIDER_KEY_SUFFIX.get(str(kind or "").strip())
    return f"builtin:{family}-{suffix}" if suffix and family else ""


def availability_from_providers(providers, family: str, kind: str, *, exists: bool = True) -> dict:
    """「目标套餐在客户端里还列不列得出来」的**唯一**判断，不读盘（providers 即 config.json 的 provider 映射）。

    对齐（切号流程 / dry-run 预览）与巡检都调这一个，避免三处各写一套口径：
    provider_align 与 zcode_align 以前完全不看这个键，于是 Start Plan 被官方停用之后
    仍然会把客户端指回一个已经列不出来的套餐（巡检说「不可用」、切号却照写）。

    返回 {state, key, available}：state ∈ enabled / present / missing / disabled / unknown；
    available 只有 enabled / present 才是 True，missing / disabled 是 False，读不到一律 None。
    读不到时不给结论——不能凭「没看到」就说套餐没了。
    """
    key = provider_key_for(family, kind)
    if not key:
        return {"state": AVAIL_UNKNOWN, "key": "", "available": None}
    if not exists or not isinstance(providers, dict):
        return {"state": AVAIL_UNKNOWN, "key": key, "available": None}
    item = providers.get(key)
    if not isinstance(item, dict):
        return {"state": AVAIL_MISSING, "key": key, "available": False}
    enabled = item.get("enabled")
    if enabled is False:
        return {"state": AVAIL_DISABLED, "key": key, "available": False}
    return {"state": AVAIL_ENABLED if enabled is True else AVAIL_PRESENT, "key": key, "available": True}


def plan_availability(live: Path, family: str, kind: str) -> dict:
    """只读判断「目标套餐在客户端里还可不可用」。不读 credentials.json（那是凭据，巡检不碰）。

    判断本身在 availability_from_providers：这里只负责把 config.json 读出来。
    """
    exists, config = read_json(Path(live) / "config.json")
    providers = config.get("provider") if isinstance(config, dict) else None
    return availability_from_providers(providers, family, kind, exists=exists)


def suggestion_for(result: dict, checks: dict, available: bool | None = None) -> str:
    """错位时建议怎么改：照客户端 UI 的办法（在界面里改连接方式），aiControl 自己不动文件。

    目标套餐在客户端里已经不可用（清单里没有这个 provider 键 / 被关掉）时不能再叫用户切过去：
    Start Plan 被官方停用后就是这种情况，照着旧文案做只会白折腾。判不出来时按「先去确认」写，
    不能把一个没核实过的套餐当成还能用。
    """
    family = result["family"]
    kind = result["expected"]
    if available is False:
        return (f"客户端里已经没有 {family} 家族的 {kind} 这个连接方式（可能已被官方停用）："
                f"先在客户端「设置 → 模型设置」看看 {family} 家族现在还列得出哪些套餐，按客户端的选项重新选；"
                f"不要再把连接方式改成 {kind}（aiControl 只告警，不改文件）")
    parts = [f"先在客户端「设置 → 模型设置」确认 {family} 家族的 {kind} 仍可用，再把它选为连接方式"]
    if not checks["default_model_selection"]["ok"]:
        parts.append(f"把默认模型指向 {result['provider_id']}")
    if not checks["family_domain"]["ok"]:
        parts.append(f"把当前家族（providerFamilyDomain）切到 {family}")
    return "，".join(parts) + "（aiControl 只告警，不改文件）"


def check(live_dir, *, max_age_hours: float = DEFAULT_MAX_AGE_HOURS, now: datetime | None = None) -> dict:
    """每日巡检用的判定：返回 state ∈ aligned / misaligned / no_quota，以及 family / expected / actual / suggestion。

    只读 setting.json、provider_config.json 和 logs/ 下的 billing/balance 行；不读 credentials.json，不写任何文件。
    """
    live = Path(live_dir)
    now = now or datetime.now()
    _exists, setting = read_json(live / "setting.json")
    setting = setting if isinstance(setting, dict) else {}
    _exists, config = read_json(live / "provider_config.json")
    quota = judge_quota(collect_billing(live / "logs", now, max_age_hours), now, max_age_hours)
    checks, problems, _evidence = check_alignment(quota, setting, provider_config_view(config))

    state = (STATE_NO_QUOTA if not quota["found"] else
             STATE_ALIGNED if all(c["ok"] for c in checks.values()) else STATE_MISALIGNED)
    # 期望的套餐还列在客户端的供应商清单里吗：只读 config.json，不读凭据、不联网
    availability = plan_availability(live, quota["family"], KIND_START)
    kind = checks.get("connection_kind") or {}
    default = checks.get("default_model_selection") or {}
    result = {
        "state": state,
        "family": quota["family"], "plan": quota["plan"], "provider_id": quota["provider_id"],
        "expected": kind.get("expected"), "actual": kind.get("actual"),
        "domain": (checks.get("family_domain") or {}).get("actual"),
        "default_provider_id": default.get("actual_provider_id"),
        "remaining_units": quota["remaining_units"], "total_units": quota["total_units"],
        "used_units": quota["used_units"], "at": quota["at"], "source": quota["source"],
        "others": quota["others"], "quota_reason": quota["reason"],
        "problems": problems, "suggestion": "", "note": "",
        "expected_available": availability["available"],
        "expected_available_state": availability["state"], "expected_provider_key": availability["key"],
    }
    if state == STATE_MISALIGNED:
        result["suggestion"] = suggestion_for(result, checks, availability["available"])
        result["note"] = "；".join(problems)
    elif state == STATE_ALIGNED:
        result["note"] = f"一致：{quota['provider_id']} 有额度，连接方式与默认模型都指向它"
    else:
        # 判不出额度就没有可对齐的对象：如实写「无法判定」，不能当成一致
        result["note"] = f"无法判定是否对齐：{NO_QUOTA_TEXT[quota['reason']]}"
    return result


def _units(value) -> str:
    return f"{int(value):,}" if isinstance(value, (int, float)) else "—"


def alert_message(result: dict) -> tuple[str, list[str], str]:
    """错位告警的标题与正文：认到哪个家族/套餐、期望 kind、实际 kind、建议动作。"""
    family = result["family"]
    title = f"ZCode 提供方错位：{family} 家族有 Start Plan 额度，连接方式不对"
    quota = f"认到：{family} 家族的 start-plan（{result['provider_id']}"
    if result.get("remaining_units") is not None:
        total = result.get("total_units")
        quota += f"，剩余 {_units(result['remaining_units'])} / {_units(total)}" if total is not None \
            else f"，剩余 {_units(result['remaining_units'])}"
    if result.get("source"):
        quota += f"，来源 {result['source']}"
    quota += "）"
    lines = [quota,
             f"期望 kind：{result['expected']}；实际：providerFamilyConnectionSelections.{family}.kind = "
             f"{result['actual'] or '（没有）'}"]
    # 首条是汇总；连接方式那一条上面「期望 / 实际」已经说清，不再重复，只补其它没对上的键（域名 / 默认模型）
    lines.extend(problem for problem in result["problems"][1:]
                 if not problem.startswith("providerFamilyConnectionSelections."))
    lines.append(f"建议：{result['suggestion']}")
    return title, lines, "warn"


def alert_dedup_key(result: dict, now: datetime) -> str:
    """同一个错位（同一家族、同一种实际连接方式）同一天只报一次；换了一个错位就另报。"""
    day = now.strftime("%Y-%m-%d")
    return f"{ALERT_KIND}|{result['family']}|{result['actual'] or 'none'}|{day}"
