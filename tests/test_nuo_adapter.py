"""诺诺云代账适配器自检：清洗映射 + 假客户端全链路（登录→机构→账套→载荷）。

运行：python3 -m unittest tests.test_nuo_adapter -v
"""
import os
import tempfile
import unittest

from fxy_bridge.core.errors import BridgeError
from fxy_bridge.platforms.nuo.adapter import NuoAdapter
from fxy_bridge.platforms.nuo.mapper import (
    build_aux_index,
    clean_asset_types,
    clean_assets,
    clean_balances,
    clean_cashier_accounts,
    clean_invoices,
    clean_journals,
    clean_subjects,
    clean_vouchers,
    load_all_vouchers,
)

# 测试隔离：会话/凭据落盘改到临时目录，避免污染真实存储
os.environ.setdefault("FXY_DATA_DIR", tempfile.mkdtemp(prefix="fxy-test-"))
os.environ.setdefault("FXY_CREDENTIAL_FILE", os.path.join(os.environ["FXY_DATA_DIR"], "credentials.json"))
os.environ.setdefault("FXY_SESSION_FILE", os.path.join(os.environ["FXY_DATA_DIR"], "fxy-session.json"))
os.environ["NUO_SESSION_FILE"] = os.path.join(os.environ["FXY_DATA_DIR"], "nuo-session.json")

SUBJECT_ROW = {
    "subjectId": "s1001", "subjectType": 1, "subjectName": "库存现金", "subjectCode": "1001",
    "parentId": "0", "isLeaf": True, "balanceDer": "借", "isQuantity": False, "unit": "",
    "isAuxiliary": False, "auxiliaryTypes": [], "currencys": [],
}

VOUCHER_ROW = {
    "voucherId": "v1", "voucherCode": 1, "voucherTypeCode": "记", "voucherDate": "2026-09-30",
    "voucherCreator": "admin", "auditor": "",
    "lines": [
        {"summary": "销售收入", "subjectCode": "6001", "subjectName": "主营业务收入",
         "debitAmt": 0.0, "creditAmt": 100.0, "auxGroupRelation": ""},
        {"summary": "销售收入", "subjectCode": "1122", "subjectName": "应收账款",
         "debitAmt": 100.0, "creditAmt": 0.0, "auxGroupRelation": "t_cust:c_acme"},
    ],
}

ASSET_TYPE_ROW = {
    "assetTypeId": "t1", "assetTypeCode": "02", "assetTypeName": "电子设备",
    "ageLimit": 36, "depreciationMethod": 0, "remainingRatio": 5.0,
    "fixedAssetSubject": "s1601", "depreciationSubject": "s1602",
    "costSubject": "s5602", "taxSubject": "s2221", "clearSubject": "s1606",
}

ASSET_CARD_ROW = {
    "fixedAssetId": "a1", "assetCode": "000001", "assetName": "笔记本",
    "assetTypeId": "t1", "buyDate": 202401, "addDate": 202601, "isInit": 1,
    "originalValue": 10000.0, "tax": 0.0, "taxTotal": 10000.0,
    "depreciationMethod": 1, "ageLimit": 36, "remainingRatio": 5.0,
    "totalDepreciate": 3166.67, "monthDepreciate": 263.89, "netWorth": 6833.33,
    "isClear": 0, "isStop": 0, "useDeptId": "d1",
    "fixedAssetSubject": "s1601", "depreciationSubject": "s1602",
    "costSubject": "s5602", "clearSubject": "s1606", "taxSubject": "s2221",
    "remark": "",
}

INVOICE_ROW = {
    "invoiceId": "i1", "invoiceCode": "", "invoiceNumber": "24332000000256108492",
    "issueDate": "2024-08-01", "supplierName": "浙江爱信诺航天信息技术有限公司",
    "amt": 339.62, "tax": 20.38, "effectiveTax": 0.0, "invoiceType": "bs", "gxState": 0,
}

CASHIER_ACCOUNT_ROW = {
    "bankInfoSettingsId": "c1", "accountNumber": "0001", "accountName": "基本户",
    "accountType": 1, "bankAccount": "6222020202020202", "subjectId": "s1002",
    "currencyCode": "CNY", "status": 1,
}

