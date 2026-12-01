"""柠檬云原始数据 -> 纷析云导入 DTO 的客户端清洗模块。

字段口径与精斗云一致（服务端 /sync/jdy/push 平台无关，收清洗后数据建账导入）：
    科目：code/name/type/balanceDirection/auxiliaryAccounting/currencyAccounting/adjustments
    凭证：每分录一行 voucherNumber/date/digest/subjectTitle/makingPeople/auditor/debitAmount/creditAmount

服务端类别归一（SyncJdyService.jdyType）：流动资产/非流动资产->资产，流动负债/非流动负债->负债，
所有者权益->权益，成本->成本，其余->损益。故 type 输出 JDY 同词汇；共同/净资产等非小企业准则
类别会被服务端归入损益（已知限制，见 docs/platforms/nmy.md）。
辅助核算/外币服务端按 "/" 分割（AbsImportService.getCategory/getCurrency）。
"""

from __future__ import annotations

import re

# 柠檬云科目类别枚举（前端 Zn）：1资产 2负债 3共同 4权益 5成本 6损益 7净资产 8收入 9支出 10拨付
ASUB_TYPE_NAMES = {
    1: "流动资产",
    2: "流动负债",
    3: "共同",
    4: "所有者权益",
    5: "成本",
    6: "损益",
    7: "净资产",
    8: "收入",
    9: "支出",
    10: "拨付",
}

# 柠檬云会计准则枚举（前端 wa）-> 纷析云 AccountStandard 枚举名
STANDARD_MAP = {
    1: "SMALL_BUSINESS",       # 小企业会计准则
    3: "NONGOVERNMENTAL",      # 民间非营利组织会计制度（2004）
    9: "NONGOVERNMENTAL",      # 民间非营利组织会计制度（2026）
    4: "FARMER",               # 农民专业合作社财务会计制度
    5: "FARMER",               # 农民专业合作社财务会计制度（2023）
    6: "TRADE_UNION",          # 工会会计制度
    # 2 企业会计准则按 subAccountingStandard 细分；7 农村集体经济组织无对应枚举，回退默认
}

_DIRECTION = {1: "借", 2: "贷"}


def map_standard(account_standard: int | str | None, sub_standard: int | str | None = None) -> str | None:
    """柠檬云准则枚举 -> 纷析云枚举名；识别不出返回 None 由调用方回退。"""
    try:
        std = int(account_standard)
    except (TypeError, ValueError):
        return None
    if std == 2:
        try:
            sub = int(sub_standard)
        except (TypeError, ValueError):
            sub = 0
        return {1: "BUSINESS20191", 2: "BUSINESS20192"}.get(sub, "BUSINESS")
    return STANDARD_MAP.get(std)


def _join_names(text: str) -> str:
    """辅助核算类别名归一为 "/" 分割（服务端口径）。"""
    parts = [p.strip() for p in re.split(r"[,，、;；/]", str(text or "")) if p.strip()]
    return "/".join(dict.fromkeys(parts))


def clean_subjects(rows: list[dict]) -> list[dict]:
    """柠檬云科目行 -> 导入科目字段。"""
    out = []
    for row in rows:
        vo = {
            "code": str(row.get("asubCode") or "").strip(),
            "name": str(row.get("asubName") or "").strip(),
            "type": ASUB_TYPE_NAMES.get(row.get("asubType"), ""),
            "balanceDirection": _DIRECTION.get(row.get("direction"), ""),
        }
        if row.get("assistingAccounting"):
            aux = _join_names(row.get("aatypeNames") or "")
            if aux:
                vo["auxiliaryAccounting"] = aux
        if row.get("foreigncurrency"):
            items = row.get("fcItems") or []
            codes = [str(c.get("fcCode") or "") for c in items if isinstance(c, dict)]
            joined = "/".join(dict.fromkeys(c for c in codes if c and c.upper() != "RMB"))
            if joined:
                vo["currencyAccounting"] = joined
            if row.get("fcAdjust"):
                vo["adjustments"] = "是"
        out.append(vo)
    return out


def _date(text: str) -> str:
    """vdate 形如 2019/10/13 0:00:00 -> 2019-10-13。"""
    return str(text or "").split(" ")[0].replace("/", "-")


_WORD_SEP = re.compile(r"[\s\-_—－·]+")


def _voucher_tag(row: dict) -> tuple[str, int]:
    """柠檬云凭证行 -> (凭证字, 凭证号)。

    服务端 VoucherJdyImportVo.getWord()/getCode() 固定按「字-编号」拆分（split("-")），
    而柠檬云凭证字允许自带分隔符（如「记-果汁」），直接拼成「记-果汁-1」会让服务端
    把「果汁」当编号 parseInt 崩溃。故折叠凭证字里的分隔符：记-果汁 -> 记果汁，
    编号非数字时同字同日期顺序补号，保证 (日期, 字, 编号) 唯一。
    """
    name = _WORD_SEP.sub("", str(row.get("vgName") or "").strip()) or "记"
    try:
        code = int(str(row.get("vnum")).strip())
    except (TypeError, ValueError):
        code = 0
    return name, code


