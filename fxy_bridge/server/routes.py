"""泛化 API 路由：平台无关编排 + 纷析云授权。

路由契约：
    GET  /api/platforms                     平台卡片（注册表驱动）
    GET  /api/platforms/{id}/me             当前登录信息（含免登录恢复回退）
    GET  /api/platforms/{id}/accounts       账套列表（含准则自动识别）
    GET  /api/platforms/{id}/corps          多企业列表（能力 corp）
    POST /api/platforms/{id}/corp           切换当前企业（body: userId）
    POST /api/platforms/{id}/qr             扫码登录取二维码（能力 qr）
    POST /api/platforms/{id}/qr-poll        轮询扫码状态（body: key）
    GET  /api/platforms/{id}/captcha        图形验证码图片（能力 captcha）
    GET  /api/platforms/{id}/basedata|vouchers|assets   工作台浏览（按适配器能力）
    POST /api/platforms/{id}/login|logout   来源平台登录/登出
    GET  /api/fxy/me                        纷析云授权态
    POST /api/fxy/login|logout              纷析云授权/解除
    POST /api/import                        批量导入单账套（platform + acctId + companyName + ...）
    GET  /api/failures/{platform}           导入失败记录（本地落盘，可二次查阅）
    POST /api/failures/{platform}/clear     清空该平台失败记录
    GET  /api/version                       当前版本 + 缓存的更新检查结果（不出网）
    POST /api/version/check                 检查更新（body force=true 绕过 6 小时缓存）
    POST /api/update/download               下载匹配当前系统的更新包（后台，进度轮询）
    GET  /api/update/status                 下载 / 安装进度
    POST /api/update/apply                  安装并重启（仅桌面端）
    POST /api/update/prefs                  保存更新偏好（autoUpdate）

错误语义：未登录 401 · 产品会话失效 409 · 上游错误 502 · 能力不支持 404。
"""

from __future__ import annotations

import re
import threading
import time
from http import HTTPStatus

import requests

from ..core import failures, subject_codes, updater, version
from ..core.errors import BridgeError, SessionError, TwoFactorRequired
from ..fxy.client import FxyClient
from ..platforms import registry

_PLATFORM_ROUTE = re.compile(r"^/api/platforms/([a-z0-9_-]+)(?:/([a-z-]+))?$")
_FAILURES_ROUTE = re.compile(r"^/api/failures/([a-z0-9_-]+)(/clear)?$")


def _platform_meta(platform_id: str) -> dict | None:
    return next((m for m in registry.list_platforms() if m["id"] == platform_id), None)


def _slot(h, platform_id: str):
    """取平台会话槽；无会话时回退到启动恢复的会话（免登录）。"""
    from .app import COOKIE_NAME, STORE

    sid, sess = h._session()
    cookie = None
    slot = STORE.platform_slot(sess, platform_id)
    if not slot and STORE.restored_sid:
        restored = STORE.get(STORE.restored_sid)
        rslot = STORE.platform_slot(restored, platform_id)
        if rslot:
            sid, sess, slot = STORE.restored_sid, restored, rslot
            cookie = f"{COOKIE_NAME}={sid}; Path=/; HttpOnly; SameSite=Lax"
    return sess, slot, cookie


def _bridge_error(h, e: BridgeError) -> None:
    h._json(HTTPStatus.BAD_GATEWAY, {"error": str(e), "code": e.code})


def _session_error(h, e: SessionError) -> None:
    h._json(HTTPStatus.CONFLICT, {"error": str(e), "raw": e.payload})


# ---------- GET ----------