JOURNAL_ROWS = [
    {"dailyBookId": "j0", "dataType": 1, "subjectId": "s1002", "bookDate": "2026-09",
     "summary": "期初余额", "balanceAmt": 1000.0},
    {"dailyBookId": "j1", "dataType": 2, "subjectId": "s1002", "bookDate": "2026-09-05",
     "summary": "收款", "debitAmt": 500.0, "creditAmt": 0.0, "currentUnit": "甲公司",
     "voucherCode": "202609 记-1", "transNo": "SN001", "remark": ""},
    {"dailyBookId": "j2", "dataType": 2, "subjectId": "s1002", "bookDate": "2026-09-06",
     "summary": "付款", "debitAmt": 0.0, "creditAmt": 200.0},
    {"dataType": 3, "summary": "合计"},
]


class NuoMapperTest(unittest.TestCase):
    def test_科目清洗透传类别与借贷方向(self):
        out = clean_subjects([SUBJECT_ROW])
        self.assertEqual(out[0]["code"], "1001")
        self.assertEqual(out[0]["name"], "库存现金")
        self.assertEqual(out[0]["type"], "资产")
        self.assertEqual(out[0]["balanceDirection"], "借")

    def test_未知科目类别按损益兜底(self):
        out = clean_subjects([dict(SUBJECT_ROW, subjectType=9)])
        self.assertEqual(out[0]["type"], "损益")
        self.assertIs(out[0]["quantityAccounting"], False)

    def test_辅助核算类别归一并数量核算带单位(self):
        row = dict(SUBJECT_ROW, subjectCode="1405", isAuxiliary=True,
                   auxiliaryTypes=[{"auxiliaryTypeName": "存货"}, {"auxiliaryTypeName": "员工"}],
                   isQuantity=True, unit="个")
        out = clean_subjects([row])
        self.assertEqual(out[0]["auxiliaryAccounting"], "存货/职员")
        self.assertIs(out[0]["quantityAccounting"], True)
        self.assertEqual(out[0]["unit"], "个")

    def test_外币科目排除人民币(self):
        row = dict(SUBJECT_ROW, subjectCode="1002", isCurrency=True,
                   currencys=[{"currencyCode": "CNY"}, {"currencyCode": "USD"}])
        out = clean_subjects([row])
        self.assertEqual(out[0]["currencyAccounting"], "USD")

    def test_期初只取末级并合并数量外币(self):
        amounts = [
            {"subjectId": "p1", "subjectCode": "1002", "subjectName": "银行存款", "balanceDer": "借",
             "initAmt": 999.0, "yearDebitAmt": 0, "yearCreditAmt": 0},
            {"subjectId": "s1", "subjectCode": "100201", "subjectName": "招商银行", "balanceDer": "借",
             "initAmt": 100.5, "yearDebitAmt": 20.0, "yearCreditAmt": 10.0},
        ]
        qty = [{"subjectId": "s1", "initAmt": 3.0}]
        cy = [{"subjectId": "s1", "cyList": [{"currencyCode": "USD", "initAmt": 15.0}]}]
        out = clean_balances(amounts, {"s1"}, qty, cy)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["code"], "100201")
        self.assertEqual(out[0]["beginBalance"], 100.5)
        self.assertEqual(out[0]["yearTotalDebit"], 20.0)
        self.assertEqual(out[0]["yearTotal"], 0.0)   # yearInitAmt 缺失时为 0
        self.assertEqual(out[0]["beginQuantity"], 3.0)
        self.assertEqual(out[0]["currency"], "USD")
        self.assertEqual(out[0]["originalCurrency"], 15.0)

    def test_凭证逐行摘要与辅助核算重建(self):
        aux = build_aux_index({"t_cust": [{"auxiliaryId": "c_acme", "auxiliaryCode": "0001",
                                           "auxiliaryName": "甲公司"}]},
                              {"t_cust": "客户"})
        out = clean_vouchers([VOUCHER_ROW], aux, {"1122": ["客户"]})
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["凭证字号"], "记-1")
        self.assertEqual(out[0]["日期"], "2026-09-30")
        self.assertEqual(out[0]["科目"], "6001 主营业务收入")
        self.assertEqual(out[0]["贷方金额"], 100.0)
        self.assertNotIn("借方金额", out[0])
        # 辅助核算：编码在左、名称在右，服务端按类目顺序取位
        self.assertEqual(out[1]["科目"], "1122_0001 应收账款_甲公司")
        self.assertEqual(out[1]["借方金额"], 100.0)

    def test_凭证数量单价(self):
        row = dict(VOUCHER_ROW, lines=[{"summary": "销售", "subjectCode": "1405", "subjectName": "库存商品",
                                        "debitAmt": 0, "creditAmt": 50.0,
                                        "quantity": 2.0, "price": 25.0, "unit": "个"}])
        out = clean_vouchers([row])
        self.assertEqual(out[0]["数量"], 2.0)
        self.assertEqual(out[0]["单价"], 25.0)

    def test_翻页拉取全量凭证(self):
        class FakeClient:
            def __init__(self):
                self.calls = 0

            def vouchers(self, account_id, begin, end, page=1, page_size=200):
                self.calls += 1
                rows = [{"voucherId": f"{page}-{i}"} for i in range(page_size)]
                if page == 2:
                    rows = rows[:5]
                return {"list": rows, "total": page_size + 5}

        client = FakeClient()
        rows = load_all_vouchers(client, "acct", "2026-01", "2026-09", page_size=200)
        self.assertEqual(len(rows), 205)
        self.assertEqual(client.calls, 2)

    def test_资产类别清洗(self):
        codes = {"s1601": "1601", "s1602": "1602"}
        rows = clean_asset_types([ASSET_TYPE_ROW, dict(ASSET_TYPE_ROW, assetTypeCode="00",
                                                       assetTypeName="")], codes)
        self.assertEqual(len(rows), 1)          # 00 无名占位类不建
        self.assertEqual(rows[0]["code"], "02")
        self.assertEqual(rows[0]["useMonth"], 36)
        self.assertEqual(rows[0]["residualRate"], 5.0)
        self.assertEqual(rows[0]["assetSubjectCode"], "1601")
        self.assertEqual(rows[0]["depreciationSubjectCode"], "1602")
        self.assertEqual(rows[0]["depreciationMethod"], "平均年限法")

    def test_资产卡片清洗(self):
        codes = {"s1601": "1601", "s1602": "1602", "s5602": "560201", "s1606": "1606", "s2221": "22210101"}
        depts = {"d1": {"id": "d1", "name": "办公室", "code": "0001"}}
        warnings = []
        rows = clean_assets([ASSET_CARD_ROW], {"t1": "02"}, depts, codes, "202609", warnings)
        self.assertEqual(len(rows), 1)
        card = rows[0]
        self.assertEqual(card["code"], "000001")
        self.assertEqual(card["assetsType"], "02")
        self.assertEqual(card["startDate"], "2024-01-01")
        self.assertEqual(card["entryDate"], "2026-09-01")
        self.assertEqual(card["originalValue"], 10000.0)
        self.assertEqual(card["totalDepreciation"], 3166.67)
        self.assertEqual(card["useMonth"], 12)          # round(3166.67 / 263.89)
        self.assertEqual(card["expectUseMonth"], 36)
        self.assertAlmostEqual(card["residualRate"], 0.05)   # 百分数转小数
        self.assertEqual(card["dept"], "办公室")
        self.assertEqual(card["assetsSubjectCode"], "1601")
        self.assertEqual(card["totalDepreciationSubjectCode"], "1602")
        self.assertEqual(card["depreciationExpenseSubjectCode"], "560201")
        self.assertTrue(card["isPeriod"])
        self.assertEqual(warnings, [])

    def test_资产卡片跳过已清理与非平均年限法(self):
        warnings = []
        rows = clean_assets([dict(ASSET_CARD_ROW, assetCode="000002", isClear=1),
                             dict(ASSET_CARD_ROW, assetCode="000003", depreciationMethod=2)],
                            {"t1": "02"}, {}, {"s1601": "1601"}, "202609", warnings)
        self.assertEqual(rows, [])
        self.assertEqual(len(warnings), 2)

    def test_进项发票清洗(self):
        warnings = []
        rows = clean_invoices([INVOICE_ROW, {"invoiceNumber": "", "issueDate": "2024-08-01"}], warnings)
        self.assertEqual(len(rows), 1)
        vo = rows[0]
        self.assertEqual(vo["type"], "IN")
        self.assertEqual(vo["feature"], 2)
        self.assertEqual(vo["invoiceNumber"], "24332000000256108492")
        self.assertEqual(vo["tradeDate"], "2024-08-01")
        self.assertEqual(vo["customerName"], "浙江爱信诺航天信息技术有限公司")
        self.assertEqual(vo["taxAmountExcluded"], 339.62)
        self.assertEqual(vo["taxAmount"], 20.38)
        self.assertEqual(vo["amount"], 360.0)
        self.assertEqual(vo["newCategory"], "数电票（增值税专用发票）")
        self.assertNotIn("invoiceCode", vo)          # 数电票代码为空串，不写空字段
        self.assertEqual(len(warnings), 1)

    def test_红冲进项票金额保持负数(self):
        rows = clean_invoices([dict(INVOICE_ROW, amt=-24274.34, tax=-3155.66)])
        self.assertEqual(rows[0]["taxAmountExcluded"], -24274.34)
        self.assertEqual(rows[0]["taxAmount"], -3155.66)
        self.assertEqual(rows[0]["amount"], -27430.0)

    def test_出纳账户清洗(self):
        rows = clean_cashier_accounts([CASHIER_ACCOUNT_ROW], {"s1002": "100201"}, {"c1": 1000.0})
        self.assertEqual(len(rows), 1)
        vo = rows[0]
        self.assertEqual(vo["code"], "0001")
        self.assertEqual(vo["name"], "基本户")
        self.assertEqual(vo["type"], "银行存款")
        self.assertEqual(vo["currency"], "RMB")
        self.assertEqual(vo["beginBalance"], 1000.0)
        self.assertEqual(vo["cardNumber"], "6222020202020202")
        self.assertEqual(vo["subjectCode"], "100201")

    def test_日记账只迁流水行并按档案归属账户(self):
        accounts = {"s1002": CASHIER_ACCOUNT_ROW}
        rows = clean_journals(JOURNAL_ROWS, 2, accounts, {"s1002": "100201"})
        self.assertEqual(len(rows), 2)          # 期初行/合计行不迁
        first = rows[0]
        self.assertEqual(first["accountCode"], "0001")
        self.assertEqual(first["accountType"], "银行存款")
        self.assertEqual(first["billDate"], "2026-09-05")
        self.assertEqual(first["digest"], "收款")
        self.assertEqual(first["debit"], 500.0)
        self.assertEqual(first["bankSerialNumber"], "SN001")
        self.assertEqual(first["oppositeAccountName"], "甲公司")
        self.assertEqual(first["voucherPeriod"], "202609")
        self.assertEqual(first["voucherNo"], "记-1")
        self.assertNotIn("credit", first)
        self.assertEqual(rows[1]["credit"], 200.0)

    def test_日记账无出纳档案时退回科目编码(self):
        rows = clean_journals(JOURNAL_ROWS, 2, {}, {"s1002": "100201"})
        self.assertEqual(rows[0]["accountCode"], "100201")
        self.assertEqual(rows[0]["accountType"], "银行存款")


