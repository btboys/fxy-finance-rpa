# 精斗云接口文档（实测版）

> 所有接口均在本仓库代码中以纯 HTTP 复刻，调用示例来自真实账号实测（2026-11）。
> 代码实现：`fxy_bridge/platforms/jdy/client.py`；适配器：`fxy_bridge/platforms/jdy/adapter.py`；CLI：`fxy_bridge/cli.py`；本地 HTTP 服务：`fxy_bridge/server/`。

## 0. 主机与凭据

| 主机 | 用途 | 需要的凭据 |
|---|---|---|
| `service.jdy.com` | 工作台登录、企业/服务、服务入口 | `jdySessionId` + `jwt`（登录后下发，12h） |
| `vip1-hz.jdy.com` | 云会计：多账套、账套内产品接口 | `userId` `ysSession` `dbId` `siId` `group` 等 cookie + 请求头 `app-token`（JSON Web Token） |
| `sso.jdy.com` | 登录后的二次 SSO（`/mvc/service5/login?WbSession=…`） | `jdySessionId` |

通用请求头：

```
User-Agent: Mozilla/5.0 … Chrome/157.0.0.0
Accept: application/json, text/plain, */*
Content-Type: application/json
Referer: https://service.jdy.com/workbench/web/index.html   （工作台）
         https://vip1-hz.jdy.com/mulAcct/dist/index.html    （多账套）
ajax_flag: 1                                                 （vip 产品接口）
```

统一响应包裹：

```json
{"errcode":"0","description":"success","data":{…}}
```

部分接口（凭证列表等）用 `{"msg":"操作成功","data":{…}}`，代码里两者都做了兼容。

已实测错误码：

| code | 含义 | 出现场景 |
|---|---|---|
| `5002012008` | 账号不存在或密码错误 | 登录失败（24h 内 5 次锁 30 分钟） |
| `1000202004` | failed to verified by secret | 用 vip cookie / app-token 调工作台接口 |
| `3000003002` | 未登录或登录信息已过期 | app-token 与 dbId 不匹配、旧 ysSession 覆盖新会话 |
| `3001013000` | 账套切换失败，请从工作台重新进入 | 未走 `enter → realEnter` 而直接调 `sys/v1/init` |
| `1000302001` | Method Not Allowed / Not Found | 路径存在但方法不对，或子资源路径被当成 id |

---

## 1. 登录（service.jdy.com）

### 1.1 打开登录页，拿基础 cookie

```http
GET https://service.jdy.com/workbench/web/account.html
```

下发 `tgw_l7_route`、`rec_id`、`browserId`（域 `.jdy.com`）；页面随后调用下面三个接口。

### 1.2 灰度/机型

```http
POST /workbench/api/extension/gray/isGrayAccount
{"account":"<账号>","browserId":"<cookie browserId>"}
→ {"data":{"idc":"bj","type":1}}
```

### 1.3 系统参数（拿到 uqKey、判断是否需要验证码）

```http
GET /workbench/api/sso/system/parameter?_t=<ms>
→ {"data":{"captchaType":0,"environment":0}}
```

`captchaType != 0` 时页面加载极验 `gt4.js`，纯 HTTP 不可继续。

### 1.4 登录态探测

```http
GET /workbench/api/sso/oauth2/logonUser?ssoSessionId=&_t=<ms>
→ {"errcode":"-1","description":"not logon"}     // 未登录
```

### 1.5 账号密码登录

```http
POST /workbench/api/sso/login/accountLogin
{
  "entityId": "d1fbd7882005aeef",
  "name": "<账号>",
  "password": "<RSA 密文 base64>",
  "security": 1,
  "sourceFrom": "302"
}
→ {"errcode":"0","data":{"uid":148866437,"workbenchCode":"sso…","twoFactorTipType":0,…}}
```

- RSA：JSEncrypt PKCS#1 v1.5，512-bit 公钥（`cdn.jdy.com/workbench/js/common.de7a8d04.js`）：

  ```
  MFwwDQYJKoZIhvcNAQEBBQADSwAwSAJBALKpc3cnc1xajtRgI7r08MCsLYzm2nEr5gOpLdDi0fcIF6PsGbHypTQ+45qvcqxsGVB16juhUj7NnUNhuqlh7FcCAwEAAQ==
  ```

- `entityId` 为前端常量 `clientId="d1fbd7882005aeef"`；随机 16 位 hex 服务端也接受。
- 成功后 `Set-Cookie`：`jdySessionId`（12h）、`jwt`（12h）、`jdyAvatar`、`jdyProtocol_<hash>`。
- `twoFactorTipType != 0` → 需要二次验证，纯密码登录不可继续。

### 1.5.1 扫码登录（免密码）

```http
POST /workbench/api/sso/login/wechat/wxUrl   {}
→ {"data":{"wxCodeImg":"data:image/jpeg;base64,…","jdyKey":"…"}}

POST /workbench/api/sso/login/wechat/poll    {"jdyKey":"…","clientId":"d1fbd7882005aeef"}
→ 未扫码: {"errcode":"5002013016","description":"微信扫码登录未完成，请继续等待。"}
→ 已确认: {"errcode":"0","data":{…}}   // 响应下发 jdySessionId 等会话 cookie，随后走 1.6 换业务会话
```

