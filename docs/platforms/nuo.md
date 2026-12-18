# 诺诺云代账接口文档（实测版）

> 代码实现：`fxy_bridge/platforms/nuo/client.py`；清洗：`fxy_bridge/platforms/nuo/mapper.py`；适配器：`fxy_bridge/platforms/nuo/adapter.py`。
> 实测账号环境：诺诺云代账（cloud.nuonuo.com，代账机构 449 个账套），2026-12-18 抓包复刻确认。

## 0. 主机与登录链

| 主机 | 用途 |
|---|---|
| `https://u.nuonuo.com` | 用户中心：图形验证码、账号密码登录、SSO token |
| `https://cloud.nuonuo.com` | 代账机构/账套接口（`/instead/v2/*`）与记账接口（`/jz/accounting/*`） |

登录是四步链，缺一步后面全是 308「请登录」：

```
1) GET  https://u.nuonuo.com/usercenter/userlogin/allow/check.do        图形验证码（JPEG，同会话 cookie）
2) POST https://u.nuonuo.com/usercenter/userlogin/allow/login.do        账号密码登录
3) GET  https://u.nuonuo.com/u/v1/auth/check_login?resfunc=<resfunc>    JSONP，换 SSO token
4) POST https://cloud.nuonuo.com/instead/v2/user/allow/sso/newLogin.do  {url, utoken} 建立云会话
```

第 2 步表单（实测）：

```
redirect=cscloud
jumpurl=https://cloud.nuonuo.com/
username=<手机号/用户名>
password=<密码的 md5 小写十六进制>
vcode=<图形验证码>
redirecturl=cscloud
source=PC
→ {"result":"success","resfunc":"<32位>-SERVER-SSO-<32位>","ucenterUrl":"https://u.nuonuo.com:443",
   "baseDomin":"https://u.jss.com.cn"}
```

- **图形验证码是强制的**（每次登录一张，错误返回 `{"result":"error","message":"验证码错误","status":"2"}`），
  验证码归属会话 cookie `SCSESSIONID`，所以「取验证码」与「提交登录」必须是同一个 HTTP 会话。
- 第 3 步 `resfunc` 一次性；JSONP 形如 `user_lbn_jsonpResponse({"code":200,"data":{"token":"…"}})`,
  响应同时下发 `nuonuo-user-lbn` / `nuonuo-user-lbn-n`（HttpOnly）cookie。
- 第 4 步 `utoken` 用第 3 步的 token，`url` 可传空串（网页端进入代账首页时同样传空）。

## 1. 代账机构（corp）

登录只解决「用户」，账套挂在「代账机构」下，必须先选机构，否则业务接口一律
`{"result":"error","message":"请登录","status":308}`：

```
POST /instead/v2/user/company/listTeam.do           {"sysIdList":[42]}   42 = 云代账
→ data: [{companyId, companyName, companyStatus, companyEndTime, sysIdList}]

POST /instead/v2/user/company/changeDzCompany.do    companyId=<id>
→ data: null（成功），此后会话带机构上下文

GET  /instead/v2/user/getUserInfo.do
→ data: {userId, username, realName, phoneNum, companyId, companyName, …}
```

## 2. 账套

```
GET /instead/v2/customer/account/listAccount.do
→ data: [{accountId, accountName, accounting, accountSource, vatType, customerId, customerCode}]

GET /instead/v2/customer/account/get.do?accountId=<accountId>
→ data: {accountId, accountName, createTime:"2022-03", currentPeriod:"2026-09", hasAccountData, vatType}
```

`accountId` 同时是记账接口的 `accountToken`。账套列表接口不返回准则与启用期间，需要进账套后取。

## 3. 记账（账套内，`accountToken=<accountId>`）

凭证查询范围与精斗云一致：**启用期间 → 当前月份 + 3**（覆盖未结账/补录期间的凭证）。

