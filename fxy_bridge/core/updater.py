"""客户端自动更新：下载发行包，进程退出后由系统侧替换并重启。

流程：
    start(asset)   后台下载（进度可轮询 status()）-> stage=downloaded
    apply()        启动替换（macOS 脚本 / Windows 安装器）-> stage=applying
    schedule_exit() 当前进程退出，交给替换脚本完成收尾与重启

下载地址支持多候选（直连 + 镜像/加速），任一失败自动换下一个，成功后再按 sha256 校验。

替换策略：
    macOS   解压 zip（或挂载 dmg）得到 .app，临时脚本等本进程退出后替换整个 bundle 并 open；
    Windows 运行 Setup 静默安装（/SILENT /CLOSEAPPLICATIONS /RESTARTAPPLICATIONS）；
            便携版 exe 用批处理等进程退出后覆盖并重启。
仅冻结桌面端可安装；源码运行返回 unsupported，由前端引导到下载页。
"""

from __future__ import annotations

import gzip
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

from . import version
from .credentials import _data_dir

CHUNK = 256 * 1024
DOWNLOAD_TIMEOUT = 30.0
USER_AGENT = version.USER_AGENT

_LOCK = threading.Lock()
_STATE = {
    "stage": "idle",          # idle / downloading / downloaded / applying / failed
    "downloaded": 0,
    "total": 0,
    "percent": 0,
    "assetName": None,
    "attempt": 0,             # 当前尝试第几个下载地址
    "candidates": 0,          # 候选下载地址总数
    "error": None,
    "at": 0,
}
_DOWNLOAD: dict = {}          # {"path", "asset", "version"}
_THREAD: threading.Thread | None = None


class UpdateError(Exception):
    """下载 / 安装失败。"""


def _updates_dir() -> str:
    return os.environ.get("FXY_UPDATE_DIR") or os.path.join(_data_dir(), "updates")


def status() -> dict:
    with _LOCK:
        return dict(_STATE)


def _set(**fields) -> None:
    with _LOCK:
        _STATE.update(fields)
        _STATE["at"] = int(time.time() * 1000)


def reset() -> None:
    """清空状态与待安装记录（测试用）。"""
    global _THREAD
    with _LOCK:
        _STATE.update({"stage": "idle", "downloaded": 0, "total": 0, "percent": 0,
                       "assetName": None, "attempt": 0, "candidates": 0,
                       "error": None, "at": 0})
        _DOWNLOAD.clear()
        _THREAD = None


# ---------- 下载 ----------

def candidates(asset: dict) -> list[str]:
    """资产的下载候选地址：清单里的 urls，或单 url（兼容旧结构），去重保序。"""
    urls = asset.get("urls") if isinstance(asset, dict) else None
    if not urls and isinstance(asset, dict) and asset.get("url"):
        urls = [asset["url"]]
    return list(dict.fromkeys(u for u in (urls or []) if isinstance(u, str) and u))


def start(asset: dict) -> dict:
    """开始后台下载；重复调用返回当前状态。"""
    global _THREAD
    if not asset or not candidates(asset):
        raise UpdateError("没有匹配当前系统的更新包")
    if not version.is_desktop():
        raise UpdateError("当前为源码运行，请到下载页手动更新")
    with _LOCK:
        if _STATE["stage"] == "downloading":
            return dict(_STATE)
        if _DOWNLOAD.get("version") and _DOWNLOAD.get("version") == asset.get("version"):
            return dict(_STATE)
        _STATE.update({"stage": "downloading", "downloaded": 0, "percent": 0,
                       "assetName": asset.get("name"), "attempt": 0,
                       "candidates": len(candidates(asset)), "error": None,
                       "at": int(time.time() * 1000)})
        _STATE["total"] = int(asset.get("size") or 0)
    _THREAD = threading.Thread(target=_run, args=(asset,), name="fxy-update", daemon=True)
    _THREAD.start()
    return status()


def _run(asset: dict) -> None:
    directory = _updates_dir()
    path = os.path.join(directory, os.path.basename(asset["name"]))
    part = path + ".part"
    try:
        os.makedirs(directory, exist_ok=True)
        _download(asset, part)
        os.replace(part, path)
    except Exception as exc:  # noqa: BLE001 - 下载失败一律记录原因，不抛到线程外
        _remove(part)
        _set(stage="failed", error=str(exc) or type(exc).__name__)
        return
    with _LOCK:
        _DOWNLOAD.update({"path": path, "asset": asset, "version": asset.get("version")})
        _STATE.update({"stage": "downloaded", "percent": 100, "error": None,
                       "at": int(time.time() * 1000)})