def handle_get(h, path: str) -> bool:
    from .app import COOKIE_NAME, STORE

    if path == "/api/platforms":
        h._json(HTTPStatus.OK, {"platforms": registry.list_platforms()})
        return True

    if path == "/api/version":
        h._json(HTTPStatus.OK, version.cached_info())
        return True

    if path == "/api/update/status":
        h._json(HTTPStatus.OK, updater.status())
        return True

    fm = _FAILURES_ROUTE.match(path)
    if fm and not fm.group(2):
        pid_ = fm.group(1)
        h._json(HTTPStatus.OK, {
            "failures": failures.load(pid_, "failure"),
            "warnings": failures.load(pid_, "warning"),
        })
        return True

    if path == "/api/fxy/me":
        sid, sess = h._session()
        cookie = None
        fxy = (sess or {}).get("fxy")
        # 无 cookie 时回退到启动恢复的会话（重启后免重新授权）
        if not fxy and STORE.restored_sid:
            restored = STORE.get(STORE.restored_sid)
            if restored and restored.get("fxy"):
                sid, sess, fxy = STORE.restored_sid, restored, restored["fxy"]
                cookie = f"{COOKIE_NAME}={sid}; Path=/; HttpOnly; SameSite=Lax"
        if not fxy:
            h._json(HTTPStatus.OK, {"authorized": False})
            return True
        h._json(HTTPStatus.OK, {
            "authorized": True,
            "baseUrl": fxy.base,
            "user": fxy.user,
            "platforms": list((sess.get("platforms") or {}).keys()),
        }, cookie=cookie)
        return True

    m = _PLATFORM_ROUTE.match(path)
    if not m:
        return False
    pid, action = m.group(1), m.group(2)
    meta = _platform_meta(pid)
    if not meta:
        h._json(HTTPStatus.NOT_FOUND, {"error": f"未知平台：{pid}"})
        return True
    if action == "captcha":
        _platform_captcha(h, pid, meta)
        return True
    sess, slot, cookie = _slot(h, pid)
    if not slot:
        h._json(HTTPStatus.UNAUTHORIZED, {"error": "未登录"})
        return True
    adapter = slot["adapter"]
    try:
        if action == "me":
            data = adapter.me()
            data["account"] = slot.get("account") or (data.get("corp") or {}).get("loginAccount")
            h._json(HTTPStatus.OK, data, cookie=cookie)
        elif action == "corps":
            with sess["lock"]:
                data = adapter.corps()
            h._json(HTTPStatus.OK, data, cookie=cookie)
        elif action == "accounts":
            with sess["lock"]:
                data = adapter.list_accounts()
            _mark_imported(sess, data)
            h._json(HTTPStatus.OK, {"accounts": data})
        else:
            h._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
    except NotImplementedError:
        h._json(HTTPStatus.NOT_FOUND, {"error": f"平台 {meta['name']} 不支持该功能"})
    except SessionError as e:
        _session_error(h, e)
    except BridgeError as e:
        _bridge_error(h, e)
    return True


def _mark_imported(sess: dict, accounts: dict) -> None:
    """比对纷析云已有账套，给来源账套标注 imported / importedAs。

    判定规则：来源账套名与新账套单位名（用户可改）一致，或与纷析云中同来源平台
    （syncType 命中平台名）的同名账套一致，即视为已导入。
    读取纷析云列表失败时降级为不标注，不阻断账套加载。
    """
    fxy = sess.get("fxy")
    if not fxy:
        return
    try:
        existing = fxy.account_sets()
    except BridgeError:
        return
    by_name: dict[str, dict] = {}
    for row in existing:
        name = str(row.get("companyName") or "").strip()
        if name:
            by_name.setdefault(name, row)
    for item in accounts.get("items") or []:
        name = str(item.get("name") or "").strip()
        hit = by_name.get(name)
        item["imported"] = bool(hit)
        item["importedAs"] = (hit or {}).get("companyName")
        item["importedId"] = (hit or {}).get("id")


# ---------- POST ----------