基址 `https://cloud.nuonuo.com/jz/accounting`，响应包络 `{status:"200", message:"OK", data}`。

```
GET  /account/getCurrent.do                    账套设置
→ data: {accountName, currentYear, currentMonth, year, month, subjectLevelStruct:"4-2-2-2-2-2-2-2-2",
         maxSubjectLevel, enableAuxiliary, enableCurrency, vatType, …}   （不含会计准则）

GET  /account/period/getPeriods.do             期间列表 → ["2022-03", …, "2026-09"]

GET  /account/subject/list.do                  科目全量 → data.list
→ [{subjectId, subjectCode, subjectName, subjectType, balanceDer, parentId, isLeaf, fullName,
    isQuantity, unit, isAuxiliary, auxiliaryTypes:[{auxiliaryTypeId, auxiliaryTypeName}],
    currencys:[{currencyCode, …}]}]
   subjectType：1资产 2负债 3权益 4成本 5损益（与纷析云词汇一致，可直接透传）

POST /account/auxiliary/type/getAuxiliaryTypes.do          辅助核算类别
→ [{auxiliaryTypeId, auxiliaryTypeName}]   实测：客户/供应商/部门/员工/存货/项目（员工=纷析云「职员」）

POST /account/auxiliary/queryAuxiliaries.do  {auxiliaryTypeId}   某类别档案
→ [{auxiliaryId, auxiliaryCode, auxiliaryName, unit, taxName, …}]

GET  /account/currency/getForeignCurrencys.do               币别 → [{currencyCode, currencyName}]

GET  /accountbook/subjInitBal/qryAmt.do                     期初（金额）
→ [{subjectId, subjectCode, subjectName, balanceDer, isLeaf, initAmt, yearInitAmt,
    yearDebitAmt, yearCreditAmt, cyList:[], auxTypeList:[]}]
   initAmt=启用期间期初（借方科目贷方余额为负），yearInitAmt=年初，yearDebitAmt/yearCreditAmt=本年累计

GET  /accountbook/subjInitBal/qryQtyAmt.do                  期初（数量）
GET  /accountbook/subjInitBal/qryCyAmt.do                   期初（外币）

GET  /accountbook/voucher/getVoucherList.do
     ?beginDate=2022-03&endDate=2026-09&pageNum=1&pageSize=200
→ data: {list:[{voucherId, voucherCode, voucherTypeCode:"记", voucherDate:"2026-09-30",
                voucherCreator, auditor, lines:[{summary, subjectCode, subjectName,
                debitAmt, creditAmt, quantity, price, unit, auxGroupRelation, jointSubjectName}],
                debitSum, creditSum}], total, pageNum, pageSize, maxVoucherCodeNum}
```

- 凭证分页参数是 `pageNum/pageSize`（不是 offset），`beginDate/endDate` 为 `YYYY-MM`；全量导入取首个期间→当前期间。
- 分录 `auxGroupRelation` 形如 `类别id:档案id`（多类别按 `,` 分隔），需按科目自身的辅助核算类别顺序
  还原成服务端口径 `科目编码_档案编码 科目名称_档案名称`。
- `jointSubjectName` 是诺诺自己的展示串（含 `.` 编号与 `--` 数量占位），**不要**直接透传，按档案重建。
- 期初接口同时返回父级与末级行，父级是聚合值，只取末级非零行。


## 3.5 可选模块：发票 / 出纳日记账 / 固定资产

诺诺这一版把发票拆成两套数据源，可用性差别很大（2026-12 实测 449 个账套）：

