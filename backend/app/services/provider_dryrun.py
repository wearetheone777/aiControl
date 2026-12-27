"""provider 家族/套餐对齐的「只算不写」预览（dry-run）。

给用户看的「改前先看清单」：给定目标家族 family 与连接方式 kind（或者「按服务端额度自动选」），
回答——要改哪个文件、哪个键、当前值 → 目标值，以及哪些文件不会被碰。**全程不写盘。**

三条约定：

1. **本模块没有写盘路径**：只有 preview()，没有 apply / write / save，代码里也不出现
   write_text / open / os.replace / unlink / mkdir / shutil 这类调用（tests 用 AST 钉死）。
   要动手的是切号流程（switcher.provider_align，切完必须写、写不进要回滚）和命令行工具
   （tools/check_zcode_provider_alignment.py --apply），不是这里。
2. **判定与巡检同源**：不复制第二套规则，直接调 services.zcode_provider_check 的
   judge_quota / check_alignment / build_plan / plan_availability / suggestion_for。
   于是「错位 / 无法判定」的分流与每日 07:30 那次检查、与面板「重新检查」接口逐字一致。
3. **判不出来就说 unknown，绝不猜一个值当修正**：没额度、没登录、日志超出采信窗口一律 unknown；
   目标套餐在客户端的供应商清单里已经不存在 / 被关掉时返回 plan_unavailable，同样不给修正值。

返回结构（顶层）：tool / mode / would_write / ok / status / check_state / reason_code / reason /
live_dir / target / plan_available / quota / files / changes / untouched / problems / evidence /
suggestion / note / errors / payload。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from . import zcode_provider_check as core

#: 预览结论（面板只需认这几个值）
STATUS_ALIGNED = "aligned"                     # 一致 → 无需修改
STATUS_MISALIGNED = "misaligned"               # 错位 → 给出修正预览
STATUS_UNKNOWN = "unknown"                     # 判不了（无额度 / 未登录 / 文件缺失）
STATUS_PLAN_UNAVAILABLE = "plan_unavailable"   # 目标套餐在客户端里已不存在
STATUS_ERROR = "error"                         # 连算都算不了（参数不合法 / 文件读不出来）

#: 预览结论 → 巡检三态（结构与 zcode_provider_check 对齐：错位不可用时巡检也报 misaligned）
CHECK_STATE = {
    STATUS_ALIGNED: core.STATE_ALIGNED,
    STATUS_MISALIGNED: core.STATE_MISALIGNED,
    STATUS_PLAN_UNAVAILABLE: core.STATE_MISALIGNED,
    STATUS_UNKNOWN: core.STATE_NO_QUOTA,
}

#: 绝不进写清单的文件（每一条都要说清为什么，面板直接展示给人看）
NEVER_TOUCH = (
    ("credentials.json", "凭据文件：本机读不到客户端主密钥、也没法按它的格式重新加密，任何情况下都不写"),
    ("config.json", "provider 开关只在切号流程里按渠道切换；对齐预览不预演开关"),
    ("telemetry-state.json", "deviceMid 只在切号时按账号确定性派生，对齐不动设备号"),
    ("cli/db/db.sqlite", "会话库：结构上不在任何白名单里，切号也不会写"),
    ("v2/tasks-index.sqlite", "任务索引：同上"),
    ("logs", "客户端日志：只读，用来判服务端额度"),
)

#: 三种「目标套餐在客户端里还列不列得出来」的人话补充（口径同 zcode_provider_check.plan_availability）
_AVAIL_NOTE = {
    core.AVAIL_ENABLED: "客户端供应商清单里有这个套餐且是启用状态",
    core.AVAIL_PRESENT: "客户端供应商清单里有这个套餐（enabled 未知）",
    core.AVAIL_DISABLED: "客户端把这个套餐关掉了（provider.<key>.enabled = false）",
    core.AVAIL_MISSING: "客户端的供应商清单里没有这个套餐（可能已被官方停用）",
    core.AVAIL_UNKNOWN: "读不到客户端的供应商清单：不能凭「没看到」就说套餐没了",
}


# ---------------------------------------------------------------- 入口
def preview(live_dir, *, family: str = "", kind: str = "",
            max_age_hours: float = core.DEFAULT_MAX_AGE_HOURS,
            now: datetime | None = None, model: str | None = None) -> dict:
    """算一份「如果按目标对齐，会改哪几个键」的清单；不写任何文件。

    family + kind 都给了 → 按给定目标预览；都不给 → 按本机日志里的服务端额度自动选
    （与巡检同一个 judge_quota）。只给一半、或给了不认识的家族 / 连接方式 → 报错（不猜）。

    ok 说的是「预览自己算完了没有」，和「要不要改」是两件事：
      aligned / misaligned          → ok=True（拿到完整清单）
      unknown（无额度 / 未登录）     → ok=True（这是一个有效结论：现在判不了）
      plan_unavailable              → ok=True（这也是有效结论：目标套餐不可用）
      unknown（文件缺失）/ error     → ok=False（连算都算不了，不许静默成功）
    """
    live = Path(live_dir)
    start = now or datetime.now()
    family, kind = str(family or "").strip(), str(kind or "").strip()
    out = _skeleton(live, family, kind)

    # ① 目标：给定 family+kind，或按服务端额度自动选
    if family or kind:
        problem = _target_problem(family, kind)
        if problem:
            return _error(out, "bad_target", problem)
        quota = {"found": True, "family": family, "plan": kind,
                 "provider_id": f"account:{family}-{kind}", "remaining_units": None,
                 "total_units": None, "used_units": None, "show_name": None, "at": None,
                 "source": "explicit", "others": [], "reason": "", "observed": None}
        out["target"].update(family=family, kind=kind, provider_id=quota["provider_id"], source="explicit")
    else:
        quota = core.judge_quota(core.collect_billing(live / "logs", start, max_age_hours), start, max_age_hours)
        if not quota["found"]:
            out["quota"] = _quota_view(quota)
            out["status"] = STATUS_UNKNOWN
            out["check_state"] = CHECK_STATE[STATUS_UNKNOWN]
            out["reason_code"] = str(quota["reason"])
            out["reason"] = core.NO_QUOTA_TEXT.get(str(quota["reason"]), str(quota["reason"]))
            out["note"] = "无法判定要对齐到什么：不给任何修正值（不猜）"
            return out
        out["quota"] = _quota_view(quota)
        out["target"].update(family=quota["family"], kind=quota["plan"],
                             provider_id=quota["provider_id"], source="server-quota")
    family, kind = out["target"]["family"], out["target"]["kind"]

    # ② 要写的两份文件都读出来（读不出来是错误，不是「没问题」）
    setting_ok, setting, setting_err = _read(live / "setting.json")
    config_ok, provider_config, config_err = _read(live / "provider_config.json")
    out["files"] = [_file_entry(live / "setting.json", "setting.json", setting_ok),
                    _file_entry(live / "provider_config.json", "provider_config.json", config_ok)]
    for name, ok, err in (("setting.json", setting_ok, setting_err),
                          ("provider_config.json", config_ok, config_err)):
        if err:
            return _error(out, "file_unreadable", err)
        if not ok:
            return _error(out, "file_missing", f"{name} 不在（客户端还没建过这个文件？）：没法预览要对齐哪些键")

    # ③ 目标套餐在客户端里还列不列得出来（只读 config.json，与巡检同一个判断）
    availability = core.plan_availability(live, family, kind)
    out["plan_available"] = {**availability, "note": _AVAIL_NOTE.get(availability["state"], "")}

    view = core.provider_config_view(provider_config)
    checks, problems, evidence = core.check_alignment(quota, setting, view)
    out["problems"], out["evidence"] = problems, evidence
    advice_target = {"family": family, "expected": kind, "provider_id": out["target"]["provider_id"]}

    # ④ 目标套餐已经从客户端的供应商清单里消失：报不可用，不给修正值（不能把客户端指回一个列不出来的套餐）。
    #    enabled=false 不算——那是用户关掉的开关，切号流程本来就要打开它，所以照常给清单、只是提一句。
    removed = availability["state"] == core.AVAIL_MISSING
    if availability["state"] == core.AVAIL_DISABLED:
        problems.append(f"客户端当前把 {availability['key']} 关着：切号流程会把它打开（本预览不改 config.json）")
    if removed:
        out["status"] = STATUS_PLAN_UNAVAILABLE
        out["check_state"] = CHECK_STATE[STATUS_PLAN_UNAVAILABLE]
        out["reason_code"] = availability["state"]
        out["reason"] = (f"目标套餐在客户端里已不可用：{availability['key']} "
                         f"{'被关掉了' if availability['state'] == core.AVAIL_DISABLED else '不在供应商清单里'}")
        out["suggestion"] = core.suggestion_for(advice_target, checks, False)
        out["note"] = "目标套餐不可用：不给修正值，也不预演任何键改动"
        for item in out["files"]:
            item["keys"], item["will_change"] = [], False
        return out

    # ⑤ 应当写什么（照客户端 UI 改连接方式的那套规则，与巡检的建议同一份）
    plan = core.build_plan(quota, setting, view, model, start)
    if not plan["needed"]:
        out["status"] = STATUS_ALIGNED
        out["check_state"] = CHECK_STATE[STATUS_ALIGNED]
        out["note"] = "无需修改：连接方式与默认模型都已指向目标 provider（dry-run 没有写任何文件）"
        out["files"] = [_with_keys(item, plan, family, setting) for item in out["files"]]
        return out

    current_kind = _selection_kind(setting, family)
    out["changes"] = _changes(plan, live, family, current_kind)
    out["payload"] = [{"file": w["file"], "key": w["key"], "value": w["value"]}
                      for w in plan["writes"] if w["change"]]
    out["files"] = [_with_keys(item, plan, family, setting, out["changes"]) for item in out["files"]]
    out["status"] = STATUS_MISALIGNED
    out["check_state"] = CHECK_STATE[STATUS_MISALIGNED]
    advice_available = False if removed else (True if availability["available"] else None)
    out["suggestion"] = core.suggestion_for(advice_target, checks, advice_available)
    out["note"] = f"要改 {len(out['changes'])} 个键；dry-run 没有写任何文件（would_write=false）"
    if not plan["model_id"]:
        out["problems"].append("不知道这个 provider 有哪些模型：defaultModelSelection 不会给出目标值（用 model 指定）")
    return out


# ---------------------------------------------------------------- 目标校验
def _target_problem(family: str, kind: str) -> str:
    """给定的目标合不合法：家族与连接方式都必须给全、且是客户端认的那几个值。"""
    if not family or not kind:
        return "family 与 kind 要么都给、要么都不给（都不给＝按服务端额度自动选）"
    from ..switcher import provider_align          # 家族清单只有这一份，别复制
    if family not in provider_align.FAMILIES:
        return f"不认识的家族：{family}（只认 {'、'.join(provider_align.FAMILIES)}）"
    if kind not in provider_align.KINDS:
        return f"不认识的连接方式：{kind}（只认 {'、'.join(provider_align.KINDS)}）"
    return ""


# ---------------------------------------------------------------- 骨架与工具

def _skeleton(live: Path, family: str, kind: str) -> dict:
    return {
        "tool": "provider_dryrun", "mode": "dry-run", "would_write": False,
        "ok": True, "status": "", "check_state": None, "reason_code": "", "reason": "",
        "live_dir": str(live),
        "target": {"family": family, "kind": kind, "provider_id": "", "source": ""},
        "plan_available": {"state": core.AVAIL_UNKNOWN, "key": "", "available": None, "note": ""},
        "quota": None, "files": [], "changes": [], "untouched": _untouched(live),
        "problems": [], "evidence": {}, "suggestion": "",
        "note": "只算不写：没有任何 apply 路径", "errors": [], "payload": [],
    }


def _error(out: dict, code: str, message: str) -> dict:
    """算不出来就明确报错：ok=False + 原因码，绝不返回一份「看起来没问题」的空清单。"""
    status = STATUS_ERROR if code in ("bad_target", "file_unreadable") else STATUS_UNKNOWN
    return {**out, "ok": False, "status": status,
            "check_state": CHECK_STATE.get(status),
            "reason_code": code, "reason": message,
            "errors": [{"code": code, "message": message}],
            "changes": [], "payload": [],
            "note": "预览没算出来：报错而不是静默成功"}


def _read(path: Path) -> tuple[bool, object, str]:
    """(文件在不在, 解析结果, 读失败的原因)。读失败不吞：原因回给调用方当错误。"""
    try:
        if not path.is_file():
            return False, None, ""
        return True, json.loads(path.read_text(encoding="utf-8-sig")), ""
    except ValueError as e:
        return True, None, f"{path.name} 不是合法 JSON（{type(e).__name__}）"
    except OSError as e:
        return True, None, f"{path.name} 读不出来（{type(e).__name__}：{e}）"


def _file_entry(path: Path, name: str, exists: bool) -> dict:
    return {"file": name, "path": str(path), "exists": exists, "will_change": False, "keys": []}


def _untouched(live: Path) -> list[dict]:
    """不会被碰的文件清单：带绝对路径与现状，面板直接列给人看。"""
    out = []
    for rel, reason in NEVER_TOUCH:
        # never_touch 的路径相对客户端的 data home（.zcode），例如 v2/tasks-index.sqlite；
        # 而 live_dir 已经是 .zcode/v2，所以首段就是 live 目录名时按它的父目录解析，别拼成 v2/v2。
        head = rel.split("/")[0]
        target = (live.parent / rel) if head == live.name else (live / rel)
        is_dir = target.is_dir()
        stat = target.stat() if (target.is_file() or is_dir) else None
        out.append({"path": rel, "abs": str(target), "exists": stat is not None,
                    "kind": "dir" if is_dir else "file",
                    "size": stat.st_size if (stat and not is_dir) else 0,
                    "mtime_ns": stat.st_mtime_ns if (stat and not is_dir) else 0, "reason": reason})
    return out


def _selection_kind(setting: dict, family: str) -> str | None:
    selections = setting.get("providerFamilyConnectionSelections")
    current = selections.get(family) if isinstance(selections, dict) else None
    return str(current.get("kind") or "") or None if isinstance(current, dict) else None


def _changes(plan: dict, live: Path, family: str, current_kind: str | None) -> list[dict]:
    """把 build_plan 的写入项翻译成「文件 / 键 / 当前值 → 目标值」三件套。

    权威键按点号写成 providerFamilyConnectionSelections.<家族>.kind：客户端真正消费的就是它，
    写成整张 map 对看清单的人没有意义（其余家族本来就不动）。
    """
    out = []
    for write in plan["writes"]:
        if not write["change"]:
            continue
        entry = {"file": write["file"], "path": str(live / write["file"]),
                 "current": write["current"], "target": write["value"]}
        if write["key"] == "providerFamilyConnectionSelections":
            entry.update(key=f"providerFamilyConnectionSelections.{family}.kind",
                         current=current_kind,
                         target=(write["value"] or {}).get(family, {}).get("kind"))
        elif write["key"] == "defaultModelSelection":
            if not plan["model_id"]:
                continue
            entry["key"] = "config.defaultModelSelection"
        else:
            entry["key"] = write["key"]
        out.append(entry)
    return out


def _with_keys(item: dict, plan: dict, family: str, setting: dict, changes=None) -> dict:
    """给每个可写的文件挂上逐键的当前值 → 目标值（含「不变」的键，方便对照）。"""
    name = item["file"]
    keys = []
    for write in plan["writes"]:
        if write["file"] != name:
            continue
        row = {"key": write["key"], "current": write["current"], "target": write["value"],
               "change": bool(write["change"])}
        if write["key"] == "providerFamilyConnectionSelections":
            row.update(key=f"providerFamilyConnectionSelections.{family}.kind",
                       current=_selection_kind(setting, family),
                       target=(write["value"] or {}).get(family, {}).get("kind"))
        elif write["key"] == "defaultModelSelection":
            row["key"] = "config.defaultModelSelection"
        keys.append(row)
    changed = bool(changes and any(c["file"] == name for c in changes))
    return {**item, "keys": keys, "will_change": changed}


def _quota_view(quota: dict) -> dict:
    """额度结论只留结论字段（不带日志原文、不带凭据）。"""
    return {key: quota.get(key) for key in ("found", "reason", "provider_id", "family", "plan",
                                            "remaining_units", "total_units", "used_units",
                                            "show_name", "at", "source", "others", "observed")}
