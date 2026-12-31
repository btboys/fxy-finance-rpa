"""fxy-bridge 命令行：多平台旧账导入客户端（默认平台精斗云）。"""

from __future__ import annotations

import argparse
import json
import os
import sys

from .core.errors import BridgeError, SessionError, TwoFactorRequired
from .platforms import registry

COOKIE_ENV = "JDY_COOKIE_FILE"
DEFAULT_COOKIE_FILE = os.path.expanduser("~/.fxy-bridge/jdy-cookies.json")
LEGACY_COOKIE_FILE = os.path.expanduser("~/.jdy-rpa/cookies.json")


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _adapter(args):
    adapter = registry.create(args.platform)
    if adapter is None:
        raise BridgeError(f"未知平台：{args.platform}（可用：{', '.join(m['id'] for m in registry.list_platforms())}）")
    client = getattr(adapter, "client", None)
    if client is not None:  # 精斗云：会话夹具与 HTTP 参数
        client.timeout = args.timeout
        client.verify_tls = not args.insecure
        if not args.no_cookie and hasattr(client, "load_cookies"):
            path = args.cookie_file
            if path == DEFAULT_COOKIE_FILE and not os.path.exists(path) and os.path.exists(LEGACY_COOKIE_FILE):
                path = LEGACY_COOKIE_FILE
            client.load_cookies(path)
        vip_cookie = os.environ.get("JDY_VIP_COOKIE")
        if vip_cookie and hasattr(client, "import_vip_cookie"):
            client.import_vip_cookie(vip_cookie)
    # 其它命令直接用落盘会话（如诺诺的 cookie + 代账机构），login 自己会建会话
    if getattr(args, "cmd", "") != "login" and not args.no_cookie:
        try:
            adapter.restore()
        except (BridgeError, SessionError):
            pass
    return adapter


def _jdy_client(args):
    adapter = _adapter(args)
    client = getattr(adapter, "client", None)
    if client is None:
        raise BridgeError(f"{args.platform} 平台不支持该命令（精斗云专属）")
    return client


def _ask_captcha(adapter) -> str:
    """取图形验证码存成临时图片，等命令行交互输入（诺诺等需要验证码的平台）。"""
    import base64
    import tempfile

    data = adapter.captcha()
    raw = str(data.get("image") or "").split(",", 1)[-1]
    fd, path = tempfile.mkstemp(prefix="fxy-bridge-captcha-", suffix=".jpg")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(base64.b64decode(raw))
        print(f"验证码图片：{path}，请输入验证码：", file=sys.stderr, end="", flush=True)
        try:
            return sys.stdin.readline().strip()
        except (KeyboardInterrupt, OSError):
            return ""
    except (OSError, ValueError):
        return ""
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def cmd_login(args) -> int:
    prefix = args.platform.upper()
    account = args.account or os.environ.get(f"{prefix}_ACCOUNT")
    password = args.password or os.environ.get(f"{prefix}_PASSWORD")
    if not account or not password:
        print(f"缺少账号或密码：用 --account/--password 或 {prefix}_ACCOUNT/{prefix}_PASSWORD", file=sys.stderr)
        return 2

    adapter = _adapter(args)
    credentials = {"account": account, "password": password}
    if "captcha" in adapter.meta.supports:
        vcode = (args.vcode or "").strip()
        if not vcode:
            vcode = _ask_captcha(adapter)
        if not vcode:
            print("需要图形验证码", file=sys.stderr)
            return 2
        credentials["vcode"] = vcode
    try:
        result = adapter.login(credentials)
    except TwoFactorRequired as e:
        print(f"需要二次验证，纯 HTTP 登录无法完成：{e}", file=sys.stderr)
        return 3
    except BridgeError as e:
        print(f"登录失败 [{e.code}]: {e}", file=sys.stderr)
        return 1

    client = getattr(adapter, "client", None)
    if client is not None and not args.no_cookie and hasattr(client, "save_cookies"):
        client.save_cookies(args.cookie_file)
    _print({"corp": result.get("corp"), "cookieFile": None if args.no_cookie else args.cookie_file})
    return 0


def cmd_whoami(args) -> int:
    adapter = _adapter(args)
    _print(adapter.me())
    return 0


def cmd_services(args) -> int:
    client = _jdy_client(args)
    owned = client.services(owned=True, page_size=args.page_size, page=args.page)
    shared = client.services(owned=False, page_size=args.page_size, page=args.page) if args.shared else None
    _print({"owned": owned, "shared": shared} if args.shared else owned)
    return 0


def cmd_request(args) -> int:
    """直接打一个接口，便于按需扩展 RPA 步骤。"""
    client = _jdy_client(args)
    body = json.loads(args.body) if args.body else None
    params = dict(kv.split("=", 1) for kv in args.param) if args.param else None
    resp = client.request(args.method, args.path, json_body=body, params=params, raise_on_error=False)
    try:
        _print({"status": resp.status_code, "data": resp.json()})
    except ValueError:
        print(resp.text)
    return 0 if resp.status_code < 400 else 1


