"""纷析云（目标系统）客户端：账号授权 + 清洗后数据 push。

授权登录兼容两种部署：后端直连（/login）与前端 nginx 代理（/api/login，SPA 根路径返回 HTML）。
凭据不落盘，授权态（v5token）仅存于本地内存会话。
"""

from __future__ import annotations

import requests

from ..core.errors import BridgeError
from ..core.model import ImportPayload


class FxyClient:
    def __init__(self, base: str, api: str, token: str, user: str):
        self.base = base
        self.api = api
        self.token = token
        self.user = user

    @classmethod
    def login(cls, base: str, mobile: str, password: str) -> "FxyClient":
        """账号授权。错误码约定：UNAUTHORIZED=账号密码错误，CONFLICT=需先改默认密码。"""
        body = None
        api_base = base
        resp = None
        try:
            for prefix in ("", "/api"):
                try:
                    resp = requests.post(
                        base + prefix + "/login",
                        data={"mobile": mobile, "password": password, "device": "pc"},
                        timeout=(10, 30),
                    )
                    body = resp.json()
                    api_base = base + prefix
                    break
                except ValueError:
                    continue
        except requests.RequestException as e:
            raise BridgeError(f"连接纷析云失败：{e}")
        if body is None:
            raise BridgeError("服务器返回非 JSON，请检查服务器地址是否正确")
        if not body.get("success"):
            raise BridgeError(body.get("msg") or "账号或密码错误", "UNAUTHORIZED")
        user = body.get("data") or {}
        if user.get("forceChangePassword"):
            raise BridgeError("该账号需先在网页端修改默认密码后再授权", "CONFLICT")
        token = resp.headers.get("Token-Value")
        if not token:
            raise BridgeError("纷析云登录未返回授权令牌")
        return cls(base, api_base, token, user.get("realName") or mobile)

    def push(self, payload: ImportPayload) -> dict:
        """push 清洗后的标准数据，服务端建账导入（/sync/jdy/push）。"""
        resp = requests.request(
            "POST",
            self.api + "/sync/jdy/push",
            json=payload.to_push_body(),
            headers={"v5token": self.token},
            timeout=(10, 1800),
        )
        try:
            data = resp.json()
        except ValueError:
            raise BridgeError(f"纷析云服务端返回非 JSON ({resp.status_code})，请检查服务器地址")
        if not data.get("success"):
            raise BridgeError(data.get("msg") or f"纷析云接口错误 ({resp.status_code})", str(data.get("code")))
        return data.get("data")

    def account_sets(self, page_size: int = 500) -> list[dict]:
        """纷析云已有账套列表（含 companyName / enableDate / imported / syncType），供导入前比对。

        分页拉全量；单次失败不阻断导入流程，调用方按空列表降级。
        """
        out: list[dict] = []
        page = 1
        while True:
            try:
                resp = requests.get(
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