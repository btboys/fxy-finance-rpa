"""金财代账（jcdz.jcszfw.com）平台适配器。

会话模式：账号密码登录（滑块验证码本地自动求解，无需人工输入）-> 代账机构
-> 客户（= 账套）列表 -> 逐户进入账套拉取科目/期初/凭证 -> 清洗为标准导入载荷。

与诺诺云代账的差异：金财的账套是「代账机构下的客户」，切换客户用 /v1/dzgl/toBdz
换一个账套级 token；滑块验证码由客户端用拼图轮廓定位自动通过，前端不出现验证码输入框。
会话落盘 jc-session.json（token + 当前账套，权限 600）。
"""

from __future__ import annotations

import os
import re
import time

from ...core.credentials import STORE as CRED_STORE
from ...core.errors import BridgeError, SessionError
from ...core.model import ImportPayload
from ...core.standard import detect_standard
from ..base import LoginField, PlatformAdapter, PlatformMeta
from .client import DETAIL_INTERVAL, JcClient
from .mapper import (
    budget_codes,
    clean_balances,
    clean_subjects,
    clean_vouchers,
    needs_detail,
    standard_from_accounting_name,
    standard_from_report_name,
    subject_aux_flags,
    vat_type_from_enum,
)

DEFAULT_SESSION_FILE = os.path.expanduser("~/.fxy-bridge/jc-session.json")


