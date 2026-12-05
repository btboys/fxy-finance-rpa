"""精斗云原始数据 -> 纷析云导入 DTO 的客户端清洗模块。

客户端本地拉取并清洗，服务端 /sync/jdy/push 只接收清洗后的数据直接建账导入。
字段口径与 financial-v5 JdyImportMapper / SubjectJdyImportVo / VoucherJdyImportVo 一致。
通用准则识别见 fxy_bridge.core.standard。
"""
from __future__ import annotations

import re


def _voucher_no(value) -> str:
    """凭证字号归一为「字-编号」：服务端 VoucherJdyImportVo 固定按 "-" 拆分并 parseInt 编号，
    上游字号自带 "-"（如柠檬云/精斗云自定义凭证字）时必须折叠，避免编号被解析成文本。"""
    text = str(value or "").strip()
    head, sep, tail = text.rpartition("-")
    if sep and tail.isdigit():
        word = re.sub(r"[\s\-_—－·]+", "", head) or "记"
        return f"{word}-{tail}"
    if text.isdigit():
        return f"记-{text}"
    return text


# 标准辅助核算开关 -> 类别名，顺序即精斗云凭证分录 accountName 里辅助编码的顺序
# （实测：1902_02_01_01_01_001_001_0001 测试科目_… = 客户/供应商/职员/项目/部门/存货/自定义）。
# 服务端 SyncJdyService 按「科目辅助类别顺序」逐位取凭证分录的辅助编码，
# 顺序错位或漏类会导致辅助核算落错类别甚至丢失。
_AUX_FLAG_ORDER = (
    ("customerEnabled", "客户"),
    ("supplierEnabled", "供应商"),
    ("employeeEnabled", "职员"),
    ("projectEnabled", "项目"),
    ("departmentEnabled", "部门"),
    ("inventoryEnabled", "存货"),
)


def _aux_categories(row: dict, class_name_by_id: dict[str, str]) -> list[str]:
    """科目启用的辅助核算类别名（按分录辅助编码的顺序，自定义类别排在标准类别之后）。"""
    names = [name for flag, name in _AUX_FLAG_ORDER if row.get(flag) is True]
    custom_keys = sorted(
        (key for key in row if key.startswith("itemClassId")),
        key=lambda key: int(key[len("itemClassId"):] or 0),
    )
    for key in custom_keys:
        class_id = str(row.get(key) or "0")
        if class_id in ("", "0"):
            continue
        name_key = "itemClassName" + key[len("itemClassId"):]
        name = class_name_by_id.get(class_id) or str(row.get(name_key) or "")
        if name:
            names.append(name)
    return list(dict.fromkeys(names))


def clean_subjects(accounts: list[dict], class_name_by_id: dict[str, str]) -> list[dict]:
    """科目行 -> 导入科目字段。class_name_by_id：辅助核算类别 id -> 名称。"""
    out = []
    for row in accounts:
        vo = {
            "code": str(row.get("number") or "").strip(),
            "name": str(row.get("name") or "").strip(),
            "type": str(row.get("groupName") or "").strip(),
            "balanceDirection": str(row.get("dcType") or "").strip(),
        }
        aux_names = _aux_categories(row, class_name_by_id)
        if aux_names:
            vo["auxiliaryAccounting"] = "/".join(aux_names)
        cur = row.get("cur") or []
        if isinstance(cur, list):
            joined = "/".join(dict.fromkeys(str(c) for c in cur if str(c).upper() != "RMB"))
            if joined:
                vo["currencyAccounting"] = joined
        # 数量核算：开启后凭证分录才有数量/单价，科目必须同步「计量单位」，
        # 否则目标账套科目未开启数量核算，凭证却带数量，口径不一致（服务端 unit 即数量核算）
        if row.get("qtyAuxEnabled") is True:
            unit = str(row.get("unit") or "").strip()
            if unit:
                vo["unit"] = unit
        if row.get("cash") is True:
            vo["cash"] = "是"
        out.append(vo)
    return out


