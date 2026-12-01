# 多平台接入架构重组设计（jdy_rpa → fxy_bridge）

日期：2026-12-01 · 状态：已批准

## 背景与目标

仓库 fxy-finance-rpa 是「纷析云旧账导入」桌面客户端：当前唯一来源平台为金蝶精斗云（HTTP 复刻登录 + 接口拉取），
清洗后 push 到纷析云服务端建账导入。原包名 `jdy_rpa` 与目录结构把平台实现、通用编排、HTTP 服务、CLI 混在一起，
无法低成本接入新平台。

目标：

1. `jdy_rpa` 重命名为 `fxy_bridge`（用户选定）。
2. 按「后续多平台接入」重组架构：彻底重构，含 API 路由与前端泛化（用户选定）。
3. 后续平台以文件导入型（Excel/备份）为主，其余暂不确定 → 抽象按「产出标准账套数据」设计，
   支持 session（HTTP 拉取）与 file（文件解析）两种接入模式；file 模式只留接口槽位，不实现解析器（YAGNI）。

## 方案选择

- **A. 单包分层 + 适配器注册表（采纳）**：新平台 = 新增一个目录 + 注册一行；PyInstaller 打包方式不变。
- B. 多包 monorepo + entry_points 插件：对单机桌面工具过度设计，打包/CI 复杂度翻倍，弃。
- C. 只挪目录不抽象：与「彻底重构」目标不符，弃。

## 目录结构

```
fxy_bridge/
├── core/                  # 平台无关
│   ├── errors.py          # BridgeError / TwoFactorRequired / SessionError（原 JdyError/VipAuthError 泛化）
│   ├── model.py           # ImportPayload（subjects/vouchers/companyName/vatType/accountStandard，字段口径不变）
│   ├── standard.py        # detect_standard / infer_encoding（通用会计准则识别）
│   └── sessions.py        # 本地会话存储（原 webapp SESSIONS/LOCK/restore，按平台分槽）
├── platforms/
│   ├── base.py            # PlatformAdapter 抽象 + PlatformMeta(id/name/mode/available/color/sub/loginFields)
│   ├── registry.py        # 注册表；含已规划未实现平台（柠檬云/用友好会计/金蝶账无忧/通用导入，available=false）
│   └── jdy/
│       ├── client.py      # JdyClient 原样迁移（错误类改用 core）
│       ├── adapter.py     # login/restore/me/list_accounts/fetch_ledger/build_payload + 工作台浏览能力
│       └── mapper.py      # clean_subjects / clean_vouchers / load_all_vouchers
├── fxy/client.py          # FxyClient：授权登录（/api 前缀自动探测）+ push（从 webapp 抽出）
├── server/
│   ├── app.py             # stdlib HTTP 服务 + 静态资源 + 分发
│   ├── routes.py          # 泛化路由
│   └── static/            # React 构建产物 + workbench.html（精斗云专属工作台）
├── cli.py                 # fxy 命令，--platform（默认 jdy）
├── desktop.py             # pywebview 桌面壳
├── __init__.py / __main__.py
```

## 抽象接口

导入编排统一为：`adapter.fetch_ledger(acctId) → adapter.build_payload(ledger, opts) → FxyClient.push(payload)`。
文件型平台未来走 `parse_file(path) → build_payload → push`，编排层不变。

- `PlatformMeta`：id、name、mode("session"|"file")、available、color、sub、loginFields（前端表单驱动）。
- `PlatformAdapter`（session 模式）：login / restore / me / logout / list_accounts / fetch_ledger / build_payload；
  可选浏览能力 basedata / vouchers / assets（不支持的平台路由返回 404）。
- file 模式槽位：`parse_file` 默认 NotImplementedError，本期不注册任何 file 适配器。

## API（旧路由不留别名，workbench/前端/测试/文档同步改）

```
GET  /api/platforms                     平台卡片数据（替代 Home.jsx 硬编码）
POST /api/platforms/{id}/login|logout   原 /api/login、/api/fxy/jdy-login、/api/logout
GET  /api/platforms/{id}/me             原 /api/me（含免登录恢复回退）
GET  /api/platforms/{id}/accounts       原 /api/accounts、/api/fxy/accounts（统一形态，含 standard）
GET  /api/platforms/{id}/basedata|vouchers|assets   工作台浏览（原同名路由）
POST /api/import                        原 /api/fxy/import，body 增加 platform 字段
GET/POST /api/fxy/me|login|logout       目标系统授权，保持不变；me.jdy → me.platforms（已登录平台 id 列表）
```

