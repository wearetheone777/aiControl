#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FEATURE-BACKLOG 中英双语 F 编号与条目一致性只读自检（不修改任何文件）。

背景：`docs/FEATURE-BACKLOG.en.md` 是 `docs/FEATURE-BACKLOG.md` 的英文镜像。
中文版新增条目后，英文版可能只漏了「条目本身」而不只是编号；
`scripts/check_feature_ids.py` 只核中文版的编号唯一性与引用，查不出这种镜像缺口
（2026-12-28 实测：英文版缺 F207 与 F208–F213 共 7 条，编号集合看起来仍在）。

检查项（全部只读）：
  ① 编号集合：默认窗口 206-238 内，英文版编号集合必须与中文版完全相等
     （缺的 / 多的逐条列出）。窗口外的 F2xx 差异只作 HINT 提示、不计失败，
     避免把历史遗留缺口误算成本次改动的回归。
  ② 无重复：两份文件里的行首编号都不得重复。
  ③ 条目非空：英文版窗口内每行的「功能」列不得为空或占位，状态 / 来源 / 说明列
     都必须有内容，且整行长度不低于阈值（防止只登记编号、正文留空）。
  ④ 编号升序：英文版 F2xx 行按文件顺序必须严格升序（不跳号、不回调）。
  ⑤ 对照表：`--table` 时逐条打印「编号 → 中文标题 → 英文标题」。

用法：
  python scripts/check_feature_ids_en.py [--root PATH] [--window 206-238] [--table]

