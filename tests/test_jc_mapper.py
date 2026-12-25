"""金财代账清洗自检：科目/期初/凭证映射、辅助核算维度、政府会计预算剔除、外币键名。

运行：python3 -m unittest tests.test_jc_mapper -v
"""

import unittest

from fxy_bridge.platforms.jc.mapper import (
    aux_categories,
    budget_codes,
    clean_balances,
    clean_subjects,
    clean_vouchers,
    entry_code,
    needs_detail,
    standard_from_accounting_name,
    standard_from_report_name,
    subject_aux_flags,
    vat_type_from_enum,
    voucher_no,
)

TYPE_NAMES = {"5000010001": "资产", "5000010002": "负债", "5000010006": "损益", "5000010010": "预算收入"}

SUBJECTS = [
    {"code": "1001", "name": "库存现金", "accountTypeId": 5000010001, "balanceDirection": 0,
     "isEndNode": True, "isEnable": True},
    {"code": "1002001", "name": "招商银行", "accountTypeId": 5000010001, "balanceDirection": 0,
     "isEndNode": True, "isEnable": True, "isCalcQuantity": True, "unitName": "PCS"},
    {"code": "100202", "name": "美元户", "accountTypeId": 5000010001, "balanceDirection": 0,
     "isEndNode": True, "isEnable": True, "isCalcMulti": True, "currencyCode": "USD",
     "isBaseCurrency": False},
    {"code": "2202", "name": "应付账款", "accountTypeId": 5000010002, "balanceDirection": 1,
     "isEndNode": True, "isEnable": True, "isCalcCustomer": True},
    {"code": "8001", "name": "预算收入", "accountTypeId": 5000010010, "balanceDirection": 1,
     "isEndNode": True, "isEnable": True},
]

DOC = {
    "docId": 1, "docType": "记", "docCode": "00006", "voucherDate": "2019-01-31",
    "creator": "刘会计", "auditor": "", "docTypeAndCode": "记-00006",
    "entrys": [
        {"summary": "提现", "accountCodeName": "1001 库存现金", "amountDr": 100.0},
        {"summary": "提现", "accountCodeName": "1002001 银行存款-招商银行", "amountCr": 100.0},
    ],
}


class SubjectTest(unittest.TestCase):
    def test_clean_subjects_maps_type_direction_aux_unit_currency(self):
        rows = clean_subjects(SUBJECTS, TYPE_NAMES)
        by_code = {r["code"]: r for r in rows}
        self.assertEqual(by_code["1001"]["type"], "资产")
        self.assertEqual(by_code["1001"]["balanceDirection"], "借")
        self.assertEqual(by_code["2202"]["balanceDirection"], "贷")
        self.assertEqual(by_code["2202"]["auxiliaryAccounting"], "客户")
        # 数量科目：开关 + 单位两个字段
        self.assertTrue(by_code["1002001"]["quantityAccounting"])
        self.assertEqual(by_code["1002001"]["unit"], "PCS")
        # 外币科目：必须声明币别，否则服务端建不上外币分录
        self.assertEqual(by_code["100202"]["currencyAccounting"], "USD")
        self.assertNotIn("8001", by_code)   # 预算会计科目不迁移
        self.assertNotIn("currencyAccounting", by_code["1001"])   # 本地币不声明

    def test_budget_codes_and_flags(self):
        self.assertEqual(budget_codes(SUBJECTS, TYPE_NAMES), {"8001"})
        flags = subject_aux_flags(SUBJECTS)
        self.assertTrue(flags["1002001"]["quantity"])
        self.assertTrue(flags["2202"]["aux"])
        # 数量/外币/辅助核算三种维度都要从明细接口取
        self.assertTrue(needs_detail({"accountCodeName": "2202 应付账款"}, flags))
        self.assertTrue(needs_detail({"accountCodeName": "1002001 银行存款-招商银行"}, flags))
        self.assertFalse(needs_detail({"accountCodeName": "1001 库存现金"}, flags))
        self.assertEqual(entry_code({"accountCodeName": "5602002 管理费用-基本社会保险费"}), "5602002")
        self.assertEqual(aux_categories({"isCalcCustomer": True, "isCalcInventory": True}), ["客户", "存货"])


