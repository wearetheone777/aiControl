#!/usr/bin/env python3
"""ZCode 提供方对齐巡检（只读）：诊断「ZCode 有 Start Plan 额度，但聊天里选不到 / 显示未就绪」。

判定逻辑在 backend/app/services/zcode_provider_check.py（可 import，每日凭据前瞻也直接用它）；这里是命令行外壳：
文本 / JSON 报告、dry-run 预览、--apply。

读 ~/.zcode/v2 下的三份配置和客户端日志里的 billing/balance 行，回答三件事：
  ① 服务端当前账号有没有带额度的 Start Plan：providerId 形如 account:<家族>-start-plan，且 remaining_units > 0；
  ② setting.json 的连接选择是否与之一致：providerFamilyDomain、providerFamilyConnectionSelections[<家族>].kind；
  ③ provider_config.json 的 defaultModelSelection 是否指向那个带额度的 provider。
三者对不上就是「家族/套餐错位」。

额度以日志里最新一次成功的 billing/balance 响应为准：同一天里 zai 的 start-plan 用完、客户端换到 bigmodel 的
start-plan 是真发生过的，只看「曾经有一行有余额」会判错。默认只采信 48 小时内的行（--max-age-hours 可改）。

根因在上游：host 侧的 legacy 迁移（out/host/chunk-V5Y4MGRO.js:1127 的 migrateLegacyAccountConnectionSettings）
只在 providerFamilyConnectionSelections 不存在时，从 modelProviderFamilySelectedKeys 推导一次；之后这个键成了
权威，没有反迁移。客户端 UI 改连接时写的是（out/renderer/assets/styles-7PG7NJkP.js:531 的 Usn）：
    providerFamilyDomain = 家族
    providerFamilyDomainUpdatedAt = max(Date.now(), 旧值 + 1)
    providerFamilyDomainMigrated = true
    providerFamilyConnectionSelections = { ...原有, [家族]: {kind} }
然后从该 provider 的可用模型里挑一个，写 defaultModelSelection = {providerId, modelId}。本工具的建议照这套规则给。

默认 dry-run，只报告、不改文件；--apply 才写（先打 dry-run 预览、先备份原文件）。--json 给机器消费。
输出里只有结论字段：不打印凭据值，也不原样打印日志行。

    python tools/check_zcode_provider_alignment.py                  # dry-run（默认）
    python tools/check_zcode_provider_alignment.py --json
    python tools/check_zcode_provider_alignment.py --apply          # 先预览、先备份，再写
    python tools/check_zcode_provider_alignment.py --home D:/fake   # 指定 HOME（测试用）

退出码：0 一致；2 家族/套餐错位；3 没有 Start Plan 额度 / 未登录；1 工具自身或参数出错。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

# 判定逻辑只有这一份：放在后端模块里，这里（命令行 / dry-run / --apply）和每日凭据前瞻
# （credential_watch.run）都直接 import 它，不 shell 出子进程
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.services import zcode_provider_check as core  # noqa: E402

DEFAULT_MAX_AGE_HOURS = core.DEFAULT_MAX_AGE_HOURS
diagnose = core.diagnose
NO_QUOTA_TEXT = core.NO_QUOTA_TEXT

INDENT = re.compile(r"\n([ \t]+)\"")

EXIT_OK, EXIT_TOOL, EXIT_MISALIGNED, EXIT_NO_QUOTA = 0, 1, 2, 3
EXIT_BY_VERDICT = {"aligned": EXIT_OK, "misaligned": EXIT_MISALIGNED, "no_quota": EXIT_NO_QUOTA}

# 兜底脱敏：输出本来只取结论字段，这里再兜一层，免得哪个字段夹带长令牌
_SECRET_PATTERNS = (
    re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),    # JWT
    re.compile(r"\bsk-[A-Za-z0-9-]{16,}"),
    re.compile(r"\brt-[0-9a-fA-F]{16,}"),
    re.compile(r"\b[0-9a-fA-F]{32,}\b"),
    re.compile(r"\b[A-Za-z0-9_-]{48,}\b"),
)

# ------------------------------------------------------------------ 定位数据目录
def resolve_home(explicit: str | None) -> Path:
    """与客户端 resolveUserHomeDir 同序：ZCODE_DESKTOP_HOME_DIR → HOME → USERPROFILE → ~。"""
    if explicit:
        return Path(explicit).expanduser()
    for name in ("ZCODE_DESKTOP_HOME_DIR", "HOME", "USERPROFILE"):
        value = os.environ.get(name, "").strip()
        if value:
            return Path(value)
    return Path.home()


# ------------------------------------------------------------------ 文本报告
def _units(value) -> str:
    return f"{int(value):,}" if isinstance(value, (int, float)) else "—"


def _model(default) -> str:
    default = default if isinstance(default, dict) else {}
    return f"{default.get('providerId') or '（没有）'} / {default.get('modelId') or '—'}"


def _yes(ok: bool | None) -> str:
    return "✓" if ok else "✗"


def render_text(report: dict, title: str = "dry-run，不改文件") -> str:
    quota, checks, plan = report["quota"], report["checks"], report["plan"]
    files = report["files"]
    lines = [f"ZCode 提供方对齐巡检（{title}）", f"数据目录：{report['data_dir']}",
             f"文件：setting.json {'✓' if files['setting'] else '✗'}  "
             f"provider_config.json {'✓' if files['provider_config'] else '✗'}  "
             f"credentials.json {'✓' if files['credentials'] else '✗'}（只看键名）  "
             f"日志 {files['log_files']} 个文件，billing/balance 行 {files['billing_lines']} 条", ""]
    if quota["found"]:
        lines += [f"① 额度：有 Start Plan 额度",
                  f"   {quota['provider_id']}（家族 {quota['family']}，套餐 start-plan）",
                  f"   剩余 {_units(quota['remaining_units'])} / {_units(quota['total_units'])}，"
                  f"已用 {_units(quota['used_units'])}，模型 {quota['show_name'] or '—'}",
                  f"   来源 {quota['source']}，{quota['at']}"]
        for other in quota["others"]:
            lines.append(f"   另一个 start-plan：{other['provider_id']} 最近一次剩余 "
                         f"{_units(other['remaining_units'])}（{other['at']}）")
    else:
        extra = "；--max-age-hours 可放宽" if quota["reason"] == "billing_log_stale" else ""
        lines.append(f"① 额度：无法判定——{NO_QUOTA_TEXT[quota['reason']]}{extra}（原因码 {quota['reason']}）")
        observed = quota.get("observed")
        if observed:
            lines.append(f"   看到的是 {observed['provider_id']}，剩余 {_units(observed['remaining_units'])}"
                         f"（{observed['at']}）")

    if checks:
        domain, kind, default = checks["family_domain"], checks["connection_kind"], checks["default_model_selection"]
        default_write = next(w for w in plan["writes"] if w["file"] == "provider_config.json")
        domain_note = "" if domain["ok"] else f"（应为 {domain['expected']}）"
        kind_note = "" if kind["ok"] else f"（应为 {kind['expected']}）"
        default_note = "" if default["ok"] else f"（providerId 应为 {default['expected_provider_id']}）"
        lines += ["", f"② 连接选择（setting.json）：{_yes(domain['ok'] and kind['ok'])}",
                  f"   providerFamilyDomain = {domain['actual'] or '（没有）'}{domain_note}",
                  f"   providerFamilyConnectionSelections.{kind['family']}.kind = {kind['actual'] or '（没有）'}{kind_note}",
                  f"③ 默认模型（provider_config.json）：{_yes(default['ok'])}",
                  f"   defaultModelSelection = {_model(default_write['current'])}{default_note}"]
    lines.append("")

    verdict = report["verdict"]
    lines.append({"aligned": "结论：一致（退出码 0）", "misaligned": "结论：家族/套餐错位（退出码 2）",
                  "no_quota": "结论：无 Start Plan 额度 / 未登录（退出码 3）"}[verdict])
    for problem in report["problems"]:
        lines.append(f"   - {problem}")
    for name, item in ((report.get("evidence") or {}).get("families") or {}).items():
        if item["diverges"]:
            lines.append(f"旁证：旧键 modelProviderFamilySelectedKeys.{name} = {item['selected_key']}"
                         f"（对应 {item['implied_kind']}），权威键却是 {item['authoritative_kind'] or '（没有）'}"
                         "——上游的 legacy 迁移是单向的")
    providers = report["credentials"]["providers"]
    if providers:
        lines.append("凭据键（只看有无）：" + "；".join(
            f"{pid} {'有' if p['identity'] else '没有'} identity 键" for pid, p in providers.items()))
        lines.append("   注意：start-plan 的登录态也可能存在 oauth / zcodejwttoken 这类前缀的键里，"
                     "「没有 identity 键」不等于没登录")

    lines.append("")
    if not plan["needed"]:
        lines.append("无需写入：连接选择和默认模型都已指向带额度的 provider。" if quota["found"]
                     else "没有可对齐的额度，不给写入建议。")
    else:
        lines.append("建议写入（照客户端 UI 选择连接时的写法，styles-7PG7NJkP.js:531）：")
        lines.append("  setting.json")
        for write in plan["writes"]:
            if write["file"] != "setting.json":
                continue
            lines.append(f"    {write['key']}：{_brief(write['current'])} → {_brief(write['value'])}"
                         if write["change"] else f"    {write['key']}：{_brief(write['current'])}（不变）")
        default_write = next(w for w in plan["writes"] if w["file"] == "provider_config.json")
        lines.append("  provider_config.json")
        default_line = f"    defaultModelSelection：{_model(default_write['current'])}"
        lines.append(f"{default_line} → {_model(default_write['value'])}" if default_write["change"]
                     else f"{default_line}（不变）")
        if not plan["model_id"]:
            lines.append("  不知道这个 provider 有哪些模型：用 --model 指定模型名，否则 defaultModelSelection 不会写")
    return "\n".join(lines)


def _brief(value) -> str:
    """按 JSON 的写法显示一个键的值（true / false 小写，对象不加空格）。"""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return "（没有）" if value is None else str(value)


def render_footer(report: dict) -> str:
    if report["mode"] == "apply":
        return "先退出 ZCode 再写入更稳妥：客户端运行时会用内存里的设置覆盖文件。"
    return ("默认只报告、不改文件。确认无误后加 --apply 写入（先打 dry-run 预览、先备份原文件），"
            "--json 输出机器可读的结果。")


# ------------------------------------------------------------------ --apply
def dump_like(original: str, obj) -> str:
    """按原文件的缩进风格输出，少制造无谓的 diff。"""
    match = INDENT.search(original)
    if match:
        return json.dumps(obj, ensure_ascii=False, indent=match.group(1)) + ("\n" if original.endswith("\n") else "")
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def write_keys(path: Path, writes: list[dict]) -> None:
    """只改列出的键，其余键值与顺序原样保留；先写临时文件再替换。"""
    original = path.read_text(encoding="utf-8-sig")
    root = json.loads(original)
    container = root["config"] if isinstance(root.get("config"), dict) else root
    for write in writes:
        target = container if write["key"] == "defaultModelSelection" else root
        target[write["key"]] = write["value"]
    eol = "\r\n" if "\r\n" in original else "\n"
    text = dump_like(original, root).replace("\n", eol)
    tmp = path.with_name(path.name + ".tmp-zcode-align")
    with tmp.open("w", encoding="utf-8", newline="") as handle:
        handle.write(text)
    os.replace(tmp, path)


def apply_plan(v2: Path, report: dict, say) -> dict:
    """先全部备份，任何一步失败都不写；然后只写 change 为真的键。"""
    todo: dict[str, list[dict]] = {}
    for write in report["plan"]["writes"]:
        if not write["change"]:
            continue
        if write["key"] == "defaultModelSelection" and not report["plan"]["model_id"]:
            say("defaultModelSelection 没有可写的模型名，跳过（用 --model 指定）")
            continue
        todo.setdefault(write["file"], []).append(write)
    result = {"ok": False, "written": [], "backups": [], "after_verdict": report["verdict"]}
    if not todo:
        return {**result, "note": "没有需要写入的键"}
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    for name in todo:
        src = v2 / name
        if not src.is_file():
            return {**result, "note": f"{name} 不存在，不新建"}
        dst = src.with_name(f"{src.name}.bak-{stamp}")
        shutil.copy2(src, dst)
        result["backups"].append(dst.name)
        say(f"已备份 {name} → {dst.name}")
    for name, writes in todo.items():
        write_keys(v2 / name, writes)
        result["written"].append(name)
        say(f"已写入 {name}：{', '.join(w['key'] for w in writes)}")
    result["ok"] = True
    return result


def scrub(value):
    """结论字段再过一遍脱敏，兜住任何夹带出来的长令牌。"""
    if isinstance(value, str):
        for pattern in _SECRET_PATTERNS:
            value = pattern.sub("***", value)
        return value
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    return value


# ------------------------------------------------------------------ 入口
class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        """参数出错用退出码 1：2 留给「家族/套餐错位」（argparse 默认也是 2，会混淆）。"""
        self.print_usage(sys.stderr)
        print(f"参数错误：{message}", file=sys.stderr)
        raise SystemExit(EXIT_TOOL)


def parse_args(argv=None):
    parser = _Parser(description="ZCode 提供方对齐巡检：有 Start Plan 额度却选不到 / 显示未就绪 时，看本地设置有没有对上。")
    parser.add_argument("--home", help="指定 HOME（默认按客户端的顺序取 ZCODE_DESKTOP_HOME_DIR / HOME / USERPROFILE）")
    parser.add_argument("--json", action="store_true", help="输出一份 JSON（dry-run 预览在 --apply 时走 stderr）")
    parser.add_argument("--apply", action="store_true", help="真的写入：先打 dry-run 预览、先备份原文件")
    parser.add_argument("--max-age-hours", type=float, default=DEFAULT_MAX_AGE_HOURS,
                        help=f"只采信多少小时内的 billing/balance 日志（默认 {DEFAULT_MAX_AGE_HOURS:g}）")
    parser.add_argument("--model", help="defaultModelSelection 要写的模型名（不知道时指定；默认沿用当前模型）")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    say = (lambda message: print(message, file=sys.stderr, flush=True)) if args.json else \
          (lambda message: print(message, flush=True))
    v2 = resolve_home(args.home) / ".zcode" / "v2"
    kwargs = {"max_age_hours": args.max_age_hours, "model": args.model}
    report = diagnose(v2, now=datetime.now(), **kwargs)
    report["mode"] = "apply" if args.apply else "dry-run"

    # 先打 dry-run 预览，再决定动不动文件
    if args.json:
        if args.apply:
            print(render_text(report, "dry-run 预览，写入前"), file=sys.stderr, flush=True)
    else:
        print(render_text(report, "dry-run，不改文件" if not args.apply else "dry-run 预览，写入前"))

    applied, final = None, report
    if args.apply:
        if report["verdict"] == "no_quota":
            say("没有可对齐的 Start Plan 额度，不写文件。")
            applied = {"ok": False, "written": [], "backups": [], "after_verdict": report["verdict"],
                       "note": "没有可对齐的 Start Plan 额度"}
        else:
            applied = apply_plan(v2, report, say)
            if applied["ok"]:
                # 写完复核：退出码与顶层结论都以复核为准，写入前的结论留在 before
                after = diagnose(v2, now=datetime.now(), **kwargs)
                applied["after_verdict"] = after["verdict"]
                final = {**after, "before": {"verdict": report["verdict"], "problems": report["problems"]}}
                say(f"复核：{'一致' if after['verdict'] == 'aligned' else '仍未对齐'}（{after['verdict']}）")
            else:
                say(f"{applied.get('note', '')}，不写文件。")

    final = {**final, "mode": report["mode"], "applied": applied}
    final["exit_code"] = EXIT_BY_VERDICT[final["verdict"]]
    if args.json:
        print(json.dumps(scrub(final), ensure_ascii=False, indent=2))
    else:
        print()
        print(render_footer(final))
    return final["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
