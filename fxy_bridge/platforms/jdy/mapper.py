"""精斗云原始数据 -> 纷析云导入 DTO 的客户端清洗模块。

客户端本地拉取并清洗，服务端 /sync/jdy/push 只接收清洗后的数据直接建账导入。
字段口径与 financial-v5 JdyImportMapper / SubjectJdyImportVo / VoucherJdyImportVo 一致。
通用准则识别见 fxy_bridge.core.standard。
"""
from __future__ import annotations

import re

from ...core.errors import BridgeError, SessionError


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


# 精斗云科目类别（groupName）-> 服务端 jdyType 认识的类别名。
#
# 服务端 SyncJdyService#jdyType 只认「流动资产/非流动资产 -> 资产、流动负债/非流动负债 -> 负债、
# 所有者权益 -> 权益、成本 -> 成本」，其余一律当「损益」。农民专业合作社 / 非营利 / 工会等准则的
# 类别名不在其中（农业资产、固定资产、无形资产、对外投资、长期负债、净资产…），会被错判成损益：
# 资产、负债类期初行因此走「损益类科目期初余额必须为 0」校验，整账导入直接失败
# （实测：福清市马洋亭下花木种植农民专业合作社「142001 枫树」期初 1,000 万被判成损益）。
#
# 这里归一成服务端已支持的类别名，客户端发版即可生效，不依赖服务端升级；
# 「净资产 / 收入 / 支出」原样透传，服务端后续按同名类别接收（旧服务端仍当损益，与改造前一致）。
_GROUP_ALIASES = {
    "农业资产": "非流动资产",
    "固定资产": "非流动资产",
    "无形资产": "非流动资产",
    "对外投资": "非流动资产",
    "长期投资": "非流动资产",
    "长期资产": "非流动资产",
    "其他资产": "非流动资产",
    "递延资产": "非流动资产",
    "长期负债": "非流动负债",
    "长期借款": "非流动负债",
    "非流动资产": "非流动资产",
    "流动资产": "流动资产",
    "流动负债": "流动负债",
    "非流动负债": "非流动负债",
    "所有者权益": "所有者权益",
    "股东权益": "所有者权益",
    "权益": "所有者权益",
    "成本": "成本",
    "收入": "收入",
    "费用": "费用",
    "支出": "支出",
    "净资产": "净资产",
}


def subject_group(group_name: str, government: bool = False) -> str:
    """科目类别归一：精斗云各类准则的 groupName -> 服务端可识别口径（未知类别按损益）。

    精确别名（收入/费用/支出/净资产/农业资产 等）对所有准则生效。
    仅政府会计（government=True）额外启用后缀规则：非预算类别以「收入」结尾、
    「投资收益」/「其他收益」归「收入」，以「费用」/「支出」结尾分别归「费用」/「支出」；
    其他准则（如小企业「期间费用」「营业收入」「其他收益」）保持原口径归「损益」，
    避免新建子科目类型与期末结转口径被改变。预算类别不迁移，兜底按损益处理。
    """
    name = str(group_name or "").strip()
    if not name:
        return "损益"
    mapped = _GROUP_ALIASES.get(name)
    if mapped:
        return mapped
    if name.startswith("预算"):
        return "损益"
    if government:
        if name.endswith("收入") or name in ("投资收益", "其他收益"):
            return "收入"
        if name.endswith("费用"):
            return "费用"
        if name.endswith("支出"):
            return "支出"
    return "损益"


def is_budget_group(group_name) -> bool:
    """科目类别 groupName 是否属于预算会计（预算收入/预算支出/预算结余等）。"""
    return str(group_name or "").strip().startswith("预算")