def _number(value) -> float | None:
    """数值字段统一转换：空串/非法值返回 None。"""
    if value in (None, ""):
        return None
    try:
        return float(str(value).strip())
    except ValueError:
        return None


def clean_vouchers(rows: list[dict]) -> list[dict]:
    """凭证行（含 entries 分录）-> 每分录一行的导入凭证字段。

    键名用服务端 VoucherJdyImportVo 的 @Alias 中文口径（hutool 按别名反序列化，
    英文字段名会全部落空导致「导入凭证数据为空」）。

    分录字段实测：amount 本币 / amountFor 原币 / cur 币别 / rate 汇率 / qty 数量 / price 单价；
    非数量核算与非外币分录的 qty/price 为 "0"、cur 为 "RMB"，不映射（服务端按本位币/无数量处理）。
    """
    out = []
    for row in rows:
        for entry in row.get("entries") or []:
            vo = {
                "凭证字号": _voucher_no(row.get("voucherNo")),
                "日期": row.get("date"),
                "摘要": row.get("explanation"),
                "科目": entry.get("accountName"),
                "制单人": row.get("userName"),
                "审核人": row.get("checkName"),
            }
            amount = _number(entry.get("amount"))
            if str(entry.get("dc")) == "1":
                vo["借方金额"] = amount
            else:
                vo["贷方金额"] = amount
            qty = _number(entry.get("qty"))
            if qty:
                vo["数量"] = qty
            price = _number(entry.get("price"))
            if qty and price:
                vo["单价"] = price
            currency = str(entry.get("cur") or "").strip()
            if currency and currency.upper() != "RMB":
                vo["币别"] = currency
                vo["外币代码"] = currency
                original = _number(entry.get("amountFor"))
                if original is not None:
                    vo["原币金额"] = original
                rate = _number(entry.get("rate"))
                if rate:
                    vo["汇率"] = rate
            out.append(vo)
    return out


def load_all_vouchers(client, to_period: str, from_period: str = "200001", page_size: int = 50) -> list[dict]:
    """翻页拉取全量凭证（客户端本地执行）。"""
    all_rows, page, total_page = [], 1, 1
    while page <= total_page:
        data = client.vouchers(from_period, to_period, page=page, page_size=page_size) or {}
        rows = data.get("rows") or []
        all_rows.extend(rows)
        total_page = max(total_page, int(data.get("totalPage") or 1))
        if not rows and page >= total_page:
            break
        page += 1
    return all_rows


def _num(value) -> float:
    try:
        return float(str(value).strip() or 0)
    except ValueError:
        return 0.0


def _leaf_balance_rows(rows: list[dict]):
    """展开嵌套 child：父级（detail=0）余额为聚合值，真实期初在末级行；服务端按末级汇总。"""
    for row in rows:
        children = row.get("child") or []
        if children:
            yield from _leaf_balance_rows(children)
        else:
            yield row


def clean_balances(rows: list[dict]) -> list[dict]:
    """精斗云财务初始余额行 -> 导入期初字段（服务端 BalanceInitiaJdyImportVo，英文键）。

    finance/balance 返回启用前期初（行内 yearPeriod 即账套启用期间），与全量凭证配合不重复计算。
    递归展开 child 取末级科目级（itemId=0）非零行；辅助核算维度期初暂不展开。
    """
    out = []
    for row in _leaf_balance_rows(rows):
        if str(row.get("itemId") or "0") != "0":
            continue
        begin = _num(row.get("beginBalance"))
        ytd_debit = _num(row.get("ytdDebit"))
        ytd_credit = _num(row.get("ytdCredit"))
        if not (begin or ytd_debit or ytd_credit):
            continue
        vo = {
            "code": str(row.get("number") or "").strip(),
            "name": str(row.get("name") or "").strip(),
            "balanceDirection": str(row.get("dcType") or "").strip(),
            "beginBalance": begin,
            "yearTotalDebit": ytd_debit,
            "yearTotalCredit": ytd_credit,
            "yearTotal": _num(row.get("ytdBeginBalance")),
        }
        qty = _num(row.get("beginQty"))
        if qty:
            vo["beginQuantity"] = qty
        currency = str(row.get("cur") or "").strip()
        if currency and currency.upper() != "RMB":
            vo["currency"] = currency
            vo["originalCurrency"] = _num(row.get("beginBalanceFor"))
        out.append(vo)
    return out