def clean_vouchers(rows: list[dict], aux_by_id: dict | None = None,
                   subject_categories: dict | None = None) -> list[dict]:
    """柠檬云凭证行（含 voucherLines 分录）-> 每分录一行的导入凭证字段。

    键名用服务端 VoucherJdyImportVo 的 @Alias 中文口径（hutool 按别名反序列化，
    英文字段名会全部落空导致「导入凭证数据为空」）。

    辅助核算：柠檬云分录 asubName 已带 `_编码名称` 后缀，aacode 为档案 aaeId；
    服务端要求辅助编码在科目编码侧（code_auxCode name_auxName），按档案重建。
    """
    out = []
    used: dict[tuple[str, str], set[int]] = {}
    for row in rows:
        word, code = _voucher_tag(row)
        date = _date(row.get("vdate"))
        codes = used.setdefault((word, date), set())
        if code <= 0 or code in codes:
            code = (max(codes) + 1) if codes else 1
        codes.add(code)
        voucher_no = f"{word}-{code}"
        for line in row.get("voucherLines") or []:
            debit = line.get("debit") or 0
            credit = line.get("credit") or 0
            vo = {
                "凭证字号": voucher_no,
                "日期": date,
                "摘要": line.get("description") or "",
                "科目": _subject_title(line, aux_by_id, subject_categories),
                "制单人": row.get("preparedBy") or "",
                "审核人": row.get("approvedBy") or "",
            }
            if debit:
                vo["借方金额"] = debit
            else:
                vo["贷方金额"] = credit
            out.append(vo)
    return out


def _subject_title(line: dict, aux_by_id: dict | None, subject_categories: dict | None) -> str:
    """分录科目字段：辅助核算分录重建为服务端要求的 code_auxCode name_auxName 形态。"""
    title = line.get("asubName") or ""
    if aux_by_id is None or not line.get("assistingAccounting"):
        return title
    ids = [x for x in str(line.get("aacode") or "").split("_") if x and x != "0"]
    items = [aux_by_id[i] for i in ids if i in aux_by_id]
    base = line.get("asubAAName") or title
    parts = base.split(" ", 1)
    code, base_name = parts[0], (parts[1] if len(parts) > 1 else "")
    if not items:
        # 档案未命中：退回 asubName 后缀段（编码名称合一，服务端会新建档案项）
        suffix = title[len(base):].lstrip("_")
        segs = [s for s in suffix.split("_") if s]
        if not segs:
            return title
        items = [{"code": s, "name": s, "category": ""} for s in segs]
    cats = (subject_categories or {}).get(str(line.get("asubCode"))) or []
    items = sorted(items, key=lambda it: cats.index(it["category"]) if it["category"] in cats else len(cats))
    code = code + "_" + "_".join(it["code"] for it in items)
    base_name = base_name + "_" + "_".join(it["name"] for it in items)
    return f"{code} {base_name}"


def load_all_vouchers(client, first_pid: int, last_pid: int, page_size: int = 50) -> list[dict]:
    """翻页拉取全量凭证（客户端本地执行）。"""
    all_rows: list[dict] = []
    page = 1
    while True:
        data = client.vouchers(first_pid, last_pid, page=page, page_size=page_size) or {}
        rows = data.get("data") or []
        all_rows.extend(rows)
        count = int(data.get("count") or 0)
        if not rows or len(all_rows) >= count:
            break
        page += 1
    return all_rows


def _num(value) -> float:
    try:
        return float(str(value).strip() or 0)
    except ValueError:
        return 0.0


def clean_balances(items: list[dict]) -> list[dict]:
    """柠檬云期初余额行 -> 导入期初字段（服务端 BalanceInitiaJdyImportVo，无 @Alias，英文键）。

    只取末级且非零行（父级余额由服务端汇总）；initial=期初本位币，debit/credit=本年累计借/贷。
    """
    out = []
    for row in items:
        if not row.get("isLeafNode"):
            continue
        begin = _num(row.get("initial"))
        debit = _num(row.get("debit"))
        credit = _num(row.get("credit"))
        qty = _num(row.get("initialQut"))
        fc = _num(row.get("initialFC"))
        if not (begin or debit or credit or qty or fc):
            continue
        vo = {
            "code": str(row.get("asubCode") or "").strip(),
            "name": str(row.get("asubName") or "").strip(),
            "balanceDirection": _DIRECTION.get(row.get("direction"), ""),
            "beginBalance": begin,
            "yearTotalDebit": debit,
            "yearTotalCredit": credit,
        }
        currency = str(row.get("forency") or "").strip()
        if currency and currency.upper() != "RMB":
            vo["currency"] = currency
            vo["originalCurrency"] = fc
        if qty:
            vo["beginQuantity"] = qty
        out.append(vo)
    return out