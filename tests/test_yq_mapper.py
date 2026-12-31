"""亿企代账清洗自检：科目/期初/凭证映射、辅助核算、数量/外币、期初兜底、登录密码编码。

运行：python3 -m unittest tests.test_yq_mapper -v
"""

import hashlib
import re
import unittest

from fxy_bridge.platforms.yq.client import _encode_password
from fxy_bridge.platforms.yq.mapper import (
    asset_type_key,
    attach_voucher_links,
    aux_categories,
    clean_asset_types,
    clean_assets,
    clean_balances,
    clean_cashier_accounts,
    clean_expenses,
    clean_invoices,
    clean_journals,
    clean_subjects,
    clean_vouchers,
    entry_aux_items,
    standard_from_system_name,
    subject_aux_flags,
    vat_type_from_tax_type,
    voucher_no,
)

SUBJECTS = [
    {"code": "1001", "name": "库存现金", "type": "ass", "direction": 1, "last": True},
    {"code": "1012", "name": "其他货币资金", "type": "ass", "direction": 1, "last": True,
     "useFcur": True, "fcurCode": "USD"},
    {"code": "1122", "name": "应收账款", "type": "ass", "direction": 1, "last": True,
     "assistantType": "c", "auxiliaryTypes": ["c"], "useAssistant": True},
    {"code": "1405", "name": "库存商品", "type": "ass", "direction": 1, "last": True,
     "assistantType": "i", "auxiliaryTypes": ["i"], "useAssistant": True,
     "logicalUseQuantity": True, "useQuantity": False},
    {"code": "2202", "name": "应付账款", "type": "lia", "direction": -1, "last": True,
     "assistantType": "s", "auxiliaryTypes": ["s"], "useAssistant": True},
    {"code": "3001", "name": "实收资本", "type": "equ", "direction": -1, "last": True},
    {"code": "5001", "name": "生产成本", "type": "cos", "direction": 1, "last": True},
    {"code": "6001", "name": "主营业务收入", "type": "pro", "direction": -1, "last": True,
     "assistantType": "e,p", "auxiliaryTypes": ["e", "p"]},
]


class PasswordEncodingTest(unittest.TestCase):
    def test_encode_password_format(self):
        for _ in range(20):
            encoded = _encode_password("Secret123")
            self.assertEqual(len(encoded), 64)
            self.assertEqual(encoded[:32], hashlib.md5(b"Secret123").hexdigest())
            self.assertTrue(re.fullmatch(r"[0-9a-f]{32}", encoded[32:]))
            strength = int(encoded[32] + encoded[-1])
            self.assertTrue(50 <= strength <= 99)


class SubjectTest(unittest.TestCase):
    def test_nonprofit_subject_types_map_to_target_categories(self):
        rows = clean_subjects([
            {"code": "3101", "name": "非限定性净资产", "type": "netAss", "direction": -1},
            {"code": "4101", "name": "捐赠收入", "type": "income", "direction": -1},
            {"code": "5101", "name": "业务活动成本", "type": "expense", "direction": 1},
        ])
        self.assertEqual([r["type"] for r in rows], ["净资产", "收入", "费用"])

    def test_clean_subjects_maps_type_direction_aux_quantity_currency(self):
        warnings = []
        rows = clean_subjects(SUBJECTS, warnings)
        by_code = {r["code"]: r for r in rows}
        self.assertEqual(warnings, [])
        self.assertEqual(by_code["1001"]["type"], "资产")
        self.assertEqual(by_code["1001"]["balanceDirection"], "借")
        self.assertEqual(by_code["2202"]["type"], "负债")
        self.assertEqual(by_code["2202"]["balanceDirection"], "贷")
        self.assertNotIn("auxiliaryAccounting", by_code["1001"])
        self.assertEqual(by_code["1122"]["auxiliaryAccounting"], "客户")
        self.assertEqual(by_code["2202"]["auxiliaryAccounting"], "供应商")
        # 员工 -> 职员，按声明顺序保留多个类别
        self.assertEqual(by_code["6001"]["auxiliaryAccounting"], "职员/项目")
        self.assertEqual(by_code["1012"]["currencyAccounting"], "USD")
        self.assertTrue(by_code["1405"]["quantityAccounting"])
        self.assertNotIn("quantityAccounting", by_code["1001"])

    def test_unknown_type_falls_back_with_warning(self):
        warnings = []
        rows = clean_subjects([{"code": "9999", "name": "未知", "type": "zzz", "direction": 1}], warnings)
        self.assertEqual(rows[0]["type"], "损益")
        self.assertTrue(warnings)

    def test_aux_categories_dedupe_and_unknown_codes(self):
        self.assertEqual(aux_categories({"auxiliaryTypes": ["c", "c", "i"]}), ["客户", "存货"])
        self.assertEqual(aux_categories({"assistantType": "e,p"}), ["职员", "项目"])


