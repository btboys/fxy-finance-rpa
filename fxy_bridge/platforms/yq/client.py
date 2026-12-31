"""亿企代账（www.17dz.com）HTTP 客户端。

复刻网页登录与记账接口（2026-12-31 实测）：

登录链（账号密码，无验证码）：
    POST /ucapi/auth/v1/oauth2.0/doLogin   form: appId/username/password/autoLogin/redirectUri...
        password = md5(明文) + 32 位随机串（首尾两位为密码强度 2 位数，见 _encode_password）
        -> data.code
    GET  /xqy-portal-web/login/v2/yqdz/callback?loginParams=...&code=<code>   302 种下 SSO/会话 cookie

代账机构首页（cookie 会话）：
    GET  /xactivity/activity/login/getLoginSession          当前登录账号（accountId/companyId）
    POST /xmanage/manage/customer/progress/query           客户列表（accountSetId=null 表示未建账）
    GET  /xmanage-finance/manage/v2/finance/getAccountSetId 客户对应的账套 id

账套内记账（cookie 会话 + 先 PUT 切换当前账套）：
    PUT  /financeweb/finance/account/session/accountSet      form: accountSetId/customerName/customerShortName/customerId/platform=17DZ
    GET  /financeweb/finance/accountSet/{id}?customerId=     账套信息（createPeriod/currentPeriod/systemAccountName）
    GET  /financeweb/finance/customerAccountTitles/all       科目全量
    GET  /financeweb/finance/openingBalance/all              期初余额（科目级）
    GET  /financeweb/finance/openingBalance/correspondence   辅助核算期初（含汇总行 + 维度行）
    GET  /financeweb/finance/openingBalance/fcur             外币期初
    POST /financeweb/finance/accDocs/documentList            凭证全量（beginPeriod/endPeriod，含分录明细）

响应包络 {"head": {code,status,msg}, "body": ...}，head.status != "Y" 即失败。
"""

from __future__ import annotations

import calendar
import hashlib
import json
import os
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import urlencode

import requests

from ...core import http
from ...core.errors import BridgeError, SessionError

BASE = "https://www.17dz.com"
APP_ID = "19060100010000"
CALLBACK = "https://17dz.com/xqy-portal-web/login/v2/yqdz/callback"
CUSTOMER_PAGE_SIZE = 50
INVOICE_PAGE_SIZE = 100
JOURNAL_PAGE_SIZE = 200
VOUCHER_PAGE_SIZE = 100
JOURNAL_RANGE_MONTHS = 12
INVOICE_DETAIL_WORKERS = 8


def _periods(begin: str, end: str) -> list[str]:
    """YYYY-MM 区间（含端点）逐月展开。"""
    try:
        by, bm = int(begin[:4]), int(begin[5:7])
        ey, em = int(end[:4]), int(end[5:7])
    except (TypeError, ValueError):
        return []
    out: list[str] = []
    y, m = by, bm
    while (y, m) <= (ey, em) and len(out) < 600:
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def _flatten_tree(rows: list[dict] | None) -> list[dict]:
    """科目/期初接口按 children 嵌套返回，导入链路口径是扁平列表（保留父级在前）。"""
    out: list[dict] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        item = dict(row)
        children = item.pop("children", None)
        out.append(item)
        if isinstance(children, list):
            out.extend(_flatten_tree(children))
    return out


def _encode_password(password: str) -> str:
    """复刻 uc-auth-fc 的密码提交格式：md5(明文) + 32 位随机串。

    随机串首尾两位拼成一个 2 位数（密码强度：50~99），其余 30 位为十六进制随机字符。
    服务端只校验 md5 部分，随机串是防重放噪声。
    """
    strength = random.randint(50, 99)
    noise = "".join(random.choice("0123456789abcdef") for _ in range(30))
    a = f"{strength:02d}"
    return hashlib.md5(password.encode("utf-8")).hexdigest() + a[0] + noise + a[1]