- 会话 cookie：`jdy_sid` → `fxy_sid`；会话结构 `{fxy, platforms: {id: slot}, lock}`。
- 纷析云服务端 `/sync/jdy/push` 不动（不在本仓库），push 字段口径完全不变。
- 错误语义保持：未登录 401、产品会话失效 409、上游错误 502。

## 前端

> 2026-12-01 修订：用户要求「平台选择作为入口，纷析云授权放在主页上，登录共用」。
> 下列前端形态已按此调整并实现：入口页 `Home.jsx`（01 授权 + 02 平台列表）＋ 平台工作台 `Workbench.jsx`；
> 纷析云授权只做一次（客户端级会话），工作台不再出现授权面板，平台切换通过顶栏「平台选择」返回入口页。
> 其余（API、目录结构、打包）不变。

- `Home.jsx`：卡片由 `GET /api/platforms` 驱动；available → 进入导入流程，否则显示「网页端文件导入」。
- `JdyBatch.jsx` → `ImportFlow.jsx`：通用三步流程（授权纷析云 → 登录来源平台 → 勾选账套批量导入），
  平台名/登录表单字段来自 PlatformMeta。
- `api.js` 泛化：platformLogin/platformMe/accounts(platform)/importOne({platform,...})。
- workbench.html 保留为精斗云专属页，fetch 地址改为 /api/platforms/jdy/*。
- vite outDir → ../fxy_bridge/server/static。

## CLI / 打包 / 品牌

- pyproject：name `fxy-bridge`，version 0.5.0，入口 `fxy = fxy_bridge.cli:main`；`python3 -m fxy_bridge` 同步。
- CLI 默认 --platform jdy；login/whoami/accounts/basedata 走适配器；services/request 为精斗云专属命令。
- 产物 `JdyRpa.app/exe` → `FxyBridge.app/exe`；用户可见名「纷析云旧账导入」不变；bundle id `cn.fxy.bridge`。
- cookie 目录 `JdyRpa` → `FxyBridge`（macOS Application Support / Windows APPDATA / Linux .local/share），
  首启自动迁移旧目录 cookies.json 保住免登录；CLI 默认 cookie 文件 ~/.fxy-bridge/jdy-cookies.json，旧路径存在时回退读取。
- Inno Setup AppId GUID 保留（升级路径不断），DefaultDirName/产物名改 FxyBridge。
- 环境变量：应用级 `JDY_COOKIE_JAR` → `FXY_COOKIE_JAR`（保留旧名回退）；平台专属调试夹具
  `JDY_COOKIE_FILE` / `JDY_VIP_COOKIE` / `JDY_VIP_APP_TOKEN` / `JDY_ENTITY_ID` / `JDY_ACCOUNT` / `JDY_PASSWORD` 保留。
- self-test 结果文件 `fxybridge-selftest.json`，校验 `/api/platforms/jdy/me` 返回 401。
- CI 产物名 FxyBridge-macos.zip / FxyBridge.exe / FxyBridge-Setup-<ver>.exe。

## 测试与文档

- tests/test_fxy_bridge.py：迁移到新路由；FakeJdyClient 替身注入方式改为注册表替换 jdy 适配器工厂。
- tests/test_import_mapper.py：import 路径改 fxy_bridge.platforms.jdy.mapper / core.standard。
- 新增 tests/test_platform_registry.py：假平台适配器注册 → /api/platforms 可见 → /api/import 走通，验证扩展点。
- README 重写（结构/命令/路由）；docs/JDY-API.md → docs/platforms/jdy.md（本地 API 章节更新）；
  新增 docs/ARCHITECTURE.md（分层说明 + 新平台接入指南）。

## 实施顺序

1. Python 包重构（core/platforms/fxy/server/cli/desktop，行为保持）。
2. 测试迁移 + 扩展点测试，unittest 跑通。
3. 前端泛化 + vite 构建产物落 server/static。
4. 打包脚本 / CI / README / docs。
5. 全量回归：unittest discover + npm build + desktop --self-test + CLI 冒烟；分阶段 git 提交。

## 风险与对策

- 精斗云真实链路无法在本环境联调 → JdyClient 原样迁移不改逻辑，测试用替身验证编排链路；真实账号回归由用户执行。
- 免登录失效 → 旧 cookie 目录/文件自动迁移与回退读取。
- 升级安装断裂 → Inno Setup AppId GUID 保留。