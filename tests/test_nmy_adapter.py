"""柠檬云适配器自检：清洗映射单测 + 假客户端全链路（授权→登录→账套→导入）。

运行：python3 -m unittest tests.test_nmy_adapter -v
"""
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

from fxy_bridge.core.errors import SessionError
from fxy_bridge.platforms import registry
from fxy_bridge.platforms.nmy.adapter import NmyAdapter
from fxy_bridge.platforms.nmy.mapper import clean_balances, clean_subjects, clean_vouchers, map_standard
from fxy_bridge.server import app

# 测试隔离：凭据/会话落盘改到临时目录，避免污染用户真实加密存储（FXY_DATA_DIR 决定密钥与默认位置）
os.environ["FXY_DATA_DIR"] = tempfile.mkdtemp(prefix="fxy-test-")
os.environ["FXY_CREDENTIAL_FILE"] = os.path.join(os.environ["FXY_DATA_DIR"], "credentials.json")
os.environ["FXY_SESSION_FILE"] = os.path.join(os.environ["FXY_DATA_DIR"], "fxy-session.json")

PUSHED = []

NMY_SUBJECT_ROW = {"asubId": 1, "asubCode": "1001", "asubName": "库存现金", "asubType": 1,
                   "direction": 1, "assistingAccounting": 0, "aatypeNames": "",
                   "foreigncurrency": 0, "fcAdjust": 0, "fcItems": []}
NMY_VOUCHER_ROW = {"vgName": "记", "vnum": 1, "vdate": "2025/1/31 0:00:00",
                   "preparedBy": "柯清华", "approvedBy": "",
                   "voucherLines": [
                       {"asubName": "1001 库存现金", "description": "销售商品", "debit": 100.0, "credit": 0.0},
                       {"asubName": "6001 主营业务收入", "description": "销售商品", "debit": 0.0, "credit": 100.0}]}


class NmyMapperTest(unittest.TestCase):
    def test_科目清洗(self):
        out = clean_subjects([NMY_SUBJECT_ROW])
        self.assertEqual(out[0]["code"], "1001")
        self.assertEqual(out[0]["name"], "库存现金")
        self.assertEqual(out[0]["type"], "流动资产")
        self.assertEqual(out[0]["balanceDirection"], "借")
        self.assertNotIn("auxiliaryAccounting", out[0])

    def test_辅助核算归一为斜杠分割(self):
        row = dict(NMY_SUBJECT_ROW, asubCode="112301", assistingAccounting=1, aatypeNames="客户,部门")
        out = clean_subjects([row])
        self.assertEqual(out[0]["auxiliaryAccounting"], "客户/部门")

    def test_外币与期末调汇(self):
        row = dict(NMY_SUBJECT_ROW, foreigncurrency=1, fcAdjust=1,
                   fcItems=[{"fcCode": "RMB"}, {"fcCode": "USD"}])
        out = clean_subjects([row])
        self.assertEqual(out[0]["currencyAccounting"], "USD")
        self.assertEqual(out[0]["adjustments"], "是")

    def test_凭证清洗每分录一行(self):
        out = clean_vouchers([NMY_VOUCHER_ROW])
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["凭证字号"], "记-1")
        self.assertEqual(out[0]["日期"], "2025-1-31")
        self.assertEqual(out[0]["科目"], "1001 库存现金")
        self.assertEqual(out[0]["借方金额"], 100.0)
        self.assertEqual(out[1]["贷方金额"], 100.0)
        self.assertEqual(out[0]["制单人"], "柯清华")

    def test_凭证字含分隔符时折叠并保证编号唯一(self):
        """柠檬云自定义凭证字可含「-」（如 记-果汁），服务端按「字-编号」拆分会崩。"""
        rows = [
            {"vgName": "记-果汁", "vnum": 1, "vdate": "2019/9/30 0:00:00", "voucherLines": [
                {"asubName": "1001 库存现金", "description": "", "debit": 10.0, "credit": 0.0}]},
            {"vgName": "记-果汁", "vnum": 2, "vdate": "2019/9/30 0:00:00", "voucherLines": [
                {"asubName": "1001 库存现金", "description": "", "debit": 20.0, "credit": 0.0}]},
        ]
        out = clean_vouchers(rows)
        self.assertEqual([r["凭证字号"] for r in out], ["记果汁-1", "记果汁-2"])
        # 服务端口径：按 "-" 拆分后第二段必须是数字
        self.assertTrue(all(r["凭证字号"].split("-")[1].isdigit() for r in out))

        # 编号缺失/重复时按同字同日期顺序补号
        dup = [
            {"vgName": "记", "vnum": 7, "vdate": "2020/1/31 0:00:00", "voucherLines": [
                {"asubName": "1001 库存现金", "description": "", "debit": 1.0, "credit": 0.0}]},
            {"vgName": "记", "vnum": 7, "vdate": "2020/1/31 0:00:00", "voucherLines": [
                {"asubName": "1001 库存现金", "description": "", "debit": 1.0, "credit": 0.0}]},
            {"vgName": "记", "vnum": None, "vdate": "2020/1/31 0:00:00", "voucherLines": [
                {"asubName": "1001 库存现金", "description": "", "debit": 1.0, "credit": 0.0}]},
        ]
        codes = [r["凭证字号"] for r in clean_vouchers(dup)]
        self.assertEqual(codes, ["记-7", "记-8", "记-9"])
        self.assertEqual(len(set(codes)), 3)

    def test_辅助核算分录重建(self):
        row = {"vgName": "记", "vnum": 3, "vdate": "2018/7/31 0:00:00", "preparedBy": "u", "approvedBy": "",
               "voucherLines": [{"asubCode": "122102", "assistingAccounting": 1, "aacode": "25",
                                 "asubName": "122102 其他应收款-备用金_1陈林",
                                 "asubAAName": "122102 其他应收款-备用金",
                                 "description": "备用金", "debit": 100.0, "credit": 0.0}]}
        aux = {"25": {"code": "1", "name": "陈林", "category": "职员"}}
        out = clean_vouchers([row], aux_by_id=aux, subject_categories={"122102": ["职员"]})
        self.assertEqual(out[0]["科目"], "122102_1 其他应收款-备用金_陈林")
        # 无档案时退回后缀段
        out2 = clean_vouchers([row], aux_by_id={}, subject_categories={})
        self.assertEqual(out2[0]["科目"], "122102_1陈林 其他应收款-备用金_1陈林")

    def test_准则映射(self):
        self.assertEqual(map_standard(1), "SMALL_BUSINESS")
        self.assertEqual(map_standard(2), "BUSINESS")
        self.assertEqual(map_standard(2, 1), "BUSINESS20191")
        self.assertEqual(map_standard(2, 2), "BUSINESS20192")
        self.assertEqual(map_standard(3), "NONGOVERNMENTAL")
        self.assertEqual(map_standard(4), "FARMER")
        self.assertEqual(map_standard(6), "TRADE_UNION")
        self.assertIsNone(map_standard(7))  # 农村集体经济组织无对应枚举
        self.assertIsNone(map_standard(None))

    def test_期初余额清洗(self):
        leaf = {"asubCode": "1001", "asubName": "库存现金", "direction": 1, "isLeafNode": True,
                "initial": "1000.50", "debit": "200", "credit": "100", "initialQut": "0", "initialFC": "0", "forency": ""}
        parent = dict(leaf, asubCode="1000", isLeafNode=False, initial="9999")
        zero = dict(leaf, asubCode="1002", initial="0", debit="0", credit="0")
        fc = dict(leaf, asubCode="100201", forency="USD", initialFC="100", initial="700")
        out = clean_balances([leaf, parent, zero, fc])
        self.assertEqual(len(out), 2)  # 父级与全零行跳过
        self.assertEqual(out[0]["code"], "1001")
        self.assertEqual(out[0]["beginBalance"], 1000.5)
        self.assertEqual(out[0]["yearTotalDebit"], 200.0)
        self.assertEqual(out[0]["yearTotalCredit"], 100.0)
        self.assertEqual(out[0]["balanceDirection"], "借")
        self.assertNotIn("currency", out[0])
        self.assertEqual(out[1]["currency"], "USD")
        self.assertEqual(out[1]["originalCurrency"], 100.0)


