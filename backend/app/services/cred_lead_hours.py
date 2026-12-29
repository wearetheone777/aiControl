"""凭据到期预警提前量（lead hours）：全局默认 + 按平台覆盖，**唯一一份阈值口径**。

背景（2026-12-29）：提前量原来写死在 `credential_watch.DEFAULT_THRESHOLD_HOURS`（72 小时），
只有环境变量 `AICTRL_CRED_EXPIRY_THRESHOLD_HOURS` 能改，而且对所有平台一刀切。实际需求差得很远：
Loomy 这种要人工收码的平台 48 小时都不够（要 7 天 = 168 小时），长期稳定的号提前 24 小时就够。
千问 #39 那次提前 42.6 / 18.6 小时各报过一回、都因为没通知渠道被 skipped——提前量再准也救不了没送达，
所以这里只解决「多早算临期」，不碰送达与去重。

优先级（高 → 低，见 resolve）：
  1. 平台覆盖 `cred_expiry_lead_overrides[platform]`
  2. 全局默认 `cred_expiry_lead_hours`
  3. 环境变量 `AICTRL_CRED_EXPIRY_THRESHOLD_HOURS`（改造前的唯一入口，保留兼容）
  4. 内置默认 72 小时（= 改造前的现值，因此「什么都不配」时行为逐字不变）

调用方（三处必须走这里，不得各写一份）：
  · `credential_watch.inspect_credentials`（状态机 expiring_soon）
  · `cred_alert_center.collect`（告警产生：经 inspect_credentials 拿到同一份判定）
  · 日报 `daily_digest` / 周报 `credential_weekly` / `doctor_report` 凭据块（同上）
改配置**不重启就生效**：每次判定都现读 settings 那一行（没有进程内缓存），见 `_setting`。
"""
from __future__ import annotations

import os
import re

DEFAULT_LEAD_HOURS = 72.0
MIN_LEAD_HOURS = 1.0
MAX_LEAD_HOURS = 720.0                 # 30 天：再长就等于「永远临期」，没有意义
LEAD_KEY = "cred_expiry_lead_hours"
OVERRIDES_KEY = "cred_expiry_lead_overrides"
ENV_KEY = "AICTRL_CRED_EXPIRY_THRESHOLD_HOURS"

#: 平台名只允许小写字母 / 数字 / _ . -（与 registry 的键同形；不改大小写去猜用户的意图）
_PLATFORM_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,40}$")

#: 来源码 → 中文说明（面板 / doctor / 汇报共用一套说法，避免「平台覆盖」被人读成「平台默认」）
SOURCE_LABELS = {
    "platform_override": "平台覆盖",
    "global_setting": "全局设置",
    "env": "环境变量",
    "default": "内置默认",
    "explicit": "调用方显式指定",
}


