"""把本机 AI 客户端（Claude Code / Codex）的连接字段指向 aiControl 网关（P0-2）。

只改连接字段，不动插件 / hooks / 其他设置：
  · Claude Code  ~/.claude/settings.json 的 env.ANTHROPIC_BASE_URL / ANTHROPIC_AUTH_TOKEN / ANTHROPIC_MODEL
  · Codex        ~/.codex/config.toml 的 model_provider / model 与 [model_providers.aicontrol]
                 （name / base_url / env_key / wire_api）。Codex 的 provider 只认环境变量名（env_key），
                 API Key 不写明文进 config.toml；只写环境变量名，面板会提示把密钥放进那个变量。

写前把原文件备份到 数据目录/client_config_backups/<client>/（baseline.bak + baseline.json，
记着原文件路径与「原来是否存在」）；一键恢复时原样写回（原来没有就删掉），恢复后备份作废。
文件不存在会新建；文件存在但格式不认识（不是 JSON 对象 / env 不是对象 / TOML 解析失败）一律不动并说明原因。
本机主目录默认是 Path.home()，测试可用环境变量 AICTRL_CLIENT_HOME 指向临时目录。
"""
from __future__ import annotations

import json
import os
import re
import tomllib
from pathlib import Path

from .. import config
from . import runlog

CLIENTS = {
    "claude_code": {"name": "Claude Code", "parts": (".claude", "settings.json"), "format": "json"},
    "codex": {"name": "Codex", "parts": (".codex", "config.toml"), "format": "toml"},
}
CODEX_PROVIDER = "aicontrol"
CODEX_ENV_KEY = "AICONTROL_API_KEY"
BACKUP_DIR = "client_config_backups"
MAX_KEY_LEN = 400


def home() -> Path:
    override = os.environ.get("AICTRL_CLIENT_HOME")
    return Path(override) if override else Path.home()


def client_path(key: str) -> Path:
    return home().joinpath(*CLIENTS[key]["parts"])


def _backup_dir(key: str) -> Path:
    return Path(config.DATA_DIR) / BACKUP_DIR / key


