"""命令行入口：不开面板也能扫描本机登录态、导入账号、签到。和面板共用同一个数据库。

在 backend/ 目录下运行：
  python -m app.cli scan <platform>                                  列出本机可导入的登录态（不显示密钥）
  python -m app.cli import <platform> --source <来源> [--alias 名字]   导入成一个账号
  python -m app.cli login <平台> [--account <账号ID>] [--edition cn|intl] [--dry-run]
                                                                     设备授权重登：打印授权地址与设备码，
                                                                     你本人在浏览器里确认后写回账号（不代填凭据）
  python -m app.cli accounts                                         列出账号
  python -m app.cli probe <账号ID>                                   测试连接（只读，不签到）
  python -m app.cli probe --all [--json]                             全部启用中的账号只读探测 + 余额
  python -m app.cli checkin <账号ID>                                 给一个账号签到
  python -m app.cli checkin --all                                    给全部启用中的账号签到
  python -m app.cli doctor [--json]                                  运行环境自检（fail 时退出码非 0）
  python -m app.cli preflight-multi [--json]                         单模式 → 多用户切换预检（只读，不改库）
  python -m app.cli backfill-legacy [--step ...] [--apply] [--json]   存量 0 号行可选回填（默认 dry-run 只报数）
                                                                     退出码 0=完成 / 1=有该处理没处理的行 / 2=缺库 / 3=整批失败
  python -m app.cli assign-owner --account <id|别名|前缀> --owner <user_id> [--apply]
                                                                     把账号在全部归属表里的行一起改到目标用户名下
                                                                     （默认 dry-run 只报「会改哪些表的哪些行」）
  python -m app.cli expiring [--days N] [--json]                     列出即将过期的积分（默认全部，按到期日排序）
  python -m app.cli adopt <账号ID> [--file 文件] [--dir 目录 ...]     把外部工具（如 wb2api）里同一账号还有效的登录态导入账号库与快照
  python -m app.cli names [--platform doubao] [--json]               抓取并保存平台昵称（豆包走账号资料接口）
platform 取 trae / workbuddy / qoder / badazi。数据目录默认 backend/data，可用 AICTRL_DATA_DIR 改。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

from . import config, db, security
from .adapters import local, registry
from .services import checkin_service as cs, credential_service as creds, doctor

# ── 退出码：脚本可判（backfill-legacy 与 assign-owner 共用同一套口径）──────────────────────────
# 为什么要有它：这两个命令以前对「失败」与「没东西可做」都返回同一个码（backfill-legacy 甚至恒 0），
# 脚本没法据此重试或报警。码值与文案是对外契约，改之前先改 docs/MULTI-SWITCH-RUNBOOK.md 第 10 节。
# 设计见 docs/superpowers/specs/2026-12-26-cli-exit-and-count-design.md。
# 四处码值只有一份：db 里那份（审计 detail 记的 exit_code 也用它，两边不会漂移）。
# 这里保留 cli.EXIT_* 这组名字：既有脚本 / 测试按它取值，值不变。
EXIT_OK = db.EXIT_OK                    # 该做的都做了，或压根没有候选行
EXIT_SKIPPED = db.EXIT_SKIPPED          # 有「该处理却没处理」的行（账号仍无主 / 账号已删 / 处于 owner 作用域）
EXIT_MISSING_DB = db.EXIT_MISSING_DB    # 库文件不存在（不建空库）
EXIT_FAILED = db.EXIT_FAILED            # 至少一步整批失败（异常回滚，数据一行没动）
# assign-owner 专用：参数错 / 用法错（0/1/2/3 语义不变；backfill-legacy 不使用 4）
EXIT_INVALID_ARG = 4
_EXIT_TEXT = {
    EXIT_OK: "没有需要处理的行，或全部处理完成",
    EXIT_SKIPPED: "有该处理却没处理的行（账号仍无主 / 账号已删 / 处于 owner 作用域）",
    EXIT_MISSING_DB: "库文件不存在（没有建空库）",
    EXIT_FAILED: "有步骤整批失败（异常回滚，数据一行没动）",
    EXIT_INVALID_ARG: "参数错：命令参数不合法或账号/目标引用无法解析（先修正命令再重试）",
}
# --json 输出随附的退出码含义表（脚本自描述，不必翻 --help）
EXIT_CODES_MAP = {str(code): text for code, text in _EXIT_TEXT.items()}
# --help 与文档共用这一份文案：改这里就是改对外契约
EXIT_CODES_HELP = """退出码（脚本可判；backfill-legacy 用 0/1/2/3，assign-owner 另用 4 表示参数错）：
  0  没有需要处理的行，或全部处理完成
  1  有该处理却没处理的行：账号仍无主 / 账号已删 / 处于 owner 作用域（部分成功也算 1，脚本应重跑或先修归属）
  2  库文件不存在（不会顺手建空库；用 AICTRL_DATA_DIR 指向正确的数据目录）
  3  有步骤整批失败（异常回滚，数据一行没动）：--json 里 skipped="failed" 并带 error
  4  assign-owner 参数错：--owner 非整数或 <=0 / 缺必需参数 / 未知参数 / --account 为空 /
     账号引用不存在或前缀歧义 / 目标用户 ID 不存在（先修正命令；审计里逐账号 detail.exit_code 仍为 0-3）
