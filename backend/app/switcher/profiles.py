"""登录态快照库：整文件快照的存取，不解密、不改写客户端登录态（§3.9）。

每个"客户端 × 版本"一个槽目录，位于 data/profiles_<key>/<uid>/。槽内是该账号登录态文件的
整份副本（登录态文件清单由 clients/<客户端>_<版本>.json 给出）。保留策略（§3.9 快照保留）：

  <uid>/          当前快照（最近一次保存 / 切换写入）
  <uid>.bak/      上一代（当前快照被覆盖前的旧值）
  <uid>.bak2/     上上代
  last/           切换前现场的备份，回滚用

快照里的登录态可能含绑定本机与系统用户的内容（DPAPI、Electron safeStorage）：
换机器或换 Windows 用户后无法还原，read() 校验失败时返回不可还原的结论，面板提示。
整库用 Fernet 加密（app/security.py，与账号库同一把本机密钥）。

安全约束（§3.9）：不采用"用账号库里的 token 合成登录文件"的做法——客户端是否接受
明文字段没有依据，合成出来的快照会把账号搞成坏态。快照只从客户端实际落盘的登录态复制。
"""
from __future__ import annotations

import base64
import json
import shutil
import sys
from pathlib import Path

from .. import config, db, security

BACKUP_GENS = (".bak2", ".bak")          # 从最旧到最新
UID_RE = r"^[A-Za-z0-9_-]{1,64}$"


class ProfileError(Exception):
    """快照操作失败（建档、还原、校验）。message 是给人看的中文说明。"""
    def __init__(self, message: str, code: str = "profile_error"):
        super().__init__(message)
        self.message = message
        self.code = code


def root_for(key: str) -> Path:
    """这个客户端的快照根目录。key 经过白名单校验，防路径穿越。"""
    if not isinstance(key, str) or not 1 <= len(key) <= 32 or any(c in key for c in "\\/:*?\"<>|"):
        raise ProfileError(f"客户端标识不合法：{key!r}", "bad_key")
    return config.DATA_DIR / f"profiles_{key}"


def slot_dir(key: str, uid: str) -> Path:
    if not uid or not _uid_ok(uid):
        raise ProfileError(f"账号标识不合法（仅允许字母、数字、下划线、连字符，1~64 位）：{uid!r}", "bad_uid")
    return root_for(key) / uid


def gen_path(key: str, uid: str, gen: str = "") -> Path:
    """带代号的槽路径：uid / uid.bak / uid.bak2（备份槽允许后缀，主槽走 uid 白名单）。"""
    if gen and not _uid_ok(uid):
        raise ProfileError(f"账号标识不合法：{uid!r}", "bad_uid")
    return root_for(key) / (f"{uid}{gen}" if gen else uid)


def uid_ok(uid: str) -> bool:
    """账号标识是否合法。流程层在动任何东西之前先拿它挡掉非法的 uid（否则 slot_dir 会抛，接口变 500）。"""
    import re
    return bool(re.match(UID_RE, uid or ""))


_uid_ok = uid_ok


def last_slot(key: str) -> Path:
    return root_for(key) / "last"


# ---------------------------------------------------------------- 当前登录标记

def current_marker_path(key: str) -> Path:
    return root_for(key) / "current_account.txt"


def get_current(key: str) -> str:
    """面板记录的"客户端当前登录的账号"（切换/建档时写下，切换前比对用）。"""
    path = current_marker_path(key)
    try:
        return path.read_text(encoding="utf-8").strip().strip("﻿").strip()
    except OSError:
        return ""


def set_current(key: str, uid: str) -> None:
    root_for(key).mkdir(parents=True, exist_ok=True)
    current_marker_path(key).write_text(uid, encoding="utf-8")
    # 切换时刻 sidecar：读侧据此判断「标记 vs 登录态证据谁更新」（客户端手动重登后
    # 标记会失真，没有时刻就无从判别）
    sidecar = current_marker_path(key).with_name("current_account.meta.json")
    sidecar.write_text(json.dumps({"switched_at": db.now()}), encoding="utf-8")
    write_meta(key, "current", {"saved_at": db.now(), "note": "当前登录标记"})


# ---------------------------------------------------------------- 加密容器

