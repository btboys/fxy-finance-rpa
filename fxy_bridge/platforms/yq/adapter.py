"""亿企代账（www.17dz.com）平台适配器。

会话模式：账号密码登录（无验证码）-> 代账机构客户（一户一账套）-> 逐户切换账套
-> 拉取科目/期初（科目级 + 辅助核算 + 外币）/凭证 -> 清洗为标准导入载荷。
会话落盘 yq-session.json（cookie + 账号，权限 600）。
"""

from __future__ import annotations

import calendar
import os

from ...core.credentials import STORE as CRED_STORE
from ...core.errors import BridgeError, SessionError
from ...core.model import ImportPayload
from ...core.periods import add_months, is_period
from ...core.standard import detect_standard
from ..base import LoginField, PlatformAdapter, PlatformMeta
from .client import YqClient
from .mapper import (
    attach_voucher_links,
    clean_asset_types,
    clean_assets,
    clean_balances,
    clean_cashier_accounts,
    clean_expenses,
    clean_invoices,
    clean_journals,
    clean_subjects,
    clean_vouchers,
    standard_from_system_name,
    subject_aux_flags,
    vat_type_from_tax_type,
)

DEFAULT_SESSION_FILE = os.path.expanduser("~/.fxy-bridge/yq-session.json")


def _period(value: str | None) -> str:
    """YYYYMM / YYYY-MM -> YYYY-MM；不合法返回空串。"""
    text = str(value or "").strip()
    if is_period(text):
        return text
    if len(text) == 6 and text.isdigit():
        text = f"{text[:4]}-{text[4:]}"
    return text if is_period(text) else ""