def handle_post(h, path: str) -> bool:
    from .app import COOKIE_NAME, STORE

    if path == "/api/fxy/login":
        data = h._body()
        base = (data.get("baseUrl") or "").strip().rstrip("/")
        mobile = (data.get("mobile") or "").strip()
        password = data.get("password") or ""
        if not base.startswith(("http://", "https://")):
            h._json(HTTPStatus.BAD_REQUEST, {"error": "服务器地址需以 http:// 或 https:// 开头"})
            return True
        if not mobile or not password:
            h._json(HTTPStatus.BAD_REQUEST, {"error": "请输入纷析云账号和密码"})
            return True
        try:
            fxy = FxyClient.login(base, mobile, password, remember=data.get("remember", True) is not False)
        except BridgeError as e:
            status = {"UNAUTHORIZED": HTTPStatus.UNAUTHORIZED, "CONFLICT": HTTPStatus.CONFLICT}.get(
                e.code, HTTPStatus.BAD_GATEWAY)
            h._json(status, {"error": str(e)})
            return True
        sid, sess = h._session()
        cookie = None
        if not sess:
            sid, sess = STORE.create()
            cookie = f"{COOKIE_NAME}={sid}; Path=/; HttpOnly; SameSite=Lax"
        sess["fxy"] = fxy
        h._json(HTTPStatus.OK, {"user": fxy.user, "baseUrl": fxy.base}, cookie=cookie)
        return True

    if path == "/api/fxy/logout":
        _, sess = h._session()
        if sess:
            sess["fxy"] = None
        FxyClient.clear_session()
        h._json(HTTPStatus.OK, {"ok": True})
        return True

    if path == "/api/version/check":
        force = bool((h._body() or {}).get("force"))
        h._json(HTTPStatus.OK, version.info(force=force))
        return True

    if path == "/api/update/prefs":
        body = h._body() or {}
        if not isinstance(body.get("autoUpdate"), bool):
            h._json(HTTPStatus.BAD_REQUEST, {"error": "autoUpdate 需为布尔值"})
            return True
        h._json(HTTPStatus.OK, version.save_prefs(autoUpdate=body["autoUpdate"]))
        return True

    if path == "/api/update/download":
        _update_start(h)
        return True

    if path == "/api/update/apply":
        _update_apply(h)
        return True

    if path == "/api/import":
        _import(h)
        return True

    fm = _FAILURES_ROUTE.match(path)
    if fm and fm.group(2):
        body = h._body()
        kind = body.get("kind") or None
        h._json(HTTPStatus.OK, {"cleared": failures.clear(fm.group(1), kind)})
        return True

    m = _PLATFORM_ROUTE.match(path)
    if not m:
        return False
    pid, action = m.group(1), m.group(2)
    meta = _platform_meta(pid)
    if not meta:
        h._json(HTTPStatus.NOT_FOUND, {"error": f"未知平台：{pid}"})
        return True

    if action == "login":
        _platform_login(h, pid, meta)
        return True
    if action == "corp":
        _platform_switch_corp(h, pid, meta)
        return True
    if action == "qr":
        _platform_qr_start(h, pid, meta)
        return True
    if action == "qr-poll":
        _platform_qr_poll(h, pid, meta)
        return True
    if action == "logout":
        _, sess = h._session()
        if sess:
            sess.get("platforms", {}).pop(pid, None)
        h._json(HTTPStatus.OK, {"ok": True})
        return True
    h._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
    return True


# ---------- 版本更新 ----------

def _update_start(h) -> None:
    """下载更新包：资产由检查结果决定，后台下载 + 轮询进度。"""
    info = version.info()
    asset = (info.get("latest") or {}).get("asset")
    if not info.get("hasUpdate"):
        h._json(HTTPStatus.CONFLICT, {"error": info.get("error") or "已是最新版本"})
        return
    if not asset:
        h._json(HTTPStatus.CONFLICT, {"error": "没有匹配当前系统的更新包，请到下载页手动安装"})
        return
    asset = {**asset, "version": (info.get("latest") or {}).get("version")}
    try:
        h._json(HTTPStatus.OK, updater.start(asset))
    except updater.UpdateError as e:
        h._json(HTTPStatus.CONFLICT, {"error": str(e)})