def _download(asset: dict, dest: str) -> None:
    """多地址下载：任一地址 404 / 超时 / 校验不符都换下一个，全失败才报错。"""
    errors: list[str] = []
    expected = (asset.get("sha256") or "").lower()
    for index, url in enumerate(candidates(asset), 1):
        _set(attempt=index, downloaded=0, total=int(asset.get("size") or 0), percent=0)
        try:
            digest = _download_one(url, dest, asset)
        except UpdateError as exc:
            errors.append(str(exc))
            _remove(dest)
            continue
        if expected and digest != expected:
            errors.append("更新包校验失败（SHA256 不一致）")
            _remove(dest)
            continue
        _set(attempt=index)
        return
    raise UpdateError("；".join(errors[-2:]) or "下载更新包失败")


def _remove(path: str) -> None:
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _download_one(url: str, dest: str, asset: dict) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/octet-stream",
        "Accept-Encoding": "identity",   # 安装包不要被 CDN 压缩，否则 sha256 对不上
    })
    hasher = hashlib.sha256()
    downloaded = 0
    total = int(asset.get("size") or 0)
    last_emit = 0.0
    try:
        with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT,
                                    context=version.ssl_context()) as resp, open(dest, "wb") as fh:
            encoding = (resp.headers.get("Content-Encoding") or "").lower()
            if encoding in ("gzip", "x-gzip"):
                stream = gzip.GzipFile(fileobj=resp)
                total = 0        # 压缩后长度不等于文件长度，进度按未知处理
            elif encoding in ("", "identity"):
                stream = resp
                total = int(resp.headers.get("Content-Length") or total or 0)
            else:
                raise UpdateError(f"不支持的压缩格式：{encoding}")
            while True:
                chunk = stream.read(CHUNK)
                if not chunk:
                    break
                fh.write(chunk)
                hasher.update(chunk)
                downloaded += len(chunk)
                now = time.monotonic()
                if now - last_emit >= 0.25 or (total and downloaded >= total):
                    last_emit = now
                    _set(downloaded=downloaded, total=total,
                         percent=min(99, int(downloaded * 100 / total)) if total else 0)
    except urllib.error.HTTPError as exc:
        raise UpdateError(f"HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UpdateError(f"网络中断（{getattr(exc, 'reason', exc)}）") from exc
    return hasher.hexdigest()


# ---------- 安装 ----------

def app_bundle_path() -> str | None:
    """macOS 冻结运行时所在的 .app 路径；非 .app 结构返回 None。"""
    if sys.platform != "darwin" or not version.is_desktop():
        return None
    parts = os.path.realpath(sys.executable).split(os.sep)
    for index, part in enumerate(parts):
        if part.endswith(".app"):
            return os.sep.join(parts[: index + 1])
    return None


def apply() -> dict:
    """启动替换并返回结果；调用方需在响应写出后 schedule_exit()。"""
    with _LOCK:
        pending = dict(_DOWNLOAD)
        state = dict(_STATE)
    if state["stage"] != "downloaded" or not pending.get("path"):
        raise UpdateError("尚未下载更新包")
    if not version.is_desktop():
        raise UpdateError("当前为源码运行，不支持自动安装")
    path = pending["path"]
    if not os.path.isfile(path):
        raise UpdateError("更新包已丢失，请重新下载")
    if sys.platform == "darwin":
        result = _apply_macos(path)
    elif os.name == "nt":
        result = _apply_windows(path)
    else:
        raise UpdateError("当前系统不支持自动安装")
    _set(stage="applying", error=None)
    return result


def schedule_exit(delay: float = 1.5) -> None:
    """响应写出后由替换脚本接管，当前进程退出。"""
    timer = threading.Timer(delay, lambda: os._exit(0))
    timer.daemon = True
    timer.start()


def _find_app(root: str) -> str | None:
    for base, dirs, _files in os.walk(root):
        for name in list(dirs):
            if name.endswith(".app"):
                return os.path.join(base, name)
    return None


# 先改名做备份再解包：解包失败可回滚，避免用户的应用被删掉却没有新版本
_APPLY_SCRIPT = """#!/bin/sh
set -u
PID="$1"; NEW="$2"; TARGET="$3"; WORK="$4"
BACKUP="$TARGET.old-$$"
while kill -0 "$PID" 2>/dev/null; do sleep 0.3; done
sleep 0.4
mv "$TARGET" "$BACKUP" || exit 1
if /usr/bin/ditto "$NEW" "$TARGET"; then
  /usr/bin/xattr -dr com.apple.quarantine "$TARGET" 2>/dev/null || true
  /usr/bin/open "$TARGET"
  rm -rf "$BACKUP"
else
  rm -rf "$TARGET"
  mv "$BACKUP" "$TARGET"
  /usr/bin/open "$TARGET"
  exit 1
fi
rm -rf "$WORK"
"""


def _apply_macos(path: str) -> dict:
    target = app_bundle_path()
    if not target:
        raise UpdateError("未找到应用包，无法自动替换，请到下载页手动安装")
    if not os.access(os.path.dirname(target), os.W_OK):
        raise UpdateError(f"没有写入权限（{target}），请把应用拖到「应用程序」或手动安装")
    work = tempfile.mkdtemp(prefix="fxy-update-")
    try:
        if path.lower().endswith(".dmg"):
            new_app = _extract_dmg(path, work)
        else:
            subprocess.run(["/usr/bin/ditto", "-x", "-k", path, work],
                           check=True, timeout=300, capture_output=True)
            new_app = _find_app(work)
        if not new_app:
            raise UpdateError("更新包内未找到应用，请到下载页手动安装")
        script = os.path.join(work, "apply.sh")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(_APPLY_SCRIPT)
        os.chmod(script, 0o755)
        log_path = os.path.join(_updates_dir(), "apply.log")
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        log = open(log_path, "ab")
        subprocess.Popen(["/bin/sh", script, str(os.getpid()), new_app, target, work],
                         stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True)
        log.close()
    except (subprocess.SubprocessError, OSError) as exc:
        raise UpdateError(f"解压更新包失败：{exc}") from exc
    return {"mode": "bundle", "target": target}


def _extract_dmg(path: str, work: str) -> str | None:
    mount = os.path.join(work, "mnt")
    os.makedirs(mount, exist_ok=True)
    subprocess.run(["/usr/bin/hdiutil", "attach", "-nobrowse", "-readonly",
                    "-mountpoint", mount, path], check=True, timeout=300, capture_output=True)
    try:
        source = _find_app(mount)
        if not source:
            return None
        target = os.path.join(work, os.path.basename(source))
        subprocess.run(["/usr/bin/ditto", source, target], check=True, timeout=300, capture_output=True)
        return target
    finally:
        subprocess.run(["/usr/bin/hdiutil", "detach", mount, "-force"],
                       timeout=120, capture_output=True)


# 靠 copy 失败判断进程占用：比按 PID 匹配 tasklist 更准（不会被子串 PID 误判）
_WIN_SCRIPT = """@echo off
setlocal
set N=0
:wait
set /a N+=1
copy /Y "%~2" "%~3" >nul 2>&1
if not errorlevel 1 goto done
if %N% GEQ 60 exit /b 1
timeout /t 1 /nobreak >nul
goto wait
:done
start "" "%~3"
(goto) 2>nul & del "%~f0"
"""


def _apply_windows(path: str) -> dict:
    exe = os.path.realpath(sys.executable)
    name = os.path.basename(path)
    if re.search(r"setup.*\.exe$", name, re.I):
        subprocess.Popen([path, "/SILENT", "/CLOSEAPPLICATIONS", "/RESTARTAPPLICATIONS", "/NORESTART"],
                         close_fds=True)
        return {"mode": "installer", "target": exe}
    script = os.path.join(tempfile.gettempdir(), "fxy-update.cmd")
    with open(script, "w", encoding="mbcs", errors="replace") as fh:  # noqa: F821 - 仅 Windows 存在 mbcs
        fh.write(_WIN_SCRIPT)
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(["cmd", "/c", script, str(os.getpid()), path, exe],
                     creationflags=flags, close_fds=True)
    return {"mode": "portable", "target": exe}


def cleanup_downloads(max_age_seconds: int = 7 * 24 * 3600) -> int:
    """清理历史更新包（临时文件立即清，历史包按年龄清），返回删除数量。"""
    directory = _updates_dir()
    try:
        names = os.listdir(directory)
    except OSError:
        return 0
    now = time.time()
    removed = 0
    for name in names:
        full = os.path.join(directory, name)
        if not os.path.isfile(full):
            continue
        try:
            if name.endswith(".part"):
                os.remove(full)
                removed += 1
                continue
            if name.endswith(".log"):
                continue
            if now - os.path.getmtime(full) > max_age_seconds:
                os.remove(full)
                removed += 1
        except OSError:
            continue
    return removed


def ensure_clean() -> None:
    """启动时清理上一轮残留的更新包。"""
    try:
        cleanup_downloads()
    except Exception:  # noqa: BLE001 - 清理失败不影响启动
        pass
