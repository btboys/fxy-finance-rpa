"""柠檬云（ningmengyun.com）平台适配器。

session 模式：OAuth2 密码模式登录 -> 账套列表 -> 切换账套本地拉取 -> 清洗为标准导入载荷。
会话为 access_token（约 24h）+ refresh_token 自动续期，落盘 nmy-token.json（权限 600）。
"""

from __future__ import annotations

import datetime
import os
import re
import time

from ...core.credentials import STORE as CRED_STORE
from ...core.errors import BridgeError, SessionError
from ...core.model import ImportPayload
from ..base import LoginField, PlatformAdapter, PlatformMeta
from .client import NmyClient
from .mapper import clean_balances, clean_subjects, clean_vouchers, load_all_vouchers, map_standard

DEFAULT_TOKEN_FILE = os.path.expanduser("~/.fxy-bridge/nmy-token.json")


class NmyAdapter(PlatformAdapter):
    meta = PlatformMeta(
        id="nmy",
        name="柠檬云",
        color="#5BB85C",
        sub="账号授权 · 批量直连导入",
        login_fields=(
            LoginField("account", "柠檬云账号"),
            LoginField("password", "密码", "password"),
        ),
    )

    def __init__(self) -> None:
        self.client = NmyClient()
        self._remember_enabled = True   # 用户勾选「记住账号密码」时为 True（默认记住）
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
        self._remember_enabled = credentials.get("remember", True) is not False
        self.client.login(account, password)
        self._remember(account, password)
        self._build_me()
        self._save_token()
        return self._me

    def _remember(self, account: str, password: str) -> None:
        """记住账号密码（加密存储），仅当用户勾选 remember 时。"""
        if self._remember_enabled:
            CRED_STORE.save(self.meta.id, {"account": account, "password": password})
        else:
            CRED_STORE.delete(self.meta.id)

    def restore(self) -> dict | None:
        # 1) 优先复用 token
        if self.client.load_token(self._token_file()):
            try:
                if time.time() < self.client.expires_at or self.client.refresh():
                    self._build_me()
                    self._save_token()
                    return self._me
            except SessionError:
                pass   # token 被顶掉/失效 → 落到密码重登
            except Exception:  # noqa: BLE001
                return None
        # 2) token 不可用则用记忆的账号密码自动重登（柠檬云单会话被顶掉后可直接恢复）
        saved = CRED_STORE.load(self.meta.id)
        if not saved or not saved.get("account"):
            return None
        try:
            self.client.login(saved["account"], saved.get("password") or "")
            self._build_me()
            self._save_token()
            return self._me
        except Exception:  # noqa: BLE001 - 密码失效/网络失败均视为未登录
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
        """切换账套后本地拉取科目/期间/全量凭证/期初。

        凭证查询范围：启用期间 → 当前月份+3（期间列表可能滞后于凭证，按 pid 推算覆盖未结账期间）。
        """
        self.client.switch_account(acct_id)
        info = self.client.account_info()
        periods = self.client.periods()
        if not periods:
            raise BridgeError("柠檬云账套期间为空，无法导入")
        subjects = self.client.subjects()
        today = datetime.date.today()
        end_total = today.year * 12 + (today.month - 1) + 3
        end_year, end_month0 = divmod(end_total, 12)
        first = periods[0]
        months = (end_year * 12 + end_month0) - (first["year"] * 12 + first["sn"] - 1)
        end_pid = max(first["pid"] + months, periods[-1]["pid"])
        vouchers = load_all_vouchers(self.client, first["pid"], end_pid)
        balances = self.client.initial_balances()
        # 辅助核算档案：科目 aatypeNames 涉及的类别全量拉取，aacode(aaeId) -> 编码/名称/类别
        categories: dict[str, list] = {}
        for s in subjects:
            names = [n.strip() for n in re.split(r"[,，、;；/]", str(s.get("aatypeNames") or "")) if n.strip()]
            if names:
                categories[str(s.get("asubCode"))] = names
        aux_by_id: dict[str, dict] = {}
        for cat in dict.fromkeys(c for names in categories.values() for c in names):
            try:
                for item in self.client.aux_items(cat):
                    aux_by_id[str(item.get("aaeId"))] = {
                        "code": str(item.get("aaNum") or ""),
                        "name": str(item.get("aaName") or ""),
                        "category": cat,
                    }
            except Exception:  # noqa: BLE001 - 档案拉取失败降级为后缀段重建
                pass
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
            "aux_by_id": aux_by_id,
            "subject_categories": categories,
            "start_date": str(info.get("asStartDate") or "")[:10] or None,
            "account_standard": standard,
            "sub_standard": info.get("subAccountingStandard"),
        }

    def build_payload(self, ledger: dict, opts: dict) -> ImportPayload:
        subjects = clean_subjects(ledger.get("subjects") or [])
        vouchers = clean_vouchers(
            ledger.get("vouchers") or [],
            aux_by_id=ledger.get("aux_by_id"),
            subject_categories=ledger.get("subject_categories"),
        )
        if not subjects:
            raise BridgeError("柠檬云账套科目数据为空，无法导入")
        if not vouchers:
            raise BridgeError("该账套没有任何凭证，无需导入（可在纷析云直接新建空账套）", "EMPTY_VOUCHERS")
        detected = map_standard(ledger.get("account_standard"), ledger.get("sub_standard"))
        standard = detected if (opts.get("standardAuto") and detected) else (opts.get("accountStandard") or "SMALL_BUSINESS")
        return ImportPayload(
            company_name=opts["companyName"],
            subjects=subjects,
            vouchers=vouchers,
            balances=clean_balances(ledger.get("balances") or []),
            vat_type=opts.get("vatType") or "SMALL_SCALE",
            account_standard=standard,
            enable_date=ledger.get("start_date"),
        )