class FakeNuoClient:
    """替身诺诺客户端：不触网，验证适配器编排与清洗链路。"""

    def __init__(self):
        self.account = None
        self.company_id = None
        self.user = {}
        self.saved = False

    def captcha(self):
        return b"\xff\xd8\xff"

    def login(self, account, password, vcode):
        if vcode != "1234":
            raise BridgeError("验证码错误", "2")
        self.account = account
        return {"result": "success"}

    def teams(self):
        return [{"companyId": "c1", "companyName": "测试代账机构", "companyStatus": 2},
                {"companyId": "c2", "companyName": "第二机构", "companyStatus": 2}]

    def change_company(self, company_id):
        self.company_id = str(company_id)

    def user_info(self):
        return {"realName": "测试会计", "phoneNum": "13185154756"}

    def accounts(self):
        return [{"accountId": "a1", "accountName": "测试账套", "accounting": 0}]

    def current(self, account_id):
        return {"accountName": "测试账套", "currentYear": 2026, "currentMonth": 9}

    def periods(self, account_id):
        return ["2026-09"]

    def subjects(self, account_id):
        return [SUBJECT_ROW]

    def aux_types(self, account_id):
        return [{"auxiliaryTypeId": "t_cust", "auxiliaryTypeName": "客户"}]

    def aux_items(self, account_id, aux_type_id):
        return [{"auxiliaryId": "c_acme", "auxiliaryCode": "0001", "auxiliaryName": "甲公司"}]

    def init_amounts(self, account_id):
        return [{"subjectId": "s1001", "subjectCode": "1001", "subjectName": "库存现金",
                 "balanceDer": "借", "initAmt": 1000.0, "yearDebitAmt": 0, "yearCreditAmt": 0}]

    def init_quantities(self, account_id):
        return []

    def init_currencies(self, account_id):
        return []

    def currencies(self, account_id):
        return []

    def vouchers(self, account_id, begin, end, page=1, page_size=200):
        return {"list": [VOUCHER_ROW], "total": 1} if page == 1 else {"list": [], "total": 1}

    def asset_types(self, account_id):
        return [ASSET_TYPE_ROW]

    def asset_cards(self, account_id, period, page=1, page_size=500):
        return {"fixedAssetListBOs": [ASSET_CARD_ROW], "total": "1"} if page == 1 else {"fixedAssetListBOs": [], "total": "1"}

    def asset_depts(self, account_id):
        return [{"id": "d1", "name": "办公室", "code": "0001"}]

    def invoice_period(self, account_id):
        return {"period": "2023-05", "statisticState": 0}

    def invoices(self, account_id, period, gx_state=0, page=1, page_size=200):
        if gx_state != 0 or page > 1:
            return {"list": [], "total": "1"}
        return {"list": [INVOICE_ROW], "total": "1"}

    def cashier_accounts(self, account_id):
        return [CASHIER_ACCOUNT_ROW]

    def daily_book(self, account_id, book_type, date_from, date_to, page=1, page_size=200,
                   bank_account_id=None):
        if book_type != 2 or page > 1:
            return {"dailyBookList": [], "total": 0}
        rows = [r for r in JOURNAL_ROWS if r.get("bookType", 2) == 2]
        return {"dailyBookList": JOURNAL_ROWS, "total": 2}

    def save_session(self, path):
        self.saved = True

    def load_session(self, path):
        return False

    def logout(self):
        pass


