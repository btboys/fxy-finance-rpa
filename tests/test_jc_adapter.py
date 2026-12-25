"""金财代账适配器自检（不触网）：载荷组装、明细失败 fail-fast、期间范围、会话落盘权限。

运行：python3 -m unittest tests.test_jc_adapter -v
"""

import json
import os
import stat
import tempfile
import unittest

from fxy_bridge.core.errors import BridgeError
from fxy_bridge.core.periods import add_months
from fxy_bridge.platforms.jc.adapter import JcAdapter
from fxy_bridge.platforms.jc.client import JcClient

SUBJECTS = [
    {"code": "1001", "name": "库存现金", "accountTypeId": 5000010001, "balanceDirection": 0,
     "isEndNode": True, "isEnable": True},
    {"code": "2202", "name": "应付账款", "accountTypeId": 5000010002, "balanceDirection": 1,
     "isEndNode": True, "isEnable": True, "isCalcCustomer": True},
]
DOC = {"docId": 1, "docType": "记", "docCode": "00001", "voucherDate": "2019-01-31",
       "creator": "刘会计", "auditor": "",
       "entrys": [{"summary": "付款", "accountCodeName": "2202 应付账款", "amountDr": 10.0},
                  {"summary": "付款", "accountCodeName": "1001 库存现金", "amountCr": 10.0}]}
DETAIL = {"entrys": [{"summary": "付款", "accountCode": "2202", "accountGradeName": "应付账款",
                      "amountDr": 10.0, "customerCode": "001", "customerName": "甲公司"},
                     {"summary": "付款", "accountCode": "1001", "accountGradeName": "库存现金",
                      "amountCr": 10.0}]}
BALANCE = [{"accountCode": "2202", "accountName": "应付账款", "directionName": "贷", "isEndNode": True,
            "isDetailData": True, "beginAmount": 50.0, "customerCode": "001", "customerName": "甲公司"}]


def ledger(**overrides):
    base = {
        "acct_id": "1", "enable_period": "2019-01", "display_period": "2026-11",
        "subjects": SUBJECTS, "type_names": {}, "balances": BALANCE,
        "vouchers": [DOC], "voucher_details": {"1": DETAIL}, "voucher_detail_error": "",
        "standard_name": "小企业会计准则", "vat_type": "SMALL_SCALE",
    }
    base.update(overrides)
    return base


class BuildPayloadTest(unittest.TestCase):
    def test_builds_payload_with_aux_voucher_and_balance(self):
        payload = JcAdapter().build_payload(ledger(), {"companyName": "测试公司", "standardAuto": True})
        self.assertEqual(payload.account_standard, "SMALL_BUSINESS")
        self.assertEqual(payload.enable_date, "2019-01-01")
        self.assertEqual(payload.vouchers[0]["科目"], "2202_001 应付账款_甲公司")
        self.assertEqual([b["code"] for b in payload.balances], ["2202_001"])

    def test_detail_failure_fails_fast(self):
        with self.assertRaises(BridgeError) as ctx:
            JcAdapter().build_payload(ledger(voucher_detail_error="505057 限流"),
                                      {"companyName": "测试公司"})
        self.assertEqual(ctx.exception.code, "DETAIL_UNAVAILABLE")

    def test_empty_vouchers_rejected(self):
        with self.assertRaises(BridgeError) as ctx:
            JcAdapter().build_payload(ledger(vouchers=[]), {"companyName": "测试公司"})
        self.assertEqual(ctx.exception.code, "EMPTY_VOUCHERS")

    def test_budget_subjects_excluded_with_notice(self):
        subjects = SUBJECTS + [{"code": "8001", "name": "预算收入", "accountTypeId": 5000010010,
                                "balanceDirection": 1, "isEndNode": True, "isEnable": True}]
        payload = JcAdapter().build_payload(ledger(subjects=subjects), {"companyName": "测试公司"})
        self.assertNotIn("8001", [s["code"] for s in payload.subjects])
        self.assertEqual(payload.notice, "已迁移财务会计，预算会计未迁移")


class PeriodRangeTest(unittest.TestCase):
    def test_voucher_range_covers_three_months_ahead(self):
        """凭证范围 = 启用期间 -> 当前会计期间 + 3（跨年也要正确）。"""
        self.assertEqual(add_months("2026-11", 3), "2027-02")
        self.assertEqual(add_months("2026-12", 1), "2027-01")

        class StubClient:
            def __init__(self):
                self.range = None

            def enter_account(self, org_id):
                return {"sysOrg": {"isFinanceInit": True}}

            def period_date(self):
                return {"EnableDate": "2026-12", "DisplayDate": "2026-12"}

            def subjects(self):
                return {"glAccounts": SUBJECTS, "gradeSetting": {}}

            def enums(self, ids):
                return {}

            def balances(self, year):
                return []

            def all_vouchers(self, start, end):
                self.range = (start, end)
                return [DOC]

            def voucher(self, doc_id):
                return DETAIL

        adapter = JcAdapter()
        adapter.client = StubClient()
        adapter.fetch_ledger("1")
        self.assertEqual(adapter.client.range, ("2026-12", "2027-03"))


class SessionTest(unittest.TestCase):
    def test_save_session_is_0600_and_round_trips(self):
        client = JcClient()
        client.account, client.token = "13300000000", "jwt-token"
        client.user = {"nickname": "交接客户"}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "jc-session.json")
            client.save_session(path)
            mode = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(mode, 0o600)
            restored = JcClient()
            self.assertTrue(restored.load_session(path))
            self.assertEqual(restored.token, "jwt-token")
            self.assertEqual(json.load(open(path))["account"], "13300000000")


if __name__ == "__main__":
    unittest.main()
