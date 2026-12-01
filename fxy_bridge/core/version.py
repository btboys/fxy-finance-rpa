"""客户端版本与在线更新检查（多更新源，国内可走镜像）。

当前版本：fxy_bridge.__version__（与 pyproject.toml、web/package.json 保持一致）。

更新源按顺序尝试，任一成功即止（单个源超时 6 秒，国内直连 GitHub 慢时会快速切下一个）：
    1. FXY_UPDATE_MANIFEST   自建静态清单（OSS/CDN/内网均可）——国内推荐
    2. GitHub Releases API   默认源
    3. FXY_GITEE_REPO        Gitee 镜像仓库（国内直连快）

清单格式（可直接静态托管）：
    {
      "version": "0.6.0", "tag": "v0.6.0", "publishedAt": "...", "notes": "...",
      "htmlUrl": "https://...",
      "assets": {"macos": {"urls": ["https://cdn/a.zip"], "sha256": "...", "size": 1}}
    }

缓存：<数据目录>/update-cache.json（FXY_UPDATE_CACHE 可覆盖），默认 6 小时；
     检查失败时回退上次结果并标记 error，不阻断使用。
偏好：<数据目录>/update-prefs.json（FXY_UPDATE_PREFS 可覆盖）存 autoUpdate 与可用源。
     桌面端每次启动端口随机，浏览器 localStorage 按 origin 隔离，故偏好必须落本地服务端。

其他环境变量：FXY_UPDATE_CHECK=0 关闭出网检查；FXY_UPDATE_TIMEOUT 单源超时秒数；
FXY_UPDATE_PROXY 资产下载加速前缀（如 https://ghfast.top），作为额外候选地址。
"""

from __future__ import annotations

import gzip
import json
import os
import platform
import re
import ssl
import sys
import tempfile
import time
import urllib.error
import zlib
import urllib.request

from .. import __version__
from .credentials import _data_dir

GITHUB_REPO = "btboys/fxy-finance-rpa"
# 默认走自家主域名的 download 目录（国内直连，不经过 GitHub）：
#   安装包与 latest.json 一起放在 client-front 的 public/download/（部署后即 <主域名>/download/）
#   清单用 packaging/make_manifest.py 生成。
# 环境变量优先级更高：FXY_UPDATE_MANIFEST="" 可关闭镜像、只用 GitHub。
DEFAULT_MANIFEST = "https://f3.fenxi365.com/download/latest.json"
DEFAULT_PROXY = ""
DEFAULT_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
DEFAULT_GITEE_API = "https://gitee.com/api/v5"
RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"
CACHE_TTL_MS = 6 * 60 * 60 * 1000
DEFAULT_TIMEOUT = 6.0
USER_AGENT = f"fxy-bridge/{__version__}"

# 资产优先级（逐条匹配文件名，命中即用）：安装包优先，其次便携包。
# macOS 优先 zip：可直接解出 .app 完成原地替换；dmg 需挂载，作为兜底。
_ASSET_RULES = {
    "windows": (r"setup.*\.exe$", r"^fxybridge\.exe$"),
    "macos": (r"macos.*\.zip$", r"macos.*\.dmg$", r"\.zip$", r"\.dmg$"),
}

PROVIDER_LABELS = {"manifest": "镜像", "github": "GitHub", "gitee": "Gitee"}


class UpdateError(Exception):
    """检查更新失败（网络不可达 / 接口限流 / 无发行版本）。"""


# ---------- TLS ----------

def ca_bundle() -> str | None:
    """根证书文件路径。

    PyInstaller 打包后 Python 的 OpenSSL 默认证书目录不在包内，直接 urlopen(https)
    会报 CERTIFICATE_VERIFY_FAILED；改用随包分发的 certifi CA（SSL_CERT_FILE 优先）。
    """
    override = os.environ.get("SSL_CERT_FILE")
    if override and os.path.isfile(override):
        return override
    candidates: list[str] = []
    try:
        import certifi  # requests 的依赖，PyInstaller 会一并打包
        candidates.append(certifi.where())
    except Exception:  # noqa: BLE001 - 缺 certifi 时退回下面的包内路径
        pass
    base = getattr(sys, "_MEIPASS", None)
    if base:
        candidates.append(os.path.join(base, "certifi", "cacert.pem"))
        candidates.append(os.path.join(os.path.dirname(base), "Resources", "certifi", "cacert.pem"))
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def ssl_context() -> ssl.SSLContext:
    cafile = ca_bundle()
    return ssl.create_default_context(cafile=cafile) if cafile else ssl.create_default_context()


