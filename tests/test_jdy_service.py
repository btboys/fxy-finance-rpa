"""精斗云云会计入口自检：服务分级匹配、产品会话落点、跨域同名 cookie、网关 5xx 语义。

运行：python3 -m unittest tests.test_jdy_service -v
"""

import unittest

from fxy_bridge.core.errors import BridgeError, NoCloudService, SessionError
from fxy_bridge.platforms.jdy.adapter import JdyAdapter
from fxy_bridge.platforms.jdy.client import JdyClient, _html_digest, _is_product_host

# 实测（账号 13023882565 / 企业「陈凌峰」7981492092436）：两个产品同时开通，
# 服务列表顺序不稳定，云进销存排第一。
SERVICES_BOTH = {
    "count": 2,
    "itemList": [
        {"serviceId": "798698091586", "serviceName": "云进销存", "serviceType": 3},
        {"serviceId": "7981492092436", "serviceName": "云会计多账套plus", "serviceType": 1},
    ],
}

SERVICES_SCM_ONLY = {
    "count": 1,
    "itemList": [{"serviceId": "798698091586", "serviceName": "云进销存", "serviceType": 3}],
}


class Resp:
    """最小响应替身（requests.Response 的 JSON / 文本 / 状态码子集）。"""

    def __init__(self, status=200, payload=None, text="", url="", headers=None):
        self.status_code = status
        self._payload = payload
        self.text = text
        self.url = url
        self.headers = headers or {}

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def client_with_services(services, corp="陈凌峰"):
    c = JdyClient()
    c.services = lambda **kw: services                                   # type: ignore[assignment]
    c.corp_current = lambda: {"corpInfo": {"corpName": corp}}            # type: ignore[assignment]
    return c


class CloudServicePickTest(unittest.TestCase):
    """企业同时开通云进销存与云会计时，必须进云会计（否则账套接口 502）。"""

    def test_同开两个产品时选云会计(self):
        c = client_with_services(SERVICES_BOTH)
        item = c.cloud_service()
        self.assertEqual(item["serviceName"], "云会计多账套plus")

    def test_服务列表顺序颠倒仍选云会计(self):
        c = client_with_services({"itemList": list(reversed(SERVICES_BOTH["itemList"]))})
        self.assertEqual(c.cloud_service()["serviceName"], "云会计多账套plus")

    def test_只有云进销存时不当作记账服务(self):
        c = client_with_services(SERVICES_SCM_ONLY)
        self.assertIsNone(c.cloud_service())

    def test_云财贸作为记账口径兜底(self):
        c = client_with_services({"itemList": [
            {"serviceName": "云进销存", "serviceType": 3},
            {"serviceName": "云财贸", "serviceType": 17},
        ]})
        self.assertEqual(c.cloud_service()["serviceName"], "云财贸")

    def test_只有进销存时进入服务报未开通而不是502(self):
        c = client_with_services(SERVICES_SCM_ONLY)
        with self.assertRaises(NoCloudService) as ctx:
            c.enter_cloud_accounting()
        self.assertEqual(ctx.exception.code, "NO_CLOUD_SERVICE")
        self.assertIn("云会计", str(ctx.exception))