class FakeNuoAdapter(NuoAdapter):
    def __init__(self):
        super().__init__()
        self.client = FakeNuoClient()


class NuoAdapterTest(unittest.TestCase):
    def test_登录缺验证码直接报错(self):
        adapter = FakeNuoAdapter()
        with self.assertRaises(BridgeError) as ctx:
            adapter.login({"account": "u", "password": "p"})
        self.assertEqual(ctx.exception.code, "CAPTCHA_REQUIRED")

    def test_登录成功带出机构与账套服务(self):
        adapter = FakeNuoAdapter()
        me = adapter.login({"account": "13185154756", "password": "p", "vcode": "1234"})
        self.assertEqual(me["corp"]["corpName"], "测试代账机构")
        self.assertEqual(me["corp"]["userName"], "测试会计")
        self.assertEqual(me["services"]["count"], 1)
        self.assertTrue(adapter.client.saved)

    def test_机构切换(self):
        adapter = FakeNuoAdapter()
        adapter.login({"account": "u", "password": "p", "vcode": "1234"})
        corps = adapter.corps()
        self.assertEqual([c["corpId"] for c in corps["items"]], ["c1", "c2"])
        self.assertTrue(corps["items"][0]["current"])
        me = adapter.switch_corp("c2")
        self.assertEqual(me["corp"]["corpName"], "第二机构")

    def test_机构不存在报错(self):
        adapter = FakeNuoAdapter()
        adapter.login({"account": "u", "password": "p", "vcode": "1234"})
        with self.assertRaises(BridgeError) as ctx:
            adapter.switch_corp("nope")
        self.assertEqual(ctx.exception.code, "CORP_NOT_FOUND")

    def test_账套列表与载荷清洗(self):
        adapter = FakeNuoAdapter()
        adapter.login({"account": "u", "password": "p", "vcode": "1234"})
        accounts = adapter.list_accounts()
        self.assertEqual(accounts["items"][0]["acctId"], "a1")
        ledger = adapter.fetch_ledger("a1")
        payload = adapter.build_payload(ledger, {"companyName": "测试账套", "standardAuto": True})
        self.assertEqual(payload.company_name, "测试账套")
        self.assertEqual(len(payload.subjects), 1)
        self.assertEqual(len(payload.vouchers), 2)
        self.assertEqual(len(payload.balances), 1)
        self.assertEqual(payload.enable_date, "2026-09-01")

    def test_无凭证账套提示无需导入(self):
        class NoVoucher(FakeNuoClient):
            def vouchers(self, account_id, begin, end, page=1, page_size=200):
                return {"list": [], "total": 0}

        adapter = FakeNuoAdapter()
        adapter.client = NoVoucher()
        adapter.login({"account": "u", "password": "p", "vcode": "1234"})
        with self.assertRaises(BridgeError) as ctx:
            adapter.build_payload(adapter.fetch_ledger("a1"), {"companyName": "x"})
        self.assertEqual(ctx.exception.code, "EMPTY_VOUCHERS")


