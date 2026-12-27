"""自动建档（P9 补）：切换账号时不再要求用户手工点「为当前账号建档」。

用户的抱怨：「我都登录过了，还让我一个个建档，对用户不友好」。这里补齐三件自动的事：

1. **识别**（discover）：读客户端自己的登录态文件，列出客户端里认得出的账号
   （Trae：storage.json 的 usertag / 使用记录；WorkBuddy：auth 文件的 accounts 列表 + 每账号数据目录）。
2. **自动建档**（ensure_slot）：切换预检发现目标账号没快照时——
   - 目标就是客户端当前登录着的账号 → 按现有流程（关客户端后）直接存成它的快照；
   - 目标是别的账号、账号库里已有它的凭据 → 用凭据按客户端自身格式合成一份快照
     （Trae 的 tc 信封、WorkBuddy 的 $wbEncrypted 信封都是客户端自己在用的同一套算法，
     解密→加密往返在本仓库已有验证）；两者都没有就说清原因，不硬造。
3. **自动绑定**（auto_bind）：快照落盘后按 uid 自动绑到账号库里同 uid 的账号，面板卡片能显示昵称。

安全边界（沿用 §3.9）：
- 只在账号库里已有该账号的凭据时才合成，不向任何外部服务请求令牌；
- 合成的快照带 meta.auto / meta.synthesized 标记，和真实从客户端复制出来的快照可区分；
- 合成只写快照库（data/profiles_<key>/<uid>），不动客户端现场；客户端现场只由切换流程在
  客户端已关闭后还原覆盖，且切换前已备份 last 兜底。
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

from .. import db, security
from ..adapters import local
from ..adapters.credentials import jwt_exp, jwt_uid, pick, session_owner_allows_refresh
from ..channels import keys
from . import identity, locator, profiles, sync

SYNTH_FAMILIES = ("trae", "workbuddy")   # 能按客户端格式重新封装的客户端族

#: **能列出账号**的实现：登录态探测方式 → 读账号清单的函数。
#: 只有下面这几种探测方法的凭据文件本身就是一张账号清单：
#:   dumate_auth     auth.json.accountProfiles（客户端同一份文件里存多份账号档案，activeProfileId 指当前）
#:   trae_storage    storage.json 的 usertag / icube_gtm.users（客户端登录记录与多账号使用记录）
#:   workbuddy_auth  auth 文件的 accounts 列表 + 同级的 user-<uid>-personal 账号数据目录
#: 其余探测方式（qoder_auth / qoder_work_cookies / codebuddy_vscdb / doubao_cookies / zcode_credentials）
#: 的登录态里只有「当前登录的那一个账号」：既没有账号清单，也没有能读第二个账号的地方，
#: 所以不在这里——不是被白名单漏掉，而是真的列不出来。
#: 具体登记见「客户端里认得的账号」一节末尾的 _LISTERS（函数体在调用时才解析模块名，顺序无碍）。


def _family(key: str, spec: dict) -> str:
    """客户端族：优先看配置里的 platforms，测试用的精简 spec 没写时按 key 前缀认。"""
    family = sync._family(spec)
    if family:
        return family
    head = str(key or "").split("_")[0].lower()
    return head if head in ("trae", "workbuddy", "qoder", "doubao", "badazi", "codebuddy") else ""


def _probe_method(spec: dict) -> str:
    """这个客户端「当前登录是谁」的探测方式——也是「能不能列出账号」的判据键。"""
    return str((spec.get("probe") or {}).get("method") or "")


def auto_accounts(key: str, spec: dict | None = None) -> bool:
    """这个客户端能不能把「登录过的账号」自己列出来（面板据此说「账号会自动出现」）。

    判据是「探测方法背后有没有真正的账号清单读取实现」（_LISTERS），不是客户端族白名单：
    能读出来就是自动化，读不出来就按手动建档引导。ZCode（整份加密的凭据文件）、Qoder / 豆包 /
    CodeBuddy（只存当前登录那一份）都在 _LISTERS 之外——它们不是「被漏掉」，是根本没有可列的账号。
    """
    spec = spec or locator.get(key) or {}
    return _probe_method(spec) in _LISTERS


def can_synthesize(key: str, spec: dict | None = None) -> bool:
    """账号库里已有凭据时，能不能按客户端自己的格式重新封装出快照（只有 Trae / WorkBuddy 有封装器）。

    和 auto_accounts 是两件事：百度搭子能自动列账号，却没有「按凭据封装 auth.json + .cookie-key」
    的实现，所以缺快照时既不能承诺「切换时自动补建」，也不该让人去导入凭据。
    """
    spec = spec or locator.get(key) or {}
    return _family(key, spec) in SYNTH_FAMILIES


def missing_hint(key: str, uid: str, spec: dict | None, live_uid: str) -> str:
    """目标账号没有快照时下一步怎么做——按这个客户端的能力说，别让人白去导入凭据。"""
    current = f"客户端当前登录的是 {live_uid or '未识别'}"
    if can_synthesize(key, spec):
        return (f"{current}，账号 {uid} 既没有快照、账号库里也没有它的凭据："
                f"请先在客户端登录该账号一次，或在 aiControl 里导入它的凭据")
    if auto_accounts(key, spec):
        return (f"{current}，账号 {uid} 不在客户端已保存的账号里、也没有快照："
                f"请在客户端登录该账号一次，回来后它会自动出现，可直接切换")
    return (f"{current}，账号 {uid} 没有快照；这个客户端的登录态不能按凭据重新封装，"
            "只能在客户端里登录该账号后建档")


# ---------------------------------------------------------------- 账号库里的凭据
def _cred_uid(cred: dict) -> str:
    """凭据里这个账号在客户端侧的 uid：先看明文 uid 字段，没有就从令牌 JWT 里取。"""
    auth = cred.get("auth") if isinstance(cred.get("auth"), dict) else cred
    for source in (cred, auth):
        value = str(pick(source, "uid", "userId", "user_id") or "").strip()
        if value:
            return value
    for source in (cred, auth):
        token = str(pick(source, "token", "accessToken", "access_token") or "").strip()
        if token:
            return jwt_uid(token)
    return ""


def _candidates(key: str) -> list[dict]:
    """账号库里这个客户端平台下、凭据能解开的账号：[{account_id, alias, credential, uid}]。"""
    spec = locator.get(key) or {}
    platforms = [str(p).lower() for p in (spec.get("platforms") or [])]
    if not platforms:
        return []
    edition = str(spec.get("edition") or "")
    out: list[dict] = []
    for row in db.all("SELECT id, platform, alias, credential_ref FROM accounts "
                      "WHERE credential_ref != '' AND status != 'deleted' ORDER BY id"):
        if str(row["platform"] or "").lower() not in platforms:
            continue
        try:
            cred = json.loads(security.decrypt(row["credential_ref"]) or "")
        except ValueError:
            continue
        if not isinstance(cred, dict):
            continue
        if edition and cred.get("edition") and str(cred["edition"]) != edition:
            continue
        uid = _cred_uid(cred)
        if not uid:
            continue
        out.append({"account_id": int(row["id"]), "alias": row["alias"] or "", "credential": cred, "uid": uid})
    return out


def credential_for(key: str, uid: str) -> dict | None:
    """账号库里 uid 对得上的那条账号凭据；没有返回 None。"""
    for item in _candidates(key):
        if item["uid"] == str(uid):
            return item
    return None


# ---------------------------------------------------------------- 自动绑定
def auto_bind(key: str, uid: str) -> dict | None:
    """把快照按 uid 自动绑到账号库里同 uid 的账号（已经绑对或没有对应账号时不动）。"""
    uid = str(uid or "").strip()
    if not uid:
        return None
    current = sync.bindings(key).get(f"{key}|{uid}")
    item = credential_for(key, uid)
    if not item:
        return current
    if current and int(current.get("account_id") or 0) == item["account_id"]:
        return current
    try:
        sync.bind_account(item["account_id"], key, uid)
    except Exception:            # 绑定只是面板显示用，失败不影响快照本身
        return current
    return {"account_id": item["account_id"], "alias": item["alias"]}


# ---------------------------------------------------------------- 客户端里认得的账号
def _trae_known(root: Path, spec: dict | None = None) -> list[tuple[str, str]]:
    path = root / "User" / "globalStorage" / "storage.json"
    try:
        storage = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out: list[tuple[str, str]] = []
    raw = str(storage.get("iCubeAuthInfo://usertag") or "").strip()
    if raw:
        try:
            data = json.loads(raw if raw.startswith("{") else local._decrypt_icube(raw))
            if isinstance(data, dict):
                out += [(str(key), "客户端登录记录") for key in data if str(key).strip()]
        except (ValueError, local.LocalImportError):
            pass
    gtm = storage.get("icube_gtm")
    if isinstance(gtm, dict) and isinstance(gtm.get("users"), dict):
        out += [(str(key), "客户端使用记录") for key in gtm["users"] if str(key).strip()]
    return out


def _workbuddy_known(root: Path, spec: dict) -> list[tuple[str, str]]:
    rel = str(spec.get("auth_file") or "workbuddy-desktop.info")
    path = root / rel
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out: list[tuple[str, str]] = []
    for name in ("accounts", "allAccounts"):
        for item in data.get(name) or []:
            uid = str((item or {}).get("uid") or "").strip() if isinstance(item, dict) else ""
            if uid:
                out.append((uid, "客户端账号列表"))
    # 每个账号一个数据目录：user-<uid>-personal（~/.workbuddy 下）
    base = root.parent if root.name.lower() == "auth" else root
    try:
        for path in base.glob("user-*-personal"):
            uid = path.name[len("user-"):-len("-personal")]
            if uid:
                out.append((uid, "客户端账号数据目录"))
    except OSError:
        pass
    return out


def _dumate_known(root: Path, spec: dict | None = None) -> list[tuple[str, str]]:
    """百度搭子的账号档案：auth.json.accountProfiles 就是客户端自己保存的账号清单（不解密 Cookie）。"""
    try:
        return [(str(item["uid"]), "客户端账号档案") for item in local.read_dumate_profiles(str(root))
                if str(item.get("uid") or "").strip()]
    except Exception:            # 文件缺失 / 格式变了：按「列不出来」处理，不影响切换
        return []


#: 探测方式 → 账号清单读取函数。auto_accounts() 就认这张表：有实现才算「能自动列账号」。
_LISTERS = {
    "dumate_auth": _dumate_known,
    "trae_storage": _trae_known,
    "workbuddy_auth": _workbuddy_known,
}


def discover(key: str, spec: dict | None = None) -> list[dict]:
    """客户端里能认出来的账号（当前登录 / 登录记录 / 多账号目录），只列出现在切得过去的。

    返回给面板「客户端里已保存的账号档案」那样的一行行卡片：{uid, name, active, has_cookies, source}。
    「切得过去」= 有快照 / 账号库里有凭据能合成 / 客户端自己保存的账号档案（可直接按档案切）/
    就是当前登录的账号（切换时自动建档）。
    """
    spec = spec or locator.get(key) or {}
    found: dict[str, dict] = {}
    live = identity.probe(spec)
    if live.logged_in and live.uid:
        found[live.uid] = {"uid": live.uid, "active": True, "source": live.message or "当前登录"}
    root = Path(locator.live_dir(spec))
    lister = _LISTERS.get(_probe_method(spec))
    known = lister(root, spec) if lister else []
    for uid, source in known:
        item = found.setdefault(uid, {"uid": uid, "active": False, "source": source})
        item.setdefault("source", source)
    if not found:
        return []
    creds = {item["uid"]: item for item in _candidates(key)}
    slots = {slot["uid"]: slot for slot in profiles.list_slots(key)}
    bound = sync.bindings(key)
    # 客户端自己保存的账号档案（百度搭子这类）：即使没有快照也能直接按档案切，所以也算「切得过去」
    client_profiles = {str(item.get("uid") or "").strip() for item in identity.profiles_of(spec)}
    out: list[dict] = []
    for uid, item in found.items():
        slot = slots.get(uid)
        cred = creds.get(uid)
        if not (slot or cred or item["active"] or uid in client_profiles):
            continue                  # 只在客户端留下痕迹、既没快照也没凭据：切不过去，不列出来
        alias = (cred or {}).get("alias") or (bound.get(f"{key}|{uid}") or {}).get("alias") or ""
        out.append({"uid": uid, "name": alias or uid, "active": bool(item["active"]),
                    "has_cookies": bool(slot or cred or item["active"]), "source": item.get("source") or "",
                    "has_snapshot": bool(slot), "has_credential": bool(cred)})
    out.sort(key=lambda row: (not row["active"], row["uid"]))
    return out



# ---------------------------------------------------------------- 面板账号列表（profiles + slots 按 uid 合并）
def merge_accounts(key: str, spec: dict, live=None, profiles_list: list[dict] | None = None,
                   slot_list: list[dict] | None = None, marker: str = "") -> list[dict]:
    """把「客户端里认得的账号」(profiles) 与「已建档快照」(slots) 按 uid 合成一行。

    同一个账号常常同时出现在两个列表里（客户端登录记录 / 多档案 + 快照库），面板以前分两块
    渲染，于是同一个 uid 会显示两行、两行都能点切换。这里按 uid 合并成一条：昵称、uid、
    当前登录、已保存登录态 / 已建档快照、快照保存时间、账号绑定、切换与绑定入口都在同一行。
    """
    live = live or identity.probe(spec)
    dumate = {str(p.get("uid") or "").strip() for p in identity.profiles_of(spec)}
    slots: dict[str, dict] = {}
    for slot in slot_list or []:
        uid = str(slot.get("uid") or "").strip()
        if uid:
            slots.setdefault(uid, slot)
    rows: dict[str, dict] = {}
    for profile in profiles_list or []:
        uid = str(profile.get("uid") or "").strip()
        if not uid or uid in rows:
            continue
        rows[uid] = _account_row(uid, profile, slots.get(uid), live, marker, dumate)
    for uid, slot in slots.items():
        if uid not in rows:
            rows[uid] = _account_row(uid, None, slot, live, marker, dumate)
    return sorted(rows.values(), key=lambda row: (not row["active"], row["uid"]))


def _account_row(uid: str, profile: dict | None, slot: dict | None, live, marker: str,
                 dumate: set[str]) -> dict:
    profile = profile or {}
    slot = slot or {}
    account = slot.get("account") or None
    alias = str((account or {}).get("alias") or "").strip()
    name = str(profile.get("name") or "").strip()
    if not name or name == uid:
        name = alias or name or uid
    has_snapshot = bool(slot) or bool(profile.get("has_snapshot"))
    has_cookies = bool(profile.get("has_cookies")) if profile else bool(slot)
    has_credential = bool(profile.get("has_credential"))
    active = bool(profile.get("active")) or bool(live and live.logged_in and str(live.uid) == uid)
    return {
        "uid": uid,
        "name": name,
        "active": active,
        "marked": bool(marker) and marker == uid,
        "in_client": bool(profile),
        "has_cookies": has_cookies,
        "has_snapshot": has_snapshot,
        "has_credential": has_credential,
        "source": str(profile.get("source") or ("已建档快照" if slot else "")),
        "files": int(slot.get("files") or 0),
        "saved_at": slot.get("saved_at") or "",
        "probed_uid": slot.get("probed_uid") or "",
        "account": account,
        "can_switch": bool(has_snapshot or has_cookies or has_credential),
        "can_bind": bool(has_snapshot or uid in dumate),
    }

# ---------------------------------------------------------------- 自动建档 / 合成
def ensure_slot(key: str, uid: str, spec: dict | None = None, live_dir: Path | None = None) -> dict:
    """目标账号没有快照时自动补齐：当前登录现场直接存档 / 用账号库凭据按客户端格式合成。

    返回 {"ok", "source", "message"}；source ∈ snapshot / live / synthesized / ""。
    """
    spec = spec or locator.get(key) or {}
    uid = str(uid or "").strip()
    if not uid:
        return {"ok": False, "source": "", "message": "没有给出账号标识（uid）"}
    if profiles.probe(key, uid)["exists"]:
        auto_bind(key, uid)
        return {"ok": True, "source": "snapshot", "message": f"账号 {uid} 已有快照"}
    folder = Path(live_dir) if live_dir else Path(locator.live_dir(spec))
    live = identity.probe(spec)
    if live.logged_in and live.uid == uid:
        try:
            result = profiles.save(key, uid, folder, meta={"probed_uid": uid, "auto": True},
                                   snapshot_files=spec.get("snapshot_files"))
        except profiles.ProfileError as e:
            return {"ok": False, "source": "", "message": e.message}
        auto_bind(key, uid)
        return {"ok": True, "source": "live",
                "message": f"客户端当前登录的就是账号 {uid}，已自动建档（{result['files']} 个文件）"}
    item = credential_for(key, uid)
    if not item:
        return {"ok": False, "source": "", "message": missing_hint(key, uid, spec, live.uid)}
    if item["credential"].get("externalSession") or str(item["credential"].get("session_owner") or "") == "external":
        # 独立会话硬约束：外部工具（wb2api 等）的会话是共享 refreshToken，写进客户端快照后
        # 客户端一启动就会用同一条令牌续期，两边互杀（2026-12-24 事故）。
        return {"ok": False, "source": "",
                "message": f"账号 #{item['account_id']} 的凭据来自外部工具（共享 refreshToken），"
                           f"不能写进客户端快照；请在客户端里独立登录一次"}
    family = _family(key, spec)
    if not can_synthesize(key, spec):
        return {"ok": False, "source": "",
                "message": f"这个客户端（{family or '未知'}）的登录态不能按凭据重新封装，只能在客户端里登录后建档"}
    try:
        files = _synth_trae(key, uid, spec, item["credential"], folder) if family == "trae" \
            else _synth_workbuddy(key, uid, spec, item["credential"], folder)
    except profiles.ProfileError as e:
        return {"ok": False, "source": "", "message": e.message}
    profiles.write_files(key, uid, files, meta={"probed_uid": uid, "auto": True, "synthesized": True})
    auto_bind(key, uid)
    return {"ok": True, "source": "synthesized",
            "message": f"已用账号库里账号 #{item['account_id']} 的凭据按客户端格式自动合成账号 {uid} 的快照"}


def _iso(seconds: float) -> str:
    millis = int(float(seconds) * 1000)
    return datetime.fromtimestamp(millis / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{millis % 1000:03d}Z"


def _epoch(text) -> float:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _synth_trae(key: str, uid: str, spec: dict, cred: dict, live_dir: Path) -> list[dict]:
    """按 Trae 自己的 storage.json 格式合成：tc 信封重新封装，账号字段换成目标账号的。

    模板就是客户端当前的 storage.json（另一个账号的现场）——结构、设备号命名、密文头都一致；
    只替换 token / refreshToken / userId / 账号名 / 设备私钥对，其它 UI 状态原样保留。
    """
    path = Path(live_dir) / "User" / "globalStorage" / "storage.json"
    if not path.is_file():
        raise profiles.ProfileError(f"没找到 Trae 的登录态文件（{path}），无法按现有格式合成快照", "no_template")
    try:
        storage = json.loads(path.read_text(encoding="utf-8"))
        template = str(storage.get(local._TRAE_STORAGE_KEY) or "")
        data = json.loads(local._decrypt_icube(template)) if template else {}
    except (OSError, ValueError, local.LocalImportError) as e:
        raise profiles.ProfileError(f"Trae 当前登录态读不出来（{e}），无法按现有格式合成快照", "no_template") from None
    if not isinstance(data, dict) or not data:
        raise profiles.ProfileError("Trae 客户端里没有可用的登录态模板：请先在客户端登录一个账号", "no_template")
    token = str(cred.get("token") or pick(cred, "accessToken") or "").strip()
    refresh = str(cred.get("refresh_token") or pick(cred, "refreshToken") or "").strip()
    if not token:
        raise profiles.ProfileError(f"账号 {uid} 的凭据里没有 token，无法合成 Trae 登录态", "no_token")
    exp = jwt_exp(token) or time.time() + 7 * 86400
    span = max(_epoch(data.get("refreshExpiredAt")) - _epoch(data.get("expiredAt")), 0.0) or 30 * 86400
    data["token"] = token
    if refresh:
        data["refreshToken"] = refresh
    data["userId"] = uid
    data["expiredAt"] = _iso(exp)
    data["refreshExpiredAt"] = _iso(exp + span)
    data.pop("tokenReleaseAt", None)     # 上一次换令牌的时刻，对新登录态没有意义
    data.pop("uidFusionInfo", None)      # 老账号的融合 uid，属于上一个账号，不能带过去
    account = data.get("account") if isinstance(data.get("account"), dict) else {}
    account["username"] = str(cred.get("username") or account.get("username") or "")
    for blank in ("avatar_url", "cloudIdeTenantId", "nonPlainTextMobile"):
        account[blank] = ""              # 这些是上一个账号的资料，不能留在目标账号里
    data["account"] = account
    if cred.get("host"):
        data["host"] = str(cred["host"])
    storage.pop("iCubeServerData://icube.cloudide", None)   # 上一个账号的配额/付费/签到状态缓存，不能带过去
    storage[local._TRAE_STORAGE_KEY] = sync._encrypt_trae_blob(
        json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    device_id = str(cred.get("device_id") or "").strip()
    private, public = str(cred.get("device_private_key") or ""), str(cred.get("device_public_key") or "")
    if device_id and private and public:
        for other in [name for name in storage if name.startswith(local._TRAE_DEVICE_KEY)]:
            storage.pop(other)           # 设备私钥跟账号走：别的账号的设备号不能留在这一份里
        storage[local._TRAE_DEVICE_KEY + device_id] = sync._encrypt_trae_blob(
            json.dumps({"privateKeyPEM": private, "publicKeyPEM": public}, ensure_ascii=False, separators=(",", ":")))
    return [{"path": "User/globalStorage/storage.json", "data": json.dumps(storage, ensure_ascii=False).encode("utf-8")}]


def _wb_claims(token: str) -> dict:
    """JWT 的载荷（不解签名，只取客户端/账号里的声明）。"""
    import base64
    try:
        segment = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
    except (IndexError, ValueError):
        return {}


def _synth_workbuddy(key: str, uid: str, spec: dict, cred: dict, live_dir: Path) -> list[dict]:
    """按 WorkBuddy 的 auth 文件格式合成：令牌用 $wbEncrypted 信封重新封装（老客户端是明文就写明文）。

    WorkBuddy 的登录真源是 auth/workbuddy-desktop.info：auth（令牌）+ account/accounts/allAccounts。
    模板取客户端当前那份文件，只换账号与令牌；uin 这类本机取不到的字段留空，不拿别的账号的值凑。
    """
    if cred.get("externalSession") or str(cred.get("session_owner") or "") == "external":
        raise profiles.ProfileError("外部工具（共享 refreshToken）的会话不能写进客户端快照，请在客户端里独立登录一次",
                                    "external_shared")
    rel = str(spec.get("auth_file") or "workbuddy-desktop.info").replace("\\", "/")
    path = Path(live_dir) / rel
    try:
        template = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise profiles.ProfileError(f"没找到 WorkBuddy 的登录态文件（{path}），无法按现有格式合成快照", "no_template") from None
    if not isinstance(template, dict) or not isinstance(template.get("auth"), dict):
        raise profiles.ProfileError("WorkBuddy 登录态文件结构无法识别，无法按现有格式合成快照", "no_template")
    token = str(cred.get("accessToken") or pick(cred, "access_token", "token") or "").strip()
    refresh = str(cred.get("refreshToken") or pick(cred, "refresh_token") or "").strip()
    if not token:
        raise profiles.ProfileError(f"账号 {uid} 的凭据里没有 accessToken，无法合成 WorkBuddy 登录态", "no_token")
    template_token = (template.get("auth") or {}).get("accessToken")
    envelope = keys.looks_encrypted(template_token)
    secret = ""
    if envelope:
        try:
            key_id = keys.peek(template_token)["key_id"]
        except (keys.EnvelopeError, TypeError):
            key_id = ""
        secret = keys.available_secret(key_id)[0] or ""
        if not secret:
            raise profiles.ProfileError(
                "本机没有 WorkBuddy 的登录态加密密钥（先在「通知与平台 → 桌面能力」获取密钥），无法合成它的加密信封",
                "no_key")
    def seal(text: str):
        return keys.seal(text, secret) if envelope else text

    claims = _wb_claims(token)
    now_ms = int(time.time() * 1000)
    exp = int(float(cred.get("expiresAt") or 0) or jwt_exp(token) or 0)
    exp_ms = exp * 1000 if exp < 10 ** 12 else exp
    refresh_exp = jwt_exp(refresh) if refresh else 0
    refresh_ms = int(refresh_exp * 1000) if refresh_exp else exp_ms + 30 * 86400 * 1000
    out = json.loads(json.dumps(template))
    auth = out["auth"]
    auth["accessToken"] = seal(token)
    if refresh:
        auth["refreshToken"] = seal(refresh)
    auth["domain"] = str(cred.get("domain") or auth.get("domain") or "www.workbuddy.cn")
    auth["expiresAt"] = int(exp_ms)
    auth["refreshExpiresAt"] = int(refresh_ms)
    auth["lastRefreshTime"] = now_ms
    session = str(claims.get("session_state") or claims.get("sid") or "").strip()
    if session:
        auth["sessionState"] = session
    proto = template.get("account") if isinstance(template.get("account"), dict) else {}
    account = json.loads(json.dumps(proto))
    account["uid"] = uid
    account["type"] = str(account.get("type") or "personal")
    account["uniqueUserId"] = f"{account['type']}_{uid}"
    nickname = str(cred.get("nickname") or claims.get("nickname") or "")
    account["nickname"] = seal(nickname) if nickname else ""
    account["avatarUrl"] = ""              # 头像地址属于上一个账号
    account.pop("uin", None)               # 本机没有目标账号的 uin，留空不猜
    account.pop("wechatOpenId", None)
    account.pop("mpOpenId", None)
    phone = str(claims.get("preferred_username") or "").strip()
    if phone.isdigit() and len(phone) == 11:
        account["phoneNumber"] = seal(phone)
    else:
        account.pop("phoneNumber", None)
    account["lastLogin"] = True
    out["account"] = account
    out["accounts"] = [json.loads(json.dumps(account))]
    out["allAccounts"] = [json.loads(json.dumps(account))]
    return [{"path": rel, "data": json.dumps(out, ensure_ascii=False).encode("utf-8")}]
