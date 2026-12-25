"""金财代账清洗自检：科目/期初/凭证映射、政府会计预算剔除、准则与纳税人枚举。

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
     "isEndNode": True, "isEnable": True, "isCalcQuantity": True},
    {"code": "2202", "name": "应付账款", "accountTypeId": 5000010002, "balanceDirection": 1,
     "isEndNode": True, "isEnable": True, "isCalcCustomer": True},
    {"code": "8001", "name": "预算收入", "accountTypeId": 5000010010, "balanceDirection": 1,
     "isEndNode": True, "isEnable": True},
]


class SubjectTest(unittest.TestCase):
    def test_clean_subjects_maps_type_direction_aux(self):
        rows = clean_subjects(SUBJECTS, TYPE_NAMES)
        by_code = {r["code"]: r for r in rows}
        self.assertEqual(by_code["1001"]["type"], "资产")
        self.assertEqual(by_code["1001"]["balanceDirection"], "借")
        self.assertEqual(by_code["2202"]["balanceDirection"], "贷")
        self.assertEqual(by_code["2202"]["auxiliaryAccounting"], "客户")
        self.assertEqual(aux_categories({"isCalcCustomer": True, "isCalcInventory": True}), ["客户", "存货"])
        self.assertTrue(by_code["1002001"]["quantityAccounting"])
        self.assertNotIn("8001", by_code)   # 预算会计科目不迁移

    def test_budget_codes_and_flags(self):
        self.assertEqual(budget_codes(SUBJECTS, TYPE_NAMES), {"8001"})
        flags = subject_aux_flags(SUBJECTS)
        self.assertTrue(flags["1002001"]["quantity"])
        self.assertTrue(flags["2202"]["aux"])
        # 数量/外币/辅助核算维度都要从明细接口取，列表口径没有
        self.assertTrue(needs_detail({"accountCodeName": "2202 应付账款"}, flags))
        self.assertTrue(needs_detail({"accountCodeName": "1002001 银行存款-招商银行"}, flags))
        self.assertFalse(needs_detail({"accountCodeName": "1001 库存现金"}, flags))
        self.assertEqual(entry_code({"accountCodeName": "5602002 管理费用-基本社会保险费"}), "5602002")


class BalanceTest(unittest.TestCase):
    ROWS = [
        {"accountCode": "1001", "accountName": "库存现金", "directionName": "借", "isEndNode": True,
         "beginAmount": 100.0, "yearBeginAmount": 100.0, "amountDr": 0.0, "amountCr": 0.0},
        {"accountCode": "1002", "accountName": "银行存款", "directionName": "借", "isEndNode": False,
         "beginAmount": 500.0},
        {"accountCode": "8001", "accountName": "预算收入", "directionName": "贷", "isEndNode": True,
         "beginAmount": 70.0},
        {"accountCode": "2202", "accountName": "应付账款", "directionName": "贷", "isEndNode": True,
         "beginAmount": 0.0, "amountDr": 0.0, "amountCr": 0.0},
    ]

    def test_clean_balances_leaf_only_and_budget_skipped(self):
        rows = clean_balances(self.ROWS, {"8001"})
        self.assertEqual([r["code"] for r in rows], ["1001"])
        self.assertEqual(rows[0]["beginBalance"], 100.0)
        self.assertEqual(rows[0]["balanceDirection"], "借")

    def test_direction_falls_back_to_enum(self):
        rows = clean_balances([{"accountCode": "2202", "accountName": "应付账款", "direction": 1,
                                "isEndNode": True, "beginAmount": 12.0}])
        self.assertEqual(rows[0]["balanceDirection"], "贷")


class VoucherTest(unittest.TestCase):
    DOC = {
        "docId": 1, "docType": "记", "docCode": "00006", "voucherDate": "2019-01-31",
        "creator": "刘会计", "auditor": "", "docTypeAndCode": "记-00006",
        "entrys": [
            {"summary": "提现", "accountCodeName": "1001 库存现金", "amountDr": 100.0},
            {"summary": "提现", "accountCodeName": "1002001 银行存款-招商银行", "amountCr": 100.0},
        ],
    }

    def test_voucher_no_normalized(self):
        self.assertEqual(voucher_no(self.DOC), "记-6")

    def test_clean_vouchers_from_list(self):
        out = clean_vouchers([self.DOC])
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0], {"凭证字号": "记-6", "日期": "2019-01-31", "摘要": "提现",
                                  "科目": "1001 库存现金", "制单人": "刘会计", "审核人": "",
                                  "借方金额": 100.0})
        self.assertEqual(out[1]["贷方金额"], 100.0)
        self.assertNotIn("借方金额", out[1])

    def test_clean_vouchers_from_detail_with_quantity(self):
        detail = {"entrys": [{"summary": "入库", "accountCode": "1405", "accountGradeName": "库存商品",
                              "amountDr": 200.0, "quantity": 4.0, "price": 50.0,
                              "currencyCode": "USD", "origAmountDr": 28.0}]}
        out = clean_vouchers([self.DOC], {"1": detail})
        self.assertEqual(out[0]["科目"], "1405 库存商品")
        self.assertEqual(out[0]["数量"], 4.0)
        self.assertEqual(out[0]["单价"], 50.0)
        self.assertEqual(out[0]["币种"], "USD")
        self.assertEqual(out[0]["原币金额"], 28.0)

    def test_detail_only_supplies_dimensions_amount_from_list(self):
        # 实测 findById 金额会异步重算（同凭证两次结果不同），金额必须取列表口径
        doc = {"docId": 3, "docType": "记", "docCode": "00004", "voucherDate": "2025-06-30",
               "entrys": [{"summary": "采购", "accountCodeName": "140520 库存商品-插座", "amountDr": 28.68},
                          {"summary": "采购", "accountCodeName": "220202 应付账款-阳光照明", "amountCr": 28.68}]}
        detail = {"entrys": [{"summary": "采购", "accountCode": "140520", "accountGradeName": "库存商品-插座",
                              "amountDr": 60.36, "quantity": 8.0, "price": 3.585, "inventoryCode": "SP001",
                              "inventoryName": "插座"},
                             {"summary": "采购", "accountCode": "220202", "accountGradeName": "应付账款-阳光照明",
                              "amountCr": 60.36, "supplierCode": "S01", "supplierName": "阳光照明"}]}
        out = clean_vouchers([doc], {"3": detail}, subject_aux={"140520": ["存货"], "220202": ["供应商"]})
        self.assertEqual(out[0]["借方金额"], 28.68)
        self.assertEqual(out[0]["数量"], 8.0)
        self.assertEqual(out[0]["科目"], "140520_SP001 库存商品-插座_插座")
        self.assertEqual(out[1]["科目"], "220202_S01 应付账款-阳光照明_阳光照明")
        self.assertNotIn("贷方金额", out[0])

    def test_clean_vouchers_with_aux_dimension(self):
        detail = {"entrys": [{"summary": "销售", "accountCode": "1405", "accountGradeName": "库存商品",
                              "amountDr": 500.0, "quantity": 2.0, "inventoryCode": "KCSP0001",
                              "inventoryName": "水果"}]}
        out = clean_vouchers([self.DOC], {"1": detail}, subject_aux={"1405": ["存货"]})
        self.assertEqual(out[0]["科目"], "1405_KCSP0001 库存商品_水果")

    def test_budget_entries_dropped_and_whole_voucher_skipped(self):
        doc = {"docId": 2, "docType": "记", "docCode": "00007", "voucherDate": "2020-01-31",
               "entrys": [
                   {"summary": "预算", "accountCodeName": "8001 预算收入", "amountCr": 10.0},
                   {"summary": "预算", "accountCodeName": "8101 预算支出", "amountDr": 10.0},
               ]}
        warnings, skipped = [], []
        out = clean_vouchers([self.DOC, doc], None, warnings, {"8001", "8101"}, skipped)
        self.assertEqual(len(out), 2)          # 第一张保留
        self.assertEqual(skipped, ["记-7"])    # 全预算分录整张跳过
        self.assertTrue(any("预算会计" in w for w in warnings))


class EnumTest(unittest.TestCase):
    def test_standard_and_vat_mapping(self):
        self.assertEqual(standard_from_report_name("财务报表报送与信息采集（小企业会计准则）"), "SMALL_BUSINESS")
        self.assertEqual(standard_from_report_name("民间非营利组织会计制度"), "NONGOVERNMENTAL")
        self.assertIsNone(standard_from_report_name(""))
        self.assertEqual(standard_from_accounting_name("企业会计准则(2019执行新金融、新收入、新租赁准则)"), "BUSINESS20192")
        self.assertEqual(standard_from_accounting_name("小企业会计准则【精简】"), "SMALL_BUSINESS")
        self.assertEqual(standard_from_accounting_name("行政事业单位会计制度"), "GOVERNMENT")
        self.assertIsNone(standard_from_accounting_name(""))
        self.assertEqual(vat_type_from_enum(2000010001), "COMMONLY")
        self.assertEqual(vat_type_from_enum("2000010002"), "SMALL_SCALE")
        self.assertIsNone(vat_type_from_enum(0))


if __name__ == "__main__":
    unittest.main()