- 二维码图片由接口直接下发（**声明 png、实际是 jpg**，按文件头修正 mime 才能稳定渲染）。
- 金蝶密码登录有账号级风控（同一账号密码登录 20 次/天封禁），扫码登录不占用该次数，也不会因「切换账号/重启」反复消耗。
- 短信验证码登录（`/sso/sms/vCodelogin`、`/sso/sms/demoteSms`）在浏览器侧被 **Geetest v4 滑动验证码**保护
  （`gcaptcha4.geetest.com` 下发 slide 图），纯 HTTP 客户端无法自行完成，故未接入；等价的免密入口用扫码登录。

### 1.6 换取业务会话

```http
GET /workbench/api/sso/oauth2/authorize?redirectUrl=https%3A%2F%2Fservice.jdy.com%2Fworkbench%2Fweb%2Findex.html
→ 302 /workbench/api/service/auth?jdyAuthCode=sso…&redirectUrl=…
GET <该 Location>（不跟随）
→ 302 https://service.jdy.com/workbench/web/index.html
```

`redirectUrl` 可换成别的地址（例如 vip 多账套页），但 vip 侧仍需自己的产品会话，不能只靠这一步。

### 1.7 企业 / 服务

```http
GET  /workbench/api/service/corp/current?_t=<ms>
→ {"data":{"type":0,"corpInfo":{"corpId":5747078,"corpName":"…","tid":…,"userId":…,"corpCertState":0,…}}}

GET  /workbench/api/service/corp/list?_t=<ms>          // 多企业
POST /workbench/api/service/servicelist/getown {"pageSize":20,"currentPage":1}
POST /workbench/api/service/servicelist/getshare {"pageSize":20,"currentPage":1}
GET  /workbench/api/service/service-code?corpId=<id>&_t=<ms>
```

服务项示例（云会计多账套plus）：

```json
{
  "serviceName": "云会计多账套plus",
  "serviceId": "7981492092436",
  "accountId": "7981492092436",
  "productTypeId": 102042,
  "serviceType": 1,
  "serviceTypeId": 20240123,
  "productSaasId": 136299,
  "productSaasName": "云会计多账套plus - 10账套",
  "beginDate": "2025-10-08", "endDate": "2028-10-08",
  "serviceStatus": 0, "residueDays": 678
}
```

> 服务项没有 URL 字段，进入产品只能走 `service/enter`（见 §2）。

### 1.8 切换企业（多企业账号）

账号可能绑定多个企业，登录默认落在「上次进入的企业」；该企业若没开通云会计，需先切换。

```http
POST /workbench/api/service/corp/switchCorp
{"userId": 5246953}            // 注意：是企业成员 userId，不是 corpId
→ {"corpId":2397990,"corpName":"…","tid":…,"userId":5246953,…}
```

- `corp/list` 的每一项是「企业 × 成员身份」，同一 `corpId` 可有多条（不同 `userId`/`admin`/`hide`），
  切换用 `userId`；同企业多条时按「当前身份 > 管理员」去重只展示一个。
- 切换后 `corp/current` 立即反映新企业，`servicelist/getown`、`service/enter` 都按新企业返回。
- **产品会话（`app-token` / `dbId` / `siId`）属于原企业，切换后必须丢弃并重新走 §2 入口**，否则账套列表仍是旧企业的。
- 当前企业未开通云会计时 `cloud_service()` 找不到服务项：这不是会话失效，应提示切换企业而不是要求重新登录。

---

## 2. 进入云会计（vip1-hz）

### 2.1 进服务入口（工作台生成票据）

```http
POST https://service.jdy.com/workbench/api/service/service/enter
{"serviceId":"7981492092436"}
→ {"data":{
     "checkDevice":{…},"checkCorpCert":{…},"checkAnnouncement":{…},
     "url":"https://service.jdy.com/workbench/api/service/service/realEnter?code=…&siIdEncry=…"
   }}
```

### 2.2 跟随 302，拿到产品会话

```http
GET <data.url>            // 允许跟随
→ 302 https://vip1-hz.jdy.com/acct/user/start.do?siId=…&logonName=…&userId=…&jdyTicket=…
→ 302 …/acct/user/start.do?jdyTicket=…&sso=1
→ 302 /mulAcct/dist/index.html?dbid=<accountId>…
```

途中 `Set-Cookie`：`app-token`（JWT）、`ysSession`、`authCode`、`grp`、`group`、`serviceType`。

`app-token` 载荷：

```json
{"ext":{"shareKey":"db.shard3","userId":351064695},
 "grp":"ns-v3-fi-g4","exp":1796039075,
 "aid":"7981492092436","iat":1796010275}
```

### 2.3 账套切换 / 产品初始化

```http
POST /acct/employee.do?m=findCurrentEmp            // 下发 dbId / siId / group
POST /jdy-fi/<acctId>/sys/v1/init  {}
→ {"errcode":0,"data":true}
```

进入指定账套（多账套里的某一个）需要：

```http
POST /auth/exchangeToken  {"authCode":"<cookie authCode>"}
→ {"data":{"access_token":"…","refresh_token":"…","expires_in":…}}

GET  /user/start?siId=<acctId>&companycoid=<父 dbId>&site=SITE_MAIN&activeCode=AK_V4
     &isAcct=1&jsa=1&logonName=<u账号>&buId=<buId>&isHangxin=false
→ 302 /accounting/index.html?dbid=<acctId>…

POST /auth/refresh {"refresh_token":"…"}
→ {"data":{"access_token":"…","refresh_token":"…"}}
```

