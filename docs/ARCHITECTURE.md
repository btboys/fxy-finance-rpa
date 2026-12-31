# 架构说明（多平台桥接）

纷析云旧账导入客户端：从来源财务平台拉取（或解析）旧账数据，客户端本地清洗后 push 到纷析云服务端建账导入。
凭据与上游会话只存在于客户端本地内存/落盘 cookie，不下发浏览器页面。

## 分层

```
Interface        web/src（React + AntD）· fxy_bridge/server（stdlib HTTP）· fxy_bridge/cli.py · fxy_bridge/desktop.py
                     |
Application      fxy_bridge/server/routes.py（导入编排）· fxy_bridge/core/sessions.py（会话）
                     |
Domain           fxy_bridge/core/model.py（ImportPayload）· fxy_bridge/core/standard.py（准则识别）
                 fxy_bridge/platforms/base.py（PlatformAdapter 契约）
                     |
Infrastructure   fxy_bridge/platforms/jdy/*（精斗云 HTTP 客户端/清洗）· fxy_bridge/fxy/client.py（纷析云授权/push）
```

| 目录 | 职责 |
|---|---|
| `fxy_bridge/core/` | 平台无关：错误体系（BridgeError/TwoFactorRequired/SessionError）、导入载荷、准则识别、会话存储、凭据加密、失败留档 |
| `fxy_bridge/core/version.py` · `updater.py` | 客户端版本与更新：更新源链（主域名清单 → GitHub → Gitee，单源超时切换）、本地缓存 + 离线回退、资产按平台挑选、多地址下载与 sha256 校验、替换安装 |
| `fxy_bridge/platforms/` | 来源平台适配器 + 注册表；`base.py` 定义契约，`registry.py` 注册与平台卡片数据 |
| `fxy_bridge/platforms/jdy/` | 精斗云：`client.py`（HTTP 复刻登录/业务会话）、`mapper.py`（字段清洗）、`adapter.py`（契约实现） |
| `fxy_bridge/platforms/nmy/` | 柠檬云：`client.py`（OAuth2 登录/账套/科目/凭证）、`mapper.py`（字段清洗）、`adapter.py`（契约实现） |
| `fxy_bridge/platforms/nuo/` | 诺诺云代账：`client.py`（验证码登录 + SSO + 代账机构/账套/科目/期初/凭证）、`mapper.py`（字段清洗）、`adapter.py`（契约实现） |
| `fxy_bridge/platforms/jc/` | 金财代账：`client.py`（滑块验证码登录 + 代账机构客户/账套 token/科目/期初/凭证）、`captcha.py`（拼图缺口定位）、`mapper.py`（字段清洗）、`adapter.py`（契约实现） |
| `fxy_bridge/platforms/yq/` | 亿企代账：`client.py`（账号密码登录 + 代账客户/账套会话/科目/期初/凭证）、`mapper.py`（字段清洗）、`adapter.py`（契约实现） |
| `fxy_bridge/fxy/` | 目标系统纷析云：授权登录（/api 前缀自动探测，登录 `device=rpa` 与网页端 `pc` 隔离）、`/sync/jdy/push` |
| `fxy_bridge/server/` | 本地 HTTP 服务：`app.py`（静态资源/会话 cookie）、`routes.py`（泛化路由）、`static/`（前端产物） |
| `web/` | React 前端：平台卡片（注册表驱动）、通用导入流程 ImportFlow |

## 核心契约：产出标准账套数据

导入编排与平台无关：

```
    login -> list_accounts -> fetch_ledger(acctId) -> build_payload(ledger, opts) -> FxyClient.push
```

`ImportPayload`（core/model.py）字段口径与 financial-v5 服务端 `/sync/jdy/push` 一致：
`companyName / vatType / accountStandard / subjects / vouchers / balances（期初，可选）/ enableDate（来源账套启用日期，可选）`。
新平台不得改动该口径。凭证键名为服务端 `VoucherJdyImportVo` 的 @Alias 中文口径；科目/期初用英文字段名。
凭证查询范围统一为「来源账套启用期间 → 当前月份+3」，覆盖未结账期间凭证。
`ImportPayload` 另含**客户端本地结果字段**：`warnings`（清洗告警列表）、`notice`（业务提示，如政府会计
「已迁移财务会计，预算会计未迁移」）、`skipped_voucher_nos`（整张跳过的凭证字号，HTTP 返回为 `skippedVoucherNos`）。
三者**不进入 `to_push_body()`、不推送服务端**，仅用于本地导入结果与告警落盘展示。

