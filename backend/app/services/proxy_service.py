"""按账号绑定的出站代理池（F42）。

代理 URL 可能带用户名密码，库里加密保存，接口只回显脱敏地址。绑定只影响 HTTP / 网关 /
官方抽奖代理这些发网络请求的路径；依赖本机客户端窗口或浏览器配置的通道不由这里接管。
"""
from __future__ import annotations

import time
from datetime import date
from urllib.parse import urlsplit, urlunsplit

import httpx

from .. import config, db, security
from . import runlog

SCHEMES = ("http", "https", "socks5", "socks5h")
PROBE_URL = "https://api.ipify.org?format=json"
PROBE_TIMEOUT = 10.0


def clean_url(value) -> str:
    """校验代理 URL，只允许 HTTP(S) / SOCKS5；错误信息不回显 URL 里的用户名密码。"""
    text = str(value or "").strip()
    if not text:
        raise ValueError("代理地址不能为空")
    if any(ch in text for ch in "\r\n\t"):
        raise ValueError("代理地址不能包含换行或制表符")
    try:
        parts = urlsplit(text)
        hostname = parts.hostname
    except ValueError:
        raise ValueError("代理地址格式不合法") from None
    if parts.scheme.lower() not in SCHEMES:
        raise ValueError("代理地址只支持 http / https / socks5 / socks5h")
    if not hostname:
        raise ValueError("代理地址缺少主机名")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("代理地址只填 scheme://[用户:密码@]主机:端口，不要带路径或查询串")
    try:
        port = parts.port
    except ValueError:
        raise ValueError("代理端口不合法") from None
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("代理端口要在 1–65535 之间")
    host = hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    userinfo = ""
    if parts.username is not None:
        userinfo = parts.username
        if parts.password is not None:
            userinfo += ":" + parts.password
        userinfo += "@"
    return urlunsplit((parts.scheme.lower(), userinfo + host + (f":{port}" if port else ""), "", "", ""))


def mask_url(value: str) -> str:
    parts = urlsplit(value)
    host = parts.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    authority = ("***@" if parts.username is not None or parts.password is not None else "")
    authority += host + (f":{parts.port}" if parts.port else "")
    return urlunsplit((parts.scheme, authority, "", "", ""))


def _row(proxy_id: int):
    row = db.one("SELECT * FROM proxies WHERE id = ?", (int(proxy_id),))
    if not row:
        raise LookupError(f"代理 #{proxy_id} 不存在")
    return row


def _check_expiry(value):
    if value in (None, ""):
        return None
    text = str(value).strip()
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise ValueError("到期日要是 YYYY-MM-DD") from None


def _clean_label(value) -> str:
    label = str(value or "").strip()[:60]
    if not label:
        raise ValueError("代理名称不能为空")
    return label


def _days_left(value) -> int | None:
    if not value:
        return None
    try:
        return (date.fromisoformat(str(value)) - config.today()).days
    except ValueError:
        return None


def public(row) -> dict:
    try:
        url = mask_url(security.decrypt(row["url_ref"]) or "")
    except Exception:
        url = "[无法解密]"
    return {
        "id": row["id"], "label": row["label"], "enabled": bool(row["enabled"]),
        "url": url, "expires_at": row["expires_at"], "days_left": _days_left(row["expires_at"]),
        "last_ip": row["last_ip"] or "", "last_checked_at": db.iso(row["last_checked_at"]),
        "last_ok": None if row["last_ok"] is None else bool(row["last_ok"]),
        "last_error": runlog.redact(row["last_error"] or ""),
        "created_at": db.iso(row["created_at"]),
    }


def list_proxies() -> list[dict]:
    return [public(row) for row in db.all("SELECT * FROM proxies ORDER BY id")]


def create(body: dict) -> dict:
    body = body or {}
    label = _clean_label(body.get("label"))
    url = clean_url(body.get("url"))
    expires = _check_expiry(body.get("expires_at"))
    proxy_id = db.insert("proxies", {
        "label": label, "url_ref": security.encrypt(url), "enabled": 1 if body.get("enabled", True) else 0,
        "expires_at": expires, "last_error": "", "created_at": db.now()})
    return public(_row(proxy_id))


