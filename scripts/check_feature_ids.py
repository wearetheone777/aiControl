#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FEATURE-BACKLOG F 编号一致性只读自检（不修改任何文件）。

背景：2026-12-25 多批并行开发导致 F 编号重叠。本脚本用于核对
  docs/FEATURE-BACKLOG.md 的登记表 与 docs/**/*.md 的引用 与 git log 提交信息 是否一致。

检查项：
  ① 同一 F 编号指向不同条目：
     - FEATURE-BACKLOG 登记表里编号重复（仅 --manage-from 及以上的编号视为本批致命冲突；
       更早的历史遗留重号只作为提示列出，交主控确认后另行整理）；
     - 文档里以标题式（“### Fxxx 标题”）声明同一编号、但标题不同（同号多义）。
  ② 登记在 FEATURE-BACKLOG 但除该表本身外、其它 docs 里查不到引用（仅对 --focus 区间，默认 158-167）。
  ③ 文档里引用了但 FEATURE-BACKLOG 未登记的编号；提交信息里引用了但未登记的编号。

git log：
  - 提交信息引用“未登记”编号 → 计入 ③ 冲突；
  - 其余出现的旧编号只作为“历史提示”列出（红线：不改写已有 git 历史，故不计冲突）。

用法：
  python scripts/check_feature_ids.py [--root PATH] [--focus 158-167]

退出码：0 无冲突；1 发现冲突；2 用法/环境错误。只读，不写任何文件。
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

F_RE = re.compile(r"\bF(\d{3})\b")
HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s*F(\d{3})\b[ \t：:]*([^\n]*)$")
ROW_RE = re.compile(r"^\|\s*(F\d{3})\s*\|")


def find_root(arg):
    if arg:
        return Path(arg).resolve()
    return Path(__file__).resolve().parent.parent


def load_registry(root):
    path = root / "docs" / "FEATURE-BACKLOG.md"
    text = path.read_text(encoding="utf-8")
    reg, order, dup = {}, [], []
    for line in text.splitlines():
        m = ROW_RE.match(line)
        if not m:
            continue
        num = m.group(1)
        parts = [p.strip() for p in line.strip().strip("|").split("|")]
        title = parts[1] if len(parts) > 1 else ""
        snippet = re.split(r"[：:。]", title, 1)[0][:40]
        if num in reg:
            dup.append(num)
        reg[num] = snippet
        order.append(num)
    return text, reg, dup


def scan_docs(root):
    docs = root / "docs"
    refs, headings = {}, []
    for p in sorted(docs.rglob("*.md")):
        rel = p.relative_to(root).as_posix()
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue
        for i, line in enumerate(lines, 1):
            for m in F_RE.finditer(line):
                refs.setdefault("F" + m.group(1), []).append((rel, i, line.strip()[:160]))
            hm = HEADING_RE.match(line)
            if hm:
                headings.append(("F" + hm.group(1), hm.group(2).strip()[:60], rel, i))
    return refs, headings


def scan_git(root):
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "log", "--format=%H%x1f%s%x1f%b%x1e"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
    except Exception as e:  # noqa: BLE001
        return None, str(e)
    if out.returncode != 0:
        return None, out.stderr.strip()
    entries = []
    for chunk in out.stdout.split("\x1e"):
        chunk = chunk.strip("\n")
        if not chunk:
            continue
        fields = chunk.split("\x1f")
        if len(fields) < 2:
            continue
        entries.append((fields[0], fields[1], fields[2] if len(fields) > 2 else ""))
    return entries, None


def parse_focus(s):
    a, _, b = s.partition("-")
    return int(a), int(b or a)


