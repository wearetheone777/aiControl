"""凭据活性探针：以「最后一次成功鉴权」为准，判断这份登录态还活着没有。

为什么（2026-12-27 WorkBuddy #33 / #67）：巡检只看 credential_issued_at / 令牌的到期时间，
两个已被服务端吊销的会话被报成「正常」——本地没过期不等于服务端还认它。Auth0 的 refresh rotation
带重用检测，判定重放就把整条 token family 吊销；吊销后继续拿旧 refresh 去续只会更糟。

判定分三种（与 adapters.authfail 同一套口径，不另立一套）：
- revoked（终态）：平台原文带 revoked / invalid_token / invalid_grant → 不再退避重试，台账写清真实原因；
- stale（疑似被吊销）：有效期未过，但连续 N 天没有一次成功鉴权 → 进巡检的告警项，要人工确认；
- transient（临时失败）：网络 / 5xx / 超时 → 这类才进重试队列。

「最后一次成功鉴权」复用已有的两张表，不改表结构：
- checkin_records（result in ok / already）：签到成功说明平台认了这枚令牌；
- action_records（result = 'ok'）：动作 / 续期成功同样是一次被平台认可的鉴权。
"""
from __future__ import annotations

import os
from datetime import datetime

from .. import config, db
from ..adapters import authfail

#: 连续多少天没有一次成功鉴权就判「疑似被吊销」。AICTRL_CRED_LIVENESS_DAYS 可改（0 = 关闭）。
DEFAULT_LIVENESS_DAYS = 3
LIVENESS_ENV = "AICTRL_CRED_LIVENESS_DAYS"
MAX_LIVENESS_DAYS = 90

#: 活性判定的几种状态 + unknown（信息不足）
ALIVE = "alive"
STALE = "stale"
REVOKED = "revoked"
TRANSIENT = "transient"
UNKNOWN = "unknown"
STATES = (ALIVE, STALE, REVOKED, TRANSIENT, UNKNOWN)

#: 人工动作要去哪台客户端、做什么。写不出来就退回平台官网（不写笼统的「需人工」）。
_CLIENT_HINT = {
    "workbuddy": ("WorkBuddy 客户端", "请在 WorkBuddy 客户端里退出登录后重新登录一次"),
    "qwenwork": ("千问办公客户端", "请在千问办公客户端里退出登录后重新登录一次"),
    "minimax": ("MiniMax Code 客户端", "请在 MiniMax Code 客户端里退出登录后重新登录一次"),
    "trae": ("Trae 客户端", "请在 Trae 客户端里退出登录后重新登录一次"),
    "qoder": ("Qoder 客户端", "请在 Qoder 客户端里退出登录后重新登录一次"),
    "youdao": ("有道龙虾客户端", "请在有道龙虾客户端里退出登录后重新登录一次"),
    "codearts": ("华为云控制台", "请到华为云控制台重新登录一次并更新凭据"),
    "officeace": ("OfficeAce 客户端", "请在 OfficeAce 客户端里退出登录后重新登录一次"),
}
_DEFAULT_HINT = ("该平台的官方客户端或官网", "请到该平台的官方客户端或官网重新登录一次")
#: 有些平台的人工动作不是「去客户端重新登录」：MiniMax 的根因是客户端切了号，去客户端重新登录修不好
_ACTION_TEXT = {
    "minimax": "请在面板里重做一次 MiniMax 设备授权（aiControl 自己发令牌，客户端切号不影响它）",
}


def effective_liveness_days(raw=None) -> float:
    """连续多少天没有成功鉴权要判「疑似被吊销」；0 = 关闭。

    环境变量写成了非数字时回落到默认值（与凭据前瞻的阈值同一写法）；超出范围照样报错。
    """
    if raw is not None:
        value = float(raw)
    else:
        env = os.environ.get(LIVENESS_ENV, "").strip()
        try:
            value = float(env) if env else float(DEFAULT_LIVENESS_DAYS)
        except ValueError:
            value = float(DEFAULT_LIVENESS_DAYS)
    if not (0 <= value <= MAX_LIVENESS_DAYS):
        raise ValueError(f"活性告警天数要在 0 到 {MAX_LIVENESS_DAYS} 之间（0 = 关闭），现在是 {value:g}")
    return value


