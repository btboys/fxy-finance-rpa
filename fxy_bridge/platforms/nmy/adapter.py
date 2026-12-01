"""柠檬云（ningmengyun.com）平台适配器。

session 模式：OAuth2 密码模式登录 -> 账套列表 -> 切换账套本地拉取 -> 清洗为标准导入载荷。
会话为 access_token（约 24h）+ refresh_token 自动续期，落盘 nmy-token.json（权限 600）。
"""

from __future__ import annotations

import os
import time

from ...core.errors import BridgeError
from ...core.model import ImportPayload
from ..base import LoginField, PlatformAdapter, PlatformMeta
from .client import NmyClient
from .mapper import clean_balances, clean_subjects, clean_vouchers, load_all_vouchers, map_standard

DEFAULT_TOKEN_FILE = os.path.expanduser("~/.fxy-bridge/nmy-token.json")


class NmyAdapter(PlatformAdapter):
    meta = PlatformMeta(
        id="nmy",
        name="柠檬云",
        mode="session",
        available=True,
        color="#5BB85C",
        sub="账号授权 · 批量直连导入",
        login_fields=(
            LoginField("account", "柠檬云账号"),
            LoginField("password", "密码", "password"),
        ),
    )

    def __init__(self) -> None:
        self.client = NmyClient()
        self._me: dict | None = None
        self._account_list: list[dict] = []

    # ---------- 会话 ----------

    def _token_file(self) -> str:
        if os.environ.get("NMY_TOKEN_FILE"):
            return os.environ["NMY_TOKEN_FILE"]
        jar = os.environ.get("FXY_COOKIE_JAR") or os.environ.get("JDY_COOKIE_JAR")
        if jar:
            return os.path.join(os.path.dirname(os.path.expanduser(jar)), "nmy-token.json")
        return DEFAULT_TOKEN_FILE

    def _save_token(self) -> None:
        try:
            self.client.save_token(self._token_file())
        except OSError:
            pass

    def _build_me(self) -> dict:
        user = self.client.user_info()
        top = self.client.top_info()
        self._account_list = top.get("accountList") or []
        name = user.get("userName") or user.get("nickName") or self.client.account or "柠檬云用户"
        corp = {"corpName": name, "userName": name, "loginAccount": user.get("mobile") or self.client.account}
        services = {
            "count": len(self._account_list),
            "items": [{"name": a.get("asname")} for a in self._account_list],
        }
        self._me = {"corp": corp, "services": services}
        return self._me

    def login(self, credentials: dict) -> dict:
        account = (credentials.get("account") or "").strip()
        password = credentials.get("password") or ""
        self.client.login(account, password)
        self._build_me()
        self._save_token()
        return self._me

    def restore(self) -> dict | None:
        if not self.client.load_token(self._token_file()):
            return None
        try:
            if time.time() >= self.client.expires_at and not self.client.refresh():
                return None
            self._build_me()
            self._save_token()
            return self._me
        except Exception:  # noqa: BLE001 - 无会话/网络失败都视为未登录
            return None

    def me(self) -> dict:
        if self._me is None:
            return self._build_me()
        return self._me

    # ---------- 账套与导入 ----------

    def list_accounts(self) -> dict:
        top = self.client.top_info()
        self._account_list = top.get("accountList") or []
        items = []
        for row in self._account_list:
            year, month = row.get("asStartYear"), row.get("asStartMonth")
            items.append(
                {
                    "acctId": row.get("asid"),
                    "number": str(row.get("asid") or ""),
                    "name": row.get("asname"),
                    "year": year,
                    "period": f"{year}{int(month):02d}" if year and month else None,
                    "currentPeriod": None,  # 列表接口不含当前期间，进入账套后可得
                    "standard": map_standard(row.get("accountStandard"), 0),
                    "locked": bool(row.get("locked")),
                }
            )
        return {"total": len(items), "items": items}

    def fetch_ledger(self, acct_id: str) -> dict:
        """切换账套后本地拉取科目/期间/全量凭证。"""
        self.client.switch_account(acct_id)
        info = self.client.account_info()
        periods = self.client.periods()
        if not periods:
            raise BridgeError("柠檬云账套期间为空，无法导入")
        subjects = self.client.subjects()
        vouchers = load_all_vouchers(self.client, periods[0]["pid"], periods[-1]["pid"])
        balances = self.client.initial_balances()
        standard = info.get("accountStandard") or info.get("accountingStandard")
        if standard is None:
            entry = next((a for a in self._account_list if str(a.get("asid")) == str(acct_id)), None)
            standard = (entry or {}).get("accountStandard")
        return {
            "info": info,
            "periods": periods,
            "subjects": subjects,
            "vouchers": vouchers,
            "balances": balances,
            "account_standard": standard,
            "sub_standard": info.get("subAccountingStandard"),
        }

    def build_payload(self, ledger: dict, opts: dict) -> ImportPayload:
        subjects = clean_subjects(ledger.get("subjects") or [])
        vouchers = clean_vouchers(ledger.get("vouchers") or [])
        if not subjects:
            raise BridgeError("柠檬云账套科目数据为空，无法导入")
        if not vouchers:
            raise BridgeError("柠檬云账套凭证数据为空，无法导入")
        detected = map_standard(ledger.get("account_standard"), ledger.get("sub_standard"))
        standard = detected if (opts.get("standardAuto") and detected) else (opts.get("accountStandard") or "SMALL_BUSINESS")
        return ImportPayload(
            company_name=opts["companyName"],
            subjects=subjects,
            vouchers=vouchers,
            balances=clean_balances(ledger.get("balances") or []),
            vat_type=opts.get("vatType") or "SMALL_SCALE",
            account_standard=standard,
        )