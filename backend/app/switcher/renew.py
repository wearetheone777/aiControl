"""WorkBuddy 快照续期、自动恢复与切后回写（2026-12-24 真实事故修复）。

事实（来自本机 5.13.2 客户端日志）：
- 客户端开着时自己续期并改写 auth/workbuddy-desktop.info；aiControl 原来的快照只在切换时的
  「备份」步复制现场，槽里的令牌通常比客户端现场旧。
- 服务端会把会话判为失效（401 invalid_token / "session expired or invalid"），客户端随即弹
  「登录已过期」、自动登出并删掉 auth 文件。2026-12-24 00:05:41 账号 #49 就是这样掉线的；
  00:06:31 用户点切换，aiControl 又把那份已失效会话的快照原样还原回去，客户端启动后续期照样
  被拒（00:06:35 再弹一次「登录已过期」）—— 用户看到的就是「切换账号失败，又让我重新登录」。

这里补三件事，只对定位配置里写了 "refresh": "workbuddy_refresh" 的客户端生效：

1. refresh_snapshot：切换前先拿目标快照自己的 refreshToken 向服务端续期一次（不碰账号库、不碰
   客户端现场）。成功 → 新令牌对封回快照再还原；被服务端拒绝（会话已失效）→ 进入自动恢复链。
2. recover_snapshot：快照失效时按顺序自动恢复，恢复成功就继续切换，都失败才要求用户登录一次：
   - 账号库里同 uid 账号的凭据（refreshToken）续期一次；
   - 浏览器登录态：按客户端同一条设备授权链路申请 state，打开浏览器里的登录页；浏览器里如果
     还剩该账号的有效登录态，页面会自动完成授权，token 轮询拿到后写回快照与账号库；需要扫码
     或验证码（浏览器里没有有效登录态）就如实失败，不硬撑。
   WorkBuddy 客户端登录时弹出的就是这个浏览器授权页，所以浏览器里登录过同一账号时可以直接复用。
3. capture_after_start：切换成功、客户端启动后若自己续期改写了 auth 文件，把新现场回写进目标
   快照，缩短快照与现场的差距。

纪律：优先用已有令牌续期，不新造登录态；续期/恢复结果只写快照库与账号库，不动客户端现场
（客户端现场只由 flow 在客户端已关闭后还原）；日志与消息里不带令牌。

独立会话（2026-12-24 01:28 事故后的硬规则）：WorkBuddy 的 refreshToken 是一次性轮换的，同一份
会话被两个消费者（桌面客户端 / wb2api / aiControl）同时拿着，谁先续期另一边的令牌就作废，
服务端还会把整条会话吊销。所以：
- 客户端快照里只放「客户端自己的独立会话」：由客户端 OAuth 授权新建，或客户端现场回写；
- 账号库凭据、外部工具（wb2api 等）的会话都**不**写进客户端快照，也不拿来切前续期；
- 快照 meta 标了 recovered_from=external / external_shared 的，视为共享会话：不续期、不还原，
  切到它就直接走浏览器授权新建一条独立会话。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from pathlib import Path

import httpx

from .. import db
from ..adapters.credentials import jwt_exp, jwt_uid, pick, timestamp
from ..adapters.workbuddy import CLIENT_UA, REFRESH_PATH, SESSION_DEAD_MARKERS, STATUS_PATHS
from ..channels import keys
from . import locator, profiles

REFRESH_METHOD = "workbuddy_refresh"
DEFAULT_DOMAIN = "www.workbuddy.cn"
INTL_DOMAIN = "www.workbuddy.ai"
CAPTURE_WAIT = 6.0         # 切后等客户端自己续期改写 auth 文件的最长秒数（实测它启动后 2 秒内就会刷）
RECOVER_BROWSER_WAIT = 15.0  # 自动恢复时等浏览器完成授权的最长秒数：浏览器已登录时几秒就完，没登录就早点放弃


def enabled(spec: dict) -> bool:
    """这个客户端要不要走「切前续期 / 自动恢复 / 切后回写」。"""
    return str((spec or {}).get("refresh") or "") == REFRESH_METHOD


def externally_managed(credential) -> bool:
    """凭据是不是从外部工具收编来的会话（externalSession 标记）：是的话续期归外部工具。

    照 §3.9「续期只能有一方」：wb2api 之类的工具正在用同一份登录态时，aiControl 只读复用、
    不主动轮换 refreshToken（两边同时轮换会互相作废）；真失效了再走恢复链重新找登录态。
    """
    if isinstance(credential, str):
        try:
            credential = json.loads(credential or "{}")
        except ValueError:
            return False
    return isinstance(credential, dict) and bool(credential.get("externalSession"))


SHARED_SNAPSHOT_SOURCES = ("external",)


def snapshot_is_shared(key: str, uid: str) -> bool:
    """目标快照里装的是不是外部工具（wb2api 等）收编来的共享会话。

    共享会话的 refreshToken 还被原持有方拿着：aiControl 不续期、也不还原给客户端；客户端
    要切过去就走浏览器授权新建一条独立会话。"""
    try:
        meta = profiles.read_meta(key, uid) or {}
    except Exception:
        return False
    return (str(meta.get("recovered_from") or "") in SHARED_SNAPSHOT_SOURCES
            or bool(meta.get("external_shared")))


def auth_rel(spec: dict) -> str:
    return str((spec or {}).get("auth_file") or "workbuddy-desktop.info").replace("\\", "/")


def _claims(token: str) -> dict:
    try:
        segment = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
    except (IndexError, ValueError):
        return {}


def _post_refresh(domain: str, refresh_token: str, enterprise_id: str = "") -> httpx.Response:
    """与桌面端同一个续期接口（adapters/workbuddy.py 的 _refresh 同一组头）。"""
    headers = {"X-Refresh-Token": refresh_token, "X-Auth-Refresh-Source": "workbuddy",
               "Accept": "application/json", "Content-Type": "application/json", "User-Agent": CLIENT_UA}
    if enterprise_id:
        headers["X-Enterprise-Id"] = enterprise_id
    return httpx.post(f"https://{domain}{REFRESH_PATH}", headers=headers, json={}, timeout=15.0)


def _jwt_id(token: str) -> str:
    """令牌指纹（jti 或哈希前 12 位）：只用于日志与 meta，便于对账，不是凭据本身。"""
    claims = _claims(token)
    jti = str(claims.get("jti") or "").strip()
    if jti:
        return jti[:36]
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


def _num(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _auth_entry(files: list, spec: dict):
    rel = auth_rel(spec)
    return next((f for f in files if str(f.get("path") or "").replace("\\", "/") == rel), None)


def _apply_to_snapshot(key: str, uid: str, spec: dict, access: str, new_refresh: str, domain: str, *,
                       expires_at: float | None = None, expires_in: float = 0.0,
                       expect_uid: str = "", meta_extra: dict | None = None) -> dict:
    """把服务端新发的令牌对封进目标快照的 auth 文件（不碰客户端现场）。

    只改 auth 里的令牌与时间字段；account 的 uid 与目标不一致时拒绝写入，防误覆盖。
    """
    try:
        files = profiles.read(key, uid)
    except profiles.ProfileError as e:
        return {"ok": False, "dead": False, "message": e.message}
    entry = _auth_entry(files, spec)
    if entry is None:
        return {"ok": False, "dead": False, "message": f"快照里没有 {auth_rel(spec)}"}
    try:
        data = json.loads(entry["data"].decode("utf-8"))
        auth = data.get("auth")
        if not isinstance(auth, dict):
            raise ValueError("没有 auth")
    except (ValueError, KeyError, TypeError):
        return {"ok": False, "dead": False, "message": "快照里的 WorkBuddy 登录态文件结构无法识别"}
    account = data.get("account") if isinstance(data.get("account"), dict) else {}
    current_uid = str(account.get("uid") or "").strip()
    if expect_uid and current_uid and current_uid != str(expect_uid):
        return {"ok": False, "dead": False,
                "message": f"快照里的账号是 {current_uid}，不是目标账号 {expect_uid}，拒绝覆盖"}
    envelope = keys.looks_encrypted(auth.get("accessToken"))
    secret = ""
    if envelope:
        try:
            key_id = str((keys.peek(auth.get("accessToken")) or {}).get("key_id") or "")
            secret = keys.available_secret(key_id)[0] or ""
        except (keys.EnvelopeError, TypeError, keys.SourceError):
            secret = ""
        if not secret:
            return {"ok": False, "dead": False,
                    "message": "本机没有 WorkBuddy 的登录态加密密钥，读不出现有快照/封不进新令牌"}

    def seal(value: str) -> str:
        return keys.seal(value, secret) if envelope else value

    now = time.time()
    now_ms = int(now * 1000)
    exp = float(expires_at or 0) or jwt_exp(access) or (now + expires_in if expires_in > 0 else now)
    exp_ms = int(exp * 1000)
    refresh_exp = jwt_exp(new_refresh) or (exp + 30 * 86400)
    auth["accessToken"] = seal(access)
    auth["refreshToken"] = seal(new_refresh)
    auth["domain"] = str(domain or auth.get("domain") or DEFAULT_DOMAIN).lower()
    auth["expiresAt"] = exp_ms
    auth["refreshExpiresAt"] = int(refresh_exp * 1000)
    auth["lastRefreshTime"] = now_ms
    if "expiresIn" in auth:
        auth["expiresIn"] = max(int(exp - now), 0)
    session = str(_claims(access).get("sid") or _claims(access).get("session_state") or "").strip()
    if session:
        auth["sessionState"] = session
    payload = [{"path": f["path"], "data": (json.dumps(data, ensure_ascii=False).encode("utf-8")
                                             if f is entry else f["data"])} for f in files]
    previous = profiles.read_meta(key, uid) or {}
    meta = {k: v for k, v in previous.items() if k not in ("saved_at", "files", "bytes")}
    meta.update({"probed_uid": uid, "auto": False})
    meta.update(meta_extra or {})
    profiles.write_files(key, uid, payload, meta=meta)
    until = time.strftime("%m-%d %H:%M", time.localtime(exp))
    return {"ok": True, "dead": False, "expires_at": exp_ms / 1000, "until": until}


def _parse_refresh(reply) -> dict:
    """解析续期响应：成功返回新令牌对，失败区分「会话失效(dead)」与其它原因。"""
    status = int(getattr(reply, "status_code", 0) or 0)
    text = str(getattr(reply, "text", "") or "")
    try:
        raw = reply.json()
        raw = raw if isinstance(raw, dict) else {}
    except Exception:
        raw = {}
    # 真实响应（5.13 实测）：{"code": 0, "msg": "OK", "data": {"accessToken", "refreshToken", ...}}
    body = raw.get("data") if isinstance(raw.get("data"), dict) else raw
    dead = status in (401, 403) or any(marker in text for marker in SESSION_DEAD_MARKERS)
    access = str(pick(body, "accessToken", "access_token", "token") or "").strip()
    if dead or not (200 <= status < 300) or not access:
        detail = "服务端判定这个账号的会话已失效" if dead else (
            f"code={raw.get('code')} {raw.get('msg') or ''}".strip() or f"HTTP {status}")
        return {"ok": False, "dead": bool(dead), "detail": detail}
    return {"ok": True, "dead": False, "access": access,
            "refresh": str(pick(body, "refreshToken", "refresh_token") or "").strip(),
            "domain": str(pick(body, "domain") or "").strip().lower(),
            "expires_in": _num(pick(body, "expiresIn") or 0)}


def refresh_snapshot(key: str, uid: str, spec: dict, *, post=None) -> dict:
    """用快照里的 refreshToken 向服务端续期一次，并把新令牌对封回快照。

    返回 {"ok", "dead", "message", "expires_at"}：dead=True 表示服务端明确拒绝（快照已作废）。
    共享会话（外部工具收编来的）不续期：续期权归原持有方，两边轮换会互相作废。
    """
    if snapshot_is_shared(key, uid):
        return {"ok": False, "dead": False,
                "message": "目标快照里的会话来自外部工具（共享 refreshToken），续期归原持有方；不在这里续期"}
    try:
        files = profiles.read(key, uid)
    except profiles.ProfileError as e:
        return {"ok": False, "dead": False, "message": e.message}
    entry = _auth_entry(files, spec)
    if entry is None:
        return {"ok": False, "dead": False, "message": f"快照里没有 {auth_rel(spec)}"}
    try:
        data = json.loads(entry["data"].decode("utf-8"))
        auth = data.get("auth")
        if not isinstance(auth, dict):
            raise ValueError("没有 auth")
    except (ValueError, KeyError, TypeError):
        return {"ok": False, "dead": False, "message": "快照里的 WorkBuddy 登录态文件结构无法识别"}
    envelope = keys.looks_encrypted(auth.get("accessToken"))
    secret = ""
    if envelope:
        try:
            key_id = str((keys.peek(auth.get("accessToken")) or {}).get("key_id") or "")
            secret = keys.available_secret(key_id)[0] or ""
        except (keys.EnvelopeError, TypeError, keys.SourceError):
            secret = ""
        if not secret:
            return {"ok": False, "dead": False,
                    "message": "本机没有 WorkBuddy 的登录态加密密钥，读不出现有快照的 refreshToken"}
    try:
        refresh_token = keys.open_field(auth.get("refreshToken"), secret).strip()
    except keys.EnvelopeError as e:
        return {"ok": False, "dead": False, "message": f"快照里的 refreshToken 解不开：{e.message}"}
    if not refresh_token:
        return {"ok": False, "dead": True, "message": "快照里没有 refreshToken"}
    account = data.get("account") if isinstance(data.get("account"), dict) else {}
    domain = str(auth.get("domain") or DEFAULT_DOMAIN).strip().lower() or DEFAULT_DOMAIN
    enterprise = str(account.get("enterpriseId") or "").strip()
    send = post or _post_refresh
    try:
        reply = send(domain, refresh_token, enterprise)
    except Exception as e:  # 网络层失败：不算快照失效
        return {"ok": False, "dead": False, "message": f"续期请求没发出去（{type(e).__name__}）：{e}"}
    parsed = _parse_refresh(reply)
    if not parsed["ok"]:
        return {"ok": False, "dead": parsed["dead"],
                "message": f"服务端拒绝了快照里的 refreshToken（{parsed['detail']}）"}
    new_refresh = parsed["refresh"] or refresh_token
    applied = _apply_to_snapshot(key, uid, spec, parsed["access"], new_refresh,
                                 parsed["domain"] or domain, expires_in=parsed["expires_in"], expect_uid=uid,
                                 meta_extra={"renewed_at": db.now(), "refresh_id": _jwt_id(new_refresh)})
    if not applied["ok"]:
        return {"ok": False, "dead": False, "message": applied["message"]}
    applied["message"] = f"目标账号快照的登录令牌已向服务端续期（新令牌有效至 {applied['until']}），切过去即用新令牌"
    return applied


# ---------------------------------------------------------------- 快照失效后的自动恢复

def _save_account_tokens(key: str, uid: str, access: str, refresh_token: str, domain: str,
                         expires_at: float | None, account_id: int | None = None) -> None:
    """把恢复得到的新令牌同步回账号库（这个 uid 的账号；account_id 给了就只改那一条）。失败不影响快照。"""
    try:
        from ..services import checkin_service as cs
        from . import auto
        patch = {"accessToken": access, "refreshToken": refresh_token, "domain": domain}
        if expires_at:
            patch["expiresAt"] = int(expires_at)
        ids = [int(account_id)] if account_id else [int(c["account_id"]) for c in auto._candidates(key)
                                                     if str(c["uid"]) == str(uid)]
        for aid in dict.fromkeys(ids):
            row = db.one("SELECT * FROM accounts WHERE id = ?", (aid,))
            if row:
                cs.save_credential(row, patch)
    except Exception:
        return


def recover_from_account(key: str, uid: str, spec: dict, *, post=None) -> dict:
    """账号库凭据属于 aiControl 自己，不能再写进客户端快照（独立会话原则）。

    WorkBuddy 的 refreshToken 一次性轮换：同一份会话写进快照后，客户端与 aiControl 两边谁先续期
    都会让另一边的令牌作废。客户端要切过去只能走浏览器授权新建一条独立会话。
    """
    return {"ok": False, "dead": False,
            "message": "账号库里的会话属于 aiControl 自己，不能再写进客户端快照（同一份 refreshToken 只能一个消费者持有）"}


def _snapshot_domain(key: str, uid: str, spec: dict) -> str:
    """目标快照里记录的登录域名（www.workbuddy.cn / www.workbuddy.ai），浏览器授权页要用同一个。"""
    default = INTL_DOMAIN if str((spec or {}).get("edition") or "") == "intl" else DEFAULT_DOMAIN
    try:
        files = profiles.read(key, uid)
        entry = _auth_entry(files, spec)
        data = json.loads(entry["data"].decode("utf-8"))
        auth = data.get("auth") if isinstance(data.get("auth"), dict) else {}
        return str(auth.get("domain") or default).strip().lower() or default
    except Exception:
        return default


def _browser_login(edition: str, host: str, wait: float, flow_factory=None) -> dict:
    """向平台申请一次登录 state 并打开浏览器授权页，等浏览器把授权走完。

    浏览器里还登录着同一账号时，页面会直接完成授权，token 由平台轮询拿到；需要扫码/验证码时
    等满 wait 秒就放弃，不拖着切换流程。flow_factory 只在测试里注入。
    """
    if flow_factory is not None:
        flow = flow_factory(edition, host, wait)
    else:
        from ..logins.workbuddy import WorkBuddyLoginFlow
        # 流程自己的超时设得比这里长：由这里统一判超时并给「浏览器没有登录态」的说明
        flow = WorkBuddyLoginFlow(edition, host=host, wait=max(int(wait) + 60, 60))
    flow.start()
    deadline = time.time() + max(float(wait), 0.1)
    while True:
        result = flow.poll()
        status = result.get("status")
        if status in ("ok", "failed"):
            flow.close()
            return result
        if time.time() >= deadline:
            flow.cancel()
            return {"status": "failed",
                    "message": f"{int(wait)} 秒内浏览器没有完成授权（浏览器里可能没有这个账号的有效登录态，需要扫码或验证码）"}
        time.sleep(0.5)


def recover_from_browser(key: str, uid: str, spec: dict, *, wait: float | None = None,
                         flow_factory=None) -> dict:
    """用浏览器里现有的 WorkBuddy 登录态走一遍客户端授权流程，把新令牌写回快照与账号库。"""
    edition = "intl" if str((spec or {}).get("edition") or "") == "intl" else "cn"
    host = _snapshot_domain(key, uid, spec)
    live_dir = Path(locator.live_dir(spec))
    wait = RECOVER_BROWSER_WAIT if wait is None else float(wait)
    try:
        result = _browser_login(edition, host, wait, flow_factory)
    except Exception as e:
        return {"ok": False, "dead": True, "message": f"浏览器登录态自动恢复没走通：{type(e).__name__}: {e}"}
    if result.get("status") != "ok":
        return {"ok": False, "dead": True,
                "message": f"浏览器登录态自动恢复没有成功：{result.get('message') or '没有拿到授权'}"}
    cred = result.get("credential") or {}
    access = str(cred.get("accessToken") or "").strip()
    refresh = str(cred.get("refreshToken") or "").strip()
    if not access or not refresh:
        return {"ok": False, "dead": True, "message": "浏览器授权返回的凭据不完整（缺 accessToken 或 refreshToken）"}
    got_uid = str(cred.get("uid") or jwt_uid(access) or "").strip()
    if got_uid and str(got_uid) != str(uid):
        return {"ok": False, "dead": True,
                "message": f"浏览器里登录的是账号 {got_uid}，不是目标账号 {uid}，不覆盖"}
    domain = str(cred.get("domain") or host).strip().lower() or host
    expires_at = _num(cred.get("expiresAt")) or jwt_exp(access) or None
    meta = {"recovered_from": "browser", "renewed_at": db.now(), "refresh_id": _jwt_id(refresh),
            "independent": True}
    # 快照守卫：新会话若与账号库凭据是同一份（sid/jti 相同）也拒绝写入——不要把共享会话塞进快照
    from . import sync as switcher_sync
    if switcher_sync.snapshot_guard_conflict(key, uid, {"accessToken": access, "refreshToken": refresh}):
        return {"ok": False, "dead": False,
                "message": "浏览器授权的会话与快照已有会话是同一份（sid/jti 相同），拒绝写入，避免两边共用 refreshToken"}
    applied = _apply_to_snapshot(key, uid, spec, access, refresh, domain,
                                 expires_at=expires_at, expect_uid=uid, meta_extra=meta)
    if not applied["ok"] and not profiles.probe(key, uid).get("exists"):
        # 目标账号还没有快照（首次切换它）：按客户端现有 auth 文件格式新建一份，里面只放这次
        # 独立授权的令牌——不从账号库凭据、也不从外部工具复制会话。
        from . import auto
        try:
            files = auto._synth_workbuddy(key, uid, spec,
                                          {"accessToken": access, "refreshToken": refresh,
                                           "domain": domain, "expiresAt": expires_at or 0}, live_dir)
            profiles.write_files(key, uid, files, meta={"probed_uid": uid, "auto": False, **meta})
        except profiles.ProfileError as e:
            return {"ok": False, "dead": False, "message": f"浏览器授权完成，但新建目标快照失败：{e.message}"}
        exp = float(expires_at or time.time())
        applied = {"ok": True, "dead": False, "expires_at": exp,
                   "until": time.strftime("%m-%d %H:%M", time.localtime(exp))}
    if not applied["ok"]:
        return {"ok": False, "dead": False, "message": applied["message"]}
    applied["message"] = (f"浏览器里还登录着账号 {uid}，已自动完成客户端授权，为客户端新建一条独立登录会话"
                          f"并写入目标快照（新令牌有效至 {applied['until']}）；不写账号库")
    return applied


# ---------------------------------------------------------------- 外部登录态复用（F125）
# 参考 wb2api（misakano7545/workbuddy2api-panel）：它把每个账号的 WorkBuddy 登录态按
# auths/workbuddy-<uid>.json 落盘（accessToken / refreshToken / expiresAt / domain / realm），
# 靠定时 keepalive 在 refreshToken 到期窗口内提前续期。两个工具走同一条 WorkBuddy OAuth 链路，
# 同 uid 的有效会话可以互相复用：aiControl 自己的令牌被撤销/过期时，先从这些目录里找同账号
# 还活着的登录态，找不到才走浏览器授权页。

def external_dir_is_foreign(path) -> bool:
    """某个目录是不是"外管目录"（外部工具持有并续期，aiControl 只读不刷新）。

    口径：只要不在本机 aiControl 自己管理的客户端 auth 目录内（~/.workbuddy/auth、~/.workbuddy-ai/auth、
    %LOCALAPPDATA%/CodeBuddyExtension/Data/Public/auth），就按外管目录对待——包括 wb2api 的 auths 目录。
    """
    try:
        target = Path(path).expanduser().resolve()
    except OSError:
        return False
    from ..adapters import local
    home = Path.home().resolve()
    managed_dirs = [home.joinpath(*parts) for parts in local._WB_HOME_AUTH_DIRS]
    managed_dirs.append(local._env_dir("LOCALAPPDATA", "AppData", "Local").joinpath(*local._WB_AUTH_DIR))
    for folder in managed_dirs:
        try:
            folder = folder.resolve()
            if target == folder or folder in target.parents:
                return False
        except OSError:
            continue
    return True


def external_auth_dirs(extra=None) -> list[Path]:
    """可复用的**外部** WorkBuddy 登录态目录：设置 workbuddy_auth_dirs（多个用 ; 分隔）+ 调用方给的目录。

    口径（白名单）：这些目录里读到的都是"外管凭据"——由别的工具（wb2api / 客户端等）持有并续期，
    aiControl 只能只读复用其 accessToken 做探测 / 非刷新类任务，**绝不**拿来刷新 refreshToken。
    默认不扫 C:/code/wb2api/auths 之类外部目录；要让 aiControl 扫，须显式设置 workbuddy_auth_dirs，
    且导入的凭据仍一律标 session_owner=external。
    """
    raw_dirs = [str(item) for item in (extra or []) if item]
    try:
        from ..services import settings
        raw_dirs.append(str(settings.get("workbuddy_auth_dirs") or ""))
    except Exception:
        pass
    out, seen = [], set()
    for raw in raw_dirs:
        for part in raw.replace(";", os.pathsep).split(os.pathsep):
            part = part.strip().strip('"')
            if not part:
                continue
            try:
                path = Path(part).expanduser().resolve()
            except OSError:
                continue
            if path in seen or not path.is_dir():
                continue
            seen.add(path)
            out.append(path)
    return out


def read_external_auth(path) -> dict | None:
    """读一份外部 WorkBuddy 登录态：wb2api 的 auths JSON、导出的账号条目或客户端同构扁平 JSON 都认。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    auth = data.get("auth") if isinstance(data.get("auth"), dict) else data
    account = data.get("account") if isinstance(data.get("account"), dict) else data
    access = str(pick(auth, "accessToken", "access_token", "token") or "").strip()
    refresh = str(pick(auth, "refreshToken", "refresh_token") or "").strip()
    if not access:
        return None
    uid = str(pick(account, "uid", "userId") or jwt_uid(access) or "").strip()
    expires = timestamp(pick(auth, "expiresAt", "expires_at")) or jwt_exp(access)
    return {"accessToken": access, "refreshToken": refresh,
            "domain": str(pick(auth, "domain") or "").strip().lower(), "uid": uid,
            "enterpriseId": str(pick(account, "enterpriseId") or "").strip(),
            "nickname": str(pick(account, "nickname", "name") or "").strip(),
            "expiresAt": float(expires or 0), "path": str(path)}


