# jdy-rpa

> 接口清单与字段说明见 [docs/JDY-API.md](docs/JDY-API.md)（工作台登录、进入云会计账套、基础资料、凭证、本地 HTTP API、CLI）。

纷析云旧账导入客户端：精斗云（jdy.com）是旧账来源之一，用 HTTP 复刻网页登录与业务会话，授权纷析云账号后可批量直连导入；内置精斗云工作台浏览，可嵌入 RPA 流程。

## 原理

浏览器登录实际只做了这些请求（`service.jdy.com`）：

| # | 请求 | 作用 |
|---|------|------|
| 1 | `GET /workbench/web/account.html` | 下发 `tgw_l7_route` / `rec_id` / `browserId` |
| 2 | `POST /workbench/api/extension/gray/isGrayAccount` | `{account, browserId}`，定位按域 |
| 3 | `GET /workbench/api/sso/system/parameter` | 下发 `uqKey`，返回 `captchaType` |
| 4 | `GET /workbench/api/sso/oauth2/logonUser` | 未登录时返回 `not logon` |
| 5 | `POST /workbench/api/sso/login/accountLogin` | 账号密码登录 |
| 6 | `GET /workbench/api/sso/oauth2/authorize?redirectUrl=…` | 302 → `jdyAuthCode` |
| 7 | `GET /workbench/api/service/auth?jdyAuthCode=…` | 302 → `index.html`，业务会话生效 |

登录请求体：

```json
{"entityId":"<16位hex>","name":"<账号>","password":"<RSA密文>","security":1,"sourceFrom":"302"}
```

- 密码用页面同款 RSA 公钥（`common.de7a8d04.js` 内的 JSEncrypt 公钥，PKCS#1 v1.5）加密后 Base64 提交。
- `entityId` 为客户端随机 16 位 hex。
- 登录成功后服务端下发 `jdySessionId` / `jwt`（域 `service.jdy.com`），后续接口靠它鉴权；`whoami` 等命令只依赖这份会话。

## 安装

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
```

## 使用

```bash
# 登录（写会话到 ~/.jdy-rpa/cookies.json，权限 600）
JDY_PASSWORD='***' python3 -m jdy_rpa login --account 18676037292

# 当前企业与用户
python3 -m jdy_rpa whoami

# 已开通 / 共享服务
python3 -m jdy_rpa services --shared

# 透传任意接口（已带登录态）
python3 -m jdy_rpa request POST /workbench/api/service/servicelist/getown --body '{"pageSize":10,"currentPage":1}'
```

参数也可用环境变量：`JDY_ACCOUNT` / `JDY_PASSWORD`；会话文件用 `--cookie-file` 或 `JDY_COOKIE_FILE` 覆盖。

## 代码用法

```python
from jdy_rpa import JdyClient

c = JdyClient()
c.load_cookies("~/.jdy-rpa/cookies.json") or c.login("18676037292", "***")
print(c.corp_current()["corpInfo"]["corpName"])
print(c.services(page_size=20))
print(c.api("GET", "/workbench/api/service/service-code?corpId=5747078"))
```

## 已知边界

- `captchaType` 当前为 `0`（无图形验证码）；服务端改为滑块/图形验证码时需另行接入。
- 账号开启二次验证会抛 `TwoFactorRequired`，纯密码 HTTP 登录无法继续。
- 没有购买/试用产品时 `servicelist/getown` 返回 `count: 0`，页面只展示试用与演示账套入口。
- 会话约 12 小时（`jdySessionId` Max-Age 43200），过期后重新 `login`。

## Web 界面

```bash
python3 -m jdy_rpa web --port 8765     # 打开 http://127.0.0.1:8765
```

- 登录表单 → 后端 `POST /api/login`（工作台账号密码），前端只拿企业/服务/账套数据，凭据与 cookie 不下发浏览器（`HttpOnly` sid）。
- 账套列表接口：`POST https://vip1-hz.jdy.com/acct/bu.do?m=list`，body `productType=acct_v4`，
  需要**云会计产品会话**：cookie `userId` / `ysSession` / `dbId` / `siId` 等 + 请求头 `app-token`（JWT，`ext.shareKey=db.share3`）。
  返回 `{msg:"操作成功", data:{records, items:[{acctId, dbid, number, name, currentYear, currentPeriod, modifyName, modifyTime, url}]}}`。