def decode_body(raw: bytes, encoding: str) -> bytes:
    """按 Content-Encoding 解压响应体。

    CDN/WAF 可能不经请求就压缩 JSON（实测 uuWAF 会 gzip 清单），urllib 不会自动解压。
    """
    encoding = (encoding or "").strip().lower()
    if encoding in ("", "identity"):
        return raw
    try:
        if encoding in ("gzip", "x-gzip"):
            return gzip.decompress(raw)
        if encoding == "deflate":
            return zlib.decompress(raw)
    except (OSError, zlib.error) as exc:
        raise UpdateError(f"响应解压失败（{encoding}）") from exc
    raise UpdateError(f"不支持的压缩格式：{encoding}")


# ---------- 当前环境 ----------

def platform_key() -> str:
    """发行资产对应的平台标识：macos / windows / other。"""
    if sys.platform == "darwin":
        return "macos"
    if os.name == "nt":
        return "windows"
    return "other"


def is_desktop() -> bool:
    """是否运行在打包后的桌面端（PyInstaller 冻结），源码运行不支持自替换安装。"""
    return bool(getattr(sys, "frozen", False))


def _check_enabled() -> bool:
    return str(os.environ.get("FXY_UPDATE_CHECK", "1")).lower() not in ("0", "false", "off", "no")


def _timeout() -> float:
    try:
        return max(1.0, float(os.environ.get("FXY_UPDATE_TIMEOUT") or DEFAULT_TIMEOUT))
    except ValueError:
        return DEFAULT_TIMEOUT


def _api_url() -> str:
    return (os.environ.get("FXY_UPDATE_API") or DEFAULT_API).strip()


def _env_or_default(name: str, default: str) -> str:
    """环境变量存在即以其为准（空值表示关闭该来源），否则用内置默认值。"""
    raw = os.environ.get(name)
    return (default if raw is None else raw).strip()


def _proxy() -> str:
    return _env_or_default("FXY_UPDATE_PROXY", DEFAULT_PROXY)


def _manifest_url() -> str:
    return _env_or_default("FXY_UPDATE_MANIFEST", DEFAULT_MANIFEST)


def _gitee_url(repo: str) -> str:
    base = (os.environ.get("FXY_GITEE_API") or DEFAULT_GITEE_API).strip().rstrip("/")
    return f"{base}/repos/{repo.strip('/')}/releases/latest"


# ---------- 版本比较 ----------

def _parse_version(text: str) -> tuple[int, ...]:
    """取版本主体数字序列；预发布后缀（-beta.1）单独判断，不参与主体比较。"""
    body = str(text or "").strip().split("-")[0].split("+")[0]
    return tuple(int(x) for x in re.findall(r"\d+", body)[:4])


def is_newer(latest: str, current: str) -> bool:
    """latest 是否比 current 新。无法解析时保守返回 False。"""
    a, b = _parse_version(latest), _parse_version(current)
    if not a or not b:
        return False
    width = max(len(a), len(b))
    a += (0,) * (width - len(a))
    b += (0,) * (width - len(b))
    if a != b:
        return a > b
    # 主体相同：正式版高于同号预发布版，两个预发布版不互相提示
    latest_pre = "-" in str(latest or "")
    current_pre = "-" in str(current or "")
    return current_pre and not latest_pre


# ---------- 发行解析 ----------

def _digest(asset: dict) -> str | None:
    """GitHub 2025 起提供 digest 字段（sha256:...），无则返回 None。"""
    raw = str(asset.get("digest") or "").strip().lower()
    if raw.startswith("sha256:"):
        return raw.split(":", 1)[1] or None
    custom = str(asset.get("sha256") or "").strip().lower()
    return custom or None


def _mirror_urls(url: str) -> list[str]:
    """资产候选地址：直连优先，配置了加速前缀时追加代理地址（校验仍按 sha256）。"""
    urls = [url]
    proxy = _proxy()
    if proxy and url.startswith(("http://", "https://")):
        urls.append(f"{proxy.rstrip('/')}/{url}")
    return urls