def _files_to_snapshot(plain: Path, only: list[str] | None = None) -> list[Path]:
    """要进快照的文件：默认整目录；配置了 snapshot_files 时只取列出的文件 / 子目录。

    百度搭子这类 Electron 客户端的数据目录含着数 GB 的缓存与运行时文件，登录态只在
    auth.json 与 .cookie-key 两个文件里，整目录快照既慢又会把缓存复制进加密容器。
    """
    if not only:
        return [path for path in sorted(plain.rglob("*")) if path.is_file()]
    out: list[Path] = []
    seen: set[Path] = set()
    for rel in only:
        text = str(rel or "").replace("\\", "/").strip("/")
        if not text or ".." in text.split("/"):
            continue
        target = plain.joinpath(*text.split("/"))
        if target.is_file():
            candidates = [target]
        elif target.is_dir():
            candidates = sorted(path for path in target.rglob("*") if path.is_file())
        else:
            candidates = []
        for path in candidates:
            key = path.relative_to(plain)
            if key not in seen:
                seen.add(key)
                out.append(path)
    return out


def _encrypt_tree(plain: Path, out: Path, only: list[str] | None = None) -> int:
    """把目录（或 only 指定的文件）加密成一个文件：每个文件一段 {"path", "data"}，整体 Fernet。

    为什么单文件：快照目录可能上百个文件（豆包的 Chromium profile），按文件散存时
    逐文件加密也做得到，但单文件更便于整体校验（坏一个文件就整份不可用），
    也避免明文残片留在数据目录。返回写进快照的文件数。
    """
    payload: list[dict] = []
    for path in _files_to_snapshot(plain, only):
        payload.append({"path": str(path.relative_to(plain)).replace("\\", "/"),
                        "data": base64.b64encode(path.read_bytes()).decode("ascii")})
    manifest = {"version": 1, "files": payload}
    out.write_text(security.encrypt(json.dumps(manifest, ensure_ascii=False)), encoding="utf-8")
    return len(payload)


def _decrypt_tree(blob: Path) -> list[dict]:
    try:
        text = security.decrypt(blob.read_text(encoding="utf-8"))
        manifest = json.loads(text)
    except (OSError, ValueError) as e:
        raise ProfileError(f"快照不是合法的加密文件：{e}", "bad_snapshot") from None
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
        raise ProfileError("快照格式无法识别", "bad_snapshot")
    return manifest["files"]


# ---------------------------------------------------------------- 建档与备份

def save(key: str, uid: str, live_dir: Path, meta: dict | None = None,
         snapshot_files: list[str] | None = None) -> dict:
    """把客户端当前落盘的登录态存为 <uid> 快照，覆盖前把旧快照轮转到 .bak / .bak2。

    live_dir：客户端实际的登录态数据目录（或 auth 文件所在目录），调用方按定位配置给出。
    snapshot_files：定位配置里的可选文件清单；为空时快照整个目录（历史行为）。
    返回 {"uid", "files", "bytes", "rotated"}。
    """
    live_dir = Path(live_dir)
    if not live_dir.is_dir():
        raise ProfileError(f"客户端的登录态目录不存在：{live_dir}", "no_live_dir")
    if snapshot_files and not _files_to_snapshot(live_dir, snapshot_files):
        raise ProfileError(f"要快照的登录态文件不存在（{live_dir}）：{'、'.join(snapshot_files)}", "no_live_files")
    target = slot_dir(key, uid)
    target.parent.mkdir(parents=True, exist_ok=True)
    rotated = _rotate(target)
    temp = target.with_suffix(".tmp")
    if temp.exists():
        shutil.rmtree(temp)
    file_count = _encrypt_tree(live_dir, temp, snapshot_files)
    temp.replace(target)
    blob_size = target.stat().st_size
    write_meta(key, uid, {"saved_at": db.now(), "files": file_count,
                          "bytes": blob_size, "machine": _machine_label(), **(meta or {})})
    return {"uid": uid, "files": file_count, "bytes": blob_size, "rotated": rotated}


