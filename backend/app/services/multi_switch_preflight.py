"""单模式 → 多用户切换预检（只读诊断）。

为什么需要它：线上库长期是 `AUTH_MODE=single`，账号与所有子表行的 `owner_id` 都是 0。
切到 multi 后这些行会去哪儿、会不会「谁都看不见」、还要先做什么，只能靠人肉推理——
推错的代价是整库数据看起来消失。这里把答案算成一份可读报告，并且**一行都不写**。

只读保证（三层，缺一不可）：
  1. `cli.main()` 对这个子命令**跳过 `db.init_db()`**——那会跑 `migrate()`（写库、可能触发回填）；
  2. 本模块自己用 `file:...?mode=ro` 打开数据库（运行中的 WAL 库可读），关闭时才释放；
  3. 全程只发 SELECT / PRAGMA table_info：不写 migration-state.json、不写 audit_logs、不改 AUTH_MODE。

结论口径（与 services/auth.py::initialize() 对齐）：
  · `users` 为空 → `first_admin`：切 multi 后首次初始化创建的管理员会收走**全部** owner_id=0 行
    （settings 里设备/网关共享的全局键除外）；
  · `users` 非空但仍有 owner_id=0 行 → `blocked`：`initialize()` 只认空 users 表（409），
    这批行不会被自动收走，普通用户按自己的 owner 过滤谁也看不到，只有管理员（owner=None）看得见；
  · 全部已有归属 → `none`。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .. import config, db

# 四张「已由 migrate 回填」的表（与 db._BACKFILL_TABLES 同口径，这里显式列出：报告要能解释分解）
BACKFILL_TABLES = ("point_expiries", "balance_snapshots", "balance_samples", "account_profiles")


def _connect() -> sqlite3.Connection:
    """只读连接：`mode=ro` 下 SQLite 拒绝一切写语句，比「我保证只用 SELECT」更硬。"""
    path = Path(config.DB_PATH)
    if not path.exists():
        raise FileNotFoundError(str(path))
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _rows(c: sqlite3.Connection, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    return c.execute(sql, params).fetchall()


def _tables(c: sqlite3.Connection) -> set[str]:
    return {row["name"] for row in _rows(c, "SELECT name FROM sqlite_master WHERE type = 'table'")}


def _columns(c: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in _rows(c, f"PRAGMA table_info({table})")}


def _count(c: sqlite3.Connection, sql: str, params: tuple = ()) -> int:
    row = c.execute(sql, params).fetchone()
    return int(row[0] or 0) if row is not None else 0


def _int(value, default: int = 0) -> int:
    """脏值保护：老库 / 手工改库里 owner_id、account_id 可能是文本或 NULL，非数字按 default 处理。

    与 db._int_or 同口径。预检是「切 multi 之前唯一的只读诊断」，一条脏行不该让整份报告生不出来——
    真库上已经见过 int('oops') 抛 ValueError 把 report() 整个打挂，而同一份库 doctor 照常出结论。
    """
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _users(c: sqlite3.Connection, tables: set[str]) -> list[dict]:
    if "users" not in tables:
        return []
    return [{"id": _int(row["id"]), "username": str(row["username"] or ""), "role": str(row["role"] or ""),
             "owner_id": _int(row["owner_id"]), "disabled": _int(row["disabled"])}
            for row in _rows(c, "SELECT id, username, role, owner_id, disabled FROM users ORDER BY id")]


def _accounts(c: sqlite3.Connection, tables: set[str]) -> dict:
    out = {"total": 0, "unowned": 0, "deleted": 0, "by_owner": []}
    if "accounts" not in tables:
        return out
    rows = _rows(c, "SELECT owner_id, status, COUNT(*) AS n FROM accounts GROUP BY owner_id, status")
    by_owner: dict[int, int] = {}
    for row in rows:
        owner, count = _int(row["owner_id"]), _int(row["n"])
        out["total"] += count
        if owner == 0:
            out["unowned"] += count
        if str(row["status"] or "") == "deleted":
            out["deleted"] += count
        by_owner[owner] = by_owner.get(owner, 0) + count
    out["by_owner"] = [{"owner_id": owner, "count": by_owner[owner]} for owner in sorted(by_owner)]
    return out


def _owned_tables(c: sqlite3.Connection, tables: set[str]) -> list[dict]:
    """逐张归属表：总行数、owner_id=0 行数、账外引用（account_id / owner_id 指向已删对象）。"""
    out = []
    has_accounts = "accounts" in tables
    has_users = "users" in tables
    for table in sorted(db.OWNED_TABLES):
        if table not in tables:
            continue
        columns = _columns(c, table)
        info = {"table": table, "rows": _count(c, f"SELECT COUNT(*) FROM {table}"),
                "owner_zero": None, "orphan_account": None, "orphan_owner": None}
        if "owner_id" in columns:
            info["owner_zero"] = _count(c, f"SELECT COUNT(*) FROM {table} WHERE owner_id = 0")
            if has_users:
                info["orphan_owner"] = _count(
                    c, f"SELECT COUNT(*) FROM {table} WHERE owner_id != 0 "
                       f"AND owner_id NOT IN (SELECT id FROM users)")
        if "account_id" in columns and has_accounts:
            info["orphan_account"] = _count(
                c, f"SELECT COUNT(*) FROM {table} WHERE account_id IS NOT NULL "
                   f"AND account_id NOT IN (SELECT id FROM accounts)")
        out.append(info)
    return out


def _backfill(c: sqlite3.Connection, tables: set[str]) -> dict:
    """四张回填表的存量分解，口径与 db.legacy_backfill_pending() 一致（这里自己算，避免依赖可写连接）。"""
    owners = {_int(row["id"], -1): _int(row["owner_id"])
              for row in _rows(c, "SELECT id, owner_id FROM accounts")} if "accounts" in tables else {}
    detail: dict[str, int] = {}
    no_account = no_owner = 0
    for table in BACKFILL_TABLES:
        if table not in tables or "account_id" not in _columns(c, table):
            continue
        rows = _rows(c, f"SELECT account_id FROM {table} WHERE owner_id = 0")
        detail[table] = len(rows)
        for row in rows:
            # 脏 account_id 当「账号不存在」（与 db 回填的 no_account 同口径），不抛异常
            owner = owners.get(_int(row["account_id"], -1))
            if owner is None:
                no_account += 1
            elif owner == 0:
                no_owner += 1
    return {"tables": detail, "no_account": no_account, "no_owner": no_owner, "total": sum(detail.values())}


OPTIONAL_TABLES = ("point_ledgers", "checkin_records")


def _optional_backfill(c: sqlite3.Connection, tables: set[str]) -> dict:
    """可选回填的机会分解（只读）：point_ledgers 仅 ref_id != ''，checkin_records 按 (账号, 日期)。

    与 db.run_optional_backfill 的判定同口径（账号已删 / 账号仍无主 / 无天然键），
    这里自己算一遍是为了保持预检纯只读——不打开可写连接、不改一行。
    """
    out = {"tables": {}, "backfillable": 0, "conflicts": 0, "same_batch_dup": 0}
    if "accounts" not in tables:
        return out
    owners = {_int(row["id"], -1): _int(row["owner_id"])
              for row in _rows(c, "SELECT id, owner_id FROM accounts")}
    for table in OPTIONAL_TABLES:
        if table not in tables:
            continue
        columns = _columns(c, table)
        key = "ref_id" if table == "point_ledgers" else "checkin_date"
        if "owner_id" not in columns or "account_id" not in columns or key not in columns:
            continue
        rows = _rows(c, f"SELECT account_id, {key} AS natural_key FROM {table} WHERE owner_id = 0")
        info = {"owner_zero": len(rows), "backfillable": 0, "conflicts": 0, "same_batch_dup": 0,
                "skipped_no_ref": 0, "no_account": 0, "no_owner": 0}
        carriers: set[tuple] = set()   # 本批已出现过的 (账号, 天然键)：同键的第二条及以后只能并进去
        for row in rows:
            if table == "point_ledgers" and not str(row["natural_key"] or ""):
                info["skipped_no_ref"] += 1
                continue
            account_id = _int(row["account_id"], -1)
            owner = owners.get(account_id)
            if owner is None:
                info["no_account"] += 1
                continue
            if owner == 0:
                info["no_owner"] += 1
                continue
            info["backfillable"] += 1
            natural = (account_id, "" if row["natural_key"] is None else str(row["natural_key"]))
            twin = c.execute(f"SELECT 1 FROM {table} WHERE account_id = ? AND {key} = ? AND owner_id = ? LIMIT 1",
                             (account_id, row["natural_key"], owner)).fetchone()
            if twin is not None:
                # 并进库里已有的属主行：0 号行的数值会被丢弃
                info["conflicts"] += 1
            elif natural in carriers:
                # 同批互并：本批先出现的那条 0 号行会被转走成属主行，这条并进它——两条其实是同一笔
                info["same_batch_dup"] += 1
            else:
                carriers.add(natural)
        out["tables"][table] = info
        out["backfillable"] += info["backfillable"]
        out["conflicts"] += info["conflicts"]
        out["same_batch_dup"] += info["same_batch_dup"]
    return out


def _global_setting_keys() -> set[str]:
    """全局设置键：从 services.auth 借同一份口径，不复制一份（复制的会随 auth 改动漂移）。"""
    try:
        from . import auth
        return set(auth._global_setting_keys())
    except Exception:                       # 极端情况（循环导入 / 服务不可用）：退回最小已知集合
        return {"registration_enabled", "session_days", "gateway_state"}


def _settings_global_zero(c: sqlite3.Connection, tables: set[str]) -> int:
    """settings 里 owner_id = 0、但 initialize() **不会**收走的行数（gateway_* 与全局共享键）。

    为什么单算：initialize() 对 settings 只收「非 gateway_*、非全局键」的键，全局键的正式归属就是
    owner 0（网关设置、定时备份、云端同步、会话天数都按 0 号全库读取）。预检若把它们算进
    「首个管理员会一次性收走 N 行」，切换前多报（真库副本实测 1022 vs 实际 1021），切换后这几行
    残留又会让整份报告判成 blocked，并打出「严重：0 个账号自身 owner_id=0」这种自相矛盾的结论。
    """
    if "settings" not in tables:
        return 0
    columns = _columns(c, "settings")
    if "owner_id" not in columns or "key" not in columns:
        return 0
    shared = _global_setting_keys()
    count = 0
    for row in _rows(c, "SELECT key FROM settings WHERE owner_id = 0"):
        key = str(row["key"] or "")
        if key.startswith("gateway_") or key in shared:
            count += 1
    return count


def _steps(mode: str, accounts: dict, report_rows: int, global_settings: int = 0) -> list[str]:
    steps = ["先备份数据目录里的 aicontrol.db、.secret.key 与 migration-state.json（最好先停服务，避免 WAL 没落盘）"]
    if mode == "first_admin":
        steps.append("设置 AUTH_MODE=multi 后马上完成首次管理员初始化（对外监听时先用 AICTRL_SETUP_TOKEN 兜住）："
                     "这一步会把库里全部 owner_id=0 的业务行（本次 %d 行）归给该管理员——所以要先想清楚谁是首个管理员"
                     % report_rows
                     + ("（另有 %d 行全局设置键固定留在 0 号，不受影响）" % global_settings
                        if global_settings else ""))
    elif mode == "blocked":
        steps.append("库里已有用户，首次初始化不会再执行（409）：先给 %d 个无主账号定 owner_id，"
                     "并把它们的子表行（签到记录 / 积分流水 / 到期 / 快照 / 通知）一并改成同一归属" % accounts["unowned"])
    steps.append("切换后先跑一次 python -m app.cli preflight-multi：accounts 的 owner_id=0 应为 0，"
                 "四张回填表与其余归属表的 owner_id=0 也要清零")
    steps.append("切 multi 前可选跑一次 python -m app.cli backfill-legacy（默认 dry-run，只报数不写库）看清 "
                 "point_ledgers / checkin_records 还有多少 0 号行；确认后再加 --apply，跑完用本预检复核数字")
    steps.append("按用户逐个核对面板读数：到期合计 / 余额天数 / 近 30 天采样 / 客户端绑定，四项都要对得上再放行")
    steps.append("给多用户分账号时注意：只改 accounts.owner_id 不会带着子表行走，"
                 "checkin_records / point_ledgers / point_expiries / balance_* / account_profiles / notifications "
                 "要按账号一起改归属，否则用户看不到自己的历史")
    return steps


def _risks(mode: str, accounts: dict, owned: list[dict], backfill: dict,
           stranded: dict[str, int], adoption_rows: int) -> list[str]:
    """stranded = 会真的「无主」的 0 号行（已扣掉 settings 的全局键，那两个口径不同）。"""
    risks: list[str] = []
    if mode == "first_admin":
        risks.append("首个管理员会一次性收走全部 %d 行 owner_id=0 的业务行（含 %d 个账号）："
                     "切完再把账号分给别的用户时，只能手工改归属，且 accounts 与各子表要一起改"
                     % (adoption_rows, accounts["unowned"]))
    if mode == "blocked":
        # 以前这里恒写「N 个账号自身 owner_id=0」：只剩 settings / notifications 这类行时 N = 0，
        # 报告会打出「严重：0 个账号自身 owner_id=0」——自相矛盾的结论，反而让真的阻断项没人信。
        parts: list[str] = []
        if accounts["unowned"]:
            parts.append("%d 个账号自身 owner_id=0" % accounts["unowned"])
        others = adoption_rows - accounts["unowned"]
        if others > 0:
            parts.append("另有 %d 行业务行 owner_id=0" % others)
        risks.append("严重：%s，而 initialize() 已不能执行——切 multi 后任何普通用户都看不到这些数据，"
                     "只有管理员能操作" % "、".join(parts or ["仍有业务行无主"]))
    zero_by_table = {name: count for name, count in stranded.items() if count}
    invisible = {name: n for name, n in zero_by_table.items() if name not in BACKFILL_TABLES}
    if invisible and mode != "first_admin":
        detail = "、".join(f"{name} {n}" for name, n in sorted(invisible.items()))
        risks.append(f"这些表不在 migrate 的回填范围，切 multi 后普通用户看不到：{detail}")
    if zero_by_table.get("point_ledgers"):
        risks.append("积分流水（%d 行）无主时，用户面板的余额基准会断：切 multi 后第一次记账会按空基准补 adjust，"
                     "把差额记成凭空增减" % zero_by_table["point_ledgers"])
    if zero_by_table.get("notifications"):
        risks.append("通知记录（%d 行）不建议回填：系统广播 / 日报是每人一份，塞给某个用户会把别人的账号事件放到他眼前；"
                     "切换前先导出留档即可" % zero_by_table["notifications"])
    orphan_account = sum(item["orphan_account"] or 0 for item in owned)
    orphan_owner = sum(item["orphan_owner"] or 0 for item in owned)
    if orphan_account:
        risks.append(f"有 {orphan_account} 行子表记录的 account_id 指向已不存在的账号，切 multi 后无人能认领，先清理")
    if orphan_owner:
        risks.append(f"有 {orphan_owner} 行记录的 owner_id 指向已不存在的用户（孤儿行），先清理或转归属")
    if backfill["no_account"]:
        risks.append(f"四张回填表里有 {backfill['no_account']} 行的账号已被删，回填永远跳过它们，只能手工处理")
    return risks


def report() -> dict:
    """当前库的切换预检报告（只读）。数据库文件不存在时抛 FileNotFoundError。"""
    conn = _connect()
    try:
        tables = _tables(conn)
        users = _users(conn, tables)
        accounts = _accounts(conn, tables)
        owned = _owned_tables(conn, tables)
        backfill = _backfill(conn, tables)
        enabled_admins = [user for user in users if user["role"] == "admin" and not user["disabled"]]
        first_admin = enabled_admins[0]["id"] if enabled_admins else None
        zero_by_table = {item["table"]: item["owner_zero"] or 0 for item in owned}
        # 「会被首个管理员收走」的行必须扣掉 settings 的全局键：initialize() 明确跳过它们，
        # 而它们的正式归属就是 owner 0（全库读取）。扣完才是切 multi 时真正会变动的行数。
        global_settings = _settings_global_zero(conn, tables)
        stranded = dict(zero_by_table)
        if global_settings:
            stranded["settings"] = max(stranded.get("settings", 0) - global_settings, 0)
            if not stranded["settings"]:
                stranded.pop("settings", None)
        adoption_rows = sum(stranded.values())
        if not users:
            mode = "first_admin"
        elif adoption_rows:
            mode = "blocked"
        else:
            mode = "none"
        return {
            "generated_at": db.now(),
            "auth_mode": config.AUTH_MODE,
            "db_path": str(config.DB_PATH),
            "users": {"total": len(users), "admins": len(enabled_admins), "first_admin_id": first_admin},
            "accounts": accounts,
            "adoption": {"mode": mode, "target": first_admin, "rows": adoption_rows,
                         "global_settings": global_settings,
                         "tables": {name: count for name, count in stranded.items() if count}},
            "owned_tables": owned,
            "backfill": backfill,
            "optional_backfill": _optional_backfill(conn, tables),
            "steps": _steps(mode, accounts, adoption_rows, global_settings),
            "risks": _risks(mode, accounts, owned, backfill, stranded, adoption_rows),
        }
    finally:
        conn.close()


_ADOPTION_TEXT = {
    "first_admin": "首个管理员创建时一次性收走（services/auth.py::initialize()）",
    "blocked": "不会被自动收走（users 表非空，initialize() 不会再执行）——普通用户看不到，只有管理员看得见",
    "none": "全部已有归属，切换不影响可见性",
}


def render(rep: dict) -> str:
    """把报告排成人能直接读的文本（CLI 用）。"""
    lines = ["aiControl 切换预检：单模式 → 多用户", f"生成时间：{rep['generated_at']}",
             f"数据库：{rep['db_path']}", f"当前鉴权模式：{rep['auth_mode']}",
             f"已有用户：{rep['users']['total']} 个（管理员 {rep['users']['admins']}）", "", "一、账号"]
    accounts = rep["accounts"]
    lines.append(f"  {accounts['total']} 个账号（含回收站 {accounts['deleted']} 个），"
                 f"其中 {accounts['unowned']} 个 owner_id=0（无主）")
    if accounts["by_owner"]:
        lines.append("  按 owner 分布：" + "、".join(f"{item['owner_id']} → {item['count']}"
                                                for item in accounts["by_owner"]))
    lines += ["", "二、切到 multi 后这批数据归谁",
              f"  预判：{_ADOPTION_TEXT[rep['adoption']['mode']]}"]
    if rep["adoption"]["target"] is not None:
        lines.append(f"  目标管理员 id：{rep['adoption']['target']}")
    if rep["adoption"]["rows"]:
        detail = "、".join(f"{name} {count}" for name, count in
                           sorted(rep["adoption"]["tables"].items(), key=lambda kv: (-kv[1], kv[0])))
        lines.append(f"  owner_id=0 的行：{rep['adoption']['rows']} 行（{detail}）")
    else:
        lines.append("  owner_id=0 的行：0 行")
    global_settings = rep["adoption"].get("global_settings") or 0
    if global_settings:
        lines.append(f"  另有 {global_settings} 行全局设置键（gateway_* / 全局共享键）固定归属 owner 0："
                     "initialize() 不收走，切 multi 后仍全库可读，不是「数据无主」")
    backfill = rep["backfill"]
    lines += ["", "三、四张回填表的存量分解"]
    if backfill["total"]:
        lines.append("  " + "、".join(f"{name} {count}" for name, count in backfill["tables"].items() if count)
                     + f"；账号已删 {backfill['no_account']} / 账号仍无主 {backfill['no_owner']}")
    else:
        lines.append("  四张回填表没有 owner_id=0 的行")
    lines += ["", "四、孤儿行"]
    orphan_account = sum(item["orphan_account"] or 0 for item in rep["owned_tables"])
    orphan_owner = sum(item["orphan_owner"] or 0 for item in rep["owned_tables"])
    lines.append(f"  account_id 指向已删账号：{orphan_account} 行")
    lines.append(f"  owner_id 指向已删用户：{orphan_owner} 行")
    zeros = [f"{item['table']} {item['owner_zero']}" for item in rep["owned_tables"] if item["owner_zero"]]
    lines.append("  owner_id=0 分布：" + ("、".join(zeros) if zeros else "无"))
    opt = rep["optional_backfill"]
    lines += ["", "五、可选回填（point_ledgers / checkin_records）"]
    if opt["tables"]:
        for table, info in opt["tables"].items():
            # 三项分解与 db.run_optional_backfill 的 backfilled / conflicts / same_batch_dup 一一对应：
            # 同批互并的行并进本批先被转走的那条，最终同样落在属主名下（不是留在 0 号）。
            moved = info["backfillable"] - info["conflicts"] - info["same_batch_dup"]
            extra = f" / 同批互并 {info['same_batch_dup']}" if info["same_batch_dup"] else ""
            lines.append(f"  {table}：0 号行 {info['owner_zero']}（可回填 {info['backfillable']}："
                         f"转移 {moved} / 并入已有属主行 {info['conflicts']}{extra}；"
                         f"无天然键跳过 {info['skipped_no_ref']}；账号已删 {info['no_account']}"
                         f" / 仍无主 {info['no_owner']}）")
        if opt.get("same_batch_dup"):
            lines.append("  「同批互并」= 这几条 0 号行彼此同天然键，会并进本批先被转走的那条，"
                         "最终同样落在属主名下（不是留在 0 号，也不是与属主行重复）")
        lines.append("  先看会做什么：python -m app.cli backfill-legacy（默认 dry-run，只报数不写库）")
        lines.append("  确认后执行：python -m app.cli backfill-legacy --apply")
        lines.append("  跑完复核：本节两张表的 0 号行应按回填数下降；point_ledgers 的无天然键行仍在，"
                     "notifications 不应变化")
    else:
        lines.append("  这两张表在这份库里没有 0 号行（或表不存在），无需回填")
    lines += ["", "六、切换前必做（按顺序）"]
    lines += [f"  {index}. {step}" for index, step in enumerate(rep["steps"], start=1)]
    lines += ["", "七、风险提示"]
    lines += [f"  · {risk}" for risk in rep["risks"]] or ["  · 没发现阻断项"]
    lines += ["", "结论：本报告只读生成，没有改动数据库、没有改变 AUTH_MODE。"]
    return "\n".join(lines)
