"""平台扩展点自检：注册一个假平台适配器，验证 平台卡片→登录→账套→导入 全链路无需改动编排层。

运行：python3 -m unittest tests.test_platform_registry -v
"""
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

from fxy_bridge.core.model import ImportPayload
from fxy_bridge.platforms import registry
from fxy_bridge.platforms.base import LoginField, PlatformAdapter, PlatformMeta
from fxy_bridge.server import app

# 测试隔离：凭据/会话落盘改到临时目录，避免污染用户真实加密存储（FXY_DATA_DIR 决定密钥与默认位置）
os.environ["FXY_DATA_DIR"] = tempfile.mkdtemp(prefix="fxy-test-")
os.environ["FXY_CREDENTIAL_FILE"] = os.path.join(os.environ["FXY_DATA_DIR"], "credentials.json")
os.environ["FXY_SESSION_FILE"] = os.path.join(os.environ["FXY_DATA_DIR"], "fxy-session.json")

PUSHED = []


class DemoAdapter(PlatformAdapter):
    """假平台：不触网，直接产出标准导入载荷，验证编排层平台无关。"""

    meta = PlatformMeta(
        id="demo", name="演示平台",
        login_fields=(LoginField("account", "演示账号"), LoginField("password", "密码", "password")),
    )

    def login(self, credentials):
        return {"corp": {"corpName": "演示企业"}, "services": {"count": 0, "items": []}}

    def me(self):
        return self.login({})

    def list_accounts(self):
        return {"total": 1, "items": [{"acctId": "d1", "name": "演示账套", "standard": None}]}

    def fetch_ledger(self, acct_id):
        return {"acct_id": acct_id}

    def build_payload(self, ledger, opts):
        return ImportPayload(
            company_name=opts["companyName"],
            subjects=[{"code": "1001", "name": "库存现金"}],
            vouchers=[{"voucherNumber": "记-1", "debitAmount": 1.0}],
            vat_type=opts.get("vatType") or "SMALL_SCALE",
            account_standard=opts.get("accountStandard") or "SMALL_BUSINESS",
        )


class FakeFxy(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/login":
            body = json.dumps({"success": True, "data": {"realName": "测试用户"}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Token-Value", "tok-demo")
            self.end_headers()
            self.wfile.write(body)
            return
        assert self.headers.get("v5token") == "tok-demo"
        if self.path == "/sync/jdy/push":
            PUSHED.append(json.loads(raw or b"{}"))
        body = json.dumps({"success": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)


class PlatformRegistryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.restore_session = lambda: None
        registry.register(DemoAdapter)
        cls.fxy = ThreadingHTTPServer(("127.0.0.1", 0), FakeFxy)
        cls.fxy_base = "http://127.0.0.1:%d" % cls.fxy.server_address[1]
        cls.app = app.make_server("127.0.0.1", 0)
        cls.base = "http://127.0.0.1:%d" % cls.app.server_address[1]
        for srv in (cls.fxy, cls.app):
            threading.Thread(target=srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        registry._ADAPTERS.pop("demo", None)
        cls.fxy.shutdown()
        cls.app.shutdown()

    def test_新平台注册即可用(self):
        s = requests.Session()
        platforms = s.get(self.base + "/api/platforms").json()["platforms"]
        demo = next(p for p in platforms if p["id"] == "demo")

        # 未实现/未知平台拒绝
        self.assertEqual(s.post(self.base + "/api/platforms/hkj/login", json={}).status_code, 404)
        self.assertEqual(s.get(self.base + "/api/platforms/nope/me").status_code, 404)

        # 登录 -> 账套 -> 导入（编排层零改动）
        r = s.post(self.base + "/api/platforms/demo/login", json={"account": "u", "password": "p"})
        self.assertEqual(r.status_code, 200, r.text)
        r = s.get(self.base + "/api/platforms/demo/accounts")
        self.assertEqual(r.json()["accounts"]["items"][0]["acctId"], "d1")
        s.post(self.base + "/api/fxy/login", json={
            "baseUrl": self.fxy_base, "mobile": "13800000000", "password": "pwd"})
        r = s.post(self.base + "/api/import", json={
            "platform": "demo", "acctId": "d1", "companyName": "演示账套"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["subjects"], 1)
        self.assertEqual(PUSHED[-1]["companyName"], "演示账套")
        self.assertEqual(PUSHED[-1]["subjects"][0]["code"], "1001")

        # 缺少 platform 字段 / 不支持的浏览能力
        self.assertEqual(s.post(self.base + "/api/import", json={"acctId": "d1", "companyName": "x"}).status_code, 400)
        self.assertEqual(s.get(self.base + "/api/platforms/demo/basedata").status_code, 404)


if __name__ == "__main__":
    unittest.main()