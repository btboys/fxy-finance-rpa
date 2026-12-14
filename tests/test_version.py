"""版本与更新自检：版本比较、资产选择、缓存回退、下载校验与接口契约。

运行：python3 -m unittest tests.test_version -v
"""
import gzip
import json
import os
import ssl
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

# 测试隔离：更新缓存 / 下载目录落到临时目录
_TMP = tempfile.mkdtemp(prefix="fxy-version-")
os.environ["FXY_DATA_DIR"] = _TMP
os.environ["FXY_UPDATE_CACHE"] = os.path.join(_TMP, "update-cache.json")
os.environ["FXY_UPDATE_PREFS"] = os.path.join(_TMP, "update-prefs.json")
# 空字符串表示「不用镜像」，否则会走内置默认的主域名清单，测试不应出网
os.environ["FXY_UPDATE_PROXY"] = ""
os.environ["FXY_UPDATE_MANIFEST"] = ""
os.environ.pop("FXY_GITEE_REPO", None)
os.environ["FXY_UPDATE_DIR"] = os.path.join(_TMP, "updates")
os.environ["FXY_UPDATE_CHECK"] = "1"

from fxy_bridge.core import updater, version  # noqa: E402

PAYLOAD = b"abc"
SHA256 = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"

RELEASE = {
    "tag_name": "v9.9.9",
    "name": "v9.9.9",
    "published_at": "2026-12-01T00:00:00Z",
    "body": "### 新增\n- 版本更新信息显示\n- 自动更新",
    "html_url": "https://example.invalid/releases/v9.9.9",
    "assets": [
        {"name": "FxyBridge-macos.zip", "size": len(PAYLOAD), "browser_download_url": ""},
        {"name": "FxyBridge-Setup-9.9.9.exe", "size": len(PAYLOAD), "browser_download_url": ""},
        {"name": "FxyBridge.exe", "size": len(PAYLOAD), "browser_download_url": ""},
    ],
}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):  # noqa: N802
        if self.path.startswith(("/api", "/gitee")):
            body = json.dumps(RELEASE).encode()
            ctype = "application/json"
        elif self.path == "/asset":
            body = PAYLOAD
            ctype = "application/octet-stream"
        elif self.path == "/asset-corrupt":
            body = b"XYZ"
            ctype = "application/octet-stream"
        elif self.path == "/gz-manifest.json":
            body = gzip.compress(json.dumps(RELEASE).encode())
            ctype = "application/json"
        elif self.path == "/gz-asset":
            body = gzip.compress(PAYLOAD)
            ctype = "application/octet-stream"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        if self.path in ("/gz-manifest.json", "/gz-asset"):
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class VersionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        for asset in RELEASE["assets"]:
            asset["browser_download_url"] = cls.base + "/asset"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.httpd.server_close()

    def setUp(self):
        os.environ["FXY_UPDATE_API"] = self.base + "/api"
        for path in (os.environ["FXY_UPDATE_CACHE"],):
            if os.path.exists(path):
                os.remove(path)
        updater.reset()

    # ---- 版本比较 ----

    def test_is_newer(self):
        self.assertTrue(version.is_newer("0.6.0", "0.5.0"))
        self.assertTrue(version.is_newer("v0.5.1", "0.5.0"))
        self.assertTrue(version.is_newer("1.0", "0.9.9"))
        self.assertFalse(version.is_newer("0.5.0", "0.5.0"))
        self.assertFalse(version.is_newer("0.4.9", "0.5.0"))
        self.assertFalse(version.is_newer("", "0.5.0"))
        # 预发布不覆盖同号正式版
        self.assertFalse(version.is_newer("0.6.0-beta.1", "0.6.0"))
        self.assertTrue(version.is_newer("0.6.0", "0.6.0-beta.1"))

    def test_pick_asset_per_platform(self):
        mac = version.pick_asset(RELEASE, "macos")
        self.assertEqual(mac["name"], "FxyBridge-macos.zip")
        self.assertEqual(len(mac["urls"]), 1)
        win = version.pick_asset(RELEASE, "windows")
        self.assertEqual(win["name"], "FxyBridge-Setup-9.9.9.exe")
        self.assertIsNone(version.pick_asset(RELEASE, "other"))

    def test_pick_asset_appends_proxy_candidate(self):
        os.environ["FXY_UPDATE_PROXY"] = "https://mirror.example.com"
        try:
            mac = version.pick_asset(RELEASE, "macos")
        finally:
            os.environ["FXY_UPDATE_PROXY"] = ""
        self.assertEqual(len(mac["urls"]), 2)
        self.assertEqual(mac["urls"][1],
                         "https://mirror.example.com/" + RELEASE["assets"][0]["browser_download_url"])

    # ---- 检查与缓存 ----

    def test_check_reports_new_version(self):
        info = version.info(force=True)
        self.assertEqual(info["source"], "network")
        self.assertTrue(info["hasUpdate"])
        self.assertEqual(info["latest"]["version"], "9.9.9")
        self.assertIn("自动更新", info["latest"]["notes"])
        self.assertIsNotNone(info["checkedAt"])
        self.assertIsNone(info["error"])
        self.assertTrue(os.path.exists(os.environ["FXY_UPDATE_CACHE"]))

    def test_check_falls_back_to_cache_on_failure(self):
        version.info(force=True)
        os.environ["FXY_UPDATE_API"] = "http://127.0.0.1:1/api"
        info = version.info(force=True)
        self.assertEqual(info["source"], "cache")
        self.assertTrue(info["stale"])
        self.assertIsNotNone(info["error"])
        self.assertTrue(info["hasUpdate"])

    def test_cached_info_never_hits_network(self):
        original = version._read_payload

        def boom(_url):
            raise AssertionError("cached_info 不应出网")

        version._read_payload = boom
        try:
            self.assertIsNone(version.cached_info()["latest"])
        finally:
            version._read_payload = original
        version.info(force=True)
        self.assertIsNotNone(version.cached_info()["latest"])

    def test_prefs_persist(self):
        self.assertTrue(version.prefs()["autoUpdate"])
        self.assertFalse(version.save_prefs(autoUpdate=False)["autoUpdate"])
        self.assertFalse(version.prefs()["autoUpdate"])
        # 偏好随 /api/version 一起下发，桌面端重启后仍能沿用用户选择
        self.assertFalse(version.cached_info()["autoUpdate"])
        self.assertFalse(version.info(force=True)["autoUpdate"])
        self.assertTrue(version.save_prefs(autoUpdate=True)["autoUpdate"])

    def test_manifest_source_first(self):
        manifest = {
            "version": "9.9.9",
            "tag": "v9.9.9",
            "publishedAt": "2026-12-02T00:00:00Z",
            "notes": "### 镜像说明\n- 走国内 CDN",
            "assets": {"macos": {"urls": [self.base + "/asset"], "sha256": SHA256, "size": len(PAYLOAD)}},
        }
        path = os.path.join(_TMP, "manifest.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh, ensure_ascii=False)
        os.environ["FXY_UPDATE_MANIFEST"] = path
        try:
            info = version.info(force=True)
        finally:
            os.environ["FXY_UPDATE_MANIFEST"] = ""
        self.assertEqual(info["provider"], "manifest")
        self.assertEqual(info["providerLabel"], "镜像")
        self.assertTrue(info["hasUpdate"])
        self.assertEqual(info["latest"]["asset"]["sha256"], SHA256)
        self.assertEqual(info["latest"]["asset"]["urls"], [self.base + "/asset"])
        self.assertIn("国内 CDN", info["latest"]["notes"])

    def test_manifest_without_platform_asset_falls_through(self):
        """清单只有 Windows 包时，macOS 应继续用 GitHub 而不是「有新版但不可装」。"""
        manifest = {
            "version": "9.9.9", "tag": "v9.9.9",
            "assets": {"windows": {"urls": [self.base + "/asset"], "sha256": SHA256}},
        }
        path = os.path.join(_TMP, "manifest-windows-only.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh, ensure_ascii=False)
        os.environ["FXY_UPDATE_MANIFEST"] = path
        try:
            info = version.info(force=True)
        finally:
            os.environ["FXY_UPDATE_MANIFEST"] = ""
        self.assertEqual(info["provider"], "github")
        self.assertEqual(info["latest"]["asset"]["name"], "FxyBridge-macos.zip")

    def test_read_payload_handles_gzip(self):
        """CDN 可能不经请求就 gzip（实测 uuWAF 会压清单），必须解压后再解析。"""
        raw = version._read_payload(self.base + "/gz-manifest.json")
        self.assertEqual(raw["tag_name"], "v9.9.9")

    def test_download_decompresses_gzip_asset(self):
        asset = {
            "name": "gz.zip",
            "urls": [self.base + "/gz-asset"],
            "size": len(PAYLOAD),
            "sha256": SHA256,
            "version": "9.9.9",
        }
        with mock.patch.object(version, "is_desktop", return_value=True):
            updater.start(asset)
            self._wait_stage("downloaded")
        with open(os.path.join(os.environ["FXY_UPDATE_DIR"], asset["name"]), "rb") as fh:
            self.assertEqual(fh.read(), PAYLOAD)

    def test_manifest_html_url_becomes_release_url(self):
        manifest = {
            "version": "9.9.9", "tag": "v9.9.9",
            "htmlUrl": "https://f3.fenxi365.com/download/",
            "assets": {"macos": {"urls": [self.base + "/asset"], "sha256": SHA256}},
        }
        path = os.path.join(_TMP, "manifest-htmlurl.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh, ensure_ascii=False)
        os.environ["FXY_UPDATE_MANIFEST"] = path
        try:
            info = version.info(force=True)
        finally:
            os.environ["FXY_UPDATE_MANIFEST"] = ""
        self.assertEqual(info["releaseUrl"], "https://f3.fenxi365.com/download/")
        self.assertEqual(info["latest"]["asset"]["urls"], [self.base + "/asset"])

    def test_gitee_fallback_when_github_down(self):
        os.environ["FXY_UPDATE_API"] = "http://127.0.0.1:1/api"
        os.environ["FXY_GITEE_REPO"] = "btboys/fxy-finance-rpa"
        os.environ["FXY_GITEE_API"] = self.base + "/gitee"
        try:
            info = version.info(force=True)
        finally:
            os.environ["FXY_UPDATE_API"] = self.base + "/api"
            os.environ.pop("FXY_GITEE_REPO", None)
            os.environ.pop("FXY_GITEE_API", None)
        self.assertEqual(info["provider"], "gitee")
        self.assertTrue(info["hasUpdate"])

    def test_all_sources_down_reports_each(self):
        os.environ["FXY_UPDATE_API"] = "http://127.0.0.1:1/api"
        try:
            info = version.info(force=True)
        finally:
            os.environ["FXY_UPDATE_API"] = self.base + "/api"
        self.assertFalse(info["hasUpdate"])
        self.assertIn("GitHub", info["error"])

    def test_check_disabled(self):
        os.environ["FXY_UPDATE_CHECK"] = "0"
        try:
            info = version.info(force=True)
            self.assertFalse(info["checkEnabled"])
            self.assertTrue(info["error"])
        finally:
            os.environ["FXY_UPDATE_CHECK"] = "1"

    # ---- 下载与校验 ----

    def test_download_then_status(self):
        asset = {
            "name": "FxyBridge-macos.zip",
            "urls": [self.base + "/asset"],
            "size": len(PAYLOAD),
            "sha256": SHA256,
            "version": "9.9.9",
        }
        with mock.patch.object(version, "is_desktop", return_value=True):
            updater.start(asset)
            self._wait_stage("downloaded")
        state = updater.status()
        self.assertEqual(state["percent"], 100)
        self.assertTrue(os.path.exists(os.path.join(os.environ["FXY_UPDATE_DIR"], asset["name"])))

    def test_download_checksum_mismatch(self):
        asset = {
            "name": "bad.zip",
            "urls": [self.base + "/asset"],
            "size": len(PAYLOAD),
            "sha256": "0" * 64,
            "version": "9.9.9",
        }
        with mock.patch.object(version, "is_desktop", return_value=True):
            updater.start(asset)
            self._wait_stage("failed")
        self.assertIn("校验失败", updater.status()["error"])

    def test_download_requires_desktop(self):
        with mock.patch.object(version, "is_desktop", return_value=False):
            with self.assertRaises(updater.UpdateError):
                updater.start({"name": "x.zip", "urls": [self.base + "/asset"]})

    def test_download_falls_back_to_mirror(self):
        asset = {
            "name": "mirror.zip",
            "urls": [self.base + "/bad.zip", self.base + "/asset"],
            "size": len(PAYLOAD),
            "sha256": SHA256,
            "version": "9.9.9",
        }
        with mock.patch.object(version, "is_desktop", return_value=True):
            updater.start(asset)
            self._wait_stage("downloaded")
        self.assertEqual(updater.status()["attempt"], 2)

    def test_download_retries_when_first_mirror_is_corrupt(self):
        asset = {
            "name": "corrupt.zip",
            "urls": [self.base + "/asset-corrupt", self.base + "/asset"],
            "size": len(PAYLOAD),
            "sha256": SHA256,
            "version": "9.9.9",
        }
        with mock.patch.object(version, "is_desktop", return_value=True):
            updater.start(asset)
            self._wait_stage("downloaded")
        path = os.path.join(os.environ["FXY_UPDATE_DIR"], asset["name"])
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), PAYLOAD)

    def test_apply_requires_download(self):
        with self.assertRaises(updater.UpdateError):
            updater.apply()

    def _wait_stage(self, stage: str, timeout: float = 5.0) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if updater.status()["stage"] == stage:
                return
            time.sleep(0.05)
        self.fail(f"等待更新状态 {stage} 超时，当前 {updater.status()}")


class ManifestToolTest(unittest.TestCase):
    """清单生成脚本：产物能被 version.py 的 manifest 源直接解析。"""

    def test_generated_manifest_is_readable(self):
        # 目录名 packaging 与 PyPI 同名包冲突，按路径加载脚本而不是 import
        import importlib.util

        script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              "packaging", "make_manifest.py")
        spec = importlib.util.spec_from_file_location("make_manifest", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        make_manifest = module.main

        asset = os.path.join(_TMP, "FxyBridge-macos.zip")
        with open(asset, "wb") as fh:
            fh.write(PAYLOAD)
        out = os.path.join(_TMP, "latest.json")
        code = make_manifest([
            "--version", "v9.9.9",
            "--name", "v9.9.9",
            "--notes", "### 测试\n- 清单生成",
            f"--asset=macos={asset}",
            "--url-prefix", "https://f3.fenxi365.com/download",
            "--out", out,
        ])
        self.assertEqual(code, 0)
        with open(out, encoding="utf-8") as fh:
            manifest = json.load(fh)
        self.assertEqual(manifest["version"], "9.9.9")
        self.assertEqual(manifest["tag"], "v9.9.9")
        self.assertEqual(manifest["assets"]["macos"]["urls"],
                         ["https://f3.fenxi365.com/download/FxyBridge-macos.zip"])
        self.assertEqual(manifest["assets"]["macos"]["sha256"], SHA256)

        os.environ["FXY_UPDATE_MANIFEST"] = out
        try:
            info = version.info(force=True)
        finally:
            os.environ["FXY_UPDATE_MANIFEST"] = ""
        self.assertEqual(info["provider"], "manifest")
        self.assertTrue(info["hasUpdate"])

    def test_ca_bundle_prefers_ssl_cert_file(self):
        path = os.path.join(_TMP, "custom-ca.pem")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("-----BEGIN CERTIFICATE-----\n")
        os.environ["SSL_CERT_FILE"] = path
        try:
            self.assertEqual(version.ca_bundle(), path)
        finally:
            os.environ.pop("SSL_CERT_FILE", None)

    def test_ca_bundle_falls_back_to_certifi(self):
        os.environ.pop("SSL_CERT_FILE", None)
        cafile = version.ca_bundle()
        self.assertIsNotNone(cafile)
        self.assertTrue(os.path.isfile(cafile))
        self.assertEqual(version.ssl_context().verify_mode, ssl.CERT_REQUIRED)

    def test_version_files_in_sync(self):
        """版本号各处必须一致（含前端 lock），否则发布出去的包与 tag 会对不上。"""
        import re
        from fxy_bridge import __version__ as current

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        pyproject = re.search(r'^version = "([^"]+)"',
                              open(os.path.join(root, "pyproject.toml"), encoding="utf-8").read(),
                              re.M).group(1)
        package = json.load(open(os.path.join(root, "web", "package.json"), encoding="utf-8"))["version"]
        lock = json.load(open(os.path.join(root, "web", "package-lock.json"), encoding="utf-8"))
        self.assertEqual(current, pyproject)
        self.assertEqual(current, package)
        # lock 的顶层 version 与 packages[""].version 都要跟主版本一致，否则 npm ci 与前端元数据会漂
        self.assertEqual(current, lock["version"])
        self.assertEqual(current, (lock.get("packages") or {}).get("", {}).get("version"))

    def test_default_manifest_is_main_domain(self):
        self.assertEqual(version.DEFAULT_MANIFEST,
                         "https://f3.fenxi365.com/download/latest.json")


class VersionRouteTest(unittest.TestCase):
    """接口契约：GET /api/version 返回当前版本，且不触发外网请求。"""

    def test_get_version(self):
        from fxy_bridge.server import app

        httpd = app.make_server("127.0.0.1", 0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        port = httpd.server_address[1]
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/version", timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        finally:
            httpd.shutdown()
            httpd.server_close()
        from fxy_bridge import __version__ as current

        self.assertEqual(data["current"], current)
        self.assertIn("hasUpdate", data)
        self.assertIn("checkEnabled", data)


if __name__ == "__main__":
    unittest.main()
