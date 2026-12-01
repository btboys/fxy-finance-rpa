"""平台注册表：已实现适配器 + 已规划平台占位。

前端平台卡片由 list_platforms() 驱动；available=False 的平台仅展示占位
（引导用户到纷析云网页端文件导入），不参与登录/导入路由。
"""

from __future__ import annotations

from .base import PlatformAdapter, PlatformMeta

# 已规划、尚未实现客户端直连的平台（占位卡片）
_PLANNED: tuple[PlatformMeta, ...] = (
    PlatformMeta(id="hkj", name="用友好会计", mode="file", color="#29B6F6"),
    PlatformMeta(id="zwy", name="金蝶账无忧", mode="file", color="#7E57C2"),
    PlatformMeta(id="gen", name="通用导入", mode="file", color="#90A4AE"),
)

_DISPLAY_ORDER = ("nmy", "hkj", "jdy", "zwy", "gen")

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
    metas: dict[str, PlatformMeta] = {m.id: m for m in _PLANNED}
    for pid, cls in _ADAPTERS.items():
        metas[pid] = cls.meta
    order = {pid: i for i, pid in enumerate(_DISPLAY_ORDER)}
    return [m.to_dict() for m in sorted(metas.values(), key=lambda m: order.get(m.id, len(order)))]


# 内置平台：精斗云 / 柠檬云（导入即注册）
from .jdy.adapter import JdyAdapter  # noqa: E402
from .nmy.adapter import NmyAdapter  # noqa: E402

register(JdyAdapter)
register(NmyAdapter)