- 无产品会话时 `GET /api/accounts` 返回 `409`，页面显示“当前登录会话没有云会计账套权限”。
- 自动进入云会计（抓包确认的真实链路，`JdyClient.enter_cloud_accounting()`）：
  ```
  POST service.jdy.com/workbench/api/service/service/enter   {"serviceId": "<accountId>"}
       -> data.url = /workbench/api/service/service/realEnter?code=..&siIdEncry=..
  GET  data.url（跟随 302）      -> vip1-hz Set-Cookie: app-token / ysSession / authCode / serviceType
  POST vip1-hz/acct/employee.do?m=findCurrentEmp -> Set-Cookie: dbId / siId / group
  POST vip1-hz/acct/bu.do?m=list {"productType":"acct_v4"} -> 账套
  ```
  服务项只需 `serviceId`（= `accountId` = `dbId`）；`GET /api/accounts` 遇到 `VipAuthError` 自动走这条链路，CLI `accounts` 同样降级。
- 免登录：桌面端登录成功后 cookie 落盘，下次启动 `restore_session()` 直接恢复企业/服务/账套。

调试/运维夹具（非登录流程，直接复用已有云会计会话）：

```bash
JDY_VIP_COOKIE='userId=...; ysSession=...; dbId=...; app-token=...' \
  python3 -m jdy_rpa web --port 8765       # 或 python3 -m jdy_rpa accounts
JDY_VIP_APP_TOKEN='<JWT>' ...              # 仅补 app-token 头
```

| 页面状态 | 触发 |
|---|---|
| 企业卡片 + 服务列表 | 工作台登录成功 |
| 账套表格 | 云会计会话有效 |
| “没有云会计账套权限” | 账号未开通云会计/未进入账套 |

## 旧账导入（批量桥接纷析云）

客户端内置「旧账导入」入口（登录页与工作台顶栏均可进入）：授权纷析云账号 → 登录精斗云 → 勾选多个账套批量导入。
客户端只做编排，导入由纷析云服务端执行（复用 `/sync/jdy/*` 接口）：

```
POST {fxy}/login                -> Token-Value 头取 v5token（账号授权，凭据不落盘）
POST {fxy}/sync/jdy/login       -> 精斗云账密（服务端建立会话）
POST {fxy}/sync/jdy/accounts    -> 账套列表
POST {fxy}/sync/jdy/import      -> 逐个账套导入（科目 + 全部期间凭证）
```

本地路由：`/api/fxy/login|me|jdy-login|accounts|import|logout`，授权态存于内存会话。
自检：`python3 -m unittest discover -s tests -v`（假纷析云服务端验证全链路）。

## 桌面客户端

同一个页面打成原生桌面应用：内置 HTTP 服务 + 系统 WebView（macOS WKWebView / Windows WebView2），双击即用，用户无需装 Python。

```bash
# 开发时直接起窗口
pip install pywebview
python3 -m jdy_rpa desktop

# macOS 打包（产出 dist/JdyRpa.app）
bash packaging/build_macos.sh
ditto -c -k --sequesterRsrc --keepParent dist/JdyRpa.app dist/JdyRpa-macos.zip

# Windows 打包（产出 dist/JdyRpa.exe，单文件）
pwsh packaging/build_windows.ps1
```

- 会话落盘：`~/Library/Application Support/JdyRpa/cookies.json`（macOS）/ `%APPDATA%\JdyRpa\cookies.json`（Windows），权限 600，只存 jdy cookie，不存密码。
- 端口随机绑定 `127.0.0.1`，仅本机可访问；关窗即退出服务。
- 未装 pywebview 时自动降级为系统浏览器打开同一页面。
- 云会计账套仍走 `JDY_VIP_COOKIE` / 自动进入云会计（待真实账号验证入口字段）。

分发注意：未签名应用首次打开会被拦。

