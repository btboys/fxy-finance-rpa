"""金蝶精斗云（jdy.com）平台适配器。

session 模式：HTTP 复刻登录 -> 账套列表 -> 本地拉取原始数据 -> 清洗为标准导入载荷。
"""

from __future__ import annotations

import datetime
import os
from typing import Any

from ...core.credentials import STORE as CRED_STORE
from ...core.errors import BridgeError, SessionError
from ...core.model import ImportPayload
from ...core.standard import detect_standard
from ..base import LoginField, PlatformAdapter, PlatformMeta
from .client import JdyClient
from .mapper import clean_balances, clean_subjects, clean_vouchers, load_all_vouchers


def _rows(data: Any) -> list:
    """接口 data 兼容 {rows:[...]} 与裸数组两种形态。"""
    if isinstance(data, dict):
        return data.get("rows") or []
    if isinstance(data, list):
        return data
    return []


def _ym(year: Any, month: Any) -> str | None:
    """年 + 月份序号 -> YYYYMM；缺失时退回 None。"""
    try:
        y = int(str(year))
        m = int(str(month))
    except (TypeError, ValueError):
        return None
    if not (1900 < y < 2200 and 1 <= m <= 12):
        return None
    return f"{y}{m:02d}"


def _count(value: Any) -> int:
    if isinstance(value, list):
        return len(value)
    total = 0
    for sub in value.values():
        total += len(sub.get("rows") or []) if isinstance(sub, dict) else len(sub)
    return total


def _corp_payload(client: JdyClient) -> dict:
    corp = client.corp_current() or {}
    info = corp.get("corpInfo") or {}
    return {
        "corpId": info.get("corpId"),
        "corpName": info.get("corpName"),
        "userName": info.get("userName"),
        "corpCertState": info.get("corpCertState"),
        "loginAccount": corp.get("loginAccount"),
    }


def _services_payload(client: JdyClient) -> dict:
    owned = client.services(page_size=50) or {}
    items = []
    for item in owned.get("itemList") or []:
        items.append(
            {
                "name": item.get("serviceName") or item.get("name"),
                "type": item.get("serviceType"),
                "status": item.get("serviceStatus"),
            }
        )
    return {"count": owned.get("count", len(items)), "items": items}


