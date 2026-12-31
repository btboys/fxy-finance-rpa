# fxy-bridge · 纷析云旧账导入客户端

从主流财务软件迁移旧账数据到纷析云：来源平台账号授权后批量直连导入，客户端本地拉取并清洗，
服务端只接收清洗后的标准数据建账导入。当前内置**金蝶精斗云**、**柠檬云**、**诺诺云代账**、**金财代账**、**亿企代账**直连；架构按多平台桥接设计，
新平台（含 Excel/备份文件导入型）以适配器方式接入，见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

- 精斗云接口实测文档：[docs/platforms/jdy.md](docs/platforms/jdy.md)
- 柠檬云接口实测文档：[docs/platforms/nmy.md](docs/platforms/nmy.md)
- 诺诺云代账接口实测文档：[docs/platforms/nuo.md](docs/platforms/nuo.md)
- 金财代账接口实测文档：[docs/platforms/jc.md](docs/platforms/jc.md)
- 亿企代账接口实测文档：[docs/platforms/yq.md](docs/platforms/yq.md)
- 架构与新平台接入指南：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)

## 界面预览

| 入口：纷析云授权 + 来源平台选择 | 精斗云工作台：账套比对 + 批量导入 |
|---|---|
| ![入口页](docs/screenshots/home.png) | ![精斗云工作台](docs/screenshots/workbench.png) |

## 迁移范围

| 模块 | 内容 | 说明 |
|---|---|---|
| 科目 / 凭证 / 期初 | 全层级科目（辅助核算/外币/数量核算）、全量凭证、启用前期初余额 | 基础迁移，会计准则自动识别 |
| 发票（v0.8.0+） | 销项 / 进项 / 费用发票及明细，数电票号码与票种归一，红冲/作废状态 | 按发票号幂等；与凭证双向关联 |
| 日记账（v0.8.0+） | 出纳账户（现金/银行/其他货币资金）+ 全量流水，期初余额入账 | 银行流水号幂等去重；余额链重算；与凭证双向关联 |
| 固定资产（v0.8.0+） | 资产类别 + 卡片（原值/已折旧月份/累计折旧/本年折旧/残值率） | 按账套当前期间迁移期初折旧，之后由纷析云按月续提，不重不漏 |

发票 / 日记账 / 资产为**可选模块**：来源账套未开通或接口异常时自动降级为空，不影响科目凭证迁移。
各平台可用范围不同：精斗云覆盖发票（销项/进项/费用小票）+ 日记账与出纳账户 + 固定资产；
诺诺云代账只有**进项发票（税局勾选库票头）**与**固定资产**有真实数据，出纳/日记账接口已接但本租户账套无数据，
销项发票与费用小票接口取不到数据（详见 [docs/platforms/nuo.md](docs/platforms/nuo.md)）。
金财代账本次只接**科目 / 期初 / 凭证**（一个客户一个账套，代账机构下批量选户导入），发票/日记账/固定资产模块未接；其期初接口只给年初口径，年中启用的账套按年初余额迁移并在告警提示（详见 [docs/platforms/jc.md](docs/platforms/jc.md)）。
亿企代账接**科目 / 期初 / 凭证 + 发票（销项/进项/进项普票）+ 费用单据 + 出纳账户/日记账 + 固定资产**（代账机构客户一户一账套），支持辅助核算/存货数量/外币分录；工资未迁移（来源无完整工资表明细、目标无薪资导入契约），政府会计账套暂不支持（检测到会拒绝导入），多辅助组合期初暂按科目汇总行迁移并告警（详见 [docs/platforms/yq.md](docs/platforms/yq.md)）。
支持政府会计：**行政事业单位的政府会计制度账套**（财务会计 + 预算会计双分录）**只迁移财务会计，预算会计不迁移**。
识别依据是科目类别含「预算」或存在预算会计科目，自动识别为 `GOVERNMENT`（政府会计制度（财务会计））；
导入时剔除预算科目、逐条丢弃凭证中的预算分录（保留财务会计分录）、跳过预算期初行，
整张凭证全部为预算分录时跳过整张并在导入告警中列出凭证号；导入结果提示「已迁移财务会计，预算会计未迁移」。
预算会计报表不在迁移范围内。
暂不迁移：发票 PDF 附件、流水回单图片、日记账辅助核算维度展开。
新模块需纷析云服务端同步部署新版（`/sync/jdy/push` 扩展契约）后生效；对旧服务端向后兼容。

## 目录结构

