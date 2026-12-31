"""平台注册表：已实现客户端直连的适配器。

前端平台卡片由 list_platforms() 驱动，仅展示已实现直连接入的平台。
未接入的平台不展示占位卡片。
"""

from __future__ import annotations

from .base import PlatformAdapter, PlatformMeta

# 展示顺序（未列出的按注册顺序追加）
_DISPLAY_ORDER = ("nuo", "nmy", "jdy", "jc", "yq")

_ADAPTERS: dict[str, type[PlatformAdapter]] = {}


def register(cls: type[PlatformAdapter]) -> type[PlatformAdapter]:
    """注册平台适配器（装饰器用法）。"""
    _ADAPTERS[cls.meta.id] = cls
    return cls


def get(platform_id: str) -> type[PlatformAdapter] | None:
    return _ADAPTERS.get(platform_id)


def create(platform_id: str) -> PlatformAdapter | None:
    cls = _ADAPTERS.get(platform_id)
    return cls() if cls else None


def list_platforms() -> list[dict]:
    order = {pid: i for i, pid in enumerate(_DISPLAY_ORDER)}
    metas = sorted(_ADAPTERS.values(), key=lambda c: order.get(c.meta.id, len(order)))
    return [c.meta.to_dict() for c in metas]


# 内置平台：诺诺云代账 / 精斗云 / 柠檬云 / 金财代账 / 亿企代账（导入即注册）
from .jc.adapter import JcAdapter  # noqa: E402
from .jdy.adapter import JdyAdapter  # noqa: E402
from .nmy.adapter import NmyAdapter  # noqa: E402
from .nuo.adapter import NuoAdapter  # noqa: E402
from .yq.adapter import YqAdapter  # noqa: E402

register(JdyAdapter)
register(JcAdapter)
register(NmyAdapter)
register(NuoAdapter)
register(YqAdapter)