if __name__ == "__main__":
    unittest.main()


class NuoPaginationTest(unittest.TestCase):
    """分页边界：进项发票按 gxState 独立计数、日记账首窗也要翻页、凭证查到当前月份+3。"""

    def test_进项发票每个状态独立翻页(self):
        class Client(FakeNuoClient):
            def invoices(self, account_id, period, gx_state=0, page=1, page_size=200):
                total = {0: 400, 1: 500, 2: 0}[gx_state]
                start = (page - 1) * 200
                rows = [{"invoiceCode": "", "invoiceNumber": f"{gx_state}-{i}", "issueDate": "2024-01-01"}
                        for i in range(start, min(start + 200, total))]
                return {"list": rows, "total": str(total)}

        adapter = FakeNuoAdapter()
        adapter.client = Client()
        out = adapter._fetch_invoices("acct")
        self.assertEqual(len(out["invoices"]), 900)

    def test_日记账首窗超过一页也全量拉取(self):
        class Client(FakeNuoClient):
            def cashier_accounts(self, account_id):
                return [CASHIER_ACCOUNT_ROW]

            def daily_book(self, account_id, book_type, date_from, date_to, page=1, page_size=200,
                           bank_account_id=None):
                if book_type != 2 or date_from != "20260901":
                    return {"dailyBookList": [], "total": 0}
                start = (page - 1) * page_size
                rows = [{"dataType": 2, "subjectId": "s1002", "bookDate": "2026-09-01",
                         "summary": f"r{i}", "debitAmt": 1.0}
                        for i in range(start, min(start + page_size, 250))]
                return {"dailyBookList": rows, "total": 250}

        adapter = FakeNuoAdapter()
        adapter.client = Client()
        out = adapter._fetch_cashier("acct", "2026-09", "2026-09")
        flows = [r for r in out["journals"] if str(r.get("dataType")) == "2"]
        self.assertEqual(len(flows), 250)

    def test_凭证查询覆盖当前月份后三个月(self):
        captured = {}

        class Client(FakeNuoClient):
            def vouchers(self, account_id, begin, end, page=1, page_size=200):
                captured["end"] = end
                return {"list": [VOUCHER_ROW], "total": 1} if page == 1 else {"list": [], "total": 1}

            def current(self, account_id):
                return {"currentYear": 2026, "currentMonth": 9}

            def periods(self, account_id):
                return ["2022-03", "2026-09"]

        adapter = FakeNuoAdapter()
        adapter.client = Client()
        adapter.fetch_ledger("acct")
        self.assertEqual(captured["end"], "2026-12")


