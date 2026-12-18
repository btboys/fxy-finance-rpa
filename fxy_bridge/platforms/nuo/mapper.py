"""诺诺云代账原始数据 -> 纷析云导入 DTO 的客户端清洗模块。

字段口径与精斗云/柠檬云一致（服务端按平台无关的清洗后数据建账）：
    科目：code/name/type/balanceDirection/auxiliaryAccounting/currencyAccounting/quantityAccounting/unit
    期初：code/name/balanceDirection/beginBalance/yearTotalDebit/yearTotalCredit(+数量/外币)
    凭证：每分录一行，中文键（服务端 VoucherJdyImportVo 的 @Alias 口径）

诺诺科目类别（subjectType）与纷析云词汇一致：1资产 2负债 3权益 4成本 5损益，直接透传。
辅助核算类别里诺诺叫「员工」，纷析云档案叫「职员」，这里归一。
"""

from __future__ import annotations

import re

# 诺诺 subjectType -> 类别名（account/subject/type/list 实测）
SUBJECT_TYPES = {1: "资产", 2: "负债", 3: "权益", 4: "成本", 5: "损益"}

# 辅助核算类别归一：诺诺「员工」= 纷析云「职员」
AUX_CATEGORY_MAP = {"员工": "职员"}

_DIRECTION = {1: "借", 2: "贷"}


def _num(value) -> float:
    try:
        return float(str(value).strip() or 0)
    except (TypeError, ValueError):
        return 0.0


def _direction(value) -> str:
    """balanceDer 已是「借/贷」；兼容枚举 1/2。"""
    text = str(value or "").strip()
    if text in ("借", "贷"):
        return text
    try:
        return _DIRECTION.get(int(text), "")
    except (TypeError, ValueError):
        return ""


def aux_category(name: str) -> str:
    # 诺诺类别名带空格（如「存 货」），与纷析云档案名对齐要先去掉空白
    text = re.sub(r"\s+", "", str(name or ""))
    return AUX_CATEGORY_MAP.get(text, text)


def clean_subjects(rows: list[dict]) -> list[dict]:
    """科目行 -> 导入科目字段。"""
    out = []
    for row in rows:
        vo = {
            "code": str(row.get("subjectCode") or "").strip(),
            "name": str(row.get("subjectName") or "").strip(),
            # 诺诺只定义 1-5 五类；异常值按损益兜底（服务端 type 必填，空串会导致整账导入失败）
            "type": SUBJECT_TYPES.get(row.get("subjectType")) or "损益",
            "balanceDirection": _direction(row.get("balanceDer")),
        }
        aux = [aux_category((t or {}).get("auxiliaryTypeName")) for t in row.get("auxiliaryTypes") or []]
        aux = [a for a in dict.fromkeys(aux) if a]
        if aux:
            vo["auxiliaryAccounting"] = "/".join(aux)
        codes = []
        for c in row.get("currencys") or []:
            code = str((c or {}).get("currencyCode") if isinstance(c, dict) else c or "").strip()
            if code and code.upper() != "CNY":
                codes.append(code)
        if codes:
            vo["currencyAccounting"] = "/".join(dict.fromkeys(codes))
        # 数量核算目标账套是「开关 + 可选单位」两件事，开关单独传
        vo["quantityAccounting"] = row.get("isQuantity") is True
        unit = str(row.get("unit") or "").strip()
        if vo["quantityAccounting"] and unit and unit != "--":
            vo["unit"] = unit
        out.append(vo)
    return out


def _rows_by_subject(rows: list[dict]) -> dict[str, dict]:
    return {str(r.get("subjectId")): r for r in rows or [] if r.get("subjectId")}