def _baseline(key: str) -> dict | None:
    meta_path = _backup_dir(key) / "baseline.json"
    try:
        meta = json.loads(meta_path.read_text("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(meta, dict):
        return None
    meta["_meta_path"] = str(meta_path)
    return meta


def mask_secret(value: str) -> str:
    text = str(value or "")
    if not text:
        return ""
    if len(text) <= 8:
        return "•" * len(text)
    return text[:3] + "…" + text[-4:]


def _clean_base_url(value) -> str:
    text = str(value or "").strip().rstrip("/")
    if not text:
        raise ValueError("缺少 base_url（网关地址，例如 http://127.0.0.1:8123/gateway）")
    if not re.match(r"^https?://[^\s/]+", text):
        raise ValueError("base_url 要以 http:// 或 https:// 开头")
    if any(ch in text for ch in ("\r", "\n", "\t", " ")) or len(text) > 300:
        raise ValueError("base_url 里不能有空白字符，且不超过 300 个字符")
    return text


def _clean_api_key(value) -> str:
    text = str(value or "").strip()
    if len(text) > MAX_KEY_LEN:
        raise ValueError(f"API Key 太长了（最多 {MAX_KEY_LEN} 个字符）")
    if any(ch in text for ch in ("\r", "\n")):
        raise ValueError("API Key 里不能有换行")
    return text


def _clean_model(value) -> str:
    text = str(value or "").strip()
    if len(text) > 80:
        raise ValueError("模型名不超过 80 个字符")
    if any(ch in text for ch in ("\r", "\n")):
        raise ValueError("模型名里不能有换行")
    return text


def _selected(body: dict) -> list[str]:
    raw = (body or {}).get("clients")
    if raw is None:
        return list(CLIENTS)
    if not isinstance(raw, list) or not raw:
        raise ValueError("clients 要是一个非空数组")
    out = []
    for item in raw:
        key = str(item or "").strip()
        if key not in CLIENTS:
            raise ValueError(f"不支持的客户端：{key}（目前只支持 claude_code / codex）")
        if key not in out:
            out.append(key)
    return out


# ---------------------------------------------------------------- 读取当前配置
def _claude_read(path: Path):
    """返回 (status, reason, data)。status: missing / ok / unknown。"""
    if not path.exists():
        return "missing", "", {}
    try:
        text = path.read_text("utf-8")
    except OSError as e:
        return "unknown", f"读不了配置文件：{e}", {}
    try:
        data = json.loads(text)
    except ValueError:
        return "unknown", "settings.json 不是合法 JSON，未改动", {}
    if not isinstance(data, dict):
        return "unknown", "settings.json 顶层不是对象，未改动", {}
    env = data.get("env")
    if env is not None and not isinstance(env, dict):
        return "unknown", "settings.json 的 env 不是对象，未改动", {}
    return "ok", "", data


def _codex_read(path: Path):
    """返回 (status, reason, text, data)。"""
    if not path.exists():
        return "missing", "", "", {}
    try:
        text = path.read_text("utf-8")
    except OSError as e:
        return "unknown", f"读不了配置文件：{e}", "", {}
    try:
        data = tomllib.loads(text)
    except ValueError:
        return "unknown", "config.toml 解析失败（TOML 格式不对），未改动", text, {}
    providers = data.get("model_providers")
    if providers is not None and not isinstance(providers, dict):
        return "unknown", "config.toml 的 model_providers 不是表，未改动", text, {}
    return "ok", "", text, data


# ---------------------------------------------------------------- 生成改动计划
def _claude_plan(data: dict, base_url: str, api_key: str, model: str):
    env = data.get("env") if isinstance(data.get("env"), dict) else {}
    cur = {"base_url": str(env.get("ANTHROPIC_BASE_URL") or ""),
           "api_key": str(env.get("ANTHROPIC_AUTH_TOKEN") or ""),
           "model": str(env.get("ANTHROPIC_MODEL") or "")}
    fields = [
        {"field": "env.ANTHROPIC_BASE_URL", "label": "Base URL", "current": cur["base_url"],
         "next": base_url, "changed": cur["base_url"] != base_url},
        {"field": "env.ANTHROPIC_AUTH_TOKEN", "label": "API Key", "current": mask_secret(cur["api_key"]),
         "next": mask_secret(api_key) if api_key else "（保持不变）",
         "changed": bool(api_key) and cur["api_key"] != api_key, "secret": True},
        {"field": "env.ANTHROPIC_MODEL", "label": "模型", "current": cur["model"],
         "next": model if model else "（保持不变）", "changed": bool(model) and cur["model"] != model},
    ]
    notes = []
    if not api_key:
        notes.append("没填 API Key：只改 Base URL / 模型；仅监听 127.0.0.1 时可以不设 Key")
    return fields, notes, cur


def _codex_base_url(base_url: str) -> str:
    return base_url if base_url.endswith("/v1") else base_url + "/v1"


def _provider_of(data: dict) -> dict:
    providers = data.get("model_providers") if isinstance(data.get("model_providers"), dict) else {}
    item = providers.get(CODEX_PROVIDER)
    return item if isinstance(item, dict) else {}


def _codex_plan(data: dict, base_url: str, model: str):
    prov = _provider_of(data)
    cur = {"provider": str(data.get("model_provider") or ""),
           "base_url": str(prov.get("base_url") or ""),
           "model": str(data.get("model") or ""),
           "env_key": str(prov.get("env_key") or ""),
           "wire_api": str(prov.get("wire_api") or ""),
           "name": str(prov.get("name") or "")}
    next_base = _codex_base_url(base_url)
    fields = [
        {"field": "model_provider", "label": "服务商", "current": cur["provider"],
         "next": CODEX_PROVIDER, "changed": cur["provider"] != CODEX_PROVIDER},
        {"field": "model", "label": "模型", "current": cur["model"],
         "next": model if model else "（保持不变）", "changed": bool(model) and cur["model"] != model},
        {"field": f"model_providers.{CODEX_PROVIDER}.base_url", "label": "Base URL",
         "current": cur["base_url"], "next": next_base, "changed": cur["base_url"] != next_base},
        {"field": f"model_providers.{CODEX_PROVIDER}.wire_api", "label": "协议",
         "current": cur["wire_api"], "next": "responses", "changed": cur["wire_api"] != "responses"},
        {"field": f"model_providers.{CODEX_PROVIDER}.env_key", "label": "密钥环境变量",
         "current": cur["env_key"], "next": CODEX_ENV_KEY, "changed": cur["env_key"] != CODEX_ENV_KEY},
        {"field": f"model_providers.{CODEX_PROVIDER}.name", "label": "显示名",
         "current": cur["name"], "next": "aiControl", "changed": cur["name"] != "aiControl"},
    ]
    notes = [f"Codex 只认环境变量名（env_key = {CODEX_ENV_KEY}），不会把密钥明文写进 config.toml；"
             f"需要 Key 时请设置环境变量 {CODEX_ENV_KEY}，仅环回监听可以不设"]
    return fields, notes, cur


def provider_has_other(data: dict) -> bool:
    """Codex 配置里已经有别的自定义 provider（界面提示用：我们只加不改它们）。"""
    providers = data.get("model_providers") if isinstance(data.get("model_providers"), dict) else {}
    return any(k != CODEX_PROVIDER for k in providers)


# ---------------------------------------------------------------- 写回文件
def _claude_build(data: dict, base_url: str, api_key: str, model: str) -> str:
    root = json.loads(json.dumps(data))          # 深拷贝，其它键原样保留
    env = root.get("env")
    if not isinstance(env, dict):
        env = {}
        root["env"] = env
    env["ANTHROPIC_BASE_URL"] = base_url
    if api_key:
        env["ANTHROPIC_AUTH_TOKEN"] = api_key
    if model:
        env["ANTHROPIC_MODEL"] = model
    return json.dumps(root, ensure_ascii=False, indent=2) + "\n"


def _toml_quote(value: str) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def _split_lines(text: str):
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    return lines, nl


def _codex_build(text: str, base_url: str, model: str) -> str:
    """按行改 TOML：只动顶层 model_provider / model 与 [model_providers.aicontrol] 表，
    其它表、注释、顺序原样保留（TOML 标准库只有读没有写，所以自己按行改）。"""
    lines, nl = _split_lines(text)
    first_table = next((i for i, ln in enumerate(lines) if ln.lstrip().startswith("[")), len(lines))
    top, rest = lines[:first_table], lines[first_table:]
    updates = [("model_provider", CODEX_PROVIDER)] + ([("model", model)] if model else [])
    for key, value in updates:
        pattern = re.compile(r"^\s*" + re.escape(key) + r"\s*=")
        for idx, ln in enumerate(top):
            if pattern.match(ln):
                top[idx] = f"{key} = {_toml_quote(value)}"
                break
        else:
            insert_at = len(top)
            while insert_at > 0 and not top[insert_at - 1].strip():
                insert_at -= 1
            top.insert(insert_at, f"{key} = {_toml_quote(value)}")
    if top and rest and top[-1].strip():
        top = top + [""]
    block = [f"[model_providers.{CODEX_PROVIDER}]", 'name = "aiControl"',
             f"base_url = {_toml_quote(_codex_base_url(base_url))}",
             f"env_key = {_toml_quote(CODEX_ENV_KEY)}",
             'wire_api = "responses"']
    header = re.compile(r"^\s*\[\s*model_providers\." + re.escape(CODEX_PROVIDER) + r"\s*\]\s*(#.*)?$")
    start = next((i for i, ln in enumerate(rest) if header.match(ln)), None)
    if start is not None:
        end = len(rest)
        for idx in range(start + 1, len(rest)):
            if rest[idx].lstrip().startswith("["):
                end = idx
                break
        rest = rest[:start] + block + ([""] if end < len(rest) else []) + rest[end:]
    else:
        if rest and rest[-1].strip():
            rest = rest + [""]
        rest = rest + block
    out = top + rest
    if not out:
        out = block
    return nl.join(out) + nl


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".aicontrol.tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    os.replace(tmp, path)


def _restore_original(path: Path, original: bytes | None) -> None:
    if original is None:
        if path.exists():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".aicontrol.tmp")
    tmp.write_bytes(original)
    os.replace(tmp, path)


# ---------------------------------------------------------------- 对外：检出 / 预览 / 应用 / 恢复
def _client_view(key: str, base_url: str = "", api_key: str = "", model: str = "") -> dict:
    spec = CLIENTS[key]
    path = client_path(key)
    baseline = _baseline(key)
    backup = {"available": baseline is not None,
              "created_at": (baseline or {}).get("created_at", ""),
              "existed": bool((baseline or {}).get("existed", False))}
    item = {"key": key, "name": spec["name"], "path": str(path), "format": spec["format"],
            "exists": path.exists(), "status": "ok", "reason": "", "current": {}, "fields": [],
            "changed": False, "notes": [], "backup": backup}
    if key == "claude_code":
        status, reason, data = _claude_read(path)
    else:
        status, reason, text, data = _codex_read(path)
    item["status"], item["reason"] = status, reason
    if status == "unknown":
        item["fields"] = []
        return item
    target_base = base_url or ""
    if key == "claude_code":
        fields, notes, cur = _claude_plan(data, target_base, api_key, model)
        if not base_url:
            fields = [f for f in fields if f["field"] != "env.ANTHROPIC_BASE_URL"]
            for f in fields:
                f["changed"] = False
                f["next"] = "（保持不变）"
        item["current"] = {"base_url": cur["base_url"], "api_key": mask_secret(cur["api_key"]),
                           "model": cur["model"]}
    else:
        fields, notes, cur = _codex_plan(data, target_base, model)
        if not base_url:
            fields = [f for f in fields if "base_url" not in f["field"]]
            for f in fields:
                f["changed"] = False
                f["next"] = "（保持不变）"
        item["current"] = {"provider": cur["provider"], "base_url": cur["base_url"],
                           "model": cur["model"], "env_key": cur["env_key"], "wire_api": cur["wire_api"]}
        if provider_has_other(data):
            notes.append("config.toml 里已有其它自定义服务商：只新增 / 更新 aicontrol 这一段，其余不动")
    item["fields"], item["notes"] = fields, notes
    item["changed"] = any(f.get("changed") for f in fields)
    return item


def inspect(base_url: str = "", api_key: str = "", model: str = "") -> dict:
    """检出两个客户端、当前连接字段、备份状态与「将要改写什么」。不写任何文件。"""
    if base_url:
        base_url = _clean_base_url(base_url)
    api_key, model = _clean_api_key(api_key), _clean_model(model)
    return {"home": str(home()), "clients": [_client_view(k, base_url, api_key, model) for k in CLIENTS]}


def preview(body: dict) -> dict:
    body = body or {}
    return inspect(base_url=_clean_base_url(body.get("base_url")),
                   api_key=_clean_api_key(body.get("api_key")), model=_clean_model(body.get("model")))


def _read_bytes(path: Path) -> bytes | None:
    return path.read_bytes() if path.exists() else None


def _save_baseline(key: str, path: Path, original: bytes | None) -> None:
    folder = _backup_dir(key)
    folder.mkdir(parents=True, exist_ok=True)
    if original is not None:
        (folder / "baseline.bak").write_bytes(original)
    meta = {"client": key, "name": CLIENTS[key]["name"], "path": str(path),
            "existed": original is not None, "created_at": config.now().isoformat(timespec="seconds")}
    (folder / "baseline.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", "utf-8")


def _verify(key: str, path: Path, base_url: str, model: str) -> None:
    if key == "claude_code":
        status, reason, data = _claude_read(path)
        if status != "ok":
            raise ValueError(reason or "写入后读回失败")
        env = data.get("env") if isinstance(data.get("env"), dict) else {}
        if str(env.get("ANTHROPIC_BASE_URL") or "") != base_url:
            raise ValueError("写入后校验失败：ANTHROPIC_BASE_URL 没对上")
        if model and str(env.get("ANTHROPIC_MODEL") or "") != model:
            raise ValueError("写入后校验失败：ANTHROPIC_MODEL 没对上")
    else:
        status, reason, text, data = _codex_read(path)
        if status != "ok":
            raise ValueError(reason or "写入后读回失败")
        prov = _provider_of(data)
        if str(data.get("model_provider") or "") != CODEX_PROVIDER:
            raise ValueError("写入后校验失败：model_provider 没对上")
        if str(prov.get("base_url") or "") != _codex_base_url(base_url):
            raise ValueError("写入后校验失败：base_url 没对上")
        if model and str(data.get("model") or "") != model:
            raise ValueError("写入后校验失败：model 没对上")


def _apply_one(key: str, base_url: str, api_key: str, model: str) -> dict:
    spec = CLIENTS[key]
    path = client_path(key)
    view = _client_view(key, base_url, api_key, model)
    result = {"key": key, "name": spec["name"], "path": str(path), "ok": False, "changed": False,
              "backup": str(_backup_dir(key)) if _baseline(key) else "",
              "message": "", "notes": view.get("notes", [])}
    if view["status"] == "unknown":
        result["message"] = view["reason"] or "配置格式不认识，未改动"
        return result
    if not view["changed"]:
        result["ok"] = True
        result["message"] = "连接字段已经是目标值，未改动"
        return result
    original = _read_bytes(path)
    if key == "claude_code":
        status, reason, data = _claude_read(path)
        if status == "unknown":
            result["message"] = reason
            return result
        new_text = _claude_build(data, base_url, api_key, model)
    else:
        status, reason, text, _data = _codex_read(path)
        if status == "unknown":
            result["message"] = reason
            return result
        new_text = _codex_build(text, base_url, model)
    try:
        if _baseline(key) is None:                 # 只在第一次改写前记下真正的「原配置」
            _save_baseline(key, path, original)
        _write_text(path, new_text)
        _verify(key, path, base_url, model)
    except Exception as e:  # 写坏了立刻回滚，并保留错误信息给前端
        try:
            _restore_original(path, original)
        except OSError:
            pass
        result["message"] = f"写入失败，已回滚原配置：{e}"
        runlog.warn("gateway", f"接入客户端失败：{spec['name']}（{e}）")
        return result
    result["ok"] = True
    result["changed"] = True
    result["backup"] = str(_backup_dir(key))
    result["message"] = "已备份原配置并改写连接字段"
    runlog.info("gateway", f"接入客户端：{spec['name']} → {base_url}（原配置已备份）")
    return result


def apply(body: dict) -> dict:
    body = body or {}
    keys = _selected(body)
    base_url = _clean_base_url(body.get("base_url"))
    api_key, model = _clean_api_key(body.get("api_key")), _clean_model(body.get("model"))
    results = [_apply_one(key, base_url, api_key, model) for key in keys]
    return {"ok": all(r["ok"] for r in results), "results": results,
            "clients": [_client_view(k, base_url, api_key, model) for k in CLIENTS]}


def _restore_one(key: str) -> dict:
    spec = CLIENTS[key]
    path = client_path(key)
    result = {"key": key, "name": spec["name"], "path": str(path), "ok": False, "message": ""}
    baseline = _baseline(key)
    if baseline is None:
        result["message"] = "没有可恢复的备份（还没用这里接入过）"
        return result
    folder = _backup_dir(key)
    original_path = folder / "baseline.bak"
    existed = bool(baseline.get("existed"))
    try:
        original = original_path.read_bytes() if existed else None
        if existed and original is None:
            raise ValueError("备份文件不见了，没法恢复")
        _restore_original(path, original)
    except Exception as e:
        result["message"] = f"恢复失败：{e}"
        return result
    for name in ("baseline.json", "baseline.bak"):
        try:
            (folder / name).unlink()
        except OSError:
            pass
    result["ok"] = True
    result["message"] = "已恢复接入前的原配置" if existed else "已删除接入时新建的配置文件"
    runlog.info("gateway", f"恢复客户端配置：{spec['name']}（{result['message']}）")
    return result


def restore(body: dict) -> dict:
    keys = _selected(body or {})
    results = [_restore_one(key) for key in keys]
    return {"ok": all(r["ok"] for r in results), "results": results,
            "clients": [_client_view(k) for k in CLIENTS]}
