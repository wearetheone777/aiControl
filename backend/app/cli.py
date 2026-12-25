"""命令行入口：不开面板也能扫描本机登录态、导入账号、签到。和面板共用同一个数据库。

在 backend/ 目录下运行：
  python -m app.cli scan <platform>                                  列出本机可导入的登录态（不显示密钥）
  python -m app.cli import <platform> --source <来源> [--alias 名字]   导入成一个账号
  python -m app.cli accounts                                         列出账号
  python -m app.cli probe <账号ID>                                   测试连接（只读，不签到）
  python -m app.cli probe --all [--json]                             全部启用中的账号只读探测 + 余额
  python -m app.cli checkin <账号ID>                                 给一个账号签到
  python -m app.cli checkin --all                                    给全部启用中的账号签到
  python -m app.cli doctor [--json]                                  运行环境自检（fail 时退出码非 0）
  python -m app.cli preflight-multi [--json]                         单模式 → 多用户切换预检（只读，不改库）
  python -m app.cli backfill-legacy [--step ...] [--apply] [--json]   存量 0 号行可选回填（默认 dry-run 只报数）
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
import sys
from datetime import datetime
from pathlib import Path

from . import config, db, security
from .adapters import local, registry
from .services import checkin_service as cs, credential_service as creds, doctor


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
        return 2
    if args.json:
        emit(report)
    else:
        print(preflight.render(report))
    return 0


def cmd_backfill_legacy(args) -> int:
    """point_ledgers / checkin_records 的存量 0 号行可选回填：默认 dry-run 只报数，--apply 才写库。

    与 preflight-multi 一样跳过 db.init_db()：那是会跑 migrate 的写入口，dry-run 不该写任何东西。
    库文件不存在时直接报错退出，不顺手建一个空库。设计见
    docs/superpowers/specs/2026-12-25-ledger-checkin-backfill-design.md。
    """
    if not Path(config.DB_PATH).exists():
        print(f"找不到数据库：{config.DB_PATH}\n用 AICTRL_DATA_DIR 指向要处理的数据目录。")
        return 2
    steps = list(db.OPTIONAL_BACKFILL_TABLES) if args.step == "all" else [args.step]
    results = {table: db.run_optional_backfill(table, apply=args.apply) for table in steps}
    if args.json:
        emit({"apply": bool(args.apply), "steps": results})
        return 0
    if not args.apply:
        print("dry-run：只报数，未写库；确认无误后加 --apply 才执行。")
    for table, result in results.items():
        state = "已写库" if result["changed"] else ("dry-run" if not args.apply else "无改动")
        print(f"\n== {table}（{state}）==")
        if result["skipped"]:
            detail = f"（{result['error']}）" if result.get("error") else ""
            print(f"  跳过：{result['skipped']}{detail}")
            continue
        print(f"  扫描 0 号行 {result['candidates']} 行：可转移 {result['backfilled']} / 合并 {result['merged']}"
              f" / 无天然键跳过 {result['skipped_no_ref']} / 账号已删 {result['no_account']}"
              f" / 账号仍无主 {result['no_owner']}")
        if result["merged_ids"]:
            print("  被合并的 0 号行 id：" + ", ".join(str(item) for item in result["merged_ids"]))
        if result["changed"]:
            print(f"  审计已写入：{result['audit_action']}")
    print("\n跑完复核：python -m app.cli preflight-multi —— point_ledgers / checkin_records 的 0 号行"
          "应按回填数下降，point_ledgers 里 ref_id = '' 的行仍在，notifications 不变。")
    return 0


def cmd_assign_owner(args) -> int:
    """账号归属批量工具：默认 dry-run 只报「会改哪些表的哪些行」，--apply 才写库。

    为什么需要它：回填按「行的 account_id → 账号的 owner_id」归位，账号自身 owner_id = 0 时跳过，
    所以账号归属没落定之前跑回填是空转；而只改 accounts.owner_id 不会带着子表走。
    与 preflight-multi / backfill-legacy 一样跳过 db.init_db()：那是会跑 migrate 的写入口，dry-run 不该写库。
    设计见 docs/superpowers/specs/2026-12-25-assign-owner-batch-tool-design.md。
    """
    if not Path(config.DB_PATH).exists():
        print(f"找不到数据库：{config.DB_PATH}\n用 AICTRL_DATA_DIR 指向要处理的数据目录。")
        return 2
    results = []
    for ref in args.account:
        matches = db.find_accounts(ref)
        if not matches:
            item = db.assign_owner_result(args.apply)
            item.update({"account_ref": str(ref), "skipped": "no_account",
                         "error": f"找不到账号：{ref}（可用 ID / 别名 / 别名前缀）"})
            results.append(item)
            continue
        if len(matches) > 1:
            item = db.assign_owner_result(args.apply)
            item.update({"account_ref": str(ref), "skipped": "ambiguous_account",
                         "candidates": matches,
                         "error": f"{ref} 命中 {len(matches)} 个账号，请写全 ID"})
            results.append(item)
            continue
        result = db.assign_account_owner(matches[0]["id"], args.owner, apply=args.apply,
                                        include_deleted=args.include_deleted)
        result["account_ref"] = str(ref)
        results.append(result)

    if args.json:
        out = {"apply": bool(args.apply), "results": results}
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
    return 0 if all(not item["skipped"] for item in results) else 1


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
    return 0 if report["ok"] else 1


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


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):     # Windows 控制台默认 GBK，统一成 UTF-8 免得中文报错
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="aiControl 命令行：导入登录态、签到")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("scan", help="列出本机可导入的登录态")
    p.add_argument("platform", choices=local.PLATFORMS)
    p.set_defaults(fn=cmd_scan)
    p = sub.add_parser("import", help="把本机登录态导入成账号")
    p.add_argument("platform", choices=local.PLATFORMS)
    p.add_argument("--source", required=True, help="scan 输出里的“来源”路径")
    p.add_argument("--alias", help="账号显示名")
    p.set_defaults(fn=cmd_import)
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
    p = sub.add_parser("preflight-multi", help="单模式 → 多用户切换预检（只读）")
    p.add_argument("--json", action="store_true", help="输出完整 JSON")
    p.set_defaults(fn=cmd_preflight_multi)
    p = sub.add_parser("backfill-legacy", help="存量 0 号行可选回填（默认 dry-run）")
    p.add_argument("--step", choices=("all",) + db.OPTIONAL_BACKFILL_TABLES, default="all",
                   help="只处理某一步（默认 all）")
    p.add_argument("--apply", action="store_true", help="真正写库（默认 dry-run 只报数）")
    p.add_argument("--json", action="store_true", help="输出完整 JSON")
    p.set_defaults(fn=cmd_backfill_legacy)
    p = sub.add_parser("assign-owner", help="把账号在全部归属表里的行一起改到目标用户名下（默认 dry-run）")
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

    args = parser.parse_args(argv)
    # 预检与可选回填的 dry-run 必须纯读：init_db() 会跑 migrate（写库 / 可能回填）
    if args.command not in ("preflight-multi", "backfill-legacy", "assign-owner"):
        db.init_db()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