def parse_ts(value) -> float:
    """秒 / 毫秒 / ISO → Unix 秒；不带时区的 ISO 按本地时间解释。"""
    if value is None or isinstance(value, bool) or value == "":
        return 0.0
    if isinstance(value, (int, float)):
        num = float(value)
        return num / 1000.0 if num > 1e11 else num
    text = str(value).strip()
    if not text:
        return 0.0
    try:
        num = float(text)
        return num / 1000.0 if num > 1e11 else num
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.timestamp()


def last_auth_ok(account_ids: list[int]) -> dict[int, str]:
    """每个账号最近一次「成功鉴权」的时刻（复用已有的表，不改表结构）。

    checkin_records 的 ok / already 与 action_records 的 ok 都算：签到成功说明平台认了这枚令牌，
    动作 / 续期成功同样是一次被平台认可的鉴权。
    """
    ids = [int(i) for i in account_ids]
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    rows = list(db.all(f"SELECT account_id, MAX(finished_at) AS at FROM checkin_records "
                       f"WHERE result IN ('ok', 'already') AND account_id IN ({marks}) GROUP BY account_id",
                       tuple(ids)))
    rows += list(db.all(f"SELECT account_id, MAX(finished_at) AS at FROM action_records "
                         f"WHERE result = 'ok' AND account_id IN ({marks}) GROUP BY account_id", tuple(ids)))
    out: dict[int, str] = {}
    for row in rows:
        aid, at = int(row["account_id"]), str(row["at"] or "")
        if not at:
            continue
        if aid not in out or parse_ts(at) > parse_ts(out[aid]):
            out[aid] = at
    return out


def last_auth_ok_at(account_id: int) -> str:
    """这个账号最近一次成功鉴权的时刻；从来没有过返回空串。"""
    return last_auth_ok([int(account_id)]).get(int(account_id), "")


def auth_clock(last_at: str, issued_at: str, now_ts: float) -> dict:
    """距最后一次成功鉴权多少天，以及这个天数是从哪个时刻起算的。

    起算点是「最后一次成功鉴权」与「凭据写入时刻」里较晚的那个（刚登录 / 刚换号的账号从写入时刻起算）。
    只给天数会让界面写出自相矛盾的「从未成功过 6 天前」——那 6 天其实是从凭据写入算起的，
    所以这里连起算点一起返回：anchor ∈ auth_ok / credential_issued，两个都没有时 days 为 None。
    """
    marks = []
    if last_at and parse_ts(last_at):
        marks.append((parse_ts(last_at), "auth_ok", last_at))
    if issued_at and parse_ts(issued_at):
        marks.append((parse_ts(issued_at), "credential_issued", issued_at))
    if not marks:
        return {"days": None, "anchor": "", "anchor_at": None}
    ts, anchor, at = max(marks, key=lambda mark: mark[0])
    return {"days": round((now_ts - ts) / 86400.0, 2), "anchor": anchor, "anchor_at": at}


def days_since_auth_ok(last_at: str, issued_at: str, now_ts: float) -> float | None:
    """距最后一次成功鉴权过了多少天（起算点见 auth_clock）。"""
    return auth_clock(last_at, issued_at, now_ts)["days"]


def liveness_reason(days, last_at: str, liveness_days: float = 0) -> str:
    """连续 N 天没有成功鉴权的原因文案；不构成告警时返回空串。"""
    if not liveness_days or days is None or days < liveness_days:
        return ""
    last = f"最后一次成功 {str(last_at)[:16].replace('T', ' ')}" if last_at else "从来没有成功过"
    return (f"连续 {int(days)} 天没有一次成功鉴权（{last}），令牌本地仍在有效期，疑似已被服务端吊销；"
            "请点「测试连接」确认")


