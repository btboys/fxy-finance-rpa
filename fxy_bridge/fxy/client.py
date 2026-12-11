"""纷析云（目标系统）客户端：账号授权 + 清洗后数据 push。

授权登录兼容两种部署：后端直连（/login）与前端 nginx 代理（/api/login，SPA 根路径返回 HTML）。
凭据不落盘；授权 token 落盘（权限 600）以便重启后免登录，失效时自动清除。
"""

from __future__ import annotations

import json
import os

import requests

from ..core.credentials import STORE as CRED_STORE
from ..core.errors import BridgeError
from ..core.http import session as http_session
from ..core.model import ImportPayload

DEFAULT_SESSION_FILE = os.path.expanduser("~/.fxy-bridge/fxy-session.json")

# 登录设备标识：服务端按 device 做同端互斥（登录时注销同 device 的旧会话），网页端固定为 pc，
# 客户端必须用独立 device，否则一次授权就会把用户在网页端的登录挤掉。
LOGIN_DEVICE = "rpa"


def _new_session(base: str = ""):
    """纷析云会话：浏览器 UA（南墙 WAF 会 403 掉 python-requests 默认 UA）+ 站点 Referer。"""
    return http_session(referer=(base.rstrip("/") + "/") if base else None)


def _blocked(resp) -> bool:
    """网关/WAF 拦截页（HTML 403），不是业务错误。"""
    ctype = (resp.headers.get("Content-Type") or "").lower() if resp is not None else ""
    return resp is not None and resp.status_code == 403 and "text/html" in ctype


def _failure_message(data: dict, status_code: int) -> str:
    """业务失败提示：服务端把明细校验结果放在 data（如期初校验的违规科目清单），一并展示。

    期初校验（errcode 5002）的 msg 只有「以下损益类科目期初数据不符合要求」，
    不带科目就没有可操作性，这里把明细拼进来让用户知道该改哪个科目。
    """
    message = str(data.get("msg") or f"纷析云接口错误 ({status_code})")
    detail = data.get("data")
    if isinstance(detail, list):
        items = [str(it).strip() for it in detail if str(it).strip()]
        if items:
            shown = "；".join(items[:5])
            more = f"；…等 {len(items)} 项" if len(items) > 5 else ""
            message = f"{message}：{shown}{more}"
    return message


class FxyClient:
    def __init__(self, base: str, api: str, token: str, user: str):
        self.base = base
        self.api = api
        self.token = token
        self.user = user
        self.http = _new_session(base)

    # ---------- 会话持久化（只存 token，不存密码） ----------

    @staticmethod
    def _session_file() -> str:
        return os.environ.get("FXY_SESSION_FILE") or DEFAULT_SESSION_FILE

    def save_session(self) -> None:
        path = self._session_file()
        try:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"base": self.base, "api": self.api, "token": self.token, "user": self.user},
                          f, ensure_ascii=False, indent=2)
            os.chmod(path, 0o600)
        except OSError:
            pass

    @classmethod
    def restore_session(cls) -> "FxyClient | None":
        """重启后恢复授权；token 失效（接口 401）时删除落盘文件并返回 None。"""
        path = cls._session_file()
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            return None
        if not d.get("token") or not d.get("api"):
            return None
        client = cls(d["base"], d["api"], d["token"], d.get("user") or "")
        try:
            client.account_sets(page_size=1)   # 轻量校验 token 是否仍有效
            return client
        except BridgeError:
            cls.clear_session()   # token 失效，落到密码重登
        # token 失效：用加密存储的账号密码自动重新授权
        saved = CRED_STORE.load("fxy")
        if not saved or not saved.get("mobile"):
            return None
        try:
            return cls.login(saved["base"], saved["mobile"], saved.get("password") or "", remember=True)
        except BridgeError:
            return None

    @staticmethod
    def clear_session() -> None:
        try:
            os.remove(FxyClient._session_file())
        except OSError:
            pass

    @classmethod
    def login(cls, base: str, mobile: str, password: str, remember: bool = True) -> "FxyClient":
        """账号授权。错误码约定：UNAUTHORIZED=账号密码错误，CONFLICT=需先改默认密码。"""
        body = None
        api_base = base
        resp = None
        last = None
        try:
            s = _new_session(base)
            for prefix in ("", "/api"):
                try:
                    resp = s.post(
                        base + prefix + "/login",
                        data={"mobile": mobile, "password": password, "device": LOGIN_DEVICE},
                        timeout=(10, 30),
                    )
                    body = resp.json()
                    api_base = base + prefix
                    break
                except ValueError:
                    last = resp
                    continue
        except requests.RequestException as e:
            raise BridgeError(f"连接纷析云失败：{e}")
        if body is None:
            if _blocked(last):
                raise BridgeError("纷析云网关拦截了登录请求（返回拦截页），请确认客户端为最新版本", "BLOCKED")
            raise BridgeError("服务器返回非 JSON，请检查服务器地址是否正确")
        if not body.get("success"):
            raise BridgeError(body.get("msg") or "账号或密码错误", "UNAUTHORIZED")
        user = body.get("data") or {}
        if user.get("forceChangePassword"):
            raise BridgeError("该账号需先在网页端修改默认密码后再授权", "CONFLICT")
        token = resp.headers.get("Token-Value")
        if not token:
            raise BridgeError("纷析云登录未返回授权令牌")
        client = cls(base, api_base, token, user.get("realName") or mobile)
        client.save_session()   # token 落盘，重启后免重新授权
        # 记住账号密码（加密存储），token 过期时可自动重新授权
        if remember:
            CRED_STORE.save("fxy", {"base": base, "mobile": mobile, "password": password})
        else:
            CRED_STORE.delete("fxy")
        return client

    def push(self, payload: ImportPayload) -> dict:
        """push 清洗后的标准数据，服务端建账导入（/sync/jdy/push）。"""
        resp = self.http.post(
            self.api + "/sync/jdy/push",
            json=payload.to_push_body(),
            headers={"v5token": self.token},
            timeout=(10, 1800),
        )
        try:
            data = resp.json()
        except ValueError:
            if _blocked(resp):
                raise BridgeError("纷析云网关拦截了导入请求（返回拦截页），请确认客户端为最新版本", "BLOCKED")
            raise BridgeError(f"纷析云服务端返回非 JSON ({resp.status_code})，请检查服务器地址")
        if not data.get("success"):
            raise BridgeError(_failure_message(data, resp.status_code), str(data.get("code")))
        return data.get("data")

    def account_sets(self, page_size: int = 500) -> list[dict]:
        """纷析云已有账套列表（含 companyName / enableDate / imported / syncType），供导入前比对。

        分页拉全量；单次失败不阻断导入流程，调用方按空列表降级。
        """
        out: list[dict] = []
        page = 1
        while True:
            try:
                resp = self.http.get(
                    self.api + "/account-sets",
                    params={"page": page, "size": page_size, "showStop": "true"},
                    headers={"v5token": self.token},
                    timeout=(10, 60),
                )
                body = resp.json()
            except (requests.RequestException, ValueError) as e:
                raise BridgeError(f"读取纷析云账套列表失败：{e}")
            if not body.get("success"):
                raise BridgeError(body.get("msg") or "读取纷析云账套列表失败", str(body.get("code")))
            data = body.get("data") or {}
            rows = data.get("results") or []
            out.extend(rows)
            total_page = int(data.get("totalPage") or 1)
            if page >= total_page or not rows:
                return out
            page += 1