```
fxy_bridge/
├── core/            # 平台无关：错误体系 / 导入载荷 / 准则识别 / 会话存储
├── platforms/       # 来源平台适配器 + 注册表（base.py 契约，registry.py 注册）
│   ├── jdy/         # 精斗云：client.py（HTTP 客户端）/ mapper.py（清洗）/ adapter.py
│   ├── nmy/         # 柠檬云：OAuth2 登录 + 账套/科目/凭证拉取 + 清洗
│   ├── nuo/         # 诺诺云代账：验证码登录 + SSO + 代账机构/账套 + 科目期初凭证 + 清洗
│   ├── jc/          # 金财代账：滑块验证码自动求解 + 代账机构客户（一客户一账套）+ 科目期初凭证 + 清洗
│   └── yq/          # 亿企代账：账号密码登录 + 代账机构客户 + 科目期初（辅助/数量/外币）凭证 + 清洗
├── fxy/             # 纷析云（目标系统）：授权登录 + push
├── server/          # 本地 HTTP 服务：app.py / routes.py / static/（前端产物）
├── cli.py           # fxy 命令行（--platform 选择来源平台，默认 jdy）
└── desktop.py       # 桌面壳（pywebview，缺失时降级系统浏览器）
web/                 # React 前端（入口页选平台 → 平台工作台：登录并加载账套 → 比对导入）
tests/               # 全链路自检（假纷析云服务端 + 替身适配器）
packaging/           # macOS / Windows 打包脚本与 Inno Setup
```

## 下载安装（普通用户）

国内用户优先走官网镜像（部署在纷析云主域名，客户端默认也从这个地址检查更新）：

- macOS（Apple Silicon）：<https://f3.fenxi365.com/download/FxyBridge-macos.zip>，解压后拖到「应用程序」；
- Windows：<https://f3.fenxi365.com/download/FxyBridge-Setup.exe>（安装版）。

