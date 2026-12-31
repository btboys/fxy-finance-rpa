# 亿企代账接口文档（实测版）

> 代码实现：`fxy_bridge/platforms/yq/client.py`；清洗：`mapper.py`；适配器：`adapter.py`。
> 实测账号环境：亿企代账（www.17dz.com，代账机构 5 户客户，其中 2 户已建账），
> 2026-12-31 抓包复刻确认。

## 0. 主机与鉴权

| 主机 | 用途 |
|---|---|
| `https://www.17dz.com` | 登录、代账工作台、记账接口（`/financeweb`） |
| `https://17dz.com` | 登录回调（302 种会话 cookie） |
| `https://s.17win.com` | 前端静态资源/记账 SPA（客户端不需要） |
| `https://d.17win.com` | 登录 SDK（仅参考密码编码，客户端不需要） |

鉴权用 **cookie 会话**（`ucSsoToken`/`JsESSIONID`/`accountId` 等）。登录链：

```
POST /ucapi/auth/v1/oauth2.0/doLogin   application/x-www-form-urlencoded
     appId=19060100010000&username=<手机号>&password=<md5(明文)+32位随机串>&autoLogin=true
     &redirectUri=https://17dz.com/xqy-portal-web/login/v2/yqdz/callback?loginParams=...&_=<ts>
     &ucFrontUrlEnv=prod&_t=<ts>
  -> {"success": true, "data": {"code": "<一次性 code>", ...}}

GET  https://17dz.com/xqy-portal-web/login/v2/yqdz/callback?loginParams=...&code=<code>
  -> 302 到 https://www.17dz.com/manage/index.html，种下 SSO/账套 cookie
```

- 密码编码：`md5(明文)` + 32 位噪声串（首尾两位拼成一个 2 位数 50~99，其余 30 位为十六进制随机字符）；
  服务端只校验 md5 部分，噪声防重放（登录 SDK 2.0.20 `uc-auth-fc` 的 `k(password)+i(password)`）。
- 账号密码登录**无图形验证码**；但同一账号短时间连续登录会返回
  `multifactor.auth.passoword.fail`（密码或验证码有误），需要等风控窗口或复用落盘会话。
- 登录成功只代表账号会话就绪，客户账套还要逐个切换（见下）。

## 1. 代账工作台接口（cookie）

```
GET  /xactivity/activity/login/getLoginSession
     -> {accountId, accountName, companyId, companyName, loginName, ...}
POST /xmanage/manage/customer/progress/query   application/json
     {"period": "YYYYMM", "pageNo": 1, "pageSize": 50, "taxType": null, "accountId": "<accountId>"}
     -> {list: [{customerId, customerName, fullName, taxNo, taxType, accountSetId, accountStatus, ...}], total}
     accountSetId=null 表示该客户尚未建账；taxType 1=一般纳税人 2=小规模纳税人
GET  /xmanage-finance/manage/v2/finance/getAccountSetId?customerId=<customerId>
     -> {accountSetId, name, fullName, locationCode}
```

`customerName` 是客户简称（建账时的“单位名称”），`fullName` 是更短的内部分组名（如“测试”）；
切换账套时 `customerName` 传 `fullName`、`customerShortName` 传 `name`（与前端一致）。

## 2. 账套切换与记账接口（cookie + 当前账套会话）

```
PUT  /financeweb/finance/account/session/accountSet   application/x-www-form-urlencoded
     accountSetId=<id>&customerName=<fullName>&customerShortName=<name>
     &customerId=<customerId>&platform=17DZ
     -> {accountSetId, createPeriod, currentPeriod, lastPeriod, systemAccountTypeCode,
         titleLevelPattern, addedTaxType, ...}   （之后 financeweb 接口都读写这个会话账套）
GET  /financeweb/finance/accountSet/{accountSetId}?customerId=<customerId>
     -> 账套信息：createPeriod/currentPeriod/systemAccountName/companyAccountName/titleLevelPattern
GET  /financeweb/finance/account/beginAndEnd       -> {begin, end}（YYYYMM）
```

数据接口（基址 `/financeweb`）：

