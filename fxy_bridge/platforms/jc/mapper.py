"""金财代账原始数据 -> 纷析云导入 DTO 的客户端清洗模块。

字段口径与精斗云/柠檬云/诺诺一致（服务端按平台无关的清洗后数据建账）：
    科目：code/name/type/balanceDirection/auxiliaryAccounting/quantityAccounting
    期初：code/name/balanceDirection/beginBalance/yearTotalDebit/yearTotalCredit/yearTotal
    凭证：每分录一行，中文键（服务端 VoucherJdyImportVo 的 @Alias 口径）

金财的枚举口径：
    balanceDirection 0=借 1=贷；科目类别 accountTypeId 走 500001 枚举（资产/负债/共同/权益/成本/损益/…）；
    凭证字号 docType+docCode（docCode 五位补零，导出口径为「记-1」）。
"""

from __future__ import annotations

import re

from ...core.numbers import num

# 科目类别兜底表（接口 500001 枚举为主，缺失时用它）
SUBJECT_TYPES = {
    5000010001: "资产", 5000010002: "负债", 5000010003: "共同", 5000010004: "权益",
    5000010005: "成本", 5000010006: "损益", 5000010007: "净资产", 5000010008: "收入",
    5000010009: "费用", 5000010010: "预算收入", 5000010011: "预算支出",
}

# 科目辅助核算开关 -> 纷析云档案类别（金财的 calcDict 字段名）
AUX_FLAGS = {
    "isCalcCustomer": "客户",
    "isCalcSupplier": "供应商",
    "isCalcDepartment": "部门",
    "isCalcPerson": "职员",
    "isCalcProject": "项目",
    "isCalcInventory": "存货",
}

# 分录上的辅助核算维度字段（金财把维度直接摊在分录上：customerCode/customerName…）
AUX_ENTRY_FIELDS = {
    "客户": ("customerCode", "customerName"),
    "供应商": ("supplierCode", "supplierName"),
    "部门": ("departmentCode", "departmentName"),
    "职员": ("personCode", "personName"),
    "项目": ("projectCode", "projectName"),
    "存货": ("inventoryCode", "inventoryName"),
}

_DIRECTION = {0: "借", 1: "贷"}


def _direction(value) -> str:
    text = str(value or "").strip()
    if text in ("借", "贷"):
        return text
    try:
        return _DIRECTION.get(int(text), "借")
    except (TypeError, ValueError):
        return "借"


def subject_type_name(account_type_id, type_names: dict | None = None) -> str:
    names = type_names or {}
    name = names.get(str(account_type_id)) or names.get(account_type_id)
    if name:
        return str(name)
    try:
        return SUBJECT_TYPES.get(int(account_type_id), "损益")
    except (TypeError, ValueError):
        return "损益"


def is_budget_type(name: str | None) -> bool:
    """政府会计的预算会计类别（预算收入/预算支出/预算结余…）。"""
    return str(name or "").strip().startswith("预算")


def budget_codes(rows: list[dict], type_names: dict | None = None) -> set[str]:
    """预算会计科目编码集合：政府会计账套只迁财务会计，预算科目/分录/期初都要剔除。"""
    codes = set()
    for row in rows:
        if is_budget_type(subject_type_name(row.get("accountTypeId"), type_names)):
            code = str(row.get("code") or "").strip()
            if code:
                codes.add(code)
    return codes


def aux_categories(row: dict) -> list[str]:
    """科目的辅助核算类别（顺序即凭证「科目_辅助编码」的拼接顺序，两侧必须一致）。

    自定义辅助核算（isExCalc1..10）没有类别名可查，按序号占位。
    """
    out = [name for flag, name in AUX_FLAGS.items() if row.get(flag)]
    out.extend(f"自定义{i}" for i in range(1, 11) if row.get(f"isExCalc{i}"))
    return out


