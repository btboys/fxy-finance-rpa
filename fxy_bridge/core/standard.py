"""通用会计准则识别：科目类别名 / 编码规则 / 初始化参数 -> 纷析云 AccountStandard 枚举名。

与来源平台无关，任何平台的账套数据都可复用。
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


def detect_standard(account_classes: list[dict], codes: list[str], extra: dict | None = None,
                    has_budget_subjects: bool = False) -> str | None:
    """识别账套实际会计准则 -> 纷析云 AccountStandard 枚举名。

    依据：政府会计结构特征（科目类别含「预算」/存在预算会计科目）> 初始化/系统参数中的候选
    字段文本 > 科目类别名特征 > 编码规则首段长度。
    政府会计制度（财务会计 + 预算会计）返回 GOVERNMENT（仅财务会计部分可迁移，
    由导入侧清洗预算科目与预算分录）。
    识别不出返回 None，由调用方回退默认值。
    """
    extra = extra or {}
    names = {str(c.get("name") or "") for c in account_classes}
    if has_budget_subjects or any("预算" in n for n in names):
        return "GOVERNMENT"
    for key in ("accountStandard", "acctStandard", "accountingStandard", "kjzd", "standard", "systemName"):
        text = str(extra.get(key) or "")
        if not text:
            continue
        if "政府" in text or "GOVERNMENT" in text.upper():
            return "GOVERNMENT"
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
