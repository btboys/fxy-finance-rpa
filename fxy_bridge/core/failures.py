"""导入失败记录（本地落盘，供客户端事后二次查阅）。

背景：批量导入失败的提示是 toast，几秒后消失；且桌面端每次启动端口不同，
localStorage 按 origin 隔离无法跨重启保留。故失败记录由本地服务端统一落盘：
    <数据目录>/import-failures.json      （可用 FXY_FAILURES_FILE 覆盖）

每条记录：{platform, acctId, name, msg, code, at(毫秒)}；同一账套重复失败只保留最新一条，
按时间倒序，最多 200 条。导入成功后自动移除该账套的旧失败记录。
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time

from .credentials import _data_dir

MAX_RECORDS = 200

_LOCK = threading.Lock()


def _path() -> str:
    return os.environ.get("FXY_FAILURES_FILE") or os.path.join(_data_dir(), "import-failures.json")


def _read() -> list[dict]:
    try:
        with open(_path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    return [x for x in items if isinstance(x, dict)]


def _write(items: list[dict]) -> None:
    path = _path()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".failures-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"items": items}, f, ensure_ascii=False, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load(platform: str | None = None) -> list[dict]:
    """读取失败记录（按时间倒序）；platform 为空时返回全部。"""
    with _LOCK:
        items = _read()
    if platform:
        items = [x for x in items if str(x.get("platform")) == str(platform)]
    return items


def record(platform: str, *, acct_id, name: str, message: str, code: str = "") -> dict:
    """记录一次导入失败；同一账套只保留最新一条。"""
    entry = {
        "platform": platform,
        "acctId": str(acct_id),
        "name": name or str(acct_id),
        "msg": message,
        "code": code or "",
        "at": int(time.time() * 1000),
    }
    with _LOCK:
        items = [x for x in _read()
                 if not (str(x.get("platform")) == platform and str(x.get("acctId")) == entry["acctId"])]
        items.insert(0, entry)
        _write(items[:MAX_RECORDS])
    return entry


def drop(platform: str, acct_id) -> None:
    """导入成功后移除该账套的失败记录。"""
    with _LOCK:
        items = _read()
        kept = [x for x in items
                if not (str(x.get("platform")) == platform and str(x.get("acctId")) == str(acct_id))]
        if len(kept) != len(items):
            _write(kept)


def clear(platform: str) -> int:
    """清空指定平台的失败记录，返回删除条数。"""
    with _LOCK:
        items = _read()
        kept = [x for x in items if str(x.get("platform")) != str(platform)]
        if len(kept) != len(items):
            _write(kept)
        return len(items) - len(kept)
