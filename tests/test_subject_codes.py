"""科目编码预检与报错增强。

运行：python3 -m unittest tests.test_subject_codes -v
"""

import unittest

from fxy_bridge.core import subject_codes


def subjects(*pairs):
    return [{"code": code, "name": name} for code, name in pairs]


class GuardTest(unittest.TestCase):
    """推送前只拦服务端必拒的空编码；编码规则由服务端按数据推断，客户端不重复实现。"""

    def test_正常科目不拦截(self):
        # 实测 福州致永彩印：1122 下 100 个客户明细，第一个是 112200
        sample = subjects(
            ("1122", "应收账款"),
            ("112200", "上海金世尊食品有限公司"),
            ("112299", "苏州市华瀚农业科技有限公司"),
        )
        self.assertIsNone(subject_codes.guard(sample))

    def test_空编码被拦并列出科目名(self):
        message = subject_codes.guard(subjects(("1001", "库存现金"), ("", "缺编码的科目")))
        self.assertIsNotNone(message)
        self.assertIn("缺编码的科目", message)
        self.assertIn("补全科目编码", message)
        self.assertNotIn("库存现金", message)

    def test_超出上限时提示省略(self):
        sample = subjects(*[("", f"无编码{i}") for i in range(12)])
        message = subject_codes.guard(sample, limit=3)
        self.assertIn("其余 9 个", message or "")


class EnrichPushErrorTest(unittest.TestCase):
    """服务端只说编码不说科目名：补上名称与建议，用户才知道改哪个科目。"""

    SERVER_MSG = "编码：112200,不符合格式：4-2-2-2"

    def test_补出科目名与建议(self):
        sample = subjects(("1122", "应收账款"), ("112200", "上海金世尊食品有限公司"))
        message = subject_codes.enrich_push_error(self.SERVER_MSG, sample)
        self.assertIn(self.SERVER_MSG, message)
        self.assertIn("上海金世尊食品有限公司", message)
        self.assertIn("编码规则", message)

    def test_找不到科目时只补建议(self):
        message = subject_codes.enrich_push_error(self.SERVER_MSG, subjects(("1001", "库存现金")))
        self.assertIn(self.SERVER_MSG, message)
        self.assertNotIn("科目：", message)
        self.assertIn("编码规则", message)

    def test_其它错误原样返回(self):
        for text in ("单位名称已经存在！", "导入凭证数据为空", ""):
            self.assertEqual(subject_codes.enrich_push_error(text, []), text)


if __name__ == "__main__":
    unittest.main()
