"""账号管理 API：增删改查之外，还有真实平台要用的测试连接、手动续期、从本机客户端导入登录态。"""
from __future__ import annotations

import json

from starlette.responses import Response

from .. import db, security
from ..adapters import local, registry
from ..adapters.credentials import OWNER_AICONTROL, identity_claims, session_owner_of
from ..adapters.local import LocalImportError
from ..services import account_identity
from ..services import channel_service
from ..services import checkin_retry
from ..services import credential_service as creds
from ..services import export_service
from ..services import maintenance
from ..services import proxy_service
from ..services import runlog
from ..services.checkin_service import account_overview, account_overview_prefetch, jitter
from ..services.checkin_service import run_checkin as cs_run_checkin
from ..web import ApiError, endpoint, optional_str, path_int, query_int, require_admin, require_str

ACCOUNT_STATUSES = ("active", "disabled")
# 删账号时要一起清掉的表：这些表的 account_id 都是 NOT NULL 外键，漏掉任何一张，删除就会撞外键约束
# （单一来源在 maintenance 模块，回收站彻底删除与演示账号清理共用同一张清单）
ACCOUNT_ROW_TABLES = maintenance.ACCOUNT_ROW_TABLES
# 主列表要排除回收站账号（软删除的停在 deleted 状态）
_NOT_TRASHED = "status != 'deleted'"


def _bound_proxy(body: dict):
    try:
        return proxy_service.bind_account(0, body.get("proxy_id"))
    except LookupError:
        raise ApiError(422, "指定的出站代理不存在") from None
    except ValueError as e:
        raise ApiError(422, str(e)) from None


@endpoint("/api/accounts", methods=("GET", "POST"))
def accounts(request, body: dict):
    if request.method == "GET":
        ids = [r["id"] for r in db.all(f"SELECT id FROM accounts WHERE {_NOT_TRASHED} ORDER BY id")]
        # 五类数据各查一条取回（原来每账号 5 条，N 个账号 = 5N 次往返），payload 与逐账号查询逐字段相同
        prefetch = account_overview_prefetch(ids)
        return [account_overview(i, prefetch=prefetch) for i in ids]

    platform = require_str(body, "platform")
    entry = registry.get_platform(platform)
    if entry is None:
        raise ApiError(422, f"未知平台：{platform}")
    if entry.get("custom"):
        from ..services import custom_service
        if not custom_service.get(platform):
            raise ApiError(422, "平台不存在或不属于当前用户")
    alias = require_str(body, "alias")
    status = body.get("status") or "active"
    if status not in ACCOUNT_STATUSES:
        raise ApiError(422, "status 只能是 active 或 disabled")
    credential = optional_str(body, "credential_ref") or ""
    if credential:
        # 手工添加只按身份字段判重（演示凭据 / Cookie 这类相同内容可以是多个账号，不按内容拦）
        try:
            cred_obj = json.loads(credential)
        except ValueError:
            cred_obj = None
        duplicate_id = _find_identity_duplicate(platform, cred_obj)
        if duplicate_id is not None:
            row = db.one("SELECT alias FROM accounts WHERE id = ?", (duplicate_id,))
            raise ApiError(409, f"这个账号已经存在：#{duplicate_id}（{row['alias'] if row else ''}），不重复添加")
    extra = {}
    if "group_name" in body:
        extra["group_name"] = _clean_group(body.get("group_name"))
    if "tags" in body:
        extra["tags"] = json.dumps(_clean_tags(body.get("tags")), ensure_ascii=False)
    if "proxy_id" in body:
        extra["proxy_id"] = _bound_proxy(body)
    new_id = db.insert("accounts", {
        "platform": platform, "alias": alias, "status": status,
        **creds.credential_fields(credential, default_owner=creds.OWNER_EXTERNAL),
        "created_at": db.now(), **extra})
    if "channel" in body:
        _save_channel(new_id, body["channel"])
    return account_overview(new_id)


def _clean_group(value) -> str:
    """分组名：去首尾空白，最长 40 字；空串表示未分组。"""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ApiError(422, "group_name 必须是字符串")
    return value.strip()[:40]


