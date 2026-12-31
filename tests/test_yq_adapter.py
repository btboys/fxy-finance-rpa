"""亿企代账适配器自检（不触网）：拉取编排、可选模块降级、会话异常、政府账套拒绝、会话落盘。

运行：python3 -m unittest tests.test_yq_adapter -v
"""

import os
import stat
import tempfile
import unittest

from fxy_bridge.core.errors import BridgeError, SessionError
from fxy_bridge.platforms.yq.adapter import YqAdapter
from fxy_bridge.platforms.yq.client import YqClient

VOUCHER = {
    "id": 1, "type": "记", "number": "001", "journalDate": "2025-12-31",
    "accountPeriod": "202512", "makerName": "张三", "checkerName": "",
    "entryDtoList": [
        {"accountTitleCode": "1001", "fullName": "库存现金", "summary": "提现",
         "debitAmount": 100.0, "creditAmount": 0.0},
        {"accountTitleCode": "1002", "fullName": "银行存款", "summary": "提现",
         "debitAmount": 0.0, "creditAmount": 100.0},
    ],
}
INVOICE = {
    "_direction": "OUT", "invoiceId": 9, "invoiceClass": "31", "invoiceNumber": "123431",
    "bizDate": "2025-12-31", "buyerName": "测试购方", "cargoPrice": 100.0, "taxPrice": 13.0,
    "totalPrice": 113.0, "documentId": 1,
}
ACCOUNT = {"id": 10, "code": "001", "name": "招商银行", "_type_code": "b",
           "currency": "人民币", "titleCode": "1002"}
JOURNAL = {"accountId": 10, "accountCode": "001", "tradeDate": "2025-12-31", "summary": "收款",
           "incomeAmount": 50.0, "documentId": 1}
EXPENSE = {"documentCode": "BX-1", "businessDate": "2025-12-31", "totalAmount": 100.0,
           "totalTaxAmount": 10.0, "totalPriceAndTax": 110.0, "period": "202512",
           "detailList": [{"expensesProjectId": "1", "description": "办公用品"}],
           "_projectNames": {"1": "办公费"}, "_settlementNames": {"2": "银行转账"},
           "beneficiaryTypeId": "2"}
CARD = {
    "typeCode": "01", "categoryCode": "99", "number": "TST001", "name": "测试设备",
    "activatePeriod": "202512", "status": "0", "departmentId": 1, "originalValue": 1000.0,
    "expectUsageMonth": 36, "remainRate": 5.0, "beginningAccumulatedDepreciationSum": 0.0,
    "originDepreciationAmount": 31.67, "depreciateMethod": "1", "changeRuleId": 1,
    "assetsTitleCodeWithFullName": "1601 固定资产",
    "accumulatedDepreciationTitleCodeWithFullName": "1602 累计折旧",
    "provisionLastTitleCodeWithFullName": "5602 管理费用",
}


class StubClient:
    def __init__(self):
        self.voucher_range = None

    def customers(self):
        return [{"customerId": "200", "customerName": "测试公司", "taxType": "2", "accountSetId": 100},
                {"customerId": "201", "customerName": "未建账客户", "taxType": "1", "accountSetId": None}]

    def account_set_for_customer(self, customer_id):
        return {"accountSetId": 100, "name": "测试公司", "fullName": "测试", "locationCode": "330108"}

    def enter_account(self, customer_id, acct):
        return {"accountSetId": 100, "createPeriod": "202512", "currentPeriod": "202512",
                "addedTaxType": "2"}

    def account_set_info(self, account_set_id, customer_id):
        return {"createPeriod": "202512", "currentPeriod": "202512",
                "systemAccountName": "小企业会计准则"}

    def subjects(self):
        return [
            {"code": "1001", "name": "库存现金", "type": "ass", "direction": 1, "last": True},
            {"code": "1002", "name": "银行存款", "type": "ass", "direction": 1, "last": True},
        ]

    def vouchers(self, begin, end):
        self.voucher_range = (begin, end)
        return [VOUCHER]

    def balances(self):
        return []

    def aux_balances(self):
        return []

    def inventory_balances(self):
        return []

    def fcur_balances(self):
        return []

    def invoice_outputs(self, begin, end):
        return [dict(INVOICE)]

    def invoice_inputs(self, begin, end):
        return []

    def invoice_input_generals(self, begin, end):
        return []

    def cashier_accounts(self):
        return [dict(ACCOUNT)]

    def cashier_opening_balances(self):
        return {("b", "001"): 0.0}

    def journals(self, accounts, begin, end):
        return [dict(JOURNAL)]

    def expense_documents(self, period):
        return [dict(EXPENSE)]

    def asset_categories(self):
        return [{"_typeCode": "01", "code": "99", "name": "其他固定资产", "usageMonth": 36}]

    def asset_departments(self):
        return [{"id": 1, "code": "00001", "name": "综合行政部"}]

    def asset_change_rules(self):
        return [{"strId": "1", "detailName": "购进"}]

    def asset_cards(self, period):
        return [dict(CARD)]