设计：docs/superpowers/specs/2026-12-26-cli-exit-and-count-design.md
用法手册：docs/MULTI-SWITCH-RUNBOOK.md 第 10 节"""


def emit(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def cmd_scan(args) -> int:
    items = local.scan(args.platform)
    if not items:
        print(f"没有在本机找到 {registry.platform_name(args.platform)} 的登录态：请确认已安装客户端并登录过。")
        return 1
    for item in items:
        state = "可导入" if item["ready"] else f"不可导入：{item['error']}"
        print(f"[{state}] {item['label']}  来源：{item['source']}" + (f"  提示：{item['note']}" if item["note"] else ""))
    return 0 if any(i["ready"] for i in items) else 1


def cmd_import(args) -> int:
    try:
        credential, _edition, label = local.credential_for(args.platform, args.source)
    except local.LocalImportError as e:
        print(f"导入失败：{e}")
        return 1
    new_id = db.insert("accounts", {
        "platform": args.platform, "alias": args.alias or label, "status": "active",
        **creds.credential_fields(credential, default_owner=creds.OWNER_EXTERNAL),
        "created_at": db.now()})
    overview = cs.account_overview(new_id)
    print(f"已导入账号 #{new_id}：{overview['alias']}（{overview['platform_name']}）")
    print(f"下一步：python -m app.cli probe {new_id}")
    return 0


#: MiniMax 重授权的根因（写进 CLI 引导文案）：客户端切了号，从客户端导入的凭据不再代表原账号
MINIMAX_ROOT_CAUSE = ("2026-12-27 21:59 MiniMax 客户端切到了 157 号，从客户端导入的凭据不再代表 150 号；"
                      "去客户端重新登录修不好这个账号，要用 aiControl 自己的设备授权（令牌与客户端无关，客户端再切号也不影响）。")


def _print_login_guide(platform: str, account_id=None, as_json: bool = False) -> None:
    """只读的引导：这一步要做什么、为什么、做完会发生什么。不发请求、不写库。"""
    meta = (registry.get_platform(platform) or {}).get("login") or {}
    row = db.one("SELECT id, alias, status FROM accounts WHERE id = ?", (account_id,)) if account_id else None
    guide = {"platform": platform, "platform_name": registry.platform_name(platform),
             "hint": str(meta.get("hint") or "浏览器登录"),
             "root_cause": MINIMAX_ROOT_CAUSE if platform == "minimax" else "",
             "account": ({"id": int(row["id"]), "alias": str(row["alias"] or ""), "status": str(row["status"] or "")}
                        if row is not None else None)}
    if as_json:
        emit(guide)
        return
    print(f"平台：{guide['platform_name']}")
    # 平台说明里已经带了根因（MiniMax 那段），根因单独一行说清，不整段重复
    print(f"入口：{guide['hint'].split('根因（')[0].strip()}")
    if guide["root_cause"]:
        print(f"根因：{guide['root_cause']}")
    if guide["account"]:
        print(f"目标账号：#{guide['account']['id']} {guide['account']['alias']}"
              f"（{guide['account']['status']}）")
    print("下一步：去掉 --dry-run 再跑一次；浏览器会打开授权页，设备码由你本人确认。")


def cmd_login(args) -> int:
    """设备授权重登：打印授权地址与设备码，等你本人在浏览器里确认，拿到凭据后写回账号。

    只做引导与状态展示：不代填密码 / 验证码，授权那一步由你本人在浏览器里完成。
    """
    from .logins import manager
    from .logins.base import LoginError, PENDING
    from .services import login_service

    meta = (registry.get_platform(args.platform) or {}).get("login") or {}
    if not meta:
        print(f"{registry.platform_name(args.platform)} 没有可用的登录入口")
        return 1
    account_id = args.account
    if account_id is not None:
        row = db.one("SELECT id, alias, status FROM accounts WHERE id = ?", (account_id,))
        if row is None:
            print(f"账号 #{account_id} 不存在")
            return 1
        if str(row["status"] or "") == "deleted":
            print(f"账号 #{account_id}（{row['alias']}）在回收站里，没有改动它：先恢复出来再重新授权")
            return 1
    if args.dry_run:
        _print_login_guide(args.platform, account_id, as_json=args.json)
        return 0
    options = {"edition": args.edition} if args.edition else {}
    try:
        flow = login_service.build_flow(args.platform, options, account_id, args.alias or "")
    except LoginError as e:
        print(f"起不来这个登录流程：{e}")
        return 1
    try:
        flow.start()
    except Exception as e:
        print(f"登录流程启动失败：{type(e).__name__}: {e}")
        return 1
    session_id = manager.register(flow)
    if not args.json:
        print(f"授权地址：{flow.url}")
        code = str(getattr(flow, "user_code", "") or "")
        if code:
            print(f"设备码：{code}")
        print("请在浏览器里打开上面的地址、确认这个设备码（这一步由你本人完成；"
              "aiControl 不代输密码或验证码）")
    deadline = time.time() + 900
    result: dict = {}
    while True:
        try:
            result = login_service.status(session_id)
        except Exception as e:
            print(f"写回账号失败：{type(e).__name__}: {e}")
            return 1
        if result.get("status") != PENDING:
            break
        if time.time() > deadline:
            manager.drop(session_id)
            print("等太久了，放弃这次登录（没有改动任何账号）：重新跑一次就行")
            return 1
        time.sleep(max(1.0, min(float(getattr(flow, "wait", 2) or 2), 5.0)))
    if result.get("status") != "ok":
        print(f"没拿到新凭据：{result.get('message') or '未知原因'}")
        return 1
    account = result.get("account") or {}
    probe = result.get("probe") or {}
    if args.json:
        emit({"ok": True, "account": account, "probe": probe})
    else:
        print(f"已写入账号 #{account.get('id')}：{account.get('alias')}")
        print("测试连接通过，登录态正常" if probe.get("ok")
              else f"测试连接没通过：{probe.get('message') or '未知原因'}")
    return 0 if probe.get("ok") else 1


def cmd_accounts(_args) -> int:
    rows = db.all("SELECT id, platform, alias, status FROM accounts ORDER BY id")
    if not rows:
        print("还没有账号。")
    for row in rows:
        real = "已实装" if row["platform"] in cs.REAL_ADAPTERS else registry.TIER_LABELS.get(
            (registry.get_platform(row["platform"]) or {}).get("tier"), "")
        print(f"#{row['id']:<4} {row['alias']:<20} {registry.platform_name(row['platform']):<14} "
              f"{row['status']:<8} {real}")
    return 0


def cmd_probe(args) -> int:
    if args.all:
        ids = [r["id"] for r in db.all("SELECT id FROM accounts WHERE status = 'active' ORDER BY id")]
        if not ids:
            print("没有启用中的账号。")
            return 1
    elif args.account_id is None:
        print("请指定账号 ID，或用 --all")
        return 2
    else:
        ids = [args.account_id]
    results = []
    for account_id in ids:
        try:
            result = creds.probe_account(account_id)
        except LookupError:
            result = {"ok": False, "result": "failed", "message": "账号不存在"}
        row = db.one("SELECT alias, platform FROM accounts WHERE id = ?", (account_id,))
        results.append({"account_id": account_id, "alias": row["alias"] if row else "",
                        "platform": row["platform"] if row else "", **result})
        if not args.all:
            emit(results[-1])
        else:
            state = "ok" if result.get("ok") else "fail"
            print(f"#{account_id:<4} {results[-1]['alias']:<20} [{state}] {result.get('message', '')}")
    if args.all and args.json:
        emit(results)
    return 0 if all(r.get("ok") for r in results) else 1


def cmd_preflight_multi(args) -> int:
    """单模式 → 多用户切换预检：报告切 multi 后数据归谁、还有哪些孤儿行、切换前必须做什么。

    只读：本命令在 main() 里**跳过 db.init_db()**（那是会跑 migrate 的写入口），模块自己用
    `mode=ro` 打开数据库；不写 migration-state.json、不写审计、不改 AUTH_MODE。
    """
    from .services import multi_switch_preflight as preflight
    try:
        report = preflight.report()
    except FileNotFoundError as e:
        print(f"找不到数据库：{e}\n用 AICTRL_DATA_DIR 指向要检查的数据目录，或先启动一次服务建库。")
        return EXIT_MISSING_DB
    if args.json:
        emit(report)
    else:
        print(preflight.render(report))
    return 0


def _backfill_exit_code(results: dict) -> int:
    """按步骤结果算退出码：整批失败优先，其次「有行该处理却没处理」。

    为什么 skipped_no_ref / missing_table 不算阻断：
      · point_ledgers 里 ref_id = '' 的历史行**设计上永不动**（没有可靠天然键，合并就是真丢流水），
        线上库每次合法运行都会有它——算成非 0 会让脚本彻底失去判据；
      · missing_table = 这张表还没有可回填的东西（新库常态），同样是无事可做。
    """
    codes = [db.backfill_exit_code(result) for result in results.values()]
    return max(codes) if codes else EXIT_OK


# 参数错（命令级退出码 4）：账号/目标引用本身不合法，脚本应先修命令；
# 注意 skipped 字符串值保持原样（no_account / ambiguous_account / no_user / global_owner），只改命令级退出码映射。
_ASSIGN_ARG_ERROR_SKIPS = frozenset(("no_account", "ambiguous_account", "no_user", "global_owner",
                                     "invalid_argument", "invalid_account_ref"))


def _assign_item_exit_code(item: dict) -> int:
    """单个账号在 assign-owner 命令层的码：参数错 → 4；其余沿用 db.owner_assign_exit_code 的 0/1/2/3。"""
    if str(item.get("skipped") or "") in _ASSIGN_ARG_ERROR_SKIPS:
        return EXIT_INVALID_ARG
    return db.owner_assign_exit_code(item)


def _assign_owner_exit_code(results: list) -> int:
    """命令级退出码取各账号最严重值（4 > 3 > 2 > 1 > 0）。

    参数错（4）优先报出（命令本身需要修正）；整批失败 3、缺库 2、业务性跳过 1 与 0 语义不变。
    审计里逐账号 detail.exit_code 仍是 db.owner_assign_exit_code 的 0/1/2/3（库层单一事实源不动）。
    """
    codes = [_assign_item_exit_code(item) for item in results]
    return max(codes) if codes else EXIT_OK


def cmd_backfill_legacy(args) -> int:
    """point_ledgers / checkin_records 的存量 0 号行可选回填：默认 dry-run 只报数，--apply 才写库。

    与 preflight-multi 一样跳过 db.init_db()：那是会跑 migrate 的写入口，dry-run 不该写任何东西。
    库文件不存在时直接报错退出，不顺手建一个空库。退出码见 EXIT_CODES_HELP（= --help 的 epilog）。
    设计见 docs/superpowers/specs/2026-12-25-ledger-checkin-backfill-design.md 与
    docs/superpowers/specs/2026-12-26-cli-exit-and-count-design.md。
    """
    if not Path(config.DB_PATH).exists():
        print(f"找不到数据库：{config.DB_PATH}\n用 AICTRL_DATA_DIR 指向要处理的数据目录。")
        return EXIT_MISSING_DB
    steps = list(db.OPTIONAL_BACKFILL_TABLES) if args.step == "all" else [args.step]
    results = {table: db.run_optional_backfill(table, apply=args.apply) for table in steps}
    code = _backfill_exit_code(results)
    if args.json:
        emit({"apply": bool(args.apply), "exit_code": code, "steps": results})
        return code
    if not args.apply:
        print("dry-run：只报数，未写库；确认无误后加 --apply 才执行。")
    for table, result in results.items():
        state = "已写库" if result["changed"] else ("dry-run" if not args.apply else "无改动")
        print(f"\n== {table}（{state}）==")
        if result["skipped"]:
            detail = f"（{result['error']}）" if result.get("error") else ""
            print(f"  跳过：{result['skipped']}{detail}")
            continue
        print(f"  扫描 0 号行 {result['candidates']} 行：可转移 {result['backfilled']}"
              f" / 合并 {result['merged']}（其中同批互并 {result['same_batch_dup']}）"
              f" / 无天然键跳过 {result['skipped_no_ref']} / 账号已删 {result['no_account']}"
              f" / 账号仍无主 {result['no_owner']}")
        if result["merged_ids"]:
            print("  被合并的 0 号行 id：" + ", ".join(str(item) for item in result["merged_ids"]))
            if result["same_batch_dup_ids"]:
                print("    其中同批互并（并进本批刚被转走的那条，最终同样落在属主名下，不留 0 号）："
                      + ", ".join(str(item) for item in result["same_batch_dup_ids"]))
        if result["changed"]:
            print(f"  审计已写入：{result['audit_action']}")
    print(f"\n结论：{_EXIT_TEXT[code]}（退出码 {code}）")
    print("跑完复核：python -m app.cli preflight-multi —— point_ledgers / checkin_records 的 0 号行"
          "应按回填数下降，point_ledgers 里 ref_id = '' 的行仍在，notifications 不变。")
    return code


def _assign_owner_code_hint(results: list, code: int, applied: bool) -> str:
    """多账号时把「命令级一个码」与「审计里逐账号的码」的差别说清（--json 不走这里）。

    为什么要有它：命令级退出码取各账号的最严重值（3 > 2 > 1 > 0），而审计 account_owner_assign
    是逐账号一条、detail.exit_code 是它自己的码。只看命令级的 1 会以为每个账号都失败，
    只看审计里的 0 又会以为整批都成功。这件事以前只写在 runbook 10.3，CLI 使用者还得去翻手册。
    只陈述事实：dry-run 不写审计，所以「加 --apply 后」才是将来的形态。
    """
    codes = [_assign_item_exit_code(item) for item in results]
    spread = "、".join(f"码 {value} 的 {codes.count(value)} 个" for value in (4, 3, 2, 1, 0) if value in codes)
    audit = ("改动过的账号各一条 account_owner_assign，每条 detail.exit_code 是它自己的码（0-3）"
             if applied else
             "加 --apply 后，改动过的账号各一条 account_owner_assign，每条 detail.exit_code 是它自己的码（0-3）")
    return (f"本次共 {len(results)} 个账号：{spread}；命令级退出码取最严重值（4 > 3 > 2 > 1 > 0），所以是 {code}。"
            f"审计按账号分开记：{audit}——不要用命令级 {code} 反推每个账号的结果。")


def cmd_assign_owner(args) -> int:
    """账号归属批量工具：默认 dry-run 只报「会改哪些表的哪些行」，--apply 才写库。

    为什么需要它：回填按「行的 account_id → 账号的 owner_id」归位，账号自身 owner_id = 0 时跳过，
    所以账号归属没落定之前跑回填是空转；而只改 accounts.owner_id 不会带着子表走。
    与 preflight-multi / backfill-legacy 一样跳过 db.init_db()：那是会跑 migrate 的写入口，dry-run 不该写库。
    设计见 docs/superpowers/specs/2026-12-25-assign-owner-batch-tool-design.md。
    """
    if not Path(config.DB_PATH).exists():
        print(f"找不到数据库：{config.DB_PATH}\n用 AICTRL_DATA_DIR 指向要处理的数据目录。")
        return EXIT_MISSING_DB
    results = []
    invalid_owner = args.owner is None or int(args.owner) <= 0
    for ref in args.account:
        text = str(ref if ref is not None else "").strip()
        if not text:
            item = db.assign_owner_result(args.apply)
            item.update({"account_ref": str(ref), "skipped": "invalid_account_ref",
                         "error": "--account 不能为空（需要账号 ID / 别名 / 别名前缀）"})
            results.append(item)
            continue
        if invalid_owner:
            item = db.assign_owner_result(args.apply)
            item.update({"account_ref": text, "skipped": "global_owner",
                         "error": f"--owner 必须是正整数用户 ID（收到 {args.owner!r}）"})
            results.append(item)
            continue
        matches = db.find_accounts(text)
        if not matches:
            item = db.assign_owner_result(args.apply)
            item.update({"account_ref": text, "skipped": "no_account",
                         "error": f"找不到账号：{text}（可用 ID / 别名 / 别名前缀）"})
            results.append(item)
            continue
        if len(matches) > 1:
            item = db.assign_owner_result(args.apply)
            item.update({"account_ref": text, "skipped": "ambiguous_account",
                         "candidates": matches,
                         "error": f"{text} 命中 {len(matches)} 个账号，请写全 ID"})
            results.append(item)
            continue
        result = db.assign_account_owner(matches[0]["id"], args.owner, apply=args.apply,
                                        include_deleted=args.include_deleted)
        result["account_ref"] = text
        results.append(result)

    code = _assign_owner_exit_code(results)
    if args.json:
        out = {"apply": bool(args.apply), "exit_code": code, "exit_code_meaning": _EXIT_TEXT.get(code, ""),
               "exit_codes": EXIT_CODES_MAP, "results": results}
        if len(results) == 1:
            out.update(results[0])      # 单账号时把结论摊平，脚本不用多剥一层
        emit(out)
    else:
        if not args.apply:
            print("dry-run：只报数，未写库；确认无误后加 --apply 才执行。")
        for result in results:
            account = result.get("account") or {}
            label = f"#{account.get('id', '?')} {account.get('alias', '')}".strip()
            if result["skipped"]:
                extra = ""
                if result.get("candidates"):
                    extra = "（候选：" + "、".join(f"#{item['id']} {item['alias']}"
                                                  for item in result["candidates"]) + "）"
                elif result.get("error"):
                    extra = f"（{result['error']}）"
                print(f"[{label or result.get('account_ref', '')}] 跳过：{result['skipped']}{extra}")
                continue
            owner = result["owner"]
            print(f"[{label}] owner {result['account']['owner_id']} → {owner['id']}（{owner['username']}）")
            for table, info in result["tables"].items():
                if not (info["total"] or info["candidates"]):
                    continue
                action = "已改" if args.apply else "将改"
                conflicts = f" / 冲突跳过 {len(info['conflicts'])}" if info["conflicts"] else ""
                print(f"  {table:<22} 共 {info['total']} 行：{action} {info['candidates']}"
                      f" / 已是目标 {info['already']}{conflicts}")
            if result["conflicts"]:
                for table, ids in result["conflicts"].items():
                    print(f"  {table} 冲突跳过 id：" + ", ".join(str(item) for item in ids)
                          + "（目标名下已有同天然键行，留在 0 号待人工处理）")
            if args.apply and result["changed"]:
                print(f"  审计已写入：{result['audit_action']}（共 {result['total_changed']} 行）")
        print("\n不涉及（与账号无关，不随账号改归属）：" + "、".join(sorted(db.OWNED_ACCOUNT_EXCLUDED))
              + "；原因见 --json 的 excluded。")
        if not args.apply:
            print("下一步：确认上方逐表行数后加 --apply 执行；跑完用 python -m app.cli preflight-multi 复核。")
        if code != EXIT_OK:
            print(f"\n结论：{_EXIT_TEXT[code]}（退出码 {code}）")
        if len(results) > 1:      # 单账号没有码差异可讲，也不给既有输出添噪音
            print(f"\n{_assign_owner_code_hint(results, code, bool(args.apply))}")
    return code


def cmd_doctor(args) -> int:
    report = doctor.run()
    if args.json:
        emit(report)
    else:
        labels = {"ok": "OK  ", "warn": "WARN", "fail": "FAIL"}
        for item in report["checks"]:
            print(f"[{labels.get(item['level'], item['level'])}] {item['title']}：{item['message']}")
            if item["hint"]:
                print(f"       {item['hint']}")
        s = report["summary"]
        print(f"\n{len(report['checks'])} 项检查：{s['ok']} 正常 / {s['warn']} 提示 / {s['fail']} 失败")
        # 下一步：命令、预期退出码、跑完该看到的变化——都是 dry-run 形态，doctor 自己一条都没执行
        steps = report.get("next_steps") or []
        if steps:
            print("\n下一步（可直接复制执行；doctor 没有执行它们）：")
            for index, step in enumerate(steps, start=1):
                print(f"  {index}. {step['title']}")
                if step["command"]:
                    print(f"     $ {step['command']}")
                if step["expect_exit_code"] is not None:
                    print(f"     预期退出码 {step['expect_exit_code']}")
                # 没有 command 的建议（例如「先建管理员」）说的是「要先做什么」，不是「跑完看到什么」
                print(f"     {'跑完应看到' if step['command'] else '要做什么'}：{step['expect']}")
                if step.get("note"):
                    print(f"     备注：{step['note']}")
            if report.get("next_steps_note"):
                print(f"  {report['next_steps_note']}")
    return 0 if report["ok"] else 1


def cmd_recon(args) -> int:
    """签到与积分流水每日对账（只读）：默认对账昨天（T+1 结算）。

    与 doctor 同风格：文本 / ``--json``，退出码 0 = 一致、1 = 有差异（脚本与 CI 可以直接用）。
    ``--no-alert`` 只打印结论、不写未读告警；不传就按每日作业同一口径写台账。
    """
    from .services import ledger_recon

    report = ledger_recon.run(getattr(args, "date", None), lag_days=getattr(args, "lag_days", None),
                              notify=not getattr(args, "no_alert", False))
    exit_code = 0 if report["consistent"] else 1
    if args.json:
        emit(report)
        return exit_code
    totals = report["totals"]
    print(f"对账日 {report['day']}（默认对账昨天：等当天流水都落完再对；口径见 services/ledger_recon.py）")
    print(f"逐账号 {totals['accounts']} 个 · 签到 {totals['record_sum']} 分 · "
          f"signin 流水 {totals['ledger_sum']} 分 · 汇总差 {totals['diff']:+d}"
          f"（延迟宽限 {report['lag_days']} 天）")
    for label, rows in (("差异", report["differences"]),
                        ("到账延迟（降级为提示）", report["late"]),
                        ("积分未知（不参与对账）", report["unknown"])):
        if not rows:
            continue
        print(f"\n{label} {len(rows)} 个账号：")
        for item in rows:
            print(f"  #{item['account_id']} {item['alias']}（{item['platform'] or '未知平台'}）"
                  f"签到 {item['record_sum']} / 流水 {item['ledger_sum']}（差 {item['diff']:+d}）"
                  f"· {item['records']} 条记录（签成 {item['signed']}）")
    print(f"\n结论：{ledger_recon.line(report)}")
    alerts = report.get("alerts") or {}
    if alerts.get("created"):
        print(f"已写入未读告警 {alerts['created']} 条（每日每账号一条，面板首页告警条可见）")
    elif alerts.get("archived"):
        print(f"已归档当天未读告警 {alerts['archived']} 条（结论转好，不用手动点）")
    return exit_code


def cmd_checkin(args) -> int:
    if args.all:
        ids = [r["id"] for r in db.all("SELECT id FROM accounts WHERE status = 'active' ORDER BY id")]
    elif args.account_id is not None:
        ids = [args.account_id]
    else:
        print("请指定账号 ID，或用 --all")
        return 2
    results = []
    for account_id in ids:
        try:
            r = cs.run_checkin(account_id)
        except Exception as e:  # 单个账号出错不影响其余账号；错误原样留给调用方
            r = {"account_id": account_id, "result": "failed", "message": f"{type(e).__name__}: {e}"}
        results.append(r)
        retry = f"（{r.get('retry_after', 0) // 60} 分钟后可再试）" if r.get("retry_after") else ""
        print(f"{datetime.now():%H:%M:%S} [{r['result']}] {r.get('alias', '')} "
              f"+{r.get('gained_points', 0)} {r.get('message', '')}{retry}")
    if args.json:
        emit(results)
    return 0 if all(r["result"] in ("ok", "already", "inactive") for r in results) else 1


def cmd_adopt(args) -> int:
    """F125：复用外部工具存的 WorkBuddy 登录态（wb2api 的 auths/workbuddy-<uid>.json 或其导出文件）。

    只读校验通过才写入（探测已失效的不导入）；不改外部工具的文件，不输出任何令牌。
    """
    from .switcher import renew
    out = renew.adopt_account(args.account_id, source=args.file, uid=args.uid, dirs=args.dir or None)
    emit(out)
    return 0 if out.get("ok") else 1


def cmd_expiring(args) -> int:
    """列出还没标记过期的积分条目（同 /api/credits/expiries 的口径），按到期日排序。"""
    items = cs.expiry_list()
    if args.days is not None:
        items = [e for e in items if e["days_left"] <= args.days]
    if args.json:
        emit(items)
        return 0
    if not items:
        print("没有即将过期的积分")
        return 0
    for e in items:
        left = e["days_left"]
        when = f"{left} 天后" if left > 0 else ("今天" if left == 0 else f"已过期 {-left} 天")
        est = "（估算）" if e.get("estimated") else ""
        print(f"#{e['account_id']} {e['alias']} [{e['platform_name']}] {e['points']} 积分 · {e['expire_at']} · {when}{est}")
    return 0


def cmd_names(args) -> int:
    """抓取并保存平台昵称：豆包从账号资料接口取真实昵称写回凭据的 username 字段。"""
    from .services import nickname_service
    out = nickname_service.sync_all(args.platform or "")
    if args.json:
        emit(out)
        return 0
    for item in out["items"]:
        mark = "已更新" if item["saved"] else ("未变" if item["after"] else "未取到")
        err = f"（{item['error']}）" if item["error"] else ""
        print(f"#{item['account_id']:<4} {item['platform']:<10} {item['alias']:<24} "
              f"{item['before'] or '—'} → {item['after'] or '—'} [{mark}]{err}")
    print(f"\n共 {out['total']} 个账号：取到昵称 {out['fetched']}，写回 {out['saved']}")
    return 0


def _backup_passphrase(args) -> str:
    pw = getattr(args, "passphrase", None)
    if pw is None or pw == "":
        pw = os.environ.get("AICTRL_BACKUP_PASSPHRASE", "")
    if not pw:
        raise ValueError("请通过 --passphrase 或环境变量 AICTRL_BACKUP_PASSPHRASE 提供备份口令")
    return str(pw)


def cmd_backup_export(args) -> int:
    """导出 v2 口令加密备份到指定文件（含账号、设置、网关与历史/任务表及 sha256 清单）。"""
    from .services import backup_service
    try:
        pw = _backup_passphrase(args)
        envelope = backup_service.export(pw, include_credentials=not args.no_credentials)
        out_path = Path(args.output).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(envelope, ensure_ascii=False, indent=2), encoding="utf-8")
        size = out_path.stat().st_size
    except (backup_service.BackupError, ValueError, OSError) as e:
        if args.json:
            emit({"ok": False, "error": str(e)})
        else:
            sys.stderr.write(f"备份导出失败：{e}\n")
        return 1
    info = {"ok": True, "path": str(out_path), "size": size, "version": envelope["version"],
            "tables": envelope.get("tables"), "summary": envelope.get("summary")}
    if args.json:
        emit(info)
    else:
        print(f"已导出 v{info['version']} 备份：{info['path']}（{size} 字节）")
    return 0


def cmd_backup_import(args) -> int:
    """从备份文件还原（先校验 manifest → replace 前自动写安全快照 → 单事务执行）。"""
    from .services import backup_service
    try:
        pw = _backup_passphrase(args)
        path = Path(args.file).expanduser().resolve()
        envelope = json.loads(path.read_text(encoding="utf-8"))
        summary = backup_service.import_backup(envelope, pw, args.mode)
    except (backup_service.BackupError, ValueError, OSError) as e:
        if args.json:
            emit({"ok": False, "error": str(e), "mode": args.mode})
        else:
            sys.stderr.write(f"备份还原失败：{e}\n")
        return 1
    out = dict(summary)
    out["ok"] = bool(summary.get("ok", True))
    if args.json:
        emit(out)
    else:
        print(out.get("message") or "还原完成")
        if summary.get("pre_restore_snapshot"):
            print(f"还原前安全快照：{summary['pre_restore_snapshot']}")
    return 0


class _CliArgumentError(Exception):
    """argparse 参数错（不直接 SystemExit）：由 main() 按子命令决定退出码。"""

    def __init__(self, message: str, usage: str = ""):
        super().__init__(message)
        self.message = message
        self.usage = usage


class _CliParser(argparse.ArgumentParser):
    """把 argparse 的参数错转成异常：assign-owner 要返回专用退出码 4，其余子命令保持 SystemExit(2)。"""

    def error(self, message):
        raise _CliArgumentError(message, self.format_usage())


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):     # Windows 控制台默认 GBK，统一成 UTF-8 免得中文报错
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    argv_list = list(sys.argv[1:] if argv is None else argv)
    parser = _CliParser(prog="python -m app.cli", description="aiControl 命令行：导入登录态、签到")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("scan", help="列出本机可导入的登录态")
    p.add_argument("platform", choices=local.PLATFORMS)
    p.set_defaults(fn=cmd_scan)
    p = sub.add_parser("import", help="把本机登录态导入成账号")
    p.add_argument("platform", choices=local.PLATFORMS)
    p.add_argument("--source", required=True, help="scan 输出里的“来源”路径")
    p.add_argument("--alias", help="账号显示名")
    p.set_defaults(fn=cmd_import)
    p = sub.add_parser("login", help="设备授权重登：打印授权地址与设备码，你本人在浏览器里确认后写回账号")
    p.add_argument("platform", choices=sorted(k for k, m in registry.all_platforms().items() if (m or {}).get("login")))
    p.add_argument("--account", type=int, default=None, help="重授权这个账号（不给就新建一个账号）")
    p.add_argument("--edition", default="", help="版本（cn 国内版 / intl 国际版，默认 cn）")
    p.add_argument("--alias", default="", help="新账号的显示名")
    p.add_argument("--dry-run", action="store_true", help="只打印引导，不发请求、不写库")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    p.set_defaults(fn=cmd_login)
    sub.add_parser("accounts", help="列出账号").set_defaults(fn=cmd_accounts)
    p = sub.add_parser("probe", help="测试连接（只读）")
    p.add_argument("account_id", type=int, nargs="?")
    p.add_argument("--all", action="store_true", help="全部启用中的账号")
    p.add_argument("--json", action="store_true", help="--all 时输出完整 JSON")
    p.set_defaults(fn=cmd_probe)
    p = sub.add_parser("checkin", help="签到")
    p.add_argument("account_id", type=int, nargs="?")
    p.add_argument("--all", action="store_true", help="全部启用中的账号")
    p.add_argument("--json", action="store_true", help="同时输出 JSON")
    p.set_defaults(fn=cmd_checkin)
    p = sub.add_parser("doctor", help="运行环境自检")
    p.add_argument("--json", action="store_true", help="输出完整 JSON")
    p.set_defaults(fn=cmd_doctor)
    p = sub.add_parser("recon", help="签到与积分流水每日对账（只读；默认对账昨天，--json 可机读）")
    p.add_argument("--date", help="对账日 YYYY-MM-DD（默认昨天：T+1 结算，等当天流水都落完再对）")
    p.add_argument("--lag-days", type=int, dest="lag_days",
                   help="到账延迟宽限天数（默认取设置 ledger_recon_lag_days；0 = 不宽限，所有差异都报）")
    p.add_argument("--no-alert", action="store_true", dest="no_alert",
                   help="只打印结论，不写未读告警")
    p.add_argument("--json", action="store_true", help="输出完整 JSON")
    p.set_defaults(fn=cmd_recon)
    p = sub.add_parser("preflight-multi", help="单模式 → 多用户切换预检（只读）")
    p.add_argument("--json", action="store_true", help="输出完整 JSON")
    p.set_defaults(fn=cmd_preflight_multi)
    p = sub.add_parser("backfill-legacy", help="存量 0 号行可选回填（默认 dry-run）",
                       epilog=EXIT_CODES_HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--step", choices=("all",) + db.OPTIONAL_BACKFILL_TABLES, default="all",
                   help="只处理某一步（默认 all）")
    p.add_argument("--apply", action="store_true", help="真正写库（默认 dry-run 只报数）")
    p.add_argument("--json", action="store_true", help="输出完整 JSON")
    p.set_defaults(fn=cmd_backfill_legacy)
    p = sub.add_parser("assign-owner", help="把账号在全部归属表里的行一起改到目标用户名下（默认 dry-run）",
                       epilog=EXIT_CODES_HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--account", action="append", required=True,
                   help="账号 ID / 别名 / 别名前缀，可重复（批量给多个账号定同一归属）")
    p.add_argument("--owner", type=int, required=True, help="目标用户 ID（users.id）")
    p.add_argument("--include-deleted", action="store_true", help="连回收站账号一起处理")
    p.add_argument("--apply", action="store_true", help="真正写库（默认 dry-run 只报数）")
    p.add_argument("--json", action="store_true", help="输出完整 JSON")
    p.set_defaults(fn=cmd_assign_owner)
    p = sub.add_parser("adopt", help="导入外部工具里同账号还有效的 WorkBuddy 登录态")
    p.add_argument("account_id", type=int)
    p.add_argument("--file", help="外部登录态文件（wb2api auths JSON / 导出 JSON）；不给就扫 --dir 与 workbuddy_auth_dirs")
    p.add_argument("--dir", action="append", default=None, help="搜索目录，可重复；覆盖 workbuddy_auth_dirs")
    p.add_argument("--uid", help="目标账号 uid（默认取绑定快照或现有凭据里的 uid）")
    p.set_defaults(fn=cmd_adopt)
    p = sub.add_parser("expiring", help="列出即将过期的积分")
    p.add_argument("--days", type=int, default=None, help="只看 N 天内到期的（默认全部）")
    p.add_argument("--json", action="store_true", help="输出完整 JSON")
    p.set_defaults(fn=cmd_expiring)
    p = sub.add_parser("names", help="抓取并保存平台昵称")
    p.add_argument("--platform", default="", help="只刷新某个平台（默认全部）")
    p.add_argument("--json", action="store_true", help="输出完整 JSON")
    p.set_defaults(fn=cmd_names)
    p = sub.add_parser("backup-export", help="导出 v2 口令加密完整备份（含历史与任务）到文件")
    p.add_argument("--output", required=True, help="备份文件保存路径（.json）")
    p.add_argument("--passphrase", default=None, help="备份口令（也可设环境变量 AICTRL_BACKUP_PASSPHRASE）")
    p.add_argument("--no-credentials", action="store_true", help="不导出账号凭据与通知密钥")
    p.add_argument("--json", action="store_true", help="输出完整 JSON")
    p.set_defaults(fn=cmd_backup_export)
    p = sub.add_parser("backup-import", help="还原备份文件（校验 manifest，replace 前自动写安全快照）")
    p.add_argument("--file", required=True, help="备份文件路径（.json）")
    p.add_argument("--passphrase", default=None, help="备份口令（也可设环境变量 AICTRL_BACKUP_PASSPHRASE）")
    p.add_argument("--mode", choices=("merge", "replace"), default="merge", help="merge 只补缺失（默认）/ replace 覆盖备份携带表")
    p.add_argument("--json", action="store_true", help="输出完整 JSON")
    p.set_defaults(fn=cmd_backup_import)

    try:
        args = parser.parse_args(argv_list)
    except _CliArgumentError as exc:
        if "assign-owner" in argv_list:
            if "--json" in argv_list:
                emit({"apply": "--apply" in argv_list, "exit_code": EXIT_INVALID_ARG,
                      "exit_code_meaning": _EXIT_TEXT[EXIT_INVALID_ARG],
                      "exit_codes": EXIT_CODES_MAP,
                      "error_kind": "invalid_argument", "error": exc.message})
            else:
                sys.stderr.write(exc.usage or "")
                sys.stderr.write(f"参数错：{exc.message}\n{EXIT_CODES_HELP}\n")
            return EXIT_INVALID_ARG
        sys.stderr.write(exc.usage or "")
        sys.stderr.write(f"{parser.prog}: error: {exc.message}\n")
        raise SystemExit(2) from None
    # 预检与可选回填的 dry-run 必须纯读：init_db() 会跑 migrate（写库 / 可能回填）
    if args.command not in ("preflight-multi", "backfill-legacy", "assign-owner"):
        db.init_db()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