- macOS：右键 → 打开，或 `xattr -dr com.apple.quarantine /Applications/JdyRpa.app`；正式分发需 Developer ID 签名 + 公证。
- Windows：SmartScreen「更多信息 → 仍要运行」；正式分发建议代码签名；`packaging/windows_installer.iss` 可配 Inno Setup 出安装包。
- CI：`.github/workflows/desktop.yml`（手动 `gh workflow run desktop.yml` 或 push tag）在真实 macOS/Windows runner 上构建并自测，产物 `JdyRpa-macos.zip`、`JdyRpa.exe`、`JdyRpa-Setup-<ver>.exe`。
  自测即 `--self-test`：起服务 → 校验静态页含登录表单 → `/api/me` 返回 401 → 写 `%TEMP%/jdyrpa-selftest.json` → 退出码判定。

## 账套基础资料

```bash
python3 -m jdy_rpa --cookie-file ~/.jdy-rpa/cookies.json basedata --acct 79434914931206
python3 -m jdy_rpa basedata --acct 79434914931206 --json | jq .
```

进入账套链路（`JdyClient.open_account`）：

```
POST /auth/exchangeToken {authCode}          -> access_token / refresh_token
GET  /user/start?siId=<acctId>&companycoid=<dbId>&buId=<buId>&isHangxin=false   (302)
POST /auth/refresh {refresh_token}           -> 账套级 token
POST /jdy-fi/<acctId>/sys/v1/init            -> 账套初始化
```

已确认的基础资料接口（前缀 `/jdy-fi/<acctId>`，头 `app-token`）：

| 资料 | 接口 | 实测 |
|---|---|---|
| 科目 | `GET /bs/v1/account/list` | 67 条 |
| 科目类别 | `GET /bs/v1/account-class` | 5 条 |
| 凭证字 | `GET /bs/v1/vch-group` | 1 条（记/记账凭证） |
| 币别 | `GET /bs/v1/currency` | 1 条（人民币） |
| 辅助核算类别/项目 | `GET /gl/v1/itemClass`、`GET /gl/v1/item/page` | 该账套 0 条 |
| 现金流量项目 | `GET /rpt/v1/cashflow/item` | 3 棵顶级树 |
| 科目现金流量项目 | 科目行 `cashFlowInItem/cashFlowOutItem` + 上述树 | 覆盖 |
| 财务初始余额 | `GET /gl/v1/finance/balance?expand=false&classId=<1-5>&showCur=false` | 32/12/5/5/13 行 |
| 现金流量初始余额 | `GET /bs/v1/cash-flow` | 25 行（另一账套 36 行） |
| 往来科目 | `GET /gl/v1/current-account` | 6 条 |

进账套前会清理继承来的 `ysSession/app-token/dbId/siId` 等旧 cookie，否则实时会话与旧 cookie 冲突，接口返回 `3000003002 未登录或登录信息已过期`。

### 基础资料接口

```
GET /api/basedata?acct=<账套ID>
-> {account:{acctId,name}, counts:{...}, data:{accounts, accountClasses, voucherWords, currencies,
    auxClasses, auxItems, financeBalances, cashflowBalances, cashflowItems, currentAccounts}}
```

界面上点击账套行即调用该接口并渲染 10 类基础资料（带条数、关键字筛选、标签切换）；CLI `basedata --acct` 取同一份数据。

## 凭证列表

```bash
curl 'http://127.0.0.1:8765/api/vouchers?acct=79416915946985&from=202501&to=202512&page=1'
```

底层：`GET /jdy-fi/<acctId>/gl/v1/voucher/list?page=&pageSize=&fromPeriod=&toPeriod=&...`（其余参数为页面默认空值）。
返回 `{records, pages, page, totalDebit, totalCredit, rows:[{voucherNo,date,period,explanation,debit,credit,userName,checked,checkName,posted}]}`。

界面点击账套后自动多出「凭证列表」卡片：期间范围（默认本年 1 月至账套当前期间）、查询、上一页/下一页、合计借/贷与状态（已审核/未审核 · 已过账）。
