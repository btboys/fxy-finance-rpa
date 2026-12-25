"""金财代账来源平台：HTTP 客户端 + 滑块验证码求解 + 清洗映射 + 适配器。"""

from .adapter import JcAdapter
from .client import JcClient

__all__ = ["JcAdapter", "JcClient"]
