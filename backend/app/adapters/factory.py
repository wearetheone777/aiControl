"""按平台构造适配器。

有真实实现的平台走对应适配器（HTTP 直连）。其余平台只有在凭据明确是演示数据时才用
MockAdapter 跑通链路；拿着真实凭据去签一个还没实装的平台，会如实返回"尚未实装"，
不再伪造签到成功。transport 只给测试注入用（httpx.MockTransport）。
"""
from __future__ import annotations

import json

from . import registry
from .base import AdapterResult, BaseAdapter
from .badazi import DumateAdapter
from .doubao import DoubaoAdapter
from .generic import GenericAdapter
from .lobsterai import LobsterAiAdapter
from .mock import MockAdapter
from .qoder import QoderAdapter
from .trae import TraeAdapter
from .workbuddy import WorkBuddyAdapter
from .zhipu import ZhipuAdapter
from .minimax import MiniMaxAdapter
from .codearts import CodeArtsAdapter
from .modelscope import ModelScopeAdapter
from .catpaw import CatPawAdapter
from .qwenwork import QwenWorkAdapter
from .officeace import OfficeAceAdapter
from .mirasim import MirasimAdapter
from .loomy import LoomyAdapter
from .zcode import ZCodeAdapter
from .session_quota import (LingxiAdapter, LongCatAdapter, MeooAdapter, MiMoAdapter, RiverAdapter,
                            TokenHarborAdapter, XiaoHuanXiongAdapter)

REAL_ADAPTERS: dict[str, type[BaseAdapter]] = {
    TraeAdapter.platform_key: TraeAdapter,
    WorkBuddyAdapter.platform_key: WorkBuddyAdapter,
    QoderAdapter.platform_key: QoderAdapter,
    DumateAdapter.platform_key: DumateAdapter,
    DoubaoAdapter.platform_key: DoubaoAdapter,
    LobsterAiAdapter.platform_key: LobsterAiAdapter,
    ZhipuAdapter.platform_key: ZhipuAdapter,
    MiniMaxAdapter.platform_key: MiniMaxAdapter,
    CodeArtsAdapter.platform_key: CodeArtsAdapter,
    ModelScopeAdapter.platform_key: ModelScopeAdapter,
    CatPawAdapter.platform_key: CatPawAdapter,
    QwenWorkAdapter.platform_key: QwenWorkAdapter,
    MirasimAdapter.platform_key: MirasimAdapter,
    LoomyAdapter.platform_key: LoomyAdapter,
    ZCodeAdapter.platform_key: ZCodeAdapter,
    MiMoAdapter.platform_key: MiMoAdapter,
    LongCatAdapter.platform_key: LongCatAdapter,
    MeooAdapter.platform_key: MeooAdapter,
    TokenHarborAdapter.platform_key: TokenHarborAdapter,
    RiverAdapter.platform_key: RiverAdapter,
    XiaoHuanXiongAdapter.platform_key: XiaoHuanXiongAdapter,
    LingxiAdapter.platform_key: LingxiAdapter,
    OfficeAceAdapter.platform_key: OfficeAceAdapter,
}


def custom_template(platform_key: str) -> dict | None:
    """面板里配的自定义平台的模板；内置平台返回 None。services 层依赖 adapters，这里延迟导入避免成环。"""
    if platform_key not in registry.custom_keys():
        return None
    from ..services import custom_service
    return custom_service.template_for(platform_key)

# MockAdapter 认的状态键；凭据里出现任何一个就是演示数据
_MOCK_KEYS = {"mock", "points", "signin_points", "fail", "no_session", "streak_days", "expire_in_days", "expire_points"}


class UnimplementedAdapter(BaseAdapter):
    """平台还没有真实实现：每个动作都如实返回"未实装"。"""

    channel = "tbd"
    verified = False
    capabilities = ()

    def __init__(self, platform_key: str = "", credential: str | None = None, dry_run: bool = False):
        super().__init__(credential, dry_run)
        self.platform_key = platform_key
        self.platform_name = registry.platform_name(platform_key)

    def _todo(self, action: str) -> AdapterResult:
        return AdapterResult(result="no_entry", code="unimplemented",
                             message=f"{self.platform_name} 的{action}尚未实装")

    def probe(self) -> AdapterResult:
        return self._todo("登录态检查")

    def checkin(self) -> AdapterResult:
        return self._todo("签到")


def is_mock_credential(credential: str | None, strict: bool = False) -> bool:
    """凭据是不是演示数据。已实装真实签到的平台必须显式写 "mock": true 才走演示，
    免得把真凭据误判成演示；其余平台凭据里出现任何一个演示键就算。"""
    if not credential or not credential.strip():
        return False
    try:
        data = json.loads(credential)
    except ValueError:
        return False
    if not isinstance(data, dict):
        return False
    return data.get("mock") is True if strict else bool(_MOCK_KEYS & data.keys())


def get_adapter(platform_key: str, credential: str | None = None, dry_run: bool = False,
                transport=None) -> BaseAdapter:
    template = custom_template(platform_key)
    known = platform_key in REAL_ADAPTERS or template is not None
    if is_mock_credential(credential, strict=known):
        return MockAdapter(platform_key=platform_key, credential=credential, dry_run=dry_run)
    adapter = REAL_ADAPTERS.get(platform_key)
    if adapter is not None:
        return adapter(credential=credential, dry_run=dry_run, transport=transport)
    if template is not None:
        return GenericAdapter(credential=credential, dry_run=dry_run, transport=transport, template=template,
                              platform_key=platform_key, platform_name=registry.platform_name(platform_key))
    return UnimplementedAdapter(platform_key=platform_key, credential=credential, dry_run=dry_run)