class BalanceTest(unittest.TestCase):
    def test_leaf_only_and_budget_skipped(self):
        rows = [
            {"accountCode": "1001", "accountName": "库存现金", "directionName": "借", "isEndNode": True,
             "beginAmount": 100.0, "yearBeginAmount": 100.0, "amountDr": 0.0, "amountCr": 0.0},
            {"accountCode": "1002", "accountName": "银行存款", "directionName": "借", "isEndNode": False,
             "beginAmount": 500.0},
            {"accountCode": "8001", "accountName": "预算收入", "directionName": "贷", "isEndNode": True,
             "beginAmount": 70.0},
        ]
        out = clean_balances(rows, {"8001"})
        self.assertEqual([r["code"] for r in out], ["1001"])
        self.assertEqual(out[0]["beginBalance"], 100.0)

    def test_aux_detail_rows_become_code_aux_and_skip_aggregate(self):
        rows = [
            # 科目汇总行（有辅助维度行时必须跳过，否则服务端按行插入会重复计）
            {"accountCode": "1122", "accountName": "应收账款", "directionName": "借", "isEndNode": True,
             "beginAmount": 300.0, "yearBeginAmount": 300.0},
            {"accountCode": "1122", "accountName": "应收账款", "directionName": "借", "isEndNode": True,
             "isDetailData": True, "beginAmount": 100.0, "customerCode": "001", "customerName": "甲公司"},
            {"accountCode": "1122", "accountName": "应收账款", "directionName": "借", "isEndNode": True,
             "isDetailData": True, "beginAmount": 200.0, "customerCode": "002", "customerName": "乙公司"},
            # 维度编码缺失：跳过并告警
            {"accountCode": "2202", "accountName": "应付账款", "directionName": "贷", "isEndNode": True,
             "isDetailData": True, "beginAmount": 50.0},
        ]
        warnings = []
        out = clean_balances(rows, None, {"1122": ["客户"], "2202": ["客户"]}, warnings)
        self.assertEqual([r["code"] for r in out], ["1122_001", "1122_002"])
        self.assertEqual(out[0]["name"], "应收账款_甲公司")
        self.assertEqual(sum(r["beginBalance"] for r in out), 300.0)
        self.assertTrue(any("缺少维度编码" in w for w in warnings))