def _rotate(target: Path) -> bool:
    """当前快照 → .bak → .bak2，最多保留两代（先把老的让位，再挪当前的）。返回这一次有没有挤走旧快照。"""
    rotated = False
    bak2 = target.with_name(target.name + ".bak2")
    bak = target.with_name(target.name + ".bak")
    if bak2.exists():
        bak2.unlink()
    if bak.exists():
        shutil.move(str(bak), str(bak2))
        rotated = True
    if target.exists():
        shutil.move(str(target), str(bak))
        rotated = True
    return rotated


def _count_files(root: Path) -> int:
    return sum(1 for p in root.rglob("*") if p.is_file())


def write_meta(key: str, uid: str, meta: dict) -> None:
    """槽位的 sidecar：保存时间、文件数、保存时探测到的登录身份（校验用）。"""
    path = slot_dir(key, uid).with_name(f"{uid}.meta.json")
    path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")


def read_meta(key: str, uid: str) -> dict:
    path = slot_dir(key, uid).with_name(f"{uid}.meta.json")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _check_machine(key: str, uid: str) -> None:
    """跨机器导入的快照拒绝还原：里面可能有 DPAPI / safeStorage 绑定的内容，换机器必坏。"""
    saved = read_meta(key, uid).get("machine")
    if saved and saved != _machine_label():
        raise ProfileError(
            "这份快照是在另一台机器（或另一个 Windows 用户）上建的，里面的登录态绑定了那台机器的"
            "DPAPI / safeStorage，还原到本机也用不了：请在本机客户端登录这个账号后重新建档",
            "foreign_snapshot")


# ---------------------------------------------------------------- 读取与还原

def read(key: str, uid: str) -> list[dict]:
    """读出快照里的文件清单（解密后），[{path, data(bytes)}]。主快照损坏/为空时回退 .bak。"""
    return read_gen(key, uid)[0]


def read_gen(key: str, uid: str) -> tuple[list[dict], str]:
    """同 read()，另外返回实际用的是哪一代（"current" / ".bak"）。"""
    _check_machine(key, uid)
    errors = []
    for gen, label in (("current", uid), (".bak", f"{uid}（上一代）")):
        path = slot_dir(key, uid) if gen == "current" else gen_path(key, uid, ".bak")
        if not path.is_file():
            continue
        try:
            files = _materialize(path)
        except ProfileError as e:
            errors.append(f"{label}：{e.message}")
            continue
        if files:
            return files, gen
        errors.append(f"{label}：快照里没有文件")
    if errors:
        raise ProfileError("快照无效（" + "；".join(errors) + "），请重新建档", "bad_snapshot")
    raise ProfileError(f"账号 {uid} 没有快照，请先在客户端登录并点「建档」", "no_snapshot")


def _materialize(blob: Path) -> list[dict]:
    out: list[dict] = []
    for entry in _decrypt_tree(blob):
        rel = str(entry.get("path") or "").replace("/", "\\")
        if not rel or any(part in ("..", "") for part in rel.split("\\")):
            raise ProfileError(f"快照里有非法路径：{rel!r}", "bad_snapshot")
        try:
            data = base64.b64decode(entry.get("data") or "", validate=True)
        except ValueError:
            raise ProfileError("快照内容不是合法的 base64", "bad_snapshot") from None
        out.append({"path": rel, "data": data})
    return out


