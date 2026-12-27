"""ZCode 冷切换的键级对齐：光换 credentials.json，客户端不认这个账号。

按 CreditDaddy 1.8.8 `zcodeLocal.js` 里那套「1 份凭据整份替换 + 4 项对齐」的事实重写
（代码独立实现，只借鉴文件清单 / 键名 / 写入顺序这类事实，许可证见 THIRD-PARTY-NOTICES.md）：

  credentials.json      整份替换由快照还原做；这里只核对 identity 键在不在
  config.json           provider['builtin:zai'|'builtin:zai-start-plan'|'builtin:bigmodel'…].enabled
  setting.json          modelProviderFamilyModes / …SelectedKeys / providerFamilyDomain（键级）
  provider_config.json  config.defaultModelSelection 指向该渠道的账号 provider
  telemetry-state.json  deviceMid = 该账号的确定性派生值

**会话库（cli/db/db.sqlite）与任务索引（v2/tasks-index.sqlite）不在本模块的任何路径里**：
这里是白名单，不是「小心别写」。这也是「切号不丢会话」的结构性保证。

三条约定：

1. **fail-soft**：任何单个文件写不进去都只记一条告警，不抛、不阻断启动——阻断的后果是
   「用户的客户端关着」，比「少对齐一个键」更糟（spec 的 verify_note 解释了为什么）。
2. **只改键**：除 credentials.json 由快照整份还原外，其它文件都是「读原文件 → 改这几个键 →
   写回」，用户偏好（locale / desktopWindowSize / lastWorkspaceSession …）一个都不动。
   setting.json 有 60+ 个键，整份回滚会把「上次打开的任务」也倒回去，与「切号后回到原会话」相反。
3. **不批发设备号**：deviceMid 用 `uuid5(本机安装级常量, "zcode|<uid>")` 确定性派生——
   能从 uid 重算、不能凭空给新账号发号（仓库红线：设备号只做每账号独立派生，
   不做「生成或重置设备标识」）。
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

from . import provider_align

CHANNELS = ("zai", "bigmodel")

#: 渠道 → 要打开的 provider 键（另一侧同族键会被关掉）
_PROVIDER_KEYS = {
    "zai": ("builtin:zai", "builtin:zai-start-plan"),
    "bigmodel": ("builtin:bigmodel", "builtin:bigmodel-coding-plan"),
}

#: 渠道 → setting.json 的 model family 选择器
_SELECTED_KEY = {
    "zai": "coding-plan:builtin:zai-start-plan",
    "bigmodel": "coding-plan:builtin:bigmodel-coding-plan",
}

#: 渠道 → provider_config.json 的默认模型兜底（快照里已指向本渠道就不动）。
#: 与 _SELECTED_KEY 同一口径：这个渠道的连接方式是什么，默认模型就指向哪个账号 provider
#: （不再硬编码 individual-coding-plan——那不是「带额度的那个 provider」）。
#: 服务端能给出答案时以 provider_align 为准：那边才知道哪个 provider 真带额度。
_DEFAULT_SELECTION = {
    channel: {"providerId": f"account:{channel}-{provider_align.kind_of_selected_key(selected)}",
              "modelId": provider_align.DEFAULT_MODEL_ID}
    for channel, selected in _SELECTED_KEY.items()
}

#: credentials.json 里「这个账号是哪个 coding plan 的」identity 键
IDENTITY_KEYS = {
    "zai": ("account-provider:account:zai-individual-coding-plan:identity",
            "account-provider:account:zai-team-coding-plan:identity",
            "account-provider:account:zai-start-plan:identity"),
    "bigmodel": ("account-provider:account:bigmodel-individual-coding-plan:identity",
                 "account-provider:account:bigmodel-team-coding-plan:identity"),
}

#: setting.json 里与「客户端认哪个账号」有关、需要随账号走的键（其余全是用户偏好）。
#: providerFamilyConnectionSelections 是**权威键**（客户端真正消费的那一个）；
#: modelProviderFamilySelectedKeys 是它的 legacy 旧写法（迁移之后客户端不再消费，只留着）。
MERGE_KEYS = ("providerFamilyDomain", "providerFamilyDomainUpdatedAt", "providerFamilyDomainMigrated",
              "providerFamilyConnectionSelections",
              "modelProviderFamilyModes", "modelProviderFamilySelectedKeys")

#: 本机安装级常量（写死、不随机）：同一台机器同一次安装上，同一个 uid 永远派生出同一个 deviceMid
_DEVICE_NAMESPACE = uuid.UUID("1f0d5c62-6a2e-4f7b-9d10-9c1f7f0a2b31")


def device_mid_for(uid: str) -> str:
    """该账号的 deviceMid：确定性派生（可从 uid 重算），不是批发随机 UUID。"""
    return str(uuid.uuid5(_DEVICE_NAMESPACE, f"zcode|{str(uid or '').strip()}"))


def channel_of(creds: dict) -> str:
    """credentials.json 属于哪个渠道：有 oauth:zai:* 就是 zai，有 oauth:bigmodel:* 就是 bigmodel。"""
    keys = [str(key) for key in (creds or {})]
    for channel in CHANNELS:
        if any(key.startswith(f"oauth:{channel}:") for key in keys):
            return channel
    return ""


# ---------------------------------------------------------------- 建档时采集补丁

def capture_meta(live_dir: Path) -> dict:
    """建档时把 setting.json 里那 4 个家族键存进快照的 meta（merge_patch）。

    setting.json 不进快照（它 60+ 个键都是用户偏好，整份还原会把语言/窗口尺寸/上次任务一起倒回），
    但「这个账号当时选的是哪个 model family」必须能还原——所以只存这一个子集。
    """
    try:
        data = json.loads((Path(live_dir) / "setting.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    patch = {key: data[key] for key in MERGE_KEYS if key in data}
    return {"merge_patch": patch} if patch else {}


# ---------------------------------------------------------------- 还原后对齐

def apply(spec: dict | None, live_dir: Path, meta: dict | None = None) -> dict:
    """按目标账号对齐客户端配置。返回 {"ok", "channel", "changes", "warnings", "identity_missing"}。

    meta 是该账号的快照 sidecar（profiles.read_meta 的内容），merge_patch / probed_uid 从里面取。
    任何单个文件的失败都降级成 warnings，不影响返回 ok。
    """
    live = Path(live_dir)
    meta = meta or {}
    warnings: list[str] = []
    changes: list[str] = []

    creds = _load(live / "credentials.json", warnings) or {}
    channel = channel_of(creds)
    uid = str(meta.get("probed_uid") or "").strip()
    keep_device_mid = str((spec or {}).get("device_mid") or "").lower() == "keep"

    # 先把要读的三份配置读出来：本渠道的目标套餐在客户端清单里还列不列得出来，要先知道再决定写不写
    # （判断口径与巡检 / dry-run 预览同一个：zcode_provider_check.availability_from_providers）
    setting = _load(live / "setting.json", warnings)
    config = _load(live / "config.json", warnings)
    provider_config = _load(live / "provider_config.json", warnings)
    removed = _target_removed(config, channel)

    # 1. setting.json：先按该账号的快照补丁恢复家族选择，再按渠道对齐
    if setting is not None:
        touched = _align_setting(setting, dict(meta.get("merge_patch") or {}), channel,
                                 removed, warnings)
        if touched:
            changes.extend(touched)
            _write_json(live / "setting.json", setting, warnings)

    # 2. config.json：provider 开关按渠道二选一（只动客户端清单里已有的键）
    if config is not None:
        touched = _align_providers(config, channel, warnings)
        if touched:
            changes.extend(touched)
            _write_json(live / "config.json", config, warnings)

    # 3. provider_config.json：默认模型指向本渠道的账号 provider
    if provider_config is not None:
        touched = _align_selection(provider_config, channel, warnings, removed)
        if touched:
            changes.extend(touched)
            _write_json(live / "provider_config.json", provider_config, warnings)

    # 4. telemetry-state.json：deviceMid 按账号确定性派生（spec 写 device_mid=keep 时保留现场）
    telemetry = _load(live / "telemetry-state.json", warnings)
    if telemetry is not None and uid and not keep_device_mid:
        touched = _align_device_mid(telemetry, uid)
        if touched:
            changes.extend(touched)
            _write_json(live / "telemetry-state.json", telemetry, warnings)

    # 5. credentials.json：identity 键只在缺失时提示（本机无法按客户端格式重新加密，不猜）
    identity_missing = _missing_identity(creds, channel)
    if identity_missing:
        warnings.append(
            "credentials.json 缺少 identity 键（" + "、".join(identity_missing) + "）："
            "本机拿不到客户端的主密钥、无法按它的格式补写，未动；客户端若显示未登录，"
            "请在客户端里登录一次该账号后重新建档（不要手改这个文件）")

    return {"ok": True, "channel": channel, "changes": changes,
            "warnings": warnings, "identity_missing": identity_missing}


def align_provider(spec: dict, live_dir: Path, *, key: str = "", uid: str = "") -> dict:
    """切号后按服务端额度对齐 provider 家族（严格）。

    与 apply() 的 fail-soft 相反：这里决定要写的时候写不进去就抛（provider_align.AlignError），
    由切号流程回滚——「切了号但指错渠道」比没切更糟（客户端会落到需要真 API Key 的模板 provider 上）。
    """
    meta: dict = {}
    if key and uid:
        try:
            from . import profiles
            meta = profiles.read_meta(key, uid) or {}
        except Exception:
            meta = {}
    return provider_align.align_provider(live_dir=Path(live_dir), key=key, uid=uid, meta=meta)


# ---------------------------------------------------------------- 逐文件对齐

def _target_removed(config: dict | None, channel: str) -> bool | None:
    """本渠道的目标套餐是不是已经从客户端的供应商清单里消失：True / False / None（判不出来）。

    只有 missing 才算「没了」。enabled=false 是用户关掉的开关，切号本来就要打开它，不算不可用。
    判不出来（没有 config.json 的老现场）→ None：照老规矩写，不凭「没看到」拒绝切号。
    """
    if channel not in CHANNELS or not isinstance(config, dict):
        return None
    providers = config.get("provider")
    if not isinstance(providers, dict):
        return None
    kind = provider_align.kind_of_selected_key(_SELECTED_KEY[channel])
    from ..services import zcode_provider_check
    state = zcode_provider_check.availability_from_providers(providers, channel, kind)["state"]
    return state == zcode_provider_check.AVAIL_MISSING


def _align_setting(setting: dict, patch: dict, channel: str,
                   removed: bool | None = None, warnings: list[str] | None = None) -> list[str]:
    touched: list[str] = []
    for key, value in patch.items():
        if key in MERGE_KEYS and setting.get(key) != value:
            setting[key] = value
            touched.append(f"setting.json:{key}")
    if channel not in CHANNELS:
        return touched
    modes = setting.get("modelProviderFamilyModes")
    if not isinstance(modes, dict):
        modes = {}
    if modes.get(channel) != "oauth":
        modes[channel] = "oauth"
        touched.append(f"setting.json:modelProviderFamilyModes.{channel}")
    setting["modelProviderFamilyModes"] = modes
    selected = setting.get("modelProviderFamilySelectedKeys")
    if not isinstance(selected, dict):
        selected = {}
    # 已经是本渠道的选择（如账号自己选的 team / coding-plan 变体）就保留：只在跨渠道时才换成默认
    current = selected.get(channel)
    if not (isinstance(current, str) and current.startswith(f"coding-plan:builtin:{channel}-")):
        selected[channel] = _SELECTED_KEY[channel]
        touched.append(f"setting.json:modelProviderFamilySelectedKeys.{channel}")
    setting["modelProviderFamilySelectedKeys"] = selected
    if setting.get("providerFamilyDomain") != channel:
        setting["providerFamilyDomain"] = channel
        setting["providerFamilyDomainUpdatedAt"] = int(time.time() * 1000)
        touched.append("setting.json:providerFamilyDomain")
    touched.extend(_align_connection_selection(setting, channel, removed, warnings))
    return touched


def _align_connection_selection(setting: dict, channel: str, removed: bool | None = None,
                                warnings: list[str] | None = None) -> list[str]:
    """维护**权威键** providerFamilyConnectionSelections[channel].kind。

    客户端的 legacy 迁移把 modelProviderFamilySelectedKeys[family]（"coding-plan:builtin:<f>-…"）
    翻译成 providerFamilyConnectionSelections[family] = {kind: …}；迁移之后 legacy 键不再被消费。
    所以这里把 legacy 键里的同一件事写进权威键：**不能只写 legacy 键**（客户端早就不看了）。

    客户端还没建过这个键（全新安装 / 从没迁移过）时不凭空造：那时只有服务端对齐那一步有真凭据，
    由 provider_align 来写。
    """
    selections = setting.get("providerFamilyConnectionSelections")
    if not isinstance(selections, dict):
        return []
    selected = setting.get("modelProviderFamilySelectedKeys")
    if not isinstance(selected, dict):
        return []
    kind = provider_align.kind_of_selected_key(selected.get(channel))
    if not kind:
        return []
    touched: list[str] = []
    current = selections.get(channel)
    if not (isinstance(current, dict) and str(current.get("kind") or "") == kind):
        if removed:
            # 客户端已经不提供这个连接方式（Start Plan 被官方停用后就是这样）：权威键不往那儿写
            (warnings if warnings is not None else []).append(
                f"{channel} 家族的 {kind} 已不在客户端的供应商清单里：没有改"
                f" providerFamilyConnectionSelections.{channel}.kind")
            return touched
        selections[channel] = {"kind": kind}
        setting["providerFamilyConnectionSelections"] = selections
        touched.append(f"setting.json:providerFamilyConnectionSelections.{channel}.kind")
    if setting.get("providerFamilyDomainMigrated") is not True:
        setting["providerFamilyDomainMigrated"] = True
        touched.append("setting.json:providerFamilyDomainMigrated")
    return touched


def _align_providers(config: dict, channel: str, warnings: list[str] | None = None) -> list[str]:
    """按渠道开关客户端清单里**已有**的 provider 键；不新建清单里没有的键。

    Start Plan 被官方停用后 config.json 里不再有 builtin:<家族>-start-plan。凭空造一个 enabled=true 的键，
    等于把客户端指回一个它自己都列不出来的套餐（巡检那边判「不可用」，两边口径就岔开了）。
    """
    if channel not in CHANNELS:
        return []
    providers = config.get("provider")
    if not isinstance(providers, dict):
        providers = {}
    touched: list[str] = []
    for name in [key for pair in _PROVIDER_KEYS.values() for key in pair]:
        enabled = name in _PROVIDER_KEYS[channel]
        item = providers.get(name)
        if not isinstance(item, dict):
            if enabled and warnings is not None:
                warnings.append(f"config.json 里没有 {name}（客户端可能已不再提供这个连接方式）：不新建这个键")
            continue
        if item.get("enabled") is not enabled:
            item["enabled"] = enabled
            providers[name] = item
            touched.append(f"config.json:provider.{name}.enabled={str(enabled).lower()}")
    config["provider"] = providers
    return touched


def _align_selection(provider_config: dict, channel: str, warnings: list[str] | None = None,
                     removed: bool | None = None) -> list[str]:
    if channel not in CHANNELS:
        return []
    config = provider_config.get("config")
    if not isinstance(config, dict):
        config = {}
        provider_config["config"] = config
    current = config.get("defaultModelSelection")
    provider_id = str(current.get("providerId") or "") if isinstance(current, dict) else ""
    if provider_id.startswith(f"account:{channel}"):
        return []                                   # 快照里已经指向本渠道：保留它的模型选择
    target = dict(_DEFAULT_SELECTION[channel])
    if removed:
        (warnings if warnings is not None else []).append(
            f"目标套餐 {target['providerId']} 已不在客户端的供应商清单里：没有改默认模型"
            f"（保留 {provider_id or '（没有）'}）")
        return []
    config["defaultModelSelection"] = target
    return ["provider_config.json:config.defaultModelSelection"]


def _align_device_mid(telemetry: dict, uid: str) -> list[str]:
    mid = device_mid_for(uid)
    if telemetry.get("deviceMid") == mid:
        return []
    telemetry["deviceMid"] = mid
    return ["telemetry-state.json:deviceMid"]


def _missing_identity(creds: dict, channel: str) -> list[str]:
    if channel not in CHANNELS or not isinstance(creds, dict):
        return []
    return [key for key in IDENTITY_KEYS[channel] if key not in creds]


# ---------------------------------------------------------------- 读写

def _load(path: Path, warnings: list[str]) -> dict | None:
    """读一个 JSON 文件：不存在 → None（不告警）；存在但读不出 → 告警 + None（不写坏文件）。"""
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        warnings.append(f"{path.name} 读不出来（不是合法 JSON）：跳过对齐，客户端可能显示未登录")
        return None
    if not isinstance(data, dict):
        warnings.append(f"{path.name} 不是 JSON 对象：跳过对齐")
        return None
    return data


def _write_json(path: Path, data: dict, warnings: list[str]) -> bool:
    """先写临时文件再 replace：避免客户端/杀软读到半个文件。"""
    temp = path.with_name(path.name + ".acctl-tmp")
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        temp.replace(path)
        return True
    except OSError as e:
        warnings.append(f"{path.name} 写不进去（{type(e).__name__}）：这个键没对齐")
        try:
            temp.unlink()
        except OSError:
            pass
        return False