def find_external_auth(uid: str, dirs=None) -> dict | None:
    """在外部目录里找目标 uid 的登录态：先看约定的 workbuddy-<uid>.json，再扫目录里的 JSON。"""
    want = str(uid or "").strip()
    if not want:
        return None
    for folder in external_auth_dirs(dirs):
        named = folder / f"workbuddy-{want}.json"
        candidates = [named] if named.is_file() else []
        try:
            candidates += [p for p in sorted(folder.glob("*.json")) if p != named]
        except OSError:
            continue
        for path in candidates[:200]:
            found = read_external_auth(path)
            if found and found["uid"] == want and found["refreshToken"]:
                return found
    return None


def _probe_external(cred: dict, post=None) -> bool:
    """只读探测外部登录态是否还活着：查一次签到状态，2xx 且业务码为 0 才算有效（不写平台数据）。"""
    from ..adapters import entries
    domain = cred.get("domain") or DEFAULT_DOMAIN
    edition = "intl" if domain.endswith("workbuddy.ai") else "cn"
    endpoint = entries.entries_for("workbuddy", edition)[0].rstrip("/")
    headers = {"Authorization": f"Bearer {cred.get('accessToken', '')}", "Accept": "application/json",
               "Content-Type": "application/json", "User-Agent": CLIENT_UA, "X-Domain": domain}
    if cred.get("uid"):
        headers["X-User-Id"] = str(cred["uid"])
    if cred.get("enterpriseId"):
        headers["X-Enterprise-Id"] = str(cred["enterpriseId"])
        headers["X-Tenant-Id"] = str(cred["enterpriseId"])
    send = post or (lambda url, **kw: httpx.post(url, **kw))
    try:
        reply = send(endpoint + STATUS_PATHS[0], headers=headers, json={}, timeout=15.0)
    except Exception:
        return False
    status = int(getattr(reply, "status_code", 0) or 0)
    if not (200 <= status < 300):
        return False
    try:
        body = reply.json()
    except Exception:
        return False
    code = body.get("code") if isinstance(body, dict) else None
    return code in (None, 0, "0")


