"""精斗云 (jdy.com) 工作台 HTTP 客户端。

复刻浏览器登录流程，无浏览器依赖：
    GET  /workbench/web/account.html                     -> 下发 tgw_l7_route / rec_id / browserId
    POST /workbench/api/extension/gray/isGrayAccount
    GET  /workbench/api/sso/system/parameter             -> 下发 uqKey, captchaType
    GET  /workbench/api/sso/oauth2/logonUser             -> not logon
    POST /workbench/api/sso/login/accountLogin           -> jdySessionId / jwt ...
    GET  /workbench/api/sso/oauth2/authorize             -> 302 jdyAuthCode
    GET  /workbench/api/service/auth?jdyAuthCode=...     -> 302 index.html，业务会话生效

密码采用页面同款 RSA 公钥（JSEncrypt, PKCS#1 v1.5）加密后提交。
"""

from __future__ import annotations

import base64
import json
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import requests
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_der_public_key

BASE_URL = "https://service.jdy.com"
LOGIN_PAGE = BASE_URL + "/workbench/web/account.html"
INDEX_PAGE = BASE_URL + "/workbench/web/index.html"

# accountLogin 请求体里的 RSA 公钥（取自 common.de7a8d04.js）
PUBLIC_KEY_B64 = (
    "MFwwDQYJKoZIhvcNAQEBBQADSwAwSAJBALKpc3cnc1xajtRgI7r08MCsLYzm2nEr5gOpLdDi0fcIF6Ps"
    "GbHypTQ+45qvcqxsGVB16juhUj7NnUNhuqlh7FcCAwEAAQ=="
)

# accountLogin 的 entityId：前端常量 clientId（common.de7a8d04.js 中 i="d1fbd7882005aeef"）。
# 服务端对随机 16 位 hex 也接受，但固定成浏览器同值更贴近真实设备指纹。
ENTITY_ID = os.environ.get("JDY_ENTITY_ID", "d1fbd7882005aeef")

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36"
)


class JdyError(RuntimeError):
    def __init__(self, message: str, code: str | None = None, payload: Any = None):
        super().__init__(message)
        self.code = code
        self.payload = payload


class TwoFactorRequired(JdyError):
    """账号开启了二次验证，纯 HTTP 密码登录无法继续。"""


VIP_HOST = "https://vip1-hz.jdy.com"
ACCT_PRODUCT = "acct_v4"


class VipAuthError(JdyError):
    """没有可用的云会计产品会话（未开通/未进入账套）。"""


def _first_url(item: dict) -> str | None:
    for key in ("url", "linkUrl", "enterUrl", "href", "serviceUrl", "jumpUrl"):
        value = item.get(key)
        if isinstance(value, str) and value.startswith("http"):
            return value
    return None


def rsa_encrypt_password(password: str) -> str:
    key = load_der_public_key(base64.b64decode(PUBLIC_KEY_B64))
    cipher = key.encrypt(password.encode("utf-8"), padding.PKCS1v15())
    return base64.b64encode(cipher).decode("ascii")


def _now_ms() -> int:
    return int(time.time() * 1000)


@dataclass
class LoginResult:
    uid: int | None = None
    corp_id: int | None = None
    corp_name: str | None = None
    user_name: str | None = None
    raw_login: dict = field(default_factory=dict)
    raw_corp: dict = field(default_factory=dict)