```
GET  /finance/customerAccountTitles/all            科目全量（含父级/末级、类别、方向、辅助/数量/外币开关）
GET  /finance/openingBalance/all                   科目级期初（嵌套 openingBalance）
GET  /finance/openingBalance/correspondence        c/s/d/e/p 辅助核算期初（汇总行 + 各维度行）
GET  /finance/openingBalance/inventory             存货辅助 i 的期初（汇总行 + 各存货维度行，含数量/外币字段）
GET  /finance/openingBalance/fcur                  外币期初（foreignCurrencyCode + *Fcur 原币）
POST /finance/accDocs/documentList                 凭证全量 {"beginPeriod":"YYYYMM","endPeriod":"YYYYMM"}
```

响应包络 `{"head": {code, status: "Y"|"N", msg}, "body": ...}`；`status != "Y"` 即失败。

来源端只读：客户端只调用登录、会话切户（`PUT /account/session/accountSet`，仅选择查询上下文）和查询接口，
不调用任何新增/修改/删除来源账套业务数据的接口。

### 关键字段

- 科目：`code/name/fullName/type`（`ass`资产 `lia`负债 `equ`权益 `cos`成本 `pro`损益 `com`共同；
  民非账套另有 `netAss`净资产 `income`收入 `expense`费用）、
  `direction`（`1`借 `-1`贷）、`last` 是否末级、`assistantType`/`auxiliaryTypes`（`c`客户 `s`供应商
  `d`部门 `e`员工 `i`存货 `p`项目，纷析云「员工」叫「职员」）、`useQuantity`/`logicalUseQuantity`、
  `unit`、`useFcur`/`fcurCode`。
- 期初（`openingBalance/all` 每行科目，`openingBalance` 字段嵌套）：
  `openingBalance`=启用期初，`debitTotal`/`creditTotal`=本年累计借/贷，
  `yearBeginDebit`/`yearBeginCredit`=年初余额；`direction=1` 借 / `-1` 贷。
- 辅助核算期初（`correspondence`/`inventory`）：每科目既有汇总行（无 `assistantCode`），
  也有每条辅助项行（`assistantId/assistantCode/assistantName` + 同口径金额）；
  `inventory` 行还带 `unit/openingBalanceQuantity/debitTotalQuantity/...` 和外币字段。
- 凭证（`documentList` 省略 `type` 取全部）：`type`（记/收/付/转）、`number`（001 形式）、
  `journalDate`、`makerName`、`checkerName`、`entryDtoList[]`：
  分录 `accountTitleCode/fullName/summary/debitAmount/creditAmount`；
  辅助 `assistantType/assistantCode/assistantName`（单一辅助）或 `auxiliaryItemDTOS[]`（多辅助组合）；
  数量 `debitAmountQ`/`creditAmountQ`/`unitPrice`；外币 `useFcur/fcurCode/exchangeRate/debitAmountF/creditAmountF`。
- 单据列表没有分录的 `entry` 编码/维度？实测 `documentList` 直接返回全量 `entryDtoList`（含数量/外币/辅助维度），
  不需要逐张补拉；`type` 传中文凭证字会被服务端拒绝（“请求的key非法”），不传即可拿全部类型。

## 2.1 发票 / 费用票（invoice-center-front，`/invoiceweb`）

发票数据在 `invoice-center-front` 微应用（`/invoiceweb/invoice/*`），不在 financeweb 的旧 `/finance/invoice/*`。
请求除 cookie 外带 `xsrf-token` 头（取 cookie 同名值）、`customerId`、`areaCode`（客户列表 `locationCode`）。
响应包络同 `{head, body}`，列表 `body` 直接是数组。

```
POST /invoiceweb/invoice/output/list         销项发票列表（page 从 1 起，body 含 beginDate/endDate/invoiceClasses）
GET  /invoiceweb/invoice/output/general/detail?customerId=&id=   销项票面 + cargoBaseVOList 货物明细
POST /invoiceweb/invoice/input/general/query 进项普票/费用票列表（pageNumber 从 1 起，bizBeginDate/bizEndDate）
POST /invoiceweb/invoice/input/general/querySingle {invoiceId,invoiceClass,companyId}  普票明细 cargoBaseDTOList
POST /invoiceweb/invoice/input/list          进项专票/其他抵扣凭证（按 taxPeriod=YYYYMM 逐期查；invoiceClasses 可省）
```