| 模块 | 接口 | 可用性 | 迁移结论 |
|---|---|---|---|
| 进项发票（税局勾选库） | `GET /invoice/jxgx/queryPeriod.do`、`GET /invoice/jxgx/list/queryInvoiceList.do` | 7 个账套有数据，共 1265 张 | **迁**（只有票头） |
| 销项发票 | `POST /invoice/vat/getVatInvoiceList.do` | 449/449 账套 `500 操作失败` | 不迁（拿不到） |
| 进项发票池（含明细） | `POST /invoice/bill/getEntryInvoiceList.do` | 同上 500 | 不迁 |
| 费用小票 | `GET /cashier/costBill/getPage.do` | 160 个开通账套 `total` 全为 0 | 不迁（无样本可验证字段） |
| 出纳账户 | `GET /account/bankInfoSettings/getLists.do` | 449/449 为空 | 接口已接，无数据则跳过 |
| 日记账 | `POST /cashier/dailyBook/queryPageData.do` | 449 账套 2694 次探测 0 条流水 | 接口已接，无数据则跳过 |
| 固定资产类别 | `GET /fixedasset/type/getList.do` | 301 账套开通，11 个有卡片 | **迁** |
| 固定资产卡片 | `GET /fixedasset/card/getList.do?startDate=YYYY-MM&pageNum=1&pageSize=500` | 11 个账套共 23 张（22 张为 `isInit=1` 期初卡） | **迁** |

### 3.5.1 进项发票字段

`invoice/jxgx/list/queryInvoiceList.do` 参数：`period`（所属期 `YYYY-MM`，来自 `queryPeriod`）、
`gxState`（0 未勾选 / 1 勾选中 / 2 已勾选，三个都拉再按票号去重）、`pageNum`/`pageSize`。

行字段只有 9 个：`invoiceId / invoiceCode / invoiceNumber / issueDate / supplierName / amt / tax / effectiveTax / invoiceType / gxState`。
映射：

| 纷析云 | 诺诺 |
|---|---|
| type / feature | 固定 `IN` / `2`（只有进项） |
| invoiceNumber | `invoiceNumber`（数电 20 位、旧票 8 位同字段，无 electCode） |
| invoiceCode | `invoiceCode`（数电票为空串，不写该字段） |
| tradeDate | `issueDate` |
| customerName | `supplierName`（销方=对方单位；购方恒为本账套企业，接口不返回） |
| taxAmountExcluded / taxAmount / amount | `amt` / `tax` / `amt+tax`（红冲为负数，按原值搬） |
| newCategory | `invoiceType`：`s`纸质专票 `b`电子专票 `t`通行费电普 `j`机动车 `bs`数电专票 `es`数电纸票 |
| items | 无明细接口，留空 |

账套是否同步过发票以 `queryPeriod` 是否返回 300「所属期今日未同步或不存在」判定，返回 300 直接跳过。
`queryPeriod` 只返回**当前一个所属期**，历史所属期的勾选批次无法枚举，所以只迁当前所属期下的票
（实测 7 个有数据的账套各只有一个所属期、票面开票日期横跨 2017–2024，属同一批勾选数据）。

### 3.5.2 出纳账户与日记账

- 账户档案 `getLists`：`accountNumber` 编号、`accountName` 名称、`accountType` 1银行/2现金/3其他货币资金、
  `bankAccount` 卡号、`subjectId` 关联科目（需用本账套科目表反查编码）、`currencyCode`。
- 期初余额不在档案里，取日记账 `dataType=1`（期初余额行）的 `balanceAmt`。
- 日记账 `queryPageData` 必须给 `dateFrom/dateTo`（`YYYYMMDD`）且**区间不超过 6 个月**，
  所以按 6 个月切窗逐段拉；`bookType` 1现金/2银行/3其他货币资金；分页 `pageNo/pageSize`，
  `total` 只统计流水行（仅期初行时 `total=0` 而数组有 3 行，不能用数组长度判空）。
- 只迁 `dataType=2` 的流水行；`subjectId` 反查出纳账户（无档案时退回科目编码）。
- **对方科目编码不迁**：流水行没有该字段，只能逐行展开 `voucher/detail` 取同凭证其余行，属 N+1 请求，改为保留对方户名。