class JcAdapter(PlatformAdapter):
    meta = PlatformMeta(
        id="jc",
        name="金财代账",
        color="#0066B3",
        sub="账号授权 · 代账机构多客户 · 批量直连导入",
        login_fields=(
            LoginField("account", "金财账号"),
            LoginField("password", "密码", "password"),
        ),
    )

    def __init__(self) -> None:
        self.client = JcClient()
        self._remember_enabled = True
        self._me: dict | None = None

    # ---------- 会话文件 ----------

    def _session_file(self) -> str:
        if os.environ.get("JC_SESSION_FILE"):
            return os.environ["JC_SESSION_FILE"]
        jar = os.environ.get("FXY_COOKIE_JAR") or os.environ.get("JDY_COOKIE_JAR")
        if jar:
            return os.path.join(os.path.dirname(os.path.expanduser(jar)), "jc-session.json")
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
            raise BridgeError("请输入金财账号和密码", "CREDENTIALS_REQUIRED")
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
        """免登录恢复：落盘 token 还有效就复用（登录要过滑块，失效则让用户重登一次）。"""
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
        customers = self.client.customers(page_size=500)
        sys_org = (self.client.user or {}).get("sysOrg") or {}
        user = self.client.user or {}
        self._me = {
            "corp": {
                "corpName": sys_org.get("name") or "金财代账",
                "companyId": sys_org.get("id"),
                "userName": user.get("nickname") or "",
                "loginAccount": user.get("mobile") or self.client.account,
            },
            "services": {
                "count": len(customers),
                "items": [{"name": c.get("name")} for c in customers[:30]],
            },
        }
        return self._me

    def logout(self) -> None:
        self.client.logout()

    # ---------- 账套与导入 ----------

    def list_accounts(self) -> dict:
        """客户（账套）列表：acctId 用客户 orgId（进入账套的唯一凭据）。"""
        rows = self.client.customers(page_size=500)
        items = []
        for row in rows:
            report = row.get("financeReportSettingDto") or {}
            items.append(
                {
                    "acctId": str(row.get("orgId") or ""),
                    "number": row.get("nsrsbh") or "",
                    "name": row.get("name"),
                    "year": None,
                    "period": None,
                    "currentPeriod": None,
                    # 客户列表自带报表类别（含准则名），列表页先展示；账套内以 sysOrg 为准
                    "standard": standard_from_report_name(
                        report.get("reportingSubCategoryName") or report.get("reportingCategoryName")
                    ),
                    "locked": str(row.get("infoState") or "1") != "1",
                    "vatType": vat_type_from_enum(row.get("vatTaxpayer")),
                }
            )
        return {"total": len(items), "items": items}

    def fetch_ledger(self, acct_id: str) -> dict:
        """拉取单客户账套：科目/期初/凭证（凭证范围 = 启用期间 -> 当前月份+3）。"""
        org_id = str(acct_id)
        info = self.client.enter_account(org_id)
        sys_org = info.get("sysOrg") or {}
        if sys_org.get("isFinanceInit") is False:
            raise BridgeError("该客户尚未建账（金财侧财务未初始化），无需导入", "NOT_INITIALIZED")
        dates = self.client.period_date()
        enable_period = str(dates.get("EnableDate") or "").strip()
        if not re.match(r"^\d{4}-\d{2}$", enable_period):
            year, month = sys_org.get("enabledYear"), sys_org.get("enabledMonth")
            if not (year and month):
                raise BridgeError("金财账套启用期间为空，无法导入", "NO_ENABLE_PERIOD")
            enable_period = f"{int(year):04d}-{int(month):02d}"
        display_period = str(dates.get("DisplayDate") or "").strip() or enable_period

        subject_data = self.client.subjects()
        subjects_raw = subject_data.get("glAccounts") or []
        if not subjects_raw:
            raise BridgeError("金财账套科目数据为空，无法导入", "NO_SUBJECTS")
        enums = self.client.enums(["500001", "200002"])
        type_names = {str(e.get("id")): e.get("name") for e in (enums.get("500001") or [])}
        standard_names = {str(e.get("id")): e.get("name") for e in (enums.get("200002") or [])}

        balances = self.client.balances(int(enable_period[:4]))
        end_period = _add_months(display_period, 3)
        vouchers = self._load_vouchers(enable_period, end_period, subjects_raw)
        return {
            "acct_id": org_id,
            "sys_org": sys_org,
            "enable_period": enable_period,
            "display_period": display_period,
            "subjects": subjects_raw,
            "grade_setting": subject_data.get("gradeSetting") or {},
            "type_names": type_names,
            "standard_name": standard_names.get(str(sys_org.get("accountingStandards"))) or "",
            "vat_type": vat_type_from_enum(sys_org.get("vatTaxpayer")),
            "balances": balances,
            "vouchers": vouchers["docs"],
            "voucher_details": vouchers["details"],
            "voucher_detail_error": vouchers.get("detail_error") or "",
            "voucher_range": [enable_period, end_period],
        }

    def _load_vouchers(self, start: str, end: str, subjects_raw: list[dict]) -> dict:
        """凭证分页拉全量；分录科目带数量/外币核算时再逐张拉明细补维度。"""
        docs: list[dict] = []
        page = 1
        while True:
            data = self.client.vouchers(start, end, page=page)
            batch = data.get("docList") or []
            docs.extend(batch)
            info = data.get("page") or {}
            total_page = int(info.get("totalPage") or 1)
            if not batch or page >= total_page:
                break
            page += 1
        code_flags = subject_aux_flags(subjects_raw)
        details: dict[str, dict] = {}
        detail_error = ""
        failed, last_error = 0, ""
        for doc in docs:
            if detail_error:
                break
            if not any(needs_detail(entry, code_flags) for entry in doc.get("entrys") or []):
                continue
            time.sleep(DETAIL_INTERVAL)   # 金财按用户限流（505057），逐张拉明细要节流
            try:
                details[str(doc.get("docId"))] = self.client.voucher(doc.get("docId"))
                continue
            except SessionError:
                raise
            except BridgeError as e:
                # 明细只是数量/外币维度的补料：单张失败跳过，连续失败或撞限流才整体降级
                failed += 1
                last_error = str(e)
                if "频率" in last_error or failed >= 10:
                    break
        if failed:
            detail_error = f"{failed} 张凭证明细拉取失败（{last_error[:120]}）"
        return {"docs": docs, "details": details, "detail_error": detail_error}

    def build_payload(self, ledger: dict, opts: dict) -> ImportPayload:
        subjects_raw = ledger.get("subjects") or []
        type_names = ledger.get("type_names") or {}
        budget = budget_codes(subjects_raw, type_names)
        subjects = clean_subjects(subjects_raw, type_names)
        if not subjects:
            raise BridgeError("金财账套科目数据为空，无法导入", "NO_SUBJECTS")
        docs = ledger.get("vouchers") or []
        if not docs:
            raise BridgeError("该账套没有任何凭证，无需导入（可在纷析云直接新建空账套）", "EMPTY_VOUCHERS")

        warnings: list[str] = []
        skipped: list[str] = []
        balances = clean_balances(ledger.get("balances") or [], budget)
        subject_aux = {code: flags["aux"] for code, flags in subject_aux_flags(subjects_raw).items()
                       if flags.get("aux")}
        vouchers = clean_vouchers(docs, ledger.get("voucher_details") or {}, warnings, budget, skipped,
                                  subject_aux)
        if ledger.get("voucher_detail_error"):
            warnings.append("凭证明细拉取降级（数量/外币维度可能不完整）：" + str(ledger["voucher_detail_error"]))

        # 准则：账套 sysOrg 的枚举名最准（能区分 2019 新旧准则），识别不出再退回结构识别
        standard_name = ledger.get("standard_name") or ""
        detected = standard_from_accounting_name(standard_name) or detect_standard(
            [{"name": s["type"]} for s in subjects],
            [s["code"] for s in subjects],
            {"accountStandard": standard_name},
        )
        standard = detected if (opts.get("standardAuto") and detected) else (
            opts.get("accountStandard") or "SMALL_BUSINESS")

        enable_period = str(ledger.get("enable_period") or "")
        enable_date = f"{enable_period}-01" if re.match(r"^\d{4}-\d{2}$", enable_period) else None
        aux_codes = _aux_subjects_used(subjects_raw, type_names, vouchers)
        if aux_codes:
            warnings.append("辅助核算维度未迁移（凭证已按科目全名导入）："
                            + "、".join(aux_codes[:20]))
        if skipped:
            warnings.append(f"整张凭证全部为预算分录，已跳过 {len(skipped)} 张："
                            + "、".join(skipped[:20]))
        notice = None
        if budget:
            notice = "已迁移财务会计，预算会计未迁移"
            warnings.append(f"剔除预算会计科目 {len(budget)} 个")

        return ImportPayload(
            company_name=opts["companyName"],
            subjects=subjects,
            vouchers=vouchers,
            balances=balances,
            # 纳税人类型以来源账套为准（金财按客户登记），来源缺省才用界面选择
            vat_type=ledger.get("vat_type") or opts.get("vatType") or "SMALL_SCALE",
            account_standard=standard,
            enable_date=enable_date,
            warnings=warnings,
            notice=notice,
            skipped_voucher_nos=skipped,
        )


def _aux_subjects_used(subjects_raw: list[dict], type_names: dict, vouchers: list[dict]) -> list[str]:
    """凭证里实际用到的辅助核算科目编码（这些科目的分录辅助维度无法迁移，导入后需手工补）。"""
    flags = subject_aux_flags(subjects_raw)
    used = {str(v.get("科目") or "").split(" ")[0] for v in vouchers}
    return sorted(code for code in used if (flags.get(code) or {}).get("aux"))


def _add_months(period: str, months: int) -> str:
    """期间 YYYY-MM 加若干月（凭证查询范围覆盖未结账期间）。"""
    if not re.match(r"^\d{4}-\d{2}$", period or ""):
        return period
    year, month0 = divmod(int(period[:4]) * 12 + int(period[5:7]) - 1 + months, 12)
    return f"{year:04d}-{month0 + 1:02d}"