class FetchLedgerTest(unittest.TestCase):
    def test_list_accounts_fills_period_and_standard_and_tolerates_info_failure(self):
        adapter = YqAdapter()
        stub = StubClient()
        adapter.client = stub
        result = adapter.list_accounts()
        first, second = result["items"]
        self.assertEqual(first["currentPeriod"], "202512")
        self.assertEqual(first["period"], "202512")
        self.assertEqual(first["year"], "2025")
        self.assertEqual(first["standard"], "SMALL_BUSINESS")
        self.assertFalse(first["uninitialized"])
        self.assertIsNone(second["currentPeriod"])
        self.assertIsNone(second["standard"])
        self.assertTrue(second["uninitialized"])

        def boom(account_set_id, customer_id):
            raise BridgeError("账套信息异常", "UPSTREAM")

        stub.account_set_info = boom
        result = adapter.list_accounts()
        self.assertIsNone(result["items"][0]["currentPeriod"])
        self.assertEqual(len(result["items"]), 2)

    def test_period_range_optional_modules_and_voucher_links(self):
        adapter = YqAdapter()
        stub = StubClient()
        adapter.client = stub
        ledger = adapter.fetch_ledger("200")
        self.assertEqual(stub.voucher_range, ("2025-12", "2026-03"))
        self.assertEqual(ledger["invoices"][0]["_voucherPeriod"], "202512")
        self.assertEqual(ledger["invoices"][0]["_voucherNo"], "记-1")
        self.assertEqual(ledger["journals"][0]["_voucherNo"], "记-1")
        payload = adapter.build_payload(ledger, {"companyName": "测试公司", "standardAuto": True})
        self.assertEqual(payload.invoices[0]["voucherPeriod"], "202512")
        self.assertEqual(payload.invoices[0]["voucherNo"], "记-1")
        self.assertEqual(payload.journals[0]["voucherNo"], "记-1")
        self.assertEqual(len(payload.expenses), 1)
        self.assertEqual(len(payload.assets), 1)
        self.assertEqual(payload.cashier_accounts[0]["code"], "001-1")

    def test_optional_module_failure_degrades_with_warning(self):
        adapter = YqAdapter()
        stub = StubClient()

        def boom(begin, end):
            raise BridgeError("发票接口异常", "UPSTREAM")

        stub.invoice_outputs = boom
        adapter.client = stub
        ledger = adapter.fetch_ledger("200")
        self.assertEqual(ledger["invoices"], [])
        self.assertIn("发票接口异常", ledger["invoices_error"])
        self.assertEqual(len(ledger["journals"]), 1)
        payload = adapter.build_payload(ledger, {"companyName": "测试公司", "standardAuto": True})
        self.assertTrue(any("发票拉取降级" in w for w in payload.warnings))

    def test_expense_module_failure_degrades_with_warning(self):
        adapter = YqAdapter()
        stub = StubClient()

        def boom(period):
            raise BridgeError("费用单据异常", "UPSTREAM")

        stub.expense_documents = boom
        adapter.client = stub
        ledger = adapter.fetch_ledger("200")
        self.assertEqual(ledger["expenses"], [])
        self.assertIn("费用单据异常", ledger["expenses_error"])
        payload = adapter.build_payload(ledger, {"companyName": "测试公司", "standardAuto": True})
        self.assertTrue(any("费用单据拉取降级" in w for w in payload.warnings))

    def test_session_error_propagates_from_optional_module(self):
        adapter = YqAdapter()
        stub = StubClient()

        def expired(period):
            raise SessionError("会话已失效", "SESSION_EXPIRED")

        stub.asset_cards = expired
        adapter.client = stub
        with self.assertRaises(SessionError):
            adapter.fetch_ledger("200")

    def test_government_accounting_is_rejected(self):
        adapter = YqAdapter()
        adapter.client = StubClient()
        ledger = adapter.fetch_ledger("200")
        ledger["standard_name"] = "政府会计制度"
        with self.assertRaises(BridgeError) as ctx:
            adapter.build_payload(ledger, {"companyName": "测试公司", "standardAuto": True})
        self.assertEqual(ctx.exception.code, "GOVERNMENT_UNSUPPORTED")


class ClientDetailErrorTest(unittest.TestCase):
    def test_session_error_not_swallowed_by_invoice_detail(self):
        client = YqClient()

        def expired(*args, **kwargs):
            raise SessionError("会话已失效", "SESSION_EXPIRED")

        client._invoice_request = expired
        with self.assertRaises(SessionError):
            client._output_invoice_detail(1)
        with self.assertRaises(SessionError):
            client._input_general_detail(1, "8")

    def test_expense_detail_failure_is_not_silent(self):
        client = YqClient()

        def fake(method, path, **kwargs):
            if path.endswith("/queryPage"):
                return {"list": [{"id": 1}], "totalCount": 1}
            raise BridgeError("网络异常", "111")

        client._request = fake
        with self.assertRaises(BridgeError) as ctx:
            client.expense_documents("202512")
        self.assertIn("详情拉取失败", str(ctx.exception))


class SessionFileTest(unittest.TestCase):
    def test_save_session_is_0600_and_round_trips(self):
        client = YqClient()
        client.account = "13800000000"
        client._user = {"fullName": "测试用户"}
        client.s.cookies.set("ucSsoToken", "token-value", domain=".17dz.com", path="/")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "yq-session.json")
            client.save_session(path)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            restored = YqClient()
            self.assertTrue(restored.load_session(path))
            self.assertEqual(restored.account, "13800000000")
            self.assertEqual(restored._user.get("fullName"), "测试用户")
            self.assertEqual(restored.s.cookies.get("ucSsoToken", domain=".17dz.com"), "token-value")


if __name__ == "__main__":
    unittest.main()