def failure_evidence(a) -> dict | None:
    """最近一次带分类的鉴权失败（真实原因 + 平台原文）；没有就返回 None。"""
    from . import credential_service

    try:
        return credential_service.auth_failure_evidence(a)
    except Exception:
        return None


def manual_action(platform: str, state: str, *, days=None, last_at: str = "") -> dict:
    """人工动作提示：写清在哪台客户端、去做什么、做完要回来做什么。

    终态（被吊销）与疑似被吊销都要人处理，区别是终态必须重登（重试只会更糟）；临时失败不用人管。
    """
    key = str(platform or "").strip().lower()
    client, act = _CLIENT_HINT.get(key, _DEFAULT_HINT)
    act = _ACTION_TEXT.get(key, act)
    if state == REVOKED:
        label = (f"该账号已被服务端吊销（终态，不会自动重试）：{act}；"
                 "登录后回到本面板点「测试连接」，把新的登录态同步回来。")
        return {"action": "relogin", "client": client, "label": label}
    if state == STALE:
        label = (f"令牌本地还在有效期内，但连续 {int(days or 0)} 天没有一次成功鉴权，疑似已被服务端吊销；"
                 f"请在{client}里确认登录态是否还在用，若已失效就退出登录后重新登录一次，"
                 "再回到本面板点「测试连接」把新登录态同步回来。")
        return {"action": "confirm", "client": client, "label": label}
    if state == TRANSIENT:
        return {"action": "none", "client": "",
                "label": "最近一次失败是临时故障（网络 / 服务端 5xx / 超时），已按退避安排自动重试，不用人工处理。"}
    return {"action": "none", "client": "", "label": ""}


# ---------------------------------------------------------------- 重登引导（诊断到动作）
#: 步骤码：面板按码取文案（js/i18n.js 的 relogin_* 词条），客户端名与面板按钮名都写在文案里
STEP_CLIENT_RELOGIN = "client_relogin"                # 打开客户端，退出后重新登录（本人操作）
STEP_CLIENT_CHECK = "client_check"                   # 先去客户端确认登录态还在不在
STEP_PANEL_REIMPORT_LOCAL = "panel_reimport_local"   # 回面板：凭据 → 从本机客户端导入 → 导入
STEP_PANEL_BROWSER_LOGIN = "panel_browser_login"     # 回面板：凭据 → 浏览器登录 / 扫码登录
STEP_PANEL_PASTE = "panel_paste"                     # 回面板：凭据 → 填入新导出的登录态 → 保存并测试
STEP_EXTERNAL_READONLY = "external_readonly"         # 本处只读：不续期、不回写
STEP_PANEL_SYNC = "panel_sync"                       # 回面板点「测试」同步最新登录态
STEP_REEXPORT = "reexport"                           # 回原来的导出工具 / 备份重新导出
STEP_VERIFY = "verify_after_import"                  # 导入后 aiControl 自动做一次只读验证
STEP_AUTO_RETRY = "auto_retry"                        # 临时失败：不用人工，等退避后的自动重试
#: MiniMax 专属：先去客户端重新登录修不好（根因见第一步），改走本程序自己的设备授权
STEP_MINIMAX_ROOT_CAUSE = "minimax_root_cause"       # 根因：客户端切了号 → 导入的凭据不再代表原账号
STEP_MINIMAX_DEVICE_AUTH = "minimax_device_auth"     # 回面板：重做一次 MiniMax 设备授权（令牌与客户端无关）
#: 面板给的入口：reimport = 「重新导入登录态」（打开已有的凭据编辑器）；空串 = 不给（external 只读）
ENTRY_REIMPORT = "reimport"
#: 面板给的入口：device_auth = 直接发起一次设备授权（不经过「重新导入登录态」那一圈）
ENTRY_DEVICE_AUTH = "device_auth"
#: 「复制」按钮的标签码：客户端名 / 本机凭据文件路径（都只放能直接粘的文本，不放令牌）
COPY_CLIENT = "relogin_copy_client"
COPY_PATH = "relogin_copy_path"

