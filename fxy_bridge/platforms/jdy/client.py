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
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import requests
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_der_public_key

from ...core import http
from ...core.errors import BridgeError, NoCloudService, SessionError, TwoFactorRequired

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

USER_AGENT = http.BROWSER_UA


VIP_HOST = "https://vip1-hz.jdy.com"
ACCT_PRODUCT = "acct_v4"

# 记账口径只认「云会计」系列：它落在 vip1-hz 的 acct 接口上。
# 「云进销存」是另一个产品（落 vip2 的 scm 集群），进去后再调 /acct/bu.do 只会拿到网关 5xx 错误页，
# 前端表现为「账套接口返回非 JSON (502)」，因此不能把它当作记账服务入口。
ACCT_SERVICE_NAMES = ("云会计",)
FIN_SERVICE_NAMES = ("云财贸", "云财务", "云代账")
NON_ACCT_SERVICE_NAMES = ("进销存",)


_AUX_CLASS_NAMES = {1: "客户", 2: "职员", 3: "项目", 4: "存货", 5: "供应商", 6: "部门"}

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")


def _host_of(url: str) -> str:
    try:
        return urlparse(str(url or "")).netloc
    except ValueError:
        return ""


def _html_digest(text: str, limit: int = 90) -> str:
    """抽网关错误页里的一句可读文本：HTML 去掉标签，避免提示里全是尖括号。"""
    raw = str(text or "")
    title = _TITLE_RE.search(raw)
    plain = " ".join(_TAG_RE.sub(" ", title.group(1) if title else raw).split())
    return plain[:limit]


def _json_dict(resp: requests.Response | None) -> dict | None:
    """响应体按 JSON 对象解析；非 JSON（网关 HTML 错误页、SSO 跳转页）或非对象返回 None。"""
    if resp is None:
        return None
    try:
        body = resp.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _json_body(resp: requests.Response | None) -> dict | None:
    """仅 200 + JSON 对象才算成功体，用于判定产品会话是否真的建立。"""
    if resp is None or resp.status_code != 200:
        return None
    return _json_dict(resp)


# findCurrentEmp 拿到记账口径会话的判定：200 + JSON 对象 + 无错误码、无未登录/失败提示
_ACCT_FAIL_HINTS = ("未登录", "失败", "无权限", "登录超时", "error", "Error")


def _acct_session_ok(resp: requests.Response | None) -> bool:
    """findCurrentEmp 是否返回了可用的记账会话（而不是 SSO 跳转页/5xx/未登录 JSON）。"""
    body = _json_body(resp)
    if body is None:
        return False
    if str(body.get("errcode", "0")) not in ("0", "None"):
        return False
    msg = str(body.get("msg") or "")
    return not any(h in msg for h in _ACCT_FAIL_HINTS)


def _is_product_host(host: str) -> bool:
    """产品域名白名单：只接受 jdy.com 及其子域，避免被跳转页/拦截页带偏整条产品链。"""
    host = str(host or "").lstrip(".")
    return bool(host) and (host == "jdy.com" or host.endswith(".jdy.com"))


def _normalize_data_uri(uri: str) -> str:
    """微信小程序码接口声明 png、实际为 jpg：按文件头修正 data URI 的 mime，避免浏览器不解。"""
    text = str(uri or "")
    if not text.startswith("data:") or "," not in text:
        return text
    head, payload = text.split(",", 1)
    try:
        magic = base64.b64decode(payload[:16])
    except Exception:  # noqa: BLE001 - 解码失败按原样返回
        return text
    if magic.startswith(b"\xff\xd8\xff"):
        return "data:image/jpeg;base64," + payload
    if magic.startswith(b"\x89PNG"):
        return "data:image/png;base64," + payload
    return text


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


LOGIN_LOCKED_HINTS = ("登录次数已达最大限制", "次数已达最大限制", "最大限制 20 次")


