"""数值解析小工具：上游金额/数量既可能是数字也可能是字符串，统一转 float。

本仓库既有约定：清洗层用 float 透传上游两位小数，不做金额加减（AGENTS.md 禁止 float 做
金额运算针对的是业务计算；导入侧金额只在服务端重算）。新平台清洗应复用这里，别再各写一份。
"""

from __future__ import annotations


def num(value) -> float:
    """任意上游值 -> float；空值/非法值按 0.0。"""
    try:
        return float(str(value).strip() or 0)
    except (TypeError, ValueError):
        return 0.0
