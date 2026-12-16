"""旧账导入桥接自检：假纷析云服务端 + 客户端服务，验证 授权→平台登录→账套→批量导入 全链路。

运行：python3 -m unittest tests.test_fxy_bridge -v
"""
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import requests

from fxy_bridge.fxy.client import LOGIN_DEVICE
from fxy_bridge.platforms import registry
from fxy_bridge.platforms.jdy.adapter import JdyAdapter
from fxy_bridge.server import app

# 测试隔离：凭据/会话落盘改到临时目录，避免污染用户真实加密存储（FXY_DATA_DIR 决定密钥与默认位置）
os.environ["FXY_DATA_DIR"] = tempfile.mkdtemp(prefix="fxy-test-")
os.environ["FXY_CREDENTIAL_FILE"] = os.path.join(os.environ["FXY_DATA_DIR"], "credentials.json")
os.environ["FXY_SESSION_FILE"] = os.path.join(os.environ["FXY_DATA_DIR"], "fxy-session.json")

TOKEN = "tok-123"
IMPORTED = []
PUSHED = []

JDY_ACCOUNT_ROW = {"id": "1", "number": "1001", "name": "库存现金", "dcType": "借",
                   "groupName": "流动资产", "itemClassId": "0", "cur": ["RMB"], "cash": True}
JDY_VOUCHER_ROW = {"voucherNo": "记-1", "date": "2025-01-31", "explanation": "销售商品",
                   "userName": "柯清华", "checkName": "",
                   "entries": [{"accountName": "1001 库存现金", "dc": 1, "amount": "100.00"},
                               {"accountName": "6001 主营业务收入", "dc": 2, "amount": "100.00"}]}
JDY_INVOICE_ROW = {"feature": 1, "number": "88880001", "code": "044032000110", "electCode": "",
                   "date": "2025-01-15", "type": 1, "cateGory": 0, "status": 1,
                   "customName": "测试客户有限公司", "taxNo": "91350100MA34TEST0X",
                   "amount": "1000", "taxAmount": "130", "totalAmount": "1130",
                   "remark": "测试发票", "voucherNo": "记-1", "yearPeriod": 202501,
                   "entry": [{"name": "测试商品", "spec": "", "unit": "个", "qty": "1",
                              "price": "1000", "amount": "1000", "taxRate": "13", "taxAmount": "130"}]}
JDY_CASHIER_ACCOUNT_ROW = {"id": "1", "number": "001", "name": "库存现金", "type": 1,
                           "currency": "RMB", "bankNo": "", "accountNumber": "1001"}
JDY_JOURNAL_INIT_ROW = {"id": "100", "cashierAccountId": "1", "date": "2000-01-01",
                        "explanation": "初始余额", "type": "", "balance": "500",
                        "debit": "0", "credit": "0"}
JDY_JOURNAL_ROW = {"id": "101", "cashierAccountId": "1", "date": "2025-01-31",
                   "explanation": "销售商品", "debit": "100", "credit": "0", "balance": "600",
                   "voucherNo": "202501 记-1", "accountNumber": "6001",
                   "accountFullName": "主营业务收入", "accountName": "测试客户有限公司",
                   "serialNum": "", "remark": "", "rate": "1", "currencyName": "人民币"}
JDY_ASSET_TYPE_ROW = {"id": "t1", "number": "001", "name": "房屋、建筑物", "deprMethod": 100,
                      "usageYear": 20, "salvageRate": "0.05", "faAcctId": "1", "deprAcctId": "1"}
JDY_DEPT_ROW = {"id": "d1", "number": "06", "name": "生产部"}
JDY_ASSET_CARD_ROW = {"card": {"number": "01", "name": "厂房", "typeId": "t1",
                               "beginDate": "2021-05-01", "state": 1, "deprMethod": 100,
                               "lifePeriods": 240, "usagePeriods": 42, "orgVal": "580000",
                               "orgCredit": "0", "deprService": "96425", "perDepreciation": "2295.83",
                               "salvageRate": "0.05", "faAcctId": "1", "deprAcctId": "1",
                               "feeAcctId": "1", "faCleanAccountId": "0", "taxAccountId": "0",
                               "deptIds": ["d1"], "remark": "", "addPeriod": 202501},
                      "typeName": "房屋、建筑物", "departmentName": "生产部"}