# ---------------------------------------------------------------------------
# 发票模块（/vat/v1/invoice-list）
# ---------------------------------------------------------------------------

# 精斗云发票票种 id -> 名称（实测前端常量）。cateGory 优先，为 0 时回退 type。
_JDY_INVOICE_CATEGORIES = {
    1: "增值税专用发票",
    2: "增值税普通发票",
    3: "增值税电子普通发票",
    4: "增值税普通发票（卷式）",
    5: "机动车销售统一发票",
    6: "货物运输业增值税专用发票",
    7: "二手车销售统一发票",
    8: "增值税电子普通发票（通行费）",
    10: "海关进口增值税专用缴款书",
    11: "收购发票",
    12: "无票收入",
    13: "其他",
    22: "增值税电子专用发票",
    23: "增值税电子普通发票（区块链）",
    24: "通用机打发票（电子）",
    26: "数电发票（增值税专用发票）",
    27: "数电发票（普通发票）",
    29: "数电纸质发票（增值税专用发票）",
    30: "数电纸质发票（普通发票）",
    31: "数电发票（航空运输电子客票行程单）",
    32: "数电发票（铁路电子客票）",
    33: "通用机打发票",
    34: "电子非税收入一般缴款书",
    37: "财政电子票据",
    38: "数电纸质发票（二手车销售统一发票）",
    39: "数电纸质发票（机动车销售统一发票）",
    84: "数电发票（通行费）",
    85: "数电发票（机动车销售统一发票）",
    86: "数电发票（二手车销售统一发票）",
}

# 精斗云票种名 -> 纷析云 newCategory 口径（Invoice.getNewCategory / DigitalInvoiceType）
_FXY_CATEGORY_RENAMES = {
    "数电发票（增值税专用发票）": "数电票（增值税专用发票）",
    "数电发票（普通发票）": "数电票（普通发票）",
    "数电发票（机动车销售统一发票）": "数电票（机动车销售统一发票）",
    "数电发票（二手车销售统一发票）": "数电票（二手车销售统一发票）",
    "数电发票（航空运输电子客票行程单）": "数电票（航空运输电子客票行程单）",
    "数电发票（铁路电子客票）": "数电票（铁路电子客票）",
    "数电发票（通行费）": "数电票（通行费发票）",
}

# 精斗云发票状态：1正常 2红冲 3作废 4异常
_JDY_INVOICE_STATES = {1: "正常", 2: "全额红冲", 3: "作废"}


def _invoice_category(row: dict) -> str | None:
    cate = _number(row.get("cateGory"))
    kind = cate if cate else _number(row.get("type"))
    name = _JDY_INVOICE_CATEGORIES.get(int(kind)) if kind else None
    if not name:
        return None
    return _FXY_CATEGORY_RENAMES.get(name, name)


def _invoice_voucher_period(row: dict) -> str | None:
    """发票关联凭证期间：yearPeriod>0 时为凭证所属期间 YYYYMM。"""
    period = str(row.get("yearPeriod") or "0")
    return period if len(period) == 6 and period != "000000" else None