def _clean_tags(value) -> list[str]:
    """标签：字符串数组或逗号分隔的字符串；去重保序，每个最长 24 字，最多 12 个。"""
    if value is None:
        return []
    if isinstance(value, str):
        items = [x.strip() for x in value.replace("，", ",").split(",")]
    elif isinstance(value, list):
        items = [str(x).strip() for x in value if isinstance(x, (str, int, float))]
    else:
        raise ApiError(422, "tags 必须是字符串数组")
    out: list[str] = []
    for item in items:
        item = item[:24]
        if item and item not in out:
            out.append(item)
    return out[:12]


def _save_channel(account_id: int, channel) -> None:
    """账号的签到通道：空串是自动；其余必须是这个平台在这台宿主上能选的。"""
    row = db.one(f"SELECT platform FROM accounts WHERE id = ? AND {_NOT_TRASHED}", (account_id,))
    if row is None:
        raise ApiError(404, "账号不存在")
    channel = channel or ""
    if not isinstance(channel, str):
        raise ApiError(422, "channel 必须是字符串")
    try:
        channel_service.check_choice(row["platform"], channel)
    except ValueError as e:
        raise ApiError(422, str(e)) from None
    db.update("accounts", account_id, {"channel": channel})


@endpoint("/api/accounts/import", methods=("POST",))
def import_local(request, body: dict):
    """把本机客户端当前的登录态导入成账号；带 account_id 时改为覆盖那个账号的凭据（重新登录后用）。

    只读客户端文件；凭据加密后入库，不回传给前端。
    """
    require_admin(request)
    platform = require_str(body, "platform")
    source = require_str(body, "source")
    if not registry.local_import_allowed(platform):
        raise ApiError(422, f"{registry.platform_name(platform)} 不支持从本机客户端导入")
    warning = (registry.get_platform(platform) or {}).get("local_import_warning")
    if warning:
        # 兜底通道唯一的开启方式是显式设置开关：这里把风险写进运行日志，别让用户以为和以前一样
        runlog.warn("import", f"{registry.platform_name(platform)}：本次从本机客户端导入走的是兜底通道，{warning}")
    target = optional_str(body, "account_id")
    target_id = None
    if target:
        try:
            target_id = int(target)
        except (TypeError, ValueError):
            raise ApiError(422, "account_id 必须是整数") from None
    if target_id is not None:
        row = db.one(f"SELECT platform FROM accounts WHERE id = ? AND {_NOT_TRASHED}", (target_id,))
        if not row:
            raise ApiError(404, "账号不存在")
        if row["platform"] != platform:
            raise ApiError(422, "账号平台与要导入的平台不一致")
    try:
        credential, _edition, label = local.credential_for(platform, source)
    except (LocalImportError, ValueError) as e:
        raise ApiError(422, str(e) or "account_id 必须是整数")
    alias = (optional_str(body, "alias") or "").strip() or label
    # 本机客户端 auth 文件导入 = 外部来源（持有 authFile 指针）：session_owner=external，只读不刷新
    stored = creds.credential_fields(credential, default_owner=creds.OWNER_EXTERNAL)
    if target_id is not None:
        # 覆盖已有账号 = 重新导入：先核对身份——本机客户端此刻登录的若不是这个账号，拒绝（防串号），什么都不写
        try:
            creds.assert_same_identity(target_id, credential)
        except creds.IdentityMismatch as e:
            raise ApiError(409, str(e)) from None
        before = db.one("SELECT status FROM accounts WHERE id = ?", (target_id,)) or {"status": ""}
        failing = creds.needs_reimport_verify(
            db.one("SELECT * FROM accounts WHERE id = ?", (target_id,)))
        # 重新导入说明已经重新登录：之前因登录失效被标记的账号一并恢复
        db.update("accounts", target_id, {**stored, "status": "active"})
        # 导入前是失效 / 已吊销 / 疑似被吊销：导入后主动做一次只读验证并落台账，通过才算真的恢复
        verify = (creds.verify_reimport(target_id, was_expired=before["status"] == "expired") if failing else None)
        out = account_overview(target_id)
        if verify:
            out["reimport_verify"] = verify
        return out
    # 单条导入与批量导入同口径：同一账号（凭据内容或 uid / JWT sub 身份）已存在时更新凭据，不新建第二行
    duplicate_id, duplicate_note = _find_duplicate(platform, credential)
    if duplicate_id is not None:
        # owner 语义：已有的若是 aiControl 自有登录会话，禁止用外部导入覆盖——否则会把面板自己的
        # 独立会话换成客户端共享会话（多端共用同一 refreshToken 会互踢），且账号被降级为只读 external。
        if _existing_owner(duplicate_id) == OWNER_AICONTROL:
            raise ApiError(409, f"这个账号已是面板自己的登录会话（#{duplicate_id}），外部导入不会覆盖；"
                                f"如需改用客户端登录态，请先删除该账号再导入")
        db.update("accounts", duplicate_id, {**stored, "status": "active"})
        out = account_overview(duplicate_id)
        out["replaced"] = True
        out["message"] = duplicate_note or "同一账号已存在，已更新凭据"
        return out
    new_id = db.insert("accounts", {
        "platform": platform, "alias": alias, "status": "active",
        **stored, "created_at": db.now()})
    return account_overview(new_id)


