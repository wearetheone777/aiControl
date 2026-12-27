"""登录态切换 API（P9）：客户端检出、当前登录、建档、切换、回滚、账号绑定。

接口（§3.9）：
  GET  /api/switcher/clients             检出哪些客户端、各自当前登录谁、已建档的账号
  GET  /api/switcher/preflight           只算不切的切换预检（要改写的文件、目标与当前账号、不会碰的会话库）
  GET  /api/switcher/zcode/provider-alignment   ZCode provider 对齐状态（只读巡检，不 apply）
  GET  /api/switcher/zcode/provider-dryrun      provider 家族/套餐对齐的「只算不写」预览（要改的键 + 不碰的文件）
  POST /api/switcher/snapshot            为当前登录的账号建档 {"client", "uid", "confirm": true}
  POST /api/switcher/switch              切换 {"client", "uid", "confirm": true}，返回每一步进度
  POST /api/switcher/rollback            一键回滚 {"client"}
  POST /api/switcher/bind                把建档的 uid 绑定到账号库的账号 {"client", "uid", "account_id"}

会关客户端、改客户端登录态文件的操作都要 confirm: true；只读接口（clients）不需要。

F76 补：会动客户端登录态的三件事（建档 / 切换 / 回滚）做完各记一行运行日志；面板上的分步进度照旧由 flow 给。
"""
from __future__ import annotations

from .. import db
from ..services import credential_watch, host, provider_dryrun, runlog, zcode_provider_check
from ..switcher import auto, flow, identity, locator, profiles, sync
from ..web import ApiError, endpoint, require_str

_ACTIONS = {"snapshot": "建档", "switch": "切换", "rollback": "回滚"}


def _logged(action: str, key: str, result: dict, uid: str = "") -> dict:
    """结果记一行运行日志：成功且中间没有告警记「信息」，失败或哪一步有告警记「警告」（和任务摘要一个口径）。"""
    problems = [step for step in result.get("steps", []) if step.get("status") in ("warn", "error")]
    target = f" → 账号 {uid}" if uid else ""
    line = f"客户端账号{_ACTIONS[action]}：{key}{target}；{result.get('message', '')}"
    (runlog.info if result.get("ok") and not problems else runlog.warn)("switcher", line)
    return result


@endpoint("/api/switcher/clients", admin=True)
def clients(request, body: dict):
    """这台机器上可切换的客户端、当前登录身份、已建档账号。"""
    if not host.capable("login_switch"):
        return {"supported": False, "reason": "这台设备不支持登录态切换", "clients": []}
    out = []
    for key, spec in locator.all().items():
        item = locator.public(spec)
        # 面板据此决定怎么引导：能自动列出账号的（百度搭子 / Trae / WorkBuddy）可以说「登录过的账号会自动出现」，
        # 列不出来的（ZCode 这类整份加密凭据文件，Qoder / 豆包 / CodeBuddy 这类只存当前账号）必须引导
        # 用户「先在客户端登录，再点建档」
        item["auto_accounts"] = auto.auto_accounts(key, spec)
        if item["installed"]:
            live = identity.probe(spec)
            item["current"] = live.as_dict()
            # 客户端内可切的账号：百度搭子读它自己的账号档案；Trae / WorkBuddy 读客户端里的
            # 登录记录与多账号数据（自动识别，不用手工建档也能直接点「切换」）
            item["profiles"] = identity.profiles_of(spec) or auto.discover(key, spec)
            item["marker"] = profiles.get_current(key)
            item["slots"] = sync.slots(key)
            # 面板账号列表只认这一份：同一个 uid 在 profiles 与 slots 里各出现一次时按 uid 合成
            # 一行（昵称 / 当前登录 / 登录态与快照 / 保存时间 / 绑定 / 切换入口），不再重复显示
            item["accounts"] = auto.merge_accounts(key, spec, live, item["profiles"], item["slots"],
                                                   marker=item["marker"])
        else:
            item["current"] = {"uid": "", "logged_in": False, "message": "客户端未安装"}
            item["profiles"] = []
            item["marker"] = profiles.get_current(key)
            item["slots"] = sync.slots(key)
            item["accounts"] = []
        out.append(item)
    return {"supported": True, "clients": sorted(out, key=lambda c: c["key"])}


_UID_HINT = "账号标识不合法：仅允许字母、数字、下划线、连字符，1~64 位"


def _uid_or_422(uid: str) -> str:
    """uid 会拼进快照路径：不合法的一律 422（不是 500，也不能让它写到快照目录外面）。"""
    if not profiles.uid_ok(uid):
        raise ApiError(422, _UID_HINT)
    return uid


@endpoint("/api/switcher/preflight", admin=True)
def preflight(request, body: dict):
    """只算不切的预检（dry-run）：面板点「切换」之前先看会发生什么。

    要改写的文件（整份替换的 4 个 + 键级合并的 1 个）、目标账号与它有几代快照、客户端当前登录谁、
    以及「会话库不会被碰」的声明（never_touch 的路径 + 当前大小 / mtime），都随返回给面板。
    GET /api/switcher/preflight?client=zcode&uid=...，参数放 JSON 体里也认；不写任何文件、不关不启客户端。
    """
    if not host.capable("login_switch"):
        raise ApiError(422, "这台设备不支持登录态切换")
    params = dict(body or {})
    params.update({name: value for name, value in request.query_params.items() if value != ""})
    key = str(params.get("client") or "").strip()
    if not key:
        raise ApiError(422, "client 不能为空")
    spec = locator.get(key)
    if spec is None:
        raise ApiError(404, f"没有这个客户端的定位配置：{key}")
    return flow.preflight(key, str(params.get("uid") or "").strip(), spec)


