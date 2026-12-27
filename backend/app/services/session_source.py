"""凭据来源（会话来源）可插拔：local / external / import。

为什么（2026-12-27 WorkBuddy #33 / #67）：同一份登录态被 aiControl、wb2api、官方客户端多方消费，谁都可能去
续期，结果是后刷的那位被判重放、整条会话被吊销。来源类型回答的是「这份登录态这里能不能动」：

- local     本项目自己登录 / 续期的会话，以及一直由 aiControl 续期的凭据（默认）：可续期、可回写。
- external  只读借用外部会话——凭据里带 authFile（客户端 auth 目录）或 externalSession（wb2api 等）指针：
            只读，不续期、不回写。
- import    手动导入的快照（粘贴 / 备份还原），且这个平台只认 aiControl 自己登录的会话：只读。

只读来源在**类型层面**就没有 refresh / write_back：基类 SessionSource 与只读类都不定义它们，只有 LocalSource
定义；在只读来源上访问这两个名字，属性查找落空、ReadOnlySource.__getattr__ 直接抛 ReadOnlySourceError——
不是靠调用方写 if 判断。

不改表结构：类型放在凭据 JSON 的 session_source 字段；老凭据没有这个字段，按既有标记推断（见 source_kind）。
"""
from __future__ import annotations

from ..adapters.credentials import OWNER_AICONTROL, session_owner_markers, session_owner_of
from . import channel_service

LOCAL = "local"
EXTERNAL = "external"
IMPORT = "import"
KINDS = (LOCAL, EXTERNAL, IMPORT)
SOURCE_KEY = "session_source"
LABELS = {LOCAL: "本项目登录", EXTERNAL: "外部会话（只读）", IMPORT: "导入快照（只读）"}
# 只读来源上访问即抛异常的名字
_FORBIDDEN = ("refresh", "write_back")


class ReadOnlySourceError(PermissionError):
    """只读来源（external / import）不允许续期 / 回写。"""


class SessionSource:
    """一份凭据的来源。基类只声明能力，**不定义** refresh / write_back：能力与实现在子类上分开，
    这样「只读来源类上没有 refresh」才是事实，而不是一句约定。调用方问 can_refresh，不问「是哪个类」。"""

    kind = LOCAL
    can_refresh = True
    can_write_back = True


class LocalSource(SessionSource):
    """本项目自己登录 / 续期的会话：唯一定义 refresh / write_back 的类。"""

    kind = LOCAL

    def refresh(self, account_id: int) -> dict:
        """续期这个账号（credential_service.refresh_account 的返回形状）。"""
        from . import credential_service          # 延迟导入：credential_service 依赖本模块
        return credential_service._refresh_owned(account_id)

    def write_back(self, a, credential: dict) -> list[dict]:
        """把新令牌合回账号库（续期后的回写）。"""
        from . import checkin_service
        return checkin_service.save_credential(a, credential)


class ReadOnlySource(SessionSource):
    """只读来源的公共部分：类上根本不定义 refresh / write_back——实例上访问这两个名字时属性查找落空，
    __getattr__ 给出明确的异常。"""

    kind = IMPORT
    can_refresh = False
    can_write_back = False

    def __getattr__(self, name: str):
        if name in _FORBIDDEN:
            raise ReadOnlySourceError(f"{LABELS[type(self).kind]}的凭据不归 aiControl 续期 / 回写（来源 {type(self).kind}）")
        raise AttributeError(name)


class ExternalSource(ReadOnlySource):
    kind = EXTERNAL


class ImportSource(ReadOnlySource):
    kind = IMPORT


_CLASSES = {LOCAL: LocalSource, EXTERNAL: ExternalSource, IMPORT: ImportSource}


def source_kind(cred, platform: str | None = None) -> str:
    """这份凭据属于哪一类来源。没有显式写过的 session_source 时按既有标记推断：

    1. 带 authFile / externalSession 指针 → external（只读借用外部会话）。指针是硬证据，显式声明也盖不过它；
    2. 显式写过的 session_source（local / external / import）→ 照它；
    3. session_owner=aiControl（本项目登录 / 扫码拿到的）→ local；
    4. 其余（粘贴 / 备份还原 / 老凭据没写归属）看平台：只认 aiControl 自己会话的平台
       （channel_service.ORIGIN_WHITELIST_PLATFORMS，WorkBuddy）→ import（只读）；
       其它平台粘贴来的凭据一直由 aiControl 续期（F16）→ local（默认）。
    """
    if not isinstance(cred, dict):
        return LOCAL
    if session_owner_markers(cred):
        return EXTERNAL
    explicit = str(cred.get(SOURCE_KEY) or "").strip().lower()
    if explicit in KINDS:
        return explicit
    if session_owner_of(cred) == OWNER_AICONTROL:
        return LOCAL
    return IMPORT if str(platform or "").strip().lower() in channel_service.ORIGIN_WHITELIST_PLATFORMS else LOCAL


def for_account(a) -> SessionSource:
    """按账号当前存的凭据取来源对象。凭据解不开 / 没有凭据时按 local 处理（没有东西可续，能力判断另有入口）。"""
    from . import credential_service
    cred = None
    try:
        cred = credential_service._load(a)
    except Exception:
        cred = None
    return _CLASSES[source_kind(cred, a["platform"] if "platform" in a.keys() else None)]()


def can_refresh(a) -> bool:
    """来源类型允不允许 aiControl 续期这份凭据（只看来源，不看客户端此刻是否在用——那是另一层判断）。"""
    return for_account(a).can_refresh


def describe(a) -> dict:
    """给面板 / 接口看的来源说明（不含凭据内容）。"""
    source = for_account(a)
    return {"kind": source.kind, "label": LABELS[source.kind],
            "can_refresh": source.can_refresh, "can_write_back": source.can_write_back}