def clean_invoices(rows: list[dict]) -> list[dict]:
    """精斗云发票行 -> 导入发票字段（服务端 InvoiceJdyImportVo，英文键，一票一行）。

    feature：1销项->OUT，2进项/3费用->IN；数电票号码（electCode）优先作为发票号码；
    无号码行（如无票收入）跳过。明细 entry 嵌套为 items；凭证回链带 yearPeriod + voucherNo。
    """
    out = []
    for row in rows:
        number = str(row.get("electCode") or "").strip() or str(row.get("number") or "").strip()
        if not number:
            continue
        vo = {
            "type": "OUT" if str(row.get("feature")) == "1" else "IN",
            "state": _JDY_INVOICE_STATES.get(_number(row.get("status")) or 1, "正常"),
            "tradeDate": str(row.get("date") or "").strip(),
            "invoiceNumber": number,
            "customerName": str(row.get("customName") or "").strip(),
            "creditCode": str(row.get("taxNo") or "").strip(),
            "taxAmountExcluded": _num(row.get("amount")),
            "taxAmount": _num(row.get("taxAmount")),
            "amount": _num(row.get("totalAmount")),
        }
        if not vo["tradeDate"]:
            continue
        category = _invoice_category(row)
        if category:
            vo["newCategory"] = category
        code = str(row.get("code") or "").strip()
        if code:
            vo["invoiceCode"] = code
        address = str(row.get("addPhone") or "").strip()
        if address:
            vo["address"] = address
        bank = str(row.get("bankAcct") or "").strip()
        if bank:
            vo["account"] = bank
        remark = str(row.get("remark") or "").strip()
        if remark:
            vo["remark"] = remark
        voucher_no = str(row.get("voucherNo") or "").strip()
        # 实测发票 voucherNo 与日记账同格式「202611 记-1」（期间前缀可选），拆前缀取字号
        parsed_period, parsed_no = _split_journal_voucher_no(voucher_no)
        period = parsed_period or _invoice_voucher_period(row)
        if parsed_no and period:
            vo["voucherNo"] = parsed_no
            vo["voucherPeriod"] = period
        items = []
        for entry in row.get("entry") or []:
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            item = {
                "goodsName": name,
                "amount": _num(entry.get("amount")),
                "tax": _num(entry.get("taxAmount")),
            }
            spec = str(entry.get("spec") or "").strip()
            if spec:
                item["specification"] = spec
            unit = str(entry.get("unit") or "").strip()
            if unit:
                item["unit"] = unit
            qty = _number(entry.get("qty"))
            if qty:
                item["quantity"] = qty
            rate = _number(entry.get("taxRate"))
            if rate is not None:
                item["taxRate"] = rate
            items.append(item)
        if items:
            vo["items"] = items
        out.append(vo)
    return out


def load_all_invoices(client, from_date: str, to_date: str, page_size: int = 100) -> list[dict]:
    """翻页拉取全量发票（销项/进项/费用三个方向，客户端本地执行）。

    from_date/to_date 为 YYYYMMDD；单方向失败不阻断其他方向（由调用方决定降级）。
    """
    all_rows: list[dict] = []
    for feature in (1, 2, 3):
        page, total_page = 1, 1
        while page <= total_page:
            data = client.invoices(feature, from_date, to_date, page=page, page_size=page_size) or {}
            rows = data.get("rows") or []
            all_rows.extend(rows)
            total_page = max(total_page, int(data.get("totalPage") or 1))
            if not rows and page >= total_page:
                break
            page += 1
    return all_rows


# ---------------------------------------------------------------------------
# 出纳账户 / 日记账模块（/ca/v1/cashier-account、/ca/v1/journal-list）
# ---------------------------------------------------------------------------

def _journal_account_type(row: dict) -> str:
    """精斗云出纳账户类型：1现金，2银行，3其他货币资金（微信/支付宝等）-> 银行存款。"""
    return "现金" if str(row.get("type")) == "1" else "银行存款"


def _is_journal_init_row(row: dict) -> bool:
    """日记账期初合成行：id=0 的汇总行、type/explanation=初始余额 的账户期初行。"""
    return (
        str(row.get("id") or "0") == "0"
        or str(row.get("type") or "") == "初始余额"
        or str(row.get("explanation") or "") == "初始余额"
    )