def normalize_hours(value, *, label: str = "提前量", low: float = MIN_LEAD_HOURS,
                    high: float = MAX_LEAD_HOURS) -> float:
    """把一个提前量校验成合法小时数；越界 / 非整数 / 类型不对一律 ValueError（文案点名是谁）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"{label} 必须是整数小时，要在 {int(low)}–{int(high)} 之间，收到 {value!r}")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} 必须是整数小时，要在 {int(low)}–{int(high)} 之间，收到 {value!r}") from None
    if number != int(number):
        raise ValueError(f"{label} 必须是整数小时，要在 {int(low)}–{int(high)} 之间，收到 {value!r}")
    if not low <= number <= high:
        raise ValueError(f"{label} 要在 {int(low)}–{int(high)} 小时之间，收到 {number:g}")
    return float(number)


def normalize_overrides(raw) -> dict[str, int]:
    """校验并归一平台覆盖表（platform → 小时数）。空值 = 没有覆盖。"""
    if raw is None or raw == "":
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{OVERRIDES_KEY} 必须是「平台 → 小时数」的对象，收到 {type(raw).__name__}")
    out: dict[str, int] = {}
    for key, value in raw.items():
        platform = str(key or "").strip()
        if not _PLATFORM_RE.match(platform):
            raise ValueError(f"{OVERRIDES_KEY} 里的平台名不合法：{key!r}（只允许小写字母、数字、_ . -）")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
            # 覆盖表来自面板 JSON：字符串 / 小数 / 布尔都不收（"168" 这种不替用户猜）
            raise ValueError(f"{OVERRIDES_KEY} 里 {platform} 的提前量必须是 "
                             f"{int(MIN_LEAD_HOURS)}–{int(MAX_LEAD_HOURS)} 之间的整数小时，收到 {value!r}")
        out[platform] = int(normalize_hours(value, label=f"{OVERRIDES_KEY} 里 {platform} 的提前量"))
    return out


def _setting(key: str):
    """现读设置（数据库那一行）——延迟导入 settings，避免与本模块的常量在各处互相拖成循环依赖。

    设置读不出来（早期启动、库还没建）不该让「判临期」整个挂掉：返回 None，调用方退回环境变量 / 默认值。
    """
    try:
        from . import settings
        return settings.get(key)
    except Exception:                        # noqa: BLE001 - 读不到设置不能拖垮凭据盘点
        return None


def global_default() -> tuple[float, str]:
    """全局生效的 (小时数, 来源)：设置 > 环境变量 > 内置 72 小时。"""
    raw = _setting(LEAD_KEY)
    if raw is not None and raw != "":
        try:
            return normalize_hours(raw, label=f"凭据到期预警提前量（{LEAD_KEY}）"), "global_setting"
        except ValueError:
            # 库里被写坏的值不顶替（不因为一条脏行把判定搞挂），回落环境变量 / 默认值
            pass
    env = os.environ.get(ENV_KEY)
    if env:
        try:
            return normalize_hours(env, label=f"环境变量 {ENV_KEY}"), "env"
        except ValueError:
            pass
    return DEFAULT_LEAD_HOURS, "default"


def global_hours() -> float:
    return global_default()[0]


def overrides() -> dict[str, int]:
    """当前生效的平台覆盖表；库里写坏了就当作没有覆盖（与 global_default 一样不顶替脏值）。"""
    try:
        return normalize_overrides(_setting(OVERRIDES_KEY))
    except ValueError:
        return {}


def resolve(platform: str | None = None) -> tuple[float, str]:
    """这个平台现在生效的 (小时数, 来源)。**平台覆盖 > 全局默认**，未配置的平台走全局默认。"""
    table = overrides()
    key = str(platform or "").strip()
    if key and key in table:
        return float(table[key]), "platform_override"
    return global_default()


def describe() -> dict:
    """可观测口径：面板设置页与 doctor 凭据块都读这一份（含哪个平台被覆盖、覆盖到多少）。"""
    hours, source = global_default()
    rows = []
    for platform, value in sorted(overrides().items()):
        name = platform
        try:
            from ..adapters import registry
            name = (registry.get_platform(platform) or {}).get("name") or platform
        except Exception:                    # noqa: BLE001 - 名称只是展示用
            pass
        rows.append({"platform": platform, "platform_name": name, "hours": float(value),
                     "source": "platform_override"})
    return {
        "default_hours": hours, "default_source": source,
        "default_source_label": SOURCE_LABELS.get(source, source),
        "overrides": rows,
        "min_hours": MIN_LEAD_HOURS, "max_hours": MAX_LEAD_HOURS,
        "text": _summary_text(hours, rows),
        "env_key": ENV_KEY, "settings_key": LEAD_KEY, "overrides_key": OVERRIDES_KEY,
    }


def _summary_text(hours: float, rows: list[dict]) -> str:
    """一句话说清现在按什么判定（doctor 与面板都直接用它，避免两处措辞各写一遍）。"""
    if not rows:
        return f"按 {hours:g} 小时阈值判定「即将到期」（无平台覆盖）"
    parts = "、".join(f"{row['platform_name']}（{row['platform']}）{row['hours']:g} 小时" for row in rows)
    return f"按 {hours:g} 小时阈值判定「即将到期」；平台覆盖：{parts}"