之后所有产品接口前缀 `https://vip1-hz.jdy.com/jdy-fi/<acctId>/…`，请求头 `app-token: <refresh 后的 access_token>`。

> 进账套前要清掉继承的 `ysSession/app-token/dbId/siId/authCode/group/grp/serviceType`，
> 否则旧 cookie 与新下发会话同名不同域，服务端读到旧值 → `3000003002`。

### 2.4 账套列表（多账套）

```http
POST https://vip1-hz.jdy.com/acct/bu.do?m=list
Content-Type: application/x-www-form-urlencoded
productType=acct_v4
→ {"msg":"操作成功","data":{
     "records":10,"total":1,"page":1,
     "items":[{"buId":"100002","acctId":"79434914931206","dbid":"79434914931206",
               "number":"KH002","name":"山东问云机械有限公司（新）",
               "currentYear":"2024","currentPeriod":"12",
               "modifyName":"文","modifyTime":"2025-10-09 09:06:26.768",
               "url":"/user/start?siId=79434914931206&companycoid=7981492092436&…"}]}}
```

`total` 是页数，总条数看 `records`。

---

## 3. 账套基本信息

```http
GET https://vip1-hz.jdy.com/basedata/initParams?m=getSystemParams
app-token: <token>
→ {"msg":"操作成功","data":{
     "DBID":"79416915946985","companyCoid":"7981492092436",
     "myCompany":"福州四道菜餐饮管理有限公司",
     "CURPERIOD":202601,"curDate":"2026-11-30",
     "adminRealName":"文","isAdmin":true,
     "siRecycleDateRemainingDay":858,"VchCount":0,"acctTotalNum":10,
     "CURRENCY":"RMB","enableItem":…,"enableQty":…,"enableCur":…
   }}
```

字段说明（界面用到的）：

| 字段 | 含义 |
|---|---|
| `DBID` | 账套 ID |
| `companyCoid` | 企业 ID（多账套父 ID） |
| `CURPERIOD` | 当前会计期间，如 `202601` |
| `curDate` | 业务日期 |
| `adminRealName` / `isAdmin` | 管理员姓名 / 是否有管理员权限 |
| `siRecycleDateRemainingDay` | 服务剩余天数 |
| `VchCount` | 本期凭证数 |
| `acctTotalNum` | 账套总数 |

---

## 4. 基础资料（前缀 `/jdy-fi/<acctId>`）

全部为 `GET`，需头 `app-token`。

| 资料 | 路径 | 实测 | 说明 |
|---|---|---|---|
| 科目（全层级） | `/bs/v1/account/list?expand=true` | 273 条 | 不加 `expand` 只回一级（67 条）；`?parentId=<id>` 回下级 |
| 科目类别 | `/bs/v1/account-class` | 5 条 | 资产/负债/权益/成本/损益 |
| 凭证字 | `/bs/v1/vch-group` | 1 条 | `name:"记"`, `prefix:"记账凭证"`, `digit:1` |
| 币别 | `/bs/v1/currency` | 1–30 条 | `id/name/number/rate` |
| 辅助核算项目 | `/gl/v1/item/page?page=1&rows=500&itemClassId=<1..6>` | 按类别 | 行内含 `itemClassName`（1 客户 / 2 职员 / 5 供应商 / 6 部门，以接口返回为准） |
| 财务初始余额（启用前期初） | `/gl/v1/finance/balance?expand=false&classId=<1..5>&showCur=false` | 32/12/5/5/13 | 行含 `number/name/accountId/beginBalance/beginBalanceFor/beginQty/dcType/cur/yearPeriod/ytdDebit/ytdCredit/ytdBeginBalance/…` |
| 现金流量初始余额 | `/bs/v1/cash-flow` | 25–36 条 | 行含 `reportItem/name/balance/dc/order/…` |
| 现金流量项目树 | `/rpt/v1/cashflow/item` | 3 棵顶级 | 经营/投资/筹资 |
| 往来科目 | `/gl/v1/current-account` | 6 条 | `number/name/fullName` |
| 科目类别字典 | `/bs/v1/account-class` | 5 条 | 同上 |

科目行（节选）：

```json
{
  "id":"134007241749910","number":"1001","name":"库存现金","level":1,
  "detail":true,"parentId":"0","dc":1,"dcType":"借",
  "groupName":"流动资产","itemClassId":"0","itemClassName":"",
  "cur":["RMB"],"cash":true,
  "customerEnabled":false,"supplierEnabled":false,"departmentEnabled":false,
  "employeeEnabled":false,"inventoryEnabled":false,"projectEnabled":false,
  "cashFlowInItem":"","cashFlowInName":"","cashFlowOutItem":"","cashFlowOutName":""
}
```

`level` 决定缩进；`detail=false` 表示该科目有下级；`itemClassId>0` 或 `*Enabled` 表示启用辅助核算。
`qtyAuxEnabled:true` 表示开启数量核算，`unit` 是计量单位名——**两者独立**：精斗云允许只开数量核算不填单位（`unit` 为 `""`），
所以推送纷析云时数量核算开关单独走 `quantityAccounting`（服务端 `fxy_financial_subject.quantity_accounting`），
不能只靠 `unit` 非空判断，否则这批科目迁过去会变成未开数量核算、凭证数量/单价一起丢失。

### 4.1 政府会计（仅迁移财务会计）

