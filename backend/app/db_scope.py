"""P11 SQL owner 重写：给业务 SQL 自动加 owner_id 条件。

设计取舍：
- single 模式完全绕过本模块（原样 SQL），保证零回归。
- multi 模式下只重写能可靠识别的语句；识别不了就抛 ValueError（fail-closed，
  宁可让某个接口报错，也不能让它跨 owner 读到别人的数据）。
- 表别名、JOIN 都支持：在 FROM/JOIN 后面出现的业务表，给它的可见范围加
  「alias.owner_id = ?」。INSERT 自动补 owner_id 列，UPDATE/DELETE 加 WHERE 条件。
- 注入写成 `WHERE (<owner 条件>) AND (<原条件>)`，两边各自括起来：原条件里的顶层 OR
  不能绕过 owner 过滤（不括的话 `owner AND a OR b` 的 b 分支完全不看 owner）。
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


def _strip_literals(sql: str, keep_literals: bool = False) -> str:
    """把字符串字面量与注释替换成等长空格，保留列名/表名和位置索引。

    只处理单引号字符串与 SQL 注释；双引号、反引号、方括号按标识符处理，这样
    `\"accounts\"` / `[accounts]` 这种无法识别的写法仍能被 fail-closed 检查发现。
    keep_literals=True 时字面量原样保留、只抹注释：用来找一段 SQL 真正的结尾
    （条件末尾的 `'active'` 是代码，不能当空白切掉）。
    """
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            j = i + 1
            while j < n:
                if sql[j] == "'" and not (j + 1 < n and sql[j + 1] == "'"):
                    j += 1
                    break
                j += 2 if sql[j] == "'" else 1          # '' 是字面量里的一个单引号
            out.append(sql[i:j] if keep_literals else " " * (j - i))
            i = j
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


_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[(),.=]|\S")
# 子句关键字：只有出现在这些子句里的标识符才可能是列名（表名在 FROM/JOIN/INTO/UPDATE 处识别）
_CLAUSE_KEYWORDS = {
    "select": "SELECT", "from": "FROM", "join": "FROM", "into": "INTO", "set": "SET",
    "values": "VALUES", "where": "WHERE", "on": "ON", "group": "GROUP", "order": "ORDER",
    "having": "HAVING", "limit": "LIMIT", "offset": "LIMIT", "returning": "RETURNING",
    "conflict": "CONFLICT", "union": "UNSUPPORTED", "except": "UNSUPPORTED", "intersect": "UNSUPPORTED",
}
_COLUMN_CLAUSES = {"SELECT", "SET", "WHERE", "ON", "GROUP", "ORDER", "HAVING", "RETURNING"}


def _table_refs(sql: str) -> list[tuple[str, str, int, int]]:
    """FROM/JOIN 后面识别到的受管辖表：[(表名, 实际引用名, 表名起止位置)]。

    在 _strip_literals 后的等长掩码文本上匹配，字符串字面量里的 "FROM accounts" 不会被误认成表。
    """
    text = _strip_literals(sql)
    out: list[tuple[str, str, int, int]] = []
    for m in _TABLE_REF.finditer(text):
        table = m.group(2).lower()
        alias = (m.group(3) or table).lower()
        if alias in _ALIAS_STOP:
            alias = table
        out.append((table, alias, m.start(2), m.end(2)))
    return out


def _table_alias(sql: str) -> dict[str, str]:
    """表名 → SQL 里实际用的名字（别名优先）。同一张表出现多次直接拒绝。"""
    found: dict[str, str] = {}
    for table, alias, _start, _end in _table_refs(sql):
        if table in found:
            raise ValueError(f"owner 作用域下同一张表不能出现多次：{table}")
        found[table] = alias
    return found


def _unrecognized(sql: str, tables: dict[str, str]) -> str | None:
    """检查 SQL 里是否有没被表位置识别到的受管辖表引用。

    表名和列名可能同名（gateway_model_rules 的 accounts 列 vs accounts 表），所以不能全文扫单词：
    - 表位置（_HEAD 目标表、FROM/JOIN 捕获的表名）命中即放行；
    - 引号 / 方括号 / 反引号包起来的表名、schema 限定（main.accounts）一律拒绝；
    - 非表位置只有「列上下文」放行（列名在 SELECT/SET/WHERE/ON/GROUP/ORDER/HAVING/RETURNING、
      INSERT 列清单、ON CONFLICT 列清单、或「已识别表/别名.列名」）；
    - 其余上下文（逗号连接、未知位置）一律 fail-closed。
    """
    text = _strip_literals(sql)
    lower = text.lower()
    aliases = set(tables) | set(tables.values())
    spans: list[tuple[int, int]] = []
    head = _HEAD.match(text)
    if head:
        spans.append((head.start(1), head.end(1)))
    for _table, _alias, start, end in _table_refs(sql):
        spans.append((start, end))

    # 引号 / 方括号 / 反引号包起来的受管辖表名无法安全重写，一律拒绝
    for name in OWNED_TABLES:
        if re.search(rf'["`\[]\s*{re.escape(name)}\s*["`\]]', lower):
            return name

    tokens = [(m.group(0).lower(), m.start(), m.end()) for m in _WORD.finditer(lower)]
    clause = "HEAD"
    clause_depth: dict[str, int] = {}
    depth = 0
    for index, (word, start, end) in enumerate(tokens):
        if word == "(":
            depth += 1
            continue
        if word == ")":
            depth = max(depth - 1, 0)
            continue
        if word in _CLAUSE_KEYWORDS:
            clause = _CLAUSE_KEYWORDS[word]
            if clause in ("INTO", "CONFLICT"):
                clause_depth[clause] = depth
            continue
        if word not in OWNED_TABLES:
            continue
        if any(s <= start and end <= e for s, e in spans):
            continue                                       # 已识别的表位置
        if index > 0 and tokens[index - 1][0] == ".":
            prefix = tokens[index - 2][0] if index > 1 else ""
            if prefix in aliases:
                continue                                   # 别名.列名
            return word                                    # schema.表 或未知限定
        if index + 1 < len(tokens) and tokens[index + 1][0] == ".":
            if word in aliases:
                continue                                   # 表名.列名
            return word
        if clause in _COLUMN_CLAUSES:
            continue
        if clause in ("INTO", "CONFLICT") and depth > clause_depth.get(clause, 0):
            continue                                       # INSERT / ON CONFLICT 的列清单
        return word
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
        name = _unrecognized(stripped, {})
        if name:
            raise ValueError(f"owner 作用域下无法识别的业务表引用：{name}")
        return sql, params  # 没有业务表（如 SELECT 1、认证表查询），原样
    name = _unrecognized(stripped, tables)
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


# WHERE 之后可能接的子句：原条件到它们为止
_AFTER_WHERE = ("GROUP\\s+BY", "HAVING", "ORDER\\s+BY", "LIMIT", "OFFSET", "WINDOW", "RETURNING")


def _wrap_where(sql: str, where: tuple[int, int], clause: str) -> str:
    """在 WHERE 后注入 owner 条件：`WHERE (<owner 条件>) AND (<原条件>)`。

    原条件必须整段括起来。AND 比 OR 优先，`WHERE owner AND a OR b` 里的 b 分支根本不看 owner：
    /api/search 的任务、通知两组查询（多处 LIKE ... OR ...）就这样把别人的行搜了出来。
    原条件的结尾在「只抹注释、保留字面量」的文本上找（GROUP BY / ORDER BY / LIMIT … 之前），
    条件末尾跟着的注释留在括号外面，右括号不会被 `-- 备注` 吃掉。
    """
    code = _strip_literals(sql, keep_literals=True)
    blanked = _strip_literals(sql)
    end = len(code.rstrip())
    for pattern in _AFTER_WHERE:
        m = re.search(rf"(?<!\.)\b{pattern}\b", blanked[where[1]:end], re.I)
        if m:
            end = len(code[:where[1] + m.start()].rstrip())
    tail = sql[end:]
    return (sql[:where[1]] + f" ({clause}) AND ({sql[where[1]:end].strip()})"
            + (" " + tail.lstrip() if tail.strip() else tail))


def _rewrite_select(sql: str, tables: dict[str, str], owner: int, params: tuple):
    outer = bool(_OUTER_JOIN.search(sql))
    conds = [_condition(alias, outer) for alias in tables.values()]
    clause = " AND ".join(conds)
    where = _find_word(sql, "WHERE")
    if where:
        sql = _wrap_where(sql, where, clause)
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
        sql = _wrap_where(sql, where, clause)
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
        sql = _wrap_where(sql, where, clause)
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
