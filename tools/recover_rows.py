"""从被误清空（DELETE 全部行）的 SQLite 库里抢救出仍留在空闲页里的记录。

背景：`db.reset_data()` 是测试专用函数，如果某个脚本把它跑在真实数据目录上，
所有表的行都会被删掉；SQLite 默认不擦除旧内容，旧记录还留在页里，只是从
空闲列表看已经"无人认领"。这个工具扫描整库的叶子页，按表结构的列数和类型
特征把能解出来的记录还原回一个新库，凭据能不能用由 `.secret.key` 解密验证。

用法（只在数据目录的副本上跑，跑之前先关掉服务）：

    python -m tools.recover_rows --src data/aicontrol.db.corrupt --dst data/recovered.db
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import struct
from dataclasses import dataclass

PAGE = 4096
MAX_COLS = 400


def varint(buf: bytes, i: int) -> tuple[int, int]:
    v = 0
    for k in range(8):
        x = buf[i + k]
        v = (v << 7) | (x & 0x7F)
        if not x & 0x80:
            return v, i + k + 1
    return (v << 8) | buf[i + 8], i + 9


def _nbytes(st: int) -> int:
    if st in (0, 8, 9):
        return 0
    if st in (1, 2, 3, 4):
        return st
    if st == 5:
        return 6
    if st in (6, 7):
        return 8
    if st >= 12:
        return (st - 12) // 2
    return -1  # 10/11 是内部保留类型，出现即视为误判


def _local_size(plen: int) -> int:
    max_local = PAGE - 35
    min_local = ((PAGE - 12) * 32 // 255) - 23
    if plen <= max_local:
        return plen
    k = min_local + ((plen - min_local) % (PAGE - 4))
    return k if k <= max_local else min_local


@dataclass
class Cell:
    page: int
    off: int
    rowid: int
    types: tuple[int, ...]
    vals: list

    def __len__(self) -> int:
        return len(self.vals)


def decode_cell(raw: bytes, page_no: int, off: int) -> Cell | None:
    page = raw[(page_no - 1) * PAGE: page_no * PAGE]
    if page[0] != 0x0D:  # 只认表叶子页
        return None
    try:
        plen, q = varint(page, off)
        if not 2 <= plen <= 4 * PAGE * 64:
            return None
        rowid, q2 = varint(page, q)
        if not 0 < rowid < 100000:
            return None
        local = _local_size(plen)
        if q2 + local > PAGE:
            return None
        data = page[q2:q2 + local]
        rest = plen - local
        if rest:
            nxt = int.from_bytes(page[q2 + local:q2 + local + 4], "big")
            while rest > 0 and nxt:
                ovf = raw[(nxt - 1) * PAGE: nxt * PAGE]
                take = min(rest, PAGE - 4)
                data += ovf[4:4 + take]
                rest -= take
                nxt = int.from_bytes(ovf[0:4], "big")
        if len(data) != plen:
            return None
        hsize, hp = varint(data, 0)
        if not 2 <= hsize <= len(data) or hsize > MAX_COLS:
            return None
        types: list[int] = []
        j = hp
        while j < hsize:
            st, j = varint(data, j)
            if _nbytes(st) < 0:
                return None
            types.append(st)
        if j != hsize or sum(_nbytes(t) for t in types) != plen - hsize:
            return None
        vals = []
        pos = hsize
        for st in types:
            n = _nbytes(st)
            chunk = data[pos:pos + n]
            pos += n
            if st == 0:
                vals.append(None)
            elif st in (1, 2, 3, 4, 6):
                vals.append(int.from_bytes(chunk, "big", signed=True))
            elif st == 7:
                vals.append(struct.unpack(">d", chunk)[0])
            elif st == 8:
                vals.append(0)
            elif st == 9:
                vals.append(1)
            elif st >= 12 and st % 2 == 0:
                vals.append(bytes(chunk))
            else:
                try:
                    vals.append(bytes(chunk).decode("utf-8"))
                except UnicodeDecodeError:
                    return None
        return Cell(page_no, off, rowid, tuple(types), vals)
    except (IndexError, ValueError, struct.error):
        return None


def scan(raw: bytes) -> list[Cell]:
    cells: list[Cell] = []
    for page_no in range(2, len(raw) // PAGE + 1):
        page = raw[(page_no - 1) * PAGE: page_no * PAGE]
        if page[0] != 0x0D:
            continue
        for off in range(8, PAGE - 2):
            if page[off] == 0:
                continue
            cell = decode_cell(raw, page_no, off)
            # 偏移错一位也能"解"出短记录，用列数和内容合理性挡掉大部分噪声
            if cell and len(cell.vals) >= 4:
                cells.append(cell)
    return cells


def _best(cells: list[Cell], keep) -> dict[int, Cell]:
    """同一 rowid 可能有多份残留，取字段最完整的那份。"""
    out: dict[int, Cell] = {}
    for c in cells:
        if not keep(c):
            continue
        cur = out.get(c.rowid)
        if cur is None or _score(c) > _score(cur):
            out[c.rowid] = c
    return out


def _score(c: Cell) -> int:
    # 字段越完整越可信；同样完整时，取偏移靠前（记录真正起点）的那份
    filled = sum(1 for v in c.vals if v not in (None, "", b""))
    return filled * 100000 - c.off // 4


def _text(v) -> str:
    return v if isinstance(v, str) else ""


def recover(src: str, dst: str) -> dict[str, int]:
    raw = open(src, "rb").read()
    cells = scan(raw)
    con = sqlite3.connect(dst)
    con.row_factory = sqlite3.Row
    out: dict[str, int] = {}

    def cols(table: str) -> list[str]:
        return [r[1] for r in con.execute(f"PRAGMA table_info({table})")]

    def insert(table: str, rows: dict[int, Cell], map_row) -> int:
        names = cols(table)
        n = 0
        for rid, c in sorted(rows.items()):
            rec = map_row(c, names)
            if rec is None:
                continue
            keys = [k for k in rec if k in names]
            sql = (f"INSERT OR REPLACE INTO {table} ({','.join(keys)}) "
                   f"VALUES ({','.join('?' for _ in keys)})")
            con.execute(sql, [rec[k] for k in keys])
            n += 1
        out[table] = n
        return n

    # accounts：9 列、平台字段是已知平台名
    platforms = {"trae", "workbuddy", "qoder", "badazi", "doubao", "minimax", "zhipu", "lobster", "custom"}
    insert("accounts", _best(cells, lambda c: len(c.vals) == 9 and _text(c.vals[1]) in platforms
                             and _text(c.vals[3]) in ("active", "expired", "disabled")),
           lambda c, names: {"id": c.rowid, **dict(zip(names[1:], c.vals[1:]))})

    # tasks：11（老）/12 列，name+cron+adapter_actions(JSON)
    insert("tasks", _best(cells, lambda c: len(c.vals) in (11, 12) and isinstance(c.vals[1], str)
                          and isinstance(c.vals[2], str) and _text(c.vals[4]).startswith("[")),
           lambda c, names: {"id": c.rowid, **dict(zip(names[1:], c.vals[1:]))})

    # task_runs 的物理列顺序随版本不同（老库 log 在前；新库 kind/step 被补在中间）。
    # 按内容对齐而不是按位置：
    #   [-, task_id, status, log|kind, started_at|step, finished_at|log, kind|finished_at,
    #    step|results_json, results_json|retry_at, retry_at|owner_id]
    def _task_run(c, names):
        v = c.vals
        rec = {"id": c.rowid, "task_id": v[1], "status": v[2]}
        rest = v[3:]
        # log 是长文本（换行/中文），started/finished 是时间串，kind 是 schedule/manual/retry，step 是小整数
        logs = [x for x in rest if isinstance(x, str) and "\n" in x]
        if not logs:
            return None
        rec["log"] = logs[0]
        times = [x for x in rest if isinstance(x, str) and len(x) >= 19 and x[:2] == "20"]
        rec["started_at"] = times[0] if times else None
        rec["finished_at"] = times[1] if len(times) > 1 else None
        kinds = [x for x in rest if isinstance(x, str) and x in ("schedule", "manual", "retry", "adhoc")]
        rec["kind"] = kinds[0] if kinds else "schedule"
        jsons = [x for x in rest if isinstance(x, str) and x.startswith("[{\"") or (isinstance(x, str) and x == "[]")]
        rec["results_json"] = jsons[0] if jsons else "[]"
        rec["step"] = 0
        rec["retry_at"] = None
        rec["owner_id"] = 0
        return rec

    insert("task_runs", _best(cells, lambda c: len(c.vals) in (10, 11) and isinstance(c.vals[1], int)
                              and _text(c.vals[2]) in ("running", "success", "partial", "failed", "error")
                              and any(isinstance(x, str) and "\n" in x for x in c.vals[3:])),
           _task_run)

    # checkin_records：13（老库）/14（带 owner_id）列，第 3 列是日期
    insert("checkin_records", _best(cells, lambda c: len(c.vals) in (13, 14)
                                    and isinstance(c.vals[1], int) and _text(c.vals[2])[:2] == "20"),
           lambda c, names: {"id": c.rowid, **dict(zip(names[1:], c.vals[1:]))})

    # point_ledgers：8/9 列，ref_id 形如 signin:...
    insert("point_ledgers", _best(cells, lambda c: len(c.vals) in (8, 9)
                                  and isinstance(c.vals[1], int) and _text(c.vals[6]).count(":") >= 2),
           lambda c, names: {"id": c.rowid, **dict(zip(names[1:], c.vals[1:]))})

    # point_expiries：6（老）/8/9 列
    insert("point_expiries", _best(cells, lambda c: len(c.vals) in (6, 8, 9) and isinstance(c.vals[1], int)
                                   and isinstance(c.vals[2], int) and _text(c.vals[3])[:2] == "20"),
           lambda c, names: {"id": c.rowid, **dict(zip(names[1:], c.vals[1:]))})

    # lotteries：7/8 列，prizes 是 JSON 数组
    insert("lotteries", _best(cells, lambda c: len(c.vals) in (7, 8) and _text(c.vals[1]) in platforms
                              and _text(c.vals[5]).startswith("[")),
           lambda c, names: {"id": c.rowid, **dict(zip(names[1:], c.vals[1:]))})

    # notifications：8（老）/10/11 列，channel 是已知值或 none
    known_ch = {"none", "email", "feishu", "webhook", "bark", "telegram", "wecom", "serverchan"}
    insert("notifications", _best(cells, lambda c: len(c.vals) in (8, 10, 11)
                                  and _text(c.vals[1]) in known_ch),
           lambda c, names: {"id": c.rowid, **dict(zip(names[1:], c.vals[1:]))})

    # gateway_keys：10/11 列，key_hash 是 64 位十六进制
    insert("gateway_keys", _best(cells, lambda c: len(c.vals) in (10, 11)
                                 and isinstance(c.vals[3], str) and len(c.vals[3]) == 64
                                 and all(ch in "0123456789abcdef" for ch in c.vals[3])),
           lambda c, names: {"id": c.rowid, **dict(zip(names[1:], c.vals[1:]))})

    # gateway_usage：17/18 列，status 是 ok/failed
    insert("gateway_usage", _best(cells, lambda c: len(c.vals) in (17, 18)
                                  and _text(c.vals[8]) in ("ok", "failed")),
           lambda c, names: {"id": c.rowid, **dict(zip(names[1:], c.vals[1:]))})

    # balance_snapshots：7 列，day + balance
    insert("balance_snapshots", _best(cells, lambda c: len(c.vals) == 7 and isinstance(c.vals[1], int)
                                      and _text(c.vals[2])[:2] == "20"),
           lambda c, names: {"id": c.rowid, **dict(zip(names[1:], c.vals[1:]))})

    # settings：(owner_id, key, value, updated_at)。同一 key 只保留 updated_at 最新的一份，
    # 因为页上同时留着历史值的残留（例如网关开关从 false 改成 true）。
    settings = _best(cells, lambda c: len(c.vals) == 4 and isinstance(c.vals[0], int)
                     and isinstance(c.vals[1], str) and isinstance(c.vals[2], str))
    latest: dict[str, Cell] = {}
    for c in settings.values():
        key, _owner, _value, updated = c.vals[1], c.vals[0], c.vals[2], c.vals[3]
        cur = latest.get(key)
        if cur is None or str(updated or "") >= str(cur.vals[3] or ""):
            latest[key] = c
    def _setting(c, names):
        v = c.vals  # (owner_id, key, value, updated_at) — 按角色映射，不依赖列顺序
        updated = v[3] if isinstance(v[3], str) and v[3][:2] == "20" and len(v[3]) < 40 else ""
        return {"owner_id": v[0], "key": v[1], "value": v[2], "updated_at": updated}
    insert("settings", {c.rowid: c for c in latest.values()}, _setting)

    # 自增序号推到已恢复的最大 id，避免后续插入撞号
    for table in out:
        if table == "settings":
            continue
        seq = con.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table}").fetchone()[0]
        if seq:
            con.execute("INSERT OR REPLACE INTO sqlite_sequence(name, seq) VALUES (?, ?)", (table, seq))
    con.commit()
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="从误清空的 SQLite 库里恢复残留记录")
    ap.add_argument("--src", required=True, help="损坏/被清空的库（副本）")
    ap.add_argument("--dst", required=True, help="恢复目标库（需先 init_db 建好表）")
    args = ap.parse_args()
    if os.path.abspath(args.src) == os.path.abspath(args.dst):
        raise SystemExit("--src 和 --dst 不能是同一个文件")
    print(recover(args.src, args.dst))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
