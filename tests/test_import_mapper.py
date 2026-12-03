"""客户端清洗模块自检（样例取自 docs/platforms/jdy.md 实测返回）。"""
import unittest

from fxy_bridge.core.standard import detect_standard, infer_encoding
from fxy_bridge.platforms.jdy.mapper import clean_balances, clean_subjects, clean_vouchers

ACCOUNT_ROW = {
    "id": "134007241749910", "number": "1001", "name": "库存现金", "level": 1,
    "dcType": "借", "groupName": "流动资产", "itemClassId": "0", "cur": ["RMB"], "cash": True,
}
VOUCHER_ROW = {
    "voucherNo": "记-1", "date": "2025-01-31", "explanation": "销售商品",
    "userName": "柯清华", "checkName": "",
    "entries": [
        {"accountName": "1122_0019 应收账款_甲", "dc": 1, "amount": "210218.52"},
        {"accountName": "6001 主营业务收入", "dc": 2, "amount": "210218.52"},
    ],
}


class ImportMapperTest(unittest.TestCase):
    def test_编码推断(self):
        self.assertEqual(infer_encoding(["1001", "100101", "10010101"]), [4, 2, 2])
        self.assertEqual(infer_encoding(["1001", "1001.001", "1001.001.001"]), [4, 3, 3])

    def test_科目清洗(self):
        out = clean_subjects([ACCOUNT_ROW], {})
        self.assertEqual(out[0]["code"], "1001")
        self.assertEqual(out[0]["balanceDirection"], "借")
        self.assertEqual(out[0]["cash"], "是")
        self.assertNotIn("currencyAccounting", out[0])  # RMB 本位币不映射
        self.assertNotIn("auxiliaryAccounting", out[0])

    def test_科目辅助核算与外币(self):
        row = dict(ACCOUNT_ROW, number="1122", itemClassId="100", cur=["USD"])
        out = clean_subjects([row], {"100": "客户"})
        self.assertEqual(out[0]["auxiliaryAccounting"], "客户")
        self.assertEqual(out[0]["currencyAccounting"], "USD")

    def test_科目多维度辅助核算按分录编码顺序(self):
        """标准类别按 客户/供应商/职员/项目/部门/存货 排序，自定义类别在后。

        顺序必须与精斗云凭证分录 accountName 里辅助编码的顺序一致，
        服务端按科目类别顺序逐位取编码，顺序错位会把辅助核算落到错误类别。
        """
        row = dict(ACCOUNT_ROW, number="1902", cur=["RMB", "USD"],
                   customerEnabled=True, supplierEnabled=True, employeeEnabled=True,
                   projectEnabled=True, departmentEnabled=True, inventoryEnabled=True,
                   itemClassId="275990593445634", itemClassName="测试", itemClassId1="0")
        out = clean_subjects([row], {"275990593445634": "测试"})
        self.assertEqual(out[0]["auxiliaryAccounting"], "客户/供应商/职员/项目/部门/存货/测试")

    def test_科目仅标准辅助核算(self):
        """未挂自定义类别时（常见：应收账款挂客户），标准开关不能丢。"""
        row = dict(ACCOUNT_ROW, number="1122", customerEnabled=True, supplierEnabled=True)
        out = clean_subjects([row], {})
        self.assertEqual(out[0]["auxiliaryAccounting"], "客户/供应商")

    def test_科目数量核算映射计量单位(self):
        """凭证分录有数量/单价时，科目必须带单位，否则目标科目未开启数量核算。"""
        row = dict(ACCOUNT_ROW, number="1902", qtyAuxEnabled=True, unit="个")
        out = clean_subjects([row], {})
        self.assertEqual(out[0]["unit"], "个")

    def test_科目未开启数量核算不写单位(self):
        row = dict(ACCOUNT_ROW, number="1902", qtyAuxEnabled=False, unit="个")
        out = clean_subjects([row], {})
        self.assertNotIn("unit", out[0])

    def test_准则识别_类别名特征(self):
        cls = lambda *names: [{"name": n} for n in names]
        self.assertEqual(detect_standard(cls("资产", "负债", "净资产", "收入", "支出"), []), "TRADE_UNION")
        self.assertEqual(detect_standard(cls("资产", "负债", "净资产", "收入", "费用"), []), "NONGOVERNMENTAL")
        self.assertEqual(detect_standard(cls("资产", "负债", "共同", "所有者权益", "成本", "损益"), []), "BUSINESS")
        self.assertEqual(detect_standard(cls("资产", "负债", "所有者权益", "成本", "损益"), ["1001", "100101"]), "SMALL_BUSINESS")
        self.assertEqual(detect_standard(cls("资产", "负债", "所有者权益", "成本", "损益"), ["101", "10101"]), "FARMER")

    def test_准则识别_候选字段优先(self):
        self.assertEqual(detect_standard([], [], {"accountStandard": "企业会计准则"}), "BUSINESS")
        self.assertEqual(detect_standard([], [], {"kjzd": "小企业会计准则"}), "SMALL_BUSINESS")
        self.assertIsNone(detect_standard([], []))

    def test_凭证清洗每分录一行(self):
        out = clean_vouchers([VOUCHER_ROW])
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["凭证字号"], "记-1")
        self.assertEqual(out[0]["科目"], "1122_0019 应收账款_甲")
        self.assertEqual(out[0]["借方金额"], 210218.52)
        self.assertNotIn("贷方金额", out[0])
        self.assertEqual(out[1]["贷方金额"], 210218.52)

    def test_凭证保留辅助核算编码(self):
        """精斗云分录 accountName 自带 `科目编码_辅助编码… 科目名称_辅助名称…`，
        必须原样透传，服务端据此重建辅助核算（实测样本：客户/供应商/职员/项目/部门/存货/自定义 7 维）。"""
        row = {"voucherNo": "记-1", "date": "2026-09-30", "explanation": "测试", "userName": "陈",
               "entries": [{"accountName": "1902_02_01_01_01_001_001_0001 测试科目_测试辅助核算_测试辅助核算_"
                                        "测试_测试_销售部_测试_测测测试 测试规格",
                            "cur": "USD", "rate": "5", "dc": 1, "amountFor": "1600",
                            "amount": "8000", "qty": "32", "price": "50"}]}
        out = clean_vouchers([row])
        self.assertEqual(out[0]["科目"], row["entries"][0]["accountName"])
        self.assertEqual(out[0]["借方金额"], 8000.0)
        self.assertNotIn("贷方金额", out[0])

    def test_凭证数量与外币分录入栈(self):
        """数量/外币分录：qty/price/cur/amountFor/rate 映射到服务端 VoucherJdyImportVo 的中文字段。"""
        entry = {"accountName": "1902_02 测试科目_测试辅助核算", "cur": "USD", "rate": "5", "dc": 1,
                 "amount": "8000", "amountFor": "1600", "qty": "32", "price": "50"}
        out = clean_vouchers([{"voucherNo": "记-1", "date": "2026-09-30", "explanation": "测试", "entries": [entry]}])
        self.assertEqual(out[0]["数量"], 32.0)
        self.assertEqual(out[0]["单价"], 50.0)
        self.assertEqual(out[0]["币别"], "USD")
        self.assertEqual(out[0]["外币代码"], "USD")
        self.assertEqual(out[0]["原币金额"], 1600.0)
        self.assertEqual(out[0]["汇率"], 5.0)

    def test_凭证本位币无数量分录不映射数量外币(self):
        """本位币 + 非数量核算：qty/price 为 "0"、cur 为 "RMB"，不能写成数量/币别。"""
        entry = {"accountName": "1601 固定资产", "cur": "RMB", "rate": "1", "dc": 1,
                 "amount": "61946.9", "amountFor": "61946.9", "qty": "0", "price": "0"}
        out = clean_vouchers([{"voucherNo": "记-1", "date": "2025-01-31", "explanation": "购入", "entries": [entry]}])
        for key in ("数量", "单价", "币别", "外币代码", "原币金额", "汇率"):
            self.assertNotIn(key, out[0])

    def test_凭证贷方标记_dc为负一(self):
        """精斗云实测 dc: 1 借 / -1 贷（不是 2）。"""
        row = {"voucherNo": "记-2", "date": "2025-01-31", "explanation": "付款",
               "entries": [{"accountName": "224101 其他应付款_潘立明报销", "dc": -1, "amount": "70000"}]}
        out = clean_vouchers([row])
        self.assertEqual(out[0]["贷方金额"], 70000.0)
        self.assertNotIn("借方金额", out[0])

    def test_期初余额清洗(self):
        row = {"accountId": "359358011842985", "number": "1001", "name": "库存现金",
               "dcType": "借", "beginBalance": "30211.63", "beginBalanceFor": "30211.63",
               "beginQty": "0", "cur": "RMB", "itemId": "0", "yearPeriod": 201601,
               "ytdDebit": "0", "ytdCredit": "0", "ytdBeginBalance": "30211.63"}
        aux = dict(row, number="1122", itemId="100")
        zero = dict(row, number="1002", beginBalance="0")
        fc = dict(row, number="100201", cur="USD", beginBalance="700", beginBalanceFor="100", beginQty="2")
        out = clean_balances([row, aux, zero, fc])
        self.assertEqual(len(out), 2)  # 辅助维度行与全零行跳过
        self.assertEqual(out[0]["code"], "1001")
        self.assertEqual(out[0]["beginBalance"], 30211.63)
        self.assertEqual(out[0]["balanceDirection"], "借")
        self.assertEqual(out[0]["yearTotal"], 30211.63)
        self.assertNotIn("currency", out[0])
        self.assertEqual(out[1]["currency"], "USD")
        self.assertEqual(out[1]["originalCurrency"], 100.0)
        self.assertEqual(out[1]["beginQuantity"], 2.0)

    def test_期初余额展开嵌套child取末级(self):
        child = {"number": "100201", "name": "农业银行", "dcType": "借", "itemId": "0",
                 "beginBalance": "25.97", "beginBalanceFor": "25.97", "cur": "RMB",
                 "ytdDebit": "0", "ytdCredit": "0", "ytdBeginBalance": "25.97", "detail": 1}
        parent = {"number": "1002", "name": "银行存款", "dcType": "借", "itemId": "0",
                  "beginBalance": "25.97", "cur": "RMB", "detail": 0, "child": [child]}
        out = clean_balances([parent])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["code"], "100201")  # 父级聚合值不导入，服务端按末级汇总
        self.assertEqual(out[0]["beginBalance"], 25.97)


if __name__ == "__main__":
    unittest.main()