BALANCES = [
    {"code": "1001", "name": "库存现金", "last": True, "direction": 1,
     "openingBalance": {"direction": 1, "openingBalance": 10000.0, "debitTotal": 0.0,
                        "creditTotal": 0.0, "yearBeginDebit": 10000.0, "yearBeginCredit": 0.0}},
    {"code": "2202", "name": "应付账款", "last": True, "direction": -1,
     "openingBalance": {"direction": -1, "openingBalance": 10000.0, "debitTotal": 0.0,
                        "creditTotal": 0.0, "yearBeginDebit": 0.0, "yearBeginCredit": 10000.0}},
    {"code": "1122", "name": "应收账款", "last": True, "direction": 1,
     "openingBalance": {"direction": 1, "openingBalance": 5000.0, "debitTotal": 0.0,
                        "creditTotal": 0.0, "yearBeginDebit": 5000.0, "yearBeginCredit": 0.0}},
    {"code": "1405", "name": "库存商品", "last": True, "direction": 1,
     "openingBalance": {"direction": 1, "openingBalance": 100.0, "debitTotal": 0.0,
                        "creditTotal": 0.0, "yearBeginDebit": 100.0, "yearBeginCredit": 0.0}},
    {"code": "1002", "name": "银行存款", "last": True, "direction": 1, "openingBalance": None},
    {"code": "1221", "name": "其他应收款", "last": False, "direction": 1,
     "openingBalance": {"openingBalance": 999.0, "yearBeginDebit": 999.0}},
]

AUX_ROWS = [
    # 1122 辅助项为 0 -> 退回科目汇总行，避免丢总数
    {"accountTitleCode": "1122", "assistantType": "c", "openingBalance": 0.0,
     "debitTotal": 0.0, "creditTotal": 0.0, "yearBeginDebit": 0.0, "yearBeginCredit": 0.0},
    {"accountTitleCode": "1122", "assistantCode": "00001", "assistantName": "客户001",
     "assistantType": "c", "direction": 1, "openingBalance": 0.0, "debitTotal": 0.0,
     "creditTotal": 0.0, "yearBeginDebit": 0.0, "yearBeginCredit": 0.0},
    # 2202 辅助项有值 -> 输出维度行并跳过汇总行
    {"accountTitleCode": "2202", "assistantCode": "00001", "assistantName": "供应商001",
     "assistantType": "s", "direction": -1, "openingBalance": 10000.0, "debitTotal": 0.0,
     "creditTotal": 0.0, "yearBeginDebit": 0.0, "yearBeginCredit": 10000.0},
    # 1405 存货辅助期初来自 openingBalance/inventory
    {"accountTitleCode": "1405", "assistantCode": "00002", "assistantName": "存货001 规格01",
     "assistantType": "i", "direction": 1, "openingBalance": 100.0, "debitTotal": 0.0,
     "creditTotal": 0.0, "yearBeginDebit": 100.0, "yearBeginCredit": 0.0,
     "unit": "千克", "openingBalanceQuantity": 50.0, "debitTotalQuantity": 0.0,
     "creditTotalQuantity": 0.0},
]

FCUR_ROWS = [
    {"accountTitleCode": "1002", "direction": 1, "foreignCurrencyCode": "USD",
     "openingBalance": 700.0, "openingBalanceFcur": 100.0, "debitTotal": 0.0,
     "creditTotal": 0.0, "yearBeginDebit": 700.0, "yearBeginCredit": 0.0},
    {"accountTitleCode": "1002", "direction": 1, "foreignCurrencyCode": "EUR",
     "openingBalance": 0.0, "openingBalanceFcur": 0.0, "debitTotal": 0.0,
     "creditTotal": 0.0, "yearBeginDebit": 0.0, "yearBeginCredit": 0.0},
]


