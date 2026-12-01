"""加密凭据存储自检：写入后文件不含明文、可正确解密、删除生效。

运行：python3 -m unittest tests.test_credentials -v
"""
import json
import os
import tempfile
import unittest

from fxy_bridge.core import credentials


class CredentialStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._old_file = os.environ.get("FXY_CREDENTIAL_FILE")
        os.environ["FXY_CREDENTIAL_FILE"] = os.path.join(self.tmp, "credentials.json")
        # 让密钥也落在临时目录，避免污染用户目录
        self._old_dir = credentials._data_dir
        credentials._data_dir = lambda: self.tmp
        credentials.STORE._fernet = None

    def tearDown(self):
        if self._old_file is None:
            os.environ.pop("FXY_CREDENTIAL_FILE", None)
        else:
            os.environ["FXY_CREDENTIAL_FILE"] = self._old_file
        credentials._data_dir = self._old_dir
        credentials.STORE._fernet = None

    def test_加密保存与读取(self):
        credentials.STORE.save("nmy", {"account": "13800000000", "password": "秘密pwd123"})
        got = credentials.STORE.load("nmy")
        self.assertEqual(got["account"], "13800000000")
        self.assertEqual(got["password"], "秘密pwd123")

    def test_落盘文件不含明文(self):
        credentials.STORE.save("fxy", {"mobile": "18676037292", "password": "PlainSecret!"})
        raw = open(os.environ["FXY_CREDENTIAL_FILE"], encoding="utf-8").read()
        self.assertNotIn("18676037292", raw)
        self.assertNotIn("PlainSecret!", raw)
        data = json.loads(raw)
        self.assertIn("fxy", data)
        self.assertEqual(data["fxy"]["v"], credentials.STORE_VERSION)

    def test_文件权限600(self):
        credentials.STORE.save("jdy", {"account": "a", "password": "b"})
        mode = oct(os.stat(os.environ["FXY_CREDENTIAL_FILE"]).st_mode)[-3:]
        self.assertEqual(mode, "600")

    def test_删除与覆盖(self):
        credentials.STORE.save("nmy", {"account": "a", "password": "b"})
        credentials.STORE.save("nmy", {"account": "c", "password": "d"})
        self.assertEqual(credentials.STORE.load("nmy")["account"], "c")
        credentials.STORE.delete("nmy")
        self.assertIsNone(credentials.STORE.load("nmy"))

    def test_损坏数据返回None(self):
        credentials.STORE.save("nmy", {"account": "a"})
        path = os.environ["FXY_CREDENTIAL_FILE"]
        data = json.load(open(path, encoding="utf-8"))
        data["nmy"]["data"] = "not-a-valid-token"
        json.dump(data, open(path, "w", encoding="utf-8"))
        self.assertIsNone(credentials.STORE.load("nmy"))


if __name__ == "__main__":
    unittest.main()