@endpoint("/api/import/scan")
def scan_local(request, body: dict):
    require_admin(request)
    platform = require_str(request.query_params, "platform")
    if platform not in local.PLATFORMS:
        raise ApiError(422, f"{registry.platform_name(platform)} 不支持从本机客户端导入")
    return local.scan(platform)


@endpoint("/api/import/scan-all")
def scan_all_local(request, body: dict):
    """P1：一次扫描本机所有支持导入的客户端，返回每个平台的可导入项与就绪数量。"""
    require_admin(request)
    platforms = local.scan_all()
    for entry in platforms:
        meta = registry.get_platform(entry["platform"]) or {}
        entry["name"] = meta.get("name") or registry.platform_name(entry["platform"])
    return {"platforms": platforms, "ready": sum(entry["ready"] for entry in platforms)}


def _without_owner(cred):
    """判重时忽略白名单字段 session_owner（它是来源标记，不是凭据内容）。"""
    if isinstance(cred, dict):
        return {k: v for k, v in cred.items() if k != "session_owner"}
    return cred


def _find_credential_duplicate(platform: str, credential_json: str):
    """同一平台下凭据内容完全相同的已有账号 id（用来避免重复导入）；没有返回 None。"""
    try:
        target = json.loads(credential_json)
    except ValueError:
        return None
    for row in db.all(f"SELECT id, credential_ref FROM accounts WHERE platform = ? AND {_NOT_TRASHED} "
                  "ORDER BY id", (platform,)):
        if not row["credential_ref"]:
            continue
        try:
            existing = json.loads(security.decrypt(row["credential_ref"]) or "{}")
        except Exception:
            continue
        if _without_owner(existing) == _without_owner(target):
            return row["id"]
    return None


# 凭据身份指纹统一走 adapters/credentials.identity_claims：它同时扫顶层与 auth / account 段，
# 扁平写法 {"uid": …} 与客户端 auth 文件嵌套写法 {"auth": {"accessToken": …}, "account": {"uid": …}}
# 得到同一组身份，避免同一账号在两种形状之间被认成两个（2026-12-25 顺延项）。
def _credential_identities(cred) -> set[str]:
    return identity_claims(cred)


def _existing_owner(account_id: int) -> str:
    """已有账号凭据的会话归属（顶层 + auth/account/extra 四层黑名单口径，见 session_owner_of）。

    导入判重命中已有账号时用它判断：aiControl 自有的登录会话不允许被外部导入覆盖。
    """
    row = db.one("SELECT credential_ref FROM accounts WHERE id = ?", (account_id,))
    if not row or not row["credential_ref"]:
        return ""
    try:
        cred = json.loads(security.decrypt(row["credential_ref"]) or "{}")
    except Exception:
        return ""
    return session_owner_of(cred)


def _find_identity_duplicate(platform: str, cred) -> int | None:
    """同平台下凭据身份字段（uid / account_id）相同的已有账号 id；没有返回 None。

    凭据内容每次续期都会变（token / refresh_token 轮换），只按内容判重防不住同一个账号再加一次；
    这里按身份字段认。本地客户端只读账号（如 OfficeAce 的 oc_sid）凭据里没有身份字段，认不出来。
    """
    ids = _credential_identities(cred)
    if not ids:
        return None
    for row in db.all(f"SELECT id, credential_ref FROM accounts WHERE platform = ? AND {_NOT_TRASHED} "
                      "ORDER BY id", (platform,)):
        if not row["credential_ref"]:
            continue
        try:
            existing = json.loads(security.decrypt(row["credential_ref"]) or "{}")
        except Exception:
            continue
        if ids & _credential_identities(existing):
            return row["id"]
    return None


