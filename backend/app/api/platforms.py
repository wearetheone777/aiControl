"""自定义平台 API：请求模板的增删改查，拿一份凭据试跑模板，以及从 HAR 文件猜一份模板草稿（F08）。

试跑只读：checkin 一律按 dry_run 走（只查不做），免得在面板里"测一下"就把号签了。
"""
from __future__ import annotations

from ..adapters.factory import get_adapter
from ..services import custom_service, har_import
from ..web import ApiError, endpoint, path_key, require_str


@endpoint("/api/platforms", methods=("GET", "POST"))
def platforms(request, body: dict):
    """GET 列出自定义平台；POST 新建（key 重复时按更新处理）。"""
    if request.method == "GET":
        return custom_service.summary()
    try:
        saved = custom_service.save(body)
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    return {"ok": True, "message": f"自定义平台「{saved['name']}」已保存", "data": custom_service.public(saved["key"])}


@endpoint("/api/platforms/har-import", methods=("POST",))
def platform_har_import(request, body: dict):
    """F08：从 HAR 文件猜一份自定义平台的草稿。只猜不存——保存仍走 POST /api/platforms，由人过目后提交。

    body.har 是 HAR 文件的内容（JSON 对象）。HAR 里的凭据不会出现在返回的草稿里：认出来的换成凭据字段的占位符。
    排在 /api/platforms/{key} 前面，免得 "har-import" 被当成平台标识。
    """
    har = body.get("har")
    if not isinstance(har, dict):
        raise ApiError(422, "请求体里要有 har：HAR 文件的内容（JSON 对象）")
    try:
        return har_import.draft(har)
    except ValueError as e:
        raise ApiError(422, str(e)) from None


@endpoint("/api/platforms/{key}", methods=("GET", "PUT", "DELETE"))
def platform_detail(request, body: dict):
    key = path_key(request, "key")
    if request.method == "DELETE":
        try:
            custom_service.delete(key)
        except LookupError:
            raise ApiError(404, "自定义平台不存在") from None
        except ValueError as e:
            raise ApiError(409, str(e)) from None
        return {"ok": True, "message": "已删除"}
    entry = custom_service.get(key)
    if not entry:
        raise ApiError(404, "自定义平台不存在")
    if request.method == "GET":
        return custom_service.public(key)
    payload = {"key": key, "name": body.get("name") or entry["name"], "note": body.get("note", entry["note"]),
               "fields": body["fields"] if "fields" in body else entry["fields"],
               "template": body["template"] if "template" in body else entry["template"]}
    try:
        custom_service.save(payload)
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    return {"ok": True, "message": "已保存", "data": custom_service.public(key)}


@endpoint("/api/platforms/{key}/test", methods=("POST",))
def platform_test(request, body: dict):
    """用一份凭据试跑模板：{"credential": "{...}", "action": "probe|checkin|balance|all"}。

    checkin 走 dry_run，只报告"会不会签、今天签过没有"，不改变平台状态。
    """
    entry = custom_service.get(path_key(request, "key"))
    if not entry:
        raise ApiError(404, "自定义平台不存在")
    credential = require_str(body, "credential")
    wanted = body.get("action") or "all"
    if wanted not in ("probe", "checkin", "balance", "all"):
        raise ApiError(422, "action 只能是 probe / checkin / balance / all")
    adapter = get_adapter(entry["key"], credential=credential, dry_run=True)
    steps = ("probe", "checkin", "balance") if wanted == "all" else (wanted,)
    out = {}
    for step in steps:
        if step not in adapter.capabilities and step != "probe":
            out[step] = {"result": "unsupported", "message": "模板里没有这个步骤"}
            continue
        result = getattr(adapter, step)()
        out[step] = {"result": result.result, "message": result.message, "code": result.code,
                    "points": result.detail.get("points"), "gained": result.gained_points or None}
    label = {"probe": "登录态检查", "checkin": "签到", "balance": "余额"}
    good = ("ok", "already", "dry_run", "inactive")
    failed = [(key, item) for key, item in out.items() if item["result"] not in good]
    message = ("模板可用：" + "、".join(label[key] for key in out) if not failed
               else f"{label[failed[0][0]]}没通过：{failed[0][1]['message']}")
    return {"ok": not failed, "message": message, "data": {"steps": out, "fields": entry["fields"]}}