CORPS = [
    {"corpId": 1, "corpName": "测试企业", "userId": 11, "tid": 111, "admin": True},
    {"corpId": 2, "corpName": "无服务企业", "userId": 22, "tid": 222, "admin": False},
]


class FakeJdyClient:
    """替身精斗云客户端：架构要求拉取在客户端本地执行，测试以替身验证清洗+push 链路。"""

    init_data = True  # 真实 /sys/v1/init 可能返回 bool，适配器须强转 dict

    def __init__(self):
        self.current_user_id = 11

    def login(self, account, password):
        return None

    def corp_current(self):
        row = next((c for c in CORPS if c["userId"] == self.current_user_id), CORPS[0])
        return {"corpInfo": {"corpName": row["corpName"], "userName": "u",
                             "corpId": row["corpId"], "userId": row["userId"]}}

    def corps(self):
        return [dict(c) for c in CORPS]

    def switch_corp(self, user_id):
        self.current_user_id = int(user_id)
        return next(c for c in CORPS if c["userId"] == self.current_user_id)

    qr_state = "waiting"

    def wechat_qr(self):
        return {"key": "qr-key-1", "image": "data:image/jpeg;base64,/9j/4AAQSkZJRg=="}

    def wechat_qr_poll(self, key):
        if FakeJdyClient.qr_state == "ok":
            return {"state": "ok", "account": "130****2565"}
        return {"state": "waiting"}

    def services(self, page_size=3, **kw):
        return {"count": 1, "itemList": [{"serviceName": "云会计"}]}

    def vip_accounts(self):
        return {"items": [{"acctId": "9001", "name": "账套A", "currentPeriod": 202501}]}

    def open_account(self, acct_id):
        pass

    def account_info(self):
        return {"CURPERIOD": 202501, "PERIOD": 202501}

    def fi(self, method, path, body=None, params=None):
        if path == "/bs/v1/account/list":
            return {"rows": [JDY_ACCOUNT_ROW]}
        if path == "/bs/v1/account-class":
            return {"rows": [{"name": n} for n in ("资产", "负债", "所有者权益", "成本", "损益")]}
        if path == "/gl/v1/itemClass":
            return {"rows": []}
        return {}

    vouchers_empty = False

    def vouchers(self, from_period, to_period, page=1, page_size=50):
        if FakeJdyClient.vouchers_empty:
            return {"rows": [], "totalPage": 1}
        return {"rows": [JDY_VOUCHER_ROW], "totalPage": 1}

    def finance_balances(self):
        return [{"number": "1001", "name": "库存现金", "dcType": "借", "itemId": "0",
                 "beginBalance": "500", "beginBalanceFor": "500", "beginQty": "0", "cur": "RMB",
                 "ytdDebit": "0", "ytdCredit": "0", "ytdBeginBalance": "500"}]

    def invoices(self, feature, from_date, to_date, page=1, page_size=100):
        if feature == 1:
            return {"rows": [JDY_INVOICE_ROW], "totalPage": 1}
        return {"rows": [], "totalPage": 1}

    def cashier_accounts(self):
        return [JDY_CASHIER_ACCOUNT_ROW]

    def journals(self, account_id, from_period, to_period, page=1, page_size=100):
        return {"rows": [JDY_JOURNAL_INIT_ROW, JDY_JOURNAL_ROW], "totalPage": 1}

    def asset_types(self):
        return [JDY_ASSET_TYPE_ROW]

    def asset_cards(self, period, page=1, rows=50):
        return {"rows": [JDY_ASSET_CARD_ROW], "totalPage": 1}

    def aux_departments(self, page_size=500):
        return [JDY_DEPT_ROW]


class FakeJdyAdapter(JdyAdapter):
    """注册表替身：仅替换上游 HTTP 客户端，适配器编排逻辑走真实代码。"""
    extra_warnings = []

    def __init__(self):
        super().__init__()
        self.client = FakeJdyClient()

    def build_payload(self, ledger, opts):
        payload = super().build_payload(ledger, opts)
        if FakeJdyAdapter.extra_warnings:
            payload.warnings = list(payload.warnings or []) + list(FakeJdyAdapter.extra_warnings)
        return payload


