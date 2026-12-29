"""备份 API：导出口令加密的备份文件、导入前先看内容、导入还原。"""
from __future__ import annotations

from ..services import backup_drill, backup_service, drill_ledger
from ..web import ApiError, endpoint


def _error(e: Exception) -> ApiError:
    return ApiError(422 if isinstance(e, backup_service.BackupError) else 500, str(e))


def _include_credentials(body: dict) -> bool:
    """F81：导出是否包含凭据，默认 True；传了非布尔值回 422。"""
    raw = body.get("include_credentials")
    if raw is None:
        return True
    if not isinstance(raw, bool):
        raise ApiError(422, "include_credentials 必须是布尔值")
    return raw


@endpoint("/api/backup/plan", methods=("GET", "POST"), admin=True)
def backup_plan(request, body: dict):
    """F81 导出预览：这次会导出多少账号 / 设置 / 自定义平台、是否带凭据。只读，不加密不落盘。"""
    if request.method == "POST":
        include = _include_credentials(body)
    else:
        raw = request.query_params.get("include_credentials")
        include = True if raw is None else str(raw).strip().lower() not in ("0", "false", "no", "off")
    return {"ok": True, "data": backup_service.plan(include)}


@endpoint("/api/backup/export", methods=("POST",), admin=True)
def export_backup(request, body: dict):
    """{"passphrase": "...", "include_credentials": true} → 备份信封（面板存成 .json 文件下载）。"""
    passphrase = str(body.get("passphrase") or "")
    include = _include_credentials(body)
    try:
        envelope = backup_service.export(passphrase, include)
    except backup_service.BackupError as e:
        raise _error(e) from None
    unreadable = envelope["summary"]["unreadable"]
    if not include:
        return {"ok": True, "message": f"已导出（不含凭据）：账号 {envelope['summary']['accounts']} 个仅元数据、"
                                       f"设置 {envelope['summary']['settings']} 项、"
                                       f"自定义平台 {envelope['summary']['custom_platforms']} 个、"
                                       f"网关 Key {envelope['summary']['gateway_keys']} 个（按禁用带过去）；"
                                       "还原后这些账号要重新填写凭据",
                "data": {"file": envelope, "filename": backup_service.filename()}}
    summary = envelope["summary"]
    return {"ok": True, "message": f"已导出：账号 {summary['accounts']} 个、设置 {summary['settings']} 项、"
                                   f"自定义平台 {summary['custom_platforms']} 个、网关 Key {summary['gateway_keys']} 个、"
                                   f"模型路由 {summary['gateway_routes']} 条"
                                   + f"；历史与任务记录 {summary.get('history_total', 0)} 条（v2）"
                                   + (f"；{unreadable} 个账号的凭据在本机解不开（数据目录换过机器？），"
                                      "还原后要重新填写" if unreadable else ""),
            "data": {"file": envelope, "filename": backup_service.filename()}}


@endpoint("/api/backup/preview", methods=("POST",), admin=True)
def preview_backup(request, body: dict):
    """导入前先看这份备份里有什么、和当前库差多少，不写任何表。"""
    try:
        info = backup_service.preview(body.get("file") or {}, str(body.get("passphrase") or ""))
    except backup_service.BackupError as e:
        raise _error(e) from None
    message = f"备份里有账号 {info['accounts']} 个" + ("" if info.get("includes_credentials") else "（不含凭据）")
    return {"ok": True, "message": message, "data": info}


@endpoint("/api/backup/import", methods=("POST",), admin=True)
def import_backup(request, body: dict):
    """{"file": 备份信封, "passphrase": "...", "mode": "merge|replace"} → 还原结果。"""
    mode = str(body.get("mode") or "merge")
    try:
        summary = backup_service.import_backup(body.get("file") or {}, str(body.get("passphrase") or ""), mode)
    except backup_service.BackupError as e:
        raise _error(e) from None
    return summary


