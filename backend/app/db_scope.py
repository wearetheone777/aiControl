"""P11 SQL owner 重写：给业务 SQL 自动加 owner_id 条件。

设计取舍：
- single 模式完全绕过本模块（原样 SQL），保证零回归。
- multi 模式下只重写能可靠识别的语句；识别不了就抛 ValueError（fail-closed，
  宁可让某个接口报错，也不能让它跨 owner 读到别人的数据）。
- 表别名、JOIN 都支持：在 FROM/JOIN 后面出现的业务表，给它的可见范围加
  「alias.owner_id = ?」。INSERT 自动补 owner_id 列，UPDATE/DELETE 加 WHERE 条件。
- owner 参数按 SQL 里实际占位符的位置插入，不假设「WHERE 条件一定在参数最前面」；
  UPDATE 的 SET、JOIN 的 ON 里如果先出现 ?，也不会错位。
- LEFT/RIGHT/FULL JOIN 的 owner 条件写成「owner_id = ? OR owner_id IS NULL」，
  避免把外连接隐式变成内连接。
- 同一张表多次出现、子查询、逗号连接、带引号/带 schema 的表名等无法安全重写的形式
  直接抛错（不会静默放行）。
"""
from __future__ import annotations

import re

from .db import OWNED_TABLES

_TABLES_RE = "|".join(re.escape(name) for name in sorted(OWNED_TABLES, key=len, reverse=True))
# FROM/JOIN <table> [AS] [alias]
_TABLE_REF = re.compile(rf"\b(FROM|JOIN)\s+({_TABLES_RE})(?:\s+(?:AS\s+)?([a-zA-Z_][a-zA-Z0-9_]*))?", re.I)
_ALIAS_STOP = {
    "where", "order", "group", "limit", "on", "set", "values", "using", "left", "right", "inner", "outer",
    "full", "cross", "natural", "indexed", "not", "as", "union", "except", "intersect", "returning",
}
_OUTER_JOIN = re.compile(r"\b(?:LEFT|RIGHT|FULL)(?:\s+OUTER)?\s+JOIN\b", re.I)
_HEAD = re.compile(r"(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+(\w+)", re.I)


def _owner() -> int:
    from .db import current_owner
    value = current_owner()
    if value is None:
        raise ValueError("owner 作用域未设置")
    return int(value)


def _strip_literals(sql: str) -> str:
    """把字符串字面量与注释替换成等长空格，保留列名/表名和位置索引。

    只处理单引号字符串与 SQL 注释；双引号、反引号、方括号按标识符处理，这样
    `\"accounts\"` / `[accounts]` 这种无法识别的写法仍能被 fail-closed 检查发现。
    """
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            out.append(" ")
            i += 1
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        out.append("  ")
                        i += 2
                        continue
                    out.append(" ")
                    i += 1
                    break
                out.append(" ")
                i += 1
            continue
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            j = sql.find("\n", i)
            end = n if j < 0 else j
            out.append(" " * (end - i))
            i = end
            continue
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            j = sql.find("*/", i + 2)
            end = n if j < 0 else j + 2
            out.append(" " * (end - i))
            i = end
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _placeholder_count(sql: str, end: int) -> int:
    return _strip_literals(sql[:end]).count("?")


def _find_word(sql: str, pattern: str, start: int = 0):
    m = re.search(rf"\b{pattern}\b", _strip_literals(sql)[start:], re.I)
    return (start + m.start(), start + m.end()) if m else None


def _find_any(sql: str, patterns: tuple[str, ...]):
    text = _strip_literals(sql)
    found = []
    for pattern in patterns:
        m = re.search(rf"\b{pattern}\b", text, re.I)
        if m:
            found.append((m.start(), m.end()))
    return min(found) if found else None


def _count_word(sql: str, pattern: str) -> int:
    return len(re.findall(rf"\b{pattern}\b", _strip_literals(sql), re.I))


