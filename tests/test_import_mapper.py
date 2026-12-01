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