# ---------------------------------------------------------------- 外部会话迁移（诊断到动作的第二种）
# external 来源的凭据里带 authFile 指针：只存了「本机客户端 auth 文件在哪」，本身不是 aiControl 的会话。
# 客户端切号 / 重新登录之后，那份快照就不再代表这个账号（2026-12-27 21:59 MiniMax 客户端切到 157 号，
# #38 的 150 号快照当场失效，签到与到期同步全挂）。修法不是让人再去客户端重登（照样会失效），
# 而是让这个账号换成本项目自己的登录：拿到 session_owner=aiControl 的会话，由本项目独立续期。
#: 面板给的入口：panel_login = 直接在这个账号上发起一次本项目自己的登录（设备码 / 浏览器登录由后端按平台定）
ENTRY_PANEL_LOGIN = "panel_login"
#: 迁移步骤码：面板按码取文案（js/i18n.js 的 migrate_* 词条）
MIGRATE_STEP_SNAPSHOT = "migrate_step_snapshot"      # 这份凭据只是客户端 auth 文件的只读快照
MIGRATE_STEP_LOGIN = "migrate_step_login"            # 在这个账号上做一次本项目自己的登录 / 授权
MIGRATE_STEP_DONE = "migrate_step_done"              # 迁移后的变化：来源变 local，可自动续期
MIGRATE_STEPS = (MIGRATE_STEP_SNAPSHOT, MIGRATE_STEP_LOGIN, MIGRATE_STEP_DONE)
#: 平台没有本项目自己的登录方式：如实说明，不给按钮（不假装能一键迁移）
MIGRATE_NO_LOGIN = "migrate_no_login"


def migrate_guide(platform: str, kind: str, *, has_login: bool = False, auth_file: bool = False) -> dict | None:
    """外部会话账号的「迁移到本项目登录」引导：把客户端导入的只读快照换成本项目自己的会话。

    为什么单独一份而不是塞进 relogin_guide：relogin_guide 回答的是「这个账号现在坏了，怎么修」，
    只在吊销 / 疑似吊销 / 临时失败时才给；迁移回答的是「这个账号现在还能用，但随时会因客户端切号报废」，
    活性正常时也该给。两者可以同时出现：坏掉的 external 账号既要知道怎么恢复，也要知道恢复成什么。

    参数全是只读判断，不联网、不改库、不代登录：
    - kind：凭据来源（services/session_source）；只有 external 需要迁移，local / import 返回 None。
      import 是手动粘贴的快照，本来就不指向客户端 auth 文件，换不了也不该催。
    - has_login：这个平台有没有本项目自己的登录方式（registry 的 login）。没有就如实说明、不给按钮。
    - auth_file：凭据里是否真带 authFile 指针（页面据此说清「这条为什么会被客户端切号带走」）。
    """
    if str(kind or "").strip().lower() != "external":
        return None
    can = bool(has_login)
    return {"kind": "external", "platform": str(platform or ""),
            "entry": ENTRY_PANEL_LOGIN if can else "",
            "available": can, "auth_file": bool(auth_file),
            "steps": list(MIGRATE_STEPS), "current": 0,
            "reason_code": "" if can else MIGRATE_NO_LOGIN}


def copy_targets(client: str, locations=None) -> list[dict]:
    """「复制」按钮能复制的东西：客户端名 + 本机凭据文件路径。

    只放能直接粘的文本（客户端名粘进开始菜单 / 搜索框，路径粘进文件管理器或客户端的导入框）；
    令牌 / 密钥 / Cookie 一律不放。路径由 adapters.local 的路径表给，这里不自己拼。
    """
    out: list[dict] = []
    if client:
        out.append({"code": COPY_CLIENT, "value": str(client)})
    for path in locations or ():
        text = str(path or "").strip()
        if text and all(item["value"] != text for item in out):
            out.append({"code": COPY_PATH, "value": text})
    return out