def clean_subjects(rows: list[dict], type_names: dict | None = None) -> list[dict]:
    """科目行 -> 导入科目字段（预算会计科目不迁移）。"""
    out = []
    for row in rows:
        if row.get("isEnable") is False:
            continue
        type_name = subject_type_name(row.get("accountTypeId"), type_names)
        if is_budget_type(type_name):
            continue
        vo = {
            "code": str(row.get("code") or "").strip(),
            "name": str(row.get("name") or "").strip(),
            "type": type_name,
            "balanceDirection": _direction(row.get("balanceDirection")),
        }
        aux = aux_categories(row)
        if aux:
            vo["auxiliaryAccounting"] = "/".join(dict.fromkeys(aux))
        # 目标账套是「开关 + 可选单位」两件事：开关单独传，单位只在数量核算时带
        if row.get("isCalcQuantity"):
            vo["quantityAccounting"] = True
            unit = str(row.get("unitName") or "").strip()
            if unit:
                vo["unit"] = unit
        # 外币科目必须声明币别，否则服务端收到「外币代码」分录也建不上（本地币不声明）
        currency = str(row.get("currencyCode") or "").strip()
        if row.get("isCalcMulti") and currency and row.get("isBaseCurrency") is not True:
            vo["currencyAccounting"] = currency
        out.append(vo)
    return out


def subject_aux_flags(rows: list[dict]) -> dict[str, dict]:
    """科目编码 -> {辅助核算类别列表, 是否数量, 是否外币}，凭证/期初清洗时判断要不要拉明细。"""
    out: dict[str, dict] = {}
    for row in rows:
        code = str(row.get("code") or "").strip()
        if not code:
            continue
        aux = aux_categories(row)
        out[code] = {
            "aux": aux,
            "quantity": bool(row.get("isCalcQuantity")),
            "currency": bool(row.get("isCalcMulti")),
        }
    return out


def needs_detail(entry: dict, code_flags: dict[str, dict]) -> bool:
    """分录是否需要拉凭证明细：数量/外币/辅助核算维度只在明细接口里返回，列表口径没有。"""
    code = entry_code(entry)
    flags = code_flags.get(code) or {}
    return bool(flags.get("quantity") or flags.get("currency") or flags.get("aux"))


def entry_code(entry: dict) -> str:
    """列表分录只给「编码 名称」，明细直接给 accountCode。"""
    code = str(entry.get("accountCode") or "").strip()
    if code:
        return code
    text = str(entry.get("accountCodeName") or "")
    match = re.match(r"^(\S+)\s+", text)
    return match.group(1) if match else text.strip()


def clean_balances(rows: list[dict], budget: set[str] | None = None,
                   subject_aux: dict[str, list[str]] | None = None,
                   warnings: list[str] | None = None) -> list[dict]:
    """期初余额行 -> 导入期初字段（服务端 BalanceInitiaJdyImportVo，英文键）。

    只取末级科目（父级由服务端汇总）；金额口径：
    beginAmount=启用期间期初，amountDr/amountCr=本年累计借/贷，yearBeginAmount=年初余额。

    辅助核算账套的 `kmqc/query` 会同时返回「科目汇总行 + 每条辅助维度行」（`isDetailData=true`），
    服务端按行插入期初（同一科目多行就重复计），所以有维度行的科目只发 `编码_辅助编码` 形式、
    汇总行跳过；维度编码缺失的维度行跳过并告警。
    """
    budget = budget or set()
    aux_order = subject_aux or {}
    warnings = warnings if warnings is not None else []
    detail_codes = {str(r.get("accountCode") or "").strip() for r in rows if r.get("isDetailData")}
    out, dropped_detail = [], 0
    for row in rows:
        if row.get("isEndNode") is False:
            continue
        code = str(row.get("accountCode") or "").strip()
        if code in budget:
            continue
        name = str(row.get("accountName") or "").strip()
        if row.get("isDetailData"):
            items = entry_aux_items(row, aux_order.get(code) or [])
            if not items:
                dropped_detail += 1
                continue
            code = f"{code}_{'_'.join(c for c, _ in items)}"
            name = f"{name}_{'_'.join(n for _, n in items)}"
        elif code in detail_codes:
            continue          # 已有辅助维度行，汇总行会重复计
        begin = num(row.get("beginAmount"))
        debit = num(row.get("amountDr"))
        credit = num(row.get("amountCr"))
        year_begin = num(row.get("yearBeginAmount"))
        if not (begin or debit or credit or year_begin):
            continue
        vo = {
            "code": code,
            "name": name,
            "balanceDirection": _direction(row.get("directionName") or row.get("direction")),
            "beginBalance": begin,
            "yearTotalDebit": debit,
            "yearTotalCredit": credit,
            "yearTotal": year_begin,
        }
        qty = num(row.get("beginQuantityDr")) or num(row.get("beginQuantity"))
        if qty:
            vo["beginQuantity"] = qty
        out.append(vo)
    if dropped_detail:
        warnings.append(f"{dropped_detail} 行辅助核算期初缺少维度编码，已跳过")
    return out