class BalanceTest(unittest.TestCase):
    def test_clean_balances_subject_aux_inventory_fcur(self):
        warnings = []
        rows = clean_balances(BALANCES, AUX_ROWS, FCUR_ROWS, warnings)
        by_code = {r["code"]: r for r in rows}
        self.assertEqual(warnings, [])
        # 非末级/空期初跳过
        self.assertEqual(set(by_code), {"1001", "2202_00001", "1122", "1405_00002", "1002"})
        self.assertEqual(by_code["1001"]["yearTotal"], 10000.0)
        self.assertEqual(by_code["2202_00001"]["balanceDirection"], "贷")
        self.assertEqual(by_code["2202_00001"]["yearTotal"], 10000.0)
        self.assertNotIn("2202", by_code)
        # 辅助项全零 -> 保留科目汇总行
        self.assertEqual(by_code["1122"]["beginBalance"], 5000.0)
        # 存货辅助 -> 维度行 + 数量
        inv = by_code["1405_00002"]
        self.assertEqual(inv["name"], "库存商品_存货001 规格01")
        self.assertEqual(inv["beginQuantity"], 50.0)
        self.assertNotIn("1405", by_code)
        # 外币 -> 单独行带 currency/originalCurrency
        fcur = by_code["1002"]
        self.assertEqual(fcur["currency"], "USD")
        self.assertEqual(fcur["originalCurrency"], 100.0)
        self.assertEqual(fcur["beginBalance"], 700.0)

    def test_multi_aux_subject_opening_warns_and_falls_back_to_summary(self):
        warnings = []
        rows = [
            {"code": "6001", "name": "主营业务收入", "last": True, "direction": -1,
             "auxiliaryTypes": ["e", "p"],
             "openingBalance": {"direction": -1, "openingBalance": 10.0, "yearBeginCredit": 10.0}},
        ]
        aux = [{"accountTitleCode": "6001", "assistantCode": "00001", "assistantName": "张三",
                "openingBalance": 10.0, "yearBeginCredit": 10.0}]
        out = clean_balances(rows, aux, [], warnings)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["code"], "6001")
        self.assertEqual(out[0]["beginBalance"], 10.0)
        self.assertTrue(any("多辅助" in w for w in warnings))


DOCS = [
    {"type": "记", "number": "001", "journalDate": "2025-12-31", "makerName": "张三",
     "checkerName": "", "entryDtoList": [
         {"accountTitleCode": "1001", "fullName": "库存现金", "summary": "提现",
          "debitAmount": 1000.0, "creditAmount": 0.0},
         {"accountTitleCode": "1002", "fullName": "银行存款", "summary": "提现",
          "debitAmount": 0.0, "creditAmount": 1000.0},
     ]},
    {"type": "记", "number": "003", "journalDate": "2025-12-31", "makerName": "张三",
     "checkerName": "李四", "entryDtoList": [
         {"accountTitleCode": "1405", "fullName": "库存商品", "summary": "带数量",
          "debitAmount": 100.0, "creditAmount": 0.0, "debitAmountQ": 50.0, "creditAmountQ": 0.0,
          "unitPrice": 2.0, "assistantType": "i", "assistantCode": "00002",
          "assistantName": "存货001 规格01", "useQuantity": False},
         {"accountTitleCode": "1002", "fullName": "银行存款", "summary": "带数量",
          "debitAmount": 0.0, "creditAmount": 100.0},
     ]},
    {"type": "记", "number": "004", "journalDate": "2025-12-31", "makerName": "张三",
     "checkerName": "", "entryDtoList": [
         {"accountTitleCode": "1122", "fullName": "应收账款", "summary": "带辅助",
          "debitAmount": 0.0, "creditAmount": 5000.0, "assistantType": "c",
          "assistantCode": "00001", "assistantName": "客户001"},
     ]},
    {"type": "记", "number": "002", "journalDate": "2025-12-31", "makerName": "张三",
     "checkerName": "", "entryDtoList": [
         {"accountTitleCode": "1012", "fullName": "其他货币资金", "summary": "带外币",
          "debitAmount": 698.85, "creditAmount": 0.0, "debitAmountF": 100.0,
          "creditAmountF": 0.0, "exchangeRate": 6.9885, "fcurCode": "USD", "useFcur": True},
     ]},
]