def relogin_guide(platform: str, state: str, kind: str, *, local_import: bool = False,
                  browser_import: bool = False, login: bool = False,
                  locations=None, failed_import_at: str = "") -> dict | None:
    """恢复步骤：按状态与凭据来源给到具体客户端、面板按钮（步骤码）和能一键复制的路径，面板按码取文案。

    三种状态各一套序列（终态不许出现「重试即可恢复」这种误导文案，重试只会更糟）：
    - revoked（已吊销，终态）：客户端重登 → 回面板重新导入 → 自动验证；
    - stale（疑似被吊销）：先去客户端确认登录态还在不在 → 回面板重新导入 → 自动验证；
    - transient（临时失败）：只有一步「等自动重试」，不给客户端、不给入口、不给复制目标。

    来源决定中间那步和入口：
    - local（本项目登录）：客户端重登 → 「凭据 → 从本机客户端导入」；平台不能从本机导入时改走
      「浏览器登录 / 扫码登录」，都不行就填入新凭据「保存并测试」。
    - external（外部会话）：去持有会话的客户端重登；本处只读、不续期、不回写，不给续期或重新导入入口，
      重登后回面板点「测试」同步。
    - import（导入快照）：回原来的导出工具 / 备份重新导出 → 回面板填入新凭据「保存并测试」。

    failed_import_at 非空表示「上一次重新导入的恢复验证没有通过」：面板会多说一句先回第 1 步，
    不谎称用户已经走到第 2 步。活性正常 / 判不了返回 None。只读、不联网、不改库、不代登录。
    """
    if state not in (REVOKED, STALE, TRANSIENT):
        return None
    if state == TRANSIENT:
        # 临时失败（网络 / 5xx / 超时）：不用人处理。让人去点按钮只会白跑一趟
        return {"kind": kind, "state": state, "client": "", "client_action": "",
                "steps": [STEP_AUTO_RETRY], "current": 0, "entry": "", "copy": [],
                "failed_import_at": "",
                "local_import": False, "browser_import": False, "login": False}
    if str(platform or "").strip().lower() == "minimax":
        # MiniMax 专属引导：去客户端重新登录修不好这个账号——根因是客户端切了号，从客户端导入的
        # 凭据代表的是另一个账号（2026-12-27 21:59 客户端切到 157 号，导入的凭据仍是 150 号）。
        # 唯一有效的路是本程序自己的设备授权：令牌与客户端无关，客户端再切号也不影响它。
        return {"kind": kind, "state": state, "client": "", "client_action": "",
                "steps": [STEP_MINIMAX_ROOT_CAUSE, STEP_MINIMAX_DEVICE_AUTH, STEP_VERIFY],
                "current": 0, "entry": ENTRY_DEVICE_AUTH, "copy": [],
                "failed_import_at": str(failed_import_at or ""),
                "local_import": bool(local_import), "browser_import": bool(browser_import),
                "login": bool(login)}
    client, act = _CLIENT_HINT.get(str(platform or "").strip().lower(), _DEFAULT_HINT)
    first = STEP_CLIENT_RELOGIN if state == REVOKED else STEP_CLIENT_CHECK
    if kind == "external":
        # 只读来源没有「重新导入」这一步：重登后靠「测试」同步，所以不给导入后的验证说明
        steps, entry = [first, STEP_EXTERNAL_READONLY, STEP_PANEL_SYNC], ""
    elif kind == "import":
        steps, entry = [STEP_REEXPORT, STEP_PANEL_PASTE, STEP_VERIFY], ENTRY_REIMPORT
    else:
        panel = (STEP_PANEL_REIMPORT_LOCAL if local_import
                 else STEP_PANEL_BROWSER_LOGIN if (browser_import or login) else STEP_PANEL_PASTE)
        steps, entry = [first, panel, STEP_VERIFY], ENTRY_REIMPORT
    # current 固定是第一步：账号此刻不可用，下一步永远是「先把客户端那边的登录态弄对」。
    # 导入后仍失败时由 failed_import_at 另说明，不把当前步往前挪来假装有进度。
    return {"kind": kind, "state": state, "client": client, "client_action": act,
            "steps": steps, "current": 0, "entry": entry,
            "copy": copy_targets(client, locations),
            "failed_import_at": str(failed_import_at or ""),
            "local_import": bool(local_import), "browser_import": bool(browser_import),
            "login": bool(login)}