def pick_asset(release: dict, platform_name: str | None = None) -> dict | None:
    """按平台优先级从发版资产中挑出可自动安装的那个。"""
    rules = _ASSET_RULES.get(platform_name or platform_key())
    assets = [a for a in (release.get("assets") or []) if isinstance(a, dict)]
    if not rules:
        return None
    for rule in rules:
        for asset in assets:
            name = str(asset.get("name") or "")
            if not name or not re.search(rule, name, re.I):
                continue
            url = asset.get("browser_download_url") or asset.get("url")
            if not url:
                continue
            return {
                "name": name,
                "urls": _mirror_urls(url),
                "size": int(asset.get("size") or 0),
                "sha256": _digest(asset),
            }
    return None


def _normalize_release(raw: dict) -> dict:
    # 清单用自己的 version/tag 字段；GitHub/Gitee 用 tag_name，name 仅作兜底
    tag = str(raw.get("version") or raw.get("tag") or raw.get("tag_name")
              or raw.get("name") or "").strip()
    return {
        "version": tag.lstrip("vV"),
        "tag": tag,
        "name": str(raw.get("name") or tag),
        "publishedAt": raw.get("published_at") or raw.get("created_at") or raw.get("publishedAt"),
        "notes": raw.get("notes") or raw.get("body") or "",
        "htmlUrl": raw.get("html_url") or raw.get("htmlUrl") or RELEASES_PAGE,
    }