政府会计账套（科目类别含「预算」或存在 `groupName` 以「预算」开头的科目）识别为
`GOVERNMENT`（政府会计制度（财务会计）），不再标记为不支持。迁移口径：

- **只迁财务会计**：`clean_subjects` 剔除 `groupName` 以「预算」开头的预算科目；
  `clean_vouchers` 按分录 `accountName` 的科目编码对应科目表判断，逐条丢弃预算分录、保留财务会计分录，
  整张凭证全部为预算分录时跳过整张并把凭证字号记入 `skippedVoucherNos` 与 `warnings`；
  `clean_balances` 跳过预算科目的期初行（含嵌套 `child`）。
- **类别归一**：`净资产` 等原有精确别名不变；仅政府会计启用后缀规则——
  非预算「…收入」/「投资收益」/「其他收益」→ `收入`，「…费用」→ `费用`，「…支出」→ `支出`。
  其他准则（如小企业 `期间费用`/`营业收入`/`其他收益`）仍按原口径归 `损益`。
- **科目现金流项目名**：科目行的 `cashFlowInName` / `cashFlowOutName`（现金流量流入/流出项目名）
  清洗后以英文键 `cashFlowInName` / `cashFlowOutName` 随科目推送（空值不写）。
  服务端**仅 `GOVERNMENT` 准则生效**，其他准则忽略该字段、保持模板原有现金流对照不变。

---

## 5. 凭证列表

```http
GET https://vip1-hz.jdy.com/jdy-fi/<acctId>/gl/v1/voucher/list
    ?page=1&pageSize=50&sidx=date&sord=asc&dateType=1&groupId=0
    &vchNumber=&status=&voucherSource=0&explanation=&remarkType=0&remark=
    &accountId=&itemClassId=0&itemId=0&currency=
    &fromAmount=&toAmount=&fromAmountFor=&toAmountFor=
    &userName=&checkName=&isCur=1&isQtyaux=1
    &fromPeriod=202501&toPeriod=202512
    &queryString=&voucherAccountItem=false
app-token: <token>
```

必填：`fromPeriod`、`toPeriod`（`YYYYMM`）；其余可留空默认值。

响应：

```json
{
  "rows":[{
    "groupId":"359357763438037","groupName":"记","number":"1","voucherNo":"记-1",
    "date":"2025-01-31","yearPeriod":202501,
    "debitTotal":"220218.52","creditTotal":"220218.52",
    "explanation":"销售商品","userName":"柯清华","checked":0,"checkName":"","posted":true,
    "entries":[{"accountName":"1122_0019 应收账款_…","dc":1,"amount":"210218.52","amountFor":"210218.52"}]
  }],
  "records":267,"totalPage":6,"page":1,
  "totalDebit":"8235151.46","totalCredit":"8235151.46",
  "recycleSize":0
}
```

- `records` 总张数，`totalPage` 总页数；`totalDebit/totalCredit` 是**当前页**合计。
- `checked: 0/1` 未审核/已审核；`posted` 已过账。

### 5.1 分录（entries）按科目辅助核算展开

实测（杨惠迁移专业版，科目 1902 开启全部 7 类辅助核算 + 数量 + 外币）：

```json
{"explanation":"测试","accountName":"1902_02_01_01_01_001_001_0001 测试科目_测试辅助核算_测试辅助核算_测试_测试_销售部_测试_测测测试 测试规格",
 "cur":"USD","rate":"5","dc":1,"amount":"8000","amountFor":"1600","qty":"32","price":"50","qtyUnit":"","itemStr":""}
```

- **辅助核算不单独返回**，而是拼进 `accountName`：`科目编码[_辅助编码…] 科目名称[_辅助名称…]`，
  编码顺序固定为 **客户 → 供应商 → 职员 → 项目 → 部门 → 存货 → 自定义类别**（与凭证辅助核算弹窗顺序一致，
  自定义类别按 `itemClassId`、`itemClassId1`… 排在最后）。纷析云服务端按位置配对，类别顺序错位会落错类别。
- `explanation` 是**分录级摘要**：一张凭证各行摘要可以互不相同（实测进销存生成的凭证，应收账款行是
  「存货名+编码」，损益行是整张单多行存货拼接的长文本），而凭证行 `explanation` 只是首行摘要。
  客户端逐行映射 `entry.explanation`，为空才回退整单摘要；沿用整单摘要会让每行摘要都变成同一句。
- `dc`：`1` 借 / `-1` 贷（**不是** `2`）。
- `amount` 本位币金额、`amountFor` 原币金额、`rate` 汇率、`qty`/`price` 数量与单价（非数量核算为 `"0"`）、
  `cur` 币别（本位币固定 `"RMB"`）。客户端映射为 `数量`/`单价`/`币别`/`外币代码`/`原币金额`/`汇率`，
  `qty`/`price` 为 `0` 或 `cur` 为 `RMB` 时不写（走服务端本位币、无数量分支）。
- 辅助名称里允许带空格（如存货「测试 测试规格」）：服务端 `VoucherJdyImportVo` 按首个空格切分编码侧与名称侧
  （`split(" ", 2)`），名称段不再被空格截断。


---

## 5.2 资产模块（已接入迁移）

页面路由：`/assets/fixed-assets-cards`（卡片）、`/assets/fixed-assets-class`（类别）、`/assets/depreciation-detail-sheets`、`/assets/depreciation-summary-sheets`、`/assets/deprecition-voucher`（折旧凭证）、`/assets/fixed-assets-change-record`。
接口命名空间：`/jdy-fi/<acctId>/fa/v1/…`。