def _table_alias(sql: str) -> dict[str, str]:
    """表名 → SQL 里实际用的名字（别名优先）。同一张表出现多次直接拒绝。"""
    found: dict[str, str] = {}
    for m in _TABLE_REF.finditer(sql):
        table = m.group(2).lower()
        alias = (m.group(3) or table).lower()
        if alias in _ALIAS_STOP:
            alias = table
        if table in found:
            raise ValueError(f"owner 作用域下同一张表不能出现多次：{table}")
        found[table] = alias
    return found


def _unrecognized(sql: str, known: set[str]) -> str | None:
    """检查 SQL 里是否出现了没被 FROM/JOIN 识别到的业务表。"""
    text = _strip_literals(sql).lower()
    for name in OWNED_TABLES:
        if name in known:
            continue
        if re.search(rf"\b{re.escape(name)}\b", text):
            return name
    return None


def _condition(alias: str, outer_join: bool) -> str:
    if outer_join:
        return f"({alias}.owner_id = ? OR {alias}.owner_id IS NULL)"
    return f"{alias}.owner_id = ?"


def rewrite(sql: str, params: tuple = ()) -> tuple[str, tuple]:
    """按当前 owner 改写业务 SQL；非业务表或 single 模式原样返回。"""
    from .db import _scope_active
    # settings 主键在 P11 改成 (owner_id, key)：冲突目标所有模式都要跟着改，
    # 否则 single 模式（owner 未激活、不重写）遇到旧的 ON CONFLICT(key) 会报错。
    if re.search(r"ON\s+CONFLICT\s*\(\s*key\s*\)", sql, re.I):
        sql = re.sub(r"ON\s+CONFLICT\s*\(\s*key\s*\)", "ON CONFLICT(owner_id, key)", sql, flags=re.I)
    if not _scope_active():
        return sql, params
    stripped = sql.strip()
    upper = stripped.upper()

    head = _HEAD.match(stripped)
    head_table = head.group(1).lower() if head else None
    tables = _table_alias(stripped)
    if head_table in OWNED_TABLES:
        tables = {head_table: head_table, **tables}
    if not tables:
        name = _unrecognized(stripped, set())
        if name:
            raise ValueError(f"owner 作用域下无法识别的业务表引用：{name}")
        return sql, params  # 没有业务表（如 SELECT 1、认证表查询），原样
    name = _unrecognized(stripped, set(tables))
    if name:
        raise ValueError(f"owner 作用域下无法识别的业务表引用：{name}")

    if upper.startswith("SELECT") and _count_word(stripped, "SELECT") > 1:
        raise ValueError("owner 作用域下不支持子查询")
    if upper.startswith(("UPDATE", "DELETE")) and _count_word(stripped, "SELECT"):
        raise ValueError("owner 作用域下不支持子查询")

    owner = _owner()
    if upper.startswith("INSERT"):
        return _rewrite_insert(stripped, tables, owner, params)
    if upper.startswith("UPDATE"):
        return _rewrite_update(stripped, owner, params)
    if upper.startswith("DELETE"):
        return _rewrite_delete(stripped, owner, params)
    if upper.startswith("SELECT"):
        return _rewrite_select(stripped, tables, owner, params)
    # PRAGMA / 其他不认识但涉及业务表 → fail-closed
    raise ValueError(f"owner 作用域下不支持的 SQL：{upper.split()[0]}")


def _with_params(sql: str, params: tuple, index: int, owner: int, count: int) -> tuple[str, tuple]:
    return sql, tuple(params[:index]) + (owner,) * count + tuple(params[index:])


def _rewrite_select(sql: str, tables: dict[str, str], owner: int, params: tuple):
    outer = bool(_OUTER_JOIN.search(sql))
    conds = [_condition(alias, outer) for alias in tables.values()]
    clause = " AND ".join(conds)
    where = _find_word(sql, "WHERE")
    if where:
        sql = sql[:where[1]] + " " + clause + " AND" + sql[where[1]:]
        index = _placeholder_count(sql, where[0])
        return _with_params(sql, params, index, owner, len(conds))
    tail = _find_any(sql, ("ORDER\\s+BY", "GROUP\\s+BY", "LIMIT", "HAVING"))
    if tail:
        sql = sql[:tail[0]] + "WHERE " + clause + " " + sql[tail[0]:]
        index = _placeholder_count(sql, tail[0])
    else:
        sql = sql + " WHERE " + clause
        index = len(params)
    return _with_params(sql, params, index, owner, len(conds))


