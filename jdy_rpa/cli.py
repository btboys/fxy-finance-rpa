"""jdy-rpa 命令行：HTTP 方式操作精斗云工作台。"""

from __future__ import annotations

import argparse
import json
import os
import sys

from .client import ACCT_PRODUCT, JdyClient, JdyError, TwoFactorRequired, VipAuthError

COOKIE_ENV = "JDY_COOKIE_FILE"
DEFAULT_COOKIE_FILE = os.path.expanduser("~/.jdy-rpa/cookies.json")


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _client(args) -> JdyClient:
    client = JdyClient(timeout=args.timeout, verify_tls=not args.insecure)
    if not args.no_cookie:
        client.load_cookies(args.cookie_file)
    vip_cookie = os.environ.get("JDY_VIP_COOKIE")
    if vip_cookie:
        client.import_vip_cookie(vip_cookie)
    return client


def cmd_login(args) -> int:
    account = args.account or os.environ.get("JDY_ACCOUNT")
    password = args.password or os.environ.get("JDY_PASSWORD")
    if not account or not password:
        print("缺少账号或密码：用 --account/--password 或 JDY_ACCOUNT/JDY_PASSWORD", file=sys.stderr)
        return 2

    client = _client(args)
    try:
        result = client.login(account, password)
    except TwoFactorRequired as e:
        print(f"需要二次验证，纯 HTTP 登录无法完成：{e}", file=sys.stderr)
        return 3
    except JdyError as e:
        print(f"登录失败 [{e.code}]: {e}", file=sys.stderr)
        return 1

    if not args.no_cookie:
        client.save_cookies(args.cookie_file)
    _print(
        {
            "uid": result.uid,
            "corpId": result.corp_id,
            "corpName": result.corp_name,
            "userName": result.user_name,
            "cookieFile": None if args.no_cookie else args.cookie_file,
        }
    )
    return 0


def cmd_whoami(args) -> int:
    client = _client(args)
    corp = client.corp_current()
    _print(corp)
    return 0


def cmd_services(args) -> int:
    client = _client(args)
    owned = client.services(owned=True, page_size=args.page_size, page=args.page)
    shared = client.services(owned=False, page_size=args.page_size, page=args.page) if args.shared else None
    _print({"owned": owned, "shared": shared} if args.shared else owned)
    return 0


def cmd_request(args) -> int:
    """直接打一个接口，便于按需扩展 RPA 步骤。"""
    client = _client(args)
    body = json.loads(args.body) if args.body else None
    params = dict(kv.split("=", 1) for kv in args.param) if args.param else None
    resp = client.request(args.method, args.path, json_body=body, params=params, raise_on_error=False)
    try:
        _print({"status": resp.status_code, "data": resp.json()})
    except ValueError:
        print(resp.text)
    return 0 if resp.status_code < 400 else 1


def cmd_accounts(args) -> int:
    client = _client(args)
    try:
        try:
            data = client.vip_accounts(args.product_type)
        except VipAuthError:
            data = client.enter_cloud_accounting(args.product_type)
    except JdyError as e:
        print(f"账套接口不可用 [{e.code}]: {e}", file=sys.stderr)
        return 1
    _print(data)
    return 0


def cmd_desktop(args) -> int:
    from .desktop import main

    return main()


def cmd_basedata(args) -> int:
    client = _client(args)
    try:
        item = client.open_account(args.acct)
        data = client.base_data()
    except JdyError as e:
        print(f"基础资料获取失败 [{e.code}]: {e}", file=sys.stderr)
        return 1
    if args.json:
        _print({"account": item, "baseData": data})
        return 0
    print(f"账套: {item.get('name')} ({item.get('acctId')})")
    for name, rows in data.items():
        if isinstance(rows, dict):  # 财务初始余额按科目类别分组
            counts = ", ".join(f"classId {k}: {len(v)}" for k, v in rows.items())
            print(f"  {name}: {counts}")
            continue
        print(f"  {name}: {len(rows)}")
        for row in rows[:3]:
            label = row.get("name") or row.get("desc") or row.get("number") or row.get("id") if isinstance(row, dict) else row
            print(f"    - {label}")
    return 0


def cmd_web(args) -> int:
    from .webapp import serve

    serve(args.host, args.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="jdy", description="精斗云工作台 HTTP 客户端")
    p.add_argument("--cookie-file", default=os.environ.get(COOKIE_ENV, DEFAULT_COOKIE_FILE))
    p.add_argument("--timeout", type=float, default=20.0)
    p.add_argument("--no-cookie", action="store_true", help="不使用也不写入 cookie 文件")
    p.add_argument("--insecure", action="store_true", help="跳过 TLS 校验")
    sub = p.add_subparsers(dest="cmd", required=True)

    login = sub.add_parser("login", help="账号密码登录并保存会话")
    login.add_argument("--account")
    login.add_argument("--password")
    login.set_defaults(func=cmd_login)

    who = sub.add_parser("whoami", help="当前登录企业与用户")
    who.set_defaults(func=cmd_whoami)

    svc = sub.add_parser("services", help="已开通/共享的服务列表")
    svc.add_argument("--page-size", type=int, default=20)
    svc.add_argument("--page", type=int, default=1)
    svc.add_argument("--shared", action="store_true", help="同时查询共享服务")
    svc.set_defaults(func=cmd_services)

    req = sub.add_parser("request", help="透传调用任意接口")
    req.add_argument("method", choices=["GET", "POST", "PUT", "DELETE"])
    req.add_argument("path", help="例如 /workbench/api/service/corp/current")
    req.add_argument("--body", help="JSON 请求体")
    req.add_argument("--param", action="append", help="查询参数 k=v，可重复")
    req.set_defaults(func=cmd_request)

    acct = sub.add_parser("accounts", help="云会计账套列表（需产品会话）")
    acct.add_argument("--product-type", default=ACCT_PRODUCT)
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
    except JdyError as e:
        print(f"接口错误 [{e.code}]: {e}", file=sys.stderr)
        return 1
    except Exception as e:  # noqa: BLE001 - CLI 边界统一报错
        print(f"{type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
