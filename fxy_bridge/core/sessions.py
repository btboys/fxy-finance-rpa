"""本地会话存储：单进程内存会话，按平台分槽。

会话结构：
    {
        "fxy": FxyClient | None,          # 纷析云授权（目标系统）
        "platforms": {id: PlatformSlot},  # 各来源平台登录态
        "lock": threading.Lock(),         # 平台接口串行锁（上游会话非线程安全）
    }

PlatformSlot：{"adapter": PlatformAdapter, "account": str | None, "me": dict}
"""

from __future__ import annotations

import secrets
import threading


class SessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, dict] = {}
        self._lock = threading.Lock()
        self.restored_sid: str | None = None

    def create(self, sid: str | None = None) -> tuple[str, dict]:
        sid = sid or secrets.token_urlsafe(24)
        sess = {"fxy": None, "platforms": {}, "lock": threading.Lock()}
        with self._lock:
            self._sessions[sid] = sess
        return sid, sess

    def get(self, sid: str | None) -> dict | None:
        return self._sessions.get(sid) if sid else None

    def pop(self, sid: str | None) -> None:
        with self._lock:
            self._sessions.pop(sid, None)

    def platform_slot(self, sess: dict | None, platform_id: str) -> dict | None:
        return (sess or {}).get("platforms", {}).get(platform_id)