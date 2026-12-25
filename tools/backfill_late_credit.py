"""把「客户端领取迟到到账」补记进某一天那条「已签 +0」的签到记录（历史数据修复）。

背景（2026-12-26 #41）：先用 HTTP 发放（granted=false）、再经官方桌面客户端点「领取积分」。
客户端确实发了 300，但平台反映比回读窗口慢，当次判 claim_timeout；下一次重跑平台已是 claimed，
旧实现按 already 落库、gained=0，还把 points_before 抬到到账之后 —— 面板显示「已签、+0」。

这个脚本只改「你明确指出的那一条」：必须先给账号 / 日期 / 本次到账 / 点领取之前的余额基线，
而且当天 balance_samples 必须同时出现过基线 与 基线+到账（缺证据就 refuses，不动库）。
幂等：detail 里写 late_credit_backfill 之后不再改；流水靠 signin:{账号}:{日期} 唯一引用。

默认 dry-run，只看计划；加 --apply 才写。写之前请先做 sqlite 在线备份。

    python tools/backfill_late_credit.py --account 41 --day 2026-12-26 --points 300 --baseline 11002
    python tools/backfill_late_credit.py --account 41 --day 2026-12-26 --points 300 --baseline 11002 --apply
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="补记「客户端领取迟到到账」到指定一条签到记录")
    ap.add_argument("--account", type=int, required=True, help="账号 id")
    ap.add_argument("--day", required=True, help="签到日期 YYYY-MM-DD")
    ap.add_argument("--points", type=int, required=True, help="本次迟到到账的积分（如 300）")
    ap.add_argument("--baseline", type=int, required=True, help="点「领取积分」之前那次的余额基线")
    ap.add_argument("--apply", action="store_true", help="真的写库（默认只打印计划）")
    ap.add_argument("--data-dir", default=os.getenv("AICTRL_DATA_DIR"),
                    help="数据目录（默认取 AICTRL_DATA_DIR，否则 backend/data）")
    args = ap.parse_args(argv)
    if args.data_dir:
        os.environ["AICTRL_DATA_DIR"] = args.data_dir

    # 必须在设好 AICTRL_DATA_DIR 之后再导入：app.config 在导入时就把 DATA_DIR / DB_PATH 定下来了
    from app import config          # noqa: E402
    from app import db as dbmod     # noqa: E402

    path = Path(config.DB_PATH)
    print(f"DB: {path}")
    if not path.exists():
        print("数据目录里没有 aicontrol.db：检查 --data-dir / AICTRL_DATA_DIR 是否指对（不会新建空库）")
        return 2
    # 故意不跑 init_db()：这是线上修复工具，迁移会往数据目录写 run.log / migration-state.json。
    # 只校验表在不在——表不在就是数据目录指错了。
    if dbmod.one("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'checkin_records'") is None:
        print("这个库里没有 checkin_records：数据目录指错了")
        return 2
    from app.services import checkin_service as cs   # noqa: E402

    out = cs.backfill_late_credit(int(args.account), str(args.day), points=int(args.points),
                                 baseline=int(args.baseline), apply=bool(args.apply))
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    status = out.get("status")
    if status in ("applied", "planned", "already_backfilled"):
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