def clean_balances(rows: list[dict], leaf_subjects: set[str] | None = None,
                   quantity_rows: list[dict] | None = None,
                   currency_rows: list[dict] | None = None) -> list[dict]:
    """期初余额行 -> 导入期初字段（服务端 BalanceInitiaJdyImportVo，英文键）。

    qryAmt 同时返回父级与末级行（父级是聚合值），只取末级非零行，父级由服务端汇总。
    initAmt=启用期间期初，yearDebitAmt/yearCreditAmt=本年累计借/贷（yearInitAmt 是年初，不推）。
    辅助核算维度期初在 auxInitBal 接口，本期只迁科目级期初（与柠檬云口径一致）。
    """
    leaves = {str(c) for c in (leaf_subjects or ())}
    qty_by_subject = _rows_by_subject(quantity_rows or [])
    cy_by_subject = _rows_by_subject(currency_rows or [])
    out = []
    for row in rows:
        subject_id = str(row.get("subjectId") or "")
        if leaves and subject_id not in leaves:
            continue
        begin = _num(row.get("initAmt"))
        debit = _num(row.get("yearDebitAmt"))
        credit = _num(row.get("yearCreditAmt"))
        qty_row = qty_by_subject.get(subject_id) or {}
        cy_row = cy_by_subject.get(subject_id) or {}
        begin_qty = _num(qty_row.get("initAmt") or qty_row.get("qty"))
        cy_list = cy_row.get("cyList") or row.get("cyList") or []
        if not (begin or debit or credit or begin_qty or cy_list):
            continue
        vo = {
            "code": str(row.get("subjectCode") or "").strip(),
            "name": str(row.get("subjectName") or "").strip(),
            "balanceDirection": _direction(row.get("balanceDer")),
            "beginBalance": begin,
            "yearTotalDebit": debit,
            "yearTotalCredit": credit,
            "yearTotal": _num(row.get("yearInitAmt")),   # 年初余额（精斗云 yearTotal 同口径）
        }
        if begin_qty:
            vo["beginQuantity"] = begin_qty
        for item in cy_list:
            code = str((item or {}).get("currencyCode") or "").strip()
            if not code or code.upper() == "CNY":
                continue
            vo["currency"] = code
            vo["originalCurrency"] = _num(item.get("initAmt") if isinstance(item, dict) else 0)
            break
        out.append(vo)
    return out


def build_aux_index(aux_items_by_type: dict[str, list[dict]], type_names: dict[str, str]) -> dict[str, dict]:
    """辅助核算档案索引：auxiliaryId -> {code, name, category}。"""
    index: dict[str, dict] = {}
    for type_id, items in (aux_items_by_type or {}).items():
        category = aux_category(type_names.get(type_id, ""))
        for item in items or []:
            aux_id = str(item.get("auxiliaryId") or "")
            if not aux_id:
                continue
            index[aux_id] = {
                "code": str(item.get("auxiliaryCode") or "").strip(),
                "name": str(item.get("auxiliaryName") or "").strip(),
                "category": category,
            }
    return index


def _voucher_no(row: dict) -> str:
    """凭证字号「字-编号」；诺诺的 voucherTypeCode 已是「记/转/收/付」。"""
    word = re.sub(r"[\s\-_—－·]+", "", str(row.get("voucherTypeCode") or "").strip()) or "记"
    return f"{word}-{int(row.get('voucherCode') or 0)}"


def _subject_title(line: dict, aux_index: dict[str, dict], subject_aux: dict[str, list[str]]) -> str:
    """分录科目字段：`科目编码_辅助核算编码 科目名称_辅助核算名称`（服务端口径）。

    诺诺的 auxGroupRelation 形如 `类别id:档案id`（多类别按 , / ; 分隔），
    按科目自身的辅助核算类别顺序排列，服务端逐位取编码才不会串类别。
    """
    code = str(line.get("subjectCode") or "").strip()
    name = str(line.get("subjectName") or "").strip()
    relation = str(line.get("auxGroupRelation") or "").strip()
    if not relation:
        return f"{code} {name}".strip()
    items = []
    for pair in re.split(r"[,;|]", relation):
        aux_id = pair.split(":")[-1].strip()
        if aux_id and aux_id in aux_index:
            items.append(aux_index[aux_id])
    if not items:
        return f"{code} {name}".strip()
    order = subject_aux.get(str(line.get("subjectCode") or "")) or []
    items.sort(key=lambda it: order.index(it["category"]) if it["category"] in order else len(order))
    codes = "_".join(it["code"] for it in items)
    names = "_".join(it["name"] for it in items)
    return f"{code}_{codes} {name}_{names}".strip()


