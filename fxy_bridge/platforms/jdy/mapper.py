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
        item_class_id = str(row.get("itemClassId") or "0")
        if item_class_id not in ("", "0"):
            class_name = class_name_by_id.get(item_class_id) or str(row.get("itemClassName") or "")
            if class_name:
                vo["auxiliaryAccounting"] = class_name
        cur = row.get("cur") or []
        if isinstance(cur, list):
            joined = "/".join(dict.fromkeys(str(c) for c in cur if str(c).upper() != "RMB"))
            if joined:
                vo["currencyAccounting"] = joined
        if row.get("cash") is True:
            vo["cash"] = "是"
        out.append(vo)
    return out


def clean_vouchers(rows: list[dict]) -> list[dict]:
    """凭证行（含 entries 分录）-> 每分录一行的导入凭证字段。

    键名用服务端 VoucherJdyImportVo 的 @Alias 中文口径（hutool 按别名反序列化，
    英文字段名会全部落空导致「导入凭证数据为空」）。
    """
    out = []
    for row in rows:
        for entry in row.get("entries") or []:
            amount = entry.get("amount")
            try:
                amount = float(str(amount).strip()) if amount not in (None, "") else None
            except ValueError:
                amount = None
            vo = {
                "凭证字号": _voucher_no(row.get("voucherNo")),
                "日期": row.get("date"),
                "摘要": row.get("explanation"),
                "科目": entry.get("accountName"),
                "制单人": row.get("userName"),
                "审核人": row.get("checkName"),
            }
            if str(entry.get("dc")) == "1":
                vo["借方金额"] = amount
            else:
                vo["贷方金额"] = amount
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