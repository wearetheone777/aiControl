"""F71 全局搜索：账号 / 任务 / 通知记录 / 网关请求日志 / 任务执行日志的统一关键字检索。

GET /api/search?q=关键词&limit=每组条数（默认 5，最大 20）。
所有查询都走 db 层（多用户下自动按 owner 隔离），不返回凭据内容；
LIKE 的 % _ \\ 先转义，用户搜 "100%" 只按字面量匹配。
"""
from __future__ import annotations

from .. import db, security
from ..adapters import registry
from ..gateway import usage
from ..services import account_identity
from ..web import endpoint, query_int


def like_pattern(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _username(row) -> str:
    """平台用户名（取不到为空串）；凭据解不开就当没有，不影响搜索。"""
    try:
        text = security.decrypt(row["credential_ref"]) if row["credential_ref"] else ""
        return account_identity.username_of(row["platform"], text) if text else ""
    except Exception:
        return ""


def _account_item(row, username: str | None = None) -> dict:
    return {"id": int(row["id"]), "alias": row["alias"] or "", "platform": row["platform"],
            "platform_name": registry.platform_name(row["platform"]) or row["platform"],
            "username": _username(row) if username is None else username,
            "status": row["status"], "group_name": row["group_name"] or "",
            "tags": db.loads(row["tags"], [])}


def _accounts(q: str, like: str, limit: int) -> list[dict]:
    rows = db.all(
        "SELECT * FROM accounts WHERE status != 'deleted' AND ("
        "alias LIKE ? ESCAPE '\\' OR platform LIKE ? ESCAPE '\\' OR group_name LIKE ? ESCAPE '\\' "
        "OR tags LIKE ? ESCAPE '\\') ORDER BY id LIMIT ?", (like, like, like, like, limit))
    items = [_account_item(row) for row in rows]
    if len(items) >= limit:
        return items
    # SQL 没搜满才补平台显示名与平台用户名：用户名要解密凭据，避免每敲一个字就解密全部账号
    seen = {item["id"] for item in items}
    needle = q.casefold()
    for row in db.all("SELECT * FROM accounts WHERE status != 'deleted' ORDER BY id"):
        if len(items) >= limit:
            break
        if int(row["id"]) in seen:
            continue
        name = (registry.platform_name(row["platform"]) or "").casefold()
        if needle in name:
            items.append(_account_item(row))
            seen.add(int(row["id"]))
            continue
        username = _username(row)
        if username and needle in username.casefold():
            items.append(_account_item(row, username=username))
            seen.add(int(row["id"]))
    return items[:limit]


def _tasks(like: str, limit: int) -> list[dict]:
    rows = db.all(
        "SELECT * FROM tasks WHERE name LIKE ? ESCAPE '\\' OR cron LIKE ? ESCAPE '\\' "
        "OR adapter_actions LIKE ? ESCAPE '\\' ORDER BY id DESC LIMIT ?", (like, like, like, limit))
    return [{"id": int(r["id"]), "name": r["name"], "cron": r["cron"], "enabled": bool(r["enabled"]),
             "next_run": db.iso(r["next_run"])} for r in rows]


def _notifications(like: str, limit: int) -> list[dict]:
    rows = db.all(
        "SELECT id, channel, level, title, status, event, sent_at, error FROM notifications "
        "WHERE title LIKE ? ESCAPE '\\' OR payload LIKE ? ESCAPE '\\' OR event LIKE ? ESCAPE '\\' "
        "OR channel LIKE ? ESCAPE '\\' OR error LIKE ? ESCAPE '\\' ORDER BY id DESC LIMIT ?",
        (like, like, like, like, like, limit))
    return [{"id": int(r["id"]), "channel": r["channel"], "level": r["level"], "title": r["title"] or "",
             "status": r["status"], "event": r["event"] or "", "sent_at": db.iso(r["sent_at"]),
             "error": (r["error"] or "")[:160]} for r in rows]


def _snippet(text: str, q: str, width: int = 44) -> str:
    """命中位置前后各取一段，换行压成 ·；找不到（大小写/编码差异）就取开头。"""
    flat = " ".join((text or "").split())
    idx = flat.casefold().find(q.casefold())
    if idx < 0:
        return flat[: width * 2] + ("…" if len(flat) > width * 2 else "")
    start = max(0, idx - width)
    end = min(len(flat), idx + len(q) + width)
    return ("…" if start else "") + flat[start:end] + ("…" if end < len(flat) else "")


def _task_logs(q: str, like: str, limit: int) -> list[dict]:
    rows = db.all("SELECT id, task_id, status, kind, started_at, log FROM task_runs "
                  "WHERE log LIKE ? ESCAPE '\\' ORDER BY id DESC LIMIT ?", (like, limit))
    names: dict[int, str] = {}
    if rows:
        ids = sorted({int(r["task_id"]) for r in rows})
        marks = ",".join("?" * len(ids))
        names = {int(t["id"]): t["name"] for t in db.all(
            f"SELECT id, name FROM tasks WHERE id IN ({marks})", tuple(ids))}
    return [{"id": int(r["id"]), "task_id": int(r["task_id"]),
             "task_name": names.get(int(r["task_id"]), f"#{r['task_id']}"),
             "status": r["status"], "kind": r["kind"], "started_at": db.iso(r["started_at"]),
             "snippet": _snippet(r["log"] or "", q)} for r in rows]


def _requests(q: str, limit: int) -> list[dict]:
    data = usage.logs(q=q, limit=limit)
    keys = ("id", "ts", "pool", "model", "account_id", "account", "key_id", "key",
            "status", "code", "error", "ms", "ttft_ms", "tps")
    return [{k: item[k] for k in keys} for item in data["items"]]


def find(q: str, limit: int = 5) -> dict:
    """在主线程 / 当前 owner 作用域里跑一次全局搜索，返回分组结果与计数。"""
    q = str(q or "").strip()[:80]
    limit = min(max(int(limit or 5), 1), 20)
    groups = {"accounts": [], "tasks": [], "notifications": [], "requests": [], "task_logs": []}
    if q:
        like = like_pattern(q)
        groups = {"accounts": _accounts(q, like, limit), "tasks": _tasks(like, limit),
                  "notifications": _notifications(like, limit), "requests": _requests(q, limit),
                  "task_logs": _task_logs(q, like, limit)}
    counts = {key: len(value) for key, value in groups.items()}
    return {"q": q, **groups, "counts": counts, "total": sum(counts.values()), "limit": limit}


@endpoint("/api/search")
def search(request, body: dict):
    q = str(request.query_params.get("q") or "")
    limit = query_int(request, "limit") or 5
    return find(q, limit)
