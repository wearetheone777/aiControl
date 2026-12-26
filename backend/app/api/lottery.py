"""抽奖面板 API。"""
from __future__ import annotations

import json
import threading

from .. import config, db, seed
from ..adapters.factory import REAL_ADAPTERS
from ..serialize import lottery as lottery_json, lottery_record as lottery_record_json
from ..services import channel_service
from ..services.checkin_service import get_account, run_lottery
from ..web import ApiError, endpoint, path_int, query_int, query_limit, query_offset, redact_payload

# 抽奖并发互斥：同一 (活动, 账号) 同一时刻只允许一个抽奖在跑，第二次提交直接 409，不重复扣积分 / 记流水。
_draw_locks: dict = {}
_draw_lock_guard = threading.Lock()


def _draw_lock(lottery_id: int, account_id: int) -> threading.Lock:
    with _draw_lock_guard:
        return _draw_locks.setdefault((lottery_id, account_id), threading.Lock())


def _supports_real_lottery(platform: str) -> bool:
    cls = REAL_ADAPTERS.get(platform)
    return bool(cls is not None and callable(getattr(cls, "lottery_status", None)))


def _out(row) -> dict:
    data = lottery_json(row)
    data["real"] = _supports_real_lottery(row["platform"])
    return data


def _get_lottery(lottery_id: int):
    lottery = db.one("SELECT * FROM lotteries WHERE id = ?", (lottery_id,))
    if not lottery:
        raise ApiError(404, "抽奖活动不存在")
    return lottery


@endpoint("/api/lottery", methods=("GET", "POST"))
def lotteries(request, body: dict):
    # lotteries 是全平台共享配置（已移出 OWNED_TABLES），所有用户看到同一份抽奖活动
    if request.method == "GET":
        seed.ensure_platform_lotteries()      # 有百度搭子等真实账号时自动补上平台抽奖活动
        return [_out(r) for r in db.all("SELECT * FROM lotteries ORDER BY id")]
    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ApiError(422, "name 不能为空")
    prizes = body.get("prizes") or []
    if not isinstance(prizes, list) or not all(isinstance(p, dict) for p in prizes):
        raise ApiError(422, "prizes 必须是对象数组")
    if "enabled" in body and not isinstance(body["enabled"], bool):
        raise ApiError(422, "enabled 必须是布尔值（true / false）")   # bool("false") 是 True，不能静默当成开
    cost_points = body.get("cost_points", 0)
    if cost_points is None:
        cost_points = 0
    if isinstance(cost_points, bool) or not isinstance(cost_points, (int, float)) or int(cost_points) != cost_points:
        raise ApiError(422, "cost_points 要是不小于 0 的整数")
    cost_points = int(cost_points)
    if cost_points < 0:
        raise ApiError(422, "cost_points 要是不小于 0 的整数")
    lottery_id = db.insert("lotteries", {
        "platform": str(body.get("platform") or ""),
        "name": name, "cost_points": cost_points,
        "enabled": int(body.get("enabled", True)),
        "prizes": json.dumps(prizes, ensure_ascii=False), "created_at": db.now()})
    return _out(_get_lottery(lottery_id))


