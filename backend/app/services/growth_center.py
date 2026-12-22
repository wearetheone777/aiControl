"""成长任务中心与旅行巡检（F125 / F126）——参考 misakano7545/workbuddy2api-panel（MIT）的「任务中心」与「旅行巡检」。

和参考实现的区别（守 aiControl 自己的红线）：
- 参考实现会构造行为事件 / 假对话把 18 个成长任务「一键完成 17/18」；aiControl 明确**不伪造任务进度**
  （AGENTS.md 红线），所以这里只做「看清楚 + 把已达标 / 待接单的合法操作一键做掉」：
  任务清单只读扫描（默认口径 + 小程序口径 + 等级任务），写操作仍然走既有成长中心子项
  （tasks / mp_tasks / activities / gifts），受 growth_policy 的逐项开关与每日写请求上限约束。
- 旅行巡检：参考实现的 travelAll 会对每个号跑「无猫→领养（带行为上报前置）/ 到站领奖 / 空闲派出」；
  aiControl 不伪造活跃上报，所以旅行巡检只跑 travel（领奖 / 派出）与 buddy_adopt（按成长中心设置，
  默认只查不做；门槛未达标如实标注），账号间串行。
"""
from __future__ import annotations

import time

from .. import db
from . import channel_service, growth_policy, runner

TASK_ITEMS = ("tasks", "mp_tasks", "activities", "gifts")   # 任务中心「一键处理」允许的子项
TRAVEL_ITEMS = ("travel", "buddy_adopt")                     # 旅行巡检跑的子项
CACHE_TTL = 60.0
_cache: dict = {}


def clear_cache() -> None:
    _cache.clear()


def _now_text() -> str:
    from .. import config
    try:
        return config.now().isoformat(timespec="seconds")
    except Exception:
        return ""


def _workbuddy_accounts(account_ids=None) -> list:
    rows = db.all("SELECT * FROM accounts WHERE platform = 'workbuddy' AND status != 'deleted' ORDER BY id")
    if account_ids:
        try:
            wanted = {int(x) for x in account_ids}
        except (TypeError, ValueError):
            raise ValueError("account_ids 要是账号 ID 数组") from None
        rows = [row for row in rows if int(row["id"]) in wanted]
    return rows


def _cached(key, refresh: bool, produce):
    hit = _cache.get(key)
    if hit and not refresh and time.time() - hit["ts"] < CACHE_TTL:
        return hit["data"]
    data = produce()
    _cache[key] = {"ts": time.time(), "data": data}
    return data


# ---------------------------------------------------------------- 成长任务清单（只读）
def tasks_overview(refresh: bool = False) -> dict:
    """扫描全部 WorkBuddy 账号的成长任务清单（只读；60 秒缓存）。"""
    def produce():
        out = []
        for row in _workbuddy_accounts():
            item = {"account_id": int(row["id"]), "alias": row["alias"] or f"#{row['id']}",
                    "status": row["status"], "tasks": [], "summary": {}}
            if row["status"] != "active":
                item.update(ok=False, skipped=True, error="账号未启用（先启用或重新登录后再扫描）")
                out.append(item)
                continue
            try:
                adapter = channel_service.http_adapter(row)
                fn = getattr(adapter, "growth_tasks", None)
                data = fn() if callable(fn) else None
            except Exception as e:                      # noqa: BLE001 - 单个账号失败不影响其它账号
                item.update(ok=False, error=f"{type(e).__name__}: {e}")
                out.append(item)
                continue
            if not isinstance(data, dict):
                item.update(ok=False, error="这个平台没有成长任务清单接口")
            elif not data.get("ok"):
                item.update(ok=False, code=data.get("code", ""), error=data.get("error") or "任务清单读取失败")
            else:
                item.update(ok=True, tasks=data.get("tasks") or [], summary=data.get("summary") or {},
                            errors=data.get("errors") or [], intl=bool(data.get("intl")),
                            fetched_at=data.get("fetched_at") or "")
            out.append(item)
        return {"accounts": out, "fetched_at": _now_text(),
                "note": "只读扫描；写操作（领奖 / 接单 / 领礼包）走成长中心既有规则，不伪造任务进度"}
    return _cached(("tasks",), refresh, produce)


