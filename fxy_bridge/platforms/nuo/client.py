"""诺诺云代账（cloud.nuonuo.com）HTTP 客户端。

复刻网页登录链（无浏览器依赖，实测 2026-12-18）：
    GET  https://u.nuonuo.com/usercenter/userlogin/allow/check.do?m=<rand>   图形验证码（同会话 cookie）
    POST https://u.nuonuo.com/usercenter/userlogin/allow/login.do            username + md5(密码) + vcode
        -> {result: success, resfunc: "<每次登录唯一>"}
    GET  https://u.nuonuo.com/u/v1/auth/check_login?resfunc=<resfunc>        JSONP，换 SSO token
    POST https://cloud.nuonuo.com/instead/v2/user/allow/sso/newLogin.do      {url, utoken} -> 云会话

账套与会话是「用户 -> 代账机构 -> 账套」三级，缺中间一级时业务接口统一返回 status=308 请登录：
    POST /instead/v2/user/company/listTeam.do            {"sysIdList": [42]}  代账机构列表（42=云代账）
    POST /instead/v2/user/company/changeDzCompany.do     {companyId}          切换当前机构
    GET  /instead/v2/customer/account/listAccount.do                          账套列表

记账接口基址 https://cloud.nuonuo.com/jz/accounting，账套用 accountToken=<accountId>：
    account/getCurrent.do                 账套设置（期间、编码规则 subjectLevelStruct）
    account/period/getPeriods.do          期间列表 ["2022-03", ...]
    account/subject/list.do               科目全量
    account/auxiliary/type/getAuxiliaryTypes.do   辅助核算类别（客户/供应商/部门/员工/存货/项目）
    account/auxiliary/queryAuxiliaries.do         辅助核算档案（按类别）
    account/currency/getForeignCurrencys.do       币别
    accountbook/subjInitBal/qryAmt.do             期初（金额：initAmt/yearInitAmt/yearDebit/yearCredit）
    accountbook/subjInitBal/qryQtyAmt.do          期初（数量）
    accountbook/subjInitBal/qryCyAmt.do           期初（外币）
    accountbook/voucher/getVoucherList.do         凭证分页（beginDate/endDate 为 YYYY-MM）

响应包络 {"status": "200", "message": "OK", "data": ...}；status=308 表示未登录/未选机构。
"""

from __future__ import annotations

import hashlib
import json
import os
import random
from typing import Any

import requests

from ...core import http
from ...core.errors import BridgeError, SessionError

LOGIN_HOST = "https://u.nuonuo.com"
CLOUD_HOST = "https://cloud.nuonuo.com"
DZ_PREFIX = "/instead/v2"
ACCT_PREFIX = "/jz/accounting"

# 云代账系统号（前端常量 sysIdList: [42]）
SYS_ID = 42
VOUCHER_PAGE_SIZE = 200