@endpoint("/api/backup/auto", methods=("GET", "POST"), admin=True)
def auto_backups(request, body: dict):
    """GET 列出 backups/ 下的自动备份；POST 立即做一份自动备份。"""
    from ..services import backup_policy
    if request.method == "POST":
        out = backup_policy.run("manual")
        if not out.get("ok"):
            raise ApiError(500, f"自动备份写入失败：{out.get('error') or '未知错误'}")
        parts = [f"已生成自动备份 {out['filename']}（账号 {out['accounts']} 个"]
        if out["removed"]:
            parts.append(f"，清理旧备份 {len(out['removed'])} 份")
        if out["alerts"]:
            parts.append(f"；清理有 {len(out['alerts'])} 个问题：{out['alerts'][0]}")
        message = "".join(parts) + "）"
        if not out["delivered"]:
            message += f"；通知未送达：{out['problem']}"
        return {"ok": True, "message": message, "data": out}
    from ..services import settings as st
    current = backup_policy.policy()
    return {"ok": True, "data": {"files": backup_service.list_backups(),
                                 "keep": current["keep"], "days": current["days"],
                                 "max_mb": current["max_mb"],
                                 # 保留份数的可配范围（面板据此渲染输入框与提示：默认 14，3–90）
                                 "keep_min": st.BACKUP_KEEP_LOW, "keep_max": st.BACKUP_KEEP_HIGH,
                                 "keep_default": st.BACKUP_KEEP_DEFAULT,
                                 "dir": str(current["folder"]),
                                 "time": st.get("auto_backup_time") or "",
                                 # 每天演练时间（留空 = 单独关掉演练作业，自动备份不受影响）
                                 "drill_time": st.get("backup_drill_time") or "",
                                 # 占用可见：总数 / 总占用 / 最老最新 + 按类型分组（与备份列表同一个来源，不另取一次）
                                 "occupancy": backup_service.occupancy()}}


@endpoint("/api/backup/occupancy", methods=("GET",), admin=True)
def backup_occupancy(request, body: dict):
    """备份占用（只读）：备份总数、总占用（MB）、最老 / 最新时间，以及按类型分组的数量与体积。

    groups 三组：auto（本工具自动备份，保留策略唯一会删的那类）、safety（还原前的 auto-safety-* 安全快照，
    按 20 份单独轮转）、manual（手工放进目录的文件与历史 .db.bak-*，永远不删）。legacy 单独列出数据目录下
    的 *.bak-* 历史备份，不并进总数——它们不在备份目录里，保留策略也不动它们。
    """
    return {"ok": True, "data": backup_service.occupancy()}


@endpoint("/api/backup/drill", methods=("GET", "POST"), admin=True)
def drill_backup(request, body: dict):
    """只读演练：校验备份 manifest（行数 / sha256）+ 在临时库里真还原一遍并对账，不碰生产库。

    GET  /api/backup/drill?file=auto-....json           backups/ 下的文件名（本机密钥备份）
    POST /api/backup/drill {"file": "...", "passphrase": "..."}   口令备份走这里

    只接受 backups/ 目录下的**文件名**，不接路径（接口不能变成「读服务器任意文件」的探针）。
    返回 data.conclusion = ok / inconsistent / error，data.differences 是逐条差异清单，
    data.markdown 是同一份结论的 Markdown；全程不含任何凭据字段（凭据只报可解条数）。
    """
    if request.method == "POST":
        name = str(body.get("file") or "")
        passphrase = str(body.get("passphrase") or "")
    else:
        name = str(request.query_params.get("file") or "")
        passphrase = ""
    try:
        report = backup_drill.run_drill(name, passphrase, restrict_to_backups=True)
    except backup_service.BackupError as e:      # DrillError 也继承它：文件不对 / 口令不对都是 422
        raise _error(e) from None
    report["markdown"] = backup_drill.render_markdown(report)
    # 结论记进台账（只记结论 / 差异条数 / 耗时，不记备份内容与口令）：导出中心的「备份清单」
    # 数据集据此给出「最近一次演练结论」。台账写失败不影响本次演练的返回（record 内部吞异常）。
    drill_ledger.record(report)
    return {"ok": True, "message": report["message"], "data": report}


@endpoint("/api/backup/drill/history", methods=("GET",), admin=True)
def drill_history(request, body: dict):
    """每日自动演练的最近几次结论（作业区「上次结论 + 逐表对账」的数据源）。

    GET /api/backup/drill/history?limit=10

    只读台账：结论 / 状态（ok 一致、degraded 降级通过、inconsistent 不一致、failed 演练失败）、
    耗时、逐表对账摘要。与 /api/backup/drill 的分工：那个是「现在就跑一次」，这个是「定时跑过的结论」。
    降级通过（没有 manifest 只能比行数）在 state 里体现，不冒充失败。
    """
    from ..services import backup_drill_job
    raw = (request.query_params.get("limit") or "10").strip()
    try:
        limit = int(raw)
    except ValueError:
        raise ApiError(422, "limit 要是数字") from None
    return {"ok": True, "data": backup_drill_job.history(limit)}


@endpoint("/api/backup/auto/restore", methods=("POST",), admin=True)
def restore_auto_backup(request, body: dict):
    """{"filename": "auto-....json", "mode": "replace|merge"} 从自动备份还原。"""
    filename = str(body.get("filename") or "")
    mode = str(body.get("mode") or "replace")
    try:
        summary = backup_service.restore_auto(filename, mode)
    except backup_service.BackupError as e:
        raise _error(e) from None
    return summary
