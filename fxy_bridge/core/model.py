"""导入载荷模型：来源平台清洗后的标准数据 -> 纷析云建账导入。

字段口径与 financial-v5 JdyImportMapper / SubjectJdyImportVo / VoucherJdyImportVo 一致，
服务端 /sync/jdy/push 只接收清洗后的数据直接建账导入。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ImportPayload:
    company_name: str
    subjects: list[dict] = field(default_factory=list)
    vouchers: list[dict] = field(default_factory=list)
    balances: list[dict] = field(default_factory=list)
    vat_type: str = "SMALL_SCALE"
    account_standard: str = "SMALL_BUSINESS"
    enable_date: str | None = None  # 来源账套启用日期（ISO），服务端据此建账套启用期间

    def to_push_body(self) -> dict:
        body = {
            "companyName": self.company_name,
            "vatType": self.vat_type,
            "accountStandard": self.account_standard,
            "subjects": self.subjects,
            "vouchers": self.vouchers,
            "balances": self.balances,
        }
        if self.enable_date:
            body["enableDate"] = self.enable_date
        return body