@endpoint("/api/lottery/{lottery_id}", methods=("DELETE",))
def delete_lottery(request, body: dict):
    """删除抽奖活动。multi 下只删调用者自己的抽奖记录；还有别的用户的记录引用这个活动时，共享的活动配置保留。

    以前是先删记录再硬删配置：请求作用域把删记录改写成只删调用者自己的行，别的用户还有记录时删配置就撞外键 500。
    先把别人的记录删光再删配置虽然不报错，但那是替别人做决定——所以改成只动自己的，返回体里写明删了几条、配置留没留。
    single 模式没有归属，活动及其全部记录一起删（和以前一样）。
    """
    lottery_id = path_int(request, "lottery_id")
    _get_lottery(lottery_id)
    scoped = config.AUTH_MODE == "multi"
    with db.tx() as c:
        if scoped:
            # 普通用户本来就在自己的作用域里；管理员读全部，在这里收窄到他自己的记录。
            # 拿不到归属时按 owner 0 处理：至多删到全局行，不会退化成删光所有人的。
            me = int(db.write_owner() or 0)
            with db.owner_scope(me, write_owner=me):
                deleted = c.execute("DELETE FROM lottery_records WHERE lottery_id = ?", (lottery_id,)).rowcount
            with db.owner_scope(None):
                others = c.execute("SELECT COUNT(*) FROM lottery_records WHERE lottery_id = ?", (lottery_id,)).fetchone()[0]
        else:
            deleted = c.execute("DELETE FROM lottery_records WHERE lottery_id = ?", (lottery_id,)).rowcount
            others = 0
        if not others:
            c.execute("DELETE FROM lotteries WHERE id = ?", (lottery_id,))
    if others:
        return {"ok": True, "deleted_records": deleted, "kept_shared": True,
                "message": f"已删除你的 {deleted} 条抽奖记录；其他用户还有记录引用这个活动，活动配置保留"}
    return {"ok": True, "deleted_records": deleted, "kept_shared": False,
            "message": f"已删除活动及 {deleted} 条抽奖记录"}


@endpoint("/api/lottery/{lottery_id}/status")
def lottery_status(request, body: dict):
    """平台真实抽奖状态（只读）：剩余次数 / 奖品池 / 我的中奖记录；本地奖池活动返回 supported=false。"""
    lottery = _get_lottery(path_int(request, "lottery_id"))
    account_id = query_int(request, "account_id")
    if account_id is None:
        raise ApiError(422, "account_id 必须提供")
    a = get_account(account_id)
    if not a:
        raise ApiError(404, "账号不存在")
    if a["platform"] != lottery["platform"]:
        raise ApiError(422, "账号平台与这个抽奖活动的平台不一致")
    adapter = channel_service.http_adapter(a)
    method = getattr(adapter, "lottery_status", None)
    if not callable(method):
        return {"ok": False, "supported": False,
                "message": "这个抽奖活动使用本地奖池配置，不是平台实时抽奖"}
    try:
        return method()
    except Exception as e:
        raise ApiError(502, f"读取平台抽奖状态失败：{type(e).__name__}: {e}") from None


@endpoint("/api/lottery/{lottery_id}/draw", methods=("POST",))
def draw(request, body: dict):
    lottery_id = path_int(request, "lottery_id")
    lottery = _get_lottery(lottery_id)
    try:
        account_id = int(request.query_params.get("account_id"))
    except (TypeError, ValueError):
        raise ApiError(422, "account_id 必须是整数")
    a = get_account(account_id)
    if not a:
        raise ApiError(404, "活动或账号不存在")
    if a["platform"] != lottery["platform"]:
        raise ApiError(422, "账号平台与这个抽奖活动的平台不一致")
    lock = _draw_lock(lottery_id, account_id)
    if not lock.acquire(blocking=False):
        raise ApiError(409, "这个账号的抽奖正在进行，等上一次抽完再试")
    try:
        r = run_lottery(account_id, lottery)
    finally:
        lock.release()
    return {"ok": r.get("ok", False), "message": r.get("message", ""), "data": redact_payload(r)}


@endpoint("/api/lottery/{lottery_id}/records")
def lottery_records(request, body: dict):
    """抽奖记录（最新在前）：?limit=（默认 100，最大 200）&offset=（默认 0）。"""
    lottery_id = path_int(request, "lottery_id")
    limit = query_limit(request, 100, 200)
    offset = query_offset(request)
    rows = db.all("SELECT * FROM lottery_records WHERE lottery_id = ? ORDER BY id DESC LIMIT ? OFFSET ?",
                  (lottery_id, limit, offset))
    return [redact_payload(lottery_record_json(r)) for r in rows]
