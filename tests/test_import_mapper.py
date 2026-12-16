"""客户端清洗模块自检（样例取自 docs/platforms/jdy.md 实测返回）。"""
import unittest

from fxy_bridge.core.standard import detect_standard, infer_encoding
from fxy_bridge.platforms.jdy.mapper import (
    clean_asset_types,
    clean_assets,
    clean_balances,
    clean_cashier_accounts,
    clean_invoices,
    clean_journals,
    clean_subjects,
    clean_vouchers,
    load_all_journals,
    subject_group,
    unsupported_reason,
)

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

    def test_科目类别按服务端口径归一(self):
        """农民专业合作社/非营利等准则的类别名要归一，否则服务端一律当损益。

        服务端 jdyType 只认 流动资产/非流动资产/流动负债/非流动负债/所有者权益/成本，其余归损益。
        实测：福清市马洋亭下花木种植农民专业合作社「142001 枫树」（农业资产）期初 1,000 万，
        被当损益后触发「损益类科目期初余额必须为 0」，整账导入失败。
        """
        cases = {
            "农业资产": "非流动资产",
            "固定资产": "非流动资产",
            "无形资产": "非流动资产",
            "对外投资": "非流动资产",
            "长期负债": "非流动负债",
            "所有者权益": "所有者权益",
            "成本": "成本",
            "损益": "损益",
            "未知类别": "损益",
        }
        for raw, expected in cases.items():
            self.assertEqual(subject_group(raw), expected, raw)

    def test_科目类别归一后写入清洗结果(self):
        row = dict(ACCOUNT_ROW, number="142001", name="枫树", groupName="农业资产")
        out = clean_subjects([row], {})
        self.assertEqual(out[0]["type"], "非流动资产")

    def test_政府会计制度标记不支持(self):
        """政府会计（财务会计 + 预算会计）没有对应准则：按预算类别或预算科目识别后拦下，
        实测账套「福建省福清市公证处」科目类别为 资产/负债/净资产/收入/费用/预算。"""
        gov_classes = [{"name": n} for n in ("资产", "负债", "净资产", "收入", "费用", "预算")]
        self.assertIn("政府会计", unsupported_reason(gov_classes, []))
        self.assertIn("政府会计", unsupported_reason([{"name": "资产"}], [{"number": "8001", "groupName": "预算结余"}]))

    def test_企业与非企业准则不误判不支持(self):
        for names in (("资产", "负债", "所有者权益", "成本", "损益"), ("资产", "负债", "权益", "成本", "损益")):
            classes = [{"name": n} for n in names]
            self.assertIsNone(unsupported_reason(classes, [{"groupName": "流动资产"}]))
        self.assertIsNone(unsupported_reason([{"name": "资产"}], [{"groupName": "农业资产"}]))

    def test_凭证摘要取分录自身摘要(self):
        """一张凭证各行摘要可以不同，必须逐行取分录 explanation，不能整单共用首行摘要。

        实测（铭强玻璃 2026年11期）：应收行摘要「玻璃2635…1336」，主营收入行是整张单的多行
        存货拼接长文本；整单 explanation 只是首行摘要，逐行沿用会让每行都变成同一句。
        """
        row = {
            "voucherNo": "记-1", "date": "2026-11-30", "explanation": "玻璃26352000002572321336",
            "entries": [
                {"explanation": "玻璃26352000002572321336", "accountName": "112214 应收账款_裕民",
                 "dc": 1, "amount": "27039.20"},
                {"explanation": "玻璃、玻璃镜，4厘米白玻钢化/914*1219", "accountName": "5001 主营业务收入",
                 "dc": -1, "amount": "3928342.50"},
                {"accountName": "22210106 应交税费_销项税", "dc": -1, "amount": "5106846.60"},
            ],
        }
        out = clean_vouchers([row])
        self.assertEqual(out[0]["摘要"], "玻璃26352000002572321336")
        self.assertEqual(out[1]["摘要"], "玻璃、玻璃镜，4厘米白玻钢化/914*1219")
        # 分录没带摘要时回退整单摘要，避免服务端「摘要不能为空」
        self.assertEqual(out[2]["摘要"], "玻璃26352000002572321336")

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


