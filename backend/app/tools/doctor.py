"""一键诊断的命令行入口：一条命令跑完体检 / 演练 / 告警 / 作业 / 性能五块。

在 backend/ 目录下运行（数据目录与 python -m app.cli 同一个口径，AICTRL_DATA_DIR 可改）：
  python -m app.tools.doctor               近 7 天窗口，打印能直接粘给人的中文 Markdown
  python -m app.tools.doctor --days 14     窗口 1..30 天
  python -m app.tools.doctor --json        结构化输出（脚本消费；不含任何凭据 / 令牌字段）
  python -m app.tools.doctor --lang en     英文那一份 Markdown（与面板英文界面同一套词条）

退出码：0 五块全正常 / 1 有需关注项或未知项 / 2 采数本身出错（输出里点名哪块没取到）。
只读：不写库、不发通知、不改任何既有实现。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .. import config
from ..services import doctor_report

EXIT_OK = 0
EXIT_ATTENTION = 1
EXIT_FAILED = 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.tools.doctor",
        description="一键诊断：凭据 / 签到 / 备份演练 / 作业 / 性能五块合成一条命令的结果。")
    parser.add_argument("--days", type=int, default=None, help="签到窗口天数（1..30，默认 7）")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON（默认是可直接粘贴的中文 Markdown）")
    parser.add_argument("--lang", choices=("zh", "en"), default="zh",
                        help="Markdown 用哪种语言（默认 zh；英文界面与面板看的是同一份词条）")
    return parser


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    if not Path(config.DB_PATH).exists():
        print(f"数据库不存在：{config.DB_PATH}（不建空库；先启动一次面板或跑一次签到）", file=sys.stderr)
        return EXIT_FAILED
    report = doctor_report.collect(days=args.days)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(doctor_report.render(report, args.lang), end="")
    return int(report["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
