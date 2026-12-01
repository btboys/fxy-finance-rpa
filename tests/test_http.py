"""HTTP 会话约定：浏览器 UA + https 请求带 Referer（见 fxy_bridge/core/http.py）。"""

from __future__ import annotations

import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

from fxy_bridge.core.errors import BridgeError
from fxy_bridge.fxy.client import FxyClient
from fxy_bridge.platforms.jdy.client import JdyClient
from fxy_bridge.platforms.nmy.client import NmyClient


class _WafHandler(BaseHTTPRequestHandler):
    """模拟南墙 WAF：不论路径，POST 一律回 HTML 403 拦截页。"""

    def do_POST(self):
        body = b"<html><head><title>\xe5\x8d\x97\xe5\xa2\x99WAF</title></head></html>"
        self.send_response(403)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class RefererSessionTest(unittest.TestCase):
    def test_clients_send_referer(self):
        """https 请求统一带 Referer：会话默认头即可覆盖全部调用。"""
        cases = [
            (JdyClient(), "https://service.jdy.com/workbench/web/index.html",
             "https://service.jdy.com/workbench/web/account.html"),
            (NmyClient(), "https://japigr.ningmengyun.com/api/AccountSet/Info",
             "https://j6.ningmengyun.com/"),
        ]
        for client, url, expected in cases:
            prepared = client.s.prepare_request(requests.Request("GET", url))
            self.assertEqual(prepared.headers.get("Referer"), expected)
            self.assertIn("Origin", prepared.headers)

    def test_session_referer_from_base(self):
        from fxy_bridge.fxy.client import _new_session

        s = _new_session("https://f3.fenxi365.com")
        prepared = s.prepare_request(requests.Request("GET", "https://f3.fenxi365.com/api/account-sets"))
        self.assertEqual(prepared.headers.get("Referer"), "https://f3.fenxi365.com/")


class FxyClientRequestTest(unittest.TestCase):
    def test_browser_ua_sent(self):
        """南墙 WAF 会 403 掉 python-requests 默认 UA，纷析云请求必须带浏览器 UA。"""
        from fxy_bridge.fxy.client import _new_session

        s = _new_session("https://f3.fenxi365.com")
        self.assertIn("Mozilla", s.headers["User-Agent"])
        self.assertNotIn("python-requests", s.headers["User-Agent"].lower())
        prepared = s.prepare_request(requests.Request("GET", "https://f3.fenxi365.com/api/account-sets"))
        self.assertIn("Referer", prepared.headers)

    def test_waf_page_maps_to_blocked_error(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _WafHandler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        with self.assertRaises(BridgeError) as ctx:
            FxyClient.login(base, "mobile", "password", remember=False)
        self.assertEqual(ctx.exception.code, "BLOCKED")
        self.assertIn("网关", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
