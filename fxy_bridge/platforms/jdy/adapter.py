"""金蝶精斗云（jdy.com）平台适配器。

session 模式：HTTP 复刻登录 -> 账套列表 -> 本地拉取原始数据 -> 清洗为标准导入载荷。
"""

from __future__ import annotations

import calendar
import datetime
import json
import os
import time
from typing import Any

from ...core.credentials import STORE as CRED_STORE
from ...core.errors import BridgeError, NoCloudService, SessionError
from ...core.model import ImportPayload
from ...core.standard import detect_standard
from ..base import LoginField, PlatformAdapter, PlatformMeta
from .client import JdyClient
from .mapper import (
    budget_subject_codes,
    clean_asset_types,
    clean_assets,
    clean_balances,
    clean_cashier_accounts,
    clean_expenses,
    clean_invoices,
    clean_journals,
    clean_subjects,
    clean_vouchers,
    is_budget_group,
    is_government_accounting,
    load_all_assets,
    load_all_invoices,
    load_all_journals,
    load_all_vouchers,
    residual_budget_vouchers,
)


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
        "userId": info.get("userId"),
        "userName": info.get("userName"),
        "corpCertState": info.get("corpCertState"),
        "loginAccount": corp.get("loginAccount"),
    }


def _corp_rank(row: dict) -> tuple:
    """同一企业多个成员身份时的优选顺序：当前身份 > 管理员 > 其他。"""
    return (0 if row.get("current") else 1, 0 if row.get("admin") else 1)