# ---------------------------------------------------------------- 旅行巡检状态（只读）
def travel_overview(refresh: bool = False) -> dict:
    """全部 WorkBuddy 账号的 Buddy / 猫猫旅行状态（只读；60 秒缓存）。"""
    def produce():
        out = []
        for row in _workbuddy_accounts():
            item = {"account_id": int(row["id"]), "alias": row["alias"] or f"#{row['id']}",
                    "status": row["status"]}
            if row["status"] != "active":
                item.update(ok=False, skipped=True, error="账号未启用")
                out.append(item)
                continue
            try:
                adapter = channel_service.http_adapter(row)
                fn = getattr(adapter, "travel_info", None)
                data = fn() if callable(fn) else None
            except Exception as e:                      # noqa: BLE001
                item.update(ok=False, error=f"{type(e).__name__}: {e}")
                out.append(item)
                continue
            if not isinstance(data, dict):
                item.update(ok=False, error="这个平台没有旅行状态接口")
            elif not data.get("ok"):
                item.update(ok=False, code=data.get("code", ""), error=data.get("error") or "旅行状态读取失败")
            else:
                item.update(data)
            out.append(item)
        return {"accounts": out, "fetched_at": _now_text()}
    return _cached(("travel",), refresh, produce)


# ---------------------------------------------------------------- 写操作（走既有 runner / 策略）
def _run_for_accounts(rows, items, label: str) -> dict:
    out = []
    for row in rows:
        item = {"account_id": int(row["id"]), "alias": row["alias"] or f"#{row['id']}", "results": []}
        if row["status"] != "active":
            item.update(ok=False, message="账号未启用")
            out.append(item)
            continue
        try:
            modes = growth_policy.request_modes(list(items), "policy")
            if not modes:
                item.update(ok=False, message="这些成长中心子项在设置里都已关闭")
                out.append(item)
                continue
            results = runner.run_action(int(row["id"]), "growth", {"items": modes}, force=True)
        except ValueError as e:
            item.update(ok=False, message=str(e))
            out.append(item)
            continue
        except Exception as e:                          # noqa: BLE001
            item.update(ok=False, message=f"{type(e).__name__}: {e}")
            out.append(item)
            continue
        results = results or []
        done = sum(1 for r in results if r.get("result") in runner.DONE_RESULTS)
        item.update(ok=done == len(results), message=f"{label}完成：{done}/{len(results)} 项了结", results=results)
        out.append(item)
    return {"ok": all(x.get("ok") for x in out) if out else True, "accounts": out}


def run_tasks(account_ids=None, items=None) -> dict:
    """对一批 WorkBuddy 账号按成长中心设置跑任务领奖 / 接单 / 活动 / 礼包（默认全部四类）。

    每账号独立、串行；结果按账号返回。真正发请求仍由 runner.run_action 限流与记账。
    """
    wanted = tuple(k for k in (items or TASK_ITEMS) if k in TASK_ITEMS)
    if not wanted:
        raise ValueError("items 只能是：" + " / ".join(TASK_ITEMS))
    rows = _workbuddy_accounts(account_ids)
    out = _run_for_accounts(rows, wanted, "任务处理")
    out.update(items=list(wanted))
    _cache.pop(("tasks",), None)
    return out


def run_travel(account_ids=None) -> dict:
    """旅行巡检：对一批 WorkBuddy 账号跑 travel（领奖 / 派出）与 buddy_adopt（按成长中心设置）。"""
    rows = _workbuddy_accounts(account_ids)
    out = _run_for_accounts(rows, TRAVEL_ITEMS, "旅行巡检")
    out.update(items=list(TRAVEL_ITEMS))
    _cache.pop(("travel",), None)
    return out
