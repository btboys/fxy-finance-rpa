"""本地 Web 界面：登录精斗云 -> 展示企业与账套列表。

零框架依赖（stdlib http.server），单进程内存会话。
"""

from __future__ import annotations

import json
import mimetypes
import os
import secrets
import sys
import threading
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .client import ACCT_PRODUCT, JdyClient, JdyError, TwoFactorRequired, VipAuthError
from .import_mapper import clean_subjects, clean_vouchers, detect_standard, load_all_vouchers

import requests


def _rows(data) -> list:
    """接口 data 兼容 {rows:[...]} 与裸数组两种形态。"""
    if isinstance(data, dict):
        return data.get("rows") or []
    if isinstance(data, list):
        return data
    return []

def _static_file() -> Path:
    base = Path(getattr(sys, "_MEIPASS", None) or Path(__file__).parent)
    for candidate in (base / "jdy_rpa" / "static" / "index.html", Path(__file__).with_name("static") / "index.html"):
        if candidate.exists():
            return candidate
    return Path(__file__).with_name("static") / "index.html"


STATIC = _static_file()
COOKIE_JAR = os.environ.get("JDY_COOKIE_JAR")
SESSIONS: dict[str, dict] = {}
LOCK = threading.Lock()
COOKIE_NAME = "jdy_sid"
RESTORED_SID: str | None = None


def _new_client() -> JdyClient:
    client = JdyClient()
    if os.environ.get("JDY_COOKIE_FILE"):
        client.load_cookies(os.environ["JDY_COOKIE_FILE"])
    elif COOKIE_JAR:
        client.load_cookies(COOKIE_JAR)
    vip_cookie = os.environ.get("JDY_VIP_COOKIE")
    if vip_cookie:
        client.import_vip_cookie(vip_cookie)
    return client


def restore_session() -> None:
    """启动时用落盘 cookie 恢复上次登录（免登录）。"""
    global RESTORED_SID
    if RESTORED_SID:
        return
    client = _new_client()
    try:
        corp = client.corp_current()
    except Exception:  # noqa: BLE001 - 无会话/网络失败都视为未登录
        return
    info = (corp or {}).get("corpInfo") or {}
    sid = secrets.token_urlsafe(24)
    with LOCK:
        SESSIONS[sid] = {
            "client": client,
            "services": _services_payload(client),
            "account": info.get("userName"),
            "lock": threading.Lock(),
        }
        RESTORED_SID = sid


def _corp_payload(client: JdyClient) -> dict:
    corp = client.corp_current() or {}
    info = corp.get("corpInfo") or {}
    return {
        "corpId": info.get("corpId"),
        "corpName": info.get("corpName"),
        "userName": info.get("userName"),
        "corpCertState": info.get("corpCertState"),
        "loginAccount": corp.get("loginAccount"),
    }


def _services_payload(client: JdyClient) -> dict:
    owned = client.services(page_size=50) or {}
    items = []
    for item in owned.get("itemList") or []:
        items.append(
            {
                "name": item.get("serviceName") or item.get("name"),
                "type": item.get("serviceType"),
                "status": item.get("serviceStatus"),
            }
        )
    return {"count": owned.get("count", len(items)), "items": items}


def _normalize_accounts(data: dict) -> dict:
    items = []
    for row in data.get("items") or []:
        items.append(
            {
                "acctId": row.get("acctId") or row.get("dbid"),
                "number": row.get("number"),
                "name": row.get("name"),
                "year": row.get("currentYear"),
                "period": row.get("currentPeriod"),
                "modifyName": row.get("modifyName"),
                "modifyTime": row.get("modifyTime"),
            }
        )
    return {"total": data.get("records", len(items)), "items": items}


# ---------- 纷析云授权桥接（旧账批量导入：客户端编排，服务端执行导入） ----------

def _fxy(sess: dict) -> dict | None:
    return sess.get("fxy") if sess else None