def cmd_accounts(args) -> int:
    adapter = _adapter(args)
    client = getattr(adapter, "client", None)
    try:
        if client is not None and args.product_type and hasattr(client, "vip_accounts"):  # 精斗云：可指定产品类型（调试）
            try:
                data = client.vip_accounts(args.product_type)
            except SessionError:
                data = client.enter_cloud_accounting(args.product_type)
        else:
            data = adapter.list_accounts()
    except SessionError as e:
        print(f"账套接口不可用 [{e.code}]: {e}", file=sys.stderr)
        return 1
    _print(data)
    return 0


def cmd_basedata(args) -> int:
    adapter = _adapter(args)
    try:
        result = adapter.basedata(args.acct)
    except NotImplementedError:
        print(f"{args.platform} 平台不支持基础资料浏览", file=sys.stderr)
        return 1
    if args.json:
        _print(result)
        return 0
    item = result["account"]
    print(f"账套: {item.get('name')} ({item.get('acctId')})")
    for name, rows in result["data"].items():
        if isinstance(rows, dict):  # 财务初始余额按科目类别分组
            counts = ", ".join(f"classId {k}: {len(v)}" for k, v in rows.items())
            print(f"  {name}: {counts}")
            continue
        print(f"  {name}: {len(rows)}")
        for row in rows[:3]:
            label = row.get("name") or row.get("desc") or row.get("number") or row.get("id") if isinstance(row, dict) else row
            print(f"    - {label}")
    return 0


def cmd_desktop(args) -> int:
    from .desktop import main

    return main()


def cmd_web(args) -> int:
    from .server.app import serve

    serve(args.host, args.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="fxy", description="纷析云旧账导入客户端（多平台桥接）")
    p.add_argument("--platform", default="jdy", help="来源平台 id（jdy 精斗云 / nmy 柠檬云 / nuo 诺诺云代账 / jc 金财代账 / yq 亿企代账，默认 jdy）")
    p.add_argument("--cookie-file", default=os.environ.get(COOKIE_ENV, DEFAULT_COOKIE_FILE))
    p.add_argument("--timeout", type=float, default=20.0)
    p.add_argument("--no-cookie", action="store_true", help="不使用也不写入 cookie 文件")
    p.add_argument("--insecure", action="store_true", help="跳过 TLS 校验")
    sub = p.add_subparsers(dest="cmd", required=True)

    login = sub.add_parser("login", help="账号密码登录并保存会话")
    login.add_argument("--account")
    login.add_argument("--password")
    login.add_argument("--vcode", help="图形验证码（需要验证码的平台；省略时取图后交互输入）")
    login.set_defaults(func=cmd_login)

    who = sub.add_parser("whoami", help="当前登录企业与用户")
    who.set_defaults(func=cmd_whoami)

    svc = sub.add_parser("services", help="已开通/共享的服务列表（精斗云）")
    svc.add_argument("--page-size", type=int, default=20)
    svc.add_argument("--page", type=int, default=1)
    svc.add_argument("--shared", action="store_true", help="同时查询共享服务")
    svc.set_defaults(func=cmd_services)

    req = sub.add_parser("request", help="透传调用任意接口（精斗云）")
    req.add_argument("method", choices=["GET", "POST", "PUT", "DELETE"])
    req.add_argument("path", help="例如 /workbench/api/service/corp/current")
    req.add_argument("--body", help="JSON 请求体")
    req.add_argument("--param", action="append", help="查询参数 k=v，可重复")
    req.set_defaults(func=cmd_request)

    acct = sub.add_parser("accounts", help="账套列表（需产品会话）")
    acct.add_argument("--product-type", default="", help="精斗云产品类型（默认 acct_v4，调试用）")
    acct.set_defaults(func=cmd_accounts)

    bd = sub.add_parser("basedata", help="获取账套基础资料（科目/凭证字/币别/辅助核算/现金流量等）")
    bd.add_argument("--acct", help="账套 ID，缺省取第一个账套")
    bd.add_argument("--json", action="store_true", help="输出完整 JSON")
    bd.set_defaults(func=cmd_basedata)

    web = sub.add_parser("web", help="启动本地 Web 界面")
    web.add_argument("--host", default="127.0.0.1")
    web.add_argument("--port", type=int, default=8765)
    web.set_defaults(func=cmd_web)

    desk = sub.add_parser("desktop", help="打开桌面客户端窗口")
    desk.set_defaults(func=cmd_desktop)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except BridgeError as e:
        print(f"接口错误 [{e.code}]: {e}", file=sys.stderr)
        return 1
    except Exception as e:  # noqa: BLE001 - CLI 边界统一报错
        print(f"{type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