### 资产类别

```http
GET /fa/v1/type
→ {"rows":[{"id":"7987298968143","number":"001","name":"房屋、建筑物","deprMethod":100,
            "usageYear":20,"salvageRate":"0.05","faAcctId":…,"deprAcctId":…,"remark":""}]}
```

- `deprMethod`: `100` 平均年限法（固定资产默认）。
- `usageYear` 折旧年限；`salvageRate` 残值率（0.05 = 5%）。
- `faAcctId` / `deprAcctId` 固定资产科目、累计折旧科目。

### 固定资产卡片

```http
POST /fa/v1/card/list
{"addPeriodBefore":202412,"page":1,"pageSize":50,
 "number":"","name":"","deptIds":[],"typeIds":[],
 "beginDateFrom":null,"beginDateTo":null}
→ {"records":22,"totalPage":1,"page":1,
   "rows":[{"card":{...},"typeName":"房屋、建筑物","departmentName":"生产部",
            "depreMethodName":"平均年限法","salvage":…,"involveDepreVch":…}]}
```

- **`addPeriodBefore` 是查询期间**（`YYYYMM`），必填，否则报「查询期间错误」。
- 分页参数是 **`pageSize`**；传 `rows` 会被忽略（默认每页 10）。
- 卡片字段（`row.card`）：

| 字段 | 含义 |
|---|---|
| `number` / `name` | 资产编码 / 名称 |
| `typeId` | 资产类别 ID（对应 `/fa/v1/type` 的 `id`） |
| `beginDate` | 启用日期 `YYYY-MM-DD` |
| `orgVal` | 原值 |
| `orgCredit` | 原值贷方（红字/减少） |
| `deprService` | 累计折旧 |
| `netValBegin` / `netValEnd` | 期初 / 期末净值 |
| `perDepreciation` | 月折旧额 |
| `lifePeriods` / `usagePeriods` | 折旧总期数 / 已折旧期数 |
| `salvageRate` | 残值率 |
| `deprMethod` | 折旧方法（100 平均年限法） |
| `state` | 1 = 使用中 |
| `deptIds` / `depts` | 使用部门 |

行级附加字段：`typeName`（类别名）、`departmentName`（部门名）、`depreMethodName`（折旧方法名）、`salvage`、`involveDepreVch`。

### 折旧（已发现，未接入）

`POST /fa/v1/depreciation/vch-setting`、`POST /fa/v1/depreciation/vch`、`POST /fa/v1/depreciation/gen-voucher`（折旧凭证生成）；折旧明细/汇总表在 `/assets/depreciation-detail-sheets`、`/assets/depreciation-summary-sheets` 页面的分包中，尚未抓取请求参数。

### 迁移口径（实测确认）

- **查询期间语义**：`addPeriodBefore=P` 返回的 `usagePeriods`/`deprService` 是 **P 的期初状态**
  （已折旧至 P-1 月）；`deprServiceEnd`/`netValEnd` 是 P 的期末状态。实测：厂房 2021-05 启用、
  月折旧 2295.83，P=202412 时 usagePeriods=42（2021-06..2024-11）、deprService=96425、
  deprServiceEnd=98720.83（含 12 月）。
- **迁移策略**：卡片按账套当前会计期间 `CURPERIOD` 查询，录入期间 = CURPERIOD 月初，
  期初已折旧月份/累计折旧取期初值，之后由纷析云按月续提（迁入卡开始使用早于录入期间时录入月接续计提），
  与已迁移折旧凭证（截至 CURPERIOD-1）不重不漏。
- **本年累计折旧**：卡片 `ytdDepreciation` 字段部分未回填（实测有 0 有值），统一按
  「录入年度内录入期间之前的已折旧月份 × 月折旧额」计算，与实测非零值完全吻合。
- **部门**：卡片 `deptIds` 引用**辅助核算部门**（`/gl/v1/item/page?itemClassId=6`），
  不是基础资料部门（`/bs/v1/dept`，实测两者 id 体系不同）。
- 卡片科目字段：`faAcctId` 资产科目 / `deprAcctId` 累计折旧 / `feeAcctId` 折旧费用 /
  `faCleanAccountId` 清理 / `taxAccountId` 进项税，均为科目 id，客户端反查编码回链。
- 仅迁使用中（state=1）卡片；已折旧月份与累计折旧不同步（一为 0 一非 0）的异常卡片跳过。

---

## 5.3 发票模块（已接入迁移）

页面路由：`/invoice/manage`（发票管理，销项/进项/费用三个页签）。接口命名空间：`/jdy-fi/<acctId>/vat/v1/…`。

### 发票列表

```http
POST /vat/v1/invoice-list
{"page":1,"pageSize":100,"periodFrom":20260101,"periodTo":20261231,"periodType":"1","feature":1}
→ {"records":1,"totalPage":1,"page":1,"rows":[{…}],"total":{…},"allTotal":{…}}
```

- **`feature` 必传**：`1` 销项 / `2` 进项 / `3` 费用；不传时 records 恒为 0（实测）。
- `periodFrom`/`periodTo` 为 **YYYYMMDD 整数**（开票日期范围）；`periodType` `"1"` 按开票日期、`"3"` 按税款所属期。
- 多余字段（如 `type:""`）会触发服务端 protobuf 解析错误（`proto: syntax error`），最小 body 即可。

发票行字段（实测，测试发票回读）：

