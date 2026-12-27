"""切号后按服务端额度对齐「provider 家族 / 连接方式」。

**背景**（根因见诊断报告 zcode-start-plan-family-rootcause.md）：客户端真正消费的是
`setting.json` 的 `providerFamilyConnectionSelections[family].kind`，它是客户端对 legacy
`modelProviderFamilySelectedKeys` 做**一次性迁移**的产物——迁移之后 legacy 键就不再被消费。
所以「只换 credentials.json」不够：这个键还指着上一个账号的套餐 → 模型页显示「未就绪」、
发送回落到需要真 API Key 的模板 provider（zai-api）→「当前模型未配置 API Key 或 Key 格式无效」。

**家族归属的权威来源是服务端**：`billing/balance` 返回的 providerId（`account:<family>-<kind>`）
与 `plans[].plan_id`。**不用本地配置猜家族**——CreditDaddy 就是用「有没有 zai_cn 键」猜的，
把双端账号恒判成 zai 家族，把 bigmodel 的 Start Plan 整族隐藏。

三条约定：

1. **幂等**：已经是目标状态时**一个字节都不写**（写同样的内容也算写：mtime 会变）。
2. **只读源不写**：凭据来源是 external / import（别的工具在用这条会话）时只给建议，不碰客户端配置。
3. **写不进去就报错**：写失败抛 AlignError，由切号流程回滚——不能停在「切了但指错渠道」的中间态。

服务端答案一律走**可注入**的 balance_fn：测试里注入假数据，绝不发真实网络请求。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import httpx

from ..adapters.credentials import session_owner_markers

#: 客户端的两个账号家族
FAMILIES = ("zai", "bigmodel")
#: 客户端认的三种「家族连接方式」
KINDS = ("start-plan", "individual-coding-plan", "team-coding-plan")
#: 默认模型（客户端模型页里的 GLM-5.4）
DEFAULT_MODEL_ID = "GLM-5.4"
#: z.ai 的额度接口
ZAI_BALANCE = "https://zcode.z.ai/api/v1/zcode-plan/billing/balance"
APP_VERSION = "3.14.3"
TIMEOUT = 10.0


class AlignError(Exception):
    """对齐写不进去：调用方（切号流程）要回滚，不能留在「切了但指错渠道」的中间态。"""


# ---------------------------------------------------------------- 解析：服务端答案 → 家族 + 连接方式

def parse_provider_id(provider_id: str) -> tuple[str, str]:
    """providerId → (family, kind)：`account:bigmodel-start-plan` → ("bigmodel", "start-plan")。

    认不出就返回 ("", "")——模板 provider（`account:zai-api` 之类）与别的拼法都不猜。
    """
    text = str(provider_id or "").strip()
    if text.startswith("account:"):
        text = text[len("account:"):]
    for family in FAMILIES:
        if not text.startswith(family + "-"):
            continue
        tail = text[len(family) + 1:]
        for kind in KINDS:
            if tail == kind:
                return family, kind
    return "", ""


def parse_plan_id(plan_id: str) -> str:
    """plan_id → kind：`zcode-v3-start-plan-1225-…` → "start-plan"。

    带 team 的是团队套餐；光有 coding-plan 是个人套餐；认不出返回空串。
    """
    text = str(plan_id or "").strip().lower()
    if not text:
        return ""
    if "team" in text and "coding-plan" in text:
        return "team-coding-plan"
    if "start-plan" in text:
        return "start-plan"
    if "coding-plan" in text:
        return "individual-coding-plan"
    return ""


def kind_of_selected_key(selected: str) -> str:
    """legacy 键 `coding-plan:builtin:<family>-…` → 权威键的 kind（同一件事的两种写法）。

    start-plan → start-plan；coding-plan → individual-coding-plan；team-coding-plan → team-coding-plan。
    """
    text = str(selected or "").strip()
    prefix = "coding-plan:builtin:"
    if not text.startswith(prefix):
        return ""
    tail = text[len(prefix):]
    for family in FAMILIES:
        if not tail.startswith(family + "-"):
            continue
        rest = tail[len(family) + 1:]
        if rest == "start-plan":
            return "start-plan"
        if rest == "coding-plan":
            return "individual-coding-plan"
        if rest == "team-coding-plan":
            return "team-coding-plan"
    return ""


def _provider_id_of(item: dict) -> str:
    for key in ("provider_id", "providerId", "provider", "account_provider_id"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _remaining_of(item: dict) -> float | None:
    for key in ("remaining_units", "available_units", "left_units", "remaining"):
        value = item.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    total, used = item.get("total_units"), item.get("used_units")
    if isinstance(total, (int, float)) and isinstance(used, (int, float)):
        return float(total) - float(used)
    return None


def resolve_plan(balance) -> dict:
    """服务端 billing/balance 的返回体 → 这个账号「带额度的那个 provider」。

    规则：
      1. 候选 = balances[]（额度包）+ status=active 的 plans[]（套餐）；
      2. 每个候选的 providerId 决定 family 与 kind；providerId 缺了就用 plan_id 推 kind；
      3. **带额度**（remaining > 0）的候选优先；
      4. 认不出 family / kind → 返回 {"reason": …}（不写、不猜）。
    """
    if not isinstance(balance, dict) or not balance:
        return {"reason": "服务端没有返回额度信息"}
    data = balance.get("data") if isinstance(balance.get("data"), dict) else {}
    plans = [p for p in (data.get("plans") or []) if isinstance(p, dict)]
    balances = [b for b in (data.get("balances") or []) if isinstance(b, dict)]
    candidates: list[dict] = []
    for item in balances:
        raw = _provider_id_of(item)
        family, kind = parse_provider_id(raw)
        if not kind:
            kind = parse_plan_id(item.get("plan_id") or item.get("show_name") or item.get("name"))
        candidates.append({"raw": raw, "family": family, "kind": kind,
                           "remaining": _remaining_of(item), "source": "balances"})
    for item in plans:
        if str(item.get("status") or "").strip().lower() != "active":
            continue
        raw = _provider_id_of(item)
        family, kind = parse_provider_id(raw)
        if not kind:
            kind = parse_plan_id(item.get("plan_id") or item.get("name"))
        candidates.append({"raw": raw, "family": family, "kind": kind,
                           "remaining": None, "source": "plans"})
    if not candidates:
        return {"reason": "服务端没有返回任何套餐（plans 与 balances 都是空的）"}
    usable = [c for c in candidates if c["family"] and c["kind"]]
    if not usable:
        return {"reason": "服务端返回的套餐里认不出家族与连接方式（provider_id / plan_id 都不认识）"}
    with_quota = [c for c in usable if (c["remaining"] or 0) > 0]
    best = (with_quota or usable)[0]
    return {"family": best["family"], "kind": best["kind"],
            "provider_id": f"account:{best['family']}-{best['kind']}",
            "raw_provider_id": best["raw"], "remaining": best["remaining"],
            "source": best["source"]}


# ---------------------------------------------------------------- 只读源

def read_only_source(key: str, uid: str, meta: dict | None = None) -> tuple[bool, str]:
    """这个账号的凭据来源是不是只读（external / import）。返回 (是否只读, 原因)。

    口径与 renew.snapshot_is_shared / adapters.credentials 一致：
      · 快照 meta 标了 external_shared / recovered_from=external → 共享会话，别动；
      · 账号库里的凭据带 externalSession / authFile 标记 → 外部工具收编来的，只读复用；
      · 账号库里的凭据显式写 session_owner=external → 同上。
    判不出来（没有账号库凭据 / 没有标记）→ **不算只读**：切号本身就是在客户端现场做的。
    """
    meta = meta or {}
    if str(meta.get("recovered_from") or "").strip() == "external" or bool(meta.get("external_shared")):
        return True, "快照标记为外部共享会话（external）"
    cred = _account_credential(key, uid)
    if cred:
        markers = session_owner_markers(cred)
        if markers:
            return True, "账号库里的凭据带外部来源标记（" + "、".join(sorted(markers)) + "）"
        if str(cred.get("session_owner") or "").strip() == "external":
            return True, "账号库里的凭据声明 session_owner=external（外部收编，只读复用）"
    return False, ""


def _account_credential(key: str, uid: str) -> dict:
    """账号库里 uid 对得上的那条凭据；没有 / 读不出来 → 空 dict。"""
    if not key or not uid:
        return {}
    try:
        from . import auto
        item = auto.credential_for(key, uid)
    except Exception:
        return {}
    cred = (item or {}).get("credential") or {}
    return cred if isinstance(cred, dict) else {}


# ---------------------------------------------------------------- 默认的「读服务端余额」

def default_balance_fn(key: str, uid: str) -> dict | None:
    """默认实现：向 zcode.z.ai 要 billing/balance 的返回体；拿不到就返回 None。

    三条硬约束：

    1. **只用 aiControl 自有的会话**：外部收编（externalSession / authFile / session_owner=external）
       的凭据是别的工具在用的会话，aiControl 不拿去发请求（一条会话只能有一方用）。
    2. **测试进程里绝不发真实网络请求**：pytest 下直接返回 None——测试一律注入假数据。
    3. 客户端自己的 credentials.json 里 token 是 enc:v2:os 加密值，本机读不出来 →
       只能用账号库里那条凭据的 token。
    """
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("PYTEST_VERSION"):
        return None
    token = _aicontrol_token(key, uid)
    if not token:
        return None
    headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": f"ZCode/{APP_VERSION}",
        "HTTP-Referer": "https://zcode.z.ai",
        "X-Title": "Z Code@electron",
        "X-ZCode-App-Version": APP_VERSION,
        "X-Release-Channel": "stable",
        "X-Client-Language": "zh-CN",
        "X-Client-Timezone": "Asia/Shanghai",
    }
    try:
        with httpx.Client(timeout=TIMEOUT) as client:
            reply = client.get(f"{ZAI_BALANCE}?app_version={APP_VERSION}", headers=headers)
    except Exception:
        return None
    if reply.status_code >= 400:
        return None
    try:
        body = reply.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _aicontrol_token(key: str, uid: str) -> str:
    """账号库里这个账号的 token（只用 aiControl 自有的会话）。"""
    cred = _account_credential(key, uid)
    if not cred:
        return ""
    if session_owner_markers(cred):
        return ""
    if str(cred.get("session_owner") or "").strip() == "external":
        return ""
    for name in ("token", "accessToken", "access_token", "apiKey"):
        value = str(cred.get(name) or "").strip()
        if value:
            return value
    return ""


# ---------------------------------------------------------------- 对齐

def align_provider(*, live_dir, balance_fn=None, key: str = "", uid: str = "",
                   read_only=None, now_ms=None, model_id: str = DEFAULT_MODEL_ID,
                   meta: dict | None = None) -> dict:
    """按服务端额度对齐客户端的 provider 家族 / 连接方式。

    返回 {"ok", "status", "family", "kind", "provider_id", "changes", "warnings", "advice", "reason"}。
    status：aligned（写了）/ already_aligned（不用写）/ read_only（只读源，只给建议）/ no_plan（认不出套餐）。
    """
    live = Path(live_dir)
    warnings: list[str] = []
    probe = balance_fn if balance_fn is not None else default_balance_fn
    balance = probe(key, uid)
    plan = resolve_plan(balance)

    if isinstance(read_only, bool):
        ro = read_only
        why = "调用方判定为只读源（external / import）" if read_only else ""
    else:
        ro, why = read_only_source(key, uid, meta)
    if ro:
        return {"ok": True, "status": "read_only", "family": str(plan.get("family") or ""),
                "kind": str(plan.get("kind") or ""), "provider_id": str(plan.get("provider_id") or ""),
                "changes": [], "warnings": [why] if why else [], "advice": _advice(plan),
                "reason": why}
    if plan.get("reason"):
        return {"ok": True, "status": "no_plan", "family": "", "kind": "", "provider_id": "",
                "changes": [], "warnings": [], "advice": "", "reason": str(plan["reason"])}

    family, kind = str(plan["family"]), str(plan["kind"])
    provider_id = str(plan["provider_id"])
    # 目标套餐在客户端的供应商清单里还列不列得出来：判断来自 services.zcode_provider_check
    # （巡检、dry-run 预览、面板用的是同一个函数）。列不出来 / 被关掉时**不写**——
    # 把客户端指回一个已经不可用的套餐，只是换一种方式显示「未就绪」，而且会让切号后的现场更难解释。
    availability = _plan_availability(live, family, kind)
    # 只有「客户端的供应商清单里根本没有这个键」才算套餐没了。enabled=false 不算：那是用户关掉的开关，
    # 切号流程本来就要把它打开（zcode_align._align_providers），拿它当「不可用」会把正常切号全挡下来。
    if availability["state"] == "missing":
        return {"ok": True, "status": "plan_unavailable", "family": family, "kind": kind,
                "provider_id": provider_id, "changes": [], "availability": availability,
                "advice": _advice(plan), "warnings": [
                    f"目标套餐 {availability['key']} 不在客户端的供应商清单里（可能已被官方停用）："
                    "没有改家族选择，也没有改默认模型"],
                "reason": f"目标套餐 {availability['key']} 在客户端里已不存在（missing）"}
    stamp = int(now_ms) if now_ms is not None else int(time.time() * 1000)
    changes: list[str] = []

    setting = _load_json(live / "setting.json", warnings, "家族选择")
    if setting is not None:
        touched = _align_setting(setting, family, kind, stamp)
        if touched:
            changes.extend(touched)
            _write_json(live / "setting.json", setting)
    provider_config = _load_json(live / "provider_config.json", warnings, "默认模型")
    if provider_config is not None:
        touched = _align_selection(provider_config, provider_id, model_id)
        if touched:
            changes.extend(touched)
            _write_json(live / "provider_config.json", provider_config)

    return {"ok": True, "status": ("aligned" if changes else "already_aligned"),
            "family": family, "kind": kind, "provider_id": provider_id,
            "changes": changes, "warnings": warnings, "advice": "", "reason": "",
            "availability": availability}


def _plan_availability(live: Path, family: str, kind: str) -> dict:
    """目标套餐在客户端里还可不可用（只读 config.json）。

    判不出来（没装客户端 / 没有 config.json）→ available=None，按老行为照写；判不出来的事不阻断切号。
    判断本身只有一份：services.zcode_provider_check.availability_from_providers。
    """
    try:
        from ..services import zcode_provider_check
        return zcode_provider_check.plan_availability(Path(live), family, kind)
    except Exception:                                # 判断失败不该让切号停在半路：按「判不出来」走
        return {"state": "unknown", "key": f"builtin:{family}-{kind}", "available": None}


def _advice(plan: dict) -> str:
    """只读源时给用户的建议：这个账号「该怎么对齐」。"""
    family, kind = str(plan.get("family") or ""), str(plan.get("kind") or "")
    provider_id = str(plan.get("provider_id") or "")
    head = "这个账号的凭据来源是只读（external / import），aiControl 不改客户端配置"
    if not family or not kind:
        return head + "；请在客户端里自己确认「家族连接方式」与默认模型是否指向带额度的套餐"
    return (head + f"；建议在客户端里把 {family} 家族的连接方式设为 {kind}"
            f"（providerFamilyConnectionSelections.{family}.kind），"
            f"并把默认模型指向 {provider_id} / {DEFAULT_MODEL_ID}")


def _align_setting(setting: dict, family: str, kind: str, stamp: int) -> list[str]:
    """按客户端 UI 的同一套规则写这四个键（renderer styles-7PG7NJkP.js:531）。

    客户端在用户改「家族连接方式」时写的是：
      providerFamilyDomain / providerFamilyDomainUpdatedAt / providerFamilyDomainMigrated
      providerFamilyConnectionSelections[family] = {kind}
    时间戳规则：max(now, 旧值+1)。已经是目标状态 → 返回空列表（不写）。
    """
    selections = setting.get("providerFamilyConnectionSelections")
    has_selections = isinstance(selections, dict)
    current = selections.get(family) if has_selections else None
    current_kind = str(current.get("kind") or "") if isinstance(current, dict) else ""
    if (current_kind == kind
            and str(setting.get("providerFamilyDomain") or "") == family
            and setting.get("providerFamilyDomainMigrated") is True):
        return []                                   # 已经是目标状态：一个字节都不动
    if not has_selections:
        selections = {}
    selections[family] = {"kind": kind}
    setting["providerFamilyConnectionSelections"] = selections
    setting["providerFamilyDomain"] = family
    setting["providerFamilyDomainUpdatedAt"] = max(stamp, _as_int(setting.get("providerFamilyDomainUpdatedAt")) + 1)
    setting["providerFamilyDomainMigrated"] = True
    return ["setting.json:providerFamilyDomain",
            "setting.json:providerFamilyDomainUpdatedAt",
            "setting.json:providerFamilyDomainMigrated",
            f"setting.json:providerFamilyConnectionSelections.{family}.kind"]


def _align_selection(provider_config: dict, provider_id: str, model_id: str) -> list[str]:
    """provider_config.json 的 config.defaultModelSelection → 带额度的那个账号 provider。"""
    config = provider_config.get("config")
    if not isinstance(config, dict):
        config = {}
    current = config.get("defaultModelSelection")
    if (isinstance(current, dict) and str(current.get("providerId") or "") == provider_id
            and str(current.get("modelId") or "") == model_id):
        return []
    config["defaultModelSelection"] = {"providerId": provider_id, "modelId": model_id}
    provider_config["config"] = config
    return ["provider_config.json:config.defaultModelSelection"]


def _as_int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _load_json(path: Path, warnings: list[str], label: str = "") -> dict | None:
    """读一个 JSON 文件：不在 → 告警 + None（没这个文件就没法对齐它）；读不出来 → 告警 + None。"""
    if not path.is_file():
        warnings.append(f"{path.name} 不在（{label or '客户端还没建过这个文件'}）：这个文件没对齐")
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        warnings.append(f"{path.name} 读不出来（不是合法 JSON）：这个文件没对齐")
        return None
    if not isinstance(data, dict):
        warnings.append(f"{path.name} 不是 JSON 对象：这个文件没对齐")
        return None
    return data


def _write_json(path: Path, data: dict) -> None:
    """先写临时文件再 replace：写不进去就抛 AlignError（切号流程据此回滚）。"""
    temp = path.with_name(path.name + ".acctl-align-tmp")
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        temp.replace(path)
    except OSError as e:
        try:
            temp.unlink()
        except OSError:
            pass
        raise AlignError(f"{path.name} 写不进去（{type(e).__name__}：{e}）") from e