def main():
    ap = argparse.ArgumentParser(description="FEATURE-BACKLOG F 编号一致性只读自检（不修改任何文件）")
    ap.add_argument("--root", default=None, help="仓库根目录（默认脚本所在仓库）")
    ap.add_argument("--focus", default="158-167",
                    help="需要核对“已登记且文档有引用”的编号区间，默认 158-167（本批次新增）")
    ap.add_argument("--manage-from", type=int, default=140, dest="manage_from",
                    help="本批负责的唯一性下界；小于此值的历史遗留重号仅提示、不计冲突（默认 140）")
    args = ap.parse_args()

    root = find_root(args.root)
    backlog_path = root / "docs" / "FEATURE-BACKLOG.md"
    if not backlog_path.exists():
        print("[ERROR] 找不到 docs/FEATURE-BACKLOG.md，root=%s" % root)
        return 2

    _text, reg, dup = load_registry(root)
    refs, headings = scan_docs(root)
    git_entries, git_err = scan_git(root)
    registered = set(reg.keys())

    conflicts, advisories = [], []

    # ① 登记表内重复编号（本批负责区间内为致命冲突；更早历史遗留仅提示）
    for num in sorted(set(dup)):
        item = "%s 在 FEATURE-BACKLOG 中出现多次（同号指向不同条目）" % num
        if int(num[1:]) >= args.manage_from:
            conflicts.append(("①重复登记", item))
        else:
            advisories.append("历史遗留重号（< F%03d，非本批范围，建议主控确认后单独整理）：%s"
                              % (args.manage_from, item))

    # ① 同号多标题（标题式声明冲突）
    by_num = {}
    for num, title, rel, ln in headings:
        by_num.setdefault(num, []).append((title, rel, ln))
    for num, decls in sorted(by_num.items()):
        titles = {re.sub(r"\s+", "", t) for t, _, _ in decls if t}
        if len(titles) > 1:
            detail = "；".join("%s@%s:%d" % (t, rel_, ln_) for t, rel_, ln_ in decls)
            conflicts.append(("①同号多标题", "%s 被声明为不同条目：%s" % (num, detail)))

    # ③ 文档引用未登记编号
    for num in sorted(refs):
        if num not in registered:
            where = "；".join("%s:%d" % (r, l) for r, l, _ in refs[num][:5])
            conflicts.append(("③未登记引用", "%s 被引用但未在 FEATURE-BACKLOG 登记（%s）" % (num, where)))

    # ② focus 区间：登记了但除 backlog 外无引用
    lo, hi = parse_focus(args.focus)
    for n in range(lo, hi + 1):
        num = "F%03d" % n
        if num not in registered:
            continue
        non_backlog = [(r, l) for r, l, _ in refs.get(num, []) if r != "docs/FEATURE-BACKLOG.md"]
        if not non_backlog:
            conflicts.append(("②登记无引用", "%s 已登记但除 FEATURE-BACKLOG 外文档查不到引用" % num))

    # git log：③ 未登记引用计入冲突；其余仅提示
    git_ref_count = 0
    if git_entries is None:
        advisories.append("git log 不可用：%s" % git_err)
    else:
        for sha, subj, body in git_entries:
            for m in F_RE.finditer(subj + " " + body):
                git_ref_count += 1
                num = "F" + m.group(1)
                if num not in registered:
                    conflicts.append(("③提交引用未登记",
                                      "提交 %s「%s」引用未登记编号 %s" % (sha[:8], subj[:40], num)))
        if git_ref_count:
            advisories.append(
                "git 历史提交信息共出现 %d 处 F 编号（红线不改写历史，仅提示、不计冲突；"
                "本批已将重叠的适配器/端到端批次重排为 F158–F167，旧提交信息保留原标签）。" % git_ref_count)

    # ---- 输出 ----
    print("=" * 70)
    print("FEATURE-BACKLOG F 编号一致性只读自检（no files are modified）")
    print("仓库根：%s" % root)
    if registered:
        print("登记编号：%d 个（%s … %s）" % (len(registered), min(registered), max(registered)))
    print("docs/*.md 引用编号：%d 个；标题式声明：%d 处；管理区下界：F%03d" % (len(refs), len(headings), args.manage_from))
    print("-" * 70)
    if conflicts:
        print("\n发现 %d 处冲突：" % len(conflicts))
        for cat, detail in conflicts:
            print("  [%s] %s" % (cat, detail))
    else:
        print("\n[OK] 未发现冲突：同一编号均指向唯一条目；登记均有文档引用；引用均已登记。")
    if advisories:
        print("\n提示（不计冲突）：")
        for a in advisories:
            print("  - %s" % a)
    print("\n退出码：%d" % (1 if conflicts else 0))
    return 1 if conflicts else 0


if __name__ == "__main__":
    sys.exit(main())