def login_locked(message: str) -> bool:
    """金蝶密码登录风控：同一账号密码登录次数超过上限（20 次）会被临时锁定。"""
    text = str(message or "")
    return any(h in text for h in LOGIN_LOCKED_HINTS)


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
        # 统一会话：浏览器 UA + 工作台 Referer（见 core.http）
        self.s = http.session(referer=self.base_url + "/workbench/web/account.html")
        self.s.headers.update(
            {
                "User-Agent": user_agent,
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Origin": self.base_url,
            }
        )
        self.verify_tls = verify_tls
        self.login_result: LoginResult | None = None
        # 记账产品落点域名（由 enter 落点决定：云会计 vip1-hz、云进销存 vip2），默认 vip1-hz
        self._vip_host: str | None = None

    # ---------- 基础 HTTP ----------

    def _url(self, path: str) -> str:
        return path if path.startswith("http") else self.base_url + path

    @property
    def vip_host(self) -> str:
        return getattr(self, "_vip_host", None) or _host_of(VIP_HOST)

    @property
    def vip_base(self) -> str:
        return "https://" + self.vip_host

    def _cookie(self, name: str, host: str | None = None) -> str:
        """按域名精确取 cookie。

        requests 的 `jar.get(name)` 在**同名 cookie 跨域并存**时抛 CookieConflictError
        （典型：先进云进销存拿到 vip2 的 app-token，再进云会计拿到 vip1-hz 的 app-token），
        这里按「域名最长匹配」自己挑一个，绝不抛异常。
        """
        best, best_len = "", -1
        for ck in self.s.cookies:
            if ck.name != name:
                continue
            domain = (ck.domain or "").lstrip(".")
            if host and domain and not (host == domain or host.endswith("." + domain)):
                continue
            if len(domain) > best_len:
                best, best_len = ck.value, len(domain)
        return best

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
            raise BridgeError(f"非 JSON 响应 ({resp.status_code}): {resp.text[:300]}")
        code = body.get("errcode", body.get("code"))
        if str(code) != "0":
            raise BridgeError(body.get("description") or body.get("message") or "接口返回错误", str(code), body)
        return body.get("data")

    # ---------- 登录 ----------

    def _warm_browser(self) -> None:
        """打开登录页，让服务端下发 tgw_l7_route / rec_id / browserId。"""
        self.s.get(LOGIN_PAGE, timeout=self.timeout, verify=self.verify_tls)
        if not self._cookie("browserId"):
            self.s.cookies.set("browserId", uuid.uuid4().hex, domain=".jdy.com", path="/")

    def _warm_up(self, account: str) -> None:
        """登录前的账号维度暖场（灰名单探测 + 系统参数 + 登录态检查）。"""
        self._warm_browser()
        browser_id = self._cookie("browserId")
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
        try:
            data = self.api("POST", "/workbench/api/sso/login/accountLogin", payload)
        except BridgeError as e:
            if login_locked(str(e)):
                raise BridgeError(
                    "该账号密码登录次数已达金蝶上限（20 次/天），暂时无法用密码登录。"
                    "请改用网页「验证码登录/扫码登录」进入精斗云，或等待限制解除后再试；"
                    "客户端已有的会话在此期间仍可继续使用。",
                    "LOGIN_LOCKED",
                ) from None
            raise
        data = data or {}
        if data.get("twoFactorTipType"):
            raise TwoFactorRequired("账号需要二次验证 (twoFactorTipType)", payload=data)
        if not self._cookie("jdySessionId"):
            raise BridgeError("登录响应未下发 jdySessionId", payload=data)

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

    # ---------- 扫码登录（微信） ----------

    QR_PENDING = "5002013016"   # 微信扫码登录未完成，请继续等待

    def wechat_qr(self) -> dict:
        """获取微信扫码登录二维码。

        POST /workbench/api/sso/login/wechat/wxUrl
        -> {"wxCodeImg": "data:image/png;base64,...", "jdyKey": "..."}
        二维码图片直接由接口下发（data URI），客户端只需展示并轮询。
        """
        self._warm_browser()
        data = self.api("POST", "/workbench/api/sso/login/wechat/wxUrl", {}) or {}
        image, key = data.get("wxCodeImg"), data.get("jdyKey")
        if not image or not key:
            raise SessionError("获取扫码登录二维码失败", payload=data)
        return {"key": key, "image": _normalize_data_uri(image)}

    def wechat_qr_poll(self, key: str) -> dict:
        """轮询扫码状态；扫码确认后换业务会话。

        POST /workbench/api/sso/login/wechat/poll {"jdyKey","clientId"}
        未扫码 -> errcode 5002013016；成功后下发会话 cookie，再走 authorize 换业务会话。
        """
        try:
            data = self.api("POST", "/workbench/api/sso/login/wechat/poll",
                            {"jdyKey": key, "clientId": ENTITY_ID}) or {}
        except BridgeError as e:
            if str(e.code) == self.QR_PENDING:
                return {"state": "waiting"}
            raise BridgeError("二维码已失效或登录被取消，请刷新后重试", "QR_EXPIRED", e.payload) from None
        user = self.logon_user() or {}
        result = LoginResult(uid=(data or {}).get("uid"), raw_login=data or {})
        result.raw_corp = self._finish_sso()
        info = (result.raw_corp or {}).get("corpInfo") or {}
        result.corp_id = info.get("corpId")
        result.corp_name = info.get("corpName")
        result.user_name = info.get("userName")
        self.login_result = result
        account = str(user.get("loginAccount") or user.get("userName") or info.get("userName") or "")
        return {"state": "ok", "account": account}

    # ---------- 业务接口 ----------

    def logon_user(self) -> Any:
        return self.get(f"/workbench/api/sso/oauth2/logonUser?ssoSessionId=&_t={_now_ms()}").json().get("data")

    def corp_current(self) -> dict:
        return self.api("GET", f"/workbench/api/service/corp/current?_t={_now_ms()}")

    def corps(self) -> list[dict]:
        """当前账号所属企业列表（含已隐藏/已注销，由调用方过滤）。

        GET /workbench/api/service/corp/list
        -> {corpList: [{corpId, corpName, tid, userId, userName, admin, hide, isCancelled, bind, ...}]}
        注意：切换企业的标识是「成员 userId」而不是 corpId（同一企业可能有多个成员身份）。
        """
        data = self.api("GET", f"/workbench/api/service/corp/list?_t={_now_ms()}") or {}
        return data.get("corpList") or []

    def switch_corp(self, user_id: int | str) -> dict:
        """切换到指定企业，成功后工作台会话的当前企业随之变化。

        POST /workbench/api/service/corp/switchCorp {"userId": <企业成员 userId>}
        产品会话（app-token / dbId 等）属于原企业，切换后必须重新走服务入口。
        """
        try:
            payload = {"userId": int(user_id)}
        except (TypeError, ValueError):
            raise BridgeError("企业标识非法", "CORP_NOT_FOUND") from None
        data = self.api("POST", "/workbench/api/service/corp/switchCorp", payload) or {}
        self.reset_product_session()
        info = (self.corp_current() or {}).get("corpInfo") or {}
        if info.get("userId") is None or str(info.get("userId")) != str(payload["userId"]):
            raise SessionError("切换企业后当前企业未生效", payload=info)
        if self.login_result is not None:
            self.login_result.raw_corp = {"corpInfo": info}
            self.login_result.corp_id = info.get("corpId")
            self.login_result.corp_name = info.get("corpName")
        return data

    def reset_product_session(self) -> None:
        """丢弃云会计产品会话缓存（切换企业 / 重新进入服务前调用）。"""
        for name in ("_fi_base", "_fi_token", "_fi_headers", "_opened_at", "_account_item"):
            self.__dict__.pop(name, None)
        self._vip_host = None  # 落点域名随产品会话一起失效，回到默认 vip1-hz
        self.account_id = None
        self.init_data = {}
        self._clear_vip_cookies()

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
        token = self._cookie("app-token", self.vip_host) or os.environ.get("JDY_VIP_APP_TOKEN", "")
        if not token:
            # 没有产品会话就别发这一枪：落到网关只会拿到看不懂的 HTML 错误页
            raise SessionError("云会计产品会话未建立，需要先进入账套")
        resp = self.s.post(
            self.vip_base + "/acct/bu.do?m=list",
            data={"productType": product_type},
            headers={
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "X-Requested-With": "XMLHttpRequest",
                "Origin": self.vip_base,
                "ajax_flag": "1",
                "Referer": self.vip_base + "/mulAcct/dist/index.html",
                "app-token": token,
            },
            allow_redirects=False,
            timeout=self.timeout,
        )
        if resp.status_code in (301, 302, 303, 307):
            raise SessionError("云会计会话无效，需要先进入账套")
        body = _json_dict(resp)
        if body is None:
            # 网关 5xx（HTML 错误页）不是会话问题：重进账套无用，直接把上游状态摆出来
            if resp.status_code >= 500:
                detail = _html_digest(resp.text) or "无响应内容"
                raise BridgeError(
                    f"云会计账套接口异常（HTTP {resp.status_code}）：{detail}。"
                    "请稍后重试；若持续出现，请确认当前企业已开通云会计",
                    "ACCT_GATEWAY_ERROR",
                ) from None
            raise SessionError(f"账套接口返回非 JSON ({resp.status_code})")
        data = body.get("data") or {}
        if "items" not in data or body.get("msg") not in (None, "操作成功"):
            raise SessionError(body.get("msg") or str(body)[:200], payload=body)
        return data

    def cloud_service(self) -> dict | None:
        """当前企业的云会计服务项。

        企业可能同时开通多个产品（实测「陈凌峰」同时有「云进销存」和「云会计多账套plus」），
        服务列表顺序不保证，按 JSON 泛匹配或「任一财务名命中」都会误选到云进销存，
        进去后调云会计账套接口就是网关 502。因此分级匹配：
            1. 云会计（多账套plus 等，落在 vip1-hz 的 acct 接口）
            2. 云财贸/云财务/云代账（同属记账口径，兜底）
            3. 服务名不含进销存的泛匹配（兼容 serviceType 17 等老口径）
        """
        items = (self.services(page_size=50) or {}).get("itemList") or []
        for names in (ACCT_SERVICE_NAMES, FIN_SERVICE_NAMES):
            for item in items:
                if any(h in str(item.get("serviceName") or "") for h in names):
                    return item
        for item in items:
            name = str(item.get("serviceName") or "")
            if any(h in name for h in NON_ACCT_SERVICE_NAMES):
                continue
            if item.get("serviceType") == 17 or "精斗云" in json.dumps(item, ensure_ascii=False):
                return item
        return None

    _VIP_COOKIES = ("ysSession", "app-token", "dbId", "siId", "authCode", "group", "grp", "serviceType")

    def _clear_vip_cookies(self) -> None:
        """清掉所有 *.jdy.com 上的产品会话 cookie，避免与本轮实时下发的新会话冲突。

        不能只清 vip1-hz：先进过云进销存时 vip2 上也会留下同名 app-token，
        requests 读同名 cookie 会抛 CookieConflictError。
        """
        jar = self.s.cookies
        for cookie in list(jar):
            domain = (cookie.domain or "").lstrip(".")
            if cookie.name in self._VIP_COOKIES and (domain == "jdy.com" or domain.endswith(".jdy.com")):
                jar.clear(cookie.domain, cookie.path, cookie.name)

    def enter_cloud_accounting(self, product_type: str = ACCT_PRODUCT) -> dict:
        """工作台服务入口 -> 云会计产品会话 -> 账套列表。

        链路（抓包确认）：
            POST /workbench/api/service/service/enter {"serviceId": <accountId>}
              -> data.url = /api/service/service/realEnter?code=...&siIdEncry=...
            GET  data.url（跟随 302）-> vip1-hz set-cookie app-token / ysSession / authCode
            POST /acct/employee.do?m=findCurrentEmp -> set-cookie dbId / siId
            POST /acct/bu.do?m=list -> 账套
        """
        self.reset_product_session()
        item = self.cloud_service()
        if not item:
            raise NoCloudService("当前企业未开通云会计服务", "NO_CLOUD_SERVICE")
        service_name = str(item.get("serviceName") or "未知服务")
        service_id = item.get("serviceId") or item.get("accountId")
        if not service_id:
            raise SessionError("服务项缺少 serviceId", payload=item)
        data = self.api("POST", "/workbench/api/service/service/enter", {"serviceId": str(service_id)}) or {}
        url = data.get("url")
        if not url:
            raise SessionError("进入服务未返回入口地址", payload=data)
        landed = self.get(url, allow_redirects=True)  # 落到产品域名（云会计 vip1-hz），拿到产品会话 cookie
        host = _host_of(landed.url) or _host_of(url)
        if not _is_product_host(host):
            # 落点不是产品域（SSO / 拦截页 / 跳转异常）：回退默认产品域，交给下面的会话判定处理，
            # 不把整条产品链指向一个来路不明的域名
            host = _host_of(VIP_HOST)
        self._vip_host = host
        emp = self.post(
            self.vip_base + "/acct/employee.do?m=findCurrentEmp",
            headers={"X-Requested-With": "XMLHttpRequest", "Referer": self.vip_base + "/mulAcct/dist/index.html"},
            raise_on_error=False,
        )
        # 非记账产品（如云进销存）也能「进入成功」，但它的 acct 接口要么跳 SSO 登录页、要么 5xx；
        # 用 findCurrentEmp 是否返回记账口径 JSON 判定产品，避免后面拿账套时才报看不懂的 502。
        if not _acct_session_ok(emp):
            is_fin_product = any(h in service_name for h in ACCT_SERVICE_NAMES + FIN_SERVICE_NAMES)
            self.reset_product_session()
            if is_fin_product:
                raise SessionError(
                    f"进入「{service_name}」后未取得记账会话（HTTP {emp.status_code}），请重新加载账套",
                    payload={"host": host},
                )
            raise NoCloudService(
                f"当前企业进入的是「{service_name}」，没有云会计服务",
                "NO_CLOUD_SERVICE",
            )
        return self.vip_accounts(product_type)

    # ---------- 账套（jdy-fi 产品接口） ----------

    def open_account(self, account_id: str | None = None, max_age: float = 300.0) -> dict:
        """进入指定账套，换取 jdy-fi 产品接口 token，并初始化该账套。

        account_id 为账套 ID（账套列表里的 acctId/dbid）；为空时取第一个账套。
        """
        if (
            account_id
            and getattr(self, "account_id", None) == str(account_id)
            and getattr(self, "_fi_token", None)
            and (time.time() - getattr(self, "_opened_at", 0)) < max_age
        ):
            return getattr(self, "_account_item", {}) or {}
        data = self.enter_cloud_accounting()
        items = (data or {}).get("items") or []
        if not items:
            raise SessionError("账套列表为空")
        if account_id:
            item = next((i for i in items if str(i.get("acctId")) == str(account_id)), None)
            if item is None:
                raise SessionError(f"账套 {account_id} 不在列表中", payload=items)
        else:
            item = items[0]
        base = self.vip_base
        headers = {"Origin": base, "Referer": base + "/mulAcct/dist/index.html", "Content-Type": "application/json"}
        auth_code = self._cookie("authCode", self.vip_host)
        ex = self.s.post(
            base + "/auth/exchangeToken",
            json={"authCode": auth_code},
            headers={**headers, "app-token": self._cookie("app-token", self.vip_host)},
            timeout=self.timeout,
        ).json()
        tokens = (ex or {}).get("data") or {}
        if not tokens.get("refresh_token"):
            raise SessionError("exchangeToken 未返回 refresh_token", payload=ex)
        start_url = item.get("url") or ""
        sep = "&" if "?" in start_url else "?"
        self.s.get(
            base + start_url + f"{sep}buId={item.get('buId')}&isHangxin=false",
            allow_redirects=False,
            timeout=self.timeout,
        )
        refreshed = self.s.post(
            base + "/auth/refresh",
            json={"refresh_token": tokens["refresh_token"]},
            headers=headers,
            timeout=self.timeout,
        ).json()
        token = (((refreshed or {}).get("data") or {}).get("access_token")) or ""
        if not token:
            raise SessionError("刷新产品 token 失败", payload=refreshed)
        self.account_id = str(item.get("acctId"))
        self._fi_base = f"{base}/jdy-fi/{self.account_id}"
        self._fi_token = token
        self._fi_headers = headers
        self.init_data = self.fi("POST", "/sys/v1/init", {}) or {}
        self._opened_at = time.time()
        self._account_item = item
        return item

    def fi(self, method: str, path: str, body: Any = None, params: dict | None = None) -> Any:
        base = getattr(self, "_fi_base", None)
        if not base:
            raise SessionError("尚未进入账套，请先调用 open_account()")
        resp = self.s.request(
            method,
            base + path,
            json=body if body is not None else None,
            params=params,
            headers={**self._fi_headers, "app-token": self._fi_token},
            timeout=self.timeout,
        )
        try:
            data = resp.json()
        except ValueError:
            detail = _html_digest(resp.text) or "无响应内容"
            raise BridgeError(f"账套接口返回非 JSON（HTTP {resp.status_code}）：{detail}") from None
        if not isinstance(data, dict):
            raise BridgeError(f"账套接口返回格式异常：{str(data)[:120]}")
        if str(data.get("errcode")) != "0":
            raise BridgeError(data.get("description") or data.get("msg") or "账套接口错误", str(data.get("errcode")), data)
        return data.get("data")

    def vouchers(
        self,
        from_period: int | str,
        to_period: int | str,
        page: int = 1,
        page_size: int = 50,
        **filters: Any,
    ) -> dict:
        """凭证列表：GET /gl/v1/voucher/list（需已 open_account）。"""
        params: dict[str, Any] = {
            "page": page,
            "pageSize": page_size,
            "sidx": "date",
            "sord": "asc",
            "dateType": 1,
            "groupId": 0,
            "vchNumber": "",
            "status": "",
            "voucherSource": 0,
            "explanation": "",
            "remarkType": 0,
            "remark": "",
            "accountId": "",
            "itemClassId": 0,
            "itemId": 0,
            "currency": "",
            "fromAmount": "",
            "toAmount": "",
            "fromAmountFor": "",
            "toAmountFor": "",
            "userName": "",
            "checkName": "",
            "isCur": 1,
            "isQtyaux": 1,
            "fromPeriod": from_period,
            "toPeriod": to_period,
            "queryString": "",
            "voucherAccountItem": "false",
        }
        params.update({k: v for k, v in filters.items() if v is not None})
        data = self.fi("GET", "/gl/v1/voucher/list", params=params)
        return data or {}

    def asset_types(self) -> list:
        """固定资产类别：GET /fa/v1/type。"""
        data = self.fi("GET", "/fa/v1/type")
        return (data or {}).get("rows") or []

    def invoices(
        self,
        feature: int,
        from_date: int | str,
        to_date: int | str,
        page: int = 1,
        page_size: int = 100,
        **filters: Any,
    ) -> dict:
        """发票列表：POST /vat/v1/invoice-list（需已 open_account）。

        feature：1=销项 2=进项 3=费用；from_date/to_date 为 YYYYMMDD（开票日期范围，
        periodType=1 按开票日期查询）。响应 rows/records/totalPage 与凭证列表同构。
        """
        body: dict[str, Any] = {
            "page": page,
            "pageSize": page_size,
            "periodFrom": int(from_date),
            "periodTo": int(to_date),
            "periodType": "1",
            "feature": feature,
        }
        body.update({k: v for k, v in filters.items() if v is not None})
        return self.fi("POST", "/vat/v1/invoice-list", body) or {}

    def cashier_accounts(self) -> list:
        """出纳账户：GET /ca/v1/cashier-account。

        行含 id/number/name/type（1现金 2银行 3其他货币资金）/currency/bankNo/
        accountId（关联科目 ID）/accountNumber（关联科目编码）等。
        """
        data = self.fi("GET", "/ca/v1/cashier-account")
        return (data or {}).get("rows") or []

    def journals(
        self,
        account_id: int | str,
        from_period: int | str,
        to_period: int | str,
        page: int = 1,
        page_size: int = 100,
        **filters: Any,
    ) -> dict:
        """日记账流水：POST /ca/v1/journal-list（需已 open_account）。

        account_id 为出纳账户 id（参数名 cashierAccountId）；from_period/to_period 为 YYYYMM。
        响应含期初合成行（id=0 / explanation=初始余额），由调用方过滤。
        """
        body: dict[str, Any] = {
            "page": page,
            "pageSize": page_size,
            "cashierAccountId": str(account_id),
            "periodFrom": int(from_period),
            "periodTo": int(to_period),
        }
        body.update({k: v for k, v in filters.items() if v is not None})
        return self.fi("POST", "/ca/v1/journal-list", body) or {}

    def asset_cards(self, period: int | str, page: int = 1, rows: int = 50, **filters: Any) -> dict:
        """固定资产卡片：POST /fa/v1/card/list（period = 查询期间，如 202412）。

        实测口径：行内 usagePeriods/deprService 为查询期间**期初**状态（已折旧至 period-1），
        deprServiceEnd/netValEnd 为期末状态；卡片按 addPeriod（录入期间）过滤。
        """
        body: dict[str, Any] = {
            "addPeriodBefore": period,
            "page": page,
            "pageSize": rows,
            "number": "",
            "name": "",
            "deptIds": [],
            "typeIds": [],
            "beginDateFrom": None,
            "beginDateTo": None,
        }
        body.update({k: v for k, v in filters.items() if v is not None})
        return self.fi("POST", "/fa/v1/card/list", body) or {}

    def aux_departments(self, page_size: int = 500) -> list:
        """辅助核算部门档案：GET /gl/v1/item/page?itemClassId=6。

        资产卡片 deptIds 引用的是辅助核算部门（非基础资料 /bs/v1/dept），行含 id/number/name。
        """
        data = self.fi("GET", "/gl/v1/item/page", params={"page": 1, "rows": page_size, "itemClassId": 6})
        return (data or {}).get("rows") or []

    def account_info(self) -> dict:
        """账套基本信息：GET /basedata/initParams?m=getSystemParams（需已 open_account）。"""
        if not getattr(self, "_fi_base", None):
            raise SessionError("尚未进入账套，请先调用 open_account()")
        resp = self.s.get(
            self.vip_base + "/basedata/initParams",
            params={"m": "getSystemParams"},
            headers={**self._fi_headers, "app-token": self._fi_token},
            timeout=self.timeout,
        )
        body = resp.json()
        if body.get("msg") not in (None, "操作成功"):
            raise BridgeError(body.get("msg") or "账套信息读取失败", payload=body)
        return body.get("data") or {}

    def finance_balances(self) -> list:
        """财务初始余额（启用前期初，实测确认：有凭证历史的账套此值不变）。

        按科目类别 1..5 取数，行含 number/name/dcType/beginBalance/beginBalanceFor/
        beginQty/cur/ytdDebit/ytdCredit/ytdBeginBalance 等。
        """
        out = []
        for class_id in (1, 2, 3, 4, 5):
            data = self.fi(
                "GET",
                "/gl/v1/finance/balance",
                params={"expand": "false", "classId": class_id, "showCur": "false"},
            )
            out.extend((data or {}).get("rows") or [])
        return out

    def base_data(self) -> dict:
        """基础资料：科目 / 科目类别 / 凭证字 / 币别 / 辅助核算 / 现金流量项目 / 往来科目。"""
        kinds = {
            "accounts": ("GET", "/bs/v1/account/list", {"expand": "true"}),
            "accountClasses": ("GET", "/bs/v1/account-class"),
            "voucherWords": ("GET", "/bs/v1/vch-group"),
            "currencies": ("GET", "/bs/v1/currency"),
            "auxClasses": ("GET", "/gl/v1/itemClass"),
            "cashflowItems": ("GET", "/rpt/v1/cashflow/item"),
            "currentAccounts": ("GET", "/gl/v1/current-account"),
            "cashflowBalances": ("GET", "/bs/v1/cash-flow"),
        }
        out = {}
        for name, spec in kinds.items():
            method, path, *rest = spec
            params = rest[0] if rest else None
            data = self.fi(method, path, params=params)
            rows = (data or {}).get("rows") if isinstance(data, dict) else data
            out[name] = rows if rows is not None else data
        # 辅助核算项目：按 itemClassId 分类（实测 1客户 2职员 3项目 4存货 5供应商 6部门，标签优先取接口 itemClassName）
        aux = {}
        for class_id in range(1, 7):
            data = self.fi("GET", "/gl/v1/item/page", params={"page": 1, "rows": 500, "itemClassId": class_id})
            rows = (data or {}).get("rows") or []
            label = (rows[0].get("itemClassName") if rows else "") or _AUX_CLASS_NAMES.get(class_id, f"类别{class_id}")
            aux[str(class_id)] = {"name": label, "rows": rows}
        out["auxItemsByClass"] = aux
        # 财务初始余额：按科目类别（1资产 2负债 3权益 4成本 5损益）取
        initial = {}
        for class_id in (1, 2, 3, 4, 5):
            data = self.fi(
                "GET",
                "/gl/v1/finance/balance",
                params={"expand": "false", "classId": class_id, "showCur": "false"},
            )
            initial[str(class_id)] = (data or {}).get("rows") or []
        out["financeBalances"] = initial
        return out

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
        return bool(self._cookie("jdySessionId"))