def clean_vouchers(rows: list[dict], aux_index: dict[str, dict] | None = None,
                   subject_aux: dict[str, list[str]] | None = None) -> list[dict]:
    """凭证（含 lines 分录）-> 每分录一行的导入凭证字段。

    摘要取分录自身 summary（整单摘要只是首行）；金额按 debitAmt/creditAmt 落到借/贷方；
    数量/单价仅在数量核算分录（quantity 非 0）时带出。
    """
    aux_index = aux_index or {}
    subject_aux = subject_aux or {}
    out = []
    for row in rows:
        voucher_no = _voucher_no(row)
        date = str(row.get("voucherDate") or "").strip()[:10]
        for line in row.get("lines") or []:
            vo = {
                "凭证字号": voucher_no,
                "日期": date,
                "摘要": str(line.get("summary") or line.get("jointSummary") or "").strip(),
                "科目": _subject_title(line, aux_index, subject_aux),
                "制单人": str(row.get("voucherCreator") or ""),
                "审核人": str(row.get("auditor") or ""),
            }
            debit = _num(line.get("debitAmt"))
            credit = _num(line.get("creditAmt"))
            if debit:
                vo["借方金额"] = debit
            else:
                vo["贷方金额"] = credit
            qty = _num(line.get("quantity"))
            price = _num(line.get("price"))
            if qty:
                vo["数量"] = qty
                if price:
                    vo["单价"] = price
            out.append(vo)
    return out


def load_all_vouchers(client, account_id: str, begin: str, end: str,
                      page_size: int = 200) -> list[dict]:
    """翻页拉取全量凭证（客户端本地执行）。"""
    all_rows: list[dict] = []
    page = 1
    while True:
        data = client.vouchers(account_id, begin, end, page=page, page_size=page_size) or {}
        rows = data.get("list") or []
        all_rows.extend(rows)
        try:
            total = int(str(data.get("total") or 0))
        except ValueError:
            total = 0
        if not rows or len(rows) < page_size or (total and len(all_rows) >= total):
            break
        page += 1
    return all_rows


# ---------------------------------------------------------------------------
# 固定资产（fixedasset/type/getList、fixedasset/card/getList）
# ---------------------------------------------------------------------------

# 诺诺折旧方法：0/1 都是年限平均法（一）/（二），2 双倍余额递减，3 年数总和
DEPRECIATION_METHODS = {0: "平均年限法", 1: "平均年限法", 2: "双倍余额递减法", 3: "年数总和法"}


def _month(kind: int | str | None) -> str | None:
    """诺诺的 yyyyMM 整数 -> YYYY-MM-01（只有年月，日补 01，不臆造）。"""
    try:
        value = int(kind or 0)
    except (TypeError, ValueError):
        return None
    if value < 190001 or value > 999912:
        return None
    return f"{value // 100:04d}-{value % 100:02d}-01"


def clean_asset_types(rows: list[dict], subject_code_by_id: dict | None = None) -> list[dict]:
    """资产类别 -> 导入资产类别字段（服务端 AssetTypeJdyImportVo）。

    诺诺 remainingRatio 已是百分数（5.0=5%），ageLimit 单位就是月，直接透传；
    科目字段是科目 id，用本账套科目表反查编码。`00` 是无名占位类，不建。
    """
    codes = subject_code_by_id or {}
    out = []
    for row in rows:
        code = str(row.get("assetTypeCode") or "").strip()
        if not code:
            continue
        name = str(row.get("assetTypeName") or "").strip()
        if code == "00" and not name:
            continue
        vo = {
            "code": code,
            "name": name or "其他固定资产",
            "depreciationMethod": DEPRECIATION_METHODS.get(int(_num(row.get("depreciationMethod"))), "平均年限法"),
            "residualRate": _num(row.get("remainingRatio")),
        }
        months = int(_num(row.get("ageLimit")))
        if months > 0:
            vo["useMonth"] = months
        fa = codes.get(str(row.get("fixedAssetSubject") or ""))
        if fa:
            vo["assetSubjectCode"] = fa
        depr = codes.get(str(row.get("depreciationSubject") or ""))
        if depr:
            vo["depreciationSubjectCode"] = depr
        out.append(vo)
    return out


