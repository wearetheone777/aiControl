"""凭据健康周报的命令行入口：一条命令打印能直接粘贴的中文 Markdown（英文可选）。

在 backend/ 目录下运行（数据目录与 python -m app.cli 同一个口径，AICTRL_DATA_DIR 可改）：
  python -m app.tools.weekly_credential              本周（周一至今天）中文 Markdown
  python -m app.tools.weekly_credential --lang en    同一份报告输出英文
  python -m app.tools.weekly_credential --at 2026-12-29T10:00:00   按指定时刻重现一份（复盘 / 对数）
  python -m app.tools.weekly_credential --json       结构化输出（脚本 / 日报 / 面板消费；不含任何凭据字段）

退出码：0 出了周报 / 2 库不存在（不建空库）/ 3 生成失败（输出里点名原因）。
只读：不写库、不发通知、不改任何既有实现。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from .. import config
from ..services import credential_weekly

EXIT_OK = 0
EXIT_MISSING_DB = 2
EXIT_FAILED = 3


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.tools.weekly_credential",
        description="凭据健康周报：本周新增到期/失效与上周对比、本周已修复、未来 7 天内到期、最需处理前 3 条。")
    parser.add_argument("--lang", choices=("zh", "en"), default="zh", help="报告语言（默认中文）")
    parser.add_argument("--at", default="", help="按这个时刻出周报（ISO，例如 2026-12-29T10:00:00）")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON（默认是可直接粘贴的 Markdown）")
    return parser


def _at(text: str) -> datetime | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        raise SystemExit(f"--at 应为 ISO 时间（例如 2026-12-29T10:00:00），收到的是 {raw!r}") from None


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    moment = _at(args.at)
    if not Path(config.DB_PATH).exists():
        print(f"数据库不存在：{config.DB_PATH}（不建空库；先启动一次面板或跑一次签到）", file=sys.stderr)
        return EXIT_MISSING_DB
    try:
        report = credential_weekly.collect(now=moment)
        markdown = credential_weekly.render(report, lang=args.lang)
    except Exception as exc:                            # noqa: BLE001 - 命令行要给人一句话，不是堆栈
        print(f"周报生成失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_FAILED
    if args.json:
        print(json.dumps({**report, "headline": credential_weekly.headline(report, "zh"),
                          "markdown": markdown}, ensure_ascii=False, indent=2))
    else:
        print(markdown, end="")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