class FakeNmyClient:
    """替身柠檬云客户端：不触网，验证适配器编排与清洗+push 链路。"""

    def __init__(self):
        self.account = None
        self.appasid = None
        self.expired = False

    def login(self, account, password):
        self.account = account
        return {"access_token": "t"}

    def user_info(self):
        return {"userName": "测试用户", "mobile": "13800000000"}

    def top_info(self):
        return {"accountList": [{"asid": 9001, "appAsId": "9001X", "asname": "账套A",
                                 "accountStandard": 1, "asStartYear": 2025, "asStartMonth": 1}]}

    def switch_account(self, asid):
        if self.expired:
            raise SessionError("柠檬云登录已失效（410）：可能是账号在其他端登录，或会话已过期，请重新登录", "SESSION_EXPIRED")
        self.appasid = f"{asid}X"
        return {"appAsid": self.appasid}

    def account_info(self):
        return {"accountStandard": 1, "subAccountingStandard": 0, "asubLength": "4222", "asStartDate": "2025-01-01"}

    def periods(self):
        return [{"pid": 1, "year": 2025, "sn": 1}, {"pid": 2, "year": 2025, "sn": 2}]

    def subjects(self):
        return [NMY_SUBJECT_ROW]

    def vouchers(self, period_start, period_end, page=1, page_size=50):
        return {"data": [NMY_VOUCHER_ROW], "count": 1}

    def initial_balances(self):
        return [{"asubCode": "1001", "asubName": "库存现金", "direction": 1, "isLeafNode": True,
                 "initial": "1000.50", "debit": "0", "credit": "0", "initialQut": "0", "initialFC": "0", "forency": ""}]

    def save_token(self, path):
        pass


class FakeNmyAdapter(NmyAdapter):
    def __init__(self):
        super().__init__()
        self.client = FakeNmyClient()