def _find_duplicate(platform: str, credential_json: str):
    """(已存在的账号 id, 说明)；没有重复返回 (None, "")。先比凭据内容，再比身份字段。"""
    dup = _find_credential_duplicate(platform, credential_json)
    if dup is not None:
        return dup, "本机登录态已导入过，跳过"
    try:
        cred = json.loads(credential_json)
    except ValueError:
        return None, ""
    dup = _find_identity_duplicate(platform, cred)
    if dup is not None:
        return dup, "同一账号已存在，跳过"
    return None, ""


@endpoint("/api/accounts/import-batch", methods=("POST",))
def import_batch(request, body: dict):
    """P1：批量导入本机发现的多项登录态；{"items": [{"platform","source","alias"?}]}。

    已经导入过的凭据自动跳过，单个失败只记在那一项里，不影响其他项。
    """
    require_admin(request)
    items = body.get("items")
    if not isinstance(items, list) or not (1 <= len(items) <= 50):
        raise ApiError(422, "items 必须是 1–50 项的数组")
    results: list[dict] = []
    created = skipped = failed = 0
    for item in items:
        if not isinstance(item, dict):
            failed += 1
            results.append({"ok": False, "message": "条目格式不正确"})
            continue
        platform = str(item.get("platform") or "")
        source = str(item.get("source") or "")
        try:
            if not registry.local_import_allowed(platform):
                raise ValueError("这个平台不支持从本机客户端导入")
            if not source:
                raise ValueError("缺少来源")
            credential_json, _edition, default_label = local.credential_for(platform, source)
            duplicate_id, duplicate_note = _find_duplicate(platform, credential_json)
            if duplicate_id is not None:
                row = db.one("SELECT id, alias FROM accounts WHERE id = ?", (duplicate_id,))
                skipped += 1
                results.append({"platform": platform, "source": source, "ok": True, "skipped": True,
                                "account_id": duplicate_id, "alias": row["alias"] if row else "",
                                "message": duplicate_note})
                continue
            alias = (str(item.get("alias") or "").strip() or default_label)[:40]
            new_id = db.insert("accounts", {
                "platform": platform, "alias": alias, "status": "active",
                **creds.credential_fields(credential_json, default_owner=creds.OWNER_EXTERNAL),
                "created_at": db.now()})
            created += 1
            results.append({"platform": platform, "source": source, "ok": True, "skipped": False,
                            "account_id": new_id, "alias": alias, "message": "已导入"})
        except (LocalImportError, ValueError) as e:
            failed += 1
            results.append({"platform": platform, "source": source, "ok": False, "message": str(e) or "导入失败"})
        except Exception as e:
            failed += 1
            results.append({"platform": platform, "source": source, "ok": False,
                            "message": f"导入失败（{type(e).__name__}: {e}）"})
    return {"ok": failed == 0, "message": f"导入完成：新增 {created}，跳过 {skipped}，失败 {failed}",
            "created": created, "skipped": skipped, "failed": failed, "data": results}


