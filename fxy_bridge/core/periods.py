"""期间（YYYY-MM）小工具：解析与加减月份。

导入链路口径：凭证查询范围统一「来源账套启用期间 → 当前月份 + 3」（见 ARCHITECTURE）。
各平台不要再各写一份 `_add_months`。
"""

from __future__ import annotations

import re

PERIOD_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def is_period(text: str | None) -> bool:
    return bool(PERIOD_RE.match(str(text or "").strip()))


def split_period(period: str) -> tuple[int, int]:
    """'2019-01' -> (2019, 1)；格式不符抛 ValueError。"""
    text = str(period or "").strip()
    if not is_period(text):
        raise ValueError(f"期间格式应为 YYYY-MM：{period}")
    return int(text[:4]), int(text[5:7])


def add_months(period: str, months: int) -> str:
    """期间 YYYY-MM 加减若干月；输入不是期间时原样返回。"""
    if not is_period(period):
        return period
    year, month0 = divmod(int(period[:4]) * 12 + int(period[5:7]) - 1 + int(months), 12)
    return f"{year:04d}-{month0 + 1:02d}"
