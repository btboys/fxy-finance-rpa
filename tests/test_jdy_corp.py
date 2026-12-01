"""精斗云多企业切换自检：企业列表、切换校验、未开通服务降级。

运行：python3 -m unittest tests.test_jdy_corp -v
"""

import unittest

import os
import tempfile
import time

from fxy_bridge.core.errors import BridgeError, NoCloudService, SessionError
from fxy_bridge.platforms.jdy.adapter import JdyAdapter
from fxy_bridge.platforms.jdy.client import _normalize_data_uri, login_locked

CORPS = [
    {"corpId": 1542594, "corpName": "福清市众志财务科技有限公司", "userId": 5634968,
     "tid": 11349059, "admin": False, "corpCertState": 2},
    {"corpId": 2397990, "corpName": "陈凌峰", "userId": 5246953,
     "tid": 15176975, "admin": True, "corpCertState": 2},
    {"corpId": 7530051, "corpName": "已注销企业", "userId": 428062207,
     "tid": 30803039, "admin": True, "isCancelled": 1},
]


class FakeClient:
    """替身客户端：只覆盖企业相关接口。"""

    init_data = {}

    def __init__(self, current=5634968):
        self.current_user_id = current
        self.switched = []

    def corp_current(self):
        row = next(c for c in CORPS if c["userId"] == self.current_user_id)
        return {"corpInfo": {"corpId": row["corpId"], "corpName": row["corpName"],
                             "userId": row["userId"], "userName": "u"}}

    def corps(self):
        return [dict(c) for c in CORPS]

    def switch_corp(self, user_id):
        self.current_user_id = int(user_id)
        self.switched.append(int(user_id))

    def services(self, page_size=3, **kw):
        return {"count": 1, "itemList": [{"serviceName": "云会计多账套plus"}]}


class NoServiceClient(FakeClient):
    """当前企业没有云会计：产品会话入口抛 NoCloudService。"""

    def vip_accounts(self):
        raise SessionError("云会计会话无效")

    def enter_cloud_accounting(self):
        raise NoCloudService("当前企业未开通云会计/进销存服务", "NO_CLOUD_SERVICE")


def make_adapter(client):
    adapter = JdyAdapter()
    adapter.client = client
    return adapter


class JdyCorpTest(unittest.TestCase):
    def test_企业列表标注当前企业并过滤已注销(self):
        adapter = make_adapter(FakeClient())
        data = adapter.corps()
        self.assertEqual(data["current"], 5634968)
        names = [c["corpName"] for c in data["items"]]
        self.assertNotIn("已注销企业", names)
        # 当前企业排首位
        self.assertTrue(data["items"][0]["current"])
        self.assertEqual(data["items"][0]["corpId"], 1542594)

    def test_切换企业后当前企业变化(self):
        client = FakeClient()
        adapter = make_adapter(client)
        result = adapter.switch_corp(5246953)
        self.assertEqual(client.switched, [5246953])
        self.assertEqual(result["corp"]["corpName"], "陈凌峰")
        self.assertEqual(adapter.corps()["current"], 5246953)

    def test_切换非法企业拒绝(self):
        adapter = make_adapter(FakeClient())
        with self.assertRaises(BridgeError) as ctx:
            adapter.switch_corp(99999)
        self.assertEqual(ctx.exception.code, "CORP_NOT_FOUND")

    def test_未开通服务时账套列表降级不抛错(self):
        adapter = make_adapter(NoServiceClient())
        data = adapter.list_accounts()
        self.assertEqual(data["items"], [])
        self.assertEqual(data["reason"], "NO_CLOUD_SERVICE")
        self.assertIn("切换", data["message"])


class QrImageTest(unittest.TestCase):
    def test_二维码图片_mime_归一(self):
        jpg = "data:image/png;base64,/9j/4AAQSkZJRg=="      # 接口声明 png、实际 jpg
        png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUg=="
        self.assertTrue(_normalize_data_uri(jpg).startswith("data:image/jpeg"))
        self.assertTrue(_normalize_data_uri(png).startswith("data:image/png"))
        self.assertEqual(_normalize_data_uri("https://x/y.png"), "https://x/y.png")


class LoginLockTest(unittest.TestCase):
    """密码登录被金蝶风控锁定的识别与冷却（避免每次启动都撞一次密码登录）。"""

    def test_识别锁定错误(self):
        self.assertTrue(login_locked("该账号密码登录次数已达最大限制 20 次。请使用验证码登录、扫码登录"))
        self.assertTrue(login_locked("次数已达最大限制，请使用验证码登录"))
        self.assertFalse(login_locked("账号或密码错误"))
        self.assertFalse(login_locked(""))

    def test_锁定冷却标记(self):
        tmp = tempfile.mkdtemp(prefix="fxy-lock-")
        old = os.environ.get("FXY_COOKIE_JAR")
        os.environ["FXY_COOKIE_JAR"] = os.path.join(tmp, "jdy-cookies.json")
        try:
            adapter = JdyAdapter()
            self.assertEqual(adapter._locked_until(), 0.0)
            adapter._mark_locked()
            self.assertGreater(adapter._locked_until(), time.time())
            # 冷却标记落盘（restore 据此跳过密码重登）
            self.assertTrue(os.path.exists(adapter._lock_file()))
        finally:
            if old is None:
                os.environ.pop("FXY_COOKIE_JAR", None)
            else:
                os.environ["FXY_COOKIE_JAR"] = old


if __name__ == "__main__":
    unittest.main()
