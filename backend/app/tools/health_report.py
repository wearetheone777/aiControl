"""一键体检报告的命令行入口：直接打印一份能粘给人的 Markdown。

在 backend/ 目录下运行（数据目录与 python -m app.cli 同一个口径，AICTRL_DATA_DIR 可改）：
  python -m app.tools.health_report                          近 7 天窗口，打印 Markdown
  python -m app.tools.health_report --days 14                窗口 1..30 天
  python -m app.tools.health_report --at 2026-12-28T09:00:00 按指定时刻重现一份（复盘 / 对数用）
  python -m app.tools.health_report --json                   结构与 Markdown 一起输出（脚本消费）
  python -m app.tools.health_report --lang en                英文那一份（英文界面 / 英文使用方要的）

只读：不发请求、不改库、不发通知。退出码 0=出了报告 / 2=库不存在（不建空库）/ 3=体检本身失败。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from .. import config
from ..services import health_report

EXIT_OK = 0
EXIT_MISSING_DB = 2
EXIT_FAILED = 3


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.tools.health_report",
                                     description="一键体检：凭据 / 签到 / 账目 / 到期 / 作业 / 通知六类现状，输出 Markdown。")
    parser.add_argument("--days", type=int, default=None, help="窗口天数（1..30，默认 7）")
    parser.add_argument("--at", default="", help="按这个时刻出报告（ISO，例如 2026-12-28T09:00:00）")
    parser.add_argument("--json", action="store_true", help="连结构一起输出（JSON）")
    parser.add_argument("--lang", choices=("zh", "en"), default="zh",
                        help="打印哪一种语言的 Markdown（默认 zh；en 走 markdown_en）")
    return parser


def _at(text: str) -> datetime | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        raise SystemExit(f"--at 应为 ISO 时间（例如 2026-12-28T09:00:00），收到的是 {raw!r}") from None


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    moment = _at(args.at)
    if not Path(config.DB_PATH).exists():
        print(f"数据库不存在：{config.DB_PATH}（不建空库；先启动一次面板或跑一次签到）", file=sys.stderr)
        return EXIT_MISSING_DB
    try:
        out = health_report.collect(days=args.days, now=moment)
    except Exception as exc:                            # noqa: BLE001 - 命令行要给人一句话，不是堆栈
        print(f"体检失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_FAILED
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(out["markdown_en"] if args.lang == "en" else out["markdown"])
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
