"""按平台构造适配器；未实装真实接口时统一回落到 MockAdapter（跑通链路）。"""
from __future__ import annotations
from .base import BaseAdapter
from .mock import MockAdapter
from . import registry


def get_adapter(platform_key: str, credential: str | None = None, dry_run: bool = False) -> BaseAdapter:
    # 真实适配器接入点：在此处按 platform_key 注册具体类。
    # 目前所有平台统一用 MockAdapter 演示完整链路，避免虚报真实接口支持。
    return MockAdapter(platform_key=platform_key, credential=credential, dry_run=dry_run)