票种 code（`invoiceClass`）：销项 31=数电专票、32=数电普票、0=专票、1=普票、8=电子普票、10=电子专票、
5=机动车、15=二手车、6=税务代开、9=卷票、51/71/75/83/84=数电其他票种；进项 0=专票、6=普票、8=电子普票、
26=电子专票、2=海关缴款书、3/4=农产品、31/32=数电专票/普票等。金额字段：`cargoPrice` 不含税、`taxPrice` 税额、
`totalPrice` 价税合计；明细 `cargoBaseVOList`/`cargoBaseDTOList` 含 `cargoName/spec/unit/amount/price/taxRate(小数
0~1)/taxPrice`。

## 2.2 出纳账户 / 日记账（financeweb `/erp/cashier/*`）

```
POST /erp/cashier/bankAccount/query {pageNo:0,pageSize:100,key:""}  银行账户（body.list）
POST /erp/cashier/cashAccount/query  同上                            现金账户
POST /erp/cashier/account/openingBalance/query {accountType:"b"|"c",pageNo:0,pageSize:1000,key:""} 账户期初
POST /erp/cashier/journal/v2/query {type:"b"|"c",accountId,beginDate:"YYYYMMDD",endDate:"YYYYMMDD",
    pageNo:0,pageSize:200,showMonthAndYearRow:false,showOnlyRowList:true,direction:"",...}  日记账分页
```

账户字段：`code/name/type`（`b`=银行存款，其它=现金）、`account`（卡号）、`currency`（名称如「人民币」）、
`titleId`/`titleCode`（关联科目编码）、`department` 等；期初行按 `code` 给 `openingBalance`。
日记账行字段：`accountId/accountCode/accountName/tradeDate/number/summary/direction/incomeAmount/expenseAmount/
oppositeTitleCode/oppositeAccountName/documentPeriod/documentViewNumber/remark`。`incomeAmount`=收入（目标 debit）、
`expenseAmount`=支出（目标 credit）。

## 2.3 固定资产（financeweb v3 `/erp/v3/card/*`）

```
GET  /erp/v3/card/getAssetsCategoryList   资产类别（按 01/02/03 分组；每类代码在各自类型内编号）
POST /erp/v3/card/list {key:"",registerMonth:"YYYYMM",statusList:[],pageSize:100,pageNo:0,typeCode:"01"|"02"|"03",isDepreciateFinish:[]}
GET  /finance/department/list?key=        部门档案（卡片 deptCode 来源）
GET  /erp/assetsChangeRule/queryByChangeType?changeType=add  取得规则（strId -> detailName 如「购进」）
```

卡片字段：`number/name/typeCode/categoryCode/categoryName/departmentId/activatePeriod(YYYYMM 开始使用月份)/
registerMonth/status(0 在用 1 停用 2 已清理)/originalValue/quantity/expectUsageMonth/remainRate(残值率%)/
beginningAccumulatedDepreciationSum(期初已提折旧)/originDepreciationAmount(月折旧额)/depreciateMethod(0/1/2)/
changeRuleId/assetsTitleCodeWithFullName/accumulatedDepreciationTitleCodeWithFullName/
provisionLastTitleCodeWithFullName/taxesTitleCodeWithFullName/remark/specification`。当前会计期间查询
`registerMonth=当前期间` 返回截至该期间的全部卡片。

## 2.4 工资 / 薪资（`/salary/*`）

finance-web-pc 的 `/salary/*` 只提供**薪酬记账配置 + 生成工资凭证**（`salary/project/querySalaryProjectList`、
`getSalaryOption`、`salary/document/getSalaryInfo`、`getSalaryDocumentV2`、`salary/socialSecurityFund/query` 等），
**没有员工工资表明细/个税明细的查询接口**；「工资表」录入端不在 finance-web-pc。目标纷析云 `/sync/jdy/push`
也没有薪资 DTO/字段（仅有 `subjects/vouchers/balances/invoices/expenses/cashierAccounts/journals/assetTypes/assets`），
因此工资模块本次不迁移（既无完整来源明细，也无目标导入契约）。

## 2.5 费用单据（financeweb `/expense/document/*`）