def load_all_journals(client, accounts: list[dict], from_period: str, to_period: str, page_size: int = 100) -> tuple[list[dict], dict]:
    """按出纳账户翻页拉取全量日记账流水。

    返回 (流水行, 账户期初余额 {账户id: balance})；期初合成行不进流水。
    """
    all_rows: list[dict] = []
    begin_by_account: dict = {}
    for account in accounts:
        acct_id = str(account.get("id"))
        page, total_page = 1, 1
        while page <= total_page:
            data = client.journals(acct_id, from_period, to_period, page=page, page_size=page_size) or {}
            rows = data.get("rows") or []
            for row in rows:
                if _is_journal_init_row(row):
                    if str(row.get("cashierAccountId") or "") == acct_id:
                        begin_by_account[acct_id] = _num(row.get("balance"))
                    continue
                if not str(row.get("date") or "").strip():
                    continue
                all_rows.append(row)
            total_page = max(total_page, int(data.get("totalPage") or 1))
            if not rows and page >= total_page:
                break
            page += 1
    return all_rows, begin_by_account


def clean_cashier_accounts(rows: list[dict], begin_by_account: dict) -> list[dict]:
    """精斗云出纳账户行 -> 导入出纳账户字段（服务端 CashierAccountJdyImportVo）。"""
    out = []
    for row in rows:
        code = str(row.get("number") or "").strip()
        name = str(row.get("name") or "").strip()
        if not code or not name:
            continue
        vo = {
            "code": code,
            "name": name,
            "type": _journal_account_type(row),
            "currency": str(row.get("currency") or "").strip() or "RMB",
            "beginBalance": _num(begin_by_account.get(str(row.get("id")))),
        }
        card = str(row.get("bankNo") or "").strip()
        if card:
            vo["cardNumber"] = card
        subject_code = str(row.get("accountNumber") or "").strip()
        if subject_code:
            vo["subjectCode"] = subject_code
        out.append(vo)
    return out


def _split_journal_voucher_no(value: Any) -> tuple[str | None, str | None]:
    """日记账凭证字号「202609 记-16」-> (期间 YYYYMM, 字号「记-16」)。"""
    text = str(value or "").strip()
    if not text:
        return None, None
    parts = text.split(None, 1)
    if len(parts) == 2 and len(parts[0]) == 6 and parts[0].isdigit():
        return parts[0], _voucher_no(parts[1])
    return None, _voucher_no(text)


def clean_journals(rows: list[dict], accounts: list[dict]) -> list[dict]:
    """精斗云日记账流水行 -> 导入日记账字段（服务端 JournalJdyImportVo，英文键）。

    账户按 cashierAccountId 反查编码/类型；对方科目取 accountNumber；
    accountName 为往来单位名称，映射对方户名；借贷只写非零侧。
    """
    account_by_id = {str(a.get("id")): a for a in accounts}
    out = []
    for row in rows:
        account = account_by_id.get(str(row.get("cashierAccountId") or ""))
        date = str(row.get("date") or "").strip()
        if account is None or not date:
            continue
        debit = _num(row.get("debit"))
        credit = _num(row.get("credit"))
        if not (debit or credit):
            continue
        vo = {
            "accountCode": str(account.get("number") or "").strip(),
            "accountType": _journal_account_type(account),
            "billDate": date,
            "digest": str(row.get("explanation") or "").strip(),
        }
        if debit:
            vo["debit"] = debit
        if credit:
            vo["credit"] = credit
        remark = str(row.get("remark") or "").strip()
        if remark:
            vo["remark"] = remark
        serial = str(row.get("serialNum") or "").strip()
        if serial:
            vo["bankSerialNumber"] = serial
        opposite_code = str(row.get("accountNumber") or "").strip()
        if opposite_code:
            vo["oppositeSubjectCode"] = opposite_code
        opposite_name = str(row.get("accountName") or "").strip()
        if opposite_name:
            vo["oppositeAccountName"] = opposite_name
        period, voucher_no = _split_journal_voucher_no(row.get("voucherNo"))
        if period and voucher_no:
            vo["voucherPeriod"] = period
            vo["voucherNo"] = voucher_no
        rate = _num(row.get("rate"))
        if rate and rate != 1:
            original = _num(row.get("debitFor")) or _num(row.get("creditFor"))
            if original:
                vo["originalAmount"] = original
                vo["exchangeRate"] = rate
        out.append(vo)
    return out