class JdyClient:
    """一个实例对应浏览器里的一个登录会话。"""

    def __init__(
        self,
        base_url: str = BASE_URL,
        timeout: float = 20.0,
        user_agent: str = USER_AGENT,
        verify_tls: bool = True,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.s = requests.Session()
        self.s.headers.update(
            {
                "User-Agent": user_agent,
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Origin": self.base_url,
                "Referer": self.base_url + "/workbench/web/account.html",
            }
        )
        self.verify_tls = verify_tls
        self.login_result: LoginResult | None = None

    # ---------- 基础 HTTP ----------

    def _url(self, path: str) -> str:
        return path if path.startswith("http") else self.base_url + path

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: dict | None = None,
        allow_redirects: bool = True,
        raise_on_error: bool = True,
        headers: dict | None = None,
    ) -> requests.Response:
        kw: dict[str, Any] = {
            "params": params,
            "allow_redirects": allow_redirects,
            "timeout": self.timeout,
            "verify": self.verify_tls,
        }
        if json_body is not None:
            kw["data"] = json.dumps(json_body, separators=(",", ":"))
            kw["headers"] = {"Content-Type": "application/json"}
        if headers:
            kw["headers"] = {**kw.get("headers", {}), **headers}
        resp = self.s.request(method.upper(), self._url(path), **kw)
        if raise_on_error:
            resp.raise_for_status()
        return resp

    def get(self, path: str, **kw) -> requests.Response:
        return self.request("GET", path, **kw)

    def post(self, path: str, json_body: Any = None, **kw) -> requests.Response:
        return self.request("POST", path, json_body=json_body, **kw)

    def api(self, method: str, path: str, json_body: Any = None) -> Any:
        """调用 /workbench/api/** 并解包 {errcode, description, data}。"""
        resp = self.request(method, path, json_body=json_body)
        try:
            body = resp.json()
        except ValueError:
            raise JdyError(f"非 JSON 响应 ({resp.status_code}): {resp.text[:300]}")
        code = body.get("errcode", body.get("code"))
        if str(code) != "0":
            raise JdyError(body.get("description") or body.get("message") or "接口返回错误", str(code), body)
        return body.get("data")

    # ---------- 登录 ----------

    def _warm_up(self, account: str) -> None:
        """打开登录页，让服务端下发 tgw_l7_route / rec_id / browserId。"""
        self.s.get(LOGIN_PAGE, timeout=self.timeout, verify=self.verify_tls)
        browser_id = self.s.cookies.get("browserId")
        if not browser_id:
            browser_id = uuid.uuid4().hex
            self.s.cookies.set("browserId", browser_id, domain=".jdy.com", path="/")
        self.post(
            "/workbench/api/extension/gray/isGrayAccount",
            {"account": account, "browserId": browser_id},
        )
        self.api("GET", f"/workbench/api/sso/system/parameter?_t={_now_ms()}")
        self.get(f"/workbench/api/sso/oauth2/logonUser?ssoSessionId=&_t={_now_ms()}")

    def login(self, account: str, password: str) -> LoginResult:
        """账号密码登录，成功后会话可直接调用业务接口。"""
        self._warm_up(account)
        payload = {
            "entityId": ENTITY_ID,
            "name": account,
            "password": rsa_encrypt_password(password),
            "security": 1,
            "sourceFrom": "302",
        }
        data = self.api("POST", "/workbench/api/sso/login/accountLogin", payload)
        data = data or {}
        if data.get("twoFactorTipType"):
            raise TwoFactorRequired("账号需要二次验证 (twoFactorTipType)", payload=data)
        if not self.s.cookies.get("jdySessionId"):
            raise JdyError("登录响应未下发 jdySessionId", payload=data)

        result = LoginResult(uid=data.get("uid"), raw_login=data)
        result.raw_corp = self._finish_sso()
        info = (result.raw_corp or {}).get("corpInfo") or {}
        result.corp_id = info.get("corpId")
        result.corp_name = info.get("corpName")
        result.user_name = info.get("userName")
        self.login_result = result
        return result

    def _finish_sso(self) -> dict:
        """authorize -> service/auth 换业务会话，再取当前企业。"""
        auth = self.get(
            "/workbench/api/sso/oauth2/authorize",
            params={"redirectUrl": INDEX_PAGE},
            allow_redirects=False,
        )
        location = auth.headers.get("Location")
        if location:
            self.get(location, allow_redirects=False)
        else:  # 已处于授权会话时直接返回 200
            self.get(INDEX_PAGE)
        return self.corp_current()

    # ---------- 业务接口 ----------

    def logon_user(self) -> Any:
        return self.get(f"/workbench/api/sso/oauth2/logonUser?ssoSessionId=&_t={_now_ms()}").json().get("data")

    def corp_current(self) -> dict:
        return self.api("GET", f"/workbench/api/service/corp/current?_t={_now_ms()}")

    def services(self, owned: bool = True, page_size: int = 3, page: int = 1) -> dict:
        path = "/workbench/api/service/servicelist/getown" if owned else "/workbench/api/service/servicelist/getshare"
        return self.api("POST", path, {"pageSize": page_size, "currentPage": page})

    def service_code(self, corp_id: int) -> Any:
        return self.api("GET", f"/workbench/api/service/service-code?corpId={corp_id}&_t={_now_ms()}")

    def logout(self) -> Any:
        return self.api("POST", "/workbench/api/service/user/logout", {})

    # ---------- 云会计账套（vip1-hz） ----------

    def vip_accounts(self, product_type: str = ACCT_PRODUCT) -> dict:
        """POST /acct/bu.do?m=list，需要云会计产品会话（app-token + dbId 等 cookie）。"""
        token = self.s.cookies.get("app-token") or os.environ.get("JDY_VIP_APP_TOKEN", "")
        resp = self.s.post(
            VIP_HOST + "/acct/bu.do?m=list",
            data={"productType": product_type},
            headers={
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "X-Requested-With": "XMLHttpRequest",
                "Origin": VIP_HOST,
                "ajax_flag": "1",
                "Referer": VIP_HOST + "/mulAcct/dist/index.html",
                "app-token": token,
            },
            allow_redirects=False,
            timeout=self.timeout,
        )
        if resp.status_code in (301, 302, 303, 307):
            raise VipAuthError("云会计会话无效，需要先进入账套")
        try:
            body = resp.json()
        except ValueError:
            raise VipAuthError(f"账套接口返回非 JSON ({resp.status_code})")
        data = body.get("data") or {}
        if "items" not in data or body.get("msg") not in (None, "操作成功"):
            raise VipAuthError(body.get("msg") or str(body)[:200], payload=body)
        return data

    def cloud_service(self) -> dict | None:
        items = (self.services(page_size=50) or {}).get("itemList") or []
        hints = ("云会计", "云进销存", "云财贸", "精斗云")
        for item in items:
            if any(h in json.dumps(item, ensure_ascii=False) for h in hints) or item.get("serviceType") == 17:
                return item
        return None

    def enter_cloud_accounting(self, product_type: str = ACCT_PRODUCT) -> dict:
        """工作台服务入口 -> 云会计产品会话 -> 账套列表。

        链路（抓包确认）：
            POST /workbench/api/service/service/enter {"serviceId": <accountId>}
              -> data.url = /api/service/service/realEnter?code=...&siIdEncry=...
            GET  data.url（跟随 302）-> vip1-hz set-cookie app-token / ysSession / authCode
            POST /acct/employee.do?m=findCurrentEmp -> set-cookie dbId / siId
            POST /acct/bu.do?m=list -> 账套
        """
        item = self.cloud_service()
        if not item:
            raise VipAuthError("当前企业未开通云会计/进销存服务")
        service_id = item.get("serviceId") or item.get("accountId")
        if not service_id:
            raise VipAuthError("服务项缺少 serviceId", payload=item)
        data = self.api("POST", "/workbench/api/service/service/enter", {"serviceId": str(service_id)}) or {}
        url = data.get("url")
        if not url:
            raise VipAuthError("进入服务未返回入口地址", payload=data)
        self.get(url, allow_redirects=True)  # 落到 vip1-hz，拿到产品会话 cookie
        if not self.s.cookies.get("app-token"):
            raise VipAuthError("进入服务后未获得 app-token", payload=data)
        self.post(
            VIP_HOST + "/acct/employee.do?m=findCurrentEmp",
            headers={"X-Requested-With": "XMLHttpRequest", "Referer": VIP_HOST + "/mulAcct/dist/index.html"},
            raise_on_error=False,
        )
        return self.vip_accounts(product_type)

    # ---------- 会话持久化 ----------

    def import_vip_cookie(self, cookie_header: str) -> None:
        """导入云会计产品会话（浏览器 Cookie 头），用于调试/运维夹具。"""
        for part in cookie_header.split(";"):
            name, _, value = part.strip().partition("=")
            if name:
                self.s.cookies.set(name, value, domain="vip1-hz.jdy.com", path="/")

    def save_cookies(self, path: str) -> None:
        path = os.path.expanduser(path)
        data = [
            {"name": c.name, "value": c.value, "domain": c.domain, "path": c.path}
            for c in self.s.cookies
        ]
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.chmod(path, 0o600)

    def load_cookies(self, path: str) -> bool:
        try:
            with open(os.path.expanduser(path), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return False
        for c in data:
            self.s.cookies.set(c["name"], c["value"], domain=c.get("domain", ".jdy.com"), path=c.get("path", "/"))
        return bool(self.s.cookies.get("jdySessionId"))

