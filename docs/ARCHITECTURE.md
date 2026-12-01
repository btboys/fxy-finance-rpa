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
| `fxy_bridge/core/` | 平台无关：错误体系（BridgeError/TwoFactorRequired/SessionError）、导入载荷、准则识别、会话存储 |
| `fxy_bridge/platforms/` | 来源平台适配器 + 注册表；`base.py` 定义契约，`registry.py` 注册与平台卡片数据 |
| `fxy_bridge/platforms/jdy/` | 精斗云：`client.py`（HTTP 复刻登录/业务会话）、`mapper.py`（字段清洗）、`adapter.py`（契约实现） |
| `fxy_bridge/platforms/nmy/` | 柠檬云：`client.py`（OAuth2 登录/账套/科目/凭证）、`mapper.py`（字段清洗）、`adapter.py`（契约实现） |
| `fxy_bridge/fxy/` | 目标系统纷析云：授权登录（/api 前缀自动探测）、`/sync/jdy/push` |
| `fxy_bridge/server/` | 本地 HTTP 服务：`app.py`（静态资源/会话 cookie）、`routes.py`（泛化路由）、`static/`（前端产物 + 精斗云工作台） |
| `web/` | React 前端：平台卡片（注册表驱动）、通用导入流程 ImportFlow |

## 核心契约：产出标准账套数据

导入编排与平台无关：

```
session 模式（HTTP 拉取，如精斗云 / 柠檬云）：
    login -> list_accounts -> fetch_ledger(acctId) -> build_payload(ledger, opts) -> FxyClient.push

file 模式（导出文件解析，槽位已留、暂未实现）：
    parse_file(path) -> build_payload(ledger, opts) -> FxyClient.push
```

`ImportPayload`（core/model.py）字段口径与 financial-v5 服务端 `/sync/jdy/push` 一致：
`companyName / vatType / accountStandard / subjects / vouchers / balances（期初，可选）/ enableDate（来源账套启用日期，可选）`。
新平台不得改动该口径。凭证键名为服务端 `VoucherJdyImportVo` 的 @Alias 中文口径；科目/期初用英文字段名。
凭证查询范围统一为「来源账套启用期间 → 当前月份+3」，覆盖未结账期间凭证。

## 新平台接入指南

1. 新建 `fxy_bridge/platforms/<id>/`，实现 `PlatformAdapter`：
   - `meta = PlatformMeta(id, name, mode, available=True, color, sub, login_fields)`
   - session 模式：`login / me / list_accounts / fetch_ledger / build_payload`（可选 `restore` 免登录、
     `basedata / vouchers / assets` 工作台浏览能力）
   - file 模式：`parse_file` 产出与 `fetch_ledger` 同形态的原始数据，复用 `build_payload`
2. 在 `platforms/registry.py` 末尾 `register(<Adapter>)`。
3. 完成——无需改动路由/编排/前端：
   - `GET /api/platforms` 自动出现平台卡片；
   - `POST /api/platforms/<id>/login`、`GET .../accounts`、`POST /api/import {"platform":"<id>",...}` 自动可用；
   - 前端 ImportFlow 按 `loginFields` 渲染登录表单。
4. 参考 `tests/test_platform_registry.py`：注册假平台即可跑通全链路自检。

未实现的平台可在 registry 的 `_PLANNED` 中占位（`available=False`），前端显示「网页端文件导入」引导。

## 本地 HTTP API

```
GET  /api/platforms                     平台卡片（注册表驱动）
POST /api/platforms/{id}/login|logout   来源平台登录/登出
GET  /api/platforms/{id}/me             当前登录信息（含免登录恢复回退）
GET  /api/platforms/{id}/accounts       账套列表（含准则自动识别）
GET  /api/platforms/{id}/basedata|vouchers|assets   工作台浏览（按适配器能力，不支持返回 404）
GET  /api/fxy/me                        纷析云授权态（platforms: 已登录平台 id 列表）
POST /api/fxy/login|logout              纷析云授权/解除
POST /api/import                        单账套导入 {platform, acctId, companyName, vatType, accountStandard, standardAuto}
```

错误语义：`401` 未登录 · `409` 产品会话失效/二次验证 · `502` 上游错误 · `404` 平台/能力不可用。

会话：`HttpOnly` cookie `fxy_sid` → 内存会话 `{fxy: FxyClient|None, platforms: {id: slot}, lock}`；
启动时 `restore_session()` 用落盘 cookie 恢复各 session 平台登录态。

## 平台协议细节

- 精斗云：登录链路、云会计产品会话、账套接口与字段实测见 [platforms/jdy.md](platforms/jdy.md)。
- 柠檬云：OAuth2 鉴权三件套、账套/期间/科目/凭证接口与清洗映射见 [platforms/nmy.md](platforms/nmy.md)。