def is_government_accounting(acct_classes: list[dict], accounts: list[dict]) -> bool:
    """是否政府会计制度账套：科目类别含「预算」，或存在预算会计科目。

    精斗云政府会计账套（如「福建省福清市公证处」）科目类别为 资产/负债/净资产/收入/费用/预算。
    政府会计只迁移财务会计：预算科目不建、预算分录逐条丢弃、预算期初跳过，
    由 adapter 在清洗阶段完成过滤。
    """
    for item in acct_classes or []:
        if isinstance(item, dict) and "预算" in str(item.get("name") or ""):
            return True
    return any(isinstance(a, dict) and is_budget_group(a.get("groupName")) for a in accounts or [])


def budget_subject_codes(accounts: list[dict]) -> set[str]:
    """预算会计科目编码集合（按科目表 groupName 以「预算」开头判定），用于过滤预算分录与预算期初。"""
    codes = set()
    for row in accounts or []:
        if not isinstance(row, dict) or not is_budget_group(row.get("groupName")):
            continue
        code = str(row.get("number") or "").strip()
        if code:
            codes.add(code)
    return codes


def clean_subjects(accounts: list[dict], class_name_by_id: dict[str, str],
                   government: bool = False) -> list[dict]:
    """科目行 -> 导入科目字段。class_name_by_id：辅助核算类别 id -> 名称。

    政府会计账套只迁移财务会计：groupName 以「预算」开头的预算会计科目直接剔除。
    government：是否政府会计账套，传给 subject_group 启用政府会计专用类别后缀规则。
    科目行带出的现金流量项目名（cashFlowInName / cashFlowOutName）透传给服务端做现金流对照。
    """
    out = []
    for row in accounts:
        if is_budget_group(row.get("groupName")):
            continue
        vo = {
            "code": str(row.get("number") or "").strip(),
            "name": str(row.get("name") or "").strip(),
            "type": subject_group(row.get("groupName"), government=government),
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
        # 数量核算：目标账套是「数量核算开关 + 可选计量单位」两件事，精斗云可以只开数量核算不填单位，
        # 只传 unit 会把这类科目迁成未开数量核算（凭证数量/单价随之丢失），故开关单独传递。
        vo["quantityAccounting"] = row.get("qtyAuxEnabled") is True
        unit = str(row.get("unit") or "").strip()
        if vo["quantityAccounting"] and unit:
            vo["unit"] = unit
        if row.get("cash") is True:
            vo["cash"] = "是"
        cash_flow_in = str(row.get("cashFlowInName") or "").strip()
        if cash_flow_in:
            vo["cashFlowInName"] = cash_flow_in
        cash_flow_out = str(row.get("cashFlowOutName") or "").strip()
        if cash_flow_out:
            vo["cashFlowOutName"] = cash_flow_out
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


def voucher_subject_code(account_name) -> str:
    """分录 accountName -> 科目编码。

    精斗云分录科目形如「1902_02_01_01_01_001_001_0001 测试科目_辅助…」或「6001 主营业务收入」：
    取首个空格前的编码段，再去掉首个「_」之后的辅助核算编码。
    """
    text = str(account_name or "").strip()
    if not text:
        return ""
    head = text.split(None, 1)[0]
    return head.split("_", 1)[0].strip()


def clean_vouchers(rows: list[dict], budget_codes=None,
                   skipped_voucher_nos: list[str] | None = None) -> list[dict]:
    """凭证行（含 entries 分录）-> 每分录一行的导入凭证字段。

    键名用服务端 VoucherJdyImportVo 的 @Alias 中文口径（hutool 按别名反序列化，
    英文字段名会全部落空导致「导入凭证数据为空」）。

    分录字段实测：explanation 分录摘要 / amount 本币 / amountFor 原币 / cur 币别 / rate 汇率 /
    qty 数量 / price 单价；非数量核算与非外币分录的 qty/price 为 "0"、cur 为 "RMB"，
    不映射（服务端按本位币/无数量处理）。

    摘要必须取分录自身的 explanation：精斗云一张凭证的各行摘要可以互不相同（实测进销存生成的凭证，
    应收账款行是「存货名+编码」，损益行是多行存货拼接的长文本），整单 explanation 只是首行摘要，
    逐行沿用会把每行摘要都写成同一句。

    政府会计只迁移财务会计：传入 budget_codes（预算会计科目编码集合）时，按分录 accountName
    的科目编码判断并逐条丢弃预算分录、保留财务会计分录；若某张凭证全部为预算分录则跳过整张，
    凭证字号追加到 skipped_voucher_nos（如调用方传入列表）。
    """
    budget = {str(code).strip() for code in (budget_codes or ()) if str(code).strip()}
    out = []
    for row in rows:
        entries = row.get("entries") or []
        if budget:
            kept = [e for e in entries
                    if voucher_subject_code(e.get("accountName")) not in budget]
            if len(kept) < len(entries) and not kept:
                if skipped_voucher_nos is not None:
                    skipped_voucher_nos.append(_voucher_no(row.get("voucherNo")))
                continue
            entries = kept
        for entry in entries:
            vo = {
                "凭证字号": _voucher_no(row.get("voucherNo")),
                "日期": row.get("date"),
                "摘要": str(entry.get("explanation") or "").strip() or str(row.get("explanation") or ""),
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


def residual_budget_vouchers(vouchers: list[dict], budget_codes) -> list[str]:
    """清洗后的凭证行里仍引用预算科目的凭证字号（同步校验用，正常应为空）。"""
    budget = {str(code).strip() for code in (budget_codes or ()) if str(code).strip()}
    if not budget:
        return []
    found = []
    for vo in vouchers or []:
        if voucher_subject_code(vo.get("科目")) in budget:
            no = str(vo.get("凭证字号") or "")
            if no not in found:
                found.append(no)
    return found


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


def clean_balances(rows: list[dict], budget_codes=None) -> list[dict]:
    """精斗云财务初始余额行 -> 导入期初字段（服务端 BalanceInitiaJdyImportVo，英文键）。

    finance/balance 返回启用前期初（行内 yearPeriod 即账套启用期间），与全量凭证配合不重复计算。
    递归展开 child 取末级科目级（itemId=0）非零行；辅助核算维度期初暂不展开。
    政府会计只迁移财务会计：编码属于预算科目的期初行跳过。
    """
    budget = {str(code).strip() for code in (budget_codes or ()) if str(code).strip()}
    out = []
    for row in _leaf_balance_rows(rows):
        if str(row.get("itemId") or "0") != "0":
            continue
        if is_budget_group(row.get("groupName")):
            continue
        if budget and str(row.get("number") or "").strip() in budget:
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

# 精斗云「费用小票」页签的票种 id（与发票票种不是同一套字典，实测 type=17 为海关缴款书）。
# 只收录实测确认过的，未知 id 走备注兜底。
_JDY_FEE_CATEGORIES = {
    17: "海关缴款书",
}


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

    feature：1销项->OUT，2进项->IN；3（费用小票）及其它方向跳过——费用小票走
    clean_expenses 迁进纷析云「费用单据」，不能当进项发票。
    数电票号码（electCode）优先作为发票号码；无号码行（如无票收入）跳过。
    明细 entry 嵌套为 items；凭证回链带 yearPeriod + voucherNo。
    """
    out = []
    for row in rows:
        feature = str(row.get("feature") or "").strip()
        if feature not in ("1", "2"):
            continue
        number = str(row.get("electCode") or "").strip() or str(row.get("number") or "").strip()
        if not number:
            continue
        vo = {
            "type": "OUT" if feature == "1" else "IN",
            # 带上来源页签：服务端据此拦掉误投进发票的 feature=3（费用小票应走费用单据）
            "feature": int(feature),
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


def load_all_invoices(client, from_date: str, to_date: str, page_size: int = 100,
                      errors: list[str] | None = None) -> list[dict]:
    """翻页拉取全量发票（销项/进项/费用小票三个方向，客户端本地执行）。

    三个页签共用一个接口，用 feature 区分：1销项 2进项 3费用小票。调用方按 feature
    分流：1/2 交 clean_invoices 做进销项，3 交 clean_expenses 做费用单据。

    from_date/to_date 为 YYYYMMDD；单个方向失败不阻断其他方向，原因追加到 errors（传入列表时）。
    会话失效（SessionError）仍向上抛——会话没了其他方向也拉不动。
    """
    all_rows: list[dict] = []
    for feature in (1, 2, 3):
        try:
            page, total_page = 1, 1
            while page <= total_page:
                data = client.invoices(feature, from_date, to_date, page=page, page_size=page_size) or {}
                rows = data.get("rows") or []
                # 行内 feature 实测存在，缺失时按本次请求的方向补上，供分流使用
                for row in rows:
                    row.setdefault("feature", feature)
                all_rows.extend(rows)
                total_page = max(total_page, int(data.get("totalPage") or 1))
                if not rows and page >= total_page:
                    break
                page += 1
        except SessionError:
            raise
        except BridgeError as e:
            if errors is not None:
                errors.append(f"发票页签 {feature} 拉取失败：{e}")
    return all_rows


def clean_expenses(rows: list[dict], skipped: list[str] | None = None) -> list[dict]:
    """精斗云费用小票行（feature=3）-> 纷析云费用单据字段（服务端 ExpenseJdyImportVo，英文键）。

    精斗云费用小票只有票面信息（票种/号码/日期/价税合计/可抵扣税额/影像），
    没有费用类型、结算方式、事由，所以：
    - 金额：价税合计 -> 单据金额(含税)（价税合计缺失时退不含税金额 `amount`）；
    - 可抵税额：优先取用户手填的 `deduction`（列表里「可抵扣税额」列），没有再退税额 `taxAmount`；
      `deducted=false`（不可抵扣）或缺失时记 0，且不超过含税额；
    - 费用类型/结算方式不由客户端决定（来源没有这两个维度），交由服务端按「其他」兜底或留空告警；
    - 单据编号取票号，服务端按（账套+编号）幂等，重复推送不会重复建单；
    - 事由取票种名（费用小票票种字典 -> 如「海关缴款书」），兜底备注、再兜底「费用小票」；
    - 票种/对方单位/发票代码/税率/乘客等票面信息拼进备注，便于人工核对后改分类；
    - 凭证回链：精斗云费用小票已生成凭证（voucherNo + yearPeriod），带上期间与字号，
      服务端按期间+字号挂到目标凭证，避免迁移后又在费用单据里重复生成一张。

    跳过的行（无票号/无日期/金额非正）会把原因追加到 skipped（传入列表时），供导入结果告警展示。
    """
    out = []
    for row in rows:
        if str(row.get("feature") or "").strip() != "3":
            continue
        number = str(row.get("electCode") or "").strip() or str(row.get("number") or "").strip()
        trade_date = str(row.get("date") or "").strip()
        total = _number(row.get("totalAmount"))
        if total is None:
            total = _number(row.get("amount"))
        if not number or not trade_date or not total or total <= 0:
            if skipped is not None:
                reason = "缺少票号" if not number else ("缺少开票日期" if not trade_date else "价税合计非正")
                skipped.append(f"费用小票 {number or '(无票号)'} 未迁移：{reason}")
            continue
        # 可抵税额：用户手填的「可抵扣税额」（deduction）优先，其次税额（taxAmount）
        tax = _number(row.get("deduction"))
        if not tax:
            tax = 0.0 if row.get("deducted") is False else (_number(row.get("taxAmount")) or 0.0)
        category = _JDY_FEE_CATEGORIES.get(int(_number(row.get("type")) or 0))
        vo = {
            "billNumber": number,
            "billDate": trade_date,
            "reason": category or "",
            "amountIncludingTax": total,
            "deductibleTax": min(max(tax, 0.0), total),
        }
        # 实测费用小票 voucherNo 与日记账/发票同格式「202608 记-5」，拆前缀后带 yearPeriod
        parsed_period, parsed_no = _split_journal_voucher_no(str(row.get("voucherNo") or "").strip())
        period = parsed_period or _invoice_voucher_period(row)
        if parsed_no and period:
            vo["voucherNo"] = parsed_no
            vo["voucherPeriod"] = period
        notes = []
        customer = str(row.get("customName") or "").strip()
        if customer:
            notes.append(customer)
        passenger = str(row.get("passenger") or "").strip()
        if passenger:
            notes.append(f"乘客{passenger}")
        remark = str(row.get("remark") or "").strip()
        if not vo["reason"]:
            # 票种不在字典里时用备注当事由（保留原始描述，方便人工改分类），备注就不再重复进 note
            vo["reason"] = remark or "费用小票"
        elif remark:
            notes.append(remark)
        code = str(row.get("code") or "").strip()
        if code:
            notes.append(f"发票代码{code}")
        rate = _number(row.get("taxRate"))
        if rate:
            notes.append(f"税率{rate:g}%")
        if notes:
            vo["note"] = "；".join(dict.fromkeys(notes))
        out.append(vo)
    return out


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


# ---------------------------------------------------------------------------
# 资产模块（/fa/v1/type、/fa/v1/card/list）
# ---------------------------------------------------------------------------

def clean_asset_types(types: list[dict], subject_number_by_id: dict) -> list[dict]:
    """精斗云资产类别 -> 导入资产类别字段（服务端 AssetTypeJdyImportVo）。

    折旧方法：精斗云云会计仅平均年限法（deprMethod=100）；科目 id 反查编码回链已导入科目。
    """
    out = []
    for row in types:
        code = str(row.get("number") or "").strip()
        name = str(row.get("name") or "").strip()
        if not code or not name:
            continue
        vo = {
            "code": code,
            "name": name,
            "depreciationMethod": "平均年限法",
            "residualRate": _num(row.get("salvageRate")) * 100,
        }
        years = _number(row.get("usageYear"))
        if years:
            vo["useMonth"] = int(years * 12)
        fa = subject_number_by_id.get(str(row.get("faAcctId") or ""))
        if fa:
            vo["assetSubjectCode"] = fa
        depr = subject_number_by_id.get(str(row.get("deprAcctId") or ""))
        if depr:
            vo["depreciationSubjectCode"] = depr
        out.append(vo)
    return out


def load_all_assets(client, period: str, page_size: int = 50) -> list[dict]:
    """翻页拉取全量资产卡片（period = 查询期间 YYYYMM，客户端本地执行）。"""
    all_rows, page, total_page = [], 1, 1
    while page <= total_page:
        data = client.asset_cards(period, page=page, rows=page_size) or {}
        rows = data.get("rows") or []
        all_rows.extend(rows)
        total_page = max(total_page, int(data.get("totalPage") or 1))
        if not rows and page >= total_page:
            break
        page += 1
    return all_rows


def _asset_year_depreciation(begin_date: str, entry_period: str, use_month: int, per_depreciation: float) -> float:
    """本年累计折旧 = 录入年度内（录入期间之前）已折旧月份 × 月折旧额。

    实测与卡片 ytdDepreciation 非零值完全吻合（该字段部分卡片未回填，统一按公式计算）。
    """
    ey, em = int(entry_period[:4]), int(entry_period[4:6])
    by, bm = int(begin_date[:4]), int(begin_date[5:7])
    if by < ey:
        months = min(use_month, em - 1)
    elif by == ey:
        months = min(use_month, max(0, em - bm))
    else:
        months = 0
    return round(per_depreciation * max(0, months), 2)


def clean_assets(rows: list[dict], types: list[dict], depts: list[dict],
                 subject_number_by_id: dict, entry_period: str) -> list[dict]:
    """精斗云资产卡片行 -> 导入资产卡片字段（服务端复用 AssetsImportVo，英文键）。

    迁移口径：录入期间 = 账套当前会计期间（CURPERIOD）月初，累计折旧取查询期间期初的
    deprService；期初已折旧月份按累计折旧折算（累计折旧/月折旧额，无累计折旧视为 0 期），
    因为 usagePeriods 是精斗云按开始使用日期推算的应折旧期数、不是实提月份。
    之后由纷析云按月续提，不重不漏。
    残值率按小数推送（服务端 setter 归一为百分数）；仅迁使用中（state=1）卡片。
    """
    if not entry_period or len(entry_period) != 6:
        return []
    type_by_id = {str(t.get("id")): t for t in types}
    dept_by_id = {str(d.get("id")): d for d in depts}
    entry_date = f"{entry_period[:4]}-{entry_period[4:6]}-01"
    ey, em = int(entry_period[:4]), int(entry_period[4:6])
    out = []
    for row in rows:
        card = row.get("card") or {}
        if str(card.get("state")) != "1":
            continue
        code = str(card.get("number") or "").strip()
        name = str(card.get("name") or "").strip()
        begin = str(card.get("beginDate") or "").strip()
        asset_type = type_by_id.get(str(card.get("typeId") or ""))
        if not (code and name and begin and asset_type):
            continue
        fa = subject_number_by_id.get(str(card.get("faAcctId") or ""))
        depr = subject_number_by_id.get(str(card.get("deprAcctId") or ""))
        if not fa or not depr:
            continue
        usage_month = int(_num(card.get("usagePeriods")))
        life = int(_num(card.get("lifePeriods")))
        total_depr = _num(card.get("deprService"))
        per_dep = _num(card.get("perDepreciation"))
        # usagePeriods 是精斗云按开始使用日期推算的「应折旧期数」，不是实际已折旧月份：
        # 实测卡片可能 usagePeriods=7 却从未计提过折旧（deprService / perDepreciation 都为 0）。
        # 已折旧月份以实际累计折旧为准：无累计折旧 → 0 期（按未折旧迁移，目标从当前期起提）；
        # 有月折旧额 → 累计折旧 / 月折旧额；月折旧额为 0（已提完的旧卡）才回退 usagePeriods。
        if total_depr <= 0:
            use_month = 0
        elif per_dep > 0:
            use_month = max(1, int(round(total_depr / per_dep)))
        else:
            use_month = usage_month
        # 已折旧月份不得超过预计使用月份（服务端剩余月份须 >= 0）
        if use_month > life:
            use_month = life
        vo = {
            "code": code,
            "name": name,
            "assetsType": str(asset_type.get("number") or "").strip(),
            "startDate": begin,
            "entryDate": entry_date,
            "depreciationMethod": "平均年限法",
            "addTypeVal": "购入",
            "statusVal": "正常",
            "assetsSubjectCode": fa,
            "totalDepreciationSubjectCode": depr,
            "originalValue": _num(card.get("orgVal")) - _num(card.get("orgCredit")),
            "useMonth": use_month,
            "expectUseMonth": life,
            "residualRate": _num(card.get("salvageRate")),
            "totalDepreciation": total_depr,
            "yearTotalDepreciation": _asset_year_depreciation(begin, entry_period, use_month, _num(card.get("perDepreciation"))),
            "isPeriod": (int(begin[:4]), int(begin[5:7])) < (ey, em),
        }
        fee = subject_number_by_id.get(str(card.get("feeAcctId") or ""))
        if fee:
            vo["depreciationExpenseSubjectCode"] = fee
        clean = subject_number_by_id.get(str(card.get("faCleanAccountId") or ""))
        if clean:
            vo["assetsCleanSubjectCode"] = clean
        tax = subject_number_by_id.get(str(card.get("taxAccountId") or ""))
        if tax:
            vo["taxSubjectCode"] = tax
        dept_ids = card.get("deptIds") or []
        dept = dept_by_id.get(str(dept_ids[0])) if dept_ids else None
        if dept is None:
            continue
        vo["deptCode"] = str(dept.get("number") or "").strip()
        vo["dept"] = str(dept.get("name") or "").strip()
        remark = str(card.get("remark") or "").strip()
        if remark:
            vo["remark"] = remark
        out.append(vo)
    return out
