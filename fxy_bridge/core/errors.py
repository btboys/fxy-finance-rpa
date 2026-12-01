"""平台无关的错误体系。

BridgeError 携带上游错误码与原始报文，便于 HTTP 层透传给前端定位问题。
"""

from __future__ import annotations

from typing import Any


class BridgeError(RuntimeError):
    """桥接链路错误基类（上游接口错误 / 非 JSON 响应等）。"""

    def __init__(self, message: str, code: str | None = None, payload: Any = None):
        super().__init__(message)
        self.code = code
        self.payload = payload


class TwoFactorRequired(BridgeError):
    """来源平台账号开启了二次验证，纯 HTTP 密码登录无法继续。"""


class SessionError(BridgeError):
    """来源平台产品会话无效（未进入账套 / 会话过期）。"""


class NoCloudService(BridgeError):
    """当前企业未开通目标产品服务（如精斗云未开通云会计）。

    与 SessionError 区分：会话本身有效，换个企业即可恢复，不应提示用户重新登录。
    """