def _asset_from_manifest(raw: dict, platform_name: str | None = None) -> dict | None:
    entries = raw.get("assets")
    if not isinstance(entries, dict):
        return None
    entry = entries.get(platform_name or platform_key())
    if not isinstance(entry, dict):
        return None
    urls = [u for u in (entry.get("urls") or []) if isinstance(u, str) and u.strip()]
    if not urls:
        return None
    name = str(entry.get("name") or "").strip() or urls[0].rstrip("/").rsplit("/", 1)[-1]
    sha = str(entry.get("sha256") or "").strip().lower() or None
    try:
        size = int(entry.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    return {"name": name, "urls": urls, "size": size, "sha256": sha}


# ---------- 更新源 ----------

def sources() -> list[dict]:
    """按优先级排出可用更新源；自建镜像固定第一，其余按上次成功过的源优先。"""
    items: list[dict] = []
    manifest = _manifest_url()
    if manifest:
        items.append({"id": "manifest", "kind": "manifest", "url": manifest,
                      "label": PROVIDER_LABELS["manifest"]})
    items.append({"id": "github", "kind": "release", "url": _api_url(),
                  "label": PROVIDER_LABELS["github"]})
    gitee = (os.environ.get("FXY_GITEE_REPO") or "").strip()
    if gitee:
        items.append({"id": "gitee", "kind": "release", "url": _gitee_url(gitee),
                      "label": PROVIDER_LABELS["gitee"]})
    preferred = prefs().get("provider")
    pinned = [s for s in items if s["id"] == "manifest"]
    rest = [s for s in items if s["id"] != "manifest"]
    rest.sort(key=lambda s: 0 if s["id"] == preferred else 1)
    return pinned + rest


def _read_payload(url: str) -> dict:
    """读取更新源 JSON：支持 http(s)、file:// 和本地路径（内网共享盘）。"""
    if url.startswith(("http://", "https://")):
        req = urllib.request.Request(url, headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
        })
        try:
            with urllib.request.urlopen(req, timeout=_timeout(), context=ssl_context()) as resp:
                raw = decode_body(resp.read(), resp.headers.get("Content-Encoding"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise UpdateError("地址不存在（404）") from exc
            if exc.code in (403, 429):
                raise UpdateError("接口限流，请稍后重试") from exc
            raise UpdateError(f"HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise UpdateError(f"网络不可达（{getattr(exc, 'reason', exc)}）") from exc
    else:
        path = url[len("file://"):] if url.startswith("file://") else url
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
        except OSError as exc:
            raise UpdateError(f"读取清单失败（{exc}）") from exc
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise UpdateError("返回数据格式错误") from exc
    if not isinstance(data, dict):
        raise UpdateError("返回数据格式错误")
    return data


def _fetch(source: dict) -> tuple[dict, dict | None]:
    """取某个更新源的最新发行；统一成 (release, asset) 结构。

    清单缺少当前平台的安装包时不算命中，继续试下一个源——否则该平台会「有新版但不可装」，
    白白错过 GitHub / Gitee 上可用的产物。
    """
    raw = _read_payload(source["url"])
    release = _normalize_release(raw)
    if source["kind"] == "manifest":
        asset = _asset_from_manifest(raw)
        if asset is None:
            raise UpdateError(f"清单缺少 {platform_key()} 安装包")
    else:
        asset = pick_asset(raw)
    return release, asset


# ---------- 缓存与偏好 ----------

def _cache_path() -> str:
    return os.environ.get("FXY_UPDATE_CACHE") or os.path.join(_data_dir(), "update-cache.json")


def _prefs_path() -> str:
    return os.environ.get("FXY_UPDATE_PREFS") or os.path.join(_data_dir(), "update-prefs.json")


def _read_cache() -> dict | None:
    try:
        with open(_cache_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("release"):
        return None
    return data


def _atomic_write(path: str, payload: dict) -> bool:
    directory = os.path.dirname(os.path.abspath(path))
    try:
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".update-")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def _write_cache(payload: dict) -> None:
    _atomic_write(_cache_path(), payload)  # 缓存失败不影响本次结果


def prefs() -> dict:
    """更新偏好：autoUpdate 默认开启（只自动下载，安装仍需一次确认）。"""
    try:
        with open(_prefs_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    auto = data.get("autoUpdate")
    provider = data.get("provider")
    return {
        "autoUpdate": auto if isinstance(auto, bool) else True,
        "provider": provider if isinstance(provider, str) and provider else None,
    }


def save_prefs(**changes) -> dict:
    current = prefs()
    if isinstance(changes.get("autoUpdate"), bool):
        current["autoUpdate"] = changes["autoUpdate"]
    provider = changes.get("provider")
    if isinstance(provider, str) and provider:
        current["provider"] = provider
    _atomic_write(_prefs_path(), current)
    return current


# ---------- 检查 ----------

def _now_ms() -> int:
    return int(time.time() * 1000)


def _base() -> dict:
    return {
        "current": __version__,
        "platform": platform_key(),
        "arch": platform.machine(),
        "desktop": is_desktop(),
        "checkEnabled": _check_enabled(),
        "releaseUrl": RELEASES_PAGE,
        "latest": None,
        "hasUpdate": False,
        "canInstall": False,
        "autoUpdate": prefs()["autoUpdate"],
        "provider": None,
        "providerLabel": None,
        "checkedAt": None,
        "source": "none",
        "stale": False,
        "error": None,
    }


def _merge(base: dict, cached: dict, source: str, stale: bool) -> dict:
    release = cached.get("release") or {}
    provider = cached.get("provider") if isinstance(cached.get("provider"), str) else "github"
    base.update({
        "provider": provider,
        "providerLabel": PROVIDER_LABELS.get(provider, provider),
        "releaseUrl": release.get("htmlUrl") or base["releaseUrl"],
        "checkedAt": cached.get("checkedAt"),
        "source": source,
        "stale": stale,
    })
    if not release:
        return base
    asset = cached.get("asset")
    has_update = is_newer(release.get("version"), base["current"])
    base.update({
        "latest": {**release, "asset": asset},
        "hasUpdate": has_update,
        "canInstall": bool(has_update and asset and base["desktop"]),
    })
    return base


def cached_info() -> dict:
    """只读缓存，不出网：前端首屏显示用。"""
    base = _base()
    if not base["checkEnabled"]:
        return base
    cached = _read_cache()
    if not cached:
        return base
    return _merge(base, cached, source="cache", stale=True)


def info(force: bool = False) -> dict:
    """检查更新：命中新鲜缓存直接返回，否则依次尝试各更新源；全失败回退上次缓存。"""
    base = _base()
    if not base["checkEnabled"]:
        base["error"] = "已关闭在线更新检查"
        return base
    cached = _read_cache()
    if cached and not force:
        age = _now_ms() - int(cached.get("checkedAt") or 0)
        if age < CACHE_TTL_MS:
            return _merge(base, cached, source="cache", stale=False)
    errors: list[str] = []
    for source in sources():
        try:
            release, asset = _fetch(source)
        except UpdateError as exc:
            errors.append(f"{source['label']}：{exc}")
            continue
        if not release.get("version"):
            errors.append(f"{source['label']}：未返回版本号")
            continue
        payload = {
            "checkedAt": _now_ms(),
            "release": release,
            "asset": asset,
            "provider": source["id"],
        }
        _write_cache(payload)
        save_prefs(provider=source["id"])
        return _merge(base, payload, source="network", stale=False)
    message = "；".join(errors) or "检查更新失败"
    if cached:
        out = _merge(base, cached, source="cache", stale=True)
        out["error"] = message
        return out
    base["error"] = message
    return base