| 字段 | 含义 |
|---|---|
| `feature` | 1 销项 / 2 进项 / 3 费用 |
| `number` / `code` / `electCode` | 发票号码 / 发票代码 / 数电发票号码（数电票只有 electCode） |
| `date` | 开票日期 `YYYY-MM-DD` |
| `type` / `cateGory` | 发票类型 id / 票种 id（0 未指定；26 数电专票、27 数电普票、29/30 数电纸质…） |
| `status` | 1 正常 / 2 红冲 / 3 作废 / 4 异常 |
| `customName` / `taxNo` | 对方单位名称 / 纳税人识别号（销项为购方、进项为销方） |
| `addPhone` / `bankAcct` | 地址及电话 / 开户行及账号 |
| `amount` / `taxAmount` / `totalAmount` | 不含税金额 / 税额 / 价税合计 |
| `entry[]` | 明细：`name/spec/unit/qty/price/amount/taxRate/taxAmount/dtotalAmount` |
| `voucherId` / `voucherNo` / `yearPeriod` | 关联凭证（yearPeriod>0 时为凭证所属期间 YYYYMM） |
| `remark` / `batchRemark` / `source` / `originator` | 备注 / 批量备注 / 来源（1 手工录入…6 智能取票）/ 制单人 |

客户端映射（`mapper.clean_invoices`）：`feature 1→OUT，2→IN`；票种 id→纷析云 `newCategory`
（数电发票（…）→数电票（…））；`status 1/2/3→正常/全额红冲/作废`；数电号码优先作为发票号码；
无号码行（无票收入等）跳过；凭证回链带 `yearPeriod + voucherNo`。

**费用小票（`feature 3`）迁纷析云「费用单据」**（不走发票）：三个页签共用一个接口，
`load_all_invoices` 全拉回来后按 feature 分流——1/2 交 `clean_invoices`，3 交 `clean_expenses`。
实测一行（齐鑫账套，票种 `type=17` 海关缴款书）：

```json
{"feature":3,"number":"292520261000044607","date":"2026-08-21","type":17,"code":"L01",
 "amount":"0","taxAmount":"112334.04","totalAmount":"112334.04","taxRate":"100","deducted":true,
 "deduction":"","passenger":"","remark":"一般贸易照章征税…交易流水号2026082100007812",
 "voucherNo":"202608 记-5","yearPeriod":202608,"fileName":"44607-L01.pdf"}
```

- 费用小票的票种 id 与发票票种**不是同一套字典**（`type=17` 为海关缴款书，见 `_JDY_FEE_CATEGORIES`）；
  `amount` 是不含税金额，`taxAmount` 是税额，`totalAmount` 是价税合计，
  `deduction` 是列表里「可抵扣税额」列（用户手填，常为空）。
- 映射：单据编号←票号、单据日期←`date`、单据金额(含税)←`totalAmount`（缺失退 `amount`）、
  **可抵税额←`deduction` 优先**（手填值），没有才退 `taxAmount`（`deducted=false` 记 0），且不超过含税额；
  事由←票种名（未知票种退备注、再退「费用小票」）；备注←票种/对方单位/乘客/发票代码/税率；
  凭证回链带 `yearPeriod + voucherNo`，服务端按「期间+字号」挂到已导入凭证，避免重复生成凭证。
- **精斗云没有费用类型/结算方式/部门/收款人**：客户端不臆造，服务端按名称取目标账套的「其他」，
  没有「其他」就留空并告警（不再静默退到第一条可选值——工会等模板没有「其他」，
  静默兜底会把费用单记到完全无关的分类上）。迁移结果会提示「按其他分类导入 N 张」，
  生成凭证前请先核对分类。
- 清洗阶段被跳过的行（无票号/无开票日期/价税合计非正）会在导入结果里逐条提示原因，不再静默丢。
- 三个页签按方向隔离失败：单个方向拉取报错只丢该方向的数据并告警，其余方向照常迁移；
  会话失效仍整体中止。
- **已用旧版本迁过的账套**里可能留着一张误落的「进项发票」（海关缴款书等）：代码无从感知旧账套，
  需要人工删掉，或用新版本重新导入一次（费用小票会落到费用单据并挂上原凭证）。
- 服务端侧对 `feature=3` 有兜底拦截：即使有旧客户端把费用小票放进 `invoices` 推送，
  发票导入也会跳过并记警告，不会写成进项发票。

## 5.4 出纳账户与日记账（已接入迁移）

日记账页面是独立子应用（`/home/index.html#/cashier/journal`，iframe 加载），接口命名空间：`/jdy-fi/<acctId>/ca/v1/…`。

### 出纳账户

```http
GET /ca/v1/cashier-account
→ {"naturalCur":"人民币","rows":[{"id":"1","number":"001","name":"库存现金","type":1,
    "currency":"RMB","bankNo":"","accountId":"<科目ID>","accountNumber":"1001","accountName":"库存现金",…}]}
```

- `type`：1 现金 / 2 银行 / 3 其他货币资金（微信/支付宝等，实测挂在 1002 下）。
- `accountNumber` 为关联会计科目编码，`bankNo` 为银行卡号。

### 日记账流水

```http
POST /ca/v1/journal-list
{"page":1,"pageSize":100,"cashierAccountId":"2","periodFrom":202601,"periodTo":202612}
→ {"records":89,"totalPage":1,"page":1,"rows":[{…}]}
```

