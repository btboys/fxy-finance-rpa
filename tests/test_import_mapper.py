"""客户端清洗模块自检（样例取自 docs/platforms/jdy.md 实测返回）。"""
import unittest

from fxy_bridge.core.errors import BridgeError, SessionError
from fxy_bridge.core.standard import detect_standard, infer_encoding
from fxy_bridge.platforms.jdy.adapter import JdyAdapter
from fxy_bridge.platforms.jdy.mapper import (
    budget_subject_codes,
    clean_asset_types,
    clean_assets,
    clean_balances,
    clean_cashier_accounts,
    clean_expenses,
    clean_invoices,
    clean_journals,
    clean_subjects,
    clean_vouchers,
    is_government_accounting,
    load_all_invoices,
    load_all_journals,
    residual_budget_vouchers,
    subject_group,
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
        self.assertIs(out[0]["quantityAccounting"], True)
        self.assertEqual(out[0]["unit"], "个")

    def test_科目开数量核算不填单位仍带开关(self):
        """精斗云允许只开数量核算不填单位，迁移后必须仍是开数量核算，只是没有单位。"""
        row = dict(ACCOUNT_ROW, number="140301", qtyAuxEnabled=True, unit="")
        out = clean_subjects([row], {})
        self.assertIs(out[0]["quantityAccounting"], True)
        self.assertNotIn("unit", out[0])

    def test_科目未开启数量核算不写单位(self):
        row = dict(ACCOUNT_ROW, number="1902", qtyAuxEnabled=False, unit="个")
        out = clean_subjects([row], {})
        self.assertIs(out[0]["quantityAccounting"], False)
        self.assertNotIn("unit", out[0])

    def test_推送科目带数量核算开关(self):
        """推送体里数量核算开关独立存在：只开数量核算不填单位的科目也要带 quantityAccounting。"""
        accounts = [
            dict(ACCOUNT_ROW, id="a1", number="1403", name="原材料", groupName="流动资产"),
            dict(ACCOUNT_ROW, id="a2", number="140301", name="冷冻榴莲肉", groupName="流动资产",
                 qtyAuxEnabled=True, unit=""),
        ]
        ledger = {
            "accounts": accounts,
            "acct_classes": [{"name": n} for n in ("资产", "负债", "所有者权益", "成本", "损益")],
            "vouchers": [VOUCHER_ROW],
            "balances": [],
            "info": {"PERIOD": "202501", "CURPERIOD": "202501"},
            "init": {},
            "start_period": "202501",
        }
        payload = JdyAdapter().build_payload(ledger, {
            "companyName": "某公司", "standardAuto": True,
            "accountStandard": "SMALL_BUSINESS", "vatType": "SMALL_SCALE"})
        by_code = {s["code"]: s for s in payload.subjects}
        self.assertIs(by_code["140301"]["quantityAccounting"], True)
        self.assertNotIn("unit", by_code["140301"])
        self.assertIs(by_code["1403"]["quantityAccounting"], False)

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
            "收入": "收入",
            "费用": "费用",
            "支出": "支出",
            "净资产": "净资产",
        }
        for raw, expected in cases.items():
            self.assertEqual(subject_group(raw), expected, f"{raw}（非政府会计）")

    def test_政府会计类别后缀规则仅政府会计生效(self):
        """后缀规则与投资收益/其他收益仅在 government=True 时启用。

        回归（山东问云小企业账套）：期间费用(65)/营业收入(4)/其他收益(10) 以前落「损益」，
        若全局生效会落成费用/收入，导致新建子科目类型错误、小企业期末结转漏科目。
        """
        non_gov = {
            "期间费用": "损益",
            "营业收入": "损益",
            "其他收益": "损益",
            "投资收益": "损益",
            "财政拨款收入": "损益",
            "业务活动费用": "损益",
        }
        for raw, expected in non_gov.items():
            self.assertEqual(subject_group(raw), expected, f"{raw}（默认非政府会计）")
            self.assertEqual(subject_group(raw, government=False), expected, f"{raw}（显式非政府会计）")
        # clean_subjects 默认 government=False：小企业账套类别保持原口径
        row = dict(ACCOUNT_ROW, number="6602", name="管理费用", groupName="期间费用")
        self.assertEqual(clean_subjects([row], {})[0]["type"], "损益")
        self.assertEqual(clean_subjects([row], {}, government=True)[0]["type"], "费用")

        gov = {
            "期间费用": "费用",
            "营业收入": "收入",
            "其他收益": "收入",
            "投资收益": "收入",
            "财政拨款收入": "收入",
            "事业收入": "收入",
            "业务活动费用": "费用",
            "单位管理费用": "费用",
            "事业支出": "支出",
            "净资产": "净资产",
            "预算收入": "损益",  # 预算类别不迁移，政府会计下兜底仍不当成收入
        }
        for raw, expected in gov.items():
            self.assertEqual(subject_group(raw, government=True), expected, f"{raw}（政府会计）")

    def test_科目类别归一后写入清洗结果(self):
        row = dict(ACCOUNT_ROW, number="142001", name="枫树", groupName="农业资产")
        out = clean_subjects([row], {})
        self.assertEqual(out[0]["type"], "非流动资产")

    def test_政府会计识别(self):
        """政府会计（财务会计 + 预算会计）不再拦不支持：科目类别含「预算」或存在预算科目即判定。"""
        gov_classes = [{"name": n} for n in ("资产", "负债", "净资产", "收入", "费用", "预算")]
        self.assertTrue(is_government_accounting(gov_classes, []))
        self.assertTrue(is_government_accounting([{"name": "资产"}], [{"number": "8001", "groupName": "预算结余"}]))
        self.assertFalse(is_government_accounting([{"name": "资产"}], [{"number": "1001", "groupName": "流动资产"}]))

    def test_政府会计与非企业准则不误判(self):
        for names in (("资产", "负债", "所有者权益", "成本", "损益"), ("资产", "负债", "权益", "成本", "损益")):
            classes = [{"name": n} for n in names]
            self.assertFalse(is_government_accounting(classes, [{"groupName": "流动资产"}]))
        self.assertFalse(is_government_accounting([{"name": "资产"}], [{"groupName": "农业资产"}]))

    def test_准则识别_政府会计(self):
        cls = lambda *names: [{"name": n} for n in names]
        gov = cls("资产", "负债", "净资产", "收入", "费用", "预算")
        self.assertEqual(detect_standard(gov, []), "GOVERNMENT")
        # 类别表没有「预算」但科目表存在预算科目时同样识别为 GOVERNMENT
        self.assertEqual(detect_standard(cls("资产", "负债", "净资产", "收入", "费用"), [], has_budget_subjects=True),
                         "GOVERNMENT")
        # 候选字段文本明确政府会计制度
        self.assertEqual(detect_standard([], [], {"accountStandard": "政府会计制度"}), "GOVERNMENT")

    def test_政府会计排除预算科目并归一类别(self):
        """只迁财务会计：groupName 以「预算」开头的预算科目一律剔除，财务会计类别按服务端口径归一。"""
        rows = [
            dict(ACCOUNT_ROW, id="a1", number="1001", name="库存现金"),
            dict(ACCOUNT_ROW, id="a2", number="4001", name="财政拨款收入", groupName="财政拨款收入"),
            dict(ACCOUNT_ROW, id="a3", number="5001", name="业务活动费用", groupName="业务活动费用"),
            dict(ACCOUNT_ROW, id="a4", number="3001", name="累计盈余", groupName="净资产"),
            dict(ACCOUNT_ROW, id="a5", number="6001", name="财政拨款预算收入", groupName="预算收入"),
            dict(ACCOUNT_ROW, id="a6", number="7001", name="行政支出", groupName="预算支出"),
            dict(ACCOUNT_ROW, id="a7", number="8001", name="资金结存", groupName="预算结余"),
        ]
        out = clean_subjects(rows, {}, government=True)
        self.assertEqual([s["code"] for s in out], ["1001", "4001", "5001", "3001"])
        types = {s["code"]: s["type"] for s in out}
        self.assertEqual(types["4001"], "收入")
        self.assertEqual(types["5001"], "费用")
        self.assertEqual(types["3001"], "净资产")
        self.assertEqual(budget_subject_codes(rows), {"6001", "7001", "8001"})

    def test_非政府账套类别不启用政府会计后缀规则(self):
        """adapter 仅在识别为政府会计时启用后缀规则；小企业期间费用仍为损益。"""
        accounts = [
            dict(ACCOUNT_ROW, id="a1", number="1001", name="库存现金"),
            dict(ACCOUNT_ROW, id="a2", number="6602", name="管理费用", groupName="期间费用"),
            dict(ACCOUNT_ROW, id="a3", number="6051", name="其他收益", groupName="其他收益"),
        ]
        ledger = {
            "accounts": accounts,
            "acct_classes": [{"name": n} for n in ("资产", "负债", "所有者权益", "成本", "损益")],
            "vouchers": [{"voucherNo": "记-1", "date": "2025-01-31", "explanation": "测试", "entries": [
                {"accountName": "6602 管理费用", "dc": 1, "amount": "10"},
                {"accountName": "1001 库存现金", "dc": -1, "amount": "10"},
            ]}],
            "balances": [],
            "info": {"PERIOD": "202501"},
            "init": {},
            "start_period": "202501",
        }
        payload = JdyAdapter().build_payload(ledger, {
            "companyName": "某小企业", "standardAuto": True, "accountStandard": "SMALL_BUSINESS"})
        self.assertEqual(payload.account_standard, "SMALL_BUSINESS")
        types = {s["code"]: s["type"] for s in payload.subjects}
        self.assertEqual(types, {"1001": "流动资产", "6602": "损益", "6051": "损益"})
        self.assertIsNone(payload.notice)
        self.assertEqual(payload.warnings, [])

    def test_手动选择政府会计时也启用政府类别规则(self):
        """standardAuto=false 手动选 GOVERNMENT：即使自动识别未命中，类别后缀规则也要生效。"""
        accounts = [
            dict(ACCOUNT_ROW, id="a1", number="1001", name="库存现金"),
            dict(ACCOUNT_ROW, id="a2", number="4001", name="财政拨款收入", groupName="财政拨款收入"),
            dict(ACCOUNT_ROW, id="a3", number="4602", name="投资收益", groupName="投资收益"),
            dict(ACCOUNT_ROW, id="a4", number="5001", name="业务活动费用", groupName="业务活动费用"),
        ]
        # 科目类别不带「预算」、也没有预算科目：自动识别不是 GOVERNMENT
        ledger = {
            "accounts": accounts,
            "acct_classes": [{"name": n} for n in ("资产", "负债", "净资产", "收入", "费用")],
            "vouchers": [{"voucherNo": "记-1", "date": "2025-01-31", "explanation": "测试", "entries": [
                {"accountName": "1001 库存现金", "dc": 1, "amount": "10"},
                {"accountName": "4001 财政拨款收入", "dc": -1, "amount": "10"},
            ]}],
            "balances": [],
            "info": {"PERIOD": "202501"},
            "init": {},
            "start_period": "202501",
        }
        payload = JdyAdapter().build_payload(ledger, {
            "companyName": "某行政单位", "standardAuto": False, "accountStandard": "GOVERNMENT"})
        self.assertEqual(payload.account_standard, "GOVERNMENT")
        self.assertEqual(payload.to_push_body()["accountStandard"], "GOVERNMENT")
        self.assertEqual({s["code"]: s["type"] for s in payload.subjects},
                         {"1001": "流动资产", "4001": "收入", "4602": "收入", "5001": "费用"})
        self.assertEqual(payload.notice, "已迁移财务会计，预算会计未迁移")
        self.assertEqual(payload.warnings, [])
        self.assertEqual(payload.skipped_voucher_nos, [])

        # 对照：手动选非政府会计准则时，后缀规则仍不启用
        non_gov_ledger = {
            "accounts": [
                dict(ACCOUNT_ROW, id="b1", number="1001", name="库存现金"),
                dict(ACCOUNT_ROW, id="b2", number="6602", name="管理费用", groupName="期间费用"),
                dict(ACCOUNT_ROW, id="b3", number="6051", name="其他收益", groupName="其他收益"),
            ],
            "acct_classes": [{"name": n} for n in ("资产", "负债", "所有者权益", "成本", "损益")],
            "vouchers": ledger["vouchers"],
            "balances": [],
            "info": {"PERIOD": "202501"},
            "init": {},
            "start_period": "202501",
        }
        non_gov = JdyAdapter().build_payload(non_gov_ledger, {
            "companyName": "某小企业", "standardAuto": False, "accountStandard": "SMALL_BUSINESS"})
        self.assertEqual(non_gov.account_standard, "SMALL_BUSINESS")
        self.assertEqual({s["code"]: s["type"] for s in non_gov.subjects},
                         {"1001": "流动资产", "6602": "损益", "6051": "损益"})
        self.assertIsNone(non_gov.notice)
        self.assertEqual(non_gov.warnings, [])

    def test_科目现金流项目名(self):
        """科目行带出的现金流量项目名以英文键 cashFlowInName / cashFlowOutName 透传。"""
        row = dict(ACCOUNT_ROW, number="1001", name="库存现金",
                   cashFlowInName="收到的现金", cashFlowOutName="支付的现金")
        out = clean_subjects([row], {})
        self.assertEqual(out[0]["cashFlowInName"], "收到的现金")
        self.assertEqual(out[0]["cashFlowOutName"], "支付的现金")
        # 空项目名不写字段
        row2 = dict(ACCOUNT_ROW, number="1002", cashFlowInName="", cashFlowOutName="  ")
        out2 = clean_subjects([row2], {})
        self.assertNotIn("cashFlowInName", out2[0])
        self.assertNotIn("cashFlowOutName", out2[0])

    def test_凭证剔除预算分录保留财务会计分录(self):
        """政府会计凭证逐条丢弃引用预算科目的分录（按 accountName 的科目编码对应科目表判断）。"""
        row = {
            "voucherNo": "记-1", "date": "2025-01-31", "explanation": "拨款", "userName": "陈",
            "entries": [
                {"accountName": "1001 库存现金", "dc": 1, "amount": "1000"},
                {"accountName": "4001 财政拨款收入", "dc": -1, "amount": "1000"},
                {"accountName": "6001_01_001 财政拨款预算收入_基本支出", "dc": 1, "amount": "1000"},
                {"accountName": "8001_01 资金结存_零余额账户", "dc": -1, "amount": "1000"},
            ],
        }
        skipped = []
        out = clean_vouchers([row], {"6001", "8001"}, skipped)
        self.assertEqual(skipped, [])  # 部分分录为预算分录：只丢分录，不跳过整张
        self.assertEqual([vo["科目"] for vo in out],
                         ["1001 库存现金", "4001 财政拨款收入"])
        self.assertEqual(out[0]["借方金额"], 1000.0)
        self.assertEqual(out[1]["贷方金额"], 1000.0)

    def test_整张凭证全为预算分录则跳过并记录凭证号(self):
        rows = [
            {"voucherNo": "记-1", "date": "2025-01-31", "explanation": "财务会计凭证", "entries": [
                {"accountName": "1001 库存现金", "dc": 1, "amount": "100"},
                {"accountName": "4001 财政拨款收入", "dc": -1, "amount": "100"},
            ]},
            {"voucherNo": "记-2", "date": "2025-01-31", "explanation": "纯预算凭证", "entries": [
                {"accountName": "6001_01 财政拨款预算收入_基本支出", "dc": 1, "amount": "100"},
                {"accountName": "8001 资金结存", "dc": -1, "amount": "100"},
            ]},
            {"voucherNo": "3", "date": "2025-02-28", "explanation": "纯预算凭证", "entries": [
                {"accountName": "7001 行政支出", "dc": 1, "amount": "50"},
            ]},
        ]
        skipped = []
        out = clean_vouchers(rows, {"6001", "7001", "8001"}, skipped)
        self.assertEqual([vo["凭证字号"] for vo in out], ["记-1", "记-1"])
        self.assertEqual([vo["科目"] for vo in out], ["1001 库存现金", "4001 财政拨款收入"])
        self.assertEqual(skipped, ["记-2", "记-3"])
        # 不传预算科目编码时保持原行为（向后兼容）
        self.assertEqual(len(clean_vouchers(rows)), 5)

    def test_期初跳过预算科目行(self):
        def row(number, name, begin, **kw):
            return dict({"number": number, "name": name, "dcType": "借", "itemId": "0",
                         "beginBalance": begin, "beginBalanceFor": begin, "cur": "RMB",
                         "ytdDebit": "0", "ytdCredit": "0", "ytdBeginBalance": begin}, **kw)
        rows = [
            row("1001", "库存现金", "100"),
            row("6001", "财政拨款预算收入", "200"),
            {"number": "8001", "name": "资金结存", "dcType": "借", "itemId": "0",
             "beginBalance": "300", "cur": "RMB", "detail": 0,
             "child": [dict(row("800101", "资金结存_零余额", "300"), detail=1)]},
        ]
        out = clean_balances(rows, {"6001", "8001", "800101"})
        self.assertEqual([x["code"] for x in out], ["1001"])
        self.assertEqual(out[0]["beginBalance"], 100.0)

    def test_清洗后仍引用预算科目则校验告警(self):
        vouchers = [{"凭证字号": "记-9", "科目": "6001_01 财政拨款预算收入_基本支出"}]
        self.assertEqual(residual_budget_vouchers(vouchers, {"6001"}), ["记-9"])
        self.assertEqual(residual_budget_vouchers([{"凭证字号": "记-1", "科目": "1001 库存现金"}], {"6001"}), [])

    def test_政府会计_build_payload只推财务会计(self):
        """adapter 推送 GOVERNMENT 准则，科目/凭证/期初均已剔除预算会计，并带出提示与告警。"""
        accounts = [
            dict(ACCOUNT_ROW, id="a1", number="1001", name="库存现金",
                 cashFlowInName="收到的现金", cashFlowOutName="支付的现金"),
            dict(ACCOUNT_ROW, id="a2", number="4001", name="财政拨款收入", groupName="财政拨款收入"),
            dict(ACCOUNT_ROW, id="a3", number="5001", name="业务活动费用", groupName="业务活动费用"),
            dict(ACCOUNT_ROW, id="a4", number="3001", name="累计盈余", groupName="净资产"),
            dict(ACCOUNT_ROW, id="a5", number="6001", name="财政拨款预算收入", groupName="预算收入"),
            dict(ACCOUNT_ROW, id="a6", number="8001", name="资金结存", groupName="预算结余"),
            dict(ACCOUNT_ROW, id="a7", number="4602", name="投资收益", groupName="投资收益"),
        ]
        voucher_rows = [
            {"voucherNo": "记-1", "date": "2025-01-31", "explanation": "混合", "entries": [
                {"accountName": "1001 库存现金", "dc": 1, "amount": "100"},
                {"accountName": "4001 财政拨款收入", "dc": -1, "amount": "100"},
                {"accountName": "6001_01 财政拨款预算收入_基本支出", "dc": 1, "amount": "100"},
                {"accountName": "8001 资金结存", "dc": -1, "amount": "100"},
            ]},
            {"voucherNo": "记-2", "date": "2025-01-31", "explanation": "纯预算", "entries": [
                {"accountName": "6001 财政拨款预算收入", "dc": 1, "amount": "20"},
                {"accountName": "8001 资金结存", "dc": -1, "amount": "20"},
            ]},
        ]
        balances = [
            {"number": "1001", "name": "库存现金", "dcType": "借", "itemId": "0",
             "beginBalance": "10", "cur": "RMB", "ytdDebit": "0", "ytdCredit": "0", "ytdBeginBalance": "10"},
            {"number": "6001", "name": "财政拨款预算收入", "dcType": "贷", "itemId": "0",
             "beginBalance": "50", "cur": "RMB", "ytdDebit": "0", "ytdCredit": "0", "ytdBeginBalance": "50"},
        ]
        ledger = {
            "accounts": accounts,
            "acct_classes": [{"name": n} for n in ("资产", "负债", "净资产", "收入", "费用", "预算")],
            "vouchers": voucher_rows,
            "balances": balances,
            "info": {"PERIOD": "202501", "CURPERIOD": "202501"},
            "init": {},
            "start_period": "202501",
        }
        payload = JdyAdapter().build_payload(ledger, {
            "companyName": "某行政单位", "standardAuto": True,
            "accountStandard": "SMALL_BUSINESS", "vatType": "SMALL_SCALE"})
        self.assertEqual(payload.account_standard, "GOVERNMENT")
        self.assertEqual([s["code"] for s in payload.subjects], ["1001", "4001", "5001", "3001", "4602"])
        self.assertEqual(payload.subjects[0]["cashFlowInName"], "收到的现金")
        self.assertEqual(payload.subjects[0]["cashFlowOutName"], "支付的现金")
        self.assertEqual({s["code"]: s["type"] for s in payload.subjects},
                         {"1001": "流动资产", "4001": "收入", "5001": "费用", "3001": "净资产", "4602": "收入"})
        self.assertEqual(len(payload.vouchers), 2)
        self.assertEqual([v["科目"] for v in payload.vouchers], ["1001 库存现金", "4001 财政拨款收入"])
        self.assertEqual([b["code"] for b in payload.balances], ["1001"])
        self.assertEqual(payload.skipped_voucher_nos, ["记-2"])
        self.assertEqual(payload.notice,
                         "已迁移财务会计，预算会计未迁移（剔除预算科目 2 个，剔除预算分录 4 条）")
        self.assertTrue(any("记-2" in w for w in payload.warnings))
        body = payload.to_push_body()
        self.assertEqual(body["accountStandard"], "GOVERNMENT")
        self.assertEqual(body["enableDate"], "2025-01-01")
        self.assertNotIn("warnings", body)
        self.assertNotIn("notice", body)
        self.assertNotIn("skippedVoucherNos", body)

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
        # 来源页签随行推送：服务端据此拦截误投进发票的费用小票
        self.assertEqual(vo["feature"], 1)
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

    def test_发票清洗_费用小票不当进项(self):
        """精斗云「费用小票」（feature 3，如海关缴款书）不迁移：纷析云发票只有销项/进项两类。"""
        fee_row = {"feature": 3, "number": "29252026100004460", "date": "2026-08-21",
                   "type": 20, "cateGory": 20, "status": 1, "customName": "海关",
                   "amount": "112334.04", "taxAmount": "", "totalAmount": "112334.04",
                   "entry": [{"name": "关税", "amount": "112334.04", "taxAmount": "0"}]}
        self.assertEqual(clean_invoices([fee_row]), [])

    def test_发票拉取_三个页签都拉取(self):
        """三个页签共用一个接口：销项/进项/费用小票都要拉，再按 feature 分流。"""
        calls = []

        class FakeClient:
            def invoices(self, feature, from_date, to_date, page=1, page_size=100):
                calls.append(feature)
                return {"rows": [], "totalPage": 1}

        load_all_invoices(FakeClient(), "20260101", "20260131")
        self.assertEqual(calls, [1, 2, 3])

    def test_发票拉取_单方向失败不阻断其他方向(self):
        """一个页签接口报错只丢该方向的数据，原因进 errors，其他方向照常返回。"""
        class FlakyClient:
            def invoices(self, feature, from_date, to_date, page=1, page_size=100):
                if feature == 2:
                    raise BridgeError("进项页签 502")
                return {"rows": [{"feature": feature, "number": f"N{feature}", "date": "2026-01-01"}],
                        "totalPage": 1}

        errors: list[str] = []
        rows = load_all_invoices(FlakyClient(), "20260101", "20260131", errors=errors)
        self.assertEqual([r["number"] for r in rows], ["N1", "N3"])
        self.assertEqual(len(errors), 1)
        self.assertIn("进项页签", errors[0])

    def test_发票拉取_会话失效仍向上抛(self):
        class ExpiredClient:
            def invoices(self, feature, from_date, to_date, page=1, page_size=100):
                raise SessionError("会话过期")

        with self.assertRaises(SessionError):
            load_all_invoices(ExpiredClient(), "20260101", "20260131", errors=[])

    def test_费用小票清洗_迁费用单据(self):
        """费用小票（feature 3）迁纷析云费用单据：样例取自齐鑫账套实测行。"""
        row = {"feature": 3, "number": "292520261000044607", "code": "L01", "date": "2026-08-21",
               "type": 17, "cateGory": 0, "status": 1, "customName": "", "passenger": "",
               "amount": "0", "taxAmount": "112334.04", "totalAmount": "112334.04",
               "taxRate": "100", "deducted": True,
               "remark": "一般贸易照章征税2026-8-21交易流水号2026082100007812",
               "voucherNo": "202608 记-5", "yearPeriod": 202608, "entry": []}
        out = clean_expenses([row])
        self.assertEqual(len(out), 1)
        vo = out[0]
        self.assertEqual(vo["billNumber"], "292520261000044607")
        self.assertEqual(vo["billDate"], "2026-08-21")
        self.assertEqual(vo["reason"], "海关缴款书")
        # 费用类型/结算方式来源没有，客户端不臆造，交服务端兜底
        self.assertNotIn("expenseTypeName", vo)
        self.assertNotIn("expenseSettlementName", vo)
        self.assertEqual(vo["amountIncludingTax"], 112334.04)
        self.assertEqual(vo["deductibleTax"], 112334.04)
        self.assertEqual(vo["voucherPeriod"], "202608")
        self.assertEqual(vo["voucherNo"], "记-5")
        self.assertIn("发票代码L01", vo["note"])
        self.assertIn("税率100%", vo["note"])

    def test_费用小票清洗_不可抵扣或票种未知(self):
        row = {"feature": 3, "number": "A9", "date": "2026-08-21", "type": 99,
               "amount": "0", "taxAmount": "13", "totalAmount": "113", "deducted": False,
               "remark": "出租车票"}
        out = clean_expenses([row])
        self.assertEqual(out[0]["deductibleTax"], 0.0)
        # 票种不在字典里时用备注当事由，且不再重复进 note
        self.assertEqual(out[0]["reason"], "出租车票")
        self.assertNotIn("出租车票", out[0].get("note", ""))

    def test_费用小票清洗_可抵税额不超含税额且跳过无效行(self):
        over = {"feature": 3, "number": "A1", "date": "2026-08-21",
                "amount": "100", "taxAmount": "130", "totalAmount": "100"}
        no_number = {"feature": 3, "number": "", "date": "2026-08-21", "totalAmount": "100"}
        zero = {"feature": 3, "number": "A2", "date": "2026-08-21", "totalAmount": "0"}
        skipped: list[str] = []
        out = clean_expenses([over, no_number, zero], skipped)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["deductibleTax"], 100.0)
        # 跳过的行必须留下原因，不能再静默丢
        self.assertEqual(len(skipped), 2)
        self.assertTrue(any("缺少票号" in s for s in skipped))
        self.assertTrue(any("价税合计非正" in s for s in skipped))
        # 销项/进项行不进费用单据
        self.assertEqual(clean_expenses([{"feature": 2, "number": "B1", "date": "2026-08-21",
                                          "totalAmount": "100"}]), [])

    def test_费用小票清洗_可抵税额优先取手填deduction(self):
        """列表里「可抵扣税额」列是用户手填的 deduction，有值时优先于税额 taxAmount。"""
        row = {"feature": 3, "number": "A3", "date": "2026-08-21", "type": 99,
               "amount": "100", "taxAmount": "13", "deduction": "9.5",
               "totalAmount": "113", "deducted": True}
        out = clean_expenses([row])
        self.assertEqual(out[0]["deductibleTax"], 9.5)

    def test_费用小票清洗_价税合计缺失回退不含税金额(self):
        """价税合计为空时退 amount；两者都没有才跳过（此前 _num 恒 0 导致回退分支死掉）。"""
        row = {"feature": 3, "number": "A4", "date": "2026-08-21",
               "amount": "88.5", "totalAmount": "", "taxAmount": ""}
        skipped: list[str] = []
        out = clean_expenses([row], skipped)
        self.assertEqual(out[0]["amountIncludingTax"], 88.5)
        self.assertEqual(skipped, [])

    def test_发票清洗_凭证字号带期间前缀(self):
        # 实测：发票 voucherNo 与日记账同格式「202611 记-1」，期间前缀必须拆掉再回链
        row = {"feature": 2, "electCode": "26352000002785939726", "date": "2026-11-05",
               "status": 1, "amount": "100", "taxAmount": "13", "totalAmount": "113",
               "voucherNo": "202611 记-1", "yearPeriod": 202611}
        out = clean_invoices([row])
        self.assertEqual(out[0]["voucherPeriod"], "202611")
        self.assertEqual(out[0]["voucherNo"], "记-1")

    def test_推送体带费用单据(self):
        """费用小票不在发票里、也不丢：build_payload 收 expenses 并随推送体发送。"""
        ledger = {
            "accounts": [dict(ACCOUNT_ROW, id="a1", number="1001", name="库存现金"),
                         dict(ACCOUNT_ROW, id="a2", number="6601", name="销售费用", groupName="期间费用")],
            "acct_classes": [{"name": n} for n in ("资产", "负债", "所有者权益", "成本", "损益")],
            "vouchers": [VOUCHER_ROW],
            "balances": [],
            "invoices": [],
            "expenses": [{"feature": 3, "number": "292520261000044607", "date": "2026-08-21",
                          "type": 17, "code": "L01", "amount": "0", "taxAmount": "112334.04",
                          "totalAmount": "112334.04", "taxRate": "100", "deducted": True,
                          "remark": "一般贸易照章征税", "voucherNo": "202608 记-5", "yearPeriod": 202608}],
            "info": {"PERIOD": "202501", "CURPERIOD": "202501"},
            "init": {},
            "start_period": "202501",
        }
        payload = JdyAdapter().build_payload(ledger, {
            "companyName": "某公司", "standardAuto": True,
            "accountStandard": "SMALL_BUSINESS", "vatType": "SMALL_SCALE"})
        self.assertEqual(len(payload.expenses), 1)
        self.assertEqual(payload.invoices, [])
        body = payload.to_push_body()
        self.assertEqual(body["expenses"][0]["billNumber"], "292520261000044607")
        self.assertEqual(body["expenses"][0]["reason"], "海关缴款书")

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