def reason_for(state: str, *, days=None, last_at: str = "", evidence=None, liveness_days: float = 0) -> str:
    """面板与台账上写的那句「为什么」。"""
    ev = evidence or {}
    raw = str(ev.get("reason") or "").strip()
    if state == REVOKED:
        return (f"登录态已被服务端吊销（终态，不会自动重试）：{raw}" if raw
                else "登录态已被服务端吊销（终态，不会自动重试）")
    if state == STALE:
        return liveness_reason(days, last_at, liveness_days or DEFAULT_LIVENESS_DAYS)
    if state == TRANSIENT:
        return (f"最近一次鉴权失败是临时故障（可自动重试）：{raw}" if raw
                else "最近一次鉴权失败是临时故障（可自动重试）")
    if state == ALIVE:
        when = str(last_at)[:16].replace("T", " ")
        return f"最后一次成功鉴权：{when}（{days} 天前）" if when else "鉴权正常"
    return "还没有成功鉴权过，也没有失败记录，暂时判断不了活性"


def _assess_row(a, now_ts: float, last_at: str, liveness_days: float) -> dict:
    aid = int(a["id"])
    issued = str(a["credential_issued_at"] or "") if "credential_issued_at" in a.keys() else ""
    clock = auth_clock(last_at, issued, now_ts)
    days = clock["days"]
    evidence = failure_evidence(a) or {}
    kind = str(evidence.get("kind") or "")
    if kind == authfail.REVOKED:
        state = REVOKED                       # 平台原文说了算：终态
    elif liveness_days and days is not None and days >= liveness_days:
        state = STALE                         # 有效期未过却连续 N 天没有成功鉴权：疑似被吊销
    elif kind == authfail.TRANSIENT:
        state = TRANSIENT
    elif days is not None:
        state = ALIVE
    else:
        state = UNKNOWN
    reason = reason_for(state, days=days, last_at=last_at, evidence=evidence, liveness_days=liveness_days)
    return {
        "account_id": aid,
        "state": state,
        "liveness_days": liveness_days,
        "last_auth_ok_at": last_at or None,
        "days_since_auth_ok": days,
        # 天数的起算点：界面要据此说清「凭据写入 N 天」还是「N 天前鉴权过」，别写出「从未成功过 6 天前」
        "days_since_auth_ok_anchor": clock["anchor"] or None,
        "days_since_auth_ok_anchor_at": clock["anchor_at"],
        "reason": reason,
        "reason_code": f"liveness_{state}",
        "evidence": evidence or None,
        "failure_kind": kind,
        # 只有临时失败才进重试队列；被吊销是终态，越试越糟
        "retryable": kind == authfail.TRANSIENT,
        "terminal": state == REVOKED,
        "manual_action": manual_action(str(a["platform"] or ""), state, days=days, last_at=last_at),
    }


def assess(a, now=None) -> dict:
    """一个账号的活性判定（只读：不发请求、不改库、不发通知）。"""
    now_ts = (now or config.now()).timestamp()
    return _assess_row(a, now_ts, last_auth_ok_at(int(a["id"])), effective_liveness_days())


def assess_many(rows, now=None) -> dict[int, dict]:
    """批量判定：最后成功鉴权一次查完，再逐个给结论（账号列表 / 巡检都要用）。"""
    now_ts = (now or config.now()).timestamp()
    liveness_days = effective_liveness_days()
    last_map = last_auth_ok([int(r["id"]) for r in rows])
    return {int(a["id"]): _assess_row(a, now_ts, last_map.get(int(a["id"]), ""), liveness_days)
            for a in rows}