```
POST /expense/document/queryPage {pageNo:0,pageSize:100}            分页列表（pageNo 0 起）-> {list,totalCount}
GET  /expense/document/select?currentPeriod=YYYYMM                  新建模板 + 费用项目/结算方式/单据状态字典
GET  /expense/document/select?id=<id>&currentPeriod=YYYYMM          单据详情（documentDTO + expenseProjectList + expenseBeneficiaryTypeList）
GET  /expense/document/getNextNumber?date=YYYY-MM-DD                下一个单据编号数字
POST /expense/document/save                                         documentDTO 新建/编辑
```

`documentDTO` 字段：`id/documentCode/businessDate/period/summary/beneficiaryTypeId/beneficiary/beneficiaryAccount/
totalAmount(不含税)/totalTaxAmount(税额)/totalPriceAndTax(价税合计)/accountDocumentNumber(已生成凭证号)/
detailList[{rowNum,expensesProjectId,description,amount,taxAmount,receiptNum,beneficiaryTypeId,beneficiary}]`。
费用项目名称取 `expenseProjectList[].name`（按 expensesProjectId），结算方式名称取
`expenseBeneficiaryTypeList[].name`（按 beneficiaryTypeId，如 银行转账/现金）。

## 3. 客户端清洗口径

- 科目树与期初树：`customerAccountTitles/all` 与 `openingBalance/all` 按 `children` 嵌套返回，客户端递归摊平后再清洗。
- 账套列表：逐户读取 `accountSet/{id}` 取得 `createPeriod/currentPeriod/systemAccountName`，列表直接展示当前期间与准则；
  没有 `accountSetId` 的客户标记为「未建账」，不可勾选导入。
- 科目：`type` 映射为资产/负债/权益/成本/损益/共同，民非账套映射为净资产/收入/费用（未知类别按损益并告警）；`direction` 1/-1 → 借/贷；
  `auxiliaryTypes` → `auxiliaryAccounting`（按声明顺序，员工→职员）；`useQuantity`/`logicalUseQuantity` →
  `quantityAccounting` + `unit`；`useFcur` → `currencyAccounting`（本币不声明）。
- 期初：只取末级；`beginBalance=openingBalance`、`yearTotalDebit=debitTotal`、
  `yearTotalCredit=creditTotal`、`yearTotal=按方向的年初余额`。
  辅助核算科目有非零辅助项行时按 `编码_辅助编码 名称_辅助名称` 输出维度行并跳汇总行；辅助项非零但
  多类别组合时无法拼辅助编码，退回科目汇总行并告警；辅助项全零时保留科目汇总行（不丢总数）。
  存货辅助期初来自 `openingBalance/inventory`；外币期初行带 `currency` + `originalCurrency`。
- 凭证：每分录一行中文键；字号 `type-number去掉前导零`（记-1）；科目 `编码_辅助编码 名称_辅助名称`
  （无辅助维度时 `编码 名称`），辅助按科目 `auxiliaryAccounting` 类别顺序排列；
  `debitAmount/creditAmount` 落借方/贷方金额；数量→`数量/单价`；外币→`外币代码/币别/汇率/原币金额`。
- 凭证查询范围：**启用期间 → 当前会计期间 + 3**（用账套 `createPeriod`/`currentPeriod`，YYYYMM）。
- 准则：`systemAccountName`（小企业会计准则/企业会计准则等）→ 纷析云 AccountStandard；
  识别不出再走通用结构识别。纳税人：客户列表 `taxType`/账套会话 `addedTaxType` 1→COMMONLY、2→SMALL_SCALE。

- 费用单据：`queryPage` 分页（pageNo 从 0 起）+ 逐单 `select` 取明细，映射为 `expenses`：`billNumber=documentCode`、
  `billDate=businessDate`、`reason=summary`（空则首条明细 description）、`expenseTypeName=首条明细费用项目名称`、
  `expenseSettlementName=结算方式名称`、`amountIncludingTax=totalPriceAndTax`（缺则不含税+税额）、
  `deductibleTax=totalTaxAmount`（夹在 0~含税额）、`note=收款方/明细说明`；`accountDocumentNumber` 存在时按单据
  `period` 尝试回链凭证。多费用项目的单据按一张费用单据迁移，类型取首条明细（目标按名称匹配费用类型，匹配不到兜底「其他」）。