class FakeFxy(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/login":
            body = json.dumps({"success": True, "data": {"realName": "测试用户"}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Token-Value", "tok-nmy")
            self.end_headers()
            self.wfile.write(body)
            return
        assert self.headers.get("v5token") == "tok-nmy"
        if self.path == "/sync/jdy/push":
            PUSHED.append(json.loads(raw or b"{}"))
        body = json.dumps({"success": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)


class BalanceWarningTest(unittest.TestCase):
    def test_期初平衡预检(self):
        from fxy_bridge.core.model import ImportPayload
        from fxy_bridge.server.routes import _balance_warning
        p = ImportPayload(company_name="x", balances=[
            {"beginBalance": 100.0, "balanceDirection": "借"},
            {"beginBalance": 100.0, "balanceDirection": "贷"}])
        self.assertEqual(_balance_warning(p), {})
        p.balances.pop()
        w = _balance_warning(p)
        self.assertIn("balanceWarning", w)
        self.assertIn("100.00", w["balanceWarning"])


class NmyBridgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.restore_session = lambda: None
        cls._real_nmy = registry.get("nmy")
        registry.register(FakeNmyAdapter)
        cls.fxy = ThreadingHTTPServer(("127.0.0.1", 0), FakeFxy)
        cls.fxy_base = "http://127.0.0.1:%d" % cls.fxy.server_address[1]
        cls.app = app.make_server("127.0.0.1", 0)
        cls.base = "http://127.0.0.1:%d" % cls.app.server_address[1]
        for srv in (cls.fxy, cls.app):
            threading.Thread(target=srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        registry.register(cls._real_nmy)
        cls.fxy.shutdown()
        cls.app.shutdown()

    def test_柠檬云全链路(self):
        s = requests.Session()
        platforms = s.get(self.base + "/api/platforms").json()["platforms"]
        nmy = next(p for p in platforms if p["id"] == "nmy")
        self.assertEqual(nmy["loginFields"][0]["name"], "account")

        s.post(self.base + "/api/fxy/login", json={
            "baseUrl": self.fxy_base, "mobile": "13800000000", "password": "pwd"})
        r = s.post(self.base + "/api/platforms/nmy/login", json={"account": "13800000000", "password": "pwd"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["corp"]["corpName"], "测试用户")

        r = s.get(self.base + "/api/platforms/nmy/accounts")
        self.assertEqual(r.status_code, 200, r.text)
        item = r.json()["accounts"]["items"][0]
        self.assertEqual(item["acctId"], 9001)
        self.assertEqual(item["standard"], "SMALL_BUSINESS")

        r = s.post(self.base + "/api/import", json={
            "platform": "nmy", "acctId": 9001, "companyName": "账套A",
            "accountStandard": "BUSINESS", "standardAuto": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["subjects"], 1)
        self.assertEqual(r.json()["vouchers"], 2)
        pushed = PUSHED[-1]
        self.assertEqual(pushed["accountStandard"], "SMALL_BUSINESS")  # 账套实际准则覆盖默认
        self.assertEqual(pushed["subjects"][0]["type"], "流动资产")
        self.assertEqual(pushed["vouchers"][0]["凭证字号"], "记-1")
        self.assertEqual(pushed["vouchers"][0]["借方金额"], 100.0)
        self.assertEqual(len(pushed["balances"]), 1)
        self.assertEqual(pushed["balances"][0]["beginBalance"], 1000.5)
        self.assertEqual(pushed["enableDate"], "2025-01-01")
        self.assertIn("balanceWarning", r.json())  # 单借方期初不平 → 非阻断警告

        # 未登录平台时导入拒绝
        s.post(self.base + "/api/platforms/nmy/logout")
        r = s.post(self.base + "/api/import", json={
            "platform": "nmy", "acctId": 9001, "companyName": "账套A"})
        self.assertEqual(r.status_code, 401)

    def test_会话失效返回401并清平台槽(self):
        """柠檬云单会话被其他端顶掉：导入返回 401 + relogin，且本地会话槽被清除，避免后续重试。"""
        s = requests.Session()
        s.post(self.base + "/api/fxy/login", json={
            "baseUrl": self.fxy_base, "mobile": "13800000000", "password": "pwd"})
        s.post(self.base + "/api/platforms/nmy/login", json={"account": "u", "password": "p"})
        # 让替身客户端模拟 token 被顶掉
        slot = self._current_slot(s)
        slot["adapter"].client.expired = True

        r = s.post(self.base + "/api/import", json={
            "platform": "nmy", "acctId": 9001, "companyName": "账套A"})
        self.assertEqual(r.status_code, 401, r.text)
        self.assertEqual(r.json()["code"], "SESSION_EXPIRED")
        self.assertEqual(r.json()["relogin"], "nmy")
        # 会话槽已清，再次导入按「未登录」拒绝（引导重新登录）
        self.assertEqual(s.get(self.base + "/api/platforms/nmy/me").status_code, 401)

    def _current_slot(self, s):
        from fxy_bridge.server import app
        sid = s.cookies.get("fxy_sid")
        return app.STORE.get(sid)["platforms"]["nmy"]


if __name__ == "__main__":
    unittest.main()