class VoucherTest(unittest.TestCase):
    def test_voucher_no_strips_leading_zero(self):
        self.assertEqual(voucher_no({"type": "记", "number": "001"}), "记-1")
        self.assertEqual(voucher_no({"type": "收", "number": "010"}), "收-10")
        self.assertEqual(voucher_no({"number": "0006"}), "记-6")

    def test_clean_vouchers_aux_quantity_fcur(self):
        warnings = []
        flags = {code: f["aux"] for code, f in subject_aux_flags(SUBJECTS).items() if f.get("aux")}
        rows = clean_vouchers(DOCS, flags, warnings)
        self.assertEqual(warnings, [])
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[0]["凭证字号"], "记-1")
        self.assertEqual(rows[0]["科目"], "1001 库存现金")
        self.assertEqual(rows[0]["借方金额"], 1000.0)
        self.assertEqual(rows[1]["贷方金额"], 1000.0)
        qty = next(r for r in rows if r["凭证字号"] == "记-3" and "1405" in r["科目"])
        self.assertEqual(qty["科目"], "1405_00002 库存商品_存货001 规格01")
        self.assertEqual(qty["数量"], 50.0)
        self.assertEqual(qty["单价"], 2.0)
        self.assertEqual(qty["审核人"], "李四")
        aux = next(r for r in rows if r["凭证字号"] == "记-4")
        self.assertEqual(aux["科目"], "1122_00001 应收账款_客户001")
        self.assertEqual(aux["贷方金额"], 5000.0)
        fcur = next(r for r in rows if r["凭证字号"] == "记-2")
        self.assertEqual(fcur["外币代码"], "USD")
        self.assertEqual(fcur["币别"], "USD")
        self.assertEqual(fcur["汇率"], 6.9885)
        self.assertEqual(fcur["原币金额"], 100.0)
        self.assertNotIn("数量", fcur)

    def test_missing_aux_dimension_warns(self):
        warnings = []
        flags = {"1122": ["客户"]}
        rows = clean_vouchers([{"type": "记", "number": "1", "journalDate": "2025-12-31",
                                "entryDtoList": [{"accountTitleCode": "1122", "fullName": "应收账款",
                                                  "summary": "x", "debitAmount": 1.0}]}], flags, warnings)
        self.assertEqual(rows[0]["科目"], "1122 应收账款")
        self.assertTrue(any("缺少辅助核算" in w for w in warnings))

    def test_multi_aux_items_sorted_by_subject_order(self):
        entry = {"auxiliaryItemDTOS": [
            {"auxiliaryType": "p", "code": "P1", "name": "项目一"},
            {"auxiliaryType": "e", "code": "E1", "name": "张三"},
        ]}
        items = entry_aux_items(entry, ["职员", "项目"])
        self.assertEqual([c for _, c, _ in items], ["E1", "P1"])


class EnumTest(unittest.TestCase):
    def test_standard_and_vat(self):
        self.assertEqual(standard_from_system_name("小企业会计准则"), "SMALL_BUSINESS")
        self.assertEqual(standard_from_system_name("企业会计准则"), "BUSINESS")
        self.assertEqual(standard_from_system_name("政府会计制度"), "GOVERNMENT")
        self.assertEqual(vat_type_from_tax_type("1"), "COMMONLY")
        self.assertEqual(vat_type_from_tax_type("2"), "SMALL_SCALE")
        self.assertIsNone(vat_type_from_tax_type(""))