def _update_apply(h) -> None:
    """安装已下载的更新包并重启；响应写出后进程退出，交给替换脚本收尾。"""
    try:
        result = updater.apply()
    except updater.UpdateError as e:
        h._json(HTTPStatus.CONFLICT, {"error": str(e)})
        return
    h._json(HTTPStatus.OK, {"ok": True, **result})
    updater.schedule_exit()


def _platform_login(h, pid: str, meta: dict) -> None:
    from .app import COOKIE_NAME, STORE

    data = h._body()
    for field in meta["loginFields"]:
        if not str(data.get(field["name"]) or "").strip():
            h._json(HTTPStatus.BAD_REQUEST, {"error": f"请输入{field['label']}"})
            return
    sid, sess = h._session()
    cookie = None
    if not sess:
        sid, sess = STORE.create()
        cookie = f"{COOKIE_NAME}={sid}; Path=/; HttpOnly; SameSite=Lax"
    # 取过验证码时复用同一适配器会话（验证码与登录必须同会话），否则新建；
    # 只清掉本平台的待用适配器，别把别的平台的验证码会话一起丢掉
    adapter = registry.create(pid)
    with _CAPTCHA_LOCK:
        pending = _CAPTCHA_PENDING.get(sid) if sid else None
        if pending and pending.get("pid") == pid:
            _CAPTCHA_PENDING.pop(sid, None)
            adapter = pending["adapter"]
    try:
        result = adapter.login(data)
    except TwoFactorRequired as e:
        h._json(HTTPStatus.CONFLICT, {"error": "该账号开启二次验证，无法纯 HTTP 登录", "detail": str(e)})
        return
    except BridgeError as e:
        h._json(HTTPStatus.UNAUTHORIZED, {"error": str(e), "code": e.code})
        return
    except Exception as e:  # noqa: BLE001 - 网络异常统一报错
        h._json(HTTPStatus.BAD_GATEWAY, {"error": f"{type(e).__name__}: {e}"})
        return
    sess.setdefault("platforms", {})[pid] = {
        "adapter": adapter,
        "account": data.get("account"),
        "me": result,
    }
    h._json(HTTPStatus.OK, result, cookie=cookie)


# 扫码登录的临时会话（同一 sid 内保持，扫码成功后转正为平台会话槽）
_QR_PENDING: dict = {}
_QR_LOCK = threading.Lock()

# 验证码登录的临时适配器：取验证码与提交登录必须用同一会话（验证码归属 SCSESSIONID）
_CAPTCHA_PENDING: dict = {}
_CAPTCHA_LOCK = threading.Lock()


def _platform_captcha(h, pid: str, meta: dict) -> None:
    """生成图形验证码（登录前调用，免登录），并暂存该适配器供随后的登录复用。"""
    from .app import COOKIE_NAME, STORE

    if "captcha" not in meta.get("supports", ()):
        h._json(HTTPStatus.NOT_FOUND, {"error": f"平台 {meta['name']} 登录不需要验证码"})
        return
    sid, sess = h._session()
    cookie = None
    if not sess:
        sid, sess = STORE.create()
        cookie = f"{COOKIE_NAME}={sid}; Path=/; HttpOnly; SameSite=Lax"
    adapter = registry.create(pid)
    try:
        data = adapter.captcha()
    except NotImplementedError:
        h._json(HTTPStatus.NOT_FOUND, {"error": f"平台 {meta['name']} 不支持验证码"})
        return
    except BridgeError as e:
        _bridge_error(h, e)
        return
    except Exception as e:  # noqa: BLE001
        h._json(HTTPStatus.BAD_GATEWAY, {"error": f"获取验证码失败：{type(e).__name__}: {e}"})
        return
    now = time.time()
    with _CAPTCHA_LOCK:
        for old in [k for k, v in _CAPTCHA_PENDING.items() if now - v.get("ts", 0) > 600]:
            _CAPTCHA_PENDING.pop(old, None)
        _CAPTCHA_PENDING[sid] = {"adapter": adapter, "pid": pid, "ts": now}
    h._json(HTTPStatus.OK, data, cookie=cookie)