def restore(key: str, uid: str, live_dir: Path, keep: list[str] | None = None) -> dict:
    """把快照还原进客户端的登录态目录。主快照损坏时自动回退 .bak（§3.9 第 6 步）。

    返回 {"files", "bytes", "generation"}。快照损坏（0 个文件 / 解密失败）抛 ProfileError，由流程层回滚。
    """
    live_dir = Path(live_dir)
    files, generation = read_gen(key, uid)
    for item in files:
        target = live_dir / item["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(item["data"])
    merged = 0
    if keep:
        merged = _merge_keep(live_dir, keep)
    return {"files": len(files), "bytes": sum(len(f["data"]) for f in files),
            "generation": generation, "merged": merged}


def _merge_keep(live_dir: Path, keep: list[str]) -> int:
    """把 live 目录里 keep 指定的 SQLite 键的当前值保存下来（还原前调用方已经取好），
    这里只是占位：实际合并由 flow 层在 restore 之前取出、之后写回，本函数不做二次读写。"""
    return 0


def write_files(key: str, uid: str, files: list[dict], meta: dict | None = None) -> dict:
    """把一组 {path, data(bytes)} 直接写成 <uid> 快照（token 回写用，不经过客户端现场）。

    与 save() 一样先轮转旧快照；备份策略不变。
    """
    target = slot_dir(key, uid)
    target.parent.mkdir(parents=True, exist_ok=True)
    _rotate(target)
    payload = [{"path": item["path"].replace("\\", "/"),
                "data": base64.b64encode(item["data"]).decode("ascii")} for item in files]
    temp = target.with_suffix(".tmp")
    temp.write_text(security.encrypt(json.dumps({"version": 1, "files": payload}, ensure_ascii=False)),
                    encoding="utf-8")
    temp.replace(target)
    write_meta(key, uid, {"saved_at": db.now(), "files": len(payload),
                          "bytes": target.stat().st_size, "machine": _machine_label(), **(meta or {})})
    return {"uid": uid, "files": len(payload), "bytes": target.stat().st_size}


def backup_last(key: str, live_dir: Path, probed_uid: str = "",
                snapshot_files: list[str] | None = None, meta: dict | None = None) -> bool:
    """切换前把客户端现场存为 last 快照。没有现场（或没有可快照的登录态文件）返回 False。"""
    live_dir = Path(live_dir)
    if not live_dir.is_dir():
        return False
    if snapshot_files and not _files_to_snapshot(live_dir, snapshot_files):
        return False
    target = last_slot(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".tmp")
    if temp.exists():
        shutil.rmtree(temp)
    file_count = _encrypt_tree(live_dir, temp, snapshot_files)
    temp.replace(target)
    write_meta(key, "last", {"saved_at": db.now(), "files": file_count,
                             "machine": _machine_label(), "probed_uid": probed_uid,
                             "note": "切换前现场备份，回滚用", **(meta or {})})
    return True


def restore_last(key: str, live_dir: Path) -> dict:
    return restore(key, "last", live_dir)


# ---------------------------------------------------------------- 探测

def probe(key: str, uid: str) -> dict:
    """快照概况：存在性、代数、文件数、保存时间、保存时探测到的身份。"""
    out: dict = {"key": key, "uid": uid, "exists": False, "generations": [],
                 "files": 0, "saved_at": "", "probed_uid": "", "machine": _machine_label()}
    meta = read_meta(key, uid)
    # 现存的每一代都列出来（current / .bak / .bak2）：面板和预检据此说清「目标快照有几代可退」
    for gen in ("current", ".bak", ".bak2"):
        path = slot_dir(key, uid) if gen == "current" else gen_path(key, uid, gen)
        if path.is_file():
            out["exists"] = True
            out["generations"].append(gen)
    if out["exists"]:
        out["files"] = meta.get("files", 0)
        out["saved_at"] = meta.get("saved_at", "")
        out["probed_uid"] = meta.get("probed_uid", "")
    return out


def _machine_label() -> str:
    """快照绑定提示：本机标识（主机名 + Windows 用户）。

    快照里的 DPAPI / safeStorage 内容绑定"这台机器的这个系统用户"，
    换机器或换用户后无法还原；建档时把标识写进 meta，还原时比对并拒绝跨机快照。
    """
    import getpass
    import hashlib
    import platform
    raw = f"{platform.node()}|{getpass.getuser()}|{sys.platform}"
    return hashlib.sha256(raw.encode()).hexdigest()[:12]


def list_slots(key: str) -> list[dict]:
    """这个客户端下全部已建档账号：uid、快照概况、最近更新。"""
    root = root_for(key)
    if not root.is_dir():
        return []
    out = []
    for path in sorted(root.glob("*")):
        if not path.is_file() or not path.name.endswith(".meta.json"):
            continue
        uid = path.name[: -len(".meta.json")]
        # last 是回滚备份；current / current_account 是"当前登录标记"的 sidecar（set_current 写的），都不是账号快照
        if uid in ("last", "current", "current_account"):
            continue
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
        out.append({"uid": uid, "files": meta.get("files", 0), "saved_at": meta.get("saved_at", ""),
                    "probed_uid": meta.get("probed_uid", ""),
                    "bytes": (root / uid).stat().st_size if (root / uid).is_file() else 0})
    return out
