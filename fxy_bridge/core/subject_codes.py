"""科目编码预检与报错增强。

为什么不在客户端复刻编码规则：目标系统 `JdyImportMapper.inferEncoding` 是按推送的编码长度
集合（有分隔符时按最深一条）**推断**规则的，纯数字编码集合必然自洽——把规则抄到客户端
既会和服务端漂移，也拦不到真实问题。

因此这里只做两件确定的事：
1. 推送前拦下「空编码」这类服务端必拒的数据，并列出科目名；
2. 服务端报「编码：xxx,不符合格式：a-b-c」时，补上科目名与处理建议，让用户知道去改哪个科目。
"""

from __future__ import annotations

import re
from collections.abc import Sequence

_CODE_IN_MESSAGE = re.compile(r"编码[:：]\s*([^\s,，]+)")


def guard(subjects: Sequence[dict], limit: int = 8) -> str | None:
    """推送前预检：有问题返回可直接展示的中文说明，没问题返回 None。"""
    bad = [
        (str(s.get("code") or "").strip(), str(s.get("name") or ""))
        for s in subjects or []
        if not str(s.get("code") or "").strip()
    ]
    if not bad:
        return None
    lines = [f"有 {len(bad)} 个科目缺少编码，无法导入："]
    for _code, name in bad[:limit]:
        lines.append(f"· {name or '（未命名科目）'}")
    if len(bad) > limit:
        lines.append(f"· 其余 {len(bad) - limit} 个已省略")
    lines.append("请在来源账套补全科目编码后重试")
    return "\n".join(lines)


def enrich_push_error(message: str, subjects: Sequence[dict]) -> str:
    """把服务端的「编码：x,不符合格式：…」补成带科目名与建议的说明；其它错误原样返回。"""
    text = str(message or "")
    if "不符合格式" not in text:
        return text
    matched = _CODE_IN_MESSAGE.search(text)
    code = matched.group(1).rstrip(",，。") if matched else ""
    name = next(
        (str(s.get("name") or "") for s in subjects or [] if str(s.get("code") or "").strip() == code),
        "",
    )
    head = f"{text}（科目：{name}）" if name else text
    return (
        f"{head}\n"
        "目标账套按推送的科目编码推断规则并逐段校验（各段长度必须对齐、拼回后等于原编码）。"
        "请核对该科目在来源账套的编码，或确认目标账套的科目编码规则后再导入"
    )