def import_many(body: dict) -> dict:
    """批量导入：支持 items=[{label,url,expires_at}] 或 text（一行一个「名称 | URL [| 到期日]」）。"""
    body = body or {}
    items = body.get("items")
    if not isinstance(items, list):
        items = []
        for line in str(body.get("text") or "").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [part.strip() for part in line.split("|", 2)]
            if len(parts) == 1:
                url = parts[0]
                try:
                    label = urlsplit(url).hostname or f"代理 {len(items) + 1}"
                except ValueError:
                    label = f"代理 {len(items) + 1}"
                items.append({"label": label, "url": url})
            else:
                items.append({"label": parts[0], "url": parts[1],
                              **({"expires_at": parts[2]} if len(parts) > 2 and parts[2] else {})})
    created, errors = [], []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            errors.append({"line": index, "message": "每一项都要是对象"})
            continue
        try:
            created.append(create(item))
        except ValueError as e:
            errors.append({"line": index, "message": str(e)})
    return {"ok": not errors, "created": len(created), "failed": len(errors),
            "message": f"批量导入完成：新增 {len(created)}，失败 {len(errors)}",
            "data": created, "errors": errors}


def update(proxy_id: int, body: dict) -> dict:
    row = _row(proxy_id)
    body = body or {}
    changes = {}
    if "label" in body:
        changes["label"] = _clean_label(body.get("label"))
    if "url" in body and str(body.get("url") or "").strip():
        changes["url_ref"] = security.encrypt(clean_url(body.get("url")))
    if "enabled" in body:
        changes["enabled"] = 1 if body.get("enabled") else 0
    if "expires_at" in body:
        changes["expires_at"] = _check_expiry(body.get("expires_at"))
    if not changes:
        raise ValueError("没有要保存的代理设置")
    db.update("proxies", row["id"], changes)
    return public(_row(proxy_id))


def delete(proxy_id: int) -> dict:
    row = _row(proxy_id)
    with db.tx():
        db.execute("UPDATE accounts SET proxy_id = NULL WHERE proxy_id = ?", (row["id"],))
        db.execute("DELETE FROM proxies WHERE id = ?", (row["id"],))
    return {"ok": True, "message": f"代理「{row['label']}」已删除，绑定账号已恢复直连"}


def bind_account(account_id: int, proxy_id) -> int | None:
    """校验并归一化账号绑定值；None / 空串表示解绑回直连。"""
    if proxy_id in (None, "", 0, "0"):
        return None
    if isinstance(proxy_id, bool):
        raise ValueError("proxy_id 必须是整数或 null")
    try:
        target = int(proxy_id)
    except (TypeError, ValueError):
        raise ValueError("proxy_id 必须是整数或 null") from None
    _row(target)
    return target


def for_account(a) -> str | None:
    """账号当前应走的代理 URL；未绑定、代理停用或已过期时返回 None（直连）。"""
    try:
        proxy_id = a["proxy_id"]
    except (KeyError, IndexError, TypeError):
        proxy_id = None
    if not proxy_id:
        return None
    row = db.one("SELECT * FROM proxies WHERE id = ? AND enabled = 1", (int(proxy_id),))
    if not row:
        return None
    days = _days_left(row["expires_at"])
    if days is not None and days < 0:
        return None
    try:
        return security.decrypt(row["url_ref"]) or None
    except Exception:
        return None


def probe(proxy_id: int, client_factory=None) -> dict:
    """显式测试代理：请求 ipify 看出口 IP，结果写回代理行；错误信息先脱敏。"""
    row = _row(proxy_id)
    url = security.decrypt(row["url_ref"])
    started = time.time()
    try:
        if client_factory is None:
            client_factory = lambda: httpx.Client(proxy=url, timeout=PROBE_TIMEOUT, follow_redirects=False)
        with client_factory() as client:
            reply = client.get(PROBE_URL, headers={"Accept": "application/json"})
        if not 200 <= reply.status_code < 300:
            raise RuntimeError(f"出口检测返回 HTTP {reply.status_code}")
        try:
            data = reply.json()
            ip = str(data.get("ip") or "").strip()
        except ValueError:
            ip = reply.text.strip()[:80]
        if not ip:
            raise RuntimeError("出口检测没有返回 IP")
        elapsed = int((time.time() - started) * 1000)
        changes = {"last_ip": ip[:80], "last_checked_at": db.now(), "last_ok": 1, "last_error": ""}
        ok, message = True, f"出口 IP：{ip}（{elapsed} ms）"
    except Exception as e:
        elapsed = int((time.time() - started) * 1000)
        message = runlog.redact(f"{type(e).__name__}: {e}")[:300]
        changes = {"last_checked_at": db.now(), "last_ok": 0, "last_error": message}
        ok = False
    db.update("proxies", row["id"], changes)
    return {"ok": ok, "message": message, "latency_ms": elapsed, "data": public(_row(row["id"]))}