def recover_from_external(key: str, uid: str, spec: dict, *, dirs=None, probe=None) -> dict:
    """外部工具（wb2api 等）的会话不能写进客户端快照：共享 refreshToken 会被两边轮换互杀。

    2026-12-24 01:28 事故：把 wb2api 的会话收编进快照并还原给客户端，客户端启动续期后 15 秒
    整条会话就被服务端吊销（客户端弹「登录已失效」、wb2api 也一起掉）。客户端要独立会话，
    只走浏览器授权（recover_from_browser）新建；外部会话最多只读收编进账号库（adopt_account）。
    """
    return {"ok": False, "dead": False,
            "message": "外部工具（wb2api 等）的会话是共享 refreshToken，不能写进客户端快照；"
                       "客户端要用独立登录会话（走浏览器授权新建）"}


def adopt_account(account_id: int, *, source: str | None = None, uid: str | None = None,
                  dirs=None, probe=None) -> dict:
    """把外部工具里的 WorkBuddy 登录态收编进账号库（按账号 id），并同步到绑定的快照。

    source 给了就只读那一份；没给就在 workbuddy_auth_dirs 里找同 uid 的。写入前先只读探测，
    已失效的登录态不会被导入（返回 ok=False）。返回值不带任何令牌。
    """
    row = db.one("SELECT * FROM accounts WHERE id = ?", (int(account_id),))
    if not row:
        return {"ok": False, "message": f"账号 #{account_id} 不存在"}
    want = str(uid or "").strip()
    if not want:
        for prof in db.all("SELECT uid FROM account_profiles WHERE account_id = ?", (int(account_id),)):
            if str(prof["uid"] or "").strip():
                want = str(prof["uid"]).strip()
                break
    if not want and row["credential_ref"]:
        try:
            from ..services import credential_service
            cred = credential_service._load(row) or {}
            inner = cred.get("auth") if isinstance(cred.get("auth"), dict) else cred
            want = str(pick(cred, "uid") or pick(inner, "uid") or "").strip()
        except Exception:
            want = ""
    found = read_external_auth(source) if source else find_external_auth(want, dirs)
    if found is None:
        return {"ok": False, "message": "没有找到可复用的外部 WorkBuddy 登录态（检查 --file 或设置 workbuddy_auth_dirs）"}
    if found.get("accessToken") and found.get("refreshToken"):
        # 白名单守卫：拟收编的凭据与目标账号现有客户端快照共享 sid/jti 时拒绝（同一份会话两个消费者=互踢）
        from . import sync
        if sync.snapshot_guard_conflict("workbuddy_cn", want, found) or sync.snapshot_guard_conflict("workbuddy_intl", want, found):
            return {"ok": False, "message": "这份外部登录态与客户端快照里的会话是同一份（sid/jti 相同），"
                                         "写入账号库会两边共用同一条 refreshToken，拒绝导入"}
    if not want:
        want = found["uid"]
    if found["uid"] and want and found["uid"] != want:
        return {"ok": False, "message": f"外部登录态属于账号 {found['uid']}，不是目标账号 {want}，拒绝导入"}
    if not found["refreshToken"]:
        return {"ok": False, "message": "外部登录态里没有 refreshToken，导入后无法自动续期，未写入"}
    check = probe or _probe_external
    if not check(found):
        return {"ok": False, "message": f"外部登录态（{Path(found['path']).name}）已被服务端拒绝，未写入"}
    domain = found["domain"] or DEFAULT_DOMAIN
    from ..services import checkin_service as cs
    patch = {"accessToken": found["accessToken"], "refreshToken": found["refreshToken"], "domain": domain,
             "uid": found["uid"] or want, "nickname": found["nickname"], "enterpriseId": found["enterpriseId"],
             # 白名单：外部收编一律 session_owner=external（只读复用、不续期）；同时保留 externalSession 标记
             "session_owner": "external",
             "externalSession": {"source": Path(found["path"]).name, "adopted_at": db.now()}}
    if found["expiresAt"]:
        patch["expiresAt"] = int(found["expiresAt"])
    cs.save_credential(row, patch)
    # 独立会话：外部工具的会话只写账号库（只读复用、不续期），**不**写客户端快照——
    # 写进快照后客户端启动就会用同一条一次性 refreshToken 续期，把整条会话吊销。
    notes = []
    db.update("accounts", int(account_id), {"status": "active"})
    until = time.strftime("%m-%d %H:%M", time.localtime(found["expiresAt"])) if found["expiresAt"] else ""
    return {"ok": True, "account_id": int(account_id), "uid": found["uid"] or want,
            "source": Path(found["path"]).name, "expires_at": int(found["expiresAt"] or 0), "until": until,
            "message": f"已导入外部登录态（{Path(found['path']).name}）到账号 #{account_id}（只读复用、不续期、不写客户端快照）",
            "snapshots": []}

