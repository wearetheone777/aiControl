"""切换用客户端定位配置的加载：app/switcher/clients/<key>.json + 数据目录覆盖。

与 channels/clients.py 同一思路：登录态文件清单、残留文件、探测与校验方式都外置，
客户端升级后改配置即可。覆盖文件放在数据目录的 switcher-clients/ 下，同名键以覆盖为准。
"""
from __future__ import annotations

import json
from pathlib import Path

from .. import config
from ..channels import procs

BUILT_IN = Path(__file__).with_name("clients")
OVERRIDE_DIR = "switcher-clients"
EDITIONS = ("cn", "intl")

_specs: dict[str, dict] | None = None


def reload() -> dict[str, dict]:
    global _specs
    specs: dict[str, dict] = {}
    for path in sorted(BUILT_IN.glob("*.json")):
        try:
            spec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(spec, dict) and isinstance(spec.get("key"), str) and isinstance(spec.get("name"), str):
            specs[spec["key"]] = spec
    for path in sorted((config.DATA_DIR / OVERRIDE_DIR).glob("*.json")):
        try:
            override = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(override, dict) and isinstance(override.get("key"), str):
            specs[override["key"]] = {**specs.get(override["key"], {}), **override}
    _specs = specs
    return specs


def all() -> dict[str, dict]:
    return reload() if _specs is None else _specs


def get(key: str) -> dict | None:
    return all().get(key)


def live_dir(spec: dict) -> Path:
    """客户端的登录态数据目录（相对路径用环境变量展开）。

    data_dir_setting：有的客户端支持把数据目录挪到别的盘（ZCode 的 setting.json dataBaseDir），
    这时默认路径下只剩一份陈旧副本——读它会把当前登录判错、还可能误判"已经是目标账号"。
    先读那个配置键，非空就按「它 + suffix」解析；后缀已经带在值里就不重复拼。
    """
    setting = spec.get("data_dir_setting")
    if isinstance(setting, dict) and setting.get("file") and setting.get("key"):
        try:
            data = json.loads(Path(procs.expand_path_template(str(setting["file"]))).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        value = data.get(setting["key"]) if isinstance(data, dict) else None
        if isinstance(value, str) and value.strip():
            base = procs.expand_path_template(value.strip())
            suffix = procs.expand_path_template(str(setting.get("suffix") or ""))
            if suffix and not base.lower().endswith(suffix.lower()):
                base += suffix
            return Path(base)
    return Path(procs.expand_path_template(str(spec.get("data_dir") or "")))


def exe_path(spec: dict) -> str | None:
    for candidate in (spec.get("exe") or {}).get("win", []):
        path = procs.expand_path_template(str(candidate))
        if Path(path).is_file():
            return path
    return None


def installed(spec: dict) -> bool:
    return exe_path(spec) is not None


def running(spec: dict) -> bool:
    return bool(procs.running(spec.get("process") or []))


def key_for_account(platform: str, edition: str = "cn") -> str | None:
    """账号平台 → 切换定位配置的 key。没配的客户端返回 None。"""
    wanted = (platform or "").strip().lower(), edition if edition in EDITIONS else "cn"
    for key, spec in all().items():
        platforms = [str(p).lower() for p in (spec.get("platforms") or [])]
        if wanted[0] in platforms and str(spec.get("edition") or "cn") == wanted[1]:
            return key
    return None


def _rel_list(spec: dict, field: str) -> list[str]:
    """spec 里的相对路径清单（统一成正斜杠），给面板和预检看。"""
    return [str(item).replace("\\", "/") for item in (spec.get(field) or []) if str(item).strip()]


def public(spec: dict) -> dict:
    """给面板看的客户端状态。

    冷切换相关的几个字段是给面板决定「怎么说、怎么引导」用的：requires_stopped（不替用户关客户端）、
    切换会改写的文件（整份替换的 + 键级合并的）、绝不会动的文件路径（会话库）；原有字段一个没动。
    """
    exe = exe_path(spec)
    return {"key": spec["key"], "name": spec["name"], "edition": spec.get("edition") or "cn",
            "platforms": spec.get("platforms") or [], "layout": spec.get("layout") or "",
            "installed": exe is not None, "exe": exe or "",
            "version": procs.file_version(exe) if exe else "",
            "running": running(spec), "live_dir": str(live_dir(spec)),
            "note": spec.get("verify_note") or "",
            "note_en": spec.get("verify_note_en") or "",
            "reference": spec.get("reference") or "",
            "requires_stopped": spec.get("requires_stopped") is True,
            "switch_files": _rel_list(spec, "snapshot_files") or _rel_list(spec, "files"),
            "merge_files": _rel_list(spec, "merge_files"),
            "never_touch": _rel_list(spec, "never_touch")}