def _corp_row(row: dict, current_user_id) -> dict:
    """企业列表项 -> 前端可选企业（去掉加密载荷等冗余字段）。"""
    return {
        "corpId": row.get("corpId"),
        "corpName": row.get("corpName") or row.get("userName"),
        "userId": row.get("userId"),
        "tid": row.get("tid"),
        "userName": row.get("userName"),
        "admin": bool(row.get("admin")),
        "certState": row.get("corpCertState"),
        "loginTime": row.get("loginTime"),
        "current": str(row.get("userId")) == str(current_user_id),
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
        supports=("corp", "qr"),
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
        self._cookie_saved_at = 0.0

    # ---------- 会话 ----------

    def _cookie_jar(self) -> str | None:
        return os.environ.get("FXY_COOKIE_JAR") or os.environ.get("JDY_COOKIE_JAR")

    # 密码登录被金蝶风控锁定后的冷却标记：避免每次启动都再撞一次密码登录
    LOCK_COOLDOWN = 6 * 3600

    def _lock_file(self) -> str:
        jar = self._cookie_jar()
        base = os.path.dirname(os.path.abspath(jar)) if jar else os.path.expanduser("~/.fxy-bridge")
        return os.path.join(base, "jdy-login-locked.json")

    def _locked_until(self) -> float:
        try:
            with open(self._lock_file(), encoding="utf-8") as f:
                return float(json.load(f).get("until") or 0)
        except (OSError, ValueError, TypeError):
            return 0.0

    def _mark_locked(self) -> None:
        path = self._lock_file()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"until": time.time() + self.LOCK_COOLDOWN}, f)
            os.chmod(path, 0o600)
        except OSError:
            pass

    def _load_session_fixtures(self) -> None:
        """调试/运维夹具：落盘 cookie 与浏览器 VIP Cookie 头。"""
        if os.environ.get("JDY_COOKIE_FILE"):
            self.client.load_cookies(os.environ["JDY_COOKIE_FILE"])
        elif self._cookie_jar():
            self.client.load_cookies(self._cookie_jar())
        vip_cookie = os.environ.get("JDY_VIP_COOKIE")
        if vip_cookie:
            self.client.import_vip_cookie(vip_cookie)

    def _save_cookies(self, force: bool = True) -> None:
        """落盘会话 cookie（节流 60s）：重启优先复用 cookie，减少密码登录次数。"""
        now = time.time()
        if not force and now - self._cookie_saved_at < 60:
            return
        jar = self._cookie_jar()
        if jar:
            try:
                self.client.save_cookies(jar)
                self._cookie_saved_at = now
            except OSError:
                pass

    def login(self, credentials: dict) -> dict:
        account = (credentials.get("account") or "").strip()
        password = credentials.get("password") or ""
        self._remember_enabled = credentials.get("remember", True) is not False
        try:
            self.client.login(account, password)
        except BridgeError as e:
            if e.code == "LOGIN_LOCKED":
                self._mark_locked()
            raise
        self._account = account
        if self._remember_enabled:
            CRED_STORE.save(self.meta.id, {"account": account, "password": password})
        else:
            CRED_STORE.delete(self.meta.id)
        self._services = _services_payload(self.client)
        self._save_cookies()
        return {"corp": _corp_payload(self.client), "services": self._services}

    # ---------- 扫码登录 ----------

    def qr_login_start(self) -> dict:
        """生成扫码登录二维码（微信扫一扫，绑定金蝶账号即可登录，无需消耗密码次数）。"""
        return self.client.wechat_qr()

    def qr_login_poll(self, key: str) -> dict:
        """轮询扫码状态；成功后本适配器即为登录态。"""
        res = self.client.wechat_qr_poll(key)
        if res.get("state") != "ok":
            return res
        self._account = res.get("account") or None
        self._services = _services_payload(self.client)
        self._save_cookies()
        return {"state": "ok", "corp": _corp_payload(self.client), "services": self._services}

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
        # 2) 用加密存储的账号密码自动重登（被风控锁定后冷却期内不再重试）
        saved = CRED_STORE.load(self.meta.id)
        if not saved or not saved.get("account"):
            return None
        if self._locked_until() > time.time():
            return None
        try:
            return self.login(dict(saved, remember=True))
        except BridgeError as e:
            if e.code == "LOGIN_LOCKED":
                self._mark_locked()
            return None
        except Exception:  # noqa: BLE001 - 密码失效/网络失败均视为未登录
            return None

    def me(self) -> dict:
        self._save_cookies(force=False)
        return {"corp": _corp_payload(self.client), "services": self._services}

    # ---------- 企业切换 ----------

    def corps(self) -> dict:
        """当前账号可切换的企业列表（按企业去重，标注当前企业）。"""
        current = _corp_payload(self.client)
        grouped: dict = {}
        for row in self.client.corps():
            if row.get("isCancelled"):
                continue
            item = _corp_row(row, current.get("userId"))
            key = item["corpId"] or f"user:{item['userId']}"
            kept = grouped.get(key)
            if kept is None or _corp_rank(item) < _corp_rank(kept):
                grouped[key] = item
        items = sorted(grouped.values(), key=lambda c: (not c["current"], c["corpName"] or ""))
        return {"current": current.get("userId"), "corpId": current.get("corpId"), "items": items}

    def switch_corp(self, user_id: Any) -> dict:
        """切换到指定企业（userId 为企业成员标识），返回新企业信息与服务列表。"""
        if user_id in (None, ""):
            raise BridgeError("缺少企业标识", "CORP_NOT_FOUND")
        target = next((c for c in self.corps().get("items") or [] if str(c["userId"]) == str(user_id)), None)
        if not target:
            raise BridgeError("该企业不在账号可切换列表中", "CORP_NOT_FOUND")
        self.client.switch_corp(target["userId"])
        self._services = _services_payload(self.client)
        return {"corp": _corp_payload(self.client), "services": self._services}

    # ---------- 账套与导入 ----------

    def _accounts_data(self) -> dict:
        """取账套列表，失败时最多重进一次账套。

        - 会话类失败（303 / 无 app-token / 非 JSON 4xx）：直接重进；
        - 网关 5xx：可能是产品会话被顶掉，先按会话失效重进一次自愈，仍失败再把上游状态报出去。
          否则用户点「重新加载账套」会一直带着旧 token 撞同一面墙。
        """
        try:
            return self.client.vip_accounts()
        except SessionError:
            return self.client.enter_cloud_accounting()
        except BridgeError as e:
            if e.code != "ACCT_GATEWAY_ERROR":
                raise
            return self.client.enter_cloud_accounting()

    def list_accounts(self) -> dict:
        self._save_cookies(force=False)
        try:
            data = self._accounts_data()
        except NoCloudService as e:
            # 会话有效但当前企业没有记账服务：交由前端引导切换企业，而不是让用户重新登录
            detail = str(e).strip() or "当前企业未开通云会计服务"
            return {
                "total": 0,
                "items": [],
                "reason": e.code or "NO_CLOUD_SERVICE",
                "message": f"{detail}，请在「当前企业」处切换到已开通的企业后重新加载",
            }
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
        发票/日记账为可选模块：来源账套未开通或接口异常时降级为空，不阻断凭证迁移。
        """
        self.client.open_account(str(acct_id))
        self._save_cookies(force=False)
        info = self.client.account_info()
        today = datetime.date.today()
        end_total = today.year * 12 + (today.month - 1) + 3
        end_year, end_month0 = divmod(end_total, 12)
        to_period = f"{end_year}{end_month0 + 1:02d}"
        from_period = str(info.get("PERIOD") or "").strip() or "200001"
        init = getattr(self.client, "init_data", None)
        accounts = _rows(self.client.fi("GET", "/bs/v1/account/list", params={"expand": "true"}))
        acct_classes = _rows(self.client.fi("GET", "/bs/v1/account-class"))
        # 政府会计制度（财务会计 + 预算会计）只迁移财务会计：预算科目/分录/期初在 build_payload 清洗
        ledger = {
            "info": info,
            "init": init if isinstance(init, dict) else {},
            "to_period": to_period,
            "accounts": accounts,
            "aux_classes": _rows(self.client.fi("GET", "/gl/v1/itemClass")),
            "acct_classes": acct_classes,
            "vouchers": load_all_vouchers(self.client, to_period, from_period=from_period),
            "balances": self.client.finance_balances(),
            "start_period": str(info.get("PERIOD") or "") or None,
        }
        cur_period = str(info.get("CURPERIOD") or "").strip()
        ledger.update(self._fetch_optional_modules(from_period, to_period, cur_period, accounts))
        return ledger

    def _fetch_optional_modules(self, from_period: str, to_period: str,
                                cur_period: str = "", accounts: list | None = None) -> dict:
        """发票 / 费用单据 / 出纳账户 / 日记账 / 资产（可选模块，失败降级为空并保留原因）。"""
        out: dict = {"invoices": [], "expenses": [], "cashier_accounts": [], "journals": [], "journal_begin": {},
                     "asset_types": [], "assets": [], "asset_depts": [],
                     "asset_subject_map": {}, "asset_entry_period": ""}
        # 发票按开票日期（YYYYMMDD）查询：启用期间月初 → 查询截止月月末
        inv_from = from_period + "01"
        inv_to = to_period + f"{calendar.monthrange(int(to_period[:4]), int(to_period[4:6]))[1]:02d}"
        try:
            # 单方向失败只丢该方向的数据，原因走告警；会话失效仍向上抛
            invoice_errors: list[str] = []
            invoice_rows = load_all_invoices(self.client, inv_from, inv_to, errors=invoice_errors)
            # 三个页签共用一个接口：销项/进项（feature 1/2）迁发票，费用小票（feature 3）迁费用单据
            out["invoices"] = [r for r in invoice_rows if str(r.get("feature") or "") != "3"]
            out["expenses"] = [r for r in invoice_rows if str(r.get("feature") or "") == "3"]
            if invoice_errors:
                out["invoices_error"] = "；".join(invoice_errors)
        except SessionError:
            raise
        except BridgeError as e:
            out["invoices_error"] = str(e)
        try:
            cashier_accounts = self.client.cashier_accounts()
            rows, begin = load_all_journals(self.client, cashier_accounts, from_period, to_period)
            out["cashier_accounts"] = cashier_accounts
            out["journals"] = rows
            out["journal_begin"] = begin
        except SessionError:
            raise
        except BridgeError as e:
            # 日记账拉取失败时账户一并丢弃：只建账户不导流水会在目标账套留下空账户
            out["journals_error"] = str(e)
        # 资产：卡片按账套当前会计期间查询（期初折旧状态），类别/部门/科目映射随卡片清洗
        try:
            entry_period = cur_period or to_period
            subject_map = {str(a.get("id")): str(a.get("number") or "").strip() for a in accounts or []}
            out["asset_types"] = self.client.asset_types()
            out["asset_depts"] = self.client.aux_departments()
            out["assets"] = load_all_assets(self.client, entry_period)
            out["asset_subject_map"] = subject_map
            out["asset_entry_period"] = entry_period
        except SessionError:
            raise
        except BridgeError as e:
            out["assets_error"] = str(e)
        return out

    def build_payload(self, ledger: dict, opts: dict) -> ImportPayload:
        accounts = ledger.get("accounts") or []
        voucher_rows = ledger.get("vouchers") or []
        if not accounts:
            raise BridgeError("精斗云账套科目数据为空，无法导入")
        if not voucher_rows:
            raise BridgeError("该账套没有任何凭证，无需导入（可在纷析云直接新建空账套）", "EMPTY_VOUCHERS")
        class_name_by_id = {str(c.get("id")): str(c.get("name") or "") for c in ledger.get("aux_classes") or []}
        acct_classes = ledger.get("acct_classes") or []
        government = is_government_accounting(acct_classes, accounts)
        budget_subjects = [a for a in accounts if is_budget_group(a.get("groupName"))]
        budget_codes = budget_subject_codes(accounts)
        subjects = clean_subjects(accounts, class_name_by_id, government=government)
        skipped_voucher_nos: list[str] = []
        vouchers = clean_vouchers(voucher_rows, budget_codes, skipped_voucher_nos)
        balances = clean_balances(ledger.get("balances") or [], budget_codes)
        # 会计准则匹配账套实际准则：类别名/编码/初始化参数识别，用户手动改过的行优先
        detected = detect_standard(
            acct_classes,
            [s["code"] for s in subjects],
            {**(ledger.get("info") or {}), **(ledger.get("init") or {})},
            has_budget_subjects=bool(budget_subjects),
        )
        standard = detected if (opts.get("standardAuto") and detected) else (opts.get("accountStandard") or "SMALL_BUSINESS")
        if not government and (detected == "GOVERNMENT" or standard == "GOVERNMENT"):
            # 自动识别或用户手动选定政府会计准则时，均启用政府会计类别后缀规则（只重新清洗一次）
            government = True
            subjects = clean_subjects(accounts, class_name_by_id, government=True)
        start_period = str(ledger.get("start_period") or "")
        enable_date = f"{start_period[:4]}-{start_period[4:6]}-01" if len(start_period) == 6 else None
        # 政府会计只迁财务会计：结果提示 + 预算分录/凭证处理告警（客户端本地信息，不推送服务端）
        notice = None
        warnings: list[str] = []
        skipped: list[str] = []
        if government:
            skipped = list(dict.fromkeys(skipped_voucher_nos))
            total_entries = sum(len(r.get("entries") or []) for r in voucher_rows)
            dropped_entries = max(0, total_entries - len(vouchers))
            notice = "已迁移财务会计，预算会计未迁移"
            detail = []
            if budget_subjects:
                detail.append(f"剔除预算科目 {len(budget_subjects)} 个")
            if dropped_entries:
                detail.append(f"剔除预算分录 {dropped_entries} 条")
            if detail:
                notice += "（" + "，".join(detail) + "）"
            if skipped:
                warnings.append("政府会计：以下凭证全部为预算分录，已跳过：" + "、".join(skipped))
            residual = residual_budget_vouchers(vouchers, budget_codes)
            if residual:
                warnings.append("政府会计：清洗后仍有凭证引用预算科目，请核对：" + "、".join(residual))
        # 费用小票：清洗阶段被跳过的行逐个留原因（数量少也让人知道），发票页签拉取失败同样要提示
        expense_skips: list[str] = []
        expenses = clean_expenses(ledger.get("expenses") or [], expense_skips)
        warnings.extend(expense_skips[:10])
        if len(expense_skips) > 10:
            warnings.append(f"费用小票另有 {len(expense_skips) - 10} 张未迁移，详见导入日志")
        invoices_error = str(ledger.get("invoices_error") or "").strip()
        if invoices_error:
            warnings.append(f"发票拉取降级：{invoices_error}")
        return ImportPayload(
            company_name=opts["companyName"],
            subjects=subjects,
            vouchers=vouchers,
            balances=balances,
            vat_type=opts.get("vatType") or "SMALL_SCALE",
            account_standard=standard,
            enable_date=enable_date,
            invoices=clean_invoices(ledger.get("invoices") or []),
            expenses=expenses,
            cashier_accounts=clean_cashier_accounts(
                ledger.get("cashier_accounts") or [], ledger.get("journal_begin") or {}
            ),
            journals=clean_journals(ledger.get("journals") or [], ledger.get("cashier_accounts") or []),
            asset_types=clean_asset_types(ledger.get("asset_types") or [], ledger.get("asset_subject_map") or {}),
            assets=clean_assets(
                ledger.get("assets") or [],
                ledger.get("asset_types") or [],
                ledger.get("asset_depts") or [],
                ledger.get("asset_subject_map") or {},
                str(ledger.get("asset_entry_period") or ""),
            ),
            warnings=warnings,
            notice=notice,
            skipped_voucher_nos=skipped,
        )

    # ---------- 透传调试 ----------

    def raw_request(self, method: str, path: str, body: Any = None, params: dict | None = None) -> Any:
        return self.client.request(method, path, json_body=body, params=params, raise_on_error=False)