class InvoiceModuleTest(unittest.TestCase):
    def test_output_and_input_invoice_mapping(self):
        rows = [
            {"_direction": "OUT", "invoiceId": 1, "invoiceClass": "31", "invoiceCode": "--",
             "invoiceNumber": "123431", "bizDate": "2025-12-31", "buyerName": "测试购方",
             "buyerTaxpayerCode": "", "cargoPrice": 100.0, "taxPrice": 13.0, "totalPrice": 113.0,
             "invoiceStatus": "0", "invalid": False, "exitInvoice": "0", "remark": "备注",
             "_items": [{"cargoName": "测试商品", "spec": "", "unit": "个", "amount": 100.0,
                         "price": 100.0, "taxRate": 0.13, "taxPrice": 13.0, "totalPrice": 113.0}]},
            {"_direction": "IN", "invoiceId": 2, "invoiceClass": "8", "invoiceCode": "033002400111",
             "invoiceNumber": "12345678", "bizDate": "2025-12-31", "suplierName": "测试供应商",
             "suplierTax": "91330109MA2CF5FY06", "cargoPrice": 113.0, "taxPrice": 0.0,
             "totalPrice": 113.0, "invoiceStatus": "0",
             "_items": [{"cargoName": "缺失货物明细", "amount": None, "taxPrice": 0.0}]},
            {"_direction": "OUT", "invoiceNumber": "", "bizDate": "2025-12-31"},
        ]
        out = clean_invoices(rows)
        self.assertEqual(len(out), 2)
        sold = out[0]
        self.assertEqual(sold["type"], "OUT")
        self.assertEqual(sold["feature"], 1)
        self.assertEqual(sold["state"], "正常")
        self.assertEqual(sold["newCategory"], "数电票（增值税专用发票）")
        self.assertNotIn("invoiceCode", sold)  # "--" 视为无代码
        self.assertEqual(sold["taxAmountExcluded"], 100.0)
        self.assertEqual(sold["taxAmount"], 13.0)
        self.assertEqual(sold["amount"], 113.0)
        item = sold["items"][0]
        self.assertEqual(item["goodsName"], "测试商品")
        self.assertEqual(item["taxRate"], 13.0)  # 0.13 -> 13%
        self.assertEqual(item["quantity"], 1.0)  # 100/100
        bought = out[1]
        self.assertEqual(bought["type"], "IN")
        self.assertEqual(bought["feature"], 2)
        self.assertEqual(bought["invoiceCode"], "033002400111")
        self.assertEqual(bought["newCategory"], "增值税电子普通发票")
        self.assertEqual(bought["customerName"], "测试供应商")
        self.assertEqual(bought["creditCode"], "91330109MA2CF5FY06")

    def test_decimal_money_calculation_no_float_drift(self):
        out = clean_invoices([{"_direction": "OUT", "invoiceClass": "31", "invoiceNumber": "D1",
                               "bizDate": "2025-12-31", "cargoPrice": 200.1, "taxPrice": 20.2}])
        self.assertEqual(out[0]["amount"], 220.3)
        exp = clean_expenses([{"documentCode": "B1", "businessDate": "2025-12-31",
                               "totalAmount": 200.1, "totalTaxAmount": 20.2, "detailList": []}])
        self.assertEqual(exp[0]["amountIncludingTax"], 220.3)

    def test_invoice_state_invalid_maps_to_void(self):
        out = clean_invoices([{"_direction": "OUT", "invoiceClass": "32", "invoiceNumber": "N1",
                               "bizDate": "2025-12-31", "invalid": True}])
        self.assertEqual(out[0]["state"], "作废")


class ExpenseModuleTest(unittest.TestCase):
    def test_clean_expenses_maps_fields_and_project_name(self):
        rows = [{
            "documentCode": "BX-20251231-1", "businessDate": "2025-12-31", "period": "202512",
            "accountDocumentNumber": None, "summary": "测试费用单据",
            "beneficiaryTypeId": "53203047", "beneficiary": "测试供应商有限公司",
            "totalAmount": 200.0, "totalTaxAmount": 20.0, "totalPriceAndTax": 220.0,
            "detailList": [{"rowNum": 1, "expensesProjectId": "352217503",
                            "description": "购买办公用品", "amount": 200.0, "taxAmount": 20.0}],
            "_projectNames": {"352217503": "办公费"},
            "_settlementNames": {"53203047": "银行转账"},
        }]
        warnings = []
        out = clean_expenses(rows, warnings)
        self.assertEqual(warnings, [])
        self.assertEqual(len(out), 1)
        vo = out[0]
        self.assertEqual(vo["billNumber"], "BX-20251231-1")
        self.assertEqual(vo["billDate"], "2025-12-31")
        self.assertEqual(vo["reason"], "测试费用单据")
        self.assertEqual(vo["expenseTypeName"], "办公费")
        self.assertEqual(vo["expenseSettlementName"], "银行转账")
        self.assertEqual(vo["amountIncludingTax"], 220.0)
        self.assertEqual(vo["deductibleTax"], 20.0)
        self.assertIn("购买办公用品", vo["note"])

    def test_clean_expenses_skips_bad_rows(self):
        warnings = []
        out = clean_expenses([{"documentCode": "", "businessDate": "2025-12-31"},
                              {"documentCode": "B1", "businessDate": "2025-12-31", "totalPriceAndTax": 0}], warnings)
        self.assertEqual(out, [])
        self.assertTrue(warnings)


