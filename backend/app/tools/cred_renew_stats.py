"""续期成功率统计的命令行入口：一条命令打印能直接粘贴的中文 Markdown（英文可选）。

在 backend/ 目录下运行（数据目录与 python -m app.cli 同一个口径，AICTRL_DATA_DIR 可改）：
  python -m app.tools.cred_renew_stats                近 7 天，中文 Markdown
  python -m app.tools.cred_renew_stats --days 30      近 30 天（1–30；超过 30 截断并在备注里说明）
  python -m app.tools.cred_renew_stats --lang en      同一份报告输出英文
  python -m app.tools.cred_renew_stats --json         结构化输出（脚本 / 后续面板消费；不含任何凭据字段）
  python -m app.tools.cred_renew_stats --min-streak 5 --low-rate 0.4 --min-attempts 4
                                                      「反复失败」的判据（默认连续 ≥3 次 / 成功率 <50% 且 ≥3 次）
  python -m app.tools.cred_renew_stats --at 2026-12-29T10:00:00
                                                      按指定时刻重现一份（复盘 / 对数）

退出码：0 出了报告 / 2 库不存在（不建空库）/ 3 统计失败（输出里点名原因）。
只读：不发请求、不写库、不发通知。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from .. import config
from ..services import cred_renew_stats

EXIT_OK = 0
EXIT_MISSING_DB = 2
EXIT_FAILED = 3


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.tools.cred_renew_stats",
        description="续期成功率统计：按平台与账号看近 N 天的尝试 / 成功 / 失败 / 成功率 / 错误码 Top3，"
                    "并列出反复失败的账号与最可能原因。")
    parser.add_argument("--days", type=int, default=None, help="窗口天数（1..30，默认 7）")
    parser.add_argument("--lang", choices=("zh", "en"), default="zh", help="报告语言（默认中文）")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON（默认是可直接粘贴的 Markdown）")
    parser.add_argument("--min-streak", default=None, help="连续失败多少次算反复失败（默认 3）")
    parser.add_argument("--low-rate", default=None, help="窗口成功率低于此值也算反复失败（0–1，默认 0.5）")
    parser.add_argument("--min-attempts", default=None, help="按成功率判定时要求的最少尝试次数（默认 3）")
    parser.add_argument("--at", default="", help="按这个时刻出报告（ISO，例如 2026-12-29T10:00:00）")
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
        report = cred_renew_stats.collect(days=args.days, now=moment, min_streak=args.min_streak,
                                          low_rate=args.low_rate, min_attempts=args.min_attempts)
        markdown = cred_renew_stats.render_markdown(report, lang=args.lang)
    except Exception as exc:                            # noqa: BLE001 - 命令行要给人一句话，不是堆栈
        print(f"统计失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_FAILED
    if args.json:
        print(json.dumps({**report, "markdown": markdown,
                          "headline": cred_renew_stats.headline(report, args.lang)},
                         ensure_ascii=False, indent=2))
    else:
        print(markdown, end="")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
