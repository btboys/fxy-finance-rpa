"""诺诺云代账（cloud.nuonuo.com）平台适配器。

会话模式：账号密码 + 图形验证码登录 -> SSO 建立云会话 -> 选择代账机构 -> 账套列表
-> 切换账套本地拉取科目/期初/凭证 -> 清洗为标准导入载荷。

与精斗云/柠檬云的差异：登录必须过图形验证码，所以适配器多一个 `captcha()`；
代账机构（corp）是账套的上级，缺机构上下文时所有业务接口返回 308「请登录」。
会话落盘 nuo-session.json（cookie + 当前机构，权限 600）。
"""

from __future__ import annotations

import base64
import calendar
import os
import re

from ...core.credentials import STORE as CRED_STORE
from ...core.errors import BridgeError, SessionError
from ...core.model import ImportPayload
from ...core.standard import detect_standard
from ..base import LoginField, PlatformAdapter, PlatformMeta
from .client import NuoClient
from .mapper import (
    SUBJECT_TYPES,
    aux_category,
    build_aux_index,
    clean_assets,
    clean_asset_types,
    clean_balances,
    clean_cashier_accounts,
    clean_invoices,
    clean_journals,
    clean_subjects,
    clean_vouchers,
    load_all_vouchers,
)

DEFAULT_SESSION_FILE = os.path.expanduser("~/.fxy-bridge/nuo-session.json")