- 账户参数名是 **`cashierAccountId`**（传 `accountId` 会被忽略、返回全部账户流水）。
- `periodFrom`/`periodTo` 为 **YYYYMM**（与发票的 YYYYMMDD 不同）。
- 响应含**期初合成行**：`id="0"` 的汇总行与每账户 `explanation="初始余额"`、`date="2000-01-01"` 的期初行，
  期初行的 `balance` 即该账户期初余额；清洗时过滤合成行、期初余额单独提取。

流水行字段（实测）：

| 字段 | 含义 |
|---|---|
| `date` / `explanation` | 单据日期 / 摘要 |
| `debit` / `credit` / `balance` | 借方（收入）/ 贷方（支出）/ 余额 |
| `cashierAccountId` / `cashierAccountName` | 账户 id / 「编码_名称」（如 `002_银行存款`） |
| `voucherId` / `voucherNo` | 关联凭证；voucherNo 格式 **`202609 记-16`**（期间 + 字号） |
| `accountNumber` / `accountFullName` | 对方科目编码 / 全名（含辅助路径） |
| `accountName` | 往来单位名称（对方科目辅助项名称，如客户/供应商名） |
| `serialNum` / `billNo` / `billType` | 银行交易流水号 / 单据号 / 单据类型 |
| `remark` / `originator` | 备注 / 制单人 |
| `currencyName` / `rate` / `debitFor` / `creditFor` | 币别 / 汇率 / 原币借方 / 原币贷方 |
| `customId`/`supplierId`/`empId`/`projectId`/`deptId`/`inventoryId`/`itemId` | 辅助核算项目 id（0 为未挂） |

客户端映射（`mapper.clean_journals`）：账户按 `cashierAccountId` 反查编码/类型；
`voucherNo` 拆期间 + 字号回链已导入凭证；`accountNumber→对方科目`、`accountName→对方户名`；
借贷只写非零侧；`serialNum→银行流水号`（服务端唯一约束幂等）；外币流水带原币金额/汇率。
辅助核算维度（往来单位等）暂不随流水展开（与期初辅助核算同口径，后续按需补）。

---

## 6. 本仓库的 HTTP 服务（本地 `127.0.0.1:8765`）

会话：登录成功下发 `HttpOnly` cookie `fxy_sid`；服务端内存按平台分槽保存适配器（精斗云槽含 `JdyClient` 全部 cookie / token）。
启动时若 cookie 文件有效会 `restore_session()` 免登录。

| 方法 | 路径 | 入参 | 返回 |
|---|---|---|---|
| POST | `/api/platforms/jdy/login` | `{"account","password"}` | `{corp, services}`，下发 `fxy_sid` |
| GET | `/api/platforms/jdy/me` | — | `{corp, services}`；无会话但 cookie 文件有效时自动恢复并下发 sid |
| GET | `/api/platforms/jdy/accounts` | — | `{accounts:{total, items:[{acctId,number,name,year,period,currentPeriod,modifyName,modifyTime,standard}]}}`；产品会话缺失时抛 409 并附 `raw` 服务项；当前企业未开通云会计时返回 `items:[]` + `reason:"NO_CLOUD_SERVICE"` |
| GET | `/api/platforms/jdy/corps` | — | `{current,corpId,items:[{corpId,corpName,userId,tid,admin,certState,loginTime,current}]}`（按企业去重） |
| POST | `/api/platforms/jdy/corp` | `{"userId"}` | 切换企业，返回 `{corp,services}`；非法企业 400 `CORP_NOT_FOUND` |
| POST | `/api/platforms/jdy/qr` | — | `{key, image}` 微信扫码登录小程序码（data URI），免密码 |
| POST | `/api/platforms/jdy/qr-poll` | `{"key"}` | `{state:"waiting"}`；扫码确认后 `{state:"ok", corp, services}` 并建立登录态；二维码一次性、失效返 409 |
| POST | `/api/platforms/jdy/logout` | — | 清除精斗云会话槽 |

