"""精斗云原始数据 -> 纷析云导入 DTO 的客户端清洗模块。

客户端本地拉取并清洗，服务端 /sync/jdy/push 只接收清洗后的数据直接建账导入。
字段口径与 financial-v5 JdyImportMapper / SubjectJdyImportVo / VoucherJdyImportVo 一致。
"""
from __future__ import annotations


def infer_encoding(codes: list[str]) -> list[int]:
    """从科目编码推断编码规则：带分隔符按段数集合，否则按长度集合相邻差。"""
    codes = [c for c in codes if c]
    for sep in (".", "-", "/"):
        if any(sep in c for c in codes):
            # 取分段最多的编码，按各段长度推断（如 1001.001.001 -> [4,3,3]）
            deepest = max((c for c in codes if sep in c), key=lambda c: len(c.split(sep)))
            return [len(p) for p in deepest.split(sep)]
    lens = sorted({len(c) for c in codes})
    out, prev = [], 0
    for n in lens:
        out.append(n if prev == 0 else n - prev)
        prev = n
    return out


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
    """凭证行（含 entries 分录）-> 每分录一行的导入凭证字段。"""
    out = []
    for row in rows:
        for entry in row.get("entries") or []:
            amount = entry.get("amount")
            try:
                amount = float(str(amount).strip()) if amount not in (None, "") else None
            except ValueError:
                amount = None
            vo = {
                "voucherNumber": row.get("voucherNo"),
                "date": row.get("date"),
                "digest": row.get("explanation"),
                "subjectTitle": entry.get("accountName"),
                "makingPeople": row.get("userName"),
                "auditor": row.get("checkName"),
            }
            if str(entry.get("dc")) == "1":
                vo["debitAmount"] = amount
            else:
                vo["creditAmount"] = amount
            out.append(vo)
    return out


def detect_standard(account_classes: list[dict], codes: list[str], extra: dict | None = None) -> str | None:
    """识别精斗云账套实际会计准则 -> 纷析云 AccountStandard 枚举名。

    依据：初始化/系统参数中的候选字段文本 > 科目类别名特征 > 编码规则首段长度。
    识别不出返回 None，由调用方回退默认值。
    """
    extra = extra or {}
    for key in ("accountStandard", "acctStandard", "accountingStandard", "kjzd", "standard", "systemName"):
        text = str(extra.get(key) or "")
        if not text:
            continue
        if "小企业" in text:
            return "SMALL_BUSINESS"
        if "农民" in text or "合作社" in text:
            return "FARMER"
        if "非营利" in text:
            return "NONGOVERNMENTAL"
        if "工会" in text:
            return "TRADE_UNION"
        if "企业" in text:
            return "BUSINESS"
    names = {str(c.get("name") or "") for c in account_classes}
    has_net_assets = any("净资产" in n for n in names)
    if has_net_assets and any("支出" in n for n in names):
        return "TRADE_UNION"
    if has_net_assets:
        return "NONGOVERNMENTAL"
    if any("共同" in n for n in names):
        return "BUSINESS"
    enc = infer_encoding(codes)
    if enc and enc[0] == 3:
        return "FARMER"
    if names:
        return "SMALL_BUSINESS"
    return None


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