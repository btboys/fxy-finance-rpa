"""来源平台适配器抽象。

设计原则：适配器负责「产出标准账套数据」，导入编排与平台无关：
    session 模式：login -> list_accounts -> fetch_ledger -> build_payload -> FxyClient.push
    file 模式（槽位）：parse_file -> build_payload -> FxyClient.push

新平台接入：实现 PlatformAdapter + 定义 PlatformMeta，在 registry.register 注册即可。
"""

from __future__ import annotations

from abc import ABC
from dataclasses import dataclass, field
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
    mode: str = "session"  # session（HTTP 登录拉取）| file（导出文件解析）
    available: bool = False
    color: str = "#90A4AE"
    sub: str = ""
    login_fields: tuple[LoginField, ...] = ()

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "mode": self.mode,
            "available": self.available,
            "color": self.color,
            "sub": self.sub,
            "loginFields": [f.to_dict() for f in self.login_fields],
        }


class PlatformAdapter(ABC):
    """一个实例对应一个来源平台登录会话（或一次文件解析上下文）。"""

    meta: ClassVar[PlatformMeta]

    # ---------- session 模式 ----------

    def login(self, credentials: dict) -> dict:
        """账号凭据登录，返回 {"corp": ..., "services": ...}。"""
        raise NotImplementedError

    def restore(self) -> dict | None:
        """用落盘会话恢复登录（免登录）；无法恢复返回 None。"""
        return None

    def me(self) -> dict:
        """当前登录信息 {"corp": ..., "services": ...}。"""
        raise NotImplementedError

    def logout(self) -> None:
        """登出上游会话（可选；本地会话清理由服务层负责）。"""

    def list_accounts(self) -> dict:
        """账套列表 {"total": N, "items": [{acctId, name, number, period, standard, ...}]}。"""
        raise NotImplementedError

    def fetch_ledger(self, acct_id: str) -> dict:
        """拉取指定账套的原始数据（科目/凭证/初始化参数等），平台内部形态。"""
        raise NotImplementedError

    def build_payload(self, ledger: dict, opts: dict) -> ImportPayload:
        """原始数据 -> 清洗后的标准导入载荷。opts：companyName/vatType/accountStandard/standardAuto。"""
        raise NotImplementedError

    # ---------- file 模式槽位（本期不实现） ----------

    def parse_file(self, path: str) -> dict:
        """解析导出文件（Excel/备份）为原始账套数据，形态与 fetch_ledger 一致。"""
        raise NotImplementedError

    # ---------- 可选浏览能力（工作台） ----------

    def basedata(self, acct_id: str | None) -> dict:
        raise NotImplementedError

    def vouchers(self, acct_id: str | None, from_period: str, to_period: str, page: int = 1) -> dict:
        raise NotImplementedError

    def assets(self, acct_id: str | None, period: str | None, page: int = 1) -> dict:
        raise NotImplementedError

    # ---------- 透传调试（可选） ----------

    def raw_request(self, method: str, path: str, body: Any = None, params: dict | None = None) -> Any:
        raise NotImplementedError