class NuoRouteTest(unittest.TestCase):
    """验证码路由与登录必须复用同一适配器会话（离线起本地 HTTP 服务）。"""

    class RouteClient(FakeNuoClient):
        def __init__(self):
            super().__init__()
            self.captcha_calls = 0

        def captcha(self):
            self.captcha_calls += 1
            return b"\xff\xd8\xff"

        def login(self, account, password, vcode):
            if not self.captcha_calls:
                raise BridgeError("验证码上下文丢失", "CAPTCHA_REQUIRED")
            return super().login(account, password, vcode)

    class RouteAdapter(NuoAdapter):
        def __init__(self):
            super().__init__()
            self.client = NuoRouteTest.RouteClient()

    @classmethod
    def setUpClass(cls):
        import threading

        from fxy_bridge.platforms import registry
        from fxy_bridge.server import app

        app.restore_session = lambda: None
        cls._saved = registry._ADAPTERS.get("nuo")
        registry._ADAPTERS["nuo"] = cls.RouteAdapter
        cls.app = app.make_server("127.0.0.1", 0)
        cls.base = "http://127.0.0.1:%d" % cls.app.server_address[1]
        threading.Thread(target=cls.app.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        from fxy_bridge.platforms import registry

        registry._ADAPTERS["nuo"] = cls._saved
        cls.app.shutdown()

    def test_取验证码后登录复用同一会话(self):
        import requests

        s = requests.Session()
        r = s.get(self.base + "/api/platforms/nuo/captcha")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["image"].startswith("data:image/jpeg;base64,"))
        r = s.post(self.base + "/api/platforms/nuo/login",
                   json={"account": "13185154756", "password": "p", "vcode": "1234"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["corp"]["corpName"], "测试代账机构")

    def test_未取验证码直接登录被拒(self):
        import requests

        s = requests.Session()
        r = s.post(self.base + "/api/platforms/nuo/login",
                   json={"account": "13185154756", "password": "p", "vcode": "1234"})
        self.assertEqual(r.status_code, 401, r.text)
        self.assertEqual(r.json()["code"], "CAPTCHA_REQUIRED")
