# fxy-bridge · 纷析云旧账导入客户端

从主流财务软件迁移旧账数据到纷析云：来源平台账号授权后批量直连导入，客户端本地拉取并清洗，
服务端只接收清洗后的标准数据建账导入。当前内置**金蝶精斗云**、**柠檬云**直连；架构按多平台桥接设计，
新平台（含 Excel/备份文件导入型）以适配器方式接入，见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

- 精斗云接口实测文档：[docs/platforms/jdy.md](docs/platforms/jdy.md)
- 柠檬云接口实测文档：[docs/platforms/nmy.md](docs/platforms/nmy.md)
- 架构与新平台接入指南：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)

## 目录结构

```
fxy_bridge/
├── core/            # 平台无关：错误体系 / 导入载荷 / 准则识别 / 会话存储
├── platforms/       # 来源平台适配器 + 注册表（base.py 契约，registry.py 注册）
│   ├── jdy/         # 精斗云：client.py（HTTP 客户端）/ mapper.py（清洗）/ adapter.py
│   └── nmy/         # 柠檬云：OAuth2 登录 + 账套/科目/凭证拉取 + 清洗
├── fxy/             # 纷析云（目标系统）：授权登录 + push
├── server/          # 本地 HTTP 服务：app.py / routes.py / static/（前端产物）
├── cli.py           # fxy 命令行（--platform 选择来源平台，默认 jdy）
└── desktop.py       # 桌面壳（pywebview，缺失时降级系统浏览器）
web/                 # React 前端（单页工作台：授权 → 登录并加载账套 → 比对导入）
tests/               # 全链路自检（假纷析云服务端 + 替身适配器）
packaging/           # macOS / Windows 打包脚本与 Inno Setup
```

## 下载安装（普通用户）

到 [Releases](https://github.com/btboys/fxy-finance-rpa/releases) 下载最新版本：

- macOS（Apple Silicon）：`FxyBridge-<ver>-macos-arm64.dmg` / `.zip`，拖到「应用程序」即可；
- Windows：`FxyBridge-Setup-<ver>.exe`（安装版）或 `FxyBridge.exe`（免安装单文件）。

未签名应用首次打开会被系统拦截，放行方式见下方「桌面客户端 → 分发注意」。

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

- 单页工作台由 `GET /api/platforms`（注册表）驱动，来源平台在登录卡内切换：
  授权纷析云账号 → 登录来源平台并自动加载账套 → 比对（已导入打 tag）→ 勾选批量导入（准则自动匹配，可手动改）。
- 精斗云多企业账号：登录后「当前企业」下拉可切换企业，切换后自动重新加载该企业账套；
  当前企业未开通云会计时降级为空列表 + 提示，而不是要求重新登录。
- 导入问题记录：失败/告警提示 8 秒即消失，故由本地服务端落盘（`<数据目录>/import-failures.json`），
  工具栏「导入失败 N 个 / 导入告警 N 个 → 查看详情」可随时复查（账套名 / ID / 错误码 / 时间 / 完整原因，
  可复制），刷新或重启客户端后仍在，可分类清空。
  告警指导入成功但数据有质量问题——例如「期初借贷不平衡」（源账套期初本身不平，仍会建账导入）。
- 凭据与 cookie 不下发浏览器（`HttpOnly` sid），拉取与清洗全部在客户端本地执行。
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

## 测试

```bash
python3 -m unittest discover -s tests -v
```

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