def _year_depreciation(start_date: str, entry_period: str, use_month: int, per_month: float) -> float:
    """本年累计折旧 = 录入年度内（录入期间之前）已折旧月份 × 月折旧额。"""
    entry = re.sub(r"\D", "", entry_period or "")
    begin = re.sub(r"\D", "", start_date or "")
    if len(entry) < 6 or len(begin) < 6:
        return 0.0
    ey, em = int(entry[:4]), int(entry[4:6])
    by, bm = int(begin[:4]), int(begin[4:6])
    if by < ey:
        months = min(use_month, em - 1)
    elif by == ey:
        months = min(use_month, max(0, em - bm))
    else:
        months = 0
    return round(per_month * max(0, months), 2)


def clean_assets(cards: list[dict], type_code_by_id: dict | None = None,
                 dept_by_id: dict | None = None, subject_code_by_id: dict | None = None,
                 entry_period: str = "", warnings: list[str] | None = None) -> list[dict]:
    """资产卡片 -> 导入资产卡片字段（服务端复用 AssetsImportVo）。

    迁移口径：录入期间 = 账套当前期间月初；累计折旧/净值直接搬来源存量（诺诺的
    totalDepreciate 是卡片存量余额，不随查询期间变化，不能重算）。
    已折旧月份由「累计折旧 / 月折旧额」折算（月折旧额为 0 时按可折旧总额反推），封顶预计使用月份。
    已清理（isClear=1）卡片、非年限平均法（2/3）卡片跳过并留告警——目标系统只有平均年限法口径。
    """
    if not entry_period or len(entry_period) != 6:
        return []
    type_codes = type_code_by_id or {}
    depts = dept_by_id or {}
    subjects = subject_code_by_id or {}
    entry_date = f"{entry_period[:4]}-{entry_period[4:6]}-01"
    ey, em = int(entry_period[:4]), int(entry_period[4:6])
    out = []
    for card in cards or []:
        if str(card.get("fixedAssetId") or "0") == "0":
            continue   # 合计行（伪数据行）
        code = str(card.get("assetCode") or "").strip()
        name = str(card.get("assetName") or "").strip()
        start = _month(card.get("buyDate"))
        if not (code and name and start):
            continue
        if str(card.get("isClear") or "0") == "1":
            if warnings is not None:
                warnings.append(f"资产卡片 {code} {name} 已清理，未迁移")
            continue
        method = int(_num(card.get("depreciationMethod")))
        if method not in (0, 1):
            if warnings is not None:
                warnings.append(f"资产卡片 {code} {name} 折旧方法{DEPRECIATION_METHODS.get(method, method)}"
                                f"暂不支持（只迁平均年限法），未迁移")
            continue
        type_code = type_codes.get(str(card.get("assetTypeId") or ""))
        if not type_code:
            if warnings is not None:
                warnings.append(f"资产卡片 {code} {name} 的资产类别未匹配，未迁移")
            continue
        total_depr = _num(card.get("totalDepreciate"))
        per_month = _num(card.get("monthDepreciate"))
        life = int(_num(card.get("ageLimit")))
        residual = _num(card.get("remainingRatio"))
        original = _num(card.get("originalValue"))
        if per_month <= 0 and life > 0 and original > 0:
            # 已提完（月折旧额为 0）时按「原值×(1-残值率)/使用月数」反推月折旧额
            per_month = round(original * (1 - residual / 100) / life, 2)
        if total_depr <= 0:
            use_month = 0
        elif per_month > 0:
            use_month = max(1, int(round(total_depr / per_month)))
        else:
            use_month = 0
        if life and use_month > life:
            use_month = life
        vo = {
            "code": code,
            "name": name,
            "assetsType": type_code,
            "startDate": start,
            "entryDate": entry_date,
            "depreciationMethod": "平均年限法",
            "addTypeVal": "购入",
            "statusVal": "正常",
            "originalValue": original,
            "useMonth": use_month,
            "expectUseMonth": life,
            "residualRate": round(residual / 100, 6),   # 服务端按小数收（jdy 同口径）
            "totalDepreciation": total_depr,
            "yearTotalDepreciation": _year_depreciation(start, entry_period, use_month, per_month),
            "isPeriod": (int(start[:4]), int(start[5:7])) < (ey, em),
        }
        fa = subjects.get(str(card.get("fixedAssetSubject") or ""))
        if fa:
            vo["assetsSubjectCode"] = fa
        depr = subjects.get(str(card.get("depreciationSubject") or ""))
        if depr:
            vo["totalDepreciationSubjectCode"] = depr
        fee = subjects.get(str(card.get("costSubject") or ""))
        if fee:
            vo["depreciationExpenseSubjectCode"] = fee
        clean = subjects.get(str(card.get("clearSubject") or ""))
        if clean:
            vo["assetsCleanSubjectCode"] = clean
        tax = subjects.get(str(card.get("taxSubject") or ""))
        if tax:
            vo["taxSubjectCode"] = tax
        dept = depts.get(str(card.get("useDeptId") or ""))
        if dept:
            vo["deptCode"] = str(dept.get("code") or "").strip()
            vo["dept"] = str(dept.get("name") or "").strip()
        remark = str(card.get("remark") or "").strip()
        if remark:
            vo["remark"] = remark
        out.append(vo)
    return out


