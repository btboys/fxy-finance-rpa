"""导入失败记录自检：落盘、同账套去重、成功后移除、按平台清空。

运行：python3 -m unittest tests.test_failures -v
"""

import os
import tempfile
import unittest

from fxy_bridge.core import failures


class FailuresStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fxy-failures-")
        self._old = os.environ.get("FXY_FAILURES_FILE")
        os.environ["FXY_FAILURES_FILE"] = os.path.join(self.tmp, "import-failures.json")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FXY_FAILURES_FILE", None)
        else:
            os.environ["FXY_FAILURES_FILE"] = self._old

    def test_记录与读取(self):
        failures.record("nmy", acct_id=1, name="A店", message="凭证字非法", code="BAD")
        failures.record("jdy", acct_id=2, name="B店", message="拉取失败")
        nmy = failures.load("nmy")
        self.assertEqual(len(nmy), 1)
        self.assertEqual(nmy[0]["name"], "A店")
        self.assertEqual(nmy[0]["msg"], "凭证字非法")
        self.assertEqual(len(failures.load()), 2)

    def test_同一账套只保留最新记录(self):
        failures.record("nmy", acct_id=1, name="A店", message="第一次失败")
        failures.record("nmy", acct_id=1, name="A店", message="第二次失败")
        items = failures.load("nmy")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["msg"], "第二次失败")

    def test_失败与告警分类型(self):
        failures.record("nmy", acct_id=1, name="A店", message="导入失败")
        failures.record("nmy", acct_id=1, name="A店", message="期初不平衡", kind="warning")
        self.assertEqual(len(failures.load("nmy", "failure")), 1)
        self.assertEqual(len(failures.load("nmy", "warning")), 1)
        self.assertEqual(failures.load("nmy", "warning")[0]["msg"], "期初不平衡")
        # 只清告警，失败记录保留
        self.assertEqual(failures.clear("nmy", "warning"), 1)
        self.assertEqual(len(failures.load("nmy", "failure")), 1)
        self.assertEqual(failures.load("nmy", "warning"), [])
        # 重新导入成功后只移除失败记录
        failures.record("nmy", acct_id=1, name="A店", message="期初不平衡", kind="warning")
        failures.drop("nmy", 1, "failure")
        self.assertEqual(failures.load("nmy", "failure"), [])
        self.assertEqual(len(failures.load("nmy", "warning")), 1)

    def test_成功后移除与清空(self):
        failures.record("nmy", acct_id=1, name="A店", message="失败")
        failures.drop("nmy", 1)
        self.assertEqual(failures.load("nmy"), [])

        failures.record("nmy", acct_id=1, name="A店", message="失败")
        failures.record("nmy", acct_id=1, name="A店", message="失败")   # 幂等覆盖
        failures.record("nmy", acct_id=9, name="C店", message="失败")
        self.assertEqual(failures.clear("nmy"), 2)
        self.assertEqual(failures.load("nmy"), [])

    def test_按时间倒序且不超过上限(self):
        for i in range(5):
            failures.record("nmy", acct_id=i, name=f"店{i}", message="失败")
        items = failures.load("nmy")
        self.assertEqual(items[0]["acctId"], "4")
        self.assertGreaterEqual(items[0]["at"], items[-1]["at"])

        old_max = failures.MAX_RECORDS
        failures.MAX_RECORDS = 3
        try:
            for i in range(10, 15):
                failures.record("nmy", acct_id=i, name=f"店{i}", message="失败")
            self.assertEqual(len(failures.load("nmy")), 3)
        finally:
            failures.MAX_RECORDS = old_max


if __name__ == "__main__":
    unittest.main()