def _platform_qr_start(h, pid: str, meta: dict) -> None:
    """生成扫码登录二维码（微信扫码，免密码且不受密码登录次数限制）。"""
    from .app import COOKIE_NAME, STORE

    if "qr" not in meta.get("supports", ()):
        h._json(HTTPStatus.NOT_FOUND, {"error": f"平台 {meta['name']} 不支持扫码登录"})
        return
    sid, sess = h._session()
    cookie = None
    if not sess:
        sid, sess = STORE.create()
        cookie = f"{COOKIE_NAME}={sid}; Path=/; HttpOnly; SameSite=Lax"
    adapter = registry.create(pid)
    try:
        data = adapter.qr_login_start()
    except BridgeError as e:
        _bridge_error(h, e)
        return
    except Exception as e:  # noqa: BLE001
        h._json(HTTPStatus.BAD_GATEWAY, {"error": f"获取二维码失败：{type(e).__name__}: {e}"})
        return
    now = time.time()
    with _QR_LOCK:
        for old_sid in [k for k, v in _QR_PENDING.items() if now - v.get("ts", 0) > 600]:
            _QR_PENDING.pop(old_sid, None)
        _QR_PENDING[sid] = {"adapter": adapter, "key": data["key"], "pid": pid, "ts": now}
    h._json(HTTPStatus.OK, {"key": data["key"], "image": data["image"]}, cookie=cookie)


def _platform_qr_poll(h, pid: str, meta: dict) -> None:
    """轮询扫码状态：waiting 原样返回；ok 后把该适配器登记为平台登录态。"""
    from .app import COOKIE_NAME, STORE

    if "qr" not in meta.get("supports", ()):
        h._json(HTTPStatus.NOT_FOUND, {"error": f"平台 {meta['name']} 不支持扫码登录"})
        return
    sid, sess = h._session()
    with _QR_LOCK:
        pending = _QR_PENDING.get(sid or "") if sid else None
    if not pending or pending.get("pid") != pid:
        h._json(HTTPStatus.CONFLICT, {"error": "二维码已过期，请重新获取", "code": "QR_EXPIRED"})
        return
    key = (h._body() or {}).get("key") or pending["key"]
    adapter = pending["adapter"]
    try:
        with sess["lock"]:
            result = adapter.qr_login_poll(key)
    except BridgeError as e:
        with _QR_LOCK:
            _QR_PENDING.pop(sid, None)
        h._json(HTTPStatus.CONFLICT, {"error": str(e), "code": e.code or "QR_EXPIRED"})
        return
    except Exception as e:  # noqa: BLE001
        h._json(HTTPStatus.BAD_GATEWAY, {"error": f"扫码登录失败：{type(e).__name__}: {e}"})
        return
    if result.get("state") != "ok":
        h._json(HTTPStatus.OK, {"state": "waiting"})
        return
    with _QR_LOCK:
        _QR_PENDING.pop(sid, None)
    sess.setdefault("platforms", {})[pid] = {"adapter": adapter, "account": adapter._account, "me": result}
    h._json(HTTPStatus.OK, {"state": "ok", **result})