def _fxy_call(fxy: dict, method: str, path: str, body: dict | None = None, timeout=(10, 1800)):
    """调用纷析云服务端接口（带 v5token 授权头），解包 JsonResult。"""
    resp = requests.request(
        method, fxy["api"] + path,
        json=body, headers={"v5token": fxy["token"]}, timeout=timeout,
    )
    try:
        data = resp.json()
    except ValueError:
        raise JdyError(f"纷析云服务端返回非 JSON ({resp.status_code})，请检查服务器地址")
    if not data.get("success"):
        raise JdyError(data.get("msg") or f"纷析云接口错误 ({resp.status_code})", str(data.get("code")))
    return data.get("data")


class Handler(BaseHTTPRequestHandler):
    server_version = "jdy-rpa"

    def log_message(self, fmt, *args):  # 静音，交给上层日志
        pass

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
        return sid, SESSIONS.get(sid) if sid else None

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return {}

    # ---- routes ----
    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        # 静态资源（React 构建产物 index.html/assets/* 与 workbench.html），限定在静态目录内
        rel = path.lstrip("/") or "index.html"
        root = STATIC.parent.resolve()
        target = (root / rel).resolve()
        if target.is_file() and root in target.parents:
            ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                ctype += "; charset=utf-8"
            self._send(HTTPStatus.OK, target.read_bytes(), ctype)
            return
        if path == "/api/me":
            sid, sess = self._session()
            cookie = None
            if not sess and RESTORED_SID and RESTORED_SID in SESSIONS:
                sid, sess = RESTORED_SID, SESSIONS[RESTORED_SID]
                cookie = f"{COOKIE_NAME}={sid}; Path=/; HttpOnly; SameSite=Lax"
            if not sess or not sess.get("client"):
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "未登录"})
                return
            client: JdyClient = sess["client"]
            try:
                self._json(HTTPStatus.OK, {"corp": _corp_payload(client), "services": sess["services"]}, cookie=cookie)
            except JdyError as e:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": str(e), "code": e.code})
            return
        if path == "/api/basedata":
            _, sess = self._session()
            if not sess or not sess.get("client"):
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "未登录"})
                return
            from urllib.parse import parse_qs, urlparse

            acct = (parse_qs(urlparse(self.path).query).get("acct") or [""])[0]
            client: JdyClient = sess["client"]
            try:
                with sess["lock"]:
                    item = client.open_account(acct or None)
                    info = client.account_info()
                    data = client.base_data()
            except VipAuthError as e:
                self._json(HTTPStatus.CONFLICT, {"error": str(e), "raw": e.payload})
                return
            except JdyError as e:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": str(e), "code": e.code})
                return
            def _count(value):
                if isinstance(value, list):
                    return len(value)
                total = 0
                for sub in value.values():
                    total += len(sub.get("rows") or []) if isinstance(sub, dict) else len(sub)
                return total

            counts = {k: _count(v) for k, v in data.items()}
            self._json(
                HTTPStatus.OK,
                {
                    "account": {"acctId": item.get("acctId"), "name": item.get("name")},
                    "info": info,
                    "counts": counts,
                    "data": data,
                },
            )
            return
        if path == "/api/assets":
            _, sess = self._session()
            if not sess or not sess.get("client"):
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "未登录"})
                return
            from urllib.parse import parse_qs, urlparse

            qs = parse_qs(urlparse(self.path).query)
            acct = (qs.get("acct") or [""])[0]
            period = (qs.get("period") or [""])[0]
            try:
                page = max(1, int((qs.get("page") or ["1"])[0]))
            except ValueError:
                page = 1
            client: JdyClient = sess["client"]
            try:
                with sess["lock"]:
                    if not getattr(client, "_fi_base", None) or getattr(client, "account_id", None) != str(acct):
                        client.open_account(acct or None)
                    info = client.account_info()
                    period = period or str(info.get("CURPERIOD") or "")
                    types = client.asset_types()
                    cards = client.asset_cards(period, page=page, rows=50)
            except VipAuthError as e:
                self._json(HTTPStatus.CONFLICT, {"error": str(e), "raw": e.payload})
                return
            except JdyError as e:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": str(e), "code": e.code})
                return
            rows = []
            for item in cards.get("rows") or []:
                card = item.get("card") or {}
                rows.append(
                    {
                        "number": card.get("number"),
                        "name": card.get("name"),
                        "typeName": item.get("typeName"),
                        "departmentName": item.get("departmentName"),
                        "beginDate": card.get("beginDate"),
                        "orgVal": card.get("orgVal"),
                        "deprService": card.get("deprService"),
                        "netValEnd": card.get("netValEnd"),
                        "perDepreciation": card.get("perDepreciation"),
                        "lifePeriods": card.get("lifePeriods"),
                        "usagePeriods": card.get("usagePeriods"),
                        "salvageRate": card.get("salvageRate"),
                        "state": card.get("state"),
                    }
                )
            self._json(
                HTTPStatus.OK,
                {
                    "period": period,
                    "records": cards.get("records"),
                    "pages": cards.get("totalPage"),
                    "page": cards.get("page", page),
                    "types": [
                        {
                            "number": x.get("number"),
                            "name": x.get("name"),
                            "usageYear": x.get("usageYear"),
                            "salvageRate": x.get("salvageRate"),
                        }
                        for x in types
                    ],
                    "rows": rows,
                },
            )
            return
        if path == "/api/vouchers":
            _, sess = self._session()
            if not sess or not sess.get("client"):
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "未登录"})
                return
            from urllib.parse import parse_qs, urlparse

            qs = parse_qs(urlparse(self.path).query)
            acct = (qs.get("acct") or [""])[0]
            to_period = (qs.get("to") or [""])[0]
            from_period = (qs.get("from") or [""])[0] or to_period
            try:
                page = max(1, int((qs.get("page") or ["1"])[0]))
            except ValueError:
                page = 1
            client: JdyClient = sess["client"]
            try:
                with sess["lock"]:
                    if not getattr(client, "_fi_base", None) or getattr(client, "account_id", None) != str(acct):
                        client.open_account(acct or None)
                    data = client.vouchers(from_period, to_period, page=page, page_size=50)
            except VipAuthError as e:
                self._json(HTTPStatus.CONFLICT, {"error": str(e), "raw": e.payload})
                return
            except JdyError as e:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": str(e), "code": e.code})
                return
            rows = [
                {
                    "voucherNo": r.get("voucherNo"),
                    "date": r.get("date"),
                    "period": r.get("yearPeriod"),
                    "explanation": r.get("explanation"),
                    "debit": r.get("debitTotal"),
                    "credit": r.get("creditTotal"),
                    "userName": r.get("userName"),
                    "checked": r.get("checked"),
                    "checkName": r.get("checkName"),
                    "posted": r.get("posted"),
                }
                for r in (data.get("rows") or [])
            ]
            self._json(
                HTTPStatus.OK,
                {
                    "records": data.get("records"),
                    "pages": data.get("totalPage"),
                    "page": data.get("page", page),
                    "totalDebit": data.get("totalDebit"),
                    "totalCredit": data.get("totalCredit"),
                    "rows": rows,
                },
            )
            return
        if path == "/api/accounts":
            _, sess = self._session()
            if not sess or not sess.get("client"):
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "未登录"})
                return
            client: JdyClient = sess["client"]
            try:
                try:
                    data = client.vip_accounts()
                except VipAuthError:
                    data = client.enter_cloud_accounting()
                self._json(HTTPStatus.OK, {"accounts": _normalize_accounts(data)})
            except VipAuthError as e:
                self._json(HTTPStatus.CONFLICT, {"error": "需要云会计产品会话", "detail": str(e), "raw": e.payload})
            except JdyError as e:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": str(e), "code": e.code})
            return
        if path == "/api/fxy/me":
            _, sess = self._session()
            fxy = _fxy(sess)
            if not fxy:
                self._json(HTTPStatus.OK, {"authorized": False})
                return
            self._json(HTTPStatus.OK, {
                "authorized": True, "baseUrl": fxy["base"],
                "user": fxy.get("user"), "jdy": bool(fxy.get("jdy")),
            })
            return
        if path == "/api/fxy/accounts":
            _, sess = self._session()
            fxy = _fxy(sess)
            if not fxy:
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "请先授权纷析云账号"})
                return
            client = sess.get("client")
            if not client:
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "请先登录精斗云账号"})
                return
            try:
                with sess["lock"]:
                    try:
                        data = client.vip_accounts()
                    except VipAuthError:
                        data = client.enter_cloud_accounting()
                items = data.get("items") or []
                for it in items:
                    it["standard"] = detect_standard([], [], it)
                self._json(HTTPStatus.OK, {"accounts": items})
            except VipAuthError as e:
                self._json(HTTPStatus.CONFLICT, {"error": str(e)})
            except JdyError as e:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": str(e)})
            return
        self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path == "/api/login":
            data = self._body()
            account = (data.get("account") or "").strip()
            password = data.get("password") or ""
            if not account or not password:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "请输入账号和密码"})
                return
            client = _new_client()
            try:
                result = client.login(account, password)
            except TwoFactorRequired as e:
                self._json(HTTPStatus.CONFLICT, {"error": "该账号开启二次验证，无法纯 HTTP 登录", "detail": str(e)})
                return
            except JdyError as e:
                self._json(HTTPStatus.UNAUTHORIZED, {"error": str(e), "code": e.code})
                return
            except Exception as e:  # noqa: BLE001 - 网络异常统一报错
                self._json(HTTPStatus.BAD_GATEWAY, {"error": f"{type(e).__name__}: {e}"})
                return
            if COOKIE_JAR:
                try:
                    client.save_cookies(COOKIE_JAR)
                except OSError:
                    pass
            sid = secrets.token_urlsafe(24)
            services = _services_payload(client)
            with LOCK:
                SESSIONS[sid] = {"client": client, "services": services, "account": account, "lock": threading.Lock()}
            self._json(
                HTTPStatus.OK,
                {"corp": _corp_payload(client), "services": services},
                cookie=f"{COOKIE_NAME}={sid}; Path=/; HttpOnly; SameSite=Lax",
            )
            return
        if path == "/api/logout":
            sid, _ = self._session()
            with LOCK:
                SESSIONS.pop(sid, None)
            self._json(HTTPStatus.OK, {"ok": True}, cookie=f"{COOKIE_NAME}=; Path=/; Max-Age=0")
            return
        if path == "/api/fxy/login":
            data = self._body()
            base = (data.get("baseUrl") or "").strip().rstrip("/")
            mobile = (data.get("mobile") or "").strip()
            password = data.get("password") or ""
            if not base.startswith(("http://", "https://")):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "服务器地址需以 http:// 或 https:// 开头"})
                return
            if not mobile or not password:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "请输入纷析云账号和密码"})
                return
            try:
                # 兼容两种部署：后端直连（/login）与前端 nginx 代理（/api/login，SPA 根路径返回 HTML）
                body = None
                api_base = base
                for prefix in ("", "/api"):
                    try:
                        resp = requests.post(base + prefix + "/login",
                                             data={"mobile": mobile, "password": password, "device": "pc"},
                                             timeout=(10, 30))
                        body = resp.json()
                        api_base = base + prefix
                        break
                    except ValueError:
                        continue
            except requests.RequestException as e:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": f"连接纷析云失败：{e}"})
                return
            if body is None:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": "服务器返回非 JSON，请检查服务器地址是否正确"})
                return
            if not body.get("success"):
                self._json(HTTPStatus.UNAUTHORIZED, {"error": body.get("msg") or "账号或密码错误"})
                return
            user = body.get("data") or {}
            if user.get("forceChangePassword"):
                self._json(HTTPStatus.CONFLICT, {"error": "该账号需先在网页端修改默认密码后再授权"})
                return
            token = resp.headers.get("Token-Value")
            if not token:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": "纷析云登录未返回授权令牌"})
                return
            sid, sess = self._session()
            cookie = None
            if not sess:
                sid = secrets.token_urlsafe(24)
                sess = {"client": None, "services": None, "account": None, "lock": threading.Lock()}
                with LOCK:
                    SESSIONS[sid] = sess
                cookie = f"{COOKIE_NAME}={sid}; Path=/; HttpOnly; SameSite=Lax"
            sess["fxy"] = {"base": base, "api": api_base, "token": token, "user": user.get("realName") or mobile, "jdy": False}
            self._json(HTTPStatus.OK, {"user": sess["fxy"]["user"], "baseUrl": base}, cookie=cookie)
            return
        if path == "/api/fxy/jdy-login":
            _, sess = self._session()
            fxy = _fxy(sess)
            if not fxy:
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "请先授权纷析云账号"})
                return
            data = self._body()
            account = (data.get("account") or "").strip()
            password = data.get("password") or ""
            if not account or not password:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "请输入精斗云账号和密码"})
                return
            # 精斗云登录在客户端本地执行（释放服务端压力），会话同时供工作台浏览使用
            client = _new_client()
            try:
                client.login(account, password)
            except TwoFactorRequired as e:
                self._json(HTTPStatus.CONFLICT, {"error": "该账号开启二次验证，无法纯 HTTP 登录", "detail": str(e)})
                return
            except JdyError as e:
                self._json(HTTPStatus.UNAUTHORIZED, {"error": str(e), "code": e.code})
                return
            except Exception as e:  # noqa: BLE001
                self._json(HTTPStatus.BAD_GATEWAY, {"error": f"{type(e).__name__}: {e}"})
                return
            sess["client"] = client
            sess["services"] = _services_payload(client)
            sess["account"] = account
            fxy["jdy"] = True
            self._json(HTTPStatus.OK, {"corp": _corp_payload(client)})
            return
        if path == "/api/fxy/import":
            _, sess = self._session()
            fxy = _fxy(sess)
            if not fxy:
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "请先授权纷析云账号"})
                return
            client = sess.get("client")
            if not client:
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "请先登录精斗云账号"})
                return
            data = self._body()
            if not data.get("acctId") or not data.get("companyName"):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "缺少账套或单位名称"})
                return
            # 拉取与清洗在客户端本地执行，服务端只接收清洗后数据建账导入
            try:
                with sess["lock"]:
                    client.open_account(str(data["acctId"]))
                    info = client.account_info()
                    to_period = str(info.get("CURPERIOD") or "").strip()
                    if not to_period:
                        import datetime
                        to_period = datetime.date.today().strftime("%Y%m")
                    accounts = _rows(client.fi("GET", "/bs/v1/account/list", params={"expand": "true"}))
                    classes = _rows(client.fi("GET", "/gl/v1/itemClass"))
                    acct_classes = _rows(client.fi("GET", "/bs/v1/account-class"))
                    voucher_rows = load_all_vouchers(client, to_period)
            except (JdyError, VipAuthError) as e:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": f"精斗云数据拉取失败：{e}"})
                return
            if not accounts:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": "精斗云账套科目数据为空，无法导入"})
                return
            if not voucher_rows:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": "精斗云账套凭证数据为空，无法导入"})
                return
            subjects = clean_subjects(accounts, {str(c.get("id")): str(c.get("name") or "") for c in classes})
            vouchers = clean_vouchers(voucher_rows)
            # 会计准则匹配账套实际准则：类别名/编码/初始化参数识别，用户手动改过的行优先
            detected = detect_standard(acct_classes, [s["code"] for s in subjects],
                                       {**info, **(getattr(client, "init_data", None) or {})})
            standard = detected if (data.get("standardAuto") and detected) else (data.get("accountStandard") or "SMALL_BUSINESS")
            try:
                _fxy_call(fxy, "POST", "/sync/jdy/push", {
                    "companyName": data["companyName"],
                    "vatType": data.get("vatType") or "SMALL_SCALE",
                    "accountStandard": standard,
                    "subjects": subjects,
                    "vouchers": vouchers,
                })
            except JdyError as e:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": str(e)})
                return
            except requests.RequestException as e:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": f"连接纷析云失败：{e}"})
                return
            self._json(HTTPStatus.OK, {"ok": True, "subjects": len(subjects), "vouchers": len(vouchers), "standard": standard})
            return
        if path == "/api/fxy/logout":
            _, sess = self._session()
            if sess:
                sess.pop("fxy", None)
            self._json(HTTPStatus.OK, {"ok": True})
            return
        self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})


def make_server(host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    restore_session()
    return ThreadingHTTPServer((host, port), Handler)


def serve(host: str = "127.0.0.1", port: int = 8765) -> None:
    httpd = make_server(host, port)
    print(f"jdy-rpa web: http://{host}:{port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