备用入口 [GitHub Releases](https://github.com/btboys/fxy-finance-rpa/releases)（国内访问较慢）
或 [Gitee 镜像](https://gitee.com/gson/fxy-bridge/releases)（国内直连，代码与发行版同步）：

- macOS：`FxyBridge-macos.zip`（Apple Silicon）；
- Windows：`FxyBridge-Setup-<ver>.exe`（安装版）或 `FxyBridge.exe`（免安装单文件）。

未签名应用首次打开会被系统拦截，放行方式见下方「桌面客户端 → 分发注意」。
装好后客户端会在启动时自动检查新版本并提示升级，见「版本与自动更新」。

## 从源码安装

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
```

## 使用（CLI）

```bash
# 登录（写会话到 ~/.fxy-bridge/jdy-cookies.json，权限 600；旧 ~/.jdy-rpa/cookies.json 自动回退）
JDY_PASSWORD='***' python3 -m fxy_bridge login --account 18676037292

python3 -m fxy_bridge whoami                # 当前企业与用户
python3 -m fxy_bridge services --shared     # 已开通 / 共享服务（精斗云）
python3 -m fxy_bridge accounts              # 账套列表（无产品会话时自动进入云会计）
python3 -m fxy_bridge basedata --acct <账套ID> --json

# 透传任意接口（已带登录态，精斗云）
python3 -m fxy_bridge request POST /workbench/api/service/servicelist/getown --body '{"pageSize":10,"currentPage":1}'

# 柠檬云（--platform nmy）
NMY_PASSWORD='***' python3 -m fxy_bridge --platform nmy login --account 13800000000
python3 -m fxy_bridge --platform nmy accounts
```

安装发行包（`pip install .`）后等价命令为 `fxy ...`。参数也可用环境变量：
`JDY_ACCOUNT` / `JDY_PASSWORD`；会话文件用 `--cookie-file` 或 `JDY_COOKIE_FILE` 覆盖。

## 代码用法

```python
from fxy_bridge import JdyClient

c = JdyClient()
c.load_cookies("~/.fxy-bridge/jdy-cookies.json") or c.login("18676037292", "***")
print(c.corp_current()["corpInfo"]["corpName"])
```

## Web 界面

```bash
python3 -m fxy_bridge web --port 8765     # 打开 http://127.0.0.1:8765
```

- 入口页由 `GET /api/platforms`（注册表）驱动：先做一次纷析云账号授权（客户端级会话，**所有来源平台共用**，
  切换平台不用重复登录），再点平台卡片进入该平台工作台：登录来源平台并自动加载账套 → 比对（已导入打 tag）
  → 勾选批量导入（准则自动匹配，可手动改）。顶栏「平台选择」随时回到入口页换平台。
- 精斗云多企业账号：登录后「当前企业」下拉可切换企业，切换后自动重新加载该企业账套；
  当前企业未开通云会计时降级为空列表 + 提示，而不是要求重新登录。
- 导入问题记录：失败/告警提示 8 秒即消失，故由本地服务端落盘（`<数据目录>/import-failures.json`），
  工具栏「导入失败 N 个 / 导入告警 N 个 → 查看详情」可随时复查（账套名 / ID / 错误码 / 时间 / 完整原因，
  可复制），刷新或重启客户端后仍在，可分类清空。
  告警指导入成功但数据有质量问题——例如「期初借贷不平衡」（源账套期初本身不平，仍会建账导入）。
- 凭据与 cookie 不下发浏览器（`HttpOnly` sid），拉取与清洗全部在客户端本地执行。
- 纷析云前置网关是**南墙 WAF**：`python-requests` 默认 UA 会被 403 拦成 HTML 页，所以客户端所有
  https 请求统一带浏览器 UA 与站点 `Referer`（见 `fxy_bridge/core/http.py`）；被拦时前端会提示
  「网关拦截」而不是「服务器地址不正确」。
- 免登录：桌面端登录成功后 cookie 落盘，下次启动 `restore_session()` 直接恢复。

登录方式：账号密码 / **微信扫码登录**（免密码，不受密码登录次数限制；点击「微信扫码登录」用微信扫一扫确认即可）。
短信验证码登录在浏览器侧受 Geetest 滑动验证码保护，纯 HTTP 客户端无法完成，故用扫码作为等价免密入口。

精斗云密码登录有账号级风控（同一账号密码登录 20 次/天封禁，需扫码登录或等解除）：
客户端登录成功后会把会话 cookie 落盘并在使用中持续刷新，重启优先复用 cookie，一般不触发密码登录；
真的被限制时会明确提示，并在 6 小时内不再自动重试密码登录，避免反复撞锁。

调试/运维夹具（直接复用已有云会计会话）：

```bash
JDY_VIP_COOKIE='userId=...; ysSession=...; dbId=...; app-token=...' \
  python3 -m fxy_bridge web --port 8765
JDY_VIP_APP_TOKEN='<JWT>' ...              # 仅补 app-token 头
```

前端开发：`cd web && npm ci && npm run dev`（vite 代理 /api 到 127.0.0.1:8765）；
`npm run build` 产物直接落到 `fxy_bridge/server/static/`。

## 桌面客户端

同一个页面打成原生桌面应用：内置 HTTP 服务 + 系统 WebView（macOS WKWebView / Windows WebView2），双击即用。

```bash
pip install pywebview
python3 -m fxy_bridge desktop

bash packaging/build_macos.sh        # macOS：dist/FxyBridge.app
pwsh packaging/build_windows.ps1     # Windows：dist/FxyBridge.exe（单文件）
```

- 会话落盘：`~/Library/Application Support/FxyBridge/jdy-cookies.json`（macOS）/
  `%APPDATA%\FxyBridge\jdy-cookies.json`（Windows），权限 600，只存 cookie 不存密码；
  首启自动迁移旧 `JdyRpa` 目录的 cookie，免登录不中断。
- 端口随机绑定 `127.0.0.1`，仅本机可访问；关窗即退出服务。
- 未装 pywebview 时自动降级为系统浏览器打开同一页面。

分发注意：未签名应用首次打开会被拦。

- macOS：右键 → 打开，或 `xattr -dr com.apple.quarantine /Applications/FxyBridge.app`；正式分发需 Developer ID 签名 + 公证。
- Windows：SmartScreen「更多信息 → 仍要运行」；正式分发建议代码签名；`packaging/windows_installer.iss` 出安装包（AppId 沿用旧 GUID，老安装可原地升级）。
- CI：`.github/workflows/desktop.yml`（手动触发或 push tag）在真实 macOS/Windows runner 上构建并自测，
  产物 `FxyBridge-macos.zip`、`FxyBridge.exe`、`FxyBridge-Setup-<ver>.exe`。
  自测即 `--self-test`：起服务 → 校验静态页 → `/api/platforms/jdy/me` 返回 401 → 写临时目录 `fxybridge-selftest.json` → 退出码判定。

## 版本与自动更新

顶栏右侧显示当前版本（如 `v0.9.0`），点击打开「版本与更新」面板：

- 当前版本 / 最新版本 / 发布日期 / 更新说明（Markdown：标题、列表、加粗、代码、链接）；
- 「检查更新」立即检查（绕过缓存）；启动时自动检查，命中 6 小时本地缓存则直接复用，
  因此重启客户端不会反复请求更新源；离线或接口失败时回退上次结果并标注原因，不阻断使用；
- 「自动更新」默认开启（开关落盘到 `<数据目录>/update-prefs.json`，重启仍生效）：
  发现新版本即后台下载（顶栏版本号出现提示点），下载完成后提示「重启并安装」；
  安装由本地服务端执行——macOS 解包替换 `.app` 后重启，Windows 运行 Setup 静默安装，源码运行或浏览器访问
  时只提供下载页入口，不误装。

### 更新源：默认走主域名，国内不碰 GitHub

客户端按顺序尝试更新源，单源 6 秒超时即切下一个，任一成功即止：

1. **主域名清单**：`https://f3.fenxi365.com/download/latest.json`（默认，国内直连）
2. **GitHub Releases API**（备用）
3. **Gitee 镜像**（配置 `FXY_GITEE_REPO` 后参与）

发版时把安装包与清单放进 `client-front/public/download/`（部署后即主域名 `/download/`），
客户端就完全不走 GitHub。清单用脚本按真实文件生成，sha256 由脚本计算，下载后强校验——镜像被篡改直接拒绝：

```bash
python3 packaging/make_manifest.py \
  --version 0.6.0 \
  --notes-file release-notes-0.6.0.md \
  --asset macos=dist/FxyBridge-0.6.0-macos-arm64.zip \
  --asset windows=dist/FxyBridge-Setup-0.6.0.exe \
  --out ../financial-v5/client/client-front/public/download/latest.json
```

安装包文件名不做约定（清单里写死 name + urls），现有的 `JdyRpa-Setup.exe` / `JdyRpa-macos.zip`
也能直接用。没放清单时会自动回退 GitHub，功能不中断。

环境变量（优先级高于内置默认值）：

```bash
FXY_UPDATE_CHECK=0        # 关闭出网检查，只显示当前版本（内网 / 离线部署）
FXY_UPDATE_MANIFEST=<url> # 覆盖清单地址；设为空串则关闭镜像、只用 GitHub
FXY_GITEE_REPO=owner/repo # 启用 Gitee 镜像源
FXY_UPDATE_PROXY=<prefix> # 给 GitHub 资产追加加速代理候选，如 https://ghfast.top
FXY_UPDATE_TIMEOUT=6      # 单个更新源的超时秒数
FXY_UPDATE_API=<url>      # 覆盖 GitHub 接口地址
FXY_UPDATE_CACHE=<file>   # 覆盖检查结果缓存文件（<数据目录>/update-cache.json）
FXY_UPDATE_PREFS=<file>   # 覆盖更新偏好文件（<数据目录>/update-prefs.json）
FXY_UPDATE_DIR=<dir>      # 覆盖更新包下载目录（<数据目录>/updates）
```

发版前把 `fxy_bridge/__init__.py`、`pyproject.toml`、`web/package.json` 的版本号改为同一值并打同名 tag——
CI 会校验 tag 与代码版本一致，不一致直接失败，避免客户端反复提示同一个更新。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

- `test_version.py`：版本比较、发行资产选择、多源切换（镜像/Gitee/代理）、下载失败换源、清单生成与 `/api/version` 契约。
- `test_fxy_bridge.py`：假纷析云服务端 + 替身精斗云客户端，验证 授权→登录→账套→批量导入 全链路与 nginx /api 前缀探测。
- `test_platform_registry.py`：注册假平台适配器即可跑通全链路，验证多平台扩展点（编排层零改动）。
- `test_import_mapper.py`：清洗与准则识别单测（样例取自实测返回）。

## 已知边界（精斗云）

- `captchaType` 当前为 `0`（无图形验证码）；服务端改为滑块/图形验证码时需另行接入。
- 账号开启二次验证会抛 `TwoFactorRequired`，纯密码 HTTP 登录无法继续。
- 会话约 12 小时（`jdySessionId` Max-Age 43200），过期后重新 `login`。
- 同一账号的 VIP 会话会被新的进入顶掉；不要多客户端同时操作同一账套。

## 已知边界（柠檬云）

- 会话约 24 小时，`refresh_token` 自动续期；续期失败需重新登录。
- 仅覆盖免费版（japigr）；代账版/专业版主机不同，未接入。
- 非小企业准则账套的科目类别经服务端归一可能偏差，导入后需核对，详见 [docs/platforms/nmy.md](docs/platforms/nmy.md)。

## 开源许可

[Apache License 2.0](LICENSE) · Copyright 2026 纷析云（杭州）科技有限公司

可自由使用、修改与分发（含商用），须保留版权与许可声明；含贡献者专利授权条款。