### 3.5.3 固定资产

- 类别 `fixedasset/type/getList`：`assetTypeCode` 编码、`assetTypeName` 名称（可能为空串，`00` 为无名占位类不建）、
  `ageLimit` 使用月数、`depreciationMethod`（0/1 年限平均法、2 双倍余额递减、3 年数总和）、
  `remainingRatio` 残值率（百分数）、各科目字段都是科目 id。
- 卡片 `fixedasset/card/getList` 的期间参数是 **`startDate=YYYY-MM`**（传 `period` 会被静默忽略、返回空），
  分页是 `pageNum`；`total` 是字符串，`assetTotal`/`allAssetTotal` 是与卡片同构的合计行（`fixedAssetId="0"`）。
- 迁移口径：`totalDepreciate`/`netWorth` 是卡片存量余额（不随查询期间变化），**直接搬、不重算**；
  已折旧月份由「累计折旧 ÷ 月折旧额」折算（月折旧额为 0 时按 `原值×(1-残值率)÷使用月数` 反推），封顶使用月数；
  开始使用日期/录入期间是 `yyyyMM` 整数，只能补 `-01`。
- 跳过并告警：已清理（`isClear=1`）卡片、非年限平均法（2/3）卡片、类别未匹配的卡片。
- 凭证回链不迁：卡片只有 `isGeneratedVoucher` 布尔，没有 voucherId。

## 4. 与纷析云的字段口径

| 纷析云字段 | 诺诺来源 |
|---|---|
| 科目 code / name / type / balanceDirection | `subjectCode` / `subjectName` / `subjectType` / `balanceDer` |
| 科目 auxiliaryAccounting / quantityAccounting / unit | `auxiliaryTypes[]`（员工→职员）/ `isQuantity` / `unit` |
| 期初 beginBalance / yearTotalDebit / yearTotalCredit / yearTotal | `initAmt` / `yearDebitAmt` / `yearCreditAmt` / `yearInitAmt` |
| 凭证 凭证字号 | `voucherTypeCode-voucherCode`（如 `记-1`） |
| 凭证 摘要 / 借方金额 / 贷方金额 | 分录 `summary` / `debitAmt` / `creditAmt` |
| 建账启用日期 | 首个期间 + `-01` |

## 4.1 CLI

```bash
# 图形验证码：省略 --vcode 时把验证码存成临时图片并提示输入，图片用完即删
NUO_ACCOUNT=13185154756 NUO_PASSWORD='***' python3 -m fxy_bridge --platform nuo login
python3 -m fxy_bridge --platform nuo accounts   # 复用落盘会话（nuo-session.json）
```

## 5. 已知边界

- 登录必须人工输入图形验证码：客户端一次登录后落盘 cookie 会话（`nuo-session.json`，权限 600）免登录复用，
  会话失效需要重新输验证码；不保存明文密码用于自动重登。
- 诺诺接口不返回会计准则：只能按编码规则粗判（3 位首段 → 农民专业合作社，其余默认小企业），
  科目类别只有资产/负债/权益/成本/损益五类、没有净资产/共同类特征，导入前的「准则」列请人工核对。
- 辅助核算维度的期初（`accountbook/auxInitBal/*`）未接入，只迁科目级期初；凭证附件、现金流量项目不迁。
- 发票只迁**进项**（税局勾选库票头）：销项发票接口本租户全 500、费用小票全租户 0 条，均无数据可迁也无明细行。
- 固定资产只迁平均年限法卡片；已清理/其他折旧方法的卡片跳过并在导入告警里列出。
- 出纳账户与日记账接口已接，但本租户 449 个账套无账户档案也无流水，属"接口可用、数据为空"，实账号无法验证流水字段（映射依据前端列定义与期初行）。
- 账套名称可能带期间后缀（如 `金华市嘉兰园林绿化有限公司_2022-2026`），建账单位名可在前端改。