def recover_snapshot(key: str, uid: str, spec: dict, *, post=None, browser: bool = True,
                     browser_wait: float | None = None, flow_factory=None) -> dict:
    """切换/签到发现目标快照失效时的自动恢复链（独立会话原则）。

    返回 {"ok", "dead", "message"}；ok=True 时新令牌已写进目标快照。

    客户端快照只接受「客户端自己的独立会话」：
      1. 快照自带的会话（不是外部工具收编的共享会话）→ 用它的 refreshToken 续期一次（归客户端这一方）；
      2. 共享会话 / 已失效 / 没有快照 → 走浏览器 OAuth 授权新建一条独立会话（不碰 wb2api 等别人那条）。
    账号库凭据属于 aiControl、外部工具会话属于 wb2api 等，都**不**写进客户端快照。
    """
    notes = []
    shared = snapshot_is_shared(key, uid)
    exists = bool(profiles.probe(key, uid).get("exists"))
    if shared:
        notes.append("目标快照里的会话来自外部工具（共享 refreshToken），不续期也不还原")
    elif exists:
        first = refresh_snapshot(key, uid, spec, post=post)
        if first["ok"]:
            return first
        notes.append(first["message"])
        if not first.get("dead"):
            return {"ok": False, "dead": False, "message": "；".join(n for n in notes if n)}
    else:
        notes.append("目标账号还没有客户端快照，需要独立登录一次")
    if browser:
        wait = RECOVER_BROWSER_WAIT if browser_wait is None else float(browser_wait)
        if wait > 0:
            by_browser = recover_from_browser(key, uid, spec, wait=wait, flow_factory=flow_factory)
            if by_browser["ok"]:
                return by_browser
            notes.append(by_browser["message"])
    return {"ok": False, "dead": True, "message": "；".join(n for n in notes if n)}