class NuoAdapter(PlatformAdapter):
    meta = PlatformMeta(
        id="nuo",
        name="诺诺云代账",
        color="#FF7A1A",
        sub="账号授权 · 验证码登录 · 批量直连导入",
        supports=("corp", "captcha"),
        login_fields=(
            LoginField("account", "诺诺账号"),
            LoginField("password", "密码", "password"),
            LoginField("vcode", "图形验证码"),
        ),
    )

    def __init__(self) -> None:
        self.client = NuoClient()
        self._remember_enabled = True
        self._me: dict | None = None
        self._teams: list[dict] = []

    # ---------- 会话文件 ----------

    def _session_file(self) -> str:
        if os.environ.get("NUO_SESSION_FILE"):
            return os.environ["NUO_SESSION_FILE"]
        jar = os.environ.get("FXY_COOKIE_JAR") or os.environ.get("JDY_COOKIE_JAR")
        if jar:
            return os.path.join(os.path.dirname(os.path.expanduser(jar)), "nuo-session.json")
        return DEFAULT_SESSION_FILE

    def _save_session(self) -> None:
        try:
            self.client.save_session(self._session_file())
        except OSError:
            pass

    # ---------- 登录 ----------

    def captcha(self) -> dict:
        """图形验证码图片（data URI），前端渲染后随账号密码一起提交。"""
        image = self.client.captcha()
        return {"image": "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii")}

    def login(self, credentials: dict) -> dict:
        account = (credentials.get("account") or "").strip()
        password = credentials.get("password") or ""
        vcode = (credentials.get("vcode") or "").strip()
        if not vcode:
            raise BridgeError("请输入图形验证码", "CAPTCHA_REQUIRED")
        self._remember_enabled = credentials.get("remember", True) is not False
        self.client.login(account, password, vcode)
        self._enter_company()
        self._remember(account)
        self._build_me()
        self._save_session()
        return self._me

    def _remember(self, account: str) -> None:
        """只记住账号：诺诺登录必须人工过图形验证码，存密码也无法自动重登，不留明文风险。"""
        if self._remember_enabled:
            CRED_STORE.save(self.meta.id, {"account": account})
        else:
            CRED_STORE.delete(self.meta.id)

    def restore(self) -> dict | None:
        """免登录恢复：cookie 会话 + 上次的代账机构，失效则返回 None（登录要验证码，不自动重登）。"""
        if not self.client.load_session(self._session_file()):
            return None
        try:
            if self.client.company_id:
                # 服务端的机构上下文可能已过期，恢复时重新选一次（幂等）
                self.client.change_company(self.client.company_id)
            self._build_me()
            self._save_session()
            return self._me
        except SessionError:
            return None
        except BridgeError:
            return None
        except Exception:  # noqa: BLE001 - 网络异常同样视为未登录
            return None

    def me(self) -> dict:
        if self._me is None:
            return self._build_me()
        return self._me

    # ---------- 代账机构 ----------

    def _enter_company(self) -> None:
        """登录后进入上次的机构；没有记录时取第一个（账号通常只有一个代账机构）。"""
        teams = self.client.teams()
        self._teams = teams
        if not teams:
            raise BridgeError("该诺诺账号没有可用的代账机构（云代账未开通）", "NO_CLOUD_SERVICE")
        wanted = str(self.client.company_id or "")
        target = next((t for t in teams if str(t.get("companyId")) == wanted), teams[0])
        self.client.change_company(str(target.get("companyId")))
        self.client.user = self.client.user_info() or {}

    def _build_me(self) -> dict:
        if not self.client.company_id:
            self._enter_company()
        user = self.client.user or self.client.user_info() or {}
        self.client.user = user
        teams = self._teams or self.client.teams()
        self._teams = teams
        current = next((t for t in teams if str(t.get("companyId")) == str(self.client.company_id)), {})
        name = current.get("companyName") or user.get("companyName") or "诺诺云代账"
        accounts = self.client.accounts()
        corp = {
            "corpName": name,
            "companyId": self.client.company_id,
            "userName": user.get("realName") or user.get("username") or "",
            "loginAccount": user.get("phoneNum") or self.client.account,
        }
        services = {
            "count": len(accounts),
            "items": [{"name": a.get("accountName")} for a in accounts[:30]],
        }
        self._me = {"corp": corp, "services": services}
        return self._me

    def corps(self) -> dict:
        teams = self.client.teams()
        self._teams = teams
        return {
            "current": self.client.company_id,
            "items": [
                {
                    "corpId": t.get("companyId"),
                    "corpName": t.get("companyName"),
                    "current": str(t.get("companyId")) == str(self.client.company_id),
                    "status": t.get("companyStatus"),
                }
                for t in teams
            ],
        }

    def switch_corp(self, user_id) -> dict:
        company_id = str(user_id)
        teams = self.client.teams()
        self._teams = teams
        if not any(str(t.get("companyId")) == company_id for t in teams):
            raise BridgeError(f"诺诺账号下没有代账机构 {company_id}", "CORP_NOT_FOUND")
        self.client.change_company(company_id)
        self.client.user = self.client.user_info() or {}
        self._me = None
        me = self._build_me()
        self._save_session()
        return me

    def logout(self) -> None:
        self.client.logout()

    # ---------- 账套与导入 ----------

    def list_accounts(self) -> dict:
        rows = self.client.accounts()
        items = []
        for row in rows:
            items.append(
                {
                    "acctId": row.get("accountId"),
                    "number": row.get("customerCode") or "",
                    "name": row.get("accountName"),
                    "year": None,
                    "period": None,
                    "currentPeriod": None,
                    "standard": None,   # 诺诺接口不带准则，前端允许手选
                    "locked": False,
                    "vatType": row.get("vatType"),
                }
            )
        return {"total": len(items), "items": items}

    def fetch_ledger(self, acct_id: str) -> dict:
        """拉取科目/期初/凭证（本地清洗，服务端只收干净数据）。

        凭证范围：启用期间 -> 当前月份+3（覆盖未结账/补录的未来期间凭证，与精斗云、柠檬云同口径）。
        """
        account_id = str(acct_id)
        info = self.client.current(account_id)
        periods = self.client.periods(account_id)
        if not periods:
            raise BridgeError("诺诺账套期间为空，无法导入")
        end = periods[-1]
        cur_year, cur_month = info.get("currentYear"), info.get("currentMonth")
        if cur_year and cur_month:
            end = max(end, _add_months(f"{int(cur_year):04d}-{int(cur_month):02d}", 3))
        subjects = self.client.subjects(account_id)
        aux_types = self.client.aux_types(account_id)
        type_names = {str(t.get("auxiliaryTypeId")): str(t.get("auxiliaryTypeName") or "") for t in aux_types}
        items_by_type: dict[str, list[dict]] = {}
        for type_id in type_names:
            try:
                items_by_type[type_id] = self.client.aux_items(account_id, type_id)
            except BridgeError:
                items_by_type[type_id] = []   # 档案拉取失败降级：凭证科目退回「编码 名称」
        return {
            "info": info,
            "periods": periods,
            "subjects": subjects,
            "vouchers": load_all_vouchers(self.client, account_id, periods[0], end),
            "init_amounts": self.client.init_amounts(account_id),
            "init_quantities": self.client.init_quantities(account_id),
            "init_currencies": self.client.init_currencies(account_id),
            "aux_items": items_by_type,
            "aux_type_names": type_names,
            "currencies": self.client.currencies(account_id),
            "start_period": periods[0],
            "asset_entry_period": (f"{int(cur_year):04d}{int(cur_month):02d}"
                                   if cur_year and cur_month else periods[-1].replace("-", "")),
            **self._fetch_assets(account_id, end),
            **self._fetch_invoices(account_id),
            **self._fetch_cashier(account_id, periods[0], end),
        }

    def _fetch_assets(self, account_id: str, period: str) -> dict:
        """固定资产类别/卡片（可选模块）：未开通或接口异常降级为空，不阻断科目凭证迁移。"""
        out = {"asset_types": [], "asset_cards": [], "asset_depts": [], "assets_error": ""}
        try:
            out["asset_types"] = self.client.asset_types(account_id)
        except SessionError:
            raise
        except BridgeError as e:
            out["assets_error"] = str(e)
            return out
        if not out["asset_types"]:
            return out
        try:
            page, rows, total = 1, [], 0
            while True:
                data = self.client.asset_cards(account_id, period, page=page, page_size=500)
                page_rows = data.get("fixedAssetListBOs") or []
                rows.extend(page_rows)
                try:
                    total = int(str(data.get("total") or 0))
                except ValueError:
                    total = 0
                if not page_rows or len(rows) >= total:
                    break
                page += 1
            out["asset_cards"] = rows
        except SessionError:
            raise
        except BridgeError as e:
            out["assets_error"] = str(e)
            return out
        if out["asset_cards"]:
            try:
                out["asset_depts"] = self.client.asset_depts(account_id)
            except SessionError:
                raise
            except BridgeError:
                out["asset_depts"] = []
        return out

    def _fetch_invoices(self, account_id: str) -> dict:
        """进项发票（可选模块）：账套没同步过发票所属期就直接跳过，拉取失败降级为空。"""
        out = {"invoices": [], "invoices_error": ""}
        try:
            period_info = self.client.invoice_period(account_id)
            if not period_info or not period_info.get("period"):
                return out
            period = str(period_info["period"])
            rows, seen = [], set()
            for state in (0, 1, 2):
                page = 1
                state_rows = 0
                while True:
                    data = self.client.invoices(account_id, period, gx_state=state, page=page)
                    batch = data.get("list") or []
                    for row in batch:
                        key = (str(row.get("invoiceCode") or ""), str(row.get("invoiceNumber") or ""))
                        if key in seen:
                            continue
                        seen.add(key)
                        rows.append(row)
                    state_rows += len(batch)
                    try:
                        total = int(str(data.get("total") or 0))
                    except ValueError:
                        total = 0
                    # 每个 gxState 单独判完：rows 是三个状态累计，不能拿来和单次查询的 total 比
                    if not batch or state_rows >= total:
                        break
                    page += 1
            out["invoices"] = rows
        except SessionError:
            raise
        except BridgeError as e:
            out["invoices_error"] = str(e)
        return out

    def _fetch_cashier(self, account_id: str, start_period: str, end_period: str) -> dict:
        """出纳账户 + 日记账（可选模块）。

        日记账接口要求 dateFrom/dateTo 且区间不超过 6 个月，所以按 6 个月切窗逐段拉取；
        账户档案为空时先探首窗与末窗，都没有流水才跳过（该模块多数账套未启用），避免几十次空请求。
        """
        out = {"cashier_accounts": [], "journals": [], "journal_book_types": [], "cashier_error": ""}
        try:
            accounts = self.client.cashier_accounts(account_id)
        except SessionError:
            raise
        except BridgeError as e:
            out["cashier_error"] = str(e)
            return out
        windows = _half_year_windows(start_period, end_period)
        if not windows:
            return out
        rows: list[dict] = []
        begins: dict[str, float] = {}
        try:
            for book_type in (1, 2, 3):
                if not accounts and not self._has_journals(account_id, book_type, windows):
                    continue
                out["journal_book_types"].append(book_type)
                for window in windows:
                    page, got = 1, 0
                    while True:
                        data = self.client.daily_book(account_id, book_type, *window, page=page)
                        batch = data.get("dailyBookList") or []
                        if window == windows[0] and accounts:
                            begins.update(_journal_begins(batch, accounts))
                        for book_row in batch:
                            book_row.setdefault("bookType", book_type)
                        rows.extend(batch)
                        got += len(batch)
                        try:
                            total = int(str(data.get("total") or 0))
                        except ValueError:
                            total = 0
                        if not batch or got >= total:
                            break
                        page += 1
            out["cashier_accounts"] = accounts
            out["journals"] = rows
            out["journal_begins"] = begins
        except SessionError:
            raise
        except BridgeError as e:
            out["cashier_error"] = str(e)
        return out

    def _has_journals(self, account_id: str, book_type: int, windows: list[tuple[str, str]]) -> bool:
        """无出纳档案时先探首窗与末窗是否有流水，避免为未启用模块的账套拉全区间。"""
        for window in (windows[0], windows[-1]):
            data = self.client.daily_book(account_id, book_type, *window)
            batch = data.get("dailyBookList") or []
            try:
                total = int(str(data.get("total") or 0))
            except ValueError:
                total = 0
            if total > 0 or any(str(r.get("dataType") or "") == "2" for r in batch):
                return True
        return False

    def build_payload(self, ledger: dict, opts: dict) -> ImportPayload:
        subjects_raw = ledger.get("subjects") or []
        if not subjects_raw:
            raise BridgeError("诺诺账套科目数据为空，无法导入")
        voucher_rows = ledger.get("vouchers") or []
        if not voucher_rows:
            raise BridgeError("该账套没有任何凭证，无需导入（可在纷析云直接新建空账套）", "EMPTY_VOUCHERS")
        subjects = clean_subjects(subjects_raw)
        subject_aux: dict[str, list[str]] = {}
        for row in subjects_raw:
            categories = [aux_category((t or {}).get("auxiliaryTypeName"))
                          for t in row.get("auxiliaryTypes") or []]
            categories = [c for c in dict.fromkeys(categories) if c]
            if categories:
                subject_aux[str(row.get("subjectCode"))] = categories
        aux_index = build_aux_index(ledger.get("aux_items") or {}, ledger.get("aux_type_names") or {})
        leaf_subjects = {str(r.get("subjectId")) for r in subjects_raw if r.get("isLeaf")}
        balances = clean_balances(
            ledger.get("init_amounts") or [], leaf_subjects,
            ledger.get("init_quantities") or [], ledger.get("init_currencies") or [],
        )
        classes = [{"name": name} for name in SUBJECT_TYPES.values()]
        detected = detect_standard(classes, [s["code"] for s in subjects],
                                  {"accountStandard": (ledger.get("info") or {}).get("accountStandard")})
        standard = detected if (opts.get("standardAuto") and detected) else (
            opts.get("accountStandard") or "SMALL_BUSINESS")
        start_period = str(ledger.get("start_period") or "")
        enable_date = f"{start_period}-01" if re.match(r"^\d{4}-\d{2}$", start_period) else None
        warnings: list[str] = []
        subject_code_by_id = {str(r.get("subjectId")): str(r.get("subjectCode") or "")
                              for r in subjects_raw if r.get("subjectId")}
        type_rows = clean_asset_types(ledger.get("asset_types") or [], subject_code_by_id)
        type_code_by_id = {str(r.get("assetTypeId")): str(r.get("assetTypeCode") or "")
                           for r in ledger.get("asset_types") or []}
        dept_by_id = {str(d.get("id")): d for d in ledger.get("asset_depts") or []}
        assets = clean_assets(ledger.get("asset_cards") or [], type_code_by_id, dept_by_id,
                              subject_code_by_id, str(ledger.get("asset_entry_period") or ""), warnings)
        if ledger.get("assets_error"):
            warnings.append(f"固定资产拉取降级：{ledger['assets_error']}")
        invoices = clean_invoices(ledger.get("invoices") or [], warnings)
        if ledger.get("invoices_error"):
            warnings.append(f"进项发票拉取降级：{ledger['invoices_error']}")
        cashier_accounts = clean_cashier_accounts(
            ledger.get("cashier_accounts") or [], subject_code_by_id, ledger.get("journal_begins") or {})
        account_by_subject = {str(a.get("subjectId") or ""): a for a in ledger.get("cashier_accounts") or []}
        journals = []
        for book_type in ledger.get("journal_book_types") or []:
            book_rows = [r for r in ledger.get("journals") or [] if str(r.get("bookType") or "") == str(book_type)]
            journals.extend(clean_journals(book_rows, book_type, account_by_subject, subject_code_by_id))
        if ledger.get("cashier_error"):
            warnings.append(f"出纳/日记账拉取降级：{ledger['cashier_error']}")
        return ImportPayload(
            company_name=opts["companyName"],
            subjects=subjects,
            vouchers=clean_vouchers(voucher_rows, aux_index, subject_aux),
            balances=balances,
            vat_type=opts.get("vatType") or "SMALL_SCALE",
            account_standard=standard,
            enable_date=enable_date,
            asset_types=type_rows,
            assets=assets,
            invoices=invoices,
            cashier_accounts=cashier_accounts,
            journals=journals,
            warnings=warnings,
        )