- 发票：销项（output/list + 详情货物）、进项普票（general/query + querySingle 明细）、进项专票/其他抵扣凭证
  （input/list 按 `taxPeriod` 逐期查）都映射为 `invoices`；`type=OUT/IN`，`feature=1/2`，
  `state` 按 `invoiceStatus`/`invalid`/`exitInvoice` 归一（服务端只认 正常/作废/已红冲-全额/已红冲-部分）；
  `newCategory` 按票种 code 映射；明细 `taxRate` 从小数 0.13 转百分数 13（服务端 `Invoice.Item` 口径）。
  来源 `invoiceCode="--"` 视为无代码；`items` 缺失时仅迁票头。
- 出纳账户：银行/现金账户 → `cashierAccounts`；`currency` 名称映射代码（人民币→CNY、美元→USD…）；
  `subjectCode` 取 `titleCode`；目标新账套自带「银行存款 001 中国银行」「现金 001 现金」，来源 `001` 会被目标
  当已存在账户跳过，客户端把来源 `001` 统一改为 `001-1` 新建（流水账户编码同步改为 `001-1`）。
- 日记账：`incomeAmount`→debit（收入）、`expenseAmount`→credit（支出）；`number`→`bankSerialNumber`（≤64 幂等）；
  `documentPeriod`+`documentViewNumber`→凭证回链（没有则留空）；`oppositeTitleCode`→`oppositeSubjectCode`。
  日记账查询接口限制起止跨度不超过 2 年，客户端按 12 个月分段查询后合并。
- 固定资产：类别按来源 01/02/03 三类展开为 `assetTypes`；为避免三类中同名 code 冲突，02/03 类代码加前缀
  `02_`/`03_`（01 保持原 code）；卡片的 `assetsType` 使用同一映射码。`useMonth` 由期初累计折旧 / 月折旧额折算
  （无累计折旧按 0）；`totalDepreciation`=期初已提；`yearTotalDepreciation` 按开始使用月份与录入期间计算；
  `residualRate` 按百分数（5=5%）；`deptCode`/`dept` 取部门档案，来源卡片未填部门时统一归入默认部门
  `00001/未分配部门` 并告警（目标资产导入要求部门编码非空）；`addTypeVal` 取得规则「购进」→购入、
  「工程转入」→在建工程转入、其他→其他；`depreciationMethod` 2=不折旧，其余=平均年限法；`status` 0 正常/1 停用。

## 4. 已知限制

- 工资/薪资模块未迁移：来源没有完整工资表明细接口，目标 `/sync/jdy/push` 也无薪资导入契约。
- 政府会计账套暂不支持：客户端只映射企业会计准则的科目类别；检测到 `GOVERNMENT`（账套名含「政府/行政事业」或科目类别含预算类）会以 `GOVERNMENT_UNSUPPORTED` 拒绝导入，避免把预算科目/分录当普通数据迁移。
- 费用单据已接入（`expenses`）；费用类型按名称匹配目标账套，目标没有的名称（如来源「办公费」而目标无该费用类型）会由目标兜底「其他」；一张单据含多个费用项目时类型只取首条明细。
- 进项普票/费用票同时作为进项发票迁移（走 `invoices`，`feature=2`）。
- 凭证回链：客户端用已拉取的源凭证列表建立 `voucherId → (YYYYMM, 记-N)` 索引；发票/日记账/费用单据行优先按
  `documentId`（或 `voucherId`/`accountDocumentId`）匹配，其次按 `documentPeriod/documentViewNumber` 或
  `documentCode/accountDocumentNumber`（如「202512 记-4」）解析期间和字号，统一归一为服务端要求的
  `voucherPeriod=YYYYMM`、`voucherNo=字-编号`。来源没有任何关联凭证字段时保持留空；发票详情里的 documentId 也会
  回填到列表行再解析。目标按「期间+字+号」匹配已导入凭证，匹配不上不报错。
- 日记账外币：来源列表给 `incomeFcurAmount/expenseFcurAmount`，未取专门汇率接口，外币流水仅迁本位币金额。
- 固定资产：只迁 v3 卡片当前台账；来源卡片无部门时归入默认部门「未分配部门」并告警；卡片税额/费用科目按来源
  科目编码原样带出；历史各期折旧不迁移（由目标按月续提）。
