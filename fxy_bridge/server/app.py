"""本地 HTTP 服务：静态资源 + 泛化 API（stdlib http.server，单进程内存会话）。

路由实现见 routes.py；会话存储见 core.sessions。
"""

from __future__ import annotations

import json
import mimetypes
import os
import sys
import time
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ..core import updater
from ..core.sessions import SessionStore
from ..fxy.client import FxyClient
from ..platforms import registry
from . import routes


def _static_root() -> Path:
    base = Path(getattr(sys, "_MEIPASS", None) or Path(__file__).parent)
    for candidate in (base / "fxy_bridge" / "server" / "static", Path(__file__).with_name("static")):
        if (candidate / "index.html").exists():
            return candidate
    return Path(__file__).with_name("static")


STATIC_ROOT = _static_root()
COOKIE_NAME = "fxy_sid"
STORE = SessionStore()


def restore_session() -> None:
    """启动时用落盘会话恢复各平台上次登录与纷析云授权（免登录）。"""
    if STORE.restored_sid:
        return
    sid = None
    sess = None
    # 纷析云授权：token 落盘，重启后自动恢复（失效会自动清除落盘文件）
    fxy = FxyClient.restore_session()
    if fxy:
        sid, sess = STORE.create()
        sess["fxy"] = fxy
    for meta in registry.list_platforms():
        adapter = registry.create(meta["id"])
        try:
            me = adapter.restore()
        except Exception:  # noqa: BLE001 - 恢复失败视为未登录
            continue
        if not me:
            continue
        if sess is None:
            sid, sess = STORE.create()
        sess["platforms"][meta["id"]] = {
            "adapter": adapter,
            "account": getattr(adapter, "_account", None),
            "me": me,
        }
    if sid:
        STORE.restored_sid = sid


class Handler(BaseHTTPRequestHandler):
    server_version = "fxy-bridge"

    def log_message(self, fmt, *args):  # 默认静音；FXY_VERBOSE=1 时输出请求日志
        if os.environ.get("FXY_VERBOSE"):
            sys.stderr.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), fmt % args))
            sys.stderr.flush()

    # ---- helpers ----
    def _send(self, status: int, body: bytes, ctype: str, cookie: str | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: dict, cookie: str | None = None) -> None:
        if os.environ.get("FXY_VERBOSE") and status >= 400:
            sys.stderr.write("[%s] API %s %s %s\n" % (
                time.strftime("%H:%M:%S"), status, self.path,
                json.dumps(payload, ensure_ascii=False)[:300]))
            sys.stderr.flush()
        self._send(status, json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8", cookie)

    def _sid(self) -> str | None:
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        jar = SimpleCookie()
        try:
            jar.load(raw)
        except Exception:  # noqa: BLE001 - 非法 cookie 视为未登录
            return None
        morsel = jar.get(COOKIE_NAME)
        return morsel.value if morsel else None

    def _session(self) -> tuple[str | None, dict | None]:
        sid = self._sid()
        return sid, STORE.get(sid)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return {}

    def _serve_static(self, path: str) -> bool:
        """静态资源（React 构建产物 index.html/assets/*），限定在静态目录内。"""
        rel = path.lstrip("/") or "index.html"
        root = STATIC_ROOT.resolve()
        target = (root / rel).resolve()
        if target.is_file() and root in target.parents:
            ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                ctype += "; charset=utf-8"
            self._send(HTTPStatus.OK, target.read_bytes(), ctype)
            return True
        return False

    # ---- routes ----
    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        if self._serve_static(path):
            return
        if routes.handle_get(self, path):
            return
        self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        path = self.path.split("?")[0]
        if routes.handle_post(self, path):
            return
        self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})


def make_server(host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    restore_session()
    updater.ensure_clean()
    return ThreadingHTTPServer((host, port), Handler)


def serve(host: str = "127.0.0.1", port: int = 8765) -> None:
    httpd = make_server(host, port)
    print(f"fxy-bridge web: http://{host}:{port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()