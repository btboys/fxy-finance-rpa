"""亿企代账客户端自检（不触网）：科目/期初树扁平化、日记账分段查询。

运行：python3 -m unittest tests.test_yq_client -v
"""

import unittest

from fxy_bridge.platforms.yq.client import YqClient, _flatten_tree


class YqClientTest(unittest.TestCase):
    def test_flatten_tree_keeps_parents_before_children(self):
        rows = [{"code": "1002", "children": [{"code": "100201", "children": []}, {"code": "100202", "children": []}]},
                {"code": "1001"}]
        out = _flatten_tree(rows)
        self.assertEqual([r["code"] for r in out], ["1002", "100201", "100202", "1001"])
        self.assertTrue(all("children" not in r for r in out))

    def test_subjects_and_balances_flatten_nested_tree(self):
        client = YqClient()
        nested = [{"code": "2221", "last": False, "children": [{"code": "222101", "last": True, "children": []}]}]
        client._request = lambda method, path, **kwargs: nested
        self.assertEqual([s["code"] for s in client.subjects()], ["2221", "222101"])
        self.assertEqual([s["code"] for s in client.balances()], ["2221", "222101"])

    def test_journals_split_range_into_one_year_chunks(self):
        client = YqClient()
        calls = []

        def fake_request(method, path, **kwargs):
            calls.append(kwargs["json_body"])
            return {"list": [{"id": 1, "tradeDate": "2019-01-02"}], "totalCount": 1}

        client._request = fake_request
        rows = client.journals([{"id": 7, "_type_code": "b"}], "2019-01", "2021-02")
        self.assertEqual(len(rows), 3)
        self.assertEqual([(c["beginDate"], c["endDate"]) for c in calls], [
            ("20190101", "20191231"),
            ("20200101", "20201231"),
            ("20210101", "20210228"),
        ])
        self.assertTrue(all(r["_accountType"] == "b" for r in rows))

    def test_invoice_details_are_fetched_concurrently_in_order(self):
        client = YqClient()

        def fake_invoice_request(method, path, **kwargs):
            if path == "/invoiceweb/invoice/input/general/query":
                return [{"invoiceId": "1", "invoiceClass": "8", "invoiceNumber": "A1", "bizDate": "2025-01-02"},
                        {"invoiceId": "2", "invoiceClass": "8", "invoiceNumber": "A2", "bizDate": "2025-01-03"}]
            invoice_id = kwargs["json_body"]["invoiceId"]
            return {"cargoBaseDTOList": [{"cargoName": f"货物-{invoice_id}", "amount": 10, "taxPrice": 1}]}

        client._invoice_request = fake_invoice_request
        rows = client.invoice_input_generals("2025-01-01", "2025-12-31")
        self.assertEqual([r["_items"][0]["cargoName"] for r in rows], ["货物-1", "货物-2"])


if __name__ == "__main__":
    unittest.main()
