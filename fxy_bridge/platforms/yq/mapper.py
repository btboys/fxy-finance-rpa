"""亿企代账原始数据 -> 纷析云导入 DTO 的客户端清洗模块。

字段口径与精斗云/柠檬云/诺诺/金财一致（服务端按平台无关的清洗后数据建账）：
    科目：code/name/type/balanceDirection/auxiliaryAccounting/currencyAccounting/quantityAccounting/unit
    期初：code/name/balanceDirection/beginBalance/yearTotalDebit/yearTotalCredit/yearTotal
    凭证：每分录一行，中文键（服务端 VoucherJdyImportVo 的 @Alias 口径）

亿企代账的枚举口径：
    balanceDirection 1=借 -1=贷；科目类别 ass/lia/equ/cos/pro；
    凭证字号 doc.type + doc.number（number 为 001 形式，导出口径「记-1」）。
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from ...core.numbers import num

# 科目类别（finance-web-pc 科目编辑页枚举）
SUBJECT_TYPES = {
    "ass": "资产",
    "lia": "负债",
    "equ": "权益",
    "cos": "成本",
    "pro": "损益",
    "com": "共同",
    # 民间非营利组织会计制度
    "netAss": "净资产",
    "income": "收入",
    "expense": "费用",
}

# 辅助核算类别代码（前端常量 {c:客户, s:供应商, d:部门, e:员工, i:存货, p:项目}），
# 纷析云档案里「员工」叫「职员」，这里归一。
AUX_TYPES = {"c": "客户", "s": "供应商", "d": "部门", "e": "职员", "i": "存货", "p": "项目"}

_DIRECTION = {1: "借", -1: "贷"}


def _direction(value) -> str:
    text = str(value or "").strip()
    if text in ("借", "贷"):
        return text
    try:
        return _DIRECTION.get(int(text), "借")
    except (TypeError, ValueError):
        return "借"


def _num(value) -> float:
    return num(value)


def _dec(value) -> Decimal:
    """金额运算用 Decimal（禁止 float 做金额加减乘除）；非法/空值按 0。"""
    try:
        return Decimal(str(value).strip() or "0")
    except (InvalidOperation, ValueError, AttributeError):
        return Decimal("0")


def _dec_money(value: Decimal) -> float:
    """Decimal 计算结果转 JSON 数值（仅在序列化边界转一次）。"""
    return float(value)


def _dec_round2(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def subject_type_name(code) -> str:
    text = str(code or "").strip()
    return SUBJECT_TYPES.get(text, "损益")


def aux_categories(row: dict) -> list[str]:
    """科目启用的辅助核算类别（顺序即凭证/期初「科目_辅助编码」的拼接顺序）。"""
    codes = row.get("auxiliaryTypes")
    if not isinstance(codes, list) or not codes:
        codes = [s for s in re.split(r"[,，/|]", str(row.get("assistantType") or "")) if s.strip()]
    out = []
    for raw in codes:
        code = str(raw or "").strip()
        if not code:
            continue
        name = AUX_TYPES.get(code, code)
        if name not in out:
            out.append(name)
    return out


def _currency_codes(row: dict) -> list[str]:
    codes = row.get("fcurCodes")
    if isinstance(codes, list) and codes:
        raw = [str(c or "").strip() for c in codes]
    else:
        raw = [str(row.get("fcurCode") or "").strip()]
    out = []
    for code in raw:
        if code and code.upper() not in ("CNY", "RMB") and code not in out:
            out.append(code)
    return out


def clean_subjects(rows: list[dict], warnings: list[str] | None = None) -> list[dict]:
    """科目行 -> 导入科目字段。"""
    warnings = warnings if warnings is not None else []
    out = []
    unknown_types = set()
    for row in rows:
        code = str(row.get("code") or "").strip()
        if not code:
            continue
        type_code = str(row.get("type") or "").strip()
        if type_code and type_code not in SUBJECT_TYPES:
            unknown_types.add(type_code)
        vo = {
            "code": code,
            "name": str(row.get("name") or "").strip(),
            "type": subject_type_name(type_code),
            "balanceDirection": _direction(row.get("direction")),
        }
        aux = aux_categories(row)
        if aux:
            vo["auxiliaryAccounting"] = "/".join(aux)
        if row.get("useQuantity") is True or row.get("logicalUseQuantity") is True:
            vo["quantityAccounting"] = True
            unit = str(row.get("unit") or "").strip()
            if unit:
                vo["unit"] = unit
        if row.get("useFcur") is True:
            currencies = _currency_codes(row)
            if currencies:
                vo["currencyAccounting"] = "/".join(currencies)
        out.append(vo)
    if unknown_types:
        warnings.append(f"存在未知科目类别 {','.join(sorted(unknown_types))}，已按损益处理")
    return out


def subject_aux_flags(rows: list[dict]) -> dict[str, dict]:
    """科目编码 -> {aux: [辅助类别名...]}，凭证清洗时取各科目的辅助核算类别顺序。"""
    out: dict[str, dict] = {}
    for row in rows:
        code = str(row.get("code") or "").strip()
        if code:
            out[code] = {"aux": aux_categories(row)}
    return out


def _year_total(holder: dict, direction: str) -> float:
    """年初余额（按科目方向取正数）：yearBeginDebit - yearBeginCredit（贷方科目反向）。"""
    debit = _dec(holder.get("yearBeginDebit"))
    credit = _dec(holder.get("yearBeginCredit"))
    return _dec_money(credit - debit if direction == "贷" else debit - credit)


def _balance_vo(code: str, name: str, direction: str, holder: dict) -> dict:
    vo = {
        "code": code,
        "name": name,
        "balanceDirection": direction,
        "beginBalance": _num(holder.get("openingBalance")),
        "yearTotalDebit": _num(holder.get("debitTotal")),
        "yearTotalCredit": _num(holder.get("creditTotal")),
        "yearTotal": _year_total(holder, direction),
    }
    # 存货辅助核算行带数量/外币字段（openingBalanceQuantity / openingBalanceFcur ...）
    qty = _num(holder.get("openingBalanceQuantity"))
    if qty:
        vo["beginQuantity"] = qty
        debit_q = _num(holder.get("debitTotalQuantity"))
        credit_q = _num(holder.get("creditTotalQuantity"))
        if debit_q:
            vo["yearTotalDebitQuantity"] = debit_q
        if credit_q:
            vo["yearTotalCreditQuantity"] = credit_q
    currency = str(holder.get("fcurCode") or "").strip()
    if currency and currency.upper() not in ("CNY", "RMB"):
        vo["currency"] = currency
        vo["originalCurrency"] = _num(holder.get("openingBalanceFcur"))
    return vo


def _has_balance(holder: dict) -> bool:
    keys = ("openingBalance", "debitTotal", "creditTotal", "yearBeginDebit", "yearBeginCredit")
    return any(_num(holder.get(k)) for k in keys)


def clean_balances(
    rows: list[dict],
    aux_rows: list[dict] | None = None,
    fcur_rows: list[dict] | None = None,
    warnings: list[str] | None = None,
) -> list[dict]:
    """期初余额 -> 导入期初字段（服务端 BalanceInitiaJdyImportVo，英文键）。

    来源口径：
      - openingBalance/all 每行一个科目，嵌套 openingBalance：openingBalance=启用期初、
        debitTotal/creditTotal=本年累计借/贷、yearBeginDebit/Credit=年初余额；
      - openingBalance/correspondence：辅助核算科目既有「科目汇总行」也有各辅助项行
        （assistantCode/assistantName）。有非零辅助项行时按 `编码_辅助编码 名称_辅助名称`
        输出维度行并跳过汇总行；辅助项行全为零时退回科目汇总行，避免丢总数；
      - openingBalance/fcur：外币科目的外币维度行（foreignCurrencyCode + *Fcur 原币金额）。
    只取末级科目；父级由服务端汇总。
    """
    aux_rows = aux_rows or []
    fcur_rows = fcur_rows or []
    warnings = warnings if warnings is not None else []
    aux_by_code: dict[str, list[dict]] = {}
    for row in aux_rows:
        code = str(row.get("accountTitleCode") or "").strip()
        if code and str(row.get("assistantCode") or "").strip():
            aux_by_code.setdefault(code, []).append(row)
    fcur_by_code: dict[str, list[dict]] = {}
    for row in fcur_rows:
        code = str(row.get("accountTitleCode") or "").strip()
        if code and _has_balance(row):
            fcur_by_code.setdefault(code, []).append(row)

    out: list[dict] = []
    for row in rows:
        if row.get("last") is False:
            continue
        code = str(row.get("code") or "").strip()
        if not code:
            continue
        name = str(row.get("name") or "").strip()
        holder = row.get("openingBalance") or None

        aux_items = aux_by_code.get(code) or []
        aux_nonzero = [a for a in aux_items if _has_balance(a)]
        if aux_nonzero:
            categories = aux_categories(row)
            if len(categories) > 1:
                warnings.append(f"科目 {code} {name} 为多辅助维度组合期初，暂不迁移")
            else:
                for a in aux_nonzero:
                    direction = _direction(a.get("direction") or row.get("direction"))
                    aux_code = str(a.get("assistantCode") or "").strip()
                    aux_name = str(a.get("assistantName") or "").strip()
                    vo = _balance_vo(f"{code}_{aux_code}", f"{name}_{aux_name}".strip("_"),
                                     direction, a)
                    out.append(vo)
                for fr in fcur_by_code.get(code) or []:
                    _append_fcur(out, fr, code, name, row)
                continue

        if holder and _has_balance(holder):
            out.append(_balance_vo(code, name, _direction(holder.get("direction") or row.get("direction")), holder))
        for fr in fcur_by_code.get(code) or []:
            _append_fcur(out, fr, code, name, row)
    return out


def _append_fcur(out: list[dict], row: dict, code: str, name: str, title: dict) -> None:
    currency = str(row.get("foreignCurrencyCode") or "").strip()
    if not currency:
        return
    direction = _direction(row.get("direction") or title.get("direction"))
    vo = _balance_vo(code, name, direction, row)
    vo["currency"] = currency
    vo["originalCurrency"] = _num(row.get("openingBalanceFcur"))
    out.append(vo)


def voucher_no(doc: dict) -> str:
    """凭证字号「字-编号」：type=记/收/付/转，number=001 -> 记-1（去前导零）。"""
    word = re.sub(r"[\s\-_—－·]+", "", str(doc.get("type") or "").strip()) or "记"
    raw = str(doc.get("number") or "").strip()
    if raw.isdigit():
        return f"{word}-{int(raw)}"
    return f"{word}-{raw}" if raw else word


def _compact_period(value) -> str:
    text = str(value or "").strip()
    if len(text) == 6 and text.isdigit():
        return text
    if len(text) >= 7 and text[:4].isdigit() and text[4] in "-/":
        digits = text[5:7]
        if digits.isdigit():
            return text[:4] + digits
    return ""


def _normalize_voucher_no(value) -> str:
    """凭证字号文本归一为「字-编号」：记-001/记 1/记1号/202512 记-1 -> 记-1。"""
    text = str(value or "").strip()
    if not text:
        return ""
    m = re.match(r"^([^\d]+?)[\s\-_—－·]*0*(\d+)\s*号?$", text)
    if m:
        word = re.sub(r"[\s\-_—－·]+", "", m.group(1)) or "记"
        return f"{word}-{int(m.group(2))}"
    if text.isdigit():
        return f"记-{int(text)}"
    return text


def _split_voucher_text(value) -> tuple[str | None, str | None]:
    """「202512 记-1」/「记-1」-> (YYYYMM | None, 记-1)。"""
    text = str(value or "").strip()
    if not text:
        return None, None
    period = None
    parts = text.split(None, 1)
    if len(parts) == 2 and len(parts[0]) == 6 and parts[0].isdigit():
        period, text = parts[0], parts[1].strip()
    elif len(text) > 7 and text[:6].isdigit() and text[6] in "-_ ":
        period, text = text[:6], text[7:].strip()
    number = _normalize_voucher_no(text)
    return period, number or None


def voucher_index_from_docs(docs: list[dict] | None) -> tuple[dict[str, tuple[str, str]], dict[str, list[str]]]:
    """源凭证列表 -> ({voucherId: (YYYYMM, 记-N)}, {记-N: [YYYYMM...]})。"""
    by_id: dict[str, tuple[str, str]] = {}
    periods_by_no: dict[str, list[str]] = {}
    for doc in docs or []:
        period = _compact_period(doc.get("accountPeriod") or doc.get("journalDate"))
        number = voucher_no(doc)
        doc_id = doc.get("id")
        if doc_id is not None and period:
            by_id[str(doc_id)] = (period, number)
        if period:
            periods_by_no.setdefault(number, []).append(period)
    return by_id, periods_by_no


def resolve_voucher_ref(row: dict, voucher_index: dict[str, tuple[str, str]] | None = None,
                        periods_by_no: dict[str, list[str]] | None = None,
                        use_document_code: bool = True) -> tuple[str | None, str | None]:
    """从发票/日记账/费用单据行解析关联凭证 (YYYYMM, 字-编号)。"""
    index = voucher_index or {}
    periods_by_no = periods_by_no or {}
    for key in ("documentId", "voucherId", "accountDocumentId", "voucherDocumentId"):
        value = row.get(key)
        if value is not None and str(value).strip() not in ("", "0", "None", "null"):
            hit = index.get(str(value).strip())
            if hit and hit[0] and hit[1]:
                return hit
    # 显式期间 + 凭证号（日记账 documentPeriod/documentViewNumber）
    period = _compact_period(row.get("documentPeriod") or row.get("voucherPeriod") or row.get("period"))
    number = _normalize_voucher_no(row.get("documentViewNumber") or row.get("voucherNo"))
    if not number:
        text = row.get("accountDocumentNumber") or row.get("voucherNumber")
        if not text and use_document_code:
            text = row.get("documentCode")
        text_period, number = _split_voucher_text(text)
        period = period or text_period
    if number:
        if not period and periods_by_no.get(number):
            periods = list(dict.fromkeys(periods_by_no[number]))
            if len(periods) == 1:
                period = periods[0]
        if period and number:
            return period, number
    return None, None


def attach_voucher_links(rows: list[dict], vouchers: list[dict] | None,
                         use_document_code: bool = True) -> None:
    """把发票/日记账/费用单据行关联到源凭证（补 _voucherPeriod/_voucherNo）。

    费用单据的 documentCode 是单据号（BX-...），不是凭证号，传 use_document_code=False。
    """
    by_id, periods_by_no = voucher_index_from_docs(vouchers)
    for row in rows or []:
        period, number = resolve_voucher_ref(row, by_id, periods_by_no, use_document_code)
        if period and number:
            row["_voucherPeriod"] = period
            row["_voucherNo"] = number


def entry_aux_items(entry: dict, categories: list[str]) -> list[tuple[str, str, str]]:
    """分录辅助核算维度 -> [(类别, 编码, 名称)]，按科目声明的类别顺序排列。

    单辅助模式在分录上给 assistantType/assistantCode/assistantName；
    多辅助模式（enableMultiAuxiliary）还会给 auxiliaryItemDTOS/auxiliaryItems 列表。
    """
    items: list[tuple[str, str, str]] = []
    raw_items = entry.get("auxiliaryItemDTOS") or entry.get("auxiliaryItems") or []
    if isinstance(raw_items, list) and raw_items:
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            type_code = str(item.get("auxiliaryType") or item.get("assistantType") or item.get("type") or "").strip()
            code = str(item.get("code") or item.get("assistantCode") or "").strip()
            name = str(item.get("name") or item.get("assistantName") or "").strip()
            if code or name:
                items.append((AUX_TYPES.get(type_code, type_code), code or name, name or code))
    else:
        type_code = str(entry.get("assistantType") or "").strip()
        code = str(entry.get("assistantCode") or "").strip()
        name = str(entry.get("assistantName") or "").strip()
        if type_code or code or name:
            items.append((AUX_TYPES.get(type_code, type_code), code or name, name or code))
    if not items:
        return []
    if categories:
        order = {c: i for i, c in enumerate(categories)}
        items.sort(key=lambda it: order.get(it[0], len(order)))
    return items


def _subject_title(code: str, name: str, items: list[tuple[str, str, str]]) -> str:
    if items:
        codes = "_".join(c for _, c, _ in items)
        names = "_".join(n for _, _, n in items)
        return f"{code}_{codes} {name}_{names}".strip()
    return f"{code} {name}".strip()


def clean_vouchers(
    docs: list[dict],
    subject_aux: dict[str, list[str]] | None = None,
    warnings: list[str] | None = None,
) -> list[dict]:
    """凭证（documentList 的 doc 含 entryDtoList）-> 每分录一行的导入凭证字段。"""
    subject_aux = subject_aux or {}
    warnings = warnings if warnings is not None else []
    out: list[dict] = []
    for doc in docs:
        no = voucher_no(doc)
        date = str(doc.get("journalDate") or "").strip()[:10]
        maker = str(doc.get("makerName") or "")
        checker = str(doc.get("checkerName") or "")
        for entry in doc.get("entryDtoList") or []:
            code = str(entry.get("accountTitleCode") or "").strip()
            name = str(entry.get("fullName") or entry.get("accountTitleName") or "").strip()
            if not code:
                warnings.append(f"凭证 {no} 存在缺少科目编码的分录，已跳过")
                continue
            categories = subject_aux.get(code) or []
            aux_items = entry_aux_items(entry, categories)
            if categories and not aux_items:
                warnings.append(f"凭证 {no} 科目 {code} 缺少辅助核算维度")
            vo = {
                "凭证字号": no,
                "日期": date,
                "摘要": str(entry.get("summary") or "").strip(),
                "科目": _subject_title(code, name, aux_items),
                "制单人": maker,
                "审核人": checker,
            }
            debit = _num(entry.get("debitAmount"))
            credit = _num(entry.get("creditAmount"))
            if debit:
                vo["借方金额"] = debit
            else:
                vo["贷方金额"] = credit

            qty = _num(entry.get("debitAmountQ")) or _num(entry.get("creditAmountQ"))
            price = _num(entry.get("unitPrice"))
            if qty:
                vo["数量"] = qty
                if price:
                    vo["单价"] = price

            currency = str(entry.get("fcurCode") or "").strip()
            if currency and currency.upper() not in ("CNY", "RMB"):
                vo["外币代码"] = currency
                vo["币别"] = currency
                rate = _num(entry.get("exchangeRate"))
                if rate:
                    vo["汇率"] = rate
                orig = _num(entry.get("debitAmountF")) or _num(entry.get("creditAmountF"))
                if orig:
                    vo["原币金额"] = orig
            out.append(vo)
    return out


def standard_from_system_name(name: str | None) -> str | None:
    """账套 systemAccountName -> 纷析云 AccountStandard 枚举名。"""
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
    if "2019" in text and "企业会计准则" in text:
        return "BUSINESS20191" if "未执行" in text else "BUSINESS20192"
    if "企业会计准则" in text:
        return "BUSINESS"
    return None


def vat_type_from_tax_type(value) -> str | None:
    """客户列表 taxType：1=一般纳税人 / 2=小规模纳税人 -> 纷析云 vatType。"""
    text = str(value or "").strip()
    if text == "1":
        return "COMMONLY"
    if text == "2":
        return "SMALL_SCALE"
    return None


# ---------------------------------------------------------------------------
# 发票模块（invoice-center-front /invoiceweb/invoice/*）
# ---------------------------------------------------------------------------

# 17dz 票种 code -> 纷析云 newCategory 名称（来源票种字典，按方向分开）
OUTPUT_INVOICE_CATEGORIES = {
    "0": "增值税专用发票",
    "1": "增值税普通发票",
    "2": "无票收入",
    "3": "其他普通发票",
    "5": "机动车销售统一发票",
    "6": "税务代开",
    "7": "通用机打发票",
    "8": "增值税电子普通发票",
    "9": "增值税普通发票（卷式）",
    "10": "增值税电子专用发票",
    "11": "区块链电子发票",
    "15": "二手车销售统一发票",
    "31": "数电票（增值税专用发票）",
    "32": "数电票（普通发票）",
    "51": "数电票（铁路电子客票）",
    "71": "数电票（航空运输电子客票行程单）",
    "75": "数电票（通行费发票）",
    "83": "数电票（机动车销售统一发票）",
    "84": "数电票（二手车销售统一发票）",
}
INPUT_INVOICE_CATEGORIES = {
    "0": "增值税专用发票",
    "1": "机动车销售统一发票",
    "2": "海关进口增值税专用缴款书",
    "3": "农产品收购发票",
    "4": "农产品销售发票",
    "5": "代扣代缴税收缴款凭证",
    "6": "增值税普通发票",
    "7": "通行费发票",
    "8": "增值税电子普通发票",
    "9": "增值税普通发票（卷式）",
    "10": "二手车销售统一发票",
    "12": "通用机打发票",
    "21": "通行费电子发票",
    "22": "税务机关代开",
    "23": "旅客运输服务发票",
    "25": "区块链电子发票",
    "26": "增值税电子专用发票",
    "31": "数电票（增值税专用发票）",
    "32": "数电票（普通发票）",
    "51": "数电票（铁路电子客票）",
    "71": "数电票（航空运输电子客票行程单）",
    "75": "数电票（通行费发票）",
    "83": "数电票（机动车销售统一发票）",
    "84": "数电票（二手车销售统一发票）",
}


def _invoice_state(row: dict) -> str:
    """17dz 发票状态 -> 服务端 InvoiceState 认识的取值（正常/作废/已红冲-全额/已红冲-部分）。"""
    status = str(row.get("invoiceStatus") if row.get("invoiceStatus") is not None else "").strip()
    if str(row.get("invalid")).lower() == "true" or str(row.get("exitInvoice")) in ("1", "true"):
        return "作废"
    if status in ("2", "7", "8"):
        return "已红冲-全额"
    if status in ("5", "9"):
        return "已红冲-部分"
    if status in ("3", "4"):
        return "作废"
    return "正常"


def _invoice_items(row: dict) -> list[dict]:
    raw_items = row.get("_items") or row.get("cargoBaseVOList") or row.get("cargoBaseDTOList") or []
    items: list[dict] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("cargoName") or "").strip()
        if not name:
            continue
        item = {
            "goodsName": name,
            "amount": _num(raw.get("amount", raw.get("price"))),
            "tax": _num(raw.get("taxPrice")),
        }
        spec = str(raw.get("spec") if raw.get("spec") is not None else raw.get("specification") or "").strip()
        if spec:
            item["specification"] = spec
        unit = str(raw.get("unit") or "").strip()
        if unit:
            item["unit"] = unit
        qty = raw.get("quantity")
        if qty in (None, ""):
            try:
                price = _num(raw.get("price"))
                amount = _num(raw.get("amount"))
                # 数量 = 金额 / 单价（来源明细拿不到 quantity 时兜底，仅当能整除/合理时）
                qty = round(amount / price, 6) if price else None
            except ZeroDivisionError:
                qty = None
        if qty not in (None, ""):
            item["quantity"] = _num(qty)
        rate = raw.get("taxRate")
        if rate not in (None, ""):
            val = _num(rate)
            # 来源明细小数口径 0.13；服务端发票明细的 taxRate 是百分数（13），≤1 时换算
            item["taxRate"] = round(val * 100, 4) if 0 < val <= 1 else val
        items.append(item)
    return items


def clean_invoices(rows: list[dict]) -> list[dict]:
    """发票行（销项/进项/进项普票）-> 服务端 InvoiceJdyImportVo 字段（英文键）。

    rows 可带客户端补充的 `_direction`（OUT/IN）、`_items`（详情接口返回的货物明细）。
    """
    out: list[dict] = []
    for row in rows:
        direction = str(row.get("_direction") or "").upper()
        if direction not in ("IN", "OUT"):
            direction = "IN" if row.get("suplierName") is not None or row.get("suplierTax") is not None else "OUT"
        number = str(row.get("invoiceNumber") or "").strip()
        date = str(row.get("bizDate") or "").strip()[:10]
        if not number or not date:
            continue
        category_code = str(row.get("invoiceClass") or "").strip()
        category = (OUTPUT_INVOICE_CATEGORIES if direction == "OUT" else INPUT_INVOICE_CATEGORIES).get(category_code)
        tax = _dec(row.get("taxPrice"))
        total = _dec(row.get("totalPrice"))
        excluded = _dec(row.get("cargoPrice"))
        if not excluded and total:
            excluded = max(total - tax, Decimal("0"))
        if not total and excluded:
            total = excluded + tax
        vo = {
            "type": direction,
            "feature": 1 if direction == "OUT" else 2,
            "state": _invoice_state(row),
            "tradeDate": date,
            "invoiceNumber": number,
            "customerName": str((row.get("buyerName") if direction == "OUT" else row.get("suplierName")) or "").strip(),
            "creditCode": str((row.get("buyerTaxpayerCode") if direction == "OUT" else row.get("suplierTax")) or "").strip(),
            "taxAmountExcluded": _dec_money(excluded),
            "taxAmount": _dec_money(tax),
            "amount": _dec_money(total),
        }
        if category:
            vo["newCategory"] = category
        code = str(row.get("invoiceCode") or "").strip()
        if code and code != "--":
            vo["invoiceCode"] = code
        remark = str(row.get("remark") or "").strip()
        if remark:
            vo["remark"] = remark
        items = _invoice_items(row)
        if items:
            vo["items"] = items
        period, voucher = _resolve_row_voucher(row)
        if period and voucher:
            vo["voucherPeriod"] = period
            vo["voucherNo"] = voucher
        out.append(vo)
    return out


def _resolve_row_voucher(row: dict, use_document_code: bool = True) -> tuple[str | None, str | None]:
    period = _compact_period(row.get("_voucherPeriod"))
    number = _normalize_voucher_no(row.get("_voucherNo"))
    if period and number:
        return period, number
    period, number = resolve_voucher_ref(row, use_document_code=use_document_code)
    if period and number:
        return period, number
    text = row.get("accountDocumentNumber") or (row.get("documentCode") if use_document_code else None)
    text_period, number = _split_voucher_text(text)
    return text_period, number


# ---------------------------------------------------------------------------
# 费用单据模块（financeweb /expense/document/*）
# ---------------------------------------------------------------------------

def clean_expenses(rows: list[dict], warnings: list[str] | None = None) -> list[dict]:
    """费用单据 documentDTO -> 服务端 ExpenseJdyImportVo 字段（英文键）。

    来源字段：documentCode/businessDate/summary/beneficiaryTypeId/beneficiary/
    totalAmount(不含税)/totalTaxAmount(税额)/totalPriceAndTax(价税合计)/
    detailList[{expensesProjectId, description, amount, taxAmount}]/accountDocumentNumber。
    """
    warnings = warnings if warnings is not None else []
    out: list[dict] = []
    for doc in rows:
        number = str(doc.get("documentCode") or "").strip()
        date = str(doc.get("businessDate") or "").strip()[:10]
        total = _dec(doc.get("totalPriceAndTax"))
        if not total:
            total = _dec(doc.get("totalAmount")) + _dec(doc.get("totalTaxAmount"))
        if not number or not date or total <= 0:
            if number or date:
                warnings.append(f"费用单据 {number or '(无单号)'} 缺少单号/日期/金额，已跳过")
            continue
        projects = doc.get("_projectNames") or {}
        details = [d for d in doc.get("detailList") or [] if isinstance(d, dict)]
        first = next((d for d in details if str(d.get("expensesProjectId") or "").strip()), {})
        project_id = str(first.get("expensesProjectId") or "").strip()
        expense_type = projects.get(project_id) or str(first.get("expenseProjectName") or "").strip()
        settlement_id = str(doc.get("beneficiaryTypeId") or "").strip()
        settlement = (doc.get("_settlementNames") or {}).get(settlement_id) or str(doc.get("beneficiaryTypeName") or "").strip()
        descriptions = [str(d.get("description") or "").strip() for d in details if str(d.get("description") or "").strip()]
        reason = str(doc.get("summary") or "").strip() or (descriptions[0] if descriptions else "费用单据")
        tax = min(max(_dec(doc.get("totalTaxAmount")), Decimal("0")), total)
        vo = {
            "billNumber": number,
            "billDate": date,
            "reason": reason,
            "amountIncludingTax": _dec_money(total),
            "deductibleTax": _dec_money(tax),
        }
        if expense_type:
            vo["expenseTypeName"] = expense_type
        if settlement:
            vo["expenseSettlementName"] = settlement
        notes = []
        if doc.get("beneficiary") and str(doc.get("beneficiary")).strip():
            notes.append(f"收款方：{str(doc.get('beneficiary')).strip()}")
        notes.extend(descriptions)
        if notes:
            vo["note"] = "；".join(dict.fromkeys(notes))
        period, voucher = _resolve_row_voucher(doc, use_document_code=False)
        if period and voucher:
            vo["voucherPeriod"] = period
            vo["voucherNo"] = voucher
        out.append(vo)
    return out


# ---------------------------------------------------------------------------
# 出纳账户 / 日记账模块（/erp/cashier/*）
# ---------------------------------------------------------------------------

CURRENCY_CODES = {
    "人民币": "CNY",
    "美元": "USD",
    "欧元": "EUR",
    "港元": "HKD",
    "港币": "HKD",
    "英镑": "GBP",
    "日元": "JPY",
    "澳元": "AUD",
    "加元": "CAD",
    "外币": "USD",
}


def _currency_code(value) -> str:
    text = str(value or "").strip()
    if not text:
        return "CNY"
    if text.upper() in CURRENCY_CODES.values():
        return text.upper()
    mapped = CURRENCY_CODES.get(text)
    if mapped:
        return mapped
    return text.upper() if text.isascii() else "CNY"


def _cashier_account_type(type_code: str) -> str:
    """17dz 出纳账户类型：b=银行存款，其余（c 等）=现金。"""
    return "银行存款" if str(type_code or "").strip() == "b" else "现金"


def _import_account_code(type_name: str, code: str) -> str:
    """目标新账套自带「银行存款 001 中国银行」「现金 001 现金」，来源 001 会被当已存在账户跳过；
    这里把来源 001 改成 001-1 新建，流水按同一编码回链。"""
    code = str(code or "").strip()
    return "001-1" if code == "001" else code


def clean_cashier_accounts(rows: list[dict], opening_by_code: dict | None = None) -> list[dict]:
    """出纳账户 -> 服务端 CashierAccountJdyImportVo 字段。

    rows 来自 bankAccount/query + cashAccount/query（客户端已补 `_type_code` b/c）；
    opening_by_code 为期初余额行（按 (accountType, code) 索引）。
    """
    opening_by_code = opening_by_code or {}
    out: list[dict] = []
    for row in rows:
        code = str(row.get("code") or "").strip()
        name = str(row.get("name") or "").strip()
        if not code or not name:
            continue
        type_code = str(row.get("_type_code") or row.get("type") or "b").strip()
        type_name = _cashier_account_type(type_code)
        opening = opening_by_code.get((type_code, code), opening_by_code.get(code)) or 0.0
        vo = {
            "code": _import_account_code(type_name, code),
            "name": name,
            "type": type_name,
            "currency": _currency_code(row.get("currency")),
            "beginBalance": _num(opening),
        }
        card = str(row.get("account") or "").strip()
        if card:
            vo["cardNumber"] = card
        subject_code = str(row.get("titleCode") or "").strip()
        if subject_code:
            vo["subjectCode"] = subject_code
        out.append(vo)
    return out


def clean_journals(rows: list[dict], accounts: list[dict] | None = None) -> list[dict]:
    """日记账流水 -> 服务端 JournalJdyImportVo 字段。

    来源 v2/query 字段：tradeDate/number/summary/incomeAmount/expenseAmount/
    oppositeTitleCode/oppositeAccountName/documentPeriod/documentViewNumber。
    """
    account_by_id = {str(a.get("id")): a for a in (accounts or [])}
    out: list[dict] = []
    for row in rows:
        date = str(row.get("tradeDate") or "").strip()[:10]
        if not date:
            continue
        income = _num(row.get("incomeAmount"))
        expense = _num(row.get("expenseAmount"))
        if not (income or expense):
            continue
        account = account_by_id.get(str(row.get("accountId") or "")) or {}
        type_code = str(row.get("_accountType") or account.get("_type_code") or account.get("type") or "b")
        code = str(row.get("accountCode") or account.get("code") or "").strip()
        if not code:
            continue
        account_type = _cashier_account_type(type_code)
        vo = {
            "accountCode": _import_account_code(account_type, code),
            "accountType": account_type,
            "billDate": date,
            "digest": str(row.get("summary") or "").strip(),
        }
        if income:
            vo["debit"] = income
        if expense:
            vo["credit"] = expense
        remark = str(row.get("remark") or "").strip()
        if remark:
            vo["remark"] = remark
        serial = str(row.get("number") or "").strip()
        if serial:
            vo["bankSerialNumber"] = serial[:64]
        opposite_code = str(row.get("oppositeTitleCode") or "").strip()
        if opposite_code:
            vo["oppositeSubjectCode"] = opposite_code
        opposite_name = str(row.get("oppositeAccountName") or "").strip()
        if opposite_name:
            vo["oppositeAccountName"] = opposite_name
        period, number = _resolve_row_voucher(row)
        if period and number:
            vo["voucherPeriod"] = period
            vo["voucherNo"] = number
        fcur = _num(row.get("incomeFcurAmount")) or _num(row.get("expenseFcurAmount"))
        if fcur and row.get("fcurCode"):
            vo["originalAmount"] = fcur
        out.append(vo)
    return out


# ---------------------------------------------------------------------------
# 固定资产模块（v3 接口 /erp/v3/card/*）
# ---------------------------------------------------------------------------

def asset_type_key(type_code: str, category_code: str) -> str:
    """资产类别编码：17dz 三类资产各自从 01 编号，加了 typeCode 前缀避免目标账套内撞码。"""
    tc = str(type_code or "").strip() or "01"
    cc = str(category_code or "").strip()
    return cc if tc == "01" else f"{tc}_{cc}"


def clean_asset_types(categories: list[dict]) -> list[dict]:
    """资产类别（v3 getAssetsCategoryList 已摊平，含 _typeCode）-> 服务端 AssetTypeJdyImportVo 字段。"""
    out: list[dict] = []
    seen: set[str] = set()
    for row in categories:
        type_code = str(row.get("_typeCode") or row.get("typeCode") or "01").strip()
        code = str(row.get("code") or "").strip()
        name = str(row.get("name") or "").strip()
        if not code or not name:
            continue
        key = asset_type_key(type_code, code)
        if key in seen:
            continue
        seen.add(key)
        vo = {
            "code": key,
            "name": name,
            "depreciationMethod": "平均年限法",
            "residualRate": 0.0,
        }
        months = row.get("usageMonth")
        if months not in (None, ""):
            try:
                vo["useMonth"] = int(months)
            except (TypeError, ValueError):
                pass
        out.append(vo)
    return out


def _subject_code_from_fullname(value) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return text.split(" ", 1)[0].split("_", 1)[0].strip()


def _asset_year_depreciation(start_period: str, entry_period: str, use_month: int, monthly: float) -> float:
    ey, em = int(entry_period[:4]), int(entry_period[4:6])
    sy, sm = int(start_period[:4]), int(start_period[4:6])
    if sy < ey:
        months = min(use_month, em - 1)
    elif sy == ey:
        months = min(use_month, max(0, em - sm))
    else:
        months = 0
    return _dec_round2(_dec(monthly) * Decimal(max(0, months)))


def clean_assets(cards: list[dict], categories: list[dict], departments: list[dict],
                 change_rules: list[dict], entry_period: str, warnings: list[str] | None = None) -> list[dict]:
    """v3 资产卡片 -> 服务端 AssetsImportVo 字段（英文键）。

    entry_period = 账套当前会计期间 YYYYMM；卡片 class 期初折旧按累计折旧/月折旧折算已折旧月份；
    后续由纷析云按月续提。
    """
    warnings = warnings if warnings is not None else []
    entry_period = str(entry_period or "").replace("-", "")
    if len(entry_period) != 6:
        return []
    dept_by_id = {str(d.get("id")): d for d in departments or []}
    rule_by_id = {str(r.get("strId")): r for r in change_rules or []}
    entry_date = f"{entry_period[:4]}-{entry_period[4:6]}-01"
    out: list[dict] = []
    missing_dept = 0
    for card in cards:
        number = str(card.get("number") or "").strip()
        name = str(card.get("name") or "").strip()
        if not number or not name:
            continue
        type_code = str(card.get("typeCode") or card.get("_typeCode") or "01").strip()
        category_code = str(card.get("categoryCode") or "").strip()
        if not category_code:
            warnings.append(f"固定资产 {number} {name} 缺少资产类别，已跳过")
            continue
        assets_type = asset_type_key(type_code, category_code)
        dept = dept_by_id.get(str(card.get("departmentId") or ""))
        if not dept:
            # 目标资产导入要求部门编码非空；来源允许卡片不填部门，统一归入默认部门
            missing_dept += 1
            dept_code, dept_name = "00001", "未分配部门"
        else:
            dept_code = str(dept.get("code") or "").strip()
            dept_name = str(dept.get("name") or "").strip()
        start_period = str(card.get("activatePeriod") or "").strip()
        if len(start_period) != 6:
            warnings.append(f"固定资产 {number} {name} 缺少开始使用月份，已跳过")
            continue
        assets_subject = _subject_code_from_fullname(card.get("assetsTitleCodeWithFullName"))
        depr_subject = _subject_code_from_fullname(card.get("accumulatedDepreciationTitleCodeWithFullName"))
        if not assets_subject or not depr_subject:
            warnings.append(f"固定资产 {number} {name} 缺少资产/累计折旧科目，已跳过")
            continue
        rule = rule_by_id.get(str(card.get("changeRuleId") or "")) or {}
        detail = str(rule.get("detailName") or card.get("changeRuleName") or "").strip()
        if "工程转入" in detail:
            add_type = "在建工程转入"
        elif "购进" in detail:
            add_type = "购入"
        else:
            add_type = "其他"
        method_code = str(card.get("depreciateMethod") or "").strip()
        method = "不折旧" if method_code == "2" else "平均年限法"
        expect_month = int(_num(card.get("expectUsageMonth")))
        if expect_month <= 0:
            warnings.append(f"固定资产 {number} {name} 预计使用月份为空，已跳过")
            continue
        total_depr = _num(card.get("beginningAccumulatedDepreciationSum"))
        monthly = _num(card.get("originDepreciationAmount")) or _num(card.get("monthDepreciationAmount"))
        if total_depr <= 0:
            use_month = 0
        elif monthly > 0:
            ratio = (_dec(total_depr) / _dec(monthly)).to_integral_value(rounding=ROUND_HALF_UP)
            use_month = max(1, int(ratio))
        else:
            use_month = min(expect_month, int(_num(card.get("usageMonth"))))
        use_month = max(0, min(use_month, expect_month))
        vo = {
            "code": number,
            "name": name,
            "assetsType": assets_type,
            "startDate": f"{start_period[:4]}-{start_period[4:6]}-01",
            "entryDate": entry_date,
            "addTypeVal": add_type,
            "depreciationMethod": method,
            "statusVal": "正常" if str(card.get("status") or "0") == "0" else "停用",
            "assetsSubjectCode": assets_subject,
            "totalDepreciationSubjectCode": depr_subject,
            "originalValue": _num(card.get("originalValue")),
            "useMonth": use_month,
            "expectUseMonth": expect_month,
            "residualRate": _num(card.get("remainRate")),
            "totalDepreciation": total_depr,
            "yearTotalDepreciation": _asset_year_depreciation(start_period, entry_period, use_month, monthly),
            "isPeriod": start_period < entry_period,
            "deptCode": dept_code,
            "dept": dept_name,
        }
        if card.get("quantity") not in (None, ""):
            vo["quantity"] = _num(card.get("quantity"))
        expense_subject = _subject_code_from_fullname(card.get("provisionLastTitleCodeWithFullName"))
        if expense_subject:
            vo["depreciationExpenseSubjectCode"] = expense_subject
        tax_subject = _subject_code_from_fullname(card.get("taxesTitleCodeWithFullName"))
        if tax_subject:
            vo["taxSubjectCode"] = tax_subject
        spec = str(card.get("specification") or "").strip()
        if spec:
            vo["specification"] = spec
        remark = str(card.get("remark") or "").strip()
        if remark:
            vo["remark"] = remark
        out.append(vo)
    if missing_dept:
        warnings.append(f"{missing_dept} 张固定资产缺少部门信息，已归入默认部门「未分配部门」")
    return out
