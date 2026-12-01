#!/usr/bin/env python3
"""生成更新清单 latest.json，放到官网 download 目录供客户端检查更新。

客户端按「主域名清单 → GitHub → Gitee」顺序取更新信息，清单命中时完全不走 GitHub。
发版时把安装包与清单一起放进 client-front 的 public/download/ 即可：

    python3 packaging/make_manifest.py \
        --version 0.6.0 \
        --notes-file release-notes-0.6.0.md \
        --asset macos=dist/FxyBridge-0.6.0-macos-arm64.zip \
        --asset windows=dist/FxyBridge-Setup-0.6.0.exe \
        --out ../financial-v5/client/client-front/public/download/latest.json

清单结构（version.py 的 manifest 源）：
    {
      "version": "0.6.0", "tag": "v0.6.0", "publishedAt": "...", "notes": "...",
      "htmlUrl": "https://...",
      "assets": {"macos": {"name": "...", "urls": ["..."], "sha256": "...", "size": 123}}
    }
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone

DEFAULT_URL_PREFIX = "https://f3.fenxi365.com/download"
DEFAULT_HTML_URL = "https://github.com/btboys/fxy-finance-rpa/releases"
PLATFORMS = ("macos", "windows")


def sha256_of(path: str) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def parse_platform_arg(raw: str, flag: str) -> tuple[str, str]:
    key, sep, value = raw.partition("=")
    if not sep or not key or not value:
        raise SystemExit(f"{flag} 需要 <平台>=<值> 形式，收到：{raw}")
    if key not in PLATFORMS:
        raise SystemExit(f"{flag} 的平台只能是 {'/'.join(PLATFORMS)}，收到：{key}")
    return key, value


def build(args: argparse.Namespace) -> dict:
    prefix = args.url_prefix.rstrip("/")
    extra_urls: dict[str, list[str]] = {p: [] for p in PLATFORMS}
    for item in args.url or []:
        platform, raw = parse_platform_arg(item, "--url")
        extra_urls[platform].extend(u.strip() for u in raw.split(",") if u.strip())

    assets: dict[str, dict] = {}
    for item in args.asset or []:
        platform, path = parse_platform_arg(item, "--asset")
        if not os.path.isfile(path):
            raise SystemExit(f"安装包不存在：{path}")
        name = os.path.basename(path)
        digest, size = sha256_of(path)
        urls = [f"{prefix}/{name}"] + [u for u in extra_urls[platform] if u not in (f"{prefix}/{name}",)]
        assets[platform] = {"name": name, "urls": urls, "sha256": digest, "size": size}
        print(f"  {platform}: {name} ({size:,} bytes, sha256 {digest[:12]}…)", file=sys.stderr)

    notes = args.notes or ""
    if args.notes_file:
        with open(args.notes_file, encoding="utf-8") as fh:
            notes = fh.read()

    version = args.version.strip().lstrip("vV")
    published = args.published_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "version": version,
        "tag": f"v{version}",
        "name": args.name or f"v{version}",
        "publishedAt": published,
        "notes": notes,
        "htmlUrl": args.html_url or DEFAULT_HTML_URL,
        "assets": assets,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成客户端更新清单 latest.json")
    parser.add_argument("--version", required=True, help="版本号，如 0.6.0（可带 v 前缀）")
    parser.add_argument("--name", help="发版标题，默认 v<version>")
    parser.add_argument("--notes", help="更新说明（Markdown）")
    parser.add_argument("--notes-file", help="从文件读取更新说明（Markdown）")
    parser.add_argument("--published-at", help="发布时间，默认当前 UTC 时间")
    parser.add_argument("--url-prefix", default=DEFAULT_URL_PREFIX,
                        help=f"安装包下载前缀，默认 {DEFAULT_URL_PREFIX}")
    parser.add_argument("--url", action="append", metavar="平台=地址1,地址2",
                        help="额外下载地址（镜像/备用），可重复")
    parser.add_argument("--asset", action="append", metavar="平台=文件路径",
                        help="安装包，如 macos=dist/FxyBridge-macos.zip，可重复")
    parser.add_argument("--html-url", help=f"下载页地址，默认 {DEFAULT_HTML_URL}")
    parser.add_argument("--out", help="输出文件路径，默认打印到标准输出")
    args = parser.parse_args(argv)

    if not args.asset:
        parser.error("至少需要一个 --asset")

    manifest = build(args)
    text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        directory = os.path.dirname(os.path.abspath(args.out))
        os.makedirs(directory, exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"已写入 {args.out}（v{manifest['version']}，{len(manifest['assets'])} 个平台）", file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