def capture_after_start(key: str, uid: str, spec: dict, live_dir: Path, before: bytes = b"",
                        *, wait: float | None = None, poll: float = 0.5, probe=None) -> dict:
    """切换成功、客户端启动后用客户端自己续期写回的新登录态更新快照。

    before 是还原后现场 auth 文件的字节；客户端启动后会自己刷一次令牌并改写这个文件，
    轮询到字节变化就复制进快照槽（只认 uid 还是目标的现场）。
    """
    path = Path(live_dir) / auth_rel(spec)
    wait = CAPTURE_WAIT if wait is None else float(wait)
    deadline = time.monotonic() + wait
    while True:
        try:
            now = path.read_bytes()
        except OSError:
            now = b""
        changed = bool(now) and now != before
        if changed and probe is not None:
            live = probe(spec)
            changed = bool(live.logged_in and str(live.uid) == str(uid))
        if changed:
            try:
                profiles.save(key, uid, Path(live_dir),
                              meta={"probed_uid": uid, "auto": False, "captured_at": db.now(),
                                    "recovered_from": "client", "independent": True},
                              snapshot_files=spec.get("snapshot_files"))
            except profiles.ProfileError as e:
                return {"ok": False, "message": f"客户端续期后的登录态回写快照失败：{e.message}"}
            return {"ok": True, "message": "客户端启动后续期的新登录态已回写目标快照"}
        if time.monotonic() >= deadline:
            return {"ok": False,
                    "message": f"{wait:.0f} 秒内客户端没有改写登录态文件，快照保持原样（下次切换前会先向服务端续期）"}
        time.sleep(poll)
