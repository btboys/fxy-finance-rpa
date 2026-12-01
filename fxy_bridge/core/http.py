"""客户端统一 HTTP 会话：浏览器 UA + Referer。

- 纷析云前置是**南墙 WAF**：`python-requests` 默认 UA 会被 403 拦成 HTML 拦截页，
  所以所有 https 请求必须带浏览器 UA；
- 上游（纷析云 / 精斗云 / 柠檬云）按浏览器行为补全 `Referer`，部分接口据此区分来源页，
  因此 https 请求统一带上（会话默认头，单次请求可覆盖）。
"""

from __future__ import annotations

import requests

# 浏览器 UA：南墙 WAF 会直接 403 拦截 python-requests 的默认 UA
BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36"
)


def session(*, referer: str | None = None, user_agent: str = BROWSER_UA) -> requests.Session:
    """建会话：默认带浏览器 UA、Accept 与调用方指定的 Referer。"""
    s = requests.Session()
    s.headers.update(
        {
            "User-Agent": user_agent,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
    )
    if referer:
        s.headers["Referer"] = referer
    return s