# ---------------------------------------------------------------------------
# 发票（invoice/jxgx/*，诺诺只有税局勾选库的进项票）
# ---------------------------------------------------------------------------

# 诺诺进项票种枚举 -> 纷析云 newCategory 口径
INVOICE_CATEGORIES = {
    "s": "增值税专用发票",
    "b": "增值税电子专用发票",
    "t": "增值税电子普通发票（通行费）",
    "j": "机动车销售统一发票",
    "bs": "数电票（增值税专用发票）",
    "es": "数电纸质发票（增值税专用发票）",
}


def clean_invoices(rows: list[dict], warnings: list[str] | None = None) -> list[dict]:
    """进项发票（税局勾选清单）-> 导入发票字段（服务端 InvoiceJdyImportVo）。

    这批数据只有票头：号码/开票日期/销方名称/不含税金额/税额/有效抵扣税额/票种。
    购方恒为本账套企业，接口不返回购方名称与税号，也没有明细行；
    红冲票在勾选库里表现为负数金额，按原值搬（不取绝对值）。
    """
    out = []
    for row in rows:
        number = str(row.get("invoiceNumber") or "").strip()
        trade_date = str(row.get("issueDate") or "").strip()
        if not number or not trade_date:
            if warnings is not None:
                warnings.append(f"进项发票 {number or '(无号码)'} 缺少号码或开票日期，未迁移")
            continue
        code = str(row.get("invoiceCode") or "").strip()
        amount = _num(row.get("amt"))
        tax = _num(row.get("tax"))
        vo = {
            "type": "IN",
            "feature": 2,
            "state": "正常",
            "tradeDate": trade_date,
            "invoiceNumber": number,
            "customerName": str(row.get("supplierName") or "").strip(),
            "taxAmountExcluded": amount,
            "taxAmount": tax,
            "amount": round(amount + tax, 2),
        }
        if code:
            vo["invoiceCode"] = code
        category = INVOICE_CATEGORIES.get(str(row.get("invoiceType") or "").strip())
        if category:
            vo["newCategory"] = category
        out.append(vo)
    return out


# ---------------------------------------------------------------------------
# 出纳账户 / 日记账（account/bankInfoSettings/getLists、cashier/dailyBook/*）
# ---------------------------------------------------------------------------

# 诺诺账户类型（出纳档案）：1银行 2现金 3其他货币资金
CASHIER_ACCOUNT_TYPES = {1: "银行存款", 2: "现金", 3: "银行存款"}
# 日记账 bookType：1现金 2银行 3其他货币资金
BOOK_TYPE_ACCOUNT_TYPES = {1: "现金", 2: "银行存款", 3: "银行存款"}


