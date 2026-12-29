"""账号的凭据服务：测试连接、手动续期、凭据状态。都是只读或只影响凭据本身，不产生签到记录。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from .. import config, db, security
from ..adapters import authfail
from ..adapters.base import AdapterResult
from ..adapters.credentials import (OWNER_AICONTROL, OWNER_EXTERNAL, days_left, identity_claims, jwt_exp,
                                    session_owner_markers, session_owner_of, timestamp)
from . import channel_service, checkin_service as cs, session_source, session_writers

#: 续期 / 鉴权失败原证在 action_records 里的动作名（凭据面板从这里读「真实原因」）
RENEW_ACTION = "credential_renew"
#: 续期「被跳过」的结果码：另一个进程刚刷新过 / 正在刷新。不算失败、不进重试队列（巡视与前瞻都按退避跳过计）
RENEW_SKIP_CODES = ("refreshed_elsewhere", "refresh_busy")
#: 终态凭据拒绝续期时的结果码：已被服务端吊销，不再自动重试（面板 / 巡检据此识别，不进重试队列）
TERMINAL_CODE = "revoked_terminal"
#: 重新导入登录态后的恢复验证在台账里的 trigger 标记（与巡检续期同一张表，靠 trigger 区分）
REIMPORT_TRIGGER = "reimport_verify"
#: 续期行里逐次留痕的条数上限（cred_renew_stats 统计成功率的数据源）。
#: 为什么要留痕：同一账号同一天原地更新一行，attempts 只是计数、result 只留最后一次，
#: 靠它们算不出「这天试了 3 次成功 1 次」，也就统计不了续期成功率。
ATTEMPT_HISTORY_LIMIT = 40
#: 留痕里平台原文摘要的长度（与台账 message 的 300 分开：留痕要按天乘 40 条，短一些）
ATTEMPT_MESSAGE_LIMIT = 160


def _adapter(a):
    return channel_service.build(a, dry_run=True)


def credential_fields(credential: str, default_owner: str | None = None) -> dict:
    """账号表里"存了一份新凭据"该写的字段：密文 + 写入时刻。

    时刻是 F16 的令牌年龄起点（刷新令牌满 N 天就主动续一次）；空凭据只清值，不刷时间，
    免得把"删掉凭据"记成"刚拿到新令牌"。

    default_owner 给定时按来源把凭据标成 session_owner（白名单）：aiControl 自己登录 /
    扫码拿到的会话标 aiControl；外部导入（客户端 / wb2api / 手动粘贴 / 备份还原）标 external。
    没有 source 的调用（续期合并、昵称等字段修补）保持原样，不覆盖已有所有权。

    凭据来源类型（session_source）只盖有把握的两种：本项目登录拿到的一定是 local，带外部指针
    （authFile / externalSession）的一定是 external；粘贴进来的快照不臆断，读取时按平台策略判
    （见 session_source.source_kind）。
    """
    if not credential:
        return {"credential_ref": ""}
    if default_owner in (OWNER_AICONTROL, OWNER_EXTERNAL):
        try:
            parsed = json.loads(credential)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            auth = parsed.get("auth") if isinstance(parsed.get("auth"), dict) else {}
            markers = any(source.get(key) for source in (parsed, auth)
                          for key in ("externalSession", "authFile"))
            owner = OWNER_EXTERNAL if (default_owner == OWNER_EXTERNAL or markers) else OWNER_AICONTROL
            changed = False
            if str(parsed.get("session_owner") or "").strip() != owner:
                parsed["session_owner"] = owner
                changed = True
            kind = (session_source.EXTERNAL if markers
                    else (session_source.LOCAL if default_owner == OWNER_AICONTROL else ""))
            if kind and str(parsed.get(session_source.SOURCE_KEY) or "") != kind:
                parsed[session_source.SOURCE_KEY] = kind
                changed = True
            if changed:
                credential = json.dumps(parsed, ensure_ascii=False)
    return {"credential_ref": security.encrypt(credential), "credential_issued_at": db.now()}


def session_owner(a) -> str:
    """账号凭据的会话归属（白名单）：只有 aiControl 才允许续期，老凭据 / 外部导入一律 external。"""
    return session_owner_of(_load(a))


def _public(res) -> dict:
    """给接口用的结果：不带要回写的凭据。"""
    return {"ok": res.result == "ok", "result": res.result, "message": res.message, "code": res.code,
            "data": {k: v for k, v in res.detail.items() if k != "credential_update"}}


def _keep(a, res) -> None:
    if res.detail.get("credential_update"):
        notes = cs.save_credential(a, res.detail["credential_update"])
        if notes:
            res.detail["snapshot"] = notes


def _mark(a, res) -> None:
    """登录态确实失效才标记 expired；恢复后（测试通过）自动改回 active，不让账号一直卡在失效状态。"""
    if res.result == "no_session" and not res.session_valid:
        db.update("accounts", a["id"], {"status": "expired"})
    elif res.result == "restricted":
        db.update("accounts", a["id"], {"status": "restricted"})
    elif res.result == "ok":
        db.update("accounts", a["id"], {"status": "active"})


def probe_account(account_id: int) -> dict:
    """测试连接：查登录态（只读），通过后再查余额。不签到、不写签到记录。"""
    a = cs.get_account(account_id)
    if not a:
        raise LookupError(account_id)
    adapter = _adapter(a)
    res = adapter.probe()
    _keep(a, res)
    _mark(a, res)
    out = _public(res)
    if res.result == "ok" and a["platform"] == "doubao":
        # 豆包账号资料里有真实昵称：测试连接通过时顺手抓一次并保存（失败不影响探活结果）
        try:
            from . import nickname_service
            nickname_service.refresh_account(account_id)
        except Exception:
            pass
    if res.result == "ok":
        balance = adapter.balance()
        _keep(a, balance)
        if balance.result == "ok":
            out["data"]["points"] = balance.points_after
    return out


def refresh_account(account_id: int) -> dict:
    """手动续期（唯一入口）：用 refreshToken 换新 accessToken，新凭据写回账号。

    按凭据来源类型走：只读来源（external / import）在类型层面就没有 refresh——这里直接拒绝、不构造适配器、
    不发任何请求；本项目自己的会话（local）才交给 LocalSource.refresh。续期归属不在 aiControl 时同样拒绝：
    客户端正登录着同一份会话 / 凭据与客户端快照同一条会话 / 从外部工具收编的共享会话，轮换都会把
    另一边的会话顶掉。

    两层锁：进程内账号线程锁把本进程的并发续期串行化；跨进程文件锁（locks.process_lock）把「面板 +
    定时任务 + CLI」串行化——等锁的进程拿到锁后先看凭据是不是刚被别的进程换过，是就复用、不再发请求。
    """
    if not cs.get_account(account_id):
        raise LookupError(account_id)
    from . import locks
    with locks.account_lock(account_id):
        issued_before = _issued_at(account_id)
        try:
            with locks.process_lock(account_id):
                return _refresh_under_lock(account_id, issued_before)
        except locks.LockBusy as busy:
            # 另一个进程正拿着这个账号在刷新 / 写入：跳过——不算失败、不进重试队列
            return {"ok": False, "result": "skipped", "code": "refresh_busy", "message": str(busy), "data": {}}


def _issued_at(account_id: int) -> str:
    row = db.one("SELECT credential_issued_at FROM accounts WHERE id = ?", (int(account_id),))
    return str(row["credential_issued_at"] or "") if row else ""


def _refresh_under_lock(account_id: int, issued_before: str) -> dict:
    """拿着账号的进程内锁与跨进程锁执行续期判定（refresh_account 的主体）。"""
    a = cs.get_account(account_id)
    if not a:
        raise LookupError(account_id)
    source = session_source.for_account(a)
    if a["credential_ref"] and not source.can_refresh:
        if (session_owner_markers(_load(a) or {}) or {}).get("authFile"):
            # 客户端托管的 authFile 指针：点了也不真发 refresh，明确告诉用户该去客户端续、我们只同步
            return _public(AdapterResult(
                result="no_entry", code="refresh_managed_by_client",
                message="这份登录态由本机客户端（如 MiniMax Code）持有并自动续期，aiControl 只读同步、"
                        "不代刷 refreshToken；请在客户端确认已登录后点「测试连接」重新读取最新令牌，"
                        "客户端也已退出时才需本人重登"))
        why = ("外部 / 导入的会话，只读不刷新" if session_owner(a) != OWNER_AICONTROL
               else "客户端正用着 / 与客户端快照同一会话 / 外部工具共享会话")
        return _public(AdapterResult(result="no_entry", code="renewal_not_ours",
                                     message=f"这份登录会话不归 aiControl 续期（{why}），已跳过"))
    if a["credential_ref"] and terminal_revoked(a):
        # 终态：已被服务端吊销的凭据不再自动续期——拿旧 refreshToken 再试只会更糟；只能本人重新登录后重新导入
        evidence = auth_failure_evidence(a) or {}
        return _public(AdapterResult(
            result="no_entry", code=TERMINAL_CODE,
            message="这份登录态已被服务端吊销（终态），aiControl 不再自动续期，也不会拿旧令牌再试；"
                    "请重新登录后重新导入登录态，导入时会自动做一次只读验证"
                    + (f"（平台原文：{evidence['reason']}）" if evidence.get("reason") else "")))
    contested = session_writers.summary(a) if a["credential_ref"] else {"read_only": False}
    if contested["read_only"]:
        # 单写多读：同一账号还有另一个写者。本处只读——不续期、不发任何请求，也不进重试队列
        return _public(AdapterResult(
            result="no_entry", code=session_writers.READ_ONLY_CODE,
            message=f"{contested['read_only_reason']}；不续期、不发请求，由持有该会话的一方续期",
            detail={"read_only": True, "consumer_count": contested["consumer_count"],
                    "holders": contested["holders"]}))
    if a["credential_ref"] and not channel_service.refresh_allowed_for(a):
        why = "客户端正用着 / 与客户端快照同一会话 / 外部工具共享会话"
        return _public(AdapterResult(result="no_entry", code="renewal_not_ours",
                                     message=f"这份登录会话不归 aiControl 续期（{why}），已跳过"))
    issued_now = str(a["credential_issued_at"] or "") if "credential_issued_at" in a.keys() else ""
    if issued_before and issued_now and issued_now != issued_before:
        # 等锁期间另一个进程已经续过并写回了新凭据：复用它，不再拿（已轮换的）旧 refreshToken 续第二次
        return {"ok": False, "result": "skipped", "code": "refreshed_elsewhere",
                "message": "另一个进程刚刷新过这个账号，复用它写回的新凭据，不重复续期", "data": {}}
    return source.refresh(account_id)


def _refresh_owned(account_id: int) -> dict:
    """LocalSource.refresh 的落地实现：调用方（refresh_account）已经持有账号锁、校验过来源与归属。"""
    a = cs.get_account(account_id)
    if not a:
        raise LookupError(account_id)
    adapter = _adapter(a)
    action = getattr(adapter, "refresh", None)
    res = action() if action else AdapterResult(
        result="no_entry", message=f"{adapter.platform_name} 不支持自动续期，请在客户端重新登录后更新凭据")
    _keep(a, res)
    _mark(a, res)
    if res.result != "ok" and res.detail.get("auth_failure"):
        # 平台拒绝 / 临时失败的原文落一条续期记录：凭据面板显示「真实原因」靠它，不再只剩一句笼统文案。
        # 没有明确分类的失败不落，沿用巡视自己的计数；记录归属由 record_renew_attempt 跟随账号属主
        record_renew_attempt(a["id"], False, res.result, res.code, res.message,
                             detail={k: v for k, v in res.detail.items() if k != "credential_update"})
    return _public(res)


def access_token_expired(cred: dict | None, now=None) -> bool:
    """按本地到期时间（凭据里的 expiresAt，没有就看 accessToken 的 JWT exp）判定已经过期。"""
    if not isinstance(cred, dict):
        return False
    auth = cred.get("auth") if isinstance(cred.get("auth"), dict) else cred
    expires_at = timestamp(auth.get("expiresAt") or auth.get("expires_at"))
    if not expires_at:
        token = auth.get("accessToken") or auth.get("token") or ""
        expires_at = jwt_exp(token) if isinstance(token, str) else 0
    return bool(expires_at) and expires_at <= (now or config.now()).timestamp()


def classify_failure(out: dict | None, account_id: int | None = None, *,
                     access_expired: bool | None = None) -> str:
    """一次续期 / 鉴权失败属于哪一类（transient / revoked / expired；没失败返回空串），见 adapters.authfail。

    access_expired 没给、但给了 account_id：按这个账号凭据的本地到期时间判「已过期」。
    """
    if access_expired is None:
        a = cs.get_account(account_id) if account_id else None
        access_expired = access_token_expired(_load(a)) if a else False
    return authfail.classify_failure(out, access_expired=bool(access_expired))


def _attempt_history(detail_json, entry: dict) -> list:
    """把这次尝试追加到续期行的逐次留痕里（老行没有 history 键就从空表开始），只留最近 ATTEMPT_HISTORY_LIMIT 条。

    留痕只放脱敏后的结论字段（时刻 / 成败 / 结论码 / 触发者 / 平台原文摘要），不放任何令牌：
    写库前还会整体过一遍 runlog.redact_deep。
    """
    previous = db.loads(detail_json, {}) if detail_json else {}
    history = previous.get("history") if isinstance(previous, dict) else None
    items = [item for item in (history or []) if isinstance(item, dict)]
    items.append(entry)
    return items[-ATTEMPT_HISTORY_LIMIT:]


def record_renew_attempt(account_id: int, ok: bool, result: str, code: str, message: str, *,
                         detail: dict | None = None, trigger: str = "credential_patrol",
                         now_dt: datetime | None = None) -> None:
    """把一次续期 / 鉴权失败的原证写进 action_records（同日同账号原地更新 attempts，遵守表的唯一约束）。

    只带分类、平台原文（已脱敏、截断）和一句说明，不带令牌。
    另在 detail_json.history 里追加这次的逐次留痕（at / ok / result / code / trigger / message），
    续期成功率统计（services/cred_renew_stats）只认这份留痕：attempts 列只是计数、result 只留最后一次。
    """
    from . import runlog

    now_dt = now_dt or config.now()
    todays = now_dt.date().isoformat()
    stamp = now_dt.isoformat(timespec="microseconds")
    info = {k: v for k, v in (detail or {}).items() if k != "credential_update"}
    account = db.one("SELECT owner_id FROM accounts WHERE id = ?", (int(account_id),))
    payload = {**info, "message": runlog.redact(str(message or ""))[:300], "ok": bool(ok), "trigger": trigger}
    existing = db.one(
        "SELECT id, attempts, detail_json FROM action_records WHERE account_id = ? AND checkin_date = ? "
        "AND action = ? AND target = ''",
        (int(account_id), todays, RENEW_ACTION))
    entry = {"at": stamp, "ok": bool(ok), "result": str(result or ""), "code": str(code or "")[:40],
             "trigger": trigger, "message": runlog.redact(str(message or ""))[:ATTEMPT_MESSAGE_LIMIT]}
    payload["history"] = _attempt_history(existing["detail_json"] if existing else "", entry)
    detail_json = json.dumps(runlog.redact_deep(payload), ensure_ascii=False)
    owner = int((account["owner_id"] if account and "owner_id" in account.keys() else 0) or 0)
    with db.owner_scope(owner):                  # 记录归属跟随账号属主，多用户下不产生孤儿行
        if existing:
            db.update("action_records", int(existing["id"]), {
                "result": result, "code": str(code or "")[:40], "attempts": int(existing["attempts"] or 1) + 1,
                "detail_json": detail_json, "finished_at": stamp})
        else:
            db.insert("action_records", {
                "account_id": int(account_id), "checkin_date": todays, "action": RENEW_ACTION, "target": "",
                "result": result, "gained_points": 0, "writes": 0, "attempts": 1,
                "code": str(code or "")[:40], "detail_json": detail_json,
                "started_at": stamp, "finished_at": stamp})


def auth_failure_evidence(a) -> dict | None:
    """凭据面板要显示的「最近一次鉴权失败的真话」。

    从续期记录（action_records）与签到记录（checkin_records）里取最近一条带分类的失败；
    失败之后换过凭据（credential_issued_at 更晚）就不再显示旧的——换了凭据多半已经重新登录。
    """
    from . import runlog

    if "id" not in a.keys():
        return None
    issued = _parse_dt(a["credential_issued_at"]) if "credential_issued_at" in a.keys() else None
    rows = list(db.all(
        "SELECT 'renew' AS src, finished_at, result, code, detail_json FROM action_records "
        "WHERE account_id = ? AND action = ? ORDER BY id DESC LIMIT 8", (a["id"], RENEW_ACTION)))
    rows += list(db.all(
        "SELECT 'checkin' AS src, finished_at, result, code, detail_json FROM checkin_records "
        "WHERE account_id = ? ORDER BY id DESC LIMIT 8", (a["id"],)))
    best = None
    for row in rows:
        detail = db.loads(row["detail_json"], {}) or {}
        kind = str(detail.get("auth_failure") or "")
        at = _parse_dt(row["finished_at"])
        if kind not in authfail.KINDS or at is None:
            continue
        if issued is not None and at < issued:
            continue
        if best is None or at > best[0]:
            best = (at, row, detail)
    if best is None:
        return None
    at, row, detail = best
    reason = (detail.get("platform_error_description") or detail.get("platform_error")
              or detail.get("message") or "")
    return {"kind": detail["auth_failure"], "reason": runlog.redact(str(reason))[:200], "at": at.isoformat(timespec="seconds"),
            "source": row["src"], "refresh_attempted": bool(detail.get("refresh_attempted")),
            "http_status": detail.get("http_status") or None,
            # 这次失败是谁触发的：reimport_verify =「重新导入登录态后的恢复验证」。
            # 面板据此说清「上次重新导入仍未通过」，而不是让用户以为自己还没试过。
            "trigger": str(detail.get("trigger") or "")}


# ---------------------------------------------------------------- 终态：已被吊销的凭据禁止自动 refresh
def terminal_revoked(a) -> bool:
    """这份凭据是不是已被服务端吊销的终态：最近一次带分类的失败是 revoked，且之后没换过凭据。

    终态禁止任何自动 refresh——巡视挑不挑它、手动续期拒不拒、适配器内部拿旧 refreshToken 换不换新，
    三处都先看这里。重新导入后 credential_issued_at 更新，旧失败自动作废，终态解除。
    """
    if not a["credential_ref"]:
        return False
    return (auth_failure_evidence(a) or {}).get("kind") == authfail.REVOKED


# ---------------------------------------------------------------- 重新导入：身份校验 + 恢复验证
class IdentityMismatch(ValueError):
    """要导入的登录态与账号现有的不是同一个账号（防串号）。"""


def identity_mismatch(account_id: int, credential: str) -> dict | None:
    """重新导入前的身份校验：新登录态与该账号现有凭据里认出的身份（uid / account_id / JWT sub）必须有交集。

    两边都认得出身份、却完全不相交 → 不是同一个账号，返回 {"old": [...], "new": [...]} 供接口说明原因；
    同一个账号，或有一边认不出身份（老凭据、只有 token 的平台）→ None（没有依据说它不是同一个账号，不拦）。
    只读、不联网、不写库。
    """
    a = cs.get_account(account_id)
    old = identity_claims(_load(a) or {}) if a else set()
    try:
        parsed = json.loads(credential or "")
    except ValueError:
        parsed = None
    new = identity_claims(parsed)
    if old and new and not (old & new):
        return {"old": sorted(old), "new": sorted(new)}
    return None


def assert_same_identity(account_id: int, credential: str) -> None:
    """重新导入进来的登录态必须是这个账号本人的：不是同一个账号就拒绝（抛 IdentityMismatch），在写库之前调。"""
    diff = identity_mismatch(account_id, credential)
    if not diff:
        return
    a = cs.get_account(account_id)
    alias = a["alias"] if a else ""
    raise IdentityMismatch(
        f"导入的登录态与账号 #{account_id}（{alias}）不是同一个账号："
        f"当前条目是 {' / '.join(diff['old'])}，要导入的是 {' / '.join(diff['new'])}；已拒绝，没有写入任何内容。"
        "请在客户端切回原账号重新登录后再导入；确实要加另一个账号，请用「添加账号」新建条目")


def needs_reimport_verify(a) -> bool:
    """导入前这个账号是不是正处在登录失效 / 已吊销 / 疑似被吊销：是的话，导入后要做一次恢复验证。"""
    if not a or str(a["status"] or "") == "expired":
        return bool(a)
    from . import credential_probe
    return credential_probe.assess(a)["state"] in (credential_probe.REVOKED, credential_probe.STALE)


def verify_reimport(account_id: int, *, was_expired: bool = False) -> dict:
    """恢复验证：重新导入登录态后主动做一次只读鉴权探针，结果写回台账（与续期同一张 credential_renew）。

    - 探针通过：账号状态回 active（probe_account 自己标），台账落一条 ok →「最后成功鉴权」就是这一刻；
    - 仍失败：状态退回导入前的失效状态（was_expired → expired），台账落失败原证（分类 + 平台原文），
      终态保留——之后巡视不再自动续期它；返回里 ok=False，绝不把失败静默当成成功。
    不签到、不代登录、不带令牌。
    """
    out = probe_account(account_id)
    ok = bool(out.get("ok"))
    kind = "" if ok else classify_failure(out, account_id)
    data = out.get("data") or {}
    if ok:
        record_renew_attempt(account_id, True, "ok", "", "重新导入登录态后的恢复验证通过", trigger=REIMPORT_TRIGGER)
    else:
        detail = {k: data.get(k) for k in ("auth_failure", "platform_error", "platform_error_description", "http_status")
                  if data.get(k) not in (None, "")}
        if kind and "auth_failure" not in detail:
            detail["auth_failure"] = kind
        record_renew_attempt(account_id, False, str(out.get("result") or "failed"), str(out.get("code") or ""),
                             str(out.get("message") or ""), detail=detail, trigger=REIMPORT_TRIGGER)
        if was_expired:
            # 不假装恢复：导入前就是失效状态，验证没过就还是失效，等用户点「测试」或再导入一次
            db.update("accounts", account_id, {"status": "expired"})
    return {"ok": ok, "result": out.get("result"), "code": out.get("code"), "message": out.get("message"),
            "failure_kind": kind,
            "platform_error": data.get("platform_error_description") or data.get("platform_error") or "",
            # 平台自己给的错误码与 HTTP 状态：面板的「失败原因（展开）」里和原文一起显示，追因时不用翻日志
            "platform_error_code": str(data.get("platform_error") or ""),
            "http_status": data.get("http_status") or None,
            "recorded": True, "verified_at": config.now().isoformat(timespec="seconds")}


def _load(a) -> dict | None:
    """解密并解析账号凭据；没有设置或解析不了返回 None。"""
    if not a["credential_ref"]:
        return None
    try:
        cred = json.loads(security.decrypt(a["credential_ref"]) or "")
    except ValueError:
        return None
    return cred if isinstance(cred, dict) else None


def _can_refresh(cred: dict) -> bool:
    """凭据里带了续期令牌：accessToken 到期时适配器会自动换新。"""
    auth = cred.get("auth") if isinstance(cred.get("auth"), dict) else {}
    return any(source.get(key) for source in (cred, auth) for key in ("refresh_token", "refreshToken"))


def _client_managed_cred(cred: dict) -> bool:
    """客户端 auth 文件指针型凭据：令牌由客户端轮换，库内只是上次同步的快照。"""
    return bool((session_owner_markers(cred) or {}).get("authFile"))


def _refresh_expiry(cred: dict) -> int:
    """续期令牌自己的到期时间（JWT 里读 exp）。续期令牌一失效，账号就得重新登录。"""
    auth = cred.get("auth") if isinstance(cred.get("auth"), dict) else {}
    for source in (cred, auth):
        for key in ("refresh_token", "refreshToken"):
            token = source.get(key)
            if isinstance(token, str) and token:
                exp = jwt_exp(token)
                if exp:
                    return int(exp)
    return 0


def credential_status(a, now: float | None = None) -> dict:
    """凭据是否已设置、哪个版本、距过期多少天。不返回凭据本身。

    now：计算「还有几天」的基准时刻（Unix 秒）。不传就读墙钟；日报这类已经把「现在」
    冻结的调用方必须传，否则渲染结果会随真实日期漂移。
    """
    out = {"has_credential": bool(a["credential_ref"]), "edition": None, "expires_in_days": None,
           "renewable": False, "refresh_expires_in_days": None}
    cred = _load(a)
    if cred is None:
        return out
    out["edition"] = cred.get("edition") or None
    # 托管账号的「续期」归客户端：不能被算成 aiControl 可自动续期，也不能按库内快照报过期
    out["renewable"] = _can_refresh(cred) and not _client_managed_cred(cred)
    auth = cred.get("auth") if isinstance(cred.get("auth"), dict) else cred
    # 过期时间优先看凭据里记下的（秒 / 毫秒 / ISO 都认）；没有再从 JWT 里读
    expires_at = timestamp(auth.get("expiresAt") or auth.get("expires_at"))
    if not expires_at:
        token = auth.get("accessToken") or auth.get("token") or ""
        expires_at = jwt_exp(token) if isinstance(token, str) else 0
    out["expires_in_days"] = days_left(float(expires_at), now)
    refresh_at = _refresh_expiry(cred)
    out["refresh_expires_in_days"] = days_left(float(refresh_at), now) if refresh_at else None
    return out


def expiry_risk_detail(a, now: float | None = None) -> dict | None:
    """要提醒的凭证风险：{"days_left", "kind"}；不需要提醒返回 None。

    kind=access 是没有续期令牌、accessToken 到期就彻底失效；
    kind=refresh 是虽然能自动续期，但续期令牌本身也有寿命，它一过期同样要重新登录。
    """
    cred = _load(a)
    if cred is None:
        return None
    if _client_managed_cred(cred):
        return None          # 客户端自己轮换令牌：库内快照的到期时间不能拿来报警
    if _can_refresh(cred):
        refresh_days = credential_status(a, now)["refresh_expires_in_days"]
        return {"days_left": refresh_days, "kind": "refresh"} if refresh_days is not None else None
    days = credential_status(a, now)["expires_in_days"]
    return {"days_left": days, "kind": "access"} if days is not None else None


def expiry_risk(a, now: float | None = None) -> int | None:
    """快过期、过期后签到会失败的凭证，距过期还有多少天（accessToken 或续期令牌，取实际会失效的那个）。"""
    risk = expiry_risk_detail(a, now)
    return risk["days_left"] if risk else None


# ---------------------------------------------------------------- F16 按令牌年龄续期
# 续期令牌多数是"30 天内没用就作废"或"每次轮换都有寿命"：等 accessToken 过期再续风险太大，
# 满 15 天就主动换一次，让刷新令牌始终保持在年轻状态。每 6 小时巡视一遍。
DEFAULT_RENEW_AGE_DAYS = 15
DEFAULT_PATROL_HOURS = 6
# F125：续期令牌自己的寿命进窗口就提前续（借鉴 wb2api 的 keepalive_refresh_window=168h）。
# WorkBuddy 发的是 30 天的 Offline 令牌；只看"凭据写入满 15 天"会漏掉刚导入但令牌快过期的情况。
DEFAULT_REFRESH_WINDOW_DAYS = 7
# P1-3：连续失败退避 1h → 2h → 4h → 8h → 12h（封顶）；连续失败 N 次发一次通知
RENEW_BACKOFF_BASE_SECONDS = 3600
RENEW_BACKOFF_MAX_SECONDS = 12 * 3600
RENEW_FAIL_NOTIFY_THRESHOLD = 3


def credential_age_days(a, now=None) -> float | None:
    """凭据（含续期令牌）写入 / 续期到现在多少天。

    优先用 credential_issued_at；老账号没有这个值（补列前的数据）回落到 created_at，
    两个都没有就返回 None——"算不出来"比"当成 0 天"安全，不会平白触发一次续期。
    """
    keys = a.keys()
    issued = a["credential_issued_at"] if "credential_issued_at" in keys else None
    base = issued or (a["created_at"] if "created_at" in keys else None)
    if not base:
        return None
    try:
        started = datetime.fromisoformat(str(base).replace(" ", "T"))
    except ValueError:
        return None
    current = now or config.now()
    return round(max(0.0, (current - started).total_seconds() / 86400), 2)


def _refresh_window_days(window_days: int | None = None) -> int:
    if window_days is not None:
        return max(int(window_days), 0)
    try:
        from . import settings as _settings
        return max(int(_settings.get("credential_refresh_window_days") or 0), 0)
    except Exception:
        return DEFAULT_REFRESH_WINDOW_DAYS


def _in_refresh_window(cred: dict, now, window_days: int) -> bool:
    """续期令牌的 JWT exp 落在窗口内：再不续，令牌本身就过期，账号只能重新登录。"""
    if window_days <= 0:
        return False
    exp = _refresh_expiry(cred)
    if not exp:
        return False
    return exp - float((now or config.now()).timestamp()) <= window_days * 86400


def renew_candidates(age_days: int = DEFAULT_RENEW_AGE_DAYS, now=None,
                     window_days: int | None = None) -> list[dict]:
    """该主动续期的账号：启用中、有凭据、凭据里带续期令牌、不归客户端管，且满足任一条：

    - 凭据写入满 N 天（F16 的令牌年龄）；
    - 续期令牌自己的到期时间进入窗口（F125，默认 7 天）——刚导入/刚登录的老令牌也会被提前续掉。
    """
    window = _refresh_window_days(window_days)
    out = []
    for a in db.all("SELECT * FROM accounts WHERE status = 'active' AND credential_ref != '' ORDER BY id"):
        if not channel_service.refresh_allowed_for(a):
            continue                      # 客户端正在登录：续期归客户端
        if terminal_revoked(a):
            continue                      # 终态：已被服务端吊销，自动续期只会更糟（只能本人重登后重新导入）
        cred = _load(a)
        if not cred or not _can_refresh(cred):
            continue                      # 没有续期令牌 / 不支持续期
        age = credential_age_days(a, now)
        due_window = _in_refresh_window(cred, now, window)
        if not due_window and (age is None or age < age_days):
            continue
        out.append({"id": a["id"], "alias": a["alias"], "platform": a["platform"], "age_days": age,
                    "refresh_window": due_window})
    return out


def renew_backoff_seconds(fail_count: int) -> int:
    """第 N 次连续失败后的退避秒数：1h → 2h → 4h → 8h → 12h（封顶）。"""
    count = max(int(fail_count or 0), 1)
    return min(RENEW_BACKOFF_BASE_SECONDS * (2 ** (count - 1)), RENEW_BACKOFF_MAX_SECONDS)


def _parse_dt(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace(" ", "T"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=None) if parsed.tzinfo is not None else parsed


def _renew_state(account_id: int):
    row = db.one("SELECT renew_fail_count, renew_retry_at, credential_issued_at FROM accounts WHERE id = ?",
                 (account_id,))
    if not row:
        return 0, None, ""
    return int(row["renew_fail_count"] or 0), _parse_dt(row["renew_retry_at"]), str(row["credential_issued_at"] or "")


def _notify_renew_failures(item: dict, count: int, out: dict, issued: str) -> None:
    """连续失败 N 次：走既有通知出口发一次（只带账号名 / 平台 / 次数与脱敏原因，不带令牌）。"""
    try:
        from . import notifier, runlog
        try:
            from ..adapters import registry
            platform_name = registry.platform_name(item["platform"])
        except Exception:
            platform_name = item["platform"]
        reason = runlog.redact(str(out.get("message") or ""))[:200]
        lines = [f"{item['alias']}（{platform_name}）已连续 {count} 次续期失败，已进入退避；"
                 f"同一轮连续失败只提醒这一次。"]
        if reason:
            lines.append(f"最近一次原因：{reason}")
        lines.append("请到「账号详情」检查凭据，或重新登录 / 更新凭据。")
        msg = notifier.message(f"凭据续期连续失败：{item['alias']}", lines, "critical")
        notifier.emit("cred_patrol_failed", msg, account_id=item["id"],
                      dedup_key=f"cred_patrol_failed|{item['id']}|{issued}|{count}")
    except Exception as e:
        # 巡视结论照旧（通知失败不影响续期），但不能静默：这条告警到底发没发出去，
        # 面板的「运行日志」里要留得下——以前这里是 except Exception: pass。
        from . import runlog
        runlog.warn("notify", f"凭据续期失败告警没发出去（{item.get('alias')} 已连续 {count} 次）："
                              f"{type(e).__name__}: {runlog.redact(str(e))[:200]}")


def _record_renew_failure(item: dict, out: dict) -> tuple[int, datetime]:
    count, _, issued = _renew_state(item["id"])
    count += 1
    retry_at = config.now() + timedelta(seconds=renew_backoff_seconds(count))
    db.update("accounts", item["id"], {
        "renew_fail_count": count,
        "renew_retry_at": retry_at.isoformat(timespec="seconds")})
    if count == RENEW_FAIL_NOTIFY_THRESHOLD:
        _notify_renew_failures(item, count, out, issued)
    return count, retry_at


def patrol(age_days: int = DEFAULT_RENEW_AGE_DAYS, do_refresh: bool = True) -> dict:
    """巡视一遍：把满 N 天的凭据续一次。返回计数与逐条结果，供日志 / 面板展示。

    续期成功会刷新 credential_issued_at（年龄从这一刻重新起算）并清掉失败退避。失败按三类处置
    （adapters.authfail）：只有临时失败（网络 / 5xx / 超时）进重试队列，按连续次数退避（1h → 2h → 4h → 8h
    → 12h 封顶）；被服务端吊销 / 拒绝的是终态——不计数、不排退避，账号标成 expired 并留下平台原文，
    只能人工重登。连续失败达到阈值发一次通知。
    """
    candidates = renew_candidates(age_days)
    result = {"checked": 0, "renewed": 0, "failed": 0, "revoked": 0, "deferred": 0, "items": []}
    now = config.now()
    for item in candidates:
        if not do_refresh:
            result["checked"] += 1
            result["items"].append({**item, "ok": None, "message": "演练：只列出不续期"})
            continue
        _, retry_at, _ = _renew_state(item["id"])
        if retry_at is not None and now < retry_at:
            result["deferred"] += 1
            continue
        result["checked"] += 1
        out = refresh_account(item["id"])
        ok = bool(out.get("ok"))
        if ok:
            result["renewed"] += 1
            db.update("accounts", item["id"], {"renew_fail_count": 0, "renew_retry_at": None})
        elif str(out.get("code") or "") in RENEW_SKIP_CODES:
            # 另一个进程刚续过 / 正在续：这一轮不算失败，也不排退避
            result["deferred"] += 1
            continue
        else:
            result["failed"] += 1
            if classify_failure(out, item["id"]) == authfail.REVOKED:
                # 终态：不进重试队列，之前排下的退避也撤掉（账号已是 expired，巡视不会再挑中它）
                result["revoked"] += 1
                db.update("accounts", item["id"], {"renew_retry_at": None})
            else:
                _record_renew_failure(item, out)
        result["items"].append({**item, "ok": ok, "message": out.get("message", ""), "code": out.get("code", ""),
                                "failure_kind": classify_failure(out, item["id"]) if not ok else ""})
    return result


def audit(now=None, window_days: int | None = None) -> dict:
    """登录态体检（照 wb2api 的 auth-audit 口径）：待重登 / 续期令牌 ≤N 天 / ≤3 天 / 快过期总数。

    待重登 = 已经失效（status=expired）或根本没有凭据的账号；≤N 天 = 续期令牌进窗口但还没续的。
    只统计，不改状态；给凭据巡视的日志与排错用。
    """
    window = _refresh_window_days(window_days)
    urgent = min(3, window) if window else 3
    out = {"reauth": 0, "expired": 0, "renew_soon": 0, "urgent": 0, "window_days": window, "items": []}
    current = now or config.now()
    for a in db.all("SELECT * FROM accounts WHERE status != 'deleted' ORDER BY id"):
        cred = _load(a)
        if a["status"] == "expired" or not cred:
            out["reauth"] += 1
            if a["status"] == "expired":
                out["expired"] += 1
            out["items"].append({"id": a["id"], "alias": a["alias"], "platform": a["platform"], "kind": "reauth"})
            continue
        exp = _refresh_expiry(cred)
        if not exp:
            continue
        days = (exp - float(current.timestamp())) / 86400
        if window and days <= window:
            out["renew_soon"] += 1
            if days <= urgent:
                out["urgent"] += 1
            out["items"].append({"id": a["id"], "alias": a["alias"], "platform": a["platform"],
                                  "kind": "urgent" if days <= urgent else "soon", "days_left": round(days, 1)})
    return out