## 新平台接入指南

1. 新建 `fxy_bridge/platforms/<id>/`，实现 `PlatformAdapter`：
   - `meta = PlatformMeta(id, name, color, sub, supports, login_fields)`
   - 实现 `login / me / list_accounts / fetch_ledger / build_payload`（可选 `restore` 免登录）
   - 能力扩展：`supports=("corp",)` 的适配器实现 `corps() / switch_corp(userId)`（多企业切换，
     如精斗云账号下多个企业，默认企业未开通记账服务时需切换）；路由 `GET .../corps`、`POST .../corp`
   - 能力扩展：`supports=("qr",)` 的适配器实现 `qr_login_start() / qr_login_poll(key)`（扫码登录，免密码；
     精斗云密码登录有 20 次/天风控，扫码不受限）；路由 `POST .../qr`、`POST .../qr-poll`
   - 能力扩展：`supports=("captcha",)` 的适配器实现 `captcha()`（登录图形验证码）；路由 `GET .../captcha`
     取码与随后的登录复用同一适配器会话（验证码绑定会话），前端按登录字段自动渲染验证码输入框
2. 在 `platforms/registry.py` 末尾 `register(<Adapter>)`。
3. 完成——无需改动路由/编排/前端：
   - `GET /api/platforms` 自动出现平台卡片；
   - `POST /api/platforms/<id>/login`、`GET .../accounts`、`POST /api/import {"platform":"<id>",...}` 自动可用；
   - 前端入口页自动出现该平台卡片，工作台按 `loginFields` 渲染登录表单。
4. 参考 `tests/test_platform_registry.py`：注册假平台即可跑通全链路自检。

未接入的平台不展示卡片；前端首页只列出 registry 中已注册的适配器。

## 本地 HTTP API

```
GET  /api/platforms                     平台卡片（注册表驱动）
POST /api/platforms/{id}/login|logout   来源平台登录/登出
GET  /api/platforms/{id}/captcha        图形验证码图片（能力 captcha，登录前调用）
GET  /api/platforms/{id}/me             当前登录信息（含免登录恢复回退）
GET  /api/platforms/{id}/accounts       账套列表（含准则自动识别）
GET  /api/fxy/me                        纷析云授权态（platforms: 已登录平台 id 列表）
POST /api/fxy/login|logout              纷析云授权/解除
POST /api/import                        单账套导入 {platform, acctId, companyName, vatType, accountStandard, standardAuto}
```

错误语义：`401` 未登录 · `409` 产品会话失效/二次验证 · `502` 上游错误 · `404` 平台/能力不可用。

导入问题记录：`POST /api/import` 失败时写入 `<数据目录>/import-failures.json`（`kind=failure`），
成功但期初借贷不平时写 `kind=warning`（不阻断导入）；同账套同类只留最新一条，成功导入自动移除 failure。
`GET /api/failures/{platform}` 返回 `{failures, warnings}` 供客户端随时复查，
`POST /api/failures/{platform}/clear` 可带 `{kind}` 分类清空。
原因：提示是瞬时 toast，且桌面端每次启动端口不同，localStorage 按 origin 隔离无法跨重启保留。

会话：`HttpOnly` cookie `fxy_sid` → 内存会话 `{fxy: FxyClient|None, platforms: {id: slot}, lock}`；
启动时 `restore_session()` 用落盘 cookie 恢复各 session 平台登录态。

## 平台协议细节

- 精斗云：登录链路、云会计产品会话、账套接口与字段实测见 [platforms/jdy.md](platforms/jdy.md)。
- 柠檬云：OAuth2 鉴权三件套、账套/期间/科目/凭证接口与清洗映射见 [platforms/nmy.md](platforms/nmy.md)。
- 诺诺云代账：图形验证码 + SSO 登录链、代账机构上下文、记账接口与清洗映射见 [platforms/nuo.md](platforms/nuo.md)。
- 金财代账：滑块拼图自动求解 + 代账机构客户（一客户一账套）切换、记账接口与清洗映射见 [platforms/jc.md](platforms/jc.md)。
- 亿企代账：账号密码登录 + cookie 会话 + 客户账套切换、科目/期初（辅助/数量/外币）/凭证/发票/费用单据/出纳账户/日记账/固定资产接口与清洗映射见 [platforms/yq.md](platforms/yq.md)；工资未迁移。
