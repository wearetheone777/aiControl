"""备份演练结论台账：把「这份备份验过没有、结论是什么」记下来，给导出中心的「备份清单」数据集取数。

为什么要单独一张表：演练（app/services/backup_drill.py）是**只读的一次性动作**——它跑完把报告交回给
接口 / CLI 就结束了，什么也不落库。于是面板上看得到「刚才那次一致」，第二天再打开就什么都不知道了；
导出「备份清单」时也就没法给出「最近一次演练结论」。这里只追加一条极小的记录，不改演练自身的任何逻辑。

与每日作业共用一张表（2026-12-29 合并 feat/export-x）：导出批原本另建了 drill_runs，而 feat/drill-daily
已经有 backup_drill_runs（字段更全：逐表对账、降级标记、文件形态与加密方式，每日自动作业在写）。
两张表各写各的，导出的「备份清单」就只看得见手动演练那批、看不见每日作业的结论，等于把「最近一次
演练结论」导成错的。所以台账统一成 backup_drill_runs：
- 手动演练（/api/backup/drill）：本模块 record() 写，trigger='manual'；
- 每日作业（backup_drill_job）：自己写，trigger='scheduled'；
- 四态与标签沿用 backup_drill_job 的口径（_classify / CONCLUSION_LABELS），不另造一套说法。

红线：
- 只记结论（conclusion / 差异条数 / 耗时 / 文件大小 / 时间），**不记备份内容、不记口令、不记凭据字段**；
  message 也过 runlog.redact，与运行日志同一套脱敏。
- 写入是 best-effort：台账写失败**不能**把一次成功的演练变成失败（record 吞掉异常并返回 False）。
- 读的是某人作用域里的行（backup_drill_runs 在 db.OWNED_TABLES 里），管理员读全部。
"""
from __future__ import annotations

import json

from .. import db
from . import runlog

#: message / 结论句的长度上限：台账是索引，不是报告全文
MESSAGE_LIMIT = 500


def _job():
    """演练作业模块（延迟导入：避免 api → 台账 → 作业 → … 的模块环）。"""
    from . import backup_drill_job

    return backup_drill_job


def record(report: dict) -> bool:
    """把一次演练的结论记进台账。返回是否记进去了（失败不影响演练本身的结论）。"""
    try:
        file = report.get("file") or {}
        name = str(file.get("name") or "").strip()
        if not name:
            return False
        job = _job()
        classified = job._classify(report)        # 与每日作业同一套四态口径（ok / degraded / inconsistent / failed）
        detail = job._detail(report, classified)
        tables = detail.get("tables") or []
        started = db.now()
        db.insert("backup_drill_runs", {
            "trigger": "manual",
            "run_date": started[:10],
            "started_at": started,
            "finished_at": db.now(),
            "elapsed_ms": int(report.get("elapsed_ms") or 0),
            "file_name": name,
            "file_size": int(file.get("size") or 0),
            "file_kind": str(file.get("kind") or ""),
            "encryption": str(file.get("encryption") or ""),
            "conclusion": classified["conclusion"],
            "state": classified["state"],
            "degraded": 1 if classified["degraded"] else 0,
            "degrade_reason": classified["degrade_reason"],
            "message": runlog.redact(str(report.get("message") or ""))[:MESSAGE_LIMIT],
            "tables_total": len(tables),
            "tables_ok": sum(1 for item in tables if item.get("ok")),
            "differences": len(report.get("differences") or []),
            "detail_json": json.dumps(detail, ensure_ascii=False),
        })
        job._prune(job.KEEP_DEFAULT)              # 与每日作业同一个保留策略（最近 30 次）
        return True
    except Exception:                     # noqa: BLE001 - 台账是附属信息，写不进去不能连累演练
        return False


def _label(conclusion: str, differences: int) -> str:
    text = _job().CONCLUSION_LABELS.get(conclusion, conclusion or "结论未知")
    if conclusion == "inconsistent" and differences:
        return f"{text}（{differences} 处差异）"
    return text


def latest_by_file() -> dict[str, dict]:
    """每份备份最近一次演练的结论：{文件名: {conclusion, label, differences, ran_at}}。

    一份备份可以演练多次（手动 + 每日作业）：只取最近那次（按 started_at 倒序，同时间按 id 倒序）。
    没有任何记录的备份不会出现在这里——调用方据此把「最近演练结论」导成空 + known=false，不写「一致」。
    """
    rows = db.all("SELECT file_name, conclusion, differences, started_at FROM backup_drill_runs "
                  "ORDER BY started_at DESC, id DESC")
    out: dict[str, dict] = {}
    for row in rows:
        name = str(row["file_name"] or "")
        if not name or name in out:
            continue
        conclusion = str(row["conclusion"] or "")
        differences = int(row["differences"] or 0)
        out[name] = {"conclusion": conclusion, "label": _label(conclusion, differences),
                     "differences": differences, "ran_at": db.iso(row["started_at"])}
    return out