@endpoint("/api/accounts.csv")
def accounts_csv(request, body: dict):
    """P1：账号清单 CSV（不含凭据）。"""
    text = export_service.accounts_csv()
    return Response(text, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{export_service.filename("accounts")}"'})


@endpoint("/api/accounts/groups")
def account_groups(request, body: dict):
    """账号页筛选用的分组与标签清单：[{name, count}] × 2（回收站里的账号不计）。"""
    rows = db.all(f"SELECT group_name, tags FROM accounts WHERE {_NOT_TRASHED}")
    groups: dict[str, int] = {}
    tags: dict[str, int] = {}
    for row in rows:
        name = (row["group_name"] or "").strip()
        if name:
            groups[name] = groups.get(name, 0) + 1
        for tag in db.loads(row["tags"], []) or []:
            if isinstance(tag, str) and tag:
                tags[tag] = tags.get(tag, 0) + 1
    return {"groups": [{"name": k, "count": v} for k, v in sorted(groups.items())],
            "tags": [{"name": k, "count": v} for k, v in sorted(tags.items())]}


@endpoint("/api/accounts/trash")
def trash_list(request, body: dict):
    """回收站列表：打开时顺手清掉超过保留期的（软删除 30 天后可恢复，到期彻底删除）。"""
    maintenance.purge_expired_trash()
    return maintenance.trash_list()


@endpoint("/api/accounts/trash/{account_id}/restore", methods=("POST",))
def trash_restore(request, body: dict):
    account_id = path_int(request, "account_id")
    try:
        r = maintenance.restore(account_id)
    except LookupError:
        raise ApiError(404, "账号不存在") from None
    if not r["ok"]:
        raise ApiError(422, r["message"])
    return r


@endpoint("/api/accounts/trash/{account_id}/purge", methods=("POST",))
def trash_purge(request, body: dict):
    """彻底删除回收站里的一个账号（连带签到 / 积分 / 快照记录，不可恢复）。"""
    account_id = path_int(request, "account_id")
    row = db.one("SELECT alias, status FROM accounts WHERE id = ?", (account_id,))
    if row is None:
        raise ApiError(404, "账号不存在")
    if row["status"] != maintenance.DELETED_STATUS:
        raise ApiError(422, "只能彻底删除回收站里的账号")
    removed = maintenance.purge_accounts([account_id])
    return {"ok": True, "alias": row["alias"], "message": "已彻底删除",
            "removed": removed.get("removed", {})}


@endpoint("/api/accounts/trash/purge-all", methods=("POST",))
def trash_purge_all(request, body: dict):
    """清空回收站。"""
    ids = [entry["id"] for entry in maintenance.trash_list()]
    removed = maintenance.purge_accounts(ids)
    return {"ok": True, "message": f"已彻底删除 {len(removed['accounts'])} 个账号",
            "purged": len(removed["accounts"]), "removed": removed.get("removed", {})}


@endpoint("/api/accounts/credential-expiry", methods=("GET", "POST"))
def credential_expiry(request, body: dict):
    """凭据到期前瞻：GET 纯只读分类（已失效/即将到期/正常）；POST 默认也只读。

    只有显式传 JSON 布尔 ``auto_renew: true`` 才会对支持续期的账号用库内 refreshToken 自动续期
    （失败按 1h→2h→4h→8h→12h 退避留痕，绝不重登）；``notify: true`` 显式发送到既有通知渠道。
    """
    from ..services import credential_watch

    try:
        threshold_raw = request.query_params.get("threshold_hours")
        if request.method == "POST":
            for flag in ("auto_renew", "notify"):
                if flag in body and not isinstance(body[flag], bool):
                    raise ValueError(f"{flag} 必须是布尔值（只有 true 才会开启）")
            threshold_raw = body.get("threshold_hours", threshold_raw)
            account_id = body.get("account_id")
            if account_id is not None and (isinstance(account_id, bool) or not isinstance(account_id, int)):
                raise ValueError("account_id 必须是整数")
            auto_renew = body.get("auto_renew", False)
            notify = body.get("notify", False)
        else:
            account_id = query_int(request, "account_id")
            auto_renew = False
            notify = False
        threshold = (credential_watch.effective_threshold_hours(float(threshold_raw))
                     if threshold_raw is not None and threshold_raw != "" else None)
        return credential_watch.run(threshold_hours=threshold, auto_renew=auto_renew, notify=notify,
                                    account_id=account_id, request=request)
    except ValueError as e:
        raise ApiError(422, str(e)) from None


@endpoint("/api/accounts/{account_id}", methods=("GET", "PUT", "DELETE"))
def account_detail(request, body: dict):
    account_id = path_int(request, "account_id")
    # 回收站里的账号对常规增删改查不可见（要经 /api/trash 恢复或彻底删除）
    if not db.one(f"SELECT id FROM accounts WHERE id = ? AND {_NOT_TRASHED}", (account_id,)):
        raise ApiError(404, "账号不存在")

    if request.method == "GET":
        return account_overview(account_id)

    if request.method == "DELETE":
        r = maintenance.soft_delete(account_id)
        return {"ok": True, "message": r["message"]}

    changes = {}
    reimport_verify = None
    verify_after_write = False
    reimport_was_expired = False
    for key in ("alias", "status"):
        value = optional_str(body, key)
        if value is not None:
            if key == "alias" and not value.strip():
                raise ApiError(422, "alias 不能为空")
            if key == "status" and value not in ACCOUNT_STATUSES:
                raise ApiError(422, "status 只能是 active 或 disabled")
            changes[key] = value
    if "credential_ref" in body:
        credential = optional_str(body, "credential_ref") or ""
        if credential:
            # 填新凭据覆盖 = 重新导入：先核对身份，不是同一个账号就拒绝（防串号），什么都不写
            try:
                creds.assert_same_identity(account_id, credential)
            except creds.IdentityMismatch as e:
                raise ApiError(409, str(e)) from None
        changes.update(creds.credential_fields(credential, default_owner=creds.OWNER_EXTERNAL))
        # 换了新凭据多半是重新登录过：之前因登录失效被标记的账号自动恢复
        row = db.one("SELECT * FROM accounts WHERE id = ?", (account_id,)) or {}
        if credential and row["status"] == "expired" and "status" not in changes:
            changes["status"] = "active"
        # 导入前是失效 / 已吊销 / 疑似被吊销：写库之后再做一次只读验证并落台账，通过才算真的恢复。
        # 顺序不能反：验证排在 db.update 之前，探针拿的是**写库前的旧凭据**——#39 千问办公就是这么
        # 探出旧 token 的 401，响应里回旧文案、还写进一条 trigger=reimport_verify 的假失败台账。
        # （先写后验的正确写法见 services/qwen_browser_import.import_candidate）
        verify_after_write = bool(credential) and creds.needs_reimport_verify(row)
        reimport_was_expired = bool(row) and str(row["status"] or "") == "expired"
    if "group_name" in body:
        changes["group_name"] = _clean_group(body.get("group_name"))
    if "tags" in body:
        changes["tags"] = json.dumps(_clean_tags(body.get("tags")), ensure_ascii=False)
    if "proxy_id" in body:
        changes["proxy_id"] = _bound_proxy(body)
    if changes:
        db.update("accounts", account_id, changes)
    if "channel" in body:
        _save_channel(account_id, body["channel"])
    if verify_after_write:
        # 放在写库（含 channel）之后：验证的必须是刚写进去的新凭据，失败才是新凭据的真实结论
        reimport_verify = creds.verify_reimport(account_id, was_expired=reimport_was_expired)
    out = account_overview(account_id)
    if reimport_verify:
        out["reimport_verify"] = reimport_verify
    return out


@endpoint("/api/accounts/nicknames/refresh", methods=("POST",))
def refresh_nicknames(request, body: dict):
    """抓取并保存平台昵称（目前豆包走 /alice/profile/self_brief）；?account_id= 只刷新一个。"""
    from ..services import nickname_service
    account_id = query_int(request, "account_id")
    if account_id is not None:
        try:
            out = nickname_service.refresh_account(account_id)
        except LookupError:
            raise ApiError(404, "账号不存在") from None
    else:
        out = nickname_service.sync_all()
    # 昵称解析结果在 account_identity 里按凭据密文缓存：手动刷新就是「用户认为读到的昵称不对了」，
    # 清一次让下一次请求重新读（凭据没变时缓存不会自己失效）
    account_identity.clear_profile_cache()
    return out


@endpoint("/api/accounts/{account_id}/probe", methods=("POST",))
def probe(request, body: dict):
    """测试连接：只读。查登录态和余额，不签到；续期产生的新凭据会写回账号。"""
    try:
        return creds.probe_account(path_int(request, "account_id"))
    except LookupError:
        raise ApiError(404, "账号不存在")


@endpoint("/api/accounts/{account_id}/refresh", methods=("POST",))
def refresh(request, body: dict):
    try:
        return creds.refresh_account(path_int(request, "account_id"))
    except LookupError:
        raise ApiError(404, "账号不存在")


@endpoint("/api/accounts/{account_id}/points")
def account_points(request, body: dict):
    """平台真实积分详情（只读）：余额 / 积分包 / 近 N 天消耗与发放流水。

    目前百度搭子（quota_overview + records/usage + records/charge）支持；其他平台返回
    supported=false（面板保留本地记账流水，不冒充平台真实流水）。
    """
    account_id = path_int(request, "account_id")
    row = db.one(f"SELECT * FROM accounts WHERE id = ? AND {_NOT_TRASHED}", (account_id,))
    if not row:
        raise ApiError(404, "账号不存在")
    days = max(1, min(query_int(request, "days") or 30, 365))
    limit = max(1, min(query_int(request, "limit") or 30, 100))
    adapter = channel_service.http_adapter(row)
    if getattr(adapter, "channel", "") == "mock" or adapter.__class__.__name__ == "MockAdapter":
        return {"ok": False, "supported": False,
                "message": "演示账号没有真实平台积分明细，积分中心显示的是本地记账流水"}
    # CodeArts 没有 points_detail 重写：走 service 层回落，读平台真实余额与当日到期明细
    if row["platform"] == "codearts":
        from ..services import credit_service as credits
        return credits.codearts_points_detail(account_id, days=days, limit=limit)
    method = getattr(adapter, "points_detail", None)
    if not callable(method):
        return {"ok": False, "supported": False,
                "message": f"{registry.platform_name(row['platform'])} 暂无平台真实积分明细接口，"
                           f"积分中心显示的是本地记账流水"}
    try:
        return method(days=days, limit=limit)
    except Exception as e:
        raise ApiError(502, f"读取平台积分明细失败：{type(e).__name__}: {runlog.redact(str(e))}") from None


@endpoint("/api/accounts/{account_id}/campaigns")
def account_campaigns(request, body: dict):
    """F06：平台活动档期（目前只有 Qoder 有）——起止日期、状态、奖励；其它平台 supported=false。只读。"""
    account_id = path_int(request, "account_id")
    row = db.one(f"SELECT * FROM accounts WHERE id = ? AND {_NOT_TRASHED}", (account_id,))
    if not row:
        raise ApiError(404, "账号不存在")
    adapter = channel_service.http_adapter(row)
    method = getattr(adapter, "campaigns", None)
    if not callable(method):
        return {"ok": False, "supported": False,
                "message": f"{registry.platform_name(row['platform'])} 暂无活动档期接口"}
    try:
        out = method()
    except Exception as e:
        raise ApiError(502, f"读取活动档期失败：{type(e).__name__}: {runlog.redact(str(e))}") from None
    if row["platform"] == "qoder" and isinstance(out, dict):
        from ..services import qoder_rotation
        try:
            out = {**out, "rotation": qoder_rotation.describe(account_id)}
        except Exception:
            pass
    return out


@endpoint("/api/qoder/rotation")
def qoder_rotation_plan(request, body: dict):
    """F06：Qoder 国际版多账号按顺序轮换的今日计划（按设备分组，只读）。"""
    from .. import config
    from ..services import qoder_rotation
    day = config.today()
    return {"ok": True, "day": day.isoformat(), "groups": qoder_rotation.plan(day),
            "note": qoder_rotation.NOTE}


@endpoint("/api/accounts/{account_id}/invites")
def account_invites(request, body: dict):
    """F19：平台邀请码只读展示（目前只有 Loomy 有）——只读，不自动化；其它平台 supported=false。"""
    account_id = path_int(request, "account_id")
    row = db.one(f"SELECT * FROM accounts WHERE id = ? AND {_NOT_TRASHED}", (account_id,))
    if not row:
        raise ApiError(404, "账号不存在")
    adapter = channel_service.http_adapter(row)
    method = getattr(adapter, "invites", None)
    if not callable(method):
        return {"ok": False, "supported": False,
                "message": f"{registry.platform_name(row['platform'])} 暂无邀请码接口"}
    try:
        return method()
    except Exception as e:
        raise ApiError(502, f"读取邀请码失败：{type(e).__name__}: {runlog.redact(str(e))}") from None


@endpoint("/api/accounts/{account_id}/community")
def account_community(request, body: dict):
    """小浣熊社区 21 天打卡只读状态（目前只有 xiaohuanxiong 有）：今日 / 累计打卡、剩余抽奖次数、
    坚果余额与官方抽奖记录。只读，不消耗抽奖次数；其它平台 supported=false。"""
    account_id = path_int(request, "account_id")
    row = db.one(f"SELECT * FROM accounts WHERE id = ? AND {_NOT_TRASHED}", (account_id,))
    if not row:
        raise ApiError(404, "账号不存在")
    adapter = channel_service.http_adapter(row)
    method = getattr(adapter, "community_status", None)
    if not callable(method):
        return {"ok": False, "supported": False,
                "message": f"{registry.platform_name(row['platform'])} 暂无社区打卡接口"}
    try:
        return method()
    except Exception as e:
        raise ApiError(502, f"读取社区打卡状态失败：{type(e).__name__}: {runlog.redact(str(e))}") from None


@endpoint("/api/accounts/{account_id}/credential")
def credential(request, body: dict):
    """只返回凭据的状态（是否已设置、版本、距过期天数），永不返回凭据本身。"""
    row = db.one(f"SELECT * FROM accounts WHERE id = ? AND {_NOT_TRASHED}", (path_int(request, "account_id"),))
    if not row:
        raise ApiError(404, "账号不存在")
    return creds.credential_status(row)


@endpoint("/api/accounts/batch", methods=("POST",))
def accounts_batch(request, body: dict):
    """批量操作：{"ids": [1,2], "action": "checkin|probe|enable|disable|delete|group|tags", ...}。

    逐个账号执行、互不影响；单个失败只记在该项结果里。返回每一项的结果列表。
    """
    raw_ids = body.get("ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise ApiError(422, "ids 必须是非空数组")
    ids: list[int] = []
    for value in raw_ids:
        try:
            ids.append(int(value))
        except (TypeError, ValueError):
            raise ApiError(422, "ids 里只能有整数") from None
    action = str(body.get("action") or "").strip().lower()
    if action not in ("checkin", "probe", "enable", "disable", "delete", "group", "tags"):
        raise ApiError(422, "action 只能是 checkin / probe / enable / disable / delete / group / tags")
    group = _clean_group(body.get("group_name")) if action == "group" else ""
    tags = _clean_tags(body.get("tags")) if action == "tags" else []
    results = []
    checkin_total = (sum(1 for account_id in ids if db.one(f"SELECT 1 FROM accounts WHERE id = ? AND {_NOT_TRASHED}",
                                                      (account_id,)))
                     if action == "checkin" else 0)
    checkin_done = 0
    for account_id in ids:
        row = db.one(f"SELECT id, alias, status FROM accounts WHERE id = ? AND {_NOT_TRASHED}", (account_id,))
        if not row:
            results.append({"id": account_id, "ok": False, "message": "账号不存在"})
            continue
        try:
            if action == "checkin":
                jitter(checkin_done, checkin_total)
                checkin_done += 1
                r = cs_run_checkin(account_id, wait_budget=checkin_retry.inline_wait_budget())
                ok = r.get("result") in ("ok", "already")
                results.append({"id": account_id, "alias": row["alias"], "ok": ok, "result": r.get("result"),
                                "gained_points": r.get("gained_points", 0),
                                "message": r.get("message", "")})
            elif action == "probe":
                r = creds.probe_account(account_id)
                results.append({"id": account_id, "alias": row["alias"], "ok": bool(r.get("ok")),
                                "result": r.get("result"), "message": r.get("message", "")})
            elif action in ("enable", "disable"):
                status = "active" if action == "enable" else "disabled"
                db.update("accounts", account_id, {"status": status})
                results.append({"id": account_id, "alias": row["alias"], "ok": True, "status": status,
                                "message": "已启用" if status == "active" else "已停用"})
            elif action == "delete":
                r = maintenance.soft_delete(account_id)
                results.append({"id": account_id, "alias": row["alias"], "ok": True, "message": r["message"]})
            elif action == "group":
                db.update("accounts", account_id, {"group_name": group})
                results.append({"id": account_id, "alias": row["alias"], "ok": True, "group_name": group,
                                "message": f"分组改为「{group}」" if group else "已移出分组"})
            elif action == "tags":
                db.update("accounts", account_id, {"tags": json.dumps(tags, ensure_ascii=False)})
                results.append({"id": account_id, "alias": row["alias"], "ok": True, "tags": tags,
                                "message": "标签已更新"})
        except Exception as e:          # 单个账号出错不影响其余账号
            results.append({"id": account_id, "alias": row["alias"], "ok": False,
                            "message": f"{type(e).__name__}: {e}"})
    done = sum(1 for r in results if r["ok"])
    return {"ok": done == len(results), "message": f"完成 {done}/{len(results)}", "data": results}