def voucher_no(doc: dict) -> str:
    """凭证字号「字-编号」：docCode 五位补零，导出口径去掉前导零（记-6）。"""
    word = re.sub(r"[\s\-_—－·]+", "", str(doc.get("docType") or "").strip()) or "记"
    try:
        number = int(str(doc.get("docCode") or 0))
    except (TypeError, ValueError):
        raw = str(doc.get("docCode") or "").strip()
        if raw:
            # 去前导零放在 f-string 外：Python 3.11 的 f-string 表达式里禁止反斜杠（PEP 701 才放开），
            # 写在里面会让 py3.11 直接 SyntaxError，打包时模块被静默丢弃。
            raw = re.sub(r"^0+(?=\d)", "", raw)
            return f"{word}-{raw}"
        return str(doc.get("docTypeAndCode") or word)
    return f"{word}-{number}"


def entry_aux_items(entry: dict, categories: list[str]) -> list[tuple[str, str]]:
    """分录辅助核算维度 -> [(编码, 名称)]，按科目声明的类别顺序取。"""
    items = []
    for category in categories:
        fields = AUX_ENTRY_FIELDS.get(category)
        if not fields:
            continue
        code = str(entry.get(fields[0]) or "").strip()
        name = str(entry.get(fields[1]) or "").strip()
        if code or name:
            items.append((code or name, name or code))
    return items