- 出纳账户 `001` 编码改名 `001-1` 是本客户端对目标预置账户的规避，来源真实编码会发生变化。
- 多辅助核算类别（`enableMultiAuxiliary`）的**组合期初**不迁移：`correspondence`/`inventory` 行只带单个
  `assistantCode`，无法拼多类别编码，遇到时按科目汇总行迁并告警；凭证分录的多辅助 `auxiliaryItemDTOS`
  已按科目类别顺序拼接。
- 期初的“外币/数量”维度：科目级 `openingBalance/all` 只给本位币金额；外币期初取 `openingBalance/fcur`，
  存货数量期初取 `inventory` 行的 `*Quantity` 字段；独立的 `openingBalance/quantity` 分页接口未接
  （当前账号无独立数量期初数据）。
- ⚠️ **`GET /financeweb/finance/openingBalance/initialize` 会清空当前账套全部期初余额**（实测调用后
  `openingBalance/all` 全部归零），客户端绝不能调用；恢复用 `PUT /finance/openingBalance/`（单一科目行，JSON 对象）
  或 `PUT /finance/openingBalance/editAssOpeningBalance`（辅助行）。
- 账套内凭证用 `documentList` 的 `beginPeriod/endPeriod` 一次取全量，未分页；若某账套凭证量很大，
  需要确认该接口是否有上限（当前实测账套仅 4 张凭证）。
- 导入前请自行确认目标账号下没有同名账套；失败时可能在纷析云留下只建了科目的空账套。

## 5. 端到端实测（纷析云（杭州）科技有限公司，accountSetId=30191298）

- 客户列表：5 户（纷析云（杭州）科技有限公司 已建账、时逸财税 已建账、其余 3 户未建账）。
- 账套：启用/当前期间 2025-12，准则 小企业会计准则，编码规则 4-2-2-2-2-2。
- 数据：71 个科目（含辅助核算/存货数量/外币科目）、11 行非零期初（借 230,200.00 = 贷 230,200.00）、
  2025-12 凭证 4 张 / 8 条分录（借贷 6,798.85 平衡），覆盖普通、数量、外币、辅助核算四种分录。
- 清洗后的导入载荷：71 科目、11 期初行（科目/辅助/存货维度）、8 条凭证分录；借贷与期初均平衡。
- 本地纷析云（localhost:8012）真实 push 验证：账套名「亿企代账E2E联调-可删」，返回 `{"warnings": []}`；
  目标账套共 4 张凭证 / 8 条分录，按源载荷逐行核对科目、借贷金额、数量/单价、外币代码/汇率/原币、
  辅助核算维度全部一致；11 行期初金额全部一致。
- 服务端按名称对齐目标模板：来源 1406/1409/2809 等模板已有科目会被改名复用（发出商品→1000、半成品→1003、
  执业风险基金→2000 等），模板科目的余额方向保持模板值（如 4002 工程结算目标为贷、来源为借）；这是所有平台共用
  的导入逻辑（JdyService.alignToTemplate），不属于本客户端清洗差异。
- 模块扩展联调（2026-12-31，本地纷析云）：在测试账套造数/使用既有数据后 push 账套「亿企代账E2E联调-模块-可删」：
  发票 2 张销项（数电专票/普票各 1，含货物明细）+ 1 张进项普票（金额 113、税额 0、供应商设置），目标 `POST /invoice/list/OUT|IN`
  核对 2+1 张、金额/税额/明细一致；出纳账户 6 个 + 日记账 1 条（收入 3,092.8、流水号回链）核对导入
  （目标共 8 个账户 = 预置 2 个 + 导入 6 个，招商银行存入为 `001-1`）；资产类别 20 个 + 固定资产卡片 1 张
  （TST001，原值 12,000、残值率 5%、36 月）核对导入；科目 71 / 期初 11 / 凭证 8 条分录同时核对一致。
- 费用单据联调：造 1 张费用单据 `BX-20251231-1`（办公费/购买办公用品，不含税 200、税额 20、价税合计 220，
  结算方式银行转账，收款方测试供应商），push 后目标 `/expense/bill/list` 核对 1 张、金额 220、可抵税 20、
  结算方式银行转账、备注一致；目标无「办公费」类型，费用类型兜底为「其他」。
- 目标服务端对模块失败只记日志仍返回 success；客户端以 warnings 透出拉取降级，导入后仍需按目标接口核对。
- 未向生产纷析云写入测试账套。
