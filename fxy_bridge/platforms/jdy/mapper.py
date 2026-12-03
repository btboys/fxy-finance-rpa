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