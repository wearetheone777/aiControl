"""数据导出 API（只读）：GET /api/export?dataset=&format=&start=&end=&account_id=&limit=。

把签到记录 / 积分流水 / 到期记录 / 账号清单导成 CSV 或 JSON，默认脱敏（令牌、Cookie、密码、密钥、
完整 auth 文件路径不出现在内容里；账号只给来源类型）。是否被行数上限截断放在响应头，JSON 里另带 meta。
"""
from __future__ import annotations

from starlette.responses import Response

from ..services import data_export
from ..web import ApiError, endpoint, query_int


def _flag(value: bool) -> str:
    return "1" if value else "0"


@endpoint("/api/export")
def export_data(request, body: dict):
    params = request.query_params
    dataset = (params.get("dataset") or "").strip().lower()
    if not dataset:
        raise ApiError(422, f"dataset 必填，可选：{' / '.join(data_export.ALL_DATASETS)}")
    fmt = (params.get("format") or "csv").strip().lower()
    try:
        out = data_export.build(dataset, fmt, start=params.get("start"), end=params.get("end"),
                                account_id=query_int(request, "account_id"),
                                limit=query_int(request, "limit"))
    except data_export.ExportError as e:
        raise ApiError(422, str(e)) from None
    meta = out["meta"]
    if (params.get("preview") or "").strip().lower() in ("1", "true", "yes"):
        # 预览（只加不改）：只回 meta（行数 / 是否截断 / 上限 / 范围 / 文件名），不把正文塞进响应。
        # 面板在导出前先把「将导出多少行」摊给用户看，才谈得上「导出大范围先确认」。
        return {"ok": True, "preview": True, "filename": out["filename"], **meta}
    headers = {
        "Content-Disposition": f'attachment; filename="{out["filename"]}"',
        # 截断 / 行数信息放响应头：面板不解析正文也能提示「这次只导出了最近 N 行」
        "X-Export-Dataset": meta["dataset"],
        "X-Export-Format": meta["format"],
        "X-Export-Rows": str(meta["rows"]),
        "X-Export-Limit": str(meta["limit"]),
        "X-Export-Truncated": _flag(meta["truncated"]),
        # 范围与生成时间也放响应头（日期 / ISO 时间都是 ASCII）：面板不解析正文就能显示
        # 「这份文件是几点、哪一段范围」，扩展三类的默认近 30 天也在这里看得出来
        "X-Export-Range-Start": str(meta.get("start") or ""),
        "X-Export-Range-End": str(meta.get("end") or ""),
        "X-Export-Generated-At": str(meta.get("generated_at") or ""),
        "X-Export-Range-Defaulted": _flag(bool(meta.get("range_defaulted"))),
    }
    return Response(out["text"], media_type=out["media_type"], headers=headers)