class CashierModuleTest(unittest.TestCase):
    def test_accounts_collision_remap_and_opening(self):
        rows = [
            {"_type_code": "b", "code": "001", "name": "招商银行", "account": "123", "currency": "人民币",
             "titleCode": "1002"},
            {"_type_code": "b", "code": "006", "name": "宁波银行", "account": "456", "currency": "美元",
             "titleCode": "1002"},
            {"_type_code": "c", "code": "001", "name": "现金", "currency": "人民币", "titleCode": "1001"},
        ]
        opening = {("b", "001"): 100.0, ("b", "006"): 200.0}
        out = clean_cashier_accounts(rows, opening)
        self.assertEqual(out[0]["code"], "001-1")
        self.assertEqual(out[0]["beginBalance"], 100.0)
        self.assertEqual(out[0]["type"], "银行存款")
        self.assertEqual(out[1]["code"], "006")
        self.assertEqual(out[1]["currency"], "USD")
        self.assertEqual(out[1]["beginBalance"], 200.0)
        self.assertEqual(out[2]["code"], "001-1")
        self.assertEqual(out[2]["type"], "现金")
        self.assertEqual(out[2]["currency"], "CNY")

    def test_journal_mapping(self):
        accounts = [{"id": 10, "code": "001", "_type_code": "b"}]
        rows = [{"accountId": 10, "tradeDate": "2026-03-07", "summary": "收单入账",
                 "incomeAmount": 3092.8, "expenseAmount": 0, "number": "22603073100000510785",
                 "remark": "备注", "oppositeTitleCode": "1002", "oppositeAccountName": "某公司",
                 "documentPeriod": "202603", "documentViewNumber": "记-1"}]
        out = clean_journals(rows, accounts)
        self.assertEqual(len(out), 1)
        vo = out[0]
        self.assertEqual(vo["accountCode"], "001-1")
        self.assertEqual(vo["accountType"], "银行存款")
        self.assertEqual(vo["billDate"], "2026-03-07")
        self.assertEqual(vo["debit"], 3092.8)
        self.assertNotIn("credit", vo)
        self.assertEqual(vo["bankSerialNumber"], "22603073100000510785")
        self.assertEqual(vo["oppositeSubjectCode"], "1002")
        self.assertEqual(vo["oppositeAccountName"], "某公司")
        self.assertEqual(vo["voucherPeriod"], "202603")
        self.assertEqual(vo["voucherNo"], "记-1")


class AssetModuleTest(unittest.TestCase):
    CATEGORIES = [
        {"_typeCode": "01", "code": "99", "name": "其他固定资产", "usageMonth": 36},
        {"_typeCode": "02", "code": "01", "name": "专利权", "usageMonth": 120},
    ]
    CARD = {
        "typeCode": "01", "categoryCode": "99", "categoryName": "其他固定资产",
        "number": "TST001", "name": "测试设备", "specification": "规格A", "remark": "迁移",
        "activatePeriod": "202512", "status": "0", "departmentId": 1,
        "originalValue": 12000.0, "quantity": 1.0, "expectUsageMonth": 36, "remainRate": 5.0,
        "beginningAccumulatedDepreciationSum": 0.0, "originDepreciationAmount": 316.67,
        "assetsTitleCodeWithFullName": "1601 固定资产",
        "accumulatedDepreciationTitleCodeWithFullName": "1602 累计折旧",
        "provisionLastTitleCodeWithFullName": "5602 管理费用",
        "taxesTitleCodeWithFullName": "22210101 应交税费-进项税额",
        "depreciateMethod": "1", "changeRuleId": 202222054,
    }
    DEPTS = [{"id": 1, "code": "00001", "name": "综合行政部"}]
    RULES = [{"strId": "202222054", "detailName": "购进"}]

    def test_clean_asset_types_and_unique_codes(self):
        out = clean_asset_types(self.CATEGORIES)
        self.assertEqual([x["code"] for x in out], ["99", "02_01"])
        self.assertEqual(out[0]["name"], "其他固定资产")
        self.assertEqual(out[0]["useMonth"], 36)
        self.assertEqual(asset_type_key("01", "99"), "99")

    def test_clean_assets_maps_fields_and_accumulated(self):
        from copy import deepcopy
        card = deepcopy(self.CARD)
        card["beginningAccumulatedDepreciationSum"] = 633.34
        card["originDepreciationAmount"] = 316.67
        warnings = []
        out = clean_assets([card], self.CATEGORIES, self.DEPTS, self.RULES, "202512", warnings)
        self.assertEqual(warnings, [])
        self.assertEqual(len(out), 1)
        vo = out[0]
        self.assertEqual(vo["code"], "TST001")
        self.assertEqual(vo["assetsType"], "99")
        self.assertEqual(vo["startDate"], "2025-12-01")
        self.assertEqual(vo["entryDate"], "2025-12-01")
        self.assertEqual(vo["addTypeVal"], "购入")
        self.assertEqual(vo["depreciationMethod"], "平均年限法")
        self.assertEqual(vo["assetsSubjectCode"], "1601")
        self.assertEqual(vo["totalDepreciationSubjectCode"], "1602")
        self.assertEqual(vo["depreciationExpenseSubjectCode"], "5602")
        self.assertEqual(vo["taxSubjectCode"], "22210101")
        self.assertEqual(vo["deptCode"], "00001")
        self.assertEqual(vo["dept"], "综合行政部")
        self.assertEqual(vo["useMonth"], 2)
        self.assertEqual(vo["expectUseMonth"], 36)
        self.assertEqual(vo["totalDepreciation"], 633.34)
        self.assertEqual(vo["residualRate"], 5.0)
        self.assertFalse(vo["isPeriod"])
        self.assertEqual(vo["statusVal"], "正常")

    def test_clean_assets_missing_dept_falls_back_to_default_department(self):
        warnings = []
        out = clean_assets([self.CARD], self.CATEGORIES, [], self.RULES, "202512", warnings)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["deptCode"], "00001")
        self.assertEqual(out[0]["dept"], "未分配部门")
        self.assertTrue(any("归入默认部门" in w for w in warnings))