def _platform_switch_corp(h, pid: str, meta: dict) -> None:
    """切换来源平台当前企业（多企业账号），返回新企业信息与名下服务。"""
    if "corp" not in meta.get("supports", ()):
        h._json(HTTPStatus.NOT_FOUND, {"error": f"平台 {meta['name']} 不支持企业切换"})
        return
    sess, slot, cookie = _slot(h, pid)
    if not slot:
        h._json(HTTPStatus.UNAUTHORIZED, {"error": "未登录"})
        return
    data = h._body()
    if data.get("userId") in (None, ""):
        h._json(HTTPStatus.BAD_REQUEST, {"error": "缺少企业标识"})
        return
    adapter = slot["adapter"]
    try:
        with sess["lock"]:
            result = adapter.switch_corp(data["userId"])
    except NotImplementedError:
        h._json(HTTPStatus.NOT_FOUND, {"error": f"平台 {meta['name']} 不支持该功能"})
        return
    except SessionError as e:
        _session_error(h, e)
        return
    except BridgeError as e:
        status = HTTPStatus.BAD_REQUEST if e.code == "CORP_NOT_FOUND" else HTTPStatus.BAD_GATEWAY
        h._json(status, {"error": str(e), "code": e.code})
        return
    except Exception as e:  # noqa: BLE001 - 网络异常统一 502
        h._json(HTTPStatus.BAD_GATEWAY, {"error": f"{meta['name']}切换企业失败：{type(e).__name__}: {e}"})
        return
    slot["me"] = result
    h._json(HTTPStatus.OK, result, cookie=cookie)


def _import(h) -> None:
    """单账套导入编排：适配器本地拉取+清洗 -> 纷析云 push（平台无关）。"""
    from .app import STORE

    _, sess = h._session()
    data = h._body()
    pid = data.get("platform") or ""
    meta = _platform_meta(pid)
    if not meta:
        h._json(HTTPStatus.BAD_REQUEST, {"error": "缺少或未知的来源平台"})
        return
    fxy = (sess or {}).get("fxy")
    if not fxy:
        h._json(HTTPStatus.UNAUTHORIZED, {"error": "请先授权纷析云账号"})
        return
    slot = STORE.platform_slot(sess, pid)
    if not slot:
        h._json(HTTPStatus.UNAUTHORIZED, {"error": f"请先登录{meta['name']}账号"})
        return
    if not data.get("acctId") or not data.get("companyName"):
        h._json(HTTPStatus.BAD_REQUEST, {"error": "缺少账套或单位名称"})
        return
    acct_id = str(data["acctId"])
    acct_name = str(data.get("companyName") or acct_id).strip()

    def fail(status, message: str, code: str = "") -> None:
        """失败响应 + 落盘失败记录（前端可事后查阅）。"""
        failures.drop(pid, acct_id, "warning")
        failures.record(pid, acct_id=acct_id, name=acct_name, message=message, code=code)
        h._json(status, {"error": message, "code": code or None})

    adapter = slot["adapter"]
    try:
        with sess["lock"]:
            ledger = adapter.fetch_ledger(acct_id)
    except SessionError as e:
        # 来源平台会话失效（如柠檬云单会话被其他端顶掉）：清掉本地平台会话槽（含启动恢复的会话），
        # 前端据此引导重新登录，避免回退到旧槽继续返回已失效的登录态
        sess.setdefault("platforms", {}).pop(pid, None)
        restored = STORE.get(STORE.restored_sid) if STORE.restored_sid else None
        if restored:
            restored.setdefault("platforms", {}).pop(pid, None)
        code = e.code or "SESSION_EXPIRED"
        failures.record(pid, acct_id=acct_id, name=acct_name,
                        message=str(e), code=code)
        h._json(HTTPStatus.UNAUTHORIZED, {
            "error": str(e),
            "code": code,
            "relogin": pid,
        })
        return
    except BridgeError as e:
        fail(HTTPStatus.BAD_GATEWAY, f"{meta['name']}数据拉取失败：{e}", e.code or "")
        return
    except Exception as e:  # noqa: BLE001 - 适配器异常统一 502，不断连接
        fail(HTTPStatus.BAD_GATEWAY, f"{meta['name']}数据拉取失败：{type(e).__name__}: {e}")
        return
    try:
        payload = adapter.build_payload(ledger, data)
    except BridgeError as e:
        fail(HTTPStatus.BAD_GATEWAY, str(e), e.code or "")
        return
    except Exception as e:  # noqa: BLE001
        fail(HTTPStatus.BAD_GATEWAY, f"{meta['name']}数据清洗失败：{type(e).__name__}: {e}")
        return
    # 科目编码预检：空编码这类服务端必拒的数据本地就拦下，并列出科目名
    problem = subject_codes.guard(payload.subjects)
    if problem:
        fail(HTTPStatus.BAD_GATEWAY, problem, "SUBJECT_CODE_INVALID")
        return
    try:
        push_result = fxy.push(payload)
    except BridgeError as e:
        # 服务端只说「编码：112200,不符合格式：4-2-2-2」时补上科目名与处理建议
        fail(HTTPStatus.BAD_GATEWAY,
             subject_codes.enrich_push_error(str(e), payload.subjects), e.code or "")
        return
    except requests.RequestException as e:
        fail(HTTPStatus.BAD_GATEWAY, f"连接纷析云失败：{e}")
        return
    failures.drop(pid, acct_id, "failure")
    balance_info = _balance_warning(payload)
    balance_warning = balance_info.get("balanceWarning")
    payload_warnings = _clean_warnings(payload.warnings or [])
    server_warnings = _push_warnings(push_result)
    warning_messages = _clean_warnings([balance_warning], payload_warnings, server_warnings)
    if warning_messages:
        failures.record(pid, acct_id=acct_id, name=acct_name, message="；".join(warning_messages),
                        kind="warning")
    else:
        failures.drop(pid, acct_id, "warning")
    result = {
        "ok": True,
        "subjects": len(payload.subjects),
        "vouchers": len(payload.vouchers),
        "invoices": len(payload.invoices),
        "expenses": len(payload.expenses),
        "cashierAccounts": len(payload.cashier_accounts),
        "journals": len(payload.journals),
        "assetTypes": len(payload.asset_types),
        "assets": len(payload.assets),
        "standard": payload.account_standard,
        **balance_info,
        "warnings": _clean_warnings(payload_warnings, server_warnings),
        "skippedVoucherNos": list(payload.skipped_voucher_nos or []),
    }
    if payload.notice:
        result["notice"] = payload.notice
    h._json(HTTPStatus.OK, result)