class YqAdapter(PlatformAdapter):
    meta = PlatformMeta(
        id="yq",
        name="亿企代账",
        color="#FF6A00",
        sub="账号授权 · 代账机构多客户 · 批量直连导入",
        login_fields=(
            LoginField("account", "亿企代账账号"),
            LoginField("password", "密码", "password"),
        ),
    )

    def __init__(self) -> None:
        self.client = YqClient()
        self._remember_enabled = True
        self._me: dict | None = None

    # ---------- 会话文件 ----------

    def _session_file(self) -> str:
        if os.environ.get("YQ_SESSION_FILE"):
            return os.environ["YQ_SESSION_FILE"]
        jar = os.environ.get("FXY_COOKIE_JAR") or os.environ.get("JDY_COOKIE_JAR")
        if jar:
            return os.path.join(os.path.dirname(os.path.expanduser(jar)), "yq-session.json")
        return DEFAULT_SESSION_FILE

    def _save_session(self) -> None:
        try:
            self.client.save_session(self._session_file())
        except OSError:
            pass

    # ---------- 登录 ----------

    def login(self, credentials: dict) -> dict:
        account = (credentials.get("account") or "").strip()
        password = credentials.get("password") or ""
        if not account or not password:
            raise BridgeError("请输入亿企代账账号和密码", "CREDENTIALS_REQUIRED")
        self._remember_enabled = credentials.get("remember", True) is not False
        self.client.login(account, password)
        if self._remember_enabled:
            CRED_STORE.save(self.meta.id, {"account": account, "password": password})
        else:
            CRED_STORE.delete(self.meta.id)
        self._me = None
        me = self._build_me()
        self._save_session()
        return me

    def restore(self) -> dict | None:
        """免登录恢复：落盘 cookie 仍有效就复用。"""
        if not self.client.load_session(self._session_file()):
            return None
        try:
            self._me = None
            return self._build_me()
        except SessionError:
            return None
        except BridgeError:
            return None
        except Exception:  # noqa: BLE001 - 网络异常同样视为未登录
            return None

    def me(self) -> dict:
        return self._me or self._build_me()

    def _build_me(self) -> dict:
        info = self.client.login_session()
        customers = self.client.customers()
        user = self.client._user or {}
        self._me = {
            "corp": {
                "corpName": info.get("companyName") or "亿企代账",
                "companyId": info.get("companyId"),
                "userName": user.get("fullName") or info.get("accountName") or "",
                "loginAccount": self.client.account or info.get("loginName") or "",
            },
            "services": {
                "count": len(customers),
                "items": [{"name": c.get("customerName")} for c in customers[:30]],
            },
        }
        return self._me

    def logout(self) -> None:
        self.client.logout()

    # ---------- 账套与导入 ----------

    def list_accounts(self) -> dict:
        """客户（账套）列表：acctId 用客户 customerId（进入账套前先查 accountSetId）。"""
        rows = self.client.customers()
        items = []
        for row in rows:
            acct_id = str(row.get("customerId") or "")
            info: dict = {}
            account_set_id = row.get("accountSetId")
            if account_set_id:
                try:
                    info = self.client.account_set_info(account_set_id, acct_id) or {}
                except SessionError:
                    raise
                except BridgeError:
                    info = {}
            enable_period = _period(info.get("createPeriod") or info.get("period"))
            current_period = _period(info.get("currentPeriod")) or enable_period
            standard = standard_from_system_name(
                info.get("systemAccountName") or info.get("companyAccountName") or ""
            )
            items.append(
                {
                    "acctId": acct_id,
                    "number": row.get("taxNo") or "",
                    "name": row.get("customerName"),
                    "year": enable_period[:4] if enable_period else None,
                    "period": enable_period.replace("-", "") if enable_period else None,
                    "currentPeriod": current_period.replace("-", "") if current_period else None,
                    "standard": standard,
                    "vatType": vat_type_from_tax_type(row.get("taxType")),
                    "uninitialized": not bool(account_set_id),
                }
            )
        return {"total": len(items), "items": items}

    def fetch_ledger(self, acct_id: str) -> dict:
        """拉取单客户账套：科目/期初/凭证（凭证范围 = 启用期间 -> 当前月份+3）。"""
        customer_id = str(acct_id)
        acct = self.client.account_set_for_customer(customer_id)
        account_set_id = acct.get("accountSetId")
        if not account_set_id:
            raise BridgeError("该客户尚未建账（亿企代账侧未创建账套），无需导入", "NOT_INITIALIZED")
        session = self.client.enter_account(customer_id, acct)
        info = self.client.account_set_info(account_set_id, customer_id) or {}

        enable_period = _period(info.get("createPeriod") or info.get("period") or session.get("createPeriod"))
        current_period = _period(info.get("currentPeriod") or info.get("period")
                                 or session.get("currentPeriod") or enable_period)
        if not enable_period or not current_period:
            rng = self.client.period_range() or {}
            enable_period = enable_period or _period(rng.get("begin"))
            current_period = current_period or _period(rng.get("end")) or enable_period
        if not enable_period:
            raise BridgeError("亿企代账账套启用期间为空，无法导入", "NO_ENABLE_PERIOD")
        if not current_period:
            current_period = enable_period

        subjects_raw = self.client.subjects() or []
        if not subjects_raw:
            raise BridgeError("亿企代账账套科目数据为空，无法导入", "NO_SUBJECTS")
        end_period = add_months(current_period, 3)
        docs = self.client.vouchers(enable_period, end_period)
        balances = self.client.balances()
        aux_balances = self.client.aux_balances()
        inventory_balances = self.client.inventory_balances()
        fcur_balances = self.client.fcur_balances()
        ledger = {
            "acct_id": customer_id,
            "account_set": info,
            "session": session,
            "enable_period": enable_period,
            "current_period": current_period,
            "subjects": subjects_raw,
            "balances": balances,
            "aux_balances": aux_balances,
            "inventory_balances": inventory_balances,
            "fcur_balances": fcur_balances,
            "vouchers": docs,
            "voucher_range": [enable_period, end_period],
            "standard_name": info.get("systemAccountName") or info.get("companyAccountName") or "",
            "vat_type": vat_type_from_tax_type(session.get("addedTaxType")),
        }
        ledger.update(self._fetch_optional_modules(enable_period, current_period, end_period))
        docs = ledger.get("vouchers") or []
        for key in ("invoices", "journals"):
            attach_voucher_links(ledger.get(key) or [], docs)
        attach_voucher_links(ledger.get("expenses") or [], docs, use_document_code=False)
        return ledger

    def _fetch_optional_modules(self, enable_period: str, current_period: str, end_period: str) -> dict:
        """发票 / 出纳账户 / 日记账 / 固定资产（可选模块，失败降级为空并保留原因）。"""
        out: dict = {
            "invoices": [],
            "invoices_error": "",
            "cashier_accounts": [],
            "cashier_opening": {},
            "journals": [],
            "journals_error": "",
            "asset_categories": [],
            "asset_departments": [],
            "asset_change_rules": [],
            "asset_cards": [],
            "assets_error": "",
            "expenses": [],
            "expenses_error": "",
        }
        begin_year, begin_month = int(enable_period[:4]), int(enable_period[5:7])
        end_year, end_month = int(end_period[:4]), int(end_period[5:7])
        inv_from = f"{begin_year:04d}-{begin_month:02d}-01"
        inv_to = f"{end_year:04d}-{end_month:02d}-{calendar.monthrange(end_year, end_month)[1]:02d}"
        # 发票：销项 + 进项专票/抵扣凭证 + 进项普票（费用票）
        try:
            rows = []
            rows.extend(self.client.invoice_outputs(inv_from, inv_to))
            rows.extend(self.client.invoice_inputs(enable_period, end_period))
            rows.extend(self.client.invoice_input_generals(inv_from, inv_to))
            out["invoices"] = rows
        except SessionError:
            raise
        except BridgeError as e:
            out["invoices_error"] = str(e)
        # 出纳账户 + 期初 + 日记账（日记账失败时账户一并丢弃，避免目标账套留空账户）
        try:
            accounts = self.client.cashier_accounts()
            opening = self.client.cashier_opening_balances()
            rows = self.client.journals(accounts, enable_period, end_period)
            out["cashier_accounts"] = accounts
            out["cashier_opening"] = opening
            out["journals"] = rows
        except SessionError:
            raise
        except BridgeError as e:
            out["journals_error"] = str(e)
        # 费用单据（报销单）：失败仅降级，不阻断其他模块
        try:
            out["expenses"] = self.client.expense_documents(current_period)
        except SessionError:
            raise
        except BridgeError as e:
            out["expenses_error"] = str(e)
        # 固定资产：v3 类别 + 部门 + 取得规则 + 当前会计期间卡片
        try:
            out["asset_categories"] = self.client.asset_categories()
            out["asset_departments"] = self.client.asset_departments()
            out["asset_change_rules"] = self.client.asset_change_rules()
            out["asset_cards"] = self.client.asset_cards(current_period)
        except SessionError:
            raise
        except BridgeError as e:
            out["assets_error"] = str(e)
        return out

    def build_payload(self, ledger: dict, opts: dict) -> ImportPayload:
        subjects_raw = ledger.get("subjects") or []
        warnings: list[str] = []
        subjects = clean_subjects(subjects_raw, warnings)
        if not subjects:
            raise BridgeError("亿企代账账套科目数据为空，无法导入", "NO_SUBJECTS")
        docs = ledger.get("vouchers") or []
        if not docs:
            raise BridgeError("该账套没有任何凭证，无需导入（可在纷析云直接新建空账套）", "EMPTY_VOUCHERS")

        aux_rows = list(ledger.get("aux_balances") or []) + list(ledger.get("inventory_balances") or [])
        balances = clean_balances(
            ledger.get("balances") or [],
            aux_rows,
            ledger.get("fcur_balances") or [],
            warnings,
        )
        subject_aux = {code: flags["aux"] for code, flags in subject_aux_flags(subjects_raw).items()
                       if flags.get("aux")}
        vouchers = clean_vouchers(docs, subject_aux, warnings)

        standard_name = ledger.get("standard_name") or ""
        detected = standard_from_system_name(standard_name) or detect_standard(
            [{"name": s["type"]} for s in subjects],
            [s["code"] for s in subjects],
            {"accountStandard": standard_name},
        )
        standard = detected if (opts.get("standardAuto") and detected) else (
            opts.get("accountStandard") or "SMALL_BUSINESS")
        if "GOVERNMENT" in (detected, standard):
            raise BridgeError("亿企代账政府会计账套暂不支持迁移（仅支持企业会计准则账套）",
                              "GOVERNMENT_UNSUPPORTED")

        enable_period = str(ledger.get("enable_period") or "")
        enable_date = f"{enable_period}-01" if is_period(enable_period) else None

        for key, label in (("invoices_error", "发票拉取降级"), ("journals_error", "日记账/出纳拉取降级"),
                           ("assets_error", "固定资产拉取降级"), ("expenses_error", "费用单据拉取降级")):
            if ledger.get(key):
                warnings.append(f"{label}：{str(ledger[key])[:200]}")

        cashier_accounts = clean_cashier_accounts(
            ledger.get("cashier_accounts") or [], ledger.get("cashier_opening") or {}
        )
        journals = clean_journals(ledger.get("journals") or [], ledger.get("cashier_accounts") or [])
        asset_types = clean_asset_types(ledger.get("asset_categories") or [])
        assets = clean_assets(
            ledger.get("asset_cards") or [],
            ledger.get("asset_categories") or [],
            ledger.get("asset_departments") or [],
            ledger.get("asset_change_rules") or [],
            str(ledger.get("current_period") or ""),
            warnings,
        )
        expenses = clean_expenses(ledger.get("expenses") or [], warnings)

        return ImportPayload(
            company_name=opts["companyName"],
            subjects=subjects,
            vouchers=vouchers,
            balances=balances,
            vat_type=ledger.get("vat_type") or opts.get("vatType") or "SMALL_SCALE",
            account_standard=standard,
            enable_date=enable_date,
            invoices=clean_invoices(ledger.get("invoices") or []),
            expenses=expenses,
            cashier_accounts=cashier_accounts,
            journals=journals,
            asset_types=asset_types,
            assets=assets,
            warnings=warnings,
        )