@endpoint("/api/switcher/zcode/provider-alignment", admin=True)
def zcode_alignment(request, body: dict):
    """ZCode provider 对齐状态（只读巡检）：一致 / 错位 / 无法判定，外加与命令行工具同口径的退出码。

    复用每日凭据前瞻里那次检查（services/credential_watch.provider_alignment_report）：只读本机客户端的
    配置与日志，不联网、不发通知、不写运行日志，更不 apply——要动手的去跑
    tools/check_zcode_provider_alignment.py --apply。面板 ZCode 卡片上的「重新检查」只调这一个接口。
    """
    return credential_watch.provider_alignment_report()


@endpoint("/api/switcher/zcode/provider-dryrun", admin=True)
def zcode_provider_dryrun(request, body: dict):
    """provider 家族/套餐对齐的「只算不写」预览：要改哪个文件、哪个键、当前值 → 目标值。

    GET /api/switcher/zcode/provider-dryrun?family=zai&kind=start-plan
    family 与 kind 都不给 → 按本机日志里的服务端额度自动选（与巡检同一个 judge_quota）。

    只读：不写任何文件，也没有 apply 入口——写盘只在切号流程里做。算不出来（配置缺失 / 读不出来）
    返回 422，而不是给一份「看起来没问题」的空清单。
    """
    params = dict(body or {})
    params.update({name: value for name, value in request.query_params.items() if value != ""})
    live = zcode_provider_check.default_live_dir()
    if live is None:
        raise ApiError(404, "没找到 ZCode 客户端的数据目录（客户端没装、或数据目录被挪走了）：没法预览")
    result = provider_dryrun.preview(live, family=str(params.get("family") or ""),
                                     kind=str(params.get("kind") or ""))
    if not result["ok"]:
        raise ApiError(422, str(result.get("reason") or "预览失败"))
    return result


@endpoint("/api/switcher/snapshot", methods=("POST",), admin=True)
def snapshot(request, body: dict):
    """为客户端当前登录的账号建档（会把客户端关掉再读，防止文件锁下拷贝缺文件）。"""
    if not host.capable("login_switch"):
        raise ApiError(422, "这台设备不支持登录态切换")
    key = require_str(body, "client")
    uid = _uid_or_422(require_str(body, "uid"))
    if body.get("confirm") is not True:
        raise ApiError(422, "建档要先关闭客户端（防止文件锁下拷贝出坏快照）：请确认后再提交")
    spec = locator.get(key)
    if spec is None:
        raise ApiError(404, f"没有这个客户端的定位配置：{key}")
    result = _logged("snapshot", key, flow.save_current(key, uid, spec), uid)
    if result["ok"] and body.get("account_id"):
        try:
            sync.bind_account(int(body["account_id"]), key, uid)
        except (TypeError, ValueError):
            raise ApiError(422, "account_id 必须是整数") from None
        except db.sqlite3.Error as e:
            raise ApiError(422, f"绑定账号失败：{e}") from None
    return result


@endpoint("/api/switcher/switch", methods=("POST",), admin=True)
def switch(request, body: dict):
    """切到指定账号：关闭 → 备份 → 清残留 → 还原 → 重启 → 校验，失败回滚。"""
    if not host.capable("login_switch"):
        raise ApiError(422, "这台设备不支持登录态切换")
    key = require_str(body, "client")
    uid = _uid_or_422(require_str(body, "uid"))
    spec = locator.get(key)
    if spec is None:
        raise ApiError(404, f"没有这个客户端的定位配置：{key}")
    result = flow.switch(key, uid, spec, confirm=body.get("confirm") is True)
    if body.get("confirm") is not True:
        # 没点确认的直接被拒，客户端没被碰过：不算一件事，不记
        return result
    if result.get("code") == "client_running":
        # 409：客户端在跑时写它的登录态会被内存里的旧值覆盖（ZCode 启动会重写 credentials.json）。
        # 只加这一个状态码，端点路径 / 入参 / 其它情形的返回体形状都没变。
        raise ApiError(409, result.get("message") or "客户端正在运行，请先退出客户端后再切换")
    return _logged("switch", key, result, uid)


@endpoint("/api/switcher/rollback", methods=("POST",), admin=True)
def rollback(request, body: dict):
    """把 last 快照还原回去并重启客户端（一键回滚到上一个账号）。"""
    if not host.capable("login_switch"):
        raise ApiError(422, "这台设备不支持登录态切换")
    key = require_str(body, "client")
    spec = locator.get(key)
    if spec is None:
        raise ApiError(404, f"没有这个客户端的定位配置：{key}")
    return _logged("rollback", key, flow.rollback(key, spec))


@endpoint("/api/switcher/bind", methods=("POST",), admin=True)
def bind(request, body: dict):
    """把已建档的快照绑定到账号库里的账号（面板上选一个账号）。"""
    key = require_str(body, "client")
    uid = _uid_or_422(require_str(body, "uid"))
    try:
        account_id = int(body.get("account_id"))
    except (TypeError, ValueError):
        raise ApiError(422, "account_id 必须是整数") from None
    if db.one("SELECT id FROM accounts WHERE id = ?", (account_id,)) is None:
        raise ApiError(404, "账号不存在")
    spec = locator.get(key)
    if spec is None:
        raise ApiError(404, f"没有这个客户端的定位配置：{key}")
    if not profiles.probe(key, uid)["exists"] and not identity.has_profile(spec, uid):
        raise ApiError(404, f"账号 {uid} 在这个客户端下没有快照，请先建档")
    sync.bind_account(account_id, key, uid)
    return {"ok": True, "message": f"已绑定到账号 #{account_id}", "slots": sync.slots(key)}