def clean_cashier_accounts(rows: list[dict], subject_code_by_id: dict | None = None,
                           begin_by_account: dict | None = None) -> list[dict]:
    """出纳账户档案 -> 导入出纳账户字段（服务端 CashierAccountJdyImportVo）。

    账户编号取 accountNumber、名称取 accountName；关联科目是科目 id，用本账套科目表反查编码；
    期初余额不在档案里，来自日记账的「期初余额」行（dataType=1）。
    """
    subjects = subject_code_by_id or {}
    begins = begin_by_account or {}
    out = []
    for row in rows or []:
        account_id = str(row.get("bankInfoSettingsId") or "")
        code = str(row.get("accountNumber") or "").strip()
        name = str(row.get("accountName") or "").strip()
        if not (account_id and code and name):
            continue
        currency = str(row.get("currencyCode") or "").strip().upper()
        vo = {
            "code": code,
            "name": name,
            "type": CASHIER_ACCOUNT_TYPES.get(int(_num(row.get("accountType"))), "银行存款"),
            "currency": "RMB" if currency in ("", "CNY") else currency,
            "beginBalance": _num(begins.get(account_id)),
        }
        card = str(row.get("bankAccount") or "").strip()
        if card:
            vo["cardNumber"] = card
        subject_code = subjects.get(str(row.get("subjectId") or ""))
        if subject_code:
            vo["subjectCode"] = subject_code
        out.append(vo)
    return out


def _split_voucher(value) -> tuple[str | None, str | None]:
    """日记账凭证字号「202609 记-16」-> (期间 YYYYMM, 字号 记-16)；纯字号不带期间。"""
    text = str(value or "").strip()
    if not text:
        return None, None
    parts = text.split(None, 1)
    if len(parts) == 2 and len(parts[0]) == 6 and parts[0].isdigit():
        return parts[0], parts[1]
    return None, text


def clean_journals(rows: list[dict], book_type: int, accounts_by_subject: dict | None = None,
                   subject_code_by_id: dict | None = None) -> list[dict]:
    """日记账流水 -> 导入日记账字段（服务端 JournalJdyImportVo）。

    只迁真实流水行（dataType=2）；期初行(1)/小计(5)/合计(3) 不进流水。
    流水行不带账户 id，只有 subjectId：优先用出纳档案反查账户编码/类型，没有档案时退回科目编码。
    对方科目编码需要逐行展开凭证（voucher/detail，N+1 请求），这里不迁，只带对方户名。
    """
    accounts = accounts_by_subject or {}
    subjects = subject_code_by_id or {}
    account_type = BOOK_TYPE_ACCOUNT_TYPES.get(int(book_type), "银行存款")
    out = []
    for row in rows or []:
        if str(row.get("dataType") or "") != "2":
            continue
        date = str(row.get("bookDate") or "").strip()
        if not date:
            continue
        debit = _num(row.get("debitAmt"))
        credit = _num(row.get("creditAmt"))
        if not (debit or credit):
            continue
        subject_id = str(row.get("subjectId") or "")
        account = accounts.get(subject_id)
        code = str((account or {}).get("accountNumber") or "").strip() or subjects.get(subject_id, "")
        if not code:
            continue
        vo = {
            "accountCode": code,
            "accountType": CASHIER_ACCOUNT_TYPES.get(int(_num((account or {}).get("accountType"))), account_type),
            "billDate": date,
            "digest": str(row.get("summary") or "").strip(),
        }
        if debit:
            vo["debit"] = debit
        if credit:
            vo["credit"] = credit
        remark = str(row.get("remark") or "").strip()
        if remark:
            vo["remark"] = remark
        serial = str(row.get("transNo") or row.get("bookNumber") or "").strip()
        if serial:
            vo["bankSerialNumber"] = serial
        opposite = str(row.get("currentUnit") or "").strip()
        if opposite:
            vo["oppositeAccountName"] = opposite
        period, voucher_no = _split_voucher(row.get("voucherCode"))
        period = period or str(row.get("accountPeriod") or "")
        if voucher_no and period:
            vo["voucherPeriod"] = period
            vo["voucherNo"] = voucher_no
        rate = _num(row.get("exchangeRate"))
        if rate and rate != 1:
            original = _num(row.get("debitCurrency")) or _num(row.get("creditCurrency"))
            if original:
                vo["originalAmount"] = original
                vo["exchangeRate"] = rate
        out.append(vo)
    return out