def _rewrite_update(sql: str, owner: int, params: tuple):
    m = re.match(r"UPDATE\s+(\w+)(?:\s+(?:AS\s+)?([a-zA-Z_]\w*))?\s+SET\s+", sql, re.I)
    if not m:
        raise ValueError("无法解析的 UPDATE 语句")
    table = m.group(1).lower()
    if table not in OWNED_TABLES:
        return sql, params
    alias = m.group(2)
    if alias and alias.lower() in _ALIAS_STOP:
        alias = None
    clause = f"{alias or table}.owner_id = ?"
    where = _find_word(sql, "WHERE")
    if where:
        sql = sql[:where[1]] + " " + clause + " AND" + sql[where[1]:]
        index = _placeholder_count(sql, where[0])
        return _with_params(sql, params, index, owner, 1)
    if _find_any(sql, ("ORDER\\s+BY", "LIMIT")):
        raise ValueError("owner 作用域下不支持不带 WHERE 的 UPDATE ... ORDER/LIMIT")
    return sql + " WHERE " + clause, tuple(params) + (owner,)


def _rewrite_delete(sql: str, owner: int, params: tuple):
    m = re.match(r"DELETE\s+FROM\s+(\w+)(?:\s+(?:AS\s+)?([a-zA-Z_]\w*))?", sql, re.I)
    if not m:
        raise ValueError("无法解析的 DELETE 语句")
    table = m.group(1).lower()
    if table not in OWNED_TABLES:
        return sql, params
    alias = m.group(2)
    if alias and alias.lower() in _ALIAS_STOP:
        alias = None
    clause = f"{alias or table}.owner_id = ?"
    where = _find_word(sql, "WHERE")
    if where:
        sql = sql[:where[1]] + " " + clause + " AND" + sql[where[1]:]
        index = _placeholder_count(sql, where[0])
        return _with_params(sql, params, index, owner, 1)
    if _find_any(sql, ("ORDER\\s+BY", "LIMIT")):
        raise ValueError("owner 作用域下不支持不带 WHERE 的 DELETE ... ORDER/LIMIT")
    return sql + " WHERE " + clause, tuple(params) + (owner,)


def _rewrite_insert(sql: str, tables: dict[str, str], owner: int, params: tuple):
    # INSERT [OR REPLACE] INTO <table> (cols...) VALUES (...) [ON CONFLICT ...]
    m = re.match(r"INSERT\s+(?:OR\s+\w+\s+)?INTO\s+(\w+)\s*\(([^)]*)\)\s*VALUES\s*\(([^)]*)\)",
                 sql, re.I | re.S)
    if not m:
        raise ValueError("无法解析的 INSERT 语句")
    table = m.group(1).lower()
    if table not in OWNED_TABLES:
        return sql, params
    cols = [c.strip() for c in m.group(2).split(",")]
    values = m.group(3)
    if "owner_id" in [c.lower() for c in cols]:
        # 已经显式给了 owner_id（如 auth 写全局设置）→ 不覆盖，也不改 params
        return sql, params
    tail = sql[m.end():]
    if tail.lstrip().startswith(","):
        raise ValueError("owner 作用域下不支持多行 VALUES 的 INSERT")
    if "?" in _strip_literals(tail):
        # ON CONFLICT ... DO UPDATE SET 里如果还有占位符，owner 参数的位置就不确定了
        raise ValueError("owner 作用域下不支持 VALUES 之后还有占位符的 INSERT")
    new_cols = ", ".join(cols + ["owner_id"])
    new_sql = f"INSERT INTO {m.group(1)} ({new_cols}) VALUES ({values.strip()}, ?)" + tail
    return new_sql, tuple(params) + (owner,)
