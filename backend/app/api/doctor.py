"""运行环境自检接口：GET /api/doctor、F88 诊断包导出 GET /api/diagnostics/export，
以及一键诊断 GET /api/diagnostics/overview（2026-12-29）。

multi 模式下只允许管理员，因为检查会读出本机客户端、数据目录和密钥状态。
single 模式与 CLI 共用 services/doctor.py，返回结构完全一致。

/api/diagnostics/overview 反过来**不做任何取数**：它只调 services/doctor_report 的
collect() + render()，与 `python -m app.tools.doctor` 走同一条路（同输入 → 同输出，
连 Markdown 都逐字相同）。这里只做参数校验与打包，五块怎么算、三态怎么判全在那个模块里——
面板与命令行因此不可能说出两套结论。
"""
from __future__ import annotations

from datetime import datetime

from starlette.responses import Response

from ..services import diagnostics, doctor, doctor_report, maintenance
from ..web import ApiError, endpoint, query_int


@endpoint("/api/doctor", admin=True)
def run(request, body: dict):
    return doctor.run()


@endpoint("/api/maintenance/storage", admin=True)
def storage_usage(request, body: dict):
    """F87 数据目录占用：按用途拆分的只读统计。"""
    return maintenance.storage()


@endpoint("/api/maintenance/cleanup", methods=("POST",), admin=True)
def storage_cleanup(request, body: dict):
    """F87 立即清理过期数据（回收站超期账号 / 7 天前截图 / 90 天前网关用量 / 超出的自动备份）。"""
    return maintenance.cleanup()


@endpoint("/api/diagnostics/export", admin=True)
def export_diagnostics(request, body: dict):
    """F88：把自检报告、脱敏配置快照、数据统计与健康快照打成一个 zip 下载。"""
    data, filename = diagnostics.build_bundle()
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


# ---------------------------------------------------------------- 一键诊断（2026-12-29）

#: 允许的窗口与 services/doctor_report 的口径一致：1..30 天，缺省 7 天
#（真正的钳制在 doctor_report._clamp，这里不重复实现一套）
DIAG_DEFAULT_DAYS = doctor_report.DEFAULT_DAYS


@endpoint("/api/diagnostics/overview")
def diagnostics_overview(request, body: dict):
    """一键诊断（只读）：{markdown, report, generated_at, days, counts, overall, exit_code}。

    ?days=1..30（默认 7，超出范围由 doctor_report 钳制）
    ?at=ISO 时刻（复盘 / 对数用；留空 = 现在）

    report 就是 CLI `--json` 打印的那个字典，markdown 就是 CLI 默认打印的那份文本：
    两个都出自 doctor_report，这里只把它们一起返回，面板因此能同时拿到「卡片要的结构化块」
    与「要复制走的 Markdown」，两者不可能不一致。

    只读：不写库、不发通知、不改任何既有实现；文本已过 runlog.redact，
    结构化块里只有账号别名 / 平台名 / 结论句，没有任何令牌、Cookie 或凭据路径字段。

    语言（2026-12-29 第二批）：每块都带一份英文（label_en / status_text_en / summary_en /
    lines_en / next_step_en，报告级再加 overall_en），markdown 是中文、markdown_en 是英文；
    面板按界面语言挑，中文那一份与改动前逐字相同。
    """
    raw = (request.query_params.get("at") or "").strip()
    moment = None
    if raw:
        try:
            moment = datetime.fromisoformat(raw)
        except ValueError:
            raise ApiError(422, f"at 应为 ISO 时间（例如 2026-12-29T09:00:00），收到的是 {raw!r}") from None
    report = doctor_report.collect(days=query_int(request, "days", DIAG_DEFAULT_DAYS), now=moment)
    return {"markdown": doctor_report.render(report), "markdown_en": doctor_report.render(report, "en"),
            "report": report,
            "generated_at": report.get("generated_at"), "days": report.get("days"),
            "counts": report.get("counts") or {}, "overall": report.get("overall") or "",
            "overall_en": report.get("overall_en") or "",
            "exit_code": report.get("exit_code")}