class FakeFxy(BaseHTTPRequestHandler):
    push_data = None

    def log_message(self, *a):
        pass

    def _json(self, payload, headers=None):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        if self.path == "/login":
            form = parse_qs(raw.decode())
            assert form.get("mobile") == ["13800000000"], form
            # 服务端按 device 同端互斥：客户端必须用自己的 device，带 pc 会把网页端登录挤掉
            assert form.get("device") == [LOGIN_DEVICE], form
            assert LOGIN_DEVICE != "pc", "客户端 device 不能与网页端 pc 相同"
            self._json({"success": True, "data": {"realName": "测试用户"}}, {"Token-Value": TOKEN})
            return
        # 其余接口必须带授权头
        assert self.headers.get("v5token") == TOKEN, "缺少 v5token 授权头"
        body = json.loads(raw or b"{}")
        if self.path == "/sync/jdy/push":
            PUSHED.append(body)
            response = {"success": True}
            if FakeFxy.push_data is not None:
                response["data"] = FakeFxy.push_data
            self._json(response)
        else:
            self._json({"success": False, "msg": "not found"})


class FakeFxyProxied(FakeFxy):
    """模拟生产 nginx：根路径 /login 返回 SPA HTML，API 挂在 /api 前缀下。"""

    def do_POST(self):
        if self.path == "/login":
            # 必须读完请求体，否则残留数据触发 TCP RST 污染客户端复用连接
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html>spa fallback</html>")
            return
        if self.path.startswith("/api/"):
            self.path = self.path[4:]
            return super().do_POST()
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(404)
        self.end_headers()


class FxyBridgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.restore_session = lambda: None  # 跳过真实精斗云会话恢复（避免外网请求）
        cls._real_jdy = registry.get("jdy")
        registry.register(FakeJdyAdapter)  # 精斗云拉取在客户端本地执行，测试用替身
        cls.fxy = ThreadingHTTPServer(("127.0.0.1", 0), FakeFxy)
        cls.fxy_base = "http://127.0.0.1:%d" % cls.fxy.server_address[1]
        cls.app = app.make_server("127.0.0.1", 0)
        cls.app_base = "http://127.0.0.1:%d" % cls.app.server_address[1]
        for srv in (cls.fxy, cls.app):
            threading.Thread(target=srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        registry.register(cls._real_jdy)
        cls.fxy.shutdown()
        cls.app.shutdown()

    def test_授权到批量导入全链路(self):
        s = requests.Session()
        base = self.app_base

        # 平台卡片由注册表驱动
        platforms = s.get(base + "/api/platforms").json()["platforms"]
        jdy = next(p for p in platforms if p["id"] == "jdy")
        self.assertEqual(jdy["loginFields"][0]["name"], "account")

        # 未授权时 me 返回 authorized=False
        self.assertFalse(s.get(base + "/api/fxy/me").json()["authorized"])

        # 1. 纷析云账号授权
        r = s.post(base + "/api/fxy/login", json={
            "baseUrl": self.fxy_base, "mobile": "13800000000", "password": "pwd"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["user"], "测试用户")
        self.assertTrue(s.get(base + "/api/fxy/me").json()["authorized"])

        # 仅授权纷析云、未登录精斗云工作台时，浏览接口应 401 而非崩溃
        self.assertEqual(s.get(base + "/api/platforms/jdy/me").status_code, 401)
        self.assertEqual(s.get(base + "/api/platforms/jdy/accounts").status_code, 401)

        # 2. 精斗云登录（客户端本地执行）
        r = s.post(base + "/api/platforms/jdy/login", json={"account": "jdy-user", "password": "jdy-pwd"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["corp"]["corpName"], "测试企业")
        self.assertIn("jdy", s.get(base + "/api/fxy/me").json()["platforms"])

        # 3. 账套列表（统一形态 {total, items}，含准则识别）
        r = s.get(base + "/api/platforms/jdy/accounts")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["accounts"]["items"][0]["acctId"], "9001")

        # 4. 批量导入：客户端本地拉取+清洗后 push 清洗数据到服务端
        r = s.post(base + "/api/import", json={
            "platform": "jdy", "acctId": "9001", "companyName": "账套A", "vatType": "SMALL_SCALE",
            "accountStandard": "BUSINESS", "standardAuto": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["subjects"], 1)
        self.assertEqual(r.json()["vouchers"], 2)
        pushed = PUSHED[-1]
        self.assertEqual(pushed["companyName"], "账套A")
        # 自动匹配账套实际准则（类别名识别为小企业），覆盖传入的默认 BUSINESS
        self.assertEqual(pushed["accountStandard"], "SMALL_BUSINESS")
        self.assertEqual(pushed["subjects"][0]["code"], "1001")
        self.assertEqual(pushed["subjects"][0]["cash"], "是")
        self.assertEqual(pushed["vouchers"][0]["借方金额"], 100.0)
        self.assertEqual(pushed["vouchers"][1]["贷方金额"], 100.0)
        self.assertEqual(len(pushed["balances"]), 1)
        self.assertEqual(pushed["balances"][0]["beginBalance"], 500.0)
        self.assertEqual(pushed["enableDate"], "2025-01-01")
        # 发票 / 出纳账户 / 日记账模块随凭证一并推送
        self.assertEqual(r.json()["invoices"], 1)
        self.assertEqual(r.json()["journals"], 1)
        self.assertEqual(pushed["invoices"][0]["type"], "OUT")
        self.assertEqual(pushed["invoices"][0]["invoiceNumber"], "88880001")
        self.assertEqual(pushed["invoices"][0]["newCategory"], "增值税专用发票")
        self.assertEqual(pushed["invoices"][0]["voucherPeriod"], "202501")
        self.assertEqual(pushed["invoices"][0]["items"][0]["goodsName"], "测试商品")
        self.assertEqual(pushed["cashierAccounts"][0]["code"], "001")
        self.assertEqual(pushed["cashierAccounts"][0]["beginBalance"], 500.0)
        self.assertEqual(pushed["cashierAccounts"][0]["subjectCode"], "1001")
        self.assertEqual(pushed["journals"][0]["accountCode"], "001")
        self.assertEqual(pushed["journals"][0]["debit"], 100.0)
        self.assertEqual(pushed["journals"][0]["voucherNo"], "记-1")
        self.assertEqual(pushed["journals"][0]["voucherPeriod"], "202501")
        self.assertEqual(pushed["journals"][0]["oppositeSubjectCode"], "6001")
        # 资产类别 + 卡片随导入推送（录入期间 = 账套当前会计期间）
        self.assertEqual(r.json()["assets"], 1)
        self.assertEqual(pushed["assetTypes"][0]["code"], "001")
        self.assertEqual(pushed["assetTypes"][0]["useMonth"], 240)
        self.assertEqual(pushed["assetTypes"][0]["residualRate"], 5.0)
        self.assertEqual(pushed["assetTypes"][0]["assetSubjectCode"], "1001")
        asset = pushed["assets"][0]
        self.assertEqual(asset["code"], "01")
        self.assertEqual(asset["assetsType"], "001")
        self.assertEqual(asset["entryDate"], "2025-01-01")
        self.assertEqual(asset["useMonth"], 42)
        self.assertEqual(asset["expectUseMonth"], 240)
        self.assertEqual(asset["originalValue"], 580000.0)
        self.assertEqual(asset["totalDepreciation"], 96425.0)
        self.assertEqual(asset["residualRate"], 0.05)
        self.assertEqual(asset["deptCode"], "06")
        self.assertIs(asset["isPeriod"], True)

        # 5. 解除授权后导入拒绝
        s.post(base + "/api/fxy/logout")
        r = s.post(base + "/api/import", json={
            "platform": "jdy", "acctId": "9001", "companyName": "账套A"})
        self.assertEqual(r.status_code, 401)

    def test_企业切换与无服务降级(self):
        s = requests.Session()
        base = self.app_base
        s.post(base + "/api/platforms/jdy/login", json={"account": "jdy-user", "password": "jdy-pwd"})

        # 企业列表：标注当前企业
        r = s.get(base + "/api/platforms/jdy/corps")
        self.assertEqual(r.status_code, 200, r.text)
        data = r.json()
        self.assertEqual(len(data["items"]), 2)
        self.assertEqual(data["current"], 11)
        self.assertTrue(next(c for c in data["items"] if c["userId"] == 11)["current"])

        # 非法 / 缺失企业标识
        self.assertEqual(s.post(base + "/api/platforms/jdy/corp", json={}).status_code, 400)
        self.assertEqual(s.post(base + "/api/platforms/jdy/corp", json={"userId": 999}).status_code, 400)

        # 切换企业后 me / 列表均反映新企业
        r = s.post(base + "/api/platforms/jdy/corp", json={"userId": 22})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["corp"]["corpName"], "无服务企业")
        self.assertEqual(s.get(base + "/api/platforms/jdy/me").json()["corp"]["corpName"], "无服务企业")
        self.assertEqual(s.get(base + "/api/platforms/jdy/corps").json()["current"], 22)

    def test_导入失败记录可二次查阅(self):
        s = requests.Session()
        base = self.app_base
        s.post(base + "/api/platforms/jdy/login", json={"account": "jdy-user", "password": "jdy-pwd"})
        s.post(base + "/api/fxy/login", json={
            "baseUrl": self.fxy_base, "mobile": "13800000000", "password": "pwd"})
        s.post(base + "/api/failures/jdy/clear", json={})

        # 空凭证 -> 导入失败，并落失败记录
        FakeJdyClient.vouchers_empty = True
        try:
            r = s.post(base + "/api/import", json={
                "platform": "jdy", "acctId": "9001", "companyName": "账套A"})
            self.assertEqual(r.status_code, 502, r.text)
            self.assertEqual(r.json()["code"], "EMPTY_VOUCHERS")

            items = s.get(base + "/api/failures/jdy").json()["failures"]
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["acctId"], "9001")
            self.assertEqual(items[0]["name"], "账套A")
            self.assertIn("没有任何凭证", items[0]["msg"])
        finally:
            FakeJdyClient.vouchers_empty = False

        # 重新导入成功 -> 该账套失败记录自动移除；期初不平则转为常驻告警
        r = s.post(base + "/api/import", json={
            "platform": "jdy", "acctId": "9001", "companyName": "账套A"})
        self.assertEqual(r.status_code, 200, r.text)
        issues = s.get(base + "/api/failures/jdy").json()
        self.assertEqual(issues["failures"], [])
        self.assertEqual(len(issues["warnings"]), 1)
        self.assertEqual(issues["warnings"][0]["acctId"], "9001")
        self.assertIn("期初借贷不平衡", issues["warnings"][0]["msg"])
        # 只清告警
        self.assertGreaterEqual(s.post(base + "/api/failures/jdy/clear", json={"kind": "warning"}).json()["cleared"], 1)
        self.assertEqual(s.get(base + "/api/failures/jdy").json()["warnings"], [])

        # 清空接口
        from fxy_bridge.core import failures
        failures.record("jdy", acct_id="9002", name="账套B", message="模拟失败", code="BAD")
        self.assertGreaterEqual(s.post(base + "/api/failures/jdy/clear", json={}).json()["cleared"], 1)
        self.assertEqual(s.get(base + "/api/failures/jdy").json()["failures"], [])

    def test_导入结果合并服务端与本地告警(self):
        s = requests.Session()
        base = self.app_base
        s.post(base + "/api/platforms/jdy/login", json={"account": "jdy-user", "password": "jdy-pwd"})
        s.post(base + "/api/fxy/login", json={
            "baseUrl": self.fxy_base, "mobile": "13800000000", "password": "pwd"})
        s.post(base + "/api/failures/jdy/clear", json={})
        FakeFxy.push_data = {"warnings": ["  服务端告警：现金流项目未匹配  ", "", None]}
        FakeJdyAdapter.extra_warnings = ["客户端告警：跳过预算凭证"]
        try:
            r = s.post(base + "/api/import", json={
                "platform": "jdy", "acctId": "9001", "companyName": "账套A"})
            self.assertEqual(r.status_code, 200, r.text)
            body = r.json()
            self.assertEqual(body["warnings"], [
                "客户端告警：跳过预算凭证",
                "服务端告警：现金流项目未匹配",
            ])
            issues = s.get(base + "/api/failures/jdy").json()
            self.assertEqual(len(issues["warnings"]), 1)
            self.assertIn("客户端告警：跳过预算凭证", issues["warnings"][0]["msg"])
            self.assertIn("服务端告警：现金流项目未匹配", issues["warnings"][0]["msg"])

            # 服务端未返回 data（无告警）时仍保留客户端 payload.warnings 并去空
            FakeFxy.push_data = None
            s.post(base + "/api/failures/jdy/clear", json={})
            r = s.post(base + "/api/import", json={
                "platform": "jdy", "acctId": "9001", "companyName": "账套A"})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()["warnings"], ["客户端告警：跳过预算凭证"])
        finally:
            FakeFxy.push_data = None
            FakeJdyAdapter.extra_warnings = []

    def test_扫码登录(self):
        s = requests.Session()
        base = self.app_base

        # 获取二维码
        r = s.post(base + "/api/platforms/jdy/qr")
        self.assertEqual(r.status_code, 200, r.text)
        qr = r.json()
        self.assertEqual(qr["key"], "qr-key-1")
        self.assertTrue(qr["image"].startswith("data:image/"))

        # 未扫码 -> waiting；扫码确认 -> ok 并建立登录态
        self.assertEqual(s.post(base + "/api/platforms/jdy/qr-poll", json={"key": qr["key"]}).json()["state"], "waiting")
        FakeJdyClient.qr_state = "ok"
        try:
            r = s.post(base + "/api/platforms/jdy/qr-poll", json={"key": qr["key"]})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()["state"], "ok")
            self.assertEqual(r.json()["corp"]["corpName"], "测试企业")
        finally:
            FakeJdyClient.qr_state = "waiting"

        # 登录态已生效，且二维码一次性
        self.assertEqual(s.get(base + "/api/platforms/jdy/accounts").status_code, 200)
        self.assertEqual(s.post(base + "/api/platforms/jdy/qr-poll", json={"key": qr["key"]}).status_code, 409)

        # 不支持扫码登录的平台返回 404
        self.assertEqual(s.post(base + "/api/platforms/nmy/qr").status_code, 404)

    def test_nginx_api前缀自动探测(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeFxyProxied)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            s = requests.Session()
            r = s.post(self.app_base + "/api/fxy/login", json={
                "baseUrl": "http://127.0.0.1:%d" % srv.server_address[1],
                "mobile": "13800000000", "password": "pwd"})
            self.assertEqual(r.status_code, 200, r.text)
            # 后续接口走探测到的 /api 前缀
            r = s.post(self.app_base + "/api/platforms/jdy/login", json={"account": "u", "password": "p"})
            self.assertEqual(r.status_code, 200, r.text)
            r = s.get(self.app_base + "/api/platforms/jdy/accounts")
            self.assertEqual(r.status_code, 200, r.text)
        finally:
            srv.shutdown()