class EnterLandingTest(unittest.TestCase):
    """进入的是非记账产品时，用 findCurrentEmp 判定并给出可读原因。"""

    def _client(self, services, land_url, emp_resp, enter_url="https://service.jdy.com/x/realEnter?code=1"):
        c = client_with_services(services)
        c.api = lambda method, path, body=None: {"url": enter_url}         # type: ignore[assignment]
        c.get = lambda url, **kw: Resp(url=land_url, status=200, text="<html/>")   # type: ignore[assignment]
        c.post = lambda url, **kw: emp_resp                                # type: ignore[assignment]
        return c

    def test_进入进销存后判定没有云会计(self):
        c = self._client(
            SERVICES_BOTH,
            "https://vip2.jdy.com/default-new.jsp?dbid=1",
            Resp(status=500, text="<html><title>HTTP状态 500 - 内部服务器错误</title></html>"),
        )
        # 模拟匹配回落导致仍进了进销存（例如老口径 serviceType 泛匹配）
        c.cloud_service = lambda: {"serviceId": "1", "serviceName": "云进销存", "serviceType": 3}  # type: ignore[assignment]
        with self.assertRaises(NoCloudService) as ctx:
            c.enter_cloud_accounting()
        self.assertIn("云进销存", str(ctx.exception))

    def test_云会计落点取动态域名(self):
        c = self._client(
            SERVICES_BOTH,
            "https://vip1-hz.jdy.com/mulAcct/dist/index.html?dbid=7981492092436",
            Resp(status=200, payload={"msg": "操作成功", "data": {}}),
        )
        c.vip_accounts = lambda product_type="acct_v4": {"items": [{"acctId": "x"}]}  # type: ignore[assignment]
        c.enter_cloud_accounting()
        self.assertEqual(c.vip_host, "vip1-hz.jdy.com")

    def test_记账产品拿不到会话时报会话错误可重试(self):
        c = self._client(
            SERVICES_BOTH,
            "https://vip1-hz.jdy.com/mulAcct/dist/index.html?dbid=1",
            Resp(status=401, payload=None, text="<html>SSO</html>"),
        )
        with self.assertRaises(SessionError):
            c.enter_cloud_accounting()

    def test_落点非产品域时回退默认产品域(self):
        # 跳转页/拦截页不是产品域：不能把整条产品链指过去，回退 vip1-hz 再判定
        c = self._client(
            SERVICES_BOTH,
            "https://sso.example.com/login?redirect=1",
            Resp(status=200, payload={"msg": "操作成功", "data": {}}),
        )
        c.vip_accounts = lambda product_type="acct_v4": {"items": []}  # type: ignore[assignment]
        c.enter_cloud_accounting()
        self.assertEqual(c.vip_host, "vip1-hz.jdy.com")

    def test_记账会话返回未登录JSON时判定未建立(self):
        # 200 + JSON 但内容表示未登录，闸门必须判失败，不能放行到账套接口
        c = self._client(
            SERVICES_BOTH,
            "https://vip1-hz.jdy.com/mulAcct/dist/index.html?dbid=1",
            Resp(status=200, payload={"msg": "未登录", "errcode": 401}),
        )
        with self.assertRaises(SessionError):
            c.enter_cloud_accounting()


class CookieConflictTest(unittest.TestCase):
    """同名 cookie 跨域并存（vip2 的 app-token + vip1-hz 的 app-token）不能抛异常。"""

    def test_按域名取cookie不抛冲突(self):
        c = JdyClient()
        c.s.cookies.set("app-token", "scm-token", domain="vip2.jdy.com", path="/")
        c.s.cookies.set("app-token", "acct-token", domain="vip1-hz.jdy.com", path="/")
        self.assertEqual(c._cookie("app-token", "vip1-hz.jdy.com"), "acct-token")
        self.assertEqual(c._cookie("app-token", "vip2.jdy.com"), "scm-token")
        self.assertEqual(c._cookie("app-token"), "acct-token")   # 无 host 时取域名最长者
        # 原生 jar.get 在这种场景会抛 CookieConflictError，_cookie 必须兜住
        with self.assertRaises(Exception):
            c.s.cookies.get("app-token")

    def test_重新进入产品会话清掉所有jdy域名cookie(self):
        c = JdyClient()
        for domain in ("vip2.jdy.com", ".jdy.com", "vip1-hz.jdy.com", "service.jdy.com"):
            c.s.cookies.set("app-token", "t-" + domain, domain=domain, path="/")
        c.s.cookies.set("jdySessionId", "keep", domain=".service.jdy.com", path="/")
        c.reset_product_session()
        self.assertEqual(c._cookie("app-token"), "")
        self.assertEqual(c._cookie("jdySessionId"), "keep")


class HelpersTest(unittest.TestCase):
    """模块级小工具：网关错误页摘要、产品域名白名单。"""

    def test_错误页摘要取标题(self):
        html = "<!DOCTYPE html><html><head><title>HTTP状态 500 - 内部服务器错误</title></head><body>…</body></html>"
        self.assertIn("内部服务器错误", _html_digest(html))
        self.assertEqual(_html_digest(""), "")
        # 无标题时退回去标签文本，且不超长
        self.assertTrue(len(_html_digest("<div>" + "x" * 500 + "</div>")) <= 90)

    def test_产品域名白名单(self):
        for host in ("vip1-hz.jdy.com", "vip2.jdy.com", "jdy.com"):
            self.assertTrue(_is_product_host(host), host)
        for host in ("", "evil.com", "jdy.com.evil.com", "sso.jdy.com.cn"):
            self.assertFalse(_is_product_host(host), host)


