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
    invoices: list[dict] = field(default_factory=list)          # 发票模块（可选）
    expenses: list[dict] = field(default_factory=list)          # 费用单据模块（可选，来源「费用小票」）
    cashier_accounts: list[dict] = field(default_factory=list)  # 出纳账户（可选，日记账依赖）
    journals: list[dict] = field(default_factory=list)          # 日记账流水（可选）
    asset_types: list[dict] = field(default_factory=list)       # 资产类别（可选）
    assets: list[dict] = field(default_factory=list)            # 固定资产卡片（可选）
    # ---- 以下为客户端导入结果信息，不随 to_push_body 推送服务端 ----
    warnings: list[str] = field(default_factory=list)           # 清洗告警（如政府会计跳过整张预算凭证）
    notice: str | None = None                                   # 业务提示（如政府会计仅迁移财务会计）
    skipped_voucher_nos: list[str] = field(default_factory=list)  # 整张跳过的凭证字号（全部为预算分录）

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
        if self.invoices:
            body["invoices"] = self.invoices
        if self.expenses:
            body["expenses"] = self.expenses
        if self.cashier_accounts:
            body["cashierAccounts"] = self.cashier_accounts
        if self.journals:
            body["journals"] = self.journals
        if self.asset_types:
            body["assetTypes"] = self.asset_types
        if self.assets:
            body["assets"] = self.assets
        return body
