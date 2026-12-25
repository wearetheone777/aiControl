"""P11 认证服务：密码哈希、会话令牌、登录限速、审计、管理员初始化。

只在 AICTRL_AUTH=multi 时使用；single 模式的代码路径完全不碰这里。
密码哈希用标准库 hashlib.scrypt，不支持时回退 pbkdf2_hmac；不引入 bcrypt。
会话令牌只存 SHA-256 哈希，明文只在登录响应里出现一次。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time

from .. import config, db

SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1
PBKDF2_ROUNDS = 200_000

ROLES = ("admin", "user")


class AuthError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------- 密码 ----------

def _derive(password: str, salt: bytes) -> bytes:
    try:
        return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P)
    except (ValueError, MemoryError):
        # 平台不支持 scrypt 或内存不够时回退 pbkdf2（同一份盐）
        return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)


def _hash_candidates(password: str, salt: bytes):
    """按 scrypt → pbkdf2 的顺序生成候选哈希。

    历史库可能是在不支持 scrypt 的平台上生成的；校验时两种都试一遍，
    避免换机器后老密码突然登不进去。正常命中 scrypt 时不会算第二遍。
    """
    try:
        yield hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P)
    except (ValueError, MemoryError):
        pass
    yield hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)


def hash_password(password: str) -> tuple[str, str]:
    """返回 (hex 哈希, hex 盐)。校验时用同样的盐重算。"""
    if not isinstance(password, str) or not password:
        raise AuthError(422, "密码不能为空")
    salt = secrets.token_bytes(16)
    digest = _derive(password, salt)
    return digest.hex(), salt.hex()


def verify_password(password: str, stored_hash: str, salt_hex: str) -> bool:
    try:
        salt = bytes.fromhex(salt_hex)
    except ValueError:
        return False
    for digest in _hash_candidates(password, salt):
        if hmac.compare_digest(digest.hex(), stored_hash):
            return True
    return False


# ---------- 用户 ----------

def count_users() -> int:
    return int(db.scalar("SELECT COUNT(*) FROM users") or 0)


def initialized() -> bool:
    return bool(db.one("SELECT 1 FROM users LIMIT 1"))


def first_owner_id() -> int:
    """老库回填用：第一位管理员的 id 就是它的 owner_id。"""
    row = db.one("SELECT id FROM users WHERE role = 'admin' ORDER BY id LIMIT 1")
    return int(row["id"]) if row else 0


def _clean_username(username: str) -> str:
    username = str(username or "").strip()
    if not username or len(username) > 40:
        raise AuthError(422, "用户名不能为空且不能超过 40 个字符")
    return username


def create_user(username: str, password: str, role: str = "user") -> dict:
    username = _clean_username(username)
    if role not in ROLES:
        raise AuthError(422, "role 只能是 admin 或 user")
    if db.one("SELECT 1 FROM users WHERE username = ?", (username,)):
        raise AuthError(409, "用户名已存在")
    digest, salt = hash_password(password)
    # 新用户的 owner_id 等于自己的 user id：数据归属与用户一一对应。插入占位再回填，放在同一事务里
    with db.tx() as c:
        cur = c.execute("INSERT INTO users (username, password_hash, salt, role, owner_id, disabled, created_at) "
                        "VALUES (?, ?, ?, ?, 0, 0, ?)", (username, digest, salt, role, db.now()))
        uid = int(cur.lastrowid)
        c.execute("UPDATE users SET owner_id = ? WHERE id = ?", (uid, uid))
    return public_user(db.one("SELECT * FROM users WHERE id = ?", (uid,)))


def public_user(row) -> dict:
    return {"id": int(row["id"]), "username": row["username"], "role": row["role"],
            "owner_id": int(row["owner_id"]) if row["owner_id"] is not None else int(row["id"]),
            "disabled": bool(row["disabled"]),
            "created_at": db.iso(row["created_at"]), "last_login": db.iso(row["last_login"])}


def get_user(user_id: int):
    return db.one("SELECT * FROM users WHERE id = ?", (user_id,))


def list_users() -> list[dict]:
    return [public_user(r) for r in db.all("SELECT * FROM users ORDER BY id")]


def update_user(user_id: int, changes: dict) -> dict:
    row = get_user(user_id)
    if not row:
        raise AuthError(404, "用户不存在")
    fields = {}
    revoke_sessions = False
    if "password" in changes:
        fields["password_hash"], fields["salt"] = hash_password(changes["password"])
        revoke_sessions = True
    if "role" in changes:
        if changes["role"] not in ROLES:
            raise AuthError(422, "role 只能是 admin 或 user")
        if changes["role"] != "admin" and row["role"] == "admin":
            admins = int(db.scalar("SELECT COUNT(*) FROM users WHERE role = 'admin' AND disabled = 0") or 0)
            if admins <= 1:
                raise AuthError(422, "不能把最后一个管理员降级")
        fields["role"] = changes["role"]
    if "disabled" in changes:
        fields["disabled"] = 1 if changes["disabled"] else 0
    if fields or revoke_sessions:
        with db.tx():
            if fields:
                db.update("users", user_id, fields)
            if revoke_sessions:
                # 改密码后旧会话立即失效，避免泄露的令牌继续用
                db.conn().execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    return public_user(get_user(user_id))


# 归属表口径唯一来源是 db.OWNED_TABLES：转移 / 孤儿扫描 / 首管理员回填都按它派生，
# 避免新增受管辖表时某处集合漏登记（曾漏过 proxies / qwen_task_records / gateway_model_rules /
# xhx_task_records / qoder_rotations 五张）。
_OWNED_TABLES = tuple(sorted(db.OWNED_TABLES))
_TRANSFER_TABLES = tuple(t for t in _OWNED_TABLES if t not in ("settings", "custom_platforms"))
_ACCOUNT_CHILD_TABLES = ("account_profiles", "checkin_records", "action_records", "point_ledgers",
                         "point_expiries", "balance_snapshots", "balance_samples", "qwen_task_records",
                         "xhx_task_records", "qoder_rotations")


def _transfer_data(c, user_id: int, to_user_id: int) -> dict:
    """把 user_id 的业务数据整体转给 to_user_id。settings / custom_platforms 冲突时目标优先。"""
    summary: dict[str, int] = {}
    for table in _TRANSFER_TABLES:
        cur = c.execute(f"UPDATE {table} SET owner_id = ? WHERE owner_id = ?", (to_user_id, user_id))
        summary[table] = max(cur.rowcount or 0, 0)

    for table in ("settings", "custom_platforms"):
        before = int(c.execute(f"SELECT COUNT(*) FROM {table} WHERE owner_id = ?", (user_id,)).fetchone()[0])
        if table == "settings":
            c.execute("INSERT OR IGNORE INTO settings (owner_id, key, value, updated_at) "
                      "SELECT ?, key, value, updated_at FROM settings WHERE owner_id = ?", (to_user_id, user_id))
        else:
            c.execute("INSERT OR IGNORE INTO custom_platforms "
                      "(owner_id, key, name, note, fields, template, created_at, updated_at) "
                      "SELECT ?, key, name, note, fields, template, created_at, updated_at "
                      "FROM custom_platforms WHERE owner_id = ?", (to_user_id, user_id))
        c.execute(f"DELETE FROM {table} WHERE owner_id = ?", (user_id,))
        summary[table] = before
    return summary


def _purge_data(c, user_id: int) -> dict:
    """删除 user_id 的全部业务数据。按外键依赖从子表到父表清。"""
    summary: dict[str, int] = {}

    def delete(sql: str, params: tuple) -> int:
        cur = c.execute(sql, params)
        return max(cur.rowcount or 0, 0)

    for table in _ACCOUNT_CHILD_TABLES:
        n = delete(f"DELETE FROM {table} WHERE owner_id = ?", (user_id,))
        n += delete(f"DELETE FROM {table} WHERE account_id IN "
                    f"(SELECT id FROM accounts WHERE owner_id = ?)", (user_id,))
        summary[table] = n

    summary["task_runs"] = delete("DELETE FROM task_runs WHERE owner_id = ?", (user_id,))
    summary["task_runs"] += delete("DELETE FROM task_runs WHERE task_id IN "
                                   "(SELECT id FROM tasks WHERE owner_id = ?)", (user_id,))
    summary["tasks"] = delete("DELETE FROM tasks WHERE owner_id = ?", (user_id,))

    summary["lottery_records"] = delete("DELETE FROM lottery_records WHERE owner_id = ?", (user_id,))
    summary["lottery_records"] += delete("DELETE FROM lottery_records WHERE lottery_id IN "
                                         "(SELECT id FROM lotteries WHERE owner_id = ?)", (user_id,))
    summary["lotteries"] = delete("DELETE FROM lotteries WHERE owner_id = ?", (user_id,))

    summary["notifications"] = delete("DELETE FROM notifications WHERE owner_id = ?", (user_id,))
    summary["gateway_usage"] = delete("DELETE FROM gateway_usage WHERE owner_id = ?", (user_id,))
    c.execute("UPDATE gateway_usage SET account_id = NULL "
              "WHERE account_id IN (SELECT id FROM accounts WHERE owner_id = ?)", (user_id,))
    c.execute("UPDATE gateway_usage SET key_id = NULL "
              "WHERE key_id IN (SELECT id FROM gateway_keys WHERE owner_id = ?)", (user_id,))
    summary["gateway_keys"] = delete("DELETE FROM gateway_keys WHERE owner_id = ?", (user_id,))

    c.execute("UPDATE lottery_records SET account_id = NULL "
              "WHERE account_id IN (SELECT id FROM accounts WHERE owner_id = ?)", (user_id,))
    summary["custom_platforms"] = delete("DELETE FROM custom_platforms WHERE owner_id = ?", (user_id,))
    summary["settings"] = delete("DELETE FROM settings WHERE owner_id = ?", (user_id,))
    # proxies / gateway_model_rules 没有 account_id 外键，按 owner_id 直接清；
    # 此前漏清这 5 张 OWNED_TABLES，用户 purge 后会在这些表留下 owner_id 指向已删用户的孤儿行。
    summary["proxies"] = delete("DELETE FROM proxies WHERE owner_id = ?", (user_id,))
    summary["gateway_model_rules"] = delete("DELETE FROM gateway_model_rules WHERE owner_id = ?", (user_id,))
    summary["accounts"] = delete("DELETE FROM accounts WHERE owner_id = ?", (user_id,))
    return summary


_ORPHAN_TABLES = _OWNED_TABLES


def _global_setting_keys() -> set[str]:
    """整台设备 / 网关共享的设置键（settings 表里 owner_id=0 是它们的正式归属）。"""
    shared = {"registration_enabled", "session_days", "gateway_state"}
    try:
        from . import settings as settings_service
        shared |= set(settings_service.GLOBAL_KEYS) | set(settings_service.SYNC_KEYS)
    except Exception:
        pass
    return shared


def orphan_owners() -> list[dict]:
    """列出 owner 已不在 users 表里、但仍有业务数据的 owner（不含全局 owner 0）。"""
    counts: dict[int, dict[str, int]] = {}
    with db.owner_scope(None):
        for table in _ORPHAN_TABLES:
            rows = db.all(f"SELECT owner_id, COUNT(*) AS n FROM {table} "
                          "WHERE owner_id != 0 AND owner_id NOT IN (SELECT id FROM users) "
                          "GROUP BY owner_id")
            for row in rows:
                counts.setdefault(int(row["owner_id"]), {})[table] = int(row["n"])
    out = []
    for owner_id, values in sorted(counts.items()):
        item = {"owner_id": owner_id, **values}
        item["total"] = sum(values.values())
        out.append(item)
    return out


def _ensure_orphan(owner_id: int) -> None:
    if owner_id == 0:
        raise AuthError(422, "不能把 owner_id=0 的全局数据当成孤儿数据")
    if get_user(owner_id):
        raise AuthError(409, "该 owner 仍是有效用户，请在用户管理里操作")
    with db.owner_scope(None):
        for table in _ORPHAN_TABLES:
            if db.one(f"SELECT 1 FROM {table} WHERE owner_id = ? LIMIT 1", (owner_id,)):
                return
    raise AuthError(404, "没有找到该 owner 的业务数据")


def transfer_owner_data(owner_id: int, to_user_id: int) -> dict:
    """把孤儿 owner 的数据整体转给一个现有用户。"""
    owner_id, to_user_id = int(owner_id), int(to_user_id)
    if owner_id == to_user_id:
        raise AuthError(422, "接收用户不能是孤儿 owner 自己")
    if not get_user(to_user_id):
        raise AuthError(404, "接收用户不存在")
    _ensure_orphan(owner_id)
    with db.owner_scope(None), db.tx() as c:
        return _transfer_data(c, owner_id, to_user_id)


def purge_owner_data(owner_id: int) -> dict:
    """清空孤儿 owner 的业务数据。"""
    owner_id = int(owner_id)
    _ensure_orphan(owner_id)
    with db.owner_scope(None), db.tx() as c:
        return _purge_data(c, owner_id)


def delete_user(user_id: int, mode: str = "keep", to_user_id: int | None = None) -> dict:
    """删除用户，并处理他的业务数据。

    mode=keep      保留数据（owner_id 仍是已删除用户，只有管理员能看到）
    mode=transfer  先转给 to_user_id，再删用户；settings / custom_platforms 冲突时目标优先
    mode=purge     先删除该用户的业务数据，再删用户
    """
    row = get_user(user_id)
    if not row:
        raise AuthError(404, "用户不存在")
    if mode not in ("keep", "transfer", "purge"):
        raise AuthError(422, "mode 只能是 keep / transfer / purge")
    if mode == "transfer":
        if not to_user_id:
            raise AuthError(422, "transfer 模式要指定 to_user_id")
        if int(to_user_id) == int(user_id):
            raise AuthError(422, "不能把数据转给被删除的用户自己")
        if not get_user(int(to_user_id)):
            raise AuthError(404, "接收用户不存在")
    summary: dict[str, int] = {}
    with db.owner_scope(None), db.tx() as c:
        if mode == "transfer":
            summary = _transfer_data(c, user_id, int(to_user_id))
        elif mode == "purge":
            summary = _purge_data(c, user_id)
        # 会话先删；保留数据时网关 Key 和任务要停用，否则被删用户的 Key 还能调用网关、任务还会被调度
        c.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        if mode == "keep":
            c.execute("UPDATE gateway_keys SET enabled = 0 WHERE owner_id = ?", (user_id,))
            c.execute("UPDATE tasks SET enabled = 0 WHERE owner_id = ?", (user_id,))
        c.execute("DELETE FROM users WHERE id = ?", (user_id,))
    return summary


# ---------- 会话 ----------

def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _session_days() -> int:
    saved = db.scalar("SELECT value FROM settings WHERE key = 'session_days' AND owner_id = 0")
    try:
        days = int(json.loads(saved)) if saved is not None else config.SESSION_DAYS
    except (ValueError, TypeError):
        days = config.SESSION_DAYS
    return max(1, min(3650, days))


def create_session(user_id: int, owner_id: int) -> str:
    token = secrets.token_urlsafe(32)
    from datetime import timedelta
    expires = (config.now() + timedelta(days=_session_days())).isoformat(timespec="microseconds")
    db.insert("sessions", {"token_hash": _token_hash(token), "user_id": user_id, "owner_id": owner_id,
                           "expires_at": expires, "created_at": db.now()})
    return token


def require_owner_scope(owner_id: int | None) -> int:
    """multi 模式下校验归属作用域：owner 缺失（None / 0）即拒绝，避免退化成「查全部」。

    single 模式本就无隔离，不校验直接放行。需要用户作用域的读取/写入在取数前调用本守卫，
    缺归属时抛 AuthError(403) 而不是让 db_scope 在 owner 为 None 时原样返回 SQL（查全部）。
    """
    if config.AUTH_MODE != "multi":
        return int(owner_id or 0)
    if owner_id is None or int(owner_id) == 0:
        raise AuthError(403, "缺少有效的用户归属，拒绝访问")
    return int(owner_id)


def resolve_session(token: str):
    """有效会话返回 (user row, owner_id)；无效 / 过期返回 None。"""
    if not token:
        return None
    row = db.one("SELECT s.*, u.username, u.role, u.disabled, u.last_login, u.created_at AS user_created_at, "
                 "u.owner_id AS user_owner_id FROM sessions s JOIN users u ON u.id = s.user_id "
                 "WHERE s.token_hash = ?", (_token_hash(token),))
    if not row or row["disabled"]:
        return None
    if str(row["expires_at"]) < config.now().isoformat(timespec="microseconds"):
        db.conn().execute("DELETE FROM sessions WHERE id = ?", (row["id"],))
        return None
    owner_id = int(row["owner_id"])
    if owner_id == 0:
        # 老会话 owner_id=0 会让普通用户退化成查 owner_id=0 的全局数据（init 后虽空，但语义错误，
        # 且历史库可能仍有全局行）。缺有效归属即拒绝，不退化成查全部/查全局。
        db.conn().execute("DELETE FROM sessions WHERE id = ?", (row["id"],))
        return None
    return row, owner_id


def destroy_session(token: str) -> None:
    if token:
        db.conn().execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))


def prune_sessions() -> None:
    db.conn().execute("DELETE FROM sessions WHERE expires_at < ?", (config.now().isoformat(timespec="microseconds"),))


# ---------- 登录限速 ----------

_failed: dict[tuple[str, str], list[float]] = {}
_locked: dict[tuple[str, str], float] = {}


def _client_key(username: str, ip: str) -> tuple[str, str]:
    return (username.strip().lower(), ip or "")


def login_guard(username: str, ip: str) -> None:
    key = _client_key(username, ip)
    until = _locked.get(key, 0)
    if until > time.time():
        raise AuthError(429, f"登录失败次数过多，{int(until - time.time())} 秒后再试")


def login_failed(username: str, ip: str) -> None:
    key = _client_key(username, ip)
    now = time.time()
    window = 300.0
    hits = [t for t in _failed.get(key, []) if now - t < window]
    hits.append(now)
    _failed[key] = hits
    if len(hits) >= config.LOGIN_FAIL_THRESHOLD:
        _locked[key] = now + config.LOGIN_LOCKOUT_SECONDS
        _failed[key] = []
    # 内存限速表不能无限增长：超过阈值时清掉一小时没再失败的键
    if len(_failed) > 10_000:
        cutoff = now - 3600
        for old_key, stamps in list(_failed.items()):
            if not stamps or stamps[-1] < cutoff:
                _failed.pop(old_key, None)
        for old_key, until in list(_locked.items()):
            if until <= now:
                _locked.pop(old_key, None)


def login_succeeded(username: str, ip: str) -> None:
    key = _client_key(username, ip)
    _failed.pop(key, None)
    _locked.pop(key, None)


# ---------- 审计 ----------

def audit(action: str, detail: str = "", user=None, ip: str = "") -> None:
    """写一条审计。user 是 resolve_session 返回的会话行或 None。"""
    username = user["username"] if user else ""
    uid = int(user["user_id"]) if user else None
    db.insert("audit_logs", {"ts": db.now(), "user_id": uid, "username": username, "action": action,
                             "detail": str(detail)[:500], "ip": str(ip)[:64]})


def _escape_like(text: str) -> str:
    """转义 LIKE 通配符，配合 ESCAPE '\\' 让用户输入的 % / _ 按字面量匹配。"""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def audit_list(limit: int = 50, offset: int = 0, username: str = "", action: str = "") -> dict:
    """分页读取审计日志；username / action 都是模糊匹配。"""
    limit = max(1, min(200, int(limit)))
    offset = max(0, int(offset))
    where, params = [], []
    if username:
        where.append("username LIKE ? ESCAPE '\\'")
        params.append(f"%{_escape_like(username)}%")
    if action:
        where.append("action LIKE ? ESCAPE '\\'")
        params.append(f"%{_escape_like(action)}%")
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    total = int(db.scalar(f"SELECT COUNT(*) FROM audit_logs{clause}", tuple(params)) or 0)
    rows = db.all(f"SELECT * FROM audit_logs{clause} ORDER BY id DESC LIMIT ? OFFSET ?",
                  (*params, limit, offset))
    return {"items": [{"id": r["id"], "ts": db.iso(r["ts"]), "username": r["username"], "action": r["action"],
                       "detail": r["detail"], "ip": r["ip"]} for r in rows],
            "total": total, "limit": limit, "offset": offset}


# ---------- 登录 / 初始化 ----------

def ip_of(request) -> str:
    return request.client.host if request and getattr(request, "client", None) else ""


def initialize(username: str, password: str, ip: str = "") -> dict:
    """创建第一位管理员并把老业务数据的 owner_id 回填给他。仅在没有用户时可用。"""
    username = _clean_username(username)
    with db.tx() as c:
        # 检查放进同一个写事务：两个并发的首次初始化请求只会有一个成功
        if c.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            raise AuthError(409, "已经初始化过管理员")
        digest, salt = hash_password(password)
        cur = c.execute("INSERT INTO users (username, password_hash, salt, role, owner_id, disabled, created_at) "
                        "VALUES (?, ?, ?, 'admin', 0, 0, ?)", (username, digest, salt, db.now()))
        uid = int(cur.lastrowid)
        c.execute("UPDATE users SET owner_id = ? WHERE id = ?", (uid, uid))
        # 老库里所有业务数据的 owner_id 默认 0 → 归给第一位管理员（全部归属表都覆盖）
        for table in _OWNED_TABLES:
            if table == "settings":
                continue
            if _column_exists(c, table, "owner_id"):
                c.execute(f"UPDATE {table} SET owner_id = ? WHERE owner_id = 0", (uid,))
        # settings 里整台设备 / 网关共享的全局配置键固定归属 owner 0，不能跟着业务数据划给管理员
        # （否则网关设置、定时备份、云端同步、HTTPDNS、入站密钥等全局读取会读不到，普通用户也看不到）。
        if _column_exists(c, "settings", "owner_id"):
            shared = _global_setting_keys()
            keys = [row["key"] for row in c.execute(
                "SELECT DISTINCT key FROM settings WHERE owner_id = 0").fetchall()]
            for key in keys:
                if str(key).startswith("gateway_") or str(key) in shared:
                    continue
                c.execute("UPDATE settings SET owner_id = ? WHERE owner_id = 0 AND key = ?", (uid, key))
    user = get_user(uid)
    token = create_session(uid, uid)
    audit("init", f"初始化管理员 {username}", ip=ip)
    return {"token": token, "user": public_user(user)}


def _column_exists(c, table: str, column: str) -> bool:
    return column in {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}


def login(username: str, password: str, ip: str = "") -> dict:
    login_guard(username, ip)
    row = db.one("SELECT * FROM users WHERE username = ?", (username.strip(),))
    if not row:
        # 用户不存在也做一次同等成本的哈希，减少用响应时间枚举用户名
        _derive("__missing__", b"\0" * 16)
        login_failed(username, ip)
        raise AuthError(403, "用户名或密码错误")
    if not verify_password(password, row["password_hash"], row["salt"]):
        login_failed(username, ip)
        raise AuthError(403, "用户名或密码错误")
    if row["disabled"]:
        raise AuthError(403, "账号已被禁用")
    login_succeeded(username, ip)
    owner = int(row["owner_id"]) if row["owner_id"] is not None else int(row["id"])
    with db.tx() as c:
        c.execute("UPDATE users SET last_login = ? WHERE id = ?", (db.now(), row["id"]))
    token = create_session(int(row["id"]), owner)
    audit("login", "登录成功", user={"username": row["username"], "user_id": row["id"]}, ip=ip)
    return {"token": token, "user": {**public_user(row), "owner_id": owner}}


def change_password(user_id: int, current: str, new: str, ip: str = "") -> dict:
    """用户自助改密码：校验当前密码，改完吊销全部旧会话并签发新会话。"""
    row = get_user(user_id)
    if not row:
        raise AuthError(404, "用户不存在")
    if not isinstance(current, str) or not current:
        raise AuthError(422, "当前密码不能为空")
    if not isinstance(new, str) or len(new) < 8:
        raise AuthError(422, "新密码至少 8 位")
    login_guard(row["username"], ip)
    if not verify_password(current, row["password_hash"], row["salt"]):
        login_failed(row["username"], ip)
        raise AuthError(403, "当前密码不正确")
    if current == new:
        raise AuthError(422, "新密码不能和当前密码相同")
    login_succeeded(row["username"], ip)
    digest, salt = hash_password(new)
    owner = int(row["owner_id"]) if row["owner_id"] is not None else int(row["id"])
    with db.tx():
        db.update("users", user_id, {"password_hash": digest, "salt": salt})
        # 改完密码，其他设备上的旧会话立即失效；当前设备换一个新令牌
        db.conn().execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    token = create_session(user_id, owner)
    audit("password.change", "修改密码", user={"username": row["username"], "user_id": user_id}, ip=ip)
    return {"token": token, "user": public_user(get_user(user_id))}


# ---------- 全局设置 ----------

def admin_settings() -> dict:
    reg = db.scalar("SELECT value FROM settings WHERE key = 'registration_enabled' AND owner_id = 0")
    try:
        enabled = bool(json.loads(reg)) if reg is not None else False
    except (ValueError, TypeError):
        enabled = False
    return {"registration_enabled": enabled, "session_days": _session_days()}


def save_admin_settings(changes: dict) -> dict:
    fields = {}
    if "registration_enabled" in changes:
        fields["registration_enabled"] = bool(changes["registration_enabled"])
    if "session_days" in changes:
        days = changes["session_days"]
        if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 3650:
            raise AuthError(422, "session_days 要是 1 到 3650 的整数")
        fields["session_days"] = days
    with db.tx() as c:
        for key, value in fields.items():
            c.execute("INSERT INTO settings (key, value, owner_id, updated_at) VALUES (?, ?, 0, ?) "
                      "ON CONFLICT(owner_id, key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                      (key, json.dumps(value), db.now()))
    return admin_settings()


def registration_enabled() -> bool:
    return admin_settings()["registration_enabled"]


def register(username: str, password: str, ip: str = "") -> dict:
    if not registration_enabled():
        raise AuthError(403, "当前未开放注册")
    user = create_user(username, password, "user")
    audit("register", f"用户注册 {username}", ip=ip)
    return user
