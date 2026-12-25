"""快照同步（§3.9「续期只能有一方」）：把新登录态补进快照、把 aiControl 续期的新 token 写回快照。

三条规则：

1. **续期只能有一方**。客户端当前登录着的账号由客户端续期，aiControl 只读取；
   其余已建档账号由 aiControl 续期，并把新 token 写回它自己的快照。
   `renewal_owner(key, uid)` 回答"这个账号的续期归谁"，签到/续期链路据此跳过
   客户端正在管理的账号（否则两边的轮换令牌会互相作废）。

2. **能回写的只有 Trae / Qoder**。Trae 的 tc 信封与 Qoder 的 v10 都能重新加密
   （算法来自 LiSeafood/AiCheckin，MIT，往返验证过）；WorkBuddy / CodeBuddy 的
   登录真源在客户端加密数据库里，两个参考实现都没有回写代码，这里也不写 ——
   WorkBuddy 只走长效令牌通道。

3. **回写只改快照，不碰客户端现场**。快照本身是 Fernet 加密容器（profiles.py），
   这里读出、改字段、重新加密写回。客户端下次还原这份快照时才拿到新 token。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .. import db, security
from ..adapters import local
from ..adapters.credentials import pick, session_owner_of
from ..channels import keys
from . import identity, locator, profiles

WRITE_BACK = ("trae", "qoder")     # 能安全重新加密的客户端族


# ---------------------------------------------------------------- 续期归属

def renewal_owner(key: str, uid: str, spec: dict) -> str:
    """这个账号的续期归谁：返回 "client"（客户端正在管）或 "aiControl"。

    客户端当前登录的 uid 与这个账号一致 → client；否则 → aiControl。
    探测不到（未登录 / 读不出）也算 aiControl，与参考实现的 fail-open 一致。
    """
    live = identity.probe(spec)
    return "client" if live.logged_in and live.uid == uid else "aiControl"


def in_client(key: str, uid: str) -> bool:
    spec = locator.get(key)
    if not spec:
        return False
    return renewal_owner(key, uid, spec) == "client"


def account_is_client_managed(account) -> bool:
    """账号当前是否由客户端续期：已绑定快照，且客户端此刻登录的就是这个快照的 uid。

    没有绑定、探测失败或客户端登录的是别的账号 → False（按 aiControl 续期，与 fail-open 一致）。
    签到 / 测试连接据此跳过自动续期，避免两边同时轮换 refreshToken 互相作废。
    """
    try:
        account_id = int(account["id"])
    except (KeyError, TypeError, ValueError):
        return False
    rows = db.all("SELECT client_key, uid FROM account_profiles WHERE account_id = ?", (account_id,))
    for row in rows:
        spec = locator.get(row["client_key"])
        if not spec:
            continue
        try:
            if renewal_owner(row["client_key"], row["uid"], spec) == "client":
                return True
        except Exception:          # 客户端文件读不出来时不要连带把签到打断：按 aiControl 续期处理
            continue
    return False


def _jwt_claims(token) -> dict:
    try:
        seg = str(token or "").split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4)))
    except (IndexError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _jwt_sid(token) -> str:
    """令牌里的会话 sid（登录会话标识，同一份会话的 access/refresh 共享同一个 sid）。"""
    claims = _jwt_claims(token)
    return str(claims.get("sid") or claims.get("session_state") or "").strip()


def _jwt_ids(token) -> set[str]:
    """一枚令牌的会话指纹集合：sid / session_state / jti（连同带前缀的指纹，避免不同字段撞值）。"""
    claims = _jwt_claims(token)
    out: set[str] = set()
    for name in ("sid", "session_state", "jti"):
        value = str(claims.get(name) or "").strip()
        if value:
            out.add(f"{name}:{value}")
            out.add(value)          # 同一会话的 sessionState（快照明文）与 JWT 的 sid 同值，直接按值比对
    return out


def _workbuddy_envelope_secret(field) -> str:
    """登录态加密信封的密钥（只从 env / 已缓存密钥取，不触发内存扫描）；拿不到返回空串。"""
    if not keys.looks_encrypted(field):
        return ""
    try:
        key_id = str((keys.peek(field) or {}).get("key_id") or "")
        return keys.available_secret(key_id)[0] or ""
    except (keys.EnvelopeError, TypeError, keys.SourceError):
        return ""


def auth_file_fingerprints(auth: dict, secret: str = "") -> set[str]:
    """一份 auth 文件里的会话指纹：sessionState 明文 + accessToken / refreshToken 的 sid/jti。

    器件里的 token 可能是明文 JWT，也可能是客户端加密信封（取不到密钥时跳过，不报错）。
    """
    out: set[str] = set()
    if not isinstance(auth, dict):
        return out
    state = str(auth.get("sessionState") or "").strip()
    if state:
        out.add(f"state:{state}")
        out.add(state)
    for field in (auth.get("accessToken"), auth.get("access_token"), auth.get("token"),
                  auth.get("refreshToken"), auth.get("refresh_token")):
        if isinstance(field, str):
            token = field
        elif keys.looks_encrypted(field):
            try:
                token = keys.open_field(field, secret or _workbuddy_envelope_secret(field))
            except (keys.EnvelopeError, TypeError, ValueError):
                continue
        else:
            continue
        out |= _jwt_ids(token) if token else set()
    return out


def credential_fingerprints(cred) -> set[str]:
    """账号库凭据的会话指纹：accessToken / refreshToken 的 sid / session_state / jti + sessionState。"""
    if not isinstance(cred, dict):
        return set()
    auth = cred.get("auth") if isinstance(cred.get("auth"), dict) else cred
    out: set[str] = set()
    state = str(auth.get("sessionState") or cred.get("sessionState") or "").strip()
    if state:
        out.add(f"state:{state}")
        out.add(state)
    for source in (auth, cred):
        for name in ("accessToken", "access_token", "token", "refreshToken", "refresh_token"):
            token = source.get(name)
            if isinstance(token, str) and token:
                out |= _jwt_ids(token)
    return out


def _snapshot_fingerprints_for(key: str, uid: str) -> set[str]:
    """一个 WorkBuddy 快照里全部 auth 文件的会话指纹（含快照内多个 auth 文件）。"""
    out: set[str] = set()
    try:
        files = profiles.read(key, uid)
    except Exception:
        return out
    for item in files:
        try:
            data = json.loads(item["data"].decode("utf-8"))
        except Exception:
            continue
        auth = data.get("auth") if isinstance(data.get("auth"), dict) else {}
        out |= auth_file_fingerprints(auth)
    return out


def snapshot_session_ids(account_id: int) -> set[str]:
    """这个账号绑定的 WorkBuddy 客户端快照里全部会话指纹（sid / jti / sessionState，含所有 auth 文件）。"""
    out: set[str] = set()
    try:
        rows = db.all("SELECT client_key, uid FROM account_profiles WHERE account_id = ?", (int(account_id),))
    except Exception:
        return out
    for row in rows:
        spec = locator.get(row["client_key"]) or {}
        if _family(spec) != "workbuddy":
            continue
        out |= _snapshot_fingerprints_for(row["client_key"], row["uid"])
    return out


def _shares(cred, snapshot_fps: set[str]) -> bool:
    if not snapshot_fps:
        return False
    fps = credential_fingerprints(cred)
    if fps & snapshot_fps:
        return True
    # 兼容旧语义：凭据没有可读 JWT 时，也把 sessionState 明文比对一次（若凭据里带）
    auth = cred.get("auth") if isinstance(cred.get("auth"), dict) else cred
    state = str(auth.get("sessionState") or "").strip()
    return bool(state) and f"state:{state}" in snapshot_fps


def account_shares_client_session(account) -> bool:
    """账号库凭据和已绑定的 WorkBuddy 客户端快照是不是同一份会话。

    同时比对 accessToken / refreshToken 的 sid、jti 与 sessionState，并遍历快照里全部 auth 文件；
    任一相同即判共享：aiControl 只用 access token、不轮换 refreshToken
    （同一份一次性 refreshToken 被两边各续一次，服务端会把整条会话吊销）。
    """
    try:
        account_id = int(account["id"])
    except (KeyError, TypeError, ValueError):
        return False
    fps = snapshot_session_ids(account_id)
    if not fps:
        return False
    try:
        cred = json.loads(security.decrypt(account["credential_ref"] or "") or "{}")
    except Exception:
        return False
    if not isinstance(cred, dict):
        return False
    return _shares(cred, fps)


def snapshot_guard_conflict(key: str, uid: str, credential) -> bool:
    """写快照前查重：拟写入的凭据与目标快照已有会话共享 sid/jti 时，拒绝写入。"""
    cred = credential
    if isinstance(credential, str):
        try:
            cred = json.loads(credential)
        except ValueError:
            return False
    if not isinstance(cred, dict):
        return False
    fps = _snapshot_fingerprints_for(key, uid)
    return _shares(cred, fps)


def write_back(account, credential: dict) -> list[dict]:
    """把 aiControl 续期得到的新 token 写回该账号绑定的快照。

    只处理能离线重新加密的 Trae / Qoder（WRITE_BACK）；WorkBuddy / CodeBuddy 的登录真源
    在客户端加密库里，按 §3.9 不写。没有绑定、凭据里没有 token、客户端不支持回写时返回空列表。
    单个快照写失败只记在返回的 note 里，不影响其余绑定。
    """
    try:
        account_id = int(account["id"])
    except (KeyError, TypeError, ValueError):
        return []
    auth = credential.get("auth") if isinstance(credential.get("auth"), dict) else credential
    token = pick(auth, "accessToken", "access_token", "token")
    refresh_token = pick(auth, "refreshToken", "refresh_token")
    if not token:
        return []
    notes = []
    rows = db.all("SELECT client_key, uid FROM account_profiles WHERE account_id = ?", (account_id,))
    for row in rows:
        key, uid = row["client_key"], row["uid"]
        spec = locator.get(key) or {}
        if _family(spec) not in WRITE_BACK:
            continue
        try:
            result = write_tokens(key, uid, token, refresh_token)
        except Exception as e:     # 快照文件坏了 / 被锁：记录原因，继续处理其他绑定
            result = {"ok": False, "message": f"快照回写失败：{type(e).__name__}: {e}"}
        notes.append({"client": key, "uid": uid, **result})
    return notes


# ---------------------------------------------------------------- 快照补写

def refresh_snapshot(key: str, uid: str, live_dir: Path | None = None,
                     probed_uid: str = "") -> dict:
    """把客户端当前现场补进这个账号的快照（切换/开关机前调用）。

    probed_uid 非空时必须与 uid 一致才写（防误覆盖守卫）；为空按 uid 写
    （调用方已确认当前登录身份）。
    """
    if probed_uid and probed_uid != uid:
        return {"ok": False, "message": f"当前登录为 {probed_uid}，与目标账号 {uid} 不一致，拒绝回写"}
    spec = locator.get(key) or {}
    folder = Path(live_dir) if live_dir else Path(locator.live_dir(spec))
    meta = {"probed_uid": probed_uid or uid}
    result = profiles.save(key, uid, folder, meta=meta, snapshot_files=spec.get("snapshot_files"))
    return {"ok": True, "files": result["files"], "message": f"账号 {uid} 的快照已更新"}


# ---------------------------------------------------------------- token 回写

def write_tokens(key: str, uid: str, token: str, refresh_token: str = "",
                 extra: dict | None = None) -> dict:
    """把 aiControl 续期得到的新 token 写回该账号的快照（只支持 Trae / Qoder）。

    返回 {"ok", "message"}；不支持的客户端返回 ok=False 而不抛异常 —— 用长效令牌
    的账号本来就不需要写快照。
    """
    spec = locator.get(key) or {}
    family = _family(spec)
    if family not in WRITE_BACK:
        return {"ok": False, "message": f"{spec.get('name') or key} 的登录态不能离线重新加密，不写回快照"}
    if not token:
        return {"ok": False, "message": "没有新 token 可写"}
    try:
        files = {item["path"]: item["data"] for item in profiles.read(key, uid)}
    except profiles.ProfileError as e:
        return {"ok": False, "message": e.message}
    try:
        if family == "trae":
            changed = _write_trae(files, token, refresh_token)
        else:
            changed = _write_qoder(files, token, refresh_token, int(spec.get("edition") == "intl"))
    except (KeyError, ValueError, local.LocalImportError) as e:
        return {"ok": False, "message": f"回写失败：{e}"}
    if not changed:
        return {"ok": False, "message": "快照里没有可回写的登录态文件"}
    payload = [{"path": path, "data": data} for path, data in files.items()]
    profiles.write_files(key, uid, payload, meta={"probed_uid": uid, "token_refreshed": True})
    return {"ok": True, "message": f"已把新 token 写回账号 {uid} 的快照"}


def _family(spec: dict) -> str:
    platforms = [str(p).lower() for p in (spec.get("platforms") or [])]
    if "trae" in platforms:
        return "trae"
    if "qoder" in platforms:
        return "qoder"
    return platforms[0] if platforms else ""


def _write_trae(files: dict, token: str, refresh_token: str) -> bool:
    """storage.json 里的 tc 信封重新封装：解出 JSON，改 token，再用同一套派生重新加密。"""
    path = next((p for p in files if p.endswith("storage.json")), "")
    if not path:
        return False
    storage = json.loads(files[path].decode("utf-8"))
    value = str(storage.get(local._TRAE_STORAGE_KEY) or "")
    data = json.loads(local._decrypt_icube(value)) if value else {}
    if not isinstance(data, dict):
        return False
    keys = [k for k in ("accessToken", "token", "access_token") if k in data]
    if not keys:
        data["accessToken"] = token
    else:
        data[keys[0]] = token
    if refresh_token:
        rkeys = [k for k in ("refreshToken", "refresh_token") if k in data]
        data[rkeys[0] if rkeys else "refreshToken"] = refresh_token
    storage[local._TRAE_STORAGE_KEY] = _encrypt_trae_blob(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    files[path] = json.dumps(storage, ensure_ascii=False).encode("utf-8")
    return True


def _encrypt_trae_blob(json_text: str) -> str:
    """tc 信封的封装：6 字节头 + 32 字节随机材料 + AES-128-CBC(SHA512(明文) || 明文 + PKCS7)。

    与 local._decrypt_icube 互逆（派生：SHA512(SHA512(rnd) + (盐A ^ 盐B))）。
    算法取自 LiSeafood/AiCheckin checkin.py encrypt_trae_blob（MIT），本仓库已做往返验证。
    """
    rnd = os.urandom(32)
    salt = bytes(a ^ b for a, b in zip(local._SALT_A, local._SALT_B))
    digest = hashlib.sha512(hashlib.sha512(rnd).digest() + salt).digest()
    key, iv = digest[:16], digest[16:32]
    payload = json_text.encode("utf-8")
    data = hashlib.sha512(payload).digest() + payload
    pad = 16 - len(data) % 16
    data += bytes([pad]) * pad
    encryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    cipher = encryptor.update(data) + encryptor.finalize()
    return base64.b64encode(local._TRAE_HEADER + rnd + cipher).decode("ascii")


def _write_qoder(files: dict, token: str, refresh_token: str, intl: int) -> bool:
    """auth.v1.dat = "v10" + 12 字节 nonce + AES-GCM(会话 JSON)；密钥在 Local State（DPAPI）。
    解出会话、改 token、换新 nonce 重新加密。"""
    auth = files.get("auth.v1.dat")
    state = files.get("Local State")
    if not auth or not state:
        return False
    key = _qoder_key(state)
    raw = auth
    if raw[:3] != b"v10":
        return False
    session = json.loads(AESGCM(key).decrypt(raw[3:15], raw[15:], None).decode("utf-8"))
    if not isinstance(session, dict):
        return False
    keys = [k for k in ("token", "accessToken", "access_token") if k in session]
    session[keys[0] if keys else "token"] = token
    if refresh_token:
        rkeys = [k for k in ("refreshToken", "refresh_token") if k in session]
        session[rkeys[0] if rkeys else "refreshToken"] = refresh_token
    nonce = os.urandom(12)
    files["auth.v1.dat"] = b"v10" + nonce + AESGCM(key).encrypt(
        nonce, json.dumps(session, ensure_ascii=False).encode("utf-8"), None)
    return True


def _qoder_key(local_state: bytes) -> bytes:
    crypt = json.loads(local_state.decode("utf-8")).get("os_crypt") or {}
    blob = base64.b64decode(crypt.get("encrypted_key") or "")
    if blob[:5] != b"DPAPI":
        raise local.LocalImportError("Local State 的 os_crypt 结构变了")
    return local._dpapi_unprotect(blob[5:])


# ---------------------------------------------------------------- 账号绑定

def bind_account(account_id: int, key: str, uid: str) -> None:
    """把账号库里的一条记录绑定到"客户端 × 快照 uid"（account_profiles 表）。

    account_profiles 是按 owner 隔离的表：自动切号 / 后台同步线程没有请求作用域，原生 INSERT
    会直接落 owner_id=0（谁都看不到，切换链路自己却认这条绑定）。这里按「账号属主」绑写作用域，
    与签到 / 积分链路同一口径；取不到归属时沿用当前作用域，不切 None。
    """
    from ..services import checkin_service as cs        # 函数内导入：避免 switcher ↔ services 的模块级循环
    now = db.now()
    root = profiles.root_for(key)
    files = profiles.read_meta(key, uid).get("files", 0)
    with cs.account_write_scope(account_id), db.tx() as c:
        c.execute("INSERT INTO account_profiles (account_id, client_key, uid, snapshot_dir, files, "
                  "created_at, updated_at) VALUES (?,?,?,?,?,?,?) "
                  "ON CONFLICT(account_id, client_key) DO UPDATE SET uid = excluded.uid, "
                  "snapshot_dir = excluded.snapshot_dir, files = excluded.files, updated_at = excluded.updated_at",
                  (account_id, key, uid, str(root), int(files), now, now))


def bindings(key: str | None = None) -> dict[str, dict]:
    """已绑定的账号：{(client_key|uid): {account_id, alias, platform}}。"""
    sql = ("SELECT p.client_key, p.uid, p.account_id, a.alias, a.platform FROM account_profiles p "
           "LEFT JOIN accounts a ON a.id = p.account_id")
    params: tuple = ()
    if key:
        sql += " WHERE p.client_key = ?"
        params = (key,)
    out = {}
    for row in db.all(sql, params):
        out[f"{row['client_key']}|{row['uid']}"] = {"account_id": row["account_id"], "alias": row["alias"] or "",
                                                    "platform": row["platform"] or ""}
    return out


def slots(key: str) -> list[dict]:
    """已建档账号 + 账号库绑定信息，给面板的卡片列表。"""
    bound = bindings(key)
    out = []
    for slot in profiles.list_slots(key):
        item = dict(slot)
        item["account"] = bound.get(f"{key}|{slot['uid']}") or None
        out.append(item)
    return out