class NuoClient:
    """一个实例对应一个诺诺账号登录会话（cookie + 当前代账机构）。"""

    def __init__(self, timeout: float = 30.0, verify_tls: bool = True):
        self.timeout = timeout
        self.verify_tls = verify_tls
        self.s = http.session(referer=CLOUD_HOST + "/cloud/index.html")
        self.s.headers.update({"X-Requested-With": "XMLHttpRequest"})
        self.account: str | None = None
        self.company_id: str | None = None
        self.user: dict = {}

    # ---------- 登录 ----------

    def captcha(self) -> bytes:
        """取图形验证码（同一会话内的 SCSESSIONID 决定验证码归属）。"""
        r = self.s.get(LOGIN_HOST + "/usercenter/userlogin/allow/check.do",
                       params={"m": random.random()}, timeout=self.timeout, verify=self.verify_tls)
        if r.status_code != 200 or not r.content:
            raise BridgeError(f"诺诺验证码获取失败 ({r.status_code})")
        return r.content

    def login(self, account: str, password: str, vcode: str) -> dict:
        """账号密码 + 图形验证码登录，随后完成 SSO 建立云会话。"""
        r = self.s.post(
            LOGIN_HOST + "/usercenter/userlogin/allow/login.do",
            data={
                "redirect": "cscloud",
                "jumpurl": CLOUD_HOST + "/",
                "username": account,
                "password": hashlib.md5(password.encode("utf-8")).hexdigest(),
                "vcode": vcode,
                "redirecturl": "cscloud",
                "source": "PC",
            },
            timeout=self.timeout,
            verify=self.verify_tls,
        )
        try:
            body = r.json()
        except ValueError:
            raise BridgeError(f"诺诺登录返回非 JSON ({r.status_code})")
        if body.get("result") != "success":
            raise BridgeError(body.get("message") or f"诺诺登录失败 ({r.status_code})",
                              str(body.get("status") or r.status_code), body)
        self.account = account
        self._sso_login(body.get("resfunc") or "")
        return body

    def _check_login(self, resfunc: str | None = None) -> str:
        """JSONP 换取 SSO token；resfunc 为登录返回值，后续可用会话 cookie 续取新 token。"""
        params: dict[str, Any] = {"callback": "user_lbn_jsonpResponse"}
        if resfunc:
            params["resfunc"] = resfunc
        r = self.s.get(LOGIN_HOST + "/u/v1/auth/check_login", params=params, timeout=self.timeout,
                       verify=self.verify_tls)
        text = r.text.strip()
        if "(" not in text or ")" not in text:
            raise BridgeError("诺诺单点登录失败（返回非 JSONP）", str(r.status_code), text[:200])
        try:
            body = json.loads(text[text.index("(") + 1:text.rindex(")")])
        except ValueError:
            raise BridgeError("诺诺单点登录返回无法解析", str(r.status_code), text[:200])
        token = (body.get("data") or {}).get("token")
        if not token:
            raise BridgeError(body.get("message") or "诺诺单点登录失败", str(body.get("code") or ""), body)
        return token

    def _sso_login(self, resfunc: str) -> None:
        token = self._check_login(resfunc)
        # url 传空串即可：网页端进入代账首页时同样传空
        self._request("POST", DZ_PREFIX + "/user/allow/sso/newLogin.do",
                      data={"url": "", "utoken": token})

    def logout(self) -> None:
        try:
            self.s.post(LOGIN_HOST + "/usercenter/userlogin/allow/logout.do", timeout=10)
        except requests.RequestException:
            pass

    # ---------- 代账机构（corp）与账套 ----------

    def user_info(self) -> dict:
        return self._request("GET", DZ_PREFIX + "/user/getUserInfo.do") or {}

    def teams(self) -> list[dict]:
        """代账机构列表：[{companyId, companyName, companyStatus, ...}]。"""
        data = self._request("POST", DZ_PREFIX + "/user/company/listTeam.do", json_body={"sysIdList": [SYS_ID]})
        return data or []

    def change_company(self, company_id: str) -> None:
        self._request("POST", DZ_PREFIX + "/user/company/changeDzCompany.do", data={"companyId": company_id})
        self.company_id = str(company_id)

    def accounts(self) -> list[dict]:
        """账套列表：[{accountId, accountName, accounting, vatType, customerId, ...}]。"""
        return self._request("GET", DZ_PREFIX + "/customer/account/listAccount.do") or []

    def account_meta(self, account_id: str) -> dict:
        return self._request("GET", DZ_PREFIX + "/customer/account/get.do",
                             params={"accountId": account_id}) or {}

    # ---------- 记账数据 ----------

    def current(self, account_id: str) -> dict:
        return self._request("GET", ACCT_PREFIX + "/account/getCurrent.do", account_id=account_id) or {}

    def periods(self, account_id: str) -> list[str]:
        return self._request("GET", ACCT_PREFIX + "/account/period/getPeriods.do", account_id=account_id) or []

    def subjects(self, account_id: str) -> list[dict]:
        data = self._request("GET", ACCT_PREFIX + "/account/subject/list.do", account_id=account_id) or {}
        return data.get("list") or []

    def init_amounts(self, account_id: str) -> list[dict]:
        return self._request("GET", ACCT_PREFIX + "/accountbook/subjInitBal/qryAmt.do",
                             account_id=account_id) or []

    def init_quantities(self, account_id: str) -> list[dict]:
        return self._request("GET", ACCT_PREFIX + "/accountbook/subjInitBal/qryQtyAmt.do",
                             account_id=account_id) or []

    def init_currencies(self, account_id: str) -> list[dict]:
        return self._request("GET", ACCT_PREFIX + "/accountbook/subjInitBal/qryCyAmt.do",
                             account_id=account_id) or []

    def aux_types(self, account_id: str) -> list[dict]:
        return self._request("POST", ACCT_PREFIX + "/account/auxiliary/type/getAuxiliaryTypes.do",
                             account_id=account_id, json_body={}) or []

    def aux_items(self, account_id: str, aux_type_id: str) -> list[dict]:
        return self._request("POST", ACCT_PREFIX + "/account/auxiliary/queryAuxiliaries.do",
                             account_id=account_id, json_body={"auxiliaryTypeId": aux_type_id}) or []

    def currencies(self, account_id: str) -> list[dict]:
        return self._request("GET", ACCT_PREFIX + "/account/currency/getForeignCurrencys.do",
                             account_id=account_id) or []

    # ---------- 固定资产 ----------

    def asset_types(self, account_id: str) -> list[dict]:
        """资产类别：科目字段是科目 id，需用本账套科目表反查编码。"""
        return self._request("GET", ACCT_PREFIX + "/fixedasset/type/getList.do",
                             account_id=account_id) or []

    def asset_depts(self, account_id: str) -> list[dict]:
        return self._request("GET", ACCT_PREFIX + "/fixedasset/card/getDeptList.do",
                             account_id=account_id) or []

    def asset_cards(self, account_id: str, period: str, page: int = 1,
                    page_size: int = 500) -> dict:
        """资产卡片：期间参数是 startDate=YYYY-MM（传 period 会被静默忽略、返回空），分页是 pageNum。"""
        return self._request("GET", ACCT_PREFIX + "/fixedasset/card/getList.do", account_id=account_id,
                             params={"startDate": period, "pageNum": page, "pageSize": page_size,
                                     "sortField": "assetCode"}) or {}

    def vouchers(self, account_id: str, begin: str, end: str, page: int = 1,
                 page_size: int = VOUCHER_PAGE_SIZE) -> dict:
        """凭证分页：begin/end 为期间 YYYY-MM，返回 {list, total, ...}。"""
        return self._request(
            "GET", ACCT_PREFIX + "/accountbook/voucher/getVoucherList.do", account_id=account_id,
            params={"beginDate": begin, "endDate": end, "pageNum": page, "pageSize": page_size},
        ) or {}

    # ---------- 发票（税局勾选库，只有进项票） ----------

    def invoice_period(self, account_id: str) -> dict | None:
        """进项发票所属期；账套未同步过发票时返回 None（服务端 300 所属期今日未同步或不存在）。"""
        try:
            return self._request("GET", ACCT_PREFIX + "/invoice/jxgx/queryPeriod.do",
                                 account_id=account_id) or None
        except BridgeError:
            return None

    def invoices(self, account_id: str, period: str, gx_state: int = 0, page: int = 1,
                 page_size: int = 200) -> dict:
        """进项发票清单：gx_state 0未勾选 1勾选中 2已勾选；返回 {list, total, ...}。"""
        return self._request("GET", ACCT_PREFIX + "/invoice/jxgx/list/queryInvoiceList.do",
                             account_id=account_id,
                             params={"period": period, "gxState": gx_state,
                                     "pageNum": page, "pageSize": page_size}) or {}

    # ---------- 出纳账户与日记账 ----------

    def cashier_accounts(self, account_id: str) -> list[dict]:
        """出纳账户档案：[{bankInfoSettingsId, accountName, accountNumber, accountType(1银行2现金3其他),
        bankAccount, bankName, openingBank, subjectId, currencyCode, status, ...}]。"""
        return self._request("GET", ACCT_PREFIX + "/account/bankInfoSettings/getLists.do",
                             account_id=account_id) or []

    def daily_book(self, account_id: str, book_type: int, date_from: str, date_to: str,
                   page: int = 1, page_size: int = 200, bank_account_id: str | None = None) -> dict:
        """日记账分页：dateFrom/dateTo 为 YYYYMMDD 且区间不得超过 6 个月（服务端限制）。"""
        body = {
            "bookType": str(book_type),
            "dateFrom": date_from,
            "dateTo": date_to,
            "sortOrder": 3,
            "pageNo": page,
            "pageSize": page_size,
        }
        if bank_account_id:
            body["bankAccountId"] = bank_account_id
        return self._request("POST", ACCT_PREFIX + "/cashier/dailyBook/queryPageData.do",
                             account_id=account_id, json_body=body) or {}

    # ---------- 基础请求 ----------

    def _request(self, method: str, path: str, *, account_id: str | None = None,
                 params: dict | None = None, data: dict | None = None,
                 json_body: Any = None) -> Any:
        q = dict(params or {})
        if account_id:
            q["accountToken"] = account_id
        url = CLOUD_HOST + path
        resp = self.s.request(method.upper(), url, params=q, data=data, json=json_body,
                              timeout=self.timeout, verify=self.verify_tls)
        if resp.status_code in (401, 403):
            raise SessionError("诺诺会话已失效，请重新登录", "SESSION_EXPIRED")
        if resp.status_code >= 400:
            raise BridgeError(f"诺诺接口错误 ({resp.status_code})：{resp.text[:200]}", str(resp.status_code))
        try:
            body = resp.json()
        except ValueError:
            raise BridgeError(f"诺诺接口返回非 JSON ({resp.status_code})", str(resp.status_code), resp.text[:200])
        if not isinstance(body, dict):
            return body
        status = str(body.get("status") or "")
        if status == "308":
            # 会话失效，或还没选代账机构（缺 companyId）——两者都由适配器引导处理
            raise SessionError("诺诺会话已失效或未选择代账机构，请重新登录", "SESSION_EXPIRED")
        if status and status != "200":
            raise BridgeError(body.get("message") or "诺诺接口返回错误", status, body)
        if body.get("result") == "error":
            raise BridgeError(body.get("message") or "诺诺接口返回错误", status, body)
        return body.get("data")

    # ---------- 会话持久化 ----------

    def save_session(self, path: str) -> None:
        path = os.path.expanduser(path)
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        cookies = [
            {"name": c.name, "value": c.value, "domain": c.domain, "path": c.path}
            for c in self.s.cookies
        ]
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"cookies": cookies, "account": self.account, "companyId": self.company_id,
                       "user": self.user}, f, ensure_ascii=False, indent=2)
        os.chmod(path, 0o600)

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
                                   path=item.get("path") or "/")
            except (KeyError, TypeError):
                continue
        self.account = data.get("account")
        self.company_id = data.get("companyId")
        self.user = data.get("user") or {}
        return True