class ModuleMapperTest(unittest.TestCase):
    """发票 / 出纳账户 / 日记账清洗（样例取自真实账套实测返回）。"""

    def test_发票清洗_销项纸质专票(self):
        row = {"feature": 1, "number": "88880001", "code": "044032000110", "electCode": "",
               "date": "2026-01-15", "type": 1, "cateGory": 0, "status": 1,
               "customName": "迁移测试客户有限公司", "taxNo": "91350100MA34TEST0X",
               "amount": "1000", "taxAmount": "130", "totalAmount": "1130",
               "remark": "测试", "voucherNo": "记-16", "yearPeriod": 202601,
               "addPhone": "福州市 0591-88888888", "bankAcct": "工行 6222000000000000",
               "entry": [{"name": "迁移测试商品", "spec": "A型", "unit": "个", "qty": "1",
                          "price": "1000", "amount": "1000", "taxRate": "13", "taxAmount": "130"}]}
        out = clean_invoices([row])
        self.assertEqual(len(out), 1)
        vo = out[0]
        self.assertEqual(vo["type"], "OUT")
        self.assertEqual(vo["newCategory"], "增值税专用发票")
        self.assertEqual(vo["state"], "正常")
        self.assertEqual(vo["invoiceNumber"], "88880001")
        self.assertEqual(vo["invoiceCode"], "044032000110")
        self.assertEqual(vo["taxAmountExcluded"], 1000.0)
        self.assertEqual(vo["amount"], 1130.0)
        self.assertEqual(vo["voucherPeriod"], "202601")
        self.assertEqual(vo["voucherNo"], "记-16")
        self.assertEqual(vo["address"], "福州市 0591-88888888")
        self.assertEqual(vo["account"], "工行 6222000000000000")
        self.assertEqual(vo["items"][0]["goodsName"], "迁移测试商品")
        self.assertEqual(vo["items"][0]["specification"], "A型")
        self.assertEqual(vo["items"][0]["taxRate"], 13.0)

    def test_发票清洗_数电票号码优先与票种归一(self):
        row = {"feature": 2, "number": "", "electCode": "25437000000289334121",
               "date": "2026-02-01", "type": 0, "cateGory": 26, "status": 1,
               "customName": "供应商", "amount": "100", "taxAmount": "13", "totalAmount": "113"}
        out = clean_invoices([row])
        self.assertEqual(out[0]["type"], "IN")
        self.assertEqual(out[0]["invoiceNumber"], "25437000000289334121")
        self.assertEqual(out[0]["newCategory"], "数电票（增值税专用发票）")
        self.assertNotIn("invoiceCode", out[0])

    def test_发票清洗_红冲作废状态与无号码跳过(self):
        red = {"feature": 1, "number": "88880002", "date": "2026-01-20", "status": 2,
               "amount": "-1000", "taxAmount": "-130", "totalAmount": "-1130"}
        void = {"feature": 1, "number": "88880003", "date": "2026-01-20", "status": 3,
                "amount": "100", "taxAmount": "13", "totalAmount": "113"}
        no_number = {"feature": 1, "number": "", "electCode": "", "date": "2026-01-20",
                     "type": 12, "amount": "100", "taxAmount": "0", "totalAmount": "100"}
        out = clean_invoices([red, void, no_number])
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["state"], "全额红冲")
        self.assertEqual(out[1]["state"], "作废")

    def test_发票清洗_凭证字号带期间前缀(self):
        # 实测：发票 voucherNo 与日记账同格式「202611 记-1」，期间前缀必须拆掉再回链
        row = {"feature": 2, "electCode": "26352000002785939726", "date": "2026-11-05",
               "status": 1, "amount": "100", "taxAmount": "13", "totalAmount": "113",
               "voucherNo": "202611 记-1", "yearPeriod": 202611}
        out = clean_invoices([row])
        self.assertEqual(out[0]["voucherPeriod"], "202611")
        self.assertEqual(out[0]["voucherNo"], "记-1")

    def test_出纳账户清洗_类型与期初(self):
        rows = [{"id": "1", "number": "001", "name": "库存现金", "type": 1,
                 "currency": "RMB", "bankNo": "", "accountNumber": "1001"},
                {"id": "2", "number": "002", "name": "基本户（工行2776）", "type": 2,
                 "currency": "RMB", "bankNo": "6222000000002776", "accountNumber": "100201"},
                {"id": "3", "number": "003", "name": "微信账户", "type": 3,
                 "currency": "RMB", "bankNo": "", "accountNumber": "1002"}]
        out = clean_cashier_accounts(rows, {"1": 500.0, "2": 1234.56})
        self.assertEqual(out[0]["type"], "现金")
        self.assertEqual(out[0]["beginBalance"], 500.0)
        self.assertEqual(out[0]["subjectCode"], "1001")
        self.assertEqual(out[1]["type"], "银行存款")
        self.assertEqual(out[1]["cardNumber"], "6222000000002776")
        self.assertEqual(out[1]["beginBalance"], 1234.56)
        self.assertEqual(out[2]["type"], "银行存款")  # 其他货币资金归银行存款
        self.assertEqual(out[2]["beginBalance"], 0.0)

    def test_日记账清洗_凭证回链与对方科目(self):
        accounts = [{"id": "2", "number": "002", "name": "银行存款", "type": 2}]
        rows = [{"id": "10000000002", "cashierAccountId": "2", "date": "2026-09-07",
                 "explanation": "电子汇入", "debit": "40460", "credit": "0", "balance": "40460",
                 "voucherNo": "202609 记-16", "accountNumber": "1122001",
                 "accountFullName": "应收账款_运输费", "accountName": "福州众信新型建材有限公司",
                 "serialNum": "3044-350002006GRDODHU8IU", "remark": "运输款",
                 "rate": "1", "currencyName": "人民币", "debitFor": "40460", "creditFor": "0"}]
        out = clean_journals(rows, accounts)
        self.assertEqual(len(out), 1)
        vo = out[0]
        self.assertEqual(vo["accountCode"], "002")
        self.assertEqual(vo["accountType"], "银行存款")
        self.assertEqual(vo["billDate"], "2026-09-07")
        self.assertEqual(vo["digest"], "电子汇入")
        self.assertEqual(vo["debit"], 40460.0)
        self.assertNotIn("credit", vo)
        self.assertEqual(vo["voucherPeriod"], "202609")
        self.assertEqual(vo["voucherNo"], "记-16")
        self.assertEqual(vo["oppositeSubjectCode"], "1122001")
        self.assertEqual(vo["oppositeAccountName"], "福州众信新型建材有限公司")
        self.assertEqual(vo["bankSerialNumber"], "3044-350002006GRDODHU8IU")
        self.assertEqual(vo["remark"], "运输款")
        self.assertNotIn("originalAmount", vo)  # 本位币流水不写原币/汇率

    def test_日记账清洗_外币与零额跳过(self):
        accounts = [{"id": "2", "number": "002", "name": "银行存款", "type": 2}]
        fx = {"cashierAccountId": "2", "date": "2026-09-08", "explanation": "付汇",
              "debit": "0", "credit": "7000", "rate": "7", "currencyName": "美元",
              "debitFor": "0", "creditFor": "1000", "voucherNo": " ", "accountName": " "}
        zero = {"cashierAccountId": "2", "date": "2026-09-09", "explanation": "空行",
                "debit": "0", "credit": "0"}
        orphan = {"cashierAccountId": "9", "date": "2026-09-09", "explanation": "未知账户",
                  "debit": "1", "credit": "0"}
        out = clean_journals([fx, zero, orphan], accounts)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["credit"], 7000.0)
        self.assertEqual(out[0]["originalAmount"], 1000.0)
        self.assertEqual(out[0]["exchangeRate"], 7.0)
        self.assertNotIn("oppositeAccountName", out[0])
        self.assertNotIn("voucherNo", out[0])

    def test_资产类别清洗(self):
        types = [{"id": "t1", "number": "001", "name": "房屋、建筑物", "deprMethod": 100,
                  "usageYear": 20, "salvageRate": "0.05", "faAcctId": "a1", "deprAcctId": "a2"}]
        out = clean_asset_types(types, {"a1": "1601", "a2": "1602"})
        self.assertEqual(out[0]["code"], "001")
        self.assertEqual(out[0]["depreciationMethod"], "平均年限法")
        self.assertEqual(out[0]["useMonth"], 240)
        self.assertEqual(out[0]["residualRate"], 5.0)
        self.assertEqual(out[0]["assetSubjectCode"], "1601")
        self.assertEqual(out[0]["depreciationSubjectCode"], "1602")

    def test_资产卡片清洗_实测口径(self):
        # 样例取自山东问云真实卡片（查询期间 202412，期初已折旧 42 个月）
        types = [{"id": "t1", "number": "001", "name": "房屋、建筑物"}]
        depts = [{"id": "d1", "number": "06", "name": "生产部"}]
        rows = [{"card": {"number": "01", "name": "厂房", "typeId": "t1", "beginDate": "2021-05-01",
                          "state": 1, "lifePeriods": 240, "usagePeriods": 42, "orgVal": "580000",
                          "orgCredit": "0", "deprService": "96425", "perDepreciation": "2295.83",
                          "salvageRate": "0.05", "faAcctId": "a1", "deprAcctId": "a2",
                          "feeAcctId": "a3", "faCleanAccountId": "0", "taxAccountId": "0",
                          "deptIds": ["d1"], "remark": ""}}]
        out = clean_assets(rows, types, depts, {"a1": "1601", "a2": "1602", "a3": "5101002"}, "202412")
        self.assertEqual(len(out), 1)
        vo = out[0]
        self.assertEqual(vo["entryDate"], "2024-12-01")
        self.assertEqual(vo["startDate"], "2021-05-01")
        self.assertEqual(vo["useMonth"], 42)
        self.assertEqual(vo["totalDepreciation"], 96425.0)
        self.assertEqual(vo["originalValue"], 580000.0)
        self.assertEqual(vo["residualRate"], 0.05)  # 小数推送，服务端归一为百分数
        self.assertEqual(vo["depreciationExpenseSubjectCode"], "5101002")
        self.assertEqual(vo["deptCode"], "06")
        self.assertEqual(vo["dept"], "生产部")
        self.assertIs(vo["isPeriod"], True)
        # 本年累计折旧 = 2024 年 1-11 月 × 月折旧额（与实测 ytd 字段口径一致）
        self.assertEqual(vo["yearTotalDepreciation"], 25254.13)

    def test_资产卡片清洗_本年折旧与跳过规则(self):
        types = [{"id": "t1", "number": "001"}]
        depts = [{"id": "d1", "number": "06", "name": "生产部"}]
        smap = {"a1": "1601", "a2": "1602"}
        base = {"typeId": "t1", "state": 1, "lifePeriods": 120, "orgVal": "10000",
                "salvageRate": "0.05", "faAcctId": "a1", "deprAcctId": "a2", "deptIds": ["d1"]}
        # 实测卡片02：2021-09 启用、38 个月、月折旧 448.88 → 2024 年 1-11 月 = 4937.68
        ytd = dict(base, number="02", name="设备", beginDate="2021-09-01",
                   usagePeriods=38, deprService="17057.44", perDepreciation="448.88")
        # 停用卡片跳过
        stopped = dict(base, number="03", name="停用设备", beginDate="2022-01-01", state=2,
                       usagePeriods=10, deprService="1000", perDepreciation="100")
        # 无部门跳过
        no_dept = dict(base, number="05", name="无部门设备", beginDate="2022-01-01",
                       usagePeriods=5, deprService="500", perDepreciation="100", deptIds=[])
        out = clean_assets([{"card": c} for c in (ytd, stopped, no_dept)],
                           types, depts, smap, "202412")
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["code"], "02")
        self.assertEqual(out[0]["yearTotalDepreciation"], 4937.68)

    def test_资产卡片清洗_未计提卡片按未折旧迁移(self):
        # 实测福清市天亦贸易 014：usagePeriods=7（按开始使用日期推算），但累计折旧/月折旧额都是 0，从未计提
        types = [{"id": "t1", "number": "001"}]
        depts = [{"id": "d1", "number": "06", "name": "生产部"}]
        base = {"typeId": "t1", "state": 1, "lifePeriods": 48, "orgVal": "69800",
                "salvageRate": "0.05", "faAcctId": "a1", "deprAcctId": "a2", "deptIds": ["d1"]}
        card = dict(base, number="014", name="纯电动多用途乘用车", beginDate="2026-04-01",
                    usagePeriods=7, deprService="0", perDepreciation="0")
        out = clean_assets([{"card": card}], types, depts,
                           {"a1": "1601", "a2": "1602"}, "202612")
        self.assertEqual(len(out), 1)
        vo = out[0]
        self.assertEqual(vo["useMonth"], 0)              # 实际已折旧月份以累计折旧为准
        self.assertEqual(vo["totalDepreciation"], 0.0)
        self.assertEqual(vo["expectUseMonth"], 48)
        self.assertEqual(vo["entryDate"], "2026-12-01")
        self.assertEqual(vo["startDate"], "2026-04-01")

    def test_资产卡片清洗_已折旧月份按累计折旧折算(self):
        types = [{"id": "t1", "number": "001"}]
        depts = [{"id": "d1", "number": "06", "name": "生产部"}]
        base = {"typeId": "t1", "state": 1, "lifePeriods": 36, "orgVal": "8598",
                "salvageRate": "0.05", "faAcctId": "a1", "deprAcctId": "a2", "deptIds": ["d1"]}
        # 实测 013：使用 15 期、累计折旧 3403.35、月折旧 226.89 → 15 期
        real = dict(base, number="013", name="vivo X 折叠屏手机", beginDate="2025-08-31",
                    usagePeriods=15, deprService="3403.35", perDepreciation="226.89")
        # 日期推算 10 期但实际只提了 5 期（累计 500 / 月折旧 100）→ 按实际 5 期
        partial = dict(base, number="015", name="部分折旧设备", beginDate="2025-01-01",
                       usagePeriods=10, deprService="500", perDepreciation="100")
        # 已提完的旧卡：月折旧额回填为 0，回退 usagePeriods（= 预计使用月份）
        done = dict(base, number="016", name="提完的旧设备", beginDate="2022-01-01",
                    usagePeriods=36, deprService="8168.1", perDepreciation="0")
        out = clean_assets([{"card": c} for c in (real, partial, done)],
                           types, depts, {"a1": "1601", "a2": "1602"}, "202612")
        got = {x["code"]: x["useMonth"] for x in out}
        self.assertEqual(got, {"013": 15, "015": 5, "016": 36})

    def test_日记账拉取_过滤期初合成行(self):
        class FakeClient:
            def journals(self, account_id, from_period, to_period, page=1, page_size=100):
                return {"rows": [
                    {"id": "0", "cashierAccountId": "0", "date": "", "explanation": "初始余额",
                     "type": "初始余额", "balance": "0"},
                    {"id": "100", "cashierAccountId": "2", "date": "2000-01-01",
                     "explanation": "初始余额", "balance": "888.88", "debit": "0", "credit": "0"},
                    {"id": "101", "cashierAccountId": "2", "date": "2026-09-07",
                     "explanation": "电子汇入", "debit": "100", "credit": "0"},
                ], "totalPage": 1}
        rows, begin = load_all_journals(FakeClient(), [{"id": "2"}], "202601", "202612")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "101")
        self.assertEqual(begin, {"2": 888.88})


if __name__ == "__main__":
    unittest.main()