退出码：0 全部通过；1 发现不一致；2 用法 / 环境错误（找不到文件）。
"""
import argparse
import re
import sys
from pathlib import Path

ROW_RE = re.compile(r"^\|\s*(F\d{3})\s*\|")
TITLE_SPLIT_RE = re.compile(r"[：:。]")

# 列顺序：| # | 功能 / Feature | 状态 / Status | 来源 / Source | 优先级 | 工作量 | 说明 / 验收 |
COL_ID, COL_FEATURE, COL_STATUS, COL_SOURCE = 0, 1, 2, 3
COL_PRIORITY, COL_EFFORT, COL_NOTES = 4, 5, 6
COL_COUNT = 7
MIN_FEATURE_CHARS = 20
MIN_ROW_CHARS = 120
PLACEHOLDERS = {"", "-", "--", "tbd", "todo", "n/a", "na", "待补", "待填", "占位", "...", "…"}


def setup_stdout():
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def find_root(arg):
    if arg:
        return Path(arg).resolve()
    return Path(__file__).resolve().parent.parent


def parse_rows(path):
    """返回 [{id, line, cells, raw}]，只收行首是 `| Fxxx |` 的登记行。"""
    rows = []
    text = path.read_text(encoding="utf-8")
    for i, line in enumerate(text.splitlines(), 1):
        m = ROW_RE.match(line)
        if not m:
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        rows.append({"id": m.group(1), "line": i, "cells": cells, "raw": line})
    return rows


def parse_window(s):
    a, _, b = s.partition("-")
    lo, hi = int(a), int(b or a)
    if lo > hi:
        lo, hi = hi, lo
    return lo, hi


def in_window(rid, lo, hi):
    return lo <= int(rid[1:]) <= hi


def is_placeholder(cell):
    return cell.strip().lower() in PLACEHOLDERS


def short_title(cell, width):
    """取标题式短语：截止到第一个冒号 / 句号，超长截断。"""
    head = TITLE_SPLIT_RE.split(cell, 1)[0].strip()
    head = head or cell.strip()
    if width > 0 and len(head) > width:
        head = head[:width] + "…"
    return head


def check_duplicates(name, rows, failures):
    seen, dup = set(), []
    for r in rows:
        if r["id"] in seen:
            dup.append(r["id"])
        seen.add(r["id"])
    for rid in sorted(set(dup)):
        lines = [str(r["line"]) for r in rows if r["id"] == rid]
        failures.append("%s: 编号 %s 重复登记（行 %s）" % (name, rid, ", ".join(lines)))
    return len(seen)


def check_set_parity(cn_rows, en_rows, lo, hi, failures, hints):
    cn = {r["id"] for r in cn_rows if in_window(r["id"], lo, hi)}
    en = {r["id"] for r in en_rows if in_window(r["id"], lo, hi)}
    missing = sorted(cn - en)
    extra = sorted(en - cn)
    if missing:
        failures.append(
            "英文版缺编号 %d 个：%s" % (len(missing), ", ".join(missing)))
    if extra:
        failures.append(
            "英文版多出编号 %d 个：%s" % (len(extra), ", ".join(extra)))
    # 窗口外的 F2xx 差异只提示，不计失败（历史遗留，另行排期）
    def f2xx(rows):
        return {r["id"] for r in rows if r["id"].startswith("F2")}

    win = {r["id"] for r in cn_rows if in_window(r["id"], lo, hi)}
    out_cn = f2xx(cn_rows) - win
    out_en = f2xx(en_rows) - {r["id"] for r in en_rows if in_window(r["id"], lo, hi)}
    if out_cn - out_en:
        hints.append(
            "窗口外 F2xx 英文版缺失（不计失败）：%s" % ", ".join(sorted(out_cn - out_en)))
    if out_en - out_cn:
        hints.append(
            "窗口外 F2xx 英文版多出（不计失败）：%s" % ", ".join(sorted(out_en - out_cn)))
    return cn, en


def check_entries(en_rows, lo, hi, failures):
    checked = 0
    for r in en_rows:
        if not in_window(r["id"], lo, hi):
            continue
        checked += 1
        cells = r["cells"]
        if len(cells) != COL_COUNT:
            failures.append(
                "英文版 %s（行 %d）列数为 %d，应为 %d 列（表格结构被破坏）"
                % (r["id"], r["line"], len(cells), COL_COUNT))
            continue
        feature = cells[COL_FEATURE]
        if is_placeholder(feature) or len(feature) < MIN_FEATURE_CHARS:
            failures.append(
                "英文版 %s（行 %d）功能列为空或过短（%d 字符 < %d）"
                % (r["id"], r["line"], len(feature), MIN_FEATURE_CHARS))
        for idx, col_name in (
            (COL_STATUS, "状态"), (COL_SOURCE, "来源"), (COL_NOTES, "说明"),
        ):
            if is_placeholder(cells[idx]):
                failures.append(
                    "英文版 %s（行 %d）%s列为空或占位" % (r["id"], r["line"], col_name))
        if len(r["raw"]) < MIN_ROW_CHARS:
            failures.append(
                "英文版 %s（行 %d）整行只有 %d 字符 < %d，疑似占位"
                % (r["id"], r["line"], len(r["raw"]), MIN_ROW_CHARS))
    return checked


def check_ascending(en_rows, failures):
    f2 = [r for r in en_rows if r["id"].startswith("F2")]
    nums = [int(r["id"][1:]) for r in f2]
    for prev, cur in zip(f2, f2[1:]):
        if int(prev["id"][1:]) >= int(cur["id"][1:]):
            failures.append(
                "英文版编号未按升序排列：%s（行 %d）之后出现 %s（行 %d）"
                % (prev["id"], prev["line"], cur["id"], cur["line"]))
    gaps = []
    for a, b in zip(nums, nums[1:]):
        if b != a + 1:
            gaps.append("F%03d→F%03d" % (a, b))
    return gaps


def print_table(cn_rows, en_rows, lo, hi, width):
    cn = {r["id"]: r for r in cn_rows}
    en = {r["id"]: r for r in en_rows}
    ids = sorted({i for i in list(cn) + list(en) if in_window(i, lo, hi)})
    print("\n编号 → 中文标题 → 英文标题（窗口 F%03d–F%03d）" % (lo, hi))
    for rid in ids:
        c = short_title(cn[rid]["cells"][COL_FEATURE], width) if rid in cn and len(cn[rid]["cells"]) > 1 else "<缺失>"
        e = short_title(en[rid]["cells"][COL_FEATURE], width) if rid in en and len(en[rid]["cells"]) > 1 else "<缺失>"
        print("  %s | %s | %s" % (rid, c, e))


def main():
    setup_stdout()
    ap = argparse.ArgumentParser(description="FEATURE-BACKLOG 中英双语 F 编号一致性只读自检")
    ap.add_argument("--root", default=None, help="仓库根目录（默认脚本所在仓库）")
    ap.add_argument("--window", default="206-238",
                    help="必须严格对齐的编号区间，默认 206-238")
    ap.add_argument("--table", action="store_true", help="打印「编号 → 中文标题 → 英文标题」对照表")
    ap.add_argument("--title-width", type=int, default=58, dest="title_width",
                    help="对照表标题截断宽度（0 = 不截断），默认 58")
    args = ap.parse_args()

    root = find_root(args.root)
    cn_path = root / "docs" / "FEATURE-BACKLOG.md"
    en_path = root / "docs" / "FEATURE-BACKLOG.en.md"
    for p in (cn_path, en_path):
        if not p.exists():
            print("[ERROR] 找不到 %s（root=%s）" % (p, root))
            return 2
    try:
        lo, hi = parse_window(args.window)
    except ValueError:
        print("[ERROR] --window 需要形如 206-238")
        return 2

    cn_rows = parse_rows(cn_path)
    en_rows = parse_rows(en_path)
    failures, hints = [], []

    n_cn = check_duplicates("中文版", cn_rows, failures)
    n_en = check_duplicates("英文版", en_rows, failures)
    cn_ids, en_ids = check_set_parity(cn_rows, en_rows, lo, hi, failures, hints)
    checked = check_entries(en_rows, lo, hi, failures)
    gaps = check_ascending(en_rows, failures)

    print("== FEATURE-BACKLOG 中英一致性自检 ==")
    print("中文版：%s（登记行 %d，唯一编号 %d）" % (cn_path.name, len(cn_rows), n_cn))
    print("英文版：%s（登记行 %d，唯一编号 %d）" % (en_path.name, len(en_rows), n_en))
    print(
        "① 编号集合：窗口 F%03d–F%03d 中文 %d 个 / 英文 %d 个 → %s"
        % (lo, hi, len(cn_ids), len(en_ids), "相等" if cn_ids == en_ids else "不等"))
    print("② 无重复：%s" % ("通过" if not any("重复登记" in f for f in failures) else "失败"))
    print("③ 条目非空：窗口内 %d 条英文行已检查 → %s" % (checked, "通过" if not any(
        ("为空" in f or "过短" in f or "列数为" in f or "疑似占位" in f) for f in failures) else "失败"))
    print("④ 编号升序：%s%s" % ("通过" if not any("未按升序" in f for f in failures) else "失败",
                            "（跳号：%s）" % ", ".join(gaps) if gaps else "（F2xx 连续无跳号）"))

    if hints:
        print("\n[HINT]")
        for h in hints:
            print("  - " + h)
    if failures:
        print("\n[FAIL]")
        for f in failures:
            print("  - " + f)
    if args.table:
        print_table(cn_rows, en_rows, lo, hi, args.title_width)

    print("\n结果：%s" % ("通过（无冲突）" if not failures else "发现 %d 处不一致" % len(failures)))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