导入桥接（平台无关）：`POST /api/fxy/login` 授权纷析云账号后，`POST /api/import`
`{"platform":"jdy","acctId","companyName","vatType","accountStandard","standardAuto"}`
在客户端本地拉取+清洗，push 到纷析云 `/sync/jdy/push`。详见 [ARCHITECTURE.md](../ARCHITECTURE.md)。
导入成功响应返回 `{ok, subjects, vouchers, invoices, journals, assets, standard, ...}`，另含：
`notice`（业务提示；政府会计为「已迁移财务会计，预算会计未迁移（剔除预算科目 N 个，剔除预算分录 M 条）」）、
`warnings`（清洗告警列表，如「以下凭证全部为预算分录，已跳过：记-2」「清洗后仍有凭证引用预算科目，请核对：…」；服务端 `/sync/jdy/push` 响应 `data.warnings` 里的期初告警（如政府会计 3301/3302 期初非零）与现金流项目名未匹配告警也会合并进来并落盘）、
`skippedVoucherNos`（整张跳过的预算凭证字号列表，字号已归一为「字-编号」）；
`notice` / `warnings` / `skippedVoucherNos` 为客户端本地结果字段，不随 push 推送服务端。
`warnings` 与期初借贷不平的 `balanceWarning` 会合并写入本地 `kind=warning` 告警记录。
政府会计导入只包含财务会计的科目、凭证与期初（预算科目/分录/期初已剔除）。
push 契约支持可选 `balances`（期初余额）、`enableDate`（启用日期）、`invoices`（发票）、
`cashierAccounts`（出纳账户）、`journals`（日记账流水）、`assetTypes`（资产类别）与 `assets`（资产卡片）；
精斗云客户端取 finance/balance **启用前期初**随导入推送，
启用日期取账套 `PERIOD`，凭证查询范围为 **PERIOD → 当前月份+3**（覆盖未结账期间凭证）。
发票按开票日期（启用期间月初 → 截止月月末）、日记账按期间（PERIOD → 当前月份+3）拉取；
发票/日记账为可选模块，来源账套未开通或接口异常时降级为空、不阻断凭证迁移。
服务端落库：发票走 InvoiceImportService.batchSave（按发票号幂等）；日记账先查找/创建资金账户
（类型+编码/名称匹配，关联科目与币别、期初余额种子）再建期初行、批量导入流水（余额链重算）。
凭证关联为双向：单据侧写 voucherId，凭证侧回写 businessType/businessIds（invoice/cashier，
与站内生成凭证/关联凭证同口径）；同一凭证被发票与流水同时引用时凭证侧标 invoice（发票优先），
流水保留单向引用。资产走 AssetsService.importBatch（与 Excel 导入同口径：类别/部门缺失补建、
期初原值与累计折旧入账、静默期初凭证，后续折旧由账套计提）。
实测语义确认：有 24/694 张凭证历史的账套该接口仍返回建账录入值（全零），行内 `yearPeriod`=启用期间；
`period` 参数被忽略、`showCur` 为币别开关。启用前期初 + 全量凭证重建不重复计算。
`expand=false` 时父级行（detail=0）余额为聚合值且嵌套 `child` 末级行——清洗递归展开只取末级，
服务端按末级汇总回父级（实测 1002 银行存款 25.97 经 100201 正确汇总）。辅助核算维度期初暂不展开。

错误约定：`401` 未登录，`409` 产品/账套会话不可用（`raw` 带原始服务项或错误体），`502` 上游接口错误（`code` 为 jdy 错误码）。

并发：会话内 `threading.Lock` 串行化平台接口，`open_account()` 同账套 5 分钟内复用入口，避免重叠进入互相顶掉 VIP 会话。

---

## 7. CLI（同一套能力）

```bash
# 登录并保存 cookie（权限 600）
JDY_PASSWORD='***' python3 -m fxy_bridge login --account 18676037292

python3 -m fxy_bridge whoami
python3 -m fxy_bridge services --shared
python3 -m fxy_bridge accounts                      # 账套列表（无产品会话时自动进入云会计）
python3 -m fxy_bridge basedata --acct 79434914931206        # 基础资料摘要
python3 -m fxy_bridge basedata --acct 79434914931206 --json # 完整 JSON
python3 -m fxy_bridge web --port 8765               # 本地界面
python3 -m fxy_bridge desktop                       # 桌面窗口（需 pywebview）
```

安装发行包后等价命令为 `fxy ...`；`--platform` 选择来源平台（默认 `jdy`）。

环境变量：`JDY_ACCOUNT` / `JDY_PASSWORD`、`JDY_COOKIE_FILE`（工作台 cookie）、`FXY_COOKIE_JAR`（桌面端默认落盘位置，兼容旧名 `JDY_COOKIE_JAR`）、`JDY_VIP_COOKIE`（云会计 cookie 调试夹具）、`JDY_VIP_APP_TOKEN`。

---

## 8. 已知边界

1. `captchaType != 0` 时需接极验，当前未实现。
2. 账号开启二次验证（`twoFactorTipType != 0`）无法纯 HTTP 登录。
3. 同一账号的 VIP 会话会被新的 `enter` 顶掉；不要用多个客户端会话同时操作同一个账套。
4. `app-token` 与 `dbId` 必须匹配（`aid` 声明），跨账套直接调 `sys/v1/init` 会 `3001013000`。
5. 凭证列表 `pageSize` 上限未测；本仓库用 50/页。
6. 企业可能同时开通多个 `serviceType=17` 的服务（实测「京东华」与「云会计多账套plus」并存）：
   `cloud_service()` 必须优先按服务名匹配云会计，否则误入其他产品导致 vip1-hz 账套接口 502。
   实测「陈凌峰」同时开通「云进销存」+「云会计多账套plus」且列表顺序不稳定，因此匹配分级：
   云会计 > 云财贸/云财务/云代账 > 泛匹配（**排除进销存**）；进销存落在 `vip2.jdy.com`（scm 集群），
   进错产品后调 `/acct/bu.do?m=list` 只会拿到网关 5xx HTML 错误页。
   进入服务后以落点域名作为产品域（`vip_base`），并用 `findCurrentEmp` 是否返回记账口径 JSON 判定产品。
7. 发票/日记账/费用单据迁移不含附件（发票 PDF/影像、流水回单图片、费用小票影像）；
   发票与费用单据的凭证回链按「期间+字号」匹配，来源未生成凭证的不带关联。
   费用单据没有费用类型/结算方式/部门/收款人来源，统一落「其他」。
8. 同名产品会话 cookie 会跨域并存（`vip2` 与 `vip1-hz` 都有 `app-token`），
   `jar.get(name)` 此时抛 `CookieConflictError`：取 cookie 一律走 `JdyClient._cookie()`，
   清会话时清掉**所有** `*.jdy.com` 上的产品会话 cookie。