def _journal_begins(batch: list[dict], accounts: list[dict]) -> dict[str, float]:
    """从首窗的「期初余额」行（dataType=1）取各出纳账户的期初余额。"""
    out: dict[str, float] = {}
    for row in batch:
        if str(row.get("dataType") or "") != "1":
            continue
        begin = _num(row.get("balanceAmt"))
        if not begin:
            continue
        subject_id = str(row.get("subjectId") or "")
        account = next((a for a in accounts if str(a.get("subjectId") or "") == subject_id), None)
        if account:
            out[str(account.get("bankInfoSettingsId"))] = begin
    return out

def _num(value) -> float:
    try:
        return float(str(value).strip() or 0)
    except (TypeError, ValueError):
        return 0.0



def _add_months(period: str, months: int) -> str:
    """期间 YYYY-MM 加若干月（凭证查询范围要覆盖未结账期间）。"""
    if not re.match(r"^\d{4}-\d{2}$", period or ""):
        return period
    year, month0 = divmod(int(period[:4]) * 12 + int(period[5:7]) - 1 + months, 12)
    return f"{year:04d}-{month0 + 1:02d}"

def _half_year_windows(start_period: str, end_period: str) -> list[tuple[str, str]]:
    """期间区间 -> [(dateFrom, dateTo)]，每段不超过 6 个月（日记账接口的硬限制）。"""
    if not (re.match(r"^\d{4}-\d{2}$", start_period or "") and re.match(r"^\d{4}-\d{2}$", end_period or "")):
        return []
    sy, sm = int(start_period[:4]), int(start_period[5:7])
    ey, em = int(end_period[:4]), int(end_period[5:7])
    out = []
    y, m = sy, sm
    while (y, m) <= (ey, em):
        end_y, end_m = y, m
        for _ in range(5):   # 首月 + 5 个月 = 6 个月
            if (end_y, end_m) >= (ey, em):
                break
            end_m += 1
            if end_m > 12:
                end_y, end_m = end_y + 1, 1
        last_day = calendar.monthrange(end_y, end_m)[1]
        out.append((f"{y:04d}{m:02d}01", f"{end_y:04d}{end_m:02d}{last_day:02d}"))
        end_m += 1
        if end_m > 12:
            end_y, end_m = end_y + 1, 1
        y, m = end_y, end_m
    return out