class VoucherNoTest(unittest.TestCase):
    """凭证字号归一：服务端按「字-编号」拆分，上游自定义字自带 "-" 时需折叠。"""

    def test_凭证字号归一(self):
        from fxy_bridge.platforms.jdy.mapper import _voucher_no

        self.assertEqual(_voucher_no("记-1"), "记-1")
        self.assertEqual(_voucher_no("记-果汁-12"), "记果汁-12")
        self.assertEqual(_voucher_no("1"), "记-1")
        self.assertEqual(_voucher_no(""), "")


class PushWarningsTest(unittest.TestCase):
    """服务端导入告警提取：兼容 FxyClient.push 返回 data 与完整响应两种形状。"""

    def test_解析服务端告警与去空(self):
        from fxy_bridge.server.routes import _clean_warnings, _push_warnings

        self.assertEqual(_push_warnings({"warnings": [" 告警A ", "", None]}), ["告警A"])
        self.assertEqual(_push_warnings({"data": {"warnings": ["告警B"]}}), ["告警B"])
        self.assertEqual(_push_warnings({"warnings": "告警C"}), ["告警C"])
        self.assertEqual(_push_warnings(None), [])
        self.assertEqual(_push_warnings({"data": None}), [])
        self.assertEqual(_clean_warnings(["x", " ", None], ["x", "y"]), ["x", "y"])
        self.assertEqual(_clean_warnings([None], [], None), [])


if __name__ == "__main__":
    unittest.main()
