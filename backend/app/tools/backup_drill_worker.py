"""备份演练的子进程入口：只做一件事——把负载还原进 AICTRL_DATA_DIR 指向的临时库，再把库侧事实交回去。

为什么必须独立进程：演练的红线是「绝不碰生产库」。父进程（CLI / 面板接口）只读备份文件、解密、
核对 manifest，一行都不写；真正写库的这一步在这个子进程里，它的 AICTRL_DATA_DIR 由父进程设成
一次性的 tempfile.mkdtemp() 目录，config.DB_PATH / config.SECRET_KEY_PATH 全在那里，
它连生产库的路径都算不出来。

输入（stdin，JSON）：{"payload": {...}, "version": 2}
输出（stdout 最后一行）：##DRILL_RESULT## {"ok": true, "facts": {...}, "import": {...}}

安全闸：没有 AICTRL_DATA_DIR（或它指着真实数据目录 backend/data）时直接拒跑——
手工敲 `python -m app.tools.backup_drill_worker` 属于误用，不能让它把演练库写进生产目录。
"""
from __future__ import annotations

import json
import os
import sys
import time

from .. import config, db
from ..services import backup_drill, backup_service, runlog

SUMMARY_KEYS = ("accounts", "accounts_skipped", "settings", "settings_skipped", "custom_platforms",
                "custom_platforms_skipped", "gateway_keys", "gateway_keys_skipped", "gateway_settings",
                "gateway_routes", "pool_members", "proxies", "proxies_skipped", "history",
                "history_skipped", "unreadable", "legacy_format", "backup_version", "manifest_verified")


def _guard() -> str:
    """返回拒跑原因（空字符串=可以跑）：数据目录必须由父进程显式指到一次性临时目录。"""
    raw = str(os.environ.get("AICTRL_DATA_DIR") or "").strip()
    if not raw:
        return "演练子进程必须由父进程带 AICTRL_DATA_DIR 启动，拒绝对默认数据目录做演练写库"
    try:
        target = config.DATA_DIR.resolve()
    except OSError:
        return "演练子进程的 AICTRL_DATA_DIR 解析不了"
    if target == (config.BASE_DIR / "data").resolve():
        return "演练子进程的 AICTRL_DATA_DIR 指向真实数据目录 backend/data，拒绝写入"
    if not target.name.startswith(backup_drill.DRILL_PREFIX):
        return f"演练子进程的数据目录 {target.name} 不是本工具建的演练临时目录（应以 {backup_drill.DRILL_PREFIX} 开头）"
    return ""


def _run_sqlite() -> dict:
    """纯 sqlite 备份的演练：把拷进来的那份库用当前版本打开并迁移，交出表清单 / 行数 / 完整性。

    这里 init_db() 就是「还原」这一步的实质：当前版本的代码能不能打开、能不能把这份旧库迁到现行 schema。
    """
    started = time.monotonic()
    applied = list(db.init_db() or [])
    conn = db.conn()
    try:
        facts = backup_drill.db_facts()
    except Exception:                      # 老库缺列 / 表结构怪：拿不到聚合不算演练失败，行数对账照做
        facts = {}
    return {"ok": True, "mode": "sqlite",
            "inventory": backup_drill.sqlite_counts(conn),
            "integrity": backup_drill.sqlite_integrity(conn),
            "applied": applied, "facts": facts,
            "elapsed_ms": int((time.monotonic() - started) * 1000)}


def _run(request: dict) -> dict:
    if str(request.get("mode") or "") == "sqlite":
        return _run_sqlite()
    payload = request.get("payload")
    if not isinstance(payload, dict):
        return {"ok": False, "error": "演练子进程收到的负载不是一个对象"}
    raw_version = request.get("version")
    version = int(raw_version) if isinstance(raw_version, (int, float)) and not isinstance(raw_version, bool) else 2
    started = time.monotonic()
    db.init_db()                                  # 在临时目录里建库（表结构与本机完全一致）
    # 与 backup_service.import_backup 同一条写法：单事务里跑 _import_payload，异常整体回滚。
    # 这里不写「还原前安全快照」也不清任何真实数据：库是刚建的一次性空库。
    with backup_service._restore_tx():
        summary = backup_service._import_payload(payload, "replace", version=version,
                                                 manifest_verified=True, in_tx=True)
    metrics = {key: summary.get(key) for key in SUMMARY_KEYS}
    return {"ok": True, "import": metrics, "scope": summary.get("scope"),
            "facts": backup_drill.db_facts(), "elapsed_ms": int((time.monotonic() - started) * 1000)}


def main() -> int:
    reason = _guard()
    if reason:
        result: dict = {"ok": False, "error": reason}
    else:
        try:
            request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
            result = _run(request if isinstance(request, dict) else {})
        except BaseException as e:                 # noqa: BLE001 - 任何失败都要以结果行交回去，父进程才知道为什么
            result = {"ok": False, "error": runlog.redact(f"{type(e).__name__}: {e}")}
    sys.stdout.write(backup_drill.RESULT_PREFIX + " " + json.dumps(result, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