class YqClient:
    """一个实例对应一个亿企代账账号登录会话（cookie + 当前账套）。"""

    def __init__(self, timeout: float = 30.0, verify_tls: bool = True):
        self.timeout = timeout
        self.verify_tls = verify_tls
        self.s = http.session(referer=BASE + "/")
        self.s.headers.update({"Accept": "application/json, text/plain, */*"})
        self.account: str | None = None
        self._user: dict = {}
        self.account_id: str | None = None
        self.acct_set_id: str | None = None
        self.acct_customer_id: str | None = None
        self.acct_area_code: str = ""
        self._local = threading.local()

    def _thread_session(self) -> requests.Session:
        """明细并发拉取时每线程独立 Session（复制登录 cookie，避免共享 Session 竞态）。"""
        current = getattr(self._local, "session", None)
        if current is None:
            current = http.session(referer=BASE + "/")
            current.headers.update(self.s.headers)
            for cookie in self.s.cookies:
                current.cookies.set(cookie.name, cookie.value, domain=cookie.domain,
                                    path=cookie.path, secure=bool(cookie.secure))
            self._local.session = current
        return current

    # ---------- 底层请求 ----------

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: Any = None,
        form: dict | None = None,
        headers: dict | None = None,
        session: requests.Session | None = None,
    ) -> Any:
        try:
            r = (session or self.s).request(
                method,
                BASE + path,
                params=params,
                json=json_body,
                data=form,
                headers=headers,
                timeout=self.timeout,
                verify=self.verify_tls,
                allow_redirects=True,
            )
        except requests.RequestException as e:
            raise BridgeError(f"亿企代账接口请求失败（{path}）：{e}", "NETWORK")
        if "login.html" in r.url or r.status_code == 401:
            raise SessionError("亿企代账会话已失效，请重新登录", "SESSION_EXPIRED")
        try:
            payload = r.json()
        except ValueError:
            raise BridgeError(f"亿企代账接口返回非 JSON（{path}，HTTP {r.status_code}）",
                              str(r.status_code), r.text[:200])
        head = payload.get("head") if isinstance(payload, dict) else None
        if isinstance(head, dict):
            ok = str(head.get("status") or "").upper() == "Y" or str(head.get("code") or "") == "00000000"
            if not ok:
                msg = head.get("msg") or head.get("description") or "接口调用失败"
                code = str(head.get("code") or r.status_code)
                if "登录" in msg or "会话" in msg or code in ("401", "403"):
                    raise SessionError(f"亿企代账{msg}", code, payload)
                raise BridgeError(f"亿企代账{msg}", code, payload)
        return payload.get("body") if isinstance(payload, dict) else None

    # ---------- 登录 ----------

    def _callback_url(self) -> str:
        login_params = json.dumps(
            {
                "scope": "top",
                "line": "hd",
                "host": BASE,
                "redirectUri": BASE + "/manage/index.html",
            },
            separators=(",", ":"),
        )
        return f"{CALLBACK}?loginParams={login_params}&_={int(time.time() * 1000)}"

    def login(self, account: str, password: str) -> dict:
        """账号密码登录：doLogin 拿 code，再走回调建立 SSO/记账会话 cookie。"""
        redirect_uri = self._callback_url()
        body = {
            "appId": APP_ID,
            "username": account,
            "password": _encode_password(password),
            "autoLogin": "true",
            "redirectUri": redirect_uri,
            "ucFrontUrlEnv": "prod",
            "_t": str(int(time.time() * 1000)),
        }
        try:
            r = self.s.post(BASE + "/ucapi/auth/v1/oauth2.0/doLogin", data=body,
                            timeout=self.timeout, verify=self.verify_tls)
        except requests.RequestException as e:
            raise BridgeError(f"亿企代账登录请求失败：{e}", "NETWORK")
        try:
            payload = r.json()
        except ValueError:
            raise BridgeError(f"亿企代账登录返回非 JSON（HTTP {r.status_code}）", str(r.status_code), r.text[:200])
        data = payload.get("data") or {}
        if not payload.get("success") or not data.get("code"):
            raise BridgeError(payload.get("message") or "亿企代账登录失败",
                              str(payload.get("messageCode") or "LOGIN_FAILED"), payload)
        try:
            r2 = self.s.get(redirect_uri + "&code=" + data["code"], allow_redirects=True,
                            timeout=self.timeout, verify=self.verify_tls)
        except requests.RequestException as e:
            raise BridgeError(f"亿企代账登录回调失败：{e}", "NETWORK")
        if r2.status_code >= 400 or "login.html" in r2.url:
            raise BridgeError("亿企代账登录回调未建立会话", "LOGIN_CALLBACK", r2.text[:200])
        self.account = account
        self._user = data.get("accountInfo") or {}
        self.account_id = None
        self.acct_set_id = None
        self.acct_customer_id = None
        return data

    # ---------- 账号 / 客户 ----------

    def login_session(self) -> dict:
        """当前登录会话信息（accountId/companyId/companyName/accountName）。"""
        body = self._request("GET", "/xactivity/activity/login/getLoginSession") or {}
        if body.get("accountId"):
            self.account_id = str(body["accountId"])
        return body

    def customers(self, page_size: int = CUSTOMER_PAGE_SIZE) -> list[dict]:
        """当前账号下全部客户（代账机构一户一账套；accountSetId 为空表示尚未建账）。"""
        if not self.account_id:
            self.login_session()
        rows: list[dict] = []
        page = 1
        while True:
            body = self._request(
                "POST",
                "/xmanage/manage/customer/progress/query",
                json_body={
                    "period": time.strftime("%Y%m"),
                    "pageNo": page,
                    "pageSize": page_size,
                    "taxType": None,
                    "accountId": self.account_id,
                },
            ) or {}
            batch = body.get("list") or []
            rows.extend(batch)
            try:
                total = int(body.get("total") or 0)
            except (TypeError, ValueError):
                total = 0
            if not batch or len(batch) < page_size or (total and len(rows) >= total):
                break
            page += 1
        return rows

    # ---------- 账套上下文 ----------

    def account_set_for_customer(self, customer_id: str) -> dict:
        """客户对应的账套信息（{accountSetId,name,fullName,locationCode}；未建账时 accountSetId=null）。"""
        return self._request(
            "GET",
            "/xmanage-finance/manage/v2/finance/getAccountSetId",
            params={"customerId": str(customer_id)},
        ) or {}

    def enter_account(self, customer_id: str, acct: dict) -> dict:
        """切到客户账套（后续 financeweb 接口都读写当前会话账套）。返回会话体（含 currentPeriod 等）。"""
        form = {
            "accountSetId": str(acct.get("accountSetId")),
            "customerName": acct.get("fullName") or acct.get("name") or "",
            "customerShortName": acct.get("name") or "",
            "customerId": str(customer_id),
            "platform": "17DZ",
        }
        body = self._request("PUT", "/financeweb/finance/account/session/accountSet", form=form) or {}
        self.acct_set_id = str(acct.get("accountSetId"))
        self.acct_customer_id = str(customer_id)
        self.acct_area_code = str(acct.get("locationCode") or "")
        return body

    def account_set_info(self, account_set_id: Any, customer_id: str) -> dict:
        return self._request(
            "GET",
            f"/financeweb/finance/accountSet/{account_set_id}",
            params={"customerId": str(customer_id)},
        ) or {}

    # ---------- 账套内数据 ----------

    def subjects(self) -> list[dict]:
        """科目全量（含层级、方向、辅助核算/数量/外币开关）。"""
        return _flatten_tree(self._request("GET", "/financeweb/finance/customerAccountTitles/all") or [])

    def balances(self) -> list[dict]:
        """科目级期初余额（嵌套 openingBalance；direction=1 借 / -1 贷）。"""
        return _flatten_tree(self._request("GET", "/financeweb/finance/openingBalance/all") or [])

    def aux_balances(self) -> list[dict]:
        """辅助核算期初行（含每科目汇总行 + 各辅助项行）。"""
        return self._request("GET", "/financeweb/finance/openingBalance/correspondence") or []

    def fcur_balances(self) -> list[dict]:
        """外币期初行（openingBalance 本位币 + openingBalanceFcur 原币）。"""
        return self._request("GET", "/financeweb/finance/openingBalance/fcur") or []

    def inventory_balances(self) -> list[dict]:
        """存货辅助核算期初（含科目汇总行 + 各存货维度行，数量/外币字段也在此）。"""
        return self._request("GET", "/financeweb/finance/openingBalance/inventory") or []

    def vouchers(self, begin_period: str, end_period: str) -> list[dict]:
        """期间范围内凭证全量（含 entryDtoList 分录明细）。period 为 YYYY-MM 或 YYYYMM。"""
        body = self._request(
            "POST",
            "/financeweb/finance/accDocs/documentList",
            json_body={
                "beginPeriod": str(begin_period).replace("-", ""),
                "endPeriod": str(end_period).replace("-", ""),
            },
        )
        return body or []

    def period_range(self) -> dict:
        """账套启用/当前期间 {"begin": "YYYYMM", "end": "YYYYMM"}（兜底用）。"""
        return self._request("GET", "/financeweb/finance/account/beginAndEnd") or {}

    # ---------- 发票（invoice-center-front） ----------

    def _invoice_headers(self) -> dict:
        headers = {}
        xsrf = self.s.cookies.get("xsrf-token")
        if xsrf:
            headers["xsrf-token"] = xsrf
        return headers

    def _invoice_context(self) -> dict:
        return {
            "customerId": self.acct_customer_id or "",
            "areaCode": self.acct_area_code or "",
            "companyId": self.acct_customer_id or "",
        }

    def _invoice_request(self, method: str, path: str, *, params: dict | None = None,
                         json_body: Any = None, session: requests.Session | None = None) -> Any:
        return self._request(method, path, params=params, json_body=json_body,
                             headers=self._invoice_headers(), session=session)

    def _fetch_details(self, rows: list[dict], fetch) -> list[dict]:
        """并发拉取发票明细，结果顺序与输入一致。"""
        if not rows:
            return []
        with ThreadPoolExecutor(max_workers=INVOICE_DETAIL_WORKERS) as pool:
            return list(pool.map(lambda row: fetch(row, self._thread_session()), rows))

    def invoice_outputs(self, begin_date: str, end_date: str) -> list[dict]:
        """销项发票全量（invoiceweb 列表 + 逐票明细货物；begin/end 为 YYYY-MM-DD）。"""
        ctx = self._invoice_context()
        rows: list[dict] = []
        seen: set[str] = set()
        page = 1
        while True:
            body = self._invoice_request(
                "POST",
                "/invoiceweb/invoice/output/list",
                json_body={
                    **ctx,
                    "page": page,
                    "pageSize": INVOICE_PAGE_SIZE,
                    "beginDate": begin_date,
                    "endDate": end_date,
                    "sortName": "invoice_code",
                    "sortOrder": "asc",
                    "ignoreRiskDetail": "1",
                    "withComplement": "1",
                },
            ) or []
            page_rows = []
            for row in body:
                key = str(row.get("invoiceId") or f"{row.get('invoiceCode')}-{row.get('invoiceNumber')}")
                if key in seen:
                    continue
                seen.add(key)
                row = dict(row)
                row["_direction"] = "OUT"
                page_rows.append(row)
            details = self._fetch_details(
                page_rows, lambda row, session: self._output_invoice_detail(row.get("invoiceId"), session)
            )
            for row, detail in zip(page_rows, details):
                if detail:
                    for field in ("documentId", "documentCode"):
                        if not row.get(field) and detail.get(field):
                            row[field] = detail.get(field)
                    items = detail.get("cargoBaseVOList") or detail.get("cargoBaseDTOList") or []
                    if items:
                        row["_items"] = items
                rows.append(row)
            if len(body) < INVOICE_PAGE_SIZE:
                break
            page += 1
        return rows

    def _output_invoice_detail(self, invoice_id: Any, session: requests.Session | None = None) -> dict:
        if not invoice_id:
            return {}
        try:
            return self._invoice_request(
                "GET",
                "/invoiceweb/invoice/output/general/detail",
                params={"customerId": self.acct_customer_id or "", "id": invoice_id},
                session=session,
            ) or {}
        except SessionError:
            raise
        except BridgeError:
            return {}

    def invoice_input_generals(self, begin_date: str, end_date: str) -> list[dict]:
        """进项普票（费用票）全量：/invoiceweb/invoice/input/general/query。"""
        ctx = self._invoice_context()
        rows: list[dict] = []
        seen: set[str] = set()
        page = 1
        while True:
            body = self._invoice_request(
                "POST",
                "/invoiceweb/invoice/input/general/query",
                json_body={
                    "addedType": "",
                    "processPrice": 1,
                    "companyId": ctx["companyId"],
                    "invoiceClass": "",
                    "deductiveStatus": "",
                    "complement": "",
                    "createDateBegin": None,
                    "createDateEnd": None,
                    "bizBeginDate": begin_date,
                    "bizEndDate": end_date,
                    "taxPeriodBegin": None,
                    "taxPeriodEnd": None,
                    "searchKey": "",
                    "pageSize": INVOICE_PAGE_SIZE,
                    "pageNumber": page,
                    "orderName": "create_Date",
                    "sortOrder": "ASC",
                    "hasDocument": None,
                    "taxItems": "",
                    "invoiceStatus": None,
                    "verifyStatus": "",
                    "nsrsbh": "",
                    "nsrmc": "",
                },
            ) or []
            page_rows = []
            for row in body:
                key = str(row.get("invoiceId") or f"{row.get('invoiceCode')}-{row.get('invoiceNumber')}")
                if key in seen:
                    continue
                seen.add(key)
                row = dict(row)
                row["_direction"] = "IN"
                page_rows.append(row)
            details = self._fetch_details(
                page_rows,
                lambda row, session: self._input_general_detail(
                    row.get("invoiceId"), row.get("invoiceClass"), session
                ),
            )
            for row, detail in zip(page_rows, details):
                if detail:
                    for field in ("documentId", "documentCode"):
                        if not row.get(field) and detail.get(field):
                            row[field] = detail.get(field)
                    items = detail.get("cargoBaseDTOList") or detail.get("cargoBaseVOList") or []
                    if items:
                        row["_items"] = items
                rows.append(row)
            if len(body) < INVOICE_PAGE_SIZE:
                break
            page += 1
        return rows

    def _input_general_detail(self, invoice_id: Any, invoice_class: Any,
                              session: requests.Session | None = None) -> dict:
        if not invoice_id:
            return {}
        try:
            return self._invoice_request(
                "POST",
                "/invoiceweb/invoice/input/general/querySingle",
                json_body={"invoiceId": invoice_id, "invoiceClass": invoice_class,
                           "companyId": self.acct_customer_id or ""},
                session=session,
            ) or {}
        except SessionError:
            raise
        except BridgeError:
            return {}

    def invoice_inputs(self, begin_period: str, end_period: str) -> list[dict]:
        """进项发票（专票/其他抵扣凭证）全量：按所属期逐期查 /invoiceweb/invoice/input/list。"""
        ctx = self._invoice_context()
        rows: list[dict] = []
        seen: set[str] = set()
        for period in _periods(begin_period, end_period):
            page = 1
            while True:
                body = self._invoice_request(
                    "POST",
                    "/invoiceweb/invoice/input/list",
                    json_body={
                        "taxRates": None,
                        "searchKey": "",
                        "invoiceCodeStart": None,
                        "invoiceCodeEnd": None,
                        "invoiceNumberStart": None,
                        "invoiceNumberEnd": None,
                        "deductiveStatus": [],
                        "checkModeList": None,
                        "withdrawal": None,
                        "suplierTaxpayerCode": None,
                        "suplierName": None,
                        "cargoName": None,
                        "certificationDateStart": None,
                        "certificationDateEnd": None,
                        "page": page,
                        "pageSize": INVOICE_PAGE_SIZE,
                        "seasonTax": False,
                        "taxPeriod": period.replace("-", ""),
                        "customerId": ctx["customerId"],
                        "areaCode": ctx["areaCode"],
                        "source": "invoice",
                        "sortName": "invoice_code",
                        "sortOrder": "asc",
                        "ignoreRiskDetail": "1",
                    },
                ) or []
                for row in body:
                    key = str(row.get("invoiceId") or f"{row.get('invoiceCode')}-{row.get('invoiceNumber')}")
                    if key in seen:
                        continue
                    seen.add(key)
                    row = dict(row)
                    row["_direction"] = "IN"
                    rows.append(row)
                if len(body) < INVOICE_PAGE_SIZE:
                    break
                page += 1
        return rows

    # ---------- 出纳账户 / 日记账（/erp/cashier/*） ----------

    def cashier_accounts(self) -> list[dict]:
        """银行 + 现金账户全量（每行补 `_type_code`：b=银行存款 / c=现金）。"""
        rows: list[dict] = []
        for path, type_code in (
            ("/financeweb/erp/cashier/bankAccount/query", "b"),
            ("/financeweb/erp/cashier/cashAccount/query", "c"),
        ):
            page = 0
            while True:
                body = self._request("POST", path, json_body={"pageNo": page, "pageSize": 100, "key": ""}) or {}
                batch = body.get("list") or []
                for row in batch:
                    row = dict(row)
                    row["_type_code"] = type_code
                    rows.append(row)
                if len(batch) < 100:
                    break
                page += 1
        return rows

    def cashier_opening_balances(self) -> dict:
        """出纳账户期初余额 {(accountType, code): openingBalance}。"""
        out: dict = {}
        for type_code in ("b", "c"):
            body = self._request(
                "POST",
                "/financeweb/erp/cashier/account/openingBalance/query",
                json_body={"accountType": type_code, "pageNo": 0, "pageSize": 1000, "key": ""},
            ) or []
            for row in body:
                code = str(row.get("code") or "").strip()
                if code:
                    out[(type_code, code)] = row.get("openingBalance")
        return out

    def journals(self, accounts: list[dict], begin_period: str, end_period: str) -> list[dict]:
        """按账户拉取日记账流水（v2/query；日期 YYYYMMDD，pageNo 从 0 开始）。"""
        months = _periods(begin_period, end_period)
        rows: list[dict] = []
        for account in accounts:
            type_code = str(account.get("_type_code") or account.get("type") or "b")
            if type_code not in ("b", "c"):
                type_code = "b" if type_code == "b" else "c"
            size = JOURNAL_PAGE_SIZE
            # 亿企日记账接口限制查询起止不超过 2 年，按 12 个月分段查询再合并
            for start in range(0, len(months), JOURNAL_RANGE_MONTHS):
                chunk = months[start:start + JOURNAL_RANGE_MONTHS]
                begin_date = chunk[0].replace("-", "") + "01"
                y, m = int(chunk[-1][:4]), int(chunk[-1][5:7])
                end_date = f"{y:04d}{m:02d}{calendar.monthrange(y, m)[1]:02d}"
                page = 0
                got = 0
                while True:
                    body = self._request(
                        "POST",
                        "/financeweb/erp/cashier/journal/v2/query",
                        json_body={
                            "type": type_code,
                            "accountId": account.get("id"),
                            "beginDate": begin_date,
                            "endDate": end_date,
                            "pageNo": page,
                            "pageSize": size,
                            "direction": "",
                            "ieCategoryId": "",
                            "searchText": "",
                            "accountStatus": "",
                            "showFcurAmount": True,
                            "sortField": "",
                            "sortWay": "",
                            "showMonthAndYearRow": False,
                            "showOnlyRowList": True,
                            "summary": "",
                            "oppositeAccountName": "",
                            "auxiliaryName": "",
                            "remark": "",
                            "documentViewNumber": "",
                        },
                    ) or {}
                    batch = body.get("list") or []
                    for row in batch:
                        row = dict(row)
                        row["_accountType"] = type_code
                        rows.append(row)
                    got += len(batch)
                    try:
                        total = int(body.get("totalCount") or 0)
                    except (TypeError, ValueError):
                        total = 0
                    if not batch or len(batch) < size or (total and got >= total):
                        break
                    page += 1
        return rows

    # ---------- 固定资产（v3 接口 /erp/v3/card/*） ----------

    def asset_categories(self) -> list[dict]:
        """资产类别（按资产类型分组返回，这里摊平并补 `_typeCode`）。"""
        body = self._request("GET", "/financeweb/erp/v3/card/getAssetsCategoryList") or {}
        out: list[dict] = []
        if isinstance(body, dict):
            for type_code, items in body.items():
                for item in items or []:
                    row = dict(item)
                    row["_typeCode"] = str(type_code)
                    out.append(row)
        return out

    def asset_departments(self) -> list[dict]:
        return self._request("GET", "/financeweb/finance/department/list", params={"key": ""}) or []

    def asset_change_rules(self) -> list[dict]:
        """资产取得方式规则（changeType=add）。"""
        return self._request("GET", "/financeweb/erp/assetsChangeRule/queryByChangeType",
                             params={"changeType": "add"}) or []

    def asset_cards(self, period: str) -> list[dict]:
        """当前会计期间全部资产卡片（01 固定资产 / 02 无形资产 / 03 待摊费用）。"""
        month = period.replace("-", "")
        out: list[dict] = []
        for type_code in ("01", "02", "03"):
            page = 0
            while True:
                body = self._request(
                    "POST",
                    "/financeweb/erp/v3/card/list",
                    json_body={
                        "key": "",
                        "registerMonth": month,
                        "statusList": [],
                        "pageSize": VOUCHER_PAGE_SIZE,
                        "pageNo": page,
                        "typeCode": type_code,
                        "isDepreciateFinish": [],
                    },
                ) or {}
                batch = body.get("list") or []
                for row in batch:
                    row = dict(row)
                    row["_typeCode"] = type_code
                    out.append(row)
                if len(batch) < VOUCHER_PAGE_SIZE:
                    break
                page += 1
        return out

    # ---------- 费用单据（financeweb /erp/../expense/document/*） ----------

    def expense_documents(self, current_period: str) -> list[dict]:
        """费用单据全量（queryPage 分页 0 起，逐单 select 取明细/费用项目/结算方式名称）。"""
        rows: list[dict] = []
        page = 0
        size = 100
        period = str(current_period or "").replace("-", "")
        while True:
            body = self._request(
                "POST",
                "/financeweb/expense/document/queryPage",
                json_body={"pageNo": page, "pageSize": size},
            ) or {}
            batch = body.get("list") or []
            for row in batch:
                doc_id = row.get("id")
                if not doc_id:
                    continue
                try:
                    detail = self._request(
                        "GET",
                        "/financeweb/expense/document/select",
                        params={"id": doc_id, "currentPeriod": period},
                    ) or {}
                except SessionError:
                    raise
                except BridgeError as e:
                    raise BridgeError(f"费用单据 {doc_id} 详情拉取失败：{e}",
                                      getattr(e, "code", None), getattr(e, "payload", None)) from e
                dto = dict(detail.get("documentDTO") or {})
                if not dto:
                    continue
                projects = {
                    str(p.get("strId") or p.get("id")): str(p.get("name") or "")
                    for p in detail.get("expenseProjectList") or []
                }
                settlements = {
                    str(p.get("strId") or p.get("id")): str(p.get("name") or "")
                    for p in detail.get("expenseBeneficiaryTypeList") or []
                }
                dto["_projectNames"] = projects
                dto["_settlementNames"] = settlements
                rows.append(dto)
            try:
                total = int(body.get("totalCount") or 0)
            except (TypeError, ValueError):
                total = 0
            if len(batch) < size or (total and len(rows) >= total):
                break
            page += 1
        return rows

    # ---------- 会话落盘 ----------

    def save_session(self, path: str) -> None:
        path = os.path.expanduser(path)
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        cookies = [
            {"name": c.name, "value": c.value, "domain": c.domain, "path": c.path, "secure": bool(c.secure)}
            for c in self.s.cookies
        ]
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"cookies": cookies, "account": self.account, "user": self._user},
                      f, ensure_ascii=False, indent=2)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def load_session(self, path: str) -> bool:
        try:
            with open(os.path.expanduser(path), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return False
        cookies = data.get("cookies") or []
        if not cookies:
            return False
        for item in cookies:
            try:
                self.s.cookies.set(item["name"], item["value"], domain=item.get("domain") or "",
                                   path=item.get("path") or "/", secure=bool(item.get("secure")))
            except (KeyError, TypeError):
                continue
        self.account = data.get("account")
        self._user = data.get("user") or {}
        return True

    def logout(self) -> None:
        self.s.cookies.clear()
        self.account = None
        self._user = {}
        self.account_id = None
        self.acct_set_id = None
        self.acct_customer_id = None