class VoucherTest(unittest.TestCase):
    def test_voucher_no_normalized(self):
        self.assertEqual(voucher_no(DOC), "记-6")
        self.assertEqual(voucher_no({"docType": "记", "docCode": "A0012"}), "记-A0012")

    def test_clean_vouchers_from_list(self):
        out = clean_vouchers([DOC])
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0], {"凭证字号": "记-6", "日期": "2019-01-31", "摘要": "提现",
                                  "科目": "1001 库存现金", "制单人": "刘会计", "审核人": "",
                                  "借方金额": 100.0})
        self.assertEqual(out[1]["贷方金额"], 100.0)

    def _aligned_detail(self):
        # 与 DOC 两条分录一一对应；明细金额故意不同（服务端异步重算），断言只取列表金额
        return {"entrys": [
            {"summary": "提现", "accountCode": "1001", "accountGradeName": "库存现金",
             "amountDr": 120.0, "quantity": 4.0, "price": 25.0},
            {"summary": "提现", "accountCode": "1002001", "accountGradeName": "银行存款-招商银行",
             "amountCr": 120.0},
        ]}

    def test_detail_only_supplies_dimensions_amount_from_list(self):
        out = clean_vouchers([DOC], {"1": self._aligned_detail()})
        self.assertEqual(out[0]["借方金额"], 100.0)   # 列表口径
        self.assertEqual(out[0]["数量"], 4.0)
        self.assertEqual(out[0]["科目"], "1001 库存现金")

    def test_currency_keys_match_server_alias(self):
        detail = {"entrys": [
            {"summary": "收汇", "accountCode": "100202", "accountGradeName": "银行存款-美元户",
             "amountDr": 1081557.0, "currencyCode": "USD", "exchangeRate": 7.069,
             "origAmountDr": 153000.0},
            {"summary": "收汇", "accountCode": "1001", "accountGradeName": "库存现金", "amountCr": 1081557.0},
        ]}
        doc = {"docId": 9, "docType": "记", "docCode": "00001", "voucherDate": "2020-05-31",
               "entrys": [{"summary": "收汇", "accountCodeName": "100202 银行存款-美元户", "amountDr": 1081557.0},
                          {"summary": "收汇", "accountCodeName": "1001 库存现金", "amountCr": 1081557.0}]}
        out = clean_vouchers([doc], {"9": detail})
        self.assertEqual(out[0]["外币代码"], "USD")
        self.assertEqual(out[0]["币别"], "USD")
        self.assertEqual(out[0]["汇率"], 7.069)
        self.assertEqual(out[0]["原币金额"], 153000.0)
        self.assertNotIn("币种", out[0])

    def test_aux_dimension_from_detail(self):
        detail = {"entrys": [
            {"summary": "提现", "accountCode": "1001", "accountGradeName": "库存现金", "amountDr": 100.0},
            {"summary": "提现", "accountCode": "2202", "accountGradeName": "应付账款", "amountCr": 100.0,
             "customerCode": "001", "customerName": "甲公司"},
        ]}
        doc = {"docId": 1, "docType": "记", "docCode": "00006", "voucherDate": "2019-01-31",
               "entrys": [{"summary": "提现", "accountCodeName": "1001 库存现金", "amountDr": 100.0},
                          {"summary": "提现", "accountCodeName": "2202 应付账款", "amountCr": 100.0}]}
        out = clean_vouchers([doc], {"1": detail}, subject_aux={"2202": ["客户"]})
        self.assertEqual(out[1]["科目"], "2202_001 应付账款_甲公司")

    def test_detail_misaligned_falls_back_to_list(self):
        detail = {"entrys": [
            {"summary": "提现", "accountCode": "9999", "accountGradeName": "别的科目", "amountDr": 1.0},
            {"summary": "提现", "accountCode": "1001", "accountGradeName": "库存现金", "amountCr": 1.0},
        ]}
        warnings = []
        out = clean_vouchers([DOC], {"1": detail}, warnings)
        self.assertEqual([v["科目"] for v in out], ["1001 库存现金", "1002001 银行存款-招商银行"])
        self.assertTrue(any("不一致" in w for w in warnings))

    def test_budget_entries_dropped_and_whole_voucher_skipped(self):
        doc = {"docId": 2, "docType": "记", "docCode": "00007", "voucherDate": "2020-01-31",
               "entrys": [
                   {"summary": "预算", "accountCodeName": "8001 预算收入", "amountCr": 10.0},
                   {"summary": "预算", "accountCodeName": "8101 预算支出", "amountDr": 10.0},
               ]}
        warnings, skipped = [], []
        out = clean_vouchers([DOC, doc], None, warnings, {"8001", "8101"}, skipped)
        self.assertEqual(len(out), 2)
        self.assertEqual(skipped, ["记-7"])
        self.assertTrue(any("预算会计" in w for w in warnings))


class EnumTest(unittest.TestCase):
    def test_standard_and_vat_mapping(self):
        self.assertEqual(standard_from_report_name("财务报表报送与信息采集（小企业会计准则）"), "SMALL_BUSINESS")
        self.assertEqual(standard_from_accounting_name("企业会计准则(2019执行新金融、新收入、新租赁准则)"),
                         "BUSINESS20192")
        self.assertEqual(standard_from_accounting_name("行政事业单位会计制度"), "GOVERNMENT")
        self.assertIsNone(standard_from_accounting_name(""))
        self.assertEqual(vat_type_from_enum(2000010001), "COMMONLY")
        self.assertEqual(vat_type_from_enum("2000010002"), "SMALL_SCALE")
        self.assertIsNone(vat_type_from_enum(0))


if __name__ == "__main__":
    unittest.main()