class JdyAdapter(PlatformAdapter):
    meta = PlatformMeta(
        id="jdy",
        name="金蝶精斗云",
        color="#3D7EFF",
        sub="账号授权 · 批量直连导入",
        login_fields=(
            LoginField("account", "精斗云账号"),
            LoginField("password", "密码", "password"),
        ),
    )

    def __init__(self) -> None:
        self.client = JdyClient()
        self._remember_enabled = True   # 用户勾选「记住账号密码」时为 True（默认记住）
        self._services: dict | None = None
        self._account: str | None = None

    # ---------- 会话 ----------

    def _cookie_jar(self) -> str | None:
        return os.environ.get("FXY_COOKIE_JAR") or os.environ.get("JDY_COOKIE_JAR")

    def _load_session_fixtures(self) -> None:
        """调试/运维夹具：落盘 cookie 与浏览器 VIP Cookie 头。"""
        if os.environ.get("JDY_COOKIE_FILE"):
            self.client.load_cookies(os.environ["JDY_COOKIE_FILE"])
        elif self._cookie_jar():
            self.client.load_cookies(self._cookie_jar())
        vip_cookie = os.environ.get("JDY_VIP_COOKIE")
        if vip_cookie:
            self.client.import_vip_cookie(vip_cookie)

    def _save_cookies(self) -> None:
        jar = self._cookie_jar()
        if jar:
            try:
                self.client.save_cookies(jar)
            except OSError:
                pass

    def login(self, credentials: dict) -> dict:
        account = (credentials.get("account") or "").strip()
        password = credentials.get("password") or ""
        self._remember_enabled = credentials.get("remember", True) is not False
        self.client.login(account, password)
        self._account = account
        if self._remember_enabled:
            CRED_STORE.save(self.meta.id, {"account": account, "password": password})
        else:
            CRED_STORE.delete(self.meta.id)
        self._services = _services_payload(self.client)
        self._save_cookies()
        return {"corp": _corp_payload(self.client), "services": self._services}

    def restore(self) -> dict | None:
        # 1) 先试落盘 cookie
        self._load_session_fixtures()
        try:
            corp = self.client.corp_current()
            info = (corp or {}).get("corpInfo") or {}
            self._account = info.get("userName")
            self._services = _services_payload(self.client)
            return self.me()
        except Exception:  # noqa: BLE001 - cookie 失效则走密码重登
            pass
        # 2) 用加密存储的账号密码自动重登
        saved = CRED_STORE.load(self.meta.id)
        if not saved or not saved.get("account"):
            return None
        try:
            return self.login(dict(saved, remember=True))
        except Exception:  # noqa: BLE001 - 密码失效/网络失败均视为未登录
            return None

    def me(self) -> dict:
        return {"corp": _corp_payload(self.client), "services": self._services}

    # ---------- 账套与导入 ----------

    def _accounts_data(self) -> dict:
        try:
            return self.client.vip_accounts()
        except SessionError:
            return self.client.enter_cloud_accounting()

    def list_accounts(self) -> dict:
        data = self._accounts_data()
        items = []
        for row in data.get("items") or []:
            items.append(
                {
                    "acctId": row.get("acctId") or row.get("dbid"),
                    "number": row.get("number"),
                    "name": row.get("name"),
                    "year": row.get("currentYear"),
                    "period": row.get("currentPeriod"),
                    # 精斗云 currentYear=年、currentPeriod=月份序号，拼成 202412 便于展示
                    "currentPeriod": _ym(row.get("currentYear"), row.get("currentPeriod")),
                    "modifyName": row.get("modifyName"),
                    "modifyTime": row.get("modifyTime"),
                    "standard": detect_standard([], [], row),
                }
            )
        return {"total": data.get("records", len(items)), "items": items}

    def fetch_ledger(self, acct_id: str) -> dict:
        """拉取与清洗前置数据全部在客户端本地执行，服务端只接收清洗后数据。

        凭证查询范围：账套启用期间（PERIOD）→ 当前月份+3（覆盖未结账的未来期间凭证）。
        """
        self.client.open_account(str(acct_id))
        info = self.client.account_info()
        today = datetime.date.today()
        end_total = today.year * 12 + (today.month - 1) + 3
        end_year, end_month0 = divmod(end_total, 12)
        to_period = f"{end_year}{end_month0 + 1:02d}"
        from_period = str(info.get("PERIOD") or "").strip() or "200001"
        init = getattr(self.client, "init_data", None)
        return {
            "info": info,
            "init": init if isinstance(init, dict) else {},
            "to_period": to_period,
            "accounts": _rows(self.client.fi("GET", "/bs/v1/account/list", params={"expand": "true"})),
            "aux_classes": _rows(self.client.fi("GET", "/gl/v1/itemClass")),
            "acct_classes": _rows(self.client.fi("GET", "/bs/v1/account-class")),
            "vouchers": load_all_vouchers(self.client, to_period, from_period=from_period),
            "balances": self.client.finance_balances(),
            "start_period": str(info.get("PERIOD") or "") or None,
        }

    def build_payload(self, ledger: dict, opts: dict) -> ImportPayload:
        accounts = ledger.get("accounts") or []
        voucher_rows = ledger.get("vouchers") or []
        if not accounts:
            raise BridgeError("精斗云账套科目数据为空，无法导入")
        if not voucher_rows:
            raise BridgeError("该账套没有任何凭证，无需导入（可在纷析云直接新建空账套）", "EMPTY_VOUCHERS")
        class_name_by_id = {str(c.get("id")): str(c.get("name") or "") for c in ledger.get("aux_classes") or []}
        subjects = clean_subjects(accounts, class_name_by_id)
        vouchers = clean_vouchers(voucher_rows)
        # 会计准则匹配账套实际准则：类别名/编码/初始化参数识别，用户手动改过的行优先
        detected = detect_standard(
            ledger.get("acct_classes") or [],
            [s["code"] for s in subjects],
            {**(ledger.get("info") or {}), **(ledger.get("init") or {})},
        )
        standard = detected if (opts.get("standardAuto") and detected) else (opts.get("accountStandard") or "SMALL_BUSINESS")
        start_period = str(ledger.get("start_period") or "")
        enable_date = f"{start_period[:4]}-{start_period[4:6]}-01" if len(start_period) == 6 else None
        return ImportPayload(
            company_name=opts["companyName"],
            subjects=subjects,
            vouchers=vouchers,
            balances=clean_balances(ledger.get("balances") or []),
            vat_type=opts.get("vatType") or "SMALL_SCALE",
            account_standard=standard,
            enable_date=enable_date,
        )

    # ---------- 透传调试 ----------

    def raw_request(self, method: str, path: str, body: Any = None, params: dict | None = None) -> Any:
        return self.client.request(method, path, json_body=body, params=params, raise_on_error=False)