def clean_vouchers(docs: list[dict], details: dict[str, dict] | None = None,
                   warnings: list[str] | None = None, budget: set[str] | None = None,
                   skipped: list[str] | None = None,
                   subject_aux: dict[str, list[str]] | None = None) -> list[dict]:
    """凭证 -> 每分录一行的导入字段。

    docs 为列表接口返回的凭证（分录带摘要/科目/金额），details 为需要明细的凭证
    docId -> findById 结果。明细接口**只取维度**（数量/单价/外币/辅助核算）：
    实测同一张凭证连续两次 findById 金额会变（服务端异步重算），金额一律用列表口径，
    两次接口的分录顺序一致（都按 rowNo），因此按下标配对。
    """
    details = details or {}
    budget = budget or set()
    aux_order = subject_aux or {}
    warnings = warnings if warnings is not None else []
    out = []
    dropped = 0
    for doc in docs:
        no = voucher_no(doc)
        date = str(doc.get("voucherDate") or "").strip()[:10]
        detail = details.get(str(doc.get("docId")))
        list_lines = doc.get("entrys") or []
        detail_lines = (detail or {}).get("entrys") or []
        # 金额一律取列表口径（明细接口金额会异步重算），明细只补维度；
        # 两个接口都按 rowNo 排序，逐条比对科目编码，不一致就整张退回列表口径，避免静默错配
        aligned = bool(detail) and len(detail_lines) == len(list_lines) and all(
            str(de.get("accountCode") or "") == entry_code(le)
            for de, le in zip(detail_lines, list_lines)
        )
        if detail and not aligned:
            warnings.append(f"凭证 {no} 明细与列表口径不一致，已退回列表金额/科目（辅助/数量维度可能缺失）")
        pairs = list(zip(detail_lines, list_lines)) if aligned else [(None, le) for le in list_lines]
        kept = 0
        for dim_line, amount_line in pairs:
            if dim_line is not None:
                code = str(dim_line.get("accountCode") or "").strip()
                name = str(dim_line.get("accountGradeName") or dim_line.get("accountName") or "").strip()
                aux_items = entry_aux_items(dim_line, aux_order.get(code) or [])
                if aux_items:
                    subject = (f"{code}_{'_'.join(c for c, _ in aux_items)} "
                               f"{name}_{'_'.join(n for _, n in aux_items)}").strip()
                else:
                    subject = f"{code} {name}".strip()
            else:
                subject = str(amount_line.get("accountCodeName") or "").strip()
                code = entry_code(amount_line)
            if code in budget:
                dropped += 1
                continue
            kept += 1
            vo = {
                "凭证字号": no,
                "日期": date,
                "摘要": str((dim_line or amount_line).get("summary") or "").strip(),
                "科目": subject,
                "制单人": str(doc.get("creator") or ""),
                "审核人": str(doc.get("auditor") or ""),
            }
            debit = num(amount_line.get("amountDr"))
            credit = num(amount_line.get("amountCr"))
            if debit:
                vo["借方金额"] = debit
            else:
                vo["贷方金额"] = credit
            # 数量/外币维度只在明细里
            qty = num((dim_line or {}).get("quantity"))
            price = num((dim_line or {}).get("price"))
            if qty:
                vo["数量"] = qty
                if price:
                    vo["单价"] = price
            currency = str((dim_line or {}).get("currencyCode") or "").strip()
            if currency and currency.upper() not in ("RMB", "CNY"):
                # 服务端 VoucherJdyImportVo 的 @Alias 是「外币代码」/「币别」，写「币种」会被静默丢弃
                vo["外币代码"] = currency
                vo["币别"] = currency
                rate = num((dim_line or {}).get("exchangeRate"))
                if rate:
                    vo["汇率"] = rate
                orig = num((dim_line or {}).get("origAmountDr")) or num((dim_line or {}).get("origAmountCr"))
                if orig:
                    vo["原币金额"] = orig
            out.append(vo)
        if (detail_lines or list_lines) and not kept:
            if skipped is not None:
                skipped.append(no)
            continue
    if dropped:
        warnings.append(f"政府会计账套：已剔除预算会计分录 {dropped} 条")
    return out


def standard_from_report_name(name: str | None) -> str | None:
    """客户列表的报表类别名 -> 纷析云 AccountStandard 枚举名（列表页展示/预选）。"""
    text = str(name or "")
    if not text:
        return None
    if "政府" in text or "行政事业" in text:
        return "GOVERNMENT"
    if "民间非营利" in text or "非营利" in text:
        return "NONGOVERNMENTAL"
    if "农民" in text or "合作社" in text:
        return "FARMER"
    if "工会" in text:
        return "TRADE_UNION"
    if "小企业" in text:
        return "SMALL_BUSINESS"
    if "企业会计准则" in text:
        return "BUSINESS"
    return None


def standard_from_accounting_name(name: str | None) -> str | None:
    """账套 sysOrg.accountingStandards 枚举名 -> 纷析云 AccountStandard（比结构识别更精确）。"""
    text = str(name or "")
    if not text:
        return None
    if "政府" in text or "行政事业" in text:
        return "GOVERNMENT"
    if "非营利" in text:
        return "NONGOVERNMENTAL"
    if "农民" in text or "合作社" in text:
        return "FARMER"
    if "工会" in text:
        return "TRADE_UNION"
    if "小企业" in text:
        return "SMALL_BUSINESS"
    if "2019" in text:
        return "BUSINESS20191" if "未执行" in text else "BUSINESS20192"
    if "企业会计准则" in text:
        return "BUSINESS"
    return None


def vat_type_from_enum(value) -> str | None:
    """纳税人类型枚举 2000010001 一般 / 2000010002 小规模 -> 纷析云 vatType。"""
    text = str(value or "").strip()
    if text in ("2000010001", "generalTaxPayer"):
        return "COMMONLY"
    if text in ("2000010002", "smallScaleTaxPayer"):
        return "SMALL_SCALE"
    return None
