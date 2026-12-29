"""凭据到期前瞻：只读检查「已失效 / 即将到期 / 正常」三类账号，可选显式执行自动续期与通知。

红线：
- 默认只读：不发网络请求、不改账号状态、不写凭据、不写动作记录、不发通知。
- 只有显式 ``auto_renew=True`` 才调用既有 ``credential_service.refresh_account``（库内 refreshToken 换新 accessToken），
  绝不走登录流程、不索要密码 / 验证码。
- 绝不把 accessToken / refreshToken / Cookie 原文放进返回值、日志或通知；所有文本经 ``runlog.redact`` 脱敏。
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import config, db, security
from ..adapters import registry
from ..adapters.credentials import (jwt_exp, session_owner_allows_refresh, session_owner_markers, timestamp)
from . import cred_lead_hours, credential_probe

# 阈值口径的唯一落点是 services/cred_lead_hours.py（全局默认 + 按平台覆盖）；这里只是转出常量给老调用方，
# 不再各写一份数字——改提前量只改那一处。
DEFAULT_THRESHOLD_HOURS = cred_lead_hours.DEFAULT_LEAD_HOURS
MIN_THRESHOLD_HOURS = cred_lead_hours.MIN_LEAD_HOURS
MAX_THRESHOLD_HOURS = cred_lead_hours.MAX_LEAD_HOURS
NO_SESSION_LOOKBACK_HOURS = 24
# 活性：连续 N 天没有一次成功鉴权（签到 / 动作没有一次 ok），令牌本地却还在有效期 → 疑似已被服务端吊销，
# 提前告警。AICTRL_CRED_LIVENESS_DAYS 可改（0 = 关闭）。2026-12-27 的 07:30 前瞻只看到期时间，
# 把 #33 / #67 两个已死会话报成了正常。
DEFAULT_LIVENESS_DAYS = credential_probe.DEFAULT_LIVENESS_DAYS
LIVENESS_ENV = credential_probe.LIVENESS_ENV

# 适配器实现了 ``refresh`` / ``_refresh_manual`` 的平台（还要再看凭据里有没有 refresh_token 与续期归属）
_REFRESH_CAPABLE_PLATFORMS = frozenset({
    "minimax", "trae", "qoder", "workbuddy", "youdao", "codearts", "officeace",
})

_LABELS = {"expired": "已失效", "expiring_soon": "即将到期", "ok": "正常"}
# 客户端托管型账号：令牌由客户端续，aiControl 只读同步（不代刷 refreshToken）
_CLIENT_NAMES = {"minimax": "MiniMax Code 客户端"}


def _renew_owner(cap: str) -> str:
    """谁负责续期：机器可读，避免只靠文案判断（renewable 只表示「aiControl 能不能自动续」）。"""
    if cap == "auto":
        return "aiControl"
    if cap in ("client_managed", "local_sync"):
        return "client"
    return "none"


def _now(now: datetime | None = None) -> datetime:
    current = now or config.now()
    return current.replace(tzinfo=None) if current.tzinfo is not None else current


def _now_ts(now: datetime | None = None) -> float:
    current = _now(now)
    # 本地 naive datetime 的 timestamp() 按本地时区解释，与配置时区一致
    return current.timestamp()


def _parse_ts(value) -> float:
    """秒 / 毫秒 / ISO → Unix 秒；不带时区的 ISO 按本地时间解释。"""
    if value is None or isinstance(value, bool) or value == "":
        return 0.0
    if isinstance(value, (int, float)):
        return timestamp(value)
    text = str(value).strip()
    if not text:
        return 0.0
    try:
        num = float(text)
        return timestamp(num)
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.timestamp()


def _iso(ts: float | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone().isoformat(timespec="seconds")


def _iso_local(value) -> str | None:
    if not value:
        return None
    ts = _parse_ts(value)
    return _iso(ts) if ts else str(value)


def _hours_left(ts: float | None, now_ts: float) -> float | None:
    if not ts:
        return None
    return round((ts - now_ts) / 3600.0, 2)


def effective_threshold_hours(threshold_hours=None, platform: str | None = None) -> float:
    """生效阈值（小时）。**口径只有一处**：services/cred_lead_hours.py。

    · threshold_hours 显式给了（API 查询参数 / 调用方指定）→ 就用它，范围仍按老口径校验；
    · 没给 → 按平台解析（平台覆盖 > 全局默认 > 环境变量 > 内置 72 小时），未配置的平台走全局默认。
    """
    if threshold_hours is not None:
        try:
            value = float(threshold_hours)
        except (TypeError, ValueError):
            raise ValueError("threshold_hours 必须是数字") from None
        if not (MIN_THRESHOLD_HOURS <= value <= MAX_THRESHOLD_HOURS):
            raise ValueError(f"threshold_hours 要在 {int(MIN_THRESHOLD_HOURS)} 到 {int(MAX_THRESHOLD_HOURS)} 之间")
        return value
    return cred_lead_hours.resolve(platform)[0]


def _load_cred(a) -> tuple[dict | None, str]:
    if not a["credential_ref"]:
        return None, "missing"
    try:
        plain = security.decrypt(a["credential_ref"])
        cred = json.loads(plain) if plain else None
    except Exception:
        return None, "invalid"
    if not isinstance(cred, dict):
        return None, "invalid"
    return cred, "ok"


def _pick_layers(cred: dict, *keys):
    auth = cred.get("auth") if isinstance(cred.get("auth"), dict) else {}
    for source in (auth, cred):
        for key in keys:
            value = source.get(key)
            if value is not None and value != "":
                return value, key
    return None, ""


def _authfile_path(cred: dict) -> str:
    """凭据里的客户端 auth 文件路径（顶层优先，其次 auth / account / extra 层）。"""
    direct = cred.get("authFile")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    for name in ("auth", "account", "extra"):
        section = cred.get(name)
        if isinstance(section, dict):
            value = section.get("authFile")
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _client_snapshot(platform: str, cred: dict) -> tuple[dict | None, float]:
    """只读客户端 auth 文件，返回 (文件里的凭据快照, 文件 mtime)。

    客户端托管型账号的真身令牌在客户端文件里（客户端一直轮换），库内那份只是上次同步的快照，
    可能落后一整天。读不到文件时返回 (None, 0)，调用方必须降级到库内值并用「不确定」口径。
    """
    path = _authfile_path(cred)
    if not path:
        return None, 0.0
    try:
        target = Path(path)
        if not target.is_file():
            return None, 0.0
        mtime = target.stat().st_mtime
        if platform == "minimax":
            from ..adapters import local
            if not local.minimax_local_import_enabled():
                # MiniMax 已改用自己的设备授权：兜底开关关着时不读客户端 auth.json（一次性 refresh 互踢）
                return None, 0.0
            data = local.read_minimax(target)
        else:
            data = json.loads(target.read_text(encoding="utf-8", errors="ignore") or "{}")
        return (data if isinstance(data, dict) and data else None), (mtime if isinstance(data, dict) and data else 0.0)
    except Exception:
        return None, 0.0


def _authfile_mtime(cred: dict) -> float:
    """客户端 auth 文件的最后修改时刻（只 stat，不解析内容）。

    千问办公的 auth-v2.dat 是加密容器，读不出令牌也不该在这里读；但 mtime 足以回答
    「客户端从什么时候起就没再往里写新令牌了」——这是判断「客户端已退出登录」还是
    「只是库内快照滞后」的关键证据。
    """
    path = _authfile_path(cred)
    if not path:
        return 0.0
    try:
        target = Path(path)
        return target.stat().st_mtime if target.is_file() else 0.0
    except Exception:
        return 0.0


def _extract_access_exp(cred: dict) -> tuple[float | None, str]:
    value, key = _pick_layers(cred, "expiresAtMs", "expiresAt", "expires_at", "expiration")
    ts = _parse_ts(value) if value is not None else 0.0
    if ts:
        return ts, key or "expiresAt"
    token = _pick_layers(cred, "accessToken", "access_token", "token", "securityToken", "security_token")[0]
    exp = jwt_exp(token) if isinstance(token, str) else 0.0
    if exp:
        return exp, "jwt_access"
    # 部分 Cookie 型平台（如商汤 raccoon_token）登录态 token 就放在 Cookie 里，是 JWT 也能读出 exp
    cookie = _pick_layers(cred, "cookie", "Cookie")[0]
    if isinstance(cookie, str):
        for part in cookie.split(";"):
            if "=" not in part:
                continue
            _, _, val = part.strip().partition("=")
            exp = jwt_exp(val)
            if exp:
                return exp, "jwt_cookie"
    return None, ""


def _extract_refresh_exp(cred: dict) -> tuple[float | None, str]:
    value, key = _pick_layers(cred, "refreshExpiresAt", "refresh_expires_at")
    ts = _parse_ts(value) if value is not None else 0.0
    if ts:
        return ts, key
    token = _pick_layers(cred, "refreshToken", "refresh_token")[0]
    exp = jwt_exp(token) if isinstance(token, str) else 0.0
    return (exp, "jwt_refresh") if exp else (None, "")


def _has_refresh_token(cred: dict) -> bool:
    value = _pick_layers(cred, "refreshToken", "refresh_token")[0]
    return bool(isinstance(value, str) and value.strip())


def _is_officeace_cloud(cred: dict) -> bool:
    if str(cred.get("mode") or "").strip().lower() == "cloud":
        return True
    return bool(_pick_layers(cred, "security_token", "securityToken")[0])


def renew_capability_for(a, cred: dict | None = None) -> tuple[str, str]:
    """返回 (renew_capability, block_reason)：

    - ``auto``：平台支持 HTTP 续期、凭据有 refresh_token，且续期归属允许 aiControl 刷新；
    - ``local_sync``：只能从官方客户端本地 authFile 重读已续好的 token（千问办公）；
    - ``client_managed``：平台/凭据本有 refresh_token，但会话归客户端或外部工具管，aiControl 不抢轮换；
    - ``unsupported``：平台不支持续期，或当前凭据形状（PAT / AK/SK / Cookie）不支持。
    """
    from . import channel_service

    platform = str(a["platform"] or "")
    if not a["credential_ref"] or cred is None:
        return "unsupported", "未设置有效凭据"
    if platform == "qwenwork":
        return "local_sync", "千问办公 token 由官方客户端续期，aiControl 不自动刷新 refreshToken"
    if platform not in _REFRESH_CAPABLE_PLATFORMS:
        return "unsupported", f"{registry.platform_name(platform)}不支持凭据自动续期"
    markers = session_owner_markers(cred)
    if markers.get("authFile"):
        client = _CLIENT_NAMES.get(platform) or f"{registry.platform_name(platform)} 客户端"
        # 语义分层：renewable 仍是「aiControl 能不能自动续」（False），但令牌理论上可续，续的人是客户端
        return "client_managed", (f"这份登录态由 {client} 持有并自动续期（库内是本机 auth 文件的只读快照），"
                                  f"aiControl 只读同步、不代刷 refreshToken")

    token = str(_pick_layers(cred, "accessToken", "access_token", "token")[0] or "")
    if platform == "qoder" and token.startswith("pt-"):
        return "unsupported", "Qoder PAT（pt-）凭据不支持续期，失效需重新生成 PAT"
    if platform == "officeace" and not _is_officeace_cloud(cred):
        return "unsupported", "OfficeAce 本地 Cookie 会话不支持自动续期"
    if not _has_refresh_token(cred):
        if platform == "codearts":
            return "unsupported", "CodeArts AK/SK 长期凭据无需续期（非 OAuth 临时凭据）"
        return "unsupported", "凭据里没有 refreshToken / refresh_token，无法自动续期"
    if platform == "workbuddy" and not session_owner_allows_refresh(cred):
        return "client_managed", "WorkBuddy 会话未标记 session_owner=aiControl（外部导入或客户端会话），只读复用不轮换"
    from . import session_writers
    contested = session_writers.summary(a)
    if contested["read_only"]:
        # 单写多读：同一账号还有另一个写者（本库另一行 / 外部目录 / 共享的客户端快照）。本处只读、不续期
        return "read_only", contested["read_only_reason"]
    if not channel_service.refresh_allowed_for(a):
        return "client_managed", "当前会话由客户端正在使用或与客户端快照共享（或外部托管），aiControl 不抢轮换"
    return "auto", ""


def _recent_no_sessions(now_dt: datetime, account_ids: list[int]) -> dict[int, dict]:
    if not account_ids:
        return {}
    cutoff = (now_dt - timedelta(hours=NO_SESSION_LOOKBACK_HOURS)).isoformat()
    # db.all 在 multi 模式下自动带 owner 隔离；accounts 的 id 列表来自当前作用域查询
    marks = ",".join("?" for _ in account_ids)
    rows = db.all(
        f"SELECT account_id, started_at, code, result FROM checkin_records "
        f"WHERE result = 'no_session' AND started_at >= ? AND account_id IN ({marks}) "
        f"ORDER BY started_at DESC, id DESC", (cutoff, *account_ids))
    latest: dict[int, dict] = {}
    for r in rows:
        aid = int(r["account_id"])
        if aid not in latest:
            latest[aid] = {"started_at": str(r["started_at"] or ""), "code": str(r["code"] or "")}
    return latest


def _client_managed_state(info: dict, now_ts: float) -> tuple[str, str, str]:
    """客户端托管型账号的状态：以客户端 auth 文件为准，库内值只当「上次同步值」。

    这类账号的 accessToken 寿命通常只有十几小时，客户端会自己换新，所以「快照临期」不等于
    「账号要过期」；只有文件里的令牌也过期（客户端没在跑/已退出）或读不到文件时才提示确认。
    """
    access_exp = info["_access_exp"]
    read = bool(info.get("_client_snapshot_read"))
    from_client = bool(info.get("_access_from_client"))
    if access_exp is None:
        if read:
            return "ok", "client_managed_ok", "由客户端续期，aiControl 只读同步（客户端文件里的令牌没有可读的到期时间）"
        return "ok", "client_managed_unknown", ("由客户端续期，aiControl 只读同步（读不到客户端 auth 文件，"
                                                "无法推断客户端令牌的到期时间）")
    left_h = (access_exp - now_ts) / 3600.0
    if left_h <= 0:
        if from_client:
            return "expiring_soon", "client_token_expired", (f"客户端 auth 文件里的令牌已过期 {abs(left_h):.1f} 小时："
                                                              "客户端下次启动会自动续期；若客户端已退出登录，需本人重登")
        hint = "读不到客户端 auth 文件，可能只是陈年快照；" if not read else "客户端文件里没有可读的到期时间；"
        return "expiring_soon", "client_snapshot_stale", (f"库内上次同步值显示令牌已过期 {abs(left_h):.1f} 小时（{hint}"
                                                           "先确认客户端已登录，再点「测试连接」同步）")
    if from_client:
        return "ok", "client_managed_ok", (f"由客户端续期，客户端文件里的令牌还剩约 {left_h:.1f} 小时"
                                            "（到期由客户端自动换新，aiControl 只读同步）")
    hint = "读不到客户端 auth 文件，可能滞后；" if not read else "客户端文件里没有可读的到期时间；"
    return "ok", "client_snapshot_ok", (f"按库内上次同步值还剩约 {left_h:.1f} 小时（{hint}"
                                        "确认客户端登录后点「测试连接」同步）")


def _client_snapshot_note(info: dict, now_ts: float) -> str:
    """库内凭据只是客户端 auth 文件的快照、且已经过期时，补一句「客户端自何时起未再续期」+ 两条恢复路径。

    #39 千问办公那次：库里的 token 快照过期，面板只说「打开客户端续期」——用户不在那台电脑边就等于无解。
    所以文案必须给两条路：①打开官方客户端保持登录后续期同步；②从已登录的浏览器重新导入登录态。
    客户端托管型（MiniMax Code）自己有一套 client_managed 文案，这里只给「只由官方客户端续期」的账号用。
    """
    if info["renew_capability"] != "local_sync" or not info.get("_client_pointer"):
        return ""
    access_exp = info.get("_access_exp")
    if not access_exp or access_exp > now_ts:
        return ""
    mtime = info.get("_client_snapshot_ts") or 0.0
    paths = ("两条恢复路径：①打开官方千问办公客户端并保持登录，等它续期后回面板点「测试连接」同步；"
             "②在已登录网页版（qwenwork.cn / qwenwork.ai）的浏览器里用「从浏览器导入登录态」重新导入，"
             "不必等那台电脑上的客户端")
    if not mtime:
        return "读不到客户端 auth 文件（可能被移走或换了机器），无法确认客户端还在不在续期；" + paths
    if mtime < access_exp:
        gap_h = (access_exp - mtime) / 3600.0
        return (f"库里这份是官方客户端 auth 文件的单次快照：凭据已于 {_iso(access_exp)} 过期，"
                f"而客户端 auth 文件最后修改于 {_iso(mtime)}——客户端自 {_iso(mtime)} 起未再续期"
                f"（比到期早 {gap_h:.1f} 小时，说明客户端没在运行或已退出登录）。{paths}")
    return (f"库内快照已过期，但客户端 auth 文件在 {_iso(mtime)} 有更新（晚于凭据到期时间），可能已经续期："
            f"先在面板点「测试连接」把客户端的新令牌同步回库；{paths}")


def effective_liveness_days(raw=None) -> float:
    """连续多少天没有成功鉴权要告警；0 = 关闭（实现在 services/credential_probe，台账与面板共用一套口径）。"""
    return credential_probe.effective_liveness_days(raw)


def _last_auth_ok(account_ids: list[int]) -> dict[int, str]:
    """每个账号最近一次成功鉴权的时刻（实现见 services/credential_probe）。"""
    return credential_probe.last_auth_ok(account_ids)


def _liveness_reason(days, last_ok_at: str, liveness_days: float) -> str:
    """连续 N 天没有成功鉴权的原因文案（实现见 services/credential_probe）。"""
    return credential_probe.liveness_reason(days, last_ok_at, liveness_days)


#: 外部会话（客户端导入的只读快照）的**独立**原因码与告警事件（2026-12-30）。
#: 与临期 / 失效 / 续期失败分开：那三类说「已经坏了 / 快坏了」，这个说「随时会被客户端切号带走」——
#: 混进同一个 code，用户就分不清「为什么报」和「该做什么」（该做的是迁移，不是重登）。
EXTERNAL_REASON_CODE = "external_session_expiring"
EXTERNAL_ALERT_EVENT = "cred_external_session"

ALERT_EVENTS = ("no_session", "cred_expiring", "cred_expiry_watch", EXTERNAL_ALERT_EVENT)


def external_advisory(a, source: dict, migrate: dict | None, now_dt: datetime) -> dict | None:
    """外部会话账号的迁移建议（`{code, params, reason, next_step, ...}`）；其它来源返回 None。

    为什么单开一条原因：这份凭据是客户端 auth.json 的只读快照，账号此刻可能完全正常，但客户端一旦切号
    快照就作废，签到与到期同步会当场全挂（2026-12-27 21:59 #38 就是这样）。所以它不是「临期」也不是
    「失效」，而是「随时会失效、且只能靠迁移根治」——发一条独立原因，带下一步（去账号详情点「迁移」）。

    只读：不联网、不改库、不代登录；账号迁移成功（变 local）后这里自动返回 None。
    """
    from . import report_text, session_source

    if str(source.get("kind") or "") != session_source.EXTERNAL:
        return None
    platform = str(a["platform"] or "")
    platform_name = registry.platform_name(platform)
    params = {"alias": str(a["alias"] or ""), "platform": platform_name,
              "platform_en": report_text.platform_en(platform_name)}
    available = bool((migrate or {}).get("available"))
    reason_node = report_text.msg("cred.external.reason", **params)
    next_node = report_text.msg("cred.external.next" if available else "cred.external.next.no_login", **params)
    return {
        "code": EXTERNAL_REASON_CODE,
        "alert_event": EXTERNAL_ALERT_EVENT,
        "params": params,
        "reason": reason_node,
        "next_step": next_node,
        "reason_text": report_text.render(reason_node, "zh"),
        "next_step_text": report_text.render(next_node, "zh"),
        "migrate_available": available,
        "migrate_reason_code": str((migrate or {}).get("reason_code") or ""),
        # 同账号同 code 当日一条：与既有告警同一套去重（notifier 按 dedup_key 认领，日期变了才会再发）
        "dedup_key": f"{EXTERNAL_ALERT_EVENT}|{int(a['id'])}|{now_dt.date().isoformat()}",
    }


def external_alert_message(item: dict) -> dict:
    """一条外部会话迁移建议的通知内容（纯函数构造；发送仍走 notifier.emit_verified，不在这里发）。"""
    from . import notifier, report_text, runlog

    params = dict((item.get("external_advisory") or {}).get("params") or {})
    title = report_text.render(report_text.msg("cred.external.title", **params), "zh")
    adv = item.get("external_advisory") or {}
    lines = [runlog.redact(str(adv.get("reason_text") or ""))[:300],
             runlog.redact(str(adv.get("next_step_text") or ""))[:300]]
    lines = [line for line in lines if line]
    return {"title": title, "lines": lines, "text": notifier.plain(notifier.message(title, lines, "warn")),
            "level": "warn"}


def external_sessions(report: dict | None = None, now=None) -> dict:
    """活跃外部会话账号的清单（日报 / 周报那一行建议用）。

    取数与判定复用 `inspect_credentials`（同一个 session_source 口径），不另算一套。
    没有 external 账号时 count=0，调用方据此**不占位**（不写「外部会话 0 个」）。
    """
    current = report if isinstance(report, dict) else inspect_credentials(now=now)
    rows = [i for i in (current.get("items") or []) if i.get("external_advisory")]
    accounts = [{"account_id": i["account_id"], "alias": i["alias"], "platform": i["platform"],
                 "platform_name": i["platform_name"], "state": i["state"]} for i in rows]
    advs = [i.get("external_advisory") or {} for i in rows]
    return {"count": len(accounts), "accounts": accounts, "code": EXTERNAL_REASON_CODE,
            "alert_event": EXTERNAL_ALERT_EVENT,
            "migrate_available": any(bool(adv.get("migrate_available")) for adv in advs)}


def _alert_delivery(a) -> dict | None:
    """这个账号最近一条凭据类告警到底发出去没有（sent / skipped / failed + 原因）；没告警过返回 None。

    通知表没有 account_id，但 dedup_key 的形状是「事件|账号 id|…」，按前缀范围回查（走 dedup_key 索引）。
    """
    from . import runlog
    aid = int(a["id"])
    # '|'(0x7C) 的下一个字符是 '}'，闭开区间 [事件|id|, 事件|id}) 正好只含这个账号这个事件的键
    where = " OR ".join("(dedup_key >= ? AND dedup_key < ?)" for _ in ALERT_EVENTS)
    params = [p for event in ALERT_EVENTS for p in (f"{event}|{aid}|", f"{event}|{aid}}}")]
    try:
        row = db.one(f"SELECT status, error, sent_at, event FROM notifications WHERE {where} ORDER BY id DESC LIMIT 1",
                     (*params,))
    except Exception:
        return None
    if row is None:
        return None
    return {"status": str(row["status"] or ""), "error": runlog.redact(str(row["error"] or ""))[:120],
            "at": str(row["sent_at"] or "") or None, "event": str(row["event"] or "")}


def _state_for(a, cred, cred_state, info, recent_ns, now_ts: float, threshold_hours: float,
               days_since_auth=None, last_ok_at: str = "", liveness_days: float = 0,
               probe: dict | None = None) -> tuple[str, str, str]:
    """返回 (state, reason_code, reason_text)。days_since_auth / liveness_days 是活性判定的输入。"""
    platform = str(a["platform"] or "")
    renewable = info["renewable"]
    access_exp = info["_access_exp"]
    refresh_exp = info["_refresh_exp"]

    if cred_state == "missing":
        return "expired", "no_credential", "账号未设置凭据，需要重新登录或导入凭据"
    if cred_state == "invalid":
        return "expired", "invalid_credential", "凭据无法解析（格式损坏），需要重新登录或更新凭据"
    if probe and probe.get("state") == credential_probe.REVOKED:
        # 平台原文判定被吊销：终态。不排退避、不再被巡视挑中续期（吊销后拿旧 refresh 只会更糟），
        # 台账与面板写清真实原因与人工动作。
        return "expired", "revoked_terminal", probe.get("reason") or "登录态已被服务端吊销（终态，不会自动重试）"
    if a["status"] == "expired":
        # CodeArts/OfficeAce 临时 access 过期可能触发误标，但库明确标 expired 时优先按已失效提醒
        return "expired", "account_status_expired", "账号当前已被标记为登录失效（expired）"
    # 客户端托管型账号的库内 refresh 令牌只是快照（客户端早就换过），不能据此判死
    if refresh_exp and refresh_exp <= now_ts and info["renew_capability"] != "client_managed":
        return "expired", "refresh_expired", "续期令牌本身已过期，无法自动换新，必须人工重新登录"

    # 最近 24h 内的 no_session 且凭据在那之后没换过 → 服务端已判死（非单纯本地时间戳问题）
    if recent_ns:
        issued_str = a["credential_issued_at"] if "credential_issued_at" in a.keys() else ""
        ns_ts = _parse_ts(recent_ns["started_at"])
        issued_ts = _parse_ts(issued_str)
        snapshot_ts = info.get("_client_snapshot_ts") or 0.0
        # 客户端文件比 401 更新 = 客户端后来自己续上了，不能再判死
        newer_than_ns = ((issued_ts and ns_ts and issued_ts > ns_ts)
                         or (snapshot_ts and ns_ts and snapshot_ts > ns_ts))
        if not newer_than_ns and not (renewable and refresh_exp and refresh_exp > now_ts):
            return "expired", "recent_no_session", f"最近 {NO_SESSION_LOOKBACK_HOURS} 小时内签到返回登录失效（HTTP {recent_ns['code'] or '401'}），之后未更新凭据"

    if info["renew_capability"] == "client_managed" and info.get("_client_pointer"):
        return _client_managed_state(info, now_ts)

    if renewable:
        if access_exp and access_exp <= now_ts:
            return "expiring_soon", "access_expired_renewable", "accessToken 已过期，但 refreshToken 仍在有效期内，自动续期即可恢复"
        if access_exp and (access_exp - now_ts) <= threshold_hours * 3600:
            left_h = round((access_exp - now_ts) / 3600.0, 1)
            return "expiring_soon", "access_expiring_soon_renewable", f"accessToken 将在 {threshold_hours:g} 小时阈值内到期（剩约 {left_h:g} 小时），可自动续期换新"
        if refresh_exp and (refresh_exp - now_ts) <= threshold_hours * 3600:
            return "expiring_soon", "refresh_expiring_soon", f"续期令牌将在 {threshold_hours:g} 小时阈值内到期，建议提前续期"
        issued_ts = _parse_ts(a["credential_issued_at"] if "credential_issued_at" in a.keys() else None)
        age_days = ((now_ts - issued_ts) / 86400.0) if issued_ts else 0.0
        if age_days >= 15:
            return "expiring_soon", "age_due_renewable", f"凭据已满 15 天（{round(age_days, 1)} 天）未换，建议提前续期保持 refreshToken 新鲜"
        stale = _liveness_reason(days_since_auth, last_ok_at, liveness_days)
        if stale:
            return "expiring_soon", "liveness_stale", stale
        return "ok", "renewable_ok", "凭据在有效期内（可自动续期；access 到期可自动换新）"

    # 不可由 aiControl 自动续期：看 access / 会话本身到期时间
    if access_exp:
        left_h = (access_exp - now_ts) / 3600.0
        if left_h <= 0:
            return "expired", "access_expired", "登录凭据已过期（该类型不支持 aiControl 自动续期），需要重新登录或更新凭据"
        if left_h <= threshold_hours:
            return "expiring_soon", "access_expiring_soon", f"登录凭据将在 {round(left_h, 1):g} 小时后过期（不支持自动续期），请提前处理"
    stale = _liveness_reason(days_since_auth, last_ok_at, liveness_days)
    if stale:
        return "expiring_soon", "liveness_stale", stale
    return "ok", "ok", "凭据未到期" if access_exp else "凭据有效期未标明（无法推断到期时刻），当前无失效记录"


def _next_step_for(state: str, info: dict, a, reason_code: str = "") -> tuple[str, str]:
    cap = info["renew_capability"]
    reason = info["renew_block_reason"]
    if cap == "read_only":
        if state == "ok":
            return "none", f"本处只读、不续期：{reason}"
        return "relogin", f"本处只读（{reason}）；续期 / 重登请由持有该会话的一方处理"
    if state == "ok":
        if cap == "client_managed" and info.get("_client_pointer"):
            return "none", "由客户端续期，aiControl 只读同步（无需处理）"
        return "none", "无需处理"
    if cap == "client_managed":
        if not info.get("_client_pointer"):
            # 外部工具收编 / 客户端快照共享（没有本机 auth 文件指针）：保持原口径，不假装能替它同步
            return "none", f"由持有该会话的客户端/外部工具自行续期（{reason}）"
        if reason_code in ("no_credential", "invalid_credential"):
            return "relogin", f"库内凭据指针缺失或损坏，需重新从客户端导入（{reason}）"
        return "sync_from_client", ("由客户端（MiniMax Code 等）自动续期，aiControl 只读同步："
                                    "先在客户端确认已登录且已完成续期，再点「测试连接」读取最新令牌；"
                                    "客户端也已退出登录时才需本人重登")
    if state == "expired":
        if cap == "auto":
            return "relogin", "续期令牌已过期或刷新被拒，需在对应平台/客户端人工重新登录后更新凭据（本工具绝不自动重登）"
        if cap == "local_sync":
            # 两条路都给：客户端可能不在手边，浏览器登录态也能救回来
            return "relogin", ("token 由官方千问办公客户端续期，两条路都行：①打开官方千问办公客户端并保持登录，"
                               "让它续期后回面板点「测试连接」同步；②在已登录网页版的浏览器里用"
                               "「从浏览器导入登录态」重新导入（不必在那台电脑边）。客户端也已登出时才需人工重登")
        return "relogin", f"需人工重新登录或更新凭据（{reason}）"
    # expiring_soon
    if info["renewable"]:
        return "renew", "可开启自动续期（auto_renew=true 或 POST /api/accounts/{id}/refresh）用库内 refreshToken 提前换新"
    if cap == "local_sync":
        return "sync_client", ("到期前二选一：①打开官方千问办公客户端保持登录，续期后点「测试连接」同步；"
                               "②在已登录网页版的浏览器里用「从浏览器导入登录态」重新导入"
                               f"（{reason}）")
    return "relogin", f"不支持自动续期（{reason}），到期前请提前在平台重新登录并更新凭据"


def inspect_credentials(threshold_hours=None, now=None, account_id: int | None = None) -> dict:
    """只读检查：返回「已失效 / 即将到期 / 正常」三类账号列表与面板可读字段。

    不写库、不改状态、不发网络请求、不发通知。
    """
    # 报告级 threshold_hours 保留旧语义（全局生效值）；每个账号再按平台覆盖取自己的阈值，
    # 两者都来自 services/cred_lead_hours.py，不在这里另算一份。
    threshold = effective_threshold_hours(threshold_hours)
    explicit_threshold = float(threshold_hours) if threshold_hours is not None else None
    lead_cache: dict[str, tuple[float, str]] = {}

    def _lead_hours(platform) -> tuple[float, str]:
        """这个账号的 (阈值, 来源)：显式指定 > 平台覆盖 > 全局默认。"""
        if explicit_threshold is not None:
            return explicit_threshold, "explicit"
        key = str(platform or "")
        if key not in lead_cache:
            lead_cache[key] = cred_lead_hours.resolve(key)
        return lead_cache[key]

    now_dt = _now(now)
    now_ts = now_dt.timestamp()

    sql = "SELECT * FROM accounts WHERE status != 'deleted' AND status != 'disabled'"
    params: tuple = ()
    if account_id is not None:
        sql += " AND id = ?"
        params = (int(account_id),)
    sql += " ORDER BY id"
    rows = list(db.all(sql, params))
    ids = [int(r["id"]) for r in rows]
    ns_map = _recent_no_sessions(now_dt, ids)
    liveness_days = effective_liveness_days()
    # 活性探针：最后成功鉴权 + 吊销 / 疑似 / 临时失败三态（台账、面板、巡检共用同一套结论）
    probes = credential_probe.assess_many(rows, now=now_dt)

    # 「复制」要给的凭据文件路径：只在真的要人处理时才去查（活着的账号不必碰文件系统）；
    # 同一个平台多个账号只查一次。路径来自「从本机客户端导入」同一张路径表。
    locations_cache: dict[str, list] = {}

    def _locations(platform: str) -> list:
        key = str(platform or "")
        if key not in locations_cache:
            try:
                from ..adapters import local as local_sources
                locations_cache[key] = local_sources.credential_locations(key)
            except Exception:
                locations_cache[key] = []
        return locations_cache[key]

    def _migrate(a, source, cred) -> dict | None:
        """外部会话账号的迁移引导（只读快照 → 本项目登录）；其它来源返回 None。

        只读判断：来源类型 + 平台有没有本项目自己的登录方式 + 凭据里有没有 authFile 指针。
        不联网、不改库、不代登录——迁移成功与否只由用户本人完成的那次登录决定（拿到 aiControl 自己的
        会话后来源自然变成 local，这个账号也就自动从「通道 → 外部会话」筛选里消失）。
        """
        from . import session_source                 # 延迟导入：session_source 依赖 channel_service 的白名单
        if str(source.get("kind") or "") != session_source.EXTERNAL:
            return None
        platform = str(a["platform"] or "")
        try:
            markers = session_owner_markers(cred) if isinstance(cred, dict) else {}
        except Exception:                            # 凭据形状异常：仍然给引导，但不说它带 auth 文件指针
            markers = {}
        return credential_probe.migrate_guide(
            platform, source["kind"],
            has_login=bool((registry.get_platform(platform) or {}).get("login")),
            auth_file=bool(markers.get("authFile")))

    def _guide(a, probe, source) -> dict | None:
        """这个账号现在该按哪套步骤恢复；不用人处理（活性正常 / 判不了）时 None。"""
        state_now = probe.get("state") or credential_probe.UNKNOWN
        if state_now not in (credential_probe.REVOKED, credential_probe.STALE, credential_probe.TRANSIENT):
            return None
        evidence_now = probe.get("evidence") or {}
        platform = a["platform"]
        return credential_probe.relogin_guide(
            str(platform or ""), state_now, source["kind"],
            local_import=bool((registry.get_platform(platform) or {}).get("local_import")),
            browser_import=bool((registry.get_platform(platform) or {}).get("browser_import")),
            login=bool((registry.get_platform(platform) or {}).get("login")),
            # 临时失败没人要动手，不必去碰文件系统查路径
            locations=() if state_now == credential_probe.TRANSIENT else _locations(platform),
            # 上一次「重新导入后的恢复验证」也没通过：面板要据此说「先回第 1 步」，别装成有进度
            failed_import_at=(str(evidence_now.get("at") or "")
                              if str(evidence_now.get("trigger") or "") == "reimport_verify" else ""))

    items = []
    for a in rows:
        cred, cred_state = _load_cred(a)
        access_exp = refresh_exp = None
        access_src = refresh_src = ""
        cap, block_reason = renew_capability_for(a, cred)
        snapshot_read = snapshot_from_client = False
        snapshot_ts = 0.0
        if cred is not None:
            access_exp, access_src = _extract_access_exp(cred)
            refresh_exp, refresh_src = _extract_refresh_exp(cred)
        if cred is not None and cap == "client_managed":
            snapshot, snapshot_ts = _client_snapshot(str(a["platform"] or ""), cred)
            if snapshot is not None:
                snapshot_read = True
                snap_access, snap_src = _extract_access_exp(snapshot)
                snap_refresh, snap_refresh_src = _extract_refresh_exp(snapshot)
                if snap_access:
                    access_exp, access_src, snapshot_from_client = snap_access, f"authfile_{snap_src or 'access'}", True
                if snap_refresh:
                    refresh_exp, refresh_src = snap_refresh, f"authfile_{snap_refresh_src or 'refresh'}"
        elif cred is not None and cap == "local_sync" and _authfile_path(cred):
            # 千问办公这类「token 只由官方客户端续期」的账号：库内 token 同样是客户端 auth 文件的快照。
            # 只取文件 mtime（不解析令牌），用来说清「客户端自何时起未再续期」，状态仍按库内值判。
            snapshot_ts = _authfile_mtime(cred)

        info = {
            "renew_capability": cap, "renewable": cap == "auto", "renew_block_reason": block_reason,
            "renew_owner": _renew_owner(cap),
            "_access_exp": access_exp, "_refresh_exp": refresh_exp,
            "_client_snapshot_read": snapshot_read, "_access_from_client": snapshot_from_client,
            "_client_snapshot_ts": snapshot_ts,
            "_client_pointer": bool(_authfile_path(cred or {})),
        }
        ns = ns_map.get(int(a["id"]))
        # 活性：探针按「最后一次成功鉴权」判定（吊销 / 疑似 / 临时失败），这里直接用它的结论
        probe = probes.get(int(a["id"])) or {}
        last_ok_at = probe.get("last_auth_ok_at") or ""
        days_since_auth = probe.get("days_since_auth_ok")
        # 每个账号按自己平台的阈值判（平台覆盖 > 全局默认）；三处消费者都读这一份结论
        item_threshold, item_threshold_source = _lead_hours(a["platform"])
        state, reason_code, reason_text = _state_for(a, cred, cred_state, info, ns, now_ts, item_threshold,
                                                     days_since_auth, last_ok_at, liveness_days, probe)

        # 最近一次鉴权失败的真实原因（服务端吊销 / 临时失败 / 已过期 + 平台原文）：有原证时不再只说
        # 「已被标记为登录失效」。#33 / #67 那次面板上只有一句笼统文案，真话（Session has been revoked）在别家日志里。
        from . import credential_service
        evidence = credential_service.auth_failure_evidence(a) if cred_state == "ok" else None
        failure_kind = str((evidence or {}).get("kind") or "")
        if state == "expired" and evidence:
            how = "未尝试续期" if not evidence["refresh_attempted"] else "续期也被拒绝"
            reason_text = (f"登录态被服务端吊销（{how}）：{evidence['reason']}" if failure_kind == "revoked"
                           else f"登录态失效（{how}）：{evidence['reason']}")

        # 库内只是客户端 auth 文件的快照、且已经过期：补上「客户端自何时起未再续期」与两条恢复路径。
        # #39 千问办公那次只说「打开客户端」，用户不在那台电脑边就等于无解；台账原证仍照旧保留在句首。
        snapshot_note = _client_snapshot_note(info, now_ts)
        if snapshot_note and state != "ok":
            reason_text = f"{reason_text}；{snapshot_note}" if reason_text else snapshot_note

        # 有效凭据过期时间：可续期且 access 已过期/临期（触发本次分类的原因）时看 access exp；
        # 其余可续期场景优先看 refresh exp；不可续期看 access exp
        access_due = bool(access_exp and (access_exp - now_ts) <= item_threshold * 3600)
        # 这份「剩余时间」到底是哪一份令牌的：界面必须说清，否则会出现「状态 即将到期 + 剩余 已过期 33.6 小时」
        if cap == "auto" and access_due:
            eff_exp, eff_source, eff_token = access_exp, access_src, "access"
        elif cap == "auto" and refresh_exp:
            eff_exp, eff_source, eff_token = refresh_exp, refresh_src, "refresh"
        else:
            eff_exp, eff_source, eff_token = access_exp, access_src, "access"

        account_id_val = int(a["id"])
        next_action, action_label = _next_step_for(state, info, a, reason_code)
        retry_at = a["renew_retry_at"] if "renew_retry_at" in a.keys() else None
        retry_dt = datetime.fromisoformat(str(retry_at).replace("Z", "+00:00")).replace(tzinfo=None) if retry_at else None
        deferred = bool(retry_dt and retry_dt > now_dt)
        # 凭据来源类型：local（本项目登录，可续期）/ external（外部会话，只读）/ import（导入快照，只读）
        from . import session_source, session_writers
        source = session_source.describe(a)
        # 写者占用：同一账号还有另一个写者时本处降级为只读，面板标「该账号有 N 个消费方，本处只读」
        contested = (session_writers.summary(a) if cred is not None
                     else {"read_only": False, "consumer_count": 1, "holders": [], "read_only_reason": ""})

        migrate_guide = _migrate(a, source, cred)
        # 外部会话的独立原因：只对 external 生效（local / import 为 None），迁移成功后自动消失
        advisory = external_advisory(a, source, migrate_guide, now_dt)

        items.append({
            "account_id": account_id_val,
            "alias": a["alias"],
            "platform": a["platform"],
            "platform_name": registry.platform_name(a["platform"]),
            "account_status": a["status"],
            "session_source": source["kind"],
            "session_source_label": source["label"],
            # 来源允许续期、且没有另一个写者，本处才真的能续
            "can_refresh": bool(source["can_refresh"]) and not contested["read_only"],
            "read_only": bool(contested["read_only"]) or not source["can_refresh"],
            "consumer_count": contested["consumer_count"],
            "read_only_reason": contested["read_only_reason"],
            "holders": contested["holders"],
            "state": state,
            "kind": state,
            "category_label": _LABELS[state],
            # 这个账号实际按多少小时判「即将到期」+ 来源（平台覆盖 / 全局设置 / 环境变量 / 内置默认 / 显式）
            "lead_hours": item_threshold,
            "lead_hours_source": item_threshold_source,
            "reason_code": reason_code,
            "reason": reason_text,
            "failure_kind": failure_kind,
            "auth_failure": evidence,
            "expiry_known": bool(eff_exp),
            "expiry_source": eff_source or "unknown",
            "access_expires_at": _iso(access_exp),
            "access_expires_in_hours": _hours_left(access_exp, now_ts),
            "access_expiring_soon": bool(access_exp and 0 < (access_exp - now_ts) <= item_threshold * 3600),
            "refresh_expires_at": _iso(refresh_exp),
            "refresh_expires_in_hours": _hours_left(refresh_exp, now_ts),
            "refresh_expiry_known": bool(refresh_exp),
            "effective_expires_at": _iso(eff_exp),
            "expires_in_hours": _hours_left(eff_exp, now_ts),
            # 剩余时间是访问令牌还是续期令牌、它是不是已经过期：状态与剩余两格要能对上，不能互相打架
            "effective_expires_token": eff_token,
            "effective_token_expired": bool(eff_exp and eff_exp <= now_ts),
            "access_token_expired": bool(access_exp and access_exp <= now_ts),
            "credential_issued_at": a["credential_issued_at"] if "credential_issued_at" in a.keys() else None,
            "renew_capability": cap,
            "renew_owner": info["renew_owner"],
            "client_snapshot_used": snapshot_from_client,
            "client_snapshot_at": _iso(snapshot_ts) if snapshot_ts else None,
            "renewable": info["renewable"],
            "renew_block_reason": block_reason,
            "renew_fail_count": int(a["renew_fail_count"] or 0) if "renew_fail_count" in a.keys() else 0,
            "renew_retry_at": str(retry_at) if retry_at else None,
            "retry_deferred": deferred,
            # 活性 + 送达：最近一次成功鉴权是什么时候、这个账号的凭据类告警到底发出去没有
            "last_auth_ok_at": last_ok_at or None,
            "days_since_auth_ok": days_since_auth,
            "days_since_auth_ok_anchor": probe.get("days_since_auth_ok_anchor"),
            "days_since_auth_ok_anchor_at": probe.get("days_since_auth_ok_anchor_at"),
            "liveness_state": probe.get("state") or credential_probe.UNKNOWN,
            "liveness_reason": probe.get("reason") or "",
            "auth_failure": probe.get("evidence"),
            "auth_failure_kind": probe.get("failure_kind") or "",
            "retryable": bool(probe.get("retryable")),
            "terminal": bool(probe.get("terminal")),
            "manual_action": probe.get("manual_action") or {"action": "none", "client": "", "label": ""},
            # 诊断到动作：已吊销 / 疑似被吊销时按来源给出重登步骤（码 + 客户端名），面板按码取文案；
            # 不需要人处理时为 None
            "relogin_guide": _guide(a, probe, source),
            # 迁移引导：external（客户端导入的只读快照）→ 换成本项目自己的登录。local / import 为 None。
            # 与 relogin_guide 互不替代：坏掉的 external 账号两段都该看到（怎么恢复 + 恢复成什么）
            "migrate_guide": migrate_guide,
            # 巡检侧独立原因（code + params + 下一步）：external 账号「随时会被客户端切号带走」，
            # 与临期 / 失效 / 续期失败分开，面板与日报 / 周报都读这一份
            "external_advisory": advisory,
            "alert_delivery": _alert_delivery(a),
            "last_no_session_at": _iso_local(ns["started_at"]) if ns else None,
            "last_no_session_code": ns["code"] if ns else "",
            "next_action": next_action,
            "action_label": action_label,
            "next_step": action_label,
            "renew_attempt": None,
        })

    summary = {"total": len(items), "expired": 0, "expiring_soon": 0, "ok": 0,
               "renewable": sum(1 for i in items if i["renewable"])}
    for item in items:
        summary[item["state"]] += 1
    summary["liveness_stale"] = sum(1 for i in items if i["reason_code"] == "liveness_stale")
    summary["revoked_terminal"] = sum(1 for i in items if i["reason_code"] == "revoked_terminal")
    summary["alerts_undelivered"] = sum(1 for i in items if (i["alert_delivery"] or {}).get("status") in ("skipped", "failed"))
    # 外部会话（只读快照）账号数：日报 / 周报那一行建议与面板都用这个数，0 时各处都不占位
    summary["external_session"] = sum(1 for i in items if i.get("external_advisory"))
    return {
        "ok": True,
        "mode": "readonly",
        "liveness_days": liveness_days,
        "generated_at": _iso(now_ts),
        "threshold_hours": threshold,
        # 可观测：默认值 + 哪些平台被覆盖（doctor 凭据块与面板设置页读同一份 describe()）
        "lead_hours": (cred_lead_hours.describe() if explicit_threshold is None
                       else {"default_hours": explicit_threshold, "default_source": "explicit",
                             "default_source_label": cred_lead_hours.SOURCE_LABELS["explicit"],
                             "overrides": [],
                             "text": f"按 {explicit_threshold:g} 小时阈值判定「即将到期」（调用方显式指定）"}),
        "summary": summary,
        "items": items,
        "platform_capability_summary": capability_matrix(),
    }


def capability_matrix() -> dict:
    """平台续期能力与有效期可推断性的静态说明（面板可展示，附代码依据）。"""
    return {
        "minimax": {"platform_name": "MiniMax", "auto_refresh_supported": True,
                    "access_expiry_inferable": True, "refresh_expiry_inferable": False,
                    "note": "有 refreshToken 且归属允许时可用 refresh_account 续；access 看 expiresAtMs（12 小时），refresh 为非 JWT 无法从凭据读期限"},
        "trae": {"platform_name": "Trae（国内/国际）", "auto_refresh_supported": True,
                 "access_expiry_inferable": True, "refresh_expiry_inferable": False,
                 "note": "access JWT 含 exp；refresh_token 为不透明轮换串（非 JWT），需设备私钥签名且不与客户端共享会话"},
        "qoder": {"platform_name": "Qoder（国内/国际）", "auto_refresh_supported": True,
                  "access_expiry_inferable": False, "refresh_expiry_inferable": False,
                  "note": "dt- 设备令牌非 JWT，凭据通常无 expires_at 时 access 不可推断（JWT 或显式 expires_at 时可推断）；PAT（pt-）不支持续期"},
        "workbuddy": {"platform_name": "WorkBuddy", "auto_refresh_supported": True,
                      "access_expiry_inferable": True, "refresh_expiry_inferable": True,
                      "note": "仅 session_owner=aiControl 的独立会话可由 aiControl 续（refresh JWT 30 天）；客户端会话 / 外部导入会话由持有方续"},
        "youdao": {"platform_name": "LobsterAI（有道龙虾）", "auto_refresh_supported": True,
                   "access_expiry_inferable": True, "refresh_expiry_inferable": True,
                   "note": "凭据带 refreshToken 时可续；access/refresh 为 JWT 时可读 exp"},
        "codearts": {"platform_name": "CodeArts", "auto_refresh_supported": True,
                     "access_expiry_inferable": True, "refresh_expiry_inferable": True,
                     "note": "OAuth 临时 STS 凭据（带 refresh_token）可续（expires_at 可推断，refresh JWT 约 30 天）；长期 AK/SK 无需续期"},
        "officeace": {"platform_name": "OfficeAce", "auto_refresh_supported": True,
                      "access_expiry_inferable": True, "refresh_expiry_inferable": True,
                      "note": "仅华为云 OAuth 云端模式（security_token + refresh_token）可续；本地 oc_sid Cookie 模式不可续且期限不透明"},
        "qwenwork": {"platform_name": "千问办公 QwenWork", "auto_refresh_supported": False,
                     "access_expiry_inferable": True, "refresh_expiry_inferable": False,
                     "note": "不支持 HTTP refreshToken 刷新；仅能从官方客户端 authFile 只读重读客户端已续好的 token，客户端也失效时必须人工重登"},
        "cookie_and_session_platforms": {
            "platforms": ["doubao", "badazi", "modelscope", "mirasim", "loomy", "xiaohuanxiong", "zcode",
                          "mimo", "longcat", "meoo", "tokenharbor", "river", "lingxi"],
            "platform_name": "Cookie / 会话 token / API Key 平台", "auto_refresh_supported": False,
            "access_expiry_inferable": False, "refresh_expiry_inferable": False,
            "note": "必须人工更新凭据；仅当 token / Cookie 内嵌 JWT 或显式 expiresAt/expires_at 时可推断到期，纯 Cookie / API Key 无法推断",
        },
    }



# ---------------------------------------------------------------- 显式自动续期与通知
ACTION_RENEW = "credential_renew"


def _record_action(account_id: int, ok: bool, result: str, code: str, message: str, now_dt: datetime,
                   detail: dict | None = None) -> None:
    """把一次续期尝试写进 action_records（同日同账号原地更新 attempts，遵守表唯一约束）。

    走 credential_service.record_renew_attempt：记录归属跟随账号属主，平台原文、失败分类与人工动作一起落库。
    """
    from . import credential_service

    credential_service.record_renew_attempt(account_id, ok, result, code, message,
                                            detail=detail, trigger="credential_expiry_watch", now_dt=now_dt)


def _should_attempt(item: dict) -> bool:
    if not item["renewable"]:
        return False
    if item["refresh_expires_in_hours"] is not None and item["refresh_expires_in_hours"] <= 0:
        return False
    if item.get("terminal"):
        # 已被服务端吊销（终态）：不再拿旧 refresh 去续——重试只会把整条会话族作废
        return False
    if item["state"] == "expiring_soon":
        return True
    return item["state"] == "expired" and item["reason_code"] in ("account_status_expired", "recent_no_session")


def build_alert_message(report: dict) -> dict:
    """把报告里的「已失效 / 即将到期」汇总成一条可发送的通知内容（纯函数构造，不发送）。"""
    from . import notifier, runlog

    expired = [i for i in report["items"] if i["state"] == "expired"]
    soon = [i for i in report["items"] if i["state"] == "expiring_soon"]
    total_bad = len(expired) + len(soon)
    level = "critical" if expired else "warn"
    title = f"凭据到期前瞻：{len(expired)} 个已失效、{len(soon)} 个即将到期" if total_bad else "凭据到期前瞻：全部正常"
    lead_text = str((report.get("lead_hours") or {}).get("text")
                    or f"按 {report['threshold_hours']:g} 小时阈值判定「即将到期」")
    lines = [f"检查范围：{report['summary']['total']} 个账号（{lead_text}）"]
    for label, group in (("已失效", expired), ("即将到期", soon)):
        if not group:
            continue
        lines.append(f"【{label}】")
        for item in group[:10]:
            hrs = item.get("expires_in_hours")
            left_txt = f"，剩 {hrs} 小时" if hrs is not None and hrs > 0 else (f"，已过期 {abs(hrs)} 小时" if hrs is not None else "")
            step = runlog.redact(str(item["action_label"] or ""))[:120]
            lines.append(f"· {item['alias']}（{item['platform_name']}）：{runlog.redact(item['reason'])}{left_txt} → {step}")
        if len(group) > 10:
            lines.append(f"· 另有 {len(group) - 10} 个{label}账号，详见接口 /api/accounts/credential-expiry")
    msg = notifier.message(title, lines, level)
    return {"title": title, "lines": lines, "text": notifier.plain(msg), "level": level}


def _provider_alignment(now_dt: datetime, *, notify: bool, live_dir, skip: bool,
                        notify_result: dict | None, log: bool = True) -> dict:
    """ZCode provider 对齐检查（zcode_provider_check.check）：一致 / 错位 / 无额度三态，错位时告警一次。

    只读、只报警：不改客户端的任何文件（要动手的交给 tools/check_zcode_provider_alignment.py --apply）。
    告警发不出去要明说（沿用 emit_verified 的口径），并记进这一轮前瞻的送达账，不能静默通过。
    log=False 时不写运行日志（面板上手动点「重新检查」用，免得每点一次就多一行）。
    """
    from . import notifier, runlog, zcode_provider_check
    if skip:
        return {"state": "skipped", "reason": "single_account", "alert": None}
    live = Path(live_dir) if live_dir is not None else zcode_provider_check.default_live_dir()
    if live is None or not Path(live).is_dir():
        return {"state": "not_installed", "live_dir": str(live) if live is not None else None, "alert": None}
    try:
        found = zcode_provider_check.check(live, now=now_dt)
    except Exception as exc:
        # 只读巡检：任何异常都不能拖垮凭据前瞻
        runlog.warn("credential", f"ZCode provider 对齐检查出错（{type(exc).__name__}），本轮跳过")
        return {"state": "error", "reason": type(exc).__name__, "live_dir": str(live), "alert": None}

    out = {key: found.get(key) for key in (
        "state", "family", "plan", "provider_id", "expected", "actual", "domain", "default_provider_id",
        "remaining_units", "total_units", "used_units", "at", "source", "quota_reason", "problems",
        "suggestion", "note",
        # 目标套餐在客户端里还列不列得出来（Start Plan 被官方停用后就是这样）：卡片据此换文案
        "expected_available", "expected_available_state", "expected_provider_key")}
    out["live_dir"] = str(live)
    out["alert"] = None
    # 「无法判定」和「错位」都是要人看一眼的事，用 warn；一致才用 info
    if log:
        log_fn = runlog.info if found["state"] == zcode_provider_check.STATE_ALIGNED else runlog.warn
        log_fn("credential", f"ZCode provider 对齐：{found['note']}")

    if found["state"] == zcode_provider_check.STATE_MISALIGNED and notify:
        title, lines, severity = zcode_provider_check.alert_message(found)
        msg = notifier.message(title, lines, severity)
        key = zcode_provider_check.alert_dedup_key(found, now_dt)
        try:
            sent = notifier.emit_verified(zcode_provider_check.ALERT_EVENT, msg, account_id=None, dedup_key=key)
        except Exception as exc:
            sent = {"status": "failed", "delivered": False, "problem": f"通知发送异常（{type(exc).__name__}）"}
            runlog.warn("credential", f"告警没有发出去（异常）：ZCode provider 错位告警发送异常（{type(exc).__name__}）")
        out["alert"] = {"kind": zcode_provider_check.ALERT_KIND, "event": zcode_provider_check.ALERT_EVENT,
                        "dedup_key": key, "status": sent.get("status"), "delivered": bool(sent.get("delivered")),
                        "problem": sent.get("problem") or "", "text": notifier.plain(msg)}
        if notify_result is not None:
            _merge_alignment_delivery(notify_result, found, out["alert"])
    return out


def _merge_alignment_delivery(result: dict, found: dict, alert: dict) -> None:
    """把对齐告警的送达结果并进这一轮前瞻的送达账：没发出去就记进 undelivered，不能静默通过。"""
    from . import runlog
    result["attempted"] += 1
    if alert["delivered"]:
        result["deduped" if alert["status"] == "deduped" else "sent"] += 1
    else:
        result["failed"] += 1
        result["undelivered"].append({"account_id": None, "alias": f"ZCode {found['family']} 家族",
                                      "kind": alert["kind"], "family": found["family"],
                                      "status": alert["status"], "error": runlog.redact(str(alert["problem"] or ""))[:120]})
    if result["undelivered"]:
        reasons = "；".join(dict.fromkeys(u.get("error") for u in result["undelivered"] if u.get("error"))) \
            or "通知发送异常"
        result["problem"] = (f"{len(result['undelivered'])} 条告警没发出去："
                             if result["sent"] or result["deduped"] else "") + reasons
    result["delivered"] = not result["undelivered"]


# 与 tools/check_zcode_provider_alignment.py 同一口径的退出码：0 一致 / 2 错位 / 3 无法判定；
# 其余（没装客户端 / 跳过 / 检查出错）按工具本体的 1。面板上的「命令行复核」提示照这个写
ALIGN_EXIT_BY_STATE = {"aligned": 0, "misaligned": 2, "no_quota": 3}
ALIGN_EXIT_TOOL = 1


def provider_alignment_report(now: datetime | None = None) -> dict:
    """面板 ZCode 卡片「重新检查」要的只读结果：复用每日前瞻里那次检查。

    和前瞻里的那次只有一点不同：这是人主动来看的，不是巡检——所以不告警（也就不记送达账）、不写运行日志。
    只读本机客户端的配置与日志，不联网、不改任何文件；要动手的去跑命令行工具的 --apply，这里不提供。
    """
    now_dt = _now(now)
    out = _provider_alignment(now_dt, notify=False, live_dir=None, skip=False, notify_result=None, log=False)
    out["ok"] = True
    out["checked_at"] = now_dt.isoformat(timespec="seconds")
    out["exit_code"] = ALIGN_EXIT_BY_STATE.get(out["state"], ALIGN_EXIT_TOOL)
    return out


def run(threshold_hours=None, auto_renew: bool = False, notify: bool = False,
        account_id: int | None = None, now=None, request=None, zcode_live_dir=None) -> dict:
    """执行一次凭据到期前瞻检查：默认纯只读；auto_renew=True 显式续期；notify=True 发通知。

    全量前瞻会顺带做一次 ZCode provider 对齐检查（只读）：zcode_live_dir 指定看哪份数据目录，不传按切号流程
    同一套定位（没装客户端就跳过）。只查单个账号时不做这项检查。
    """
    from . import credential_service, notifier, runlog

    if not isinstance(auto_renew, bool) or not isinstance(notify, bool):
        raise ValueError("auto_renew 与 notify 必须是布尔值（只有显式 true 才会执行续期或发送通知）")
    base = inspect_credentials(threshold_hours=threshold_hours, now=now, account_id=account_id)
    threshold = base["threshold_hours"]
    now_dt = _now(now)

    attempts_by_id: dict[int, dict] = {}
    renewed = failed = deferred = attempted = revoked = 0

    if auto_renew:
        for item in list(base["items"]):
            if not _should_attempt(item):
                continue
            aid = item["account_id"]
            fresh = db.one("SELECT renew_retry_at FROM accounts WHERE id = ?", (aid,))
            retry_raw = fresh["renew_retry_at"] if fresh else item.get("renew_retry_at")
            retry_dt = None
            if retry_raw:
                try:
                    retry_dt = datetime.fromisoformat(str(retry_raw).replace("Z", "+00:00"))
                    retry_dt = retry_dt.replace(tzinfo=None) if retry_dt.tzinfo is not None else retry_dt
                except ValueError:
                    retry_dt = None
            if retry_dt is not None and retry_dt > now_dt:
                deferred += 1
                attempts_by_id[aid] = {
                    "attempted": False, "ok": None, "skipped": "backoff",
                    "code": "renew_backoff", "retry_at": retry_dt.isoformat(timespec="seconds"),
                    "message": f"处于续期失败退避期，到 {retry_dt.isoformat(timespec='seconds')} 前不再自动重试",
                }
                continue

            attempted += 1
            try:
                res = credential_service.refresh_account(aid)
            except Exception as exc:
                res = {"ok": False, "result": "failed", "code": "exception",
                       "message": f"续期调用异常（{type(exc).__name__}）：{exc}"}

            ok = bool(res.get("ok"))
            msg = runlog.redact(str(res.get("message") or ""))[:300]
            code = str(res.get("code") or "")
            if ok:
                renewed += 1
                db.update("accounts", aid, {"renew_fail_count": 0, "renew_retry_at": None})
                _record_action(aid, True, "ok", code or "0", msg or "续期成功", now_dt)
                runlog.info("credential", f"凭据前瞻续期成功：账号 #{aid}（{item['alias']}）")
            elif code in credential_service.RENEW_SKIP_CODES:
                # 另一个进程刚续过 / 正在续：这一轮不算失败，也不排退避
                deferred += 1
                attempts_by_id[aid] = {"attempted": True, "ok": False, "skipped": "other_process",
                                       "code": code, "message": msg}
                continue
            else:
                res_result = str(res.get("result") or "failed")
                if res_result not in ("no_session", "failed", "cooldown"):
                    res_result = "failed"
                kind = credential_service.classify_failure(res, aid)
                if kind == credential_service.authfail.REVOKED:
                    # 被服务端吊销 / 拒绝：终态——不计数、不排退避（再试只会把整条会话族作废），原文留给凭据面板
                    revoked += 1
                    failed += 1
                    db.update("accounts", aid, {"renew_retry_at": None})
                    # 台账写清真实原因：平台原文 + 失败分类 + 「去哪台客户端做什么、回来做什么」
                    action = credential_probe.manual_action(item["platform"], credential_probe.REVOKED)
                    credential_service.record_renew_attempt(
                        aid, False, res_result, code, msg,
                        detail={**(res.get("data") or {}), "auth_failure": kind, "terminal": True,
                                "retryable": False, "manual_action": action},
                        trigger="credential_expiry_watch", now_dt=now_dt)
                    runlog.warn("credential", f"凭据前瞻：续期被服务端拒绝（终态，不再自动重试）："
                                              f"账号 #{aid}（{item['alias']}）：{msg}")
                    try:
                        fail_msg = notifier.message(
                            f"凭据自动续期被拒：{item['alias']}",
                            [f"{item['alias']}（{item['platform_name']}）的登录态已被服务端拒绝，不会自动重试。",
                             f"原因：{msg or '未返回原因'}",
                             action["label"]],
                            "critical")
                        notifier.emit("cred_expiring", fail_msg, account_id=aid,
                                      dedup_key=f"cred_revoked|{aid}|{now_dt.date().isoformat()}")
                    except Exception:
                        pass
                else:
                    failed += 1
                    row = db.one("SELECT renew_fail_count FROM accounts WHERE id = ?", (aid,))
                    count = int((row["renew_fail_count"] if row else 0) or 0) + 1
                    retry_after_dt = now_dt + timedelta(seconds=credential_service.renew_backoff_seconds(count))
                    db.update("accounts", aid, {"renew_fail_count": count,
                                                "renew_retry_at": retry_after_dt.isoformat(timespec="seconds")})
                    # 临时失败才进重试队列；台账写清这是哪一类失败（网络 / 5xx / 超时）
                    _record_action(aid, False, res_result, code, f"第 {count} 次失败：{msg}", now_dt,
                                   detail={"auth_failure": kind or "transient", "retryable": True,
                                           "manual_action": {"action": "none", "client": "", "label": ""}})
                    runlog.warn("credential", f"凭据前瞻续期失败（第 {count} 次，退避至 {retry_after_dt.isoformat(timespec='seconds')}）："
                                              f"账号 #{aid}（{item['alias']}）：{msg}")
                    if count >= credential_service.RENEW_FAIL_NOTIFY_THRESHOLD or res_result == "no_session":
                        try:
                            fail_msg = notifier.message(
                                f"凭据自动续期{'被拒' if res_result == 'no_session' else '连续失败'}：{item['alias']}",
                                [f"{item['alias']}（{item['platform_name']}）自动续期未成功（第 {count} 次），已设置退避避免反复重试。",
                                 f"原因：{msg or '未返回原因'}",
                                 "若为续期被拒请到平台重新登录后更新凭据（系统不会自动重登）。"],
                                "critical" if res_result == "no_session" else "warn")
                            notifier.emit("cred_expiring", fail_msg, account_id=aid,
                                          # 去重键带日期：以前没有日期，连续失败计数的档位（1/2/many）用过一次就被永久占住，
                                          # 以后同样档位的失败再也发不出去（账号恢复过一次、下次再坏就彻底静默）。
                                          # 现在「同一档位每天最多一条」，既不刷屏也不会永不发。
                                          dedup_key=f"cred_expiry_renew_fail|{aid}|"
                                                    f"{count if count < 3 else 'many'}|{res_result}|"
                                                    f"{now_dt.date().isoformat()}")
                        except Exception:
                            pass
            attempts_by_id[aid] = {"attempted": True, "ok": ok, "skipped": "", "code": code, "message": msg}

        try:
            from . import auth
            auth.audit("credential.renew_batch",
                       f"凭据前瞻自动续期：尝试 {attempted}，成功 {renewed}，失败 {failed}，退避跳过 {deferred}",
                       user=getattr(getattr(request, "state", None), "user", None) if request is not None else None,
                       ip=auth.ip_of(request) if request is not None else "")
        except Exception:
            pass

        # 复核（续期后）沿用调用方原来的口径：显式给了才固定，没给仍按平台覆盖各自判
        report = inspect_credentials(threshold_hours=threshold_hours, now=now, account_id=account_id)
        for item in report["items"]:
            att = attempts_by_id.get(item["account_id"])
            if att is not None:
                item["renew_attempt"] = att
                row = db.one("SELECT renew_fail_count, renew_retry_at FROM accounts WHERE id = ?", (item["account_id"],))
                item["renew_fail_count"] = int(row["renew_fail_count"] or 0) if row else 0
                item["renew_retry_at"] = str(row["renew_retry_at"]) if row and row["renew_retry_at"] else None
    else:
        report = base

    report["mode"] = "auto_renew" if auto_renew else "readonly"
    report["auto_renew"] = auto_renew
    report["notify"] = notify
    summary = report["summary"]
    summary.update({"renew_attempted": attempted, "renewed": renewed, "renew_failed": failed,
                    "renew_deferred": deferred, "renew_revoked": revoked})
    summary["expired"] = sum(1 for i in report["items"] if i["state"] == "expired")
    summary["expiring_soon"] = sum(1 for i in report["items"] if i["state"] == "expiring_soon")
    summary["ok"] = sum(1 for i in report["items"] if i["state"] == "ok")

    report["notification_preview"] = build_alert_message(report)
    report["notify_result"] = None
    if notify:
        channels = notifier.configured_channels()
        if not channels:
            # 通道不可用本身要可观测：哪怕今天没有账号要告警，也先说一声——之后的告警一条都发不出去
            runlog.warn("notify", "没有配置通知渠道：登录失效 / 凭据到期的告警一条都发不出去，请在「通知」里至少配置一个能用的渠道")
        targets = [i for i in report["items"] if i["state"] in ("expired", "expiring_soon")]
        sent_ok = deduped = notify_failed = 0
        undelivered: list[dict] = []
        problems: list[str] = []
        for item in targets:
            hrs = item.get("expires_in_hours")
            bucket = "gone" if item["state"] == "expired" else ("24h" if hrs is not None and hrs <= 24 else "soon")
            msg = notifier.message(
                f"{'登录凭据已失效' if item['state'] == 'expired' else '登录凭据即将到期'}：{item['alias']}",
                [f"{item['alias']}（{item['platform_name']}）：{runlog.redact(item['reason'])}",
                 f"下一步：{runlog.redact(item['action_label'])}"],
                "critical" if item["state"] == "expired" else "warn")
            aid = item["account_id"]
            try:
                # emit_verified：没配渠道 / 渠道失败 / 事件被关都在运行日志里明说，不再默默跳过
                r = notifier.emit_verified("cred_expiring", msg, account_id=aid,
                                           dedup_key=f"cred_expiry_watch|{aid}|{item['state']}|{bucket}")
                st = r.get("status")
                if r.get("delivered"):
                    if st == "deduped":
                        deduped += 1
                    else:
                        sent_ok += 1
                else:
                    notify_failed += 1
                    undelivered.append({"account_id": aid, "alias": item["alias"], "status": st,
                                        "error": runlog.redact(str(r.get("problem") or ""))[:120]})
                    if r.get("problem") and r["problem"] not in problems:
                        problems.append(r["problem"])
            except Exception as exc:
                notify_failed += 1
                undelivered.append({"account_id": aid, "alias": item["alias"], "status": "failed",
                                    "error": type(exc).__name__})
                runlog.warn("credential", f"告警没有发出去（异常）：账号 #{aid} 的凭据前瞻通知发送异常（{type(exc).__name__}）")
        delivered = not undelivered
        problem = ""
        if undelivered:
            if sent_ok or deduped:
                problem = f"{len(undelivered)} 条告警没发出去：" + "；".join(problems[:3] or ["通知发送异常"])
            else:
                problem = problems[0] if problems else "告警一条都没发出去：通知发送异常"
        report["notify_result"] = {"attempted": len(targets), "sent": sent_ok, "deduped": deduped,
                                   "failed": notify_failed, "delivered": delivered, "channel_ready": bool(channels),
                                   "problem": problem, "undelivered": undelivered}
        # 外部会话（客户端只读快照）：**不等它下次切号失效才发现**——按账号每天一条迁移建议。
        # 独立事件 + 独立 code，不并进上面那笔「本轮告警有没有送到」的账（那是「已经坏了」的账），
        # 去重与既有告警同一套：dedup_key 带日期，同一账号同一天最多一条。
        external_items = [i for i in report["items"] if i.get("external_advisory")]
        ext = {"attempted": 0, "sent": 0, "deduped": 0, "failed": 0, "delivered": True,
               "channel_ready": bool(channels), "code": EXTERNAL_REASON_CODE, "undelivered": []}
        for item in external_items:
            aid = item["account_id"]
            ext["attempted"] += 1
            try:
                built = external_alert_message(item)
                r = notifier.emit_verified(EXTERNAL_ALERT_EVENT,
                                          notifier.message(built["title"], built["lines"], built["level"]),
                                          account_id=aid, dedup_key=item["external_advisory"]["dedup_key"])
            except Exception as exc:                              # noqa: BLE001 - 一条发不出去不能拖垮整轮巡检
                ext["failed"] += 1
                ext["undelivered"].append({"account_id": aid, "alias": item["alias"], "status": "failed",
                                           "error": type(exc).__name__})
                runlog.warn("credential", f"外部会话迁移建议没有发出去（异常）：账号 #{aid}（{item['alias']}）")
                continue
            # 去重与送达是两件事：被认领（deduped）也算「今天这条已经处理过」，但没真送到仍要进未送达账
            status = str(r.get("status") or "")
            if status == "deduped":
                ext["deduped"] += 1
            elif r.get("delivered"):
                ext["sent"] += 1
            else:
                ext["failed"] += 1
            if not r.get("delivered"):
                ext["undelivered"].append({"account_id": aid, "alias": item["alias"],
                                           "status": status or "failed",
                                           "error": runlog.redact(str(r.get("problem") or ""))[:120]})
        ext["delivered"] = not ext["undelivered"]
        report["notify_result"]["external_session"] = ext

    # 顺带跑一次 ZCode provider 对齐检查：只读本机日志与配置，不联网、不改文件
    report["provider_alignment"] = _provider_alignment(
        now_dt, notify=notify, live_dir=zcode_live_dir, skip=account_id is not None,
        notify_result=report["notify_result"])

    return report
