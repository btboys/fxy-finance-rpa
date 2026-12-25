"""桌面客户端：内置 HTTP 服务 + 原生窗口（pywebview）。

没有 pywebview 时降级为系统浏览器打开同一页面，服务继续运行。
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import webbrowser

from . import __version__
from .server.app import make_server

WINDOW_TITLE = os.environ.get("FXY_BRAND_NAME", "纷析云") + "旧账导入"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _data_dir(legacy: bool = False) -> str:
    name = "JdyRpa" if legacy else "FxyBridge"
    if sys.platform == "darwin":
        return os.path.expanduser(f"~/Library/Application Support/{name}")
    if os.name == "nt":
        return os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), name)
    return os.path.expanduser("~/.local/share/jdy-rpa" if legacy else "~/.local/share/fxy-bridge")


def _default_cookie_jar() -> str:
    """会话落盘路径；首启自动迁移旧 JdyRpa 目录的 cookie，保住免登录。"""
    jar = os.path.join(_data_dir(), "jdy-cookies.json")
    legacy_jar = os.path.join(_data_dir(legacy=True), "cookies.json")
    if not os.path.exists(jar) and os.path.exists(legacy_jar):
        try:
            os.makedirs(os.path.dirname(jar), exist_ok=True)
            shutil.copy2(legacy_jar, jar)
        except OSError:
            pass
    return jar


def check_update_cli() -> int:
    """诊断入口：在打包环境里跑一次更新检查，用于排查 TLS / 更新源连通性。"""
    from .core import version

    info = version.info(force=True)
    summary = {
        "current": info.get("current"),
        "provider": info.get("provider"),
        "latest": (info.get("latest") or {}).get("version"),
        "hasUpdate": info.get("hasUpdate"),
        "canInstall": info.get("canInstall"),
        "assetUrl": (((info.get("latest") or {}).get("asset") or {}).get("urls") or [None])[0],
        "releaseUrl": info.get("releaseUrl"),
        "caBundle": version.ca_bundle(),
        "error": info.get("error"),
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if not info.get("error") else 1


def self_test() -> int:
    """打包产物冒烟：起服务，校验静态页与鉴权接口，结果写临时文件并返回退出码。"""
    port = _free_port()
    httpd = make_server("127.0.0.1", port)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    result = {"port": port}
    try:
        html = urllib.request.urlopen(base + "/", timeout=10).read().decode("utf-8")
        result["html_ok"] = "旧账导入" in html and 'id="root"' in html
        try:
            urllib.request.urlopen(base + "/api/platforms/jdy/me", timeout=10)
            result["api_me_status"] = 200
        except urllib.error.HTTPError as exc:
            result["api_me_status"] = exc.code
        try:
            raw = urllib.request.urlopen(base + "/api/version", timeout=10).read()
            vinfo = json.loads(raw.decode("utf-8"))
            result["version"] = vinfo.get("current")
            result["version_ok"] = vinfo.get("current") == __version__
        except Exception as exc:  # noqa: BLE001 - 版本接口失败同样记为冒烟失败
            result["version_ok"] = False
            result["version_error"] = f"{type(exc).__name__}: {exc}"
    except Exception as exc:  # noqa: BLE001 - 冒烟阶段记录一切
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        httpd.shutdown()
    ok = (bool(result.get("html_ok"))
          and result.get("api_me_status") == 401
          and bool(result.get("version_ok")))
    result["ok"] = ok
    path = os.path.join(tempfile.gettempdir(), "fxybridge-selftest.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False)
    print(json.dumps(result, ensure_ascii=False), file=sys.stderr)
    # 冻结后的窗口版进程可能被非守护线程/驱动句柄拖住不退出（CI 自检会一直挂着），
    # 冒烟结果已落盘，直接硬退出更可靠。窗口版（console=False）下 stdout/stderr 可能是 None。
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None:
                stream.flush()
        except (OSError, ValueError):
            pass
    os._exit(0 if ok else 1)


def main() -> int:
    if "--self-test" in sys.argv[1:]:
        return self_test()
    if "--check-update" in sys.argv[1:]:
        return check_update_cli()
    os.environ.setdefault("FXY_COOKIE_JAR", _default_cookie_jar())
    port = _free_port()
    httpd = make_server("127.0.0.1", port)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}/"

    try:
        import webview
    except ImportError:
        print(f"未安装 pywebview，改用系统浏览器：{url}")
        webbrowser.open(url)
        try:
            thread.join()
        except KeyboardInterrupt:
            pass
        finally:
            httpd.shutdown()
        return 0

    try:
        webview.create_window(WINDOW_TITLE, url, width=1360, height=860, min_size=(960, 660))
        webview.start()
    except Exception as exc:  # noqa: BLE001 - 缺 WebView2/.NET 时退回系统浏览器
        print(f"原生窗口不可用（{type(exc).__name__}: {exc}），改用系统浏览器：{url}")
        webbrowser.open(url)
        try:
            thread.join()
        except KeyboardInterrupt:
            pass
    finally:
        httpd.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())