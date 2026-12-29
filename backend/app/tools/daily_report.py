"""日报的命令行入口：打印与面板预览 / 通知同一份 Markdown。

在 backend/ 目录下运行（数据目录与 python -m app.cli 同一个口径，AICTRL_DATA_DIR 可改）：
  python -m app.tools.daily_report                          今天的日报，打印 Markdown
  python -m app.tools.daily_report --at 2026-12-28T21:30:00 按指定时刻重现一份（复盘 / 对数用）
  python -m app.tools.daily_report --json                   结构与 Markdown 一起输出（脚本消费）

只读：不发通知、不改库。退出码 0=出了日报 / 2=库不存在（不建空库）/ 3=日报本身生成失败。
尾部追加的三块昨日结论（凭据未读告警 / 备份演练 / 签到与积分）与面板、通知是同一份。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from .. import config
from ..services import notifier

EXIT_OK = 0
EXIT_MISSING_DB = 2
EXIT_FAILED = 3


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.tools.daily_report",
                                     description="日报：签到 / 积分 / 待办 + 昨日三块结论（凭据告警 / 备份演练 / 签到与积分），输出 Markdown。")
    parser.add_argument("--at", default="", help="按这个时刻出日报（ISO，例如 2026-12-28T21:30:00）")
    parser.add_argument("--json", action="store_true", help="连结构一起输出（JSON）")
    return parser


def _at(text: str) -> datetime | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        raise SystemExit(f"--at 应为 ISO 时间（例如 2026-12-28T21:30:00），收到的是 {raw!r}") from None


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    moment = _at(args.at)
    if not Path(config.DB_PATH).exists():
        print(f"数据库不存在：{config.DB_PATH}（不建空库；先启动一次面板或跑一次签到）", file=sys.stderr)
        return EXIT_MISSING_DB
    try:
        msg = notifier.report_message(moment)
        markdown = notifier.report_markdown(moment, msg=msg)
    except Exception as exc:                            # noqa: BLE001 - 命令行要给人一句话，不是堆栈
        print(f"日报生成失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_FAILED
    if args.json:
        print(json.dumps({"title": msg["title"], "level": msg["level"], "lines": msg["lines"],
                          "text": notifier.plain(msg), "markdown": markdown}, ensure_ascii=False, indent=2))
    else:
        print(markdown)
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
