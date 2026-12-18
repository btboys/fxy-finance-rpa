"""来源平台适配器抽象。

设计原则：适配器负责「产出标准账套数据」，导入编排与平台无关：
    login -> list_accounts -> fetch_ledger -> build_payload -> FxyClient.push

新平台接入：实现 PlatformAdapter + 定义 PlatformMeta，在 registry.register 注册即可。
"""

from __future__ import annotations

from abc import ABC
from dataclasses import dataclass
from typing import Any, ClassVar

from ..core.model import ImportPayload


@dataclass(frozen=True)
class LoginField:
    """登录表单字段描述，前端据此渲染。"""

    name: str
    label: str
    type: str = "text"  # text | password

    def to_dict(self) -> dict:
        return {"name": self.name, "label": self.label, "type": self.type}


@dataclass(frozen=True)
class PlatformMeta:
    id: str
    name: str
    color: str = "#90A4AE"
    sub: str = ""
    supports: tuple[str, ...] = ()   # 能力标签：corp=多企业切换，qr=扫码登录，captcha=图形验证码
    login_fields: tuple[LoginField, ...] = ()

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "color": self.color,
            "sub": self.sub,
            "supports": list(self.supports),
            "loginFields": [f.to_dict() for f in self.login_fields],
        }


class PlatformAdapter(ABC):
    """一个实例对应一个来源平台登录会话。"""

    meta: ClassVar[PlatformMeta]

    def login(self, credentials: dict) -> dict:
        """账号凭据登录，返回 {"corp": ..., "services": ...}。"""
        raise NotImplementedError

    def captcha(self) -> dict:
        """图形验证码图片 {"image": data URI}。仅 supports 含 "captcha" 的平台需要实现。"""
        raise NotImplementedError

    def restore(self) -> dict | None:
        """用落盘会话恢复登录（免登录）；无法恢复返回 None。"""
        return None

    def me(self) -> dict:
        """当前登录信息 {"corp": ..., "services": ...}。"""
        raise NotImplementedError

    def logout(self) -> None:
        """登出上游会话（可选；本地会话清理由服务层负责）。"""

    def corps(self) -> dict:
        """多企业列表 {"current": <成员标识>, "items": [{corpId, corpName, userId, current, ...}]}。

        仅 meta.supports 含 "corp" 的平台需要实现。
        """
        raise NotImplementedError

    def switch_corp(self, user_id: Any) -> dict:
        """切换到指定企业，返回 {"corp": ..., "services": ...}。"""
        raise NotImplementedError

    def qr_login_start(self) -> dict:
        """生成扫码登录二维码 {"key", "image"(data URI)}。仅 supports 含 "qr" 的平台需要实现。"""
        raise NotImplementedError

    def qr_login_poll(self, key: str) -> dict:
        """轮询扫码状态 {"state": "waiting"|"ok"}；ok 时返回 {"state","corp","services"}。"""
        raise NotImplementedError

    def list_accounts(self) -> dict:
        """账套列表 {"total": N, "items": [{acctId, name, number, period, standard, ...}]}。

        当前企业没有记账服务时返回 items 为空并带 reason（如 NO_CLOUD_SERVICE），
        由前端引导切换企业，而不是抛会话错误。
        """
        raise NotImplementedError

    def fetch_ledger(self, acct_id: str) -> dict:
        """拉取指定账套的原始数据（科目/凭证/初始化参数等），平台内部形态。"""
        raise NotImplementedError

    def build_payload(self, ledger: dict, opts: dict) -> ImportPayload:
        """原始数据 -> 清洗后的标准导入载荷。opts：companyName/vatType/accountStandard/standardAuto。"""
        raise NotImplementedError

    # ---------- 透传调试（可选） ----------

    def raw_request(self, method: str, path: str, body: Any = None, params: dict | None = None) -> Any:
        raise NotImplementedError
