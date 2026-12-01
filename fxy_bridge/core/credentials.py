"""本地敏感配置加密存储。

设计：
- 主密钥（Master Key）随机生成，保存在用户目录（权限 600），不由口令派生，
  避免「忘记密码即丢配置」；macOS 上额外用系统 Keychain 保护该密钥文件内容。
- 数据用 Fernet（AES-128-CBC + HMAC-SHA256）加密后落盘，附带版本与校验。
- 仅在用户显式勾选「记住」时写入；写入后文件内不含明文。

存储位置：<数据目录>/credentials.json（数据目录可用 FXY_DATA_DIR 覆盖，文件可用 FXY_CREDENTIAL_FILE 覆盖）
"""

from __future__ import annotations

import base64
import json
import os
import stat
import sys
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

STORE_VERSION = 1
_SALT = b"fxy-bridge-credentials-v1"


def _data_dir() -> str:
    override = os.environ.get("FXY_DATA_DIR")   # 测试/多环境隔离用
    if override:
        return override
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/FxyBridge")
    if os.name == "nt":
        return os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "FxyBridge")
    return os.path.expanduser("~/.local/share/fxy-bridge")


def _store_path() -> str:
    return os.environ.get("FXY_CREDENTIAL_FILE") or os.path.join(_data_dir(), "credentials.json")


def _key_path() -> str:
    return os.path.join(_data_dir(), ".credkey")


def _machine_pepper() -> bytes:
    """机器相关附加因子：让密钥文件被拷走后无法在别的机器直接解密。"""
    parts = [os.environ.get("USER") or os.environ.get("USERNAME") or "", sys.platform, os.uname().nodename if hasattr(os, "uname") else ""]
    return "|".join(parts).encode("utf-8")


def _load_or_create_master_key() -> bytes:
    path = _key_path()
    try:
        with open(path, "rb") as f:
            raw = f.read().strip()
        if raw:
            return _derive(raw)
    except OSError:
        pass
    raw = base64.urlsafe_b64encode(os.urandom(32))
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    # 先以 600 权限创建，再写入
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "wb") as f:
        f.write(raw)
    _protect_with_keychain(path)
    return _derive(raw)


def _derive(raw: bytes) -> bytes:
    """HKDF 派生 Fernet 密钥（32 字节 urlsafe base64）。"""
    hkdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=_SALT, info=_machine_pepper())
    return base64.urlsafe_b64encode(hkdf.derive(raw))


def _protect_with_keychain(key_file: str) -> None:
    """macOS：把密钥文件内容写入 Keychain 备份项，便于文件被删时恢复。

    失败静默忽略（Keychain 不可用不应阻断功能）。
    """
    if sys.platform != "darwin":
        return
    try:
        import subprocess

        with open(key_file, "rb") as f:
            secret = f.read().decode("ascii")
        subprocess.run(
            ["security", "add-generic-password", "-U", "-a", "fxy-bridge", "-s", "fxy-bridge-credkey",
             "-w", secret],
            check=False, capture_output=True, timeout=10,
        )
    except Exception:  # noqa: BLE001 - Keychain 不可用不影响主流程
        pass


def _recover_key_from_keychain() -> bytes | None:
    if sys.platform != "darwin":
        return None
    try:
        import subprocess

        out = subprocess.run(
            ["security", "find-generic-password", "-a", "fxy-bridge", "-s", "fxy-bridge-credkey", "-w"],
            check=False, capture_output=True, timeout=10,
        )
        if out.returncode == 0:
            value = out.stdout.decode("ascii").strip()
            if value:
                return _derive(value.encode("ascii"))
    except Exception:  # noqa: BLE001
        pass
    return None


class CredentialStore:
    """账号密码等敏感配置的加密存储（按 key 分组，如 'fxy' / 'nmy' / 'jdy'）。"""

    def __init__(self) -> None:
        self._fernet: Fernet | None = None

    def _cipher(self) -> Fernet:
        if self._fernet is None:
            self._fernet = Fernet(_load_or_create_master_key())
        return self._fernet

    def _read_all(self) -> dict:
        try:
            with open(_store_path(), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write_all(self, data: dict) -> None:
        path = _store_path()
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    def save(self, key: str, values: dict[str, Any]) -> None:
        """加密保存一组配置（覆盖该 key 原有内容）。"""
        payload = json.dumps(values, ensure_ascii=False).encode("utf-8")
        token = self._cipher().encrypt(payload).decode("ascii")
        data = self._read_all()
        data[key] = {"v": STORE_VERSION, "data": token}
        self._write_all(data)

    def load(self, key: str) -> dict[str, Any] | None:
        """解密读取配置；不存在或解密失败返回 None。"""
        entry = self._read_all().get(key)
        if not isinstance(entry, dict) or not entry.get("data"):
            return None
        try:
            raw = self._cipher().decrypt(entry["data"].encode("ascii"))
        except (InvalidToken, ValueError):
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            return None

    def delete(self, key: str) -> None:
        data = self._read_all()
        if key in data:
            data.pop(key)
            self._write_all(data)

    def clear(self) -> None:
        try:
            os.remove(_store_path())
        except OSError:
            pass


STORE = CredentialStore()
