"""金财代账（jcdz.jcszfw.com）HTTP 客户端。

复刻网页登录与记账接口（2026-12-25 实测）：

登录（密码登录强制滑块拼图，见 captcha.py）：
    POST /v1/edf/slideCaptcha/get   {canvasWidth,canvasHeight} -> 底图/拼图块 base64 + nonceStr
    POST /v1/edf/user/login         账号 + md5(密码+"*the3Kingdom*") + slideNonceStr + slideBlockX -> token(JWT)
    POST /v1/edf/org/updateCurrentOrgDto  {orgId}   进入代账机构（机构上下文）

账套（凭据 = 登录返回的 token，放在 `token` 请求头；同一请求头也带 `ttkhost`）：
    POST /v1/yygl/khzl/getPtkhxxList     代账机构下的客户（= 账套）列表
    POST /v1/dzgl/toBdz {orgId}          切换客户账套，返回该账套自己的 token + sysOrg（准则/启用期间/纳税人）

账套内记账接口（用客户 token，基址 /v1，包络 {result, value|error}）：
    POST /v1/cw/zb/common/queryDate      当前会计期间 DisplayDate / 启用期间 EnableDate
    POST /v1/gl/account/query            科目全量（glAccounts + gradeSetting 编码规则）
    POST /v1/cw/kmqc/query {year}        期初余额（beginAmount / yearBeginAmount / amountDr|Cr）
    POST /v1/cw/pzgl/query               凭证分页（startYear/startPeriod/endYear/endPeriod + page）
    POST /v1/cw/pz/findById {docId}      单张凭证全量分录（列表只给科目名称串）
    POST /v1/edf/enumDetail/batchQuery   枚举（500001 科目类别 / 200002 会计准则 / 200001 纳税人类型）
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from typing import Any

import requests

from ...core import http
from ...core.errors import BridgeError, SessionError
from .captcha import solve_block_x

BASE = "https://jcdz.jcszfw.com"
API = "/v1"
HOST_HEADER = "jcdz.jcszfw.com"
PASSWORD_SALT = "*the3Kingdom*"
CLIENT_VERSION = "v1.0.63"
VOUCHER_PAGE_SIZE = 200
# 金财按用户做接口频率控制（实测 1 次/秒附近可稳定，突发会返回 505057）；
# 逐张拉凭证明细时按 DETAIL_INTERVAL 节流，撞限流再退避重试。
RATE_LIMIT_CODE = "505057"
DETAIL_INTERVAL = 1.1


class JcClient:
    """一个实例对应一个金财账号登录会话（token 头 + 当前账套 token）。"""

    def __init__(self, timeout: float = 30.0, verify_tls: bool = True):
        self.timeout = timeout
        self.verify_tls = verify_tls
        self.s = http.session(referer=BASE + "/")
        self.s.headers.update({
            "Accept": "application/json",
            "Content-Type": "application/json",
            "ttkhost": HOST_HEADER,
            "token": "",
        })
        self.account: str | None = None
        self.token: str | None = None          # 账号级 token（代账机构上下文）
        self.user: dict = {}                   # 登录返回的 value（含 sysOrg / 用户信息）
        self.acct_token: str | None = None     # 账套级 token（toBdz 返回）
        self.acct_org_id: str | None = None
        self.sys_org: dict = {}                # 账套 sysOrg：accountingStandards/enabledYear/...

    # ---------- 底层请求 ----------

    def _post(self, path: str, body: Any = None, token: str | None = None,
              ignore_result: bool = False) -> Any:
        headers = {"token": token} if token is not None else None
        data: dict = {}
        for attempt in range(4):
            try:
                r = self.s.post(BASE + path, data=json.dumps(body or {}), headers=headers,
                                timeout=self.timeout, verify=self.verify_tls)
            except requests.RequestException as e:
                raise BridgeError(f"金财接口请求失败（{path}）：{e}", "NETWORK")
            try:
                data = r.json()
            except ValueError:
                raise BridgeError(f"金财接口返回非 JSON（{path}，HTTP {r.status_code}）", str(r.status_code),
                                  r.text[:200])
            error = data.get("error") or {}
            if data.get("result") is False and str(error.get("code")) == RATE_LIMIT_CODE:
                if attempt < 3:            # 撞频率限制：退避后重试，别把整账导入打挂
                    time.sleep(5 * (attempt + 1))
                    continue
            break
        if data.get("result") is False:
            error = data.get("error") or {}
            message = error.get("message") or "金财接口调用失败"
            code = str(error.get("code") or r.status_code)
            # 未登录 / 会话过期统一走 401 语义，让上层提示重新登录
            if code in ("401", "403", "505000", "70001") or "登录" in message:
                raise SessionError(f"金财{message}", code, data)
            raise BridgeError(f"金财{message}", code, data)
        if ignore_result:
            return data
        return data.get("value")

    # ---------- 登录 ----------

    def slide_captcha(self) -> dict:
        """取滑块拼图（底图 + 拼图块），并本地求解 slideBlockX。"""
        value = self._post(API + "/edf/slideCaptcha/get",
                           {"canvasWidth": 264, "canvasHeight": 127.875}) or {}
        canvas = _strip_data_uri(value.get("canvasBase64") or "")
        block = _strip_data_uri(value.get("blockBase64") or "")
        if not canvas or not block:
            raise BridgeError("金财滑块验证码获取失败（返回为空）")
        try:
            block_x = solve_block_x(canvas, block, value.get("blockY"))
        except ValueError as e:
            raise BridgeError(f"金财滑块验证码解析失败：{e}", "CAPTCHA_SOLVE")
        return {"nonce": value.get("nonceStr"), "blockX": block_x}

    def login(self, account: str, password: str) -> dict:
        """账号密码 + 滑块验证码登录（解码失败/位置不对时重试一次）。"""
        last_error: Exception | None = None
        for _ in range(2):
            slide = self.slide_captcha()
            body = {
                "isReturnValue": True,
                "account": "",
                "password": hashlib.md5((password + PASSWORD_SALT).encode("utf-8")).hexdigest(),
                "mobile": account,
                "captcha": "",
                "remember": True,
                "clearText": base64.b64encode(password.encode("utf-8")).decode("ascii"),
                "version": CLIENT_VERSION,
                "requestUrl": HOST_HEADER,
                "loginType": "0",
                "channel": "pc",
                "slideNonceStr": slide["nonce"],
                "slideBlockX": slide["blockX"],
            }
            try:
                data = self._post(API + "/edf/user/login", body, ignore_result=True)
            except BridgeError as e:
                if _is_credential_error(e):
                    raise          # 账号/密码错重试没有意义，还会加速风控
                last_error = e
                continue
            token = data.get("token")
            if not token:
                last_error = BridgeError("金财登录未返回 token", "NO_TOKEN", data)
                continue
            self.token = token
            self.user = data.get("value") or {}
            self.account = account
            self._enter_org()
            return self.user
        raise last_error or BridgeError("金财登录失败")

    def _enter_org(self) -> None:
        """进入登录账号所属的代账机构（客户列表按机构上下文查询）。"""
        org_id = ((self.user.get("token") or {}).get("orgId")
                  or (self.user.get("sysOrg") or {}).get("id"))
        if org_id:
            self._post(API + "/edf/org/updateCurrentOrgDto",
                       {"orgId": org_id, "internalCall": True, "isReturnValue": True},
                       token=self.token, ignore_result=True)

    def _check_token(self, token: str | None) -> str:
        if not token:
            raise SessionError("金财会话已失效，请重新登录", "NO_TOKEN")
        return token

    # ---------- 客户（账套） ----------

    # 客户列表的过滤体是服务端强校验的（缺字段直接 NPE），按前端实测结构原样带上；
    # type=self 只返回「分配给我的」客户，迁移要的是全机构客户，用 all。
    _CUSTOMER_FILTER = {
        "departments": [], "type": "all", "serviceCode": "1", "vatTaxpayer": "",
        "infoStatelist": [], "sfdm": "", "csdm": "", "qxdm": "", "name": "", "khsx": "002",
        "gsmmjyjgList": [], "gsdlfsList": [], "wbmmjylist": [], "starDate": "", "endDate": "",
        "opcontractServiceStatusList": [], "arrearageStatusList": [], "helpCode": "", "roleId": "",
        "userIds": [], "createrIds": [], "sjhm": "", "dlfs": "", "dwdlfs": "", "tags": [],
        "nsrxydj": "", "includeDefaultSjhm": True, "kyrqStart": "", "kyrqEnd": "",
    }

    def customers(self, page_size: int = 200) -> list[dict]:
        """代账机构下全部客户（每户是一个独立账套）。"""
        rows: list[dict] = []
        page = 1
        while True:
            body = {
                "entity": dict(self._CUSTOMER_FILTER),
                "page": {"currentPage": page, "pageSize": page_size},
                "orders": [],
            }
            value = self._post(API + "/yygl/khzl/getPtkhxxList", body, token=self._check_token(self.token)) or {}
            batch = value.get("list") or []
            rows.extend(batch)
            total = value.get("total")
            try:
                total = int(total) if total is not None else None
            except (TypeError, ValueError):
                total = None
            if not batch or len(batch) < page_size or (total is not None and len(rows) >= total):
                break
            page += 1
        return rows

    def enter_account(self, org_id: str) -> dict:
        """切换/进入客户账套：返回该账套 token 与 sysOrg，并记为当前账套。"""
        data = self._post(API + "/dzgl/toBdz", {"orgId": org_id}, token=self._check_token(self.token),
                          ignore_result=True)
        token = data.get("token")
        value = data.get("value") or {}
        sys_org = value.get("sysOrg") or {}
        if not token or not sys_org:
            raise BridgeError("金财进入账套失败（未返回账套 token）", "NO_ACCT_TOKEN", data)
        self.acct_token = token
        self.acct_org_id = str(org_id)
        self.sys_org = sys_org
        return {"token": token, "sysOrg": sys_org, "value": value}

    # ---------- 账套内数据 ----------

    def period_date(self) -> dict:
        """{"DisplayDate": "2026-11", "EnableDate": "2019-01"}"""
        return self._post(API + "/cw/zb/common/queryDate", {}, token=self._acct()) or {}

    def enums(self, ids: list[str]) -> dict:
        return self._post(API + "/edf/enumDetail/batchQuery", {"enumIdList": ids},
                          token=self._acct()) or {}

    def subjects(self) -> dict:
        """账套科目全量：{glAccounts: [...], gradeSetting: {gradeStr: "4-3-2-2-2"}}"""
        return self._post(API + "/gl/account/query", {}, token=self._acct()) or {}

    def balances(self, year: int) -> list[dict]:
        """期初余额（年初口径：beginAmount/yearBeginAmount 与本年累计 amountDr/amountCr）。"""
        return self._post(API + "/cw/kmqc/query", {"year": int(year)}, token=self._acct()) or []

    def vouchers(self, start: str, end: str, page: int = 1, page_size: int = VOUCHER_PAGE_SIZE) -> dict:
        """凭证分页；start/end 为 YYYY-MM。"""
        sy, sm = _split_period(start)
        ey, em = _split_period(end)
        body = {
            "startYear": sy, "startPeriod": sm,
            "endYear": ey, "endPeriod": em,
            "page": {"currentPage": page, "pageSize": page_size},
        }
        return self._post(API + "/cw/pzgl/query", body, token=self._acct()) or {}

    def voucher(self, doc_id: Any) -> dict:
        """单张凭证全量（含分录科目编码、数量/外币/辅助核算维度）。

        金财按用户限流（505057），这里内置 DETAIL_INTERVAL 节流，调用方按订单张循环即可。
        """
        time.sleep(DETAIL_INTERVAL)
        return self._post(API + "/cw/pz/findById", {"docId": doc_id}, token=self._acct()) or {}

    def all_vouchers(self, start: str, end: str, page_size: int = VOUCHER_PAGE_SIZE) -> list[dict]:
        """翻页拉取区间内全量凭证（分页留在 client，adapter/mapper 不各自实现）。"""
        docs: list[dict] = []
        page = 1
        while True:
            data = self.vouchers(start, end, page=page, page_size=page_size)
            batch = data.get("docList") or []
            docs.extend(batch)
            info = data.get("page") or {}
            if not batch or page >= int(info.get("totalPage") or 1):
                return docs
            page += 1

    def _acct(self) -> str:
        return self._check_token(self.acct_token)

    # ---------- 会话落盘 ----------

    def save_session(self, path: str) -> None:
        data = {
            "account": self.account,
            "token": self.token,
            "user": self.user,
            "acctToken": self.acct_token,
            "acctOrgId": self.acct_org_id,
            "sysOrg": self.sys_org,
        }
        directory = os.path.dirname(os.path.expanduser(path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def load_session(self, path: str) -> bool:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return False
        self.account = data.get("account")
        self.token = data.get("token")
        self.user = data.get("user") or {}
        self.acct_token = data.get("acctToken")
        self.acct_org_id = data.get("acctOrgId")
        self.sys_org = data.get("sysOrg") or {}
        return bool(self.token)

    def logout(self) -> None:
        try:
            self._post(API + "/edf/user/loginOut", {}, token=self.token, ignore_result=True)
        except BridgeError:
            pass
        self.token = None
        self.acct_token = None


def _is_credential_error(error: BridgeError) -> bool:
    """登录失败是否属于账号/密码错误（这类不重试）。"""
    message = str(error)
    return any(word in message for word in ("密码", "账号不存在", "用户不存在", "冻结", "锁定"))


def _strip_data_uri(text: str) -> bytes:
    """data:image/png;base64,xxx -> bytes。"""
    if not text:
        return b""
    if "," in text and text.lstrip().startswith("data:"):
        text = text.split(",", 1)[1]
    try:
        return base64.b64decode(text)
    except (ValueError, TypeError):
        return b""


def _split_period(period: str) -> tuple[int, int]:
    text = str(period or "").strip()
    if len(text) < 7 or text[4] != "-":
        raise BridgeError(f"期间格式应为 YYYY-MM：{period}")
    return int(text[:4]), int(text[5:7])