class VoucherBacklinkTest(unittest.TestCase):
    DOCS = [
        {"id": 101, "accountPeriod": "202512", "type": "记", "number": "004"},
        {"id": 102, "accountPeriod": "202601", "type": "记", "number": "001"},
    ]

    def test_invoice_links_by_document_id_and_code(self):
        rows = [
            {"_direction": "OUT", "invoiceClass": "31", "invoiceNumber": "A1",
             "bizDate": "2025-12-31", "documentId": 101},
            {"_direction": "IN", "invoiceClass": "8", "invoiceNumber": "A2",
             "bizDate": "2025-12-31", "documentCode": "202512 记-4"},
            {"_direction": "OUT", "invoiceClass": "32", "invoiceNumber": "A3",
             "bizDate": "2025-12-31", "documentCode": "记-4"},
        ]
        attach_voucher_links(rows, self.DOCS)
        out = clean_invoices(rows)
        self.assertEqual((out[0]["voucherPeriod"], out[0]["voucherNo"]), ("202512", "记-4"))
        self.assertEqual((out[1]["voucherPeriod"], out[1]["voucherNo"]), ("202512", "记-4"))
        # 仅凭证号不含期间且源只有一个该字号时为唯一期间
        self.assertEqual((out[2]["voucherPeriod"], out[2]["voucherNo"]), ("202512", "记-4"))

    def test_journal_links_by_document_id_or_period_number(self):
        rows = [
            {"accountId": 1, "_accountType": "b", "accountCode": "006",
             "tradeDate": "2026-01-31", "summary": "收入", "incomeAmount": 100.0,
             "documentId": 102},
            {"accountId": 1, "_accountType": "b", "accountCode": "006",
             "tradeDate": "2025-12-31", "summary": "支出", "expenseAmount": 50.0,
             "documentPeriod": "202512", "documentViewNumber": "记-4"},
        ]
        attach_voucher_links(rows, self.DOCS)
        out = clean_journals(rows, [])
        self.assertEqual((out[0]["voucherPeriod"], out[0]["voucherNo"]), ("202601", "记-1"))
        self.assertEqual((out[1]["voucherPeriod"], out[1]["voucherNo"]), ("202512", "记-4"))

    def test_expense_links_by_account_document_number(self):
        rows = [{"documentCode": "BX-1", "businessDate": "2025-12-31", "period": "202512",
                 "accountDocumentNumber": "记-4", "totalPriceAndTax": 100.0,
                 "totalTaxAmount": 10.0, "detailList": []}]
        attach_voucher_links(rows, self.DOCS, use_document_code=False)
        out = clean_expenses(rows, [])
        self.assertEqual((out[0]["voucherPeriod"], out[0]["voucherNo"]), ("202512", "记-4"))


if __name__ == "__main__":
    unittest.main()
