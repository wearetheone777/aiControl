"""备份还原演练的命令行入口：校验备份完整性 → 临时库里真还原一遍 → 对账，打印 Markdown（或 --json）。

在 backend/ 目录下运行（数据目录口径与 `python -m app.cli` 相同，AICTRL_DATA_DIR 可改）：
  python -m app.tools.backup_drill auto-20261229-033000.json      backups/ 下的自动备份
  python -m app.tools.backup_drill D:\\tmp\\manual.json --passphrase '...'   口令备份（任意路径）
  python -m app.tools.backup_drill ... --manifest-only            只核对 manifest，不演练还原
  python -m app.tools.backup_drill ... --json                     结构化输出（脚本消费）

只读：不写生产库、不改备份文件；演练用的临时库建在一次性临时目录里，跑完即删。
退出码 0=一致 / 1=有不一致 / 2=文件不在或不是备份 / 3=演练本身失败。

注意：服务层的同名模块是 app.services.backup_drill（演练主体），这里是它的命令行外壳。
"""
from __future__ import annotations

import argparse
import json
import sys

from ..services import backup_drill, backup_service

EXIT_OK = 0
EXIT_INCONSISTENT = 1
EXIT_BAD_FILE = 2
EXIT_FAILED = 3


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.tools.backup_drill",
                                     description="备份还原演练：核对 manifest，在临时库里还原对账，输出结论与差异清单。")
    parser.add_argument("file", help="备份文件名（backups/ 下）或备份文件路径")
    parser.add_argument("--passphrase", default="", help="口令加密的备份要提供口令（本机密钥的自动备份不需要）")
    parser.add_argument("--manifest-only", action="store_true", help="只核对 manifest 与结构，不做还原演练")
    parser.add_argument("--json", action="store_true", help="结构化输出（含 --manifest-only 的结果）")
    parser.add_argument("--keep-temp", action="store_true", help="保留演练临时目录（排查用，默认跑完即删）")
    return parser


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    try:
        report = backup_drill.run_drill(args.file, args.passphrase, keep_temp=args.keep_temp)
    except backup_service.BackupError as e:       # DrillError 与解密 / 版本错误都在这一类
        print(f"备份演练没法开始：{e}", file=sys.stderr)
        return EXIT_BAD_FILE
    except Exception as e:                        # noqa: BLE001 - CLI 不抛栈给用户，给退出码
        print(f"备份演练自身失败：{type(e).__name__}: {e}", file=sys.stderr)
        return EXIT_FAILED
    if args.manifest_only:
        manifest = report["manifest"]
        if manifest.get("present") is False:          # 纯 sqlite 备份：没有清单可核对，别假装核过
            report = {"file": report["file"], "manifest": manifest, "conclusion": "ok",
                      "message": "这份备份没有 manifest（直接拷贝的 sqlite 库）：只能做 integrity_check + 行数对账，"
                                 "无法校验 sha256；去掉 --manifest-only 会跑完整演练"}
        else:
            report = {"file": report["file"], "manifest": manifest,
                      "conclusion": "ok" if manifest["ok"] else "inconsistent",
                      "message": (f"manifest {manifest['sections']} 段全部一致" if manifest["ok"]
                                  else f"manifest 有 {len(manifest['problems'])} 处不符")}
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(backup_drill.render_markdown(report))
    if report["conclusion"] == "ok":
        return EXIT_OK
    return EXIT_FAILED if report["conclusion"] == "error" else EXIT_INCONSISTENT


if __name__ == "__main__":
    raise SystemExit(main())