class AccountsRecoveryTest(unittest.TestCase):
    """网关 5xx 先按会话失效重进一次账套，仍失败才上报（不能带旧 token 撞同一面墙）。"""

    def _adapter(self, first, second):
        a = JdyAdapter()
        calls = {"vip": 0, "enter": 0}

        def vip_accounts():
            calls["vip"] += 1
            raise first

        def enter():
            calls["enter"] += 1
            if isinstance(second, Exception):
                raise second
            return second

        a.client.vip_accounts = vip_accounts       # type: ignore[assignment]
        a.client.enter_cloud_accounting = enter    # type: ignore[assignment]
        return a, calls

    def test_5xx先重进一次再成功(self):
        a, calls = self._adapter(BridgeError("502", "ACCT_GATEWAY_ERROR"), {"items": [{"acctId": "1"}]})
        self.assertEqual(a._accounts_data()["items"], [{"acctId": "1"}])
        self.assertEqual(calls, {"vip": 1, "enter": 1})

    def test_重进仍5xx才上报(self):
        second = BridgeError("502", "ACCT_GATEWAY_ERROR")
        a, calls = self._adapter(BridgeError("502", "ACCT_GATEWAY_ERROR"), second)
        with self.assertRaises(BridgeError) as ctx:
            a._accounts_data()
        self.assertEqual(ctx.exception.code, "ACCT_GATEWAY_ERROR")
        self.assertEqual(calls, {"vip": 1, "enter": 1})

    def test_非网关错误不重进(self):
        a, calls = self._adapter(BridgeError("科目错", "SOME_ERROR"), {"items": []})
        with self.assertRaises(BridgeError):
            a._accounts_data()
        self.assertEqual(calls, {"vip": 1, "enter": 0})

    def test_会话失效仍走重进(self):
        a, calls = self._adapter(SessionError("会话无效"), {"items": []})
        a._accounts_data()
        self.assertEqual(calls, {"vip": 1, "enter": 1})


class AccountsGatewayTest(unittest.TestCase):
    """账套接口 5xx 属上游网关异常，不能报成「会话失效」（否则前端引导重新登录）。"""

    def _client(self, resp):
        c = JdyClient()
        c.s.cookies.set("app-token", "t", domain="vip1-hz.jdy.com", path="/")
        c.s.post = lambda url, **kw: resp                                  # type: ignore[assignment]
        return c

    def test_502错误页带出上游原因(self):
        c = self._client(Resp(
            status=502,
            text="<!DOCTYPE html><html><head><title>502 Bad Gateway</title></head><body>gateway</body></html>",
        ))
        with self.assertRaises(BridgeError) as ctx:
            c.vip_accounts()
        self.assertEqual(ctx.exception.code, "ACCT_GATEWAY_ERROR")
        # 文案必须真的带上游摘要，而不只是 f-string 里的状态码
        self.assertIn("502 Bad Gateway", str(ctx.exception))
        self.assertFalse(isinstance(ctx.exception, SessionError))

    def test_数组响应不再抛AttributeError(self):
        c = self._client(Resp(status=200, payload=[1, 2]))
        with self.assertRaises(SessionError):   # 非对象体按非 JSON 处理，仍是可读错误
            c.vip_accounts()

    def test_401的JSON错误体仍透出上游msg(self):
        c = self._client(Resp(status=401, payload={"msg": "登录已失效"}))
        with self.assertRaises(SessionError) as ctx:
            c.vip_accounts()
        self.assertIn("登录已失效", str(ctx.exception))

    def test_无产品会话时直接报会话失效(self):
        c = JdyClient()
        with self.assertRaises(SessionError):
            c.vip_accounts()

    def test_303仍按会话失效处理(self):
        c = self._client(Resp(status=303, text=""))
        with self.assertRaises(SessionError):
            c.vip_accounts()

    def test_正常返回账套列表(self):
        c = self._client(Resp(status=200, payload={"msg": "操作成功", "data": {"records": 1, "items": [{"acctId": "1"}]}}))
        self.assertEqual(c.vip_accounts()["records"], 1)


if __name__ == "__main__":
    unittest.main()