def _clean_warnings(*groups) -> list[str]:
    """合并告警并去空、去重，保留首次出现的顺序。"""
    merged: list[str] = []
    for group in groups:
        if not group:
            continue
        items = [group] if isinstance(group, str) else group
        for item in items:
            text = "" if item is None else str(item).strip()
            if text and text not in merged:
                merged.append(text)
    return merged


def _push_warnings(push_result) -> list[str]:
    """提取服务端导入结果中的 warnings（期初告警、现金流项目未匹配告警等）。

    FxyClient.push 返回响应体的 data 字段（{"warnings": [...]}），
    同时兼容直接传入完整响应（{"data": {"warnings": [...]}}）的情况。
    """
    if not isinstance(push_result, dict):
        return []
    raw = push_result.get("warnings")
    if raw is None and isinstance(push_result.get("data"), dict):
        raw = push_result["data"].get("warnings")
    return _clean_warnings(raw)


def _balance_warning(payload) -> dict:
    """期初借贷平衡预检：源账套期初本身不平时提示（不阻断导入，结账检查仍会拦截）。"""
    debit = sum(b.get("beginBalance") or 0 for b in payload.balances if b.get("balanceDirection") == "借")
    credit = sum(b.get("beginBalance") or 0 for b in payload.balances if b.get("balanceDirection") != "借")
    diff = debit - credit
    if abs(diff) < 0.01:
        return {}
    return {"balanceWarning": (
        f"期初借贷不平衡：借方 {debit:,.2f} / 贷方 {credit:,.2f}，差额 {diff:,.2f}。"
        f"来源账套期初数据本身不平，请核对来源期初或导入后补录调整")}
