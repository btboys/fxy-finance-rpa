"""柠檬云（ningmengyun.com）免费版 HTTP 客户端。

复刻网页登录流程（jm2.ningmengyun.com 登录站 + j6.ningmengyun.com 记账前端），无浏览器依赖：
    POST https://auth.ningmengyun.com/v2/oauth/token   OAuth2 密码模式（网页端公开 client 常量）
        -> {access_token, refresh_token, expires_in≈24h, token_type: bearer}
    PUT  同一端点 grant_type=refresh_token             续期
    GET  https://japigr.ningmengyun.com/api/AccountSetOnlyAuth/TopInfoV2   账套列表
    POST /api/AccountSetOnlyAuth/SwitchV2?asid=<asid>  切换当前账套 -> appAsid
    GET  /api/AccountSet/Info                          账套信息（编码规则/准则）
    POST /api/Checkout/GetPeriodList                   期间列表（pid）
    GET  /api/AccountSubject/List?showDisabled=true    科目全量
    GET  /api/Voucher/PagingList                       凭证分页（periodStart/End 为 pid）

鉴权三件套（实测确认）：Authorization: Bearer <token> 头 + appasid 头与查询参数 + access_token 查询参数。
响应包络 {state: 1000, data, msg}，state != 1000 视为业务错误。
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

import requests

from ...core.errors import BridgeError, SessionError

AUTH_URL = "https://auth.ningmengyun.com/v2/oauth/token"
API_BASE = "https://japigr.ningmengyun.com"
H5_HOST = "https://j6.ningmengyun.com"

# 网页端登录页公开常量（jm2.ningmengyun.com/js/app.*.js goLogin）
CLIENT_ID = "123456"
CLIENT_SECRET = "abcdef"

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36"
)

VOUCHER_PAGE_SIZE = 50


class NmyClient:
    """一个实例对应一个柠檬云登录会话（token + 当前账套 appasid）。"""

    def __init__(
        self,
        base_url: str = API_BASE,
        auth_url: str = AUTH_URL,
        timeout: float = 30.0,
        verify_tls: bool = True,
    ):
        self.base_url = base_url.rstrip("/")
        self.auth_url = auth_url
        self.timeout = timeout
        self.verify_tls = verify_tls
        self.s = requests.Session()
        self.s.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept": "application/json, text/plain, */*",
                "Origin": H5_HOST,
                "Referer": H5_HOST + "/",
            }
        )
        self.access_token: str | None = None
        self.refresh_token: str | None = None
        self.expires_at: float = 0.0
        self.appasid: str | None = None
        self.account: str | None = None

    # ---------- 登录与续期 ----------

    def _set_token(self, data: dict) -> None:
        self.access_token = data["access_token"]
        self.refresh_token = data.get("refresh_token") or self.refresh_token
        # 提前 60s 视为过期，避免边界请求 401
        self.expires_at = time.time() + int(data.get("expires_in") or 86399) - 60

    def login(self, account: str, password: str) -> dict:
        resp = self.s.post(
            self.auth_url,
            data={
                "grant_type": "password",
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
                "username": account,
                "password": password,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=self.timeout,
            verify=self.verify_tls,
        )
        try:
            data = resp.json()
        except ValueError:
            raise BridgeError(f"柠檬云登录返回非 JSON ({resp.status_code})")
        if resp.status_code != 200 or not data.get("access_token"):
            raise BridgeError(
                data.get("error_description") or data.get("msg") or f"柠檬云登录失败 ({resp.status_code})",
                str(data.get("error") or resp.status_code),
                data,
            )
        self._set_token(data)
        self.account = account
        return data

    def refresh(self) -> bool:
        if not self.refresh_token:
            return False
        try:
            resp = self.s.put(
                self.auth_url,
                data={
                    "grant_type": "refresh_token",
                    "client_id": CLIENT_ID,
                    "client_secret": CLIENT_SECRET,
                    "refresh_token": self.refresh_token,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=self.timeout,
                verify=self.verify_tls,
            )
            data = resp.json()
        except (requests.RequestException, ValueError):
            return False
        if resp.status_code != 200 or not data.get("access_token"):
            return False
        self._set_token(data)
        return True

    def _ensure_token(self) -> None:
        if self.access_token and time.time() < self.expires_at:
            return
        if not self.refresh():
            raise SessionError("柠檬云会话已过期，请重新登录")

    # ---------- 基础请求 ----------

    def api(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        data: dict | None = None,
        with_appasid: bool = True,
        _retry_auth: bool = True,
    ) -> Any:
        self._ensure_token()
        q = dict(params or {})
        q["access_token"] = self.access_token
        headers = {"Authorization": "Bearer " + self.access_token}
        if with_appasid and self.appasid:
            q["appasid"] = self.appasid
            headers["appasid"] = self.appasid
        resp = self.s.request(
            method.upper(),
            self.base_url + path,
            params=q,
            data=data,
            headers=headers,
            timeout=self.timeout,
            verify=self.verify_tls,
        )
        if resp.status_code in (401, 410) and _retry_auth and self.refresh():
            return self.api(method, path, params=params, data=data, with_appasid=with_appasid, _retry_auth=False)
        if resp.status_code in (401, 403, 410):
            # 柠檬云为单会话策略：其他端（网页/其它客户端）登录会顶掉本地 token
            raise SessionError(
                f"柠檬云登录已失效（{resp.status_code}）：可能是账号在其他端登录，或会话已过期，请重新登录",
                "SESSION_EXPIRED",
            )
        if resp.status_code >= 400:
            raise BridgeError(f"柠檬云接口错误 ({resp.status_code}): {resp.text[:200]}", str(resp.status_code))
        try:
            body = resp.json()
        except ValueError:
            raise BridgeError(f"柠檬云接口返回非 JSON ({resp.status_code})")
        if body.get("state") != 1000:
            raise BridgeError(body.get("msg") or "柠檬云接口返回错误", str(body.get("state")), body)
        return body.get("data")

    # ---------- 业务接口 ----------

    def top_info(self) -> dict:
        """账套列表（无需当前账套会话）。"""
        return self.api("GET", "/api/AccountSetOnlyAuth/TopInfoV2", with_appasid=False) or {}

    def user_info(self) -> dict:
        data = self.api("POST", "/api/User/UserInfo", with_appasid=False) or {}
        return data.get("data") or {}

    def switch_account(self, asid: int | str) -> dict:
        """切换当前账套，拿到 appAsid（后续账套级接口的 appasid 头/参数）。"""
        data = self.api(
            "POST", "/api/AccountSetOnlyAuth/SwitchV2", params={"asid": asid}, with_appasid=False
        ) or {}
        self.appasid = data.get("appAsid") or self.appasid
        return data

    def account_info(self) -> dict:
        return self.api("GET", "/api/AccountSet/Info") or {}

    def periods(self) -> list:
        return self.api("POST", "/api/Checkout/GetPeriodList") or []

    def subjects(self) -> list:
        return self.api("GET", "/api/AccountSubject/List", params={"showDisabled": "true"}) or []

    def initial_balances(self) -> list:
        """期初余额全量（type=0 全部类别）：data.items，含 initial/debit/credit 等字段。"""
        data = self.api("GET", "/api/InitialBalance/List", params={"type": 0, "searchInfo": ""}) or {}
        return data.get("items") or []

    # 辅助核算类别名 -> 档案接口（aaNum/aaName/aaeId）
    AUX_ENDPOINTS = {
        "客户": "PagingCustomerList",
        "供应商": "PagingVendorList",
        "职员": "PagingEmployeeList",
        "员工": "PagingEmployeeList",
        "部门": "PagingDepartmentList",
        "项目": "PagingProjectList",
        "存货": "PagingStockList",
    }

    def aux_items(self, category: str) -> list:
        """拉取某辅助核算类别全部档案（翻页）。未知类别尝试自定义档案接口。"""
        endpoint = self.AUX_ENDPOINTS.get(category, "PagingCustomList")
        out: list = []
        page = 1
        while True:
            data = self.api("GET", f"/api/AssistingAccounting/{endpoint}",
                            params={"pageIndex": page, "pageSize": 200}) or {}
            rows = data.get("data") or []
            out.extend(rows)
            if len(rows) < 200:
                break
            page += 1
        return out

    def vouchers(self, period_start: int, period_end: int, page: int = 1, page_size: int = VOUCHER_PAGE_SIZE) -> dict:
        """凭证分页：startPid/endPid 为期间 pid（GetPeriodList），返回 {data: [凭证], count}。

        实测：不传期间参数默认只返回当前期间；periodStart/periodEnd 等名称被忽略，
        正确参数为 startPid/endPid（传首尾 pid 取全量历史）。
        """
        return self.api(
            "GET",
            "/api/Voucher/PagingList",
            params={
                "startPid": period_start,
                "endPid": period_end,
                "pageIndex": page,
                "pageSize": page_size,
                "sortColumn": "V_DATE",
                "approvalStatus": 0,
            },
        ) or {}

    # ---------- 会话持久化 ----------

    def save_token(self, path: str) -> None:
        path = os.path.expanduser(path)
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "access_token": self.access_token,
                    "refresh_token": self.refresh_token,
                    "expires_at": self.expires_at,
                    "account": self.account,
                    "appasid": self.appasid,
                },
                f,
                ensure_ascii=False,
                indent=2,
            )
        os.chmod(path, 0o600)

    def load_token(self, path: str) -> bool:
        try:
            with open(os.path.expanduser(path), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return False
        if not data.get("access_token"):
            return False
        self.access_token = data["access_token"]
        self.refresh_token = data.get("refresh_token")
        self.expires_at = float(data.get("expires_at") or 0)
        self.account = data.get("account")
        self.appasid = data.get("appasid")
        return True